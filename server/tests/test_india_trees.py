"""India's street trees (indiatrees.py, vegetation.py's hook, tools/build_india_trees.py's shapes): the rules by context,
the groups' numbers and tile names, nothing changed elsewhere (France, the USA), and every catalogued shape in the mod."""
import json
import re
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import countrybounds  # noqa: E402
import indiatrees as it  # noqa: E402
import vegetation as veg  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "mod" / "beamng_earth"
ART = MOD / "levels" / "beamng_earth" / "art" / "shapes" / "beamngEarth" / "in_trees"
CATALOG = MOD / "lua" / "ge" / "extensions" / "beamngEarth" / "inTreeAssets.lua"
BASE = veg.G_IN_NEEM
SLENDER = {"bne_in_tree_neem_2", "bne_in_tree_gulmohar_1", "bne_in_tree_eucalyptus_1"}


CITIES = {"Lahore": (31.55, 74.34), "Kathmandu": (27.70, 85.31), "Dhaka": (23.81, 90.41), "Delhi": (28.61, 77.21),
          "Lucknow": (26.85, 80.95), "Shahjahanpur": (27.88, 79.91), "Manali": (32.24, 77.19)}


class Borders:
    """A stand-in for the bundled border bands (the test fixture's are too coarse for a town): India inside its box
    except the rough extents of Pakistan, Nepal and Bangladesh."""

    def at(self, lat, lon):
        if not it.in_box(lat, lon):
            return None
        if lon < 74.6 and lat > 24.0:
            return "PK"
        if 80.0 < lon < 88.2 and 27.3 < lat < 30.4:
            return "NP"
        if lon > 88.8 and lat < 26.6:
            return "BD"
        return "IN"

    def codes_at(self, points):
        return [self.at(a, b) for a, b in np.asarray(points, np.float64).reshape(-1, 2)]


_patch = None


def setUpModule():
    global _patch
    from unittest import mock
    _patch = mock.patch.object(countrybounds, "bundled", lambda: Borders())
    _patch.start()


def tearDownModule():
    _patch.stop()


def run(th, lcls, lat=27.9, lon=79.9, major=False, u_keep=0.0, u_pick=0.0, u_banyan=0.9, u_height=0.5,
        group=None):
    th = np.atleast_1d(np.asarray(th, np.float64))
    n = len(th)
    b = lambda v: np.broadcast_to(np.asarray(v), (n,)).copy()      # noqa: E731
    g = b(veg.G_DECIDUOUS if group is None else group).astype(np.uint8)
    return it.apply(g, th, b(lat), b(lon), b(lcls), b(major), b(u_keep), b(u_pick), b(u_banyan), b(u_height), BASE,
                    veg.INDIA_REPLACE, bushes=veg.INDIA_BUSHES)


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

        def shares(lcls, major=False, lat=27.9, th=12.0):
            _, _, g, _ = run(np.full(n, th), lcls, lat=lat, major=major, u_pick=u)
            return {name: float((g == BASE + k).mean()) for k, name in enumerate(it.NAMES)}
        street = shares(50)
        self.assertGreater(street["in_neem"], street["in_gulmohar"])
        self.assertGreater(street["in_peepal"], 0.15)
        self.assertGreater(street["in_mango"], 0.15)
        self.assertLess(street["in_eucalyptus"], 0.10)
        highway = shares(10, major=True, th=16.0)
        self.assertGreater(highway["in_eucalyptus"], 0.45)
        crop = shares(40, th=9.0)
        self.assertGreater(crop["in_mango"], 0.5)
        self.assertGreater(crop["in_neem"], 0.3)
        self.assertEqual(crop["in_gulmohar"], 0.0)
        grove = shares(10, th=12.0)
        self.assertGreater(grove["in_mango"], 0.3)
        self.assertAlmostEqual(sum(grove.values()), 1.0, places=6)
        # a town street with a highway beside it is still the town's mix (the highway rule is outside towns)
        built_major = shares(50, major=True, th=12.0)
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

    def test_country_gate(self):
        """Only India's border gets the Indian trees: Pakistan, Nepal and Bangladesh inside the box keep the stock groups
        and heights, and so does any place the border data does not place (no data at all)."""
        n = 200
        u = np.linspace(0, 0.999, n)
        g0 = np.full(n, veg.G_DECIDUOUS, np.uint8)
        for name, (lat, lon) in CITIES.items():
            for lcls, major in ((50, False), (10, True), (40, False)):
                for top in (2.5, 9.0, 16.0):
                    keep, th, g, tree = run(np.full(n, top), lcls, lat=lat, lon=lon, major=major, u_pick=u, u_keep=u,
                                            group=g0)
                    if name in ("Lahore", "Kathmandu", "Dhaka"):
                        self.assertTrue(keep.all() and (g == g0).all() and (th == top).all(), (name, lcls, top))
                    elif top >= 9.0 and name != "Manali":
                        self.assertTrue((g >= BASE).all(), (name, lcls, top))
        for name in ("Delhi", "Lucknow"):
            _, _, g, _ = run(np.full(n, 12.0), 50, lat=CITIES[name][0], lon=CITIES[name][1], u_pick=u, group=g0)
            self.assertTrue(((g >= BASE) & (g < BASE + len(it.NAMES))).all(), name)
        from unittest import mock
        with mock.patch.object(countrybounds, "bundled", lambda: countrybounds.Absent()):
            for name in ("Delhi", "Lucknow"):
                keep, th, g, _ = run(np.full(n, 12.0), 50, lat=CITIES[name][0], lon=CITIES[name][1], u_pick=u, u_keep=u,
                                     group=g0)
                self.assertTrue(keep.all() and (g == g0).all(), "no border data: the stock trees")
        # (a mixed array: each top by its own position)
        lat = np.array([CITIES["Delhi"][0], CITIES["Lahore"][0]])
        lon = np.array([CITIES["Delhi"][1], CITIES["Lahore"][1]])
        _, _, g, _ = it.apply(np.full(2, veg.G_DECIDUOUS, np.uint8), np.full(2, 12.0), lat, lon, np.full(2, 50),
                              np.zeros(2, bool), np.zeros(2), np.zeros(2), np.zeros(2), np.full(2, 0.5), BASE,
                              veg.INDIA_REPLACE)
        self.assertEqual((g[0] >= BASE, g[1]), (True, veg.G_DECIDUOUS))

    def test_the_bundled_fixture_borders(self):
        from unittest import mock
        fixture = ROOT / "server" / "tests" / "fixtures" / "regional"
        import regionaldata
        with mock.patch.object(regionaldata, "LOCAL", str(fixture)):
            countrybounds._loaded.cache_clear()
            try:
                real = countrybounds.BandIndex(fixture / "country_bands.bin")
                got = it.in_country  # (the module's own gate, on the real index)
                with mock.patch.object(countrybounds, "bundled", lambda: real):
                    self.assertTrue(got(28.5, 77.0)[0], "Delhi: IN")
                    self.assertFalse(got(28.5, 68.0)[0], "Sindh/Balochistan: PK")
                    self.assertFalse(got(28.5, 81.0)[0], "Nepal")
                    self.assertFalse(got(25.0, 89.0)[0], "Bangladesh")
            finally:
                countrybounds._loaded.cache_clear()

    def conifers(self, stock, lat, lon, lcls, major, top, n=300):
        u = np.linspace(0, 0.999, n)
        return it.apply(np.full(n, stock, np.uint8), np.full(n, top), np.full(n, lat), np.full(n, lon), np.full(n, lcls),
                        np.full(n, major), np.zeros(n), u, np.ones(n), np.full(n, 0.5), BASE, veg.INDIA_REPLACE, u[::-1],
                        keep_groups=veg.INDIA_KEEP, india=np.ones(n, bool))

    def test_no_stock_conifer_on_the_plains(self):
        """Lakhimpur's leaf-type map has conifers: drawn as ponderosa pines among the mangoes (in game, 2026-12-30)."""
        for stock in veg.INDIA_KEEP:
            for lcls, major in ((50, False), (10, True), (10, False), (40, False), (30, False)):
                for top in (4.0, 9.0, 16.0):
                    _, th, g, tree = self.conifers(stock, 27.857, 79.886, lcls, major, top)
                    self.assertTrue((g >= BASE).all() and tree.all(), (stock, lcls, major, top))
                    # (short ones at a height their shape has, as the broadleaves)
                    self.assertTrue((it.scale_of(g - BASE, th, np.linspace(0, 0.999, 300)[::-1]) >= 0.65).all())
        for place, lat, lon in (("Garhwal", 30.5, 78.5), ("Darjeeling", 27.04, 88.26), ("Shillong", 25.57, 91.88)):
            _, th, g, _ = self.conifers(veg.G_PINE_WEST, lat, lon, 10, False, 16.0)
            self.assertTrue((g == veg.G_PINE_WEST).all() and (th == 16.0).all(), place)

    def test_stock_conifers_stay_in_every_context(self):
        n = 300
        u = np.linspace(0, 0.999, n)
        for stock in (veg.G_CONIFER, veg.G_PINE_WEST):
            for lcls, major in ((50, False), (10, True), (10, False), (40, False)):
                for top in (2.5, 9.0, 16.0):
                    g0 = np.full(n, stock, np.uint8)
                    keep, th, g, _ = it.apply(g0, np.full(n, top), np.full(n, 30.5), np.full(n, 78.5), np.full(n, lcls),
                                              np.full(n, major), np.zeros(n), u, np.zeros(n), np.full(n, 0.5), BASE,
                                              veg.INDIA_REPLACE, u[::-1], keep_groups=veg.INDIA_KEEP)
                    self.assertTrue((g == stock).all(), (stock, lcls, major, top))
                    self.assertTrue((th == top).all(), (stock, lcls, major, top))
        self.assertFalse(set(veg.INDIA_KEEP) & set(veg.INDIA_REPLACE))
        # (the broadleaf beside them is still replaced)
        _, _, g, _ = run(np.full(n, 16.0), 10, major=True, u_pick=u, group=veg.G_DECIDUOUS)
        self.assertTrue((g >= BASE).all())

    def test_species_follow_the_height_windows(self):
        """A top's species come from the context's shares restricted to the shapes whose window admits its height."""
        u = np.linspace(0, 0.999, 4000)
        n = len(u)
        for ctx, lcls, major in (("street", 50, False), ("highway", 10, True), ("crop", 40, False), ("grove", 10, False)):
            for top in (6.0, 8.0, 10.0, 13.0, 16.0, 21.0, 28.0):
                if ctx == "grove" and top > it.GROVE_MAX_M:
                    continue
                _, th, g, _ = run(np.full(n, top), lcls, major=major, u_pick=u)
                got = np.bincount(g - BASE, minlength=len(it.NAMES)) / n
                fit = it._fits(np.array([top]))[0]
                w = np.asarray(it.MIX[ctx]) * fit
                if w.sum() == 0:
                    continue
                np.testing.assert_allclose(got, w / w.sum(), atol=0.01, err_msg=(ctx, top))
        # (below every window: young neem; above them all: the mix, clamped down)
        _, th, g, _ = run(np.full(100, 4.0 + 0.0), 40, u_pick=np.linspace(0, 0.99, 100))
        self.assertTrue((g == veg.G_IN_NEEM).all())
        u100 = np.linspace(0, 0.99, 100)
        _, th, g, _ = it.apply(np.full(100, veg.G_DECIDUOUS, np.uint8), np.full(100, 35.0), np.full(100, 27.9),
                               np.full(100, 79.9), np.full(100, 10), np.ones(100, bool), np.zeros(100), u100,
                               np.ones(100), np.full(100, 0.5), BASE, veg.INDIA_REPLACE, u100[::-1])
        self.assertTrue(((g >= BASE) & (th <= 1.34 * 22.0 + 0.1)).all())
        # (4-10 m beside a highway: mostly the species that fit, not the mix's 55 % eucalyptus drawn as neem)
        _, _, g, _ = run(np.full(n, 8.0), 10, major=True, u_pick=u)
        self.assertEqual(float((g == veg.G_IN_EUCALYPTUS).mean()), 0.0)

    def test_plains_keep_no_stock_broadleaf_in_tall_groves_or_open_land(self):
        u = np.linspace(0, 0.999, 1000)
        n = len(u)

        def ours(top, lcls, lat=27.9, lon=79.9, group=veg.G_DECIDUOUS):
            _, th, g, _ = it.apply(np.full(n, group, np.uint8), np.full(n, top), np.full(n, lat), np.full(n, lon),
                                   np.full(n, lcls), np.zeros(n, bool), np.zeros(n), u, np.ones(n), np.full(n, 0.5), BASE,
                                   veg.INDIA_REPLACE, u[::-1], keep_groups=veg.INDIA_KEEP, india=np.ones(n, bool),
                                   evergreen=veg.INDIA_EVERGREEN)
            return th, g
        for lcls, tops in ((10, (9.0, 16.5, 19.0, 25.0, 29.4)), (20, (5.0, 19.0)), (30, (5.0, 12.0, 19.0)), (60, (9.0,))):
            for top in tops:
                th, g = ours(top, lcls)
                self.assertTrue((g >= BASE).all(), (lcls, top))
                k = it.scale_of(g.astype(int) - BASE, th, u[::-1])
                self.assertTrue(((k >= 0.65) & (k <= 1.35)).all(), (lcls, top))
                if top > it.GROVE_MAX_M:
                    np.testing.assert_allclose(th, top, atol=0.06)      # (its own height, not clamped down)
        self.assertEqual(set(np.unique(ours(19.0, 10)[1])), {veg.G_IN_PEEPAL, veg.G_IN_EUCALYPTUS})
        # a top over every window, the Himalayan and eastern hills, their conifers and the wetland stay stock
        for top, lcls, lat, lon in ((29.6, 10, 27.9, 79.9), (19.0, 10, 29.3, 79.5), (9.0, 30, 29.3, 79.5),
                                    (19.0, 10, 27.0, 88.3), (9.0, 30, 27.5, 94.0), (9.0, 90, 27.9, 79.9)):
            self.assertTrue((ours(top, lcls, lat, lon)[1] == veg.G_DECIDUOUS).all(), (top, lcls, lat, lon))
        for lcls in (10, 30):
            self.assertTrue((ours(19.0, lcls, 30.5, 78.5, veg.G_CONIFER)[1] == veg.G_CONIFER).all())
            self.assertTrue((ours(19.0, lcls, group=veg.G_CONIFER)[1] >= BASE).all())
            # (the south's tropical forest is green already)
            self.assertTrue((ours(19.0, lcls, 10.0, 77.0, veg.G_TROPICAL)[1] == veg.G_TROPICAL).all())
        self.assertTrue((ours(9.0, 10, 10.0, 77.0, veg.G_TROPICAL)[1] >= BASE).all())     # (a low grove as before)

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
                                  np.full(n, 0.5), BASE, veg.INDIA_REPLACE, u[::-1], bushes=veg.INDIA_BUSHES)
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
        self.assertEqual(veg.VERSION, 66)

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

    def test_every_shape_has_its_baked_imposters(self):
        """The engine-baked imposters ship (no bake hitch at first use): both files, non-empty, with a DDS header; none
        without its shape; every catalogued shape has its .dae."""
        daes = sorted(ART.glob("*.dae"))
        self.assertTrue(daes)
        for dae in daes:
            for suffix in (".imposter.dds", ".imposter_normals.dds"):
                f = Path(str(dae) + suffix)
                self.assertTrue(f.exists(), f.name)
                body = f.read_bytes()
                self.assertGreater(len(body), 128, f.name)
                self.assertEqual(body[:4], b"DDS ", f.name)
        have = {d.name for d in daes}
        for f in ART.glob("*.dae.imposter*.dds"):
            self.assertIn(f.name.split(".dae.")[0] + ".dae", have, f"{f.name}: an imposter without its shape")
        for items in self.entries().values():
            for path, _ in items:
                self.assertIn(path.rsplit("/", 1)[1] + ".dae", have, path)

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


class IdentTest(unittest.TestCase):
    """A cell in India's box carries the rules' version and the border file's own content in its folder
    (Vegetation.india_ident); any other cell's folder is what it is without India's rules."""

    INDIA, EUROPE = CITIES["Shahjahanpur"], (48.85, 2.35)

    def folders(self, manifest, bundled=None):
        """(the inputs' identity, the folder without India's part, the India cell's, the Europe cell's)."""
        import tempfile
        from unittest import mock
        import mapcells
        import regionaldata
        import test_vegetation as tv
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(regionaldata, "manifest", lambda: manifest), \
                mock.patch.object(countrybounds, "bundled", bundled or (lambda: Borders())):
            v = veg.Vegetation(tv.CellKeyTest.md(), tmp)
            cells = [v._cell_folder(k.x, k.y) for k in (mapcells.cell_of(*p) for p in (self.INDIA, self.EUROPE))]
            return (v._ident(), v._folder()) + tuple(cells)

    BASE_MANIFEST = {"built": "b1", "files": {countrybounds.FILE: "aa" * 32, "quebec_bands.bin": "11" * 32}}

    def test_only_a_cell_in_the_box_carries_the_borders(self):
        ident, plain, india, europe = self.folders(self.BASE_MANIFEST)
        self.assertNotIn("india", ident)
        self.assertEqual(europe, plain, "a cell outside India: the identity without India's rules")
        self.assertNotEqual(india, plain)
        self.assertTrue(india.startswith(plain))
        from unittest import mock
        with mock.patch.object(it, "VERSION", it.VERSION + 1):
            moved = self.folders(self.BASE_MANIFEST)
        self.assertNotEqual(moved[2], india, "new rules: India's cells again")
        self.assertEqual(moved[3], europe, "... and no other")
        with mock.patch.object(it, "ON", False):
            self.assertEqual(self.folders(self.BASE_MANIFEST)[2], plain)

    def test_only_the_border_files_hash_moves_the_folder(self):
        base = self.BASE_MANIFEST
        got = self.folders(base)
        for other in (dict(base, built="b2"), dict(base, files=dict(base["files"], **{"quebec_bands.bin": "22" * 32}))):
            self.assertEqual(self.folders(other), got, "another file / a new build stamp: the same cells")
        moved = self.folders(dict(base, files=dict(base["files"], **{countrybounds.FILE: "bb" * 32})))
        self.assertNotEqual(moved[2], got[2])
        self.assertEqual(moved[3], got[3])

    def test_no_border_entry_in_the_manifest(self):
        from unittest import mock
        import regionaldata
        with mock.patch.object(regionaldata, "manifest", lambda: {"built": "b1", "files": {}}):
            self.assertEqual(countrybounds.file_signature(), countrybounds.ALGORITHM + ":absent")
        with mock.patch.object(regionaldata, "manifest", lambda: None):
            self.assertEqual(countrybounds.file_signature(), countrybounds.ALGORITHM + ":absent")

    def test_absent_borders_keep_the_stock_identity(self):
        _, plain, india, europe = self.folders(self.BASE_MANIFEST, lambda: countrybounds.Absent())
        self.assertEqual((india, europe), (plain, plain))
        self.assertNotEqual(self.folders(self.BASE_MANIFEST)[2], plain, "the border data arriving rebuilds the cell")


class Broken:
    """A border index whose band file cannot be read (countrybounds.BandIndex on a damaged file)."""

    def codes_at(self, points):
        raise ValueError("country bands: bad band")


class BrokenBordersTest(unittest.TestCase):
    """A broken border file: no crash, the stock trees, and nothing kept (germany's back-off and revisit fault)."""

    def setUp(self):
        import germany
        self.addCleanup(germany._failed.__setitem__, slice(None), [-float("inf"), 0])
        germany._failed[:] = [-float("inf"), 0]

    def test_a_lookup_that_raises(self):
        from unittest import mock
        import germany
        import revisit

        def raising():
            raise OSError("country bands")
        for bundled in (lambda: Broken(), raising):
            germany._failed[:] = [-float("inf"), 0]
            with mock.patch.object(countrybounds, "bundled", bundled), revisit.scope() as b:
                self.assertFalse(it.in_country([28.6], [77.2])[0])
                keep, th, g, _ = run([9.0, 2.5], 50)
                self.assertTrue(keep.all())
                self.assertEqual((th.tolist(), g.tolist()), ([9.0, 2.5], [veg.G_DECIDUOUS] * 2))
            self.assertFalse(b.complete, "the build asking is not kept")
        germany._failed[:] = [-float("inf"), 0]
        with mock.patch.object(countrybounds, "bundled", raising):
            self.assertIsNone(it.border_ident())

    def test_a_cell_built_on_a_broken_index_is_not_written(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(countrybounds, "bundled", lambda: Broken()):
                items, _ = CellTest().cell(*CITIES["Shahjahanpur"], cache=tmp)
            self.assertFalse((items.group >= BASE).any())
            self.assertEqual([p for p in Path(tmp).rglob("*.npz")], [])


class FindingsTest(unittest.TestCase):
    def test_a_small_tree_ends_at_the_window_bound_not_its_native_height(self):
        """5.61 (0.66 x 8.5) written as 5.6 was outside the window: the neem drawn at 8.5 m."""
        for rank in (0.0, 0.1234, 0.5, 0.77, 0.999):
            _, th, g, _ = it.apply(np.array([veg.G_SHRUB], np.uint8), [2.5], [27.9], [79.9], [50], [False], [0.0],
                                   [0.0], [0.9], [0.5], BASE, veg.INDIA_REPLACE, [rank], bushes=veg.INDIA_BUSHES)
            self.assertEqual((int(g[0]), float(th[0])), (veg.G_IN_NEEM, 5.7), rank)

    def test_every_species_at_both_bounds_stays_inside_its_window(self):
        ranks = np.linspace(0, 0.9999, 50)
        n = len(ranks)
        for k, nat in enumerate(it.HEIGHTS):
            lo, hi = it.WINDOWS[k]
            if k == it.BANYAN:
                hi = np.minimum(hi, it.BANYAN_MAX_M)
            allowed = set(lo.tolist()) | set(hi.tolist())
            for h in sorted(allowed | {float(hi.max()) + 3.0, float(lo.min()) + 0.04, float(hi.max()) - 0.04}):
                if h < lo.min():
                    continue
                g, th = it._fit(np.full(n, BASE + k, np.uint8), np.full(n, h), ranks, np.ones(n, bool), BASE,
                                np.full(n, 0.9))
                self.assertTrue((g == BASE + k).all())
                pick = it.lua_pick(nat, th, np.round(ranks.astype(np.float32).astype(np.float64), 4))
                self.assertTrue(((th >= lo[pick]) & (th <= hi[pick])).all(), (k, h, th))
                self.assertTrue(set(th.tolist()) <= allowed | {round(h, 1)}, (k, h, np.unique(th)))
            for low, high, v in zip(*it.WINDOWS[k], nat):
                self.assertGreaterEqual(low, it.WIN_LO * v - 1e-9)
                self.assertLessEqual(high, it.WIN_HI * v + 1e-9)

    def test_tops_no_context_converts_are_not_thinned(self):
        u = np.linspace(0, 0.999, 500)
        for lat, lcls in ((33.0, 10), (30.0, 10)):
            keep, th, g, tree = run(np.full(500, 2.5), lcls, lat=lat, u_keep=u, group=veg.G_SHRUB)
            self.assertTrue(keep.all(), (lat, lcls))
            self.assertTrue((th == 2.5).all() and (g == veg.G_SHRUB).all() and not tree.any())
        keep, *_ = run([2.5], 10, lat=33.0, u_keep=0.9, group=veg.G_SHRUB)
        self.assertTrue(keep[0])
        for kwargs in (dict(lat=33.0, major=True), dict(lat=29.3), dict(lat=27.9)):     # (converted: thinned)
            keep, *_ = run(np.full(500, 2.5), 10, u_keep=u, group=veg.G_SHRUB, **kwargs)
            self.assertAlmostEqual(keep.mean(), it.MID_KEEP, delta=0.01, msg=kwargs)

    def test_outside_india_tops_are_as_they_were(self):
        """(a canopy top on water is no tree whatever its height: is_tree comes in and goes out)"""
        th = np.array([2.5, 9.0, 9.0])
        was = np.array([False, False, True])
        for city in ("Lahore", "Delhi"):
            lat, lon = CITIES[city]
            n = len(th)
            keep, th2, g, tree = it.apply(
                np.full(n, veg.G_DECIDUOUS, np.uint8), th, np.full(n, lat), np.full(n, lon), np.zeros(n),
                np.zeros(n, bool), np.full(n, 0.9), np.zeros(n), np.zeros(n), np.full(n, 0.5), BASE, veg.INDIA_REPLACE,
                is_tree=was, bushes=veg.INDIA_BUSHES)
            self.assertEqual(tree.tolist(), was.tolist(), city)
            self.assertTrue(keep.all() and (th2 == th).all() and (g == veg.G_DECIDUOUS).all(), city)

    def test_only_bushes_become_street_trees(self):
        for group in (veg.G_PALM, veg.G_PALM_DRY, veg.G_ROCK, veg.G_DESERT_ROCK, veg.G_SNAG_BROAD, veg.G_DEADWOOD,
                      veg.G_DEADWOOD_TROPICAL, veg.G_DESERT_SHRUB, veg.G_DESERT_SHRUB_HOT, veg.G_FERN, veg.G_MAQUIS,
                      veg.G_JUNIPER, veg.G_CLIFF):
            keep, th, g, tree = run(np.full(50, 2.5), 50, u_keep=0.9, group=group)
            self.assertTrue(keep.all() and (g == group).all() and (th == 2.5).all() and not tree.any(), veg.GROUPS[group])

    def test_the_species_rules_groups(self):
        n = 200
        u = np.linspace(0, 0.999, n)

        def got(group, top, lcls, lat=27.9, lon=79.9):
            _, _, g, _ = it.apply(
                np.full(n, group, np.uint8), np.full(n, top), np.full(n, lat), np.full(n, lon), np.full(n, lcls),
                np.zeros(n, bool), np.zeros(n), u, np.ones(n), np.full(n, 0.5), BASE, veg.INDIA_REPLACE,
                keep_groups=veg.INDIA_KEEP, india=np.ones(n, bool), evergreen=veg.INDIA_EVERGREEN,
                hill_forest=veg.INDIA_HILL_FOREST, bushes=veg.INDIA_BUSHES)
            return "ours" if (g >= BASE).all() else "stock" if (g == group).all() else "mixed"
        contexts = ((50, 9.0), (40, 9.0), (10, 9.0), (10, 19.0), (30, 9.0))
        for name in ("deciduous", "deciduous_open", "oak", "oak_veteran", "birch", "birch_open", "beech", "beech_open",
                     "tropical", "tropical_open", "savanna", "mediterranean", "mediterranean_open", "eucalyptus"):
            for lcls, top in contexts:
                self.assertEqual(got(veg.GROUPS.index(name), top, lcls), "ours", (name, lcls, top))
        for name in ("conifer", "conifer_open", "pine_west", "pine_west_open", "pine_eu", "pine_eu_open", "spruce",
                     "spruce_open", "pine_maritime"):       # (the Himalaya's own; none on the plains)
            for lcls, top in contexts:
                self.assertEqual(got(veg.GROUPS.index(name), top, lcls, 30.5, 78.5), "stock", (name, lcls, top))
                self.assertEqual(got(veg.GROUPS.index(name), top, lcls), "ours", (name, lcls, top))
        for name in ("palm", "palm_dry", "juniper", "snag_broad", "snag_conifer"):
            for lcls, top in contexts:
                self.assertEqual(got(veg.GROUPS.index(name), top, lcls), "stock", (name, lcls, top))
        # the hills' laurel forest stays; planted beside a street or a field it is one of ours
        self.assertEqual(got(veg.G_LAUREL, 9.0, 10), "stock")
        self.assertEqual(got(veg.G_LAUREL, 9.0, 50), "ours")
        self.assertEqual(got(veg.G_LAUREL, 9.0, 40), "ours")
        # south of the tropic: the tall tropical forest stays, the short trees and the town's are ours
        for group in (veg.G_TROPICAL, veg.G_TROPICAL_OPEN):
            self.assertEqual(got(group, 19.0, 10, 10.0, 77.0), "stock")
            self.assertEqual(got(group, 19.0, 30, 10.0, 77.0), "stock")
            self.assertEqual(got(group, 9.0, 30, 10.0, 77.0), "ours")
            self.assertEqual(got(group, 19.0, 50, 10.0, 77.0), "ours")

    def test_far_clumps(self):
        """India's groups replace clumped ones: far off a forest square of them is one clump too, not its trees thinned
        by the tile's row cap."""
        import re
        import mapcells
        lua = (MOD / "lua/ge/extensions/beamngEarth/trees.lua").read_text(encoding="utf-8")
        far = set(re.findall(r"(\w+) = true", re.search(r"M\.FAR_ONLY = \{(.*?)\}", lua, re.S).group(1)))
        for g in veg.INDIA_IDS:
            self.assertIn(g, veg.CLUMP_OF, veg.GROUPS[g])
            self.assertIn(veg.GROUPS[veg.CLUMP_OF[g]], far)
        lat, lon = CITIES["Shahjahanpur"]
        x, y = veg._to3857(np.array([lon]), np.array([lat]))
        s = veg.clump_cell(lat)
        x0, y0 = (np.floor(x[0] / s) + 0.5) * s, (np.floor(y[0] / s) + 0.5) * s
        tlon, tlat = veg._to4326(x0 + np.arange(5) - 2.0, np.full(5, y0))
        for g in veg.INDIA_IDS:
            tree = veg.Items(tlon, tlat, np.full(5, 12.0, np.float32), np.full(5, 2.0, np.float32),
                             np.full(5, veg.KIND_TREE, np.uint8), np.full(5, g, np.uint8),
                             np.linspace(0.1, 0.9, 5).astype(np.float32), np.zeros(5, np.float32),
                             np.ones(5, np.float32))
            out = veg.clumps(tree, np.full(5, 10, np.uint8), lat)
            self.assertEqual(len(out), 6, veg.GROUPS[g])
            self.assertEqual(int(out.group[-1]), veg.CLUMP_OF[g])
            self.assertTrue((out.scale[:5] < 0).all())


class CellTest(unittest.TestCase):
    """Vegetation.cell's wiring of the Indian rules: the highway context from a primary road (_mask_major), the thinning
    kept aligned with every per-tree array, and the country gate by the cell's own position."""

    def cell(self, lat, lon, lcls=10, road="primary", cache=None):
        from types import SimpleNamespace
        from unittest import mock
        import mapcells
        import test_vegetation as tv
        key = mapcells.cell_of(lat, lon)
        lon0, lat0, lon1, lat1 = key.bounds()
        x0, y1 = veg._to3857(lon0, lat1)
        x1, y0 = veg._to3857(lon1, lat0)
        dx = (x1 - x0) / 512
        yy, xx = np.mgrid[0:512, 0:512]
        # near the road (row 150, 4.8 m a pixel): row 144 (about 15 m tops: eucalyptus and peepal fit, a grove takes up to GROVE_MAX_M); far from it: row 400
        crowns = [(144, 30 + 36 * k, 17) for k in range(12)] + [(400, 30 + 36 * k, 17) for k in range(12)]

        h = np.zeros((512, 512), np.float64)
        for r, c, top in crowns:
            h = np.maximum(h, np.clip(top - np.hypot(yy - r, xx - c) * 2.0, 0, top))
        chm = tv.Raster(np.ceil(h).astype(np.uint8), x0, y1, dx, nodata=255)

        def lonlat(r, c):
            return veg._to4326(x0 + (c + 0.5) * dx, y1 - (r + 0.5) * dx)
        a, b = lonlat(150, 0), lonlat(150, 511)
        roads = tv.Feats(2, [[(float(a[0]), float(a[1])), (float(b[0]), float(b[1]))]], [road])
        layers = {"canopy": chm, "landcover": tv.Raster(None, 0, 0, 1), "buildings": tv.Feats(3, []), "roads": roads,
                  "water": tv.Feats(3, [])}
        cd = SimpleNamespace(bounds=key.bounds(), layers=layers)

        class MD(tv.FakeMapData):
            def __init__(self):
                self.cd, self.lonlat, self.osmtags = cd, lonlat, "layercake"

            def cell(self, k, layers=None, kind="demand"):
                if tuple(k)[1:] == (key.x, key.y):
                    return cd
                return SimpleNamespace(bounds=None, layers={"buildings": None, "roads": None, "water": None})
        with mock.patch.object(tv.Raster, "sample",
                               lambda self, lon, lat: np.full(np.shape(lon), lcls if self.data is None else 0, np.uint8)):
            items = veg.Vegetation(MD(), cache).cell(key)
        return items, lonlat

    def test_primary_road_cell_in_india(self):
        lat, lon = CITIES["Shahjahanpur"]
        items, lonlat = self.cell(lat, lon)
        n = len(items.group)
        for f in ("lon", "lat", "height", "kind", "rank", "yaw", "scale"):
            self.assertEqual(len(getattr(items, f)), n, f)
        trees = items.take(items.kind == veg.KIND_TREE)
        self.assertGreaterEqual(len(trees), 20)
        ours = (trees.group >= BASE) & (trees.group < BASE + len(it.NAMES))
        self.assertTrue(ours.all(), np.unique(trees.group))     # (no stock conifer either: the plains)
        self.assertGreater(ours.mean(), 0.5)
        # which row each item stands on (the road's row 150 splits the canopy rows 135 / 400 / 300)
        r0 = lonlat(0, 0)
        rows = (r0[1] - trees.lat) / (abs(lonlat(1, 0)[1] - r0[1]))
        near = trees.take(np.abs(rows - 144) < 6)
        far = trees.take(np.abs(rows - 400) < 15)
        self.assertGreaterEqual(len(near), 8)
        self.assertGreaterEqual(len(far), 8)
        euc = lambda t: float((t.group == veg.G_IN_EUCALYPTUS).mean())      # noqa: E731
        self.assertGreater(euc(near), 0.5, "the highway's eucalyptus rows")
        self.assertGreater(euc(near), euc(far) + 0.2, "away from the road it is the grove mix")

    def test_primary_road_cell_across_the_border_keeps_the_stock_trees(self):
        for name in ("Lahore", "Kathmandu", "Dhaka"):
            lat, lon = CITIES[name]
            items, _ = self.cell(lat, lon)
            trees = items.take(items.kind == veg.KIND_TREE)
            self.assertGreaterEqual(len(trees), 20, name)
            self.assertFalse(((trees.group >= BASE) & (trees.group < BASE + len(it.NAMES))).any(), name)


if __name__ == "__main__":
    unittest.main()
