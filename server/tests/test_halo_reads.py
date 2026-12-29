"""The cells round a cell read for its road facts (2026-11-11, a cold first block's halo of decoded cells): only the
neighbours a fact can depend on are read (neighbours_hook's want), and nothing is read where the answer is known
without them: a lane flow with no counted road, a road's home cell told by the eight cells' names, the cells a road
reaching out of the cell does not reach. The answers stay what reading all eight gave."""
import itertools
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gradesep  # noqa: E402
import lanegraph  # noqa: E402
import mapcells  # noqa: E402
import roads  # noqa: E402
from test_roads import LAT, LON, M_LON, features, rules  # noqa: E402

KEY = mapcells.cell_of(LAT, LON)
EAST = mapcells.CellKey(KEY.z, KEY.x + 1, KEY.y)


class Md:
    """MapData's cell() for neighbours_hook: `layers` {key: Features} (an empty layer elsewhere); every cell() asked is
    in `asked`."""

    def __init__(self, layers=None):
        self.layers, self.asked = dict(layers or {}), []

    def cell(self, key, layers=(), kind="demand"):
        self.asked.append(key)
        f = self.layers.get(key)
        if f is None:
            f = self.layers[key] = features([], [])
        f.__dict__.setdefault("_bnge_cell", (str(key), "roads", ()))
        return SimpleNamespace(layers={"roads": f})


_IDS = itertools.count()


def hooked(f, md, key=KEY):
    """f as cell key's roads layer with md's neighbours (a cell id of its own: roads._FACTS_MEM keeps facts by it)."""
    f.__dict__.update(_bnge_cell=(str(key), "roads", f"t{next(_IDS)}"),
                      _bnge_neighbours=gradesep.neighbours_hook(md, key))
    return f


def east_edge():
    return (KEY.bounds()[2] - LON) * M_LON


class HookWantTest(unittest.TestCase):
    def test_only_the_wanted_cells_are_read_and_the_rest_later(self):
        md = Md()
        hook = gradesep.neighbours_hook(md, KEY)
        got = hook({str(EAST)})
        self.assertEqual(md.asked, [EAST])
        self.assertEqual(sum(f is not None for f in got), 1)
        md.asked.clear()
        self.assertEqual(sum(f is not None for f in hook()), 8)
        self.assertEqual(len(md.asked), 7, "the east cell kept, not asked again")
        md.asked.clear()
        hook({str(EAST)})
        hook()
        self.assertEqual(md.asked, [])

    def test_names_are_the_eight_keys(self):
        hook = gradesep.neighbours_hook(Md(), KEY)
        self.assertEqual(hook.names, [str(k) for k in gradesep._neighbour_keys(KEY)])


class LaneFlowReadsTest(unittest.TestCase):
    def layer(self, oneway):
        f = features([[(-300, 0), (0, 0)], [(0, 0), (300, 0)]], ["motorway"] * 2, ids=["r0", "r1"])
        if oneway:
            f.rules["oneway"] = rules([(0, 1.0), (1, 1.0)], "float")
        return f

    def test_no_counted_road_reads_no_neighbour(self):
        md = Md()
        f = hooked(self.layer(oneway=False), md)
        self.assertEqual(roads.lane_flow(f), [None, None])
        self.assertEqual(md.asked, [])

    def test_counted_roads_read_the_eight(self):
        md = Md()
        f = hooked(self.layer(oneway=True), md)
        roads.lane_flow(f)
        self.assertEqual(len(md.asked), 8)

    def test_road_specs_without_a_counted_road_read_no_neighbour(self):
        md = Md()
        # (no regional class either: regional_unpaved reads the eight round a cell with one)
        f = hooked(features([[(-300, 0), (300, 0)], [(0, -300), (0, 300)]], ["secondary", "tertiary"]), md)
        plain = features([[(-300, 0), (300, 0)], [(0, -300), (0, 300)]], ["secondary", "tertiary"])
        self.assertEqual(roads.road_specs(f), roads.road_specs(plain))
        self.assertEqual(md.asked, [])

    def test_only_a_counted_roads_home_cell_is_read(self):
        # a one-way motorway starting in the east cell (its home) and an uncounted road starting there too
        e = east_edge()
        lines = [[(e + 200, 10), (e - 300, 10)], [(e + 200, -10), (e - 300, -10)]]
        md = Md()
        f = hooked(features(lines, ["motorway", "residential"], ids=["m", "r"]), md)
        f.rules["oneway"] = rules([(0, 1.0)], "float")
        east = features(lines, ["motorway", "residential"], ids=["m", "r"])
        east.rules["oneway"] = rules([(0, 1.0)], "float")
        md.layers[EAST] = hooked(east, md, EAST)
        roads.lane_flow(f)
        self.assertIn(EAST, md.asked)
        md2 = Md()
        f2 = hooked(features(lines, ["residential", "residential"], ids=["m", "r"]), md2)
        self.assertEqual(roads.lane_flow(f2), [None, None])
        self.assertEqual(md2.asked, [], "no counted road: neither the eight nor a home cell read")


class HomeLanesTest(unittest.TestCase):
    """Revamped roads: a road's copies in several cells without a lane count take the one mapped in its home cell."""

    def pair(self, cls, here, home, link=False):
        # one road from the east cell (its home) into KEY's, `here` / `home` lanes tagged on its copies
        e = east_edge()
        line = [[(e + 200, 10), (e - 300, 10)]]
        md = Md()
        sub = [(0, "link")] if link else ()
        f, east = (features(line, [cls], ids=["a"], subclasses=sub) for _ in range(2))
        for g, n in ((f, here), (east, home)):
            g.rules["oneway"] = rules([(0, 1.0)], "float")
            g.attrs["osm_lanes"] = np.array([n])
        md.layers[EAST] = hooked(east, md, EAST)
        self.md = md
        return hooked(f, md), east

    def test_a_copy_takes_its_home_cells_count(self):
        for cls, here in (("motorway", np.nan), ("primary", np.nan)):
            with self.subTest(cls=cls, here=here), mock.patch.object(lanegraph, "MODE", "surface"):
                f, east = self.pair(cls, here, 3.0)
                got, home = roads.road_specs(f)[0], roads.road_specs(east)[0]
                self.assertEqual((got.lanes, got.width), (3, home.width))

    def test_the_home_copy_takes_the_count_of_a_cell_the_road_runs_into(self):
        # (its OSM way lies in the next cell alone: a two-lane ramp's bridge was one lane wide, GitHub #1744)
        with mock.patch.object(lanegraph, "MODE", "surface"):
            f, east = self.pair("motorway", 2.0, np.nan)
            self.md.layers[KEY] = f
            here, home = roads.road_specs(f)[0], roads.road_specs(east)[0]
            self.assertEqual((home.lanes, home.width), (2, here.width))

    def test_a_road_in_one_cell_reads_no_other(self):
        md = Md()
        f = hooked(features([[(0, 0), (50, 0)]], ["motorway"]), md)
        with mock.patch.object(lanegraph, "MODE", "surface"):
            roads._home_lanes(f, ["motorway"], np.array([np.nan]))
        self.assertEqual(md.asked, [])

    def test_a_width_taken_out_leaves_every_copy_one_width(self):
        # (a one-way motorway ramp mapped 31 m wide with 4 lanes: that width is taken out in every cell, by the home copy's
        # lanes, so each is drawn by those lanes: with none of its own a copy was its class's width beside the 4 lanes')
        nan = np.nan
        for mode in ("off", "surface"):
            for here, home, want in ((nan, 4.0, 4), (2.0, 4.0, 4), (4.0, 4.0, 4), (4.0, nan, 4)):
                for wide in (31.0, 25.0):
                    with self.subTest(mode=mode, here=here, home=home, wide=wide), \
                            mock.patch.object(lanegraph, "MODE", mode):
                        f, east = self.pair("motorway", here, home, link=True)
                        for layer in (f, east):
                            layer.attrs["osm_width"] = np.array([wide])
                        self.md.layers[KEY] = f
                        off = [bool(roads._width_off(x)[0]) for x in (f, east)]
                        a, b = roads.road_specs(f)[0], roads.road_specs(east)[0]
                        self.assertEqual(off[0], off[1])
                        if home == 4.0:
                            self.assertEqual(off[0], wide == 31.0)
                        self.assertEqual(a.width, b.width)
                        if off[0]:
                            self.assertEqual((a.lanes, b.lanes), (want, want))
                            self.assertLess(a.width, 25.0)

    def test_a_width_taken_out_by_the_lanes_of_one_way_alone(self):
        # (home: lanes:forward=2 and no lanes tag, nothing in the next cell: two lanes in both)
        import railtags
        for mode in ("off", "surface"):
            with self.subTest(mode=mode), mock.patch.object(lanegraph, "MODE", mode):
                f, east = self.pair("motorway", np.nan, np.nan, link=True)
                for layer in (f, east):
                    layer.attrs["osm_width"] = np.array([31.0])
                east.attrs[railtags.lane_attr("lanes:forward")] = np.array(["2"], object)
                self.md.layers[KEY] = f
                a, b = roads.road_specs(f)[0], roads.road_specs(east)[0]
                self.assertEqual((a.lanes, a.width), (b.lanes, b.width))
                self.assertEqual(a.lanes, 2)

    def test_others_keep_their_own(self):
        nan = np.nan        # (no count at home: the one here stays; off, and a small road: as before)
        for mode, cls, here, home, want in (("surface", "primary", 4.0, nan, 4), ("surface", "primary", 4.0, 3.0, 4),
                                            ("off", "primary", nan, 3.0, None),
                                            ("surface", "residential", nan, 3.0, None)):
            with self.subTest(mode=mode, cls=cls), mock.patch.object(lanegraph, "MODE", mode):
                f, _east = self.pair(cls, here, home)
                n = roads._spec_inputs(f)["cols"]["osm_lanes"][0]
                self.assertEqual(None if np.isnan(n) else int(n), want)


class GradesepManyReadsTest(unittest.TestCase):
    def test_home_far_reads_nothing(self):
        md = Md()
        f = hooked(features([[(0, 0), (50, 0)]], ["residential"]), md)
        hook = f.__dict__["_bnge_neighbours"]
        self.assertFalse(roads._home_far(f, hook, str(EAST)))
        self.assertTrue(roads._home_far(f, hook, str(mapcells.CellKey(KEY.z, KEY.x + 2, KEY.y))))
        self.assertEqual(md.asked, [])

    def test_only_the_cells_a_road_reaches_are_read_and_their_spans_taken(self):
        e = east_edge()
        line = [[(e - 300.0, 0.0), (e + 300.0, 0.0)]]       # (home here, ends in the cell east of it)
        east = features(line, ["trunk"], ids=["ca1"])
        east.__dict__["_bnge_gradesep"] = lambda f: {0: [(0.6, 0.62, "bridge")]}
        md = Md({EAST: east})
        f = hooked(features(line, ["trunk"], ids=["ca1"]), md)
        f.__dict__["_bnge_gradesep"] = lambda f: {}
        self.assertEqual(roads._gradesep_many(f, [0]), {0: [(0.6, 0.62, "bridge")]})
        self.assertEqual(md.asked, [EAST])


if __name__ == "__main__":
    unittest.main()
