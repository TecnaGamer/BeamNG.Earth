"""ecoregion.py: RESOLVE's Ecoregions 2017 at a point, and the vegetation rules' ECO_* lists by name."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import ecoregion as er  # noqa: E402
import vegetation as veg  # noqa: E402


class EcoregionTest(unittest.TestCase):
    def name_at(self, lat, lon):
        return er.name(int(er.eco_many(np.array([lat]), np.array([lon]))[0]))

    def test_places(self):
        self.assertEqual(self.name_at(52.23, 21.0), "Central European mixed forests")
        self.assertEqual(self.name_at(66.5, 25.7), "Scandinavian and Russian taiga")
        self.assertEqual(self.name_at(-15.8, -47.9), "Cerrado")
        self.assertEqual(self.name_at(35.0, -116.0), "Mojave desert")
        self.assertEqual(self.name_at(0.0, -30.0), "", "the open sea")

    def test_coast_takes_the_nearest_land(self):
        self.assertNotEqual(self.name_at(43.296, 5.36), "", "Marseille's quay")

    def test_biomes(self):
        e = er.eco_many(np.array([52.23, 41.9, -3.1]), np.array([21.0, 12.5, -60.0]))
        self.assertEqual(er.biome_of(e).tolist(), [er.B_TEMP_BROAD, er.B_MEDITERRANEAN, er.B_TROP_MOIST])

    def test_rule_lists_by_name(self):
        """The ECO_* lists hold the ecoregions their comments name (ECO_IDs are RESOLVE's; a rebuilt raster from
        another release would renumber them)."""
        self.assertEqual(set(veg.ECO_CREOSOTE), set(er.ids(
            "Baja California desert", "Chihuahuan desert", "Gulf of California xeric scrub", "Mojave desert",
            "Sonoran desert")))
        rs = species_rs_sets()           # (the species rules' own lists: native/earthfast/src/species.rs)
        self.assertEqual(set(rs["ECO_BROAD_SHARES"]), set(er.ids("Cantabrian mixed forests",
                                                                 "Northwest Iberian montane forests")))
        self.assertIn(er.ids("Iberian conifer forests")[0], rs["ECO_JUNIPER"])
        self.assertIn(er.ids("Mediterranean High Atlas juniper steppe")[0], rs["ECO_JUNIPER"])
        self.assertEqual(list(rs["ECO_MED"]), list(veg.ECO_MED), "species.rs's ECO_MED is vegetation's (eco_med)")
        for e in veg.ECO_MED:
            self.assertEqual(er._meta[e][1], er.B_MEDITERRANEAN, er.name(e))
            self.assertIn(er._meta[e][2], ("Palearctic", "Neotropic", "Afrotropic"), er.name(e))
        self.assertEqual(set(veg.ECO_MED) - set(k for k, v in er._meta.items() if v[2] == "Palearctic"),
                         set(er.ids("Chilean Matorral", "Fynbos shrubland", "Renosterveld shrubland")))
        for e in rs["ECO_LAUREL"]:
            self.assertTrue("evergreen" in er.name(e) or "subtropical broadleaf" in er.name(e), er.name(e))
        self.assertEqual(set(rs["ECO_MARITIME_PINE"]), set(er.ids("Cantabrian mixed forests",
                                                                "Northwest Iberian montane forests")))


def species_rs_sets():
    """species.rs's `const ECO_*: [i64; n] = [...]` lists by name."""
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "native" / "earthfast" / "src" / "species.rs").read_text(encoding="utf-8")
    return {m.group(1): [int(v) for v in m.group(2).split(",") if v.strip()]
            for m in re.finditer(r"^const (ECO_\w+): \[i64; \d+\] = \[([^\]]*)\];", src, re.M)}


if __name__ == "__main__":
    unittest.main()
