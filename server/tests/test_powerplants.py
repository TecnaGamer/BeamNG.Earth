"""Power plants (powerplants.py, earthfast 663 powerplants.rs, buildings' cooling towers and chimneys): the bundled
index, the map layer's query, the generic kit's layout, the mapped structures' shells, and the plant stream's rows."""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

import fast
import powerplants as pp


def native():
    return fast._ef is not None and getattr(fast._ef, "VERSION", 0) >= pp.NEED


class Index(unittest.TestCase):
    def test_loads_sorted_and_pinned(self):
        d = pp._load()
        self.assertIsNotNone(d, "power_plants.npz missing or not its pinned hash")
        self.assertGreater(len(d["p_lat"]), 5000)
        self.assertTrue((np.diff(d["p_lat"]) >= 0).all())
        self.assertTrue((np.diff(d["s_lat"]) >= 0).all())
        self.assertTrue(set(np.unique(d["p_fuel"]).tolist()) <= set(range(len(pp.FUELS))))

    @unittest.skipUnless(native(), "earthfast 663")
    def test_known_plants(self):
        near = {p["name"]: p for p in pp.map_items(53.737, -0.997, 3.0)}
        self.assertIn("Drax Power Station", near)
        self.assertEqual(near["Drax Power Station"]["fuel"], "B")     # (OSM: biomass since its conversion)
        gavin = [p for p in pp.map_items(38.935, -82.115, 3.0) if "Gavin" in p["name"]]
        self.assertTrue(gavin and gavin[0]["fuel"] == "C" and not gavin[0]["closed"])

    @unittest.skipUnless(native(), "earthfast 663")
    def test_map_ranks_by_size_within_radius(self):
        items = pp.map_items(51.0, 10.0, 600.0, max_n=50)
        self.assertEqual(len(items), 50)
        mw = [p["mw"] if p["mw"] is not None else -1 for p in items]
        self.assertEqual(mw, sorted(mw, reverse=True))
        self.assertTrue(all(p["km"] <= 600.0 for p in items))

    @unittest.skipUnless(native(), "earthfast 663")
    def test_box_wraps_the_antimeridian(self):
        lat = np.array([0, 0, 0], np.int32)
        lon = np.array([-179_900_000, 0, 179_900_000], np.int32)
        got = fast._ef.pp_box(lat, lon, -1, 179_000_000, 1, -179_000_000)
        self.assertEqual(list(got), [0, 2])

    @unittest.skipUnless(native(), "earthfast 663")
    def test_drax_structures(self):
        s = pp.structures(53.72, -1.02, 53.75, -0.98)
        towers = [x for x in s if x["kind"] == pp.KIND_COOLING]
        stacks = [x for x in s if x["kind"] == pp.KIND_CHIMNEY]
        self.assertGreaterEqual(len(towers), 12)
        self.assertTrue(any(x["height"] == 259.0 for x in stacks), "Drax's 259 m main chimney")
        self.assertTrue(all(x["plant"] >= 0 for x in towers))


@unittest.skipUnless(native(), "earthfast 663")
class Kernels(unittest.TestCase):
    def test_structure_rules(self):
        k = fast._ef.pp_structure(0, 91.0, 0.98, 114.0)
        self.assertEqual(k[0], 0)
        self.assertEqual(k[1], 114.0)
        self.assertIsNone(fast._ef.pp_structure(0, 20.0, 0.98, float("nan")), "a small round block is no tower")
        self.assertIsNone(fast._ef.pp_structure(0, 90.0, 0.6, float("nan")), "a cell bank is not round")
        self.assertIsNone(fast._ef.pp_structure(0, 90.0, 0.98, 20.0), "a low roof is no hyperbolic tower")
        self.assertAlmostEqual(fast._ef.pp_structure(0, 100.0, 0.98, float("nan"))[1], 125.0)
        k = fast._ef.pp_structure(0, 210.0, 0.99, 165.0)       # (Cattenom: the cadastre ring holds the basin)
        self.assertEqual(k[1], 165.0)
        self.assertAlmostEqual(k[2], 66.0, "the base from the height, not the 210 m ring")
        c = fast._ef.pp_structure(1, 28.0, 0.9, 259.0)
        self.assertEqual((c[0], c[1]), (1, 259.0))
        self.assertEqual(fast._ef.pp_structure(1, 8.0, 1.0, float("nan"))[1], 45.0, "a guessed chimney is modest")
        self.assertIsNone(fast._ef.pp_structure(1, 3.0, 1.0, 5.0), "a 5 m chimney is a house's")

    def test_shell(self):
        q, uv, slot = fast._ef.pp_shell(0, 10.0, 20.0, 5.0, 114.0, 45.0, 27.0, 0.78, 30.0, 32, 6.0, True)
        q = np.asarray(q)
        self.assertEqual(q.shape[1:], (4, 3))
        self.assertAlmostEqual(q[:, :, 2].min(), 5.0)
        self.assertAlmostEqual(q[:, :, 2].max(), 119.0)
        r = np.hypot(q[:, :, 0] - 10.0, q[:, :, 1] - 20.0)
        self.assertLessEqual(r.max(), 45.0 + 1e-9)
        waist = r[np.abs(q[:, :, 2] - (5.0 + 0.78 * 114)) < 1e-6]
        self.assertTrue(len(waist) and waist.min() < 27.01, "the throat")
        self.assertEqual(set(np.asarray(slot).tolist()), {0, 1, 2})
        _q, _u, s2 = fast._ef.pp_shell(1, 0.0, 0.0, 0.0, 200.0, 10.0, 10.0, 0.5, 7.0, 24, 6.0, True)
        self.assertIn(1, set(np.asarray(s2).tolist()), "a tall chimney's bands")

    def test_layout_deterministic(self):
        a = fast._ef.pp_layout(fast._ef.pp_seed("pp:1:2"), "C", 2400.0, False, False)
        b = fast._ef.pp_layout(fast._ef.pp_seed("pp:1:2"), "C", 2400.0, False, False)
        self.assertEqual(a, b)
        solids, sources, lights, reach, yaw = a
        shapes = [s[0] for s in solids]
        self.assertIn("tower", shapes)
        self.assertIn("stack", shapes)
        self.assertNotIn("pylon", shapes, "pylons left out: the power lines draw the real ones")
        self.assertTrue(any(s[0] == "tower" for s in sources) and lights and 0 <= yaw < 360 and reach > 100)

    def test_layout_closed_and_towers_gone(self):
        solids, sources, _l, _r, _y = fast._ef.pp_layout(7, "N", 2600.0, True, True)
        self.assertEqual(sources, [], "a closed plant has no steam")
        self.assertNotIn("tower", [s[0] for s in solids], "its towers demolished")
        self.assertIn("dome", [s[0] for s in solids])

    def test_seed_fixed(self):
        # FNV-1a 64 of b"a": the same on every platform
        self.assertEqual(fast._ef.pp_seed("a"), 0xAF63DC4C8601EC8C)


@unittest.skipUnless(native(), "earthfast 663")
class Stream(unittest.TestCase):
    def test_rows(self):
        import geotiles
        z = 11
        gx, gy = geotiles.tile_of(53.737, -0.997, z)
        clat, clon, south, west, north, east = geotiles.info(gx, gy, z)
        frame = geotiles.frame(gx, gy, z)
        plants = pp.stream_plants(south, west, north, east, owns=lambda la, lo: geotiles.tile_of(la, lo, z) == (gx, gy))
        rows = pp.geotile_rows(frame, plants, lambda la, lo: np.full(len(la), 5.0))
        drax = [r for r in rows if r["name"] == "Drax Power Station"]
        self.assertEqual(len(drax), 1)
        d = drax[0]
        self.assertEqual(d["solids"], [], "a mapped plant gets no generic kit")
        self.assertGreaterEqual(len([s for s in d["sources"] if s["kind"] == "tower"]), 12)
        self.assertTrue(all(s["z"] > 100 for s in d["sources"] if s["kind"] == "tower"))
        self.assertTrue(d["stands"])
        self.assertIsNone(pp.geotile_rows(frame, plants, lambda la, lo: np.full(len(la), np.nan)),
                          "unknown ground: asked again, nothing kept")

    def test_kit_only_unmapped(self):
        p = {"id": "pp:1:2", "fuel": "C", "mw": 1200, "closed": False, "towersGone": False, "osmArea": False}
        self.assertTrue(pp.kit_eligible(p))
        self.assertFalse(pp.kit_eligible(dict(p, osmArea=True)))
        self.assertFalse(pp.kit_eligible(dict(p, mw=60)))
        solids, sources, lights = pp.kit(p)
        self.assertTrue(solids and sources and lights)


@unittest.skipUnless(native(), "earthfast 663")
class Buildings(unittest.TestCase):
    def test_round_cooling_tower_is_a_shell(self):
        import buildings as B
        a = np.linspace(0, 2 * math.pi, 33)[:-1]
        ring = np.stack([45 * np.cos(a), 45 * np.sin(a)], 1)
        spec = B.plan(ring, {"class": "cooling_tower", "height": 114.0})
        self.assertEqual(spec.cls, "cooling_tower")
        self.assertEqual(spec.height, 114.0)
        mesh = B.build([(spec, 0.0, 0.0)])
        self.assertIsNotNone(mesh)
        square = np.array([[0, 0], [80, 0], [80, 20], [0, 20]], float)
        self.assertNotEqual(B.plan(square, {"class": "cooling_tower"}).cls, "cooling_tower", "a cell bank stays a block")

    def test_free_chimney(self):
        import buildings as B
        spec = B._power_spec(B.power_ring(0, 0, 20.0)[:-1], "chimney", 259.0, "s")
        self.assertEqual((spec.cls, spec.height), ("chimney", 259.0))


class Published(unittest.TestCase):
    """The weekly index the data repo publishes: read when the switch names it and it checks, else the bundled one."""

    def _staged(self, tmp, plants_delta=0):
        import json
        import shutil
        d = os.path.join(tmp, "powerplants")
        os.makedirs(d)
        shutil.copyfile(pp.PATH, os.path.join(d, pp.FILE))
        import hashlib
        body = open(pp.PATH, "rb").read()
        z = pp._load()
        m = {"format": 1, "name": "powerplants", "version": "v3", "build": hashlib.sha256(body).hexdigest()[:16],
             "plants": len(z["p_lat"]) + plants_delta, "structures": len(z["s_lat"]),
             "files": [{"path": pp.FILE, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}]}
        with open(os.path.join(d, "manifest.json"), "w") as f:
            json.dump(m, f)
        return m

    def tearDown(self):
        pp.configure(None, None)

    @unittest.skipUnless(native(), "earthfast 663")
    def test_published_used(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            m = self._staged(tmp)
            pp.configure(None, None, local=tmp)
            self.assertEqual(pp.identity(), "v3-" + m["build"])
            self.assertEqual(pp.identity(live=False), "bundled-" + pp.DATA_SHA256[:16], "the building tiles' source")
            self.assertTrue(any("Drax" in p["name"] for p in pp.map_items(53.737, -0.997, 3.0)))

    def test_bad_published_falls_back(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self._staged(tmp, plants_delta=5)        # (the manifest's counts are not the file's)
            pp.configure(None, None, local=tmp)
            self.assertTrue(pp.identity().startswith("bundled-"))

    def test_manifest_rules(self):
        good = {"format": 1, "name": "powerplants", "version": "v12", "build": "0" * 16, "plants": 5, "structures": 0,
                "files": [{"path": pp.FILE, "size": 10, "sha256": "a" * 64}]}
        self.assertIsNotNone(pp.check_manifest(good))
        for k, v in (("version", "w1"), ("name", "nbiskew"), ("format", 2), ("plants", -1)):
            self.assertIsNone(pp.check_manifest(dict(good, **{k: v})), k)
        self.assertIsNone(pp.check_manifest(dict(good, files=[{"path": "../x", "size": 10, "sha256": "a" * 64}])))

    def test_validate_refuses_unsorted(self):
        d = {k: np.array(v) for k, v in pp._load().items()}
        d["p_lat"] = d["p_lat"][::-1].copy()
        with self.assertRaises(ValueError):
            pp.validate(d)


if __name__ == "__main__":
    unittest.main()
