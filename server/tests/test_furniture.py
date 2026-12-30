"""furniture: street lights along sidewalk runs at fixed stations of their road, utility poles and their
wires along country roads; the same stations whichever tile draws them."""
import ast
import math
import re
import sys
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import furniture  # noqa: E402
import citylamps  # noqa: E402
import geodesy  # noqa: E402
import mappedpoles  # noqa: E402
import poleprofiles  # noqa: E402
import roads  # noqa: E402


def road(fid, cls, urban, x0=-300.0, x1=600.0, y=50.0, width=8.0):
    pts = np.array([(x0, y, 0.0), (x1, y, 0.0)])
    return (fid, roads.Spec(width, "paved", urban, cls, False), pts, 0.0)


class ConstantDevelopment:
    def __init__(self, tier=2, limited=1., urban=1., commercial=1.):
        self.value = SimpleNamespace(tier=tier, limited=limited, urban=urban, commercial=commercial)

    def sample(self, point, outward, half_width):
        return self.value



class SignalSpotTest(unittest.TestCase):
    def test_off_a_deck(self):
        """A ramp's deck coming down beside the approach (Fallsway, Baltimore): the signal moves off it."""
        u, right = np.array([0.0, 1.0]), np.array([1.0, 0.0])
        road = (4.0, np.array([[0.0, -50.0], [0.0, 50.0]]))
        free = furniture.signal_spot(np.zeros(2), u, right, 4.0, 4.0, [road])
        deck = (3.0, np.array([[free[0], -50.0], [free[0], 60.0]]))      # a deck right where it stood
        q = furniture.signal_spot(np.zeros(2), u, right, 4.0, 4.0, [road, deck])
        self.assertTrue(q is None or abs(q[0] - free[0]) >= 3.0 + furniture.SIGN_CLEAR_M - 1e-9, (free, q))

class LampTest(unittest.TestCase):
    def walks(self, r, side):
        fid, spec, pts, _ = r
        line = roads.offset_polyline(pts, side * (spec.width / 2 + 1.25))
        return [{"fid": fid, "pts": line, "side": side, "w": 2.5, "caps": (False, False)}]

    def test_residential_one_side_spaced(self):
        r = road("a", "residential", True)
        rows = []
        for side in (1, -1):
            rows += furniture.place([r], self.walks(r, side), (0, 0, 256, 256))
        lamps = [x for x in rows if x[0] == furniture.G_LAMP]
        self.assertTrue(lamps)
        ys = {round(x[2]) for x in lamps}
        self.assertEqual(len(ys), 1, "one side of a residential street")
        xs = sorted(x[1] for x in lamps)
        self.assertTrue(np.allclose(np.diff(xs), furniture.LAMP_SPACING["residential"][0], atol=0.5))
        # the arm (local +x) points at the road
        lamp = lamps[0]
        d = np.array([np.cos(np.radians(lamp[4])), np.sin(np.radians(lamp[4]))])
        self.assertGreater(float(d @ np.array([0.0, 50.0 - lamp[2]])), 0)

    def test_a_bare_kerb_carries_nothing_and_does_not_light_the_road(self):
        """A kerb-only run (PR #1595) is no footpath: the street is furnished as one without runs, from its edge."""
        for fid in ("a", "b", "c", "d"):
            for town in (False, True):
                r = road(fid, "residential", True)
                kerbs = [{"fid": fid, "pts": roads.offset_polyline(r[2], side * (r[1].width / 2 + .15)), "side": side,
                          "w": roads.SEPARATE_KERB_W, "caps": (False, False), "kerb_only": True} for side in (1, -1)]
                with self.subTest(fid=fid, town=town):
                    wires, own = [], []
                    bare = furniture.place([r], [], (0, 0, 256, 256), town=town, wires=wires)
                    got = furniture.place([r], kerbs, (0, 0, 256, 256), town=town, wires=own)
                    self.assertTrue(bare, "lit from its edge")
                    self.assertEqual((got, repr(own)), (bare, repr(wires)))
                    self.assertFalse([x for x in got if x[0] in (furniture.G_STREET_TREE, furniture.G_HYDRANT)])
                    walk = [dict(k) for k in kerbs]
                    for k in walk:
                        del k["kerb_only"]
                    self.assertNotEqual(furniture.place([r], walk, (0, 0, 256, 256), town=town), bare)

    def test_same_stations_in_neighbouring_tiles(self):
        r = road("b", "residential", True)
        side = 1 if furniture._h01("b", "side") < 0.5 else -1
        a = furniture.place([r], self.walks(r, side), (0, 0, 256, 256))
        b = furniture.place([r], self.walks(r, side), (256, 0, 512, 256))
        xs = sorted(x[1] for x in a + b if x[0] == furniture.G_LAMP)
        self.assertTrue(np.allclose(np.diff(xs), furniture.LAMP_SPACING["residential"][0], atol=0.5))

    def test_australian_lamp_profiles_with_and_without_sidewalks(self):
        side = 1 if furniture._h01("a", "side") < 0.5 else -1
        for road_class, link, group, height in (
            ("residential", False, citylamps.G_AU, 6.5),
            ("tertiary", False, citylamps.G_AU_MAIN, 10.5),
            ("secondary", False, citylamps.G_AU_MAIN, 10.5),
            ("primary", False, citylamps.G_AU_MAIN, 10.5),
            ("motorway", False, citylamps.G_AU_HIGHWAY, 13.7),
            ("trunk", False, citylamps.G_AU_HIGHWAY, 13.7),
            ("motorway", True, citylamps.G_AU_MAIN, 10.5),
        ):
            fid, spec, pts, lon = road("a", road_class, True)
            r = (fid, spec._replace(link=link), pts, lon)
            for walks in (self.walks(r, side), []):
                with self.subTest(road=road_class, link=link, has_walks=bool(walks)):
                    options = dict(town=True, buried=1.0, lighting={fid: "yes"})
                    box = (0, 0, 256, 256)
                    stock = [row for row in furniture.place([r], walks, box, **options) if row[0] == furniture.G_LAMP]
                    local = furniture.place([r], walks, box, country="AU", **options)
                    lamps = [row for row in local if row[0] in citylamps.AU_LAMP_HEADS]
                    self.assertTrue(lamps)
                    self.assertEqual({row[0] for row in lamps}, {group})
                    self.assertEqual({row[6] for row in lamps}, {height})
                    self.assertEqual([row[1:6] for row in lamps], [row[1:6] for row in stock])
                    heads = [row for row in furniture.lamp_lenses(lamps) if row[0] == furniture.G_LENS]
                    self.assertEqual(len(heads), len(lamps))
                    x, _, z = citylamps.AU_LAMP_HEADS[group]
                    for head, lamp in zip(heads, lamps):
                        self.assertAlmostEqual(head[3], lamp[3] + z - furniture.LENS_DROP_M, places=2)
                        self.assertAlmostEqual(math.dist(head[1:3], lamp[1:3]), x, places=2)

    def test_town_streets_get_wired_poles(self):
        r = road("t", "residential", True)
        rows, wires = [], []
        for side in (1, -1):
            rows += furniture.place([r], self.walks(r, side), (0, 0, 256, 256), wires=wires, town=True)
        groups = [x[0] for x in rows]
        self.assertNotIn(furniture.G_LAMP, groups)
        self.assertGreaterEqual(groups.count(furniture.G_POLE), 5)
        self.assertGreaterEqual(groups.count(furniture.G_POLELAMP), 2)
        self.assertTrue(wires)

    @mock.patch.object(mappedpoles, "EVERYWHERE", True)
    @mock.patch.object(mappedpoles, "MODE", "on")
    def test_australian_suburbs_use_posts_without_guessed_utility_poles(self):
        r = road("suburb", "residential", True)
        for walks in ([], self.walks(r, 1) + self.walks(r, -1)):
            with self.subTest(sidewalks=bool(walks)):
                wires = []
                rows = furniture.place([r], walks, (0, 0, 256, 256), country="AU", town=True, wires=wires)
                groups = [row[0] for row in rows]
                self.assertNotIn(furniture.G_POLE, groups)
                self.assertNotIn(furniture.G_POLELAMP, groups)
                self.assertIn(citylamps.G_AU, groups)
                self.assertEqual(wires, [])
                rows = furniture.place([r], walks, (0, 0, 256, 256), country="AU", town=True,
                                       lighting={"suburb": "no"})
                self.assertNotIn(citylamps.G_AU, [row[0] for row in rows])

    @mock.patch.object(mappedpoles, "EVERYWHERE", True)
    @mock.patch.object(mappedpoles, "MODE", "on")
    def test_guessed_poles_remain_rural_and_global_only_mode_is_available(self):
        r = road("rural", "tertiary", False)
        box = (0, 0, 256, 256)
        for town in (False, True):
            wires = []
            rows = furniture.place([r], [], box, country="AU", town=town, wires=wires)
            self.assertIn(furniture.G_POLE, [row[0] for row in rows])
            self.assertTrue(wires)
        with mock.patch.object(mappedpoles, "MODE", "on"):
            self.assertIn(furniture.G_POLE, [row[0] for row in furniture.place([r], [], box, country="US")])
        with mock.patch.object(mappedpoles, "MODE", "only"):
            wires = []
            rows = furniture.place([r], [], box, country="US", wires=wires)
            self.assertNotIn(furniture.G_POLE, [row[0] for row in rows])
            self.assertEqual(wires, [])
        with mock.patch.object(mappedpoles, "EVERYWHERE", False):
            self.assertFalse(mappedpoles.mapped_only("AU", True))

    def test_no_poles_along_a_mountain_pass_road(self):
        """A pass road (roads.Spec.mountain, the Stelvio): no utility poles nor wires, as a road in the hills
        without the flag has them."""
        fid, spec, pts, lon = road("m", "secondary", False)
        rows, wires = [], []
        for sp in (spec, spec._replace(mountain=True)):
            got, w = [], []
            for side in (1, -1):
                got += furniture.place([(fid, sp, pts, lon)], self.walks((fid, sp, pts, lon), side), (0, 0, 256, 256),
                                       wires=w, town=True)
            rows.append([x[0] for x in got].count(furniture.G_POLE))
            wires.append(len(w))
        self.assertGreater(rows[0], 0)
        self.assertEqual((rows[1], wires[1]), (0, 0))

    def test_hydrants_on_town_streets(self):
        r = road("h", "residential", True, x0=-300, x1=900)
        rows = []
        for side in (1, -1):
            rows += furniture.place([r], self.walks(r, side), (0, 0, 600, 256), development=ConstantDevelopment())
        hy = sorted(x[1] for x in rows if x[0] == furniture.G_HYDRANT)
        self.assertGreaterEqual(len(hy), 8)
        self.assertTrue(np.allclose(np.diff(hy), furniture.HYDRANT_SPACING / 2, atol=1.0), "alternating sides")

    def test_new_zealand_gets_plates_in_the_road_not_standing_hydrants(self):
        r = road("h", "residential", True, x0=-300, x1=900)
        rows = []
        for side in (1, -1):
            rows += furniture.place([r], self.walks(r, side), (0, 0, 600, 256), development=ConstantDevelopment(),
                                    country="NZ")
        self.assertNotIn(furniture.G_HYDRANT, [x[0] for x in rows])
        plates = sorted((x for x in rows if x[0] == furniture.G_HYDRANT_NZ), key=lambda x: x[1])
        self.assertGreaterEqual(len(plates), 4)
        self.assertTrue(np.allclose(np.diff([x[1] for x in plates]), furniture.NZ_HYDRANT_SPACING / 2, atol=1.0))
        for x in plates:
            self.assertEqual(x[5], 1.0)                                  # (the shape's own size)
            self.assertAlmostEqual(x[6], furniture.NZ_PLATE_H)
            self.assertAlmostEqual(x[3], 0.0)                            # on the road, not on a kerb's height
            self.assertAlmostEqual(x[4] % 90.0, 0.0, places=0)           # square to the road (this one runs along x)
        # in the carriageway, a metre from the kerb: this street's sidewalks stand either side of the 8 m roadway at y = 50
        half = r[1].width / 2.0
        for x in plates:
            self.assertAlmostEqual(abs(x[2] - 50.0), half - furniture.NZ_PLATE_IN_M, delta=0.05)
        # elsewhere the hydrant stands as before
        us = furniture.place([r], self.walks(r, 1), (0, 0, 600, 256), development=ConstantDevelopment(), country="US")
        self.assertIn(furniture.G_HYDRANT, [x[0] for x in us])
        self.assertNotIn(furniture.G_HYDRANT_NZ, [x[0] for x in us])


class RacewayPropsTest(unittest.TestCase):
    def test_a_lit_racetrack_gets_no_street_poles(self):
        # the user's reports 56/59/66/70 (Daytona, Atlanta 2026-11-17): a raceway mapped lit=yes got a street's utility
        # poles, wires and cobra-heads; BNE_RACEWAY_PROPS=on: none (an ordinary lit road keeps its)
        track = road("osm-raceway-1", "raceway", True, width=14.0)
        street = road("s", "residential", True, y=150.0)
        lighting = {track[0]: "yes", street[0]: "yes"}
        for on in (False, True):
            with self.subTest(on=on), mock.patch.object(furniture, "RACEWAY_PROPS", on):
                wires = []
                rows = furniture.place([track, street], [], (0, 0, 512, 256), wires=wires, town=True,
                                       lighting=lighting, region="na")
                near_track = [r for r in rows if abs(r[2] - 50.0) < 20.0]
                near_street = [r for r in rows if abs(r[2] - 150.0) < 20.0]
                self.assertTrue(near_street)
                self.assertEqual(not near_track, on, [r[0] for r in near_track])
                self.assertEqual(any(abs(w[0][1] - 50.0) < 20.0 for w in wires), not on)


class DevelopmentDecorationTest(unittest.TestCase):
    OPTIONAL = {furniture.G_STREET_TREE, furniture.G_HYDRANT, furniture.G_BENCH, furniture.G_BIN}

    def street(self, urban=True):
        # Select a street from the existing deterministic share that receives procedural trees.
        fid = next(f"dev{k}" for k in range(100) if furniture._h01(f"dev{k}", "trees") < furniture.STREET_TREE_SHARE)
        r = road(fid, "tertiary", urban, x1=2000.)
        walks = [wk for side in (1, -1) for wk in LampTest.walks(None, r, side)]
        return r, walks

    def optional(self, rows):
        return sorted(tuple(r) for r in rows if r[0] in self.OPTIONAL)

    def test_rural_or_missing_context_keeps_exact_lighting_and_wires(self):
        r, walks = self.street()
        for town, buried in ((False, 0.), (True, 0.), (True, 1.)):
            for lit in (None, "yes", "no"):
                settings = dict(town=town, buried=buried, region="na:sparse", lighting={r[0]: lit})
                rich_wires = []
                rich = furniture.place([r], walks, (0, 0, 512, 256), wires=rich_wires,
                                       development=ConstantDevelopment(), **settings)
                infrastructure = [row for row in rich if row[0] not in self.OPTIONAL]
                # (None: no context given or readable, the old town rule: tested below)
                for context in (ConstantDevelopment(tier=0),):
                    with self.subTest(town=town, buried=buried, lit=lit, context=context):
                        wires = []
                        rows = furniture.place([r], walks, (0, 0, 512, 256), wires=wires,
                                               development=context, **settings)
                        self.assertEqual(self.optional(rows), [])
                        self.assertEqual(rows, infrastructure)
                        self.assertEqual(len(wires), len(rich_wires))
                        for actual, expected in zip(wires, rich_wires):
                            np.testing.assert_array_equal(actual, expected)

    def test_without_a_context_the_town_rule(self):
        """development None (a caller without it, or the tile's cells unreadable): street trees, hydrants, benches and
        bins as before the context, on town streets only (merge of PR #670)."""
        r, walks = self.street()
        town = furniture.place([r], walks, (0, 0, 512, 256), development=None)
        self.assertTrue({row[0] for row in town} & self.OPTIONAL, "a town street keeps its decoration")
        r, walks = self.street(urban=False)
        rural = furniture.place([r], walks, (0, 0, 512, 256), development=None)
        self.assertEqual({row[0] for row in rural} & self.OPTIONAL, set(), "none on a country road")

    def test_existing_rural_sidewalk_can_follow_local_development(self):
        r, walks = self.street(urban=False)
        rows = furniture.place([r], walks, (0, 0, 1000, 256), development=ConstantDevelopment())
        self.assertEqual({row[0] for row in rows} & self.OPTIONAL, self.OPTIONAL)

    def test_context_cannot_decorate_without_walks_or_on_medians(self):
        class Unused:
            def sample(self, *args):
                raise AssertionError("no eligible sidewalk: context must not be sampled")
        r, walks = self.street()
        for runs in ([], [dict(wk, median=True) for wk in walks]):
            rows = furniture.place([r], runs, (0, 0, 512, 256), development=Unused())
            self.assertEqual(self.optional(rows), [])

    def test_limited_decoration_is_a_stable_subset_across_tile_boxes(self):
        r, walks = self.street()
        limited = ConstantDevelopment(tier=1, urban=0., commercial=0.)
        medium = furniture.place([r], walks, (0, 0, 1000, 256), development=limited)
        rich = furniture.place([r], walks, (0, 0, 1000, 256), development=ConstantDevelopment())
        self.assertTrue(self.optional(medium))
        self.assertLess(len(self.optional(medium)), len(self.optional(rich)))
        self.assertTrue(set(self.optional(medium)) <= set(self.optional(rich)))
        self.assertFalse({row[0] for row in medium} & {furniture.G_BENCH, furniture.G_BIN},
                         "residential context alone does not infer benches or bins")
        for context in (limited, ConstantDevelopment()):
            whole = furniture.place([r], walks, (0, 0, 512, 256), development=context)
            parts = furniture.place([r], walks, (0, 0, 256, 256), development=context)
            parts += furniture.place([r], walks, (256, 0, 512, 256), development=context)
            self.assertEqual(self.optional(whole), self.optional(parts))

    def test_procedural_trees_still_respect_bridge_headroom(self):
        r, walks = self.street()
        deck = (np.array([[-400., 50., 5.], [2100., 50., 5.]]), 20.)
        rows = furniture.place([r], walks, (0, 0, 512, 256), development=ConstantDevelopment(), decks=[deck])
        self.assertNotIn(furniture.G_STREET_TREE, [row[0] for row in rows])
        self.assertIn(furniture.G_HYDRANT, [row[0] for row in rows], "low decoration fits under the deck")

    def test_real_context_samples_shallow_storefronts_from_the_road_centre(self):
        import development
        from test_development import FRAME, buildings, ring

        # Close shallow shops, with dense development behind them. Adding the road half-width a second time
        # from the sidewalk's middle would jump over the streetfront and report no frontage.
        f = buildings([ring(-160, 8, 160, 12), ring(-160, -12, 160, -8),
                       ring(-160, 50, 160, 85), ring(-160, -85, 160, -50)], "retail", "commercial")

        class Observed(development.Context):
            def sample(self, point, out, half):
                got = super().sample(point, out, half)
                samples.append((np.asarray(point).copy(), got))
                return got

        samples = []
        context = Observed(FRAME, (-256, -256, 256, 256), {"buildings": [f]})
        r = road("storefront", "tertiary", True, y=0.)
        walks = [wk for side in (1, -1) for wk in LampTest.walks(None, r, side)]
        rows = furniture.place([r], walks, (-100, -20, 100, 20), development=context)
        self.assertTrue(samples)
        self.assertTrue(all(abs(point[1]) < 1e-9 for point, _ in samples))
        self.assertGreater(max(got.frontage for _, got in samples), .9)
        self.assertIn(2, [got.tier for _, got in samples])
        self.assertIn(furniture.G_BIN, [row[0] for row in rows])


class PoleTest(unittest.TestCase):
    def test_poles_and_wires_on_country_roads(self):
        wires = []
        rows = furniture.place([road("c", "tertiary", False)], [], (0, 0, 256, 256), wires=wires)
        poles = [x for x in rows if x[0] == furniture.G_POLE]
        self.assertGreaterEqual(len(poles), 5)
        self.assertTrue(all(abs(abs(x[2] - 50.0) - (4.0 + furniture.POLE_OFF_M)) < 0.01 for x in poles))
        self.assertEqual(len(wires), 3 * len(poles), "three wires per span starting in the tile")
        m = furniture.wire_mesh(wires, (0, 0, 0))
        self.assertEqual(len(m[1]) % 4, 0)

    def test_poles_keep_off_a_railway_bed(self):
        """A track crossing the road right at a pole: that pole is gone (a pole stood between two tracks, Kalynivka)."""
        free = [x for x in furniture.place([road("c", "tertiary", False)], [], (0, 0, 256, 256)) if x[0] == furniture.G_POLE]
        x0 = free[len(free) // 2][1]
        track = ("rail:a", 2.6, np.array([[x0 + 1.0, 0.0, 0.0], [x0 + 1.0, 100.0, 0.0]]))
        kept = [x for x in furniture.place([road("c", "tertiary", False)], [], (0, 0, 256, 256), obstacles=[track])
                if x[0] == furniture.G_POLE]
        reach = 2.6 + furniture.CLEAR_OTHER_M
        self.assertTrue(any(abs(x[1] - x0 - 1.0) < reach for x in free))
        self.assertFalse(any(abs(x[1] - x0 - 1.0) < reach for x in kept))
        self.assertEqual(len(kept), len(free) - sum(abs(x[1] - x0 - 1.0) < reach for x in free), "only those by the track")

    def test_nothing_on_a_track_along_a_street(self):
        """A track running along a town street at its curb (Albany OR's Water Avenue:
        street trees, poles and signs in the tracks): no street tree, hydrant, bench, lamp or pole within the
        bed's reach; the other side keeps its."""
        fid = next(f"dev{k}" for k in range(100) if furniture._h01(f"dev{k}", "trees") < furniture.STREET_TREE_SHARE)
        r = road(fid, "tertiary", True, x1=900.)
        walks = [wk for side in (1, -1) for wk in LampTest.walks(None, r, side)]
        free = furniture.place([r], walks, (0, 0, 512, 256), development=ConstantDevelopment())
        ys = sorted({round(x[2]) for x in free})
        side_y = max(x[2] for x in free)                          # (the far side's curb line of props)
        track = ("rail:a", 2.6, np.array([[-300.0, side_y, 0.0], [900.0, side_y, 0.0]]))
        kept = furniture.place([r], walks, (0, 0, 512, 256), development=ConstantDevelopment(), obstacles=[track])
        reach = 2.6 + furniture.CLEAR_OTHER_M
        self.assertTrue(any(abs(x[2] - side_y) < reach and x[0] == furniture.G_STREET_TREE for x in free), ys)
        self.assertFalse([x[0] for x in kept if abs(x[2] - side_y) < reach])
        self.assertEqual(sorted(map(tuple, (x for x in kept if x[2] < 50.0))),
                         sorted(map(tuple, (x for x in free if x[2] < 50.0))), "the other side's stay")

    def test_the_regional_kits_late_rows_keep_off_the_bed_too(self):
        # (Codex's review: the regional kit's markers and traffic signs join the rows after the clearance filter)
        r = road("k", "tertiary", False, x1=900.)
        track = ("rail:a", 2.6, np.array([[-300.0, 60.0, 0.0], [900.0, 60.0, 0.0]]))
        marker = ["fr_marker", 100.0, 59.0, 0.0, 0.0, 1.0, 1.2, 0.0]
        clear = ["fr_marker", 200.0, 80.0, 0.0, 0.0, 1.0, 1.2, 0.0]
        with mock.patch.object(poleprofiles, "kit_enabled", lambda *_: True), \
                mock.patch("regionalmarkers.place", lambda *a, **k: [list(marker), list(clear)]), \
                mock.patch("regionalstops.localize", lambda rows, *a: rows), \
                mock.patch("regionaltraffic.localize", lambda rows, *a: rows), \
                mock.patch("regionaltraffic.place", lambda *a: []), \
                mock.patch("euguardrails.enabled", lambda: False), \
                mock.patch.object(poleprofiles, "country_selector", lambda *a: (lambda *b: "FR")):
            rows = furniture.place([r], [], (0, 0, 512, 256), obstacles=[track])
        got = [x for x in rows if x[0] == "fr_marker"]
        self.assertEqual([x[1] for x in got], [200.0])

    def test_deferred_roadside_rows_keep_off_the_bed(self):
        track = ("rail:a", 2.6, np.array([[-300.0, 60.0, 0.0], [900.0, 60.0, 0.0]]))
        rows = [["fr_gore", 10.0, 61.0, 0.0, 0.0, 1.0, 1.0, 0.0], ["fr_gore", 10.0, 70.0, 0.0, 0.0, 1.0, 1.0, 0.0]]
        self.assertEqual([r[2] for r in furniture.off_rail_beds(rows, [track])], [70.0])
        self.assertEqual(furniture.off_rail_beds(rows, ()), rows)

    def test_rail_obstacles_are_every_ground_track_but_a_tram(self):
        import railxing
        parts = [("r1", "rail", "ground", np.array([[0.0, 0.0], [50.0, 0.0]])),
                 ("t1", "tram", "ground", np.array([[0.0, 10.0], [50.0, 10.0]])),
                 ("b1", "rail", "bridge", np.array([[0.0, 20.0], [50.0, 20.0]]))]
        for on in (False, True):
            with mock.patch("railways.parts", lambda *a, **k: parts), mock.patch.object(railxing, "ENABLED", on):
                got = railxing.rail_obstacles(None, [], (0, 0, 256, 256))
            self.assertEqual([g[0] for g in got], ["rail:r1"])
        # the road tiles ask for them whatever the level-crossing kit's switch (roads.build_tile's furniture.place)
        src = Path(roads.__file__).read_text(encoding="utf-8")
        self.assertIn("rail_beds = railxing.rail_obstacles(frame, cells, own_box)", src)
        self.assertIn("obstacles=rail_beds,", src)
        self.assertEqual(src.count("furniture.off_rail_beds("), 2, "the deferred gore markers and verge posts too")

    def test_town_street_without_sidewalk_is_lit(self):
        """A town street with no sidewalk run: lamps from its edge (the user, 2026-10-27: lamps only near the
        camera; most streets had none), on its poles where the lines run overhead, on posts where buried; a main
        road's every pole, a side street's every other; a service road: nothing."""
        rows = furniture.place([road("d", "secondary", True)], [], (0, 0, 256, 256))
        groups = [x[0] for x in rows]
        self.assertEqual(groups.count(furniture.G_POLELAMP), groups.count(furniture.G_POLE))
        self.assertIn(furniture.G_LENS, groups)
        # (North America: a side street's every other pole; elsewhere every pole: OpenStreetMap's lamps 25-30 m apart)
        rows = furniture.place([road("d", "residential", True)], [], (0, 0, 256, 256), region="na")
        groups = [x[0] for x in rows]
        self.assertLess(groups.count(furniture.G_POLELAMP), 0.6 * groups.count(furniture.G_POLE))
        self.assertGreater(groups.count(furniture.G_POLELAMP), 0)
        groups = [x[0] for x in furniture.place([road("d", "residential", True)], [], (0, 0, 256, 256))]
        self.assertEqual(groups.count(furniture.G_POLELAMP), groups.count(furniture.G_POLE))
        rows = furniture.place([road("d", "residential", True)], [], (0, 0, 256, 256), buried=1.0)
        lamps = [x for x in rows if x[0] == furniture.G_LAMP]
        self.assertGreaterEqual(len(lamps), 5)
        self.assertNotIn(furniture.G_POLE, [x[0] for x in rows])
        self.assertTrue(all(abs(abs(x[2] - 50.0) - (4.0 + furniture.LAMP_EDGE_M)) < 0.01 for x in lamps))
        self.assertEqual(furniture.place([road("d", "service", True)], [], (0, 0, 256, 256)), [])
        # highways: urban ones and every ramp lit along the outer edge (one-way: the drivers' right), rural ones dark
        hw = road("m", "motorway", True)
        hw = (hw[0], hw[1]._replace(dir=1, oneway=True), hw[2], hw[3])
        lamps = [x for x in furniture.place([hw], [], (0, 0, 256, 256)) if x[0] == furniture.G_LAMP]
        self.assertGreaterEqual(len(lamps), 3)
        self.assertTrue(all(x[2] < 50.0 for x in lamps), "right of travel along +x: south of the line")
        self.assertTrue(all(x[6] == furniture.HIGHWAY_LAMP_H[None] for x in lamps), "the taller highway post")
        lens = [x for x in furniture.place([hw], [], (0, 0, 256, 256)) if x[0] == furniture.G_LENS]
        k = furniture.HIGHWAY_LAMP_H[None] / furniture.LAMP_H[furniture.G_LAMP]
        self.assertAlmostEqual(lens[0][3] - lamps[0][3], furniture.LAMP_HEADS[furniture.G_LAMP][2] * k
                               - furniture.LENS_DROP_M, places=1)
        self.assertEqual([x for x in furniture.place([road("m", "motorway", False)], [], (0, 0, 256, 256))
                          if x[0] == furniture.G_LAMP], [])
        ramp = road("r", "motorway", False, 20.0, 230.0)
        ramp = (ramp[0], ramp[1]._replace(link=True), ramp[2], ramp[3])
        self.assertTrue(any(x[0] == furniture.G_LAMP for x in furniture.place([ramp], [], (0, 0, 256, 256))))
        # a rural ramp: lamps at its ends only (partial interchange lighting), an urban one along it
        rural = [x for x in furniture.place([ramp], [], (0, 0, 256, 256)) if x[0] == furniture.G_LAMP]
        urban = road("u", "motorway", True, 20.0, 230.0)
        urban = (urban[0], urban[1]._replace(link=True), urban[2], urban[3])
        self.assertEqual(len(rural), 2)
        self.assertGreater(sum(x[0] == furniture.G_LAMP for x in furniture.place([urban], [], (0, 0, 256, 256))), 2)
        # the states' practice: California lights its interchanges only, Utah its side streets sparsely
        self.assertEqual(furniture.lamp_region("US", "US-CA"), "na:ramps")
        self.assertEqual(furniture.lamp_region("US", "US-UT"), "na:sparse")
        self.assertEqual(furniture.lamp_region("US", "US-MD"), "na")
        self.assertEqual(furniture.lamp_region("CA", "CA-ON"), "na")
        self.assertIsNone(furniture.lamp_region("DE", "DE-BY"))
        self.assertEqual([x for x in furniture.place([hw], [], (0, 0, 256, 256), region="na:ramps")
                          if x[0] == furniture.G_LAMP], [], "an urban freeway in California: dark between interchanges")
        self.assertTrue(any(x[0] == furniture.G_LAMP for x in furniture.place([ramp], [], (0, 0, 256, 256),
                                                                              region="na:ramps")), "its ramps lit")
        n = {r: sum(x[0] == furniture.G_LAMP for x in furniture.place([road("d", "residential", True)], [],
                                                                        (0, 0, 256, 256), buried=1.0, town=True,
                                                                        region=r)) for r in ("na", "na:sparse")}
        self.assertLess(n["na:sparse"], n["na"])
        # a country road in a tile of few buildings (town: not a dense core): poles, no lamps
        rows = furniture.place([road("c", "residential", False)], [], (0, 0, 256, 256), town=True)
        self.assertIn(furniture.G_POLE, [x[0] for x in rows])
        self.assertNotIn(furniture.G_POLELAMP, [x[0] for x in rows])

    def test_buried_lines_no_poles(self):
        """The country's low-voltage lines underground (furniture.BURIED_LV, the user 2026-10-26: poles "almost
        everywhere"): that share of the roads (hashed) have no poles; all of them in the Netherlands."""
        self.assertEqual(furniture.buried_share("nl"), 1.0)
        self.assertEqual(furniture.buried_share("US"), 0.0)
        self.assertEqual(furniture.buried_share(None), 0.0)
        self.assertEqual(furniture.buried_share("ch"), 0.86)   # GitHub #911: rural Switzerland mostly cabled
        self.assertEqual(furniture.buried_share("hk"), 0.92)   # the government map: poles along 8 % of the streets
        rows = furniture.place([road("c", "tertiary", False)], [], (0, 0, 256, 256), wires=[], buried=1.0)
        self.assertNotIn(furniture.G_POLE, [x[0] for x in rows])
        roads_ = [road(f"r{k}", "tertiary", False) for k in range(200)]
        with_poles = sum(1 for r in roads_
                         if any(x[0] == furniture.G_POLE for x in furniture.place([r], [], (0, 0, 256, 256), buried=0.5)))
        self.assertTrue(70 <= with_poles <= 130, with_poles)

    def test_buried_town_street_gets_lamps(self):
        r = road("t", "residential", True)
        rows = []
        for side in (1, -1):
            rows += furniture.place([r], LampTest.walks(None, r, side), (0, 0, 256, 256), wires=[], town=True, buried=1.0)
        groups = [x[0] for x in rows]
        self.assertNotIn(furniture.G_POLE, groups)
        self.assertIn(furniture.G_LAMP, groups)
        self.assertIn(furniture.G_LENS, groups)        # (the lamps' lenses: night lighting)
        # and a far glow at every lens, at the same place
        lens = sorted(tuple(x[1:4]) for x in rows if x[0] == furniture.G_LENS)
        self.assertEqual(lens, sorted(tuple(x[1:4]) for x in rows if x[0] == furniture.G_GLOW))


class JunctionTest(unittest.TestCase):
    def arm(self, fid, cls, dx, dy, c=(100.0, 100.0)):
        pts = np.array([(c[0], c[1], 0.0), (c[0] + dx * 80, c[1] + dy * 80, 0.0)])
        return (fid, roads.Spec(10.0, "paved", True, cls, False), pts, 0.0)

    def test_signals_where_major_roads_cross(self):
        rs = [self.arm(f"a{i}", "tertiary", dx, dy) for i, (dx, dy) in enumerate([(1, 0), (-1, 0), (0, 1), (0, -1)])]
        rows = furniture.junction_props(rs, (0, 0, 256, 256))
        self.assertEqual(sorted(r[0] for r in rows), [furniture.G_SIGNAL] * 4)
        for r in rows:              # on the approach's right, outside the carriageways
            self.assertGreater(max(abs(r[1] - 100), abs(r[2] - 100)), 5.0)

    def test_signals_only_where_the_map_has_them(self):
        """With OpenStreetMap's signals (mapped_signals' points): lights at a junction with one near it, none at a
        major crossing without (stop signs there are left to the minor arms: none here), and lights at a mapped rural
        junction too (the user, 2026-10-25: lights where there are none)."""
        rs = [self.arm(f"a{i}", "tertiary", dx, dy) for i, (dx, dy) in enumerate([(1, 0), (-1, 0), (0, 1), (0, -1)])]
        none = furniture.junction_props(rs, (0, 0, 256, 256), signals=np.zeros((0, 2)))
        self.assertNotIn(furniture.G_SIGNAL, [r[0] for r in none], "no mapped signal: no lights")
        far = furniture.junction_props(rs, (0, 0, 256, 256), signals=np.array([[200.0, 200.0]]))
        self.assertNotIn(furniture.G_SIGNAL, [r[0] for r in far], "a signal at the next junction is not this one's")
        at = furniture.junction_props(rs, (0, 0, 256, 256), signals=np.array([[112.0, 96.0]]))
        self.assertEqual(sorted(r[0] for r in at), [furniture.G_SIGNAL] * 4, "mapped at its stop line: lights")
        rural = [(f, s._replace(urban=False), p, l) for f, s, p, l in rs]
        self.assertEqual(furniture.junction_props(rural, (0, 0, 256, 256), signals=np.zeros((0, 2))), [])
        self.assertEqual(len(furniture.junction_props(rural, (0, 0, 256, 256), signals=np.array([[100.0, 100.0]]))), 4,
                         "a mapped signal at a rural junction")

    def test_mapped_signals_from_the_infrastructure_layer(self):
        import geodesy
        import mapgeom
        frame = geodesy.EnuFrame(62.6, 29.76, 0.0)
        ll = np.array([[29.7601, 62.6001], [29.7602, 62.6002], [29.7603, 62.6003]])
        f = mapgeom.Features(layer="infrastructure", ids=np.array(["s1", "b1", "s2"]),
                             kind=np.full(3, mapgeom.POINT, np.uint8), part_off=np.arange(4, dtype=np.int64),
                             ring_off=np.arange(4, dtype=np.int64), coord_off=np.arange(4, dtype=np.int64), lonlat=ll,
                             attrs={"subtype": np.array(["transportation", "pedestrian", "transportation"]),
                                    "class": np.array(["traffic_signals", "bench", "traffic_signals"])}, rules={})
        got = furniture.mapped_signals(frame, [f, f])
        self.assertEqual(len(got), 2, "the two signals, once each, not the bench")
        self.assertIsNone(furniture.mapped_signals(frame, [None]), "no layer read: guessed")

    def test_divided_road_crossing_one_signal_per_way_in(self):
        # Boston St: a divided road (two one-way carriageways 20 m apart) crossing a street is two junctions; the
        # user saw ten heads there (2026-10-14). One per way in: none on the arms leaving, none across the median.
        def seg(fid, cls, a, b, oneway=False):
            sp = roads.Spec(10.0, "paved", True, cls, oneway, 2.5, 1 if oneway else 0)
            return (fid, sp, np.array([(a[0], a[1], 0.0), (b[0], b[1], 0.0)]), 0.0)
        rs = [seg("eb_w", "primary", (20, 100), (100, 100), True), seg("eb_e", "primary", (100, 100), (180, 100), True),
              seg("wb_e", "primary", (180, 120), (100, 120), True), seg("wb_w", "primary", (100, 120), (20, 120), True),
              seg("s", "tertiary", (100, 100), (100, 20)), seg("link", "tertiary", (100, 100), (100, 120)),
              seg("n", "tertiary", (100, 120), (100, 200))]
        rows = furniture.junction_props(rs, (0, 0, 256, 256))
        self.assertEqual([r[0] for r in rows], [furniture.G_SIGNAL] * 4, "the two carriageways' and the street's ways in")

    def test_left_hand_traffic_stands_them_on_the_left(self):
        rs = [self.arm("e", "residential", 1, 0), self.arm("w", "residential", -1, 0), self.arm("s", "residential", 0, -1)]
        rows = furniture.junction_props(rs, (0, 0, 256, 256), left_hand=True)
        self.assertEqual(len(rows), 1)
        self.assertLess(rows[0][1], 100.0, "on the left of northbound drivers (west side)")

    @staticmethod
    def front(yaw):
        """The way a junction prop's face looks after its yaw (the stock boom's and the signs' local -y; _yaw turns local
        +x toward (cos, sin) of the yaw, as trees.lua and navgraph.lua turn them): the way right-hand traffic's props have
        always faced their drivers."""
        a = math.radians(yaw)
        return np.array([math.sin(a), -math.cos(a)])

    def test_left_hand_traffic_faces_the_drivers(self):
        """GitHub #595 (the UK: "every time you pass a traffic light, it's facing away from the driver"): the yaw was
        turned with the kerb side for left-hand traffic, which stood every head and sign with its back to the drivers.
        Each faces the drivers coming in (out along the arm the approach comes from) on either side of the road."""
        cross = [self.arm(f"a{i}", "tertiary", dx, dy) for i, (dx, dy) in enumerate([(1, 0), (-1, 0), (0, 1), (0, -1)])]
        tee = [self.arm("e", "residential", 1, 0), self.arm("w", "residential", -1, 0),
               self.arm("s", "residential", 0, -1)]
        for rs, what in ((cross, furniture.G_SIGNAL), (tee, furniture.G_STOP)):
            for lh in (False, True):
                rows = furniture.junction_props(rs, (0, 0, 256, 256), left_hand=lh)
                group = furniture.G_SIGNAL_LEFT if lh and what == furniture.G_SIGNAL else what
                self.assertTrue(rows and all(r[0] == group for r in rows), (what, lh))
                for r in rows:
                    # the arm it stands at: the one whose direction from the junction is nearest the prop's
                    away = np.array([r[1] - 100.0, r[2] - 100.0])
                    u = max(([1, 0], [-1, 0], [0, 1], [0, -1]), key=lambda v: float(np.dot(v, away)))
                    self.assertGreater(float(np.dot(self.front(r[4]), u)), 0.99,
                                       f"{what} at {r[1:3]} (left-hand: {lh}) faces the drivers coming in")

    def test_left_hand_signals_keep_their_boom_over_the_road(self):
        """The reflected model stands on the left kerb, facing the same way, with its arm reaching over the road."""
        rs = [self.arm(f"a{i}", "tertiary", dx, dy) for i, (dx, dy) in enumerate([(1, 0), (-1, 0), (0, 1), (0, -1)])]
        rows = furniture.junction_props(rs, (0, 0, 256, 256), left_hand=True)
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r[0] == furniture.G_SIGNAL_LEFT for r in rows))
        for r in rows:
            away = np.array(r[1:3]) - 100.0
            u = np.asarray(max(([1, 0], [-1, 0], [0, 1], [0, -1]), key=lambda v: float(np.dot(v, away))))
            right = np.array([-u[1], u[0]])
            self.assertLess(float(away @ right), 0, "pole on the driver's left kerb")
            self.assertGreater(float(self.front(r[4]) @ u), .99, "head still faces incoming traffic")

    def test_approach_pose(self):
        u = np.array([0.0, -1.0])           # the arm to the south: northbound drivers come in
        for what in (furniture.G_SIGNAL, furniture.G_STOP, furniture.G_YIELD):
            rh, lh = furniture.approach_pose(u, what), furniture.approach_pose(u, what, left_hand=True)
            self.assertEqual(rh[1], lh[1], f"{what}: one yaw on either side of the road")
            np.testing.assert_allclose(rh[0], [1.0, 0.0], err_msg="right-hand: the east kerb")
            np.testing.assert_allclose(lh[0], [-1.0, 0.0])

    def test_stop_on_the_stem_of_a_minor_t(self):
        rs = [self.arm("e", "residential", 1, 0), self.arm("w", "residential", -1, 0), self.arm("s", "residential", 0, -1)]
        rows = furniture.junction_props(rs, (0, 0, 256, 256))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], furniture.G_STOP)
        self.assertLess(rows[0][2], 100.0, "on the southern stem")
        self.assertGreater(rows[0][1], 100.0, "on its right for northbound drivers (east side)")

    def test_driveways_and_turning_circle_do_not_get_inferred_junction_signs(self):
        roads = [self.arm("e", "residential", 1, 0), self.arm("w", "residential", -1, 0),
                 self.arm("s", "residential", 0, -1)]
        box = (0, 0, 256, 256)
        sign, = furniture.junction_props(roads, box)
        self.assertEqual(furniture.junction_props(roads, box, driveways={"s"}), [])
        self.assertEqual(furniture.junction_props(roads, box, turning_circles=[(sign[1:3], 3.0)]), [])
        self.assertEqual(furniture.junction_props(roads, box, turning_circles=[((120., 120.), 3.0)]), [sign])
        mapped = np.array([[100., 100.]])
        signals = furniture.junction_props(roads, box, signals=mapped)
        self.assertTrue(any(r[0] == furniture.G_SIGNAL for r in signals))
        self.assertEqual(furniture.junction_props(roads, box, signals=mapped, driveways={"s"}), signals)

    def test_sweden_has_give_way_where_a_street_meets_a_main_road(self):
        rs = [self.arm("e", "primary", 1, 0), self.arm("w", "primary", -1, 0), self.arm("s", "residential", 0, -1)]
        self.assertEqual([r[0] for r in furniture.junction_props(rs, (0, 0, 256, 256))], [furniture.G_STOP])
        rows = furniture.junction_props(rs, (0, 0, 256, 256), country="SE")
        self.assertEqual([(r[0], r[6]) for r in rows], [(furniture.G_B1, furniture.B1_TOP)])
        self.assertLess(rows[0][2], 100.0, "on the side road")

    def test_sweden_keeps_the_right_hand_rule_between_minor_roads(self):
        t = [self.arm("e", "residential", 1, 0), self.arm("w", "residential", -1, 0), self.arm("s", "residential", 0, -1)]
        self.assertEqual(furniture.junction_props(t, (0, 0, 256, 256), country="SE"), [])

    def test_sweden_has_give_way_in_the_country_too(self):
        rs = [self.arm("e", "primary", 1, 0), self.arm("w", "primary", -1, 0), self.arm("s", "residential", 0, -1)]
        rs = [(fid, spec._replace(urban=False), pts, lon) for fid, spec, pts, lon in rs]
        self.assertEqual(furniture.junction_props(rs, (0, 0, 256, 256)), [], "elsewhere: no signs in the country")
        self.assertEqual([r[0] for r in furniture.junction_props(rs, (0, 0, 256, 256), country="SE")], [furniture.G_B1])

    def test_sweden_a_lesser_main_road_gives_way_too(self):
        arms = [self.arm(f, c, x, y) for f, c, x, y in (("e", "primary", 1, 0), ("w", "secondary", -1, 0), ("s", "tertiary", 0, -1))]
        arms = [(fid, spec, np.array([x, y], float), pts[0]) for (fid, spec, pts, _), (x, y) in zip(arms, ((1, 0), (-1, 0), (0, -1)))]
        got = furniture.junction_controls(arms, None, signals=np.zeros((0, 2)), country="SE")
        self.assertEqual([(a[0], w) for a, w in got], [("s", furniture.G_YIELD)])

    def test_b1_height_is_the_models(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        import build_median_props as props
        self.assertAlmostEqual(furniture.B1_TOP, props.B1_TOP, 2)
        edge = props.b1_outline(8)
        self.assertAlmostEqual(max(x for x, _ in edge) - min(x for x, _ in edge), props.B1_W, 3,
                               "S1 is measured across the rounded corners")
        self.assertAlmostEqual(max(z for _, z in edge) - min(z for _, z in edge), props.B1_TOP - props.B1_LOW, 3)
        self.assertGreaterEqual(props.B1_LOW, 1.0)      # TSFS 2019:74 1 kap. 13 §: 1.0-2.0 m up
        self.assertLessEqual(props.B1_LOW, 2.0)

    def test_b1_face_is_on_the_sheet(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        import build_median_props as props
        from PIL import Image
        __import__('sys').path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..', '..', 'tools')); import mod_textures_dds as _mt
        sheet = np.asarray(_mt.open_texture(Path(props.OUT) / "bne_se_signs.dds").convert("RGB")).astype(int)
        px = lambda x, z: sheet[int(props.B1_CELL[1] - z * props.B1_PX), int(props.B1_CELL[0] + x * props.B1_PX)]  # noqa: E731
        r, g, b = px(0.0, 0.05)
        self.assertTrue(r > 200 and g > 170 and b < 60, "the middle is yellow")
        for x, z in props.b1_outline(2):
            r, g, b = px(x * 0.97, z * 0.97)
            self.assertTrue(r > 200 and g < 110, "the edge is the border's red")
        self.assertEqual(max(abs(z) for _, z in props.b1_outline(6)) * props.B1_PX // 1, 107.0, "405 px of 458 at 244")



class SignAssetsTest(unittest.TestCase):
    """The km/h sign set is written in three places (furniture.SIGN_KMH, the mod's vienna_convention_speed_signs.lua
    LIMITS, the generator's defaults); a number in one and not another is a sign that is never placed or a model that
    is missing."""
    ROOT = Path(__file__).resolve().parents[2]

    def test_server_catalog_and_generator_agree(self):
        lua = (self.ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/vienna_convention_speed_signs.lua"
               ).read_text(encoding="utf-8")
        limits = re.search(r"^M\.LIMITS = \{([^}]*)\}", lua, re.M)
        catalog = {int(n) for n in re.findall(r"\d+", limits.group(1))}
        self.assertRegex(lua, r"M\.NONE = 'speedknone'")
        tree = ast.parse((self.ROOT / "tools/generate_kmh_speed_signs.py").read_text(encoding="utf-8"))
        defaults = next(ast.literal_eval(s.value) for s in tree.body
                        if isinstance(s, ast.Assign) and any(getattr(t, "id", "") == "DEFAULT_SPEEDS" for t in s.targets))
        generated = {s for s in defaults if isinstance(s, int)}
        self.assertEqual(set(furniture.SIGN_KMH), catalog)
        self.assertEqual(set(furniture.SIGN_KMH), generated)
        self.assertIn("none", defaults)
        art = self.ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth"
        for n in [str(k) + "kph" for k in furniture.SIGN_KMH] + ["_none"]:
            __import__('sys').path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..', '..', 'tools')); import mod_textures_dds as _mt
            self.assertTrue((art / f"sign_speed{n}.dae").exists() and _mt.is_shipped(art / f"sign_speed{n}.dds"), n)


class RoundaboutTest(unittest.TestCase):
    def test_no_signals_on_a_ring_entry(self):
        import numpy as np
        ring = roads.Spec(7.0, "paved", True, "primary", True, 2.5, 1)
        app = roads.Spec(9.0, "paved", True, "primary", False)
        u = lambda x, y: np.array([x, y], float)
        arms = [("r1", ring, u(0, 1), u(0, 0)), ("r2", ring, u(0, -1), u(0, 0)), ("a", app, u(1, 0), u(0, 0))]
        self.assertTrue(furniture.junction_controls(arms, None), "three major arms: signals without the ring")
        self.assertEqual(furniture.junction_controls(arms, None, ring={"r1", "r2"}),
                         [(arms[2], furniture.G_YIELD)], "give-way on the entry, no signals on the ring")


class UnderDeckAssemblyReviewTest(unittest.TestCase):
    """Codex's review of 1bc9f8cb."""

    def test_a_clear_pole_goes_with_its_blocked_arm(self):
        # the pole just outside a deck's side (6.5 m off its centreline), its arm (on it: the same 5 cm cell) just
        # inside, under the deck 8 m up: the arm would go through it, so the pole goes too, wires and all
        deck = (np.array([[-50.0, 0.0, 8.0], [50.0, 0.0, 8.0]]), 5.5)
        pole = [furniture.G_POLE, 0.0, 6.52, 0.0, 0.0, 1.0, 9.2, 0.0]
        arm = [furniture.G_POLELAMP, 0.0, 6.48, furniture.POLE_LAMP_Z, 0.0, 1.0, 1.1, 0.0]
        rows = [pole, arm] + furniture.lamp_lenses([arm])
        wires = [np.array([[0.0, 7.32, 7.8], [0.0, 47.0, 7.8]])]
        self.assertEqual(furniture.under_decks(rows, [deck], wires), [])
        self.assertEqual(wires, [])

    def test_a_span_goes_with_the_next_tiles_pole(self):
        # a span drawn by its first pole's tile (this one): the pole at its other end is the next tile's, under a deck
        # there (culled in that tile), its wire end 1 m off the deck's footprint and 4 m above the deck's reach of it:
        # the wire went by no geometric test; it goes with its support now
        deck = (np.array([[35.0, -6.0, 9.4], [60.0, -6.0, 9.4]]), 5.5)        # its side at y = 0.5
        a = [furniture.G_POLE, 0.0, 0.2, 0.0, 90.0, 1.0, 9.2, 0.0]
        b = [furniture.G_POLE, 40.0, 0.2, 0.0, 90.0, 1.0, 9.2, 0.0]          # (no row of this tile)
        line = np.c_[np.linspace(0.0, 40.0, 9), np.full(9, 1.0), np.full(9, 7.8)]
        wires = furniture.with_ends([line], a, b) + [line.copy()]
        self.assertEqual(furniture.wire_ends(wires[0])[1][1], 40.0)
        out = furniture.under_decks([a], [deck], wires)
        self.assertEqual(out, [a])
        self.assertEqual(len(wires), 1, "the tagged span goes, the untagged copy stays (no geometric reason)")
        self.assertIsNone(furniture.wire_ends(wires[0]))

    def test_a_span_goes_with_the_next_tiles_pole_culled_for_its_arm(self):
        # Codex's review of 0cf9fd9b: the span carried only the far pole's row; that pole is culled in its own tile for
        # its ARM reaching into a deck (assembly_cull), the pole itself clear, so the wire stayed. The span carries the
        # whole assembly at each end now
        deck = (np.array([[30.0, 0.0, 8.0], [60.0, 0.0, 8.0]]), 5.5)        # (its side at y = 6.5)
        a = [furniture.G_POLE, -10.0, 6.52, 0.0, 0.0, 1.0, 9.2, 0.0]
        b = [furniture.G_POLE, 40.0, 6.52, 0.0, 0.0, 1.0, 9.2, 0.0]          # (the next tile's, clear of the deck)
        arm = [furniture.G_POLELAMP, 40.0, 6.48, furniture.POLE_LAMP_Z, 0.0, 1.0, 1.1, 0.0]   # (on it, in the deck)
        line = np.c_[np.linspace(-10.0, 40.0, 9), np.full(9, 7.32), np.full(9, 7.8)]
        wires = furniture.with_ends([line], a, b) + furniture.with_ends([line.copy()], a, b, None, arm)
        self.assertEqual(furniture.under_decks([b, arm], [deck]), [])           # (its own tile: culled for the arm)
        out = furniture.under_decks([list(a)], [deck], wires)
        self.assertEqual(out, [a])
        self.assertEqual(len(wires), 1, "the span with the pole's arm goes; without it, it stayed")
        self.assertEqual(furniture.wire_mounted(wires[0]), (None, None))

    def test_spans_carry_their_poles_rows(self):
        style = poleprofiles.STOCK
        run = [(0.0, 0.0, 1.0, 90.0, style), (40.0, 0.0, 2.0, 90.0, style), (80.0, 0.0, 3.0, 90.0, style)]
        wires = furniture._own_spans(run, (-10.0, -10.0, 30.0, 10.0))      # (only the first span starts in the box)
        self.assertEqual(len(wires), len(furniture.WIRE_ARMS))
        for w in wires:
            a, b = furniture.wire_ends(w)
            self.assertEqual(a, [style.group, 0.0, 0.0, 1.0, 90.0, 1.0, style.height, 0.0])
            self.assertEqual(b[1:4], [40.0, 0.0, 2.0])


class UnderDeckTest(unittest.TestCase):
    def test_tall_props_and_wires_under_a_deck_go(self):
        import furniture
        deck = (np.array([[-50.0, 0.0, 8.0], [50.0, 0.0, 8.0]]), 5.5)          # a bridge 8 m up, 11 m wide
        rows = [["streetlight", 0.0, 2.0, 0.0, 0, 1, 9.0, 0],      # under it, 9 m tall: through the deck
                ["hydrant", 0.0, -2.0, 0.0, 0, 1, 0.9, 0],         # under it, low: fits
                ["streetlight", 0.0, 20.0, 0.0, 0, 1, 9.0, 0],     # beside it
                ["pole", 0.0, 6.0, 0.0, 0, 1, 9.2, 0]]             # within DECK_SIDE_M of its edge
        wires = [np.c_[np.zeros(13), np.linspace(-30, 30, 13), np.full(13, 7.9)],   # across it (5 m points)
                 np.array([[30.0, 10.0, 7.9], [60.0, 10.0, 7.9]])]  # clear of it
        out = furniture.under_decks(rows, [deck], wires)
        self.assertEqual([r[0] for r in out], ["hydrant", "streetlight"])
        self.assertEqual(out[1][2], 20.0)
        self.assertEqual(len(wires), 1)
        self.assertEqual(float(wires[0][0, 0]), 30.0)

    def test_an_assembly_goes_as_one(self):
        # a utility pole under a deck 9.4 m up goes (its top through it); its cobra-head arm 7 m up would fit and stayed
        # in the air (the user's reports 56/59/66/70 for the same rule at racetracks, 2026-11-17)
        import furniture
        deck = (np.array([[-50.0, 0.0, 9.4], [50.0, 0.0, 9.4]]), 5.5)
        pole = [furniture.G_POLE, 0.0, 2.0, 0.0, 0.0, 1.0, 9.2, 0.0]
        arm = [furniture.G_POLELAMP, 0.0, 2.0, furniture.POLE_LAMP_Z, 0.0, 1.0, 1.1, 0.0]
        rows = [pole, arm] + furniture.lamp_lenses([arm])
        wires = [np.array([[0.0, 2.0 + 0.8, 7.8], [0.0, 2.0 + 0.8, 7.8]]),       # (a stub at the pole: no deck test)
                 np.array([[30.0, 20.0, 7.9], [60.0, 20.0, 7.9]])]
        self.assertEqual(furniture.under_decks(rows, [deck], wires), [])
        self.assertEqual(len(wires), 1)
        self.assertEqual(float(wires[0][0, 0]), 30.0)
        # a post beside the deck, its head reaching under its edge: the lens stays with the post
        deck = (np.array([[-50.0, 0.0, 8.0], [50.0, 0.0, 8.0]]), 5.5)
        post = [furniture.G_LAMP, 0.0, 9.0, 0.0, 270.0, 1.0, 9.0, 0.0]
        rows = [post] + furniture.lamp_lenses([post])
        self.assertLess(rows[1][2], 6.5, "(the head under the deck's side)")
        self.assertEqual(furniture.under_decks(rows, [deck]), rows)

    def test_props_on_the_deck_stay(self):
        import furniture
        deck = (np.array([[-50.0, 0.0, 8.0], [50.0, 0.0, 8.0]]), 5.5)
        rows = [["streetlight", 0.0, 4.0, 8.2, 0, 1, 9.0, 0]]       # on the deck itself (its own lamp)
        self.assertEqual(furniture.under_decks(rows, [deck]), rows)



if __name__ == "__main__":
    unittest.main()


class SignClearance(unittest.TestCase):
    def test_moved_off_a_wide_road_beside_the_junction(self):
        # the spot 'past the junction, right of the approach' lies on a 16 m road running beside it (Boston Street,
        # Baltimore, 2026-10-17): the sign moves along / out until clear, never onto a carriageway
        wide = (3.0, np.array([[-50.0, -4.0], [50.0, -4.0]]))     # crossing the approach just past the junction
        own = (3.0, np.array([[0.0, 0.0], [0.0, -60.0]]))         # the approach, away from the junction along -y
        q = furniture._off_carriageways(np.array([0.0, 0.0]), np.array([0.0, -1.0]), np.array([1.0, 0.0]), 2.0, 4.0,
                                        [wide, own])
        self.assertIsNotNone(q)
        for h, ln in (wide, own):
            self.assertGreaterEqual(furniture._seg_dist_min(q, ln), h + furniture.SIGN_CLEAR_M - 1e-9)

    def test_nowhere_clear_no_sign(self):
        big = (40.0, np.array([[-100.0, 0.0], [100.0, 0.0]]))
        self.assertIsNone(furniture._off_carriageways(np.zeros(2), np.array([0.0, 1.0]), np.array([1.0, 0.0]),
                                                      2.0, 4.0, [big]))


class StreetTreesOffBuildings(unittest.TestCase):
    def test_tree_in_a_rowhouse_goes_others_stay(self):
        """A sidewalk run a metre into a rowhouse row (Canton, Baltimore): its street tree goes, one clear of the
        walls stays, and a lamp in the same footprint is not this rule's."""
        from types import SimpleNamespace
        house = SimpleNamespace(ring=np.array([[10.0, 10.0], [30.0, 10.0], [30.0, 25.0], [10.0, 25.0]]))   # (tile-local)
        rows = [[furniture.G_STREET_TREE, 120.0, 211.0, 0.0, 0.0, 1.0, 7.0, 0.5],     # 1 m into the house
                [furniture.G_STREET_TREE, 120.0, 209.5, 0.0, 0.0, 1.0, 7.0, 0.5],     # 0.5 m from its wall
                [furniture.G_STREET_TREE, 145.0, 205.0, 0.0, 0.0, 1.0, 7.0, 0.5],     # clear
                [furniture.G_LAMP, 115.0, 215.0, 0.0, 0.0, 1.0, 9.0, 0.0]]
        out = furniture.off_buildings(rows, [house.ring + [100.0, 200.0]])
        self.assertEqual([(r[0], r[1], r[2]) for r in out],
                         [(furniture.G_STREET_TREE, 145.0, 205.0), (furniture.G_LAMP, 115.0, 215.0)])


class MappedPolesTest(unittest.TestCase):
    """A road with mapped utility poles along it (mappedpoles.road_points) guesses none of its own; the others keep
    theirs."""

    def test_a_road_with_mapped_poles_along_it_guesses_none(self):
        r = road("c", "tertiary", False)
        alone = [x for x in furniture.place([r], [], (0, 0, 256, 256)) if x[0] == furniture.G_POLE]
        self.assertGreater(len(alone), 0)
        along = np.array([[30., 50. + 4. + 6.], [70., 50. + 4. + 6.]])
        wires = []
        rows = furniture.place([r], [], (0, 0, 256, 256), wires=wires, mapped_poles=along)
        self.assertNotIn(furniture.G_POLE, [x[0] for x in rows])
        self.assertEqual(wires, [])

    def test_one_pole_or_poles_away_from_the_road_change_nothing(self):
        r = road("c", "tertiary", False)
        base = furniture.place([r], [], (0, 0, 256, 256))
        for pts in ([[30., 56.]], [[30., 50. + 4. + furniture.MAPPED_ALONG_M + 5.], [70., 80.]], np.empty((0, 2))):
            self.assertEqual(furniture.place([r], [], (0, 0, 256, 256), mapped_poles=np.array(pts)), base)

    def test_a_town_street_with_mapped_poles_is_lit_from_posts(self):
        r = road("d", "residential", True)
        rows = furniture.place([r], [], (0, 0, 256, 256), mapped_poles=np.array([[20., 58.], [60., 58.]]))
        groups = [x[0] for x in rows]
        self.assertNotIn(furniture.G_POLE, groups)
        self.assertIn(furniture.G_LAMP, groups)


class NordicJunctionTest(unittest.TestCase):
    """GitHub #1064: Norway's minor junctions had STOP signs; there, as in Sweden, a lower road gives way."""

    def test_norway_gives_way_instead_of_stop(self):
        import numpy as np
        from types import SimpleNamespace as NS
        main = NS(cls="primary", urban=True, width=7.0, oneway=False, dir=0)
        side = NS(cls="residential", urban=True, width=5.0, oneway=False, dir=0)
        arms = [("m1", main, np.array([1.0, 0.0]), (0.0, 0.0), True),
                ("m2", main, np.array([-1.0, 0.0]), (0.0, 0.0), False),
                ("s1", side, np.array([0.0, 1.0]), (0.0, 0.0), True)]
        us = furniture.junction_controls(arms, 0, country="US")
        no = furniture.junction_controls(arms, 0, country="NO")
        self.assertTrue(any(w == furniture.G_STOP for _a, w in us))
        self.assertEqual([(a[0], w) for a, w in no], [("s1", furniture.G_YIELD)])
        minors = [("a", side, np.array([1.0, 0.0]), (0.0, 0.0), True),
                  ("b", side, np.array([-1.0, 0.0]), (0.0, 0.0), False),
                  ("c", side, np.array([0.0, 1.0]), (0.0, 0.0), True)]
        self.assertEqual(furniture.junction_controls(minors, 0, country="NO"), [])     # (the right-hand rule)


class BelgianJunctionTest(unittest.TestCase):
    """Belgium: B1 or the right-hand rule, a B5 (stop) only where the map has one (MB 11 October 1976, art. 8.3)."""

    def arms(self, *classes):
        ways = ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0))
        return [(f"a{k}", roads.Spec(7.0, "paved", True, c, False), np.array(u), (0.0, 0.0), True, 80.0)
                for k, (c, u) in enumerate(zip(classes, ways))]

    def test_side_road_gives_way_and_equal_roads_have_no_sign(self):
        self.assertEqual([(a[0], w) for a, w in furniture.junction_controls(
            self.arms("tertiary", "tertiary", "residential"), 0, country="BE")], [("a2", furniture.G_YIELD)])
        self.assertEqual(furniture.junction_controls(self.arms(*["residential"] * 3), 0, country="BE"), [])

    def test_spain_has_the_same_rule(self):
        self.assertEqual([(a[0], w) for a, w in furniture.junction_controls(
            self.arms("tertiary", "tertiary", "residential"), 0, country="ES")], [("a2", furniture.G_YIELD)])
        self.assertEqual(furniture.junction_controls(self.arms(*["residential"] * 3), 0, country="ES"), [])
        got = furniture.junction_controls(self.arms(*["residential"] * 3), 0, country="ES",
                                          priority=np.array([[0.0, 8.0, 1.0]]))
        self.assertEqual([(a[0], w) for a, w in got], [("a2", furniture.G_STOP)])

    def test_a_stop_sign_is_the_maps(self):
        at = lambda stop: np.array([[0.0, 8.0, stop]])      # noqa: E731  (on the third arm)
        for classes in (("tertiary", "tertiary", "residential"), ("residential",) * 3):
            for stop, what in ((1.0, furniture.G_STOP), (0.0, furniture.G_YIELD)):
                got = furniture.junction_controls(self.arms(*classes), 0, country="BE", priority=at(stop))
                self.assertEqual([(a[0], w) for a, w in got], [("a2", what)])

    def test_roundabout_entries_can_be_left_out(self):
        two = roads.Spec(7.0, "paved", True, "tertiary", False)
        side = roads.Spec(6.0, "paved", True, "residential", False)
        rs = [("e", two, np.array([[0.0, 0.0, 0.0], [80.0, 0.0, 0.0]]), 0.0), ("w", two, np.array([[0.0, 0.0, 0.0], [-80.0, 0.0, 0.0]]), 0.0),
              ("s", side, np.array([[0.0, 0.0, 0.0], [0.0, -80.0, 0.0]]), 0.0)]
        for rings in (True, False):
            self.assertEqual([a[0] for a in furniture.give_way_arms(rs, None, "BE", None, rings=rings)], ["s"])
        import islands
        with mock.patch.object(islands, "ring_fids", lambda _r: {"e", "w"}):
            self.assertEqual([a[0] for a in furniture.give_way_arms(rs, None, "BE", None)], ["s"])
            self.assertEqual(furniture.give_way_arms(rs, None, "BE", None, rings=False), [])


class ArmJoinTest(unittest.TestCase):
    """GitHub #1062: a roundabout's entries ended 1-2.5 m off the ring's nodes: each a junction of one, no sign."""

    def test_a_lone_end_near_a_junction_joins_it(self):
        import numpy as np
        from types import SimpleNamespace as NS
        sp = NS(cls="trunk", oneway=False, dir=0, width=7.0, urban=False)
        roads = [("r1", sp, np.array([[-20.0, 0.0, 0.0], [0.0, 0.0, 0.0]]), None),
                 ("r2", sp, np.array([[0.0, 0.0, 0.0], [20.0, 5.0, 0.0]]), None),
                 ("ap", sp, np.array([[2.0, -1.5, 0.0], [2.0, -30.0, 0.0]]), None),       # (its end 2.5 m off)
                 ("far", sp, np.array([[60.0, 0.0, 0.0], [90.0, 0.0, 0.0]]), None)]
        j = furniture._arms(roads)
        sizes = sorted(len(v) for v in j.values())
        self.assertEqual(sizes[-1], 3)
        self.assertTrue(any({a[0] for a in v} == {"r1", "r2", "ap"} for v in j.values()))



class MappedStopUsTest(unittest.TestCase):
    """The US honors OpenStreetMap's mapped highway=stop / give_way nodes (furniture.mapped_priority_arms,
    the priority rows secrossings.nodes reads). The real-data fixtures of the two reported junctions, the props and
    the AI are in test_mapped_stops_us.py; these are the decision rules in isolation."""

    @staticmethod
    def arms(side="tertiary"):
        """A three-arm junction: a primary road through, one arm of cls (a second primary, so the class rule signs
        nothing there) and a one-way arm leaving it."""
        from types import SimpleNamespace as NS
        main = NS(cls="primary", urban=True, width=8.0, oneway=False, dir=0)
        s = NS(cls=side, urban=True, width=8.0, oneway=False, dir=0)
        return [("m1", main, np.array([1.0, 0.0]), (0.0, 0.0), True),
                ("m2", main, np.array([-1.0, 0.0]), (0.0, 0.0), False),
                ("s1", s, np.array([0.0, 1.0]), (0.0, 0.0), True)]

    STOP_NODE = np.array([[0.0, 10.0, 1.0]])       # a mapped highway=stop 10 m along the s1 arm
    YIELD_NODE = np.array([[0.0, 10.0, 0.0]])
    NO_SIGNALS = np.zeros((0, 2))                  # the map's signals, read: none here (None: guessed by class)

    def test_a_mapped_stop_stands_where_the_class_rule_signs_nothing(self):
        # tertiary meets primary: both major, no minor arm, so today's class rule stands no sign
        self.assertEqual(furniture.junction_controls(self.arms(), 0, signals=self.NO_SIGNALS, country="US"), [])
        got = [(a[0], w) for a, w in furniture.junction_controls(self.arms(), 0, signals=self.NO_SIGNALS,
                                                                 country="US", priority=self.STOP_NODE)]
        self.assertEqual(got, [("s1", furniture.G_STOP)])
        got = [(a[0], w) for a, w in furniture.junction_controls(self.arms(), 0, signals=self.NO_SIGNALS,
                                                                 country="US", priority=self.YIELD_NODE)]
        self.assertEqual(got, [("s1", furniture.G_YIELD)])

    def test_a_mapped_stop_is_us_only(self):
        for country in ("GB", "FR", "CA", "MX", "AU", "JP", "DE"):
            self.assertEqual(furniture.junction_controls(self.arms(), 0, signals=self.NO_SIGNALS, country=country,
                                                         priority=self.STOP_NODE), [], country)

    def test_a_mapped_stop_does_not_duplicate_a_class_rule_stop(self):
        arms = self.arms("residential")
        base = [(a[0], w) for a, w in furniture.junction_controls(arms, 0, signals=self.NO_SIGNALS, country="US")]
        self.assertEqual(base, [("s1", furniture.G_STOP)], "the class rule stops the minor arm")
        got = [(a[0], w) for a, w in furniture.junction_controls(arms, 0, signals=self.NO_SIGNALS, country="US",
                                                                 priority=self.STOP_NODE)]
        self.assertEqual(got, [("s1", furniture.G_STOP)], "one sign on the approach, not two")

    def test_a_mapped_signal_beats_a_mapped_stop(self):
        signals = np.array([[0.0, 5.0]])           # a mapped signal at the junction
        got = furniture.junction_controls(self.arms(), 0, signals=signals, country="US", priority=self.STOP_NODE)
        self.assertEqual({w for _a, w in got}, {furniture.G_SIGNAL})
        self.assertNotIn(furniture.G_STOP, [w for _a, w in got])

    def test_a_mapped_node_on_an_arm_leaving_gets_none(self):
        # a one-way arm whose traffic only leaves: a mapped node on it is not an approach
        from types import SimpleNamespace as NS
        main = NS(cls="primary", urban=True, width=8.0, oneway=False, dir=0)
        out = NS(cls="tertiary", urban=True, width=8.0, oneway=True, dir=1)
        arms = [("m1", main, np.array([1.0, 0.0]), (0.0, 0.0), True),
                ("m2", main, np.array([-1.0, 0.0]), (0.0, 0.0), False),
                ("o1", out, np.array([0.0, 1.0]), (0.0, 0.0), True)]     # dir +1 at its start: outbound
        self.assertEqual(furniture.junction_controls(arms, 0, signals=self.NO_SIGNALS, country="US",
                                                     priority=self.STOP_NODE), [])


class SplitJunctionStopTest(unittest.TestCase):
    """Avenida Barcelona x Esperanza Road (33.876534, -117.754520, Orange County CA): real OSM ways, fetched
    2026-12-16. Barcelona (way 13330885, residential, two-way) is split by the road tile at its second node N2
    (where Esperanza way 852581715, primary, one-way, crosses it) into an 11 m link to its south end N1 and the
    63 m piece north; Esperanza ways 405532018 / 405532028 also meet N1 (the one-way pair's other carriageway)."""

    N1 = (33.876325, -117.754435)       # Barcelona's south end: Esperanza 405532018 / 405532028
    N2 = (33.876422, -117.754474)       # Barcelona's second node: Esperanza 852581715 crosses it
    N3 = (33.876499, -117.754504)
    N4 = (33.876510, -117.754508)
    GRA = (33.876962, -117.754677)      # Avenida Granada, Barcelona's next junction north
    ESP_A = (33.876173, -117.754997)    # 405532018's far end
    ESP_B = (33.877343, -117.750815)    # 405532028's far end
    ESP_C = (33.877609, -117.750096)    # 852581715's far end (its one-way runs through N2)
    ESP_D = (33.865992, -117.777447)    # 852581715's other far end

    def roads(self):
        fr = geodesy.EnuFrame(self.N2[0], self.N2[1], 0.0)
        enu = lambda pts: np.array([fr.geodetic_to_enu(la, lo, 0.0) for la, lo in pts])     # noqa: E731
        esp = lambda d: roads.Spec(10.0, "paved", True, "primary", True, 2.5, d)            # noqa: E731
        bar = roads.Spec(6.0, "paved", True, "residential", False)
        return [("esp405532018", esp(1), enu([self.ESP_A, self.N1]), 0.0),
                ("esp405532028", esp(1), enu([self.N1, self.ESP_B]), 0.0),
                ("esp852581715a", esp(1), enu([self.ESP_C, self.N2]), 0.0),
                ("esp852581715b", esp(1), enu([self.N2, self.ESP_D]), 0.0),
                ("bcnLink", bar, enu([self.N1, self.N2]), 0.0),          # the 11 m piece
                ("bcnNorth", bar, enu([self.N2, self.N3, self.N4, self.GRA]), 0.0)]

    def stops(self, rs):
        rows = furniture.junction_props(rs, (-250.0, -250.0, 250.0, 250.0), signals=np.zeros((0, 2)))
        return [r for r in rows if r[0] == furniture.G_STOP]

    @staticmethod
    def same_approach(a, b):
        """Two stop rows for one approach: near-identical spot (<= 2 m) AND facing the same way (<= 5 deg)."""
        return (abs(a[1] - b[1]) <= 2.0 and abs(a[2] - b[2]) <= 2.0
                and abs((a[4] - b[4] + 180.0) % 360.0 - 180.0) <= 5.0)

    def test_one_stop_sign_for_the_split_approach(self):
        got = self.stops(self.roads())
        self.assertEqual(len(got), 1, got)

    def test_no_two_stop_signs_share_one_approach(self):
        got = self.stops(self.roads())
        for i, a in enumerate(got):
            for b in got[i + 1:]:
                self.assertFalse(self.same_approach(a, b), (a, b))

    def test_an_all_way_keeps_one_sign_per_approach(self):
        # (a, b, c, h): the all-way coin flip's key hashes to a signed four-way
        rs = [self.arm(fid, dx, dy) for fid, (dx, dy) in zip(("a", "b", "c", "h"), [(1, 0), (-1, 0), (0, 1), (0, -1)])]
        got = [r for r in furniture.junction_props(rs, (0, 0, 256, 256)) if r[0] == furniture.G_STOP]
        self.assertEqual(len(got), 4, got)
        for i, a in enumerate(got):
            for b in got[i + 1:]:
                self.assertFalse(self.same_approach(a, b), (a, b))

    def test_a_long_minor_approach_still_stops(self):
        # two long primary arms and one long residential arm
        rs = [self.arm("e", 1, 0, cls="primary"), self.arm("w", -1, 0, cls="primary"), self.arm("s", 0, -1)]
        self.assertEqual(len(self.stops(rs)), 1, self.stops(rs))

    def test_a_short_minor_stub_that_dead_ends_still_stops(self):
        # a short minor arm whose far end is no junction
        rs = [self.arm("e", 1, 0, cls="primary"), self.arm("w", -1, 0, cls="primary"),
              ("stub", roads.Spec(6.0, "paved", True, "residential", False),
               np.array([(100.0, 100.0, 0.0), (100.0, 90.0, 0.0)]), 0.0)]
        self.assertEqual(len(self.stops(rs)), 1, self.stops(rs))

    def test_a_driveway_at_the_short_link_keeps_the_side_streets_one_sign(self):
        # a residential side street off an undivided primary road, a service driveway joining it 10 m in
        rs = self.driveway_roads("residential")
        self.assertEqual(len(self.stops(rs)), 1, self.stops(rs))

    def test_an_unclassified_road_at_the_short_link_keeps_the_side_streets_one_sign(self):
        # a residential side street off an undivided primary road, an unclassified road joining it 10 m in
        rs = self.unclassified_roads()
        self.assertEqual(len(self.stops(rs)), 1, self.stops(rs))

    def test_a_tertiary_side_street_keeps_its_sign_with_priority_stops(self):
        # (with BNE_PRIORITY_STOPS on: a tertiary side street off an undivided primary road, a service driveway 10 m in)
        rs = self.driveway_roads("tertiary")
        with mock.patch.object(furniture, "PRIORITY_STOPS", True):
            self.assertEqual(len(self.stops(rs)), 1, self.stops(rs))

    def test_the_split_approach_stays_one_sign_with_priority_stops(self):
        # (the Barcelona split with BNE_PRIORITY_STOPS on)
        with mock.patch.object(furniture, "PRIORITY_STOPS", True):
            got = self.stops(self.roads())
        self.assertEqual(len(got), 1, got)

    def test_a_class_change_at_the_short_link_keeps_the_side_streets_one_sign(self):
        # a residential side street off an undivided primary road, 10 m in meeting only its own tertiary continuation
        rs = self.continuation_roads()
        self.assertEqual(len(self.stops(rs)), 1, self.stops(rs))

    @staticmethod
    def continuation_roads():
        """An undivided primary road E-W and a residential side street leaving it south; 10 m in a tertiary
        continuation begins (a two-arm class change)."""
        prim = roads.Spec(10.0, "paved", True, "primary", False)
        side = roads.Spec(6.0, "paved", True, "residential", False)
        cont = roads.Spec(6.0, "paved", True, "tertiary", False)
        return [("mainW", prim, np.array([(-100.0, 0.0, 0.0), (0.0, 0.0, 0.0)]), 0.0),
                ("mainE", prim, np.array([(0.0, 0.0, 0.0), (100.0, 0.0, 0.0)]), 0.0),
                ("sideMouth", side, np.array([(0.0, 0.0, 0.0), (0.0, -10.0, 0.0)]), 0.0),
                ("sideSouth", cont, np.array([(0.0, -10.0, 0.0), (0.0, -80.0, 0.0)]), 0.0)]

    @staticmethod
    def driveway_roads(side_cls):
        """An undivided primary road E-W, a side street of side_cls leaving it south, a service driveway joining
        the side street 10 m in."""
        prim = roads.Spec(10.0, "paved", True, "primary", False)
        side = roads.Spec(6.0, "paved", True, side_cls, False)
        svc = roads.Spec(4.0, "paved", True, "service", False)
        return [("mainW", prim, np.array([(-100.0, 0.0, 0.0), (0.0, 0.0, 0.0)]), 0.0),
                ("mainE", prim, np.array([(0.0, 0.0, 0.0), (100.0, 0.0, 0.0)]), 0.0),
                ("sideMouth", side, np.array([(0.0, 0.0, 0.0), (0.0, -10.0, 0.0)]), 0.0),
                ("sideSouth", side, np.array([(0.0, -10.0, 0.0), (0.0, -80.0, 0.0)]), 0.0),
                ("driveway", svc, np.array([(0.0, -10.0, 0.0), (30.0, -10.0, 0.0)]), 0.0)]

    @staticmethod
    def unclassified_roads():
        """An undivided primary road E-W, a residential side street leaving it south, an unclassified road joining
        the side street 10 m in."""
        prim = roads.Spec(10.0, "paved", True, "primary", False)
        side = roads.Spec(6.0, "paved", True, "residential", False)
        unc = roads.Spec(6.0, "paved", True, "unclassified", False)
        return [("mainW", prim, np.array([(-100.0, 0.0, 0.0), (0.0, 0.0, 0.0)]), 0.0),
                ("mainE", prim, np.array([(0.0, 0.0, 0.0), (100.0, 0.0, 0.0)]), 0.0),
                ("sideMouth", side, np.array([(0.0, 0.0, 0.0), (0.0, -10.0, 0.0)]), 0.0),
                ("sideSouth", side, np.array([(0.0, -10.0, 0.0), (0.0, -80.0, 0.0)]), 0.0),
                ("unc", unc, np.array([(0.0, -10.0, 0.0), (30.0, -10.0, 0.0)]), 0.0)]

    @staticmethod
    def arm(fid, dx, dy, cls="residential"):
        pts = np.array([(100.0, 100.0, 0.0), (100.0 + dx * 80, 100.0 + dy * 80, 0.0)])
        return (fid, roads.Spec(10.0, "paved", True, cls, False), pts, 0.0)
