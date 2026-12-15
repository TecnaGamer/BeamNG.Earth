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
