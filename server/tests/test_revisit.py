"""The revisit cache (revisit.py): a tile's files kept and written back under another session's names; builds that
read something missing are not kept."""
import json
import os
import sys
import tempfile
import shutil
from contextlib import ExitStack
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import netfetch  # noqa: E402
import revisit  # noqa: E402
import revisitpack  # noqa: E402


class RevisitTest(unittest.TestCase):
    def test_mapped_pole_modes_use_separate_road_cache_entries(self):
        from pathlib import Path
        self.assertTrue({"furniture.py", "mappedpoles.py"}.issubset(revisit.source_closure(str(Path(__file__).parents[1]))))
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"BNE_MAPPED_POLES": "on"}), mock.patch.object(revisit, "_code", []):
                key = revisit.key("roadsg", "same place")
                self.assertTrue(revisit.store(d, "roadsg", key, {"fixture": b"guessed"}))
            with mock.patch.dict(os.environ, {"BNE_MAPPED_POLES": "only"}), mock.patch.object(revisit, "_code", []):
                self.assertNotEqual(revisit.key("roadsg", "same place"), key)
                self.assertIsNone(revisit.load(d, "roadsg", revisit.key("roadsg", "same place")))
                self.assertEqual(revisit.load(d, "roadsg", key)[0]["fixture"], b"guessed")

    def test_enabling_mapped_footpaths_does_not_reuse_old_meshes_or_terrain(self):
        kinds = ("roads", "roadsg", "rskin", "block", "basephoto", "far")
        with tempfile.TemporaryDirectory() as d, ExitStack() as cleanup:
            cleanup.callback(revisitpack.reset)
            with mock.patch.dict(os.environ, {"BNE_MAPPED_FOOTPATHS": "off"}), mock.patch.object(revisit, "_code", []):
                keys = {kind: revisit.key(kind, "same place") for kind in kinds}
                for kind, key in keys.items():
                    self.assertTrue(revisit.store(d, kind, key, {"fixture": b"old"}))
            with mock.patch.dict(os.environ, {"BNE_MAPPED_FOOTPATHS": "on"}), mock.patch.object(revisit, "_code", []):
                for kind, key in keys.items():
                    self.assertEqual(revisit.load(d, kind, key)[0]["fixture"], b"old")
                    self.assertIsNone(revisit.load(d, kind, revisit.key(kind, "same place")))

    def test_sidewalk_rule_invalidates_warm_specs_with_drive_features_off(self):
        import drivefeat
        import roads
        from test_roads import features

        def cell():
            f = features([[(10, 60), (110, 60)]], ["residential"])
            f.attrs.update(osm_sidewalk=np.array(["both"], object),
                           osm_sidewalk_right=np.array(["separate"], object))
            f.__dict__["_bnge_cell"] = ("15/1/2", "roads", '{"overture":"pinned"}')
            return f

        with tempfile.TemporaryDirectory() as d, mock.patch.object(revisit, "CACHE_DIR", d), \
                mock.patch.object(revisit, "ON", True), mock.patch.object(drivefeat, "ENDS", False), \
                mock.patch.object(roads, "_FACTS_MEM", OrderedDict()):
            self.addCleanup(revisitpack.reset)
            old = roads.Spec(6., "paved", True, "residential", sides=(1, -1))
            f = cell()
            # Seed both the feature memo and the persisted facts under the previous rule version, with identical data.
            with mock.patch.object(roads, "SIDEWALK_SIDES_VERSION", roads.SIDEWALK_SIDES_VERSION - 1), \
                    mock.patch.object(roads, "_road_specs", return_value=[old]):
                self.assertEqual(roads.road_specs(f), [old])
            warm = roads.road_specs(f)
            self.assertEqual(warm[0].sides, (1,))
            roads._FACTS_MEM.clear()  # simulate another process reading the old and new persisted facts
            with mock.patch.object(roads, "_road_specs", side_effect=AssertionError("should read new facts")):
                persisted = roads.road_specs(cell())
            with tempfile.TemporaryDirectory() as cold_dir, mock.patch.object(revisit, "CACHE_DIR", cold_dir):
                roads._FACTS_MEM.clear()
                cold = roads.road_specs(cell())
            self.assertEqual(warm, persisted)
            self.assertEqual(warm, cold)

    def test_an_item_comes_back_and_names_swap(self):
        with tempfile.TemporaryDirectory() as d, ExitStack() as cleanup:
            cleanup.callback(revisitpack.reset)  # close pack handles before removing the directory on Windows
            text = json.dumps({"road": {"shape": "/temp/s1/road_3_1_-2.cdae"},
                               "bld": {"shape": "/temp/s1/bld_3_1_-2.cdae"}}, separators=(",", ":"))
            self.assertEqual(revisit.shapes_in(text, "/temp/s1"), ["bld_3_1_-2.cdae", "road_3_1_-2.cdae"])
            mine = [("/temp/s1/", "@V@/"), ("_3_1_-2", "_@A@_1_-2")]
            k = revisit.key("roads", 39.28, -76.56, 1, -2)
            self.assertTrue(revisit.store(d, "roads", k, {revisit.swap("roads_3_1_-2.json", mine):
                                                          revisit.swap(text, mine).encode(), "x.bin": b"mesh"},
                                          {"n": 5}))
            blobs, extra = revisit.load(d, "roads", k)
            self.assertEqual(extra, {"n": 5})
            self.assertEqual(blobs["x.bin"], b"mesh")
            back = [("@V@/", "/temp/s2/"), ("_@A@_1_-2", "_7_1_-2")]
            self.assertIn("roads_@A@_1_-2.json", blobs)
            self.assertEqual(revisit.swap("roads_@A@_1_-2.json", back), "roads_7_1_-2.json")
            tile = json.loads(revisit.swap(blobs["roads_@A@_1_-2.json"].decode(), back))
            self.assertEqual(tile["road"]["shape"], "/temp/s2/road_7_1_-2.cdae")
            self.assertIsNone(revisit.load(d, "roads", revisit.key("roads", 0, 0, 1, -2)))

    def test_failed_fetches_mark_builds_incomplete_but_missing_data_does_not(self):
        n = revisit.faults()
        netfetch.NotFound("404")                # (no data there: as it should be)
        netfetch.Deferred("dropped")
        self.assertEqual(revisit.faults(), n)
        netfetch.FetchFailed("timed out")
        self.assertEqual(revisit.faults(), n + 1)

    def test_a_cells_road_facts_are_shared(self):
        import roads
        from test_roads import features
        with tempfile.TemporaryDirectory() as d, ExitStack() as cleanup:
            cleanup.callback(revisitpack.reset)
            old = revisit.CACHE_DIR
            revisit.CACHE_DIR = d
            try:
                def cell():
                    f = features([[(0, 0), (100, 0)], [(0, 50), (100, 50)]], ["residential", "primary"])
                    f.__dict__["_bnge_cell"] = ("15/1/2", "roads", "v")
                    return f
                a = roads.road_specs(cell())
                ra = [roads.level_ranges(cell(), i) for i in range(2)]
                b_feats = cell()            # (another process: its own decoded cell)
                from unittest import mock
                with mock.patch.object(roads, "_road_specs", side_effect=AssertionError("made again")), \
                        mock.patch.object(roads, "_level_ranges_many", side_effect=AssertionError("made again")):
                    self.assertEqual(roads.road_specs(b_feats), a)
                    self.assertEqual([roads.level_ranges(b_feats, i) for i in range(2)], ra)
                key = roads._street_spec_key(None, None, False)      # (with the versions of the country rules that are on)
                self.assertEqual(b_feats.__dict__["_road_specs"][key], a)
                self.assertEqual([roads.level_ranges(b_feats, i) for i in range(2)], ra)
                self.assertEqual(b_feats.__dict__.get("_ranges_state"), "done")
            finally:
                revisit.CACHE_DIR = old

    def test_sidecar_lines_are_written_compacted_and_dropped(self):
        """store(where=...) appends one line to this process's sidecar; compact() folds older files into one, the
        last line per item, without the items whose zip is gone; a file written after `before` stays as it is."""
        import time
        with tempfile.TemporaryDirectory() as d, ExitStack() as cleanup:
            cleanup.callback(revisitpack.reset)
            sig = revisit.sig(sidewalks=True, md={"overture": "2026-09-23.1"})
            ks = [revisit.key("roads", 39.28, -76.56, i) for i in range(3)]
            for i, k in enumerate(ks):
                self.assertTrue(revisit.store(d, "roads", k, {"a": b"x"},
                                              where=revisit.where(39.28, -76.56, 39.28 + i * 0.01, -76.56, 39.29, -76.55,
                                                                  sig)))
            self.assertTrue(revisit.store(d, "far", revisit.key("far", 1), {"a": b"x"}))     # (no where: no line)
            wd = os.path.join(d, revisit.SUBDIR, revisit.WHERE_DIR)
            mine = os.listdir(wd)
            self.assertEqual(len(mine), 1)
            with open(os.path.join(wd, mine[0])) as f:
                rows = [revisit.parse_where(line) for line in f]
            self.assertEqual([r[3] for r in rows], ks)
            self.assertEqual(rows[0][:3], (revisit.code_key(), sig, "roads"))
            self.assertAlmostEqual(rows[2][6], 39.30)
            self.assertIsNone(revisit.parse_where("damaged\tline\n"))
            # an older run's file: two lines for one item (the last wins), one item whose zip is gone
            old = os.path.join(wd, "1_1.tsv")
            with open(os.path.join(wd, mine[0])) as f:
                lines = f.readlines()
            gone = revisit.key("roads", 0, 0, 9)
            with open(old, "w") as f:
                f.writelines(lines + [lines[0], lines[0].replace(ks[0], gone)])
            past = time.time() - 100
            os.utime(old, (past, past))
            self.assertEqual(revisit.compact(d, time.time() - 50), 3)
            self.assertTrue(revisit.COMPACTED.is_set())
            names = sorted(os.listdir(wd))
            self.assertIn(mine[0], names, "this process's own file stays")
            self.assertNotIn("1_1.tsv", names)
            comp = [n for n in names if n.startswith("c")]
            with open(os.path.join(wd, comp[0])) as f:
                kept = [revisit.parse_where(line)[3] for line in f]
            self.assertEqual(sorted(kept), sorted(ks), "the line whose zip is gone is dropped")

    def test_settings_signature(self):
        cur = {"sidewalks": True, "md": {"overture": "2026-09-23.1"}, "tone": 1.0}
        s = revisit.sig(sidewalks=True, md={"overture": "2026-09-23.1"})
        self.assertTrue(revisit.sig_current(s, cur))
        self.assertFalse(revisit.sig_current(s, dict(cur, sidewalks=False)), "a setting changed")
        self.assertFalse(revisit.sig_current(revisit.sig(lanes=1), cur), "a setting the server does not name")
        self.assertTrue(revisit.sig_current("", cur))
        self.assertEqual(revisit.sig(b=1, a=2), revisit.sig(a=2, b=1))

    def test_sidecar_descriptor_is_closed_on_success_and_write_error(self):
        from unittest import mock
        real_open = os.open
        opened = []

        def record_open(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            opened.append(fd)
            return fd

        with tempfile.TemporaryDirectory() as d:
            wh = revisit.where(39.28, -76.56, 39.28, -76.56, 39.29, -76.55, "")
            with mock.patch.object(revisit.os, "open", side_effect=record_open):
                revisit._note(d, "roads", "first", wh)
                self.assertEqual(len(opened), 1)
                with self.assertRaises(OSError):
                    os.fstat(opened[-1])
                with mock.patch.object(revisit.os, "write", side_effect=OSError("disk write failed")):
                    revisit._note(d, "roads", "failed", wh)
                self.assertEqual(len(opened), 2)
                with self.assertRaises(OSError):
                    os.fstat(opened[-1])
            wd = os.path.join(d, revisit.SUBDIR, revisit.WHERE_DIR)
            with open(os.path.join(wd, os.listdir(wd)[0]), encoding="utf-8") as f:
                self.assertEqual([revisit.parse_where(line)[3] for line in f], ["first"])

    def test_concurrent_sidecar_appends_keep_every_row(self):
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as d:
            wh = revisit.where(39.28, -76.56, 39.28, -76.56, 39.29, -76.55, "")
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda i: revisit._note(d, "roads", str(i), wh), range(100)))
            wd = os.path.join(d, revisit.SUBDIR, revisit.WHERE_DIR)
            with open(os.path.join(wd, os.listdir(wd)[0]), encoding="utf-8") as f:
                rows = [revisit.parse_where(line) for line in f]
            self.assertEqual(len(rows), 100)
            self.assertTrue(all(r is not None for r in rows))
            self.assertEqual({r[3] for r in rows}, {str(i) for i in range(100)})

    def test_sidecar_reopens_after_cache_directory_is_replaced(self):
        wh = revisit.where(39, -76, 39, -76, 40, -75, "")
        with tempfile.TemporaryDirectory() as d:
            revisit._note(d, "roads", "first", wh)
            wd = os.path.join(d, revisit.SUBDIR, revisit.WHERE_DIR)
            shutil.rmtree(wd)                 # Windows must not retain an open handle here.
            revisit._note(d, "roads", "second", wh)
            names = os.listdir(wd)            # Unix must not keep writing the removed inode.
            self.assertEqual(len(names), 1)
            with open(os.path.join(wd, names[0])) as f:
                self.assertEqual([revisit.parse_where(line)[3] for line in f], ["second"])

    def test_sidecar_closes_handle_after_write_failure(self):
        wh = revisit.where(39, -76, 39, -76, 40, -75, "")
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(revisit.os, "write", side_effect=OSError("full disk")), \
                    mock.patch.object(revisit.os, "close", wraps=os.close) as close:
                revisit._note(d, "roads", "failed", wh)
                close.assert_called_once()
                with self.assertRaises(OSError):
                    os.fstat(close.call_args.args[0])
            revisit._note(d, "roads", "recovered", wh)
            wd = os.path.join(d, revisit.SUBDIR, revisit.WHERE_DIR)
            with open(os.path.join(wd, os.listdir(wd)[0])) as f:
                self.assertEqual([revisit.parse_where(line)[3] for line in f], ["recovered"])

    def test_concurrent_sidecar_appends_remain_complete(self):
        wh = revisit.where(39, -76, 39, -76, 40, -75, "")
        with tempfile.TemporaryDirectory() as d:
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda k: revisit._note(d, "roads", str(k), wh), range(200)))
            wd = os.path.join(d, revisit.SUBDIR, revisit.WHERE_DIR)
            with open(os.path.join(wd, os.listdir(wd)[0])) as f:
                rows = [revisit.parse_where(line) for line in f]
            self.assertEqual(len(rows), 200)
            self.assertNotIn(None, rows)
            self.assertEqual({r[3] for r in rows}, {str(k) for k in range(200)})

    def test_the_key_holds_the_code(self):
        self.assertEqual(revisit.key("roads", 1, 2), revisit.key("roads", 1, 2))
        self.assertNotEqual(revisit.key("roads", 1, 2), revisit.key("roads", 1, 3))
        self.assertEqual(len(revisit.code_key()), 16)

    def test_format_keys_survive_code_changes(self):
        """Road plans and cell facts (the user, 2026-11-02): keyed by their format number, not the code, so an update
        keeps them; another format number or build switch is another key; the map's cache view counts their sidecar
        rows as current."""
        from unittest import mock
        import plancache
        k = revisit.format_key("plans", "1.1", (14, 1, 2))
        with mock.patch.object(revisit, "_code", ["another-code-key"]):
            self.assertEqual(revisit.format_key("plans", "1.1", (14, 1, 2)), k, "the code changed: the same key")
            self.assertNotEqual(revisit.key("plans", (14, 1, 2)), revisit.format_key("plans", "1.1", (14, 1, 2)))
        self.assertNotEqual(revisit.format_key("plans", "2.1", (14, 1, 2)), k, "another format")
        with mock.patch.object(revisit, "_switches", ["other-switches"]):
            self.assertNotEqual(revisit.format_key("plans", "1.1", (14, 1, 2)), k, "other BNE_* switches")
        codes = revisit.current_codes()
        self.assertIn(revisit.code_key(), codes)
        self.assertIn(revisit.format_marker("plans", plancache.plans_format()), codes)


class FrameKeyTest(unittest.TestCase):
    """An item built in an anchor's frame is keyed by that frame exactly (revisit.frame_parts). MeshDrive64Test l2_bad
    in the gates (2026-11-07 to 11-26): the drive's rebase anchor, the car's spot, lands a few 1e-7 degrees from the
    last run's; keyed by the origin rounded to 7 decimals, the far tiles kept by a run whose anchor was under 5e-8
    degrees away came back, one height quantum off the block at random vertices."""

    LAT, LON = 36.5974164, -118.2331246

    def test_nearby_frames_build_other_far_tiles_and_have_other_keys(self):
        import types
        import numpy as np
        import blockworker
        import farfield as ff
        import geodesy

        class Dem:
            def sample(self, lat, lon, zoom, progress=None):
                return 2900 + 300 * np.sin(lat * 90) * np.cos(lon * 70)

        lay = ff.Layout(64, 1024, mesh=True)
        tile = ff.Tile(lay.exact_level, 1, 2)
        a, b = (self.LAT + 2e-8, self.LON), (self.LAT - 2e-8, self.LON)     # (~4 mm apart, one 7-decimal value)
        self.assertEqual(round(a[0], 7), round(b[0], 7))
        grids = [ff.build_tile(geodesy.EnuFrame(*f), Dem(), tile, 17, 1 / 64, with_sink=True, layout=lay).grid
                 for f in (a, b)]
        self.assertTrue((grids[0] != grids[1]).any())       # (another frame: other quantised heights)
        saved = blockworker._s
        blockworker._s = types.SimpleNamespace(md=None, sea=None, airports=None)
        try:
            keys = [blockworker._far_key(*f, tile, 17, 1 / 64, None, True, lay) for f in (a, b)]
        finally:
            blockworker._s = saved
        self.assertNotEqual(revisit.key("far", *keys[0]), revisit.key("far", *keys[1]))    # (one key before)

    def test_snapped_anchors_keep_their_keys(self):
        """The mod's anchors (geodesy.snapAnchor: 6 decimals) are keyed as with the 7-decimal rounding of before."""
        for lat, lon in ((36.58, -118.24), (39.28, -76.56), (-33.87, 151.2), (0.0, -0.0), (84.99, 179.68)):
            self.assertEqual(repr(revisit.frame_parts(lat, lon)), repr((round(lat, 7), round(lon, 7))))


def _fresh_ns():
    """A new process's namespace (tq557 D3 S7): the memo of revisit.namespace() forgotten."""
    getattr(revisit, "_NS_MEMO", {}).clear()


class NamespaceKeyTest(unittest.TestCase):
    """tq557 D3 S7 (T2): with the decision archive off on a cache that never had it on, every key is the one of before
    (goldens taken on db446ba51 with the code key and switches fixed) but for tq557 iso-F's salt (PRE_ISO: those
    goldens, never today's); with it on, or on a cache that had it on, the keys are other ones."""
    # db446ba51 .. e65e78b81's keys (before tq557 iso-F's salt): never one of today's
    PRE_ISO = {
        ("key", "cellfacts", "a", (1, 2)): "cec3c5d845c089674f86c3d40737534b254e6098",
        ("key", "roads", 1.5, 2.5, "x"): "b45f1aef8fc9b36a1e14226988b9cb2b580e10ae",
        ("format_key", "cellfacts", 35, "specs", ("14/1/2", "roads", "{}"), (True, False)):
            "172f385cc4ac43c9960a49004d3c8c6d18a29612",
        ("format_key", "plans", 7, "sig", (14, 1, 2)): "0e17b453a366199ddf29362dbfa8d0361bd5f0dd",
    }
    # tq557 iso-F (revisit.ISO_EPOCH 1): the archive-off keys of a cache that never had it on, salted
    GOLDEN = {
        ("key", "cellfacts", "a", (1, 2)): "e3c4c1a44b963402ca7c5a4d49abd3cf7a3103a0",
        ("key", "roads", 1.5, 2.5, "x"): "022f4fff58d84ea7527be8259d42e517cfb518c6",
        ("format_key", "cellfacts", 35, "specs", ("14/1/2", "roads", "{}"), (True, False)):
            "173b117dab32c3a336abde1fa9ad8453ccbde2f8",
        ("format_key", "plans", 7, "sig", (14, 1, 2)): "3ea8364dcaf2224723d6643a1f3cde6e102337ab",
    }

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for p in (mock.patch.object(revisit, "code_key", lambda: "c0de0c0de0c0de00"),
                  mock.patch.object(revisit, "SIM_BUMP", ""),
                  mock.patch.object(revisit, "_switches", ["5w5w5w5w5w5w5w5w"]),
                  mock.patch.object(revisit, "CACHE_DIR", self.dir)):
            p.start()
            self.addCleanup(p.stop)
        env = {k: v for k, v in os.environ.items() if k not in ("BNGE_DECISIONS", "BNGE_DEC_NS")}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        _fresh_ns()
        self.addCleanup(_fresh_ns)

    def keys(self):
        return {g: getattr(revisit, g[0])(*g[1:]) for g in self.GOLDEN}

    def test_namespace_off_keys_golden(self):
        self.assertEqual(self.keys(), self.GOLDEN, "archive off, never on: the keys of before, salted (iso-F)")
        self.assertTrue(all(self.GOLDEN[g] != self.PRE_ISO[g] for g in self.GOLDEN), "no key of before the salt")
        os.environ["BNGE_DECISIONS"] = "on"
        _fresh_ns()
        on = self.keys()
        self.assertTrue(all(on[g] != self.GOLDEN[g] for g in self.GOLDEN), "archive on: a namespace of its own")
        os.environ["BNGE_DECISIONS"] = "off"
        os.makedirs(os.path.join(self.dir, "decisions"))
        _fresh_ns()
        seen = self.keys()
        self.assertTrue(all(seen[g] != self.GOLDEN[g] and seen[g] != on[g] for g in self.GOLDEN),
                        "off on a cache that had it on: neither the old keys nor the on run's")

    def test_exported_namespace_wins(self):
        """earthd decides it once a run (BNGE_DEC_NS): a worker takes it, whatever its own environment says."""
        os.environ["BNGE_DECISIONS"] = "on"
        _fresh_ns()
        on = revisit.namespace()
        os.environ.pop("BNGE_DECISIONS")
        os.environ["BNGE_DEC_NS"] = revisit.namespace_value(on)
        _fresh_ns()
        self.assertEqual(revisit.namespace(), on)
        os.environ["BNGE_DEC_NS"] = revisit.namespace_value(())
        os.environ["BNGE_DECISIONS"] = "on"
        _fresh_ns()
        self.assertEqual(revisit.namespace(), ())


if __name__ == "__main__":
    unittest.main()
