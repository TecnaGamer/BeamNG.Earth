"""India's roadside scenery (server/indiascenery.py): the gate, the walls' palette, the inferred and mapped rows, the
furniture, the kilometre stones, the painted kerbs, the bus shelter, the catalog."""
import json
import os
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("BNE_REGIONAL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures",
                                                       "regional"))      # (the borders: borderfixtures)
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import barriers
import countrybounds
import fences
import geodesy
import indiascenery
import mapgeom
import roads
import streetfront

ROOT = Path(__file__).resolve().parents[2]
DELHI = (28.61, 77.21)
FRAME = geodesy.EnuFrame(*DELHI)
BOX = (-6., -12., 30., 28.)
STREET = roads.Spec(6., "paved", True, "residential")
STREETS = [("street", STREET, np.array([[-10., 0., 0.], [35., 0., 0.]]), 7.78)]


def flat(x, y):
    return np.zeros(len(x))


def feature(line, cls, kind, tags=None):
    line = np.asarray(line)
    lat, lon, _ = FRAME.enu_to_geodetic(line[:, 0], line[:, 1], 0.)
    return mapgeom.Features("infrastructure", np.array(["one"]), np.array([kind]), np.array([0, 1]),
                            np.array([0, 1]), np.array([0, len(line)]), np.c_[lon, lat],
                            attrs={"class": np.array([cls]), "tags": np.array([json.dumps(tags or {})])})


def rectangle(x0, y0, x1, y1):
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]])


def setUpModule():
    idx = countrybounds.bundled()
    if isinstance(idx, countrybounds.Absent) or idx.at(*DELHI) != "IN":
        raise AssertionError("no border data at Delhi: the India tests would pass on today's output")


class GateTest(unittest.TestCase):
    def test_a_tile_in_india_takes_the_scenery(self):
        self.assertTrue(indiascenery.indian_tile(FRAME, BOX))
        self.assertFalse(indiascenery.indian_tile(geodesy.EnuFrame(48.82, 7.78), BOX), "Alsace")
        self.assertFalse(indiascenery.indian_tile(geodesy.EnuFrame(39.28, -76.59), BOX), "Baltimore: outside BOX")
        with patch.object(indiascenery, "ON", False):
            self.assertFalse(indiascenery.indian_tile(FRAME, BOX))

    def test_without_the_borders_nothing_changes(self):
        with patch.object(countrybounds, "bundled", lambda: countrybounds._ABSENT):
            self.assertFalse(indiascenery.indian_point(*DELHI))


class BrokenBordersTest(unittest.TestCase):
    def test_a_failed_lookup_gives_the_stock_scenery_and_is_not_kept(self):
        import germany
        import revisit

        class Broken:
            def at(self, *a):
                raise OSError("band file")
            codes_at = at
        with patch.object(countrybounds, "bundled", lambda: Broken()), \
                patch.object(germany, "_failed", [-float("inf"), 0]), self.assertLogs(germany.log.name, "WARNING"):
            with revisit.scope() as f0:
                self.assertFalse(indiascenery.indian_point(*DELHI))
            self.assertFalse(f0.complete)
            with revisit.scope() as f1:
                self.assertEqual(indiascenery.indian_points(FRAME, [(0., 0.), (5., 5.)]).tolist(), [False, False])
            self.assertFalse(f1.complete)


class PaletteTest(unittest.TestCase):
    def test_mapped_tags_pick_the_style(self):
        self.assertEqual(indiascenery.panel("wall", {"material": "brick"}, "a"), "brick")
        self.assertEqual(indiascenery.panel("wall", {"material": "concrete"}, "a"), "plaster")
        self.assertEqual(indiascenery.panel("fence", {"fence_type": "railing"}, "a"), "grill")
        self.assertEqual(indiascenery.panel("fence", {}, "a"), "grill")
        self.assertIsNone(indiascenery.panel("wall", {"wall": "retaining"}, "a"))
        self.assertIsNone(indiascenery.panel("hedge", {}, "a"))
        self.assertIsNone(indiascenery.panel("tree_row", {}, "a"))

    def test_an_unmapped_wall_takes_the_palette_by_hash(self):
        styles = {indiascenery.panel("wall", {}, str(i)) for i in range(200)}
        self.assertEqual(styles, set(indiascenery.PALETTE))
        self.assertEqual(indiascenery.panel("wall", {}, "x"), indiascenery.panel("wall", {}, "x"), "deterministic")
        self.assertTrue(set(indiascenery.PALETTE) <= set(indiascenery.WALLS))


class InferredWallTest(unittest.TestCase):
    """fences.indian_rows: the walls on the estimated plot. The street runs along y=0 (6 m wide, kerb at y=3), the
    house is the rectangle x 4-17, y 12-23 with its door at x 10.5; the front line stands FRONT_SETBACK_M behind the
    kerb."""
    FRONT_Y = 3. + indiascenery.FRONT_SETBACK_M

    def rows(self, house, drives=(), photo=None, country="IN", others=(), back=0., streets=STREETS):
        ring = rectangle(4., 12. + back, 17., 23. + back)[:-1]
        rings = [ring, *others]
        args = (FRAME, [(house, ring)], rings, [], streets, [], [], [])
        return fences.inferred_rows(*args, list(drives), flat, photo, country=country)

    def front(self, rows):
        return [r for r in rows if abs(r[2] - self.FRONT_Y) < 1e-6]

    def sides(self, rows):
        return [r for r in rows if abs(r[2] - self.FRONT_Y) >= 1e-6]

    def test_a_house_gets_a_compound_wall_with_a_gate_and_side_walls(self):
        house = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        with patch("furniture._h01", return_value=.3):
            rows = self.rows(house)
        self.assertTrue(all(r[0].startswith("in_wall_") for r in rows), rows[0])
        self.assertEqual(len({r[0] for r in rows}), 1, "one style for the whole plot")
        front, sides = self.front(rows), self.sides(rows)
        self.assertGreaterEqual(len(front), 4)
        # the plot: SIDE_MAX_M past the house on each side (no neighbour), the gate at the door's line
        xs = [r[1] for r in front]
        self.assertLess(min(xs), 4. - indiascenery.SIDE_MAX_M + fences.PANEL_M)
        self.assertGreater(max(xs), 17. + indiascenery.SIDE_MAX_M - fences.PANEL_M)
        self.assertTrue(all(abs(x - 10.5) > indiascenery.GATE_HALF_M for x in xs), "the gate")
        # the side walls: at the plot's edges, from the front line back to the house's rear
        self.assertTrue(sides, "side walls")
        self.assertEqual({round(r[1], 1) for r in sides}, {4. - indiascenery.SIDE_MAX_M, 17. + indiascenery.SIDE_MAX_M})
        self.assertGreater(max(r[2] for r in sides), 20.)
        self.assertTrue(all(abs(r[4] - 90.) < 1e-6 for r in sides), "turned along the side")
        self.assertGreater(max(r[6] for r in rows), 1.0)
        self.assertTrue(all(r[6] <= max(indiascenery.WALLS.values()) + 1e-9 for r in rows))

    def test_a_house_far_behind_its_street_line_gets_no_plot_walls(self):
        # a house standing back in an open yard or lot: no U of walls out in the open ground in front of it
        house = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        with patch("furniture._h01", return_value=.3):
            near = self.rows(house)
            far = self.rows(house, back=indiascenery.FRONT_DEPTH_MAX_M - 7.8 + 1.)    # front line to face: 7.8 m + this
        self.assertTrue(near)
        self.assertEqual(far, [])

    def test_no_panel_stands_in_a_junctions_mouth(self):
        # a cross street at x 0 (edge at x 3) meets the street: the front line's panels within MOUTH_REACH_M of both
        # kerbs are left out, the wall away from the corner stays
        house = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        cross = ("cross", STREET, np.array([[0., -10., 0.], [0., 40., 0.]]), 7.78)
        with patch("furniture._h01", return_value=.3):
            plain = self.front(self.rows(house, streets=STREETS))
            every = self.rows(house, streets=[*STREETS, cross])
            rows = self.front(every)
            with patch.object(indiascenery, "MOUTH_REACH_M", 0.):
                unguarded = self.front(self.rows(house, streets=[*STREETS, cross]))
        self.assertTrue(any(r[1] < 3. + indiascenery.MOUTH_REACH_M for r in unguarded), "the corner was walled before")
        self.assertTrue(rows and all(r[1] >= 3. + indiascenery.MOUTH_REACH_M for r in rows), [r[1] for r in rows])
        self.assertTrue(any(r[1] > 12. for r in rows), "the street-side wall away from the corner stays")
        self.assertEqual([r for r in plain if r[1] > 10.], [r for r in rows if r[1] > 10.], "only the mouth changed")
        reach = 3. + indiascenery.MOUTH_REACH_M
        self.assertEqual([r for r in self.sides(every) if r[1] < reach and r[2] < reach], [], "nor a side wall's")

    def test_a_road_split_at_a_bend_keeps_its_wall_near_the_bend(self):
        # two map ways of one road meeting end to end at a 50 degree bend (a degree-2 node) are no junction: the wall
        # panels beside the bend stay, the same as when the road is one way; a third road there (a T) takes them
        house = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        bend = np.radians(-50.)
        tip = np.array([10. + 40. * np.cos(bend), 40. * np.sin(bend), 0.])
        first = np.array([[-10., 0., 0.], [10., 0., 0.]])
        second = np.array([[10., 0., 0.], tip])
        split = [("a", STREET, first, 7.78), ("b", STREET, second, 7.78)]
        whole = [("a", STREET, np.vstack([first, second[1:]]), 7.78)]
        tee = [*split, ("c", STREET, np.array([[10., 0., 0.], [10., 30., 0.]]), 7.78)]
        with patch("furniture._h01", return_value=.3):
            one = self.rows(house, streets=whole)
            two = self.rows(house, streets=split)
            junction = self.rows(house, streets=tee)
        near = lambda rows: [r for r in self.front(rows) if 10. <= r[1] <= 13.]
        self.assertTrue(near(one), "the wall beside the bend stands for one way")
        self.assertEqual(two, one, "and for two ways meeting end to end")
        self.assertFalse(near(junction), "a T junction there still drops its mouth panels")

    def test_a_stub_run_is_dropped(self):
        # a drive near the plot's left end leaves one panel between it and the end: no single stub stays
        house = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        drive = {"n": [[4.2, 0., 0.], [4.2, 13., 0.]], "w": 2.8}
        with patch("furniture._h01", return_value=.3):
            with patch.object(indiascenery, "MIN_RUN_PANELS", 1):
                stub = self.front(self.rows(house, drives=[drive]))
            rows = self.front(self.rows(house, drives=[drive]))
        self.assertTrue([r for r in stub if r[1] < 2.8], "the stub stands without the rule")
        self.assertFalse([r for r in rows if r[1] < 2.8], "no stub")
        self.assertTrue([r for r in rows if r[1] > 5.], "the rest of the wall stays")

    def test_a_plot_front_far_from_its_house_gets_no_front_wall(self):
        house = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        with patch("furniture._h01", return_value=.3):
            with patch.object(indiascenery, "ORPHAN_GAP_M", 4.):
                self.assertFalse(self.front(self.rows(house)), "7.8 m to the face: an orphan front")
            self.assertTrue(self.front(self.rows(house)))

    def test_neighbours_bound_the_plot_and_share_one_side_wall(self):
        house = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        right = rectangle(21., 12., 30., 23.)[:-1]          # 4 m gap: the plot ends halfway, at x 19
        left = rectangle(-6., 12., 2., 23.)[:-1]            # 2 m gap: at x 3
        with patch("furniture._h01", return_value=.3):
            rows = self.rows(house, others=[right, left])
        xs = [r[1] for r in self.front(rows)]
        self.assertLessEqual(max(xs), 19.)
        self.assertGreaterEqual(min(xs), 3.)
        sides = {round(r[1], 1) for r in self.sides(rows)}
        self.assertEqual(sides, {3.}, "the left side only: the right one is the neighbour's left wall")

    def test_a_short_front_or_a_touching_row_house_gets_no_wall_of_its_own(self):
        house = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        terrace = [rectangle(17., 12., 26., 23.)[:-1], rectangle(-5., 12., 4., 23.)[:-1]]
        with patch("furniture._h01", return_value=.3):
            rows = self.rows(house, others=terrace)
        self.assertTrue(rows, "a terrace house: a front wall still")
        self.assertFalse(self.sides(rows), "no room for a side wall between touching houses")
        with patch.object(indiascenery, "MIN_FRONT_M", 40.):
            with patch("furniture._h01", return_value=.3):
                self.assertFalse(self.rows(house))

    def test_nearly_every_plot_walled_whatever_the_ground(self):
        house = SimpleNamespace(door=None, seed=7, cls=None, roof="flat", floors=1)
        with patch("furniture._h01", return_value=.95):
            self.assertTrue(self.rows(house), "India: 95th percentile still walled, no garden test")
            with patch("house_regions.profile", return_value="alsace"):
                self.assertFalse(self.rows(house, country="FR"), "France: the 90 % density gate")
        with patch("furniture._h01", return_value=.98):
            self.assertFalse(self.rows(house), "the few unwalled plots")

    def test_a_drive_keeps_its_crossing_open(self):
        house = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        drive = {"n": [[2., 0., 0.], [2., 13., 0.]], "w": 2.8}
        with patch("furniture._h01", return_value=.3):
            rows = self.rows(house, drives=[drive])
        self.assertTrue(rows)
        self.assertTrue(all(abs(r[1] - 2.) > 1.4 for r in rows), "no panel across the drive")

    # the wall tells a house with a yard (in_house, indiahouses) of its line: the yard stops at the wall's inner face
    def yard_house(self, yard=8., **kw):
        st = {"yard": yard, "front": 0}
        return SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2, in_house=st, **kw), st

    def yard_rows(self, ring, house, walks=()):
        args = (FRAME, [(house, ring)], [ring], list(walks), STREETS, [], [], [])
        with patch("furniture._h01", return_value=.3):
            return fences.inferred_rows(*args, [], flat, None, country="IN")

    @staticmethod
    def reach(ring, edge, line_y):
        """The shortest way from the front wall's ends to the wall line's inner face along the
        front wall's normal, worked out on its own: the wall line is the horizontal y = line_y."""
        a, b = ring[edge], ring[(edge + 1) % len(ring)]
        along = (b - a) / np.hypot(*(b - a))
        normal = np.array([along[1], -along[0]])
        plane = line_y + indiascenery.WALL_HALF_M + indiascenery.YARD_GAP_M
        return min((p[1] - plane) / -normal[1] for p in (a, b))

    def test_the_yard_stops_at_the_wall_and_the_house_is_told(self):
        for back in (-1.8, 0., 1.2):                 # (a front wall 6 to 9 m behind the wall line)
            ring = rectangle(4., 12. + back, 17., 23. + back)[:-1]
            own = ring[0][1] - 3. - 1.                   # (indiahouses: up to 1 m from the road's edge)
            house, st = self.yard_house(yard=own)
            rows = self.yard_rows(ring, house)
            self.assertTrue(self.front(rows), back)
            self.assertTrue(st.get("walled"), back)
            self.assertAlmostEqual(st["yard"], 12. + back - self.FRONT_Y - indiascenery.WALL_HALF_M -
                                   indiascenery.YARD_GAP_M, 6, back)
            self.assertLess(st["yard"], own, back)
        # a short yard stays as it is, and is walled all the same
        house, st = self.yard_house(yard=3.)
        self.yard_rows(rectangle(4., 12., 17., 23.)[:-1], house)
        self.assertEqual((st["yard"], st["walled"]), (3., True))

    def test_a_footway_pushes_the_wall_and_the_clip_back(self):
        ring = rectangle(4., 12., 17., 23.)[:-1]
        walk = {"pts": np.array([[-10., 4.5, 0.], [35., 4.5, 0.]]), "side": 1, "caps": (True, True), "ramps": [], "w": 2.}
        house, st = self.yard_house()
        rows = self.yard_rows(ring, house, [walk])
        line_y = min(r[2] for r in rows)
        self.assertGreater(line_y, self.FRONT_Y + 1., "the wall stands behind the footway")
        self.assertAlmostEqual(st["yard"], self.reach(ring, 0, line_y), 6)
        self.assertLess(st["yard"], 7.5)

    def test_a_slanted_front_clips_at_its_nearer_end(self):
        for deg in (20., -20.):
            c, s_ = np.cos(np.radians(deg)), np.sin(np.radians(deg))
            ring = rectangle(4., 12., 17., 23.)[:-1]
            mid = ring.mean(axis=0)
            ring = (ring - mid) @ np.array([[c, s_], [-s_, c]]) + mid
            house, st = self.yard_house(yard=8.)
            rows = self.yard_rows(ring, house)
            line_y = min(r[2] for r in rows)
            self.assertAlmostEqual(line_y, self.FRONT_Y, 6)
            self.assertTrue(st["walled"], deg)
            self.assertAlmostEqual(st["yard"], min(8., self.reach(ring, 0, line_y)), 6, deg)
            self.assertLess(st["yard"], 8., "the nearer end of the slanted front sets the clip")

    def test_the_wall_half_thickness_is_the_builders_widest_part(self):
        src = (ROOT / "tools" / "build_india_walls.py").read_text(encoding="utf-8")
        pier = float(re.search(r"^PIER = ([.\d]+)", src, re.M).group(1))
        wall_t = float(re.search(r"^WALL_T = ([.\d]+)", src, re.M).group(1))
        plinth_t = float(re.search(r"^PLINTH_H, PLINTH_T = [.\d]+, ([.\d]+)", src, re.M).group(1))
        self.assertIn('box(mesh, "grey", x, 0., h + .10 + .03, PIER + .03, PIER + .03, .03)', src)
        self.assertEqual(indiascenery.WALL_HALF_M, round(max(pier + .03, wall_t, plinth_t), 6))

    def test_a_yard_cut_under_a_metre_is_dropped(self):
        ring = rectangle(4., 5.2, 17., 16.2)[:-1]            # (the face 1 m behind the line: a lawn of 0.75 m)
        house, st = self.yard_house(yard=1.)
        with patch.object(indiascenery, "FRONT_DEPTH_MAX_M", 9.):
            self.yard_rows(ring, house)
        self.assertEqual(st, {"front": 0, "walled": True})

    def test_a_yard_tree_the_wall_leaves_on_the_street_is_taken_out(self):
        ring = rectangle(4., 12., 17., 23.)[:-1]
        near, far = ["deciduous", 9., 6.5, 0., 0., 1., 3., .5], ["deciduous", 9., 9., 0., 0., 1., 3., .5]
        walk = {"pts": np.array([[-10., 5., 0.], [35., 5., 0.]]), "side": 1, "caps": (True, True), "ramps": [], "w": 3.}
        for yard in ({"yard": 8.}, {}):                     # (trees without a lawn: a yard on a slope)
            for walks, out in (([], ()), ([walk], (near,))):    # (the wall 1.2 m behind the kerb / behind a 3 m footway)
                house, st = self.yard_house()
                del st["yard"]
                st.update(yard, trees=(near, far))
                self.assertTrue(self.yard_rows(ring, house, walks))
                self.assertEqual(st.get("trees_out", ()), out)
                self.assertTrue(st["walled"])

    def test_the_tile_loses_the_trees_the_wall_took(self):
        import streetfront
        ring = rectangle(4., 12., 17., 23.)[:-1]
        near, far = ["deciduous", 9., 6.5, 0., 0., 1., 3., .5], ["deciduous", 9., 9., 0., 0., 1., 3., .5]
        house, st = self.yard_house(ring=ring, min_h=0., shop=False)
        panel, other = ["in_wall_plaster", 1., 2., 0., 0., 1., 1.8, 0.], ["deciduous", 90., 9., 0., 0., 1., 3., .5]

        def walls(*args, **kw):
            st["trees_out"] = (near,)
            return [panel]
        md = SimpleNamespace(cell=lambda *a, **k: SimpleNamespace(layers={}))
        props = [other, near, far, ["wire", [1., 2.], [3., 4.]]]
        with patch("buildings.drawn_ring", return_value=ring), patch.object(fences, "inferred_rows", walls):
            args = (FRAME, 0, 0, md, [], [ring], [(house, 0., 0.)], STREETS, [], [], flat)
            self.assertEqual(streetfront.india_walls(*args, props=props), [panel])
        self.assertEqual(props, [other, far, ["wire", [1., 2.], [3., 4.]]])

    def test_a_house_across_the_border_has_no_wall(self):
        """The tile is Indian by its centre; of its two houses only the one inside India gets a wall."""
        here, there = rectangle(4., 12., 17., 23.)[:-1], rectangle(24., 12., 37., 23.)[:-1]
        border = FRAME.enu_to_geodetic(20., 0., 0.)[1]
        index = SimpleNamespace(codes_at=lambda pts: ["IN" if lon < border else "NP" for _, lon in pts],
                                at=lambda lat, lon: "IN" if lon < border else "NP")
        houses = [SimpleNamespace(ring=r, door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2, min_h=0., shop=False)
                  for r in (here, there)]
        md = SimpleNamespace(cell=lambda *a, **k: SimpleNamespace(layers={}))

        def walls(items):
            with patch.object(countrybounds, "bundled", lambda: index), \
                    patch("furniture._h01", return_value=.3), patch("buildings.drawn_ring", side_effect=lambda s: s.ring):
                self.assertTrue(indiascenery.indian_tile(FRAME, (0., 0., 30., 30.)))
                return streetfront.india_walls(FRAME, 0, 0, md, [], [here, there], items, STREETS, [], [], flat)
        both = walls([(h, 0., 0.) for h in houses])
        self.assertTrue(both)
        self.assertEqual(both, walls([(houses[0], 0., 0.)]))
        self.assertEqual(walls([(houses[1], 0., 0.)]), [])

    def test_a_house_with_no_front_panel_is_left_alone(self):
        ring = rectangle(4., 12., 17., 23.)[:-1]
        for patched in ({"ORPHAN_GAP_M": 4.}, {"MIN_FRONT_M": 40.}):    # (every front panel filtered / no plot front)
            house, st = self.yard_house()
            with patch.multiple(indiascenery, **patched):
                self.yard_rows(ring, house)
            self.assertEqual(st, {"yard": 8., "front": 0}, patched)
        house, st = self.yard_house()
        self.yard_rows(ring, house)
        self.assertTrue(st.get("walled"), "(the control: unfiltered it is walled)")

    def test_a_yard_on_another_wall_is_left_alone(self):
        ring = rectangle(4., 12., 17., 23.)[:-1]
        house, st = self.yard_house()
        st["front"] = 2
        self.assertTrue(self.yard_rows(ring, house))
        self.assertEqual(st, {"yard": 8., "front": 2})

    def test_the_rows_do_not_depend_on_the_yard(self):
        ring = rectangle(4., 12., 17., 23.)[:-1]
        plain = SimpleNamespace(door=(0, 6.5), seed=99, cls="house", roof="flat", floors=2)
        house, _ = self.yard_house()
        a, b = self.yard_rows(ring, plain), self.yard_rows(ring, house)
        self.assertTrue(a)
        self.assertEqual(a, b)
        self.assertFalse(hasattr(plain, "in_house"), "a spec without one works as before")

    def test_off_draws_nothing_through_the_tile_gate(self):
        with patch.object(indiascenery, "ON", False):
            self.assertFalse(indiascenery.indian_tile(FRAME, BOX))


class PlotIndexTest(unittest.TestCase):
    """indian_rows tests each candidate strip against the polygons' bounds indexed once (streetfront._RingBounds):
    the same rows as with the plain lists, and no polygon's bounds recomputed per candidate."""

    def scene(self, paved, public, barriers, walks):
        houses, rings = [], []
        for i in range(3):
            ring = rectangle(4. + 20. * i, 12., 17. + 20. * i, 23.)[:-1]
            houses.append((SimpleNamespace(door=(0, 6.5), seed=99 + i, cls="house", roof="flat", floors=2), ring))
            rings.append(ring)
        streets = [("street", STREET, np.array([[-10., 0., 0.], [75., 0., 0.]]), 7.78)]
        with patch("furniture._h01", return_value=.3):
            return fences.inferred_rows(FRAME, houses, rings, walks, streets, barriers, paved, [], [], flat, None,
                                        public=public, country="IN")

    def test_the_index_changes_no_row_and_is_built_once(self):
        corner = {"corner": {}}
        outline = (np.array([[40., 4.], [44., 4.]]), np.array([[40., 6.], [44., 6.]]))
        full = ([rectangle(1., 2., 3., 9.)[:-1]], [rectangle(22., 3., 26., 6.)[:-1]],
                [np.array([[50., 2.], [50., 14.]])], [corner])
        real = streetfront._green_overlap
        for paved, public, barriers, walks in (full, ([], [], [], [])):
            seen = []

            def spy(quads, rings, walls, lines=()):
                seen.append(rings)
                return real(quads, rings, walls, lines)

            def plain(quads, rings, walls, lines=()):
                return real(quads, list(rings.rings), walls, lines)

            with patch.object(streetfront, "_walk_outline", return_value=outline):
                with patch.object(streetfront, "_green_overlap", spy):
                    indexed = self.scene(paved, public, barriers, walks)
                with patch.object(streetfront, "_green_overlap", plain):
                    listed = self.scene(paved, public, barriers, walks)
            self.assertTrue(indexed)
            self.assertEqual(indexed, listed)
            self.assertGreater(len(seen), 20, "many candidates")
            self.assertTrue(all(isinstance(r, streetfront._RingBounds) for r in seen))
            self.assertLessEqual(len({id(r) for r in seen}), 3, "houses, ground, corners: each indexed once")


class MappedBoundarySwitchTest(unittest.TestCase):
    """BNE_MAPPED_BOUNDARIES with an Indian tile: India's mapped walls are its own panels, not a mesh as well."""

    def test_india_rows_are_taken_out_of_the_boundary_meshes(self):
        row, seen = ["in_wall_brick", 1., 2., 0., 0., 1., 1.7, 0.], {}

        def rows_of(frame, infra_fn, box, elev, carriageways=(), country="FR"):
            seen["country"] = country
            return [row], {"one"}

        def tile(*a, exclude_fids=(), hedge_props=None):
            seen["excluded"] = set(exclude_fids)
            return {}, None, frozenset()

        with patch.object(fences, "MAPPED_BOUNDARIES_ON", True), patch.object(fences, "french_rows", rows_of), \
                patch.object(barriers, "tile", tile):
            got = barriers.for_tile(FRAME, 0, 0, None, None, BOX, flat, [], [], indian=True)
        self.assertEqual(seen, {"country": "IN", "excluded": {"one"}})
        self.assertEqual(got.french, ([row], {"one"}))


class MappedWallTest(unittest.TestCase):
    def test_a_mapped_wall_takes_the_indian_panels(self):
        wall = feature([[0., 10.], [10., 10.]], "wall", mapgeom.LINE, {"material": "brick"})
        self.assertFalse(fences.rows(FRAME, lambda _: wall, BOX, flat), "stock: a mapped wall is dropped")
        rows = fences.rows(FRAME, lambda _: wall, BOX, flat, indian=True)
        self.assertTrue(rows)
        self.assertTrue(all(r[0] == "in_wall_brick" and abs(r[2] - 10.) < .02 for r in rows))
        fence = feature([[0., 10.], [10., 10.]], "fence", mapgeom.LINE, {})
        rows = fences.rows(FRAME, lambda _: fence, BOX, flat, indian=True)
        self.assertTrue(rows and all(r[0] == "in_wall_grill" for r in rows))

    def test_tall_walls_and_hedges_stay_with_the_stock_pass(self):
        tall = feature([[0., 10.], [10., 10.]], "wall", mapgeom.LINE, {"material": "brick"})
        tall.attrs["height"] = np.array([3.5])
        self.assertFalse(fences.rows(FRAME, lambda _: tall, BOX, flat, indian=True))
        hedge = feature([[0., 10.], [10., 10.]], "hedge", mapgeom.LINE, {})
        self.assertFalse(fences.rows(FRAME, lambda _: hedge, BOX, flat, indian=True))

    def test_a_mapped_wall_across_the_carriageway_is_left_out(self):
        across = feature([[5., -3.], [5., 3.]], "wall", mapgeom.LINE, {"material": "brick"})
        rows = fences.rows(FRAME, lambda _: across, BOX, flat, indian=True, roads=STREETS)
        self.assertTrue(all(abs(r[2]) > 3. for r in rows))


class FurnitureTest(unittest.TestCase):
    """Poles, street lights and stop signs in India, whatever the regional-poles mode."""
    ALSACE = geodesy.EnuFrame(48.82, 7.78)

    def test_poles_in_india_are_concrete_the_rest_as_the_mode_says(self):
        import poleprofiles as pp
        self.assertIs(pp.selector(None, FRAME)("fid", 0., 0., 0.), pp.IN_POLE, "mode off: India's pole still")
        self.assertIs(pp.selector(None, self.ALSACE)("fid", 0., 0., 0.), pp.STOCK, "mode off elsewhere: stock")
        self.assertIs(pp.selector(None, None)("fid", 0., 0., 0.), pp.STOCK, "no frame: as before")
        europe = pp.geographic_profile("europe")
        self.assertIs(pp.selector(europe, FRAME)("fid", 0., 0., 0.), pp.IN_POLE, "mode europe: India's pole")
        self.assertEqual(pp.IN_POLE.group, "pole_concrete_recessed")
        with patch.object(indiascenery, "ON", False):
            self.assertIs(pp.selector(None, FRAME)("fid", 0., 0., 0.), pp.STOCK, "off: stock")

    def test_mapped_poles_in_india_are_concrete_too(self):
        import mappedpoles
        import poleprofiles as pp
        from test_mapped_poles import infrastructure, line, pole

        def built(frame, half=20.):
            props, wires = [], []
            records = [pole("n1", -half), pole("n2", half), line([[-half, 10.], [half, 10.]])]
            mappedpoles.place(frame, (-100., -100., 100., 100.), [infrastructure(frame, records)],
                              lambda la, lo: np.zeros(np.shape(la)), props, wires, None, everywhere=True)
            return [r[0] for r in props], [r[6] for r in props], len(wires)
        groups, heights, wires = built(FRAME)
        self.assertEqual((groups, heights), ([pp.IN_POLE.group] * 2, [pp.IN_POLE.height] * 2))
        self.assertEqual(wires, len(pp.IN_POLE.wire_anchors), "its wires hang from its own anchors")
        self.assertEqual(built(FRAME, 65.)[2], wires, "a 130 m span across the fields keeps them")
        self.assertEqual(built(self.ALSACE)[0], [pp.STOCK.group] * 2, "elsewhere: the stock pole")
        with patch.object(indiascenery, "ON", False):
            self.assertEqual(built(FRAME)[0], [pp.STOCK.group] * 2, "off: stock")

    def test_lamps_in_india_are_local_posts(self):
        import citylamps
        import poleprofiles as pp
        self.assertEqual(pp.lamp_country_selector(None, FRAME)(0., 0., 0.), "IN")
        self.assertIsNone(pp.lamp_country_selector(None, self.ALSACE)(0., 0., 0.), "mode off elsewhere: stock")
        self.assertEqual(pp.lamp_country_selector(pp.geographic_profile("poles"), FRAME)(0., 0., 0.), "IN")
        rows = citylamps.localize([["streetlight", 1., 2., 3., 90., 1., 9., 0.]], lambda x, y, z: "IN")
        self.assertIn(rows[0][0], citylamps.GROUPS)
        groups = {citylamps.group_for("IN", float(i), 0.) for i in range(200)}
        self.assertEqual(groups, set(citylamps.GROUPS), "steel mostly, some concrete")
        self.assertLess(sum(citylamps.group_for("IN", float(i), 0.) == citylamps.G_CONCRETE for i in range(400)), 140)

    def test_stop_signs_in_india_are_the_vienna_octagon(self):
        stop = ["stop", 1., 2., 3., 90., 1., 2.1, 0.]
        other = ["giveway", 1., 2., 3., 90., 1., 2.1, 0.]
        rows = indiascenery.furniture_rows([stop, other], FRAME)
        self.assertEqual(rows[0], ["eu_stop_vienna", 1., 2., 3., 90., 1., 2.506, 0.])
        self.assertEqual(rows[1], other)
        self.assertEqual(indiascenery.furniture_rows([stop], self.ALSACE), [stop], "Alsace: the European pass's")
        self.assertEqual(indiascenery.furniture_rows([stop], None), [stop])
        with patch.object(indiascenery, "ON", False):
            self.assertEqual(indiascenery.furniture_rows([stop], FRAME), [stop])

    def test_the_tile_key_carries_the_version_when_on(self):
        import blockworker
        self.assertEqual(blockworker._india_scenery_key(), indiascenery.VERSION)
        with patch.object(indiascenery, "ON", False):
            self.assertIsNone(blockworker._india_scenery_key())


class StoneTest(unittest.TestCase):
    """Kilometre stones (indiascenery.stones): a rural highway along x, 7 m wide; the left verge (left-hand traffic) at
    y = 3.5 + STONE_OUT_M."""
    ALSACE = geodesy.EnuFrame(48.82, 7.78)
    LINE = np.array([[0., 0., 0.], [2500., 0., 0.], [5000., 0., 0.]])
    BOX = (-10., -50., 5010., 50.)

    def road(self, cls="trunk", urban=False, fid="nh-48", **kw):
        return (fid, roads.Spec(7., "paved", urban, cls, **kw), self.LINE, 0.)

    def test_a_rural_highway_gets_a_stone_every_kilometre_on_its_left_verge(self):
        rows = indiascenery.stones([self.road()], self.BOX, FRAME)
        self.assertGreaterEqual(len(rows), 4)
        self.assertTrue(all(r[0] == "in_kmstone_nh" for r in rows))
        xs = sorted(r[1] for r in rows)
        self.assertTrue(all(abs(b - a - indiascenery.STONE_EVERY_M) < .02 for a, b in zip(xs, xs[1:])))
        self.assertTrue(all(abs(r[2] - (3.5 + indiascenery.STONE_OUT_M)) < 1e-6 for r in rows), "the left verge")
        self.assertTrue(all(r[4] == 270. and r[6] == indiascenery.STONE_H for r in rows), "its face to the road")
        self.assertEqual(rows, indiascenery.stones([self.road()], self.BOX, FRAME), "deterministic")
        sh = indiascenery.stones([self.road("primary")], self.BOX, FRAME)
        self.assertTrue(sh and all(r[0] == "in_kmstone_sh" for r in sh), "a State Highway's green top")
        # a one-way carriageway against its geometry: the left of its travel
        back = indiascenery.stones([self.road(dir=-1)], self.BOX, FRAME)
        self.assertTrue(back and all(abs(r[2] + 3.5 + indiascenery.STONE_OUT_M) < 1e-6 for r in back))

    def test_none_at_a_junction(self):
        rows = indiascenery.stones([self.road()], self.BOX, FRAME)
        x = rows[1][1]            # a side road ending on the highway at the second stone's station: that stone goes
        side = ("side", roads.Spec(5.5, "paved", False, "tertiary"), np.array([[x, -200., 0.], [x, 0., 0.]]), 0.)
        rest = indiascenery.stones([self.road(), side], self.BOX, FRAME)
        self.assertEqual(len(rest), len(rows) - 1)
        self.assertTrue(all(abs(r[1] - x) > indiascenery.STONE_JUNCTION_M for r in rest))
        far = ("side", side[1], np.array([[x + 60., -200., 0.], [x + 60., 0., 0.]]), 0.)
        self.assertEqual(indiascenery.stones([self.road(), far], self.BOX, FRAME), rows, "60 m off: no change")

    def test_district_town_and_slip_roads_get_none(self):
        for road in (self.road("secondary"), self.road(urban=True), self.road(link=True)):
            self.assertEqual(indiascenery.stones([road], self.BOX, FRAME), [], road[1])

    def test_none_outside_india_or_when_off(self):
        self.assertEqual(indiascenery.stones([self.road()], self.BOX, self.ALSACE), [])
        self.assertEqual(indiascenery.stones([self.road()], self.BOX, None), [])
        with patch.object(indiascenery, "ON", False):
            self.assertEqual(indiascenery.stones([self.road()], self.BOX, FRAME), [])

    def test_clear_of_other_props_and_of_the_carriageways(self):
        rows = indiascenery.stones([self.road()], self.BOX, FRAME)
        other = ["pole_concrete_recessed", rows[0][1] + .5, rows[0][2], 0., 0., 1., 8.5, 0.]
        kept = indiascenery.stones([self.road()], self.BOX, FRAME, others=[other])
        self.assertEqual(kept, rows[1:])
        crossing = ("x", roads.Spec(7., "paved", False, "residential"),
                    np.array([[rows[1][1], -40., 0.], [rows[1][1], 40., 0.]]), 0.)
        kept = indiascenery.stones([self.road(), crossing], self.BOX, FRAME)
        self.assertNotIn(rows[1], kept, "not on a crossing road")
        self.assertIn(rows[0], kept)

    def test_furniture_places_them_in_india_only(self):
        import furniture
        stones = [r for r in furniture.place([self.road()], [], self.BOX, pole_frame=FRAME)
                  if r[0].startswith("in_kmstone_")]
        self.assertEqual(stones, indiascenery.stones([self.road()], self.BOX, FRAME))
        self.assertFalse([r for r in furniture.place([self.road()], [], self.BOX, pole_frame=self.ALSACE)
                          if r[0].startswith("in_kmstone_")])
        self.assertTrue(all(g in furniture.COLLISION_BOXES for g in indiascenery.STONE_GROUPS.values()))


class KerbTest(unittest.TestCase):
    """Black-and-yellow kerbs (indiascenery.paint_kerbs, sidewalks.IN_KERB) on the medians, junctions and islands."""
    RUN = np.array([[0., 5., 0.], [20., 5., 0.], [40., 5., 0.]])

    def walks(self):
        corner = {"arc": np.array([[0., 0., 0.], [1., 1., 0.], [2., 3., 0.]]), "inward": np.zeros((3, 2)),
                  "outer": np.zeros((3, 3))}
        return [{"pts": self.RUN, "side": 1, "caps": (True, True), "ramps": [], "w": 2., "median": True},
                {"pts": self.RUN, "side": 1, "caps": (True, True), "ramps": [], "w": 2., "fid": "road"},
                {"corner": corner}, {"pts": self.RUN, "side": 1, "fid": "island"},
                {"disc": {"ring": np.zeros((3, 3))}, "fid": "island"}]

    def test_medians_junctions_and_islands_are_painted_in_india(self):
        walks = self.walks()
        self.assertEqual(indiascenery.paint_kerbs(walks, FRAME, BOX), 3)
        self.assertEqual([w.get("paint") for w in walks], ["in", None, "in", "in", None], "the footway's plain")
        for frame in (FurnitureTest.ALSACE, None):
            walks = self.walks()
            self.assertEqual(indiascenery.paint_kerbs(walks, frame, BOX), 0)
            self.assertFalse(any("paint" in w for w in walks))
        with patch.object(indiascenery, "ON", False):
            self.assertEqual(indiascenery.paint_kerbs(self.walks(), FRAME, BOX), 0)

    def test_a_painted_kerb_is_drawn_in_the_banded_material(self):
        import sidewalks
        self.assertEqual(sidewalks.MATERIALS[-1], sidewalks.IN_KERB)
        self.assertEqual(sidewalks.TOWN_MATERIALS[-1], sidewalks.IN_KERB)
        self.assertEqual(sidewalks.MATERIALS[7], "bne_sidewalk_sett", "no index before it moved")
        self.assertEqual(sidewalks.TOWN_MATERIALS[sidewalks.TOWN_PAVERS], "italy_sidewalk_tiles")
        meshes = []
        for paint in (None, "in"):
            b = sidewalks.Builder((0., 0., 0.))
            b.add_walk({"pts": self.RUN, "side": 1, "caps": (True, True), "ramps": [], "w": 2., "median": True,
                        "paint": paint}, 2.5)
            meshes.append((b.arrays(), b.materials.index(sidewalks.IN_KERB)))
        (P, T, UV, M), k = meshes[0]
        self.assertNotIn(k, M, "unpainted: the stock curbs")
        (P2, T2, UV2, M2), k = meshes[1]
        np.testing.assert_array_equal(P, P2)
        np.testing.assert_array_equal(M2 == k, M == 0, "the curb strip, and only it")
        curb = np.unique(T2[M2 == k])
        # u in IN_KERB_PERIOD_M along the kerb: the 40 m run spans 40 periods (a yellow and a black band each)
        self.assertAlmostEqual(float(UV2[curb, 0].max() - UV2[curb, 0].min()), 40. / sidewalks.IN_KERB_PERIOD_M,
                               places=3)


class ShelterTest(unittest.TestCase):
    def test_india_takes_the_rcc_shelter(self):
        import shelters
        for lat in (28.6, 12.9):        # (north and south of the tropic: one shelter for the country)
            d = shelters.shelter_for("IN", lat)
            self.assertEqual(d.group, indiascenery.SHELTER_GROUP)
            self.assertEqual(tuple(d[1:]), indiascenery.SHELTER_DIMS)
        self.assertIs(shelters.shelter_for("BD", 23.0), shelters.SHELTERS["tropics"], "not its neighbours")
        self.assertIs(shelters.shelter_for("NP", 27.7), shelters.SHELTERS["other"])

    def test_off_keeps_the_stock_shelters(self):
        import shelters
        with patch.object(indiascenery, "ON", False):
            self.assertIs(shelters.shelter_for("IN", 28.6), shelters.SHELTERS["other"])
            self.assertIs(shelters.shelter_for("IN", 12.9), shelters.SHELTERS["tropics"])


class CatalogTest(unittest.TestCase):
    def test_props_catalog_shapes_and_materials(self):
        lua = (ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/inPropAssets.lua").read_text(encoding="utf-8")
        groups = {m[0]: (m[1], float(m[2])) for m in re.findall(r"(in_\w+) = \{ '([^']+)', ([\d.]+), \d+ \}", lua)}
        heights = {**{g: indiascenery.STONE_H for g in indiascenery.STONE_GROUPS.values()},
                   indiascenery.SHELTER_GROUP: indiascenery.SHELTER_DIMS[4]}
        self.assertEqual(set(groups), set(heights))
        for group, (path, h) in groups.items():
            self.assertEqual(h, heights[group], group)
            dae = ROOT / "mod/beamng_earth" / (path.lstrip("/") + ".dae")
            self.assertTrue(dae.exists(), path)
            defined = json.loads((dae.parent / "main.materials.json").read_text(encoding="utf-8"))
            used = set(re.findall(r'<material id="[^"]+" name="([^"]+)"', dae.read_text(encoding="utf-8")))
            self.assertTrue(used and used <= set(defined), (group, used - set(defined)))
        trees = (ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/trees.lua").read_text(encoding="utf-8")
        self.assertIn("require('beamngEarth/inPropAssets')", trees)
        self.assertIn("beamngEarth/in_stones'", trees)
        self.assertIn("beamngEarth/in_shelters'", trees)

    def test_kerb_material_and_its_texture(self):
        import sidewalks
        sys.path.insert(0, str(ROOT))           # (modtextures.py: the repository's root)
        import modtextures
        kerbs = ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/in_kerbs"
        stage = json.loads((kerbs / "main.materials.json").read_text(encoding="utf-8"))[sidewalks.IN_KERB]["Stages"][0]
        rel = stage["baseColorMap"].lstrip("/")
        self.assertTrue(rel.endswith(".dds"))
        self.assertIn(rel, modtextures.manifest(), "made at install from its source")
        roads_lua = (ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/roads.lua").read_text(encoding="utf-8")
        self.assertIn("beamngEarth/in_kerbs/main.materials.json'", roads_lua)


    def test_lua_catalog_and_shapes_match_the_module(self):
        lua = (ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/inWallAssets.lua").read_text(encoding="utf-8")
        groups = {m[0]: (m[1], float(m[2])) for m in re.findall(r"(in_wall_\w+) = \{ '([^']+)', ([\d.]+) \}", lua)}
        self.assertEqual(set(groups), {"in_wall_" + s for s in indiascenery.WALLS})
        for style, height in indiascenery.WALLS.items():
            path, h = groups["in_wall_" + style]
            self.assertEqual(h, height)
            self.assertTrue((ROOT / "mod/beamng_earth" / (path.lstrip("/") + ".dae")).exists(), path)
        trees = (ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/trees.lua").read_text(encoding="utf-8")
        self.assertIn("require('beamngEarth/inWallAssets')", trees)
        self.assertIn("beamngEarth/in_walls'", trees)


if __name__ == "__main__":
    unittest.main()
