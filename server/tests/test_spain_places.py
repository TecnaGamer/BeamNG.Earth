"""Where Spain's looks apply (spainhouses.zone, spaintown.place / old_town_at) and the data that says how (es_styles.json,
es_typology.json's zones and old_towns): every entry where it claims to be, every override a key the models read, and
a building's zone by its own place. No network."""
from pathlib import Path
import re
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(Path(__file__).parent)]
import buildings as b  # noqa: E402
import spainhouses as es  # noqa: E402
import spaintown as town  # noqa: E402
from test_spain_towns import On, lot  # noqa: E402

HEX = re.compile(r"^#[0-9a-f]{6}$")
WEIGHTS = ("balcony", "rail", "shutters", "base", "crown")
EXTRA = {"brick", "brick_rgb", "iron_rgb"}          # (keys a zone or a city may set that a national type has not)


class DataTest(unittest.TestCase):
    def test_every_district_lies_in_its_province(self):
        t = town.typology()
        self.assertGreaterEqual(len(t["old_towns"]), 40)
        self.assertGreaterEqual(len(t["ensanches"]), 10)
        self.assertGreaterEqual(len(t["resorts"]), 25)
        names = [r["name"] for key, _ in town.DISTRICTS for r in t[key]]
        self.assertEqual(len(set(names)), len(names))
        for k, (key, kind) in enumerate(town.DISTRICTS):
            self.assertIn(kind + "_era", t)
            for r in t[key]:
                lat, lon, rad = r["at"]
                self.assertEqual(es.province(lat, lon), r["prov"], r["name"])
                self.assertTrue(150 <= rad <= (2500 if kind == "resort" else 1500), r["name"])
                got = town.district_at(lat, lon)
                # (its own centre is its own, unless an earlier list's district covers it: that one goes first)
                self.assertTrue(got == (kind, r["name"]) or got[0] in [d for _, d in town.DISTRICTS[:k]], (r, got))

    def test_no_old_town_in_the_profiled_cities_neighbourhoods(self):
        """(there idealista18's neighbourhoods say which is old: old_towns would not be read)"""
        for r in town.typology()["old_towns"]:
            self.assertIsNone(town.place(*r["at"][:2])[1], r["name"])

    def test_every_zone_has_a_town_look_and_every_key_is_read(self):
        t = town.typology()
        regions = es.table()["regions"]
        self.assertEqual(set(t["zones"]), set(regions))
        national = t["types"]
        for zone, looks in [*t["zones"].items(), *((k[:-5], t[k]) for k in t if k.endswith("_look"))]:
            for kind, values in looks.items():
                self.assertIn(kind, {"*", *national}, (zone, kind))
                keys = set(national["casco" if kind == "*" else kind])
                for key, v in values.items():
                    self.assertIn(key, keys | EXTRA, (zone, kind, key))
                    if key in WEIGHTS:
                        allowed = set().union(*(national[k][key] for k in national))
                        self.assertLessEqual(set(v), allowed, (zone, kind, key))
                        self.assertTrue(all(w >= 0 for w in v.values()) and sum(v.values()) > 0, (zone, kind, key))
                    elif key.endswith("rgb") or key == "walls":
                        self.assertTrue(v and all(HEX.match(c) for c in v), (zone, kind, key))
                    elif isinstance(v, (int, float)):
                        self.assertTrue(0 <= v <= 1, (zone, kind, key))

    def test_district_periods(self):
        w = town.era_weights(None, None, None, "old_town")
        self.assertGreater(sum(w[:2]) / sum(w), .6)             # (mostly before 1940)
        w = town.era_weights(None, None, None, "ensanche")
        self.assertGreater(w[1], max(w[0], w[3], w[4], w[5]))   # (1900-1939 first)
        w = town.era_weights(None, None, None, "resort")
        self.assertGreater(sum(w[3:5]) / sum(w), .65)           # (the boom: 1960-1999)
        self.assertLess(sum(town.era_weights(None, None, None)[:2]) / sum(town.typology()["default_era"]), .3)

    def test_the_zone_rules_name_known_zones_and_provinces(self):
        t = es.table()
        codes = {f"{k:02d}" for k in range(1, 53)}
        for rule in t["rules"]:
            self.assertIn(rule["region"], t["regions"])
            self.assertLessEqual(set(rule["prov"]), codes)
        for k in sorted(codes):         # (every province has a zone at no altitude: a rule without one catches it)
            self.assertTrue(any(k in r["prov"] and not any(x.endswith("_alt") for x in r) for r in t["rules"]), k)


class PlaceTest(On):
    def test_a_resort_block_has_terraces_and_its_look(self):
        bnd = next(r["at"][:2] for r in town.typology()["resorts"] if r["name"] == "benidorm")
        look = town.typology()["resort_look"]
        walls = {es.rgb(c) for c in look["*"]["walls"]}
        got = [self.flat(bnd, k, 1975, num_floors=9).fr_house for k in range(16)]
        self.assertTrue(all(st["town"] == "bloque" and st["hang"] == "terrace" or st["hang"] == "none" for st in got))
        self.assertGreaterEqual(sum(st["hang"] == "terrace" for st in got), 13)
        self.assertTrue(all(st["rail"] in look["bloque"]["rail"] for st in got))
        plain = [st for st in got if st["family"] in ("render", "sgraffito")]
        self.assertTrue(plain and all(b.LOOKS[st["wall"]][1] in walls for st in plain))
        kinds = [self.flat(bnd, 100 + k, width=14.).fr_house["town"] for k in range(30)]    # (no year: the boom's)
        self.assertGreaterEqual(sum(k in ("bloque", "pau") for k in kinds), 25, kinds)

    def test_an_old_building_in_an_ensanche_is_ensanche(self):
        at = next(r["at"][:2] for r in town.typology()["ensanches"] if r["name"] == "bilbao_abando")
        self.assertEqual(town.district_at(*at), ("ensanche", "bilbao_abando"))
        kinds = [self.flat(at, k, 1915, width=14., num_floors=6).fr_house["town"] for k in range(10)]
        self.assertEqual(set(kinds), {"ensanche"})

    def test_old_town_lookup(self):
        lat, lon, rad = next(r["at"] for r in town.typology()["old_towns"] if r["name"] == "sevilla")
        self.assertEqual(town.old_town_at(lat + .8 * rad / town.M_PER_DEG, lon), "sevilla")
        self.assertIsNone(town.old_town_at(lat + 1.3 * rad / town.M_PER_DEG, lon))
        self.assertIsNone(town.old_town_at(38.9943, -1.8585))                       # (Albacete: none listed)

    def flat(self, at, seed, year=None, width=7., **attrs):
        a = {"class": "apartments", "num_floors": 5, "seed_id": f"p{seed}", "_fr_neighbours": 2, **attrs}
        if year:
            a["_osm_year"] = year
        return b.plan(lot(width, 14.), a, neighbours=2, lat=at[0], lon=at[1])

    def test_an_old_building_in_an_old_town_is_casco(self):
        for name in ("sevilla", "bilbao", "a_coruna", "las_palmas", "toledo"):
            at = next(r["at"][:2] for r in town.typology()["old_towns"] if r["name"] == name)
            kinds = [self.flat(at, k, 1905 if k % 2 else None).fr_house["town"] for k in range(20)]
            self.assertTrue(all(kinds[k] == "casco" for k in range(1, 20, 2)), (name, kinds))
            self.assertGreaterEqual(kinds.count("casco"), 14, (name, kinds))   # (and most of those of no known year)

    def test_the_zone_looks_show(self):
        """Seville's whitewash and albero, Las Palmas' wooden balconies, a profiled city as its profile says."""
        sev = next(r["at"][:2] for r in town.typology()["old_towns"] if r["name"] == "sevilla")
        lpa = next(r["at"][:2] for r in town.typology()["old_towns"] if r["name"] == "las_palmas")
        andalucia = {es.rgb(c) for c in town.preset("casco", None, "andalucia")["walls"]}
        plain = [st for st in (self.flat(sev, k, 1890).fr_house for k in range(16)) if st["family"] in ("render", "sgraffito")]
        self.assertGreater(len(plain), 8)
        self.assertTrue(all(b.LOOKS[st["wall"]][1] in andalucia for st in plain))
        p = town.preset("casco", None, "andalucia")
        self.assertEqual(p["walls"], town.typology()["zones"]["andalucia"]["casco"]["walls"])     # (the type's own)
        self.assertEqual(town.preset("ensanche", None, "andalucia")["walls"],
                         town.typology()["zones"]["andalucia"]["*"]["walls"])                    # (else the zone's)
        self.assertGreater(p["rail"]["forja"], .8)
        wood = {es.rgb(c) for c in town.typology()["zones"]["canarias"]["*"]["iron_rgb"]}
        irons = {self.flat(lpa, k, 1890).fr_house["iron"] for k in range(12)}
        self.assertLessEqual(irons, wood)
        # (a profiled city keeps its own: Barcelona's casco is not Catalonia's town look)
        own = town.typology()["cities"]["barcelona"]["types"]["casco"]
        self.assertEqual(town.preset("casco", "barcelona", "cataluna")["shutters"],
                         own.get("shutters", town.typology()["types"]["casco"]["shutters"]))
        self.assertNotEqual(town.preset("casco", None, "cataluna")["sgraffito"],
                            town.typology()["types"]["casco"]["sgraffito"])

    def test_a_building_takes_the_zone_where_it_stands(self):
        """(by the tile's centre a whole tile took one zone)"""
        from unittest.mock import patch
        sev = (37.3900, -5.9930)
        with patch.object(es, "style", wraps=es.style) as style:
            b.plan(lot(30., 30.), {"class": "commercial", "num_floors": 2, "seed_id": "z", "_fr_location": sev,
                                   "_fr_altitude": 9.}, lat=40.4270, lon=-3.6830)           # (the tile: Madrid)
        self.assertEqual(style.call_args.args, (*sev, 9.))
        self.assertEqual(es.style(*sev).name, "es_andalucia")


if __name__ == "__main__":
    unittest.main()
