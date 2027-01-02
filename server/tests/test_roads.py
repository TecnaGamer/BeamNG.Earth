"""Roads near the player (roads.py) and the road surfaces (surface.paint_roads): the class / surface rules,
the polyline helpers, the tile build (clipped, simplified, chunked, deterministic), the Tracker's
send / drop / anchor-change logic, and roads painted into the material grid."""
import asyncio
import json
import os
import sys
import tempfile
import math
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast  # noqa: E402
import geodesy  # noqa: E402
import mapcells  # noqa: E402
import mapgeom  # noqa: E402
import roads  # noqa: E402
import surface as sf  # noqa: E402

LAT, LON = 39.2834, -76.5934
FRAME = geodesy.EnuFrame(LAT, LON, 0.0)
M_LAT = 111320.0
M_LON = 111320.0 * np.cos(np.radians(LAT))


def rules(entries, kind="text"):
    """RuleTable from [(feature, value[, start, end]), ...] (default: covering whole features)."""
    if not entries:
        return mapgeom.RuleTable(np.zeros(0, np.int32), np.zeros(0, "<U8"), np.zeros(0, np.float32), np.zeros(0, np.float32))
    f = np.array([e[0] for e in entries], np.int32)
    v = np.array([e[1] for e in entries], np.float32 if kind == "float" else "<U32")
    a = np.array([e[2] if len(e) > 2 else 0.0 for e in entries], np.float32)
    b = np.array([e[3] if len(e) > 3 else 1.0 for e in entries], np.float32)
    return mapgeom.RuleTable(f, v, a, b)


def features(lines, classes, surfaces=(), widths=(), levels=(), flags=(), ids=None, subtypes=None, subclasses=()):
    """Features of LINE roads; lines: list of [(east m, north m), ...] around (LAT, LON)."""
    coords, part_off, ring_off, coord_off = [], [0], [0], [0]
    for ln in lines:
        for e, n in ln:
            coords.append((LON + e / M_LON, LAT + n / M_LAT))
        coord_off.append(len(coords))
        ring_off.append(len(coord_off) - 1)
        part_off.append(len(ring_off) - 1)
    n = len(lines)
    return mapgeom.Features(
        layer="roads", ids=np.array(ids or [f"id{i:03d}" for i in range(n)]), kind=np.full(n, mapgeom.LINE, np.uint8),
        part_off=np.array(part_off, np.int64), ring_off=np.array(ring_off, np.int64),
        coord_off=np.array(coord_off, np.int64), lonlat=np.array(coords, np.float64),
        attrs={"class": np.array(classes), "subtype": np.array(subtypes or ["road"] * n)},
        rules={"surface": rules(list(surfaces)), "width": rules(list(widths), "float"),
               "level": rules(list(levels), "float"), "flags": rules(list(flags)),
               "subclass": rules(list(subclasses))})


def flat(lat, lon):
    return np.full(np.shape(lat), 10.0)



def _seg_dist(p, line):
    """Distance from points p (m, 2) to a polyline (k, 2)."""
    a, b = line[:-1], line[1:]
    ab = b - a
    L2 = np.maximum((ab ** 2).sum(1), 1e-12)
    t = np.clip(((p[:, None, :] - a[None]) * ab[None]).sum(2) / L2[None], 0, 1)
    q = a[None] + t[..., None] * ab[None]
    return np.hypot(*(p[:, None, :] - q).transpose(2, 0, 1)).min(axis=1)


def _crosses(a, b, line):
    """Whether segment a-b crosses the polyline (k, 2)."""
    P, Q = line[:-1], line[1:]

    def side(p, q, x):
        return (q[..., 0] - p[..., 0]) * (x[..., 1] - p[..., 1]) - (q[..., 1] - p[..., 1]) * (x[..., 0] - p[..., 0])
    d1, d2 = side(P, Q, a), side(P, Q, b)
    d3, d4 = side(a, b, P), side(a, b, Q)
    return bool(((d1 * d2 < 0) & (d3 * d4 < 0)).any())


class WalkLevelTest(unittest.TestCase):
    def test_sidewalk_stops_at_a_wall(self):
        """A sidewalk along y = 6 at the road's level 10 m: where the ground under it climbs a wall (x 30..50) it stops."""
        run = np.c_[np.arange(0.0, 81.0, 2.0), np.full(41, 6.0), np.full(41, 10.0)]

        def elev(la, lo):
            e = (np.asarray(lo) - LON) * M_LON
            return 10.0 + 0.3 * np.sin(e / 7.0) + np.where((e > 30) & (e < 50), 4.0, 0.0)
        pieces = roads._on_level(FRAME, elev, run)
        self.assertEqual(len(pieces), 2)
        self.assertLess(pieces[0][-1, 0], 31.0)
        self.assertGreater(pieces[1][0, 0], 49.0)
        self.assertEqual(len(roads._on_level(FRAME, lambda la, lo: np.full(np.shape(la), 10.4), run)), 1)

class RulesTest(unittest.TestCase):
    def test_surface_kind(self):
        self.assertEqual(roads.surface_kind("residential", None), "paved")
        self.assertEqual(roads.surface_kind("track", None), "dirt")
        self.assertEqual(roads.surface_kind("track", "asphalt"), "paved")
        self.assertEqual(roads.surface_kind("primary", "gravel"), "gravel")
        # (generic "unpaved" on a road cars use: gravel; on a track: dirt, 2026-11-03)
        self.assertEqual(roads.surface_kind("primary", "unpaved"), "gravel")
        self.assertEqual(roads.surface_kind("track", "unpaved"), "dirt")
        self.assertEqual(roads.surface_kind("unclassified", "ground"), "dirt")
        # the detail after a colon (or a second value after a semicolon) does not lose the base surface: İzmir's
        # sett streets were drawn as dirt/gravel tracks (2026-10-22)
        for v in ("cobblestone:flattened", "sett:pattern", "paving_stones:30", "sett;asphalt"):
            self.assertEqual(roads.surface_kind("residential", v), "cobble", v)
        self.assertEqual(roads.surface_kind("residential", "concrete:lanes"), "paved")
        # interlocking concrete pavers, under the names the map gives them
        for v in ("interlocking_pavers", "interlocking_stones"):
            self.assertEqual(roads.surface_kind("residential", v), "cobble", v)
        # the rock family and grass are unpaved, never a marked asphalt street (gridmap v2's Rock/Grass are
        # TerrainMaterials: a heightfield shader, not something a road decal can carry)
        for v in ("rock", "bedrock", "rocky", "grass", "grass_paver"):
            self.assertEqual(roads.surface_kind("residential", v), "dirt", v)
        for v in ("stone", "stones", "flagstone", "flagstones", "tiles"):     # (OSM: stone paving; PR #971's)
            self.assertEqual(roads.surface_kind("residential", v), "cobble", v)
            self.assertEqual(roads.surface_kind("track", v), "cobble", v)     # (paved, not a dirt track)
        # a value not understood at all is the class's own surface, not the dirt road
        self.assertEqual(roads.surface_kind("residential", "whatever"), "paved")
        self.assertEqual(roads.surface_kind("track", "whatever"), "dirt")
        self.assertEqual(roads.surface_kind("unclassified", "wbm"), "gravel")
        self.assertEqual(roads.surface_kind("unclassified", "laterite"), "gravel")
        self.assertEqual(roads.surface_kind("residential", "interlocking"), "cobble")
        self.assertEqual(roads.surface_kind("primary", "bitumen"), "paved")

    def test_surface_token(self):
        self.assertEqual(roads.surface_token("sett:pattern"), "sett")
        self.assertEqual(roads.surface_token("sett;asphalt"), "sett")
        self.assertEqual(roads.surface_token(" Concrete:Lanes "), "concrete")
        self.assertIsNone(roads.surface_token(None))

    def test_deferred_specs_keep_their_own_surface(self):
        # no mapped width + an urban sample: these go through the deferred (ask) path, which used to reuse the
        # surface token left over from the last feature scanned (Codex on PR #119)
        f = features([[(0, 0), (10, 0)]] * 2, ["residential", "residential"],
                     surfaces=[(0, "concrete"), (1, "asphalt")])
        s = roads.road_specs(f, urban_fn=lambda lat, lon: np.ones(len(lat), bool))
        self.assertEqual([sp.surf for sp in s], ["concrete", "asphalt"])

    def test_sidewalks_follow_the_map_tag(self):
        f = features([[(0, 0), (100, 0)]] * 5, ["residential"] * 5)
        f.attrs["osm_sidewalk"] = np.array(["both", "left", "right", "separate", ""], object)
        town = lambda lat, lon: np.ones(len(lat), bool)                                  # noqa: E731
        s = roads.road_specs(f, urban_fn=town)
        self.assertEqual([roads.has_sidewalks(sp) for sp in s], [True, True, True, False, True])
        self.assertEqual(roads.walk_sides(s[1]), (1,))
        self.assertEqual(roads.walk_sides(s[2]), (-1,))
        self.assertEqual(roads.walk_sides(s[4]), (1, -1))                                # untagged: the town rule
        rural = roads.road_specs(features([[(0, 0), (100, 0)]], ["residential"]))[0]
        self.assertFalse(roads.has_sidewalks(rural))                                     # untagged, rural: none

    def test_limited_access_roads_get_no_sidewalks_in_a_built_up_cover(self):
        # a cloverleaf's ramps (few junctions) and a fast one-way primary beside a town's edge were drawn with
        # sidewalks; a slow one-way primary / trunk, a town street and a tagged sidewalk keep theirs
        classes = ["trunk", "trunk", "primary", "primary", "trunk", "residential", "trunk"]
        f = features([[(0, 0), (100, 0)]] * 7, classes)
        f.rules["oneway"] = rules([(i, 1.0) for i in range(6)], "float")
        f.rules["subclass"] = rules([(0, "link")])
        f.rules["max_speed_kmh"] = rules([(2, 90.0), (3, 50.0), (4, 60.0)], "float")
        f.attrs["osm_sidewalk"] = np.array(["", "", "", "", "", "", "both"], object)
        s = roads.road_specs(f, urban_fn=lambda lat, lon: np.ones(len(lat), bool))
        #                                         ramp   fast-less  90      50    60     street  tagged
        self.assertEqual([roads.has_sidewalks(sp) for sp in s], [False, False, False, True, True, True, True])
        self.assertTrue(s[0].link and s[0].oneway)

    def test_rock_and_grass_live_in_the_ground_layer(self):
        def spec(surf):
            return roads.Spec(6.0, "dirt", False, "residential", False, 2.5, 0, None, surf=surf)

        for v in ("rock", "rocky", "bedrock"):
            self.assertEqual(roads.terrain_surface(spec(v)), "rock", v)
            self.assertEqual(roads.surface_material_kind(spec(v)), "rock", v)
        for v in ("grass", "grass_paver"):
            self.assertEqual(roads.terrain_surface(spec(v)), "grass", v)
            self.assertEqual(roads.surface_material_kind(spec(v)), "grass", v)
        # everything else is drawn as a road decal, with its own mask material
        self.assertIsNone(roads.terrain_surface(spec("asphalt")))
        self.assertEqual(roads.surface_material_kind(spec("asphalt")), "dirt")
        self.assertIsNone(roads.terrain_surface(spec("sett:pattern")))

    def test_concrete_streets_get_gridmap_v2_concrete(self):
        f = features([[(0, 0), (10, 0)]] * 2, ["residential", "secondary"],
                     surfaces=[(0, "concrete"), (1, "asphalt")])
        s = roads.road_specs(f)
        self.assertEqual(s[0].surf, "concrete")
        self.assertEqual(s[0].kind, "paved", "marks, widths and the tyres' feel stay a paved road's")
        self.assertEqual(roads.look_of(s[0])["m"], "m_gm_concrete_plain")
        self.assertEqual(roads.look_of(s[1])["m"], "road_asphalt_2lane")
        self.assertEqual(roads.look_of(s[0])["tl"], roads.LOOK["paved"]["tl"], "the texture length is asphalt's")

    def test_specs_width_and_left_out(self):
        f = features([[(0, 0), (10, 0)]] * 6, ["residential", "footway", "primary", "tertiary", "track", "secondary"],
                     surfaces=[(4, "gravel")], widths=[(2, 14.0)], levels=[(3, 1.0)], flags=[(5, "is_bridge")])
        s = roads.road_specs(f)
        # (rural: edge strips; the frame is Baltimore: the US's measured width, roads.WIDTH_TABLE)
        self.assertEqual(s[0][:2], (roads.WIDTH_TABLE["US"]["residential"][2], "paved"), "rural: measured")
        self.assertIsNone(s[1], "footways left out")
        self.assertEqual(s[2][:2], (14.0, "paved"), "width rule")
        self.assertIsNone(s[3], "off ground level (bridge / tunnel) left out")
        self.assertEqual(s[4][:2], (roads.STYLE["track"][0], "gravel"))
        self.assertIsNone(s[5], "bridge flag left out")

    def test_carriageway_parking_and_strips(self):
        res = roads.STYLE["residential"][0]
        self.assertEqual(roads.carriageway("residential", "paved", True), res + 2 * roads.PARKING_M, "city street: parking")
        self.assertEqual(roads.carriageway("residential", "paved", False), res + 2 * roads.EDGE_STRIP_M, "rural: strips")
        self.assertEqual(roads.carriageway("motorway", "paved", True), 2 * roads.LANE_W["motorway"],
                         "two lanes by default, no parking on motorways")
        self.assertEqual(roads.carriageway("service", "paved", False), roads.STYLE["service"][0], "service: as is")
        self.assertEqual(roads.carriageway("track", "dirt", True), roads.STYLE["track"][0], "dirt: as is")
        self.assertEqual(roads.carriageway("residential", "paved", True, 7.5), 7.5, "a width rule is the carriageway")

    def test_urban_from_land_cover(self):
        f = features([[(0, 0), (10, 0)], [(0, 100), (10, 100)]], ["residential", "residential"], widths=[(1, 9.0)])
        s = roads.road_specs(f, lambda lat, lon: np.ones(np.shape(lat), bool))
        self.assertEqual(s[0][0], roads.WIDTH_TABLE["US"]["residential"][0], "a US town street, parking included")
        self.assertEqual(s[1][0], 9.0, "width rule wins over the parking guess")


class DualCarriagewayTest(unittest.TestCase):
    def feats(self, lines, names, classes=None):
        f = features(lines, classes or ["primary"] * len(lines))
        f.attrs["name"] = np.array(names)
        return f

    def test_divided_road_one_way_each_with_the_other_on_its_left(self):
        # Boston St (Baltimore): two "primary" carriageways 20 m apart, neither one-way in the data
        f = self.feats([[(0, 0), (300, 0)], [(300, 20), (0, 20)], [(0, -80), (300, -80)]],
                       ["Boston Street", "Boston Street", "Boston Street"])
        sp = roads.road_specs(f)
        self.assertTrue(sp[0].oneway and sp[1].oneway, "both carriageways one-way")
        self.assertEqual((sp[0].dir, sp[1].dir), (1, 1), "each runs with the other on its left (driving on the right)")
        self.assertFalse(sp[2].oneway, "a same-named road 80 m off is not a carriageway of it")
        self.assertLess(sp[0].width, roads.carriageway("primary", "paved", False, None, False), "a one-way width")
        lh = roads.road_specs(f, left_hand=True)
        self.assertEqual((lh[0].dir, lh[1].dir), (-1, -1), "driving on the left: the other way")
        ex = roads.extras(sp[0], np.array([[0, 0, 0], [300, 0, 0.0]]), LON)
        self.assertFalse(any(abs(abs(float(pts[0][1])) - roads.CENTRE["gap"]) < 1e-6 for _, _, pts in ex),
                         "no double centre line (a lane line instead)")

    def test_carriageways_never_overlap(self):
        """Two one-way trunk carriageways 9.6 m apart (Munich's McGraw-Graben): each narrower than the gap, not the
        class's 11 m; far apart they keep the class's width."""
        near = self.feats([[(0, 0), (300, 0)], [(300, 9.6), (0, 9.6)]], ["Graben", "Graben"], ["trunk", "trunk"])
        far = self.feats([[(0, 0), (300, 0)], [(300, 30), (0, 30)]], ["Graben", "Graben"], ["trunk", "trunk"])
        sp = roads.road_specs(near)
        for s_ in sp:
            self.assertAlmostEqual(s_.width, 9.6 - roads.DUAL_MIN_MEDIAN_M, delta=0.15)
        w = roads.carriageway("trunk", "paved", False, None, True)
        self.assertTrue(all(abs(s_.width - w) < 1e-9 for s_ in roads.road_specs(far)))

    def test_other_names_and_crossing_roads_untouched(self):
        f = self.feats([[(0, 0), (300, 0)], [(300, 20), (0, 20)], [(150, -100), (150, 100)]],
                       ["Boston Street", "Elliott Street", "Boston Street"])
        self.assertFalse(any(s.oneway for s in roads.road_specs(f)))


class GeometryTest(unittest.TestCase):
    def test_clip(self):
        pts = np.array([[-10.0, 5.0], [20.0, 5.0], [20.0, 30.0], [5.0, 30.0], [5.0, 5.0]])
        pieces = roads.clip_polyline(pts, 0, 0, 10, 10)
        self.assertEqual(len(pieces), 2)
        self.assertTrue(np.allclose(pieces[0], [[0, 5], [10, 5]]))
        self.assertTrue(np.allclose(pieces[1], [[5, 10], [5, 5]]))
        self.assertEqual(roads.clip_polyline(np.array([[20.0, 20], [30, 30]]), 0, 0, 10, 10), [])

    def test_simplify_densify_split(self):
        pts = np.array([[0.0, 0, 0], [10, 0.1, 0], [20, 0, 0], [30, 10, 0]])
        s = roads.simplify(pts, tol=roads.SIMPLIFY_M)      # (BNE_ROAD_SMOOTH=on keeps 0.03 m: roadsmooth.SIMPLIFY_M)
        self.assertEqual(len(s), 3, "the 0.1 m bump goes, the corner stays")
        d = roads.densify(np.array([[0.0, 0, 0], [100, 0, 0]]))
        self.assertTrue((np.diff(d[:, 0]) <= roads.MAX_SPACING + 1e-9).all() and d[-1, 0] == 100)
        chunks = roads.split(np.arange(250 * 3, dtype=float).reshape(250, 3))
        self.assertTrue(all(len(c) <= roads.MAX_NODES for c in chunks))
        self.assertTrue(all(np.array_equal(a[-1], b[0]) for a, b in zip(chunks[:-1], chunks[1:])), "chunks share their ends")
        self.assertEqual(sum(len(c) for c in chunks) - (len(chunks) - 1), 250)

    def test_a_straight_deck_keeps_its_rise(self):
        # Lombard Street, Baltimore 2026-10-20: on xy alone a straight bridge kept its two ends in a tile (both at
        # 22.2 m) and lost the 2.5 m rise between; the abutment's ground stood over the deck and a car drove into it
        x = np.arange(0.0, 160.0, 10.0)
        z = 22.0 + 2.5 * np.sin(np.pi * x / 160.0)
        pts = np.c_[x, np.zeros_like(x), z]
        self.assertEqual(len(roads.simplify(pts)), 2, "xy alone: the ends")
        kept = roads.simplify(pts, ztol=roads.SIMPLIFY_Z_M)
        dense = roads.densify(kept)
        self.assertLess(np.abs(np.interp(x, dense[:, 0], dense[:, 2]) - z).max(), roads.SIMPLIFY_Z_M + 1e-9)
        spec = roads.road_specs(features([[(0, 0), (160, 0)]], ["residential"]))[0]
        chunks = roads._deck_chunks([("b", spec, pts, LON)], (40.0, -50.0, 170.0, 50.0))   # (cut by a tile edge)
        deck = np.concatenate([np.asarray(c["n"]) for c in chunks if c.get("deck") and not c.get("ctx")])
        self.assertLess(np.abs(np.interp(deck[:, 0], x, z) - deck[:, 2]).max(), 0.1, "the deck's rise drawn")

    def test_tiles_near(self):
        ks = roads.tiles_near(0, 0, 300)
        self.assertIn((0, 0), ks)
        self.assertIn((-2, 0), ks)              # its side 256 m away
        self.assertNotIn((2, 0), ks)
        self.assertEqual(roads.tile_distance(0, 0, 10, 10), 0.0)
        self.assertEqual(roads.tile_distance(1, 0, 10, 10), roads.TILE - 10)

    def test_tiles_near_is_a_disc(self):
        # the user, 2026-10-28: "change the quality/view distance radius from a square to a circle": a corner tile
        # within the radius on both axes (Chebyshev 256 m) but 362 m away (Euclidean) is not wanted at 300 m
        ks = roads.tiles_near(0, 0, 300)
        self.assertNotIn((-2, -2), ks)
        self.assertNotIn((1, 1), ks)
        self.assertIn((1, 1), roads.tiles_near(0, 0, 363))
        self.assertAlmostEqual(roads.tile_distance(1, 1, 0, 0), 256 * 2 ** 0.5)
        self.assertAlmostEqual(roads.tile_distance(-2, 0, 0, 0), 256.0)
        # every tile within the radius by the distance the trackers drop by, and none left out
        for x, y, r in ((0.0, 0.0, roads.SEND_M), (130.0, -77.0, 1280.0), (5.0, 250.0, 1600.0)):
            got = set(roads.tiles_near(x, y, r))
            box = {(tx, ty) for tx in range(-12, 13) for ty in range(-12, 13)}
            self.assertEqual(got, {k for k in box if roads.tile_distance(*k, x, y) <= r})
        # fewer tiles than the square of the same radius (~15 % at the road tiles' 640 m, ~18 % at the trees' 1280 m,
        # averaged over the car's place in its tile; the disc's limit is 21 %)
        spots = [(x, y) for x in range(0, 256, 32) for y in range(0, 256, 32)]
        for r, most in ((640.0, 0.88), (1280.0, 0.85)):
            sq = sum(len(range(int((x - r) // 256), int((x + r) // 256) + 1)) *
                     len(range(int((y - r) // 256), int((y + r) // 256) + 1)) for x, y in spots)
            self.assertLess(sum(len(roads.tiles_near(x, y, r)) for x, y in spots), most * sq, r)


class BuildTileTest(unittest.TestCase):
    """The road tiles with their carriageway meshes (BNGE_ROADS_IN_GROUND=0; InGroundTest: the default)."""

    def setUp(self):
        self._rig, roads.ROADS_IN_GROUND = roads.ROADS_IN_GROUND, False

    def tearDown(self):
        roads.ROADS_IN_GROUND = self._rig

    def test_separate_sidewalk_gets_a_kerb_without_a_generated_footpath(self):
        for cls, general, left, right, expected in (
            ("residential", "separate", None, None, {1: roads.SEPARATE_KERB_W, -1: roads.SEPARATE_KERB_W}),
            ("residential", "", "separate", "no", {1: roads.SEPARATE_KERB_W}),
            ("residential", "", "separate", None, {1: roads.SEPARATE_KERB_W, -1: roads.SIDEWALK["w"]}),
            ("residential", "", None, "no", {1: roads.SIDEWALK["w"]}),
            ("living_street", "both", "yes", "separate", {1: roads.SIDEWALK["w"], -1: roads.SEPARATE_KERB_W}),
            ("residential", "both", None, "no", {1: roads.SIDEWALK["w"]}),
            ("residential", "no", None, None, {}),
            ("tertiary", "", "separate", "no", {}),
        ):
            with self.subTest(cls=cls, general=general, left=left, right=right):
                f = features([[(10, 60), (110, 60)]], [cls])
                f.attrs.update(osm_sidewalk=np.array([general], object),
                               osm_sidewalk_left=np.array([left], object), osm_sidewalk_right=np.array([right], object))
                walks = []
                roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool), walks=walks)
                self.assertEqual({w["side"]: w["w"] for w in walks}, expected)
                sp = roads.road_specs(f, urban_fn=lambda la, lo: np.ones(np.shape(la), bool))[0]
                for walk in walks:
                    self.assertEqual(bool(walk.get("kerb_only")), walk["w"] == roads.SEPARATE_KERB_W)
                    y = walk["pts"][:, 1].mean()
                    self.assertAlmostEqual(y, 60 + walk["side"] * (sp.width + walk["w"]) / 2, delta=0.2)

    def test_australian_suburban_kerbs_do_not_depend_on_which_side_has_a_footpath(self):
        f = features([[(10, 60), (110, 60)]], ["residential"])
        f.attrs.update(osm_sidewalk_left=np.array(["separate"]), osm_sidewalk_right=np.array(["no"]))
        urban = lambda la, lo: np.ones(np.shape(la), bool)
        for kerb_tag, sides in (("", {-1, 1}), ("no", {1}), ("flush", {1})):
            f.attrs["osm_kerb_right"] = np.array([kerb_tag])
            walks = []
            roads.build_tile(FRAME, 0, 0, [f], flat, urban, walks=walks, country="AU", left_hand=True)
            self.assertEqual({w["side"] for w in walks if w.get("kerb_only")}, sides)

    def test_explicit_kerbs_and_xsec_separate_sidewalk_apply_outside_australia(self):
        f = features([[(10, 60), (110, 60)]], ["residential"])
        f.attrs["osm_xsec"] = np.array([{"sidewalk": "separate", "kerb": "flush", "kerb:left": "raised"}], object)
        walks = []
        roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool),
                         walks=walks, country="NL")
        self.assertEqual([(w["side"], w.get("kerb_only")) for w in walks], [(1, True)])

    def test_circle_kerbs_use_explicit_sides_and_profile_height(self):
        import roadends
        centre = np.array([50., 80.])
        angles = np.linspace(0., 2 * np.pi, 48, endpoint=False)
        ring = np.c_[centre + 8 * np.c_[np.cos(angles), np.sin(angles)], np.zeros(len(angles))]
        line = np.array([[10., 80., 0.], [50., 80., 0.]])
        rows = [("street", roads.Spec(6., "paved", True, "unclassified"), line, LON)]
        pads = [{"fid": "street", "fills": [ring], "centre": centre, "radius": 8.}]
        box = (0., 0., 100., 100.)
        self.assertEqual(roadends.circle_edges(pads, rows, box, profiles={"street": ((), .1)}), [])
        runs = roadends.circle_edges(pads, rows, box, profiles={"street": ((1,), .1)})
        self.assertTrue(runs)
        self.assertTrue(all(w["h"] == .1 and np.min(w["pts"][:, 1]) >= 80. - 1e-6 for w in runs))

    def test_joined_kerbs_keep_the_profile_height(self):
        def run(start, end, height):
            return dict(pts=np.array([[start, 0., 0.], [end, 0., 0.]]), side=1, fid=start,
                        w=roads.SEPARATE_KERB_W, j=(False, False), open=(True, True),
                        kerb_only=True, h=height)

        first = run(0., 10., 0.10)
        joined = roads.join_walk_ends([first, run(11., 20., 0.10)], [])
        self.assertEqual(len(joined), 1)
        self.assertEqual(joined[0]["h"], 0.10)
        self.assertEqual(len(roads.join_walk_ends([first, run(11., 20., 0.13)], [])), 2)

    def test_australian_kerb_returns_match_the_pavement_corner(self):
        import roadcorners

        f = features([[(20, 100), (120, 100), (220, 100)], [(120, 100), (120, 210)]], ["residential"] * 2)
        f.attrs["osm_sidewalk"] = np.array(["no", "separate"])
        walks, rows = [], []
        roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool),
                         walks=walks, roads_out=rows, country="AU", left_hand=True)
        arcs = {c["road_sides"]: c["arc"] for c in roadcorners.find(rows)}
        kerbs = {w["corner"]["road_sides"]: w["corner"]["arc"] for w in walks if "corner" in w and w.get("kerb_only")}
        self.assertEqual(len(arcs), 2)
        self.assertEqual(set(arcs), set(kerbs))
        for key, arc in arcs.items():
            np.testing.assert_allclose(kerbs[key][:, :2], arc[:, :2])

    def _kerbs_at_a_tee(self, country, sidewalk, kerb=("", "")):
        """(corners, bare kerb runs, bare corner kerbs) of a street ("id000") and its side street, tagged in that order;
        no point of a kerb may lie on a corner's asphalt."""
        import roadcorners
        import sidewalks

        f = features([[(20, 100), (120, 100), (220, 100)], [(120, 100), (120, 210)]], ["residential"] * 2)
        f.attrs.update(osm_sidewalk=np.array(sidewalk, object), osm_kerb=np.array(kerb, object))
        walks, rows = [], []
        roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool), walks=walks,
                         roads_out=rows, country=country, left_hand=country == "AU")
        corners = roadcorners.find(rows)
        self.assertEqual(len(corners), 2)
        bare = [w for w in walks if w.get("kerb_only")]
        self.assertTrue(bare)
        self.assertEqual({w.get("h") for w in bare}, {roads.AU_SUBURBAN_KERB_H if country == "AU" else None})
        runs, arcs = [w for w in bare if "pts" in w], [w for w in bare if "corner" in w]
        lines = [w["pts"] for w in runs] + [sidewalks.run_geometry(w["pts"], w["side"], 2 * w["w"])[1] for w in runs]
        lines += [np.asarray(w["corner"]["outer"]) for w in arcs]
        q = np.vstack([roads.densify(np.c_[np.asarray(p)[:, :2], np.zeros(len(p))], 0.25)[:, :2] for p in lines])
        for c in corners:
            for poly in roadcorners.polygons(c):
                a, b = poly[:, None, :2], np.roll(poly, -1, axis=0)[:, None, :2]
                with np.errstate(divide="ignore", invalid="ignore"):
                    x = a[..., 0] + (q[:, 1] - a[..., 1]) * (b[..., 0] - a[..., 0]) / (b[..., 1] - a[..., 1])
                hit = ((a[..., 1] > q[:, 1]) != (b[..., 1] > q[:, 1])) & (q[:, 0] < x)
                self.assertFalse((hit.sum(axis=0) % 2).any(), "a kerb on the corner's asphalt")
        return corners, runs, arcs

    def _assert_kerbs_go_round(self, country, sidewalk):
        corners, _, arcs = self._kerbs_at_a_tee(country, sidewalk)
        drawn = {w["corner"]["road_sides"]: w["corner"]["arc"] for w in arcs}
        self.assertEqual(set(drawn), {c["road_sides"] for c in corners})
        for c in corners:
            np.testing.assert_allclose(drawn[c["road_sides"]][:, :2], c["arc"][:, :2])

    def test_kerbs_go_round_a_rounded_corner_outside_australia(self):
        self._assert_kerbs_go_round("US", ("separate", "separate"))

    def test_kerbs_go_round_a_rounded_corner_in_australia(self):
        self._assert_kerbs_go_round("AU", ("no", "separate"))

    def _assert_kerbs_stop(self, country, kerbed, sidewalk, kerb=("", "")):
        """Only the street kerbed has kerbs: closed ends at the tangents of its corners, nothing round them."""
        corners, runs, arcs = self._kerbs_at_a_tee(country, sidewalk, kerb)
        self.assertFalse(arcs)
        self.assertEqual({w["fid"] for w in runs}, {kerbed})
        for c in corners:
            for (fid, side), tangent in zip(c["road_sides"], (c["arc"][0], c["arc"][-1])):
                if fid != kerbed:
                    continue
                gap, cap = min((float(np.hypot(*(w["pts"][i, :2] - np.asarray(tangent)[:2]))), w["caps"][i])
                               for w in runs if w["side"] == side for i in (0, -1))
                self.assertAlmostEqual(gap, roads.SEPARATE_KERB_W / 2, delta=0.02)
                self.assertTrue(cap)

    def test_a_kerb_on_one_street_stops_at_the_corner_outside_australia(self):
        self._assert_kerbs_stop("US", "id000", ("separate", "no"))
        self._assert_kerbs_stop("US", "id001", ("no", "separate"))

    def test_a_kerb_on_one_street_stops_at_the_corner_in_australia(self):
        self._assert_kerbs_stop("AU", "id000", ("separate", "separate"), ("", "flush"))
        self._assert_kerbs_stop("AU", "id001", ("separate", "separate"), ("flush", ""))

    def test_neighbouring_cells_draw_the_same_turning_circle(self):
        import drivefeat
        import roadcorners
        import roadends

        # (two streets of other widths end at the circle's node, each in its own cell only: the pad's street is a tie)
        lat, lon, _ = FRAME.enu_to_geodetic(80., 80., 0.)
        node = (123, float(lon), float(lat), {"highway": "turning_circle", "diameter": "20 m"})

        def pads(first):
            west = features([[(20, 80), (80, 80)]], ["residential"], ids=["west"], widths=[(0, 6.5)])
            east = features([[(80, 80), (140, 80)]], ["residential"], ids=["east"], widths=[(0, 8.0)])
            cells = [west, east] if first == "west" else [east, west]
            return [p for p in roadcorners.source(cells, frame=FRAME, bounds=(0, 0, 160, 160))[2] if "drive_pad" in p]

        with mock.patch.object(drivefeat, "ENDS", True), mock.patch.object(roadends, "_nodes_ll", return_value=[node]):
            a, b = pads("west"), pads("east")
        self.assertEqual(len(a), 1)
        self.assertEqual([p["fid"] for p in a], [p["fid"] for p in b])
        for p, q in zip(a, b):
            self.assertEqual(p["radius"], q["radius"])
            np.testing.assert_array_equal(p["fills"][0], q["fills"][0])

    def test_mapped_turning_circle_keeps_its_centre_and_diameter_in_the_road_tile(self):
        import drivefeat
        import roadends

        f = features([[(10, 80), (48, 80)]], ["residential"], widths=[(0, 8.0)])
        lat, lon, _ = FRAME.enu_to_geodetic(50.0, 80.0, 0.0)
        node = (123, float(lon), float(lat), {"highway": "turning_circle", "diameter": "10"})
        for in_ground in (False, True):
            with self.subTest(in_ground=in_ground), mock.patch.object(roads, "ROADS_IN_GROUND", in_ground), \
                    mock.patch.object(drivefeat, "ENDS", True), mock.patch.object(roadends, "_nodes_ll", return_value=[node]):
                walks = []
                f.attrs["osm_sidewalk"] = np.array(["no"])
                rural = []
                roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.zeros(np.shape(la), bool),
                                 walks=rural, country="AU")
                self.assertFalse(rural)
                chunks = roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool),
                                          walks=walks, country="AU")
                fills = [np.asarray(c["poly"]) for c in chunks if c.get("poly") and c["m"] == roads.look_of(roads.road_specs(f)[0])["m"]]
                if in_ground:
                    self.assertFalse(fills)
                else:
                    self.assertTrue(fills)
                    xy = np.vstack(fills)[:, :2]
                    self.assertAlmostEqual(float(xy[:, 0].max()), 55, delta=0.002)
                    self.assertAlmostEqual(float(xy[:, 1].min()), 75, delta=0.002)
                    back = xy[xy[:, 0] >= 50]
                    self.assertTrue(np.all(np.linalg.norm(back - (50, 80), axis=1) <= 5.002))
                self.assertTrue(walks)
                for walk in walks:
                    xy = walk["pts"][:, :2]
                    if walk["w"] != roadends.CIRCLE_KERB_W:
                        continue
                    self.assertAlmostEqual(walk["h"], roads.AU_SUBURBAN_KERB_H)
                    self.assertFalse(np.any((xy[:, 0] < 48) & (np.abs(xy[:, 1] - 80) < 3.9)))

    def test_turning_circle_on_a_through_road_and_away_from_roads(self):
        import drivefeat
        import roadends

        line = np.array([[10., 80., 10.], [95., 80., 10.]])
        rows = [("street", roads.Spec(8., "paved", False, "residential"), line, LON)]
        lat, lon, _ = FRAME.enu_to_geodetic(np.array([50., 50.]), np.array([80., 105.]), 0.0)
        tags = {"highway": "turning_circle", "diameter": "40'"}
        nodes = [(i, float(lo), float(la), tags) for i, (la, lo) in enumerate(zip(lat, lon))]
        with mock.patch.object(drivefeat, "ENDS", True), mock.patch.object(roadends, "_nodes_ll", return_value=nodes):
            pads = roadends.corner_pads(rows, FRAME)
        self.assertEqual(len(pads), 1)
        self.assertNotIn("flare_cuts", pads[0])
        np.testing.assert_allclose(pads[0]["centre"], (50, 80), atol=0.002)
        np.testing.assert_allclose(np.linalg.norm(pads[0]["fills"][0][:, :2] - pads[0]["centre"], axis=1), 6.096)
        nonresidential = [(fid, spec._replace(cls="tertiary"), pts, lon) for fid, spec, pts, lon in rows]
        self.assertFalse(roadends.circle_edges(pads, nonresidential, (0, 0, 100, 100)))
        self.assertEqual(len(roadends.circle_meshes(pads, nonresidential, (0, 0, 100, 100))), 1)

    def test_turning_circle_flare_with_driveways_at_its_centre(self):
        import drivefeat
        import fast
        import roadcorners
        import roadends

        if not hasattr(fast._ef, "drive_circle_flare"):
            self.skipTest("requires rebuilt turning-circle kernel")
        f = features([[(35, 80), (78, 80)], [(80, 80), (110, 80)], [(80, 80), (80, 110)]],
                     ["residential", "service", "service"], ids=["street", "east", "north"],
                     widths=[(0, 6.5)], subclasses=[(1, "driveway"), (2, "driveway")])
        lat, lon, _ = FRAME.enu_to_geodetic(80., 80., 0.)
        node = (123, float(lon), float(lat), {"highway": "turning_circle", "diameter": "20.14 m"})
        with mock.patch.object(drivefeat, "ENDS", True), mock.patch.object(roadends, "_nodes_ll", return_value=[node]):
            _, rows, pads = roadcorners.source([f], frame=FRAME, bounds=(0, 0, 128, 128))
        circles = [pad for pad in pads if pad.get("drive_pad") == 1]
        self.assertEqual([pad["fid"] for pad in circles], ["street"])
        pad = circles[0]
        ring = pad["fills"][0]
        self.assertAlmostEqual(pad["radius"], 10.07)
        self.assertEqual(set(pad["flare_cuts"]), {-1, 1})
        self.assertAlmostEqual(float(ring[:, 0].max()), 90.07, delta=0.002)
        self.assertLess(float(ring[:, 0].min()), 65)
        kerbs = roadends.circle_edges(circles, rows, (0, 0, 128, 128), {"east", "north"}, lowered=True)
        self.assertEqual(len(kerbs), 1)
        self.assertEqual(len(kerbs[0]["drives"]), 2)
        import grading
        line = rows[0][2][:, :2]
        plan = grading.Plan(line, np.full(len(line), 10.), 3.25)
        graded = [p for _, p in roadends.grade(circles, [("street", plan)])]
        self.assertAlmostEqual(graded[0].half, pad["radius"] / 2 + 0.3)
        self.assertGreater(len(graded), 1)
        for point in ring[:, :2]:
            self.assertTrue(any(roads._seg_dist_min(p.xy, point) <= p.half + .001 for p in graded), point)
        opposite = pad["centre"] + np.array([0., pad["radius"] + 2.])
        self.assertFalse(any(roads._seg_dist_min(p.xy, opposite) <= p.half for p in graded))
        from buildings import _area2
        whole = roadends.circle_meshes(circles, rows, (0, 0, 128, 128))
        west = roadends.circle_meshes(circles, rows, (0, 0, 67, 128))
        east = roadends.circle_meshes(circles, rows, (67, 0, 128, 128))
        self.assertTrue(west and east)
        def area(parts):
            return sum(abs(_area2(np.asarray(part["poly"])[:, :2])) for part in parts)
        self.assertAlmostEqual(area(west + east), area(whole), delta=.02)
        self.assertTrue(all(np.asarray(p["poly"])[:, 0].max() <= 67 for p in west))
        self.assertTrue(all(np.asarray(p["poly"])[:, 0].min() >= 67 for p in east))

    def test_a_mapped_circle_on_an_isolated_driveway_still_has_a_pad(self):
        import drivefeat
        import roadends
        line = np.array([[10., 80., 10.], [50., 80., 10.]])
        rows = [("drive", roads.Spec(4., "paved", False, "service"), line, LON)]
        lat, lon, _ = FRAME.enu_to_geodetic(50., 80., 0.)
        nodes = [(1, float(lon), float(lat), {"highway": "turning_circle", "diameter": "10"})]
        with mock.patch.object(drivefeat, "ENDS", True), mock.patch.object(roadends, "_nodes_ll", return_value=nodes):
            pads = roadends.corner_pads(rows, FRAME, {"drive"})
        self.assertEqual([p["fid"] for p in pads], ["drive"])

    def test_dead_end_bulb_extends_into_the_next_tile(self):
        import drivefeat
        import roadends
        boundary = roads.TILE
        street = features([[(boundary - 40., 80.), (boundary - 2., 80.)]], ["residential"], widths=[(0, 6.5)])
        lat, lon, _ = FRAME.enu_to_geodetic(boundary - 2., 80., 0.)
        node = (123, float(lon), float(lat), {"highway": "turning_circle", "diameter": "20"})
        with mock.patch.object(drivefeat, "ENDS", True), mock.patch.object(roadends, "_nodes_ll", return_value=[node]),                 mock.patch.object(roads, "ROADS_IN_GROUND", False):
            after = roads.build_tile(FRAME, 1, 0, [street], flat)
        fills = [np.asarray(c["poly"]) for c in after if c.get("poly")]
        self.assertTrue(fills)
        self.assertAlmostEqual(max(float(p[:, 0].max()) for p in fills), boundary + 8., delta=.02)

    def test_turning_circle_mesh_is_clipped_to_adjacent_tiles_without_overlap(self):
        import drivefeat
        import roadends
        import roadmesh

        boundary = roads.TILE
        radius = 5.
        for distance, expected in ((7., (1, 0)), (2., (1, 1))):
            with self.subTest(distance=distance):
                centre = boundary - distance
                street = features([[(centre - 40, 80), (centre + 20, 80)]], ["residential"], widths=[(0, 8.)])
                lat, lon, _ = FRAME.enu_to_geodetic(centre, 80., 0.)
                node = (123, float(lon), float(lat), {"highway": "turning_circle", "diameter": "10"})
                with mock.patch.object(drivefeat, "ENDS", True), \
                        mock.patch.object(roadends, "_nodes_ll", return_value=[node]):
                    fills = []
                    for tx in (0, 1):
                        chunks = roads.build_tile(FRAME, tx, 0, [street], flat, skin_margin=12.)
                        mat = roads.look_of(roads.road_specs(street)[0])["m"]
                        parts = [np.asarray(c["poly"])[:, :2] for c in chunks if c.get("poly") and c["m"] == mat]
                        for left, right, *_ in roadmesh.ribbons([c for c in chunks if c["n"] and c["m"] == mat]):
                            for part in parts:
                                y = part[:, 1]
                                self.assertTrue(np.all(y >= left[:, 1].min() - .002)
                                                or np.all(y <= right[:, 1].max() + .002))
                        fills.append(parts)
                self.assertEqual(tuple(bool(tile) for tile in fills), expected)
                self.assertLessEqual(np.vstack(fills[0])[:, 0].max(), boundary)
                if fills[1]:
                    self.assertGreaterEqual(np.vstack(fills[1])[:, 0].min(), boundary)
                area = 0.
                for poly in fills[0] + fills[1]:
                    x, y = (poly - (centre, 80.)).T
                    area += abs(np.sum(x * np.roll(y, -1) - y * np.roll(x, -1))) / 2
                expected_area = 2 * (radius * radius * np.arccos(4 / radius) - 4 * np.sqrt(radius * radius - 16))
                self.assertAlmostEqual(area, expected_area, delta=0.5)

    def test_build_clips_and_styles(self):
        f = features([[(-300, 50), (300, 50)], [(100, 10), (100, 200)]], ["primary", "track"])
        surfaces = {l["m"] for l in roads.LOOK.values()} | set(roads.DIRT_MATERIALS)
        chunks = [c for c in roads.build_tile(FRAME, 0, 0, [f], flat) if c["m"] in surfaces]
        # (one surface chunk per road, lines and sidewalks aside; the track's strip in two, cut at the primary it crosses:
        # roads.strip_runs, GitHub #771)
        self.assertEqual(len(chunks), 3, "the primary's chunk and the track's two")
        prim = next(c for c in chunks if c["w"] == roads.STYLE["primary"][0] + 2 * roads.EDGE_STRIP_M)
        xs = [n[0] for n in prim["n"]]
        self.assertAlmostEqual(min(xs), -roads.OVERLAP, delta=0.05)
        self.assertAlmostEqual(max(xs), roads.TILE + roads.OVERLAP, delta=0.05)
        self.assertTrue(all(abs(n[1] - 50) < 0.3 for n in prim["n"]), "on its line (the test helper is spherical: ~0.13 m)")
        self.assertEqual(prim["m"], roads.LOOK["paved"]["m"])
        tracks = [c for c in chunks if c is not prim]
        half = (roads.STYLE["primary"][0] + 2 * roads.EDGE_STRIP_M) / 2
        for t in tracks:
            self.assertFalse(any(abs(n[1] - 50) < half - 0.5 for n in t["n"]), "no strip over the primary's carriageway")
        track = max(tracks, key=lambda c: c["s1"])
        self.assertIn(track["m"], roads.DIRT_VARIATIONS)
        self.assertAlmostEqual(track["tl"], roads.DIRT_LOOK["dirt"]["aspect"] * track["w"], places=2)
        self.assertGreater(track["s1"], track["s0"], "the strip's distance runs along the road")
        self.assertTrue(all(abs(n[2] - 10.0) < 0.05 for n in prim["n"]), "z on the DEM (flat, near the anchor)")

    def test_ramps_one_lane_wide(self):
        f = features([[(0, 0), (100, 0)]] * 3, ["motorway", "motorway", "primary"])
        f.rules["subclass"] = rules([(0, "link"), (2, "link")])
        f.rules["oneway"] = rules([(0, 1.0), (1, 1.0)], "float")
        s = roads.road_specs(f)
        self.assertEqual(s[0].width, roads.LINK_M[1], "a one-way motorway ramp")
        self.assertGreater(s[1].width, 10.0, "the motorway itself")
        self.assertEqual(s[2].width, roads.LINK_M[2], "a two-way slip road")
        self.assertEqual(roads.bridge_specs(features([[(0, 0), (100, 0)]], ["motorway"])), [None])

    def test_motorway_lanes_default_two_in_town_and_country(self):
        """Unknown highways get two lanes; shoulders and urban land cover do not add travel lanes."""
        pts = np.array([(0.0, 0.0, 0.0), (100.0, 0.0, 0.0)])

        def lanes(cls, urban):
            sp = roads.Spec(roads.carriageway(cls, "paved", urban, None, True), "paved", urban, cls, True, 2.5, 1)
            n = len({round(float(line[0][1]), 2) for look, w, line in roads.extras(sp, pts, -100.0)
                     if look.get("kind") == "lane"})
            return n + 1, sp
        n, rural = lanes("motorway", False)
        self.assertEqual(n, 2, "rural motorway carriageway")
        drive = 2 * roads.LANE_W["motorway"]
        self.assertAlmostEqual(rural.width, drive + 2 * roads.SHOULDER_M)
        edges = [line[0][1] for look, w, line in roads.extras(rural, pts, -100.0) if look.get("kind") == "edge"]
        self.assertEqual(sorted(round(abs(y - roads.driving_offset(rural)), 2) for y in edges), [round(drive / 2, 2)] * 2,
                         "edge lines between the lanes and the shoulders")
        self.assertEqual(lanes("motorway", True)[0], 2, "urban motorway carriageway")
        self.assertEqual(lanes("trunk", False)[0], 2, "rural divided trunk")
        # a ramp (one lane, LINK_M): its edge lines a lane apart, not inside the motorway's shoulders (GitHub #107)
        ramp = roads.Spec(roads.LINK_M[1], "paved", False, "motorway", True, 2.5, 1, link=True, lanes=1)
        edges = [line[0][1] for look, w, line in roads.extras(ramp, pts, -100.0) if look.get("kind") == "edge"]
        self.assertAlmostEqual(abs(edges[0] - edges[1]), roads.LINK_LANE_M, places=2)

    def test_divided_trunk_sidewalk_outer_side_only_when_slow(self):
        pts = np.array([(0.0, 0.0, 0.0), (100.0, 0.0, 0.0)])

        def walks(spec, left_hand=False):
            return [line[0][1] for look, w, line in roads.extras(spec, pts, -75.0, left_hand)
                    if look["m"] == roads.SIDEWALK["m"]]
        slow = roads.Spec(7.0, "paved", True, "trunk", True, 2.5, 1, 56.0)
        self.assertEqual(len(walks(slow)), 1)
        self.assertLess(walks(slow)[0], 0, "driving east on the right: the curb is south, the median north")
        self.assertGreater(walks(slow._replace(dir=-1))[0], 0)
        self.assertGreater(walks(slow, left_hand=True)[0], 0)
        self.assertEqual(walks(slow._replace(kmh=100.0)), [], "an expressway carriageway: none")
        self.assertEqual(walks(slow._replace(kmh=None)), [], "unknown limit and junctions: none")
        self.assertEqual(len(walks(slow._replace(kmh=None, gap=50.0))), 1, "no limit, a junction every block")
        self.assertEqual(walks(slow._replace(kmh=None, gap=900.0)), [], "no limit, interchanges far apart")
        f = features([[(0, 0), (300, 0)]], ["trunk"])
        f.rules["connectors"] = rules([(0, "A", 0.0, 0.0), (0, "B", 0.5, 0.5), (0, "C", 1.0, 1.0)])
        self.assertAlmostEqual(roads.road_specs(f)[0].gap, 150.0, delta=1.0)
        self.assertEqual(len(walks(roads.Spec(9.0, "paved", True, "trunk", False))), 2, "a two-way main street")

    def _centre_covered(self, geom, classes, country="SE"):
        """m of x (0..255) along y = 100 with a line of the first road's centre on it."""
        f = features(geom, classes)
        import markings
        with mock.patch.object(markings, "dashes", lambda pts, pattern, phase=0.0: [pts]):
            chunks = roads.build_tile(FRAME, 0, 0, [f], flat, None, walks=[], country=country)
        xs = [x for c in chunks if c.get("layer") == "mark" or c["m"].startswith("line_")
              for a, b in zip(c.get("n", []), c.get("n", [])[1:]) if abs(a[1] - 100) < .6 and abs(b[1] - 100) < .6
              for x in np.arange(min(a[0], b[0]), max(a[0], b[0]), 0.5)]
        return len({round(x * 2) for x in xs if 0 <= x < 255}) / 2

    def test_a_road_split_in_two_keeps_its_centre_line(self):
        whole = self._centre_covered([[(-300, 100), (500, 100)]], ["primary"])
        split = self._centre_covered([[(-300, 100), (120, 100)], [(120, 100), (500, 100)]], ["primary"] * 2)
        self.assertGreater(whole, 240)
        self.assertGreater(split, whole - 2, "the map's way split is not a gap in the line")

    def test_centre_line_runs_past_a_side_road(self):
        for side in ("tertiary", "primary"):            # a lesser road, and the stem of a T of one class
            got = self._centre_covered([[(-300, 100), (120, 100)], [(120, 100), (500, 100)],
                                        [(120, 100), (120, 400)]], ["primary", "primary", side])
            self.assertGreater(got, 240, side)
        got = self._centre_covered([[(-300, 100), (500, 100)], [(120, 100), (120, 400)]], ["primary", "service"])
        self.assertGreater(got, 240, "a drive the map does not split the road at")

    def test_edge_dashes_survive_a_second_road_in_the_tile(self):
        def dashes(geom, classes):
            chunks = roads.build_tile(FRAME, 0, 0, [features(geom, classes)], flat, None, walks=[], country="SE")
            return [c for c in chunks if c["m"] == "line_white" and abs(abs(c["n"][0][1] - 100) - 3) < 2
                    and roads._length(np.array(c["n"])) < 1.5]
        alone = dashes([[(-300, 100), (500, 100)]], ["primary"])
        near = dashes([[(-300, 100), (500, 100)], [(-300, 200), (500, 200)]], ["primary", "residential"])
        self.assertGreater(len(alone), 100, "edge dashes every 3 m, both sides")
        self.assertEqual(len(near), len(alone), "a second road in the tile takes none of them away")

    def test_centre_line_stops_at_a_crossing(self):
        got = self._centre_covered([[(-300, 100), (500, 100)], [(120, -300), (120, 500)]], ["primary", "primary"])
        self.assertLess(got, 248)

    def test_a_through_road_between_two_close_junctions_keeps_its_lines(self):
        got = self._centre_covered([[(-300, 100), (100, 100)], [(100, 100), (112, 100)], [(112, 100), (500, 100)],
                                    [(100, 100), (100, 400)], [(112, 100), (112, -300)]],
                                   ["primary", "primary", "primary", "tertiary", "tertiary"])
        self.assertGreater(got, 240)

    def test_dual_cap_shares_the_room_by_lanes(self):
        self.assertAlmostEqual(roads.dual_cap(7.0, 20.0, 2, 1), 2 * 6.4 * 2 / 3)
        self.assertAlmostEqual(roads.dual_cap(7.0, 20.0, 1, 2), 2 * 6.4 / 3)
        self.assertAlmostEqual(roads.dual_cap(7.0, 20.0), 6.4)
        self.assertEqual(roads.dual_cap(7.0, 5.0, 2, 1), 5.0)
        self.assertEqual(roads.dual_cap(2.0, 20.0, 1, 1), roads.DUAL_MIN_W)

    def test_no_lanes_painted_where_they_do_not_fit(self):
        pts = np.array([[0.0, 0, 0], [100, 0, 0]])
        lane = lambda sp, osm: [e for e in roads.extras(sp, pts, 13.0, False, "SE", osm)        # noqa: E731
                                if e[0].get("kind") in ("lane", "centre")]
        one = roads.Spec(4.5, "paved", False, "primary", True, lanes=2)
        self.assertEqual(lane(one, {"lanes": "2"}), [], "4.5 m: one lane, whatever the tag")
        self.assertTrue(lane(one._replace(width=8.6), {"lanes": "2"}))
        two = roads.Spec(4.5, "paved", False, "tertiary", False, lanes=2)
        self.assertEqual(lane(two, {"lanes": "2"}), [], "too narrow for a centre line, as without the tag")
        self.assertTrue(lane(two._replace(width=6.2), {"lanes": "2"}))

    def test_city_street_sidewalks_and_lines_stop_at_crossings(self):
        f = features([[(-300, 100), (300, 100)], [(120, -100), (120, 300)]], ["secondary", "residential"])
        chunks = roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool))
        by = {}
        for c in chunks:
            by.setdefault(c["m"], []).append(c)
        self.assertIn(roads.SIDEWALK["m"], by, "city streets get sidewalks")
        self.assertIn(roads.GUTTER["m"], by)
        self.assertIn("line_yellow", by, "double yellow centre line (Americas)")
        self.assertNotIn(roads.EDGE_LINE["m"], by, "no rural edge lines in the city")
        sec_w = roads.carriageway("secondary", "paved", True)
        res_w = roads.carriageway("residential", "paved", True)
        for c in by["line_yellow"]:              # the secondary's centre lines stop at the residential street
            for x, y, _ in c["n"]:
                self.assertFalse(abs(x - 120) < res_w / 2, (x, y))
        for c in by[roads.SIDEWALK["m"]]:        # no sidewalk crosses another street's carriageway
            for x, y, _ in c["n"]:
                on_sec = abs(y - 100) < sec_w / 2
                on_res = abs(x - 120) < res_w / 2
                self.assertFalse(on_sec and on_res, (x, y))
        sw = roads.SIDEWALK["w"]               # the corner: the secondary's sidewalk runs on to the
        sec_walk = [c for c in by[roads.SIDEWALK["m"]] if abs(c["n"][0][1] - 100) > 1 and   # residential's curb
                    all(abs(n[1] - c["n"][0][1]) < 0.01 for n in c["n"])]
        res_walk = [c for c in by[roads.SIDEWALK["m"]] if c not in sec_walk]
        xs = sorted(x for c in sec_walk for x, _, _ in (c["n"][0], c["n"][-1]))
        self.assertTrue(any(abs(x - (120 - res_w / 2)) < 0.6 for x in xs), ("to the curb", xs))
        for c in res_walk:                       # ... and the residential's stops at its outer edge
            for x, y, _ in c["n"]:
                self.assertGreater(abs(y - 100), sec_w / 2 + sw - 0.6, (x, y))
        yc = next(c["n"][0][1] for c in by[roads.LOOK["paved"]["m"]] if abs(c["n"][0][1] - 100) < 1)
        ys = sorted({round(c["n"][0][1], 3) for c in by["line_yellow"]})
        self.assertTrue(any(abs(y - (yc + roads.CENTRE["gap"])) < 0.01 for y in ys) and
                        any(abs(y - (yc - roads.CENTRE["gap"])) < 0.01 for y in ys), (yc, ys))

    def test_walk_cuts_open_the_sidewalk(self):
        # a gas station's made-up driveway (gasstations.tile_sites cuts): the sidewalk it crosses is cut, not the one
        # across the street (the user, 2026-10-23: "the drive you added sidewalk blocks it")
        f = features([[(-300, 100), (300, 100)]], ["secondary"])
        urban = lambda la, lo: np.ones(np.shape(la), bool)      # noqa: E731

        def spans(walks, south):            # a run of that side past x = 50 (a straight run: its ends only)
            return [w for w in walks if (w["pts"][:, 1].mean() < 100) == south
                    and w["pts"][:, 0].min() < 47.0 and w["pts"][:, 0].max() > 53.0]

        def south_near(walks):
            return spans(walks, True)

        def north_near(walks):
            return spans(walks, False)
        plain, cut = [], []
        roads.build_tile(FRAME, 0, 0, [f], flat, urban, walks=plain)
        roads.build_tile(FRAME, 0, 0, [f], flat, urban, walks=cut, walk_cuts=[(np.array([(50.0, 70.0), (50.0, 95.5)]), 4.0)])
        self.assertTrue(south_near(plain))
        self.assertFalse(south_near(cut), "a gap where the driveway crosses")
        self.assertTrue(north_near(cut), "the far sidewalk kept")
        self.assertTrue(all(c for w in cut for c, end in zip(w["caps"], (w["pts"][0], w["pts"][-1]))
                            if abs(end[0] - 50) < 6 and end[1] < 100), "the cut ends capped")

    def test_sidewalks_stop_at_a_level_crossing(self):
        # GitHub #579: a railway across a town street at x = 120; the sidewalks ran on over the ballast and rails.
        # A track parallel to the street (y = 140, beside its north sidewalk) leaves it be.
        import railways
        town = lambda la, lo: np.ones(np.shape(la), bool)       # noqa: E731

        def walks_of(lines, classes, subtypes):
            f = features(lines, classes, ids=[f"id{i:03d}" for i in range(len(lines))], subtypes=subtypes)
            walks = []
            roads.build_tile(FRAME, 0, 0, [f], flat, town, walks=walks)
            return walks

        def near_x(walks, x, d):
            return [p for w in walks for p in roads.densify(np.asarray(w["pts"], np.float64), 0.25) if abs(p[0] - x) < d]

        street = [(-300, 100), (300, 100)]
        plain = walks_of([street], ["secondary"], ["road"])
        self.assertTrue(near_x(plain, 120, 1.0), "the sidewalks run past x = 120 with no railway")
        crossed = walks_of([street, [(120, -100), (120, 300)]], ["secondary", "standard_gauge"], ["road", "rail"])
        self.assertTrue(crossed, "the sidewalks are still there")
        self.assertFalse(near_x(crossed, 120, railways.WALK_CLEAR_M - 0.5), "a gap over the track")
        self.assertTrue(near_x(crossed, 120, 8.0), "and only round it")
        beside = walks_of([street, [(-300, 108), (300, 108)]], ["secondary", "standard_gauge"], ["road", "rail"])
        self.assertTrue(near_x(beside, 120, 1.0), "a track beside the street cuts nothing")

    def test_sidewalk_mesh_runs_and_drains(self):
        import tempfile
        import cdae
        import sidewalks
        f = features([[(-300, 100), (300, 100)], [(120, -100), (120, 300)]], ["secondary", "residential"])
        walks = []
        chunks = roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool), walks=walks)
        self.assertFalse(any(c["m"] == roads.SIDEWALK["m"] for c in chunks), "sidewalks are the mesh, not decals")
        self.assertTrue(walks and {w["side"] for w in walks} == {1, -1})
        x0, y0, x1, y1 = roads.tile_bbox(0, 0)
        for w in walks:                              # clipped exactly to the tile; caps only at real ends
            self.assertTrue((w["pts"][:, 0] >= x0 - 1e-6).all() and (w["pts"][:, 0] <= x1 + 1e-6).all())
            for end, cap in ((w["pts"][0], w["caps"][0]), (w["pts"][-1], w["caps"][1])):
                self.assertEqual(cap, not roads._on_box(end, (x0, y0, x1, y1)))
        dr = [c for c in chunks if c["m"] == roads.DRAIN["m"]]
        self.assertTrue(dr, "storm drains at the corners")
        sec_w = roads.carriageway("secondary", "paved", True)
        curbs = [sidewalks.run_geometry(w["pts"], w["side"], roads.SIDEWALK["w"]) for w in walks]
        for c in dr:              # in the gutter: GUTTER w / 2 from a curb, on the road's side of it
            p = np.mean(np.array(c["n"])[:, :2], axis=0)
            best = min(((roads._seg_dist(p[None], cu[:-1, :2], cu[1:, :2]).min(), cu, o) for cu, o in curbs),
                       key=lambda t: t[0])
            d, cu, o = best
            k = int(np.argmin(np.hypot(*(cu[:, :2] - p).T)))
            self.assertAlmostEqual(d, roads.GUTTER["w"] / 2, delta=0.05)
            self.assertLess(float((p - cu[k, :2]) @ o[k]), 0, "on the road side of the curb")
        with tempfile.TemporaryDirectory() as d:
            path, n = roads.write_tile(d, "/vfs", 1, 0, 0, chunks, walks)
            import json
            with open(os.path.join(d, os.path.basename(path))) as fh:
                data = json.load(fh)
            self.assertEqual(data["walk"]["pos"], [x0, y0, 0.0])
            shape = cdae.read(os.path.join(d, os.path.basename(data["walk"]["shape"])))
            names = [m["name"] for m in shape["materials"]]      # the ones it uses, in the list's order (cdae.encode)
        self.assertEqual(names, [m for m in sidewalks.MATERIALS if m in names])
        self.assertIn("curbs", names)

    def test_sidewalks_follow_the_ground(self):
        # a straight street (two vertices) across a 5 m dip: the road mesh drapes on the ground every 2 m, the
        # sidewalks ran as a chord between the vertices, up to 5 m in the air beside it
        import sidewalks

        def dip(lat, lon):
            e = (np.asarray(lon) - LON) * M_LON
            return 10.0 - 5.0 * np.exp(-((e - 128.0) / 30.0) ** 2)

        def ground(xy):
            la, lo, _ = FRAME.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            return FRAME.geodetic_to_enu(la, lo, dip(la, lo))[2]
        f = features([[(-300, 100), (300, 100)]], ["secondary"])
        walks = []
        chunks = roads.build_tile(FRAME, 0, 0, [f], dip, lambda la, lo: np.ones(np.shape(la), bool), walks=walks)
        # both sides (1.5.5 leaves a sidewalk out where the ground falls away from the road, so a side can be in
        # pieces); every piece is checked below
        self.assertEqual({w["side"] for w in walks}, {1, -1})
        for w in walks:
            curb, _ = sidewalks.run_geometry(w["pts"], w["side"], w["w"])
            s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(curb[:, :2], axis=0).T))]
            fine = np.arange(0.0, s[-1], 0.5)               # between the run's points too (the mesh is linear there)
            xy = np.stack([np.interp(fine, s, curb[:, c]) for c in range(2)], axis=1)
            dz = np.interp(fine, s, curb[:, 2]) - ground(xy)
            self.assertLess(np.abs(dz).max(), 0.05, "the curb on the ground under it")
        for c in chunks:                                    # storm drains in the gutter, on the ground too
            if c["m"] == roads.DRAIN["m"]:
                n = np.array(c["n"])
                self.assertLess(np.abs(n[:, 2] - ground(n[:, :2])).max(), 0.05)

    def test_sidewalks_on_the_drawn_ground(self):
        # the road surfaces lie on the terrain block's own heights (its 2 m lattice rounded to the quantum, each
        # square cut south-west to north-east: roadmesh.follow), elev's smooth curve off them by up to the quantum and
        # more between the samples; the curbs take the same ground (the user, 2026-10-21)
        import roadmesh
        import sidewalks

        def hill(lat, lon):
            e = (np.asarray(lon) - LON) * M_LON
            n = (np.asarray(lat) - LAT) * M_LAT
            return 10.0 + 0.04 * e - 3.0 * np.exp(-((e - 128.0) ** 2 + (n - 147.0) ** 2) / 8.0 ** 2)   # a dip on the street

        def ground(x, y):
            return roadmesh.drawn_ground(FRAME, hill, np.c_[x, y], 1 / 32)
        f = features([[(-300, 40), (300, 190)]], ["secondary"])
        walks = []
        chunks = roads.build_tile(FRAME, 0, 0, [f], hill, lambda la, lo: np.ones(np.shape(la), bool), walks=walks,
                                  ground=ground)
        # both sides (1.5.5 leaves a sidewalk out where the ground falls away from the road, so a side can be in
        # pieces); every piece is checked below
        self.assertEqual({w["side"] for w in walks}, {1, -1})
        for w in walks:
            curb, _ = sidewalks.run_geometry(w["pts"], w["side"], w["w"])
            s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(curb[:, :2], axis=0).T))]
            fine = np.arange(0.0, s[-1], 0.5)
            xy = np.stack([np.interp(fine, s, curb[:, c]) for c in range(2)], axis=1)
            dz = np.interp(fine, s, curb[:, 2]) - ground(xy[:, 0], xy[:, 1])
            self.assertLess(np.abs(dz).max(), 0.025, "the curb on the drawn ground under it")
        for c in chunks:
            if c["m"] == roads.DRAIN["m"]:
                n = np.array(c["n"])
                self.assertLess(np.abs(n[:, 2] - ground(n[:, 0], n[:, 1])).max(), 0.025)

    def test_sidewalks_on_flat_ground_keep_their_points(self):
        # the drape adds points only where the ground bends: a flat street's runs are as before (MAX_SPACING apart)
        f = features([[(-300, 100), (300, 100)]], ["secondary"])
        walks = []
        roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool), walks=walks)
        for w in walks:
            p = w["pts"]
            length = float(np.hypot(*np.diff(p[:, :2], axis=0).T).sum())
            self.assertEqual(len(p), math.ceil(length / roads.MAX_SPACING - 1e-9) + 1)

    def test_sidewalk_profile_faces_out(self):
        import sidewalks
        run = np.array([[0.0, 5.0, 10.0], [20.0, 5.0, 10.0], [40.0, 8.0, 10.0]])
        for side in (1, -1):
            curb, out = sidewalks.run_geometry(run, side, 2.5)
            b = sidewalks.Builder((0.0, 0.0, 0.0))
            b.add_run(curb, out, 2.5)
            P, T, UV, M = b.arrays()
            n = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
            n /= np.linalg.norm(n, axis=1)[:, None]
            top = n[:, 2] > 0.9
            self.assertTrue(top.any())
            self.assertAlmostEqual(P[:, 2].max(), 10.0 + sidewalks.CURB_H + 2.5 * sidewalks.CROSS_SLOPE, places=6)
            # the curb face looks at the road (away from the sidewalk)
            face = (np.abs(n[:, 2]) < 0.3) & (M == 0)
            c = P[T[face]].mean(1)
            near_curb = np.abs(np.hypot(*(c[:, :2] - curb[1, :2]).T)) < 15
            o3 = np.r_[out[1], 0.0]
            looks = n[face][near_curb] @ o3
            self.assertTrue((looks < 0).any(), "a face toward the road")
            # the back slopes down to the ground (1:2, sidewalks.BACK_RUN): it looks outward and up, a wheel rolls on it
            back = (M == 0) & (n[:, 2] > 0.5) & (n[:, 2] < 0.95) & ((n[:, :2] @ out[1]) > 0.3)
            self.assertTrue(back.any(), "a sloped back face")

    def test_junction_stop_lines_follow_the_incoming_driving_side(self):
        import junctions
        centre = np.array([120.0, 120.0])
        arms = [[centre, (300, 120)], [centre, (120, 300)], [centre, (-60, 120)], [centre, (120, -60)]]
        for left_hand in (False, True):
            with self.subTest(left_hand=left_hand):
                f = features(arms, ["residential"] * 4)
                chunks = roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool),
                                          walks=[], left_hand=left_hand)
                stops = [c for c in chunks if c["m"] == junctions.STOP_LINE["m"]
                         and c["w"] == junctions.STOP_LINE["w"]]
                self.assertEqual(len(stops), 4)
                for c in stops:
                    away = np.array(c["n"])[:, :2].mean(0) - centre
                    u = np.array(max(([1, 0], [-1, 0], [0, 1], [0, -1]), key=lambda v: float(np.dot(v, away))))
                    right = np.array([-u[1], u[0]])
                    self.assertGreater(float(away @ right) * (-1 if left_hand else 1), 0,
                                       "stop line across incoming lanes, never the departing half")

    def test_a_cycleway_with_its_sidewalks_mapped_is_a_street_closed_to_cars(self):
        # London's Warren Street block between Fitzroy Street and Grafton Mews (highway=cycleway, motor_vehicle=no,
        # sidewalk=both: bollards at both ends) was bare ground between the houses (the user's report 2026-11-12)
        import navgraph
        f = features([[(0, 0), (60, 0)], [(0, 20), (60, 20)], [(0, 40), (60, 40)]], ["cycleway"] * 3)
        f.attrs["osm_sidewalk"] = np.array(["both", "", "no"], object)
        sp = roads.road_specs(f, lambda la, lo: np.ones(np.shape(la), bool))
        self.assertIsNotNone(sp[0], "a street closed to cars: drawn")
        self.assertTrue(roads.has_sidewalks(sp[0]), "with its pavements")
        self.assertEqual(sp[0].kind, "paved")
        self.assertIsNone(sp[1], "a cycle track: not a street")
        self.assertIsNone(sp[2], "nor one without pavements")
        self.assertNotIn("cycleway", navgraph.DRIVE, "no AI traffic on it")

    def test_one_way_arms_stop_only_where_traffic_comes_in_across_all_of_it(self):
        # four one-way streets (the user's London report 2026-11-12, Berwick Street / D'Arblay Street): the arm whose
        # traffic leaves the junction gets no stop line, the one it comes in by one across its whole driving width
        import junctions
        centre = np.array([120.0, 120.0])
        # east and north leave the junction along their points, west and south come in along theirs: 2 in, 2 out
        arms = [[centre, (300, 120)], [centre, (120, 300)], [(-60, 120), centre], [(120, -60), centre]]
        for left_hand in (False, True):
            with self.subTest(left_hand=left_hand):
                f = features(arms, ["residential"] * 4)
                f.rules["oneway"] = rules([(i, 1.0) for i in range(4)], "float")
                spec = roads.road_specs(f, lambda la, lo: np.ones(np.shape(la), bool))[0]
                chunks = roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool),
                                          walks=[], left_hand=left_hand)
                stops = [c for c in chunks if c["m"] == junctions.STOP_LINE["m"]
                         and c["w"] == junctions.STOP_LINE["w"]]
                self.assertEqual(len(stops), 2, "the two incoming arms only")
                drive = spec.width - roads.parking_width(spec)
                for c in stops:
                    n = np.array(c["n"])[:, :2]
                    mid = n.mean(0) - centre
                    self.assertTrue(mid[0] < -1 or mid[1] < -1, "on the west or south arm (incoming)")
                    self.assertGreater(np.hypot(*(n[-1] - n[0])), drive - 1.0, "across the whole driving width")

    def test_junction_corners_crosswalks_ramps(self):
        import tempfile
        import junctions
        import sidewalks
        # four residential streets meeting at (120, 120) (Overture: split at the junction)
        X = (120.0, 120.0)
        arms = [[X, (300, 120)], [X, (120, 300)], [X, (-60, 120)], [X, (120, -60)]]
        f = features(arms, ["residential"] * 4)
        walks = []
        chunks = roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool), walks=walks)
        corners = [w["corner"] for w in walks if "corner" in w]
        runs = [w for w in walks if "corner" not in w]
        self.assertEqual(len(corners), 4, "a curb return in each quadrant")
        cw = [c for c in chunks if c["m"] == junctions.CROSSWALK["m"]]
        self.assertEqual(len(cw), 4, "a crosswalk on each arm")
        self.assertTrue(sum(len(w["ramps"]) for w in runs) + sum(len(c["ramps"]) for c in corners) >= 8,
                        "two curb ramps per crosswalk")
        # residential streets with parking: no curb extensions (GitHub #208), the corners at the parking curb
        wd = roads.road_specs(f, lambda la, lo: np.ones(np.shape(la), bool))[0].width / 2   # (WIDTH_TABLE)
        cls_ = [np.array(c["n"])[:, :2] for c in chunks if c["m"] == roads.LOOK["paved"]["m"] and c["n"]]
        for c in corners:
            d = np.min([_seg_dist(c["arc"][:, :2], ln) for ln in cls_], axis=0)
            self.assertGreater(float(d.min()), wd - 0.1, "the curb never on the parking lane")
            self.assertEqual(len(c["ramps"]), 0, "the crosswalks land on the sidewalk runs, not the corners")
        for c in chunks:
            if c["m"] == junctions.CROSSWALK["m"]:
                self.assertAlmostEqual(np.hypot(*np.subtract(c["n"][0][:2], c["n"][-1][:2])), 2 * wd, delta=0.3)
        w = wd
        for c in chunks:                        # no markings through the junction or its crosswalks
            if c["m"].startswith("line_") and c["w"] != junctions.STOP_LINE["w"]:
                for x, y, _ in c["n"]:
                    self.assertGreater(max(abs(x - X[0]), abs(y - X[1])), w + junctions.RADII["residential"], (x, y))
        stops = [c for c in chunks if c["m"] == junctions.STOP_LINE["m"] and c["w"] == junctions.STOP_LINE["w"]]
        self.assertEqual(len(stops), 4, "a stop line on each approach")
        for c in stops:                         # on the approach half, beyond the crosswalk
            a, b = np.array(c["n"][0][:2]), np.array(c["n"][-1][:2])
            self.assertLess(np.hypot(*(b - a)), w)
        fills = [c for c in chunks if c.get("poly") and not c.get("puddle")]     # (not the puddles: roadwear)
        self.assertEqual(len(fills), 4, "the corner asphalt")
        for c in corners:                       # the arc keeps RADIUS from its centre, between the curbs
            arc = c["arc"]
            d = np.hypot(arc[:, 0] - X[0], arc[:, 1] - X[1])
            self.assertTrue((d > w - 0.5).all(), d.min())
        near = [r for r in runs if np.hypot(*(r["pts"][0, :2] - X)) < 30 or np.hypot(*(r["pts"][-1, :2] - X)) < 30]
        for r in near:                          # sidewalk ends at a corner: no end cap there
            for end, cap in ((r["pts"][0], r["caps"][0]), (r["pts"][-1], r["caps"][1])):
                if np.hypot(*(end[:2] - X)) < 30:
                    self.assertFalse(cap)
        with tempfile.TemporaryDirectory() as d:
            mesh = __import__("roadmesh").build(FRAME, chunks, flat, (0.0, 0.0, 0.0))
            path, n = roads.write_tile(d, "/vfs", 1, 0, 0, chunks, walks, mesh)
            import cdae
            shape = cdae.read(os.path.join(d, "walks_1_0_0.cdae"))
            names = [m["name"] for m in shape["materials"]]      # the ones it uses, in the list's order (cdae.encode)
        self.assertEqual(names, [m for m in sidewalks.MATERIALS if m in names])
        self.assertIn("curbs", names)

    def test_acute_corner_is_rounded(self):
        # two streets leaving a junction 30 degrees apart (a triangular block's tip, Fells Point, report #46): a curb
        # return round the tip, not the sidewalks meeting in a wedge
        import junctions
        X = (120.0, 120.0)
        c30 = (120 + 180 * math.cos(math.radians(30)), 120 + 180 * math.sin(math.radians(30)))
        arms = [[X, (300, 120)], [X, c30], [X, (-60, 120)]]
        f = features(arms, ["residential"] * 3)
        walks = []
        roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool), walks=walks)
        corners = [w["corner"] for w in walks if "corner" in w]
        tips = [c for c in corners if np.mean(c["arc"][:, 1]) > 120 and np.mean(c["arc"][:, 0]) > 125
                and np.mean(c["arc"][:, 1]) < 120 + (np.mean(c["arc"][:, 0]) - 120) * 0.6]
        self.assertEqual(len(tips), 1, "the tip has its curb return")
        arc = tips[0]["arc"][:, :2]
        self.assertLess(float(np.hypot(*(arc - np.array(X)).T).min()), 40.0)
        self.assertLessEqual(junctions.ACUTE_R_MIN, junctions.RADII["residential"])

    def test_junction_short_connector_no_corner_on_roads(self):
        import junctions
        # two parallel streets joined by an 8 m connector (two junctions 8 m apart): no curb return
        # may put slab on a carriageway; crosswalks never cross another road
        arms = [[(-200, 100), (0, 100)], [(0, 100), (200, 100)], [(-200, 108), (0, 108)], [(0, 108), (200, 108)],
                [(0, 100), (0, 108)]]
        f = features(arms, ["residential"] * 5)
        walks = []
        chunks = roads.build_tile(FRAME, -1, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool), walks=walks)
        w = roads.road_specs(f, lambda la, lo: np.ones(np.shape(la), bool))[0].width / 2
        lines = [np.array([(-200, 100), (200, 100)]), np.array([(-200, 108), (200, 108)]), np.array([(0, 100), (0, 108)])]
        for c in [wk["corner"] for wk in walks if "corner" in wk]:
            probe = c["arc"][:, :2] + c["inward"] * 1.0
            for ln in lines:
                self.assertGreater(_seg_dist(probe, ln).min(), w - 0.5)
        for c in chunks:
            if c["m"] == junctions.CROSSWALK["m"]:
                a, b = np.array(c["n"][0][:2]), np.array(c["n"][-1][:2])
                for ln in lines:
                    if _seg_dist(np.array([(a + b) / 2]), ln)[0] > 1.0:
                        self.assertFalse(_crosses(a, b, ln))

    def test_offset_junction_corners_across_the_connector(self):
        import junctions
        # two junctions ~10 m apart on a diagonal connector no longer than the streets are wide (the user's
        # Fells Point junction, 2026-10-17): every quadrant gets a curb return, turning onto the connector's edge
        # at one node and off at the other, none on a carriageway, and the connector keeps no sidewalk
        A, B = (120.0, 120.0), (126.0, 114.0)     # (8.5 m: under the streets' 9.5 m, roads.WIDTH_TABLE)
        arms = [[A, (120, 300)], [A, (-60, 120)], [A, B], [B, (127, -60)], [B, (300, 113)]]
        f = features(arms, ["residential"] * 5)
        walks = []
        roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool), walks=walks)
        corners = [wk["corner"] for wk in walks if "corner" in wk]
        self.assertEqual(len(corners), 4)
        w = roads.road_specs(f, lambda la, lo: np.ones(np.shape(la), bool))[0].width / 2
        lines = [np.array(a, np.float64) for a in arms]
        for c in corners:
            probe = c["arc"][:, :2] + c["inward"] * 1.0
            for ln in lines:
                self.assertGreater(_seg_dist(probe, ln).min(), w - 0.5 - roads.PARKING_M)
        mid = np.array([(A[0] + B[0]) / 2, (A[1] + B[1]) / 2])
        for r in [wk for wk in walks if "pts" in wk]:
            self.assertGreater(np.hypot(*(r["pts"][:, :2] - mid).T).min(), w, "no sidewalk along the connector")

    def test_cobblestone_strips_no_paint(self):
        self.assertEqual(roads.surface_kind("residential", "paving_stones"), "cobble")
        f = features([[(-300, 50), (300, 50)]], ["tertiary"], surfaces=[(0, "paving_stones")])
        chunks = roads.build_tile(FRAME, 0, 0, [f], flat, lambda la, lo: np.ones(np.shape(la), bool))
        cob = [c for c in chunks if c["m"] == roads.LOOK["cobble"]["m"]]
        w = roads.road_specs(f, lambda la, lo: np.ones(np.shape(la), bool))[0].width     # (the town width: WIDTH_TABLE)
        n = max(1, int(round(w / roads.LOOK["cobble"]["strip"])))
        self.assertEqual(len(cob), n, "parallel strips across the width")
        self.assertTrue(all(abs(c["w"] - w / n) < 0.01 for c in cob))
        self.assertTrue(any(c["m"] == roads.SIDEWALK["m"] for c in chunks), "cobbled city streets keep sidewalks")
        self.assertFalse(any(c["m"].startswith("line_") for c in chunks), "no lines painted on cobbles")

    def test_tower_passages_stay_bridge(self):
        """Tower Bridge: level 1 over 0.03-0.88, flags bridge / tunnel (through a tower, ~10 m) / bridge / tunnel /
        bridge: one bridge (the touching ranges merged, tunnel winning, made it a tunnel left out under water)."""
        fl = [(0, "is_bridge", 0.03, 0.34), (0, "is_tunnel", 0.34, 0.37), (0, "is_bridge", 0.37, 0.56),
              (0, "is_tunnel", 0.56, 0.59), (0, "is_bridge", 0.59, 0.88)]
        f = features([[(-190, 0), (190, 0)]], ["trunk"], levels=[(0, 1.0, 0.03, 0.88)], flags=fl)
        (a, b, k), = roads.level_ranges(f, 0)
        self.assertEqual(k, "bridge")
        self.assertAlmostEqual(a, 0.03, places=5)
        self.assertAlmostEqual(b, 0.88, places=5)
        # a real tunnel next to a bridge stays a tunnel; a level range where no flag is keeps its kind
        f2 = features([[(-500, 0), (500, 0)]], ["trunk"], levels=[(0, -1.0, 0.0, 0.2)],
                      flags=[(0, "is_bridge", 0.2, 0.3), (0, "is_tunnel", 0.3, 0.8)])
        self.assertEqual([k for _, _, k in roads.level_ranges(f2, 0)], ["tunnel", "bridge", "tunnel"])

    def test_partial_bridge_kept_and_decked(self):
        # 400 m street; level 1 on 40-60 % of it (a bridge in the middle): ground parts drawn, the
        # bridge part a deck between the two abutments' heights (the ground slopes 5 % east)
        f = features([[(-200, 50), (200, 50)]], ["secondary"], levels=[(0, 1.0, 0.4, 0.6)])
        (a, b, k), = roads.level_ranges(f, 0)
        self.assertAlmostEqual(a, 0.4, places=5)
        self.assertAlmostEqual(b, 0.6, places=5)
        self.assertEqual(k, "bridge")
        self.assertEqual(len(roads.ground_parts(f, 0)), 2)
        self.assertEqual(len(roads.bridge_parts(f, 0)), 1)
        self.assertIsNotNone(roads.road_specs(f)[0], "a street with a bridge in it stays")
        self.assertIsNotNone(roads.bridge_specs(f)[0])
        # (OpenStreetMap's lane count makes the deck as wide as the road: a 4-lane bridge drawn at its class's 8 m,
        # GitHub #378)
        f4 = features([[(-200, 50), (200, 50)]], ["secondary"], levels=[(0, 1.0, 0.4, 0.6)])
        f4.attrs["osm_lanes"] = np.array([4.0])
        self.assertEqual(roads.bridge_specs(f4)[0].lanes, 4)
        self.assertAlmostEqual(roads.bridge_specs(f4)[0].width, roads.road_specs(f4)[0].width, places=6)
        self.assertGreater(roads.bridge_specs(f4)[0].width, roads.STYLE["secondary"][0] + 2.0)

        def slope(la, lo):
            e, _, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return 10.0 + 0.05 * e
        chunks = roads.build_tile(FRAME, -1, 0, [f], slope)
        decks = [c for c in chunks if c.get("deck")]
        self.assertTrue(decks)
        for c in decks:
            for x, y, z in c["n"]:
                self.assertTrue(-41 <= x <= 1, x)              # the bridge range, clipped to the tile
                self.assertAlmostEqual(z, 10.0 + 0.05 * x, delta=0.3)   # straight between abutments
        asphalt = [c for c in chunks if c["m"] == roads.LOOK["paved"]["m"] and not c.get("deck")]
        for c in asphalt:
            for x, _, _ in c["n"]:
                self.assertFalse(-39 < x < -1, x)               # no ground road over the bridge range
        tunnel = features([[(-200, 50), (200, 50)]], ["secondary"], flags=[(0, "is_tunnel", 0.0, 1.0)])
        self.assertIsNone(roads.road_specs(tunnel)[0])
        self.assertIsNone(roads.bridge_specs(tunnel)[0])

    def test_offset_and_colour(self):
        pts = np.array([[0.0, 0, 5], [10, 0, 5], [10, 10, 5]])
        o = roads.offset_polyline(pts, 1.0)
        self.assertTrue(np.allclose(o[0], [0, 1, 5]) and np.allclose(o[-1], [9, 10, 5]))
        self.assertTrue(np.allclose(o[1], [9, 1, 5]), "mitred corner")
        self.assertEqual(roads.centre_colour(-76.6), "line_yellow")
        self.assertEqual(roads.centre_colour(12.5), "line_white")
        # the Americas' yellow centre line: double solid in town, broken (MUTCD 10 ft / 30 ft) on a rural two-lane road;
        # elsewhere one broken white line (the Gotthard road, 2026-10-18), its dashes the country's (DE: 6 m / 12 m)
        sp = roads.Spec(7.0, "paved", False, "primary", False)
        line = np.array([[0.0, 0, 5], [100, 0, 5]])
        centre = lambda s, lon, c=None: [(lk, ln) for lk, w, ln in roads.extras(s, line, lon, country=c)
                                         if lk.get("kind") == "centre"]
        town = centre(sp._replace(urban=True), -76.6, "US")
        self.assertEqual(len(town), 2)
        self.assertTrue(all(lk["m"] == "line_yellow" for lk, _ in town))
        rural = centre(sp, -76.6, "US")
        self.assertTrue(all(lk["m"] == "line_yellow" for lk, _ in rural))
        self.assertEqual(len(rural), 9, "a 3.05 m dash every 12.19 m along 100 m")
        self.assertAlmostEqual(float(rural[0][1][-1][0] - rural[0][1][0][0]), 3.05, places=2)
        de = centre(sp, 8.6, "DE")
        self.assertTrue(all(lk["m"] == "line_white" for lk, _ in de))
        self.assertEqual(len(de), 6, "6 m dashes every 18 m along 100 m")

    def test_feature_in_two_cells_once_and_deterministic(self):
        f = features([[(-300, 50), (300, 50)]], ["primary"])
        a = roads.build_tile(FRAME, 0, 0, [f, f], flat)
        b = roads.build_tile(FRAME, 0, 0, [f], flat)
        self.assertEqual(a, b)

    def test_write_tile(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, n = roads.write_tile(tmp, "/temp/beamngEarth/s", 3, -1, 2, [{"m": "x", "w": 1, "tl": 1, "p": 1, "n": [[0, 0, 0], [1, 0, 0]]}])
            self.assertEqual((path, n), ("/temp/beamngEarth/s/roads_3_-1_2.json", 1))
            with open(os.path.join(tmp, "roads_3_-1_2.json")) as fh:
                self.assertEqual(json.load(fh)["chunks"][0]["m"], "x")


    def test_write_tile_no_buildings(self):
        # (the user, 2026-10-29: "the third canopy is a building") a tile whose buildings are on but that has none (its
        # only one a gas station's canopy outline, left out) says so: the mod then hides its far building tile, which
        # still has every outline
        ch = [{"m": "x", "w": 1, "tl": 1, "p": 1, "n": [[0, 0, 0], [1, 0, 0]]}]
        with tempfile.TemporaryDirectory() as tmp:
            for bld_none, want in ((True, True), (False, None)):
                roads.write_tile(tmp, "/v", 3, 1, 1, ch, bld_none=bld_none)
                with open(os.path.join(tmp, "roads_3_1_1.json")) as fh:
                    self.assertEqual(json.load(fh).get("bldNone"), want)

    def test_write_tile_deck_pieces(self):
        from collections import Counter
        from pathlib import Path
        import cdae
        import roadmesh
        import roadsys

        chunk = dict(m="road_asphalt_2lane", w=8., tl=1, p=1, deck=True, fixed=True, kr=True,
                     n=[[270+x, -240, 10+x/40] for x in range(0, 61, 10)])
        origin = [256., -256., 0.]
        mesh = roadmesh.deck([chunk], origin)

        def faces(shape):
            result = Counter()
            for m in shape["meshes"]:
                if m["type"] == 0:
                    a = cdae.mesh_arrays(m)
                    for start, count, flags in a["primitives"]:
                        mat = shape["materials"][int(flags) & cdae.PRIM_MATERIAL_MASK]["name"]
                        idx = a["indices"][start:start+count].reshape(-1, 3)
                        result.update((mat, face.tobytes()) for face in a["verts"][idx])
            return result

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            def write(switch, revamped):
                with mock.patch.dict(os.environ, BNE_DECK_PIECES=switch), mock.patch.object(roadsys, "STRUCTURES", revamped):
                    roads.write_tile(tmp, "/v", 1, 1, -1, [chunk], deck_mesh=mesh)
                return json.loads((out / "roads_1_1_-1.json").read_bytes())

            legacy = write("off", False)
            blob = (out / "deck_1_1_-1.cdae").read_bytes()
            self.assertNotIn("deckCol1", legacy)
            self.assertEqual(write("on", True), legacy)
            split = write("on", False)
            self.assertEqual((out / "deck_1_1_-1.cdae").read_bytes(), blob)
            self.assertEqual(split["colliders"]["deck"], legacy["colliders"]["deck"])
            pieces = [k for k in split if k.startswith("deckCol")]
            self.assertGreater(len(pieces), 1)
            combined = Counter()
            for i, what in enumerate(pieces, 1):
                self.assertEqual(what, f"deckCol{i}")
                self.assertEqual(split[what]["pos"], origin)
                shape = cdae.read(out / Path(split[what]["shape"]).name)
                self.assertIn("Collision-1", shape["names"])
                combined.update(faces(shape))
                box, = split["colliders"][what]
                self.assertGreaterEqual(len(box[6]), 6)
                self.assertTrue(all(box[0] <= x <= box[3] and box[1] <= y <= box[4]
                                    for x, y in zip(box[6][::2], box[6][1::2])))
                self.assertGreater(box[0], origin[0] - 10)
            self.assertEqual(combined, faces(cdae.decode(blob)))

    def test_overflowing_sloped_ramp_uses_the_local_legacy_hold(self):
        from pathlib import Path
        import roadmesh
        chunk = dict(m="road_asphalt_2lane", w=8., tl=1, p=1, deck=True, fixed=True, kr=True,
                     n=[[x, 10., x * .05] for x in range(0, 1001, 10)])
        with tempfile.TemporaryDirectory() as tmp:
            roads.write_tile(tmp, "/v", 1, 0, 0, [chunk], deck_mesh=roadmesh.deck([chunk], [0., 0., 0.]))
            data = json.loads(Path(tmp, "roads_1_0_0.json").read_bytes())
            self.assertNotIn("deckCol1", data)
            boxes = data["colliders"]["deck"]
            self.assertGreater(len(boxes), 48)
            # A reference point 1 m inside the high end of this 5% slab.
            self.assertTrue(any(b[0] <= 1000 <= b[3] and b[1] <= 10 <= b[4]
                                and b[2] - 2.5 < 49 < b[2] + 2.2 - .2 for b in boxes))

    def test_piece_write_failure_keeps_only_legacy_deck(self):
        from pathlib import Path
        import cdae
        import roadmesh
        chunk = dict(m="road_asphalt_2lane", w=8., tl=1, p=1, deck=True, fixed=True, kr=True,
                     n=[[x, 10., 5.] for x in range(0, 61, 5)])
        mesh = roadmesh.deck([chunk], [0., 0., 0.])
        encode = cdae.encode
        calls = 0

        def fail_second(*args, **kwargs):
            nonlocal calls
            if kwargs.get("collision_only"):
                calls += 1
                if calls == 2:
                    raise ValueError("injected second piece failure")
            return encode(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cdae, "encode", fail_second):
            with self.assertLogs("earthd.roads", level="WARNING") as logs:
                roads.write_tile(tmp, "/v", 1, 0, 0, [chunk], deck_mesh=mesh)
            self.assertIn("injected second piece failure", " ".join(logs.output))
            data = json.loads(Path(tmp, "roads_1_0_0.json").read_bytes())
            self.assertIn("deck", data)
            self.assertEqual(set(data["colliders"]), {"deck"})
            self.assertFalse(any(k.startswith("deckCol") for k in data))
            self.assertFalse(list(Path(tmp).glob("deckCol*.cdae")))

    def test_geotile_deck_piece_pivot_and_relief(self):
        from pathlib import Path
        from types import SimpleNamespace
        import blockworker
        import cdae
        import geotiles
        import roadmesh

        tile = geotiles.geobox(*geotiles.tile_of(0., 0.))
        origin = [*tile.box[:2], 0.]
        chunk = dict(m="road_asphalt_2lane", w=8., tl=1, p=1, deck=True, fixed=True, kr=True,
                     n=[[origin[0]+20+x, origin[1]+20, 10+x/3] for x in range(0, 61, 10)])
        product = SimpleNamespace(chunks=[chunk], dmesh=roadmesh.deck([chunk], origin), tmesh=None, rmesh=None,
                                  bld=None, props=None, wires=None, park=None, fuel=None, guardrail_rows=None,
                                  garage_sound=[], wells=[], ctx=[], walks_raw=[])
        with tempfile.TemporaryDirectory() as tmp:
            path, _, info = blockworker._write_geo_content(tmp, "/v", tile, product)
            data = json.loads((Path(tmp) / Path(path).name).read_bytes())
            self.assertIn("deckCol1", info["parts"])
            independent_pivots = []
            for what, part in info["parts"].items():
                if what.startswith("deckCol"):
                    self.assertTrue(part["col"])
                    self.assertEqual(part["pivot"], data["deck"]["pivot"])
                    self.assertEqual(data[what]["pivot"], part["pivot"])
                    shape = cdae.read(Path(tmp) / Path(data[what]["shape"]).name)
                    z = np.concatenate([cdae.mesh_arrays(m)["verts"][:, 2] for m in shape["meshes"] if m["type"] == 0])
                    independent_pivots.append(float(np.median(z)))
                    self.assertAlmostEqual(part["relief"], float(np.max(abs(z.astype(float) - part["pivot"]))), places=3)

            self.assertGreater(max(independent_pivots) - min(independent_pivots), 5.,
                               "fixture would misalign pieces if they chose their own median pivots")

            # At this anchor only the taller pieces exceed the collision tolerance.
            anchor = geodesy.EnuFrame(tile.frame.lat0 + .2, tile.frame.lon0)
            exact = roads.geo_exact_auto(tile.frame, anchor, info["parts"])
            pieces = {w for w in info["parts"] if w.startswith("deckCol")}
            self.assertTrue(pieces.intersection(exact) and pieces.difference(exact))
            variants = blockworker._geo_exact(1, anchor.lat0, anchor.lon0, *geotiles.tile_of(0., 0.),
                                              tmp, "/v", exact)
            self.assertEqual(set(variants), set(exact))
            self.assertTrue(all((Path(tmp) / Path(path).name).is_file() for path in variants.values()))

    def test_collider_boxes_deck(self):
        deck = {"deck": True, "w": 8, "n": [[0, 0, 10], [50, 0, 12]]}
        boxes = roads.collider_boxes(None, [deck, {"w": 6, "n": [[0, 0, 0], [5, 0, 0]]}])
        self.assertEqual(list(boxes), ["deck"])
        b = np.array(boxes["deck"])                    # every piece with the point before it: the span covered
        self.assertTrue(b[:, 0].min() < 0 and b[:, 3].max() > 50 and b[:, 1].min() <= -4.5 and b[:, 4].max() >= 4.5)
        self.assertTrue(b[:, 2].min() < 9 and b[:, 5].max() >= 14)
        self.assertEqual(roads.collider_boxes(None, None), {})

class FakeConn:
    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)


class TrackerTest(unittest.TestCase):
    def run_poses(self, poses):
        conn = FakeConn()
        tr = roads.Tracker()
        built = []

        def build(aid, tx, ty):
            built.append((aid, tx, ty))
            return (f"/p/{aid}_{tx}_{ty}", 1)

        async def go():
            loop = asyncio.get_running_loop()
            for aid, x, y in poses:
                for _ in range(40):             # several poses at one place: every tile gets built
                    tr.on_pose(conn, aid, x, y, loop, build)
                    await asyncio.sleep(0.01)
        asyncio.run(go())
        return conn, tr, built

    def test_piece_slots_follow_the_connection_capability(self):
        from itertools import count
        from pathlib import Path
        from types import SimpleNamespace
        import blockworker
        import geotiles
        import matslots
        from test_stale_revisit import _Loop

        for geo in (False, True):
            for capable in (False, True):
                with self.subTest(geo=geo, capable=capable), tempfile.TemporaryDirectory() as tmp:
                    tr = roads.GeoTracker() if geo else roads.Tracker()
                    conn = FakeConn()
                    conn.s = SimpleNamespace(out_dir=tmp, vfs_dir="/v", far_format="cdae",
                                             slot_serial=count(), matslots=matslots.MatSlots("test"))
                    conn.slot_holds = {}
                    if capable:
                        conn.deck_pieces = True
                    def build(aid, x, y, *args):
                        key = geotiles.key(x, y)
                        names = blockworker.geo_names(key) if geo else roads.shape_files(aid, x, y)
                        name = names["json"] if geo else f"roads_{aid}_{x}_{y}.json"
                        data = {"chunks": [], "colliders": {"deck": [], "deckCol1": [], "deckCol2": []}}
                        parts = {}
                        for w in data["colliders"]:
                            data[w] = {"pos": [0, 0, 0], "shape": "/v/" + names[w]}
                            parts[w] = {"pivot": 1., "relief": 1., "col": True}
                            Path(tmp, names[w]).write_bytes(w.encode())
                        Path(tmp, names["deckCol3"]).write_bytes(b"previous generation")
                        Path(tmp, name).write_text(json.dumps(data))
                        item = ("/v/" + name, 1)
                        if geo:
                            exact = f"rx_{aid}_{key}_deckCol2.cdae"
                            Path(tmp, exact).write_bytes(b"exact")
                            return {"content": (*item, {"parts": parts}), "exact": {"deckCol2": "/v/" + exact}}
                        return item

                    def one(*args):
                        if geo:
                            args[-3]((0, 0), True, False, "auto")
                        else:
                            args[-2]((0, 0))
                    with mock.patch.object(roads.fast._ef, "road_geo" if geo else "anchor_tiles", one):
                        tr.on_pose(conn, 1, 0, 0, _Loop(), build, **({"frame": FRAME} if geo else {}))
                    tr.close()
                    tile, = conn.sent
                    data = tile["data"]
                    disk = json.loads(Path(tmp, Path(tile["path"]).name).read_bytes())
                    self.assertIn("deck", data)
                    self.assertEqual("deckCol1" in data, capable)
                    self.assertEqual("deckCol1" in disk["colliders"], capable)
                    self.assertEqual("deckCol2" in tile.get("exact", {}), capable and geo)
                    want = {"deck", "deckCol1", "x:deckCol2" if geo else "deckCol2"} if capable else {"deck"}
                    self.assertEqual(set(tile["slots"]), want)
                    self.assertEqual(len(conn.slot_holds), len(want))
                    if not capable:
                        self.assertEqual(conn.s.matslots.stats()["made"], 1, "only the deck slot was reserved")
                    if geo:
                        self.assertEqual("deckCol1" in tr.info[(0, 0)]["parts"], capable)

    def test_legacy_swap_keeps_path_only_deck_snapshot(self):
        from pathlib import Path
        from types import SimpleNamespace
        import blockworker
        import geotiles
        import staging
        key = (38595, 49280)
        names = blockworker.geo_names(geotiles.key(*key))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = SimpleNamespace(out_dir=tmp, vfs_dir="/v")
            data = {"padding": "a" * staging.INLINE_MAX}
            for part in ("deck", "deckCol1"):
                (root / names[part]).write_bytes(part.encode())
                data[part] = {"shape": "/v/" + names[part], "pos": [0,0,0]}
            (root / names["json"]).write_text(json.dumps(data))
            item = ("/v/" + names["json"], 1, {"parts": {"deck": {}, "deckCol1": {}}})
            pre = roads._geo_publish(server, key, True, lambda aid: {"content": item}, 1, deck_pieces=False)
            path, _, info = pre.res["content"]
            self.assertIsNone(pre.files[path], "too large to inline")
            self.assertEqual(set(info["parts"]), {"deck"})
            (root / names["deck"]).write_bytes(b"later generation")
            filtered = json.loads((root / Path(path).name).read_bytes())
            self.assertNotIn("deckCol1", filtered)
            self.assertEqual((root / Path(filtered["deck"]["shape"]).name).read_bytes(), b"deck")

    def test_sends_near_tiles_once(self):
        conn, tr, built = self.run_poses([(1, 0.0, 0.0)])
        keys = {(m["anchorId"], m["key"]) for m in conn.sent if m["type"] == "roads_tile"}
        want = {(1, f"{tx}_{ty}") for tx, ty in roads.tiles_near(0, 0, roads.SEND_M)}
        self.assertEqual(keys, want)
        self.assertEqual(len(built), len(want), "each tile built once")

    def test_a_build_ending_after_close_is_not_sent(self):
        """A switch that rebuilds the road tiles (town signs, gas stations: earthd replaces the tracker) closes the
        old tracker: a build of it still running then is not sent when it ends, so it cannot come after the new
        tracker's tile of the same key and stay (Codex on PR #892)."""
        import concurrent.futures

        def done(res):
            f = concurrent.futures.Future()
            f.set_result(res)
            return f
        conn = FakeConn()
        tr = roads.Tracker()
        tr.aid = 1
        tr.close()
        tr._built(conn, 1, (0, 0), done(("/p/1_0_0", 1)))
        geo = roads.GeoTracker()
        geo.aid = 1
        geo.close()
        geo._built(conn, 1, (0, 0), done({"content": ("/x/rg.json", 1, {"h": 0.0}, []), "skin": ("/x/rs.json", {}),
                                          "exact": {}, "time": {}}), True, True, {})
        self.assertEqual(conn.sent, [])

    def test_stuck_build_said_once(self):
        """A road tile whose build never ends (a stuck worker: "roads & buildings 0/36" with an empty log, GitHub #241)
        is logged once it has run TILE_STUCK_S."""
        import threading
        from unittest import mock
        conn = FakeConn()
        tr = roads.Tracker()
        gate = threading.Event()

        def build(aid, tx, ty):
            gate.wait(5)
            return None
        clock = [1000.0]

        async def go():
            loop = asyncio.get_running_loop()
            with mock.patch.object(roads.time, "monotonic", lambda: clock[0]):
                tr.on_pose(conn, 1, 0.0, 0.0, loop, build)
                clock[0] += roads.TILE_STUCK_S + 1
                with self.assertLogs("earthd.roads", level="WARNING") as logs:
                    tr.on_pose(conn, 1, 0.0, 0.0, loop, build)
                    tr.on_pose(conn, 1, 0.0, 0.0, loop, build)
            gate.set()
            await asyncio.sleep(0.05)
            return logs
        logs = asyncio.run(go())
        stuck = [m for m in logs.output if "not ready after" in m]
        self.assertEqual(len(stuck), len(set(stuck)), "each tile once")
        self.assertTrue(stuck)
        tr.close()

    def test_empty_and_failed_tiles_not_built_at_every_pose(self):
        # (from PR #64) a tile with no roads came back None and was built again at every pose; a failed one too, at
        # once: an empty one now stays done while within reach, a failed one waits TILE_RETRY_S
        conn = FakeConn()
        tr = roads.Tracker()
        built = []
        fail = {(0, 0)}

        def build(aid, tx, ty):
            built.append((tx, ty))
            if (tx, ty) in fail:
                raise OSError("offline")
            return None if (tx + ty) % 2 else (f"/p/{aid}_{tx}_{ty}", 1)

        async def go():
            loop = asyncio.get_running_loop()
            for _ in range(40):
                tr.on_pose(conn, 1, 0.0, 0.0, loop, build)
                await asyncio.sleep(0.01)
        asyncio.run(go())
        near = set(roads.tiles_near(0, 0, roads.SEND_M))
        counts = {k: built.count(k) for k in near}
        self.assertTrue(all(counts[k] == 1 for k in near if (k[0] + k[1]) % 2), "empty tiles built once")
        self.assertEqual(counts[(0, 0)], 1, "the failed one not again within TILE_RETRY_S")
        tr.retry[(0, 0)] = 0.0              # its wait over
        fail.clear()
        asyncio.run(go())
        self.assertEqual(built.count((0, 0)), 2)
        self.assertIn((1, "0_0"), {(m["anchorId"], m["key"]) for m in conn.sent if m["type"] == "roads_tile"})

    def test_a_tile_failing_again_and_again_is_logged(self):
        # (GitHub #91) network errors are expected and retried quietly, but a tile that never comes left no trace
        conn = FakeConn()
        tr = roads.Tracker()

        def build(aid, tx, ty):
            if (tx, ty) == (0, 0):
                raise OSError("Access is denied")
            return None

        async def go():
            loop = asyncio.get_running_loop()
            for _ in range(10):
                tr.on_pose(conn, 1, 0.0, 0.0, loop, build)
                await asyncio.sleep(0.01)
        with self.assertLogs("earthd.roads", "WARNING") as cm:
            for _ in range(roads.TILE_FAILS_WARN):
                tr.retry.clear()
                asyncio.run(go())
        self.assertEqual(len(cm.output), 1)
        self.assertIn("Access is denied", cm.output[0])

    def test_far_buildings_skip_the_road_tiles(self):
        import vegetation
        import buildings
        conn = FakeConn()
        tr = vegetation.Tracker(buildings.FAR_SEND_M, buildings.FAR_DROP_M, buildings.FAR_PER_POSE, "bldfar",
                                skip_m=roads.SEND_M)

        async def go():
            loop = asyncio.get_running_loop()
            for _ in range(200):
                tr.on_pose(conn, 1, 0.0, 0.0, loop, lambda aid, tx, ty: (f"/p/{tx}_{ty}", 1))
                await asyncio.sleep(0.005)
        asyncio.run(go())
        keys = {tuple(map(int, m["key"].split("_"))) for m in conn.sent if m["type"] == "bldfar_tile"}
        near = set(roads.tiles_near(0, 0, roads.SEND_M))
        self.assertEqual(keys, set(roads.tiles_near(0, 0, buildings.FAR_SEND_M)) - near)
        self.assertTrue(near and not (keys & near))

    def test_at_speed_the_tiles_reach_along_the_path_nearest_first(self):
        # 100 m/s east: the corridor ahead up to LEAD_S of driving (LEAD_MAX_M), only a strip of it beside the path
        want = roads.wanted_tiles(0.0, 0.0, 100.0, 0.0)
        near = set(roads.tiles_near(0, 0, roads.SEND_M))
        ahead = want - near
        self.assertTrue(ahead, "tiles beyond SEND_M along the path")
        self.assertTrue(all(roads.tile_bbox(*k)[0] > 0 for k in ahead), "only ahead (east)")
        far_x = max(roads.tile_bbox(*k)[0] for k in ahead)
        lead = min(roads.LEAD_MAX_M, 100.0 * roads.LEAD_S)
        self.assertGreaterEqual(far_x + roads.TILE, lead - roads.TILE / 2, "up to LEAD_S of driving")
        self.assertTrue(all(abs((roads.tile_bbox(*k)[1] + roads.tile_bbox(*k)[3]) / 2) <= roads.CORRIDOR_M + roads.TILE
                            for k in ahead), "a strip along the path")
        self.assertEqual(roads.wanted_tiles(0.0, 0.0, 10.0, 0.0), near, "slow: the square around the car only")
        # built in the order the car reaches them: the car's tile, the path ahead, then beside, behind last
        key = roads.path_key(128.0, 128.0, 100.0, 0.0)
        order = sorted([(-2, 0), (0, 2), (5, 0), (1, 0), (0, 0)], key=key)
        self.assertEqual(order[:3], [(0, 0), (1, 0), (5, 0)])
        self.assertEqual(order[-1], (-2, 0))

    def test_at_speed_the_path_ahead_is_built_and_kept(self):
        conn = FakeConn()
        # The tracker ranks by its measured build time (an average of wall-clock builds): under load the fake's
        # instant builds measured long and the car's own tile ranked after the next one (gate 304, the mini PC's
        # lane: (1, 0) first). This test is about the path order, so the estimate is pinned (updates ignored).
        class Pinned(roads.Tracker):
            build_s = property(lambda self: 0.05, lambda self, v: None)
        tr = Pinned()
        # Builds run on BUILD_PER_POSE worker threads and the fake records a build when a worker runs it, so the
        # order recorded was the workers' race under load (gate 311: (0, 1) first). One worker runs them in the
        # order the tracker dispatched them, which is what this test checks.
        import runtimeprofiler
        tr.pool = runtimeprofiler.TileJobs(1, "roads-tile-test")
        built = []

        def build(aid, tx, ty):
            built.append((tx, ty))
            return (f"/p/{aid}_{tx}_{ty}", 1)

        async def go():
            loop = asyncio.get_running_loop()
            for _ in range(80):
                tr.on_pose(conn, 1, 128.0, 128.0, loop, build, vel=(100.0, 0.0))
                await asyncio.sleep(0.01)
        asyncio.run(go())
        want = roads.wanted_tiles(128.0, 128.0, 100.0, 0.0)
        self.assertEqual(set(built), want, "every wanted tile built once")
        self.assertFalse([m for m in conn.sent if m["type"] == "roads_drop"], "the path ahead is not dropped")
        first = built[:6]
        self.assertEqual(first[0], (0, 0), "the car's own tile first")
        self.assertTrue(all(k[0] >= 0 and abs(k[1]) <= 1 for k in first), f"then the path ahead: {first}")

    def test_ground_first_no_path_tiles_while_a_block_builds(self):
        conn = FakeConn()
        tr = roads.Tracker()
        built = []

        async def go():
            loop = asyncio.get_running_loop()
            for _ in range(60):
                tr.on_pose(conn, 1, 128.0, 128.0, loop, lambda aid, tx, ty: (built.append((tx, ty)), (f"/p/{tx}_{ty}", 1))[1],
                           vel=(100.0, 0.0), ground_busy=True)
                await asyncio.sleep(0.01)
        asyncio.run(go())
        self.assertEqual(set(built), set(roads.tiles_near(128.0, 128.0, roads.SEND_M)), "only the square around the car")

    def test_an_away_camera_gets_its_tiles_after_the_cars_and_keeps_them(self):
        # the user, 2026-10-20: what is drawn follows the camera, what collides the car
        import vegetation
        for make, kind in ((roads.Tracker, "roads"), (vegetation.Tracker, "veg")):
            conn, built = FakeConn(), []
            tr = make()
            cam = (5000.0, 0.0)

            async def go(view, n=60):
                loop = asyncio.get_running_loop()
                for _ in range(n):
                    tr.on_pose(conn, 1, 0.0, 0.0, loop, lambda aid, tx, ty: (built.append((tx, ty)), (f"/p/{tx}_{ty}", 1))[1],
                               view=view)
                    await asyncio.sleep(0.01)
            send = roads.SEND_M if kind == "roads" else vegetation.SEND_M
            car, seen = set(roads.tiles_near(0, 0, send)), set(roads.tiles_near(*cam, send))
            asyncio.run(go(cam))
            self.assertEqual(set(built), car | seen, kind)
            # (the car's tiles start first; the last ones build beside the first others: their threads end in any order)
            self.assertLessEqual(set(built[:len(car) - 8]), car, f"{kind}: the car's tiles first")
            self.assertLessEqual(car, set(built[:len(car) + 8]), f"{kind}: the car's tiles first")
            self.assertFalse([m for m in conn.sent if m["type"].endswith("_drop")], f"{kind}: none dropped")
            asyncio.run(go(None, 2))            # the camera back at the car: the camera's tiles go
            drops = {tuple(map(int, m["key"].split("_"))) for m in conn.sent if m["type"].endswith("_drop")}
            self.assertEqual(drops, seen, kind)

    def test_other_vehicles_foci_get_their_tiles_after_the_cars_and_keep_them(self):
        # BeamMP support (the user, 2026-10-22): collision islands round other players' cars (the mod's
        # collisionfoci.lua); road tiles for every focus, tree tiles for the ones whose trees collide
        import vegetation
        for make, kind in ((roads.Tracker, "roads"), (vegetation.Tracker, "veg")):
            conn, built = FakeConn(), []
            tr = make()
            focus = (4000.0, 0.0, 320.0, True)

            async def go(foci, n=60):
                loop = asyncio.get_running_loop()
                for _ in range(n):
                    tr.on_pose(conn, 1, 0.0, 0.0, loop, lambda aid, tx, ty: (built.append((tx, ty)), (f"/p/{tx}_{ty}", 1))[1],
                               foci=foci)
                    await asyncio.sleep(0.01)
            send = roads.SEND_M if kind == "roads" else vegetation.SEND_M
            car = set(roads.tiles_near(0, 0, send))
            near = set(roads.tiles_near(4000.0, 0.0, min(send, 320.0 + roads.TILE / 2)))
            asyncio.run(go((focus,)))
            self.assertEqual(set(built), car | near, kind)
            # (the car's tiles start first; the last ones build beside the first others: their threads end in any order)
            self.assertLessEqual(set(built[:len(car) - 8]), car, f"{kind}: the car's tiles first")
            self.assertLessEqual(car, set(built[:len(car) + 8]), f"{kind}: the car's tiles first")
            self.assertFalse([m for m in conn.sent if m["type"].endswith("_drop")], f"{kind}: none dropped")
            asyncio.run(go((), 2))              # the other car gone: its tiles go
            drops = {tuple(map(int, m["key"].split("_"))) for m in conn.sent if m["type"].endswith("_drop")}
            self.assertEqual(drops, near, kind)

    def test_parse_foci(self):
        import earthd
        f = earthd.parse_foci([{"x": 10, "y": -20, "r": 320, "trees": True}, {"x": 1, "y": 2},
                               {"x": float("nan"), "y": 0, "r": 80}, {"x": 1e9, "y": 0, "r": 80},
                               {"x": 5, "y": 5, "r": 99999}, "junk"])
        self.assertEqual(f, ((10.0, -20.0, 320.0, True), (5.0, 5.0, earthd.FOCI_R_MAX_M, False)))
        self.assertEqual(earthd.parse_foci(None), ())
        self.assertEqual(len(earthd.parse_foci([{"x": 0, "y": 0, "r": 80}] * 40)), earthd.FOCI_MAX)

    def test_drops_far_and_resends_on_anchor_change(self):
        conn, tr, built = self.run_poses([(1, 0.0, 0.0), (1, 3000.0, 0.0), (2, 3000.0, 0.0)])
        drops = [m for m in conn.sent if m["type"] == "roads_drop"]
        self.assertTrue(drops and all(m["anchorId"] == 1 for m in drops))
        self.assertTrue(all(roads.tile_distance(*map(int, m["key"].split("_")), 3000.0, 0.0) > roads.DROP_M for m in drops))
        a2 = {m["key"] for m in conn.sent if m["type"] == "roads_tile" and m["anchorId"] == 2}
        self.assertEqual(a2, {f"{tx}_{ty}" for tx, ty in roads.tiles_near(3000.0, 0.0, roads.SEND_M)})


class PaintRoadsTest(unittest.TestCase):
    def grid(self, n=128, sq=2.0):
        rows = np.arange(n)[:, None]
        cols = np.arange(n)[None, :]
        lat = LAT + (n / 2 - rows) * sq / M_LAT + np.zeros((1, n))
        lon = LON + (cols - n / 2) * sq / M_LON + np.zeros((n, 1))
        return lat, lon

    def test_affine(self):
        lat, lon = self.grid()
        f = sf.grid_affine(lat, lon)
        c, r = f(lon[10, 20], lat[10, 20])
        self.assertAlmostEqual(float(c), 20, places=3)
        self.assertAlmostEqual(float(r), 10, places=3)

    def test_paved_and_dirt_painted_at_width(self):
        lat, lon = self.grid()
        f = features([[(-200, 0), (200, 0)], [(20, -200), (20, 200)]], ["residential", "track"])
        idx = np.full(lat.shape, sf.GRASS, np.uint8)
        out = sf.paint_roads(idx, lat, lon, [f], 2.0)
        self.assertEqual(int(out[64, 10]), sf.ASPHALT, "on the east-west street")
        self.assertEqual(int(out[64 - 6, 10]), sf.GRASS, "12 m north of it: off the 8 m street (6 m + strips)")
        self.assertEqual(int(out[30, 74]), sf.DIRT, "on the track (20 m east)")
        self.assertEqual(int(out[64, 74]), sf.ASPHALT, "paved wins at the crossing")
        self.assertEqual(int(idx[64, 10]), sf.GRASS, "input untouched")

    def test_painted_after_the_grading_boxes(self):
        """Discord, 1.6.3 .. 1.9.1: "90% of mountain roads in japan are just 100% gravel/grass". roads._feature_boxes
        (grading, skew decks, rails: lon0, lat0, lon1, lat1) and surface._lonlat_boxes (lon0, lon1, lat0, lat1) kept
        their boxes under one key on the layer: when grading's ran first (a cell's facts made, a graded block), the
        paint read its columns crossed and skipped every road as off the block (a fresh Happogahara block: none
        painted; where longitude > latitude > 0, as in Japan: the crossed box was a superset of the true one in the
        Americas and Europe)."""
        import roads
        mod = sys.modules[__name__]
        with mock.patch.object(mod, "LAT", 36.92), mock.patch.object(mod, "LON", 139.83):
            lat, lon = self.grid()
            f = features([[(-200, 0), (200, 0)]], ["residential"])
        roads._feature_boxes(f)
        out = sf.paint_roads(np.full(lat.shape, sf.GRASS, np.uint8), lat, lon, [f], 2.0)
        self.assertEqual(int(out[64, 10]), sf.ASPHALT, "painted with the grading's boxes made first")
        b = sf._lonlat_boxes(f)[0]
        self.assertTrue(b[2] <= b[3] < b[0] < b[1], "lon0 lon1 lat0 lat1")

    def test_bare_verge_beside_roads(self):
        """Grass tufts stood on the asphalt along road edges (the user, 2026-10-20): a road without sidewalks gets a
        bare verge (VERGE_M a side) where the ground carries grass; rock stays rock. On the block's 1 m samples, each
        tested at the centre of the square north-east of it (its square's material in the engine)."""
        lat, lon = self.grid(sq=1.0)
        f = features([[(-200, 0), (200, 0)]], ["residential"])
        out = sf.paint_roads(np.full(lat.shape, sf.GRASS, np.uint8), lat, lon, [f], 1.0)
        col = [int(v) for v in out[:, 10]]
        # (the squares whose centres lie exactly ROAD_EDGE_M past the edges, 4-5 m out, are left out: on the line)
        self.assertEqual(col[64 - 3], sf.ASPHALT, "the square 3-4 m north: the 8 m road's edge, painted")
        self.assertEqual(col[64 + 4], sf.ASPHALT, "the square 3-4 m south: likewise (centred, not half a sample off)")
        self.assertEqual((col[64 - 5], col[64 + 6]), (sf.VERGE, sf.VERGE), "5-6 m either side: the verge")
        self.assertEqual((col[64 - 6], col[64 + 7]), (sf.GRASS, sf.GRASS), "6-7 m either side: grass again")
        rock = sf.paint_roads(np.full(lat.shape, sf.ROCK, np.uint8), lat, lon, [f], 1.0)
        self.assertEqual(int(rock[64 - 5, 10]), sf.ROCK)
        f9 = features([[(-200, 0), (200, 0)]], ["residential"], widths=[(0, 9.0)])
        out9 = sf.paint_roads(np.full(lat.shape, sf.GRASS, np.uint8), lat, lon, [f9], 1.0)
        n = int((out9[:, 10] == sf.ASPHALT).sum())
        self.assertGreaterEqual(n * 1.0, 9.0, "a 9 m road painted at least 9 m wide (was 8)")

    def test_cobbles_under_the_tyres(self):
        lat, lon = self.grid()
        f = features([[(-200, 0), (200, 0)]], ["residential"], surfaces=[(0, "paving_stones")])
        out = sf.paint_roads(np.full(lat.shape, sf.GRASS, np.uint8), lat, lon, [f], 2.0)
        self.assertEqual(int(out[64, 10]), sf.COBBLE)
        self.assertEqual(sf.MATERIALS[sf.COBBLE][1], "COBBLESTONE")
        self.assertEqual(sf.DIRT, 15, "dirt keeps its persisted index (layers after it are appended)")

    def test_a_tunnels_open_section_painted(self):
        # a 'tunnel' in the map lying open (grading.Grader.open_tunnels): road, not grass (Central Park, 2026-10-17)
        lat, lon = self.grid()
        f = features([[(-200, 0), (200, 0)]], ["residential"], flags=[(0, "is_tunnel")])
        idx = np.full(lat.shape, sf.GRASS, np.uint8)
        self.assertEqual(int(sf.paint_roads(idx, lat, lon, [f], 2.0)[64, 10]), sf.GRASS, "a tunnel: not painted")
        la = np.array([LAT, LAT])
        lo = LON + np.array([-200.0, 200.0]) / M_LON
        out = sf.paint_roads(idx, lat, lon, [f], 2.0, extra=[(la, lo, roads.Spec(7.0, "paved", False, "residential"))])
        self.assertEqual(int(out[64, 10]), sf.ASPHALT)


class UrbanBesideTest(unittest.TestCase):
    def test_a_highway_through_a_built_up_strip_is_not_a_town_street(self):
        # the land cover counts the pavement itself as built-up: a road is urban only with built-up land beside it too
        # (GitHub #267: the Eyre Highway through Eucla got footpaths and street furniture)
        f = features([[(0, 0), (400, 0)], [(0, 100), (400, 100)]], ["trunk", "residential"])

        def pavement_only(lat, lon):            # built-up within 6 m of the first road's line, and around the second
            e, n, _ = FRAME.geodetic_to_enu(np.asarray(lat), np.asarray(lon), 0.0)
            n = np.asarray(n)
            return (np.abs(n) < 6.0) | (np.abs(n - 100.0) < 60.0)
        specs = roads.road_specs(f, pavement_only)
        self.assertFalse(specs[0].urban, "built-up only on its own pavement")
        self.assertTrue(specs[1].urban, "built-up beside it")
        self.assertFalse(roads.has_sidewalks(specs[0]))

    def test_a_trunk_needs_a_town_on_both_sides(self):
        # a roadhouse on one side of a highway is no town's main street (Eucla: one side 33 %, the other 0 %)
        f = features([[(0, 0), (400, 0)], [(0, 200), (400, 200)]], ["trunk", "residential"])

        def one_side(lat, lon):                 # the pavement and 40 m north of each road built-up
            e, n, _ = FRAME.geodetic_to_enu(np.asarray(lat), np.asarray(lon), 0.0)
            n = np.asarray(n)
            return ((n > -6.0) & (n < 40.0)) | ((n > 194.0) & (n < 240.0))
        specs = roads.road_specs(f, one_side)
        self.assertFalse(specs[0].urban, "a trunk with built-up land on one side only")
        self.assertTrue(specs[1].urban, "a street with houses on one side is still a town street")
        both = roads.road_specs(f, lambda lat, lon: np.ones(np.shape(lat), bool))
        self.assertTrue(both[0].urban and roads.has_sidewalks(both[0]), "a town's main street on a highway")


class TileNeedsTest(unittest.TestCase):
    def test_geotile_on_the_equator_keeps_both_rows_and_columns(self):
        import geotiles
        import mapcells
        tile = geotiles.GeoBox(*geotiles.tile_of(0., 0.))
        self.assertEqual(roads.cells_of_tile(tile.frame, tile, None, 0.),
                         [mapcells.CellKey(14, x, y) for y in (8191, 8192) for x in (8191, 8192)])

    def test_water_without_buildings_and_polar_coverage(self):
        import mapcells
        frame = geodesy.EnuFrame(43.2965, 5.3698)
        own = roads.cells_of_tile(frame, 0, 0)
        needs = roads.tile_needs(frame, 0, 0, buildings=False, widths=False, water_ring=1)
        water = [key for key, layer in needs if layer == "water"]
        self.assertTrue(own)
        self.assertTrue(set(own).issubset(water))
        self.assertEqual(needs[-len(water):], [(key, "water") for key in water])
        self.assertEqual(roads.tile_needs(geodesy.EnuFrame(89., 0.), 0, 0), [])
        with self.assertRaises(mapcells.CellBudgetExceeded):
            roads.cells_of_tile(geodesy.EnuFrame(0., 179.999), 0, 0)

    def test_the_cells_a_tile_asks_for(self):
        frame = geodesy.EnuFrame(43.2965, 5.3698)
        own = set(roads.cells_of_tile(frame, 0, 0))
        needs = roads.tile_needs(frame, 0, 0, buildings=True, widths=True, water_ring=3)
        self.assertEqual(len(needs), len(set(needs)), "no (cell, layer) twice")
        self.assertEqual({k for k, ly in needs if ly == "building_parts"}, own)   # the tile's own cells first
        self.assertEqual({ly for k, ly in needs[:len(own) * 6]}, {"roads", "infrastructure", "land_use", "buildings",
                                                                    "building_parts", "water"})
        self.assertEqual({k for k, ly in needs if ly == "land_use"}, own)
        xs = sorted({k.x for k in own})
        ring = {k for k, ly in needs if ly == "buildings"}
        self.assertEqual(sorted({k.x for k in ring}), list(range(xs[0] - 2, xs[-1] + 3)))
        water = {k for k, ly in needs if ly == "water"}
        self.assertEqual(sorted({k.x for k in water}), list(range(xs[0] - 3, xs[-1] + 4)))
        far = [i for i, (k, ly) in enumerate(needs) if ly == "water" and k not in own]
        self.assertEqual(far, list(range(far[0], len(needs))), "the water ring last")
        bare = roads.tile_needs(frame, 0, 0, buildings=False, widths=False, water_ring=0)
        self.assertEqual({ly for _, ly in bare}, {"roads", "infrastructure", "land_use"})
        import gradesep
        r = 2 if gradesep.ON else 1     # (grading's ring of roads; gradesep's neighbours of those when it is on)
        self.assertEqual(sorted({k.x for k, ly in bare if ly == "roads"}), list(range(xs[0] - r, xs[-1] + r + 1)))


class InGroundTest(unittest.TestCase):
    """Carriageways painted into the ground (roads.ROADS_IN_GROUND, the default): no carriageway meshes, the markings
    kept."""

    def setUp(self):
        self._rig, roads.ROADS_IN_GROUND = roads.ROADS_IN_GROUND, True

    def tearDown(self):
        roads.ROADS_IN_GROUND = self._rig

    def test_no_carriageway_mesh_markings_kept(self):
        f = features([[(-300, 50), (300, 50)]], ["primary"])
        chunks = roads.build_tile(FRAME, 0, 0, [f], flat)
        surfaces = {l["m"] for l in roads.LOOK.values()}
        self.assertFalse([c for c in chunks if c["m"] in surfaces], "no carriageway mesh")
        self.assertTrue([c for c in chunks if c["m"] not in surfaces], "its lines stay")


def _strips(tx, feats):
    return [c for c in roads.build_tile(FRAME, tx, 0, [feats], flat) if c["m"] in roads.DIRT_MATERIALS]


def _strip_mesh(tx, feats):
    import roadmesh
    x0, y0, x1, y1 = roads.tile_bbox(tx, 0)
    return roadmesh.build(FRAME, _strips(tx, feats), flat, (x0, y0, 0.0), clip=(x0, y0, x1, y1)), x0


class DrivewayEdgesTest(unittest.TestCase):
    def test_mapped_paved_driveways_have_no_dirt_edge(self):
        def chunks(surface_, service):
            f = features([[(20, 60), (220, 60)]], ["service"], surfaces=[(0, surface_)], ids=["entry"])
            f.attrs["osm_service"] = np.array([service])
            return roads.build_tile(FRAME, 0, 0, [f], flat)
        edge = lambda pieces: [p for p in pieces if p["m"] == roads.EDGE_DECAL["m"]]
        self.assertTrue(edge(chunks("asphalt", "alley")))
        self.assertFalse(edge(chunks("asphalt", "driveway")))
        gravel = chunks("gravel", "alley")
        self.assertTrue(gravel)
        self.assertEqual(gravel, chunks("gravel", "driveway"))


class DirtStripTest(unittest.TestCase):
    """Dirt and gravel roads keep a mesh of BeamNG's rutted road strip over the ground's tint (roads.DIRT_LOOK, from
    PR #455), fading at its sides and open ends; BNE_DIRT_STRIPS=off: none."""

    def setUp(self):
        self._rig, roads.ROADS_IN_GROUND = roads.ROADS_IN_GROUND, True
        self._ds, roads.DIRT_STRIPS = roads.DIRT_STRIPS, True

    def tearDown(self):
        roads.ROADS_IN_GROUND, roads.DIRT_STRIPS = self._rig, self._ds

    def test_dirt_and_gravel_get_a_continuous_strip_paved_none(self):
        dirt = features([[(-20, 40), (600, 40)]], ["track"], ids=["trk"])
        gravel = features([[(-20, 80), (600, 80)]], ["residential"], surfaces=[(0, "gravel")], ids=["grv"])
        paved = features([[(-20, 10), (600, 10)]], ["primary"], ids=["pvd"])
        d0, d1 = _strips(0, dirt), _strips(1, dirt)
        self.assertTrue(d0 and d1)
        self.assertEqual(d0[0]["m"], d1[0]["m"], "one variation along the whole road")
        self.assertIn(d0[0]["m"], roads.DIRT_VARIATIONS)
        self.assertEqual(roads.look_of(roads.road_specs(dirt)[0], "trk")["m"], d0[0]["m"])
        self.assertAlmostEqual(d0[0]["tl"], roads.DIRT_LOOK["dirt"]["aspect"] * d0[0]["w"], places=2)
        self.assertGreater(d1[0]["s0"], d0[0]["s0"] + 100, "the next tile continues the run")
        g = _strips(0, gravel)
        self.assertEqual([c["m"] for c in g], ["bne_dirt_gravel"])
        self.assertAlmostEqual(g[0]["tl"], roads.DIRT_LOOK["gravel"]["aspect"] * g[0]["w"], places=2)
        self.assertFalse(_strips(0, paved), "a paved road stays in the ground's photo")
        self.assertFalse([c for c in roads.build_tile(FRAME, 0, 0, [paved], flat)
                          if c["m"] in {l["m"] for l in roads.LOOK.values()}])

        def edge_v(tx):
            (P, T, UV, mats, M, F), x0 = _strip_mesh(tx, dirt)
            at = np.abs(P[:, 0] + x0 - roads.TILE) < 0.05
            self.assertTrue(at.any(), "the strip is cut on the tile edge")
            return float(np.median(UV[at, 1]))
        self.assertAlmostEqual(edge_v(0), edge_v(1), delta=0.02, msg="the ruts run on across the tile edge")

    def test_the_strip_fades_its_sides_and_its_open_ends(self):
        road = features([[(20, 40), (220, 40)]], ["track"], ids=["fade"])
        (P, T, UV, mats, M, F), x0 = _strip_mesh(0, road)
        wx = P[:, 0] + x0
        outer = (UV[:, 0] < 0.02) | (UV[:, 0] > 0.98)
        inner = (UV[:, 0] > 0.2) & (UV[:, 0] < 0.8)
        mid = (wx > 80) & (wx < 160)
        self.assertLess(float(np.minimum(F[outer & mid, 0], 1.0 - F[outer & mid, 0]).max()), 0.05, "clear sides")
        self.assertLess(float(np.abs(F[inner & mid, 0] - 0.5).max()), 0.05, "a solid middle")
        self.assertGreater(float(F[inner & mid, 1].min()), 0.4, "past the end fades")
        self.assertLess(float(F[wx < 22, 1].max()), 0.1, "the start fades out")
        self.assertGreater(float(F[wx > 218, 1].min()), 0.9, "the end fades out")
        # a tile edge in the middle of a road stays solid
        onward = features([[(-20, 40), (600, 40)]], ["track"], ids=["on"])
        (P, T, UV, mats, M, F), x0 = _strip_mesh(1, onward)
        at = (np.abs(P[:, 0] + x0 - roads.TILE) < 0.5) & (UV[:, 0] > 0.2) & (UV[:, 0] < 0.8)
        self.assertTrue(at.any())
        self.assertTrue(np.allclose(F[at, 1], 0.5), "no fade at a tile edge")

    def test_a_joined_end_does_not_fade(self):
        """Two segments of one track meet at x 120, and a third road tees in at x 200: no fade at either, the open ends
        (x 20, x 230 and the tee's far end) fade."""
        road = features([[(20, 40), (120, 40)], [(120, 40), (230, 40)], [(200, 40), (200, 140)]],
                        ["track", "track", "track"], ids=["a", "b", "c"])
        ch = _strips(0, road)
        self.assertEqual(len(ch), 3)
        a, b, c = sorted(ch, key=lambda k: (float(k["n"][0][0]), float(k["n"][-1][0])))
        self.assertEqual(tuple(a["fends"]), (1, 0), "a: open start, joined at x 120")
        self.assertEqual(tuple(b["fends"]), (0, 1), "b: joined at x 120, open at x 230")
        self.assertEqual(tuple(c["fends"]), (0, 1), "the tee joins b's middle, open at its far end")
        (P, T, UV, mats, M, F), x0 = _strip_mesh(0, road)
        wx, wy = P[:, 0] + x0, P[:, 1]
        near_join = (np.abs(wx - 120) < 6) & (UV[:, 0] > 0.2) & (UV[:, 0] < 0.8) & (np.abs(wy - 40) < 1.5)
        self.assertTrue(np.allclose(F[near_join, 1], 0.5), "solid through the joint")

    def test_a_sharp_bend_sweeps_and_meets_across_the_seam(self):
        import math
        import roadmesh
        turn = math.radians(50)
        bend = (250.0 + 80.0 * math.cos(turn), 80.0 + 80.0 * math.sin(turn))
        road = features([[(80.0, 80.0), (250.0, 80.0), bend]], ["track"], ids=["bend"])
        for left, right, *_ in roadmesh.ribbons(_strips(0, road)):
            for edge in (left, right):
                e = np.diff(edge, axis=0)
                e = e[np.hypot(e[:, 0], e[:, 1]) > 0.05]
                t = e / np.hypot(e[:, 0], e[:, 1])[:, None]
                cross = t[:-1, 0] * t[1:, 1] - t[:-1, 1] * t[1:, 0]
                turns = np.degrees(np.abs(np.arctan2(cross, (t[:-1] * t[1:]).sum(1))))
                self.assertLess(turns.max(), roadmesh.DIRT_BEND_STEP_DEG + 2.0, "no kink at the mapped corner")
        m0, _ = _strip_mesh(0, road)
        m1, _ = _strip_mesh(1, road)

        def seam(mesh, origin_x):
            at = np.abs(mesh[0][:, 0] + origin_x - roads.TILE) < 0.15
            self.assertTrue(at.any(), "the strip crosses the tile edge")
            return float(mesh[0][at, 1].min()), float(mesh[0][at, 1].max())
        a0, a1 = seam(m0, 0.0), seam(m1, roads.TILE)
        self.assertLess(abs(a0[0] - a1[0]), 0.25)
        self.assertLess(abs(a0[1] - a1[1]), 0.25)

    def test_off_with_the_switch(self):
        import roadmesh
        roads.DIRT_STRIPS = False
        road = features([[(-20, 40), (600, 40)]], ["track"], ids=["trk"])
        self.assertFalse(_strips(0, road), "no strip: the ground's tint alone")
        self.assertEqual(roads.look_of(roads.road_specs(road)[0], "trk"), roads.LOOK["dirt"])
        roads.ROADS_IN_GROUND = False           # (meshes for every carriageway: the old look, no fade uv)
        ch = [c for c in roads.build_tile(FRAME, 0, 0, [road], flat) if c["m"] == roads.LOOK["dirt"]["m"]]
        self.assertTrue(ch)
        self.assertNotIn("slen", ch[0])
        x0, y0, x1, y1 = roads.tile_bbox(0, 0)
        self.assertEqual(len(roadmesh.build(FRAME, ch, flat, (x0, y0, 0.0), clip=(x0, y0, x1, y1))), 5)


class RingWidthTest(unittest.TestCase):
    def test_a_mapped_roundabout_is_as_wide_as_the_guides_make_it(self):
        ring = [(30 * np.cos(a), 30 * np.sin(a)) for a in np.linspace(0, 2 * np.pi, 25)]
        f = features([ring, ring, [(-100, 80), (100, 80)]], ["residential", "tertiary", "residential"])
        f.attrs["osm_junction"] = np.array(["roundabout", "roundabout", ""], object)
        f.attrs["osm_lanes"] = np.array([np.nan, 2.0, np.nan])
        sp = roads.road_specs(f, lambda la, lo: np.ones(np.shape(la), bool))
        self.assertAlmostEqual(sp[0].width, roads.RING_LANE_M)
        self.assertAlmostEqual(sp[1].width, roads.RING_LANE_M + roads.RING_EXTRA_LANE_M)
        self.assertFalse(sp[0].urban)                   # no parking lanes on the ring
        self.assertFalse(roads.has_sidewalks(sp[0]))
        self.assertTrue(sp[2].urban)                    # a street beside it as before


class NamelessCarriagewaysTest(unittest.TestCase):
    def test_a_numbered_road_s_carriageways_do_not_overlap(self):
        sp = roads.Spec(11.0, "paved", False, "trunk", True, 2.5, 1, 100.0)
        f = features([[(0, 0), (0, 400)], [(7, 400), (7, 0)]], ["trunk", "trunk"], subtypes=["road", "road"])
        f.attrs["name"] = np.array(["", ""], dtype=object)
        got = roads.dual_carriageways(f, [sp, sp])
        self.assertAlmostEqual(got[0].width, 6.4, 1)
        self.assertAlmostEqual(got[1].width, 6.4, 1)
        self.assertIsNone(got[0].median, "no town median between them")

    def test_a_fast_carriageway_past_houses_has_no_sidewalks(self):
        sp = roads.Spec(7.0, "paved", True, "primary", True, 2.5, 1, 100.0)
        self.assertFalse(roads.has_sidewalks(sp))
        self.assertTrue(roads.has_sidewalks(sp._replace(kmh=50.0)))
        self.assertTrue(roads.has_sidewalks(sp._replace(sides=(1,))), "the map says so")

    def test_a_wide_median_changes_nothing(self):
        sp = roads.Spec(9.0, "paved", False, "trunk", True, 2.5, 1, 100.0)
        f = features([[(0, 0), (0, 400)], [(20, 400), (20, 0)]], ["trunk", "trunk"], subtypes=["road", "road"])
        f.attrs["name"] = np.array(["", ""], dtype=object)
        self.assertEqual(roads.dual_carriageways(f, [sp, sp]), [sp, sp])


class MedianTest(unittest.TestCase):
    def test_v3_measures_a_divided_street_across_its_overlapping_length(self):
        import lanegraph
        # A three-lane approach and its short continuation meet end to end.
        # The opposing carriageway follows the approach on the other side of the median.
        f = features([[(46, 1), (8, .2), (0, 0)], [(0, 0), (-18, 0)], [(-18, -26), (86, -26)]],
                     ["trunk"] * 3)
        f.attrs["name"] = np.array(["Avenue"] * 3, dtype=object)
        sp = roads.Spec(11.4, "paved", True, "trunk", True, 2.5, 1, 70., lanes=3)
        with mock.patch.object(lanegraph, "MODE", "off"):
            self.assertLess(roads.dual_carriageways(f, [sp] * 3)[0].width, 5.)
        with mock.patch.object(lanegraph, "MODE", "surface"):
            result = roads.dual_carriageways(f, [sp] * 3)[0]
            self.assertEqual(result.width, sp.width)
            self.assertGreater(result.median, 25.)

    def test_v3_the_next_piece_of_a_carriageway_is_not_the_other_one(self):
        # Frankston-Dandenong Road (GitHub #1206): a three-lane piece, the next one a few metres aside at a bend and the
        # opposite carriageway 18 m away in two pieces
        import lanegraph
        f = features([[(0, 0), (40, 0), (44, 4)], [(44, 4), (48, 5), (90, 5)],
                      [(100, 18), (30, 18)], [(30, 18), (-20, 18)]], ["trunk"] * 4)
        f.attrs["name"] = np.array(["Road"] * 4, dtype=object)
        sp = roads.Spec(10.5, "paved", True, "trunk", True, 2.5, 1, 80., lanes=3)
        with mock.patch.object(lanegraph, "MODE", "surface"):
            got = roads.dual_carriageways(f, [sp] * 4)
        self.assertTrue(all(10.5 <= s.width <= roads.URBAN_DUAL_MAX_W for s in got), [s.width for s in got])
        self.assertTrue(all(12. < s.median < 19. for s in got), [s.median for s in got])

    def test_v3_a_wide_town_carriageway_keeps_its_lanes(self):
        import lanegraph
        f = features([[(-200, 0), (200, 0)], [(200, 22), (-200, 22)]], ["motorway"] * 2)
        f.attrs["name"] = np.array(["Freeway"] * 2, dtype=object)
        sp = roads.Spec(24.5, "paved", True, "motorway", True, 2.5, 1, 100., lanes=7)
        other = sp._replace(width=14., lanes=4, dir=1)
        with mock.patch.object(lanegraph, "MODE", "surface"):
            got = roads.dual_carriageways(f, [sp, other])
        self.assertEqual([s.width for s in got], [24.5, 14.])

    def test_v3_a_narrow_pair_shares_its_room_by_lanes(self):
        # three lanes beside two, 7.2 m between their centre lines: 2.76 m a lane, the median the rest
        import lanegraph
        f = features([[(-200, 0), (200, 0)], [(200, 7.2), (-200, 7.2)]], ["secondary"] * 2)
        f.attrs["name"] = np.array(["Street"] * 2, dtype=object)
        sp = roads.Spec(10.5, "paved", True, "secondary", False, 0., 1, 60., lanes=3)
        with mock.patch.object(lanegraph, "MODE", "surface"):
            got = roads.dual_carriageways(f, [sp, sp._replace(width=7., lanes=2)])
        self.assertEqual([roads.lane_layout(s)[1] for s in got], [3, 2])
        self.assertLess(sum(s.width for s in got) / 2, 7.2)

    def test_v3_a_motorway_with_a_number_and_no_name_fits_its_other_side(self):
        # the E6 at Vestby (GitHub #1252): 18 m wide each way with 12.9 m between the centre lines, its inner edge lines
        # under the other side; its next piece, joined at its end, is no other side
        import lanegraph
        f = features([[(-200, 0), (100, 0)], [(100, 0), (104, 1), (300, 1)], [(300, 12.9), (-200, 12.9)]], ["motorway"] * 3)
        f.attrs["name"] = np.array([""] * 3, dtype=object)
        sp = roads.Spec(18., "paved", False, "motorway", True, 2.5, 1, 110., lanes=3)
        with mock.patch.object(lanegraph, "MODE", "off"):
            self.assertEqual(roads.dual_carriageways(f, [sp] * 3), [sp] * 3)
        with mock.patch.object(lanegraph, "MODE", "surface"):
            got = roads.dual_carriageways(f, [sp] * 3)
        self.assertLess((got[0].width + got[2].width) / 2, 12.9)
        self.assertTrue(all(s.width > 3 * 2.76 for s in got), [s.width for s in got])
        self.assertTrue(all(s.median is None for s in got), "no town median between them")

    def test_v3_a_carriageway_is_paired_where_its_cell_knows_the_other(self):
        # the M62 at Milnrow: three of four parts of the road lie past the cell, whose layer has the other side's piece in
        # it alone
        import lanegraph
        import mapcells
        f = features([[(0, 0), (800, 0)], [(220, 14), (-40, 14)]], ["motorway"] * 2)
        f.attrs["name"] = np.array(["M"] * 2, dtype=object)
        self.assertEqual(roads._cell_box(f), {})
        lon, lat = f.lonlat[:, 0], f.lonlat[:, 1]
        x = lon[0] + (lon[1] - lon[0]) / 4
        box = {"CELL_LON0": lon.min() - .01, "CELL_LAT0": lat.min() - .01, "CELL_LON1": x, "CELL_LAT1": lat.max() + .01}
        sp = roads.Spec(18., "paved", False, "motorway", True, 2.5, 1, 110., lanes=3)
        with mock.patch.object(lanegraph, "MODE", "surface"):
            alone = roads.dual_carriageways(f, [sp] * 2)
            with mock.patch.object(roads, "_cell_box", return_value=box):
                got = roads.dual_carriageways(f, [sp] * 2)
        self.assertEqual(alone[0].width, 18.)
        self.assertLess(got[0].width, 14.)
        self.assertAlmostEqual(got[0].width, got[1].width, places=6)
        f.__dict__["_bnge_cell"] = ("14/8096/5291", "roads", "{}")
        self.assertEqual(tuple(roads._cell_box(f).values()), mapcells.parse("14/8096/5291").bounds())

    def test_divided_road_has_a_median(self):
        # report #48 (Boston Street): the carriageways' inner sides a curbed band and lawn, not two sidewalks
        sp = roads.Spec(7.0, "paved", True, "secondary", True, 2.5, 1, None, None, 19.0)
        self.assertTrue(roads.has_median(sp))
        self.assertEqual(roads.walk_sides(sp), (-1,), "the sidewalk on the outer (right) side only")
        self.assertEqual(roads.median_side(sp), 1)
        pts = np.c_[np.arange(0.0, 50.1, 5.0), np.zeros(11), np.zeros(11)]
        walks = [(lk, w) for lk, w, _ in roads.extras(sp, pts, -76.6) if lk["m"] == roads.SIDEWALK["m"]]
        self.assertEqual(sorted(w for _, w in walks), [roads.MEDIAN_CURB_W, sp.walk], "a wide median: curb bands")
        narrow = sp._replace(median=11.0)           # Boston Street: 4.5 m of median, one island curb to curb
        walks = [w for lk, w, _ in roads.extras(narrow, pts, -76.6) if lk["m"] == roads.SIDEWALK["m"]]
        self.assertIn(1.85, walks)
        # two one-way streets a block apart: not a median
        far = sp._replace(median=60.0)
        self.assertFalse(roads.has_median(far))
        self.assertEqual(roads.walk_sides(far), (1, -1))

    def test_median_painted_lawn(self):
        import surface as sf
        n = 128
        rows = np.arange(n)[:, None]
        cols = np.arange(n)[None, :]
        lat = LAT + (n / 2 - rows) * 2 / M_LAT + np.zeros((1, n))
        lon = LON + (cols - n / 2) * 2 / M_LON + np.zeros((n, 1))
        f = features([[(-200, 0), (200, 0)], [(200, 22), (-200, 22)]], ["secondary", "secondary"])
        f.attrs["name"] = np.array(["Boston Street", "Boston Street"], object)
        out = sf.paint_roads(np.full(lat.shape, sf.GRASS, np.uint8), lat, lon, [f], 2.0)
        self.assertEqual(int(out[64 - 5, 64]), sf.LAWN, "between the carriageways (a wide median): lawn")
        self.assertEqual(int(out[64, 64]), sf.ASPHALT)


class WalksOffLanesTest(unittest.TestCase):
    def slabs(self, run, side):
        import sidewalks
        curb, back = sidewalks._slab_edges({"pts": run["pts"], "side": side, "w": run["w"]})
        return np.r_[curb, back]

    def test_a_slab_ends_where_its_edge_reaches_another_roads_lanes(self):
        # a sidewalk 2.5 m wide along x, its middle 2 m from the middle of a 3.5 m road that comes in beside it at x = 40
        walk = np.c_[np.arange(0., 81., 2.), np.zeros(41), np.zeros(41)]
        other = np.array([[90., 2., 0.], [44., 2., 0.], [20., 30., 0.]])
        spec = SimpleNamespace(width=3.5)
        tr = roads._TileRoads([("a", spec, walk + [0., -3., 0.], 0.), ("b", spec, other, 0.)])
        cuts = roads._RoadCuts(tr, np.array([False, True]), tr.half)
        self.assertGreater(roads.cut_outside(walk, cuts, 0.5)[0][-1, 0], 79., "its middle line stays outside")
        slab = (1.25, roads._RoadCuts(tr, np.array([False, True]), tr.half - roads.WALK_IN_LANE_M))
        got = roads.cut_outside(walk, cuts, 0.5, slab=slab)
        self.assertEqual(len(got), 1)
        self.assertTrue(38. < got[0][-1, 0] < 44., got[0][-1])
        self.assertEqual(len(roads.cut_outside(walk + [0., -6., 0.], cuts, 0.5, slab=slab)), 1)

    def test_sidewalks_of_two_widths_meet_with_their_kerbs(self):
        # Queen Street's 4.5 m sidewalk into Cantonment Street's 2.5 m one (Fremantle), both kerbs on y = 0
        def run(x0, x1, w, fid):
            x = np.arange(x0, x1 + .1, 2.)
            return {"pts": np.c_[x, np.full(len(x), w / 2), np.zeros(len(x))], "side": 1, "w": w, "fid": fid,
                    "j": (False, False), "open": (True, True), "median": False}
        for a, b in (((0., 40., 4.5), (43., 80., 2.5)), ((0., 40., 2.5), (43., 80., 4.5))):
            got = roads.join_walk_ends([run(*a, "a"), run(*b, "b")], [])
            self.assertEqual([(r["fid"], r["w"]) for r in got], [("a", a[2]), ("b", b[2])])
            for r in got:
                self.assertAlmostEqual(float(self.slabs(r, 1)[:, 1].min()), 0., places=6)
            self.assertAlmostEqual(float(got[0]["pts"][-1, 0]), 41.5, places=6)
            self.assertAlmostEqual(float(got[1]["pts"][0, 0]), 41.5, places=6)
        same = roads.join_walk_ends([run(0., 40., 2.5, "a"), run(43., 80., 2.5, "b")], [])
        self.assertEqual(len(same), 1, "one width: one run, as before")

    @staticmethod
    def t_junction(end):
        # a street 8 m wide along x, a wide side street from the south that ends at (40, end)
        x = np.arange(0., 81., 2.)
        main = np.c_[x, np.zeros(len(x)), np.zeros(len(x))]
        side = np.array([[40., -60., 0.], [40., -20., 0.], [40., end, 0.]])
        return main, roads._TileRoads([("main", SimpleNamespace(width=8.), main, 0.),
                                       ("side", SimpleNamespace(width=13.), side, 0.)])

    @unittest.skipUnless(hasattr(fast._ef, "road_ends_beside"), "needs a newer earthfast kernel")
    def test_a_side_streets_end_leaves_the_far_sidewalk_whole(self):
        # Irvine, 33.72062,-117.77973: a 13 m wide crossover ending at a street cut the sidewalk on its far side
        main, tr = self.t_junction(0.)
        ends = tr.ends_beside(main)
        self.assertEqual(ends[1].tolist(), [False, True])
        keep = np.array([False, True])
        far, near = main + [0., 5.25, 0.], main - [0., 5.25, 0.]
        before = roads._RoadCuts(tr, keep, tr.half)
        after = roads._RoadCuts(tr, keep, tr.half, open=ends)
        self.assertEqual(len(roads.cut_outside(far, before, 0.5)), 2, "the round end reached over the street")
        self.assertEqual(len(roads.cut_outside(far, after, 0.5)), 1)
        self.assertEqual(len(roads.cut_outside(near, after, 0.5)), 2, "the side street's own mouth stays open")
        # a street that goes on across it cuts both sides
        main, tr = self.t_junction(30.)
        ends = tr.ends_beside(main)
        self.assertFalse(ends[1].any())
        after = roads._RoadCuts(tr, keep, tr.half, open=ends)
        self.assertEqual(len(roads.cut_outside(far, after, 0.5)), 2)

    @unittest.skipUnless(hasattr(fast._ef, "road_ends_beside"), "needs a newer earthfast kernel")
    def test_sidewalk_ends_meet_past_a_side_streets_end_only(self):
        def run(x0, x1, y, side):
            x = np.arange(x0, x1 + .1, 2.)
            return {"pts": np.c_[x, np.full(len(x), y), np.zeros(len(x))], "side": side, "w": 2.5, "fid": "main",
                    "j": (False, False), "open": (True, True), "median": False}
        _main, tr = self.t_junction(0.)
        none = np.zeros(2, bool)
        far = roads.join_walk_ends([run(0., 34., 5.25, 1), run(46., 80., 5.25, 1)], [], tr, none)
        self.assertEqual(len(far), 1)
        near = roads.join_walk_ends([run(0., 34., -5.25, -1), run(46., 80., -5.25, -1)], [], tr, none)
        self.assertEqual(len(near), 2, "not across the side street's mouth")
        ring = roads.join_walk_ends([run(0., 34., 5.25, 1), run(46., 80., 5.25, 1)], [], tr, np.array([False, True]))
        self.assertEqual(len(ring), 2, "a ring's end is kept clear all round")

    @unittest.skipUnless(hasattr(fast._ef, "road_ends_beside"), "needs a newer earthfast kernel")
    def test_no_sidewalk_straight_across_a_sharp_bends_asphalt(self):
        # two streets 8 m wide that meet end to end in a bend: the outer sidewalks' straight join ran over the corner
        x = np.arange(0., 41., 2.)
        for turn in (75., 90., 120.):
            c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
            along = np.c_[x - 40., np.zeros(len(x)), np.zeros(len(x))]
            away = np.c_[x * c, -x * s, np.zeros(len(x))]
            tr = roads._TileRoads([("a", SimpleNamespace(width=8.), along, 0.),
                                   ("b", SimpleNamespace(width=8.), away, 0.)])
            out = [{"pts": line + np.array([*off, 0.]) * 5.25, "side": 1, "w": 2.5, "fid": f, "j": (False, False),
                    "open": (True, True), "median": False}
                   for f, line, off in (("a", along, (0., 1.)), ("b", away, (s, c)))]
            cuts = roads._RoadCuts(tr, np.ones(2, bool), tr.half - 0.05)
            for r in roads.join_walk_ends(out, [], tr, np.zeros(2, bool)):
                curb = np.asarray(self.slabs(r, 1))
                s_ = np.linspace(0., 1., 21)[:, None]
                fine = np.concatenate([a_ + s_ * (b_ - a_) for a_, b_ in zip(curb[:, :2], curb[1:, :2])
                                       if np.hypot(*(b_ - a_)) < 12.])
                self.assertFalse(cuts.inside(np.ascontiguousarray(fine)).any(), f"{turn:.0f} degrees")


class WallRunsTest(unittest.TestCase):
    def test_no_wall_under_a_bridge_deck(self):
        # the Bruce Highway (the user's report, 2026-10-21): beside a motorway under an overpass the ground is the
        # abutment's fill; the wall rose to it, through the deck
        xy = np.c_[np.zeros(21), np.arange(-20.0, 21.0, 2.0)]          # a wall line along a road at z 8
        z = np.full(len(xy), 8.0)
        deck = {"deck": True, "w": 10.0, "n": [[-50.0, 0.0, 16.0], [50.0, 0.0, 16.0]]}   # 8 m over it, 10 m wide
        under = roads._under_decks(xy, z, [deck])
        self.assertTrue(under[np.abs(xy[:, 1]) <= 5 + roads.WALL_DECK_MARGIN_M].all())
        self.assertFalse(under[np.abs(xy[:, 1]) > 5 + roads.WALL_DECK_MARGIN_M + 0.5].any())
        low = dict(deck, n=[[-50.0, 0.0, 9.0], [50.0, 0.0, 9.0]])      # a deck at the road's own level: its approach
        self.assertFalse(roads._under_decks(xy, z, [low]).any())

    def test_one_wall_over_a_wavering_cut(self):
        cut = np.array([0, 0.5, 2.5, 1.9, 2.2, 1.5, 0.9, 1.0, 2.4, 2.6, 1.3, 0.2, 0, 2.1, 0, 0, 0])
        w = roads._wall_runs(cut)
        self.assertTrue(w[2:11].all(), "one wall from 2 to 10 (the 0.9 / 1.0 dip filled)")
        self.assertFalse(w[:2].any() or w[11:].any(), "no stub for a lone 2.1 m sample")


class ViewOrderTest(unittest.TestCase):
    def test_tiles_in_view_come_first(self):
        # the camera looks east: a tile 600 m east is built before one 400 m west, the car's own tile first
        import types
        import roads as r
        conn = types.SimpleNamespace(cam={"x": 0.0, "y": 0.0, "fx": 1.0, "fy": 0.0, "fovDeg": 60}, cam_aid=1)
        key = r.view_key(conn, 1, 128.0, 128.0)
        want = [(-2, 0), (3, 0), (0, 0)]
        self.assertEqual(sorted(want, key=key), [(0, 0), (3, 0), (-2, 0)])
        plain = r.view_key(types.SimpleNamespace(cam=None), 1, 128.0, 128.0)
        self.assertEqual(sorted(want, key=plain), [(0, 0), (-2, 0), (3, 0)])
        other = r.view_key(conn, 2, 128.0, 128.0)            # (the camera of another anchor's frame: ignored)
        self.assertEqual(sorted(want, key=other), [(0, 0), (-2, 0), (3, 0)])


class ChainResolveTest(unittest.TestCase):
    """BridgeProfiles._resolve: a cell loaded at a loose end can put a longer copy of a part already in the chain into
    the pool (its ends then new); the chain is followed on instead of failing (KeyError, a Chicago road tile,
    2026-10-24), whatever order the set of keys comes in, with the cells read in their own order (CANON_LOAD) or as
    reached; and a part no loaded cell gives (a read short this time) is never lost from the chain."""

    def _grown(self, canon):
        spec = type("Spec", (), {"width": 8.0})()

        def part(x0, x1, n):
            return (spec, np.array([[x0, 0.0], [x1, 0.0]]), LAT, 1.0, n)

        class Grown(roads.BridgeProfiles):
            CANON_LOAD = canon

            def _cell_entries(self, key):       # (every loaded cell: a, and b's longer copy)
                return [(("a", 0), part(0.0, 100.0, 2)), (("b", 0), part(100.0, 300.0, 9))], []
        return Grown, part

    def test_part_grown_by_a_loaded_cell(self):
        for canon in (False, True):
            Grown, part = self._grown(canon)
            for first in (("a", 0), ("b", 0)):
                res = Grown(FRAME, lambda key: None, lambda la, lo: np.zeros(np.shape(la)))
                pool = {("a", 0): part(0.0, 100.0, 2), ("b", 0): part(100.0, 200.0, 2)}
                if first == ("b", 0):
                    pool = {("b", 0): pool[("b", 0)], ("a", 0): pool[("a", 0)]}
                self.assertEqual(res._resolve(("a", 0), pool, {}, set()), [("a", 0), ("b", 0)], (canon, first))
                self.assertEqual(float(pool[("b", 0)][1][-1][0]), 300.0, (canon, first))

    def test_a_part_no_loaded_cell_gives_stays(self):
        """CANON_LOAD rebuilds the pool from the loaded cells on each pass: a part they do not give (here the start
        itself, in no cell: as after a read that came back short) stays in the chain, no KeyError."""
        spec = type("Spec", (), {"width": 8.0})()

        class Empty(roads.BridgeProfiles):
            CANON_LOAD = True

            def _cell_entries(self, key):
                return [], []
        res = Empty(FRAME, lambda key: None, lambda la, lo: np.zeros(np.shape(la)))
        pool = {("a", 0): (spec, np.array([[0.0, 0.0], [100.0, 0.0]]), LAT, 1.0, 2)}
        ground = {("r", "g"): [np.array([[50.0, -50.0], [50.0, 50.0]])]}
        self.assertEqual(res._resolve(("a", 0), pool, ground, set()), [("a", 0)])
        self.assertIn(("a", 0), pool)
        self.assertIn(("r", "g"), ground)


class TunnelReachTest(unittest.TestCase):
    """GitHub #450: a tunnel's portal inside the carriageway of a road crossing over it moves out past that road."""

    def _ranges(self, lines, classes, flags):
        return roads.level_ranges(features(lines, classes, flags=flags), 0)

    def test_a_joint_with_a_short_tunnel_that_is_dropped_is_a_portal(self):
        """The road goes on in another feature's tunnel of a few metres, which a street along it takes away altogether: the
        first tunnel's end moves out of that street's lanes as with no tunnel behind it; with a long one it stays."""
        main, street = [(-200.0, 0.0), (0.0, 0.0)], [(-60.0, -3.0), (60.0, 3.0)]

        def got(*tail):
            """(where the main tunnel ends, whether each piece of the tail has a tunnel)"""
            f = features([main, street] + [[(a, 0.0), (b, 0.0)] for a, b, _e in tail], ["motorway", "primary"] + ["motorway"] * len(tail),
                         flags=[(0, "is_tunnel", 0.5, 1.0)] + [(2 + i, "is_tunnel", 0.0, e) for i, (_a, _b, e) in enumerate(tail)])
            r = [[v for v in roads.level_ranges(f, i) if v[2] == "tunnel"] for i in (0, *range(2, 2 + len(tail)))]
            return r[0][0][1], [bool(v) for v in r[1:]]
        self.assertEqual(got((0.0, 400.0, 1.0)), (1.0, [True]))
        end, tail = got((0.0, 60.0, 0.2))
        self.assertEqual(tail, [False])
        self.assertLess(end, 0.9)
        self.assertEqual(got((0.0, 60.0, 0.2))[0], got()[0])

    def test_a_portal_in_a_carriageway_moves_past_it(self):
        # the tunnel road east-west, 400 m, its tunnel -20 .. +20 m; a motorway crossing at +18 m
        got = self._ranges([[(-200.0, 0.0), (200.0, 0.0)], [(18.0, -100.0), (18.0, 100.0)]],
                           ["unclassified", "motorway"], [(0, "is_tunnel", 0.45, 0.55)])
        (a, b, k), = got
        self.assertEqual(k, "tunnel")
        self.assertAlmostEqual(a, 0.45, places=4)                # (the other portal: no road there)
        half = roads.road_specs(features([[(18.0, -100.0), (18.0, 100.0)]], ["motorway"]))[0].width / 2
        self.assertGreaterEqual(b * 400.0 - 200.0, 18.0 + half + roads.TUNNEL_PORTAL_CLEAR_M - 0.01)

    def test_a_portal_in_the_lanes_of_a_road_alongside_moves_into_the_tunnel(self):
        # a service tunnel mapped as a ground stretch in a motorway's lanes, its portal there (the Gotthard road tunnel's
        # service gallery at Goeschenen): the portal moves in until it is clear of the motorway
        got = self._ranges([[(-200.0, 0.0), (-40.0, 0.0), (200.0, -80.0)], [(-200.0, 2.0), (-20.0, 2.0)]],
                           ["service", "motorway"], [(0, "is_tunnel", 0.3, 1.0)])
        (a, b, k), = got
        self.assertEqual(k, "tunnel")
        self.assertGreater(a, 0.3 + 0.01)
        self.assertAlmostEqual(b, 1.0, places=4)
        # entirely in its lanes: no tunnel
        got = self._ranges([[(-200.0, 0.0), (200.0, 0.0)], [(-250.0, 1.0), (250.0, 1.0)]],
                           ["service", "motorway"], [(0, "is_tunnel", 0.45, 0.5)])
        self.assertEqual(got, [])

    def test_a_road_away_from_the_portal_or_joined_there_moves_nothing(self):
        for other in ([(60.0, -100.0), (60.0, 100.0)],     # 40 m outside the portal
                      [(0.0, -100.0), (0.0, 100.0)],       # over the middle, its carriageway inside
                      [(21.0, 0.0), (21.0, 100.0)]):       # a side road joining the approach (its end there)
            got = self._ranges([[(-200.0, 0.0), (200.0, 0.0)], other], ["unclassified", "motorway"],
                               [(0, "is_tunnel", 0.45, 0.55)])
            self.assertEqual([(round(a, 4), round(b, 4), k) for a, b, k in got], [(0.45, 0.55, "tunnel")], other)

    def test_its_own_approach_joined_at_the_portal_keeps_the_portal(self):
        # an underpass under I-280 (37.6002, -122.4240): the service road's tunnel starts at its feature's first point,
        # its approach a separate road ending there and going on in line. It was taken for a road alongside and the
        # portal moved 5 m in, onto the embankment: the underpass graded as an open road, a trench across the freeway
        got = self._ranges([[(0.0, 0.0), (400.0, 0.0)], [(-28.0, -4.0), (0.0, 0.0)]], ["service", "service"],
                           [(0, "is_tunnel", 0.0, 0.25)])
        self.assertEqual([(round(a, 4), round(b, 4), k) for a, b, k in got], [(0.0, 0.25, "tunnel")])

    # a tunnel's last metres in the lanes of a street running along over it, and what goes on from its end
    TUNNEL, STREET = [(-200.0, 0.0), (0.0, 0.0)], [(-60.0, -3.0), (60.0, 3.0)]

    def _end(self, *more, flags=()):
        got = self._ranges([self.TUNNEL, self.STREET, *(ln for ln, _c in more)], ["motorway", "primary", *(c for _l, c in more)],
                           [(0, "is_tunnel", 0.5, 1.0), *flags])
        (a, b, k), = got
        self.assertEqual(k, "tunnel")
        self.assertAlmostEqual(a, 0.5, places=4)
        return b

    def test_a_joint_of_two_tunnels_is_no_portal(self):
        """A city motorway under an avenue: the map parts the tunnel at a fork right under the avenue. The rule
        for a portal in another road's lanes cut 19 and 53 m off the arms, and the road rose into the avenue there."""
        on = ([(0.0, 0.0), (200.0, 0.0)], "motorway")
        arm = ([(0.0, 0.0), (200.0, -60.0)], "motorway")
        self.assertLess(self._end(), 0.98)                                          # (its last portal: moved in, as before)
        self.assertEqual(self._end(on, flags=[(2, "is_tunnel", 0.0, 1.0)]), 1.0)
        self.assertEqual(self._end(on, arm, flags=[(2, "is_tunnel", 0.0, 1.0), (3, "is_tunnel", 0.0, 0.5)]), 1.0)

    # a tunnel's last piece from its joint at 0 to its portal at 90, the joint in the lanes of a road along it, which a ramp
    # beside the piece leaves
    MAIN, PIECE, ALONG = [(-400.0, 0.0), (0.0, 0.0)], [(0.0, 0.0), (300.0, 0.0)], [(-60.0, -4.0), (10.0, -4.0)]
    RAMP = [(10.0, -4.0), (60.0, -5.0), (90.0, -9.0), (250.0, -40.0)]

    def _joint(self, *roads_, rule=True, piece=None, to=0.3, surface=False):
        """(the start of the piece's tunnel, the end of the tunnel before it) as fractions of their roads."""
        f = features([self.MAIN, piece or self.PIECE, *(ln for ln, _c in roads_)], ["motorway", "motorway", *(c for _l, c in roads_)],
                     flags=[(0, "is_tunnel", 0.5, 1.0), (1, "is_tunnel", 0.0, to)])
        with mock.patch.object(roads, "RAMP_JOINTS", rule), \
                mock.patch.object(roads, "MAPPED_RANGES", lambda: surface):
            before, piece = ([r for r in roads.level_ranges(f, i) if r[2] == "tunnel"] for i in (0, 1))
        return piece[0][0] if piece else None, before[-1][1] if before else None

    def test_a_joint_in_the_lanes_of_a_road_along_it_that_a_ramp_leaves_stays_a_portal(self):
        """A dense city centre: the last piece, held down at that joint, kept its roof beside the ramp, and the ground over it stood
        4 m high across it. (With the Revamped roads the map's own ranges.)"""
        roads_ = (self.ALONG, "motorway"), (self.RAMP, "motorway")
        self.assertEqual(self._joint(*roads_, rule=False), (0.0, 1.0))
        start, _end = self._joint(*roads_)
        self.assertGreater(start, 0.03)
        self.assertEqual(self._joint(*roads_, surface=True), (0.0, 1.0))
        # (its tunnel drawn the other way, and the ramp in two pieces of the map: the same)
        back = features([self.MAIN, self.PIECE[::-1], self.ALONG, self.RAMP], ["motorway"] * 4,
                        flags=[(0, "is_tunnel", 0.5, 1.0), (1, "is_tunnel", 0.7, 1.0)])
        (_a, b, _k), = roads.level_ranges(back, 1)
        self.assertAlmostEqual(1.0 - b, start, places=6)

    def test_a_joint_by_any_other_road_is_no_portal(self):
        """Washington: a street over the joint of a tunnel under it, the tunnel brought up to the ground there stood 1.3 m high in
        it. The street across it, askew, along it without a ramp or on top of it, a ramp by a joint in no road's lanes, one of
        another class, one beside a few metres, a longer or a shorter piece."""
        m, along, ramp = "motorway", self.ALONG, self.RAMP
        long, short = [(0.0, 0.0), (600.0, 0.0)], [(0.0, 0.0), (100.0, 0.0)]
        for name, roads_, more in (
                ("a street across it", [([(0.5, -80.0), (0.5, 80.0)], m)], {}),
                ("a street across it and the ramp", [([(0.5, -80.0), (0.5, 80.0)], m), (ramp, m)], {}),
                ("askew", [([(-40.0, -40.0), (40.0, 40.0)], m), (ramp, m)], {}),
                ("along it, no ramp", [(along, m)], {}),
                ("on top of it", [(along, m), ([(-60.0, 1.0), (250.0, 1.0)], m)], {}),
                ("from side to side", [([(-60.0, -5.0), (120.0, 10.0)], m)], {}),
                ("no road over it", [([(-60.0, -14.0), (10.0, -14.0)], m), (ramp, m)], {}),
                ("a town's street", [(along, m), (ramp, "residential")], {}),
                ("under a town's street", [(along, "residential"), (ramp, m)], {}),
                ("a few metres", [(along, m), ([(10.0, -4.0), (35.0, -5.0), (60.0, -60.0)], m)], {}),
                ("a longer piece", [(along, m), ([(10.0, -4.0), (170.0, -5.0), (200.0, -9.0), (350.0, -40.0)], m)],
                 {"piece": long}),
                ("a shorter piece", [(along, m), (ramp, m)], {"piece": short})):
            with self.subTest(name):
                self.assertEqual(self._joint(*roads_, **more), self._joint(*roads_, rule=False, **more))
                if name not in ("on top of it", "from side to side", "a shorter piece"):        # (those: no piece left at all)
                    self.assertEqual(self._joint(*roads_, **more), (0.0, 1.0))

    def test_a_ramps_joint_after_a_piece_between_two_tunnels_is_no_portal(self):
        """The tunnel before the joint a piece of 5 to 130 m from one joint to the next, 8 m of ground over them: that next joint
        stayed held inside the hill, and the ground over the piece before it stood up to 5.4 m high in the road along them
        (0 m without the rule at all). The rule stays where that piece has a road in the open at its other end, as at Porte
        Maillot."""
        m = "motorway"

        def ground(la, lo):
            e, n, _ = FRAME.geodetic_to_enu(np.asarray(la, float), np.asarray(lo, float), 0.0)
            return np.where((np.asarray(e) <= -300.0) | (np.asarray(e) >= 90.0), 0.0, np.interp(e, [-300.0, -260.0], [0.0, 8.0]))

        for middle, back in ((5, 0), (10, 0), (20, 0), (30, 0), (45, 0), (45, 100), (70, 100), (100, 100), (130, 100)):
            along = [(-60.0 - back, -4.0), (10.0, -4.0)]
            for turned in (False, True):
                piece = [(-middle, 0.0), (0.0, 0.0)]
                f = features([[(-400.0 - middle, 0.0), (-middle, 0.0)], piece[::-1] if turned else piece, self.PIECE, along, self.RAMP],
                             [m] * 5, flags=[(0, "is_tunnel", 0.25, 1.0), (1, "is_tunnel", 0.0, 1.0), (2, "is_tunnel", 0.0, 0.3)])
                with self.subTest(middle=middle, back=back, turned=turned), mock.patch.object(roads, "MAPPED_RANGES", lambda: False):
                    key, box = str(mapcells.cell_of(LAT, LON)), (-400.0, -100.0, 400.0, 100.0)
                    cell = lambda k: f if str(k) == key else None
                    t = roads.TunnelProfiles(FRAME, cell, ground)
                    t.raw = ground
                    x = np.arange(along[0][0], 10.0)
                    la, lo, _ = FRAME.enu_to_geodetic(x, np.full(len(x), -4.0), 0.0)
                    up = roads.block_arch_raise(t, cell, FRAME, la, lo, ground(la, lo), box) - ground(la, lo)
                    self.assertLess(float(np.max(up)), 0.05)
                    self.assertEqual(roads.level_ranges(f, 2)[0][0], 0.0)
        open_ = features([[(-30.0, 0.0), (0.0, 0.0)], self.PIECE, self.ALONG, self.RAMP], [m] * 4,
                         flags=[(0, "is_tunnel", 0.0, 1.0), (1, "is_tunnel", 0.0, 0.3)])
        with mock.patch.object(roads, "MAPPED_RANGES", lambda: False):
            self.assertGreater(([r for r in roads.level_ranges(open_, 1) if r[2] == "tunnel"] or [(1.0,)])[0][0], 0.03)

    def test_a_last_piece_with_its_portal_beside_a_street_is_left_out(self):
        """A dense city centre: a slip road's last 40 m of tunnel, its portal 1 m beside the carriageway of a street along it, or
        in it, or a shorter piece: none. (Kept, it came up 10 m in its 31 m elsewhere in that city, and the floors of the five
        tunnels at its other end, which lie open without it, went back into the hill with holes in them.)"""
        def piece(beside, long):
            half = roads.road_specs(features([self.STREET], ["residential"]))[0].width / 2
            y = half + beside
            f = features([[(-200.0, 0.0), (0.0, 0.0)], [(0.0, 0.0), (300.0, 0.0)], [(-250.0, y), (60.0, y)]],
                         ["residential", "motorway", "residential"],
                         flags=[(0, "is_tunnel", 1.0 - long / 200.0, 1.0), (1, "is_tunnel", 0.0, 1.0)])
            return [(round(a * 200.0, 1), round(b * 200.0, 1)) for a, b, k in roads.level_ranges(f, 0) if k == "tunnel"]
        self.assertEqual(piece(1.0, 40.0), [])
        self.assertEqual(piece(-1.0, 40.0), [])
        self.assertEqual(piece(1.0, 20.0), [])

    def test_a_bridge_ending_over_a_tunnel_s_lanes_goes_on_past_them(self):
        """A dense city centre: a bridge mapped up to the middle of an underpass mapped as a tunnel, which the lidar shows open.
        The street behind the bridge stood on a mound 8 m high in the underpass's lanes."""
        def ends(at, *tunnels, flags=None, split=None, cls="secondary"):
            """Where the bridge from x = -60 to at ends (m), on a road (cls) to x = 200 (split: in two features, parted there)."""
            lines = [[(-200.0, 0.0), (200.0, 0.0)]] if split is None else [[(-200.0, 0.0), (split, 0.0)], [(split, 0.0), (200.0, 0.0)]]
            n = len(lines)
            first = lines[0][1][0] + 200.0
            f = features([*lines, *([(x, -100.0), (x, 100.0)] for x in tunnels)], [cls] * n + ["secondary"] * len(tunnels),
                         flags=[(0, "is_bridge", 140.0 / first, (at + 200.0) / first),
                                *((n + i, "is_tunnel", *(flags or (0.42, 0.58))) for i in range(len(tunnels)))])
            out = -60.0
            for i in range(n):
                for a, b, k in roads.level_ranges(f, i):
                    x0, x1 = lines[i][0][0], lines[i][1][0]
                    if k == "bridge" and x0 + a * (x1 - x0) <= out + 0.5:
                        out = x0 + b * (x1 - x0)
            return out
        half = roads.road_specs(features([[(0.0, -100.0), (0.0, 100.0)]], ["secondary"]))[0].width / 2
        past = half + roads.SKEW_MARGIN_M + roads.SKEW_SLOPE_M
        self.assertAlmostEqual(ends(1.0, 2.0), 2.0 + past, places=1)
        # (the next tunnel, which it then ends over, too; and on into the road it is joined to)
        self.assertAlmostEqual(ends(1.0, 2.0, 2.0 + past), 2.0 + 2 * past, places=1)
        self.assertAlmostEqual(ends(1.0, 2.0, split=3.0), 2.0 + past, places=1)
        # an end before the tunnel's lanes or past them, or over one inside the hill, its mouths 30 or 96 m off: as mapped
        # (carried over a tunnel 30 m in, a flyover came out 4 m too high and took the roundabout behind it up with it)
        for got in (ends(1.0, 1.0 + half + 1.0), ends(1.0, 1.0 - half - 1.0), ends(1.0, 2.0, flags=(0.35, 0.65)),
                    ends(1.0, 2.0, flags=(0.02, 0.98))):
            self.assertAlmostEqual(got, 1.0, places=1)
        # (just past the tunnel's middle line too; and of two tunnels one over the other the farther side, in any order)
        self.assertAlmostEqual(ends(1.0, 0.5), 0.5 + past, places=1)
        self.assertAlmostEqual(ends(1.0, 0.5, 3.0), ends(1.0, 3.0, 0.5), places=3)
        self.assertGreaterEqual(ends(1.0, 0.5, 3.0), 3.0 + past - 0.05)
        # (past three, one after the other: farther than SKEW_MAX_M)
        self.assertAlmostEqual(ends(1.0, 2.0, 14.0, 26.0), 26.0 + past, places=1)
        self.assertGreater(25.0 + past, roads.SKEW_MAX_M)
        self.assertAlmostEqual(ends(1.0, 2.0, 14.0, 26.0, split=1.0), 26.0 + past, places=1)     # (all of it on the next road)
        # (a service road's, one car wide: as mapped. One that went on took the street behind it up 1.7 m, a ledge)
        self.assertAlmostEqual(ends(1.0, 2.0, cls="service"), 1.0, places=1)

    def test_a_bridge_range_past_its_road_s_end_is_read(self):
        """A range that ends past its road's own end (1.9 of its length) over a tunnel: to the road's end, no error."""
        for line, tail in (([(-200.0, 0.0), (1.0, 0.0)], []), ([(-200.0, 0.0), (1.0, 0.0)], [[(1.0, 0.0), (100.0, 0.0)]])):
            f = features([line, *tail, [(2.0, -100.0), (2.0, 100.0)]], ["secondary"] * (2 + len(tail)),
                         flags=[(0, "is_bridge", 0.8, 1.9), (1 + len(tail), "is_tunnel", 0.42, 0.58)])
            got = [r for r in roads.level_ranges(f, 0) if r[2] == "bridge"]
            self.assertAlmostEqual(got[-1][1], 1.0, places=6)

    def test_a_bridge_s_reach_leaves_the_next_road_s_tunnel_as_it_is(self):
        """A bridge mapped up to x = 0, lengthened over the road under it onto the next road, which goes into a tunnel of its own
        near there: bridge up to that tunnel. The next road became a tunnel from the bridge's end on."""
        def after(*tunnels, turned=False):
            """The next road's ranges (m from the bridge's end), its tunnels given so; turned: drawn towards the bridge."""
            road = [(0.0, 0.0), (200.0, 0.0)]
            f = features([[(-200.0, 0.0), (0.0, 0.0)], road[::-1] if turned else road, [(-1.0, -100.0), (-1.0, 100.0)]],
                         ["secondary"] * 3, flags=[(0, "is_bridge", 0.7, 1.0), *((1, "is_tunnel", *(
                             (1.0 - b / 200.0, 1.0 - a / 200.0) if turned else (a / 200.0, b / 200.0))) for a, b in tunnels)])
            got = [(a * 200.0, b * 200.0, k) for a, b, k in roads.level_ranges(f, 1)]
            return [(200.0 - b, 200.0 - a, k) for a, b, k in got[::-1]] if turned else got
        for turned in (False, True):
            far = after(turned=turned)
            self.assertEqual([r[2] for r in far], ["bridge"])
            reach = far[0][1]
            self.assertGreater(reach, 7.0)
            # (inside the reach, right at its end, a short gap past it, which is bridged too; and a short one wholly inside it)
            for tunnels in ([(5.0, 120.0)], [(reach, 120.0)], [(reach + 3.0, 120.0)], [(3.0, 6.0)]):
                with self.subTest(turned=turned, tunnels=tunnels), mock.patch.object(roads, "MAPPED_RANGES", lambda: False):
                    got = after(*tunnels, turned=turned)
                    self.assertEqual(got[0][2], "bridge", got)
                    self.assertAlmostEqual(got[0][0], 0.0, places=3)
                    first = tunnels[0][0]
                    self.assertAlmostEqual(got[0][1], first, places=2)
                    self.assertAlmostEqual(got[1][0], first, places=2)
                    self.assertAlmostEqual(got[1][1], tunnels[0][1], places=2)
                    self.assertEqual([r[2] for r in got], ["bridge", "tunnel"])

    def test_a_bridge_past_a_tunnel_ends_with_both_corners_clear(self):
        """Its road turns along the tunnel just past it: the end of a straight road's reach left one corner over the cutting, a
        hole between deck and road, 7 m over the lanes (a dense city centre)."""
        def past(bend, turn, parted=None):
            """(m the bridge, mapped to x = 1 over a tunnel at x = 2, goes on; how far its near corner stands from the lanes), on
            a road that turns by turn degrees at x = bend (parted: in two features there)."""
            c, s = np.cos(np.radians(turn)), np.sin(np.radians(turn))
            full = [(-200.0, 0.0), (bend, 0.0), (bend + 150.0 * c, 150.0 * s)]
            lines = [full] if parted is None else [[full[0], (parted, 0.0)], [(parted, 0.0), *full[1 if parted < bend else 2:]]]
            lens = [float(np.hypot(*np.diff(np.array(ln), axis=0).T).sum()) for ln in lines]
            f = features([*lines, [(2.0, -100.0), (2.0, 100.0)]], ["secondary"] * (len(lines) + 1),
                         flags=[(0, "is_bridge", 0.2, 201.0 / lens[0]), (len(lines), "is_tunnel", 0.42, 0.58)])
            far = sum(r[1] * lens[i] - (201.0 if i == 0 else 0.0) for i in range(len(lines)) for r in roads.level_ranges(f, i)
                      if r[2] == "bridge")
            spec, tube = roads.road_specs(f)[0], roads.road_specs(f)[-1]
            t = 1.0 + far - bend
            x = 1.0 + far if t <= 0 else bend + t * c - spec.width / 2 * s
            return far, x - 2.0 - tube.width / 2
        want = roads.SKEW_MARGIN_M + roads.SKEW_SLOPE_M / 2
        straight = past(200.0, 0.0)[0]
        far, clear = past(8.0, 45.0)
        self.assertGreater(far, straight + 1.0)
        self.assertTrue(want - 0.1 < clear < want + 0.6, clear)
        # (the same where the map parts the road at the bend, or before it)
        for at in (3.0, 8.0):
            self.assertAlmostEqual(past(8.0, 45.0, at)[0], far, places=1)
        # (a sharper turn: on while the corner is over the lanes themselves)
        for turn in (65.0, 70.0):
            self.assertGreater(past(6.0, turn)[1], 0.0)
        # (a road that runs along the tunnel from there never gets its bridge clear of it: no 20 m more for nothing)
        for bend in (6.0, 9.0, 13.0):
            self.assertAlmostEqual(past(bend, 90.0)[0], straight, places=1)

    def test_a_bridge_ending_over_a_joined_or_deep_tunnel_ends_as_mapped(self):
        """Tunnels mapped as features of their own: an underpass between its open approaches is passed as the same one in one
        feature is; not one that the bridge's road is joined to, nor the joint of two pieces far inside the hill."""
        def end(lines, tunnels):
            f = features([[(-200.0, 0.0), (200.0, 0.0)], *lines], ["secondary"] * (len(lines) + 1),
                         flags=[(0, "is_bridge", 0.35, 0.5025), *((i + 1, "is_tunnel", 0.0, 1.0) for i in tunnels)])
            return [-200.0 + 400.0 * b for a, b, k in roads.level_ranges(f, 0) if k == "bridge"][0]
        half = roads.road_specs(features([[(0.0, -100.0), (0.0, 100.0)]], ["secondary"]))[0].width / 2
        past = half + roads.SKEW_MARGIN_M + roads.SKEW_SLOPE_M
        own = [[(2.0, -100.0), (2.0, -16.0)], [(2.0, -16.0), (2.0, 16.0)], [(2.0, 16.0), (2.0, 100.0)]]
        self.assertAlmostEqual(end(own, [1]), 2.0 + past, places=1)
        # (in two pieces, its portals as near; the joint alone near, the portals 300 m off)
        halves = [[(2.0, -100.0), (2.0, -16.0)], [(2.0, -16.0), (2.0, 10.0)], [(2.0, 10.0), (2.0, 16.0)], [(2.0, 16.0), (2.0, 100.0)]]
        self.assertAlmostEqual(end(halves, [1, 2]), 2.0 + past, places=1)
        deep = [[(2.0, -400.0), (2.0, -300.0)], [(2.0, -300.0), (2.0, 10.0)], [(2.0, 10.0), (2.0, 310.0)], [(2.0, 310.0), (2.0, 400.0)]]
        self.assertAlmostEqual(end(deep, [1, 2]), 1.0, places=1)
        # (and one whose own road comes up to the bridge's road 25 m on is no less under it)
        up = [[(2.0, -100.0), (2.0, 40.0), (26.0, 60.0), (26.0, 0.0)]]
        f = features([[(-200.0, 0.0), (26.0, 0.0), (200.0, 0.0)], *up], ["secondary"] * 2,
                     flags=[(0, "is_bridge", 0.35, 0.5025), (1, "is_tunnel", 0.37, 0.5)])
        self.assertAlmostEqual([-200.0 + 400.0 * b for a, b, k in roads.level_ranges(f, 0) if k == "bridge"][0], 2.0 + past, places=1)
        # (a ramp down into a tunnel that leaves the road at the bridge's end: an ordinary street behind it)
        f = features([[(-200.0, 0.0), (0.0, 0.0)], [(0.0, 0.0), (200.0, 0.0)], [(0.0, 0.0), (150.0, 80.0)]], ["secondary"] * 3,
                     flags=[(0, "is_bridge", 0.0, 1.0), (2, "is_tunnel", 0.0, 0.9)])
        self.assertEqual(roads.level_ranges(f, 1), [])

    def test_an_end_with_a_road_on_the_ground_at_it_is_a_portal(self):
        on = ([(0.0, 0.0), (200.0, 0.0)], "motorway")
        ramp = ([(0.0, 0.0), (200.0, -60.0)], "motorway")
        # (the other arm comes out here; or the tunnel there begins only further on)
        joined = self._end(on, ramp, flags=[(2, "is_tunnel", 0.0, 1.0)])
        later = self._end(on, flags=[(2, "is_tunnel", 0.2, 1.0)])
        self.assertEqual((joined, later), (self._end(on, ramp), self._end(on)))


class TunnelCoverRoadsTest(unittest.TestCase):
    """GitHub #450: a covered tunnel section goes on until the road crossing over it is covered."""

    def test_a_short_arch_grows_under_the_whole_carriageway(self):
        import fast
        fast.require(95, "tunnel_cover_roads")
        s = np.arange(0.0, 72.1, 4.0)
        xy = np.c_[s, np.zeros_like(s)]
        kinds = np.zeros(len(s), np.int64)
        kinds[(s >= 16) & (s <= 24)] = 1                   # an 8 m arch ...
        road = np.array([[20.0, -50.0], [20.0, 50.0]])     # ... under a road 13 m wide crossing at 20 m
        out = np.asarray(fast._ef.tunnel_cover_roads(np.ascontiguousarray(xy), s, kinds, road, np.array([0, 2], np.int64),
                                                     np.array([6.5]), 2.0, 0.35, 15.0, 8.0))
        covered = s[out > 0]
        self.assertLessEqual(covered.min(), 20 - 8.5)
        self.assertGreaterEqual(covered.max(), 20 + 8.5)
        far = np.asarray(fast._ef.tunnel_cover_roads(np.ascontiguousarray(xy), s, kinds, road + [50.0, 0.0],
                                                     np.array([0, 2], np.int64), np.array([6.5]), 2.0, 0.35, 15.0, 8.0))
        np.testing.assert_array_equal(far, kinds)          # a road far from the arch: as it was

    def test_a_road_crossing_askew_is_covered_over_the_whole_tube(self):
        # (Perth's Northbridge Tunnel, 18 m wide, at 45 degrees under a street: the lid ended under its centre line, a
        # piece of the street hung in the lanes beside it)
        s = np.arange(0.0, 120.1, 4.0)
        xy = np.c_[s, np.zeros_like(s)]
        kinds = np.where(s >= 60, 2, 0)
        road = np.array([[10.0, -50.0], [110.0, 50.0]])
        cover = np.full(len(s), 9.0)
        edge = 60 - (6.5 + 9.0 * np.sqrt(.5)) / np.sqrt(.5)        # where its edge leaves the tube's far side
        got = [s[roads.cover_roads(xy, s, kinds, [road], [6.5], cover, tube) > 0].min() for tube in (0.0, 9.0)]
        self.assertGreater(got[0], edge)
        self.assertLessEqual(got[1], edge)
        square = np.array([[56.0, -50.0], [56.0, 50.0]])           # square across: the same whatever the tube's width
        a, b = (roads.cover_roads(xy, s, kinds, [square], [6.5], cover, tube) for tube in (0.0, 9.0))
        np.testing.assert_array_equal(a, b)
        # (not where no tube fits under it: the ramp's last metres at Porte Maillot)
        ramp = np.interp(s, [36.0, 60.0], [2.0, 9.0])
        low = roads.cover_roads(xy, s, kinds, [road], [6.5], ramp, 9.0)
        self.assertTrue((ramp[(low > 0) & (s < got[0])] >= roads.TUNNEL_LOW_H).all())
        self.assertGreater(s[low > 0].min(), got[1])

    def test_a_lid_goes_on_under_a_lane_s_edge_with_half_a_metre_over_the_lowest_tube(self):
        # (Baltimore's Harbor Tunnel, 39.264166, -76.563307: a service lane on the ground across a lid at 45 degrees, its
        # edge 5.63 and 5.57 m over the floor before the mouth; 5.7 m was asked and the lane's whole width fell into the
        # cut. A minor road's tube is lower; under less room nothing is carried on, as before.)
        from types import SimpleNamespace
        floor = np.array([-1.56, -1.495])
        lane = SimpleNamespace(_ground=lambda pts: np.full(len(pts), 4.074))
        q, pts = np.array([0, 1]), np.zeros((2, 2))
        for cls, low in (("motorway", roads.MAJOR_LOW_H), ("residential", roads.TUNNEL_LOW_H)):
            room = roads.TunnelProfiles._room_over(lane, SimpleNamespace(cls=cls), floor)(q, pts)
            np.testing.assert_allclose(room, 4.074 - floor)
            self.assertTrue((room >= low + roads.ASKEW_FIT_M).all())
            sunk = SimpleNamespace(_ground=lambda pts, low=low: np.full(len(pts), floor[0] + low + roads.ASKEW_FIT_M - 0.01))
            got = roads.TunnelProfiles._room_over(sunk, SimpleNamespace(cls=cls), floor)(q, pts)
            self.assertTrue(np.isnan(got).all(), "no tube fits under it: no lid")
        major = roads.TunnelProfiles._room_over(SimpleNamespace(_ground=lambda pts: np.full(len(pts), 3.0)),
                                                SimpleNamespace(cls="motorway"), floor)
        self.assertEqual(np.isnan(major(q, pts, np.array([True, False]))).tolist(), [False, True])  # (along it: a low arch)
        self.assertLess(4.074 - floor[0], roads.MAJOR_LOW_H + roads.BORE_FIT_M)      # (what failed before)
        self.assertLess(roads.ASKEW_FIT_M, roads.BORE_FIT_M)
        self.assertGreaterEqual(roads.ASKEW_FIT_M, roads.ARCH_SOIL_MIN - 0.1 - 1e-9)

    def test_a_lid_goes_on_under_the_far_edge_of_a_street_before_an_open_cut(self):
        # (Baltimore's I-895 between the Harbor Tunnel's lids: the elevation has the open cut up to the lid's edge, so no
        # cover on the tunnel's own line, and the street over it at 25 degrees fell into the cut with its outer lane)
        s = np.arange(0.0, 160.1, 1.0)
        xy = np.c_[s, np.zeros_like(s)]
        kinds = np.where(s <= 92, 2, 0)
        cover = np.where(s <= 96, 7.0, 0.2)
        t = np.radians(25.0)
        street = 80.0 + np.linspace(-150.0, 150.0, 61)[:, None] * [[np.cos(t), 0.0]]
        street = np.c_[street[:, 0], np.linspace(-150.0, 150.0, 61) * np.sin(t)]
        half, tube, asked = 6.5, 5.2, []
        edge = 80.0 + (half + tube * np.cos(t)) / np.sin(t)         # where the street's edge leaves the tube's

        def over(room):
            def f(q, pts, _along):
                asked.append((q, pts))
                return np.full(len(q), room)
            return f

        def end(o):
            return s[roads.cover_roads(xy, s, kinds, [street], [half], cover, tube, o) > 0].max()
        self.assertLess(end(None), edge - 4.0)                      # (by the ground on its own line alone)
        self.assertGreaterEqual(end(over(7.0)), edge)
        self.assertEqual(end(over(np.nan)), end(None))              # no room for a tube under the street: open as before
        for q, pts in asked:                                        # the street's own middle line is what is asked, beside the tube
            self.assertTrue((s[q] > 96).all())
            np.testing.assert_allclose(pts[:, 1], (pts[:, 0] - 80.0) * np.tan(t), atol=1e-6)
        # (nothing is asked where the ground on the line is cover enough, or the street crosses square)
        del asked[:]
        roads.cover_roads(xy, s, kinds, [street], [half], np.full(len(s), 7.0), tube, over(7.0))
        roads.cover_roads(xy, s, kinds, [np.array([[80.0, -50.0], [80.0, 50.0]])], [half], cover, tube, over(7.0))
        self.assertEqual(asked, [])

    def test_a_lid_goes_on_under_a_road_that_leaves_the_tunnel_along_its_mouth(self):
        # (a trunk road over a branch's lid turns away from it by a few degrees right at the
        # mouth, its middle line never crosses the branch's: the lid ended and its outer lane fell 2.4 m into the cut)
        s = np.arange(0.0, 160.1, 2.0)
        xy = np.c_[s, np.zeros_like(s)]
        kinds, cover, half, tube = np.where(s <= 80, 1, 0), np.where(s <= 82, 6.0, 1.0), 6.0, 4.0
        road = np.array([[10.0, 1.0], [80.0, 3.0], [160.0, 19.0]])          # (clear of the tube's edge from 114 m on)
        asked = []

        def end(lines, rooms):
            def over(q, _pts, along):
                asked.append(np.asarray(along).copy())
                return np.asarray(rooms, float)[q]
            k = roads.cover_roads(xy, s, kinds, lines, [half] * len(lines), cover, tube, over)
            self.assertTrue((np.diff(k) <= 0).all(), "one section")
            return s[k > 0].max()
        room = np.full(len(s), 5.0)
        bare = end([road], room * np.nan)
        self.assertLessEqual(bare, 82.0)                                    # no tube fits under it: open as before
        self.assertTrue(asked[-1].all())                                    # (asked as a road along the tunnel)
        self.assertTrue(108.0 <= end([road], room) <= 116.0)                # until the road has left the tube
        self.assertEqual(end([road], np.where(s == 94, np.nan, room)), 92.0)        # never past a gap
        beside = road + [0.0, 6.0]                                          # comes up beside the tunnel, not over it
        self.assertEqual(end([beside], room), bare)
        self.assertEqual(end([np.array([[0.0, 0.5], [160.0, 8.0]])], room), bare)   # begins with it: its own way on
        flip = 160.0 - s[roads.cover_roads(xy, s, kinds[::-1], [road * [-1, 1] + [160.0, 0.0]], [half], cover[::-1], tube,
                                           lambda q, _p, _a: room[q]) > 0].min()
        self.assertEqual(flip, end([road], room))                           # at either end of a section

    def test_no_lid_along_a_mouth_in_the_lanes_of_a_tunnel_open_beside_it(self):
        """The street along one tunnel's mouth got its lid, and that roof stood 6 m high in two lanes of the next tunnel, open
        to the sky there and closer than the two are wide."""
        s = np.arange(0.0, 100.1, 5.0)
        a, b, z = ("a", 0), ("b", 0), np.zeros(len(s))
        pool = {k: (SimpleNamespace(width=16.0, cls="motorway"), np.c_[s, np.full(len(s), y)]) for k, y in ((a, 0.0), (b, 10.0))}
        kinds = np.where(s > 40.0, 2, 0)
        laid = {k: [z + 7.0, None, (False, False), z, kinds, True] for k in (a, b)}

        def told(kinds_b, floor_b=z):
            laid[b][3] = floor_b
            return roads.TunnelProfiles._open_in_lanes(a, pool[a][1], z, laid, {a: kinds, b: kinds_b}, pool, [a, b])
        near = told(kinds)
        np.testing.assert_array_equal(near, (s <= 40.0) & (s > 0.0))        # (not at 0: the other's line ends there)
        self.assertIsNone(told(np.full(len(s), 2)))                         # the other is roofed: a lid harms nobody
        self.assertIsNone(told(kinds, z + 6.0))                             # it lies a street's height over this one
        far = roads.TunnelProfiles._open_in_lanes(a, pool[a][1], z, {a: laid[a]}, {a: kinds}, pool, [a])
        self.assertTrue(far[1:-1].all(), "another network's: not known to be roofed")
        prof = SimpleNamespace(_ground=lambda p: np.full(len(p), 7.0))
        q, pts = np.array([2, 7, 12]), np.zeros((3, 2))
        room = lambda **kw: roads.TunnelProfiles._room_over(prof, pool[a][0], z, **kw)     # noqa: E731
        self.assertTrue(np.isfinite(room()(q, pts, np.full(3, True))).all())
        np.testing.assert_array_equal(np.isfinite(room(beside=near)(q, pts, np.full(3, True))), [False, False, True])
        self.assertTrue(np.isfinite(room(beside=near)(q, pts, np.full(3, False))).all())    # a street across it: as before

    def test_the_lid_under_a_road_along_a_motorways_mouth_fits_under_it(self):
        """It goes on where there is room for a low arch: that stretch is one, not the motorway's 5 m tube standing up to
        0.8 m through the road over it. The rest of the tunnel keeps its height. With the Revamped roads (MAPPED_RANGES,
        where no full tube's mouth is made a low arch) so for every class: up to 2.9 m through it."""
        import mapcells

        def ground(room):
            def g(la, lo):
                e, n, _u = FRAME.geodetic_to_enu(np.asarray(la, float), np.asarray(lo, float), 0.0)
                e, n = np.asarray(e), np.asarray(n)
                out = np.where((e >= -60.0) & (np.abs(n) < 1.5), 0.0, np.where(e < -60.0, 8.0, room))
                return np.where((e >= 60.0) | (e <= -300.0), 0.0, out)
            return g
        key = mapcells.cell_of(LAT, LON)
        for surface, cls, room in [(m, c, r) for m in (False, True) for c in ("motorway", "unclassified")
                                   for r in (4.2, 4.6, 5.6, 6.0)]:
            f = features([[(-400.0, 0.0), (-300.0, 0.0), (60.0, 0.0), (300.0, 0.0)], [(-200.0, -1.0), (-60.0, 3.0), (60.0, 14.0), (250.0, 40.0)]],
                         [cls, "trunk"], flags=[(0, "is_tunnel", 1 / 7, 460 / 700)])
            with self.subTest(surface=surface, cls=cls, room=room), mock.patch.object(roads, "MAPPED_RANGES", lambda on=surface: on):
                t = roads.TunnelProfiles(FRAME, lambda k: f if k == key else None, ground(room))
                parts = [(p, t.height(p[0])) for p in t.parts([f], (-400.0, -100.0, 400.0, 100.0))]
                past = [(p, h) for p, h in parts if np.asarray(p[2])[:, 0].max() > -40.0]
                self.assertTrue(past, "the lid goes on")
                for p, h in past:
                    self.assertLessEqual(float(np.asarray(p[3])[-1]) + h, room - 0.3)
                    self.assertGreaterEqual(h, roads.TUNNEL_LOW_H)
                self.assertGreaterEqual(max(h for _p, h in parts), roads.MAJOR_LOW_H)

    def test_the_lid_fits_under_that_road_past_a_street_across_it(self):
        """A street crossing the lid (its own piece was a full tube there, 1.9 m through the road along it; the lid before
        it 2.5 m), and nothing is dug for a taller one with the Revamped roads (MAPPED_RANGES: 5.5 m down)."""
        import mapcells
        key, at = mapcells.cell_of(LAT, LON), -30.0
        for surface, cls, room, street in [(m, c, r, h) for m in (False, True) for c in ("motorway", "secondary", "unclassified")
                                           for r, h in ((4.6, 4.6), (4.6, 7.5), (5.6, 8.0))]:
            def ground(la, lo, room=room, street=street):
                e, n, _u = FRAME.geodetic_to_enu(np.asarray(la, float), np.asarray(lo, float), 0.0)
                e, n = np.asarray(e), np.asarray(n)
                out = np.where((e >= -60.0) & (np.abs(n) < 1.5), 0.0, np.where(e < -60.0, 8.0, room))
                out = np.where(np.abs(e - at) < 5.0, street, out)
                return np.where((e >= 180.0) | (e <= -300.0), 0.0, out)
            f = features([[(-400.0, 0.0), (-300.0, 0.0), (180.0, 0.0), (300.0, 0.0)],
                          [(-200.0, -1.0), (-60.0, 3.0), (60.0, 14.0), (250.0, 40.0)], [(at, -60.0), (at, 60.0)]],
                         [cls, "trunk", "residential"], flags=[(0, "is_tunnel", 1 / 7, 580 / 700)])
            with self.subTest(surface=surface, cls=cls, room=room, street=street), \
                    mock.patch.object(roads, "MAPPED_RANGES", lambda on=surface: on):
                t = roads.TunnelProfiles(FRAME, lambda k: f if k == key else None, ground)
                past = 0
                for p in t.parts([f], (-400.0, -100.0, 400.0, 100.0)):
                    x, z = np.asarray(p[2])[:, 0], np.asarray(p[3])
                    on = (x > -58.0) & (x < -20.0)
                    past += int(on.sum())
                    if on.any():
                        self.assertLessEqual(float(z[on].max()) + t.height(p[0]), room - 0.3)
                        self.assertGreater(float(z[on].min()), -0.5)
                self.assertGreater(past, 8, "covered past the street")

    def test_a_measured_floor_is_the_one_without_that_lid(self):
        """The same floor, point by point, with the lid and with none: a hill whose sides slope (a short low arch between
        the tunnel and the lid took the measured depth at once), a street covered only because of the lid (a 3 m dip
        under it), more room than a full tube needs (a 3 m step at a joint in the lid)."""
        import mapcells
        key, over = mapcells.cell_of(LAT, LON), roads.TunnelProfiles._room_over
        for name, room, slope, street in (("slope", 5.7, 1.5, None), ("street", 5.7, 0.0, 100.0), ("high", 7.5, 0.0, None)):
            def ground(la, lo, room=room, slope=slope, street=street):
                e, n, _u = FRAME.geodetic_to_enu(np.asarray(la, float), np.asarray(lo, float), 0.0)
                e, n = np.asarray(e), np.asarray(n)
                out = np.where(np.abs(e) <= 75.0, 9.0, np.where(np.abs(n) < 1.5, 0.0, room))
                if slope:
                    out = np.maximum(out, 9.0 - np.maximum(np.abs(e) - 75.0, 0.0) / slope)
                if street:
                    out = np.where(np.abs(e - street) < 4.0, 7.5, out)
                return np.where((e >= 155.0) | (e <= -95.0), 0.0, out)
            end = 105.0 if name != "slope" else 145.0       # (a joint in the lid; past the lid for the slope)
            lines = [[(-195.0, 0.0), (-95.0, 0.0), (end, 0.0)], [(end, 0.0), (155.0, 0.0), (255.0, 0.0)],
                     [(-72.0, -1.0), (75.0, 3.0), (125.0, 8.0), (165.0, 18.0)]] + ([[(street, -60.0), (street, 60.0)]] if street else [])
            f = features(lines, ["motorway", "motorway", "trunk"] + ["residential"] * bool(street),
                         flags=[(0, "is_tunnel", 100.0 / (end + 195.0), 1.0), (1, "is_tunnel", 0.0, (155.0 - end) / (255.0 - end))])
            got = {}
            for lids in (True, False):
                with mock.patch.object(roads.TunnelProfiles, "_measured_floor", lambda _s, _k, _pool, xy: np.full(len(xy), -3.0)), \
                        mock.patch.object(roads.TunnelProfiles, "_room_over",
                                          lambda self, spec, floor, low=None, _l=True, lids=lids, **kw: over(self, spec, floor, low, lids and _l, **kw)):
                    parts = roads.TunnelProfiles(FRAME, lambda k: f if k == key else None, ground).parts([f], (-400.0, -100.0, 400.0, 100.0))
                got[lids] = {round(float(x), 2): float(z) for p in parts for x, z in zip(np.asarray(p[2])[:, 0], np.asarray(p[3]))}
            both = sorted(set(got[True]) & set(got[False]))
            with self.subTest(name):
                self.assertGreater(len(both), 30)
                self.assertGreater(len(got[True]), len(got[False]))         # (there is a lid)
                self.assertLess(max(abs(got[True][x] - got[False][x]) for x in both), 0.01)
                x = np.array(sorted(got[True]))
                self.assertLess(np.abs(np.diff([got[True][v] for v in x]) / np.diff(x)).max(), 0.2)

    def test_no_measured_floor_where_a_racetrack_opened_the_tunnel(self):
        """racedig finds no room for a tube under the track and opens the whole part: the road there stays at its own
        height, not at the depth its tunnel was measured at (7.5 to 12 m down, the lid's sections still said covered)."""
        import mapcells
        import racedig
        key, seen = mapcells.cell_of(LAT, LON), []

        def ground(la, lo):
            e, n, _u = FRAME.geodetic_to_enu(np.asarray(la, float), np.asarray(lo, float), 0.0)
            e, n = np.asarray(e), np.asarray(n)
            out = np.where(np.abs(e) <= 30.0, 9.0, np.where(np.abs(n) < 1.5, 0.0, 5.2))
            return np.where((e >= 110.0) | (e <= -50.0), 0.0, out)
        f = features([[(-150.0, 0.0), (-50.0, 0.0), (110.0, 0.0), (210.0, 0.0)], [(-27.0, -1.0), (30.0, 3.0), (80.0, 8.0), (120.0, 18.0)]],
                     ["motorway", "trunk"], flags=[(0, "is_tunnel", 100 / 360, 260 / 360)])
        real = roads.TunnelProfiles._observed_floor

        def spy(self, k, pool, xy, s, floor, secs, *a, **kw):
            out = real(self, k, pool, xy, s, floor, secs, *a, **kw)
            seen.append((len(secs), float(np.abs(np.asarray(out) - floor).max())))
            return out
        P = roads.TunnelProfiles
        for opened in (False, True):
            def dig(_self, _spec, _xy, _s, floor, kinds, _ground, opened=opened):
                return (floor, np.zeros(len(kinds), np.int64), None) if opened else None
            seen.clear()
            with self.subTest(opened=opened), mock.patch.object(racedig, "ON", True), mock.patch.object(P, "_race_dig", dig), \
                    mock.patch.object(P, "_observed_floor", spy), \
                    mock.patch.object(P, "_measured_floor", lambda _s, _k, _pool, xy: np.full(len(xy), -3.0)):
                P(FRAME, lambda k: f if k == key else None, ground).parts([f], (-400.0, -100.0, 400.0, 100.0))
                self.assertEqual(len(seen), 1)
                self.assertEqual(seen[0][1] > 1.0, not opened)

    def test_a_streets_sloped_sides_do_not_make_a_motorways_lid_lower(self):
        """The street across the lid stands on a bank 7.5 m over the floor: at the foot of its slopes the ground is lower
        than any tube, the motorway's whole lid was 3.9 m high for it."""
        import mapcells
        key = mapcells.cell_of(LAT, LON)

        def ground(la, lo):
            e, n, _u = FRAME.geodetic_to_enu(np.asarray(la, float), np.asarray(lo, float), 0.0)
            e, n = np.asarray(e), np.asarray(n)
            out = np.where((e >= -60.0) & (np.abs(n) < 1.5), 0.0, np.where(e < -60.0, 8.0, 6.0))
            out = np.maximum(out, 7.5 - np.maximum(np.abs(e + 30.0) - 5.0, 0.0) / 1.5)
            return np.where((e >= 60.0) | (e <= -300.0), 0.0, out)
        f = features([[(-400.0, 0.0), (-300.0, 0.0), (60.0, 0.0), (300.0, 0.0)], [(-200.0, -1.0), (-60.0, 3.0), (60.0, 14.0), (250.0, 40.0)],
                      [(-30.0, -60.0), (-30.0, 60.0)]], ["motorway", "trunk", "residential"], flags=[(0, "is_tunnel", 1 / 7, 460 / 700)])
        for surface in (False, True):
            with self.subTest(surface=surface), mock.patch.object(roads, "MAPPED_RANGES", lambda on=surface: on):
                t = roads.TunnelProfiles(FRAME, lambda k: f if k == key else None, ground)
                lid = [t.height(p[0]) for p in t.parts([f], (-400.0, -100.0, 400.0, 100.0)) if np.asarray(p[2])[:, 0].max() > -40.0]
                self.assertTrue(lid)
                self.assertGreaterEqual(min(lid), roads.MAJOR_LOW_H)

    def test_a_short_tunnel_keeps_its_own_height_beside_that_lid(self):
        """A main tunnel of 25 or 60 m, a road along each of its mouths, 6.5 m over the floor at one and 5.2 m at the other:
        the first one's lid is 6 m high, and the tunnel took that height (0.8 m through the second road) or a full tube
        (1.6 m) for the 5 m it has without the lid. The road along the mouth crosses its middle line at a few degrees: it
        is no street across the lid."""
        import mapcells
        key = mapcells.cell_of(LAT, LON)
        for surface, half in [(m, h) for m in (False, True) for h in (12.5, 30.0)]:
            a, b = -half, half

            def ground(la, lo, a=a, b=b):
                e, n, _u = FRAME.geodetic_to_enu(np.asarray(la, float), np.asarray(lo, float), 0.0)
                e, n = np.asarray(e), np.asarray(n)
                out = np.where((e >= a) & (e <= b), 10.0, np.where(np.abs(n) < 1.5, 0.0, np.where(e < 0.0, 6.5, 5.2)))
                return np.where((e >= b + 80.0) | (e <= a - 80.0), 0.0, out)
            f = features([[(a - 180.0, 0.0), (a - 80.0, 0.0), (b + 80.0, 0.0), (b + 180.0, 0.0)],
                          [(a + 3.0, -1.0), (b, 3.0), (b + 50.0, 8.0), (b + 90.0, 18.0)],
                          [(a - 90.0, -18.0), (a - 50.0, -8.0), (a, -3.0), (b - 3.0, 1.0)]], ["motorway", "trunk", "trunk"],
                         flags=[(0, "is_tunnel", 100.0 / (b - a + 360.0), (b - a + 260.0) / (b - a + 360.0))])
            with self.subTest(surface=surface, half=half), mock.patch.object(roads, "MAPPED_RANGES", lambda on=surface: on):
                t = roads.TunnelProfiles(FRAME, lambda k: f if k == key else None, ground)
                got = sorted((float(np.asarray(p[2])[:, 0].min()), float(np.asarray(p[2])[:, 0].max()), t.height(p[0]))
                             for p in t.parts([f], (-400.0, -100.0, 400.0, 100.0)))
                self.assertEqual(len(got), 2)                   # (the lid, the tunnel)
                self.assertAlmostEqual(got[0][2], 6.0, delta=0.1)
                self.assertGreater(got[1][1], b)
                self.assertLessEqual(got[1][2], roads.MAJOR_LOW_H + 1e-6)

    def test_that_lid_changes_no_measured_floor(self):
        """The tunnel's measured floor lies 2 m deeper: it eases to the tunnel's own mouth as without the lid (it once took
        the lid for more tunnel and fell at once: 3.9 m within 4 m), whether the lid is measured
        too or not."""
        import mapcells
        key = mapcells.cell_of(LAT, LON)

        def ground(la, lo, west=-300.0):
            e, n, _u = FRAME.geodetic_to_enu(np.asarray(la, float), np.asarray(lo, float), 0.0)
            e, n = np.asarray(e), np.asarray(n)
            out = np.where((e >= -60.0) & (np.abs(n) < 1.5), 0.0, np.where(e < -60.0, 8.0, 4.6))
            return np.where((e >= 60.0) | (e <= west), 0.0, out)
        f = features([[(-400.0, 0.0), (-300.0, 0.0), (60.0, 0.0), (300.0, 0.0)], [(-200.0, -1.0), (-62.0, 3.0), (-46.0, 14.0), (0.0, 60.0)]],
                     ["motorway", "trunk"], flags=[(0, "is_tunnel", 1 / 7, 460 / 700)])
        long = features([[(-400.0, 0.0), (-150.0, 0.0), (60.0, 0.0), (300.0, 0.0)], [(-200.0, -1.0), (-60.0, 3.0), (60.0, 14.0), (250.0, 40.0)]],
                        ["motorway", "trunk"], flags=[(0, "is_tunnel", 250 / 700, 460 / 700)])
        with mock.patch.object(roads.TunnelProfiles, "_measured_floor",
                               lambda _s, _k, _pool, xy: np.where(np.asarray(xy)[:, 0] < -64.0, -2.0, np.nan)):
            low = [np.asarray(p[3]).min() for p in
                   roads.TunnelProfiles(FRAME, lambda k: long if k == key else None,
                                        lambda la, lo: ground(la, lo, -150.0)).parts([long], (-400.0, -100.0, 400.0, 100.0))]
        self.assertGreater(len(low), 1)
        self.assertLess(min(low), -1.5)
        with mock.patch.object(roads.TunnelProfiles, "_measured_floor", lambda _s, _k, _pool, xy: np.full(len(xy), -2.0)):
            parts = roads.TunnelProfiles(FRAME, lambda k: f if k == key else None, ground).parts([f], (-400.0, -100.0, 400.0, 100.0))
        self.assertGreater(max(np.asarray(p[2])[:, 0].max() for p in parts), -57.0)     # (a lid of a few metres)
        x, z = np.concatenate([np.asarray(p[2])[:, 0] for p in parts]), np.concatenate([np.asarray(p[3]) for p in parts])
        self.assertLess(z.min(), -1.5)                      # (the measured floor is used)
        x, i = np.unique(np.round(x, 3), return_index=True)
        self.assertLess(np.abs(np.diff(z[i]) / np.diff(x)).max(), 0.2)

    def test_a_low_arch_goes_on_past_a_street_for_as_long_as_its_mouth_is_cut_away(self):
        s = np.arange(0.0, 60.1, 0.5)
        xy = np.c_[s, np.zeros_like(s)]
        road = np.array([[20.0, -50.0], [20.0, 50.0]])
        for kind, past in ((1, roads.LOW_HOLE_M), (2, roads.TUNNEL_ROAD_CLEAR_M)):
            got = roads.cover_roads(xy, s, np.where(s <= 22, kind, 0), [road], [5.0], np.full(len(s), 9.0), 8.0)
            self.assertAlmostEqual(s[got > 0].max(), 25.0 + past, delta=0.6)


class WorldConventionTest(unittest.TestCase):
    def test_a_roads_line_lies_where_the_ground_puts_it_whatever_its_height(self):
        """The road lines' x, y are their points' at h = 0 (as the ground's samples: heightmap.surface), their z at the
        road's height: 13 km out at 1650 m the lines lay 2.8 m east and 2.0 m north of the asphalt painted into the
        ground (US-163, Utah, 2026-10-29)."""
        f = features([[(12700.0, 7750.0), (13200.0, 7750.0)]], ["primary"])
        got = {}
        for h in (10.0, 2000.0):
            out = []
            roads.build_tile(FRAME, 50, 30, [f], lambda la, lo, h=h: np.full(np.shape(la), h), roads_out=out)
            self.assertEqual(len(out), 1)
            got[h] = out[0][2]
        np.testing.assert_allclose(got[2000.0][:, :2], got[10.0][:, :2], atol=1e-6)
        self.assertGreater(float(np.min(got[2000.0][:, 2] - got[10.0][:, 2])), 1980.0)
        la, lo = f.lonlat[:, 1], f.lonlat[:, 0]
        e, n, _ = FRAME.geodetic_to_enu(la, lo, 0.0)
        np.testing.assert_allclose(got[2000.0][:, 0], e, atol=1e-6)
        np.testing.assert_allclose(got[2000.0][:, 1], n, atol=1e-6)


class RetainingWallTest(unittest.TestCase):
    def _walls(self, ground_n, bores=None):
        """retaining_walls beside a primary road along y = 0 (x 0..200) at 10 m, the ground ground_n(north m) + 10."""
        spec = roads.road_specs(features([[(0.0, 0.0), (200.0, 0.0)]], ["primary"]), None)[0]
        pts = np.c_[np.arange(0.0, 201.0, 5.0), np.zeros(41), np.full(41, 10.0)]

        def elev(la, lo):
            _e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(np.shape(la)))
            return 10.0 + ground_n(np.asarray(n))
        return [w for w in roads.retaining_walls(FRAME, [("r", spec, pts, LON)], elev, (0.0, -128.0, 256.0, 128.0),
                                                 bores=bores) if "base" in w]

    def test_a_parapet_ends_on_the_tunnel_it_crosses(self):
        """The ground beside a street over a tunnel's portal is the motorway's trench, 7 m down: the street's parapet
        went down to it, a pillar in the motorway's lane (Fort McHenry's west mouth). It ends on the tube; over an open
        trench there is none; without the tunnel, and beside it, it reaches the ground as before."""
        drop = lambda n: np.where(np.abs(n) > 7.0, -7.0, 0.0)       # noqa: E731
        bore = lambda roof: (np.array([[100.0, -60.0, 3.0], [100.0, 60.0, 3.0]]), np.array([0, 2]), np.array([8.0]),  # noqa: E731
                             np.array([roof]))

        def feet(bores):
            ws = [w for w in self._walls(drop, bores) if w.get("parapet")]
            self.assertTrue(ws)
            x = np.concatenate([np.asarray(w["base"])[:, 0] for w in ws])
            return np.abs(x - 100.0) < 8.0, np.concatenate([w["foot"] for w in ws])
        on, before = feet(None)
        self.assertTrue(on.any() and (before < 3.0).all(), "down to the motorway")
        on, foot = feet(bore(6.8))
        np.testing.assert_allclose(foot[on], 9.8)
        self.assertTrue(on.any() and (~on).any() and (foot[~on] < 3.0).all())
        on, foot = feet(bore(np.nan))
        self.assertTrue(not on.any() and (foot < 3.0).all())

    def test_no_wall_rises_into_the_tunnel_beside_a_lower_road(self):
        """A road 0.7 m under the floor of the tunnel beside it, cut 6 m deep: only its wall's foot was looked at, which is
        under that floor, and the wall stood in the tunnel's lane (the Harbor Tunnel's north lid). A tunnel over the
        wall's top, or deep under its foot, leaves it."""
        import grading
        rh = roads.carriageway("primary", "paved", True, None, False) / 2
        edge = rh + grading.shoulder(roads.Spec(2 * rh, "paved", False, "primary")) + grading.WALL_FLAT_M
        cut = lambda n: np.clip((n - edge) / 0.8, 0.0, 1.0) * 6.0       # noqa: E731

        def at(floor):
            bores = (np.array([[60.0, edge + 2.0, floor], [140.0, edge + 2.0, floor]]), np.array([0, 2]), np.array([6.0]),
                     np.array([5.0]))
            ws = [w for w in self._walls(cut, bores) if not w.get("parapet")]
            x = np.concatenate([np.asarray(w["base"])[:, 0] for w in ws])
            return (np.abs(x - 100.0) < 38.0).any(), (np.abs(x - 100.0) > 42.0).any()
        self.assertEqual(at(10.7), (False, True))
        self.assertEqual(at(20.0), (True, True))
        self.assertEqual(at(0.0), (True, True))

    def test_a_cut_step_gets_its_wall_a_natural_bank_none(self):
        """The grading's cut: flat to the core's edge, then 3 m up within a metre: a wall. A natural bank 3 m high over
        3 m (US-163 in Utah, a low eroded bank, 2026-10-29): the terrain draws it, no wall."""
        import grading
        rh = roads.carriageway("primary", "paved", True, None, False) / 2
        edge = rh + grading.shoulder(roads.Spec(2 * rh, "paved", False, "primary")) + grading.WALL_FLAT_M
        step = self._walls(lambda n: np.clip((n - edge) / 0.8, 0.0, 1.0) * 3.0)
        self.assertTrue(step, "a cutting's step: a wall")
        bank = self._walls(lambda n: np.clip((n - edge + 1.0) / 3.0, 0.0, 1.0) * 3.0)
        self.assertFalse(bank, "a natural bank: no wall")

    def test_top_rises_to_the_slope_behind(self):
        """A cutting whose ground climbs on past the wall (a hillside): the top's back edge meets the ground there
        (back_top over top), and no trench between: its top reaches past the grading's flat strip (the user,
        2026-10-31: "they float in front of the terrain")."""
        import grading
        rh = roads.carriageway("primary", "paved", True, None, False) / 2
        edge = rh + grading.shoulder(roads.Spec(2 * rh, "paved", False, "primary")) + grading.WALL_FLAT_M
        walls = self._walls(lambda n: np.clip((n - edge) / 0.8, 0.0, 1.0) * 6.0 + np.clip(n - edge - 0.8, 0.0, None))   # (deeper than the cap)
        self.assertTrue(walls)
        w = max(walls, key=lambda w: len(w["base"]))
        mid = len(w["base"]) // 2
        self.assertGreater(float(w["back_top"][mid]), float(w["top"][mid]) + 0.5)
        self.assertGreaterEqual(float(w["thick"][mid]), grading.WALL_FLAT_M + grading.WALL_T_M)

    def test_a_cutting_under_a_deck_is_walled_up_to_its_underside(self):
        """A road in a cutting 8 m deep with a deck across it 8 m over the road (Assaku: Tartu mnt over Jarve tee, whose
        cutting had bare earth slopes under the deck): the walls stand under the deck too, rising to its underside
        and no further (the Bruce Highway's wall rose through the deck, 2026-10-21), and none under a low deck. With
        BNE_WALL_UNDER_DECK=off: none under the deck, as before."""
        import grading
        rh = roads.carriageway("primary", "paved", True, None, False) / 2
        edge = rh + grading.shoulder(roads.Spec(2 * rh, "paved", False, "primary")) + grading.WALL_FLAT_M
        spec = roads.road_specs(features([[(0.0, 0.0), (200.0, 0.0)]], ["primary"]), None)[0]
        pts = np.c_[np.arange(0.0, 201.0, 5.0), np.zeros(41), np.full(41, 10.0)]

        def elev(la, lo):
            _e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(np.shape(la)))
            return 10.0 + np.clip((np.abs(n) - edge) / 0.8, 0.0, 1.0) * 8.0

        def walls(deck_z, **kw):
            deck = {"n": np.array([[100.0, -40.0, deck_z], [100.0, 40.0, deck_z]]), "w": 9.0}
            return [w for w in roads.retaining_walls(FRAME, [("r", spec, pts, LON)], elev, (0.0, -128.0, 256.0, 128.0),
                                                     decks=[deck]) if "base" in w]

        def under(ws):          # (the heights over the road of the wall's samples within the deck's width)
            return [float(h) for w in ws for x, h in zip(w["base"][:, 0], w["top"] - w["road_z"]) if abs(x - 100.0) < 4.0]
        got = walls(18.0)
        self.assertTrue(under(got), "walls under the deck")
        self.assertGreater(min(under(got)), 4.3, "up past an open cutting's 4 m, to the deck")
        for w in got:
            for x, t, bt in zip(w["base"][:, 0], w["top"], w["back_top"]):
                if abs(x - 100.0) < 4.0:
                    self.assertLessEqual(max(float(t), float(bt)), 18.0 - roads.WALL_DECK_UNDER_M + 1e-6, "under the deck")
        open_ = [float(h) for w in got for x, h in zip(w["base"][:, 0], w["top"] - w["road_z"]) if abs(x - 60.0) < 4.0]
        self.assertLess(max(open_), 4.3, "an open cutting: 4 m at most, as before")
        self.assertFalse(under(walls(12.5)), "a deck 2.5 m over the road: no wall under it")
        with mock.patch.object(roads, "WALL_UNDER_DECK_ON", False):
            self.assertFalse(under(walls(18.0)), "off: none under the deck")

    def test_walls_under_a_deck_are_concrete_on_a_minor_road_too(self):
        """Assaku's Jarve tee is a minor road: its cutting is walled in stone, but under the deck the wall is the
        abutment's, concrete (the reference photo: sloped concrete walls under the deck)."""
        import grading
        rh = roads.carriageway("tertiary", "paved", True, None, False) / 2
        edge = rh + grading.shoulder(roads.Spec(2 * rh, "paved", False, "tertiary")) + grading.WALL_FLAT_M
        spec = roads.road_specs(features([[(0.0, 0.0), (200.0, 0.0)]], ["tertiary"]), None)[0]
        pts = np.c_[np.arange(0.0, 201.0, 5.0), np.zeros(41), np.full(41, 10.0)]

        def elev(la, lo):
            _e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(np.shape(la)))
            return 10.0 + np.clip((np.abs(n) - edge) / 0.8, 0.0, 1.0) * 8.0
        deck = {"n": np.array([[100.0, -40.0, 18.0], [100.0, 40.0, 18.0]]), "w": 9.0}
        ws = [w for w in roads.retaining_walls(FRAME, [("r", spec, pts, LON)], elev, (0.0, -128.0, 256.0, 128.0),
                                               decks=[deck]) if "base" in w]
        under = [w for w in ws if (abs(w["base"][:, 0] - 100.0) < 4.0).any()]
        self.assertTrue(under, "walls under the deck")
        self.assertTrue(all(w["concrete"] for w in under), "concrete under the deck")
        with mock.patch.object(roads, "WALL_UNDER_DECK_ON", False):
            ws = [w for w in roads.retaining_walls(FRAME, [("r", spec, pts, LON)], elev, (0.0, -128.0, 256.0, 128.0),
                                                   decks=[deck]) if "base" in w]
            self.assertFalse(any(w["concrete"] for w in ws if (abs(w["base"][:, 0] - 100.0) < 4.0).any()))

    def test_mountain_road_parapet_from_a_smaller_drop(self):
        """Ground falling 1.5 m within 2 m of the edge: a pass road gets its parapet (PARAPET_DROP_MOUNTAIN_M), a
        rural secondary without the flag none (PARAPET_DROP_M)."""
        pts = np.c_[np.arange(0.0, 201.0, 5.0), np.zeros(41), np.full(41, 10.0)]

        def elev(la, lo):
            _e, n, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(np.shape(la)))
            return 10.0 - np.clip((-np.asarray(n) - 3.5) / 1.5, 0.0, 1.0) * 1.5     # (down to the south)
        sp = roads.Spec(6.0, "paved", False, "secondary", False)
        got = lambda spec: [w for w in roads.retaining_walls(FRAME, [("r", spec, pts, LON)], elev,  # noqa: E731
                                                             (0.0, -128.0, 256.0, 128.0)) if w.get("parapet")]
        self.assertTrue(got(sp._replace(mountain=True)))
        self.assertFalse(got(sp))


class BatchedHelpersTest(unittest.TestCase):
    """The blockers' segments made in one go (2026-10-25): the same arrays as the line-by-line loop they replace."""

    @staticmethod
    def lines(rng, n):
        out = []
        for _ in range(n):
            k = int(rng.choice([0, 1, 2, 5, 9]))
            ln = np.cumsum(rng.normal(0.0, 20.0, (k, 2)), 0) + rng.uniform(-100.0, 100.0, 2)
            out.append((ln, float(rng.uniform(1.0, 8.0))))
        return out

    def test_blocker_segments(self):
        rng = np.random.default_rng(2)
        for _ in range(200):
            blockers = self.lines(rng, int(rng.integers(0, 12)))
            segs, starts, hws = [], [0], []
            for line, hw in blockers:
                if len(line) >= 2:
                    segs.append(np.hstack([line[:-1, :2], line[1:, :2]]))
                    starts.append(starts[-1] + len(line) - 1)
                    hws.append(float(hw))
            want = (np.vstack(segs) if segs else np.zeros((0, 4)), np.array(starts, np.int64), np.array(hws))
            for got, w in zip(roads._blocker_segments(blockers), want):
                np.testing.assert_array_equal(got, w)
                self.assertEqual(got.dtype, w.dtype)


def _zigzag(turns, leg=120.0, r=8.0, step=2.0):
    """A switchback road: legs of `leg` m east and west joined by `turns` hairpins of radius r (east m, north m)."""
    pts, y, d = [], 0.0, 1.0
    for k in range(turns + 1):
        x0, x1 = (0.0, leg) if d > 0 else (leg, 0.0)
        for x in np.arange(x0, x1, step * d):
            pts.append((x, y))
        if k == turns:
            pts.append((x1, y))
            break
        for a in np.linspace(-np.pi / 2, np.pi / 2, 13):         # a half circle up to the next leg
            pts.append((x1 + d * r * np.cos(a), y + r + r * np.sin(a)))
        y += 2 * r
        d = -d
    return pts


class MountainRoadTest(unittest.TestCase):
    """Mountain pass roads (roads._mountain_roads; the Stelvio, 2026-10-31): a rural road with switchbacks is narrow,
    without a centre line, and graded with no verge and steep sides."""

    def test_switchbacks_counted(self):
        for n in (0, 1, 3, 5):
            ll = np.array([(LON + e / M_LON, LAT + n_ / M_LAT) for e, n_ in _zigzag(n)])
            self.assertEqual(roads.switchbacks(ll), n)

    def test_pass_road_narrow_others_not(self):
        f = features([_zigzag(4), _zigzag(2), _zigzag(4), _zigzag(4)],
                     ["secondary", "secondary", "primary", "tertiary"], widths=[(3, 7.5)])
        sp = roads.road_specs(f)
        self.assertTrue(sp[0].mountain)
        self.assertEqual(sp[0].width, roads.MOUNTAIN_ROAD_M)
        self.assertFalse(sp[1].mountain, "two switchbacks: not a pass road")
        self.assertFalse(sp[2].mountain, "a primary keeps its width")
        self.assertFalse(sp[3].mountain, "a mapped width stands")
        self.assertEqual(sp[3].width, 7.5)

    def test_two_mapped_lanes_still_a_pass_road(self):
        """A mapped lanes=2 is a two-way road's count, not its width (the Stelvio, 2026-11-05: its way got lanes=2 and
        lost the pass road's 6 m); a third lane is a wider road."""
        f = features([_zigzag(4), _zigzag(4)], ["secondary", "secondary"])
        f.attrs["osm_lanes"] = np.array([2.0, 3.0])
        got = roads.road_specs(f)
        self.assertEqual([sp.lanes for sp in got], [2, 3])
        self.assertTrue(got[0].mountain)
        self.assertEqual(got[0].width, roads.MOUNTAIN_ROAD_M)
        self.assertFalse(got[1].mountain)
        self.assertEqual(got[1].width, roads.carriageway("secondary", "paved", False, None, False, 3))

    def test_no_centre_line(self):
        line = np.array([(0.0, 0.0, 0.0), (100.0, 0.0, 0.0)])
        kinds = lambda sp: {look.get("kind") for look, _w, _p in roads.extras(sp, line, LON, country="IT")}  # noqa: E731
        sp = roads.Spec(6.0, "paved", False, "secondary", False)
        self.assertIn("centre", kinds(sp))
        self.assertNotIn("centre", kinds(sp._replace(mountain=True)))
        self.assertIn("edge", kinds(sp._replace(mountain=True)))

    def test_hairpins_widened(self):
        """Each hairpin's apex found; the road HAIRPIN_WIDEN_M wider there through its tapers, its legs as they were;
        the grading's core of the road's own plan as much wider there (no plan of its own: its ends stepped the
        lanes)."""
        import grading
        f = features([_zigzag(4)], ["secondary"])
        sp = roads.road_specs(f)[0]
        ll = f.lonlat
        apexes = roads.hairpin_apexes(ll)
        self.assertEqual(len(apexes), 4)
        tp = roads.road_tapers(f)[0]
        ws = roads.taper_widths(sp.width, tp, ll[:, 0], ll[:, 1])
        self.assertAlmostEqual(float(ws.max()), sp.width + roads.HAIRPIN_WIDEN_M, delta=0.3)
        self.assertAlmostEqual(float(ws.min()), sp.width, delta=0.01)
        xy = np.c_[(ll[:, 0] - LON) * M_LON, (ll[:, 1] - LAT) * M_LAT]
        p = grading._plan(xy, np.zeros(len(xy)), sp)
        self.assertEqual(grading.hairpin_cores([("r", p)], [sp], FRAME), 1)
        self.assertAlmostEqual(float(p.widen.max()), roads.HAIRPIN_WIDEN_M / 2, delta=0.2)
        self.assertEqual(float(p.widen.min()), 0.0, "the legs as they were")
        pack = grading.PlanPack([p])
        k = int(np.argmax(p.widen[:-1]))
        self.assertGreater(pack.h[k], p.half + 1.5, "the core wider round the apex")
        self.assertEqual(float(pack.h.min()), p.half)
        # (a piece of it trimmed to a box keeps its widening there)
        x0 = float(np.asarray(p.xy)[k, 0])
        parts = grading.trim_plan(p, (x0 - 30.0, -1e9, x0 + 30.0, 1e9))
        self.assertTrue(parts and all(q.widen is not None and len(q.widen) == len(q.xy) for q in parts))
        self.assertGreater(max(float(q.widen.max()) for q in parts), 1.5)

    def test_hairpin_legs_own_roads(self):
        """A pass road's legs between its hairpins grade as roads of their own (grading.PlanPack: another rid each), so
        one leg's ground gives way over the other's carriageway at another level (the leg below's wall strip stepped the
        lane above 27 cm across the Stelvio's hairpins, 2026-11-01); a road without the flag stays one."""
        import grading
        f = features([_zigzag(3)], ["secondary"])
        sp = roads.road_specs(f)[0]
        ll = f.lonlat
        xy = np.c_[(ll[:, 0] - LON) * M_LON, (ll[:, 1] - LAT) * M_LAT]
        p = grading._plan(xy, np.zeros(len(xy)), sp)
        self.assertTrue(p.steep)
        self.assertEqual(len(set(grading.PlanPack([p]).rid.tolist())), 4)
        q = grading._plan(xy, np.zeros(len(xy)), sp._replace(mountain=False))
        self.assertEqual(len(set(grading.PlanPack([q]).rid.tolist())), 1)

    def test_give_way_smooth(self):
        """Beside a road, another road at another level gives way over its carriageway smoothly as their heights part
        (grading.YIELD_RAMP_M), not at once where they are WALL_CUT_M apart: a step there (27 cm in a Stelvio hairpin's
        lane, 2026-11-01)."""
        import grading
        x = np.arange(0.0, 200.1, 4.0)
        a = grading.Plan(np.c_[x, np.zeros(len(x))], np.zeros(len(x)), 4.0, road_half=3.0)
        b = grading.Plan(np.c_[x, np.full(len(x), 7.0)], -0.02 * x, 4.0, road_half=3.0)   # (parting from it)
        a.rid, b.rid = 1, 2
        px = np.arange(20.0, 180.0, 0.25)
        py = np.full(len(px), 1.5)                  # (a's lane on b's side)
        z = grading.grade_points(px, py, np.zeros(len(px)), [a, b])
        self.assertLess(float(np.abs(np.diff(z)).max()), 0.01, "no step along the lane")

    def test_steep_sides_no_verge(self):
        """Graded across a 45-degree hillside: the pass road's fill side falls away within 2 m of its carriageway's
        edge, its cut side is back on the slope past its wall's strip (grading.WALL_FLAT_M); the same road without
        the flag holds a wide bench."""
        import grading
        sp = roads.Spec(6.0, "paved", False, "secondary", False, mountain=True)
        xy = np.c_[np.arange(0.0, 201.0, 2.0), np.zeros(101)]
        def side(spec):
            p = grading._plan(xy, np.zeros(len(xy)), spec)
            ys = np.arange(-14.0, 14.1, 1.0)
            px = np.full(len(ys), 100.0)
            return ys, grading.grade_points(px, ys, ys.copy(), [p])     # (the hillside: z = y)
        ys, steep = side(sp)
        _, wide = side(sp._replace(mountain=False))
        at = lambda z, y: float(z[np.argmin(np.abs(ys - y))])  # noqa: E731
        self.assertAlmostEqual(at(steep, 0.0), 0.0, delta=0.1)
        self.assertGreater(at(steep, 7.0), 6.0, "the cut is back on the slope behind the wall")
        self.assertLess(at(steep, -5.0), -3.0, "the fill side falls away")
        self.assertLess(abs(at(wide, -5.0)), abs(at(steep, -5.0)) - 1.0, "without the flag: a wider bench")
        self.assertLess(at(wide, 7.0), at(steep, 7.0) - 1.0)


class EntranceFlareTest(unittest.TestCase):
    """Entrance flares (roads.entrance_flares, BNE_ENTRANCE_FLARES; the gas station on CA-76 at Pala CA): a paved
    service way's end into a road of a bigger class runs to the throat width over its last metres through its tapers;
    not between service ways, not over a mapped width, never past the joined road's own carriageway."""

    ON = {"BNE_ENTRANCE_FLARES": "on"}

    @staticmethod
    def tee(cls="primary", **kw):
        """A 40 m service driveway east off a road of class cls running north through its start."""
        return features([[(0.0, 0.0), (10.0, 0.0), (20.0, 0.0), (30.0, 0.0), (40.0, 0.0)],
                         [(0.0, -100.0), (0.0, 0.0), (0.0, 100.0)]], ["service", cls], **kw)

    @staticmethod
    def widths_at(f, i=0):
        sp = roads.road_specs(f)[i]
        ll = f.lonlat[f.coord_off[f.ring_off[f.part_off[i]]]:f.coord_off[f.ring_off[f.part_off[i] + 1]]]
        return roads.taper_widths(sp.width, roads.road_tapers(f)[i], ll[:, 0], ll[:, 1]), sp

    def test_service_into_primary_flares(self):
        """The joint end runs to FLARE_THROAT_M (the primary is wider), the far end stays the class's 4 m; the joined
        road is a vertex joint (the through road is not split there), and its own tapers are untouched."""
        with mock.patch.dict(os.environ, self.ON):
            f = self.tee()
            ws, sp = self.widths_at(f)
            self.assertEqual(sp.width, 4.0)
            self.assertAlmostEqual(float(ws[0]), roads.FLARE_THROAT_M, delta=0.01)
            self.assertAlmostEqual(float(ws[-1]), 4.0, delta=0.01)
            self.assertGreater(float(ws[1]), 4.0, "eased, not a step (10 m into the 15 m span)")
            self.assertLess(float(ws[1]), float(ws[0]))
            self.assertEqual(roads.road_tapers(f)[1], (), "the primary keeps its own width")

    def test_off_by_default(self):
        with mock.patch.dict(os.environ):       # (restored whole on exit)
            os.environ.pop("BNE_ENTRANCE_FLARES", None)
            self.assertFalse(roads.flares_enabled())
            ws, _ = self.widths_at(self.tee())
            self.assertIsNone(ws, "no tapers: BNE_ENTRANCE_FLARES is off")

    def test_two_service_ways_no_flare(self):
        with mock.patch.dict(os.environ, self.ON):
            ws, _ = self.widths_at(self.tee(cls="service"))
            self.assertIsNone(ws)

    def test_mapped_width_stands(self):
        with mock.patch.dict(os.environ, self.ON):
            ws, sp = self.widths_at(self.tee(widths=[(0, 5.0)]))
            self.assertEqual(sp.width, 5.0)
            self.assertIsNone(ws, "a mapped width stands, over and under the throat")
            self.assertIsNone(self.widths_at(self.tee(widths=[(0, 9.0)]))[0])

    def test_throat_capped_at_the_joined_road(self):
        """Into a rural unclassified (5.5 m) the throat is its width, not FLARE_THROAT_M: the mouth stays within the
        junction's own footprint."""
        with mock.patch.dict(os.environ, self.ON):
            ws, _ = self.widths_at(self.tee(cls="unclassified"))
            self.assertAlmostEqual(float(ws[0]), 5.5, delta=0.01)

    def test_lot_entrance_minimum(self):
        """A driveway with a parking aisle on its far end serves a mapped lot: FLARE_LOT_THROAT_M (two-way entry);
        the aisle itself, ending between service ways, is not flared."""
        with mock.patch.dict(os.environ, self.ON):
            f = features([[(0.0, 0.0), (20.0, 0.0), (40.0, 0.0)], [(0.0, -100.0), (0.0, 0.0), (0.0, 100.0)],
                          [(40.0, 0.0), (40.0, 30.0), (40.0, 60.0)]],
                         ["service", "primary", "service"], subclasses=[(2, "parking_aisle")])
            ws, _ = self.widths_at(f)
            self.assertAlmostEqual(float(ws[0]), roads.FLARE_LOT_THROAT_M, delta=0.01)
            self.assertEqual(roads.road_tapers(f)[2], ())

    def test_curbed_street_keeps_its_corners(self):
        """A joined road with sidewalks (a curbed town street): no flare, its curb returns own the mouth."""
        with mock.patch.dict(os.environ, self.ON):
            f = self.tee(cls="residential")
            specs = [sp if sp is None or sp.cls != "residential" else sp._replace(urban=True)
                     for sp in roads.road_specs(f)]
            self.assertTrue(roads.has_sidewalks(specs[1]))
            self.assertEqual(roads.entrance_flares(f, specs), [(), ()])
            self.assertTrue(roads.entrance_flares(f, roads.road_specs(f))[0], "rural: flared")

    def test_going_on_runs_to_the_joined_width(self):
        """A service way going straight on as an unclassified road (the taper kernel joins same-class roads only:
        a 1.5 m step today) runs to the joined road's width — one taper, not a flare stacked on a kernel one."""
        with mock.patch.dict(os.environ, self.ON):
            f = features([[(0.0, 0.0), (20.0, 0.0), (40.0, 0.0)], [(-80.0, 0.0), (-40.0, 0.0), (0.0, 0.0)]],
                         ["service", "unclassified"])
            tp = roads.road_tapers(f)[0]
            self.assertEqual(len(tp), 1)
            self.assertAlmostEqual(tp[0][2], 5.5, delta=0.01)

    def test_same_class_mapped_width_keeps_the_kernel_taper(self):
        """Two service ways, one with a mapped width: the kernel's taper to the mean stands alone (no flare:
        service ways and mapped widths are left out)."""
        fixture = lambda: features([[(0.0, 0.0), (20.0, 0.0), (40.0, 0.0)],      # noqa: E731
                                    [(-80.0, 0.0), (-40.0, 0.0), (0.0, 0.0)]],
                                   ["service", "service"], widths=[(0, 8.0)])
        before = roads.road_tapers(fixture())
        self.assertAlmostEqual(before[0][0][2], 6.0, delta=0.01)
        with mock.patch.dict(os.environ, self.ON):
            self.assertEqual(roads.road_tapers(fixture()), before)

    def test_deck_end_no_flare(self):
        """A service way with a bridge part is not flared (its deck's width is its own)."""
        with mock.patch.dict(os.environ, self.ON):
            f = self.tee(levels=[(0, 1.0, 0.5, 1.0)])
            self.assertEqual(roads.entrance_flares(f, roads.road_specs(f)), [(), ()])

    def test_both_ends_short_way(self):
        """A short connector between two bigger roads flares at both ends; the spans never overlap (TAPER_SHARE)."""
        with mock.patch.dict(os.environ, self.ON):
            f = features([[(0.0, 0.0), (10.0, 0.0), (20.0, 0.0)], [(0.0, -100.0), (0.0, 0.0), (0.0, 100.0)],
                          [(20.0, -100.0), (20.0, 0.0), (20.0, 100.0)]],
                         ["service", "primary", "secondary"])
            ws, sp = self.widths_at(f)
            self.assertAlmostEqual(float(ws[0]), roads.FLARE_THROAT_M, delta=0.01)
            self.assertAlmostEqual(float(ws[-1]), roads.FLARE_THROAT_M, delta=0.01)
            self.assertAlmostEqual(float(ws[1]), 4.0, delta=0.01, msg="the middle its own width: the spans do not meet")


class GravelTest(unittest.TestCase):
    """Gravel roads (2026-11-03): OpenStreetMap's own surface first, and untagged minor roads gravel where the
    mapped ones around are (REGIONAL_*)."""

    def roads(self, n_tagged, tagged_surface, extra_cls="unclassified", lanes=None):
        lines = [[(-600.0, 30.0 * k), (600.0, 30.0 * k)] for k in range(n_tagged)] + [[(-300.0, -50.0), (300.0, -50.0)]]
        f = features(lines, ["unclassified"] * n_tagged + [extra_cls])
        f.attrs["osm_surface"] = np.array([tagged_surface] * n_tagged + [""])
        if lanes is not None:
            f.attrs["osm_lanes"] = np.array([np.nan] * n_tagged + [lanes], np.float64)
        return f

    def test_osm_surface_before_overture(self):
        # Overture folds OSM's compacted into "unpaved"; the way's own value is the one read
        f = features([[(-100, 0), (100, 0)]], ["tertiary"], surfaces=[(0, "unpaved")])
        f.attrs["osm_surface"] = np.array(["compacted"])
        self.assertEqual(roads._surface_value(f, 0), "compacted")
        self.assertEqual(roads.road_specs(f)[0].kind, "gravel")
        g = features([[(-100, 0), (100, 0)]], ["tertiary"], surfaces=[(0, "unpaved")])
        g.attrs["osm_surface"] = np.array([""])            # (no OSM value: Overture's; generic unpaved: gravel)
        self.assertEqual(roads._surface_value(g, 0), "unpaved")
        self.assertEqual(roads.road_specs(g)[0].kind, "gravel")

    def test_untagged_minor_road_where_the_mapped_ones_are_gravel(self):
        f = self.roads(4, "gravel")                         # 4 x 1.2 km of mapped gravel unclassified roads
        self.assertEqual(roads.road_specs(f)[-1].kind, "gravel")

    def test_not_where_they_are_paved_nor_with_too_few_nor_with_lanes(self):
        self.assertEqual(roads.road_specs(self.roads(4, "asphalt"))[-1].kind, "paved")
        self.assertEqual(roads.road_specs(self.roads(1, "gravel"))[-1].kind, "paved")         # (1.2 km < 1.5 km)
        self.assertEqual(roads.road_specs(self.roads(4, "gravel", lanes=2.0))[-1].kind, "paved")
        self.assertEqual(roads.road_specs(self.roads(4, "gravel", extra_cls="tertiary"))[-1].kind, "paved")

    def test_never_in_town(self):
        town = lambda lat, lon: np.ones(np.shape(lat), bool)      # noqa: E731
        sp = roads.road_specs(self.roads(4, "gravel"), urban_fn=town)[-1]
        self.assertEqual((sp.kind, sp.urban), ("paved", True))

    def test_one_mapped_road_is_no_sample(self):
        # GitHub #834: one county road's unpaved segments made every untagged road of the window gravel
        f = self.roads(4, "gravel")
        f.attrs["name"] = np.array(["County Road 1089"] * 4 + ["County Road 1103"])
        self.assertEqual(roads.road_specs(f)[-1].kind, "paved")
        f = self.roads(4, "gravel")
        f.attrs["name"] = np.array(["County Road 1089", "County Road 1090", "", "None", "County Road 1103"])
        self.assertEqual(roads.road_specs(f)[-1].kind, "gravel")      # (three names, two unnamed ways: 4 roads)

    def test_in_the_us_the_tagged_roads_must_stand_for_the_area(self):
        # GitHub #1321 (Georgia): 4.8 km of mapped gravel roads among 40 km without a surface decide nothing; the same
        # share outside the US, or most of the roads tagged, does as before
        def country(state, untagged):
            f = features([[(-600.0, 30.0 * k), (600.0, 30.0 * k)] for k in range(4 + untagged)],
                         ["residential"] * (4 + untagged))
            f.attrs["osm_surface"] = np.array(["gravel"] * 4 + [""] * untagged)
            f._marking_states = np.array([state] * len(f))
            return f
        self.assertEqual(roads.road_specs(country("GA", 33))[-1].kind, "paved")
        self.assertEqual(roads.road_specs(country("GA", 33))[0].kind, "gravel", "a tagged road as it is tagged")
        self.assertEqual(roads.road_specs(country("IA", 3))[-1].kind, "gravel")
        self.assertEqual(roads.road_specs(country("", 33))[-1].kind, "gravel")
        f = country("IA", 1)                    # (driveways without a surface are no evidence against the roads)
        f.attrs["class"] = np.array(["residential"] * 4 + ["service"])
        self.assertEqual(roads.road_specs(f)[-1].kind, "gravel")

    def test_a_street_with_built_up_land_beside_it_stays_paved(self):
        # a village's / subdivision's street (GitHub #824): built-up land 30 m south of the untagged road at y = -50,
        # none on it (not a town street by the land-cover test), none beside the mapped gravel roads
        def beside(lat, lon):
            n = (np.asarray(lat) - LAT) * M_LAT
            return np.abs(n + 80.0) < 5.0
        sp = roads.road_specs(self.roads(4, "gravel"), urban_fn=beside)[-1]
        self.assertEqual((sp.kind, sp.urban), ("paved", False))
        nowhere = lambda lat, lon: np.zeros(np.shape(lat), bool)  # noqa: E731
        self.assertEqual(roads.road_specs(self.roads(4, "gravel"), urban_fn=nowhere)[-1].kind, "gravel")
        # a service road keeps the rule (a farm driveway in its farmyard's built-up land)
        f = self.roads(4, "gravel", extra_cls="service")
        f.attrs["osm_surface"] = np.array(["gravel"] * 4 + [""])
        self.assertEqual(roads.road_specs(f, urban_fn=beside)[-1].kind, "gravel")

    def test_off(self):
        from unittest import mock
        with mock.patch.object(roads, "REGIONAL_ON", False):
            self.assertEqual(roads.road_specs(self.roads(4, "gravel"))[-1].kind, "paved")


class WalkEndsTest(unittest.TestCase):
    """Sidewalk ends that face each other (_facing_ends): the far pairs left out at once are the ones the test of
    every pair left out."""

    @staticmethod
    def every_pair(ends):
        pairs = []
        cos_t = roads.dmath.cos(math.radians(roads.JOIN_TURN_DEG))
        for a in range(len(ends)):
            for b in range(a + 1, len(ends)):
                ki, ei, qi, di = ends[a]
                kj, ej, qj, dj = ends[b]
                if ki == kj:
                    continue
                gap = qj[:2] - qi[:2]
                L = math.hypot(*gap)
                if L < 0.3 or L > roads.JOIN_GAP_M:
                    continue
                u = gap / L
                if float(roads.dnp.matmul(u, di)) < cos_t or float(roads.dnp.matmul(-u, dj)) < cos_t:
                    continue
                pairs.append((L, a, b))
        return pairs

    def same(self, ends):
        got, old = roads._facing_ends(ends), self.every_pair(ends)
        self.assertEqual([(repr(L), a, b) for L, a, b in got], [(repr(L), a, b) for L, a, b in old])     # (nan too)
        return [(a, b) for _L, a, b in got]

    def test_the_gap_limit_ties_and_nan(self):
        east, west, nan = np.array([1.0, 0.0]), np.array([-1.0, 0.0]), float("nan")

        def gap(x, y=0.0):
            return [(0, True, np.array([0.0, 0.0]), east), (1, False, np.array([x, y]), west)]
        for x, joined in ((roads.JOIN_GAP_M, True), (np.nextafter(roads.JOIN_GAP_M, 99.0), False),
                          (np.nextafter(roads.JOIN_GAP_M, 0.0), True), (roads.JOIN_GAP_M + 5e-7, False),
                          (roads.JOIN_GAP_M + 1e-3, False), (0.3, True), (0.29, False), (nan, True), (100.0, False)):
            self.assertEqual(self.same(gap(x)), [(0, 1)] if joined else [], x)
        self.assertEqual(self.same(gap(nan, 100.0)), [(0, 1)], "no distance: not left out as far")
        self.assertEqual(self.same(gap(100.0, nan)), [(0, 1)])
        self.assertEqual(self.same(gap(nan, float("inf"))), [])
        self.assertEqual(self.same([]), [])
        self.assertEqual(self.same(gap(5.0)[:1]), [])
        # two ends as near as each other, and a run's own two ends
        ties = [(0, True, np.array([0.0, 0.0, 3.0]), east), (1, False, np.array([5.0, 0.0, 9.0]), west),
                (2, True, np.array([5.0, 0.0, 1.0]), west), (0, False, np.array([5.0, 0.0, 3.0]), west)]
        self.assertEqual(self.same(ties), [(0, 1), (0, 2)])

    def test_a_town_of_ends(self):
        rng = np.random.default_rng(7)
        at, turn = np.round(rng.uniform(0.0, 60.0, (70, 2))), rng.uniform(0.0, 2 * np.pi, 70)     # (whole metres: ties)
        at[11, 0] = np.nan
        ends = [(k // 2, bool(k % 2), at[k], np.array([np.cos(turn[k]), np.sin(turn[k])])) for k in range(70)]
        self.assertGreater(len(self.same(ends)), 10)

    def test_the_runs_joined_are_the_same(self):
        def run(fid, *pts):
            return {"pts": np.array(pts, np.float64), "side": 1, "w": 2.0, "fid": fid, "j": (False, False),
                    "open": (True, True)}
        gap = roads.JOIN_GAP_M
        runs = [run("a", (0, 0), (50, 0)), run("b", (50 + gap, 0), (100, 0)), run("c", (100, gap + 0.01), (100, 90)),
                run("d", (104, 0), (180, 0)), run("e", (100, 0), (100, -60))]
        got = roads.join_walk_ends(runs, [])
        with mock.patch.object(roads, "_facing_ends", self.every_pair):
            old = roads.join_walk_ends(runs, [])
        np.testing.assert_equal(got, old)
        self.assertEqual([r["fid"] for r in got], ["a", "c", "e"])
        self.assertEqual(tuple(got[0]["pts"][-1]), (180.0, 0.0))


class MergedSurfaceTest(unittest.TestCase):
    """A segment Overture merged from several OpenStreetMap ways (src_ways): the joined way's surface does not hold
    for all of it where the rest is mostly of another look (osm_surface_column, merged_surface; Sulzburg's Herrenweg,
    2026-11-20: a gravel track drawn as grass after the grass track merged before it)."""

    # Herrenweg's segment as Overture 2026 has it: six ways, the grass track w3 the longest (35 %), so the joined one
    HERRENWEG_WAYS = [("w1@1", 0.0, 0.0625), ("w2@1", 0.0625, 0.077), ("w3@10", 0.077, 0.4293),
                      ("w4@17", 0.4293, 0.7453), ("w5@1", 0.7453, 0.7591), ("w6@1", 0.7591, 1.0)]
    HERRENWEG_SURFACES = [(0, "unpaved", 0.0, 0.0625), (0, "paved", 0.0625, 0.077), (0, "unpaved", 0.077, 0.4293),
                          (0, "gravel", 0.4293, 0.7453), (0, "paved", 0.7453, 0.7591), (0, "gravel", 0.7591, 1.0)]

    def segment(self, osm, ways, surfaces, record=None, cls="track"):
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], [cls], surfaces=surfaces)
        f.attrs["osm_surface"] = np.array([osm])
        f.attrs["src_record"] = np.array([record or max(ways, key=lambda w: w[2] - w[1])[0]])
        f.rules["src_ways"] = rules([(0, w, a, b) for w, a, b in ways])
        return f

    def test_herrenweg(self):
        f = self.segment("grass", self.HERRENWEG_WAYS, self.HERRENWEG_SURFACES)
        self.assertEqual(f.attrs["src_record"][0], "w3@10")
        self.assertEqual(roads._surface_value(f, 0), "gravel")
        sp = roads.road_specs(f)[0]
        self.assertEqual((sp.kind, roads.terrain_surface(sp)), ("gravel", None), "no grass road")
        # the cell next to it, whose tags did not hold w3 (osmtags.join took the same-named gravel way): the same road
        g = self.segment("gravel", self.HERRENWEG_WAYS, self.HERRENWEG_SURFACES)
        self.assertEqual(roads._surface_value(g, 0), "gravel")

    def test_joined_way_mostly_holds(self):
        # a paved village street merged with a short gravel stretch: OSM's own value stays (and its detail with it)
        f = self.segment("asphalt", [("w1@1", 0.0, 0.8), ("w2@1", 0.8, 1.0)],
                         [(0, "paved", 0.0, 0.8), (0, "gravel", 0.8, 1.0)], cls="residential")
        self.assertEqual(roads._surface_value(f, 0), "asphalt")
        # OSM's compacted over Overture's unpaved on the same way: one look (gravel), OSM's value kept
        g = self.segment("compacted", [("w1@1", 0.0, 0.4), ("w2@1", 0.4, 1.0)],
                         [(0, "unpaved", 0.0, 1.0)], record="w1@1", cls="unclassified")
        self.assertEqual(roads._surface_value(g, 0), "compacted")

    def test_a_tie_keeps_the_joined_way(self):
        f = self.segment("asphalt", [("w1@1", 0.0, 0.5), ("w2@1", 0.5, 1.0)],
                         [(0, "paved", 0.0, 0.5), (0, "gravel", 0.5, 1.0)], record="w1@1", cls="unclassified")
        self.assertEqual(roads._surface_value(f, 0), "asphalt")

    def test_untouched_without_several_ways_or_rules(self):
        # one way (no src_ways rows): the way's value, however Overture's rules run
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["track"],
                     surfaces=[(0, "gravel", 0.0, 0.7), (0, "unpaved", 0.7, 1.0)])
        f.attrs["osm_surface"] = np.array(["grass"])
        f.attrs["src_record"] = np.array(["w1@1"])
        self.assertIs(roads.osm_surface_column(f), f.attrs["osm_surface"])
        self.assertEqual(roads._surface_value(f, 0), "grass")
        # no OSM value: Overture's rule covering the most, as before
        g = self.segment("", self.HERRENWEG_WAYS, self.HERRENWEG_SURFACES)
        self.assertIs(roads.osm_surface_column(g), g.attrs["osm_surface"])
        self.assertEqual(roads._surface_value(g, 0), "unpaved")

    def test_merged_surface_weighs_the_rest(self):
        own = [(0.0, 0.4)]
        # the joined way's own range is never counted twice: Overture's rule over it is left out (grass 0.6 of the
        # segment against dirt's 0.4 outside it; counted over the whole, dirt's 1.0 would have won)
        self.assertEqual(roads.merged_surface("track", "grass", [(0.0, 0.6)], [("dirt", 0.0, 1.0)]), "grass")
        self.assertEqual(roads.merged_surface("track", "grass", own, [("dirt", 0.0, 1.0)]), "dirt")
        # Overture's generic unpaved is never against an unpaved joined way (OSM's grass folded into it) ...
        self.assertEqual(roads.merged_surface("track", "grass", own, [("unpaved", 0.0, 1.0)]), "grass")
        # ... but is against a paved one (a track: dirt)
        self.assertEqual(roads.merged_surface("track", "asphalt", own, [("unpaved", 0.0, 1.0)]), "unpaved")
        # Overture's "unknown" is no surface: never a look of its own (a path near Casagranda, 2026-11-20)
        self.assertEqual(roads.merged_surface("path", "ground", [(0.5, 1.0)], [("unknown", 0.0, 0.5)]), "ground")
        self.assertEqual(roads.merged_surface("track", "grass", own,
                                              [("gravel", 0.0, 0.4), ("gravel", 0.4, 0.9), ("paved", 0.9, 1.0)]),
                         "gravel")
        # the look with the most share wins, its longest value is taken
        self.assertEqual(roads.merged_surface("track", "grass", [(0.0, 0.3)],
                                              [("compacted", 0.3, 0.5), ("fine_gravel", 0.5, 0.8),
                                               ("asphalt", 0.8, 1.0)]), "fine_gravel")

    def test_kept_with_the_layer(self):
        f = self.segment("grass", self.HERRENWEG_WAYS, self.HERRENWEG_SURFACES)
        col = roads.osm_surface_column(f)
        self.assertIs(roads.osm_surface_column(f), col)
        self.assertEqual(str(col[0]), "gravel")
        self.assertEqual(str(f.attrs["osm_surface"][0]), "grass", "the layer's own column unchanged")


class PiersOverOpenTunnelsTest(unittest.TestCase):
    """A bridge's piers off a road the map calls a tunnel where it lies open (Washington, E Street over I-395)."""

    def _piers(self, ground, cell_fn=None, flags=((0, "is_tunnel", 0.45, 0.9),), mid=20.0, wet=None,
                split=False):
        """The bridge's piers, its open tunnels and whether all was read: a motorway along x = mid from y = -200 to 200,
        in a tunnel over the bridge's crossing at y = 0 (split: its ground part there another road); ground(x, y) m."""
        from types import SimpleNamespace
        import geodesy
        import revisit
        feats = features([[(mid, -200), (mid, 200)]], ["motorway"], flags=list(flags)) if not split else \
            features([[(mid, -200), (mid, -20)], [(mid, -20), (mid, 60)]], ["motorway"] * 2, flags=[(1, "is_tunnel")])
        frame = geodesy.EnuFrame(LAT, LON)
        here = roads.mapcells.cell_of(LAT, LON)

        def elev(la, lo):
            e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
            return np.array([ground(float(a), float(b)) for a, b in zip(np.ravel(e), np.ravel(n))])
        bp = roads.BridgeProfiles(frame, cell_fn or (lambda k: feats if k == here else None), elev)
        if wet is not None:
            def is_wet(la, lo):
                e, n, _ = frame.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
                return np.array([float(wet(float(a), float(b))) for a, b in zip(np.ravel(e), np.ravel(n))])
            bp.wet = is_wet
        x = np.arange(-60.0, 61.0, 4.0)
        part = (SimpleNamespace(width=9.0), np.c_[x, np.zeros(len(x))], np.full(len(x), 24.0), LON)
        with revisit.scope() as read:
            got = bp._precommit("k", part, {})
        return [p[0] for p in got], read.complete

    def test_in_an_open_cut_and_buried(self):
        half = roads.tunnel_specs(features([[(0, -200), (0, 200)]], ["motorway"], flags=[(0, "is_tunnel")]))[0].width / 2
        cut = lambda x, y: 4.0 if abs(x - 20) < 15 and y < 60 else 12.0           # noqa: E731
        plain, _ = self._piers(cut, flags=())
        self.assertTrue(any(abs(x - 20) < half for x in plain), plain)
        got, whole = self._piers(cut)
        self.assertTrue(whole)
        self.assertTrue(got)
        self.assertTrue(all(abs(x - 20) >= half + roads.PIER_SIDE_M for x in got), got)
        # buried under the bridge (its mouth in a cut south of it), whatever the bridge's own ends lie on
        for ends in (12.0, 18.0):
            hill = lambda x, y, ends=ends: 4.0 if abs(x - 20) < 15 and y < -18 else ends if abs(x) > 50 else 12.0  # noqa: E731
            self.assertEqual(self._piers(hill)[0], self._piers(hill, flags=())[0])
        # no mouth known: as before
        whole_tube = ((0, "is_tunnel", 0.0, 1.0),)
        self.assertEqual(self._piers(cut, flags=whole_tube)[0], plain)

    def test_the_road_goes_on_as_another_one(self):
        cut = lambda x, y: 4.0 if abs(x - 20) < 15 and y < 60 else 12.0      # noqa: E731
        self.assertEqual(self._piers(cut, split=True), self._piers(cut))

    def test_under_a_river(self):
        # the bed lies lower than the tunnel's mouths; the tube is under it all the same
        bed = lambda x, y: 1.0 if abs(y) < 18 else 4.0          # noqa: E731
        river = lambda x, y: abs(y) < 18                        # noqa: E731
        self.assertEqual(self._piers(bed, wet=river), self._piers(bed, wet=river, flags=()))
        self.assertNotEqual(self._piers(bed), self._piers(bed, flags=()))

    def test_a_failed_read_keeps_the_piers(self):
        def broken(_key):
            raise ValueError("no cell")
        ground = lambda x, y: 12.0          # noqa: E731
        got, whole = self._piers(ground, cell_fn=broken)
        self.assertEqual(got, self._piers(ground, flags=())[0])
        self.assertTrue(got)
        self.assertFalse(whole, "read again, not kept")

    def test_an_older_module_is_refused(self):
        # (never piers in the tunnel's lanes for want of the kernel: not one of the reads that may fail)
        import fast
        cut = lambda x, y: 4.0 if abs(x - 20) < 15 and y < 60 else 12.0      # noqa: E731
        with mock.patch.object(fast._ef, "BRIDGE_ENDS_ABI", 1), self.assertRaises(fast.NativeMissing):
            self._piers(cut)


if __name__ == "__main__":
    unittest.main()
