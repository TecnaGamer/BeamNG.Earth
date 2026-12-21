"""India's street trees (indiatrees.py, vegetation.py's hook, tools/build_india_trees.py's shapes): the rules by context,
the groups' numbers and tile names, nothing changed elsewhere (France, the USA), and every catalogued shape in the mod."""
import json
import re
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import indiatrees as it  # noqa: E402
import vegetation as veg  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "mod" / "beamng_earth"
ART = MOD / "levels" / "beamng_earth" / "art" / "shapes" / "beamngEarth" / "in_trees"
CATALOG = MOD / "lua" / "ge" / "extensions" / "beamngEarth" / "inTreeAssets.lua"
BASE = veg.G_IN_NEEM
SLENDER = {"bne_in_tree_neem_2", "bne_in_tree_gulmohar_1", "bne_in_tree_eucalyptus_1"}


def run(th, lcls, lat=27.9, lon=79.9, major=False, u_keep=0.0, u_pick=0.0, u_banyan=0.9, u_height=0.5,
        group=None):
    th = np.atleast_1d(np.asarray(th, np.float64))
    n = len(th)
    b = lambda v: np.broadcast_to(np.asarray(v), (n,)).copy()      # noqa: E731
    g = b(veg.G_DECIDUOUS if group is None else group).astype(np.uint8)
    return it.apply(g, th, b(lat), b(lon), b(lcls), b(major), b(u_keep), b(u_pick), b(u_banyan), b(u_height), BASE,
                    veg.INDIA_REPLACE)


class RulesTest(unittest.TestCase):
    def test_low_tops_are_thinned_by_hash(self):
        u = np.linspace(0, 0.999, 1000)
        keep, th, group, is_tree = run(np.full(1000, 1.2), 50, u_keep=u, group=veg.G_SHRUB)
        self.assertAlmostEqual(keep.mean(), it.LOW_KEEP, delta=0.01)
        self.assertFalse(is_tree.any(), "what is kept stays the bush it was")
        keep, *_ = run(np.full(1000, 1.2), 10, u_keep=u, group=veg.G_SHRUB)
        self.assertAlmostEqual(keep.mean(), it.LOW_KEEP, delta=0.01)
        keep, *_ = run(np.full(100, 1.2), 40, u_keep=0.99, group=veg.G_SHRUB)          # (cropland: its crops stay)
        self.assertTrue(keep.all())
        keep, *_ = run(np.full(100, 1.2), 30, u_keep=0.99, group=veg.G_SHRUB)
        self.assertTrue(keep.all())

    def test_two_to_three_metre_tops_become_street_trees(self):
        keep, th, group, is_tree = run([2.0, 2.5, 2.99], 50, group=veg.G_SHRUB)
        self.assertTrue(keep.all() and is_tree.all())
        self.assertTrue(((th > 4.1) & (th < 4.9)).all(), th)
        self.assertTrue(((group >= BASE) & (group < BASE + len(it.NAMES))).all())
        _, th, group, is_tree = run([2.5], 20, group=veg.G_SHRUB)                      # (shrubland: untouched)
        self.assertEqual((th[0], group[0], bool(is_tree[0])), (2.5, veg.G_SHRUB, False))
        _, th, group, is_tree = run([2.5], 10, lat=33.0, group=veg.G_SHRUB)            # (Himalayan forest: not a grove)
        self.assertEqual((th[0], group[0], bool(is_tree[0])), (2.5, veg.G_SHRUB, False))

    def test_converted_small_tops_are_thinned_to_keep_the_tree_count_near_stock(self):
        u = np.linspace(0, 0.999, 1000)
        keep, th, group, is_tree = run(np.full(1000, 2.5), 50, u_keep=u, group=veg.G_SHRUB)
        self.assertAlmostEqual(keep.mean(), it.MID_KEEP, delta=0.01)
        # the user's 9-tile area (Rampur, UP): 65,229 trees and 13,951 tops of 2-3 m in towns and tree cover
        self.assertLessEqual((65229 + 13951 * it.MID_KEEP) / 65229, 1.15)

    def test_group_by_context(self):
        u = np.linspace(0, 0.999, 2000)
        n = len(u)

        def shares(lcls, major=False, lat=27.9, th=9.0):
            _, _, g, _ = run(np.full(n, th), lcls, lat=lat, major=major, u_pick=u)
            return {name: float((g == BASE + k).mean()) for k, name in enumerate(it.NAMES)}
        street = shares(50)
        self.assertGreater(street["in_neem"], street["in_gulmohar"])
        self.assertGreater(street["in_peepal"], 0.15)
        self.assertGreater(street["in_mango"], 0.15)
        self.assertLess(street["in_eucalyptus"], 0.10)
        highway = shares(10, major=True)
        self.assertGreater(highway["in_eucalyptus"], 0.45)
        crop = shares(40)
        self.assertGreater(crop["in_mango"], 0.5)
        self.assertGreater(crop["in_neem"], 0.3)
        self.assertEqual(crop["in_gulmohar"], 0.0)
        grove = shares(10)
        self.assertGreater(grove["in_mango"], 0.3)
        self.assertAlmostEqual(sum(grove.values()), 1.0, places=6)
        # a town street with a highway beside it is still the town's mix (the highway rule is outside towns)
        built_major = shares(50, major=True)
        self.assertLess(built_major["in_eucalyptus"], 0.10)
        # forest in the hills: the generic groups stay
        _, _, g, _ = run(np.full(10, 20.0), 10, lat=33.0, u_pick=0.3)
        self.assertTrue((g == veg.G_DECIDUOUS).all())
        _, _, g, _ = run(np.full(10, 9.0), 10, lat=27.9, u_pick=0.3, group=veg.G_PALM)      # (palms stay)
        self.assertTrue((g == veg.G_PALM).all())

    def test_banyan_is_rare_and_only_on_tall_tops(self):
        u = np.linspace(0, 0.999, 2000)
        n = len(u)
        _, _, g, _ = run(np.full(n, 14.0), 50, u_banyan=u)
        self.assertAlmostEqual(float((g == veg.G_IN_BANYAN).mean()), it.BANYAN_SHARE, delta=0.005)
        _, _, g, _ = run(np.full(n, 11.9), 50, u_banyan=u)
        self.assertFalse((g == veg.G_IN_BANYAN).any())
        _, _, g, _ = run(np.full(n, 14.0), 50, u_banyan=u, lat=48.0, lon=2.0)          # (not in India)
        self.assertFalse((g == veg.G_IN_BANYAN).any())

    def test_deterministic_and_pure(self):
        u = np.random.default_rng(3).random(400)
        a = run(np.random.default_rng(4).uniform(0.5, 20, 400), 50, u_pick=u, u_keep=u[::-1])
        b = run(np.random.default_rng(4).uniform(0.5, 20, 400), 50, u_pick=u, u_keep=u[::-1])
        for x, y in zip(a, b):
            self.assertTrue(np.array_equal(x, y))

    def test_france_and_the_usa_are_unchanged(self):
        n = 300
        th = np.random.default_rng(5).uniform(0.5, 25, n)
        u = np.random.default_rng(6).random(n)
        for lat, lon in ((48.85, 2.35), (39.29, -76.58), (21.31, -157.86), (-33.87, 151.21), (51.5, -0.12)):
            g0 = np.random.default_rng(7).integers(0, 12, n).astype(np.uint8)
            for lcls in (10, 40, 50):
                keep, th2, g2, tree = run(th, lcls, lat=lat, lon=lon, major=True, u_keep=u, u_pick=u,
                                          u_banyan=np.zeros(n), group=g0)
                self.assertTrue(keep.all(), (lat, lon))
                self.assertTrue(np.array_equal(th2, th) and np.array_equal(g2, g0), (lat, lon, lcls))
                self.assertTrue(np.array_equal(tree, th >= it.TREE_MIN_M))

    def test_switch(self):
        import revisit
        import os
        from unittest import mock
        self.assertTrue(it.ON)
        keys, plans = {}, {}
        for v in (None, "on", "1", "off", "0"):
            env = {k: x for k, x in os.environ.items() if k != "BNE_IN_TREES"}
            if v is not None:
                env["BNE_IN_TREES"] = v
            with mock.patch.dict(os.environ, env, clear=True):
                revisit._switches.clear()
                keys[v] = revisit.switches_key()
                plans[v] = revisit.plans_switches_key()
        revisit._switches.clear()
        self.assertEqual(keys[None], keys["on"])
        self.assertEqual(keys[None], keys["1"])
        self.assertNotEqual(keys[None], keys["off"])
        self.assertEqual(keys["off"], keys["0"])
        # plan-neutral (vegetation only): the road plans' and facts' key never moves, the vegetation cells' (switches_key) does
        self.assertIn("BNE_IN_TREES", revisit.PLAN_NEUTRAL)
        self.assertEqual(len(set(plans.values())), 1)

    def test_box(self):
        self.assertTrue(it.in_box(27.9, 79.9))
        self.assertFalse(it.in_box(48.85, 2.35))
        self.assertTrue(it.cell_in_box(27.0, 79.0, 28.0, 80.0))
        self.assertFalse(it.cell_in_box(39.0, -77.0, 40.0, -76.0))


class ScaleWindowTest(unittest.TestCase):
    """No India item is drawn below 0.65 or above 1.35 of its shape's native height (trees.lua's M.pick: a crowned mature
    model scaled to 0.3 reads as a bonsai), a banyan never above 20 m, young trees neem or gulmohar."""

    def lua_scale(self, group, h, rank):
        """trees.lua's M.pick, written out again (a second reading of it, not indiatrees.lua_pick), on the row's rounding."""
        nat = it.HEIGHTS[group - BASE]
        h, rank = round(float(h), 1), round(float(rank), 4)
        cands = []
        for lo, hi in ((0.8, 1.25), (0.6, 1.6)):
            cands = [v for v in nat if h * lo <= v <= h * hi]
            if cands:
                break
        if not cands:
            cands = [min(nat, key=lambda v: abs(np.log(v / max(h, 0.1))))]
        v = cands[int(np.floor(rank * 7919)) % len(cands)]
        return max(0.3, min(2.5, h / v)), v

    def test_catalog_heights_match(self):
        cat = CatalogTest.entries(CatalogTest())
        for k, name in enumerate(it.NAMES):
            self.assertEqual(tuple(h for _, h in cat[name]), it.HEIGHTS[k], name)

    def test_every_drawn_height_is_in_its_window(self):
        rng = np.random.default_rng(11)
        n = 6000
        th = np.concatenate([rng.uniform(2.0, 40.0, n), rng.uniform(2.0, 3.0, 1000)])
        n = len(th)
        for lcls, major, lat in ((50, False, 27.9), (40, False, 27.9), (10, True, 27.9), (10, False, 27.9)):
            u = rng.random((4, n))
            keep, th2, g, is_tree = it.apply(
                np.full(n, veg.G_DECIDUOUS, np.uint8), th, np.full(n, lat), np.full(n, 79.9), np.full(n, lcls),
                np.full(n, major), u[0], u[1], np.where(u[2] < 0.3, 0.0, 0.9), u[3], BASE, veg.INDIA_REPLACE, rng.random(n))
            rank = rng.random(n)
            th3 = np.round(th2, 1)
            sel = keep & (g >= BASE) & (g < BASE + len(it.NAMES))
            self.assertTrue(sel.any())
            seen = set()
            # (the rank the apply was given is not `rank`: re-run with the same one)
            rk = np.random.default_rng(1).random(n)
            _, th2, g, _ = it.apply(
                np.full(n, veg.G_DECIDUOUS, np.uint8), th, np.full(n, lat), np.full(n, 79.9), np.full(n, lcls),
                np.full(n, major), u[0], u[1], np.where(u[2] < 0.3, 0.0, 0.9), u[3], BASE, veg.INDIA_REPLACE, rk)
            for i in np.flatnonzero(sel):
                s, v = self.lua_scale(int(g[i]), th2[i], rk[i])
                self.assertGreaterEqual(s, 0.65 - 1e-9, (g[i], th2[i], v))
                self.assertLessEqual(s, 1.35 + 1e-9, (g[i], th2[i], v))
                seen.add(int(g[i]) - BASE)
                if g[i] == veg.G_IN_BANYAN:
                    self.assertLessEqual(round(float(th2[i]), 1), 20.0)
            self.assertGreaterEqual(len(seen), 2)

    def test_young_trees_are_slender_shapes(self):
        n = 400
        u = np.linspace(0, 0.999, n)
        keep, th, g, _ = it.apply(np.full(n, veg.G_SHRUB, np.uint8), np.full(n, 2.5), np.full(n, 27.9),
                                  np.full(n, 79.9), np.full(n, 50), np.zeros(n, bool), np.zeros(n), u, np.zeros(n),
                                  np.full(n, 0.5), BASE, veg.INDIA_REPLACE, u[::-1])
        self.assertTrue(set(np.unique(g)) <= {veg.G_IN_NEEM, veg.G_IN_GULMOHAR}, np.unique(g))
        self.assertTrue((th >= 0.65 * 8.5).all())

    def test_banyan_only_where_its_window_and_cap_hold(self):
        n = 1000
        u = np.linspace(0, 0.999, n)
        for top in (12.0, 16.0, 21.0, 25.0, 35.0):
            _, th, g, _ = it.apply(np.full(n, veg.G_DECIDUOUS, np.uint8), np.full(n, top), np.full(n, 27.9),
                                   np.full(n, 79.9), np.full(n, 50), np.zeros(n, bool), np.zeros(n), u, u * 0,
                                   np.full(n, 0.5), BASE, veg.INDIA_REPLACE, u[::-1])
            b = g == veg.G_IN_BANYAN
            if top > it.BANYAN_TOP_MAX_M:
                self.assertFalse(b.any(), top)
            else:
                self.assertTrue(b.any(), top)
                self.assertLessEqual(th[b].max(), 20.0)


class GroupsTest(unittest.TestCase):
    def test_numbers_after_the_natural_ones(self):
        self.assertEqual(veg.GROUPS[:len(veg.BASE_GROUPS)], veg.BASE_GROUPS)
        self.assertEqual(veg.GROUPS[len(veg.BASE_GROUPS):len(veg.BASE_GROUPS) + len(veg.NATURAL_GROUPS)],
                         veg.NATURAL_GROUPS)
        self.assertEqual(veg.GROUPS[veg.G_IN_NEEM:], it.NAMES)
        self.assertEqual(veg.G_IN_NEEM, len(veg.BASE_GROUPS) + len(veg.NATURAL_GROUPS))
        self.assertLess(len(veg.GROUPS), 256)
        self.assertEqual(veg.VERSION, 37)

    def test_tile_names_only_where_used(self):
        from unittest import mock
        import natural
        base = list(veg.BASE_GROUPS)
        for on in (False, True):
            with mock.patch.object(natural, "VEG_ON", on):
                got = veg.tile_groups([1, veg.G_IN_MANGO])
                self.assertEqual(got[veg.G_IN_MANGO], "in_mango")
                self.assertEqual(len(got), veg.G_IN_MANGO + 1, "cut after the last name")
                self.assertEqual(got[veg.G_IN_NEEM], "")
                self.assertEqual(got[:veg.NZ_IDS[0]], base[:veg.NZ_IDS[0]])
        with mock.patch.object(natural, "VEG_ON", False):
            self.assertEqual(veg.tile_groups([1, 3]), base[:veg.NZ_IDS[0]], "a tile with none: the file as before")
        with mock.patch.object(natural, "VEG_ON", True):
            got = veg.tile_groups([1])
            self.assertEqual(got, base[:veg.NZ_IDS[0]] + [""] * (len(base) - veg.NZ_IDS[0]) + list(veg.NATURAL_GROUPS))

    def test_written_tile_names_the_group_the_row_uses(self):
        import tempfile
        rows = [[veg.G_IN_PEEPAL, 1.0, 2.0, 3.0, 0.0, 1.0, 9.0, 0.5], [veg.G_DECIDUOUS, 1.0, 2.0, 3.0, 0.0, 1.0, 9.0, 0.5]]
        with tempfile.TemporaryDirectory() as d:
            veg.write_tile(d, "v", 1, 0, 0, rows)
            doc = json.load(open(Path(d) / "veg_1_0_0.json"))
        names = doc["groups"]
        self.assertEqual(names[veg.G_IN_PEEPAL], "in_peepal")
        self.assertEqual(names[veg.G_DECIDUOUS], "deciduous")
        self.assertNotIn("nzp", doc)


class CatalogTest(unittest.TestCase):
    def entries(self):
        text = CATALOG.read_text(encoding="utf-8")
        out = {}
        for group, body in re.findall(r"^\s*(in_\w+) = \{(.*)\},\s*$", text, re.M):
            out[group] = [(p, float(h)) for p, h in re.findall(r"\{ '([^']+)', ([\d.]+) \}", body)]
        return out

    def test_every_group_is_catalogued_with_real_shapes(self):
        cat = self.entries()
        self.assertEqual(set(cat), set(it.NAMES))
        for group, items in cat.items():
            self.assertTrue(items, group)
            for path, h in items:
                self.assertGreater(h, 3.0, path)
                self.assertTrue(path.startswith("/levels/beamng_earth/art/shapes/beamngEarth/in_trees/bne_in_tree_"))
                dae = ART / (path.rsplit("/", 1)[1] + ".dae")
                self.assertTrue(dae.exists(), dae)
                self.assertTrue(Path(str(dae) + ".asset.json").exists(), "its imposter's settings")
                text = dae.read_text(encoding="utf-8")
                for node in ("bb_autobillboard25", "start01"):
                    self.assertIn(f'name="{node}"', text)
                self.assertRegex(text, r'name="Colmesh_bne_in_tree_\w+-1"')
                self.assertEqual(len(re.findall(r'<node id="bne_in_tree_\w+_a(?:1000|500|250)"', text)), 3)

    def test_materials_name_files_that_exist(self):
        mats = json.load(open(ART / "main.materials.json", encoding="utf-8"))
        manifest = json.load(open(ROOT / "mod/texture_sources/textures.json", encoding="utf-8"))["textures"]
        used = set()
        for name, m in mats.items():
            for stage in m["Stages"]:
                for key, tex in stage.items():
                    if key.endswith("Map"):
                        used.add(tex)
        self.assertTrue(used)
        for tex in used:
            rel = tex.replace("/levels/", "levels/", 1)
            self.assertTrue(rel in manifest or (MOD / rel).exists(), tex)
        for name, m in mats.items():
            if name.endswith("_leaf"):
                self.assertTrue(m["alphaTest"] and m["doubleSided"], name)
        names = {m["name"] for m in mats.values()}
        for dae in ART.glob("*.dae"):
            for mat in re.findall(r'<material id="([\w]+)-mat"', dae.read_text(encoding="utf-8")):
                self.assertIn(mat, names, dae.name)

    def test_budgets(self):
        for dae in sorted(ART.glob("*.dae")):
            text = dae.read_text(encoding="utf-8")
            for lod, cap in (("1000", 3500 if dae.stem in SLENDER else 5000), ("500", 1600), ("250", 400)):
                block = re.search(rf'<geometry id="[\w]+_{lod}-g">(.*?)</geometry>', text, re.S).group(1)
                tris = sum(int(c) for c in re.findall(r'<triangles count="(\d+)"', block))
                self.assertLessEqual(tris, cap, (dae.name, lod))
                self.assertGreater(tris, 100, (dae.name, lod))

    def test_lua_catalog_is_loaded_by_trees_lua(self):
        text = (MOD / "lua/ge/extensions/beamngEarth/trees.lua").read_text(encoding="utf-8")
        self.assertIn("require('beamngEarth/inTreeAssets')", text)
        self.assertIn("beamngEarth/in_trees'", text)


if __name__ == "__main__":
    unittest.main()
