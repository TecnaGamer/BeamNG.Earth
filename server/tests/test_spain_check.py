"""Checking Spain's buildings in the game (spaincheck, tools/check_spain.py, beamngEarth_esselftest) and the guard that
keeps a failing model from taking a tile down (spainhouse_mesh.guarded). No network."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools"), str(Path(__file__).parent)]
import buildings as b  # noqa: E402
import spaincheck  # noqa: E402
import spainhouse_mesh  # noqa: E402
import spainhouses as es  # noqa: E402
import spaintown_mesh  # noqa: E402
from test_spain_towns import On, MAD, lot  # noqa: E402

LUA = ROOT / "mod" / "beamng_earth" / "lua" / "ge" / "extensions" / "beamngEarth" / "esselftest.lua"
LUAJIT = shutil.which("luajit")


class PointsTest(On):
    def test_the_game_and_the_server_have_the_same_points(self):
        got = {m[0]: (float(m[1]), float(m[2])) for m in re.findall(r"\{ '(\w+)', ([-\d.]+), ([-\d.]+) \}",
                                                                      LUA.read_text("utf-8"))}
        self.assertEqual(got, {k: v[:2] for k, v in spaincheck.POINTS.items()})

    def test_every_point_passes(self):
        for name, (lat, lon, *_) in spaincheck.POINTS.items():
            st = spaincheck.status(lat, lon, point=name)
            self.assertEqual(st["problems"], [], name)
            self.assertTrue(st["on"] and all(v is True for k, v in st["data"].items() if k != "traditional_es.npz"))
            self.assertEqual(st["sample"]["failed"], 0)

    def test_off_builds_nothing_and_says_so(self):
        with patch.object(es, "ON", False):
            st = spaincheck.status(*MAD, point="salamanca")
        self.assertFalse(st["on"])
        self.assertNotIn("sample", st)
        self.assertIn("not built (BNE_ES_HOUSES off)", st["problems"])

    def test_problems_are_found(self):
        st = spaincheck.status(*spaincheck.POINTS["aluche"][:2], point="aluche")
        st["sample"]["types"] = {"casco": 20, "-": 4}
        st["sample"]["max_near_tris"] = 9000
        got = " | ".join(spaincheck.problems("aluche", st))
        for words in ("stock generator", "expected mostly ['bloque']", "9000 triangles"):
            self.assertIn(words, got)

    def test_the_tool(self):
        env = {**os.environ, "BNE_ES_HOUSES": "off"}         # (it checks the code whatever the setting)
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "check_spain.py"), "41.38", "2.169"], capture_output=True,
                           text=True, timeout=300, env=env, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS here", r.stdout)


class GuardTest(On):
    def setUp(self):
        super().setUp()
        spainhouse_mesh.FAILED.clear()

    def street(self):
        items = []
        for k in range(4):
            s = b.plan(lot(14., 18.), {"class": "apartments", "num_floors": 6, "seed_id": f"g{k}", "_fr_neighbours": 2,
                                       "_osm_year": 1905}, neighbours=2, lat=MAD[0], lon=MAD[1])
            s.ring = s.ring + [15. * k, 0.]
            s.street, s.door = (0,), (0, 7.)
            items.append((s, 0., 0.))
        items.append((b.plan(lot(20., 20., 0., 40.), {"class": "industrial", "num_floors": 2, "seed_id": "shed"},
                             neighbours=0, lat=MAD[0], lon=MAD[1]), 0., 0.))
        return items

    def test_a_failing_model_is_drawn_plain_and_the_tile_still_builds(self):
        items = self.street()
        real = spaintown_mesh.old_front
        bad = items[1][0].seed

        def boom(w, st, *a, **k):
            if w.q.key == spaintown_mesh.Quads(w.q.mats, bad, False).key:
                raise ValueError("broken front")
            return real(w, st, *a, **k)
        with patch.object(spaintown_mesh, "old_front", boom), self.assertLogs("earthd.buildings", "WARNING") as logs:
            parts = b.build_parts(items, with_lod=True)
            solid = b.collision_mesh(items)
        self.assertTrue(parts and solid)
        self.assertEqual([bool(s.fr_house and s.fr_house.get("broken")) for s, _, _ in items], [0, 1, 0, 0, 0])
        kind = items[1][0].fr_house["town"]
        self.assertEqual(dict(spainhouse_mesh.FAILED), {f"{kind}: ValueError": 1})
        self.assertIn(f"es-houses: {kind}: ValueError drawn plain", logs.output[0])
        plain = b.build([items[1]])
        self.assertTrue(np.isfinite(plain[0]).all() and 4 <= len(plain[2]) <= 30)
        self.assertGreater(len(b.build([items[0]])[2]), 10 * len(plain[2]))       # (the others keep their models)

    def test_a_fault_elsewhere_still_raises(self):
        items = self.street()
        with patch.object(b, "_walls", side_effect=RuntimeError("not Spain's")), self.assertRaises(RuntimeError):
            b.build(items)
        self.assertFalse(spainhouse_mesh.FAILED)

    def test_nothing_is_tried_twice_when_nothing_fails(self):
        items = self.street()
        calls = []
        real = b.build_

        def counted(it, lite=False):
            calls.append(len(it))
            return real(it, lite)
        with patch.object(b, "build_", counted):
            b.build(items)
        self.assertEqual(calls, [len(items)])

    def test_a_look_that_raises_at_planning_keeps_the_stock_one(self):
        import spaintown
        with patch.object(spaintown, "adapt", side_effect=KeyError("es_styles")), \
                self.assertLogs("earthd.buildings", "WARNING") as logs:
            items = self.street()
        self.assertFalse(any(s.fr_house for s, _, _ in items[:4]))
        self.assertTrue(b.build(items) is not None)
        self.assertEqual(dict(spainhouse_mesh.FAILED), {"plan: KeyError": 5})     # (the shed asked too)
        self.assertIn("es-houses: plan: KeyError kept the stock look", logs.output[0])

    def test_party_walls_that_raise_are_left_out(self):
        import geodesy
        import spaintown
        from test_buildings import Feats
        f = geodesy.EnuFrame(*MAD)

        def ll(x, y, w, d):
            la, lo, _ = f.enu_to_geodetic(np.array([x, x + w, x + w, x, x]), np.array([y, y, y + d, y + d, y]), 0.)
            return np.stack([lo, la], 1)
        layer = Feats([f"r{k}" for k in range(3)], [ll(14. * k, 0., 14., 18.) for k in range(3)],
                      **{"class": ["apartments"] * 3, "num_floors": [6.] * 3, "height": [np.nan] * 3,
                         "min_height": [np.nan] * 3})
        flat = lambda la, lo: np.zeros(np.shape(la))                    # noqa: E731
        whole = b.tile_buildings(f, -256, -256, 256, 256, [layer], flat)
        with patch.object(spaintown, "party_walls", side_effect=IndexError("ring")), \
                self.assertLogs("earthd.buildings", "WARNING"):
            items = b.tile_buildings(f, -256, -256, 256, 256, [layer], flat)
        self.assertEqual(len(items), len(whole))
        self.assertEqual(dict(spainhouse_mesh.FAILED), {"party walls: IndexError": 1})
        self.assertTrue(b.build(items) is not None)


class RobustTest(On):
    """Footprints and tags as the map has them at their worst (slivers, repeated corners, rings either way round,
    storeys of 0 and 60, heights of 1 and 200 m, half-mapped parts) all over Spain: every building plans and builds,
    near, far and solid, with no fault caught by the guards, finite vertices, and storeys a person could live in."""
    PLACES = [p[:2] for p in spaincheck.POINTS.values()] + [
        (42.88, -8.54), (37.39, -5.99), (43.26, -2.93), (28.12, -15.43), (39.57, 2.65), (36.72, -4.42),
        (42.70, -.50), (40.97, -5.66), (38.99, -1.86), (43.36, -5.85), (35.89, -5.32)]
    TAGS = (("num_floors", (None, 0, 1, 2, 3, 5, 8, 12, 30, 60, float("nan"), -2, 2.5)),
            ("height", (None, 0, 1, 2.2, 3, 6, 9, 15, 30, 90, 200, float("nan"), -5)),
            ("roof_shape", (None, "", "flat", "gabled", "hipped", "pyramidal", "half-hipped", "skillion", "dome")),
            ("roof_height", (None, 0, 1, 3, 9)), ("roof_material", (None, "tiles", "slate", "metal")),
            ("facade_material", (None, "brick", "glass", "stone", "plaster", "tiles")),
            ("facade_color", (None, "#ffffff", "red", "#12")), ("roof_color", (None, "#a0522d", "zz")),
            ("cadastre_year", (None, 0, 1850, 1965, 2010)), ("_fr_neighbours", (None, 0, 1, 2)),
            ("min_height", (None, 0, 3)), ("building_height", (None, 20.)),
            ("_es_party", (None, {0: True}, {1: True, 3: True}, {99: True})))

    @staticmethod
    def ring(rng):
        import math
        w, d = (rng.uniform(4.5, 16), rng.uniform(3, 15)) if rng.random() < .6 else \
            (rng.choice((.6, 2, 5, 9, 14, 25, 60, 180)), rng.choice((.4, 1.5, 6, 11, 18, 40, 150)))
        k = rng.randrange(8)
        if k == 1:
            r = [[0, 0], [w, 0], [w, d / 3], [w / 3, d / 3], [w / 3, d], [0, d]]
        elif k == 2:
            r = [[0, 0], [w, 0], [w / 2, d]]
        elif k == 3:
            n = rng.choice((5, 12, 40, 90))
            r = [[w * math.cos(2 * math.pi * i / n), d * math.sin(2 * math.pi * i / n)] for i in range(n)]
        elif k == 4:
            r = [[0, 0], [w / 2, 1e-4], [w, 0], [w, 0], [w, d], [0, d], [0, d + 1e-6]]
        elif k == 5:
            r = [[0, 0], [0, d], [w, d], [w, 0]]
        elif k == 6:
            r = [[0, 0], [w, 0], [w, d], [2 * w / 3, d], [2 * w / 3, d / 4], [w / 3, d / 4], [w / 3, d], [0, d]]
        else:
            r = [[0, 0], [w, 0], [w, d], [0, d]]
        a = rng.random() * 6.28
        return np.array(r, float) @ np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]]) + [120., -80.]

    def run_some(self, n, seed, houses):
        import random
        rng = random.Random(seed)
        kinds, odd = set(), []
        for i in range(n):
            lat, lon = rng.choice(self.PLACES)
            attrs = {"seed_id": f"rb{seed}-{i}", "class": rng.choice(
                ("house", "detached", "apartments", "residential", "terrace", "yes", "bungalow", "church", "retail",
                 "farm", "garage", None))}
            for key, values in self.TAGS:
                v = rng.choice(values)
                if v is not None:
                    attrs[key] = v
            ring = self.ring(rng)
            if houses:              # (what the house models take: francehouses.eligible)
                attrs.update({"class": rng.choice(("house", "detached", "semidetached_house", "terrace")),
                              "num_floors": rng.choice((None, 0, 1, 2, 3, float("nan"))),
                              "height": rng.choice((None, 2.6, 3, 4.5, 6, 9, 13, float("nan")))})
                for key in ("min_height", "building_height", "roof_shape", "facade_material"):
                    attrs.pop(key, None)
            spec = b.plan(ring, attrs, neighbours=attrs.get("_fr_neighbours") or 0, lat=lat, lon=lon)
            st = spec.fr_house or {}
            kinds.add(st.get("town") or ("house" if st.get("kit") == "es" else "stock"))
            if st.get("town") and (spec.floors < 2 and "building_height" not in attrs or not 2.5 <= st["fh"] <= 4.85 or not 2.4 <= st["gh"] <= 6.7):
                odd.append(("storey", attrs, spec.floors, spec.height))
            if st.get("kit") == "es" and not st.get("town") and not (
                    1 <= spec.floors <= 3 and 2. <= spec.height <= 14.5 and 2. <= spec.floor_h <= 4.6):
                odd.append(("house", attrs, spec.floors, spec.height))
            for lite in (False, True):
                m = b.build([(spec, 0., 0.)], lite)
                if m is not None and not (np.isfinite(m[0]).all() and (not len(m[2]) or m[2].max() < len(m[0]))):
                    odd.append(("mesh", attrs))
            b.collision_mesh([(spec, 0., 0.)])
        self.assertEqual(odd[:3], [])
        self.assertFalse(spainhouse_mesh.FAILED)
        return kinds

    def test_buildings_of_every_kind(self):
        spainhouse_mesh.FAILED.clear()
        kinds = self.run_some(1200, 7, False)
        self.assertLessEqual({"stock", "torre", "bloque", "casco", "popular", "pau"}, kinds)

    def test_houses(self):
        spainhouse_mesh.FAILED.clear()
        self.assertIn("house", self.run_some(1200, 1, True))

    def test_a_storey_count_of_zero_or_one_in_a_tall_house_goes_by_the_height(self):
        """building:levels=0 (a roof on posts in OSM) or 1 storey in 13 m drew one storey 6 to 12 m tall."""
        for floors, height, want in ((0, 6., 2), (1, 13., 3), (1, 6., 2), (2, 6., 2), (1, 3.5, 1)):
            s = b.plan(lot(10., 8.), {"class": "house", "num_floors": floors, "height": height, "roof_shape": "flat",
                                      "seed_id": f"h{floors}-{height}"}, lat=MAD[0], lon=MAD[1])
            self.assertEqual(s.fr_house.get("kit"), "es")
            self.assertEqual((floors, height, s.floors), (floors, height, want))
            self.assertLessEqual(s.floor_h, 14. / 3)      # (a house is 14 m at most: francehouses.eligible)


class RailAlphaTest(unittest.TestCase):
    def test_the_bars_keep_their_cover_down_the_mips(self):
        """D2: the alpha-tested railings (alphaRef 90) should not thin out with distance: the share of texels kept by
        the test, mip by mip (box-filtered as the mips are made), keeps two thirds of the full size's at least (and
        no more than half again: bars gone solid) down to 32 px (past it the far mesh has no railings)."""
        from PIL import Image
        folder = ROOT / "mod" / "texture_sources" / "levels" / "beamng_earth" / "art" / "shapes" / "beamngEarth" / "es_houses"
        for name in ("forja", "barrote", "balaustre"):
            a = np.asarray(Image.open(folder / f"{name}.color.webp").convert("RGBA"), np.float64)[..., 3]
            full = (a >= 90).mean()
            while min(a.shape) > 32:
                a = a.reshape(a.shape[0] // 2, 2, a.shape[1] // 2, 2).mean((1, 3))
                self.assertTrue(2 / 3 < (a >= 90).mean() / full < 1.5, (name, a.shape))


class LuaTest(unittest.TestCase):
    def test_the_in_game_checks(self):
        script = ROOT / "mod" / "tests" / "test_esselftest.lua"
        if LUAJIT:
            r = subprocess.run([LUAJIT, str(script)], capture_output=True, text=True, timeout=60, cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("test_esselftest: OK", r.stdout)
            return
        try:
            import lupa.luajit21 as lupa
        except ImportError:
            self.skipTest("neither luajit nor lupa installed")
        lua = lupa.LuaRuntime()
        lua.globals().TEST_DIR = str(script.parent)
        lua.execute("arg = nil; os.exit = function(c) error('failed ' .. tostring(c)) end")
        lua.execute(script.read_text("utf-8"))

    def test_the_mod_hands_it_the_answer(self):
        core = (LUA.parent / "core.lua").read_text("utf-8")
        self.assertIn("elseif t == 'es_status_result' then", core)
        self.assertIn("function M.buildingShapesNear(x, y, r)", (LUA.parent / "roads.lua").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
