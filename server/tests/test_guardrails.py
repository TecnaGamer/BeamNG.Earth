"""Mapped guardrail geometry, stock Italy model rows, and Overture tag filtering."""
import json
import os
import sys
import unittest
import unittest.mock
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import geodesy
import guardrails
import mapgeom
import roads
import roadmesh


class FakeFeatures:
    def __init__(self, attrs):
        self.attrs = attrs


class GuardrailTagTest(unittest.TestCase):
    def test_normalized_overture_guardrail(self):
        f = FakeFeatures({"class": np.array(["guard_rail"]), "subtype": np.array(["barrier"])})
        self.assertTrue(guardrails._is_guardrail(f, 0))

    def test_osm_tag_fallback(self):
        f = FakeFeatures({"class": np.array(["barrier"]), "subtype": np.array(["barrier"]),
                          "tags": np.array([json.dumps({"barrier": "guard_rail"})])})
        self.assertTrue(guardrails._is_guardrail(f, 0))

    def test_other_barriers_are_not_guardrails(self):
        f = FakeFeatures({"class": np.array(["fence"]), "subtype": np.array(["barrier"]),
                          "tags": np.array([json.dumps({"barrier": "fence"})])})
        self.assertFalse(guardrails._is_guardrail(f, 0))

    def test_jersey_and_cable_barriers_are_kinds(self):
        for cls, tag in (("jersey_barrier", None), ("barrier", "jersey_barrier"), ("cable_barrier", None)):
            tags = {"barrier": tag} if tag else {}
            f = FakeFeatures({"class": np.array([cls]), "subtype": np.array(["barrier"]),
                              "tags": np.array([json.dumps(tags)])})
            self.assertEqual(guardrails._barrier_kind(f, 0), tag or cls)
            self.assertFalse(guardrails._is_guardrail(f, 0))

    def test_a_concrete_guard_rail_is_a_jersey_barrier(self):
        # I-81 at Bristol VA: barrier=guard_rail + material=concrete + two_sided=yes down the median,
        # a concrete wall in the street photos
        for cls in ("guard_rail", "barrier"):
            for mat in ("concrete", "Concrete", "reinforced_concrete"):
                f = FakeFeatures({"class": np.array([cls]), "subtype": np.array(["barrier"]),
                                  "tags": np.array([json.dumps({"barrier": "guard_rail", "material": mat,
                                                                "two_sided": "yes"})])})
                self.assertEqual(guardrails._barrier_kind(f, 0), "jersey_barrier", (cls, mat))
                self.assertFalse(guardrails._is_guardrail(f, 0))
        for mat in ("steel", "metal", "wood", ""):
            f = FakeFeatures({"class": np.array(["guard_rail"]), "subtype": np.array(["barrier"]),
                              "tags": np.array([json.dumps({"barrier": "guard_rail", "material": mat})])})
            self.assertEqual(guardrails._barrier_kind(f, 0), "guard_rail", mat)

    def test_invalid_tags_are_ignored(self):
        f = FakeFeatures({"class": np.array(["barrier"]), "subtype": np.array(["barrier"]),
                          "tags": np.array(["not json"])})
        self.assertFalse(guardrails._is_guardrail(f, 0))

    def test_non_object_json_tags_are_ignored(self):
        # Overture source_tags is optional; malformed / non-object JSON must not abort
        # guardrail generation for the whole road tile.
        for raw in ('null', '[]', '42', '"text"'):
            with self.subTest(raw=raw):
                f = FakeFeatures({"class": np.array(["barrier"]), "subtype": np.array(["barrier"]),
                                  "tags": np.array([raw])})
                self.assertFalse(guardrails._is_guardrail(f, 0))


class GuardrailStockAssetTest(unittest.TestCase):
    def test_stock_italy_guardrail_model_is_registered_as_forest_type(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(root, "mod", "beamng_earth", "lua", "ge", "extensions",
                            "beamngEarth", "trees.lua")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        self.assertIn("M.CATALOG.guardrail", source)
        self.assertIn("/art/shapes/objects/italy_guardrails_basic", source)
        self.assertIn("/art/shapes/objects/italy_guardrails_basic_end_cw", source)
        self.assertIn("/art/shapes/objects/italy_guardrails_basic_end_ccw", source)
        self.assertNotIn("M.NO_COLLIDE.guardrail = true", source)
        self.assertIn("M.GROUP_MAX_M.guardrail = 4000", source)
        # (its basis: one reused vec3, column by column; a road geotile's turned by its placement)
        self.assertIn("itemVec:set(vx, vy, vz); m:setColumn(c, itemVec)", source)
        self.assertIn("rules.barrier, rules.farOnly, rules.known = M.isBarrier(g)", source)
        # the median barriers' and mapped jersey / cable barriers' groups (guardrails.GROUPS)
        for g in guardrails.GROUPS:
            if not g.startswith("se_"):     # (a table's, test_sesigns)
                self.assertIn("M.CATALOG." + g + " = ", source)
        self.assertIn("/art/shapes/objects/jerseybarrier_3m", source)
        self.assertTrue(os.path.isfile(os.path.join(root, "mod", "beamng_earth", "levels", "beamng_earth", "art", "shapes",
                                                    "beamngEarth", "bne_cable_barrier.dae")))
        self.assertIn("elseif not rowCap or t.n <= rowCap then", source)


class GuardrailForestTest(unittest.TestCase):
    def setUp(self):
        self.frame = geodesy.EnuFrame(39.2834, -76.5934, 0.0)

    def features(self, cls, tags=None, xy=None):
        xy = np.array(xy if xy is not None else [[10.0, 50.0], [90.0, 50.0]], np.float64)
        lat, lon, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], np.zeros(2))
        attrs = {"subtype": np.array(["barrier"]), "class": np.array([cls])}
        if tags is not None:
            attrs["tags"] = np.array([json.dumps(tags)])
        return mapgeom.Features(
            layer="infrastructure",
            ids=np.array(["guard-1"]),
            kind=np.array([mapgeom.LINE], np.uint8),
            part_off=np.array([0, 1], np.int64),
            ring_off=np.array([0, 1], np.int64),
            coord_off=np.array([0, 2], np.int64),
            lonlat=np.column_stack((lon, lat)),
            attrs=attrs,
        )

    def test_mapped_jersey_and_cable_rows(self):
        flat = lambda la, lo: np.zeros_like(np.asarray(la, np.float64))
        box = (0.0, 0.0, 256.0, 256.0)
        for cls, group in (("jersey_barrier", guardrails.G_JERSEY), ("cable_barrier", guardrails.G_CABLE)):
            feats = self.features(cls, tags={"two_sided": "yes"})
            rows = guardrails.forest_rows(self.frame, lambda key: feats, box, flat)
            self.assertGreater(len(rows), 20)
            self.assertEqual({int(r[0]) for r in rows}, {group})     # no caps, no reverse-facing twin
            r = rows[0]
            c0, c1, c2 = np.array(r[8:11]), np.array(r[11:14]), np.array(r[14:17])
            self.assertAlmostEqual(float(np.dot(np.cross(c0, c1), c2)), 1.0, places=6)
            along = c1 if group == guardrails.G_JERSEY else c0         # (the jersey model runs along its y)
            self.assertAlmostEqual(abs(float(along[0])), 1.0, places=6)
            self.assertAlmostEqual(r[6], guardrails.HEIGHTS[group])

    def test_a_concrete_guard_rail_draws_jersey_rows(self):
        # (the median's concrete wall, not Italy's steel rail)
        feats = self.features("guard_rail", tags={"barrier": "guard_rail", "material": "concrete", "two_sided": "yes"})
        flat = lambda la, lo: np.zeros_like(np.asarray(la, np.float64))
        rows = guardrails.forest_rows(self.frame, lambda key: feats, (0.0, 0.0, 256.0, 256.0), flat)
        self.assertGreater(len(rows), 20)
        self.assertEqual({int(r[0]) for r in rows}, {guardrails.G_JERSEY})

    def test_two_sided_osm_tag(self):
        feats = self.features("guard_rail", tags={"two_sided": "yes"})
        self.assertTrue(guardrails._is_two_sided(feats, 0))
        for value in ("no", "false", ""):
            one = self.features("guard_rail", tags={"two_sided": value})
            self.assertFalse(guardrails._is_two_sided(one, 0))

    def test_stock_guardrail_rows_are_exported_in_road_tile_json(self):
        rows = [[0, 300.0, 600.0, 12.0, 0.0, 0.0, 0.9, 0.0]]
        with __import__("tempfile").TemporaryDirectory() as tmp:
            path, count = roads.write_tile(tmp, "vfs", 7, 1, 2, [], guardrail_rows=rows)
            with open(os.path.join(tmp, "roads_7_1_2.json"), encoding="utf-8") as f:
                data = json.load(f)
        self.assertEqual(count, 0)
        self.assertEqual(path, "vfs/roads_7_1_2.json")
        self.assertEqual(data["guardrails"], {"items": rows, "groups": list(guardrails.GROUPS)})
        self.assertEqual(list(guardrails.GROUPS[:10]), ["guardrail", "guardrail_start", "guardrail_end", "guardrail_back",
                                                        "guardrail_back_start", "guardrail_back_end", "jersey",
                                                        "jersey_end", "cable", "kantstolpe"])
        self.assertNotIn("guardrail", roads.shape_files(7, 1, 2))

    def test_stock_guardrail_rows_follow_ground_and_have_full_orientation(self):
        feats = self.features("guard_rail", xy=[[10.0, 50.0], [90.0, 50.0]])
        rows = guardrails.forest_rows(self.frame, lambda _key: feats, (0.0, 0.0, 100.0, 100.0),
                                      lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64))
        self.assertTrue(rows)
        for row in rows:
            self.assertIn(row[0], (0, 1, 2))
            self.assertAlmostEqual(row[3], 12.0, delta=0.05)
            self.assertAlmostEqual(row[4], 0.0, delta=0.1)
            self.assertEqual(row[6], guardrails.MODULE_HEIGHT_M)
            self.assertGreaterEqual(row[7], 0.0)
            self.assertLess(row[7], 1.0)
            self.assertEqual(len(row), 17)
            np.testing.assert_allclose(row[8:17], [1,0,0, 0,1,0, 0,0,1], atol=1e-3)
        groups = [row[0] for row in rows]
        self.assertIn(1, groups)
        self.assertIn(2, groups)
        centres = [row[1] for row in rows if row[0] == 0]
        self.assertGreaterEqual(len(centres), 2)
        for a, b in zip(centres, centres[1:]):
            self.assertAlmostEqual(b - a, guardrails.MODULE_STEP_M, places=4)

    def test_two_sided_guardrails_create_reversed_instances(self):
        feats = self.features("guard_rail", tags={"two_sided": "yes"},
                              xy=[[10.0, 50.0], [90.0, 50.0]])
        rows = guardrails.forest_rows(self.frame, lambda _key: feats, (0.0, 0.0, 100.0, 100.0),
                                      lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64))
        groups = [row[0] for row in rows]
        self.assertEqual(groups.count(0), groups.count(3))
        self.assertEqual(groups.count(1), groups.count(4))
        self.assertEqual(groups.count(2), groups.count(5))
        one = next(row for row in rows if row[0] == 0)
        back = next(row for row in rows if row[0] == 3)
        # The two models must be parallel, separated, and face away from the centre gap.
        np.testing.assert_allclose(back[8:14], [-v for v in one[8:14]], atol=1e-4)
        np.testing.assert_allclose(back[14:17], one[14:17], atol=1e-4)
        self.assertAlmostEqual(abs(one[2] - back[2]), guardrails.TWO_SIDED_SPACING_M, places=3)
        self.assertAlmostEqual(0.5 * (one[2] + back[2]), 50.0, places=2)
        self.assertLess((one[2] - 50.0) * one[12], 0.0)
        self.assertLess((back[2] - 50.0) * back[12], 0.0)

    def test_guardrails_pitch_to_the_ground_grade(self):
        feats = self.features("guard_rail", xy=[[10.0, 50.0], [90.0, 50.0]])
        # A stable east-west grade; longitude is nearly proportional to east distance here.
        elev = lambda lat, lon: 12.0 + (np.asarray(lon) + 76.5934) * 8600.0
        rows = guardrails.forest_rows(self.frame, lambda _key: feats, (0.0, 0.0, 100.0, 100.0), elev)
        segment = next(row for row in rows if row[0] == 0)
        self.assertGreater(segment[10], 0.0)
        self.assertLess(segment[10], 0.5)


    def deck_fixture(self):
        deck = {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20,
                "deck": True, "fixed": True, "fid": "bridge",
                "n": [[0.0, 0.0, 20.0], [100.0, 0.0, 20.0]]}
        decks = [{"n": deck["n"], "w": deck["w"]}]
        return decks, roadmesh.parapet_runs([deck])

    BOX = (0.0, -20.0, 200.0, 20.0)

    def rows_for(self, xy, ground, decks, parapets=(), tags=None, bridge_rails=False,
                 supported_decks_out=None, roads=()):
        f = self.features("guard_rail", tags=tags, xy=xy)
        return guardrails.forest_rows(self.frame, lambda _k: f, self.BOX,
                                      lambda lat, lon: np.full(np.shape(lat), float(ground), np.float64),
                                      decks=decks, parapets=parapets, bridge_rails=bridge_rails,
                                      supported_decks_out=supported_decks_out, roads=roads)

    def test_mapped_rails_on_the_deck_edge_are_dropped(self):
        decks, parapets = self.deck_fixture()
        for line_y in (3.5, 4.5, 5.4):        # road edge at 4 m: from 1 m inside it to 1.5 m outside it
            with self.subTest(y=line_y):
                self.assertEqual(self.rows_for([[10.0, line_y], [90.0, line_y]], 20.0, decks, parapets), [])

    def oneway(self, x0, x1, y=0.0, z=20.0, direction=1, width=13.1):
        """(fid, spec, xy, z, lon) of a one-way two-lane ramp along x: driving lanes from -3.9 to 5.7 m (left positive)."""
        spec = roads.Spec(width, "paved", False, "motorway", True, 0.0, direction, lanes=2, link=True)
        return ("ramp", spec, np.array([[x0, y], [x1, y]]), np.array([z, z]), None)

    def jersey(self, y, parts, ground=20.0, on_ground=(), drawn=None, walls=True):
        f = self.features("jersey_barrier", xy=[[2.0, y], [98.0, y]])
        decks = guardrails.deck_lines(parts, drawn)
        chunks = [{"m": "road_asphalt_2lane", "w": d["w"], "tl": 11.0, "p": 20, "deck": True, "fixed": True, "fid": "b",
                   "n": d["drawn"].tolist()} for d in decks]
        return guardrails.forest_rows(
            self.frame, lambda _k: f, self.BOX, lambda lat, lon: np.full(np.shape(lat), ground, np.float64),
            decks=decks, parapets=roadmesh.parapet_runs(chunks) if chunks and walls else (),
            roads=[(q[0], q[1], np.column_stack((q[2], q[3]))) for q in on_ground])

    @staticmethod
    def deepest(rows, lines):
        """Deepest m of a row's line inside the lanes (-3.9 to 5.7 m, along x) of lines [(x0, x1, y)]. Not the code
        under test."""
        return max((min(r[2] - y + 3.9, 5.7 - (r[2] - y)) for r in rows for x0, x1, y in lines
                    if r[1] + 1.4 > x0 and r[1] - 1.4 < x1), default=-9.0)

    def test_no_side_barrier_in_the_lanes_where_a_deck_meets_the_road(self):
        """A jersey barrier mapped 2.6 m inside a one-way ramp's edge, off a bridge on to the ground: the module half on
        the deck and half on the road was in the lanes of neither for the final check (laneclear) and stood in the left
        lane. It goes to the edge, as the ground's do; the deck's are the parapet's."""
        deck, road = self.oneway(0.0, 50.0), self.oneway(50.0, 100.0)
        rows = self.jersey(3.9, [deck], on_ground=[road])
        seam = [r for r in rows if abs(r[1] - 50.0) < 1.4]
        self.assertTrue(seam)
        for r in rows:
            self.assertGreater(r[2], 6.5)
        self.assertLess(self.deepest(rows, [(0.0, 100.0, 0.0)]), 0.0)
        self.assertEqual([r for r in rows if r[1] < 48.0], [])
        self.assertGreater(len([r for r in rows if r[1] > 52.0]), 10)

    def test_a_barrier_between_two_directions_stays(self):
        """Two one-way decks (and roads) whose lanes overlap a little, traffic opposite: the barrier between them is
        real. Between two that go the same way it stays too: it is in the gap's middle already (_to_gap)."""
        for direction in (-1, 1):
            a, b = self.oneway(0.0, 100.0), self.oneway(0.0, 100.0, y=9.4, direction=direction)
            for on, parts, ground in (("ground", [], [a, b]), ("deck", [a, b], [])):
                with self.subTest(direction=direction, on=on):
                    self.assertEqual({round(r[2], 2) for r in self.jersey(4.7, parts, on_ground=ground)}, {4.7})

    def full(self, rows, x0=5.0, x1=95.0):
        """Whether rows' 3 m modules leave no gap from x0 to x1."""
        xs = sorted(r[1] for r in rows)
        return bool(xs) and xs[0] <= x0 and xs[-1] >= x1 and max(np.diff(xs)) < 3.0

    def test_a_rail_beside_a_narrow_oneway_road_stays(self):
        """1.4 m from the line of a 4 m one-way road, on its paved edge: on the ground a mapped side rail is never left
        out for the lanes."""
        spec = roads.Spec(4.0, "paved", False, "tertiary", True, 0.0, 1, lanes=1)
        line = np.array([[0.0, 0.0, 20.0], [100.0, 0.0, 20.0]])
        for y in (1.4, -1.4):
            rows = self.rows_for([[2.0, y], [98.0, y]], 20.0, [], roads=[("r", spec, line)])
            self.assertTrue(self.full(rows))
            for r in rows:
                self.assertAlmostEqual(r[2], y, delta=0.01)

    def test_a_bridge_tagged_rail_goes_on_past_the_decks_end(self):
        """A guard rail tagged layer=1 or bridge=yes, 1.4 m inside a one-way road's edge, off the bridge on to the
        ground: it joins the ground's line over JOIN_LENGTH_M, in one line and without a gap."""
        spec = roads.Spec(9.6, "paved", False, "trunk", True, 0.0, 1, lanes=2)
        deck = {"m": "road_asphalt_2lane", "w": 9.6, "tl": 11.0, "p": 20, "deck": True, "fixed": True, "fid": "b",
                "n": [[0.0, 0.0, 20.0], [40.0, 0.0, 20.0]]}
        decks = guardrails.deck_lines([("b", spec, np.array([[0.0, 0.0], [40.0, 0.0]]), np.array([20.0, 20.0]), None)])
        road = ("r", spec, np.array([[40.0, 0.0, 20.0], [100.0, 0.0, 20.0]]))
        for tags in ({"layer": "1"}, {"bridge": "yes"}):
            with self.subTest(tags=tags):
                rows = self.rows_for([[2.0, 3.4], [98.0, 3.4]], 20.0, decks, roadmesh.parapet_runs([deck]), tags=tags,
                                     roads=[road])
                self.assertTrue(self.full([r for r in rows if r[1] > 38.0], 41.0))
                past = [r[2] for r in rows if 39.0 < r[1] < 60.0]
                self.assertLess(max(past) - min(past), 0.1)

    def test_a_barrier_between_directions_stays_at_a_joint_of_bridge_ways(self):
        """Two opposite carriageways on bridges, each mapped as two ways that meet at x = 50: at the joint the next way
        of the same carriageway is no other deck, and the barrier has no gap there."""
        parts = [(f"{n}{x0}", *self.oneway(x0, x0 + 50.0, y=y, direction=d, width=13.4)[1:])
                 for n, y, d in (("a", 0.0, 1), ("b", 9.0, -1)) for x0 in (0.0, 50.0)]
        for y in (4.5, 4.3, 4.0):
            with self.subTest(y=y):
                self.assertTrue(self.full(self.jersey(y, parts)))

    def test_a_barrier_between_directions_stays_beside_a_road_on_the_ground(self):
        """One carriageway on a bridge, the opposite one beside it on the ground: the barrier between them stays."""
        deck = self.oneway(0.0, 100.0)
        for apart, y in ((9.4, 4.7), (10.0, 5.0), (11.5, 5.0)):
            with self.subTest(apart=apart):
                rows = self.jersey(y, [deck], on_ground=[self.oneway(0.0, 100.0, y=apart, direction=-1)])
                self.assertTrue(self.full(rows))

    def test_a_deck_edge_against_a_two_way_road_keeps_its_barrier(self):
        """A one-way bridge with a two-way road on the ground against its edge has no parapet there: the mapped barrier
        goes to that edge, and is not left out."""
        spec = roads.Spec(10.0, "paved", False, "primary", False, 0.0, 0, lanes=2)
        road = ("r", spec, np.array([[0.0, 12.0], [100.0, 12.0]]), np.array([20.0, 20.0]), None)
        rows = self.jersey(4.9, [self.oneway(0.0, 100.0)], on_ground=[road], walls=False)
        self.assertTrue(self.full(rows))
        for r in rows:
            self.assertAlmostEqual(r[2], 6.55, delta=0.05)

    def test_two_barriers_side_by_side_out_of_the_lanes_both_stay(self):
        """Two barriers 1.2 m apart round the centre line of a two-way bridge, on a slant so that no coordinate is a
        round number: none is in a one-way road's lanes, none moves, and neither loses a piece for the other."""
        spec = roads.Spec(12.0, "paved", False, "primary", False, 0.0, 0, lanes=4)
        deck = ("b", spec, np.array([[0.0, 0.0], [100.0, 0.0]]), np.array([20.0, 20.0]), None)
        ends = [[[2.0, 2.6], [98.0, -1.4]], [[2.0, 1.4], [98.0, -2.6]]]
        lat, lon, _ = self.frame.enu_to_geodetic(*np.array(ends).reshape(4, 2).T, np.zeros(4))
        both = mapgeom.Features(
            layer="infrastructure", ids=np.array(["guard-1", "guard-2"]),
            kind=np.array([mapgeom.LINE] * 2, np.uint8), part_off=np.array([0, 1, 2], np.int64),
            ring_off=np.array([0, 1, 2], np.int64), coord_off=np.array([0, 2, 4], np.int64),
            lonlat=np.column_stack((lon, lat)),
            attrs={"subtype": np.array(["barrier"] * 2), "class": np.array(["guard_rail"] * 2)})

        def rows(f):
            return guardrails.forest_rows(self.frame, lambda _k: f, self.BOX,
                                          lambda la, lo: np.full(np.shape(la), 20.0, np.float64),
                                          decks=guardrails.deck_lines([deck]))
        alone = [len(rows(self.features("guard_rail", xy=xy))) for xy in ends]
        self.assertGreater(min(alone), 25)
        self.assertEqual(len(rows(both)), sum(alone))

    def test_a_deck_barrier_stays_where_no_parapet_is_known(self):
        """The bridge's own rail is what a barrier in the lanes is left out for: without it, and with nothing against
        the edge, the barrier stays where it is mapped."""
        for walls, stays in ((True, False), (False, True)):
            with self.subTest(walls=walls):
                rows = self.jersey(3.9, [self.oneway(0.0, 100.0)], walls=walls)
                self.assertEqual(self.full(rows), stays)
                self.assertEqual(bool(rows), stays)

    def test_a_barrier_beside_a_deck_as_it_is_drawn_stays(self):
        """A deck drawn 3 m to the side of its mapped line (roads.deck_shift_fn): the barrier 3.6 m from the mapped line
        is 6.6 m from the drawn one, on its edge, so it is in no lane. Drawn where it is mapped, it is."""
        deck = self.oneway(0.0, 100.0)
        moved = self.jersey(3.6, [deck], drawn=lambda _f, pts: np.full(len(pts), -3.0))
        self.assertTrue(moved)
        for r in moved:
            self.assertAlmostEqual(r[2], 3.6, delta=0.01)
        self.assertEqual(self.jersey(3.6, [deck]), [])

    def test_a_deck_edge_against_a_road_keeps_one_barrier(self):
        """A road on the ground against a deck's edge, the same way: no room for a parapet there, so a barrier mapped in
        the deck's lanes moves to that edge instead of going; of two mapped side by side one does."""
        a, b = self.oneway(0.0, 100.0), self.oneway(0.0, 100.0, y=13.6)
        rows = self.jersey(4.5, [a], on_ground=[b], walls=False)
        self.assertGreater(len(rows), 25)
        for r in rows:
            self.assertAlmostEqual(r[2], 6.55, delta=0.05)
        both = self.ways([[[2.0, 4.5], [98.0, 4.5]], [[2.0, 3.0], [98.0, 3.0]]])
        rows2 = guardrails.forest_rows(self.frame, lambda _k: both, self.BOX,
                                       lambda lat, lon: np.full(np.shape(lat), 20.0), decks=guardrails.deck_lines([a]),
                                       roads=[(b[0], b[1], np.column_stack((b[2], b[3])))])
        self.assertEqual(len(rows2), len(rows))

    def test_explicit_bridge_centre_rail_stays_at_deck_height(self):
        decks, parapets = self.deck_fixture()
        for tags in ({"bridge": "yes"}, {"bridge": "yes", "two_sided": "yes"}):
            with self.subTest(tags=tags):
                rows = self.rows_for([[10.0, 0.0], [90.0, 0.0]], 12.0, decks, parapets, tags=tags)
                self.assertTrue(rows, "an explicitly mapped bridge-level rail must be drawn")
                for row in rows:
                    self.assertAlmostEqual(row[3], 20.0, delta=0.05)

    def test_untagged_centre_rail_stays_at_deck_height(self):
        decks, parapets = self.deck_fixture()
        rows = self.rows_for([[10.0, 0.0], [90.0, 0.0]], 12.0, decks, parapets)
        self.assertTrue(rows)
        for row in rows:
            self.assertAlmostEqual(row[2], 0.0, delta=0.05)
            self.assertAlmostEqual(row[3], 20.0, delta=0.05)

    def test_guardrail_crossing_under_bridge_is_not_lifted_onto_deck(self):
        decks, parapets = self.deck_fixture()
        # This lower road crosses the bridge at right angles. A point-only deck lookup used
        # to mistake the module at the crossing for a centre rail on the bridge.
        under = [self.road([[50.0, -40.0], [50.0, 40.0]], width=8.0)]
        rows = self.rows_for([[50.0, -15.0], [50.0, 15.0]], 12.0, decks, parapets, roads=under)
        self.assertTrue(rows)
        for row in rows:
            self.assertAlmostEqual(row[3], 12.0, delta=0.05)
            self.assertAlmostEqual(row[1], 50.0, delta=0.2)

    def test_a_fender_across_the_deck_leaves_the_lane(self):
        """A rail that cuts across a deck and follows no carriageway leaves the lanes.
        The parts outside the deck stay, at ground height. A rail that follows a road under the deck does not."""
        decks, parapets = self.deck_fixture()
        rows = self.rows_for([[50.0, -15.0], [50.0, 15.0]], 12.0, decks, parapets)
        self.assertTrue(rows)
        for row in rows:
            self.assertAlmostEqual(row[3], 12.0, delta=0.05)
            self.assertGreater(abs(row[2]), 4.0)
        self.assertTrue(any(abs(row[2]) > 8.0 for row in rows))

    def test_explicit_bridge_median_between_two_decks_stays_at_deck_height(self):
        decks = [{"n": [[0.0, -6.0, 20.0], [100.0, -6.0, 20.0]], "w": 8.0},
                 {"n": [[0.0, 6.0, 20.0], [100.0, 6.0, 20.0]], "w": 8.0}]
        # An explicit bridge-level tag disambiguates the median from a lower road under both decks.
        rows = self.rows_for([[10.0, 0.0], [90.0, 0.0]], 12.0, decks, tags={"bridge": "yes"})
        self.assertTrue(rows)
        for row in rows:
            self.assertAlmostEqual(row[3], 20.0, delta=0.05)

    def test_untagged_median_stays_at_deck_height(self):
        decks = [{"n": [[0.0, -6.0, 20.0], [100.0, -6.0, 20.0]], "w": 8.0},
                 {"n": [[0.0, 6.0, 20.0], [100.0, 6.0, 20.0]], "w": 8.0}]
        rows = self.rows_for([[10.0, 0.0], [90.0, 0.0]], 12.0, decks)
        self.assertTrue(rows)
        for row in rows:
            self.assertAlmostEqual(row[2], 0.0, delta=0.05)
            self.assertAlmostEqual(row[3], 20.0, delta=0.05)

    def test_a_median_on_a_deck_s_lanes_goes_to_the_gap_between_the_decks(self):
        """GitHub #1025: the S7's viaducts, a median barrier mapped where a drawn deck reaches over it, 1 m on its lanes:
        moved to the middle of the gap between the decks' edges (y -2..2: 0), at deck height."""
        decks = [{"n": [[0.0, -6.0, 20.0], [100.0, -6.0, 20.0]], "w": 8.0},
                 {"n": [[0.0, 6.0, 20.0], [100.0, 6.0, 20.0]], "w": 8.0}]
        rows = self.rows_for([[10.0, -3.0], [90.0, -3.0]], 12.0, decks)
        self.assertTrue(rows)
        for row in rows:
            self.assertAlmostEqual(row[2], 0.0, delta=0.05)
            self.assertAlmostEqual(row[3], 20.0, delta=0.05)

    def test_rail_hanging_beside_the_deck_is_dropped_but_a_fill_rail_stays(self):
        decks, parapets = self.deck_fixture()
        # 2.5 m past the edge with the ground 8 m under the deck: the bridge's own rail, mapped off the edge.
        self.assertEqual(self.rows_for([[10.0, 6.5], [90.0, 6.5]], 12.0, decks, parapets), [])
        # The same place on an embankment whose ground is at the road's level: an ordinary rail.
        rows = self.rows_for([[10.0, 6.5], [90.0, 6.5]], 19.5, decks, parapets)
        self.assertTrue(rows)
        for row in rows:
            self.assertAlmostEqual(row[3], 19.5, delta=0.1)
        # Well away from the bridge, on low ground: untouched.
        far = self.rows_for([[10.0, 15.0], [90.0, 15.0]], 12.0, decks, parapets)
        self.assertTrue(far)
        for row in far:
            self.assertAlmostEqual(row[3], 12.0, delta=0.1)

    def test_edge_approach_rail_is_joined_to_the_bridge_rail_and_leaves_it_smoothly(self):
        decks, parapets = self.deck_fixture()
        line = guardrails.BRIDGE_EDGE_OFFSET_M + 4.0
        # An approach rail mapped 1.8 m outside the bridge rail's line, on an embankment 6 m under the deck.
        rows = self.rows_for([[100.0, 6.0], [160.0, 6.0]], 14.0, decks, parapets, bridge_rails=True)
        approach = sorted((r for r in rows if r[1] > 100.5 and r[2] > 0), key=lambda r: r[1])
        self.assertTrue(approach)
        first, last = approach[0], approach[-1]
        self.assertAlmostEqual(first[2], line, delta=0.15)          # on the bridge rail's line at the end
        self.assertAlmostEqual(first[3], 20.0, delta=0.4)           # at deck height
        self.assertAlmostEqual(last[2], 6.0, delta=0.01)            # back on its mapped line ...
        self.assertAlmostEqual(last[3], 14.0, delta=0.01)           # ... and on the ground
        for a, b in zip(approach, approach[1:]):                    # no step anywhere on the way
            self.assertLess(abs(b[2] - a[2]), 0.6)
            self.assertLess(abs(b[3] - a[3]), 1.2)
        # The rail the bridge built ends at the deck end and the approach starts right behind it.
        built = [r for r in rows if r[1] < 100.0 and r[2] > 0]
        self.assertAlmostEqual(max(r[1] for r in built) + guardrails.MODULE_LENGTH_M / 2, 100.0, delta=0.6)
        self.assertLess(first[1] - 1.5 - 100.0, 1.5)

    def test_an_approach_rail_that_stops_short_of_the_deck_is_run_on_to_the_bridge_rail(self):
        """OSM's approach rails end a few metres before the bridge (Jüri's overpass: 7 m of nothing, and the end 2 m
        outside the bridge rail's line). The rail runs on to the deck's end; BNE_RAIL_GAP=off leaves the gap."""
        decks, parapets = self.deck_fixture()
        line = guardrails.BRIDGE_EDGE_OFFSET_M + 4.0
        mapped = [[106.0, 7.0], [160.0, 9.0]]           # (starts 6 m past the deck's end, 2.8 m off the rail's line)

        def approach(rows):
            return sorted((r for r in rows if r[1] > 100.0 and r[2] > 0), key=lambda r: r[1])

        rows = self.rows_for(mapped, 14.0, decks, parapets, bridge_rails=True)
        got = approach(rows)
        self.assertTrue(got)
        self.assertLess(got[0][1] - 100.0, guardrails.MODULE_LENGTH_M)      # the first module begins at the deck's end
        self.assertAlmostEqual(got[0][2], line, delta=0.3)                  # on the bridge rail's line there
        self.assertNotIn(1, [r[0] for r in got])                            # no cap where it joins the bridge's rail
        for a, b in zip(got, got[1:]):                                      # a continuous chain, no gap on the way
            self.assertLess(b[1] - a[1], guardrails.MODULE_STEP_M + 0.6)
        with unittest.mock.patch.object(guardrails, "GAP_CLOSE_ON", False):
            off = approach(self.rows_for(mapped, 14.0, decks, parapets, bridge_rails=True))
        self.assertGreater(off[0][1] - 100.0, 5.0)                          # as before: it starts where it was mapped
        self.assertIn(1, [r[0] for r in off])
        # Not run on: ends far short of the deck, or standing well away from its rail
        for far in ([[120.0, 6.0], [160.0, 7.0]], [[106.0, 11.0], [160.0, 12.0]]):
            with self.subTest(mapped=far):
                got = approach(self.rows_for(far, 14.0, decks, parapets, bridge_rails=True))
                self.assertGreater(got[0][1] - 100.0, guardrails.GAP_CLOSE_M - 3.0 if far[0][0] > 110 else 5.0)

    def test_approach_rail_on_a_fill_stands_at_the_road_level_not_on_the_slope(self):
        deck = {"n": [[0.0, 0.0, 20.0], [100.0, 0.0, 26.0]], "w": 8.0}
        frame = self.frame

        def ground(lat, lon):               # the graded road corridor at 26 m, the verge slope at 14 m
            east, north, _ = frame.geodetic_to_enu(lat, lon, np.zeros(np.shape(lat)))
            return np.where(np.abs(north) <= 3.5, 26.0, 14.0)
        f = self.features("guard_rail", xy=[[100.0, 6.0], [150.0, 6.0]])
        rows = guardrails.forest_rows(frame, lambda _k: f, self.BOX, ground, decks=[deck])
        approach = sorted((r for r in rows if r[1] > 100.5), key=lambda r: r[1])
        self.assertTrue(approach)
        for r in approach:
            s = r[1] - 100.0
            w = float(guardrails._smooth_weight(s))
            self.assertAlmostEqual(r[3], 14.0 + (26.0 - 14.0) * w, delta=0.15)
        self.assertGreater(approach[2][3], 24.0)        # close to the bridge: at the road's level
        self.assertAlmostEqual(approach[-1][3], 14.0, delta=0.01)

    def test_centre_approach_rail_keeps_its_place_and_takes_the_deck_height(self):
        decks, parapets = self.deck_fixture()
        rows = self.rows_for([[100.0, 0.5], [160.0, 0.5]], 14.0, decks, parapets)
        approach = sorted((r for r in rows if r[1] > 100.5), key=lambda r: r[1])
        self.assertTrue(approach)
        for r in approach:
            self.assertAlmostEqual(r[2], 0.5, delta=1e-6)
        self.assertAlmostEqual(approach[0][3], 20.0, delta=0.4)
        self.assertAlmostEqual(approach[-1][3], 14.0, delta=0.01)

    def test_deck_joint_is_not_an_end(self):
        decks = [{"n": [[0.0, 0.0, 20.0], [50.0, 0.0, 20.0]], "w": 8.0},
                 {"n": [[50.0, 0.0, 20.0], [100.0, 0.0, 20.0]], "w": 8.0}]
        ends = guardrails._deck_ends(decks)
        self.assertEqual(len(ends["z"]), 2)
        self.assertEqual(sorted(np.round(ends["e"][:, 0])), [0.0, 100.0])
        for e, t in zip(ends["e"], ends["t"]):          # pointing away from the bridge
            self.assertGreater((e[0] - 50.0) * t[0], 0.0)

    def test_rails_on_a_rail_the_bridge_built_are_doubles(self):
        decks, parapets = self.deck_fixture()
        built = guardrails.bridge_rows(parapets)
        self.assertEqual(len(guardrails._self_doubles(built + built)), len(built))
        moved = [list(r) for r in built]
        for r in moved:
            r[3] += 5.0                                  # another level: not a double
        self.assertEqual(len(guardrails._drop_doubles(moved, built)), len(moved))
        self.assertEqual(guardrails._drop_doubles([list(r) for r in built], built), [])

    def test_bridge_rails_are_not_generated_without_mapped_data(self):
        decks, parapets = self.deck_fixture()
        rows = guardrails.forest_rows(self.frame, None, self.BOX, lambda *_: 0.0,
                                      decks=decks, parapets=parapets, bridge_rails=True)
        self.assertEqual(rows, [])
        self.assertEqual(guardrails.forest_rows(self.frame, None, self.BOX, lambda *_: 0.0,
                                                decks=decks, parapets=parapets), [])

    def test_mapped_edge_rail_enables_both_edges_for_its_deck(self):
        decks, parapets = self.deck_fixture()
        supported = set()
        rows = self.rows_for([[10.0, 4.5], [90.0, 4.5]], 20.0, decks, parapets,
                             bridge_rails=True, supported_decks_out=supported)
        self.assertEqual(supported, {0})
        self.assertTrue(rows, "a mapped edge guardrail supports generation for its bridge deck")
        expected_y = 4.0 + roadmesh.PARAPET_W / 2.0
        ys = {round(row[2], 2) for row in rows}
        self.assertIn(round(expected_y, 2), ys)
        self.assertIn(round(-expected_y, 2), ys,
                      "the bridge deck's opposite edge should be generated too")
        for row in rows:
            self.assertAlmostEqual(abs(row[2]), expected_y, delta=0.15)

    def test_rails_elsewhere_near_a_bridge_do_not_trigger_bridge_generation(self):
        decks, parapets = self.deck_fixture()
        supported = set()
        rows = self.rows_for([[10.0, 15.0], [90.0, 15.0]], 12.0, decks, parapets,
                             bridge_rails=True, supported_decks_out=supported)
        self.assertEqual(supported, set())
        self.assertTrue(rows, "the mapped roadside rail should still be kept")
        self.assertTrue(all(abs(abs(row[2]) - (4.0 + roadmesh.PARAPET_W / 2.0)) > 0.5
                            for row in rows),
                        "a distant rail must not cause either bridge edge to be generated")

    def test_only_the_deck_with_mapped_edge_evidence_is_reported(self):
        chunks = [
            {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20,
             "deck": True, "fixed": True, "fid": "lower",
             "n": [[0.0, -10.0, 20.0], [100.0, -10.0, 20.0]]},
            {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 30,
             "deck": True, "fixed": True, "fid": "upper",
             "n": [[0.0, 10.0, 30.0], [100.0, 10.0, 30.0]]},
        ]
        decks = [{"n": chunk["n"], "w": chunk["w"]} for chunk in chunks]
        parapets = roadmesh.parapet_runs(chunks)
        supported = set()
        self.rows_for([[10.0, -5.5], [90.0, -5.5]], 20.0, decks, parapets,
                      bridge_rails=True, supported_decks_out=supported)
        self.assertEqual(supported, {0})

    def test_edge_offset_matches_the_parapet_strip_centre(self):
        self.assertAlmostEqual(guardrails.BRIDGE_EDGE_OFFSET_M, roadmesh.PARAPET_W / 2)

    def test_an_explicit_lower_level_rail_under_the_bridge_is_kept(self):
        decks, parapets = self.deck_fixture()
        f = self.features("guard_rail", tags={"layer": "-1"}, xy=[[10.0, 4.5], [90.0, 4.5]])
        rows = guardrails.forest_rows(self.frame, lambda _k: f, (0.0, -20.0, 100.0, 20.0),
                                      lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64),
                                      decks=decks, parapets=parapets)
        self.assertTrue(rows)
        for row in rows:
            self.assertAlmostEqual(row[3], 12.0, delta=0.1)

    def road(self, xy, width=12.0):
        spec = roads.Spec(width=width, kind="paved", urban=False, cls="motorway", oneway=True)
        return ("road", spec, np.array(xy, np.float64), 0.0)

    def test_a_bridge_rail_mapped_off_its_deck_does_not_stand_across_the_road_under_it(self):
        """GitHub #463 (Stanley Street over CT 9, New Britain): the bridge's rail mapped 8 m past the drawn deck's edge,
        related to no deck, was laid on the ground across the motorway under the bridge. Not across its lanes now;
        the rest of the rail stands as before."""
        decks, parapets = self.deck_fixture()
        under = [self.road([[50.0, -60.0], [50.0, 60.0]])]
        f = self.features("guard_rail", tags={"layer": "1"}, xy=[[10.0, 12.0], [90.0, 12.0]])

        def rows(roads_near):
            return guardrails.forest_rows(self.frame, lambda _k: f, self.BOX,
                                          lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64),
                                          decks=decks, parapets=parapets, roads=roads_near)
        # (any part of a 3 m module, MODULE_LENGTH_M, in the 12 m carriageway)
        lanes = lambda rs: [r for r in rs if abs(r[1] - 50.0) < 6.0 + guardrails.MODULE_LENGTH_M / 2]
        self.assertTrue(lanes(rows(())), "(without the roads: across the motorway, the reported bug)")
        got = rows(under)
        self.assertEqual(lanes(got), [], "none across the motorway's lanes")
        clear = 6.0 + guardrails.RAIL_CLEAR_M + guardrails.MODULE_LENGTH_M / 2 + 0.1
        far = lambda rs: [r for r in rs if abs(r[1] - 50.0) > clear]
        self.assertEqual(len(far(got)), len(far(rows(()))), "the rest of the rail kept")

    def test_rails_beside_a_road_stay_and_none_across_it(self):
        """A rail along a road's edge is real: kept. One across a road's lanes is not, even at its end (a road split
        at a bridge, its lower part not among the ground roads, ends there but goes on: CT 72 under High Street)."""
        beside = self.rows_for([[10.0, 8.0], [90.0, 8.0]], 12.0, [])
        f = self.features("guard_rail", xy=[[10.0, 8.0], [90.0, 8.0]])
        kept = guardrails.forest_rows(self.frame, lambda _k: f, self.BOX,
                                      lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64),
                                      roads=[self.road([[0.0, 0.0], [100.0, 0.0]])])
        self.assertEqual(len(kept), len(beside), "along the road's edge")
        f = self.features("guard_rail", xy=[[50.0, -15.0], [50.0, 15.0]])
        at_end = guardrails.forest_rows(self.frame, lambda _k: f, self.BOX,
                                        lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64),
                                        roads=[self.road([[-50.0, 0.0], [49.0, 0.0]])])
        self.assertTrue(at_end, "(the rail past the road's sides)")
        self.assertEqual([r for r in at_end if abs(r[2]) < 6.0 + guardrails.MODULE_LENGTH_M / 2], [],
                         "none across the road's end")

    def _on_road(self, cls, xy, roads_near):
        f = self.features(cls, xy=xy)
        return guardrails.forest_rows(self.frame, lambda _k: f, self.BOX,
                                      lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64),
                                      roads=roads_near)

    def test_a_side_rail_inside_the_lane_is_pushed_to_the_edge(self):
        """GitHub #680: a rail mapped along the road, but inside the generated width, stands in the lane.
        It is shifted out to the carriageway edge. A centre barrier and a rail already beside the road stay."""
        road = [self.road([[0.0, 0.0], [100.0, 0.0]], width=12.0)]
        edge = 6.0 + guardrails.RAIL_CLEAR_M
        for cls in ("guard_rail", "jersey_barrier"):
            with self.subTest(cls=cls):
                inside = self._on_road(cls, [[10.0, 3.0], [90.0, 3.0]], road)
                self.assertTrue(inside)
                for row in inside:
                    self.assertAlmostEqual(row[2], edge, delta=0.05)
                centre = self._on_road(cls, [[10.0, 0.4], [90.0, 0.4]], road)
                self.assertTrue(centre)
                for row in centre:
                    self.assertAlmostEqual(row[2], 0.4, delta=0.05)
                beside = self._on_road(cls, [[10.0, 8.0], [90.0, 8.0]], road)
                self.assertTrue(beside)
                for row in beside:
                    self.assertAlmostEqual(row[2], 8.0, delta=0.05)

    def test_a_median_barrier_on_a_lane_goes_to_the_gap_between_the_carriageways(self):
        """GitHub #1025 (the S7 at Gdansk): a jersey barrier mapped on the median line, the drawn carriageways reaching
        over it, stood 1.2-1.6 m into a lane. It goes to the middle of the gap between their edges; one already in
        the gap stays where it was mapped."""
        # two 12 m carriageways 15 m apart: edges at y=6 and y=9, the gap's middle y=7.5
        roads_ = [self.road([[0.0, 0.0], [100.0, 0.0]], width=12.0),
                  self.road([[0.0, 15.0], [100.0, 15.0]], width=12.0)]
        on_lane = self._on_road("jersey_barrier", [[10.0, 5.0], [90.0, 5.0]], roads_)
        self.assertTrue(on_lane)
        for row in on_lane:
            self.assertAlmostEqual(row[2], 7.5, delta=0.05)
        in_gap = self._on_road("jersey_barrier", [[10.0, 8.2], [90.0, 8.2]], roads_)
        self.assertTrue(in_gap)
        for row in in_gap:
            self.assertAlmostEqual(row[2], 8.2, delta=0.05)

    def test_a_barrier_between_two_ramps_on_a_bend_stays_on_its_line(self):
        """Two one-lane ramps side by side round a loop (I-70 at Washington, PA, 2026-11-18), a jersey barrier mapped
        between them. Each 8.3 m carriageway reaches over the barrier's line, and on the bend a ramp's own next
        segment was nearer than the other ramp, so a module was taken for a side rail and pushed to one ramp's edge:
        the run zigzagged between two lines in the lanes. Every module is now a median, on the mapped line."""
        def arc(radius, step_deg=4.0):
            t = np.deg2rad(np.arange(200.0, 340.0 + 1e-9, step_deg))
            return np.column_stack((100.0 + radius * np.cos(t), 60.0 + radius * np.sin(t)))
        ramps = [self.road(arc(50.0), width=8.3), self.road(arc(56.0), width=8.3)]
        line = arc(53.0, 1.0)
        lat, lon, _ = self.frame.enu_to_geodetic(line[:, 0], line[:, 1], np.zeros(len(line)))
        f = mapgeom.Features(layer="infrastructure", ids=np.array(["jersey-1"]),
                             kind=np.array([mapgeom.LINE], np.uint8), part_off=np.array([0, 1], np.int64),
                             ring_off=np.array([0, 1], np.int64), coord_off=np.array([0, len(line)], np.int64),
                             lonlat=np.column_stack((lon, lat)),
                             attrs={"subtype": np.array(["barrier"]), "class": np.array(["jersey_barrier"])})
        rows = guardrails.forest_rows(self.frame, lambda _k: f, (0.0, -20.0, 200.0, 60.0),
                                      lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64), roads=ramps)
        self.assertGreater(len(rows), 30)
        for row in rows:
            radius = float(np.hypot(row[1] - 100.0, row[2] - 60.0))
            self.assertAlmostEqual(radius, 53.0, delta=0.1)

    def test_a_median_leaving_a_lane_where_two_ramps_part_stays_one_line(self):
        """Where the two loop ramps part (I-70 at Washington, PA, 2026-11-18) the mapped barrier runs along one ramp, a
        little on its 8.3 m carriageway, while the other ramp turns away. Each module went to the middle of the widening
        gap on its own, then back to the mapped line where it left the lane: pieces stepped out and jumped back. The
        modules' ends now meet."""
        t = np.linspace(0.0, 1.0, 41)
        bend = np.column_stack((60.0 + 60.0 * t, 6.0 + 25.0 * t ** 2))
        ramps = [self.road([[0.0, 0.0], [140.0, 0.0]], width=8.3),
                 self.road(np.vstack(([[0.0, 6.0]], bend)), width=8.3)]
        line = np.array([[10.0, 3.6], [130.0, 3.6]])
        lat, lon, _ = self.frame.enu_to_geodetic(line[:, 0], line[:, 1], np.zeros(2))
        f = mapgeom.Features(layer="infrastructure", ids=np.array(["jersey-1"]),
                             kind=np.array([mapgeom.LINE], np.uint8), part_off=np.array([0, 1], np.int64),
                             ring_off=np.array([0, 1], np.int64), coord_off=np.array([0, 2], np.int64),
                             lonlat=np.column_stack((lon, lat)),
                             attrs={"subtype": np.array(["barrier"]), "class": np.array(["jersey_barrier"])})
        rows = guardrails.forest_rows(self.frame, lambda _k: f, (0.0, -20.0, 200.0, 60.0),
                                      lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64), roads=ramps)
        rows.sort(key=lambda r: r[1])
        self.assertGreater(len(rows), 30)
        half = guardrails.MODULE_LENGTH_M / 2
        ends = [(np.array([r[1], r[2]]) - half * np.array([r[11], r[12]]),
                 np.array([r[1], r[2]]) + half * np.array([r[11], r[12]])) for r in rows]
        for (_, b), (a, _) in zip(ends, ends[1:]):
            self.assertLess(abs(float(b[1] - a[1])), 0.15)

    def test_a_barrier_mapped_as_a_chain_of_ways_meets_at_the_joins(self):
        """One jersey barrier mapped as three ways end to end (the I-70 loop ramps at Washington, PA, 2026-11-18). Each
        way's modules were centred on it on their own, so at a join they left a gap or overlapped and turned there:
        kinks along the run. A module now ends on each join from both sides; a free end keeps the centred margin."""
        lines = [np.array([[10.0, 0.0], [50.0, 0.0]]), np.array([[50.0, 0.0], [67.3, 0.0]]),
                 np.array([[67.3, 0.0], [99.0, 0.0]])]
        ll, off = [], [0]
        for line in lines:
            lat, lon, _ = self.frame.enu_to_geodetic(line[:, 0], line[:, 1], np.zeros(2))
            ll.append(np.column_stack((lon, lat)))
            off.append(off[-1] + 2)
        f = mapgeom.Features(layer="infrastructure", ids=np.array(["j1", "j2", "j3"]),
                             kind=np.full(3, mapgeom.LINE, np.uint8), part_off=np.arange(4, dtype=np.int64),
                             ring_off=np.arange(4, dtype=np.int64), coord_off=np.array(off, np.int64),
                             lonlat=np.concatenate(ll),
                             attrs={"subtype": np.array(["barrier"] * 3), "class": np.array(["jersey_barrier"] * 3)})
        rows = guardrails.forest_rows(self.frame, lambda _k: f, self.BOX,
                                      lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64))
        half = guardrails.MODULE_LENGTH_M / 2
        starts = sorted(r[1] - half for r in rows)
        ends = sorted(r[1] + half for r in rows)
        for join in (50.0, 67.3):
            self.assertAlmostEqual(min(ends, key=lambda x: abs(x - join)), join, delta=0.02)
            self.assertAlmostEqual(min(starts, key=lambda x: abs(x - join)), join, delta=0.02)
        for a, b in zip(starts[1:], ends):
            self.assertLessEqual(a, b + 1e-6)                                   # no gap anywhere
        self.assertAlmostEqual(starts[0] - 10.0, 99.0 - ends[-1], delta=0.3)     # (free ends: margins alike)

    def test_a_join_cell_that_fails_to_load_leaves_the_build_unkept(self):
        """A neighbouring cell whose barriers could not be read: the joins there are unknown, so the build is not kept
        (revisit.fault) and the tile is made again next visit, not kept with ends that may be wrong."""
        import revisit

        def failing(_key):
            raise OSError("cell not available")

        joins = guardrails._Joins(self.frame, failing)
        line = guardrails._barrier_lines(self.ways([[[10.0, 0.0], [50.0, 0.0]]]))[0][0]
        with revisit.scope() as build:
            self.assertIsNone(joins.partner(line, 1))
        self.assertGreater(build.n, 0)

    def ways(self, lines, cls="jersey_barrier", ids=None, tags=None):
        """An infrastructure layer of barrier ways (ENU points each)."""
        ll, off = [], [0]
        for line in lines:
            line = np.asarray(line, np.float64)
            lat, lon, _ = self.frame.enu_to_geodetic(line[:, 0], line[:, 1], np.zeros(len(line)))
            ll.append(np.column_stack((lon, lat)))
            off.append(off[-1] + len(line))
        k = len(lines)
        attrs = {"subtype": np.array(["barrier"] * k), "class": np.array([cls] * k)}
        if tags is not None:
            attrs["tags"] = np.array(tags)
        return mapgeom.Features(layer="infrastructure", ids=np.array(ids or [f"j{i}" for i in range(k)]),
                                kind=np.full(k, mapgeom.LINE, np.uint8), part_off=np.arange(k + 1, dtype=np.int64),
                                ring_off=np.arange(k + 1, dtype=np.int64), coord_off=np.array(off, np.int64),
                                lonlat=np.concatenate(ll), attrs=attrs)

    def laid(self, feats, box=None):
        """(the forest rows, the modules' x spans in order) of a layer, or of a loader."""
        rows = guardrails.forest_rows(self.frame, feats if callable(feats) else lambda _k: feats, box or self.BOX,
                                      lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64))
        half = guardrails.MODULE_LENGTH_M / 2
        return rows, sorted((r[1] - half, r[1] + half) for r in rows)

    def test_rails_that_end_side_by_side_keep_their_caps(self):
        """Two parallel rails 0.8 m apart that end at the same place are no continuation of each other (review of
        PR #1490): four ends, four caps."""
        rows, _ = self.laid(self.ways([[[10.0, 0.0], [40.0, 0.0]], [[10.0, 0.8], [40.0, 0.8]]], "guard_rail"))
        alone, _ = self.laid(self.ways([[[10.0, 0.0], [40.0, 0.0]]], "guard_rail"))
        caps = [r for r in rows if r[0] in (1, 2)]
        self.assertEqual(len(caps), 4)
        self.assertEqual(len([r for r in alone if r[0] in (1, 2)]), 2)

    def test_ends_a_small_gap_apart_meet_in_its_middle(self):
        """Two ways in one line that end 0.8 m apart: joined, both on the middle of the gap, no caps there. Not where
        their levels differ: one is under the other."""
        lines = [[[10.0, 0.0], [40.0, 0.0]], [[40.8, 0.0], [70.0, 0.0]]]
        rows, spans = self.laid(self.ways(lines, "guard_rail"))
        self.assertEqual(sorted(r[0] for r in rows if r[0] in (1, 2)), [1, 2])
        spans = sorted(s for s, r in zip(spans, sorted(rows, key=lambda r: r[1])) if r[0] not in (1, 2))
        self.assertAlmostEqual(min((b for _, b in spans), key=lambda x: abs(x - 40.4)), 40.4, delta=0.02)
        self.assertAlmostEqual(min((a for a, _ in spans), key=lambda x: abs(x - 40.4)), 40.4, delta=0.02)
        rows, _ = self.laid(self.ways(lines, "guard_rail", tags=["{}", '{"layer": "-1"}']))
        self.assertEqual(sorted(r[0] for r in rows if r[0] in (1, 2)), [1, 1, 2, 2])

    def test_a_short_way_between_two_others_shares_its_modules_with_them(self):
        """A joined way of 3.2 m got two modules 0.2 m apart: 2.8 m of two models in one place. It is one module, its
        neighbours run on into it: no gap, and no two modules nearer than half a step, whichever way round each way is
        mapped."""
        for mid in (3.05, 3.2, 4.0, 4.39, 4.6, 6.5):
            for flip in range(8):
                x = [10.0, 50.0, 50.0 + mid, 92.0]
                lines = [[[a, 0.0], [b, 0.0]] for a, b in zip(x, x[1:])]
                lines = [ln[::-1] if flip >> i & 1 else ln for i, ln in enumerate(lines)]
                _, spans = self.laid(self.ways(lines))
                for (a0, b0), (a1, _) in zip(spans, spans[1:]):
                    self.assertLessEqual(a1, b0 + 1e-3, (mid, flip))
                    self.assertGreater(a1 - a0, 0.5 * guardrails.MODULE_STEP_M - 0.01, (mid, flip))

    def test_three_ends_at_one_node_join_two_and_leave_one(self):
        """A rail that branches: the two that run straight on into each other join, the third keeps its cap."""
        lines = [[[10.0, 0.0], [40.0, 0.0]], [[40.0, 0.0], [70.0, 0.0]], [[40.0, 0.0], [62.0, 12.0]]]
        for order in ((0, 1, 2), (2, 1, 0), (1, 2, 0)):
            rows, _ = self.laid(self.ways([lines[i] for i in order], "guard_rail"))
            self.assertEqual(len([r for r in rows if r[0] in (1, 2)]), 4, order)     # (3 free ends, the branch's)

    def test_a_join_is_found_in_the_neighbouring_cell(self):
        """The way that goes on is only in the next map cell, which this tile's own box does not touch: the end is
        joined as in the tile that has both, and the modules both tiles know of are the same."""
        import mapcells
        def cells(x, y):
            la, lo, _ = self.frame.enu_to_geodetic(np.array(x, float), np.array(y, float), np.zeros(len(x)))
            return mapcells.cells_for_points(la, lo)
        # (a cell border east of the origin, away from the ones to the north and south)
        y = next(y for y in range(0, 2000, 50) if len(cells([0, 0], [y - 60, y + 60])) == 1)
        home = cells([0], [y])
        edge = next(0.5 * k for k in range(12000) if cells([0.5 * k], [y]) != home)
        west = self.ways([[[edge - 40.0, y], [edge - 0.3, y]]], ids=["w"])
        east = self.ways([[[edge + 0.3, y], [edge + 40.0, y]]], ids=["e"])
        asked = set()

        def load(key):
            asked.add(key)
            return west if [key] == home else east
        _, spans = self.laid(load, (edge - 64.0, y - 20.0, edge - 30.0, y + 20.0))
        self.assertEqual(len(asked), 2, "the neighbouring cell is not looked in")
        _, whole = self.laid(load, (edge - 64.0, y - 20.0, edge + 64.0, y + 20.0))
        self.assertTrue(spans)
        for span in spans:
            self.assertLess(min(abs(span[0] - w[0]) for w in whole), 1e-6)
        self.assertLess(min(abs(b - edge) for _, b in whole), 0.02)

    def test_guardrails_in_the_tiles_code_key(self):
        """Road tiles are kept by the hash of the code that makes them (revisit.code_key over revisit.source_closure):
        a change here makes them again, so a tile kept before this change misses and the old zigzag is not served."""
        import os
        import revisit
        self.assertIn("guardrails.py", revisit.source_closure(os.path.dirname(os.path.abspath(guardrails.__file__))))

    def test_a_skewed_lower_road_rail_stays_on_the_ground(self):
        """A lower road 23° off a deck still clears the deck's parallel test (Drie Merenweg under the
        Zuidtangent). The rail follows the lower road, so it stays at ground height on that road's edge
        instead of pitching up into the lane above."""
        direction = np.array([np.cos(np.deg2rad(23.0)), np.sin(np.deg2rad(23.0))])
        left = np.array([-direction[1], direction[0]])

        def at(t, offset):
            return np.array([50.0, 0.0]) + t * direction + offset * left

        decks, parapets = self.deck_fixture()
        f = self.features("guard_rail", xy=[at(-30.0, 3.0), at(30.0, 3.0)])
        rows = guardrails.forest_rows(
            self.frame, lambda _k: f, self.BOX,
            lambda lat, lon: np.full(np.shape(lat), 12.0, np.float64),
            decks=decks, parapets=parapets,
            roads=[self.road([at(-60.0, 0.0), at(60.0, 0.0)], width=12.0)])
        self.assertTrue(rows)
        edge = 6.0 + guardrails.RAIL_CLEAR_M
        origin = at(-60.0, 0.0)
        for row in rows:
            self.assertAlmostEqual(row[3], 12.0, delta=0.1)
            self.assertAlmostEqual(row[10], 0.0, delta=0.05)
            v = np.array([row[1], row[2]]) - origin
            lat = float(v[0] * direction[1] - v[1] * direction[0])
            self.assertAlmostEqual(abs(lat), edge, delta=0.15)


class GuardrailDeckLaneTest(unittest.TestCase):
    """A rail is not left standing across the lanes of a deck at the height it stands at (stacked decks), and
    the cases that must keep their rails keep them. Paired: each obstructing case has a safe twin."""

    BOX = (-150.0, -150.0, 350.0, 150.0)

    def setUp(self):
        self.base = GuardrailForestTest()
        self.base.setUp()

    @staticmethod
    def deck(y, w, z, x0=0.0, x1=200.0, along="x"):
        return {"n": [[x0, y, z], [x1, y, z]], "w": w} if along == "x" else {"n": [[y, x0, z], [y, x1, z]], "w": w}

    @staticmethod
    def line(c, theta, length, cy=0.0):
        d = np.array([np.cos(np.radians(theta)), np.sin(np.radians(theta))])
        p = np.array([c, cy])
        return [list(p - d * length), list(p + d * length)]

    def rows(self, xy, decks, ground=12.0, roads_=()):
        f = self.base.features("guard_rail", xy=xy)
        return guardrails.forest_rows(self.base.frame, lambda _k: f, self.BOX,
                                      lambda la, lo: np.full(np.shape(la), ground, np.float64),
                                      decks=decks, roads=roads_)

    @staticmethod
    def in_lanes(rows, decks):
        """Rows with a point more than 0.3 m inside a deck's drawn width, at that deck's height (within 2.5 m) and
        14 deg or more off its line. Independent of the code under test (two-point decks, constant height)."""
        out = []
        for r in rows:
            al = np.array([r[11], r[12]]) if int(r[0]) in (6, 7) else np.array([r[8], r[9]])
            al = al / max(np.hypot(*al), 1e-9)
            for dk in decks:
                n = np.asarray(dk["n"], np.float64)
                u = (n[1, :2] - n[0, :2]) / np.hypot(*(n[1, :2] - n[0, :2]))
                ang = np.degrees(np.arccos(min(1.0, abs(float(u @ al)))))
                for s in (-1.5, 0.0, 1.5):
                    p = np.array([r[1], r[2]]) + al * s
                    t = float(np.clip((p - n[0, :2]) @ u, 0.0, np.hypot(*(n[1, :2] - n[0, :2]))))
                    dist = float(np.hypot(*(p - (n[0, :2] + u * t))))
                    if dist < dk["w"] / 2 - 0.3 and ang >= 14 and abs(r[3] - n[0, 2]) < 2.5:
                        out.append(r)
                        break
                else:
                    continue
                break
        return out

    def test_a_rail_across_stacked_decks_is_dropped_and_a_parallel_one_keeps_its_deck(self):
        decks = [self.deck(0.0, 8.0, 20.0), self.deck(-2.0, 24.0, 27.0)]
        safe = self.rows([[20.0, 3.0], [180.0, 3.0]], decks)
        self.assertGreater(len(safe), 40)
        self.assertEqual({round(float(r[3]), 1) for r in safe}, {20.0})      # the old placement, not re-seated
        across = self.rows(self.line(100.0, 30.0, 30.0), decks)
        self.assertEqual(self.in_lanes(across, decks), [])

    def test_a_third_stacked_deck_keeps_the_median_rail_of_the_twin_decks(self):
        twins = [self.deck(-4.0, 8.0, 20.0), self.deck(6.0, 8.0, 20.0)]
        decks = twins + [self.deck(5.0, 8.0, 27.0)]
        median = self.rows([[20.0, 0.0], [180.0, 0.0]], decks)
        self.assertGreater(len(median), 40)
        self.assertEqual(len(median), len(self.rows([[20.0, 0.0], [180.0, 0.0]], twins)))
        self.assertEqual({round(float(r[3]), 1) for r in median}, {20.0})
        across = self.rows(self.line(100.0, 30.0, 30.0, 2.0), decks)
        self.assertEqual(self.in_lanes(across, decks), [])

    def test_a_rail_across_its_own_deck_is_dropped_and_an_aligned_edge_rail_stays(self):
        decks = [self.deck(0.0, 18.0, 93.0)]
        self.assertEqual(self.in_lanes(self.rows(self.line(100.0, 35.0, 25.0), decks, ground=78.0), decks), [])
        edge = self.rows([[20.0, 6.5], [180.0, 6.5]], decks, ground=78.0)
        self.assertGreater(len(edge), 40)
        slight = self.rows([[20.0, 2.0], [180.0, 9.0]], decks, ground=78.0)     # 2.5 deg off its line, inside
        self.assertGreater(len(slight), 40)

    def test_a_rail_under_a_crossing_deck_is_dropped_there_only_when_the_decks_share_a_level(self):
        for z_cross, kept in ((100.0, False), (85.0, True)):
            decks = [self.deck(0.0, 13.0, 85.0), self.deck(100.0, 13.0, z_cross, -100.0, 100.0, along="y")]
            rows = self.rows([[20.0, 4.0], [180.0, 4.0]], decks, ground=70.0)
            near = [r for r in rows if abs(r[1] - 100.0) < 8.0]
            if kept:      # one level: the rail runs along the slip and keeps its rows (as before)
                self.assertEqual({round(float(r[3]), 1) for r in near}, {85.0})
                self.assertTrue(near)
            else:
                self.assertEqual(self.in_lanes(rows, decks), [])

    def test_a_shoulder_flare_beside_a_ground_road_is_kept(self):
        spec = [self.base.road([[-100.0, 0.0], [300.0, 0.0]], width=12.0)]
        d = np.array([np.cos(np.radians(20.0)), np.sin(np.radians(20.0))])
        p = np.array([100.0, 6.10])                                     # its midpoint just outside the 12 m outline
        rows = self.rows([list(p - d * 1.5), list(p + d * 1.5)], [], roads_=spec)
        self.assertEqual(len(rows), 3)

    def test_caps_follow_their_module(self):
        decks = [self.deck(0.0, 18.0, 93.0)]
        d = np.array([np.cos(np.radians(35.0)), np.sin(np.radians(35.0))])
        end = self.rows([list(np.array([100.0, 0.0]) - d * 25.0), [100.0, 0.0]], decks, ground=78.0)
        self.assertEqual(self.in_lanes(end, decks), [])
        aligned = self.rows([[60.0, 6.5], [140.0, 6.5]], decks, ground=78.0)
        self.assertEqual(sum(1 for r in aligned if int(r[0]) in (1, 2, 4, 5)), 2)      # both caps kept

    def test_the_order_of_the_decks_does_not_change_the_rows(self):
        twins = [self.deck(-4.0, 8.0, 20.0), self.deck(6.0, 8.0, 20.0), self.deck(5.0, 8.0, 27.0)]
        slip = [self.deck(0.0, 13.0, 85.0), self.deck(100.0, 13.0, 100.0, -100.0, 100.0, along="y")]
        stack = [self.deck(0.0, 8.0, 20.0), self.deck(-2.0, 24.0, 27.0)]
        for xy, decks in (([[20.0, 0.0], [180.0, 0.0]], twins), ([[20.0, 4.0], [180.0, 4.0]], slip),
                          (self.line(100.0, 30.0, 30.0), stack)):
            a = np.asarray(self.rows(xy, decks), np.float64).tobytes()
            b = np.asarray(self.rows(xy, decks[::-1]), np.float64).tobytes()
            self.assertEqual(a, b)


class BridgeRailTest(unittest.TestCase):
    def runs(self, z1=20.0):
        deck = {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20,
                "deck": True, "fixed": True, "fid": "bridge",
                "n": [[0.0, 0.0, 20.0], [100.0, 0.0, z1]]}
        return roadmesh.parapet_runs([deck])

    def test_one_rail_line_per_deck_edge_on_the_deck_edge_at_deck_height(self):
        runs = self.runs()
        rows = guardrails.bridge_rows(runs)
        self.assertTrue(rows)
        ys = sorted({round(r[2], 1) for r in rows})
        self.assertEqual(len(ys), 2)
        # the strip centre: half the road width plus half the 0.45 m parapet strip
        for y in ys:
            self.assertAlmostEqual(abs(y), 4.0 + roadmesh.PARAPET_W / 2, delta=0.1)
        for r in rows:
            self.assertEqual(len(r), 17)
            self.assertEqual(r[0], 0)
            self.assertAlmostEqual(r[3], 20.0, delta=1e-6)
            self.assertEqual(r[6], guardrails.MODULE_HEIGHT_M)

    def test_rails_cover_the_whole_run_without_gaps(self):
        rows = [r for r in guardrails.bridge_rows(self.runs()) if r[2] > 0]
        rows.sort(key=lambda r: r[1])
        xs = [r[1] for r in rows]
        half = guardrails.MODULE_LENGTH_M / 2
        self.assertAlmostEqual(xs[0] - half, 0.0, delta=0.6)
        self.assertAlmostEqual(xs[-1] + half, 100.0, delta=0.6)
        for a, b in zip(xs, xs[1:]):
            self.assertLessEqual(b - a, guardrails.MODULE_STEP_M + 1e-6)
            self.assertGreater(b - a, 1.0)

    def test_visible_face_looks_at_the_road_on_both_edges(self):
        # The model's visible side is opposite its back axis: the back must point out of the bridge.
        for r in guardrails.bridge_rows(self.runs()):
            outward = 1.0 if r[2] > 0 else -1.0
            self.assertGreater(r[12] * outward, 0.9, "back axis must point out of the bridge")

    def test_rails_pitch_with_the_deck_grade(self):
        rows = guardrails.bridge_rows(self.runs(z1=30.0))
        self.assertTrue(rows)
        for r in rows:
            self.assertAlmostEqual(r[10], 0.0995 * np.sign(r[8]), delta=0.01)   # a 10 % grade, either way round
            self.assertAlmostEqual(r[3], 20.0 + 0.1 * r[1], delta=0.1)

    def test_no_parapet_runs_no_rows(self):
        self.assertEqual(guardrails.bridge_rows([]), [])
        self.assertEqual(guardrails.bridge_rows(None), [])
        self.assertEqual(guardrails.bridge_rows([{"line": [[0, 0]], "z": [1], "out": [[0, 1]]}]), [])


class BridgeCurbTest(unittest.TestCase):
    def test_curb_height_replaces_the_wall_in_the_deck_mesh(self):
        deck = {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20,
                "deck": True, "fixed": True, "fid": "bridge",
                "n": [[0.0, 0.0, 20.0], [100.0, 0.0, 20.0]]}
        wall = roadmesh.deck([deck], (0.0, 0.0, 0.0))
        curb = roadmesh.deck([deck], (0.0, 0.0, 0.0), parapet_h=roadmesh.BRIDGE_CURB_H)
        self.assertAlmostEqual(wall[0][:, 2].max() - 20.0, roadmesh.PARAPET_H, delta=1e-6)
        self.assertAlmostEqual(curb[0][:, 2].max() - 20.0, roadmesh.BRIDGE_CURB_H, delta=1e-6)



if __name__ == "__main__":
    unittest.main()
