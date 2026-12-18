"""tq557 iso-F (Codex r7 P1-2, the user: "RE-PLAN ONCE"): one salt (revisit.ISO_EPOCH) moves every store a release
before this one may have filled from the decision archive's answers (releases >= v1.11.4-beta served them under the
ordinary keys): the revisit items (format- and code-keyed), the stale generations, the terrain blocks and their place
notes, the run-local plans, the BeamMP sharing code (the vegetation cells and RoadZ's lidar files: their own suites).
An entry where e65e78b81 kept it (its key or path from goldens taken there, not computed by the code under test) is
never read; one under the new key is; nothing is deleted; the products' bytes are e65e78b81's."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import revisit  # noqa: E402

# e65e78b81's keys (NamespaceKeyTest's setup: code key, switches pinned, namespace ()), taken before iso-F.
PRE_ISO_KEYS = {
    ("key", "cellfacts", "a", (1, 2)): "cec3c5d845c089674f86c3d40737534b254e6098",
    ("key", "roads", 1.5, 2.5, "x"): "b45f1aef8fc9b36a1e14226988b9cb2b580e10ae",
    ("format_key", "cellfacts", 35, "specs", ("14/1/2", "roads", "{}"), (True, False)):
        "172f385cc4ac43c9960a49004d3c8c6d18a29612",
    ("format_key", "plans", 7, "sig", (14, 1, 2)): "0e17b453a366199ddf29362dbfa8d0361bd5f0dd",
}
# e65e78b81's terrain block keys for BlockKeyTest's Build (code id, plans format, env key pinned; namespace ()).
PRE_ISO_BLOCK = "c293b9fc6f132df0cbb00a79afc36600744673a2c6aa305f2533aaee05d3d261"
PRE_ISO_CHUNK0 = "922de98dd290fc9378277528f0d96a22f42ec99279c2b4fec62e277ad8771280"
PRE_ISO_LATEST = "01c88f218103c124d85da0ce315adf1ad54bd73305bff7011b6b5093897e8397.latest.json"
# e65e78b81's mpshare.plans_code({"plans_format": 1, "versions": {"lanes": "l1"}}).
PRE_ISO_SHARE_CODE = "5ae290d9af110f1e"
# The products' bytes for PayloadTest's fixed input, taken at e65e78b81 (sha256): unchanged by the salt.
PAYLOAD = {"z": "e59a2c127e04995e604be25566a2f454c9b81b0471a5dfe6d4edf2548b8e36d9",
           "stores": [["cellfacts", "facts.json", "8cccc3b57cbbaa53f5ab25c2000adbcd782da82edbee0e6cc0d31748187faa62"],
                      ["plans", "plans.npz", "32cb316c8a41fd5ebcc4b9e63826ead9cc3e395d0bdaa83fb20182ca43124e61"],
                      ["plans", "plans.npz", "d83f00498284ce2346848fbb1059f869e10571a988d511009840ba06260381a9"]],
           "specs": "1972a8dd37efb62647718b00803d3303659957bb869113d78ee480484cb3902a"}


def _plain_env():
    return {k: v for k, v in os.environ.items() if k not in ("BNGE_DECISIONS", revisit.NS_ENV)}


class _Pinned(unittest.TestCase):
    """NamespaceKeyTest's setup: code key, switches, SIM_BUMP pinned; archive off on a cache that never had it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for p in (mock.patch.object(revisit, "code_key", lambda: "c0de0c0de0c0de00"),
                  mock.patch.object(revisit, "SIM_BUMP", ""),
                  mock.patch.object(revisit, "_switches", ["5w5w5w5w5w5w5w5w"]),
                  mock.patch.object(revisit, "CACHE_DIR", self.dir),
                  mock.patch.dict(os.environ, _plain_env(), clear=True)):
            p.start()
            self.addCleanup(p.stop)
        revisit._NS_MEMO.clear()
        self.addCleanup(revisit._NS_MEMO.clear)


class RevisitKeysTest(_Pinned):
    def test_epoch(self):
        self.assertEqual((revisit.ISO_EPOCH, revisit.ISO_TAG), (1, "iso1"))

    def test_every_key_moved(self):
        for g, old in PRE_ISO_KEYS.items():
            self.assertNotEqual(getattr(revisit, g[0])(*g[1:]), old, g)

    def test_marker_carries_the_epoch(self):
        for kind in ("plans", "cellfacts", "other"):
            self.assertTrue(revisit.format_marker(kind, 7).endswith(":iso1"), kind)
        old = "fmt:plans:7:5w5w5w5w5w5w5w5w"
        import plancache
        with mock.patch.object(plancache, "plans_format", lambda: 7):
            self.assertNotIn(old, revisit.current_codes(), "the map's cache view: old rows not current")

    def test_old_entry_not_read_new_entry_read_nothing_deleted(self):
        for g, old in PRE_ISO_KEYS.items():
            kind = g[1]
            with self.subTest(g=g):
                self.assertTrue(revisit.store(self.dir, kind, old, {"x": b"old"}))
                new = getattr(revisit, g[0])(*g[1:])
                self.assertIsNone(revisit.load(self.dir, kind, new), "an entry of before: not read")
                self.assertFalse(revisit.has(self.dir, kind, new))
                self.assertTrue(revisit.store(self.dir, kind, new, {"x": b"new"}))
                self.assertEqual(revisit.load(self.dir, kind, new)[0]["x"], b"new")
                self.assertEqual(revisit.load(self.dir, kind, old)[0]["x"], b"old", "nothing deleted")

    def test_older_generations_not_readable(self):
        g = revisit.generation()
        self.assertEqual(g["read"]["iso"], revisit.ISO_EPOCH)
        self.assertTrue(revisit.readable(g, "block"))
        before = dict(g, read={k: v for k, v in g["read"].items() if k != "iso"})
        for kind in revisit.READ_FORMAT:
            self.assertFalse(revisit.readable(before, kind), f"{kind}: a generation of before this epoch")


class BlockKeyTest(unittest.TestCase):
    def build(self):
        import blockcache
        import geodesy
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.dict(os.environ, dict(_plain_env(), BNGE_BLOCKCACHE="on"), clear=True), \
                mock.patch.object(blockcache, "_code_id", lambda: "c0dec0dec0dec0de"), \
                mock.patch.object(blockcache, "_plans_format", lambda: "pf1"), \
                mock.patch.object(blockcache, "env_key", lambda: "envk"), \
                mock.patch.object(revisit, "namespace", lambda cache_dir=None: ()):
            b = blockcache.Build(d, geodesy.EnuFrame(39.28, -76.59), 13, 0.0, 0.0, 512, 1 / 512, ("s",), None, None,
                                 None)
            return b, b._latest_path()

    def test_block_chunk_and_note_keys_moved(self):
        import heightmap
        if (heightmap.SQUARE, heightmap.CHUNK) != (1.0, 128):
            self.skipTest("goldens taken with the shipped lattice")
        b, latest = self.build()
        self.assertEqual(b.parts["iso"], revisit.ISO_EPOCH)
        ks = [k for _, _, k in b.cells]
        self.assertNotEqual(b.block_key.hex(), PRE_ISO_BLOCK)
        self.assertNotEqual(b.chunk_keys[ks[0]].hex(), PRE_ISO_CHUNK0, "the chunks the blocks of before kept")
        self.assertNotEqual(os.path.basename(latest), PRE_ISO_LATEST, "the place's note of before")


class RunLocalPlansTest(unittest.TestCase):
    def test_run_folder_of_its_own(self):
        import plancache
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        versions = {"lanes": "l1"}
        pc = plancache.PlanCache(root, "w1s1", versions=versions)
        old = os.path.join(root, "r10", "w1s1.v" + plancache.versions_tag(versions))     # (e65e78b81's)
        self.assertEqual(pc.dir, os.path.join(root, "r10", "iso1", "w1s1.v" + plancache.versions_tag(versions)))
        os.makedirs(old)
        key = (14, 4824, 6159)
        self.assertTrue(pc.store(key, [], [((1.0, 1.0), 3.0)], [], []))
        os.replace(pc._path(key), os.path.join(old, os.path.basename(pc._path(key))))
        again = plancache.PlanCache(root, "w1s1", versions=versions)
        self.assertIsNone(again.load(key), "a fixed run name's file of before (\"helper\", \"share\"): not read")
        self.assertFalse(again.has(key))
        self.assertTrue(os.listdir(old), "nothing deleted")


class ShareCodeTest(unittest.TestCase):
    def test_code_moved(self):
        import mpshare
        self.assertNotEqual(mpshare.plans_code({"plans_format": 1, "versions": {"lanes": "l1"}}), PRE_ISO_SHARE_CODE)

    def test_helper_worker_and_earthd_agree(self):
        """Spawned processes (the helper's pool, earthd's road processes) key and share as this one does."""
        import multiprocessing
        with multiprocessing.get_context("spawn").Pool(1) as p:
            got = p.apply(_keys_here, ())
        self.assertEqual(got, _keys_here())


def _keys_here():
    import mpshare
    import plancache
    return (revisit.ISO_EPOCH, revisit.format_marker("plans", 7),
            mpshare.plans_code({"plans_format": 1, "versions": {"lanes": "l1"}}),
            plancache.PlanCache("/r", "w1s1", versions={"lanes": "l1"}).dir)


class PayloadTest(unittest.TestCase):
    """The plans' and facts' bytes for a fixed input are e65e78b81's: only where they are kept moved."""

    def test_bytes_unchanged(self):
        import grading
        import plancache
        import roads
        from test_grading import FakeMD
        from test_roads import features, FRAME
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        got = []
        orig = revisit.store

        def rec(cache_dir, kind, k, blobs, extra=None, **kw):
            for n, b in sorted(blobs.items()):
                if isinstance(b, (bytes, bytearray)):
                    got.append([kind, n, hashlib.sha256(bytes(b)).hexdigest()])
            return orig(cache_dir, kind, k, blobs, extra, **kw)
        with mock.patch.dict(os.environ, dict(_plain_env(), **{plancache.RUN_ENV: "golden"}), clear=True), \
                mock.patch.object(revisit, "CACHE_DIR", d), mock.patch.object(revisit, "store", rec):
            revisit._NS_MEMO.clear()
            f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
            g = grading.Grader(FRAME, FakeMD(f), lambda la, lo: 10.0 + 0.01 * np.asarray(la) * 0)
            g.shared = plancache.for_grader(d, g, None, None)
            la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
            z = g.apply(la, lo, np.zeros(50))
            f2 = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
            f2.__dict__["_bnge_cell"] = ("14/4000/6000", "roads", json.dumps({"osm": 1}, sort_keys=True))
            specs = roads.road_specs(f2)
        revisit._NS_MEMO.clear()
        self.assertEqual({"z": hashlib.sha256(np.asarray(z, dtype=np.float64).tobytes()).hexdigest(),
                          "stores": sorted(got),
                          "specs": hashlib.sha256(json.dumps(specs, sort_keys=True, default=str).encode()).hexdigest()},
                         PAYLOAD)


if __name__ == "__main__":
    unittest.main()
