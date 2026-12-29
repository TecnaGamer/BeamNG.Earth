"""railstations.py (task 037): platforms on the standard edge, roofs, links across the tracks, on items dumped from eight real
stations (tools/dump_railstation_fixture.py)."""
import json
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import busstations as bs  # noqa: E402
import geodesy  # noqa: E402
import railstations as rs  # noqa: E402

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "railstations")
COUNTRY = {"vinnytsia": "UA", "kalynivka": "UA", "kozyatyn": "UA", "kyiv_pas": "UA", "hk_hln": "CZ", "trutnov": "CZ",
           "pardubice": "CZ", "passau": "DE"}
_CACHE = {}


def items_of(name):
    if name not in _CACHE:
        with open(os.path.join(DATA, name + ".json"), encoding="utf-8") as f:
            _CACHE[name] = bs.items_from_json(json.load(f)["items"])
    return _CACHE[name]


_STATIONS = {}


def stations_of(name, items=None):
    if items is not None:
        return rs.stations(items, COUNTRY[name])
    if name not in _STATIONS:
        _STATIONS[name] = rs.stations(items_of(name), COUNTRY[name])
    return _STATIONS[name]


def signature(sts):
    return [(st.kind, st.confidence, [(p.id, np.round(p.ring, 2).tolist()) for p in st.platforms],
             [(l.kind, l.ids, np.round(l.xy, 2).tolist()) for l in st.links]) for st in sts]


def dist(xy, p):
    return bs.dist_to_path(xy, p)


class RailStationsTest(unittest.TestCase):
    def test_every_pilot_station_is_found(self):
        for name in COUNTRY:
            sts = stations_of(name)
            self.assertEqual(len(sts), 1, name)
            self.assertGreaterEqual(len(sts[0].platforms), 2, name)
            self.assertGreaterEqual(sts[0].confidence, rs.MIN_CONFIDENCE, name)

    def test_kyiv_three_seeds_are_one_station(self):
        st = stations_of("kyiv_pas")[0]
        self.assertGreaterEqual(len(st.platforms), 7)
        self.assertGreaterEqual(len(st.roofs), 1)

    def test_tram_and_bus_platforms_are_not_ours(self):
        tram = {"layer": "infrastructure", "cls": "platform", "kind": "polygon", "tags": {"railway": "platform", "tram": "yes"}}
        bus = {"layer": "infrastructure", "cls": "platform", "kind": "line", "tags": {"highway": "platform", "bus": "yes"}}
        rail = {"layer": "infrastructure", "cls": "platform", "kind": "line", "tags": {"railway": "platform", "train": "yes"}}
        self.assertFalse(rs.is_train_platform(tram))
        self.assertFalse(rs.is_train_platform(bus))
        self.assertTrue(rs.is_train_platform(rail))

    def test_snapped_points_stand_on_the_standard_edge(self):
        for name in ("vinnytsia", "kozyatyn", "kyiv_pas", "hk_hln", "passau"):
            edge = rs.norm(COUNTRY[name])[0]
            st = stations_of(name)[0]
            checked = 0
            for pl in st.platforms:
                for i in np.flatnonzero(pl.snapped)[::7]:
                    track = next(xy for tid, xy in st.tracks if True) if False else None
                    near = min(dist(xy, pl.ring[i]) for _tid, xy in st.tracks)
                    self.assertAlmostEqual(near, edge, delta=0.06, msg=f"{name} {pl.id}")
                    checked += 1
            self.assertGreater(checked, 20, name)

    def test_a_long_lines_far_bridge_does_not_take_it_from_the_station(self):
        # one feature 13 km long with a bridge 5 km from the station, no vertex near it: here it is a track on the ground
        line = np.array([[-9000.0, 3000.0], [-3000.0, 10.0], [4000.0, 10.0]])
        L = float(np.hypot(6000.0, 2990.0)) + 7000.0
        far = [(0.2, 0.203, 1.0)]
        (xy, lv, _mid), = rs.track_parts(line, far, (0.0, 0.0), 470.0)
        self.assertEqual(lv, 0.0)
        self.assertAlmostEqual(xy[0][0], -469.89, places=1)
        self.assertAlmostEqual(xy[-1][0], 469.89, places=1)
        self.assertTrue(np.allclose(xy[:, 1], 10.0))
        at = float(np.hypot(6000.0, 2990.0)) + 3000.0           # (the station's own place along the line)
        short = [((at - 10.0) / L, (at + 10.0) / L, 1.0)]       # a street under it: still a track on the ground
        self.assertEqual(rs.track_parts(line, short, (0.0, 0.0), 470.0)[0][1], 0.0)
        viaduct = [((at - 400.0) / L, (at + 400.0) / L, 1.0)]   # most of it here on a viaduct: at that level
        self.assertEqual(rs.track_parts(line, viaduct, (0.0, 0.0), 470.0)[0][1], 1.0)
        two = [((at - 400.0) / L, at / L, 1.0), (at / L, (at + 400.0) / L, 2.0)]        # ... or at two levels, half each
        self.assertIn(rs.track_parts(line, two, (0.0, 0.0), 470.0)[0][1], (1.0, 2.0))
        self.assertEqual(rs.track_parts(line, far, (0.0, 900.0), 470.0), [])
        bunched = np.vstack([[[-900.0, 10.0]], np.column_stack([np.arange(300.0, 460.0, 5.0), np.full(32, 10.0)]),
                             [[900.0, 10.0]]])          # points close together at one end: the middle is still the middle
        self.assertTrue(np.allclose(rs.track_parts(bunched, [], (0.0, 0.0), 470.0)[0][2], (0.0, 10.0)))
        whole = np.array([[-50.0, 0.0], [0.0, 3.0], [60.0, 5.0]])
        self.assertTrue(np.allclose(rs.track_parts(whole, [], (0.0, 0.0), 470.0)[0][0], whole))
        loop = np.array([[-900.0, 0.0], [900.0, 0.0], [900.0, 2000.0], [-900.0, -1700.0]])       # twice through
        self.assertEqual(len(rs.track_parts(loop, [], (0.0, 0.0), 470.0)), 2)

    def test_an_s_curved_track_is_the_stations(self):
        # Leuven's: the centroid of a gentle S as if it were a polygon lies far off the line
        class Frame:
            def geodetic_to_enu(self, lat, lon, h):
                return np.asarray(lon), np.asarray(lat), h

        class Rule:
            start, end, value = np.zeros(0), np.zeros(0), np.zeros(0)

            def rows(self, _i):
                return ()

        s = np.array([[-300.0, 0.0], [-100.0, 6.0], [100.0, -6.0], [300.0, 0.1]])

        class Feats:
            attrs = {"subtype": np.array(["rail"]), "class": np.array(["standard_gauge"])}
            rules = {"level": Rule()}
            ids = np.array(["s"])

            def __len__(self):
                return 1

            def boxes(self, _frame):
                return np.array([[-300.0, -6.0, 300.0, 6.0]])

            def parts(self, _i):
                return [[s]]

        self.assertGreater(float(np.hypot(*rs.bs.centroid(s))), 460.0)
        (it,) = rs._station_tracks([], Frame(), [Feats(), None], (0.0, 0.0), 470.0)
        self.assertLess(float(np.hypot(*rs.bs.item_centroid(it))), 1.0)
        self.assertTrue(np.allclose(it["xy"], s))

    def test_links_across_the_tracks(self):
        kinds = {n: sorted(l.kind for l in stations_of(n)[0].links) for n in COUNTRY}
        # Vinnytsia: an underpass with stairs at both ends; Kozyatyn: a footbridge with stairs
        vin = [l for l in stations_of("vinnytsia")[0].links if l.kind == "under"]
        self.assertTrue(vin and len(vin[0].steps) >= 2)
        koz = [l for l in stations_of("kozyatyn")[0].links if l.kind == "over"]
        self.assertTrue(koz and len(koz[0].steps) >= 1)
        kyiv = stations_of("kyiv_pas")[0].links
        self.assertGreaterEqual(sum(l.kind == "under" for l in kyiv), 2)
        self.assertGreaterEqual(sum(l.kind == "over" for l in kyiv), 1)
        self.assertIn("over", kinds["passau"])
        self.assertIn("over", kinds["pardubice"])
        self.assertIn("under", kinds["pardubice"])
        for n in COUNTRY:
            for l in stations_of(n)[0].links:
                self.assertTrue(l.crosses, n)           # (every link crosses a track)

    def test_road_bridge_pavement_is_no_link(self):
        items = [dict(i) for i in items_of("kyiv_pas")]
        before = len(stations_of("kyiv_pas", items)[0].links)
        walk = {"layer": "roads", "id": "zz", "cls": "footway", "sub": "road", "name": "", "tags": {}, "kind": "line",
                "level": 1.0, "subclass": "sidewalk", "xy": np.array([[-30.0, 20.0], [30.0, 20.0]])}
        self.assertEqual(len(stations_of("kyiv_pas", items + [walk])[0].links), before)

    def test_deterministic(self):
        for name in ("vinnytsia", "kyiv_pas"):
            self.assertEqual(signature(stations_of(name)), signature(stations_of(name)))
            rev = list(reversed(items_of(name)))                        # (the order of the items does not matter)
            self.assertEqual(signature(stations_of(name)), signature(stations_of(name, rev)))

    def test_no_track_no_station(self):
        items = [i for i in items_of("kalynivka") if not (i["layer"] == "roads" and i["sub"] == "rail")]
        self.assertEqual(stations_of("kalynivka", items), [])

    def test_a_station_with_no_platform_gets_one_along_its_track(self):
        items = [i for i in items_of("kalynivka") if i["cls"] != "platform"]
        sts = stations_of("kalynivka", items)
        self.assertEqual(len(sts), 1)
        st = sts[0]
        self.assertTrue(st.synth)
        self.assertEqual(len(st.platforms), 1)
        pl = st.platforms[0]
        self.assertFalse(pl.mapped)
        self.assertGreater(bs.area(pl.ring), 300.0)
        edge = rs.norm("UA")[0]
        near = [min(dist(xy, pl.ring[i]) for _tid, xy in st.tracks) for i in np.flatnonzero(pl.snapped)]
        self.assertTrue(near)
        for d in near:
            self.assertAlmostEqual(d, edge, delta=0.1)

    def test_norms(self):
        self.assertAlmostEqual(rs.norm("UA", 5)[1], 1.10)
        self.assertAlmostEqual(rs.norm("UA", 1)[1], 0.20)
        self.assertAlmostEqual(rs.norm("CZ", 5)[0], 1.67)
        self.assertEqual((rs.norm("BE", 5)[1], rs.norm("BE", 2)[1]), (0.76, 0.55))
        self.assertEqual(rs.norm(None, 5), (rs.EDGE_M["default"], rs.HEIGHT_M["default"]["high"]))

    def test_height_tag(self):
        pl = rs.Platform("x", np.zeros((3, 2)), {"height": "0.55"})
        self.assertAlmostEqual(pl.height_tag, 0.55)
        self.assertIsNone(rs.Platform("x", np.zeros((3, 2)), {"height": "7"}).height_tag)    # (not metres of a platform)
        self.assertIsNone(rs.Platform("x", np.zeros((3, 2)), {}).height_tag)


class ShortReadTest(unittest.TestCase):
    """A station laid out from short reads, or not at all, is not one a kept block or tile may be built with."""

    def test_stand_in_cells_are_remembered_as_such(self):
        import mapcells
        import revisit
        from unittest import mock
        short = [True]

        def load(md, cells, names):
            if short[0]:
                revisit.fault(here=True)
            return []
        group, frame = [(-76.61, 39.29)], geodesy.EnuFrame(39.29, -76.61)
        rs._memo.clear()
        rs._short.clear()
        self.addCleanup(rs._memo.clear)
        self.addCleanup(rs._short.clear)
        with mock.patch.object(mapcells, "load_cells", side_effect=load) as loads, \
                mock.patch("countrybounds.bundled", side_effect=OSError):
            for at, cells_short, complete, reads in ((0, True, False, 1), (10, False, False, 1), (40, True, False, 2),
                                                     (80, False, True, 3), (300, True, True, 3)):
                short[0] = cells_short
                with mock.patch.object(rs.time, "monotonic", return_value=1000.0 + at), revisit.scope() as b:
                    rs._group(None, frame, group)
                self.assertEqual((b.complete, loads.call_count), (complete, reads), at)

    def test_an_error_is_a_fault(self):
        import revisit
        from unittest import mock
        with mock.patch.object(rs.fast, "_ef", mock.Mock(rail_station_groups=mock.Mock(side_effect=MemoryError))), \
                mock.patch.object(rs, "_seeds_near", return_value=True), mock.patch.object(rs.fast, "require"), \
                self.assertLogs("earthd.railstations", "WARNING"), \
                revisit.scope() as b:
            self.assertEqual(rs.stations_near(object(), None, (0, 0, 1, 1)), [])
        self.assertFalse(b.complete)


class SeedLayerTest(unittest.TestCase):
    """The kernel is asked only where a layer may hold a station point; the answer is its own over every cell."""

    BOX = (-200.0, -200.0, 200.0, 200.0)

    def setUp(self):
        self.frame = geodesy.EnuFrame(39.29, -76.61)

    @staticmethod
    def layer(classes, col=None):
        import mapgeom
        n = len(classes)
        k = np.arange(n + 1)
        return mapgeom.Features("infrastructure", np.array([f"i{i}" for i in range(n)], "U4"), np.zeros(n, np.uint8),
                                k, k, k, np.tile([-76.61, 39.29], (n, 1)).astype(np.float64),
                                attrs={"class": np.array(classes, "U40") if col is None else col})

    def both(self, feats, short=False):
        """((found, complete) now, (found, complete) of the kernel alone, times it was asked now)."""
        import revisit
        from types import SimpleNamespace
        from unittest import mock

        def cell(_key, layers, kind):
            self.assertEqual(tuple(layers), ("infrastructure",))
            if short:
                revisit.fault(here=True)
            return SimpleNamespace(layers={"infrastructure": feats} if feats is not None else {})
        md, ef = SimpleNamespace(cell=cell), rs.fast._ef
        st = SimpleNamespace(hub=(0.0, 0.0), platforms=[])
        out = []
        with mock.patch.object(rs, "_group", lambda _md, _frame, _group: [st]):
            with mock.patch.object(ef, "rail_station_groups", wraps=ef.rail_station_groups) as asked, \
                    revisit.scope() as b:
                out.append(rs.stations_near(md, self.frame, self.BOX))
            out[0] = out[0], b.complete
            with revisit.scope() as b:
                found = ef.rail_station_groups(md, self.frame, self.BOX, False, rs._group)
                out.append(ef.rail_stations_near(found, self.frame, self.BOX))
            out[1] = out[1], b.complete
        return out[0], out[1], asked.call_count

    def test_each_station_class_reaches_the_kernel_and_no_other(self):
        for classes, stations in ((["bus_stop", "railway_station"], 1), (["railway_halt", "bus_stop"], 1),
                                  (["bus_stop", "railway_station_x", "Railway_halt", "railway_halt ", ""], 0),
                                  ([], 0), (None, 0)):
            for short in (False, True):
                with self.subTest(classes=classes, short=short):
                    now, old, asked = self.both(None if classes is None else self.layer(classes), short)
                    self.assertEqual(now, old)
                    self.assertEqual((len(now[0]), now[1], asked), (stations, not short, stations))

    def test_a_replaced_class_column_is_read_again(self):
        feats = self.layer(["bus_stop"])
        for cls, stations in (("bus_stop", 0), ("railway_halt", 1), ("bench", 0)):
            feats.attrs["class"] = np.array([cls])
            now, old, asked = self.both(feats)
            self.assertEqual((now, len(now[0]), asked), (old, stations, stations), cls)
        del feats.attrs["class"]
        self.assertEqual(self.both(feats), (([], True), ([], True), 0))

    def test_a_column_of_another_type_is_the_kernels_to_read(self):
        class Odd(list):
            vals = ("bus_stop",)            # (not what a text column's vals are)
        for col in (np.array(["railway_halt"], object), ["railway_halt"], Odd(["railway_halt"])):
            now, old, asked = self.both(self.layer(["railway_halt"], col))
            self.assertEqual((now, len(now[0]), asked), (old, 1, 1), type(col))

    def test_a_text_column_is_asked_by_its_distinct_texts(self):
        import mapgeom
        from unittest import mock

        class TextCol:
            def __init__(self, vals, at):
                self.vals, self.at = vals, at

            def __iter__(self):
                return (np.str_(self.vals[k]) for k in self.at)
        with mock.patch.object(mapgeom, "TextCol", TextCol, create=True):
            for vals, at, stations, asks in ((("bench", "railway_halt"), (0, 1), 1, 1),
                                             (("bench", "tree"), (0, 1), 0, 0),
                                             (("bench", "railway_station"), (0, 0), 0, 1)):    # (a text no row has now)
                now, old, asked = self.both(self.layer(["", ""], TextCol(vals, at)))
                self.assertEqual((now, len(now[0]), asked), (old, stations, asks), vals)


class SnapTest(unittest.TestCase):
    def test_a_platform_mapped_to_the_axis_ends_on_the_edge(self):
        track = [("t", np.array([[0.0, 0.0], [100.0, 0.0]]))]
        ring = np.array([[10.0, 0.5], [90.0, 0.5], [90.0, 5.0], [10.0, 5.0]])          # (the edge runs 0.5 m off the axis)
        out, snapped, tidx = rs.snap_edges(ring, track, 1.7)
        self.assertTrue(snapped.any())
        np.testing.assert_allclose(out[snapped][:, 1], 1.7, atol=1e-6)
        self.assertTrue((out[~snapped][:, 1] >= 4.9).all())                            # (the back is as mapped)

    def test_the_far_side_stays(self):
        track = [("t", np.array([[0.0, 0.0], [100.0, 0.0]]))]
        ring = np.array([[10.0, 20.0], [90.0, 20.0], [90.0, 25.0], [10.0, 25.0]])      # (20 m away: another track's)
        out, snapped, _ = rs.snap_edges(ring, track, 1.7)
        self.assertFalse(snapped.any())

    def test_an_edge_beside_a_curve_follows_it(self):
        t = np.linspace(0.0, np.pi / 2, 60)
        axis = np.c_[200.0 * np.sin(t), 200.0 * (1 - np.cos(t))]                      # an arc of 200 m
        n = np.c_[-np.cos(t) * 0 + np.sin(np.pi / 2 - t) * 0, np.ones_like(t)]
        track = [("t", axis)]
        inner = axis + np.c_[-np.sin(t + np.pi / 2 - np.pi / 2) * 0, np.zeros_like(t)]
        # a platform ring 3 m to the left of the arc (its centre side)
        left = np.c_[-np.sin(np.pi / 2 - t) * 0 - np.cos(t) * 0, np.zeros_like(t)]
        tx, ty = np.cos(t), np.sin(t)
        ring = np.vstack((axis + np.c_[-ty, tx] * 3.0, (axis + np.c_[-ty, tx] * 8.0)[::-1]))
        out, snapped, tidx = rs.snap_edges(ring, track, 1.7)
        pts = out[snapped]
        self.assertGreater(len(pts), 20)
        d = np.array([bs.dist_to_path(axis, p) for p in pts])
        np.testing.assert_allclose(d, 1.7, atol=0.05)


class RoadFitTest(unittest.TestCase):
    """BNE_RAIL_ROAD_FIT (railstations.ROAD_FIT): Hahnstaetten's bare station node (public_transport=no, no platform mapped)
    got a 250 m platform worked out along its track, straight across the level crossing of the main street 90 m away
    (the user's report r92, 2026-11-17)."""

    def stations(self, fit, items=None):
        from unittest import mock
        with mock.patch.object(rs, "ROAD_FIT", fit):
            return rs.stations(items if items is not None else items_of("hahnstaetten"), "DE")

    @staticmethod
    def carriageways(items):
        import roads
        return {it["id"]: (np.asarray(it["xy"], np.float64), roads.STYLE[it["cls"]][0] / 2.0) for it in items
                if it["layer"] == "roads" and it["sub"] != "rail" and it["cls"] in roads.STYLE
                and it["cls"] not in rs.WALK_CLEAR_CLASSES and float(it.get("level") or 0.0) == 0.0}

    def with_passengers(self):
        out = []
        for it in items_of("hahnstaetten"):
            if it["layer"] == "infrastructure" and it["cls"] == "railway_station":
                it = dict(it, tags={k: v for k, v in it["tags"].items() if k != "public_transport"})
            out.append(it)
        return out

    def test_off_the_platform_crosses_the_street(self):
        import roads
        sts = self.stations(False)
        self.assertEqual(len(sts), 1)
        pl = sts[0].platforms[0]
        self.assertFalse(pl.mapped)
        self.assertTrue(roads._on_carriageways(pl.ring, self.carriageways(items_of("hahnstaetten")), 0.0).any(),
                        "today's platform lies on the street (the report)")

    def test_no_platform_for_a_station_without_passengers(self):
        self.assertEqual(self.stations(True), [])

    def test_a_worked_out_platform_stops_short_of_the_roads(self):
        import roads
        items = self.with_passengers()
        sts = self.stations(True, items)
        self.assertEqual(len(sts), 1)
        pl = sts[0].platforms[0]
        self.assertFalse(pl.mapped)
        self.assertFalse(roads._on_carriageways(pl.ring, self.carriageways(items), rs.ROAD_CLEAR_M - 0.05).any(),
                         "clear of every carriageway and its footways")
        tid, xy = pl.tracks[0]
        edge = rs.norm("DE")[0]
        near = [dist(xy, pl.ring[i]) for i in np.flatnonzero(pl.snapped)]
        self.assertGreater(len(near), 10)
        np.testing.assert_allclose(near, edge, atol=0.1)
        side = pl.ring[pl.snapped]
        self.assertGreaterEqual(float(np.max(np.hypot(*(side - side[0]).T))), rs.SYNTH_MIN_M)
        self.assertEqual(signature(sts), signature(self.stations(True, list(reversed(items)))), "deterministic")

    def test_a_walkway_across_cuts_it_one_beside_does_not(self):
        line = np.c_[np.arange(50.0, 251.0, 2.0), np.zeros(101)]
        out = np.tile([0.0, 1.0], (len(line), 1))
        ss = line[:, 0] - 50.0

        def way(cls, xy):
            return {"layer": "roads", "sub": "road", "cls": cls, "xy": np.asarray(xy, np.float64), "tags": {},
                    "level": 0.0, "id": f"{cls}{xy[0]}"}
        keep = rs._off_roads(line, out, 1.7, [way("footway", [(10.0, 4.0), (290.0, 4.0)])], ss, 50.0)
        self.assertEqual(len(keep), len(line), "a footway along the platform's back leaves it whole")
        keep = rs._off_roads(line, out, 1.7, [way("footway", [(150.0, -20.0), (150.0, 20.0)])], ss, 20.0)
        self.assertLess(float(line[keep[-1], 0]), 150.0 - 1.0 - rs.WALK_CLEAR_M + 0.01)
        self.assertGreaterEqual(float(line[keep[-1], 0] - line[keep[0], 0]), rs.SYNTH_MIN_M)
        self.assertIsNone(rs._off_roads(line, out, 1.7, [way("residential", [(x, -20.0), (x, 20.0)])
                                                         for x in (70.0, 100.0, 130.0, 160.0, 190.0, 220.0)], ss, 50.0),
                          "streets every 30 m: no run long enough")


if __name__ == "__main__":
    unittest.main()
