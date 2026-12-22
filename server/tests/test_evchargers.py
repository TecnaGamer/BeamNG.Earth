"""EV chargers (the user, 2026-10-29: "real life ev stations mapped like the gas stations are but using beam assets to
have real recharging in the game"): charger sites from Overture's places and OpenStreetMap's charging stations, their
layout, and their records in the road tiles."""
import os
import sys
import dataclasses
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import mapgeom as mg  # noqa: E402

import evchargers as ev  # noqa: E402
import gasstations as gs  # noqa: E402
import roads  # noqa: E402
from test_gasstations import FRAME, FakeMD, feats, flat, station_md  # noqa: E402


def places(rows):
    """Overture places [(id, (x, y), {attrs})], open unless said."""
    return feats("places", [(i, xy, {"operating_status": "open", **a}) for i, xy, a in rows], mg.POINT)


def osm_row(oid, x, y, name="", brand=""):
    """An osmfuel row of an OSM charging station at (x, y) in FRAME."""
    la, lo, _ = FRAME.enu_to_geodetic(x, y, 0.0)
    return {"id": oid, "amenity": "charging_station", "name": name, "brand": brand,
            "bbox": (float(lo), float(la), float(lo), float(la))}


class PlaceCandidatesTest(unittest.TestCase):
    def test_candidate_rows_from_fixed_width_and_object_columns(self):
        columns = {
            "basic_category": ["gas_station", "gas_station", "shop", "shop", "cafe", "ev_charging_station"],
            "taxonomy": ["", "", "fueling_station", "", "", ""],
            "operating_status": ["open", "closed", "open", "", "open", ""],
            "brand_wikidata": ["Q458363", "", "", "", "unknown", ""],
            "brand_name": ["", "", "BP Pulse", "\x1cWawa\u00a0", "Shell", ""],
            "name": ["充電", "Closed", "Station", "Store", "Cafe", "EV"],
        }
        for dtype in (str, object, ">U32"):
            with self.subTest(dtype=dtype):
                f = places([(str(i), (i, 1), {}) for i in range(6)])
                f.attrs = {k: np.array(v, dtype=dtype) for k, v in columns.items()}
                f.attrs["confidence"] = np.asarray([.8, 1, .2, 0, 0, 1], np.float32)
                self.assertEqual(gs._candidates(f), [
                    (0, (True, True, False), .8, "充電", "", "Q458363", ""),
                    (2, (True, False, False), .2, "Station", "BP Pulse", "", ""),
                    (3, (False, False, True), 0., "Store", "\x1cWawa\u00a0", "", "")])
                self.assertEqual(ev._ev_candidates(f), [(0, "充電", ""), (2, "Station", "BP Pulse"), (5, "EV", "")])

    def test_unaligned_unicode_still_uses_the_place_values(self):
        f = places([("a", (0, 1), {}), ("b", (1, 1), {})])
        dtype = np.dtype("U20")
        category = np.ndarray(2, dtype, buffer=bytearray(1 + 2 * dtype.itemsize), offset=1)
        category[:] = ["gas_station", "ev_charging_station"]
        f.attrs = {"basic_category": category}
        self.assertEqual(gs._candidates(f), [(0, (True, False, False), 1., "", "", "", "")])
        self.assertEqual(ev._ev_candidates(f), [(1, "", "")])

    def test_internal_nul_is_not_padding_and_short_columns_fail(self):
        f = places([(str(i), (i, 1), {}) for i in range(3)])
        f.attrs = {"basic_category": np.array(["gas_station\0other", "gas_station", "shop"]),
                   "name": np.array(["", "Shell\0Recharge", "Other"]),
                   "confidence": np.array(["", "invalid", ""])}
        self.assertEqual(gs._candidates(f), [(1, (True, False, False), 1., "Shell\0Recharge", "", "", "")])
        self.assertEqual(ev._ev_candidates(f), [(1, "Shell\0Recharge", "")])
        short = places([("a", (0, 1), {}), ("b", (1, 1), {})])
        short.attrs["basic_category"] = np.array(["gas_station"])
        with self.assertRaises(IndexError):
            gs._candidates(short)
        self.assertNotIn("_fuel_candidates", short.__dict__)


class ChargerSitesTest(unittest.TestCase):
    def test_overture_charger_pins(self):
        L = places([("pla-ev", (100.0, 100.0), {"basic_category": "ev_charging_station", "name": "ChargePoint"}),
                    ("pla-gas", (300.0, 100.0), {"basic_category": "gas_station", "name": "Sunoco"}),
                    ("pla-shut", (500.0, 100.0), {"basic_category": "ev_charging_station", "name": "Gone",
                                                  "operating_status": "permanently_closed"})])
        pins = ev.charger_pins(FRAME, [L])
        self.assertEqual([p[0] for p in pins], ["pla-ev"])
        self.assertAlmostEqual(pins[0][1], 100.0, places=1)

    def test_ev_gas_listing_is_a_charger(self):
        # a charger Overture filed as a gas station (Shell Recharge) is a charger site, never a fuel station
        L = places([("pla-sr", (100.0, 100.0), {"basic_category": "gas_station", "name": "Shell Recharge"})])
        self.assertEqual([p[0] for p in ev.charger_pins(FRAME, [L])], ["pla-sr"])
        self.assertEqual(gs.pins(FRAME, [L]), [])

    def test_candidates_once_per_layer(self):
        # (dev, 2026-11-02: classify over every place of a city cell was ~0.3 s of each road tile) the chargers among a
        # places layer are found once and kept on it, as gasstations._candidates keeps the fuel stations
        L = places([("pla-ev", (100.0, 100.0), {"basic_category": "ev_charging_station", "name": "ChargePoint"})])
        self.assertEqual([p[0] for p in ev.charger_pins(FRAME, [L])], ["pla-ev"])
        self.assertIn("_ev_candidates", L.__dict__)
        L.attrs["basic_category"][0] = "cafe"               # (a second call reads the kept list, not the layer)
        self.assertEqual([p[0] for p in ev.charger_pins(FRAME, [L])], ["pla-ev"])

    def test_merge_across_sources(self):
        pins = [("pla-ev", 100.0, 100.0, "ChargePoint", "")]
        chs = ev.merge(pins, gs._osm_points(FRAME, [[osm_row(7, 130.0, 100.0)]], amenity="charging_station"))
        self.assertEqual(len(chs), 1)
        self.assertEqual(chs[0].records, 2)
        self.assertTrue(chs[0].big, "two records: a big site")
        self.assertEqual(chs[0].name, "ChargePoint")

    def test_network_is_big(self):
        chs = ev.merge([("pla-t", 0.0, 0.0, "Tesla Supercharger", "Tesla")], [])
        self.assertTrue(chs[0].big and chs[0].tesla)
        chs = ev.merge([], gs._osm_points(FRAME, [[osm_row(9, 0.0, 0.0)]], amenity="charging_station"))
        self.assertFalse(chs[0].big, "one unnamed charger: small")
        self.assertFalse(chs[0].tesla)

    def test_far_records_stay_apart(self):
        chs = ev.merge([("a", 0.0, 0.0, "", ""), ("b", 200.0, 0.0, "", "")], [])
        self.assertEqual(len(chs), 2)

    def test_merge_ids_stable(self):
        pins = [("pla-b", 10.0, 0.0, "", ""), ("pla-a", 0.0, 0.0, "", "")]
        osm = gs._osm_points(FRAME, [[osm_row(3, 20.0, 0.0)]], amenity="charging_station")
        a = [(c.id, c.records) for c in ev.merge(pins, osm)]
        b = [(c.id, c.records) for c in ev.merge(list(reversed(pins)), osm)]
        self.assertEqual(a, b)


def bld(bid, cx, cy, w, h):
    ring = np.array([(cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2), (cx + w / 2, cy + h / 2),
                     (cx - w / 2, cy + h / 2), (cx - w / 2, cy - h / 2)], np.float64)
    return gs.Bld(bid, ring, "retail", "", "OpenStreetMap", None)


def charger(big=False, tesla=False, records=1, x=0.0, y=0.0):
    return ev.Charger("evtest", x, y, "Test", "", records, big, tesla)


ROAD = (np.array([(-300.0, 60.0), (300.0, 60.0)]), 4.0)        # a public road 60 m north, 8 m wide
AISLE = np.array([(-100.0, 15.0), (100.0, 15.0)])               # a parking aisle 15 m north of the pin


class LayoutTest(unittest.TestCase):
    def _clear(self, site, blds, roads):
        pts = [(p["x"], p["y"]) for p in site.props] + [(a["x"], a["y"]) for a in site.areas]
        return gs._clear(np.array(pts, np.float64), blds, roads)

    def test_big_row_along_aisle(self):
        site = ev.layout(charger(big=True, records=2), [], [ROAD], [AISLE], "default")
        self.assertEqual((len(site.props), len(site.areas)), (4, 4))
        ys = {round(p["y"], 3) for p in site.props}
        self.assertEqual(len(ys), 1, "a straight row parallel to the aisle")
        self.assertTrue(all(abs(a["y"] - 15.0) < abs(p["y"] - 15.0) for a, p in zip(site.areas, site.props)),
                        "each stall between its charger and the aisle")
        self.assertTrue(all(p["shape"] == ev.CHARGER_SHAPES["default"][0] for p in site.props), "the big model")
        import polygon
        pad = site.pad[0]
        pts = np.array([(p["x"], p["y"]) for p in site.props] + [(a["x"], a["y"]) for a in site.areas])
        self.assertTrue(polygon.contains_points(pad, pts).all(), "the pad covers chargers and stalls")
        self.assertTrue(self._clear(site, [], [ROAD]))

    def test_chargers_face_their_stalls(self):
        site = ev.layout(charger(big=True, records=2), [], [ROAD], [AISLE], "default")
        p, a = site.props[0], site.areas[0]
        f = np.array([a["x"] - p["x"], a["y"] - p["y"]])
        self.assertAlmostEqual(p["yaw"] % 360.0, (gs._yaw(f) + ev.CHARGER_DYAW) % 360.0, places=3)
        self.assertAlmostEqual(a["yaw"] % 360.0, gs._yaw(f) % 360.0, places=3, msg="the area's depth along the stall")

    def test_charge_areas_one_stall(self):
        # (PR #716 review, 2026-11-03: setScale takes half-extents, gasStationMarker.lua passes the scale to
        # overlapsOBB_OBB as half-axes) a row's charge area is its own stall: STALL_M deep, under CHARGER_GAP_M wide,
        # neighbours not overlapping
        site = ev.layout(charger(big=True, records=2), [], [ROAD], [AISLE], "default")
        for a in site.areas:
            self.assertAlmostEqual(2 * a["half"][0], ev.STALL_M, places=6, msg="its depth: one stall")
            self.assertLessEqual(2 * a["half"][1], ev.CHARGER_GAP_M, "its width: within its stall")
        xs = sorted(a["x"] for a in site.areas)
        self.assertTrue(all(b - a >= 2 * site.areas[0]["half"][1] for a, b in zip(xs, xs[1:])), "no overlap")

    def test_kerb_area_one_car(self):
        # the kerbside charge area is one parked car at the road's edge, not half the lane
        road = (np.array([(-300.0, 0.0), (300.0, 0.0)]), 4.0)
        site = ev.layout(charger(x=0.0, y=5.0), [], [road], [], "default")
        for a in site.areas:
            self.assertAlmostEqual(2 * a["half"][0], ev.STALL_M, places=6, msg="a car's length along the road")
            self.assertLessEqual(4.0 - (a["y"] - a["half"][1]), 2.5, "at most a parked car's width into the road")

    def test_tesla_row_of_eight(self):
        site = ev.layout(charger(big=True, tesla=True), [], [ROAD], [AISLE], "default")
        self.assertEqual(len(site.props), 8)

    def test_count_of(self):
        self.assertEqual(ev.count_of(charger()), 2)
        self.assertEqual(ev.count_of(charger(big=True, records=2)), 4)
        self.assertEqual(ev.count_of(charger(big=True, records=3)), 6)
        self.assertEqual(ev.count_of(charger(big=True, records=9)), 8)
        self.assertEqual(ev.count_of(charger(big=True, tesla=True)), 8)

    def test_small_pair_at_pin(self):
        site = ev.layout(charger(), [], [ROAD], [], "default")
        self.assertEqual(len(site.props), 2)
        self.assertTrue(all(p["shape"] == ev.CHARGER_SHAPES["default"][1] for p in site.props), "the small model")
        self.assertTrue(all(np.hypot(p["x"], p["y"]) < 10.0 for p in site.props), "at the pin")
        self.assertTrue(self._clear(site, [], [ROAD]))

    def test_shortened_when_tight(self):
        # walls 3 x 3 m apart east and west of the aisle's stall row leave room for 3 chargers
        blds = [bld("w", -6.6, 7.0, 4.0, 14.0), bld("e", 6.6, 7.0, 4.0, 14.0)]
        site = ev.layout(charger(big=True, records=2), blds, [ROAD], [np.array([(-100.0, 15.0), (100.0, 15.0)])],
                         "default")
        self.assertIsNotNone(site)
        self.assertLess(len(site.props), 4)
        self.assertTrue(self._clear(site, blds, [ROAD]))

    def test_charger_in_garage_skipped(self):
        garage = bld("garage", 0.0, 0.0, 120.0, 120.0)
        self.assertIsNone(ev.layout(charger(), [garage], [ROAD], [], "default"))

    def test_never_on_a_road(self):
        # the pin on a road's centreline: the chargers stand off the carriageway (at its kerb), never on it
        road = (np.array([(-300.0, 0.0), (300.0, 0.0)]), 6.0)
        site = ev.layout(charger(), [], [road], [], "default")
        self.assertIsNotNone(site)
        pts = np.array([(p["x"], p["y"]) for p in site.props])
        self.assertTrue((gs._seg_dist(pts, road[0][:-1], road[0][1:]) >= road[1] + ev.KERB_OFF_M - 1e-6).all())

    def test_kerbside_charger(self):
        # (the 8 sample places, 2026-10-29: 191 of 267 sites skipped, most of them street chargers 0-3 m from the
        # road's edge) a charger by a road stands on the kerb facing it; its car charges parked at the road's edge
        road = (np.array([(-300.0, 0.0), (300.0, 0.0)]), 4.0)
        houses = [bld("h", 0.0, 12.0, 60.0, 8.0)]           # the buildings 8 m behind the kerb
        site = ev.layout(charger(x=0.0, y=5.0), houses, [road], [], "default")
        self.assertIsNotNone(site)
        self.assertEqual(len(site.props), 2)
        for p, a in zip(site.props, site.areas):
            self.assertAlmostEqual(p["y"], 4.0 + ev.KERB_OFF_M, places=3, msg="on the kerb")
            self.assertLess(a["y"], 4.0, "its car at the road's edge")
            self.assertGreater(a["y"], 0.0, "on its own side of the road")
            self.assertAlmostEqual(a["yaw"] % 180.0, 0.0, places=3, msg="parked along the road")
        self.assertEqual(site.pad, [], "no paint: road and sidewalk are paved")
        pts = np.array([(p["x"], p["y"]) for p in site.props])
        self.assertTrue(gs._clear(pts, houses, []), "clear of the buildings")

    def test_kerbside_keeps_driveways_clear(self):
        # (the user, 2026-10-30: "do the driveway fix now") a kerbside charger never stands in a driveway's mouth, nor
        # does the car charging at it: the row slides along the kerb instead
        road = (np.array([(-300.0, 0.0), (300.0, 0.0)]), 4.0)
        drive = np.array([(0.0, 4.0), (0.0, 30.0)])               # a driveway off the road, right at the pin
        site = ev.layout(charger(x=0.0, y=5.0), [], [road], [drive], "default")
        self.assertIsNotNone(site)
        self.assertEqual(site.pad, [], "still a kerbside site")
        pts = np.array([(p["x"], p["y"]) for p in site.props])
        areas = np.array([(a["x"], a["y"]) for a in site.areas])
        self.assertTrue((gs._seg_dist(pts, drive[:-1], drive[1:]) >= ev.DRIVE_CLEAR_M - 1e-6).all(), pts)
        self.assertTrue((np.abs(areas[:, 0]) >= ev.STALL_M / 2 + ev.DRIVE_HALF_M - 1e-6).all(), areas)
        self.assertTrue((np.abs(pts[:, 0]) <= 2 * ev.KERB_GAP_M + ev.KERB_GAP_M).all(), "near its own spot")

    def test_style_shapes_have_chargers(self):
        for style in ("default", "us_east", "europe"):
            self.assertTrue(set(ev.CHARGER_SHAPES[style]) <= set(gs.style_shapes(style)), style)

    def test_reach(self):
        self.assertGreaterEqual(ev.reach_of(charger()), ev.AISLE_REACH_M + ev.STALL_M)


def ev_md(rows, osm=None, buildings=None):
    """A FakeMD with these Overture places, a public road at y = -100 and OSM cells (osm_fuel_cached) of osm rows
    (None: not fetched)."""
    rds = feats("roads", [("r-1", [(-400.0, -100.0), (800.0, -100.0)], {"class": "secondary"})], mg.LINE)
    md = FakeMD({"places": places(rows) if rows else None, "roads": rds, "buildings": buildings})
    md.osm_fuel_cached = lambda key: osm
    return md


class TileTest(unittest.TestCase):
    def test_tile_has_chargers(self):
        pads = []
        md = ev_md([("pla-ev", (100.0, 100.0), {"basic_category": "ev_charging_station", "name": "ChargePoint"})], [])
        recs, _ = gs.tile_sites(FRAME, 0, 0, md, flat, pads=pads)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["energy"], ["electricEnergy"])
        self.assertEqual(recs[0]["name"], "ChargePoint")
        self.assertEqual(len(recs[0]["areas"]), len(recs[0]["props"]))
        self.assertEqual([p[0] for p in pads], [recs[0]["id"]], "its pad for the ground's painters")

    def test_osm_only_charger(self):
        md = ev_md([], [osm_row(5, 100.0, 100.0)])
        recs, _ = gs.tile_sites(FRAME, 0, 0, md, flat)
        self.assertEqual([r["name"] for r in recs], ["EV charger"])

    def test_charger_owned_by_one_tile(self):
        x = roads.TILE - 2.0
        md = ev_md([("pla-ev", (x, 100.0), {"basic_category": "ev_charging_station"})], [])
        a = gs.tile_sites(FRAME, 0, 0, md, flat)[0]
        b = gs.tile_sites(FRAME, 1, 0, md, flat)[0]
        self.assertEqual((len(a), len(b)), (1, 0), "a record in the tile that owns its position only")

    def test_charger_beside_station(self):
        import polygon
        md = station_md()
        md.all["places"] = feats("places", [
            ("pla-1", (240.0, 100.0), {"basic_category": "gas_station", "name": "Speedway", "operating_status": "open"}),
            ("pla-ev", (250.0, 130.0), {"basic_category": "ev_charging_station", "operating_status": "open"})],
            mg.POINT)
        md.osm_fuel_cached = lambda key: []
        pads = []
        recs, _ = gs.tile_sites(FRAME, 0, 0, md, flat, pads=pads)
        fuel = [r for r in recs if "energy" not in r]
        evs = [r for r in recs if r.get("energy") == ["electricEnergy"]]
        self.assertEqual((len(fuel), len(evs)), (1, 1))
        fuel_pad = dict(pads)[fuel[0]["id"]]
        ring = np.stack(roads_xy(fuel_pad[0]), 1)
        pts = np.array([p["pos"][:2] for p in evs[0]["props"]])
        self.assertFalse(polygon.contains_points(ring, pts).any(), "no charger on the forecourt")
        d = gs._seg_dist(pts, ring[:-1], ring[1:])
        self.assertTrue((d <= 12.0).all(), d)

    def test_chargers_without_data(self):
        import revisit
        f0 = revisit.faults()
        recs, _ = gs.tile_sites(FRAME, 0, 0, ev_md([], None), flat)
        self.assertEqual(recs, [])
        self.assertGreater(revisit.faults(), f0, "an unfetched OSM cell: the tile not kept")

    def test_long_building_kept_clear(self):
        # (in game, Berlin, 2026-10-29: chargers drawn inside a block) a building over the charger whose centre is far
        # (an 800 m block, its centre 250 m off) is an obstacle too: no charger inside it
        import polygon
        ring = [(-50.0, 50.0), (750.0, 50.0), (750.0, 150.0), (-50.0, 150.0), (-50.0, 50.0)]
        blds = feats("buildings", [("b-long", ring, {"class": "apartments"})], mg.POLYGON)
        md = ev_md([("pla-ev", (100.0, 100.0), {"basic_category": "ev_charging_station"})], [], buildings=blds)
        recs, _ = gs.tile_sites(FRAME, 0, 0, md, flat)
        pts = np.array([p["pos"][:2] for r in recs for p in r["props"]]).reshape(-1, 2)
        self.assertFalse(len(pts) and polygon.contains_points(np.array(ring), pts).any(), pts)

    def test_no_fuel_station_lost(self):
        md = station_md()
        md.osm_fuel_cached = lambda key: []
        before = gs.tile_sites(FRAME, 0, 0, md, flat)[0]
        md.all["places"] = feats("places", [
            ("pla-1", (240.0, 100.0), {"basic_category": "gas_station", "name": "Speedway", "operating_status": "open"}),
            ("pla-ev", (100.0, 900.0), {"basic_category": "ev_charging_station", "operating_status": "open"})],
            mg.POINT)
        after = gs.tile_sites(FRAME, 0, 0, md, flat)[0]
        self.assertEqual(before, after)
        self.assertEqual([r["name"] for r in after], ["Speedway"])


# --- the weekly station shards: capacity and charge points (Bauer33333 on #716, 2026-11-04: "Almost 3/4 of
# `amenity=charging_station` on OSM got a `capacity=*` tag, same for `man_made=charge_point`")
def ll(x, y):
    la, lo, _ = FRAME.enu_to_geodetic(x, y, 0.0)
    return float(la), float(lo)


def sh_station(x, y, cap, sid="n1"):
    la, lo = ll(x, y)
    return {"id": sid, "kind": "ev", "lat": la, "lon": lo, "name": "", "brand": "", "cap": cap}


class ShardTest(unittest.TestCase):
    def test_count_from_capacity(self):
        self.assertEqual(ev.count_of(dataclasses.replace(charger(), cap=6)), 6)
        self.assertEqual(ev.count_of(dataclasses.replace(charger(big=True), cap=30)), ev.CAP_MAX)
        self.assertEqual(ev.count_of(dataclasses.replace(charger(big=True), cap=1)), 1, "capacity 1 stays 1")
        self.assertEqual(ev.count_of(charger(big=True, records=2)), 4, "no capacity: as before")

    def test_with_shard_takes_the_nearest_station_within_reach(self):
        chs = [charger(x=0.0, y=0.0), dataclasses.replace(charger(x=500.0, y=0.0), id="evother")]
        got = ev.with_shard(chs, [sh_station(20.0, 0.0, 6), sh_station(900.0, 0.0, 3, "n2")], [], FRAME)
        self.assertEqual([c.cap for c in got], [6, None], "a station farther than MERGE_M is not this site's")

    def test_points_go_to_their_nearest_site(self):
        chs = [charger(x=0.0, y=0.0), dataclasses.replace(charger(x=80.0, y=0.0), id="evother")]
        pts = [ll(5.0, 0.0), ll(10.0, 0.0), ll(70.0, 0.0), ll(500.0, 0.0)]
        got = ev.with_shard(chs, [], pts, FRAME)
        self.assertEqual([len(c.points) for c in got], [2, 1], "a neighbour's points are not taken; a far one is no one's")

    def test_chargers_at_their_points(self):
        pts = ((-6.0, 0.0), (-2.0, 0.0), (2.0, 0.0), (6.0, 0.0))
        ch = dataclasses.replace(charger(big=True), points=pts)
        site = ev.layout(ch, [], [ROAD], [AISLE], "default")
        got = sorted((round(p["x"], 1), round(p["y"], 1)) for p in site.props)
        self.assertEqual(got, sorted(pts), "one charger at each mapped point")
        self.assertTrue(all(a["y"] > p["y"] for p, a in zip(site.props, site.areas)), "the stalls toward the aisle")
        self.assertEqual(site.pad, [], "no pad: a mapped site's ground is there already")

    def test_a_point_in_a_building_is_dropped(self):
        pts = ((-6.0, 0.0), (-2.0, 0.0), (2.0, 0.0), (30.0, -30.0))
        ch = dataclasses.replace(charger(big=True), points=pts)
        site = ev.layout(ch, [bld("b1", 30.0, -30.0, 10.0, 10.0)], [ROAD], [AISLE], "default")
        self.assertEqual(len(site.props), 3)

    def test_one_point_left_is_a_row(self):
        ch = dataclasses.replace(charger(big=True, records=2), points=((0.0, 0.0),))
        site = ev.layout(ch, [], [ROAD], [AISLE], "default")
        self.assertEqual(len(site.props), 4, "fewer than 2 points: today's row")

    def test_tile_takes_the_shard(self):
        md = ev_md([("pla-ev", (100.0, 100.0), {"basic_category": "ev_charging_station", "name": "ChargePoint"})], [])
        before, _ = gs.tile_sites(FRAME, 0, 0, md, flat)
        md.station_tags = SimpleNamespace(stations_in=lambda *a: [sh_station(105.0, 100.0, 6)], points_in=lambda *a: [])
        recs, _ = gs.tile_sites(FRAME, 0, 0, md, flat)
        self.assertEqual(len(recs[0]["props"]), 6, "the site's OSM capacity")
        md.station_tags = SimpleNamespace(stations_in=lambda *a: None, points_in=lambda *a: None)
        self.assertEqual(gs.tile_sites(FRAME, 0, 0, md, flat)[0], before, "shards unreachable: as before")

    def test_shard_box_reaches_a_stations_points(self):
        # Codex on #1111 (2026-11-10): a pin matches a shard station up to MERGE_M away, and that station's charge points
        # up to MERGE_M from it, so the tile asks the shards for 2 MERGE_M round the sites' reach, not one
        box = roads.tile_bbox(0, 0)
        x0, y0 = box[0], (box[1] + box[3]) / 2
        ch = charger(big=True, x=x0, y=y0)
        r, m = ev.reach_of(ch), gs.MERGE_M
        sx = x0 - (m - 2.0)
        px = [x0 - min(r + m + 3.0, (m - 2.0) + (m - 1.0)), x0 - min(r + m + 2.0, (m - 2.0) + (m - 1.5))]
        self.assertTrue(all(sx - p <= m and x0 - p > r + m for p in px), "the points: the station's, past one MERGE_M")
        stations, points = [sh_station(sx, y0, 6)], [ll(p, y0) for p in px]
        inb = lambda b, la, lo: b[0] <= la <= b[2] and b[1] <= lo <= b[3]
        md = SimpleNamespace(station_tags=SimpleNamespace(
            stations_in=lambda *b: [s for s in stations if inb(b, s["lat"], s["lon"])],
            points_in=lambda *b: [p for p in points if inb(b, *p)]))
        got = gs._with_shard(FRAME, md, box, [ch])
        self.assertEqual((got[0].cap, len(got[0].points)), (6, 2))


class LevelGroundTest(unittest.TestCase):
    """A row stays on level ground (the user in game, 2026-11-09, Barstow's Supercharger as 12: "some of them are
    sliding off a hill ... it look s silly"; "Do that or just shift them"): it slides along the aisle to where every
    charger and stall is within FLAT_M of the row's middle, else is shortened; a mapped point on a bank is dropped."""

    @staticmethod
    def bank(xs, ys):                  # (flat lot west of x = 10, a bank falling 0.5 m a metre east of it)
        xs = np.asarray(xs, np.float64)
        return np.where(xs > 10.0, -(xs - 10.0) * 0.5, 0.0)

    def heights(self, site):
        pts = np.array([(p["x"], p["y"]) for p in site.props] + [(a["x"], a["y"]) for a in site.areas])
        return self.bank(pts[:, 0], pts[:, 1])

    def test_a_long_row_stays_on_the_lot(self):
        ch = dataclasses.replace(charger(big=True), cap=12)
        site = ev.layout(ch, [], [ROAD], [AISLE], "default", height=self.bank)
        h = self.heights(site)
        self.assertLessEqual(float(np.max(np.abs(h - np.median(h)))), ev.FLAT_M, "every charger on level ground")
        self.assertEqual(len(site.props), 12, "slid along the aisle onto the lot: all 12 kept")

    def test_no_room_on_the_level_shortens(self):
        cliff = lambda xs, ys: np.where(np.abs(np.asarray(xs, np.float64)) > 7.0, -5.0, 0.0)     # (a 14 m level bit)
        ch = dataclasses.replace(charger(big=True), cap=12)
        site = ev.layout(ch, [], [ROAD], [AISLE], "default", height=cliff)
        self.assertLessEqual(len(site.props), 5)
        self.assertTrue(all(abs(p["x"]) <= 7.0 for p in site.props))

    def test_a_point_on_the_bank_is_dropped(self):
        ch = dataclasses.replace(charger(big=True), points=((-6.0, 0.0), (-2.0, 0.0), (2.0, 0.0), (30.0, 0.0)))
        site = ev.layout(ch, [], [ROAD], [AISLE], "default", height=self.bank)
        self.assertEqual(sorted(round(p["x"]) for p in site.props), [-6, -2, 2])

    def test_without_heights_as_before(self):
        ch = dataclasses.replace(charger(big=True), cap=12)
        a = ev.layout(ch, [], [ROAD], [AISLE], "default")
        self.assertEqual(round(np.mean([p["x"] for p in a.props]), 6), 0.0, "centred on the site as before")


def roads_xy(ll):
    """(x, y) in FRAME of a pad's (lat, lon) arrays."""
    la, lo = ll
    e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
    return np.asarray(e, np.float64), np.asarray(n, np.float64)


if __name__ == "__main__":
    unittest.main()
