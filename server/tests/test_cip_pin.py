"""The CIP drift guard (server/data/cip_pin.json; tq228): the code inputs of the build players read are pinned, so a
change of cip.code_inputs() (a format, a layer version, the heights' source id) is a conscious one in the diff: a
recorded bump (players read the sources until a rebuild) or a rebuild. Without it every player refuses the published
build at once (cip.Archive._check) and nobody notices (dev.665: D2's dem id). And tools/build_cip.py computes the
heights' source id a player computes for the same cdn.json switch (dev.665-668's builder computed the endpoint's:
every packs player would have refused its build too). Hermetic: no network."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parents[2] / "tools"), str(HERE.parents[2] / "tools" / "portcheck")]
import cip  # noqa: E402
import dem  # noqa: E402
import fast  # noqa: E402
import mtrelease  # noqa: E402
import pagesdata  # noqa: E402

PIN_PATH = HERE.parents[1] / "data" / "cip_pin.json"
HAVE = getattr(fast._ef, "VERSION", 0) >= cip.NATIVE


def load_pin():
    with open(PIN_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def expected_code(pin):
    """The code inputs the pin allows: the build's, with a recorded bump's keys laid over them (null: removed)."""
    want = dict(pin["code"])
    for k, v in ((pin.get("bump") or {}).get("code") or {}).items():
        if v is None:
            want.pop(k, None)
        else:
            want[k] = v
    return want


def player_dem(rel):
    """A player's "dem" code input for the switch's release rel (None: off), as earthd.main sets it at its start."""
    with mock.patch.object(mtrelease, "MT_CDN_RELEASE", rel):
        return cip.code_inputs("x")["dem"]


class PinTest(unittest.TestCase):
    def test_the_pin_is_well_formed(self):
        pin = load_pin()
        for k in ("release", "dem_cdn", "build", "code", "data", "bump"):
            self.assertIn(k, pin)
        self.assertTrue(mtrelease.release_ok(pin["dem_cdn"]), pin["dem_cdn"])
        bump = pin["bump"]
        if bump is not None:
            self.assertTrue(isinstance(bump.get("sha"), str) and bump["sha"], "a bump names its commit")
            self.assertTrue(isinstance(bump.get("why"), str) and bump["why"], "and why")
            self.assertTrue(isinstance(bump.get("code"), dict) and bump["code"], "and the keys it changes")
            for k, v in bump["code"].items():
                self.assertNotEqual(pin["code"].get(k), v, f"bump key {k} changes nothing")

    def test_the_build_id_is_its_inputs(self):
        pin = load_pin()
        if pin["build"] is not None:
            self.assertEqual(cip.build_id({"code": pin["code"], "data": pin["data"]}), pin["build"],
                             "cip_pin.json's code / data are not build's inputs (copy both from its cells.index.json)")
        self.assertEqual(pin["code"].get("overture"), pin["release"])

    def test_code_inputs_are_the_pinned_build_or_a_recorded_bump(self):
        pin = load_pin()
        with mock.patch.object(mtrelease, "MT_CDN_RELEASE", pin["dem_cdn"]):
            got = cip.code_inputs(pin["release"])
        want = expected_code(pin)
        diff = sorted(k for k in set(got) | set(want) if got.get(k) != want.get(k))
        if diff:
            self.fail(f"cip.code_inputs() differs from server/data/cip_pin.json in {diff}"
                      f"{' (with its bump laid over)' if pin['bump'] else ''}: players refuse CIP build {pin['build']} "
                      f"and read the sources. A CIP rebuild is needed: dispatch the data repo's cip.yml with "
                      f"code_ref=<this commit> (release {pin['release']}, lidar as decided), then set cip_pin.json's "
                      f"build / code / data from its index and bump null; or record a bump (sha, why, code: these "
                      f"keys' new values) on purpose.\n"
                      + "\n".join(f"  {k}: now {json.dumps(got.get(k), sort_keys=True)[:300]}" for k in diff))

    def test_the_pinned_dem_is_the_packs_id(self):
        # (a pinned release whose packs id is not in the allowed code: the pin's dem_cdn is not the switch's)
        pin = load_pin()
        self.assertEqual(expected_code(pin)["dem"], player_dem(pin["dem_cdn"]))
        self.assertEqual(expected_code(pin)["dem"][2], dem._source_cache_id(pin["dem_cdn"], True))


@unittest.skipUnless(HAVE, "needs earthfast with cip")
class BuilderDemTest(unittest.TestCase):
    """tools/build_cip.py's heights' source id is a player's for the same cdn.json switch (before any of its workers or
    cip.code_inputs read it)."""

    def setUp(self):
        import build_cip
        self.build_cip = build_cip
        self.cache = tempfile.mkdtemp(prefix="cippin-")
        self.addCleanup(shutil.rmtree, self.cache, True)
        env = mock.patch.dict(os.environ, {})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("BNGE_DEM_CDN", None)
        os.environ.pop(pagesdata.SESSION_ENV, None)
        pagesdata.session_reset()
        self.addCleanup(pagesdata.session_reset)
        rel = mock.patch.object(mtrelease, "MT_CDN_RELEASE", None)       # (restored after each test)
        rel.start()
        self.addCleanup(rel.stop)

    def builder_sees(self, switch_release, online=True):
        """What build_cip.main's Builder sees (the switch: cdn.dem_release stubbed): the env its spawned workers
        inherit and its code inputs' "dem"."""
        import cdn
        seen = {}

        class Stop(Exception):
            pass

        class Fake:
            def __init__(self, cache, online, layers, release=None):
                seen["env"] = os.environ.get("BNGE_DEM_CDN")
                seen["dem"] = cip.code_inputs("x")["dem"]
                seen["lidar_dem"] = cip.code_inputs("x")["lidar"]["dem"]
                raise Stop

        asked = []

        def dem_release(fetcher, cache_dir):
            asked.append((fetcher.offline_flag, cache_dir))
            return switch_release

        with mock.patch.object(cdn, "dem_release", dem_release), \
                mock.patch.object(self.build_cip, "Builder", Fake), mock.patch("builtins.print"):
            with self.assertRaises(Stop):
                self.build_cip.main(["--cache", self.cache, "--out", os.path.join(self.cache, "out"), "--world",
                                     "--inputs-only", *(["--online"] if online else [])])
        seen["asked"] = asked
        return seen

    def test_packs_switch_on(self):
        got = self.builder_sees("0.0.13")
        self.assertEqual(got["asked"], [(False, self.cache)], "the switch asked of the network (online)")
        self.assertEqual(got["env"], "0.0.13", "the spawned unit workers' switch")
        self.assertEqual(got["dem"], player_dem("0.0.13"))
        self.assertEqual(got["dem"][2], dem._source_cache_id("0.0.13", True))
        self.assertEqual(got["lidar_dem"][-1], got["dem"][2])
        self.assertEqual(got["dem"], expected_code(load_pin())["dem"], "the pinned packs id (cip_pin.json)")

    def test_packs_switch_off(self):
        got = self.builder_sees(None)
        self.assertEqual(got["env"], "off")
        self.assertEqual(got["dem"], player_dem(None))
        self.assertEqual(got["dem"][2], dem._source_cache_id(mtrelease.MT_RELEASE, False))

    def test_offline_reads_the_cached_switch(self):
        got = self.builder_sees("0.0.13", online=False)
        self.assertEqual(got["asked"], [(True, self.cache)], "offline: the switch file on disk alone")
        self.assertEqual(got["dem"], player_dem("0.0.13"))

    def test_the_environment_overrides_the_switch(self):
        os.environ["BNGE_DEM_CDN"] = "off"
        got = self.builder_sees("0.0.13")
        self.assertEqual(got["asked"], [], "BNGE_DEM_CDN set: the switch not read (as earthd)")
        self.assertEqual(got["dem"], player_dem(None))


if __name__ == "__main__":
    unittest.main()
