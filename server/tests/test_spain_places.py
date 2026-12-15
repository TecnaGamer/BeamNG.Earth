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
    def test_every_old_town_lies_in_its_province(self):
        rows = town.typology()["old_towns"]
        self.assertGreaterEqual(len(rows), 40)
        self.assertEqual(len({r["name"] for r in rows}), len(rows))
        for r in rows:
            lat, lon, rad = r["at"]
            self.assertEqual(es.province(lat, lon), r["prov"], r["name"])
            self.assertTrue(150 <= rad <= 1500, r["name"])
            self.assertEqual(town.old_town_at(lat, lon), r["name"])

    def test_no_old_town_in_the_profiled_cities_neighbourhoods(self):
        """(there idealista18's neighbourhoods say which is old: old_towns would not be read)"""
        for r in town.typology()["old_towns"]:
            self.assertIsNone(town.place(*r["at"][:2])[1], r["name"])

    def test_every_zone_has_a_town_look_and_every_key_is_read(self):
        t = town.typology()
        regions = es.table()["regions"]
        self.assertEqual(set(t["zones"]), set(regions))
        national = t["types"]
        for zone, looks in t["zones"].items():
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

    def test_old_town_periods(self):
        w = town.era_weights(None, None, None, True)
        self.assertGreater(sum(w[:2]) / sum(w), .6)             # (mostly before 1940)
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
    def test_old_town_lookup(self):
        lat, lon, rad = next(r["at"] for r in town.typology()["old_towns"] if r["name"] == "sevilla")
        self.assertEqual(town.old_town_at(lat + .8 * rad / town.M_PER_DEG, lon), "sevilla")
        self.assertIsNone(town.old_town_at(lat + 1.3 * rad / town.M_PER_DEG, lon))
        self.assertIsNone(town.old_town_at(38.9943, -1.8585))                       # (Albacete: none listed)

    def flat(self, at, seed, year=None, **attrs):
        a = {"class": "apartments", "num_floors": 5, "seed_id": f"p{seed}", "_fr_neighbours": 2, **attrs}
        if year:
            a["_osm_year"] = year
        return b.plan(lot(7., 14.), a, neighbours=2, lat=at[0], lon=at[1])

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
