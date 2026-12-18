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
import time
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
import quality  # noqa: E402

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

    def test_an_optional_osm_tag_column_is_not_a_cip_input(self):
        """#1605's osm_bridge (osmtags.OPTIONAL_TEXT): a CIP build bakes no OSM road tags in (CONTENT 2: the reader
        joins its own run's tag build at the decode, CIP or not; quality.KEEP reads none of these), so a column a tag
        build may lack is never one of the build's code inputs: players keep the published build."""
        import osmtags
        pin = load_pin()
        with mock.patch.object(mtrelease, "MT_CDN_RELEASE", pin["dem_cdn"]):
            got = cip.code_inputs(pin["release"])
        for c in osmtags.OPTIONAL_TEXT:
            self.assertIn(c, osmtags.COLUMNS)
            self.assertNotIn(c, json.dumps(got, sort_keys=True))
            self.assertNotIn(f"attr.{c}", quality.KEEP)

    def test_the_pinned_dem_is_the_packs_id(self):
        # (a pinned release whose packs id is not in the allowed code: the pin's dem_cdn is not the switch's)
        pin = load_pin()
        self.assertEqual(expected_code(pin)["dem"], player_dem(pin["dem_cdn"]))
        self.assertEqual(expected_code(pin)["dem"][2], dem._source_cache_id(pin["dem_cdn"], True))


def packs_doc(rel, enabled=True):
    return {"dem": {"bngmt": {"enabled": enabled, "release": rel}}}


@unittest.skipUnless(HAVE, "needs earthfast with cip")
class BuilderDemTest(unittest.TestCase):
    """tools/build_cip.py's heights' source id is a player's for the same cdn.json switch (before any of its workers or
    cip.code_inputs read it); a switch it cannot read or parse stops an online build (no guessed "off": r228c); and
    the switch it resolves is this invocation's alone."""

    def setUp(self):
        env = mock.patch.dict(os.environ, {})
        env.start()                     # (before build_cip's import: its BNE_V2_CIP=off stays in here)
        self.addCleanup(env.stop)
        import build_cip
        self.build_cip = build_cip
        self.cache = tempfile.mkdtemp(prefix="cippin-")
        self.addCleanup(shutil.rmtree, self.cache, True)
        os.environ.pop("BNGE_DEM_CDN", None)
        os.environ.pop(pagesdata.SESSION_ENV, None)
        pagesdata.session_reset()
        self.addCleanup(pagesdata.session_reset)
        rel = mock.patch.object(mtrelease, "MT_CDN_RELEASE", None)       # (restored after each test)
        rel.start()
        self.addCleanup(rel.stop)
        self.pinned = load_pin()["dem_cdn"]

    def keep(self, doc, age_s=0.0):
        """A copy of cdn.json on disk, age_s old (cdn.switch's place for it)."""
        import overturepick
        path = os.path.join(self.cache, "cdn", "cdn.json")
        overturepick.keep_switch(path, doc)
        t = time.time() - age_s
        os.utime(path, (t, t))

    def builder_sees(self, net, online=True):
        """What build_cip.main's Builder sees, cdn.json from the network being net (a dict, None: not an object, an
        exception: raised): the env its spawned workers inherit and its code inputs' "dem"."""
        import overturepick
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

        def get_switch(get):
            asked.append(True)
            if isinstance(net, BaseException):
                raise net
            return net

        with mock.patch.object(overturepick, "get_switch", get_switch), \
                mock.patch.object(self.build_cip, "Builder", Fake), mock.patch("builtins.print"):
            with self.assertRaises(Stop):
                self.build_cip.main(["--cache", self.cache, "--out", os.path.join(self.cache, "out"), "--world",
                                     "--inputs-only", *(["--online"] if online else [])])
        seen["asked"] = len(asked)
        return seen

    def refused(self, net):
        """build_cip.main stops before its Builder: the switch unknown."""
        import overturepick
        built = []

        class Fake:
            def __init__(self, *a, **k):
                built.append(True)

        def get_switch(get):
            if isinstance(net, BaseException):
                raise net
            return net

        with mock.patch.object(overturepick, "get_switch", get_switch), \
                mock.patch.object(self.build_cip, "Builder", Fake), mock.patch("builtins.print"):
            with self.assertRaises(SystemExit) as cm:
                self.build_cip.main(["--cache", self.cache, "--out", os.path.join(self.cache, "out"), "--world",
                                     "--inputs-only", "--online"])
        self.assertEqual(built, [], "nothing built")
        self.assertNotEqual(cm.exception.code, 0)
        self.assertIsNone(os.environ.get("BNGE_DEM_CDN"), "the switch left unset")
        self.assertIsNone(mtrelease.MT_CDN_RELEASE)
        return str(cm.exception.code)

    def test_packs_switch_on(self):
        got = self.builder_sees(packs_doc(self.pinned))
        self.assertEqual(got["asked"], 1, "the switch asked of the network (online, no copy on disk)")
        self.assertEqual(got["env"], self.pinned, "the spawned unit workers' switch")
        self.assertEqual(got["dem"], player_dem(self.pinned))
        self.assertEqual(got["dem"][2], dem._source_cache_id(self.pinned, True))
        self.assertEqual(got["lidar_dem"][-1], got["dem"][2])
        self.assertEqual(got["dem"], expected_code(load_pin())["dem"], "the pinned packs id (cip_pin.json)")

    def test_packs_switch_off(self):
        for doc in ({}, {"dem": {}}, {"dem": {"bngmt": {"enabled": False, "release": self.pinned}}}):
            with self.subTest(doc=doc):
                got = self.builder_sees(doc)
                self.assertEqual(got["env"], "off")
                self.assertEqual(got["dem"], player_dem(None))
                self.assertEqual(got["dem"][2], dem._source_cache_id(mtrelease.MT_RELEASE, False))

    def test_a_fresh_copy_is_the_switch(self):
        self.keep(packs_doc(self.pinned))
        got = self.builder_sees(OSError("not asked"))
        self.assertEqual(got["asked"], 0, "a copy within SWITCH_TTL_S: no network (as cdn.switch)")
        self.assertEqual(got["dem"], player_dem(self.pinned))

    def test_offline_reads_the_cached_switch(self):
        self.keep(packs_doc(self.pinned), age_s=10 * 86400)
        got = self.builder_sees(OSError("offline"), online=False)
        self.assertEqual(got["asked"], 0, "offline: the switch file on disk alone, at any age")
        self.assertEqual(got["dem"], player_dem(self.pinned))

    def test_offline_without_a_copy_is_off(self):
        got = self.builder_sees(OSError("offline"), online=False)
        self.assertEqual(got["dem"], player_dem(None))

    def test_the_environment_overrides_the_switch(self):
        os.environ["BNGE_DEM_CDN"] = "off"
        got = self.builder_sees(packs_doc(self.pinned))
        self.assertEqual(got["asked"], 0, "BNGE_DEM_CDN set: the switch not read (as earthd)")
        self.assertEqual(got["dem"], player_dem(None))
        self.assertEqual(os.environ.get("BNGE_DEM_CDN"), "off", "the override kept after the run")

    def test_an_unreadable_switch_stops_an_online_build(self):
        # (r228c: an empty cache and a failed read resolved to off, the endpoint's id every packs player refuses)
        import netfetch
        self.assertIn("unknown", self.refused(netfetch.Offline("down", "u", "h")))
        self.assertIn("unknown", self.refused(None))        # (not an object, or past SWITCH_MAX_BYTES)
        # a stale copy is no authority: the live switch may have moved since
        self.keep(packs_doc(self.pinned), age_s=10 * 86400)
        self.refused(OSError("down"))

    def test_a_malformed_dem_switch_stops_the_build(self):
        for doc in ({"dem": "on"}, {"dem": {"bngmt": True}}, {"dem": {"bngmt": {"enabled": "false"}}},
                    {"dem": {"bngmt": {"enabled": 1, "release": self.pinned}}}, {"dem": {"bngmt": {"enabled": True}}},
                    {"dem": {"bngmt": {"enabled": True, "release": "../x"}}}):
            with self.subTest(doc=doc):
                shutil.rmtree(os.path.join(self.cache, "cdn"), True)    # (the last case's cached reply is no input)
                self.refused(doc)

    def test_a_well_formed_switch_reads_as_a_players(self):
        import cdn
        for doc in ({}, {"dem": None}, {"dem": {}}, {"dem": {"bngmt": None}}, {"dem": {"bngmt": {}}},
                    packs_doc(self.pinned), packs_doc(f" {self.pinned} "), packs_doc(self.pinned, False),
                    packs_doc("0.0.14"), {"imagery": {}, "dem": {"bngmt": {"enabled": True, "release": "0.0.12"}}}):
            with self.subTest(doc=doc), mock.patch.object(cdn, "switch", lambda f, c, d=doc: d):
                self.assertEqual(self.build_cip.dem_of_switch(doc), cdn.dem_release(None, self.cache))

    def test_the_switch_is_the_invocations_alone(self):
        # (r228c: a second main() in this interpreter took the first's switch for an override, and other
        # cip.code_inputs() callers saw its DEM input)
        before = cip.code_inputs("x")["dem"]
        on = self.builder_sees(packs_doc(self.pinned))
        self.assertIsNone(os.environ.get("BNGE_DEM_CDN"), "BNGE_DEM_CDN unset again")
        self.assertIsNone(mtrelease.MT_CDN_RELEASE, "mtrelease as before")
        self.assertEqual(cip.code_inputs("x")["dem"], before)
        shutil.rmtree(os.path.join(self.cache, "cdn"))      # (the copy the first run kept: another job's cache)
        off = self.builder_sees({})
        self.assertEqual(off["asked"], 1, "the second run reads its own switch")
        self.assertEqual(off["dem"], player_dem(None))
        self.assertNotEqual(on["dem"], off["dem"])
        with mock.patch.object(mtrelease, "MT_CDN_RELEASE", "0.0.12"):     # (a caller's own, kept too)
            self.builder_sees(packs_doc(self.pinned))
            self.assertEqual(mtrelease.MT_CDN_RELEASE, "0.0.12")


if __name__ == "__main__":
    unittest.main()
