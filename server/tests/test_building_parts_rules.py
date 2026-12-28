"""Building parts judged as pieces of their building (streets.gl comparison 2026-11-14): siblings' material and colour
only from a majority, no sheds / houses / masts by a part's own size, tiny tall parts and thin parts kept, crowns in
metal, one spire per church on its tower part, the skyline's body under a dome or a tower, domes over any outline
(earthfast.dome_roof). Plus the landmarks the comparison measured, from a small fixture of their Overture rows
(release 2026-10-21.0: the Empire State Building, the Chrysler Building, Trinity Church, the US Capitol, One World
Trade Center) as regression checks: no network."""
import json
import math
import sys
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import buildings as bld  # noqa: E402
import geodesy  # noqa: E402
from polygon import Path as PolyPath  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "landmark_parts.json"
FLAT = staticmethod(lambda la, lo: np.zeros(np.shape(la)))
STR_KEYS = {"class", "subtype", "roof_shape", "name", "facade_material", "facade_color", "roof_material", "roof_color",
            "roof_orientation", "src_dataset", "src_record", "building_id"}


class Feats:
    """A buildings / building_parts layer as tile_buildings reads it: ids, kind, attrs, parts(i) (lon, lat rings)."""

    def __init__(self, ids, rings, attrs):
        self.ids = np.array(ids, object)
        self.kind = np.full(len(ids), 3, np.uint8)
        self.rings = [np.asarray(r, np.float64) for r in rings]
        self.attrs = {}
        for k, v in attrs.items():
            if k in STR_KEYS:
                self.attrs[k] = np.array(["" if x is None else str(x) for x in v], object)
            else:
                self.attrs[k] = np.array([np.nan if x is None else float(x) for x in v], np.float64)

    def parts(self, i):
        return [[self.rings[i]]]


def layers_of(rec):
    """(buildings, parts) layers of one fixture record."""
    b = rec["building"]
    bkeys = [k for k in b if k not in ("id", "ring", "osm_start_date")]
    blayer = Feats([b["id"]], [b["ring"]], {k: [b[k]] for k in bkeys})
    pkeys = sorted({k for p in rec["parts"] for k in p if k not in ("id", "ring")})
    players = Feats([p["id"] for p in rec["parts"]], [p["ring"] for p in rec["parts"]],
                    {k: [p.get(k) for p in rec["parts"]] for k in pkeys})
    return blayer, players


def frame_and_lonlat(lat=40.0, lon=-74.0):
    f = geodesy.EnuFrame(lat, lon)

    def ll(x, y, w, d):
        e = np.array([x, x + w, x + w, x, x], np.float64)
        n = np.array([y, y, y + d, y + d, y], np.float64)
        la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
        return np.stack([lo, la], 1)
    return f, ll


def city(fn):
    """A test in a city core (tile coverage: not a small town, dense), as the landmarks' tiles are."""
    def run(self, *a, **kw):
        with unittest.mock.patch.object(bld, "TOWN_COVERAGE", -1.0), \
                unittest.mock.patch.object(bld, "BRICK_WALK_COVERAGE", -1.0):
            return fn(self, *a, **kw)
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


def tile(f, blayer, players, **kw):
    return bld.tile_buildings(f, -256, -256, 256, 256, [blayer], FLAT.__func__, part_layers=[players], **kw)


def base(look):
    return str(look).split("|")[0]


def top(spec):
    return float(spec.min_h or 0.0) + float(spec.height)


class PartRulesTest(unittest.TestCase):
    def _building(self, parts, height=100.0, cls="office", **battrs):
        """A 40 x 40 m building with parts [(x, y, w, d, attrs)] (own attrs: height, min_height, ...)."""
        f, ll = frame_and_lonlat()
        b = Feats(["B"], [ll(-20, -20, 40, 40)], {"class": [cls], "height": [height], "min_height": [None],
                                                  "src_dataset": ["OpenStreetMap"],
                                                  **{k: [v] for k, v in battrs.items()}})
        keys = sorted({k for p in parts for k in p[4]} | {"height", "min_height", "num_floors", "min_floor"})
        pl = Feats([f"p{i}" for i in range(len(parts))], [ll(*p[:4]) for p in parts],
                   {"building_id": ["B"] * len(parts), **{k: [p[4].get(k) for p in parts] for k in keys}})
        return f, b, pl

    @city
    def test_siblings_material_only_from_a_majority(self):
        """One part of four mapped concrete (the Empire State Building's base): the others keep their own look; two of
        four mapped metal (New York by Gehry's parts): the bare ones take it."""
        parts = [(-20, -20, 40, 40, {"height": 17.0, "facade_material": "concrete"}),
                 (-15, -15, 30, 30, {"height": 60.0, "min_height": 17.0}),
                 (-10, -10, 20, 20, {"height": 90.0, "min_height": 60.0}),
                 (-5, -5, 10, 10, {"height": 100.0, "min_height": 90.0})]
        items = tile(*self._building(parts))
        concrete = [s for s, _, _ in items if base(s.facade) == "bne_bridge_concrete"]
        self.assertEqual(len(concrete), 1, "only the part mapped concrete")
        parts[1][4]["facade_material"] = "concrete"
        items = tile(*self._building(parts))
        self.assertEqual(sum(base(s.facade) == "bne_bridge_concrete" for s, _, _ in items), 4, "half of them: all")

    @city
    def test_siblings_stone_from_any_share(self):
        """The Palais de Justice, Paris: a sixth of its parts mapped stone, the rest bare: all stone (only the stones
        spread from a minority; the Empire State Building's concrete base does not, above)."""
        parts = [(-20, -20, 40, 40, {"height": 20.0, "facade_material": "stone"})] + \
            [(-20 + 8 * i, 20, 8, 10, {"height": 18.0}) for i in range(5)]
        items = tile(*self._building(parts, height=20.0, cls="civic"))
        self.assertTrue(all(base(s.facade) in (bld.STONE, bld.STONE_RUBBLE) for s, _, _ in items),
                        [s.facade for s, _, _ in items])

    @city
    def test_siblings_colour_only_from_a_majority(self):
        parts = [(-20, -20, 40, 40, {"height": 20.0}), (-15, -15, 30, 30, {"height": 40.0, "min_height": 20.0}),
                 (-2, -2, 4, 4, {"height": 50.0, "min_height": 40.0, "facade_color": "#40484A"})]
        items = tile(*self._building(parts, height=50.0, cls="government"))
        dyed = [s for s, _, _ in items if "0.251_0.282_0.290" in str(s.facade)]
        self.assertEqual(len(dyed), 1, "the statue alone")

    @city
    def test_a_small_part_is_no_shed_house_or_row(self):
        """A lantern ring of 30 m² at 67 m on a 90 m building: the building's walls, not a shed's siding or a
        house's."""
        parts = [(-20, -20, 40, 40, {"height": 60.0}),
                 (-2.7, -2.7, 5.5, 5.5, {"height": 70.0, "min_height": 67.0, "facade_material": "stone"}),
                 (-2.7, -2.7, 5.5, 5.5, {"height": 30.0})]
        items = tile(*self._building(parts, height=90.0, cls="government"))
        small = [s for s, _, _ in items if abs(bld._area2(s.ring)) / 2 < 40]
        self.assertEqual(len(small), 2)
        for s in small:
            self.assertNotIn(base(s.facade), (bld.SIDING, bld.STUCCO), s.facade)
            self.assertNotIn(s.cls, ("shed", "elevator"))
            self.assertFalse(s.porch)
        self.assertEqual(base(max(small, key=top).facade), bld.STONE, "its mapped stone")

    @city
    def test_a_slender_part_is_a_mast_only_at_the_building_top(self):
        """The Chrysler Building's 185 m wings on 32 m² are walls with windows; its needle to the top is a mast."""
        parts = [(-20, -20, 40, 40, {"height": 199.0}),
                 (20, -3, 5.6, 5.6, {"height": 185.0}),
                 (-1, -1, 2, 2, {"height": 319.0, "min_height": 272.0, "roof_shape": "pyramidal", "roof_height": 40.0}),
                 (-5, -5, 10, 10, {"height": 272.0, "min_height": 199.0})]
        items = tile(*self._building(parts, height=319.0, cls=""))
        wing = [s for s, _, _ in items if abs(top(s) - 185.0) < 0.5]
        self.assertEqual(len(wing), 1)
        self.assertNotEqual(wing[0].cls, "mast")
        self.assertNotEqual(wing[0].windows, False)
        needle = [s for s, _, _ in items if (s.min_h or 0) >= 271]
        self.assertEqual([s.cls for s in needle], ["mast"])

    @city
    def test_a_slender_part_from_the_ground_is_no_mast(self):
        """The Plaza's chimney stacks and turrets: parts of 17-81 m² mapped from the ground to just over its 85 m roof
        (no min_height) were bare steel masts; they are its walls. The same stack standing on the roof is one."""
        parts = [(-20, -20, 40, 40, {"height": 85.0}),
                 (14, 14, 5, 5, {"height": 92.0}),
                 (-19, 14, 4, 4, {"height": 93.0, "roof_shape": "pyramidal", "roof_height": 2.0})]
        items = tile(*self._building(parts, height=85.0, cls="hotel"))
        stacks = [s for s, _, _ in items if top(s) > 86.0]
        self.assertEqual(len(stacks), 2)
        self.assertFalse([s for s in stacks if s.cls == "mast"], [s.cls for s in stacks])
        self.assertTrue(all(s.windows is not False and s.facade == items[0][0].facade for s in stacks),
                        [s.facade for s in stacks])
        parts[1][4]["min_height"] = 85.0
        parts[1][4]["height"] = 135.0
        items = tile(*self._building(parts, height=135.0, cls="hotel"))
        self.assertEqual([s.cls for s, _, _ in items if top(s) > 130.0], ["mast"], "on the roof: a mast")

    def test_mapped_roof_colour_on_every_roof_shape(self):
        """A mapped roof colour (a name, as OSM has it) is the roof's look and the colour its slopes are drawn in, on a
        part of a tower or a building of its own, over any mapped roof material and roof shape: the Plaza's DarkGreen
        mansard, skillions, gables and domes (LandmarkRegressionTest.test_mapped_roof_colour_on_every_part)."""
        ring = bld.clean_ring(np.array([(0, 0), (14, 0), (14, 9), (0, 9)], np.float64))
        for shape in ("flat", "skillion", "gabled", "hipped", "pyramidal", "dome", "onion", "mansard", "gambrel",
                      "round", "half-hipped", "saltbox"):
            for whole in ({"building_height": 95.0, "_part_min": 0.0, "height": 85.0}, {"height": 20.0}):
                for rm in ("roof_tiles", "", "slate", "copper", "metal"):
                    s = bld.plan(ring, dict({"class": "hotel", "roof_shape": shape, "roof_height": 6.0,
                                             "roof_material": rm, "roof_color": "DarkGreen"}, **whole),
                                 lat=40.76, lon=-73.97)
                    c = bld._sky_colour(s.roof_mat, 1.0)
                    self.assertTrue(c[1] > c[0] + 10 and c[1] > c[2], (shape, rm, s.roof_mat))
                    P, _uv, T, _m, _mats, C = bld.build([(s, 0.0, 0.0)])
                    cv = np.asarray(C, np.int64)[T[:, 0]]
                    tri = P[T[(cv[:, 1] > cv[:, 0] + 10) & (cv[:, 1] > cv[:, 2])]]
                    area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum()
                    self.assertGreaterEqual(area, 0.8 * 14 * 9, (shape, rm, whole, "its roof drawn green"))

    def test_a_slender_part_mapped_steel_is_a_mast_anywhere(self):
        s = bld.plan(bld.clean_ring(np.array([(0, 0), (4, 0), (4, 4), (0, 4)], np.float64)),
                     {"class": "", "height": 60.0, "facade_material": "steel", "building_height": 200.0,
                      "_part_min": 0.0})
        self.assertEqual(s.cls, "mast")

    def test_a_mast_takes_its_mapped_colour(self):
        """The Palace of Culture's spire (mapped #F2C200) is gold; a mast with no colour mapped stays MAST_RGB."""
        ring = bld.clean_ring(np.array([(0, 0), (4, 0), (4, 4), (0, 4)], np.float64))
        at = {"class": "", "height": 60.0, "facade_material": "metal", "building_height": 200.0, "_part_min": 0.0}
        gold = bld.plan(ring, dict(at, facade_color="#F2C200"))
        plain = bld.plan(ring, dict(at))
        self.assertEqual(gold.cls, "mast")
        self.assertEqual(plain.cls, "mast")
        self.assertEqual(bld.LOOKS[gold.facade][1], bld.parse_color("#F2C200"))
        self.assertEqual(bld.LOOKS[plain.facade][1], bld.MAST_RGB)

    @city
    def test_a_heightless_part_under_an_outline_that_is_its_parts_top(self):
        """The Palace of Culture, Warsaw: Overture's outline is 237 m, the spire's top; a part without a height (the
        606 m² roof by the tower) was a 0-237 m prism. It takes the lowest part's top; under an outline clearly taller
        than every known part (a church's heightless tower) it still takes the outline's."""
        parts = [(-20, -20, 40, 40, {"height": 18.0}), (-3, -3, 6, 6, {"height": 237.0, "min_height": 200.0}),
                 (14, 14, 5, 5, {})]
        items = tile(*self._building(parts, height=237.0))
        small = [s for s, _, _ in items if abs(bld._area2(s.ring)) / 2 < 40 and top(s) < 100.0]
        self.assertEqual(len(small), 1)
        self.assertLessEqual(top(small[0]), 18.0 + 1e-6)
        items = tile(*self._building(parts, height=300.0))
        heightless = [s for s, _, _ in items if abs(bld._area2(s.ring)) / 2 < 40 and top(s) > 250.0]
        self.assertEqual([round(top(s)) for s in heightless], [300], "outline clearly above the parts: old fill")

    @city
    def test_a_heightless_main_body_under_a_taller_spire_keeps_the_outline(self):
        """An 80 m outline, a heightless main body, an 8 m annex and an elevated spire topping out at 100 m (more than
        the tolerance over the outline): the main body still fills to the outline's 80 m, not the annex's 8 m."""
        parts = [(-20, -20, 40, 40, {}), (30, 30, 10, 10, {"height": 8.0}),
                 (-3, -3, 6, 6, {"height": 100.0, "min_height": 60.0})]
        items = tile(*self._building(parts, height=80.0))
        body = [s for s, _, _ in items if abs(bld._area2(s.ring)) / 2 > 1000]
        self.assertEqual([round(top(s)) for s in body], [80])

    @city
    def test_tiny_parts_left_out_unless_tall(self):
        parts = [(-20, -20, 40, 40, {"height": 30.0}),
                 (-0.45, -0.45, 0.9, 0.9, {"height": 77.0, "min_height": 30.0}),     # 0.8 m², 47 m: a needle
                 (10, 10, 1.5, 1.5, {"height": 33.0, "min_height": 30.0})]           # 2.25 m², 3 m: a vent
        items = tile(*self._building(parts, height=77.0))
        tops = sorted(round(top(s)) for s, _, _ in items)
        self.assertEqual(tops, [30, 77], "the needle kept, the vent left out")

    def test_a_thin_part_keeps_its_thickness(self):
        a = {"height": np.array([1.0, 142.0, 5.0]), "min_height": np.array([np.nan, 141.0, 5.0]),
             "num_floors": np.array([np.nan] * 3), "min_floor": np.array([np.nan] * 3)}
        self.assertEqual(bld._part_heights(a, 0), (1.0, 0.0), "a 1 m terrace")
        self.assertEqual(bld._part_heights(a, 1), (1.0, 141.0), "a 1 m cornice band")
        self.assertIsNone(bld._part_heights(a, 2), "no thickness: no height of its own")

    def test_a_tall_buildings_crown_is_metal(self):
        ring = bld.clean_ring(np.array([(0, 0), (6, 0), (6, 12), (0, 12)], np.float64))
        s = bld.plan(ring, {"class": "", "height": 10.0, "roof_shape": "round", "roof_height": 4.0,
                            "building_height": 260.0, "_part_min": 250.0})
        self.assertEqual(base(s.roof_mat), bld.ROOF_METAL)
        house = bld.plan(ring, {"class": "house", "roof_shape": "gabled"}, lat=40.0, lon=-74.0)
        self.assertNotEqual(base(house.roof_mat), bld.ROOF_METAL, "(a house keeps the region's roofs)")

    @city
    def test_one_spire_on_the_church_tower(self):
        """A church in parts: no steeple on each part; a spire over its tower part (the tallest flat part, square)."""
        parts = [(-20, -8, 40, 16, {"height": 21.0, "roof_shape": "gabled", "roof_height": 4.0}),   # nave
                 (-20, -14, 40, 6, {"height": 12.0}), (-20, 8, 40, 6, {"height": 12.0}),             # aisles
                 (20, -5, 10, 10, {"height": 41.0}),                                                   # tower
                 (20, -5, 1.0, 1.0, {"height": 48.0, "min_height": 41.0, "roof_shape": "pyramidal"})]  # pinnacle
        f, b, pl = self._building(parts, height=None, cls="church")
        items = tile(f, b, pl)
        st = [s for s, _, _ in items if s.steeple]
        self.assertEqual(len(st), 1)
        self.assertEqual(st[0].steeple, bld.STEEPLE_TOP)
        self.assertAlmostEqual(top(st[0]), 41.0, delta=0.01)
        P = bld.build([(st[0], 0.0, 0.0)])[0]
        self.assertAlmostEqual(P[:, 2].max(), 41.0 + bld.STEEPLE_TOP_RISE * 10.0, delta=0.6)

    @city
    def test_no_spire_of_ours_where_the_map_has_one(self):
        parts = [(-20, -8, 40, 16, {"height": 21.0}), (20, -5, 10, 10, {"height": 41.0}),
                 (20, -5, 10, 10, {"height": 86.0, "min_height": 41.0, "roof_shape": "pyramidal", "roof_height": 45.0})]
        items = tile(*self._building(parts, height=None, cls="church"))
        self.assertFalse([s for s, _, _ in items if s.steeple])

    @city
    def test_no_steeple_on_an_outline_kept_under_its_parts(self):
        """A church whose parts cover under half its outline (the outline drawn too, PARTS_COVER_MIN): the outline is
        no church of its own, its tower part has the one spire (Codex review of a92a4828)."""
        parts = [(-20, -8, 40, 16, {"height": 20.0}), (20, -5, 10, 10, {"height": 41.0})]
        items = tile(*self._building(parts, height=15.0, cls="church"))
        self.assertEqual(len(items), 3, "the outline and both parts")
        st = [s for s, _, _ in items if s.steeple]
        self.assertEqual([s.steeple for s in st], [bld.STEEPLE_TOP])
        self.assertAlmostEqual(top(st[0]), 41.0, delta=0.01)

    @city
    def test_no_steeple_on_a_skyline_body(self):
        parts = [(-20, -20, 40, 40, {"height": 20.0}), (20, -5, 10, 10, {"height": 60.0})]
        f, b, pl = self._building(parts, height=90.0, cls="church")
        sky = tile(f, b, pl, min_size=(bld.SKY_SLENDER_H, bld.SKY_MIN_AREA_M2), parts_min_top=bld.SKY_PARTS_MIN_M)
        body = [s for s, _, _ in sky if abs(top(s) - (1600 * 20.0 + 100 * 60.0) / 1700) < 0.05]
        self.assertEqual(len(body), 1)
        self.assertFalse(body[0].steeple)
        sky = tile(*self._building([(-20, -20, 40, 40, {"height": 20.0})], height=90.0, cls="church"),
                   min_size=(bld.SKY_SLENDER_H, bld.SKY_MIN_AREA_M2), parts_min_top=bld.SKY_PARTS_MIN_M)
        self.assertEqual([(round(top(s), 1), bool(s.steeple)) for s, _, _ in sky], [(20.0, False)],
                         "no part over it: the body alone, no steeple")

    def test_a_church_without_parts_keeps_its_steeple(self):
        s = bld.plan(bld.clean_ring(np.array([(0, 0), (30, 0), (30, 12), (0, 12)], np.float64)),
                     {"class": "church", "seed_id": "w1"}, lat=40.0, lon=-74.0)
        self.assertEqual(s.steeple, "spire")

    @city
    def test_skyline_body_under_its_dome(self):
        """Far away (the skyline, parts only from SKY_PARTS_MIN_M): a 21 m body at its parts' height with its 67 m
        dome on it, not one box to the 87.6 m statue."""
        parts = [(-60, -20, 120, 40, {"height": 21.0}),
                 (-15, -15, 30, 30, {"height": 51.8, "min_height": 21.0}),
                 (-15, -15, 30, 30, {"height": 67.3, "min_height": 51.8, "roof_shape": "dome", "roof_height": 12.0})]
        f, b, pl = self._building(parts, height=87.6, cls="government")
        b.rings = [frame_and_lonlat()[1](-60, -20, 120, 40)]
        sky = tile(f, b, pl, min_size=(bld.SKY_SLENDER_H, bld.SKY_MIN_AREA_M2), parts_min_top=bld.SKY_PARTS_MIN_M)
        tops = sorted(round(top(s), 1) for s, _, _ in sky)
        self.assertEqual(len(tops), 3)
        self.assertAlmostEqual(tops[0], (4800 * 21.0 + 900 * 51.8 + 900 * 67.3) / 6600, delta=0.05,
                               msg="the body at its parts' mean height")
        self.assertNotIn(87.6, tops)
        dome = [s for s, _, _ in sky if s.roof == "dome"]
        self.assertEqual(len(dome), 1)

    def test_skyline_body_rules(self):
        ring = lambda w: np.array([(0, 0), (w, 0), (w, w), (0, w)], np.float64)     # noqa: E731
        low = [(ring(50), (20.0, 0.0), {}), (ring(10), (30.0, 20.0), {})]        # a 50 m tower part on a 20 m body
        tall, body = bld.sky_body(low, 60.0)
        self.assertEqual(len(tall), 1)
        self.assertAlmostEqual(body, (2500 * 20 + 100 * 50) / 2600, places=9)
        self.assertEqual(bld.sky_body([(ring(50), (20.0, 0.0), {})], 22.0), ([], None), "as mapped: the outline")
        self.assertEqual(bld.sky_body([(ring(50), (20.0, 0.0), {})], 80.0), ([], 20.0), "a spire's height: the body")


def lum(look):
    c = bld._sky_colour(look, 1.0)
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


class InGameCheckTest(unittest.TestCase):
    """The four looks the 2026-11-14 in-game check of the branch found wrong: a church's tower band (New York's measured
    massing) with no spire, the Empire State Building and 1 Wall Street as dark glass, the Capitol's dark dome."""
    _building = PartRulesTest._building

    @city
    def test_spire_on_a_tower_band_under_the_outline_height(self):
        """St. Nicholas of Myra, New York: an 18.1 m body and a 14 x 10 m tower band from 18.1 to 21.4 m (the city's
        massing: a band per roof level, none on the ground), the outline 31.4 m: one spire on the band, to 31.4 m."""
        parts = [(-17, -8, 34, 16, {"height": 18.1}), (5, -6, 14, 10, {"height": 21.4, "min_height": 18.1})]
        items = tile(*self._building(parts, height=31.4, cls="church"))
        st = [s for s, _, _ in items if s.steeple]
        self.assertEqual(len(st), 1)
        self.assertAlmostEqual(top(st[0]), 21.4, delta=0.01)
        self.assertTrue(bld._is_steeple_top(st[0].steeple), st[0].steeple)
        P = bld.build([(st[0], 0.0, 0.0)])[0]
        self.assertAlmostEqual(P[:, 2].max(), 31.4, delta=0.05, msg="the spire up to the building's height")
        self.assertLessEqual(np.ptp(P[P[:, 2] > 23.0][:, 0]), 2 * bld.STEEPLE_TOP_MAX_HW, "a spire, not a hip roof")
        items = tile(*self._building(parts, height=None, cls="church"))
        self.assertFalse([s for s, _, _ in items if s.steeple], "3.3 m over the body, no taller outline: no tower")

    @city
    def test_spire_on_a_massing_tower_column(self):
        """St. Mark's in-the-Bowery: a 6 x 6 m band 16.2-23.9 m over a 16.2 m church: the tower's spire."""
        parts = [(-20, -10, 40, 20, {"height": 5.6}), (-20, -10, 38, 20, {"height": 16.2, "min_height": 5.6}),
                 (18, -3, 6, 6, {"height": 23.9, "min_height": 16.2})]
        st = [s for s, _, _ in tile(*self._building(parts, height=16.4, cls="church")) if s.steeple]
        self.assertEqual([round(top(s), 1) for s in st], [23.9])

    @city
    def test_no_spire_where_the_map_tops_the_tower(self):
        """The Church of the Most Holy Redeemer: a dome mapped on its 48 m tower; St. Paul's Chapel: a pyramid."""
        for shape in ("dome", "pyramidal", "onion"):
            parts = [(-20, -8, 40, 16, {"height": 28.0}), (20, -5, 10, 10, {"height": 48.0}),
                     (21, -4, 8, 8, {"height": 60.0, "min_height": 48.0, "roof_shape": shape})]
            items = tile(*self._building(parts, height=None, cls="church"))
            self.assertFalse([s for s, _, _ in items if s.steeple], shape)

    @city
    def test_twin_towers_both_spired(self):
        parts = [(-20, -10, 30, 20, {"height": 20.5}), (10, -10, 6, 6, {"height": 35.0}),
                 (10, 4, 6, 6, {"height": 35.0})]
        st = [s for s, _, _ in tile(*self._building(parts, height=None, cls="church")) if s.steeple]
        self.assertEqual(len(st), 2)

    @city
    def test_a_domes_drum_band_is_no_tower(self):
        """St. Bartholomew's, New York: its dome's drum a 16 x 16 m band in the massing (over STEEPLE_TOWER_M2)."""
        parts = [(-20, -20, 40, 40, {"height": 26.7}), (-8, -8, 16, 16, {"height": 43.8, "min_height": 26.7})]
        self.assertFalse([s for s, _, _ in tile(*self._building(parts, height=41.6, cls="church")) if s.steeple])

    def test_a_supertall_in_a_stone_colour_is_masonry(self):
        ring = bld.clean_ring(np.array([(0, 0), (30, 0), (30, 30), (0, 30)], np.float64))
        for col, glass in (("#DFD4D0", False), ("#D7DBDE", False), ("#DCD5B9", False), ("#2F4F6F", True),
                           ("#C0C0C0", True), ("#46433A", True), (None, True)):
            s = bld.plan(ring, {"class": "office", "height": 200.0, "facade_color": col}, lat=40.7, lon=-74.0,
                         town=False, dense=True)
            self.assertEqual(base(s.facade) == bld.OFFICE, glass, (col, s.facade))
            if not glass:
                self.assertEqual((base(s.facade), s.band), (bld.FACADE, bld.BAND_TALL))
        s = bld.plan(ring, {"class": "office", "height": 200.0, "facade_color": "#DFD4D0", "facade_material": "glass"},
                     lat=40.7, lon=-74.0)
        self.assertEqual(base(s.facade), bld.OFFICE, "mapped glass stays glass")

    @city
    def test_bare_parts_follow_their_stone_coloured_siblings(self):
        """The Empire State Building: a concrete base part, a pale grey on its shaft, nothing on the setbacks: all
        masonry, the base its concrete; a part mapped glass keeps the bare ones glass."""
        parts = [(-20, -20, 40, 40, {"height": 17.0, "facade_material": "concrete"}),
                 (-15, -15, 30, 30, {"height": 300.0, "facade_color": "#D7DBDE"}),
                 (-10, -10, 20, 20, {"height": 330.0, "min_height": 300.0}),
                 (-8, -8, 16, 16, {"height": 350.0, "min_height": 330.0})]
        items = tile(*self._building(parts, height=350.0))
        self.assertFalse([s.facade for s, _, _ in items if base(s.facade) == bld.OFFICE])
        self.assertEqual(sum(base(s.facade) == bld.FACADE and s.band == bld.BAND_TALL for s, _, _ in items), 3)
        parts[2][4]["facade_material"] = "glass"
        parts.append((-4, -4, 8, 8, {"height": 360.0, "min_height": 350.0}))
        items = tile(*self._building(parts, height=360.0))
        self.assertEqual(sum(base(s.facade) == bld.OFFICE for s, _, _ in items), 3, "the glass one and the bare ones")

    @city
    def test_no_spire_under_a_mapped_roof_over_a_step(self):
        """A 48 m 10 x 10 m tower under a centred 8 x 8 m mapped dome (or spire) from 50 to 60 m: a 2 m gap, still
        the map's own top, no spire of ours through it (Codex review of 3be5f78e)."""
        for shape in ("dome", "pyramidal"):
            parts = [(-20, -8, 40, 16, {"height": 21.0}), (20, -5, 10, 10, {"height": 48.0}),
                     (21, -4, 8, 8, {"height": 60.0, "min_height": 50.0, "roof_shape": shape})]
            self.assertFalse([s for s, _, _ in tile(*self._building(parts, height=None, cls="church")) if s.steeple],
                             shape)

    @city
    def test_stone_colour_by_area_before_the_siblings_count(self):
        """A 900 m² pale part, two 16 m² dark ones, three bare ones on a 200 m tower: the bare ones take the pale
        part's stone colour (by area), not the dark one the most parts carry (Codex review of 3be5f78e)."""
        parts = [(-15, -15, 30, 30, {"height": 120.0, "facade_color": "#DFD4D0"}),
                 (15, -15, 4, 4, {"height": 60.0, "facade_color": "#2F4F6F"}),
                 (15, 11, 4, 4, {"height": 60.0, "facade_color": "#2F4F6F"}),
                 (-10, -10, 20, 20, {"height": 160.0, "min_height": 120.0}),
                 (-6, -6, 12, 12, {"height": 190.0, "min_height": 160.0}),
                 (-4, -4, 8, 8, {"height": 200.0, "min_height": 190.0})]
        items = tile(*self._building(parts, height=200.0))
        glass = sorted(round(abs(bld._area2(s.ring)) / 2) for s, _, _ in items if base(s.facade) == bld.OFFICE)
        self.assertEqual(glass, [16, 16], "the dark parts alone")
        self.assertEqual(sum(base(s.facade) == bld.FACADE and s.band == bld.BAND_TALL for s, _, _ in items), 4)

    def test_stone_colour_judged_as_mapped(self):
        """Overture's name hexes are drawn in muted shades (#D3D3D3 is lightgrey at 0.75): the masonry test reads the
        mapped value, so a hex, its neighbour, its shorthand and its name agree (Codex review of 3be5f78e)."""
        groups = ((True, ("#D3D3D3", "#d3d3d4", "#D2D3D3", "lightgrey", "lightgray", "Light Grey")),
                  (True, ("#F5F5DC", "#F5F5DD", "beige")),
                  (True, ("#DDDDDD", "#ddd", "#DDDDDDFF")),
                  (False, ("#C0C0C0", "#C0C0C1", "silver")),
                  (False, ("#808080", "grey", "gray", "#777")),
                  (False, ("#000", "black", "#000000", "#010101")))
        ring = bld.clean_ring(np.array([(0, 0), (30, 0), (30, 30), (0, 30)], np.float64))
        for stone, cols in groups:
            for c in cols:
                self.assertEqual(bld.masonry_colour(bld.source_rgb(c)), stone, c)
                s = bld.plan(ring, {"class": "office", "height": 200.0, "facade_color": c}, lat=40.7, lon=-74.0)
                self.assertEqual(base(s.facade) != bld.OFFICE, stone, (c, s.facade))

    def test_a_dome_takes_its_walls_light_look(self):
        ring = np.array([(10 * math.cos(a), 10 * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 16, endpoint=False)])
        ring = bld.clean_ring(ring)
        for attrs in ({"facade_material": "stone", "roof_material": "slate"}, {"facade_material": "stone"},
                      {"facade_material": "brick"}, {}):
            s = bld.plan(ring, dict({"class": "government", "height": 30.0, "roof_shape": "dome", "roof_height": 8.0,
                                     "building_height": 90.0, "_part_min": 20.0}, **attrs), lat=38.9, lon=-77.0)
            self.assertEqual(s.roof, "dome")
            self.assertGreaterEqual(lum(s.roof_mat), 140, (attrs, s.roof_mat))
        s = bld.plan(ring, {"class": "government", "height": 30.0, "roof_shape": "dome", "roof_material": "copper"})
        self.assertEqual(s.roof_mat, bld.custom_look(bld.ROOF_METAL, bld.COLOR_NAMES["copper"]), "mapped: kept")
        s = bld.plan(ring, {"class": "church", "height": 30.0, "roof_shape": "dome", "facade_material": "brick",
                            "roof_material": "slate"})
        self.assertIn(base(s.roof_mat), (bld.ROOF_SLATE_DARK, bld.ROOF_SLATE_ROUND), "slate over brick: slate")


class DomeTest(unittest.TestCase):
    def _l_ring(self):
        # an L whose corners' mean lies outside it (the old dome's centre)
        return np.array([(0, 0), (20, 0), (20, 4), (4, 4), (4, 20), (0, 20)], np.float64)

    def test_a_dome_over_an_l_stays_inside_it(self):
        m = bld.Mesh()
        bld._dome(m, self._l_ring(), 10.0, 6.0, (0, (255, 255, 255, 255)))
        P, *_ = m.arrays()
        self.assertGreater(len(P), 0)
        ring = self._l_ring()
        path = PolyPath(ring)

        def on_edge(p):
            for a, b in zip(ring, np.roll(ring, -1, 0)):
                d = b - a
                t = min(max(float(np.dot(p - a, d) / np.dot(d, d)), 0.0), 1.0)
                if np.hypot(*(a + t * d - p)) < 1e-6:
                    return True
            return False
        inside = np.array([bool(path.contains_points(p[None, :])[0]) or on_edge(p) for p in P[:, :2]])
        self.assertTrue(inside.all())
        self.assertAlmostEqual(P[:, 2].max(), 16.0, delta=1e-9)

    def test_degenerate_outlines_no_dome_and_fast(self):
        import time
        for ring in ([(0, 0), (1, 1e-8), (2, 2e-8)],                                  # collinear
                     [(0, 0), (100, 0), (100, 1e-6), (1e-6, 1e-6), (1e-6, 100), (0, 100)],   # a 1e-8 sliver L
                     [(0, 0), (10, 0), (10, float("nan")), (0, 10)],
                     [(0, 0), (10, 0), (10, float("inf")), (0, 10)],
                     [(0, 0), (0, 0), (10, 0), (10, 10), (10, 10), (0, 10), (0, 0)]):      # repeated corners
            m = bld.Mesh()
            t0 = time.perf_counter()
            bld._dome(m, np.array(ring, np.float64), 0.0, 3.0, (0, (255, 255, 255, 255)))
            self.assertLess(time.perf_counter() - t0, 0.2, ring)
            P = m.arrays()[0]
            self.assertTrue(np.isfinite(P).all())
        m = bld.Mesh()
        bld._dome(m, np.array([(0, 0), (1, 1e-8), (2, 2e-8)], np.float64), 0.0, 3.0, (0, (255, 255, 255, 255)))
        self.assertEqual(len(m.arrays()[0]), 0, "collinear: no dome")
        m = bld.Mesh()
        bld._dome(m, np.array([(0, 0), (0, 0), (10, 0), (10, 10), (10, 10), (0, 10), (0, 0)], np.float64), 0.0, 3.0,
                  (0, (255, 255, 255, 255)))
        P = m.arrays()[0]
        self.assertEqual(int(np.sum(P[:, 2] == 0.0)), 8, "repeated corners dropped: the square's four eave quads")

    def test_a_cupola_is_a_dome(self):
        ring = np.array([(0.5 * math.cos(a), 0.5 * math.sin(a))
                         for a in np.linspace(0, 2 * math.pi, 12, endpoint=False)])
        s = bld.plan(bld.clean_ring(ring), {"class": "church", "height": 3.0, "roof_shape": "dome"})
        self.assertEqual(s.roof, "dome")

    def test_dome_faces_and_vertices(self):
        ring = np.array([(10 * math.cos(a), 10 * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 16, endpoint=False)])
        m = bld.Mesh()
        bld._dome(m, ring, 0.0, 5.0, (0, (255, 255, 255, 255)))
        P, UV, T, M, C = m.arrays()
        k = len(bld.DOME_PROFILE["dome"])
        self.assertEqual(len(T), 16 * (k - 1) * 2, "a dome: quads up to its top ring (cos 90 deg is not quite 0)")
        self.assertEqual(len(P), 16 * (k - 1) * 4)
        mo = bld.Mesh()
        bld._dome(mo, ring, 0.0, 5.0, (0, (255, 255, 255, 255)), shape="onion")
        ko = len(bld.DOME_PROFILE["onion"])
        self.assertEqual(len(mo.arrays()[2]), 16 * (ko - 2) * 2 + 16, "an onion: quads, then apex triangles")
        np.testing.assert_allclose(UV, P[:, :2] / bld.ROOF_UV_M)
        m2 = bld.Mesh()
        bld._dome(m2, ring, 0.0, 5.0, (0, (255, 255, 255, 255)))
        self.assertEqual(m2.arrays()[0].tobytes(), P.tobytes(), "the same numbers every time")


def years_of(*pairs):
    """An osmyears.Fetch stand-in: [(src_record, year)]."""
    import osmyears
    kv = sorted((osmyears.key_of(r), y) for r, y in pairs)
    return SimpleNamespace(years=lambda: (np.array([k for k, _ in kv], np.uint64),
                                          np.array([y for _, y in kv], np.int16)))


class EraTowerTest(unittest.TestCase):
    """A tower's facade by its construction year (bld.tower_era; OSM's start_date through osmyears.py)."""

    def _tower(self, year=None, height=120.0, cls="office", seed="T", **battrs):
        f, ll = frame_and_lonlat()
        b = Feats([seed], [ll(-15, -15, 30, 30)], {"class": [cls], "height": [height], "min_height": [None],
                                                    "src_dataset": ["OpenStreetMap"], "src_record": ["w77@1"],
                                                    **{k: [v] for k, v in battrs.items()}})
        kw = {"years": years_of(("w77@1", year))} if year is not None else {}
        items = bld.tile_buildings(f, -256, -256, 256, 256, [b], FLAT.__func__, **kw)
        self.assertEqual(len(items), 1)
        return items[0][0]

    def test_thresholds(self):
        self.assertEqual(bld.tower_era(1913), "masonry")
        self.assertEqual(bld.tower_era(1939), "masonry")
        self.assertEqual(bld.tower_era(1940), "mixed")
        self.assertEqual(bld.tower_era(1969), "mixed")
        self.assertIsNone(bld.tower_era(1970))
        self.assertIsNone(bld.tower_era(None))
        self.assertIsNone(bld.tower_era("x"))
        self.assertIsNone(bld.tower_era(3000))
        self.assertEqual(bld.era(1931), None)       # (era()'s own bands are as before)
        self.assertEqual(bld.era(1925), "old")

    @city
    def test_a_pre_war_tower_is_masonry(self):
        for h in (80.0, 120.0, 200.0, 443.0):       # (past SUPERTALL_M too)
            for seed in ("A", "B", "C", "D", "E", "F"):
                s = self._tower(1931, height=h, seed=seed)
                self.assertNotEqual(base(s.facade), bld.OFFICE, (h, seed))
                self.assertIn(base(s.facade), bld.FACADE_TINTS + tuple(bld.REGION_FACADE_TINTS["mediterranean"]),
                              (h, seed, s.facade))

    @city
    def test_no_year_or_a_late_one_is_as_before(self):
        for seed in ("A", "B", "C", "D"):
            none = self._tower(None, height=200.0, seed=seed)
            late = self._tower(1985, height=200.0, seed=seed)
            self.assertEqual(base(none.facade), bld.OFFICE, "a supertall without a year: glass, as before")
            self.assertEqual((none.facade, none.band), (late.facade, late.band))

    @city
    def test_a_mapped_material_wins(self):
        s = self._tower(1931, height=200.0, facade_material="glass")
        self.assertEqual(base(s.facade), bld.OFFICE)
        s = self._tower(1931, height=200.0, facade_material="brick")
        self.assertIn(s.facade, bld.BRICK_TINTS)

    @city
    def test_a_mapped_colour_tints_the_masonry(self):
        s = self._tower(1931, height=200.0, facade_color="#E8DCC0")
        self.assertEqual(base(s.facade), bld.FACADE, s.facade)

    @city
    def test_mixed_era_is_split_by_the_seed(self):
        kinds = [base(self._tower(1955, height=200.0, seed=f"s{k}").facade) == bld.OFFICE for k in range(40)]
        self.assertTrue(5 <= sum(kinds) <= 35, sum(kinds))
        again = [base(self._tower(1955, height=200.0, seed=f"s{k}").facade) == bld.OFFICE for k in range(40)]
        self.assertEqual(kinds, again)

    @city
    def test_a_low_building_is_not_a_tower(self):
        for seed in ("A", "B", "C"):
            self.assertEqual(self._tower(1931, height=30.0, seed=seed).facade,
                             self._tower(1935, height=30.0, seed=seed).facade, "era() alike: no tower rule")

    @city
    def test_towers_only_switch(self):
        """OSM_YEARS_ALL_ERAS off: a pre-war tower still masonry, a low building as with no year (era() unseen)."""
        with unittest.mock.patch.object(bld, "OSM_YEARS_ALL_ERAS", False):
            self.assertNotEqual(base(self._tower(1931, height=200.0).facade), bld.OFFICE)
            for k in range(12):
                a = self._tower(1890, height=24.0, cls="apartments", seed=f"L{k}")
                b = self._tower(None, height=24.0, cls="apartments", seed=f"L{k}")
                self.assertEqual((a.facade, a.band, a.tank), (b.facade, b.band, b.tank))

    @city
    def test_parts_take_their_buildings_year(self):
        f, b, pl = PartRulesTest._building(None, [(-20, -20, 40, 40, {"height": 60.0}),
                                                  (-10, -10, 20, 20, {"height": 200.0, "min_height": 60.0})],
                                           height=200.0, src_record="w88@1")
        old = tile(f, b, pl, years=years_of(("w88@1", 1930)))
        new = tile(f, b, pl)
        self.assertFalse([s for s, _, _ in old if base(s.facade) == bld.OFFICE])
        self.assertTrue([s for s, _, _ in new if base(s.facade) == bld.OFFICE])


class LandmarkRegressionTest(unittest.TestCase):
    """The comparison's landmarks from their Overture rows (fixtures/landmark_parts.json), drawn by today's rules."""

    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(FIXTURE.read_text())

    def _items(self, name, rec=None, **kw):
        rec = rec or self.data[name]
        f = geodesy.EnuFrame(rec["lat"], rec["lon"])
        with unittest.mock.patch.object(bld, "TOWN_COVERAGE", -1.0):
            return bld.tile_buildings(f, -256, -256, 256, 256, [layers_of(rec)[0]], FLAT.__func__,
                                      part_layers=[layers_of(rec)[1]], **kw)

    def test_capitol(self):
        items = self._items("capitol")
        self.assertGreaterEqual(len(items), 20)
        self.assertFalse([s for s, _, _ in items if base(s.facade) in (bld.SIDING, bld.STUCCO)], "no siding")
        self.assertLessEqual(sum("0.251_0.282_0.290" in str(s.facade) for s, _, _ in items), 2, "bronze: its 2 parts")
        self.assertGreaterEqual(sum(base(s.facade) == bld.STONE for s, _, _ in items), 15, "marble: stone")
        self.assertTrue([s for s, _, _ in items if s.roof == "dome" and top(s) > 50], "the dome")
        self.assertTrue([s for s, _, _ in items if top(s) >= 87.0], "the Statue of Freedom (2.7 m²)")
        sky = self._items("capitol", min_size=(bld.SKY_SLENDER_H, bld.SKY_MIN_AREA_M2),
                          parts_min_top=bld.SKY_PARTS_MIN_M)
        self.assertFalse([s for s, _, _ in sky if abs(bld._area2(s.ring)) / 2 > 10000 and top(s) > 80],
                         "far away: not one 87.6 m box")
        self.assertTrue([s for s, _, _ in sky if s.roof == "dome"], "far away: its dome")
        dome = max((s for s, _, _ in items if s.roof == "dome"), key=lambda s: abs(bld._area2(s.ring)))
        self.assertGreaterEqual(lum(dome.roof_mat), 150, "its marble dome (Overture: slate) light, not dark slate")
        sky_dome = max((s for s, _, _ in sky if s.roof == "dome"), key=lambda s: abs(bld._area2(s.ring)))
        self.assertEqual(sky_dome.roof_mat, dome.roof_mat)
        tops = [top(s) for s, _, _ in sky]
        for s, _, _ in sky:     # (far away: nothing floats; the drum's lowest ring, not tall, left a gap under it)
            if float(s.min_h or 0) > 0.1:
                self.assertTrue(any(abs(t - float(s.min_h)) <= 1.0 for t in tops), (s.min_h, top(s)))

    def test_chrysler(self):
        items = self._items("chrysler")
        masts = [s for s, _, _ in items if s.cls == "mast"]
        self.assertTrue(all(s.min_h >= 270 for s in masts), [(s.min_h, s.height) for s in masts])
        self.assertTrue(masts, "the needle kept")
        crown = [s for s, _, _ in items if s.roof == "round"]
        self.assertTrue(crown and all(base(s.roof_mat) == bld.ROOF_METAL for s in crown), "a metal crown")
        self.assertFalse([s for s, _, _ in items if base(s.facade) in (bld.SIDING, bld.STUCCO)])

    def test_trinity(self):
        items = self._items("trinity")
        st = [s for s, _, _ in items if s.steeple]
        self.assertEqual(len(st), 1, "one spire, on the tower")
        self.assertAlmostEqual(top(st[0]), 41.0, delta=0.5)

    def test_empire_state(self):
        items = self._items("empire_state")
        self.assertGreaterEqual(len(items), 10)
        concrete = [s for s, _, _ in items if base(s.facade) == "bne_bridge_concrete"]
        self.assertLessEqual(len(concrete), 1, "only the base mapped concrete")
        self.assertGreater(max(top(s) for s, _, _ in items), 329.0)
        self.assertFalse([s.facade for s, _, _ in items if base(s.facade) == bld.OFFICE],
                         "no dark glass: its parts' only colours are a stone's (the 2026-11-14 in-game check)")
        sky = self._items("empire_state", min_size=(bld.SKY_SLENDER_H, bld.SKY_MIN_AREA_M2),
                          parts_min_top=bld.SKY_PARTS_MIN_M)
        shaft = max((s for s, _, _ in sky if s.cls != "mast"), key=lambda s: abs(bld._area2(s.ring)) * top(s))
        self.assertGreaterEqual(lum(shaft.facade), 130, "pale from the Hudson, as the old concrete was")

    def test_one_wall_street(self):
        """1 Wall Street (Overture's "Bank of New York Building"): 42 parts in a light limestone colour, no material;
        its slender corner piers came out as plain steel masts, then glass like the rest: all masonry."""
        items = self._items("one_wall_street")
        self.assertGreaterEqual(len(items), 40)
        self.assertFalse([s for s, _, _ in items if s.cls == "mast"])
        self.assertFalse([s.facade for s, _, _ in items if base(s.facade) == bld.OFFICE])
        self.assertTrue(all(base(s.facade) == bld.FACADE and s.band == bld.BAND_TALL for s, _, _ in items))

    def _dated(self, name, **kw):
        rec = self.data[name]["building"]
        return self._items(name, years=years_of((rec["src_record"], int(rec["osm_start_date"][:4]))), **kw)

    def test_pre_war_landmarks_are_masonry(self):
        """The Empire State Building (start_date 1931) and Chrysler (1930): no glass curtain wall, near or far. (Without
        a year they are masonry too now, from their mapped stone colours (the landmark rules, abb27613); the year is
        what holds for a pre-war tower with no colour mapped: test_towers_only_switch, test_parts_take_their_buildings_year.)"""
        for name in ("empire_state", "chrysler"):
            items = self._dated(name)
            self.assertFalse([s for s, _, _ in items if base(s.facade) == bld.OFFICE], name)
            walls = [s for s, _, _ in items if s.cls != "mast" and top(s) > 100]
            self.assertTrue(walls and all(base(s.facade) in bld.FACADE_TINTS + (bld.FACADE,) for s in walls),
                            [s.facade for s in walls])
            sky = self._dated(name, min_size=(bld.SKY_SLENDER_H, bld.SKY_MIN_AREA_M2), parts_min_top=bld.SKY_PARTS_MIN_M)
            self.assertFalse([s for s, _, _ in sky if base(s.facade) == bld.OFFICE], f"{name} far away")

    def test_dates_change_nothing_else(self):
        """One WTC (2014, mapped glass), Trinity (1846) and the Capitol (1800, marble) as without their dates."""
        for name in ("one_wtc", "trinity", "capitol"):
            a, b = self._items(name), self._dated(name)
            self.assertEqual([(s.facade, s.band, s.roof) for s, _, _ in a], [(s.facade, s.band, s.roof) for s, _, _ in b],
                             name)

    def test_one_world_trade_center(self):
        items = self._items("one_wtc")
        self.assertEqual(sum(s.roof == "skillion" for s, _, _ in items), 4, "its four tapering corners")
        self.assertEqual(sum(s.cls == "mast" for s, _, _ in items), 1, "its mast alone")

    def test_plaza(self):
        """The Plaza (relation 9771573, start_date 1907; Overture: a hotel of 51 parts, no facade material or colour):
        white masonry with a green copper mansard (the aerial, Google Earth and streets.gl, 2026-11-14), drawn as a
        dark glass curtain wall on every face. With its year: masonry near and far, its chimney stacks and turrets
        (parts from the ground to just over its roof) its walls, not steel masts."""
        items = self._dated("plaza")
        self.assertGreaterEqual(len(items), 45)
        self.assertFalse([s.facade for s, _, _ in items if base(s.facade) == bld.OFFICE], "no glass curtain wall")
        self.assertFalse([s for s, _, _ in items if s.cls == "mast"], "no steel masts")
        walls = [s for s, _, _ in items if top(s) > 70.0]
        self.assertTrue(walls and all(s.facade in bld.FACADE_TINTS for s in walls), {s.facade for s in walls})
        self.assertEqual(sum(s.roof == "skillion" for s, _, _ in items), 20, "its mansard's slopes")
        sky = self._dated("plaza", min_size=(bld.SKY_SLENDER_H, bld.SKY_MIN_AREA_M2), parts_min_top=bld.SKY_PARTS_MIN_M)
        self.assertTrue(sky)
        self.assertFalse([s for s, _, _ in sky if base(s.facade) == bld.OFFICE], "far away")

    def test_mapped_roof_colour_on_every_part(self):
        """OSM maps roof:colour=DarkGreen on 22 of the Plaza's parts (its mansard's skillions, two gables, two domes);
        Overture 2026-10-21.0 drops the name (its colour table has no "DarkGreen", nor beige, lightgray, darkgray, gold,
        lightblue: 115 roof and 276 facade colours of Manhattan's parts), so they came out in the tiles' terracotta.
        Where the colour is had, it is the roof's look on every one of them, whatever its shape and material (and the
        drawn slopes are in it: PartRulesTest.test_mapped_roof_colour_on_every_roof_shape)."""
        rec = json.loads(json.dumps(self.data["plaza"]))
        osm_green = [p for p in rec["parts"] if (p["roof_shape"] == "skillion" and p["roof_material"] == "roof_tiles")
                     or (p["roof_shape"] == "gabled" and p["roof_height"] == 10.0) or p["roof_shape"] == "dome"]
        self.assertEqual(len(osm_green), 22)
        for p in osm_green:
            p["roof_color"] = "DarkGreen"
        items = self._items("plaza", rec=rec, years=years_of((rec["building"]["src_record"], 1907)))
        is_green = [(lambda c: c[1] > c[0] + 10 and c[1] > c[2])(bld._sky_colour(s.roof_mat, 1.0)) for s, _, _ in items]
        green = [s for (s, _, _), g in zip(items, is_green) if g]
        self.assertEqual(sorted(s.roof for s in green), ["dome"] * 2 + ["gabled"] * 2 + ["skillion"] * 18)
        self.assertFalse([s.roof_mat for (s, _, _), g in zip(items, is_green) if base(s.roof_mat) == bld.ROOF_TILES
                          and not g], "no terracotta left")

    def test_landmarks_build_the_same_every_time(self):
        for name in ("capitol", "trinity"):
            a = bld.build(self._items(name))
            b = bld.build(self._items(name))
            self.assertEqual(a[0].tobytes(), b[0].tobytes())
            self.assertEqual(a[2].tobytes(), b[2].tobytes())


class Holed(Feats):
    """A layer whose features have inner rings: rings = [[outer, inner, ...]]."""

    def __init__(self, ids, polys, attrs):
        super().__init__(ids, [p[0] for p in polys], attrs)
        self.polys = [[np.asarray(r, np.float64) for r in p] for p in polys]

    def parts(self, i):
        return [self.polys[i]]


def ngon(r, n=5, jitter=0.0):
    """A regular n-gon of circumradius r; jitter: m its corners are off, as a mapper's are."""
    a = np.radians(110.0 + 360.0 / n * np.arange(n))
    p = np.stack([r * np.cos(a), r * np.sin(a)], 1)
    return p + jitter * np.stack([np.sin(7.0 * a + r), np.cos(5.0 * a + r)], 1)


def top_at(mesh, x, y):
    """The highest surface of a mesh over (x, y), or None."""
    best = None
    P = np.asarray(mesh[0], np.float64)
    for t in P[np.asarray(mesh[2], np.int64)]:
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = t
        d = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if abs(d) < 1e-9:
            continue
        u = ((x - ax) * (cy - ay) - (y - ay) * (cx - ax)) / d
        v = ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / d
        if u >= 0 and v >= 0 and u + v <= 1:
            z = az + u * (bz - az) + v * (cz - az)
            best = z if best is None or z > best else best
    return best


class RingBuildingTest(unittest.TestCase):
    """A large pentagon round a courtyard, mapped as an outline with an inner ring and concentric ring-shaped parts
    (synthetic shapes): the parts lost their inner rings, so each was a solid block over the yard."""

    RINGS = [(239.0, 212.0), (204.0, 180.0), (111.0, 82.0)]

    def _items(self, parts, jitter=0.0):
        """parts: [(outer radius, inner radius or None, attrs)] of one 24 m building."""
        f, _ = frame_and_lonlat()

        def ll(r):
            r = np.r_[r, r[:1]]
            la, lo, _h = f.enu_to_geodetic(r[:, 0], r[:, 1], 0.0)
            return np.stack([lo, la], 1)

        def poly(o, i):
            return [ll(ngon(o, jitter=jitter))] + ([ll(ngon(i, jitter=jitter))] if i else [])
        b = Holed(["B"], [poly(239.0, 82.0)], {"class": [None], "height": [24.0], "num_floors": [5],
                                                "min_height": [None], "src_dataset": ["OpenStreetMap"]})
        keys = sorted({k for p in parts for k in p[2]} | {"height", "min_height"})
        pl = Holed([f"p{k}" for k in range(len(parts))], [poly(o, i) for o, i, _ in parts],
                   {"building_id": ["B"] * len(parts), **{k: [p[2].get(k) for p in parts] for k in keys}})
        return tile(f, b, pl)

    def _open_yard(self, items):
        for mesh in (bld.build(items), bld.build(items, lite=True), bld.collision_mesh(items)):
            self.assertIsNone(top_at(mesh, 256.0, 256.0), "nothing over the courtyard")
            # (over the innermost ring itself there is a roof)
            self.assertIsNotNone(top_at(mesh, 256.0 + 78.0, 256.0))

    def test_ring_shaped_parts_leave_the_courtyard_open(self):
        items = self._items([(o, i, {"height": 24.0}) for o, i in self.RINGS])
        self.assertEqual(len(items), 3)
        for spec, _, _ in items:
            self.assertEqual(len(spec.holes or ()), 1)
        self._open_yard(items)

    def test_pitched_rings_keep_their_own_roofs(self):
        """Hipped rings mapped 4 m of roof: 24 m high at most, and each roof over its own walls. Without the inner
        ring each roof rose to the middle of the whole pentagon, 23 m over the mapped top."""
        for jitter in (0.0, 0.3):       # (exactly regular: the straight skeleton fails there, the ring is flat)
            items = self._items([(o, i, {"height": 24.0, "roof_shape": "hipped", "roof_height": 4.0})
                                 for o, i in self.RINGS], jitter)
            self._open_yard(items)
            for it in items:
                self.assertEqual(it[0].roof, "hipped" if jitter else "flat")
                P = np.asarray(bld.build([it], lite=True)[0], np.float64)
                self.assertLess(float(P[:, 2].max()), 24.6)
                off = np.r_[P[:, :2].min(0) - it[0].ring.min(0), it[0].ring.max(0) - P[:, :2].max(0)]
                self.assertGreater(float(off.min()), -1.0, "no roof edge past its own walls but the eaves")

    def test_a_raised_ring_is_open_from_below_too(self):
        """A band round the roof's edge (20 to 24 m): its underside is no floor across the yard."""
        items = self._items([(239.0, 82.0, {"height": 20.0}), (239.0, 224.0, {"height": 24.0, "min_height": 20.0})])
        band = [it for it in items if it[0].min_h > 0.5]
        self.assertEqual(len(band), 1)
        for mesh in (bld.build(band), bld.collision_mesh(band)):
            self.assertIsNone(top_at(mesh, 256.0, 256.0))
            P, T = np.asarray(mesh[0], np.float64), np.asarray(mesh[2], np.int64)
            t = P[T]
            low = (np.abs(t[:, :, 2] - (band[0][1] + 20.0)) < 0.01).all(1)
            area = 0.5 * ((t[:, 1, 0] - t[:, 0, 0]) * (t[:, 2, 1] - t[:, 0, 1])
                          - (t[:, 2, 0] - t[:, 0, 0]) * (t[:, 1, 1] - t[:, 0, 1]))
            want = (239.0 ** 2 - 224.0 ** 2) * 2.5 * math.sin(math.radians(72.0))
            under = area[low]
            self.assertAlmostEqual(float(-under[under < 0].sum()), want, delta=0.01 * want)

    def test_a_skillion_ring_does_not_roof_the_courtyard(self):
        items = self._items([(239.0, 82.0, {"height": 24.0, "roof_shape": "skillion", "roof_height": 4.0})])
        self._open_yard(items)

    def test_a_small_inner_ring_stays_covered(self):
        items = self._items([(239.0, 1.0, {"height": 24.0})])       # (2.4 m2, under COURTYARD_MIN_M2)
        self.assertFalse(items[0][0].holes)

    def test_a_low_band_on_a_taller_building_is_no_big_box(self):
        """The top storey of a five-storey block as a part of its own: its building's facade, not a warehouse's sheet
        metal without windows. A low building's part, and a band too thin for a window, stay as they were."""
        def band(h0, h1):
            parts = [(239.0, 82.0, {"height": h0})] if h0 else []
            its = self._items(parts + [(239.0, 224.0, {"height": h1, "min_height": h0 or None})])
            return its[-1][0], its[0][0]
        s, body = band(20.0, 24.0)
        self.assertNotEqual(s.windows, False)
        self.assertEqual(base(s.facade), base(body.facade))
        self.assertIs(band(23.0, 24.0)[0].windows, False)


class PartYardPassageTest(unittest.TestCase):
    def test_a_way_through_a_ring_part_keeps_no_yard_outside_a_piece(self):
        ring = np.array([[0.0, 0.0], [60.0, 0.0], [60.0, 60.0], [0.0, 60.0]])
        cut = np.array([[20.0, 20.0], [20.0, 40.0], [40.0, 40.0], [40.0, 20.0]])
        side = np.array([[2.0, 2.0], [2.0, 6.0], [6.0, 6.0], [6.0, 2.0]])
        at = {"height": 30.0, "_holes": [cut, side]}
        line = np.array([[-50.0, 30.0], [110.0, 30.0]])
        R, A, _L, _M = bld._passages([ring], [at], [0.5], [0.0], None, [(line, np.array([8.0, 8.0]), 8.0)],
                                     lambda r, low=False: 0.0)
        for r, a in zip(R, A):
            if len(r) == 4 and np.ptp(r[:, 1]) > 59.0:
                continue                # (the whole of it, under or over the way)
            for h in a.get("_holes") or ():
                self.assertTrue(PolyPath(r).contains_points(h).all())
        self.assertTrue(any(a.get("_holes") and len(a["_holes"]) == 1 for a in A), "the piece round the small yard")


class ColumnTest(unittest.TestCase):
    """A monument's column mapped as a building (no class, use, storeys or roof shape): a plain shaft. In a dense town
    it was a row house, six storeys of windows on 28 m2."""

    def _plan(self, r=3.0, n=12, neighbours=0, **at):
        at = {"class": None, "height": 17.0, **at}
        return bld.plan(ngon(r, n), at, neighbours, 45.43, 12.34, dense=True)

    def test_a_column_is_a_plain_shaft(self):
        s = self._plan()
        self.assertEqual((s.cls, s.plain, s.windows, s.shop, s.floors), ("column", True, False, False, 1))
        self.assertEqual(base(s.facade), bld.STONE)
        self.assertEqual(s.height, 17.0)
        P = np.asarray(bld.build([(s, 0.0, 0.0)])[0], np.float64)
        self.assertAlmostEqual(float(P[:, 2].max()), 17.0, places=3)
        self.assertLess(float(np.abs(P[:, :2]).max()), 3.01, "on its own outline, no cornice")

    def test_its_mapped_material_and_colour(self):
        self.assertEqual(base(self._plan(facade_material="metal").facade), bld.METALWALL)
        self.assertIn("|c_", self._plan(facade_color="#C08040").facade)

    def test_what_is_a_building_stays_one(self):
        for kw in ({"class": "house"}, {"num_floors": 5}, {"subtype": "residential"}, {"roof_shape": "hipped"},
                   {"neighbours": 1}, {"r": 4.5}, {"height": 9.0}, {"height": None}, {"ml": True},
                   {"building_height": 17.0}):
            with self.subTest(**kw):
                self.assertNotEqual(self._plan(**kw).cls, "column")


if __name__ == "__main__":
    unittest.main()
