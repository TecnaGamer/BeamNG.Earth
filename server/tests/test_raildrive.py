"""Rails a train can run on (BNE_RAIL_COLLIDE, "Solid railway rails"; native railmesh/drive.rs): a wheelset pushed down made
tracks over the solid triangles alone (tools/worldlab/wheelset.py), the switches' parts the mod sets, the road over a level
crossing, and what reaches the mod."""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
sys.path.append(os.path.join(HERE, "..", "..", "tools", "worldlab"))
import fast  # noqa: E402
import railways  # noqa: E402
import roads  # noqa: E402
import wheelset  # noqa: E402
from test_roads import FRAME, features  # noqa: E402

TOP = 0.58          # m from the bed to the rails' top


def flat(xy):
    return np.full(len(xy), 10.0)


def hill(xy):
    return 10.0 + 0.02 * np.asarray(xy)[:, 1]


def cross_slope(xy):
    return 10.0 + 0.03 * np.asarray(xy)[:, 1]


class Solids(wheelset.Solids):
    """The solid triangles, and the ground as a wheel meets it too."""

    def __init__(self, P, T, ground):
        self.ground = ground
        super().__init__(P, T)

    def top(self, q, below):
        z = self.ground(q)
        return np.maximum(super().top(q, below), np.where(z < below, z, -np.inf))


def curve(x0, y0, radius, length, step=5.0, heading=0.0):
    a = np.arange(0.0, length + step / 2, step) / radius
    x, y = radius * np.sin(a), radius * (1 - np.cos(a))
    c, s = np.cos(heading), np.sin(heading)
    return list(zip((x0 + c * x - s * y).tolist(), (y0 + s * x + c * y).tolist()))


def station_crossing(gauge_solid):
    """The up-facing triangles of a station's footway over two tracks, 100 m up the y axis, the second aslant."""
    import busstationmesh
    import railcrossings
    path = np.array([(0.0, -10.0), (0.0, 15.0)])
    tracks = [("a", np.array([(-50.0, 0.0), (50.0, 0.0)])), ("b", np.array([(-50.0, -20.0), (50.0, 30.0)]))]
    link = types.SimpleNamespace(xy=path, width=2.0, crosses=[(0, 10.0), (1, 15.0)])
    m = busstationmesh._Mesh()
    with mock.patch.object(railways, "RAIL_COLLIDE", gauge_solid):
        railcrossings.add(m, None, None, types.SimpleNamespace(tracks=tracks), link, collide=True)
    return m.result((-60.0, -60.0, 60.0, 60.0), (0.0, 0.0, 0.0))


class Track:
    """A tile's solid rails as a train on one line meets them."""

    def __init__(self, lines, classes=None, ground=flat, tile=(0, 0), **kw):
        classes = classes or ["standard_gauge"] * len(lines)
        self.lines = [np.array(x, float) for x in lines]
        kinds = ["rail" if c in railways.DRAWN or c == "tram" else "road" for c in classes]
        feats = [features(lines, classes, subtypes=kinds, **kw)]
        self.ground = ground
        with mock.patch.object(railways, "RAIL_COLLIDE", True):
            self.mesh = railways.tile_mesh(FRAME, *tile, feats, ground)
            self.base = railways.collision_mesh(self.mesh)
        self.gates, routes = railways.gate_meshes(self.mesh)
        self.routes = routes or {"pieces": [], "junctions": [], "x": []}
        self.P = self.mesh[0] + np.array([*roads.tile_bbox(*tile)[:2], 0.0])
        self.origin = np.array(roads.tile_bbox(*tile)[:2])

    def solids(self, line=None):
        """What a train on the line has: its own rails of each switch, no panel; None: what a car has with no train there."""
        T = [self.base[1]]
        if line is None:
            T += [self.gates["railcolX"][1]] if "railcolX" in self.gates else []
            on = [all(self.routes["junctions"][j]["set"] == s for j, s in p) for p in self.routes["pieces"]]
        else:
            on = wheelset.on_route(self.routes, np.asarray(line) - self.origin)
        T += [self.gates[f"railcolS{k + 1}"][1] for k, s in enumerate(on) if s]
        return Solids(self.P, np.concatenate(T), self.ground)

    def run(self, n=0, start=6.0, length=None, gauge=1.435, back=False):
        line = railways._resample(self.lines[n], 1.0)
        inside = (line > self.origin + 1).all(1) & (line < self.origin + roads.TILE - 1).all(1)
        line = line[inside]
        if back:
            line = line[::-1]
        k = int(start)
        u = line[k + 3] - line[k]
        length = length or len(line) - k - 8.0
        z = self.ground(line[k:k + 1]) + TOP
        r = wheelset.run(self.solids(line), line[k:k + 1], (u / np.hypot(*u))[None], z, np.array([length]), gauge)
        seated = bool(r.pop("seated")[0])
        r = {name: v[~r["gone"][:, 0], 0] for name, v in r.items()}
        r["seated"], r["wide"] = seated, np.nan_to_num(np.abs(r["gauge"] - gauge))
        r["off"] = wheelset.distance(r["p"], line)
        return r


class StationCrossingTest(unittest.TestCase):
    def test_a_stations_footway_leaves_the_flanges_their_space(self):
        import busstationmesh
        with mock.patch.object(busstationmesh, "ground", lambda _f, _e, xy: np.full(len(xy), 10.0)):
            off, on = station_crossing(False), station_crossing(True)
        y = np.arange(-2.0, 7.0, 0.05)
        q = np.c_[np.full(len(y), 0.3), y]
        a = wheelset.Solids(off[0], off[1]).top(q, np.full(len(q), 13.0))
        b = wheelset.Solids(on[0], on[1]).top(q, np.full(len(q), 13.0))
        self.assertTrue((a > 10.3).all(), "rails not solid: the whole slab, as it was")
        # (0.3 m along the aslant track is 0.15 m up)
        between = (np.abs(y) < 0.66) | (np.abs(y - 5.15) < 0.66 / np.cos(np.arctan(0.5)))
        self.assertTrue((b[between] < 10.3).all(), "nothing between the rails")
        clear = (np.abs(y) > 0.75) & (np.abs(y - 5.0) > 1.4)
        np.testing.assert_allclose(b[clear], a[clear], atol=1e-6)

    def test_no_gate_stands_in_the_other_track(self):
        for apart in (4.0, 4.5, 5.0, 6.0):
            y = (100.0, 100.0 + apart)
            f = features([[(-50.0, v), (300.0, v)] for v in y] + [[(120.0, 0.0), (120.0, 250.0)]],
                         ["standard_gauge"] * 2 + ["secondary"], subtypes=["rail", "rail", "road"])
            rows = {}
            for on in (False, True):
                with mock.patch.object(railways, "RAIL_COLLIDE", on):
                    rows[on] = railways.crossing_props(FRAME, 0, 0, [f], flat)
            self.assertEqual(len(rows[False]), 2, "a double track is one crossing")
            self.assertTrue(all(abs(r[2] - v) >= 2.5 for r in rows[True] for v in y), apart)
            self.assertTrue(all(r in rows[False] for r in rows[True]))
            self.assertTrue(any(r[2] < y[0] for r in rows[True]) and any(r[2] > y[1] for r in rows[True]), "one on each approach")

    def test_a_gate_goes_past_a_track_that_has_none(self):
        """(an abandoned track beside the live one, or a light rail line: that approach was left without)"""
        for apart in (4.5, 6.0, 7.0, 8.0):
            for cls, state in (("standard_gauge", "abandoned"), ("light_rail", "light_rail")):
                y = (100.0, 100.0 + apart)
                f = features([[(-50.0, v), (300.0, v)] for v in y] + [[(120.0, 0.0), (120.0, 250.0)]],
                             ["standard_gauge", cls, "secondary"], subtypes=["rail", "rail", "road"])
                f.attrs["osm_railway"] = np.array(["rail", state, ""], dtype=object)
                rows = {}
                for on in (False, True):
                    with mock.patch.object(railways, "RAIL_COLLIDE", on), mock.patch.object(railways, "ABANDONED_ON", True):
                        rows[on] = railways.crossing_props(FRAME, 0, 0, [f], flat)
                self.assertEqual([r[0] for r in rows[True]], [r[0] for r in rows[False]], (apart, cls))
                self.assertEqual(len(rows[True]), 2)
                self.assertTrue(all(abs(r[2] - v) >= 2.45 for r in rows[True] for v in y), (apart, cls, rows[True]))
                self.assertTrue(rows[True][0][2] > y[0] and rows[True][1][2] < y[0] or
                                rows[True][1][2] > y[0] and rows[True][0][2] < y[0], "one on each approach")

    def rows(self, lines, classes, states=None, on=True):
        f = features(lines, classes, subtypes=["rail" if c in railways.DRAWN else "road" for c in classes])
        if states:
            f.attrs["osm_railway"] = np.array(states, dtype=object)
        with mock.patch.object(railways, "RAIL_COLLIDE", on), mock.patch.object(railways, "ABANDONED_ON", True):
            return railways.crossing_props(FRAME, 0, 0, [f], flat)

    def test_one_gate_each_side_whatever_lies_between(self):
        def track(y):
            return [(-50.0, y), (300.0, y)]
        road = [(120.0, 0.0), (120.0, 250.0)]
        for name, lines, classes, states in (
                ("abandoned between two", [track(100.0), track(104.5), track(109.0), road], [SG] * 3 + ["secondary"],
                 ["rail", "abandoned", "rail", ""]),
                ("the road in two ways", [track(100.0), track(104.5), [(120.0, 0.0), (120.0, 102.2)], [(120.0, 102.2), (120.0, 250.0)]],
                 [SG] * 2 + ["secondary"] * 2, None),
                ("beside one out of use", [track(100.0), track(104.5), road], [SG] * 2 + ["secondary"], ["rail", "disused", ""])):
            rows = self.rows(lines, classes, states)
            self.assertEqual([r[0] for r in rows], ["rrgate"] * 2, name)
            a, b = sorted(r[2] for r in rows)
            top = max(p[1] for x, c in zip(lines, classes) if c == SG for p in x)
            self.assertTrue(a <= 97.5 and b >= top + 2.4, (name, rows))

    def test_gates_at_a_skewed_crossing_stand_before_the_track(self):
        """(moved aside over their own track, a driver met them behind it)"""
        for cls in ("primary", "secondary", "residential"):
            for deg in range(30, 151, 5):
                for cut in (False, True):
                    u = np.array([np.cos(np.radians(deg)), np.sin(np.radians(deg))])
                    c = np.array([120.0, 120.0])
                    road = [tuple(c - 150 * u), tuple(c + 150 * u)]
                    ways = [[road[0], tuple(c + 9 * u)], [tuple(c + 9 * u), road[1]]] if cut else [road]
                    rows = self.rows([[(-150.0, 120.0), (400.0, 120.0)]] + ways, [SG] + [cls] * len(ways))
                    for r in rows:
                        # (a post's yaw is its right hand's: a driver towards it goes a quarter turn left of that)
                        a = np.radians(r[4] + 90.0)
                        way = np.array([np.cos(a), np.sin(a)])
                        self.assertLess((np.array(r[1:3]) - 0.9973 * c) @ np.array([0.0, 1.0]) * np.sign(way[1]), 0.0, (cls, deg, cut, r))

    def test_a_siding_that_ends_beside_the_road_costs_no_gate(self):
        for end in (113.0, 115.0, 117.0):
            tracks = [[(-50.0, 100.0), (300.0, 100.0)], [(-50.0, 104.5), (end, 104.5)]]
            rows = self.rows(tracks + [[(120.0, 0.0), (120.0, 250.0)]], [SG, SG, "secondary"])
            self.assertEqual([r[0] for r in rows], ["rrgate"] * 2, end)
            self.assertTrue(all(railways._line_gap(np.array(t) * 0.9973, r[1:3]) >= 2.2 for r in rows for t in tracks), rows)

    def test_a_gate_beside_a_road_cut_at_its_bend(self):
        for cut, bend in ((98.0, 16), (98.0, 25), (101.0, -16), (101.0, -25), (107.0, 30), (107.0, -30)):
            u = np.array([np.sin(np.radians(bend)), np.cos(np.radians(bend))])
            on = tuple(np.array([120.0, cut]) + 120 * u)
            for ways in ([[(120.0, 0.0), (120.0, cut)], [(120.0, cut), on]], [[(120.0, 0.0), (120.0, cut), (120.0, cut), on, on]]):
                rows = self.rows([[(-50.0, y), (300.0, y)] for y in (95.5, 100.0, 104.5)] + ways, [SG] * 3 + ["secondary"] * len(ways),
                                 ["abandoned", "rail", "abandoned"] + [""] * len(ways))
                self.assertEqual([r[0] for r in rows], ["rrgate"] * 2, (cut, bend, len(ways)))
                for r in rows:
                    self.assertGreaterEqual(min(railways._line_gap(np.array(w[:3]), r[1:3]) for w in ways), 3.9, (cut, bend, r))

    def test_a_moved_gate_stands_beside_the_road(self):
        """(a road that bends behind the tracks: it stood in the carriageway)"""
        for bend, y0 in ((b, y) for b in (-40, -25, -15, 15, 25, 40) for y in (105.0, 109.0)):
            u = np.array([np.sin(np.radians(bend)), np.cos(np.radians(bend))])
            road = [(120.0, 0.0), (120.0, y0), tuple(np.array([120.0, y0]) + 100 * u)]
            rows = self.rows([[(-50.0, y), (300.0, y)] for y in (100.0, 104.5, 109.0)] + [road], [SG] * 3 + ["secondary"],
                             ["rail", "abandoned", "abandoned", ""])
            self.assertEqual([r[0] for r in rows], ["rrgate"] * 2, bend)
            for r in rows:
                self.assertGreaterEqual(railways._line_gap(np.array(road), r[1:3]), 4.0, (bend, r))
                self.assertTrue(all(abs(r[2] - 0.9973 * y) >= 2.45 for y in (100.0, 104.5, 109.0)), (bend, r))    # (ENU metres)

    def linked(self, tracks, level, ground):
        """_linked_beds over tracks [(points, True: with a bed of its own)]: their beds."""
        rails = [(str(n), SG, "ground", railways._resample(np.array(xy, float), 2.0)) for n, (xy, _b) in enumerate(tracks)]
        beds = [((level if b else ground)(r[3]), None) for r, (_x, b) in zip(rails, tracks)]
        sure = [np.full(len(r[3]), b) for r, (_x, b) in zip(rails, tracks)]
        railways._linked_beds(rails, beds, sure, ground)
        return [z for z, _g in beds], [bool(s.all()) for s in sure]

    def test_a_short_track_lies_at_its_tracks_level(self):
        """(_linked_beds: a dead-end spur, a spur off it, a crossover mapped in two halves, none with a bed of its own)"""
        beds, sure = self.linked([([(0, 0), (200, 0)], True), ([(0, 5), (200, 5)], True), ([(50, 0), (90, -4)], False),
                                  ([(90, -4), (115, -8)], False), ([(70, -2), (100, -6)], False), ([(120, 0), (135, 2.5)], False),
                                  ([(150, 5), (135, 2.5)], False), ([(20, 60), (50, 60)], False)],
                                 lambda xy: np.full(len(xy), 10.0), lambda xy: np.full(len(xy), 7.0))
        for k, z in enumerate((10, 10, 10, 10, 10, 10, 10, 7)):
            np.testing.assert_allclose(beds[k], z, err_msg=str(k))
        self.assertEqual(sure, [True] * 7 + [False], "one on its own keeps the ground's")

    def test_a_crossover_in_two_halves_is_one_ramp(self):
        beds, _ = self.linked([([(0, 0), (200, 0)], True), ([(0, 5), (200, 5)], True), ([(100, 0), (120, 2.5)], False),
                               ([(140, 5), (120, 2.5)], False)], lambda xy: 10.0 + 0.15 * xy[:, 1], lambda xy: np.full(len(xy), 9.0))
        z = np.r_[beds[2], beds[3][::-1]]
        self.assertAlmostEqual(z[0], 10.0)
        self.assertAlmostEqual(z[-1], 10.75)
        self.assertAlmostEqual(beds[2][-1], beds[3][-1])
        self.assertLess(np.abs(np.diff(z)).max(), 0.1)

    def test_a_spur_goes_on_with_the_ground_past_its_tracks_end(self):
        def grade(xy):
            return 10.0 + 0.02 * xy[:, 0]
        for tracks in ([([(0, 0), (105, 0)], True), ([(100, 0), (148, 5)], False)],             # (5 m before the end)
                       [([(0, 0), (300, 0)], True), ([(100, 0), (104, 0.4)], False), ([(104, 0.4), (148, 5)], False)],
                       [([(0, 0), (300, 0)], True), ([(100, 0), (108, 1)], False), ([(108, 1), (148, 5)], False)],
                       [([(0, 0), (300, 0)], True), ([(100, 0), (135, 30)], False)]):            # (away from it)
            beds, _ = self.linked(tracks, grade, lambda xy: grade(xy) - 0.3)
            for (xy, _b), z in zip(tracks, beds):
                self.assertLess(np.abs(z - grade(railways._resample(np.array(xy, float), 2.0))).max(), 0.02, xy)


@unittest.skipUnless(hasattr(fast._ef, "RAIL_DRIVE"), "a kernel before the drivable rails")
class Rides(unittest.TestCase):
    def rides(self, r, turn=5.0, grade=0.03, msg=""):
        self.assertGreater(len(r["z"]), 40, msg)
        self.assertTrue(r["seated"], f"{msg}: on its rails at the start")
        self.assertEqual(int((r["left"] | r["right"]).sum()), 0, f"{msg}: a wheel without a rail")
        self.assertEqual(int(r["hit"].sum()), 0, f"{msg}: something in the flanges' way")
        self.assertEqual(int(r["wall"].sum()), 0, f"{msg}: something in a truck's way")
        self.assertLess(float(r["wide"].max()), 0.035, f"{msg}: the rails' distance")
        self.assertLess(float(np.nanmax(np.abs(r["tilt"]))), 0.03, f"{msg}: one rail over the other")
        self.assertLess(float(np.degrees(r["turn"]).max()), turn, msg)
        self.assertLess(float(np.abs(np.diff(r["z"])).max()) / wheelset.STEP, grade, msg)
        self.assertLess(float(r["edge"].max()), 0.03, f"{msg}: a step under one wheel")
        self.assertLess(float(r["off"].max()), 0.9, f"{msg}: on its own track")


class RailDriveTest(Rides):
    def test_plain_track_and_the_seam_between_tiles(self):
        line = [[(-50.0, 100.0), (600.0, 130.0)]]
        self.rides(Track(line).run())
        a, b = Track(line), Track(line, tile=(1, 0))
        P = np.concatenate([a.P, b.P])
        T = np.concatenate([a.base[1], b.base[1] + len(a.P)])
        x = float(roads.TILE)
        y = 100.0 + 30.0 * (x - 30 + 50) / 650
        u = np.array([[650.0, 30.0]]) / np.hypot(650, 30)
        r = wheelset.run(wheelset.Solids(P, T), np.array([[x - 30, y]]), u, np.array([10 + TOP]), np.array([60.0]))
        self.assertFalse(bool((r["left"] | r["right"] | r["hit"]).any()), "over the tile's edge")

    def test_the_gauges(self):
        for cls, gauge, wide in (("standard_gauge", 1.435, 1.435), ("narrow_gauge", 1.0, 1.0)):
            r = Track([[(-50.0, 100.0), (300.0, 100.0)]], [cls]).run(gauge=gauge)
            self.rides(r, msg=cls)
            self.assertAlmostEqual(float(r["gauge"].mean()), wide, delta=0.03)
        # (Finnish track is 1.524 m: a standard wheelset would fall between, so its boxes stand at the standard gauge)
        f = [features([[(-50.0, 100.0), (300.0, 100.0)]], ["standard_gauge"], subtypes=["rail"])]
        with mock.patch.object(railways, "RAIL_COLLIDE", True):
            m = railways.tile_mesh(FRAME, 0, 0, f, flat, "fi")
        P, T, M = m[0], np.asarray(m[1]), np.asarray(m[4])

        def between(mat):
            y = np.unique(P[np.unique(T[M == m[3].index(mat)])][:, 1].round(3))
            return float(np.diff(y).max())      # (the gap between the two rails' inner faces)
        self.assertAlmostEqual(between(railways.COLLIDER), 1.435, delta=0.02)
        self.assertAlmostEqual(between(railways.STEEL), railways.FI_GAUGE_M, delta=0.02, msg="drawn at its own gauge")

    def test_a_corner_of_the_map_is_eased(self):
        a = np.radians(12.0)
        t = Track([[(-50.0, 100.0), (120.0, 100.0), (120.0 + 180 * np.cos(a), 100.0 + 180 * np.sin(a))]])
        self.rides(t.run(), turn=3.7)

    def test_two_lines_that_meet_end_to_end(self):
        t = Track([[(-50.0, 100.0), (120.0, 100.0)], [(120.0, 100.0), (300.0, 112.0)]])
        with mock.patch.object(t, "lines", [np.concatenate([t.lines[0], t.lines[1][1:]])]):
            self.rides(t.run())

    def test_a_switch_either_way(self):
        side = [(100.0, 100.0)] + [(x, y) for x, y in curve(100.0, 100.0, 300.0, 120.0)[1:]]
        t = Track([[(-50.0, 100.0), (300.0, 100.0)], side])
        self.assertTrue(t.routes["pieces"], "the switch has parts to set")
        self.rides(t.run(0), msg="straight on")
        self.rides(t.run(0, back=True), msg="straight on, the other way")
        through = np.concatenate([[(0.0, 100.0)], np.array(side)])
        with mock.patch.object(t, "lines", [through]):
            self.rides(t.run(0), msg="into the branch")
            self.rides(t.run(0, back=True), msg="out of the branch")
        # as it is set with no train there, the straight way is whole
        j = t.routes["junctions"]
        still = [k for k, p in enumerate(t.routes["pieces"]) if all(j[i]["set"] == s for i, s in p)]
        on = wheelset.on_route(t.routes, railways._resample(t.lines[0], 1.0))
        self.assertEqual(still, [k for k, s in enumerate(on) if s])

    def test_a_crossing_of_two_tracks(self):
        t = Track([[(-50.0, 60.0), (300.0, 160.0)], [(-50.0, 160.0), (300.0, 60.0)]])
        for n in (0, 1):
            self.rides(t.run(n), msg=f"track {n}")

    def test_a_crossover_between_two_tracks_is_there(self):
        # (a part of 45 m that ends on the two others' lines: it was left out as a stub)
        across = [(100.0, 100.0), (122.0, 102.25), (145.0, 104.5)]
        t = Track([[(-50.0, 100.0), (300.0, 100.0)], [(-50.0, 104.5), (300.0, 104.5)], across])
        with mock.patch.object(railways, "RAIL_ROAD_FIT", True):
            fit = Track([[(-50.0, 100.0), (300.0, 100.0)], [(-50.0, 104.5), (300.0, 104.5)], across])
        self.assertEqual(len(fit.routes["pieces"]), len(t.routes["pieces"]), "with the revamped roads too")
        for n in (0, 1):
            self.rides(t.run(n), msg=f"track {n}")
        way = np.array([(0.0, 100.0)] + across + [(250.0, 104.5)])
        with mock.patch.object(t, "lines", [way]):
            self.rides(t.run(0), turn=7.0, msg="over the crossover")
        alone = [("a", "standard_gauge", "ground", np.array([(0.0, 0.0), (45.0, 0.0)]))]
        self.assertEqual(railways._drop_stubs(alone, links=True), [], "a short track that touches nothing is still none")

    def test_tracks_of_different_heights_meet_at_one(self):
        """On ground that falls across the tracks each has a height of its own: a branch, a crossover and a crossing do not."""
        lower, upper = [(-50.0, 100.0), (300.0, 100.0)], [(-50.0, 104.5), (300.0, 104.5)]
        across = [(100.0, 100.0), (122.0, 102.25), (145.0, 104.5)]
        t = Track([lower, upper, across], ground=cross_slope)
        for n in (0, 1):
            self.rides(t.run(n), msg=f"track {n}")
        with mock.patch.object(t, "lines", [np.array([(0.0, 100.0)] + across + [(250.0, 104.5)])]):
            self.rides(t.run(0), turn=7.0, msg="over the crossover")
            self.rides(t.run(0, back=True), turn=7.0, msg="and back")
        side = curve(100.0, 100.0, 300.0, 100.0)
        # (and the branch cut in two just behind its points, as maps often have it)
        for parts in ([side], [side[:4], side[3:]]):
            t = Track([lower, *parts], ground=cross_slope)
            with mock.patch.object(t, "lines", [np.array([(0.0, 100.0)] + side)]):
                self.rides(t.run(0), grade=0.05, msg=f"into the branch, {len(parts)}")
        t = Track([[(-50.0, 90.0), (300.0, 110.0)], [(-50.0, 110.0), (300.0, 90.0)]], ground=cross_slope)
        for n in (0, 1):
            self.rides(t.run(n), msg=f"crossing, track {n}")

    def test_a_road_over_a_switch(self):
        """The road's panels fill no other track's gauge, however far past the points it crosses."""
        side = curve(100.0, 100.0, 300.0, 120.0)
        for past in (-6.0, 0.0, 8.0, 16.0, 24.0, 40.0):
            x = 100.0 + past
            t = Track([[(-50.0, 100.0), (300.0, 100.0)], side, [(x, 0.0), (x, 250.0)]],
                      ["standard_gauge", "standard_gauge", "secondary"])
            self.assertTrue(t.routes["x"])
            self.rides(t.run(0), msg=f"straight on, {past}")
            with mock.patch.object(t, "lines", [np.array([(0.0, 100.0)] + side)]):
                self.rides(t.run(0), msg=f"into the branch, {past}")
                self.rides(t.run(0, back=True), msg=f"out of it, {past}")
            self.drives(t, (x, 70.0), (x, 130.0), msg=f"a car over it, {past}")

    def test_a_road_over_crossing_tracks(self):
        t = Track([[(-50.0, 80.0), (300.0, 120.0)], [(-50.0, 120.0), (300.0, 80.0)], [(125.0, 0.0), (125.0, 250.0)]],
                  ["standard_gauge", "standard_gauge", "secondary"])
        for n in (0, 1):
            self.rides(t.run(n), msg=f"track {n}")
        self.drives(t, (125.0, 70.0), (125.0, 130.0))

    def test_a_road_anywhere_along_the_track_is_covered_whole(self):
        for cls, half in (("service", 2.0), ("residential", 3.6), ("secondary", 4.0)):
            for x in (120.0, 120.5, 121.0):
                t = Track([[(-50.0, 100.0), (300.0, 100.0)], [(x, 0.0), (x, 250.0)]], ["standard_gauge", cls])
                self.rides(t.run(0), msg=f"{cls} {x}")
                for off in np.linspace(-half + 0.1, half - 0.1, 7):
                    self.drives(t, (x + off, 80.0), (x + off, 120.0), msg=f"{cls} {x} {off:.1f}")

    def test_a_wide_way_aslant_over_two_tracks(self):
        """The slab between two tracks ends outside their gauges."""
        for x in (170.0, 260.0):
            t = Track([[(-50.0, 100.0), (300.0, 100.0)], [(-50.0, 104.5), (300.0, 104.5)], [(60.0, 20.0), (x, 180.0)]],
                      ["standard_gauge", "standard_gauge", "cycleway"])
            for n in (0, 1):
                self.rides(t.run(n), msg=f"track {n}, {x}")

    def test_a_track_that_runs_over_itself(self):
        """A balloon loop mapped as one line meets itself in a switch: the line is cut in the loop."""
        a = np.radians(np.arange(-90.0, 211.0, 6.0))
        loop = np.c_[180.0 + 60 * np.cos(a), 160.0 + 60 * np.sin(a)]                    # (ends heading back down to the track)
        d = np.array([np.sin(a[-1]), -np.cos(a[-1])]) * -1
        end = loop[-1] + d * ((100.0 - loop[-1][1]) / d[1])
        way = np.concatenate([[(-50.0, 100.0), (60.0, 100.0)], loop, [end]])
        got = railways.cut_loops([("a", "standard_gauge", "ground", way), ("t", "tram", "ground", way)])
        self.assertEqual([g[0] for g in got], ["a", "a", "t"])
        self.assertEqual(len(got[0][3]) + len(got[1][3]), len(way) + 1)
        np.testing.assert_array_equal(got[0][3][-1], got[1][3][0])
        self.assertIsNone(railways._own_crossing(np.array([(0.0, 0.0), (50.0, 0.0), (90.0, 30.0), (90.0, 90.0), (50.0, 120.0),
                                                           (0.0, 130.0), (-40.0, 100.0)])), "a bend that does not close")
        t = Track([way])
        self.assertTrue(t.routes["junctions"], "it meets itself")
        with mock.patch.object(t, "lines", [np.array([(-50.0, 100.0), (60.0, 100.0), (180.0, 100.0)])]):
            self.rides(t.run(0), msg="into the loop")

    def test_the_wheelset_sees_what_is_in_its_way(self):
        t = Track([[(-50.0, 100.0), (300.0, 100.0)]])

        def box(x, y, z, w=0.3):
            p = np.array([(x - w, y - w, z), (x + w, y - w, z), (x + w, y + w, z), (x - w, y + w, z)])
            return p, np.array([(0, 1, 2), (0, 2, 3)])
        for name, at, kind in (("low", (100.0, 100.0, 10.5), "hit"), ("tall", (100.0, 100.0, 12.0), "wall"),
                               ("beside", (100.0, 101.3, 11.5), "wall"), ("above", (100.0, 100.0, 15.0), None)):
            p, tri = box(*at)
            w = Solids(np.concatenate([t.P, p]), np.concatenate([t.base[1], tri + len(t.P)]), flat)
            r = wheelset.run(w, np.array([[50.0, 100.0]]), np.array([[1.0, 0.0]]), np.array([10 + TOP]), np.array([90.0]))
            self.assertEqual({k for k in ("hit", "wall") if r[k].any()}, {kind} - {None}, name)
    def drives(self, t, a, b, msg="", step=0.075):
        """A tyre from a to b (over the ground, or what stands on it) meets no edge."""
        a, b = np.array(a, float), np.array(b, float)
        s = np.linspace(0, 1, int(np.hypot(*(b - a)) / 0.05) + 1)
        q = a + s[:, None] * (b - a)
        g = t.ground(q)
        h = t.solids().top(q, g + 3)
        self.assertLess(float(np.abs(np.diff(h)).max()), step, f"{msg}: an edge at {q[np.abs(np.diff(h)).argmax()]}")
        self.assertLess(float((h - g).max()), 0.35, msg)

    def test_a_bridge_over_a_track_is_no_switch(self):
        t = Track([[(-50.0, 100.0), (300.0, 100.0)], [(120.0, -50.0), (120.0, 300.0)]],
                  flags=[(1, "is_bridge", 0.3, 0.6)])
        self.assertFalse([j for j in t.routes["junctions"] if j and abs(j["c"][2] - 10) > 2])

    def crossing(self, ground=flat, cls="standard_gauge", gauge=1.435, road=((120.0, 0.0), (120.0, 250.0))):
        t = Track([[(-50.0, 100.0), (300.0, 100.0)], list(road)], [cls, "secondary"], ground)
        self.rides(t.run(0, gauge=gauge))
        self.assertEqual(len(t.routes["x"]), 1)
        self.assertIn("railcolX", t.gates)
        a, b = (np.array(p) for p in road)
        u = (b - a) / np.hypot(*(b - a))
        m = a + u * ((100.0 - a[1]) / u[1])
        s = np.arange(-16.0, 16.0, 0.05)
        q = m + s[:, None] * u
        g = ground(q)
        h = np.maximum(t.solids().top(q, g + 3), g)
        return t, s, h, g

    def test_a_road_over_the_track(self):
        plain = railways.RAIL_ROAD_FIT
        for name, kw in {"square": {}, "with the revamped roads": {"fit": True}, "aslant": {"road": ((20.0, 0.0), (220.0, 200.0))}, "on a slope": {"ground": hill},
                         "narrow": {"cls": "narrow_gauge", "gauge": 1.0}}.items():
            with self.subTest(name):
                with mock.patch.object(railways, "RAIL_ROAD_FIT", kw.pop("fit", plain)):
                    _t, s, h, g = self.crossing(**kw)
                lift = h - g
                self.assertLess(float(lift.max()), 0.30, "hardly over the road")
                self.assertLess(float(np.abs(np.diff(h)).max()), 0.05, "no edge and no groove a tyre would find")
                self.assertLess(float(np.abs(h[20:] - h[:-20]).max()), 0.09, "at most 9 cm up in a metre")

    def test_a_train_meets_no_panel_and_a_car_does(self):
        t, *_ = self.crossing()
        q = np.array([[120.0, 100.0]])
        self.assertGreater(t.solids().top(q, np.array([13.0]))[0], 10.15)
        self.assertLess(t.solids(t.lines[0]).top(q, np.array([13.0]))[0], 10.03)

    def test_what_the_mod_gets(self):
        t = Track([[(-50.0, 100.0), (300.0, 100.0)], curve(60.0, 100.0, 300.0, 120.0), [(30.0, 0.0), (30.0, 250.0)]],
                  ["standard_gauge", "standard_gauge", "secondary"])
        self.assertEqual(sorted(t.gates), sorted(["railcolX"] + [f"railcolS{k + 1}" for k in range(len(t.routes["pieces"]))]))
        for p in t.routes["pieces"]:
            for j, side in p:
                self.assertIn(side, (0, 1))
                self.assertLessEqual({"a", "b", "set", "c", "r"}, set(t.routes["junctions"][j]))
        drawn = {t.mesh[3][k] for k in np.unique(railways.render_mesh(t.mesh)[4])}
        solid = {t.mesh[3][k] for k in np.unique(t.base[4])}
        self.assertFalse([m for m in drawn | solid if m.startswith("bne_rail_sw") or m == "bne_rail_x"])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(railways, "RAIL_COLLIDE", True):
            path, _n = roads.write_tile(tmp, "/v", 1, 0, 0, [], rail_mesh=t.mesh)
            with open(os.path.join(tmp, os.path.basename(path))) as fh:
                data = json.load(fh)
            files = roads.shape_files(1, 0, 0)
            for what in t.gates:
                self.assertEqual(data[what]["shape"], "/v/" + files[what])
                self.assertTrue(os.path.isfile(os.path.join(tmp, files[what])))
        self.assertEqual(data["railRoutes"]["pos"], [0.0, 0.0])
        self.assertEqual(len(data["railRoutes"]["pieces"]), len(t.routes["pieces"]))

    def test_every_tracks_middle_is_told_and_a_train_put_there_stands_on_its_rails(self):
        """("tracks", and the mod's railplace.lua on them: a wheelset at each axle of what it places)"""
        plain = Track([[(-50.0, 100.0), (300.0, 100.0)]])
        self.assertEqual((plain.gates, len(plain.routes["tracks"])), ({}, 1))
        a = np.linspace(0, 0.5, 60)
        lines = [[(-50.0, 100.0), (300.0, 100.0)], curve(60.0, 100.0, 300.0, 120.0), [(-50.0, 60.0), (300.0, 60.0)],
                 np.c_[-20 + 500 * np.sin(a), 150 + 500 * (1 - np.cos(a))], [(30.0, 0.0), (30.0, 250.0)]]
        t = Track(lines, [SG, SG, "narrow_gauge", SG, "secondary"], ground=lambda xy: 10 + 0.02 * np.asarray(xy)[:, 0])
        gauges = {tr["g"] for tr in t.routes["tracks"]}
        self.assertEqual(len(gauges), 2)
        for tr in t.routes["tracks"]:
            p = np.reshape(tr["l"], (-1, 3)) + np.r_[t.origin, 0]
            # (a branch's line goes on along the track it leaves; features' coordinates are 0.3 % off the frame's)
            near = np.min([wheelset.distance(p[:, :2], railways._resample(np.asarray(x, float), 1.0)) for x in lines[:4]], axis=0)
            self.assertLess(float(near.max()), 0.8)
        try:
            import lupa.luajit21 as lupa
        except ImportError:
            self.skipTest("lupa not installed")
        lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        ext = os.path.join(os.path.dirname(HERE), "..", "mod", "beamng_earth", "lua", "ge", "extensions", "?.lua")
        lua.globals().package.path = ext.replace(os.sep, "/")
        place = lua.eval("(require('beamngEarth/railplace'))")

        def table(x):
            if isinstance(x, dict):
                return lua.table_from({k: table(v) for k, v in x.items()})
            return lua.table_from([table(v) for v in x]) if isinstance(x, (list, tuple)) else x
        place.add("t", lua.table_from({}), table(dict(t.routes, pos=t.origin.tolist())))
        world = lua.eval("function(t) local p = t.railPos return function(x, y, z) return x + p[1], y + p[2], z end, t end")
        axles = [6.0, 3.5, -3.5, -6.0]
        car = {"id": 1, "body": [-9.0, 9.0], "mid": 0.0, "low": -0.9, "pos": [0, 0, 0], "f": [1, 0, 0], "r": [0, -1, 0],
               "u": [0, 0, 1], "wheels": [[s, 0.02 + w] for s in axles for w in (-0.75, 0.75)]}
        ways = set()
        now = [120.0, 90.0, 13.0]
        for _ in range(4):
            got = place.press(table([car]), table([]), table(now), table([1.0, 0.1, 0.0]), table([]), world)
            c = got.cars[1]
            pos, f, r, u = (np.array([c[k][i] for i in (1, 2, 3)]) for k in ("pos", "f", "r", "u"))
            at = pos + f * np.array(axles)[:, None] + r * 0.02 - u * 0.9
            way = np.tile(f[:2] / np.hypot(*f[:2]), (4, 1))
            o = wheelset.run(Solids(t.P, t.base[1], t.ground), at[:, :2], way, at[:, 2] - 0.03, np.zeros(4), got.gauge)
            self.assertTrue(o["seated"].all(), at)
            self.assertFalse((o["left"] | o["right"] | o["hit"]).any(), at)
            self.assertLess(float(np.abs(o["p"][0] - at[:, :2]).max()), 0.045)
            self.assertLess(float(np.abs(o["z"][0] - at[:, 2] + 0.03).max()), 0.02)
            ways.add(round(float(at[:, 1].mean())))
            now = pos.tolist()
        self.assertGreater(len(ways), 2, "again: another track")

    def test_a_switch_in_a_curve_is_told_where_it_is(self):
        '''(the middle between a long zone's ends lies beside both tracks: a train was put in the switch)'''
        for r, turnout in ((300.0, 1200.0), (400.0, 1200.0), (300.0, 760.0)):
            def bend(rr, r=r):
                s = np.arange(0.0, 200.0, 2.0)
                return [(20 + rr * np.sin(v / rr), 60 + rr * (1 - np.cos(v / rr))) for v in s]
            t = Track([bend(r), bend(1 / (1 / r + 1 / turnout))])
            (j,) = t.routes["junctions"]
            for g in t.routes["tracks"]:
                p = np.reshape(g["l"], (-1, 3))[:, :2]
                a, u = p[:-1], np.diff(p, axis=0)
                k = np.clip(((j["c"][:2] - a) * u).sum(1) / (u * u).sum(1), 0, 1)
                d = np.hypot(*(a + u * k[:, None] - j["c"][:2]).T).min()
                self.assertLess(d, 1.2, (r, turnout))
                self.assertGreater(j["r"], 15)

    def test_a_tram_bridge_and_a_point_of_a_track_build(self):
        """(tracks no train runs on have no part in the plan: the kernel panicked, and the tile never came)"""
        for lines, classes, flags in (
                ([[(-50.0, 100.0), (300.0, 100.0)]], ["tram"], [(0, "is_bridge")]),
                ([[(80.0, 100.0), (140.0, 100.0)], [(100.0, 0.0), (100.0, 250.0)]], ["tram", "residential"], [(0, "is_bridge")]),
                ([[(-50.0, 100.0), (300.0, 100.0)], [(-50.0, 130.0), (300.0, 130.0)]], ["tram", SG], [(0, "is_bridge")]),
                ([[(122.96, 52.62), (123.96, 52.65), (122.96, 52.62)], [(122.96, 52.62), (195.2, 108.6)]], [SG, SG], None)):
            for fit in (False, True):
                with mock.patch.object(railways, "RAIL_ROAD_FIT", fit):
                    t = Track(lines, classes, **({"flags": flags} if flags else {}))
                self.assertGreater(len(t.mesh[1]), 100, (lines, fit))
        self.assertTrue(np.isfinite(t.mesh[0]).all())

    def test_a_stub_off_a_track_has_a_route_of_two_points(self):
        for m in (0.2, 0.3, 0.45, 0.6, 3.0):
            t = Track([[(-50.0, 100.0), (120.0, 100.0), (300.0, 100.0)], [(120.0, 100.0), (120.0, 100.0 + m)]])
            for q in t.routes["junctions"]:
                self.assertTrue(all(len(q[k]) >= 6 for k in "ab" if k in q), m)
            self.rides(t.run(0), msg=str(m))

    def test_the_stretches_in_a_street_are_told(self):
        '''(no space for flanges there: railplace.lua puts no train on them; a road across the track is told in "xc")'''
        def road(deg):
            a = np.radians(deg)
            return [(118 - 150 * np.cos(a), 100 - 150 * np.sin(a)), (118 + 150 * np.cos(a), 100 + 150 * np.sin(a))]
        for deg, street in ((90, False), (30, False), (15, True)):
            t = Track([[(-50.0, 100.0), (300.0, 100.0)], road(deg)], [SG, "secondary"])
            self.assertEqual((bool(t.routes["street"]), bool(t.routes["xc"])), (street, not street), deg)
        t = Track([[(-50.0, 100.0), (300.0, 100.0)], [(60.0, 100.0), (160.0, 100.0)]], [SG, "secondary"])
        x = np.arange(60.0, 160.0)
        told = np.array(t.routes["street"]) + [*t.origin, 0, 0]
        self.assertTrue((np.abs(x[:, None] - told[:, 0]) < told[:, 3]).any(1).all(), told)
        for j in Track([[(-50.0, 100.0), (300.0, 100.0)], curve(60.0, 100.0, 300.0, 120.0)]).routes["junctions"]:
            self.assertLessEqual({"c", "r"}, set(j))

    def test_off_is_the_track_without_any_of_it(self):
        f = [features([[(-50.0, 100.0), (300.0, 100.0)], curve(60.0, 100.0, 300.0, 120.0), [(30.0, 0.0), (30.0, 250.0)]],
                      ["standard_gauge", "standard_gauge", "secondary"], subtypes=["rail", "rail", "road"])]
        self.assertFalse(railways.RAIL_COLLIDE)
        mesh = railways.tile_mesh(FRAME, 0, 0, f, flat)
        self.assertEqual(len(mesh), 5)
        self.assertEqual(railways.gate_meshes(mesh), ({}, None))
        self.assertFalse([m for m in mesh[3] if m.startswith(("bne_rail_sw", "bne_rail_x", "bne_rail_coll"))])
        self.assertFalse(set(railways.GATES) & set(roads.shape_files(1, 0, 0)))


SG, ROAD = "standard_gauge", "residential"
MAIN = [(-50.0, 100.0), (300.0, 100.0)]


def along(k):
    """Ground that climbs k along x."""
    return lambda xy: 10.0 + k * np.asarray(xy)[:, 0]


class RailPlacesTest(Rides):
    """Layouts a review broke the rails with."""

    def ways(self, t, *lines, turn=5.0, grade=0.05, msg=None):
        for n, line in enumerate(lines):
            for back in (False, True):
                with mock.patch.object(t, "lines", [np.array(line, float)[::-1 if back else 1]]):
                    r = t.run()
                self.rides(r, turn=turn, grade=grade, msg=(msg, n, back))

    def test_a_road_over_a_track_that_climbs(self):
        for k in (0.01, 0.02, 0.03):
            t = Track([MAIN, [(120.0, 0.0), (120.0, 250.0)]], [SG, ROAD], along(k))
            self.ways(t, MAIN, grade=k + 0.04, msg=k)

    def test_the_tiles_agree_where_a_climbing_track_goes_over_their_edge(self):
        line = [(-250.0, 100.0), (600.0, 100.0)]
        for x in (20.0, 236.0, 276.0, 330.0):
            road = [(x, 0.0), (x, 250.0)]
            a, b = (Track([line, road], [SG, ROAD], along(0.025), tile=(n, 0)) for n in (0, 1))
            edge = float(roads.TILE)

            def top(t, x):          # (of the left rail)
                return float(t.solids(MAIN).top(np.array([[x, 100.0 + 0.85]]), np.array([30.0]))[0])
            self.assertGreater(top(a, edge - 0.01), 10.15 + 0.025 * edge, x)
            self.assertAlmostEqual(top(a, edge - 0.01), top(b, edge + 0.01), delta=0.01, msg=x)

    def test_a_road_that_lies_in_a_dip_and_two_close_together(self):
        for h, w in ((-0.3, 15.0), (-0.5, 15.0), (-0.8, 20.0), (0.8, 20.0)):
            def dip(xy, h=h, w=w):
                return 10.0 + h * np.exp(-((np.asarray(xy)[:, 0] - 120.0) / w) ** 2)
            self.ways(Track([MAIN, [(120.0, 0.0), (120.0, 250.0)]], [SG, ROAD], dip), MAIN, grade=0.08, msg=h)
        for gap in (12.0, 20.0, 30.0):
            t = Track([MAIN, [(110.0, 0.0), (110.0, 250.0)], [(110.0 + gap, 0.0), (110.0 + gap, 250.0)]], [SG, ROAD, ROAD],
                      along(0.02))
            self.ways(t, MAIN, grade=0.06, msg=gap)

    def test_a_road_aslant_over_two_tracks(self):
        for deg in (25.0, 30.0, 35.0, 50.0):
            c, s = np.cos(np.radians(deg)), np.sin(np.radians(deg))
            for apart in (4.5, 6.0, 7.0):
                b = [(x, 100.0 + apart) for x, _y in MAIN]
                t = Track([MAIN, b, [(125 - 200 * c, 100 - 200 * s), (125 + 200 * c, 100 + 200 * s)]], [SG, SG, ROAD])
                self.ways(t, MAIN, b, msg=(deg, apart))

    def test_a_road_at_the_points_of_a_branch_with_a_corner(self):
        for deg in (4.0, 7.0):
            a = np.radians(deg)
            side = [(110.0, 100.0), (110.0 + 180 * np.cos(a), 100.0 + 180 * np.sin(a))]
            for x in (105.0, 112.0, 120.0):
                t = Track([MAIN, side, [(x, 0.0), (x, 250.0)]], [SG, SG, ROAD])
                self.ways(t, MAIN, [MAIN[0], *side], turn=8.0, msg=(deg, x))

    def test_switches_on_a_viaduct(self):
        def valley(xy):
            return 10.0 - 6.0 * np.clip((60.0 - np.abs(np.asarray(xy, float)[..., 0] - 130.0)) / 20.0, 0.0, 1.0)
        b, across = [(x, 104.5) for x, _y in MAIN], [(100.0, 100.0), (145.0, 104.5)]
        t = Track([MAIN, b, across], ground=valley, flags=[(0, "is_bridge", 0.3, 0.72), (1, "is_bridge", 0.3, 0.72),
                                                           (2, "is_bridge", 0.0, 1.0)])
        self.ways(t, MAIN, b, [MAIN[0], *across, b[1]], turn=8.0, msg="crossover")
        # (the branch's bridge begins on the main one, its end laid over the valley: one structure all the same)
        side = curve(110.0, 100.0, 300.0, 150.0)
        t = Track([MAIN, side], ground=valley, flags=[(0, "is_bridge", 0.3, 0.72), (1, "is_bridge", 0.0, 0.6)])
        self.ways(t, MAIN, [MAIN[0], *side], turn=8.0, grade=0.09, msg="branch")

    def test_a_crossover_no_train_could_take_is_left_out(self):
        """(one deck of the viaduct mapped in two pieces sags at the joint: the two tracks lie 1 m apart in height)"""
        def valley(xy):
            return 10.0 - 6.0 * np.clip((60.0 - np.abs(np.asarray(xy, float)[..., 0] - 130.0)) / 20.0, 0.0, 1.0)
        b, across = [(x, 104.5) for x, _y in MAIN], [(100.0, 100.0), (145.0, 104.5)]
        one, two = [(-50.0, 100.0), (130.0, 100.0)], [(130.0, 100.0), (300.0, 100.0)]
        t = Track([one, two, b, across], ground=valley, flags=[(0, "is_bridge", 0.61, 1.0), (1, "is_bridge", 0.0, 0.41),
                                                               (2, "is_bridge", 0.3, 0.72), (3, "is_bridge", 0.0, 1.0)])
        self.ways(t, MAIN, b, turn=8.0, grade=0.09, msg="the tracks it joined")

    def test_short_crossovers_on_a_bridge_only_with_solid_rails(self):
        """(their decks' walls would stand across the tracks)"""
        b, across = [(x, 104.5) for x, _y in MAIN], [(100.0, 100.0), (138.0, 104.5)]
        lines, flags = [MAIN, b, across], [(0, "is_bridge", 0.3, 0.72), (1, "is_bridge", 0.3, 0.72), (2, "is_bridge", 0.0, 1.0)]
        got = {}
        for n in (2, 3):
            feats = [features(lines[:n], ["standard_gauge"] * n, subtypes=["rail"] * n, flags=flags[:n])]
            got[n] = railways.tile_mesh(FRAME, 0, 0, feats, flat)
        np.testing.assert_array_equal(got[2][0], got[3][0])
        np.testing.assert_array_equal(got[2][1], got[3][1])

    def test_a_track_mapped_twice_under_a_road(self):
        """(each place where the two meet doubled a list: the server ran out of memory)"""
        one = curve(20.0, 60.0, 300.0, 230.0)
        x, y = one[23]
        road = [(x - 60.0, y + 60.0), (x + 60.0, y - 60.0)]
        for two in (one[:-1], one[::-1], curve(20.0, 60.0, 300.0, 230.0, step=7.0)):
            t = Track([one, two, road], ["standard_gauge"] * 2 + ["residential"])
            self.assertGreater(len(t.base[1]), 0)

    def test_a_road_over_two_tracks_that_draw_together(self):
        """(where each left the ground between them to the other a car met the side of a rail)"""
        for angle, apart in ((6, 14.0), (15, 13.5), (15, 14.5), (25, 14.0)):
            g = np.tan(np.radians(angle))
            two = [(x, 90.0 + apart + (x - 125.0) * g) for x in (0.0, 250.0)]
            t = Track([[(-50.0, 90.0), (300.0, 90.0)], two, [(125.0, 0.0), (125.0, 250.0)]], ["standard_gauge"] * 2 + ["primary"])
            s, y = t.solids(), np.arange(70.0, 125.0, 0.05)
            for x in np.arange(122.5, 127.6, 0.25):
                q = np.c_[np.full(len(y), x), y]
                self.assertLess(float(np.abs(np.diff(s.top(q, np.full(len(q), 13.0)))).max()), 0.08, (angle, apart, x))

    def test_a_diagonal_over_a_yard_on_a_slope(self):
        yard = [[(-50.0, 60.0 + 4.5 * k), (300.0, 60.0 + 4.5 * k)] for k in range(6)]
        across = [(40.0, 60.0), (242.5, 82.5)]

        def slope(xy):
            return 10.0 + 0.02 * np.asarray(xy)[:, 1]
        t = Track([*yard, across], ground=slope)
        self.ways(t, *yard, [(0.0, 60.0), *across, (300.0, 82.5)], turn=8.0, grade=0.06)

    def test_places_that_set_a_tracks_height_close_together(self):
        """(a way from one height to the next that began before the last had ended was cut off: a step of 8 cm)"""
        for gap in (14.0, 22.0, 30.0):
            y = [100.0, 104.5, 109.0]
            yard = [[(-50.0, v), (300.0, v)] for v in y]
            x = 60.0
            a, b = [(x, y[0]), (x + 45, y[1])], [(x + 45 + gap, y[1]), (x + 90 + gap, y[2])]
            back = [(x + 60 + gap, y[1]), (x + 105 + gap, y[0])]
            road = [(x + 45 + gap / 2, 0.0), (x + 45 + gap / 2, 250.0)]
            t = Track([*yard, a, b, back, road], [SG] * 6 + [ROAD], cross_slope)
            self.ways(t, *yard, [(0.0, y[0]), *a, (300.0, y[1])], [(0.0, y[1]), *b, (300.0, y[2])],
                      [(0.0, y[1]), *back, (300.0, y[0])], turn=8.0, grade=0.07, msg=gap)

    def test_tracks_that_cross_where_the_map_cuts_them(self):
        a, b = [(-50.0, 100.0), (130.0, 100.0), (300.0, 100.0)], [(-50.0, 80.0), (130.0, 100.0), (300.0, 100.0 + 170.0 / 9)]
        for cut in ((a[:2], a[1:], b[:2], b[1:]), (a[:2], a[1:], b), (a, b[:2], b[1:])):
            t = Track(cut, ground=cross_slope)
            self.ways(t, a, b, grade=0.06, msg=len(cut))

    def test_a_crossover_under_a_road_has_a_bed_with_the_roads_fitted(self):
        """(a short track between two others is not in the lattice of beds: it lay on the ground, in the road's way)"""
        across = [(100.0, 100.0), (122.0, 102.25), (145.0, 104.5)]
        lines = [[(-250.0, 100.0), (500.0, 100.0)], [(-250.0, 104.5), (500.0, 104.5)], across, [(122.0, -100.0), (122.0, 300.0)]]
        f = features(lines, [SG] * 3 + ["secondary"], subtypes=["rail"] * 3 + ["road"])

        def ground(xy):
            q = np.asarray(xy, float)
            la, lo = FRAME.enu_to_geodetic(q[:, 0], q[:, 1], 0.0)[:2]
            return np.asarray(FRAME.geodetic_to_enu(la, lo, np.full(len(q), 10.0))[2])
        for solid in (False, True):
            with mock.patch.object(railways, "RAIL_COLLIDE", solid), mock.patch.object(railways, "RAIL_ROAD_FIT", True):
                m = railways.tile_mesh(FRAME, 0, 0, [f], ground, load=lambda _k: f,
                                       bed_elev=lambda la, lo: np.full(np.shape(la), 10.0), far_ground=ground)
                P, tri = m[0], railways.collision_mesh(m)[1]
                gates, routes = railways.gate_meshes(m)
            if solid:
                on = [all(routes["junctions"][j]["set"] == s for j, s in p) for p in routes["pieces"]]
                tri = np.concatenate([tri, gates["railcolX"][1]] + [gates[f"railcolS{k + 1}"][1] for k, s in enumerate(on) if s])
            y = np.arange(80.0, 125.0, 0.05)
            for x in (119.5, 122.0, 124.5):
                q = np.c_[np.full(len(y), x), y]
                h = Solids(P, tri, ground).top(q, np.full(len(y), 14.0)) - ground(q)
                self.assertLess(float(np.abs(np.diff(h)).max()), 0.08, (solid, x))
                self.assertLess(float(h.max()), 0.35, (solid, x))


if __name__ == "__main__":
    unittest.main()
