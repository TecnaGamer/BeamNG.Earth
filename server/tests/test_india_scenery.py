"""India's compound walls (server/indiascenery.py): the gate, the palette, the inferred and mapped rows, the catalog."""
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

    def rows(self, house, drives=(), photo=None, country="IN", others=()):
        ring = rectangle(4., 12., 17., 23.)[:-1]
        rings = [ring, *others]
        args = (FRAME, [(house, ring)], rings, [], STREETS, [], [], [])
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

    def test_off_draws_nothing_through_the_tile_gate(self):
        with patch.object(indiascenery, "ON", False):
            self.assertFalse(indiascenery.indian_tile(FRAME, BOX))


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
        self.assertEqual(blockworker._india_key(), indiascenery.VERSION)
        with patch.object(indiascenery, "ON", False):
            self.assertIsNone(blockworker._india_key())


class CatalogTest(unittest.TestCase):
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
