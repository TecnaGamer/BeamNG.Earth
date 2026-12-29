"""The lidar's bridge heights hang on what they are measured along, not on which release measured them: an old local
file or a CIP build's gives what a fresh measurement gives, or is made again (GitHub #1768, #1785)."""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast  # noqa: E402
import mapcells  # noqa: E402
import mapgeom  # noqa: E402
import roads  # noqa: E402
import roadz  # noqa: E402
from test_mapped_ranges import _place  # noqa: E402


def _old_widths(feats, idx):
    """The bridges' widths as a release with 4.0 m motorway lanes drew and measured them."""
    with mock.patch.dict(roads.LANE_W, motorway=4.0), mock.patch.object(roads, "_ROAD_RULES", {}):
        return [roads._structure_width(feats, i) for i in idx]


class Map:
    """A MapData with one cell's roads and its OpenStreetMap tags."""

    def __init__(self, feats, tags=None):
        self.feats, self.tags = feats, tags or {}

    def cell(self, key, layers=(), kind=""):
        return types.SimpleNamespace(layers={"roads": self.feats if key == self.key else None})

    def _osm_read(self, key, kind):
        return self.tags, [], None, "test"


@unittest.skipUnless(fast.AVAILABLE, "no earthfast binary for this platform (tools/build_native.py)")
class MeasuredWidthTest(unittest.TestCase):
    def test_a_motorway_is_measured_along_its_old_width(self):
        """The same bits as the files on disk, whatever is drawn."""
        old = _old_widths(_place(300.0, deg=90.0), (0, 1))
        f = _place(300.0, deg=90.0)
        sk, sw = roads.structure_widths_measured(f, [0, 1])
        self.assertEqual([float(v) for v in sw], old)
        self.assertEqual(sk.tolist(), [2, 2])
        self.assertLess(roads._structure_width(f, 0), old[0])       # (drawn narrower)

    def test_other_classes_are_measured_as_drawn(self):
        f = _place(300.0, deg=90.0, under="secondary")
        self.assertEqual(float(roads.structure_widths_measured(f, [1])[1][1]), roads._structure_width(f, 1))

    def test_ranges_that_hang_on_a_motorway_s_width_are_told(self):
        self.assertTrue(roads.measured_ranges_kept(_place(300.0, deg=90.0)))        # (a crossing well inside)
        self.assertFalse(roads.measured_ranges_kept(_place(352.0)))     # (the bridge lengthened over the motorway)


@unittest.skipUnless(fast.AVAILABLE, "no earthfast binary for this platform (tools/build_native.py)")
class OldFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.measured = 0

    def provider(self, feats, tags=None):
        ring = feats.lonlat
        md = Map(feats, tags)
        rz = roadz.RoadZ(self.tmp.name, None, md)
        md.key = self.key = mapcells.cell_of(float(ring[0, 1]), float(ring[:2, 0].mean()))

        def lidar(key, cdn_only=False, inputs=None):
            """The measuring: heights that tell every width and every end it was measured along."""
            self.measured += 1
            got = roadz.Lines.build([(ring, np.full(len(ring), half), 1, "", "") for ring, half in rz._bridges(key)],
                                    corrected=True)
            got.gaps = []
            return got
        rz._lidar = lidar
        return rz

    def old_file(self, make):
        """The file a release with 4.0 m lanes left of the roads make() (no digest in it)."""
        with mock.patch.dict(roads.LANE_W, motorway=4.0), mock.patch.object(roads, "_ROAD_RULES", {}):
            rz = self.provider(make())
            got = rz._lidar(self.key)
        p = rz._path("lidar", self.key)
        got.save(p)
        with open(p + ".gaps.json", "w", encoding="utf-8") as fh:
            fh.write("[]")
        self.measured = 0
        self.assertGreater(len(got), 0)
        return p

    def fresh(self, make, tags=None):
        with tempfile.TemporaryDirectory() as d:
            keep, self.tmp.name = self.tmp.name, d
            try:
                got = self.provider(make(), tags).lines("lidar", self.key)
            finally:
                self.tmp.name = keep
        self.measured = 0
        return got

    def same(self, a, b):
        for k in ("lonlat", "z", "off", "level"):
            np.testing.assert_array_equal(getattr(a, k), getattr(b, k))

    def test_an_old_file_is_a_fresh_measurement(self):
        make = lambda: _place(300.0, deg=90.0)      # noqa: E731
        want = self.fresh(make)
        p = self.old_file(make)
        self.same(self.provider(make()).lines("lidar", self.key), want)
        self.assertEqual(self.measured, 0)                          # (kept)
        self.assertIsNotNone(roadz.Lines.load(p).inputs)            # (and told apart from now on)

    def test_an_old_file_along_other_ends_is_made_again(self):
        make = lambda: _place(352.0)                # noqa: E731
        want = self.fresh(make)
        self.old_file(make)
        self.same(self.provider(make()).lines("lidar", self.key), want)
        self.assertEqual(self.measured, 1)
        self.same(self.provider(make()).lines("lidar", self.key), want)
        self.assertEqual(self.measured, 1)                          # (once)

    def lanes(self, n):
        f = _place(300.0, deg=90.0)
        f.attrs["osm_lanes"] = np.array([float(n), np.nan])
        return f

    def test_another_lane_count_is_measured_again(self):
        self.provider(self.lanes(2)).lines("lidar", self.key)
        self.assertEqual(self.measured, 1)
        self.provider(self.lanes(2)).lines("lidar", self.key)
        self.assertEqual(self.measured, 1)
        want = self.fresh(lambda: self.lanes(4))
        self.same(self.provider(self.lanes(4)).lines("lidar", self.key), want)
        self.assertEqual(self.measured, 1)

    def test_an_old_file_of_a_merged_road_is_made_again(self):
        """Its main way (1) is not in the cell, another of its ways (2) has a count: the old release drew the class's."""
        def make():
            f = self.lanes(4)
            f.attrs["src_record"] = np.array(["w1@1", "w9@1"], object)
            f.rules["src_ways"] = mapgeom.rule_table([(0, "w1@1", (0.0, 0.6)), (0, "w2@1", (0.6, 1.0))], "text")
            return f
        for tags, again in (({2: {"lanes": 4}, 9: {}}, 1), ({1: {"lanes": 4}, 2: {"lanes": 4}, 9: {}}, 0)):
            with self.subTest(tags=tags):
                self.old_file(lambda: self.lanes(4))
                self.provider(make(), tags).lines("lidar", self.key)
                self.assertEqual(self.measured, again)

    def test_the_map_read_short_drops_no_file(self):
        import revisit
        make = lambda: _place(352.0)                # noqa: E731
        p = self.old_file(make)
        rz = self.provider(make())
        cell = rz.md.cell

        def short(*a, **k):
            revisit.fault()
            return cell(*a, **k)
        rz.md.cell = short
        rz.lines("lidar", self.key)
        self.assertEqual(self.measured, 0)
        self.assertTrue(os.path.exists(p))


@unittest.skipUnless(getattr(fast._ef, "VERSION", 0) >= 726, "the native module of the joined lanes (726) is not built")
class NativeTest(unittest.TestCase):
    def test_the_module_s_lane_is_the_drawn_one(self):
        fast.road_api()
        self.assertEqual(fast.ROAD_ABIS["AUTOBAHN_LANE_M"], roads.LANE_W["motorway"])
        self.assertEqual(fast._ef.AUTOBAHN_LANE_M, roads.LANE_W["motorway"])


if __name__ == "__main__":
    unittest.main()
