"""Spain's town buildings (spaintown, spaintown_mesh, tools/build_spain_towns): types, profiles, party walls, models,
budgets. No network."""
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools"), str(Path(__file__).parent)]
import buildings as b  # noqa: E402
import geodesy  # noqa: E402
import roads  # noqa: E402
import spainhouses as es  # noqa: E402
import spaintown as town  # noqa: E402
import spaintown_mesh  # noqa: E402
from test_bdtopo import layer  # noqa: E402

BCN, RAVAL, HOSPITALET = (41.3935, 2.1650), (41.3800, 2.1690), (41.3620, 2.1070)
MAD, LAVAPIES, VLC = (40.4270, -3.6830), (40.4090, -3.7010), (39.4640, -.3680)
ZGZ, LUGO = (41.6430, -.8900), (43.0040, -7.5480)       # (no profile, outside the old towns: the national types)
YEARS = {"casco": 1890, "ensanche": 1910, "popular": 1920, "posguerra": 1950, "bloque": 1968, "pau": 2005, "torre": 1970}
SIZE = {"casco": (6.5, 14., 5), "ensanche": (14., 18., 7), "popular": (7., 12., 2), "posguerra": (13., 16., 6),
        "bloque": (18., 14., 8), "pau": (22., 14., 6), "torre": (20., 20., 16)}


def lot(w, d, x=0., y=0.):
    return np.array([[x, y], [x + w, y], [x + w, y + d], [x, y + d]], float)


class On(unittest.TestCase):
    def setUp(self):
        p = patch.object(es, "ON", True)
        p.start()
        self.addCleanup(p.stop)

    def flat(self, at, kind, seed=0, street=(0,), **attrs):
        w, d, floors = SIZE[kind]
        spec = b.plan(lot(w, d), {"class": "apartments", "num_floors": floors, "seed_id": f"t{seed}", "_fr_neighbours": 2,
                                  "_osm_year": YEARS[kind], "_es_party": {1: True, 3: True}, **attrs},
                      neighbours=2, lat=at[0], lon=at[1])
        spec.street = street
        if street:
            spec.door = (street[0], w / 2)
        return spec


class TypeTest(On):
    def test_rules(self):
        for (year, floors, front, attached, old), want in {
                (1750, 4, 12, True, True): "casco", (1905, 5, 14, True, True): "casco", (1905, 5, 6, True, False): "casco",
                (1890, 6, 14, True, False): "ensanche", (1930, 8, 12, True, False): "ensanche",
                (1920, 2, 7, True, False): "popular", (1965, 2, 7, True, False): "popular", (1965, 2, 12, False, False): None,
                (1950, 6, 14, True, False): "posguerra", (1955, 5, 14, False, False): "bloque",
                (1970, 8, 20, True, False): "bloque", (1970, 8, 20, False, False): "bloque",
                (1970, 13, 20, False, False): "torre", (1970, 13, 20, True, False): "bloque", (2005, 20, 25, True, False): "torre",
                (2005, 6, 25, False, False): "pau", (2005, 2, 8, True, False): None, (1970, 1, 8, True, False): None}.items():
            self.assertEqual(town.classify(year, floors, front, attached, old), want, (year, floors, front, attached, old))

    def test_the_data_is_whole(self):
        t, d = town.typology(), town.barrios()
        colour = re.compile("#[0-9a-f]{6}")
        self.assertEqual(sum(t["default_era"]), 1000)
        self.assertEqual({r["type"] for r in t["rules"]}, set(t["types"]))
        names = {(v[1], v[0]) for v in d["barrios"].values()}
        for city, c in t["cities"].items():
            for name in c["old_town"]:
                self.assertIn((city, name), names)
            for kind, own in c["types"].items():
                self.assertLessEqual(set(own), set(t["types"][kind]) | {"brick", "brick_rgb"}, (city, kind))
        for _, city, n, era in d["barrios"].values():
            self.assertEqual((sum(era), len(era)), (1000, len(town.ERA_YEARS)))
            self.assertIn(city, t["cities"])
        for c in d["cities"].values():
            self.assertEqual({len(r) for r in c["floors"]}, {len(town.FLOOR_CLASS)})
        self.assertEqual(len(d["barrios"]), 277)
        for kind in t["types"]:
            for city in (*t["cities"], None):
                for zone in es.table()["regions"]:
                    p = town.preset(kind, city, zone)
                    for k in ("walls", "brick_rgb", "shutter_rgb", "awning_rgb", "terrace", "stone_rgb", "carpentry"):
                        self.assertTrue(p[k] and all(colour.fullmatch(v) for v in p[k]), (kind, city, zone, k))
                    for k in ("balcony", "rail", "shutters", "base", "crown"):
                        self.assertAlmostEqual(sum(p[k].values()), 1., places=6, msg=f"{kind} {city} {k}")

    def test_places(self):
        name = lambda at: (town.place(*at)[0], (town.barrios()["barrios"].get(town.place(*at)[1]) or [None])[0])  # noqa: E731
        self.assertEqual(name(BCN), ("barcelona", "La Dreta de l'Eixample"))
        self.assertEqual(name(RAVAL), ("barcelona", "El Raval"))
        self.assertEqual(name(HOSPITALET), ("barcelona", None))
        self.assertEqual(name(LAVAPIES), ("madrid", "Lavapiés-Embajadores"))
        self.assertEqual(name(VLC), ("valencia", "Gran Vía"))
        self.assertEqual(name(ZGZ), (None, None))

    def test_the_period_comes_from_the_neighbourhood(self):
        def kinds(at, floors=7):
            got = [b.plan(lot(14, 18), {"class": "apartments", "num_floors": floors, "seed_id": f"p{k}", "_fr_neighbours": 2},
                          neighbours=2, lat=at[0], lon=at[1]).fr_house["town"] for k in range(300)]
            return {k: got.count(k) / len(got) for k in set(got)}
        self.assertGreater(kinds(BCN)["ensanche"], .4)
        self.assertGreater(kinds(RAVAL)["casco"], .5)
        self.assertGreater(kinds((40.3910, -3.7560))["bloque"], .7)     # Aluche
        self.assertGreater(kinds((40.4920, -3.6600))["pau"], .75)       # Sanchinarro
        self.assertLess(kinds((40.4920, -3.6600)).get("ensanche", 0.), .05)

    def test_what_the_map_says_wins(self):
        for k in range(12):
            s = self.flat(VLC, "ensanche", k, facade_material="brick", facade_color="#336699", height=20.)
            self.assertEqual((s.fr_house["family"], s.height, s.floors), ("brick", 20., 7))
            self.assertIn("|c_0.200_0.400_0.600", s.fr_house["wall"])
            self.assertIsNone(self.flat(MAD, "ensanche", k, roof_shape="flat").fr_house["tiles"])
            if not self.flat(BCN, "bloque", k, roof_shape="gabled").fr_house["attic"]:
                self.assertIsNotNone(self.flat(BCN, "bloque", k, roof_shape="gabled").fr_house["tiles"])
            self.assertEqual(self.flat(BCN, "bloque", k, facade_material="glass").fr_house, None)

    def test_storeys_and_a_height_that_disagree(self):
        for k in range(8):
            s = self.flat(MAD, "bloque", k, num_floors=10, height=10.)     # (10 storeys in 10 m: the storeys win)
            self.assertEqual(s.floors, 10)
            self.assertGreater(s.fr_house["fh"], 2.2)
            s = self.flat(MAD, "bloque", k, num_floors=3, height=30.)      # (3 in 30 m: no 12 m storeys)
            self.assertLess(s.fr_house["fh"], 4.9)
            s = self.flat(VLC, "ensanche", k, height=20.)                  # (a height that fits: it wins)
            self.assertEqual(s.height, 20.)

    def test_other_buildings_keep_the_stock_generator(self):
        for at in ({"class": "church"}, {"class": "industrial"}, {"class": "school"}, {"class": "hotel", "_osm_year": 2005},
                   {"class": "apartments", "min_height": 6.}, {"class": "apartments", "name": "Hospital Clínic, hôpital"}):
            s = b.plan(lot(20, 20), {"num_floors": 6, "seed_id": "x", "_fr_neighbours": 1, **at}, neighbours=1, lat=BCN[0],
                       lon=BCN[1])
            self.assertFalse((s.fr_house or {}).get("town"), at)
        s = b.plan(lot(20, 20), {"class": "hotel", "num_floors": 6, "_osm_year": 1910, "_fr_neighbours": 1}, neighbours=1,
                   lat=BCN[0], lon=BCN[1])
        self.assertEqual(s.fr_house["town"], "ensanche")
        self.assertIsNone(b.plan(lot(14, 18), {"class": "apartments", "num_floors": 6, "_fr_neighbours": 1}, neighbours=1,
                                 lat=48.85, lon=2.35).fr_house)                         # Paris

    def test_unknown_age_shops_and_untyped_neighbours_take_their_barrio(self):
        # (a hotel or a shop of unknown age, an untyped building between others with no height: the neighbourhood's
        # period and storeys; Madrid's centre drew a sixth of its buildings as the stock block)
        sol = (40.4201, -3.7060)
        for at in ({"class": "hotel"}, {"class": "commercial"}, {"class": ""}):
            kinds = [(b.plan(lot(14, 18), {"seed_id": str(i), "_fr_neighbours": 2, **at}, neighbours=2, lat=sol[0],
                             lon=sol[1]).fr_house or {}).get("town") for i in range(40)]
            self.assertGreater(sum(k is not None for k in kinds), 30, at)
            self.assertLess(kinds.count("pau"), 6, at)              # (an old town: mostly its old types)
        lone = b.plan(lot(14, 18), {"class": "", "seed_id": "1", "_fr_neighbours": 0}, neighbours=0, lat=sol[0], lon=sol[1])
        self.assertFalse((lone.fr_house or {}).get("town"))         # (a lone untyped one: a garage, a shed ...)

    def test_an_old_town_without_barrios_takes_its_own_storeys(self):
        seville = (37.3900, -5.9930)
        floors = []
        for i in range(60):
            s = b.plan(lot(10, 16), {"class": "residential", "seed_id": str(i), "_fr_neighbours": 2}, neighbours=2,
                       lat=seville[0], lon=seville[1])
            if (s.fr_house or {}).get("town"):
                floors.append(s.floors)
        self.assertGreater(len(floors), 30)                         # (the low ones: spainhouses' own house models)
        self.assertLessEqual(max(floors), 6)

    def test_off_is_the_stock_building(self):
        with patch.object(es, "ON", False):
            self.assertIsNone(self.flat(BCN, "ensanche").fr_house)


class PartyTest(unittest.TestCase):
    def test_walls_against_a_neighbour(self):
        rings = [lot(10, 15), lot(10, 15, 10.1), lot(10, 15, 40.)]
        self.assertEqual(town.party_walls(rings, [20., 20., 20.]), [{1: True}, {3: True}, {}])
        self.assertEqual(town.party_walls(rings, [20., 6., 20.])[0], {1: True})      # (blank over a lower neighbour)

    def test_a_long_thin_footprint_is_no_neighbour(self):
        # (one grid row 500 cells long counted as 0 cells: GRID_MAX, whatever the rows it spans)
        rings = [lot(10, 15, 0., 5.), lot(16000., 10., 10.1, 5.)]
        self.assertEqual(town.party_walls(rings, [20., 20.])[0], {})

    def test_its_own_lower_part_hides_nothing(self):
        rings = [lot(10, 15), lot(10, 15, 10.)]
        self.assertEqual(town.party_walls(rings, [20., 4., ], [.5, .5]), [{}, {3: True}])
        self.assertEqual(town.party_walls(rings, [20., 4.], [.5, .5], skip={0}), [{}, {}])


class MeshTest(On):
    def test_every_type_in_every_city(self):
        for city, at in (("barcelona", BCN), ("madrid", MAD), ("valencia", VLC), (None, ZGZ), (None, LUGO)):
            for kind in SIZE:
                w, d, floors = SIZE[kind]
                for k in range(14):
                    s = self.flat(at, kind, k)
                    self.assertEqual((s.fr_house["town"], s.fr_house["city"]), (kind, city))
                    near, far, solid = b.build([(s, -1., 0.)]), b.build([(s, -1., 0.)], True), b.collision_mesh([(s, -1., 0.)])
                    for mesh in (near, far, solid):
                        self.assertTrue(np.isfinite(mesh[0]).all() and np.isfinite(mesh[1]).all() and len(mesh[2]))
                    P = near[0]
                    self.assertGreater(float(P[:, 1].min()), -2.2)          # (nothing hangs further over the street)
                    self.assertLess(float(P[:, 1].max()), d + .8)
                    self.assertTrue(float(P[:, 0].min()) > -.8 and float(P[:, 0].max()) < w + .8)
                    self.assertLess(abs(float(P[:, 2].max()) - s.height), 7.)     # (a lift house, a crown)
                    self.assertLess(len(near[2]), 2600 if kind == "torre" else 1500, (city, kind, k))
                    self.assertLess(len(far[2]), 110, (city, kind, k))
                    self.assertLess(len(solid[2]), 20)

    def test_the_same_every_time(self):
        one, two = (b.build([(self.flat(BCN, "ensanche", 3), 0., 0.)]) for _ in range(2))
        for x, y in zip(one[:4], two[:4]):
            np.testing.assert_array_equal(x, y)

    def test_only_the_street_is_modelled(self):
        s = self.flat(BCN, "ensanche", 1)
        P, T, M = (b.build([(s, 0., 0.)])[i] for i in (0, 2, 3))
        rail = [i for i, name in enumerate(b.MATERIALS) if name in ("bne_es_house_forja", "bne_es_house_barrote")]
        at = P[np.unique(T[np.isin(M, rail)])]
        self.assertTrue(len(at) and float(at[:, 1].max()) < .2)

    def test_a_yard_stays_open(self):
        s = self.flat(MAD, "ensanche", 2)
        s.holes = [lot(4, 4, 5, 7)[::-1]]
        for lite in (False, True):
            P, _, T = b.build([(s, 0., 0.)], lite)[:3]
            c = P[T].mean(1)
            n = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
            roof = (n[:, 2] > 1e-6) & (c[:, 2] > s.height - 4)
            tri = P[T[roof]][:, :, :2]
            p = np.array([7., 9.])
            def side(a, e): return (e[:, 0] - a[:, 0]) * (p[1] - a[:, 1]) - (e[:, 1] - a[:, 1]) * (p[0] - a[:, 0])  # noqa: E704
            s0, s1, s2 = side(tri[:, 0], tri[:, 1]), side(tri[:, 1], tri[:, 2]), side(tri[:, 2], tri[:, 0])
            self.assertFalse(((s0 > 0) & (s1 > 0) & (s2 > 0)).any())

    def test_a_dense_tile_gets_plainer_fronts_before_none(self):
        items = []
        for k in range(260):
            s = self.flat(BCN, "ensanche", k)
            s.ring = s.ring + [14. * (k % 20), 30. * (k // 20)]
            items.append((s, 0., 0.))
        parts = b.build_parts(items, with_lod=True)
        self.assertLessEqual(len(parts), roads.BLD_PARTS_MAX)
        coarse = sum(bool(s.fr_house.get("coarse")) for s, _, _ in items)
        self.assertGreater(coarse, 20)
        rail = [i for i, name in enumerate(b.MATERIALS) if name in ("bne_es_house_forja", "bne_es_house_barrote")]
        self.assertTrue(all(np.isin(p[3], rail).any() for p in parts))

    def test_the_game_loads_every_material(self):
        folder = "levels/beamng_earth/art/shapes/beamngEarth/es_houses/main.materials.json"
        self.assertIn("'/" + folder + "'", (ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/roads.lua").read_text("utf-8"))
        made = json.loads((ROOT / "mod/beamng_earth" / folder).read_text("utf-8"))
        self.assertEqual(set(made), set(es.MATERIALS))

    def test_inset(self):
        np.testing.assert_allclose(spaintown_mesh.inset(lot(12, 15), {0}, 2.5), lot(12, 12.5, 0, 2.5))
        self.assertIsNone(spaintown_mesh.inset(lot(12, 4), {0}, 2.5))


class TileTest(On):
    def test_from_the_map_to_the_mesh(self):
        frame = geodesy.EnuFrame(*BCN)

        def ring(x, y, w, d):
            e, n = np.array([x, x + w, x + w, x, x]), np.array([y, y, y + d, y + d, y])
            la, lo, _ = frame.enu_to_geodetic(e, n, 0.)
            return np.stack([lo, la], 1).tolist()
        f = layer([ring(-30 + 14 * k, 5, 14, 20) for k in range(4)],
                  **{"class": ["apartments"] * 4, "num_floors": [7., 8., 3., 7.]})
        items = b.tile_buildings(frame, -128., -128., 128., 128., [f], lambda la, lo: np.full(np.shape(la), 40.))
        self.assertEqual(len(items), 4)
        items.sort(key=lambda it: it[0].ring[:, 0].min())
        self.assertEqual([len(s.fr_house["party"]) for s, _, _ in items], [1, 2, 2, 1])
        rows = b.doors(items, [(np.array([[-60., 0.], [60., 0.]]), 4., "residential", True)], -128., -128.)
        self.assertEqual(rows, [])                      # (their doors are their own models')
        for s, _, _ in items:
            a, e = s.ring[s.door[0]], s.ring[(s.door[0] + 1) % len(s.ring)]
            self.assertTrue(abs(a[1] - 133.) < .2 and abs(e[1] - 133.) < .2, "its door on the street, whatever its height")
            self.assertIn(s.door[0], s.street)
        self.assertTrue(b.build_parts(items, with_lod=True))


if __name__ == "__main__":
    unittest.main()
