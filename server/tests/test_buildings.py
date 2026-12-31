"""buildings: footprints become closed walls and a roof, heights predicted where the data has none,
deterministic, every triangle facing out."""
import copy
import collections
import http.client
import json
import math
import os
import shutil
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import buildings as bld  # noqa: E402
import cdae  # noqa: E402
import revisit  # noqa: E402
import threedmr  # noqa: E402


def rect(x, y, w, d):
    return np.array([(x, y), (x + w, y), (x + w, y + d), (x, y + d)], np.float64)


# --- reference: build_parts before PR #1693 (each building's coarse mesh built on its own and joined), kept verbatim to
# check the batched coarse mesh gives the same bytes
def _old_build_parts(specs_and_ground, lite=False, max_verts=bld.MAX_MESH_VERTS, with_lod=False):
    parts, cur, cur_lite, n = [], [], [], 0
    if not isinstance(specs_and_ground, (list, tuple)):
        specs_and_ground = list(specs_and_ground)
    prepared = None
    if any(item[0].fr_house for item in specs_and_ground) and max_verts == bld.MAX_MESH_VERTS:
        import francehouse_mesh
        prepared = francehouse_mesh.prepared_parts(specs_and_ground, lite, with_lod, max_verts)

    def flush():
        if cur:
            mesh = bld._concat(cur)
            parts.append(mesh + (bld._concat(cur_lite) if cur_lite else None,) if with_lod and not lite else mesh)

    for i, item in enumerate(specs_and_ground):
        one = prepared[i][0] if prepared is not None else bld.build([item], lite)
        if one is None:
            continue
        if cur and n + len(one[0]) > max_verts:
            flush()
            cur, cur_lite, n = [], [], 0
        cur.append(one)
        n += len(one[0])
        if with_lod and not lite:
            o = prepared[i][1] if prepared is not None else bld.build([item], lite=True)
            if o is not None:
                cur_lite.append(o)
    flush()
    return parts


def _lod_corpus(cases, seed=1693):
    """Fixed-seed tiles of rectangles and L shapes: mixed classes, heights, floors, roofs and ground."""
    rng = np.random.default_rng(seed)
    classes = ("", "house", "commercial", "industrial", "garage", "shed", "apartments", "office", "bridge", "church",
               "retail", "school", "detached")
    roofs = (None, "flat", "gabled", "hipped", "pyramidal", "skillion")
    for _ in range(cases):
        items = []
        for k in range(int(rng.integers(1, 12))):
            x, y = k * 40. + rng.uniform(-3., 3.), rng.uniform(-50., 50.)
            w, d = rng.uniform(4., 30., 2)
            ring = rect(x, y, w, d)
            if rng.random() < .3:
                ring = np.array([(x, y), (x + w, y), (x + w, y + d / 2), (x + w / 2, y + d / 2), (x + w / 2, y + d),
                                 (x, y + d)], np.float64)
            attrs = {"class": classes[int(rng.integers(len(classes)))]}
            if rng.random() < .7:
                attrs["height"] = float(rng.uniform(2.5, 40.))
            if rng.random() < .4:
                attrs["num_floors"] = int(rng.integers(1, 9))
            roof = roofs[int(rng.integers(len(roofs)))]
            if roof is not None:
                attrs["roof_shape"] = roof
            gmin = float(rng.uniform(-5., 5.))
            items.append((bld.plan(ring, attrs, lat=35.0, lon=-85.0), gmin, gmin + float(rng.uniform(0., 2.))))
        yield items


class PolygonTest(unittest.TestCase):
    def test_clean_ring_ccw_without_collinear(self):
        p = np.array([(0, 0), (0, 10), (5, 10.1), (10, 10), (10, 0), (0, 0)], np.float64)    # clockwise, closed
        r = bld.clean_ring(p)
        self.assertEqual(len(r), 4)
        self.assertGreater(bld._area2(r), 0)

    def test_triangulate_concave(self):
        L = np.array([(0, 0), (10, 0), (10, 4), (4, 4), (4, 10), (0, 10)], np.float64)
        t = bld.triangulate(L)
        self.assertEqual(len(t), 4)
        area = sum(abs(bld._area2(L[[a, b, c]])) / 2 for a, b, c in t)
        self.assertAlmostEqual(area, bld._area2(L) / 2)


class RegionStyleTest(unittest.TestCase):
    """Building habits by region (2026-10-15: Swiss villages had come out as American clapboard houses)."""

    def houses(self, lat, lon, n=400):
        rng = np.random.default_rng(5)
        out = []
        for i in range(n):
            w, l = rng.uniform(7, 11), rng.uniform(9, 14)
            ring = np.array([[0, 0], [w, 0], [w, l], [0, l]], float) + rng.uniform(-900, 900, 2)
            out.append(bld.plan(ring, {"class": "house"}, lat=lat, lon=lon))
        return out

    def test_regions(self):
        self.assertEqual(bld.region_style(39.29, -76.61).name, "us_east")
        self.assertEqual(bld.region_style(37.36, -118.39).name, "us_west")
        self.assertEqual(bld.region_style(46.59, 7.91).name, "alpine")
        self.assertEqual(bld.region_style(52.37, 4.90).name, "europe_north")
        self.assertEqual(bld.region_style(40.42, -3.70).name, "mediterranean")
        self.assertEqual(bld.region_style(19.43, -99.13).name, "latin_america")
        self.assertEqual(bld.region_style(35.66, 139.70).name, "east_asia")
        self.assertEqual(bld.region_style(-33.87, 151.21).name, "oceania")
        self.assertEqual(bld.region_style(30.9, 75.8).name, "south_asia")
        self.assertEqual(bld.region_style(0.0, 25.0).name, "warm")
        self.assertEqual(bld.region_style(19.7, 96.1).name, "warm", "Myanmar: not South Asia's style")
        self.assertEqual(bld.brick_share(39.29, -76.61), 0.75)      # the US as before
        self.assertEqual(bld.brick_share(30.0, -90.0), 0.35)
        self.assertEqual(bld.brick_share(40.0, -110.0), 0.15)

    def test_south_asia_houses(self):
        hs = self.houses(28.61, 77.21)                  # Delhi, India
        self.assertFalse(any(h.porch for h in hs), "no American porches in South Asia")
        flat = [h for h in hs if h.roof == "flat"]
        self.assertGreater(len(flat), 0.85 * len(hs), "overwhelmingly flat terrace roofs")
        self.assertTrue(all(not str(h.wall).startswith(bld.SIDING) for h in hs), "no wooden clapboard siding")

    def test_alpine_houses(self):
        hs = self.houses(46.59, 7.91)
        self.assertFalse(any(h.porch for h in hs), "no porches in the Alps")
        self.assertTrue(any(str(h.wall).startswith(f"{bld.SIDING}|w") for h in hs), "wooden chalets")
        self.assertFalse(any(h.wall and str(h.wall).startswith(bld.SIDING) and "|w" not in str(h.wall) for h in hs))
        pitched = [h for h in hs if h.roof != "flat"]
        self.assertGreater(len(pitched), 0.8 * len(hs))
        self.assertTrue(all(h.pitch == 24.0 for h in hs))
        for h in pitched:
            mat, k = h.roof_mat.split("|")
            if mat in (bld.ROOF_WOOD, bld.ROOF_SLATE_ROUND):     # (wooden shingles, fish-scale slate)
                continue
            self.assertIn(int(k), (5, 7, 8, 9))     # dark or brown roofs

    def test_more_stock_roofs_and_walls(self):
        """Mapped slate: dark courses or fish-scale; mapped wood: shingles; cement block: cinder block; the stock
        textures' own repeats."""
        kinds = {bld.plan(rect(13 * k, 0, 10, 10), {"class": "house", "roof_material": "slate"}, 0, 51.5,
                          -0.1).roof_mat.split("|")[0] for k in range(30)}
        self.assertEqual(kinds, {bld.ROOF_SLATE_DARK, bld.ROOF_SLATE_ROUND})
        w = bld.plan(rect(0, 0, 10, 10), {"class": "house", "roof_material": "wood"}, 0, 46.6, 7.9)
        self.assertTrue(w.roof_mat.startswith(bld.ROOF_WOOD + "|"))
        c = bld.plan(rect(0, 0, 10, 10), {"class": "house", "facade_material": "cement_block"}, 0, 39.3, -76.6)
        self.assertTrue(str(c.wall).startswith(bld.CINDER + "|"))
        rubble = [bld.plan(rect(13 * k, 0, 9, 8), {"class": "house", "facade_material": "stone"}, 0, 43.9,
                           5.2).wall.split("|")[0] for k in range(30)]
        self.assertIn(bld.STONE_RUBBLE, rubble, "Provence's stone houses: some rubble")
        self.assertEqual(bld.stone_kind(bld.STYLES["europe_north"], 0.1), bld.STONE)

    def test_mediterranean_and_latin_houses(self):
        med = self.houses(40.42, -3.70)
        for h in med:
            if h.roof != "flat":
                self.assertTrue(h.roof_mat.startswith(bld.ROOF_TILES + "|"), "clay tile roofs")
        self.assertTrue(any(h.roof == "flat" for h in med))
        lat = self.houses(19.43, -99.13)
        self.assertGreater(sum(h.roof == "flat" for h in lat), 0.5 * len(lat))
        self.assertTrue(any(h.wall and h.wall.startswith(bld.STUCCO) and int(h.wall.split("|")[1]) >= 5 for h in lat),
                        "painted walls")

    def test_attached_old_town_roofs(self):
        """Terraced houses: flat in Baltimore, mostly gabled in Amsterdam."""
        rng = np.random.default_rng(9)

        def gabled(lat, lon):
            n = 0
            for i in range(200):
                ring = np.array([[0, 0], [6, 0], [6, 15], [0, 15]], float) + rng.uniform(-900, 900, 2)
                n += bld.plan(ring, {"class": "terrace"}, neighbours=2, lat=lat, lon=lon).roof != "flat"
            return n
        self.assertEqual(gabled(39.28, -76.59), 0)
        self.assertGreater(gabled(52.37, 4.89), 100)

    def test_us_houses_keep_their_tints(self):
        for h in self.houses(39.29, -76.61):
            if h.roof != "flat":
                self.assertLess(int(h.roof_mat.split("|")[1]), 4)
            if h.wall and h.wall.startswith(bld.STUCCO):
                self.assertLess(int(h.wall.split("|")[1]), 5)
            self.assertIsNone(h.pitch)


def wall_kerb_gaps(walls, a, d, half, spacing):
    """shopwalls.rs' wall_kerb_gaps in Python, for a native module older than it and to compare it with."""
    gaps, faces = [], []
    for x0, y0, x1, y1 in walls:
        length = math.hypot(x1 - x0, y1 - y0)
        u = np.array([x1 - x0, y1 - y0]) / length
        at = np.linspace(0.3, length - 0.3, max(2, int(length / spacing) + 1)) if spacing else [length / 2]
        gap, front = math.inf, True
        for p in (np.array([x0, y0]) + u * t for t in at):
            k = np.clip(((p - a) * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0.0, 1.0)
            q = a + d * k[:, None] - p
            dist = np.hypot(q[:, 0], q[:, 1])
            j = int(np.argmin(dist))
            gap = min(gap, float(dist[j] - half[j]))
            front = front and bool(q[j, 0] * u[1] - q[j, 1] * u[0] > 0.0)
        gaps.append(gap)
        faces.append(front)
    return np.array(gaps), np.array(faces)


NATIVE_SHOP_WALLS = getattr(bld.fast._ef, "SHOP_WALLS_ABI", None) == bld.SHOP_WALLS_ABI


class VerandahTest(unittest.TestCase):
    """New Zealand's shops on a town street have a verandah over the footpath."""

    def setUp(self):
        if not NATIVE_SHOP_WALLS:           # (a module built before shopwalls.rs)
            for name, value in (("SHOP_WALLS_ABI", bld.SHOP_WALLS_ABI), ("wall_kerb_gaps", wall_kerb_gaps)):
                patcher = mock.patch.object(bld.fast._ef, name, value, create=True)
                patcher.start()
                self.addCleanup(patcher.stop)

    @unittest.skipUnless(NATIVE_SHOP_WALLS, "native module without wall_kerb_gaps")
    def test_the_native_wall_gaps_are_the_python_ones(self):
        rng = np.random.default_rng(1883)
        walls, a, d = rng.uniform(-40, 40, (60, 4)), rng.uniform(-60, 60, (25, 2)), rng.uniform(-30, 30, (25, 2))
        half = rng.uniform(2, 8, 25)
        for spacing in (0.0, 3.0):
            got, want = bld.fast._ef.wall_kerb_gaps(walls, a, d, half, spacing), wall_kerb_gaps(walls, a, d, half, spacing)
            np.testing.assert_allclose(got[0], want[0], atol=1e-9)
            np.testing.assert_array_equal(got[1], want[1])

    def test_an_older_native_module_is_refused_by_name(self):
        with mock.patch.object(bld.fast._ef, "SHOP_WALLS_ABI", 0, create=True):
            with self.assertRaises(bld.fast.NativeMissing):
                self.shop()

    WELLINGTON, SYDNEY = (-41.29, 174.78), (-33.87, 151.21)
    KERB = 5.0          # the street's half width: a road along y = 0

    def shop(self, gap=3.0, cls="primary", urban=True, where=WELLINGTON, kind=None, at=None):
        """(spec, its mesh's ring) of a 12 m shop gap m back from the kerb, through doors()."""
        ring = rect(0.0, self.KERB + gap, 12.0, 10.0)
        for k in range(200):
            spec = bld.plan(ring, dict({"class": "retail", "seed_id": f"v{k}"}, **(at or {})), 1, *where)
            if spec.verandah or where != self.WELLINGTON:
                break
        if kind:
            spec.verandah = kind
        line = np.array([(-30.0, 0.0), (40.0, 0.0)])
        items = [(spec, 0.0, 0.0)]
        bld.doors(items, [(line, self.KERB, cls, urban)], 0.0, 0.0)
        return spec, items

    def test_which_shops(self):
        for gap, depth in ((3.0, 2.25), (5.0, 2.5), (2.0, 1.25)):
            spec, _ = self.shop(gap)
            self.assertEqual([d for _, d in spec.verandah_walls], [depth], gap)
        for kw in ({"gap": 10.0}, {"gap": 1.5}, {"cls": "service"}, {"cls": "motorway"}, {"urban": False},
                   {"where": self.SYDNEY}):
            self.assertFalse(self.shop(**kw)[0].verandah_walls, kw)

    def test_an_untyped_building_by_a_main_street_becomes_a_shop(self):
        """The map calls few of New Zealand's main-street shops anything: one by the footpath is drawn as one."""
        def drawn(gap=3.0, **kw):
            at = dict({"class": ""}, **kw.pop("at", {}))
            return self.shop(gap, at=at, **kw)[0]
        for gap in (1.0, 4.0):
            spec = drawn(gap)
            self.assertTrue(spec.shop and spec.roof == "flat" and spec.wall is None and not spec.eave, gap)
            self.assertGreaterEqual(spec.height, bld.SHOPFRONT_HEIGHT_M)
            self.assertIsNotNone(spec.sign, gap)
        self.assertTrue(drawn(3.0).verandah_walls or not drawn(3.0).verandah)
        ring = rect(0.0, 8.0, 12.0, 10.0)      # (elsewhere the map's word and the region's own rules as before)
        self.assertIsNone(bld.plan(ring, {"class": "", "seed_id": "a"}, 1, *self.SYDNEY).shopfront)
        for kw in ({"gap": 4.5}, {"cls": "residential"}, {"urban": False}, {"at": {"class": "house"}}, {"at": {"subtype": "residential"}}, {"at": {"roof_shape": "gabled"}},
                   {"at": {"facade_color": "red"}}):
            self.assertFalse(drawn(**kw).shop, kw)

    def test_kinds_by_era(self):
        share = lambda ep: collections.Counter(bld.verandah_kind(ep, f"s{k}") for k in range(4000))
        self.assertAlmostEqual(share("old")["posts"] / 4000, 0.80, delta=0.03)
        self.assertAlmostEqual(share("new")["cantilever"] / 4000, 0.75, delta=0.03)
        self.assertAlmostEqual(share(None)["posts"] / 4000, 0.45, delta=0.03)

    def mesh(self, spec, walls=True):
        if not walls:
            spec = copy.copy(spec)
            spec.verandah_walls = None
        P, _uv, T, M = (np.asarray(v) for v in bld.build([(spec, 0.0, 0.0)])[:4])
        return P.reshape(-1, 3), T.reshape(-1, 3), M

    def test_canopy_posts_and_signs(self):
        spec, _ = self.shop(3.0, kind="posts")
        P, T, M = self.mesh(spec)
        P0, _T0, _M0 = self.mesh(spec, walls=False)
        self.assertGreater(len(P), len(P0))
        front = self.KERB + 3.0 - 2.25          # the verandah's front edge (the wall at y = 8)
        self.assertGreater(float(P[:, 1].min()), front - 0.1, "no board stands out past the front edge")
        self.assertGreater(float(P0[:, 1].min()), self.KERB + 2.0, "without it: nothing over the footpath")
        a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
        n = np.cross(b - a, c - a)
        mid = (a + b + c) / 3
        under = (np.abs(mid[:, 2] - bld.VERANDAH_CLEAR_M) < 0.01) & (mid[:, 1] < 7.9) & (n[:, 2] < -1e-6)
        self.assertTrue(under.any(), "an underside facing down")
        posts = (np.abs(mid[:, 1] - (front + bld.VERANDAH_POST_IN_M)) < 0.06) & (mid[:, 2] < 3.0) & (mid[:, 2] > 0.0)
        self.assertGreaterEqual(int(posts.sum()), 8 * 2 * 3, "eight-sided posts, at least three along 12 m")
        # a sign a shop hangs under the canopy, across the footpath: faces looking along the street, over 2.6 m
        low, high = bld.VERANDAH_CLEAR_M - bld.UNDER_SIGN_DROP_M - bld.UNDER_SIGN_H, bld.VERANDAH_CLEAR_M
        along = (np.abs(n[:, 0]) > 0.99 * np.linalg.norm(n, axis=1)) & (mid[:, 1] < 7.6) & (mid[:, 1] > front + 0.2) \
            & (mid[:, 2] > low - 0.01) & (mid[:, 2] < high) & (np.linalg.norm(n, axis=1) > 0.2)
        self.assertGreater(low, 2.6, "walked under")
        for sign in (-1.0, 1.0):                # (read from both ways along the footpath)
            faces = along & (n[:, 0] * sign > 0)
            self.assertEqual(len(np.unique(np.round(mid[faces, 0], 0))), 2, "one a shop along 12 m")
        hung, _ = self.shop(3.0, kind="cantilever")
        self.assertLess(len(self.mesh(hung)[0]), len(P))

    def test_each_shops_signwriting_is_on_its_front_board_and_hanging_sign(self):
        spec, _ = self.shop(3.0, kind="cantilever")
        P, _uv, T, _M, _mats, C = (np.asarray(v) if i != 4 else v for i, v in enumerate(bld.build([(spec, 0.0, 0.0)])))
        P, T, C = P.reshape(-1, 3), T.reshape(-1, 3), C.reshape(-1, 4)[:, :3].astype(float)
        a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
        n = np.cross(b - a, c - a)
        size = np.maximum(np.linalg.norm(n, axis=1), 1e-12)
        mid, col = (a + b + c) / 3, C[T[:, 0]]
        front = self.KERB + 3.0 - 2.25
        jitter = bld._Looks(spec.seed).f
        self.assertEqual(bld.shopfronts_along(12.0), 2)
        (edge, _depth), = spec.verandah_walls
        for k, x in enumerate(sorted((3.0, 9.0), reverse=bool(self.wall_runs_back(spec, edge)))):
            board, ink, _logo, _name = bld.shop_sign(spec, edge, k)
            painted = lambda faces, rgb: bool((faces & (np.abs(col - np.clip(np.array(rgb) * 255 * jitter, 0, 255))
                                                        .max(1)[:, None] <= 1.5)[:, 0]).any())
            fascia = (n[:, 1] / size < -0.99) & (mid[:, 1] < front) & (np.abs(mid[:, 0] - x) < 3.0)
            hanging = (np.abs(n[:, 0]) / size > 0.99) & (np.abs(mid[:, 0] - x) < 0.5) & (mid[:, 2] < 3.1) \
                & (mid[:, 2] > 2.6)
            for faces, where in ((fascia, "front board"), (hanging, "hanging sign")):
                self.assertTrue(painted(faces, board) and painted(faces, ink), (where, k))

    def test_a_shop_without_a_verandah_has_its_wall_board_signwritten(self):
        spec, _ = self.shop(3.0)
        spec.verandah_walls, spec.verandah = None, None
        self.assertTrue(spec.signwritten and spec.sign is not None)
        C = np.asarray(bld.build([(spec, 0.0, 0.0)])[5]).reshape(-1, 4)[:, :3].astype(float)
        jitter = bld._Looks(spec.seed).f
        for k in range(bld.shopfronts_along(12.0)):
            board, ink, _logo, _name = bld.shop_sign(spec, spec.sign, k)
            for rgb in (board, ink):
                want = np.clip(np.array(rgb) * 255 * jitter, 0, 255)
                self.assertTrue((np.abs(C - want).max(1) <= 1.5).any(), (k, rgb))
        self.assertFalse(bld.plan(rect(0, 8, 12, 10), {"class": "retail", "seed_id": "a"}, 1, *self.SYDNEY).signwritten)

    def test_signs_carry_made_up_names_never_the_mapped_one(self):
        import storeidentity
        labels = {" ".join(bld.sign_lines(i.label)) for i in storeidentity.SOURCES.values()}
        real = {storeidentity.normalized_name(n) for n in storeidentity.SOURCES}
        seen = set()
        for name in ("Example Bank", "Example Books Ltd"):
            spec, items = self.shop(3.0, at={"class": "retail", "name": name})
            for edge in range(4):
                row = [" ".join(bld.shop_sign(spec, edge, k)[3]) for k in range(6)]
                self.assertEqual(len(set(row)), 6, "two shops of a wall with one name")
                seen.update(row)
            self.assertIn(bld.MATERIALS.index(bld.LETTERS), np.asarray(bld.build(items)[3]))
        self.assertLessEqual(seen, labels)
        self.assertFalse({storeidentity.normalized_name(n) for n in seen} & real)

    def test_a_long_name_takes_two_lines(self):
        self.assertEqual(bld.sign_lines("Astroast"), ("Astroast",))
        self.assertEqual(bld.sign_lines("The Shortcake Foundry"), ("The Shortcake", "Foundry"))

    def test_a_building_of_one_business_has_one_brand(self):
        """A 60 m supermarket had ten brands along its front."""
        ring = rect(0.0, 8.0, 60.0, 15.0)
        for cls, brands in (("supermarket", 1), ("retail", 10)):
            spec = bld.plan(ring, {"class": cls, "seed_id": "a"}, 1, *self.WELLINGTON)
            self.assertEqual(bld.shopfronts_along(60.0, spec.one_business), brands, cls)
            names = {bld.shop_sign(spec, edge, k)[3] for edge in (0, 2) for k in range(brands)}
            self.assertEqual(len(names) == 1, brands == 1, cls)
        big = bld.plan(rect(0.0, 8.0, 60.0, 40.0), {"class": "retail", "seed_id": "a"}, 1, *self.WELLINGTON)
        self.assertTrue(big.windows is False and big.one_business, "a big box is one business")

    def test_a_storefront_models_building_has_no_painted_signs_too(self):
        """(the Experimental storefronts: their model on the wall is the sign)"""
        def planned(x):
            return bld.plan(rect(x, 8.0, 12.0, 10.0), {"class": "retail", "seed_id": "a"}, 1, *self.WELLINGTON)
        for at, worn in (((106.0, 57.6), True), ((106.0, 63.0), True), ((106.0, 53.0), False)):
            mine, other = planned(0.0), planned(40.0)
            mine.verandah = other.verandah = "posts"
            bld.yield_to_storefronts([(mine, 0.0, 0.0), (other, 0.0, 0.0)], [{"xy": at}], 100.0, 50.0)
            self.assertEqual((mine.signwritten, mine.verandah), (False, None) if worn else (True, "posts"), at)
            self.assertEqual((other.signwritten, other.verandah), (True, "posts"))

    def signs(self, cls, size, where=WELLINGTON, seeds=60, worn=False):
        """For each seed: (spec, its stock wall sign rows, its mesh wears lettering)."""
        ring = rect(0.0, self.KERB + 3.0, *size)
        line = np.array([(-30.0, 0.0), (70.0, 0.0)])
        for k in range(seeds):
            spec = bld.plan(ring, {"class": cls, "seed_id": f"w{k}"}, 1, *where)
            items = [(spec, 0.0, 0.0)]
            if worn:
                bld.yield_to_storefronts(items, [{"xy": (size[0] / 2, self.KERB + 3.0)}], 0.0, 0.0)
            rows = [r for r in bld.doors(items, [(line, self.KERB, "primary", True)], 0.0, 0.0)
                    if str(r[0]).startswith("wallsign_")]
            yield spec, rows, bld.MATERIALS.index(bld.LETTERS) in np.asarray(bld.build(items)[3])

    def test_a_painted_shop_takes_no_stock_wall_sign(self):
        for cls, size in (("retail", (40.0, 40.0)), ("supermarket", (40.0, 40.0)), ("restaurant", (12.0, 10.0))):
            got = list(self.signs(cls, size))
            self.assertTrue(any(lettered for _, _, lettered in got), cls)
            self.assertEqual([r for spec, rows, lettered in got if lettered for r in rows], [], cls)

    def test_a_storefront_models_shop_takes_no_stock_wall_sign(self):
        for cls, size in (("retail", (40.0, 40.0)), ("restaurant", (12.0, 10.0))):
            self.assertEqual([r for _, rows, _ in self.signs(cls, size, worn=True) for r in rows], [], cls)

    def test_warehouses_and_works_keep_the_stock_sign_and_plain_bands(self):
        for cls in ("warehouse", "industrial"):
            got = list(self.signs(cls, (40.0, 40.0)))
            self.assertFalse(any(lettered for _, _, lettered in got), cls)
            self.assertTrue(any(rows for _, rows, _ in got), cls)

    def test_a_hotel_has_no_painted_shop_names(self):
        for size in ((36.0, 15.0), (40.0, 40.0)):
            got = list(self.signs("hotel", size))
            self.assertTrue(any(spec.verandah_walls for spec, _, _ in got), size)
            self.assertFalse(any(lettered for _, _, lettered in got), size)

    def test_sydneys_big_boxes_keep_the_stock_sign(self):
        for worn in (False, True):
            got = list(self.signs("retail", (40.0, 40.0), self.SYDNEY, worn=worn))
            self.assertTrue(any(rows for _, rows, _ in got))
            self.assertFalse(any(lettered for _, _, lettered in got))

    def test_the_catalogue_is_in_the_road_tiles_key(self):
        """The names are painted with the storefronts off too, and no code key covers their data file."""
        import blockworker
        import storeidentity
        before = blockworker._shops_key(True)
        with mock.patch.object(storeidentity, "CATALOG_DIGEST", "another"):
            self.assertNotEqual(blockworker._shops_key(True), before)
        self.assertEqual(blockworker._shops_key(False), ())

    def test_a_wall_board_stands_under_the_cornice_and_clear_of_a_verandah(self):
        spec, _ = self.shop(3.0, at={"class": "retail", "height": 4.6})
        ring = bld.drawn_ring(spec)

        def board(eave):
            m = bld.Mesh()
            bld._painted_boards(m, spec, ring, 0.0, eave, eave, bld._Looks(spec.seed))
            return m.arrays()[0][:, 2] if m.n else None

        self.assertIsNone(board(spec.height))           # low: the verandah's front board carries the sign
        self.assertGreaterEqual(board(7.0).min(), bld.VERANDAH_CLEAR_M + bld.VERANDAH_FASCIA_M)
        spec.verandah_walls = None
        self.assertLessEqual(board(spec.height).max(), spec.height - bld.CORNICE_DOWN_M)

    @staticmethod
    def wall_runs_back(spec, edge):
        ring = bld.drawn_ring(spec)
        return ring[(edge + 1) % len(ring)][0] < ring[edge][0]

    def test_a_round_rods_faces_look_out(self):
        for p1 in ((0.0, 0.0, 3.0), (2.0, 1.0, 1.5)):
            m = bld.Mesh()
            bld._rod(m, (0.0, 0.0, 0.0), p1, 0.04, 8, bld._Looks(0)["bne_bld_fac_white"])
            P, _uv, T, _M, _c = m.arrays()
            P, T = np.asarray(P, float).reshape(-1, 3), np.asarray(T).reshape(-1, 3)
            self.assertEqual(len(T), 16)
            axis = np.asarray(p1) / np.linalg.norm(p1)
            for t in T:
                a, b, c = P[t]
                mid = (a + b + c) / 3
                radial = mid - axis * np.dot(mid, axis)
                self.assertGreater(np.dot(np.cross(b - a, c - a), radial), 0.0)

    def test_no_street_tree_under_a_verandah(self):
        import furniture
        _spec, items = self.shop(3.0)
        rows = [[furniture.G_STREET_TREE, 6.0, 5.9, 0, 0, 1, 8, 0.1], [furniture.G_STREET_TREE, 30.0, 5.9, 0, 0, 1, 8, 0.1],
                ["bench", 6.0, 6.5, 0, 0, 1, 1, 0.1]]
        got = furniture.off_buildings(rows, bld.verandah_rings(items, 0.0, 0.0), (furniture.G_STREET_TREE,), 0.5)
        self.assertEqual([(r[0], r[1]) for r in got], [(furniture.G_STREET_TREE, 30.0), ("bench", 6.0)])


class NewZealandStyleTest(unittest.TestCase):
    """New Zealand (2026-11-27: two storeys where there is one, colours not its own)."""
    WELLINGTON = (-41.31, 174.78)

    def plans(self, w=10, d=15, neighbours=0, n=400, at=None, where=WELLINGTON, **kw):
        return [bld.plan(rect(0, 0, w, d), dict({"class": "", "seed_id": f"b{i}"}, **(at or {})), neighbours, *where,
                         **kw) for i in range(n)]

    def single(self, specs):
        return sum(s.floors == 1 for s in specs) / len(specs)

    def test_region(self):
        for lat, lon in ((-36.85, 174.76), (-41.29, 174.78), (-43.53, 172.62), (-46.41, 168.35), (-35.1, 173.3)):
            self.assertEqual(bld.region_style(lat, lon).name, "new_zealand", (lat, lon))
        for lat, lon in ((-33.87, 151.21), (-42.88, 147.33), (-37.81, 144.96)):
            self.assertEqual(bld.region_style(lat, lon).name, "oceania", (lat, lon))

    def test_homes_mostly_one_storey(self):
        # free-standing, joined to neighbours, with a joined garage (over 260 m2), narrow, in a fuller suburb
        for kw in ({}, {"neighbours": 2}, {"w": 16, "d": 20}, {"w": 6, "d": 16, "neighbours": 1},
                   {"town": True}, {"dense": True, "cover": 0.40}):
            specs = self.plans(**kw)
            self.assertEqual({s.floors for s in specs}, {1, 2}, kw)
            self.assertAlmostEqual(self.single(specs), bld.NZ_ONE_STOREY, delta=0.07, msg=kw)

    def test_map_data_wins(self):
        self.assertEqual({s.floors for s in self.plans(at={"num_floors": 3}, n=20)}, {3})
        # a mapped height is the top of the roof: a pitched roof's rise comes off it, so 2 or 3 storeys of walls
        self.assertLessEqual({s.floors for s in self.plans(at={"height": 9.0}, n=40)}, {2, 3})
        self.assertEqual({s.floors for s in self.plans(at={"height": 3.5}, n=40)}, {1})

    def test_town_centre(self):
        centre = {"dense": True, "cover": 0.60, "neighbours": 2}
        self.assertTrue(all(s.floors >= 2 for s in self.plans(w=8, d=15, **centre)), "a centre's blocks: as before")
        houses = self.plans(at={"class": "house"}, **centre)
        self.assertAlmostEqual(self.single(houses), bld.NZ_ONE_STOREY, delta=0.07, msg="a mapped house is a home")

    def test_not_homes(self):
        for kw in ({"at": {"class": "apartments"}}, {"at": {"class": "office"}}, {"at": {"subtype": "residential"},
                   "w": 25, "d": 30}):
            specs = self.plans(**kw)
            self.assertLess(self.single(specs), 0.4, kw)

    def test_roofs(self):
        specs = self.plans(neighbours=1, n=1000)
        flat = sum(s.roof == "flat" for s in specs) / len(specs)
        self.assertLess(flat, 0.09, "a house with a joined garage keeps a pitched roof")
        pitched = [bld.LOOKS[s.roof_mat] for s in specs if s.roof != "flat"]
        tiles = sum(m == bld.ROOF_TILES for m, _ in pitched) / len(pitched)
        self.assertEqual({m for m, _ in pitched}, {bld.ROOF_CORRUGATED, bld.ROOF_TILES}, "no metallic zinc: glare")
        self.assertLess(tiles, 0.06)
        steel = bld.plan(rect(0, 0, 10, 15), {"class": "house", "roof_material": "metal"}, 0, *self.WELLINGTON)
        self.assertEqual(bld.LOOKS[steel.roof_mat][0], bld.ROOF_CORRUGATED)
        mapped = bld.plan(rect(0, 0, 10, 15), {"class": "house", "roof_color": "#2040c0"}, 0, *self.WELLINGTON)
        self.assertGreater(bld.LOOKS[mapped.roof_mat][1][2], 0.7, "a mapped colour wins")

    def test_roof_colour_mix(self):
        # the measured mix: mostly white, grey and charcoal; little red, green or terracotta
        pitched = [bld.LOOKS[s.roof_mat] for s in self.plans(n=3000) if s.roof != "flat"]

        def share(want):
            return sum(want(m, c) for m, c in pitched) / len(pitched)
        steel = bld.ROOF_CORRUGATED
        self.assertAlmostEqual(share(lambda m, c: m == steel and max(c) - min(c) <= 0.05), 0.85, delta=0.03)
        self.assertAlmostEqual(share(lambda m, c: m == steel and c[2] - c[0] > 0.1), 0.052, delta=0.02, msg="blue")
        self.assertAlmostEqual(share(lambda m, c: m == steel and c[0] - c[2] > 0.1), 0.059, delta=0.02,
                               msg="red, terracotta and brown steel")
        self.assertAlmostEqual(sum(w for w, _m, _c in bld.NZ_ROOF_PAINTS), 1.0, places=3)

    def test_low_buildings(self):
        for at, w, d, one in (({}, 25, 30, 0.75), ({}, 40, 40, 0.75), ({"class": "retail"}, 10, 15, 0.75),
                              ({"class": "school"}, 20, 40, 0.9)):
            specs = self.plans(w=w, d=d, at=at, neighbours=1, cover=0.3)
            self.assertEqual({s.floors for s in specs}, {1, 2}, at)
            self.assertAlmostEqual(self.single(specs), one, delta=0.07, msg=(at, w, d))
        works = self.plans(w=60, d=120, at={"class": "warehouse"}, n=20, cover=0.3)
        self.assertEqual({s.floors for s in works}, {1})
        self.assertTrue(all(5.0 < s.height < 7.0 for s in works), "a tall single storey")
        school = self.plans(w=30, d=50, at={"class": "school"}, n=20, cover=0.3)
        self.assertTrue(all(s.windows is not False for s in school), "no blank big-box walls")

    def test_low_rule_limits(self):
        big = {"w": 25, "d": 30}
        for at in ({"num_floors": 4}, {"height": 14.0}):
            self.assertTrue(all(s.floors >= 3 for s in self.plans(at=at, n=20, cover=0.3, **big)), "map data wins")
        for kw in ({"at": {"class": "apartments"}}, {"at": {"subtype": "residential"}}, {"cover": 0.6, "dense": True},
                   {"where": (-33.87, 151.21)}):
            specs = self.plans(**dict({"cover": 0.3}, **big, **kw))
            self.assertLess(self.single(specs), 0.4, kw)

    def test_walls(self):
        self.assertAlmostEqual(sum(w for w, _c in bld.NZ_WALL_PAINTS), 1.0, places=3)
        paints = {c for _w, c in bld.NZ_WALL_PAINTS}
        specs = self.plans(neighbours=1, n=1000)
        walls = [bld.LOOKS[s.wall] for s in specs if s.wall]
        self.assertGreater(len(walls) / len(specs), 0.75)
        self.assertEqual({m for m, _ in walls}, {bld.SIDING, bld.STUCCO})
        self.assertTrue({c for _, c in walls} <= paints)
        # as seen: weatherboard 66 %, plaster 18 %, brick 16 %
        shares = [sum(m == kind for m, _ in walls) / len(specs) for kind in (bld.SIDING, bld.STUCCO)]
        shares.append(sum(s.band == bld.BAND_BRICK for s in specs) / len(specs))
        for share, seen in zip(shares, (0.66, 0.18, 0.16)):
            self.assertAlmostEqual(share, seen, delta=0.05)
        sheds = self.plans(w=4, d=6, n=100)
        self.assertTrue({bld.LOOKS[s.facade][1] for s in sheds} <= paints)

    def test_eaves(self):
        """Most pitched-roof houses have eaves of about 0.75-1 m."""
        specs = self.plans(at={"class": "house"}, n=1000)
        pitched = [s for s in specs if s.roof != "flat"]
        wide = [s for s in pitched if s.eave]
        self.assertAlmostEqual(len(wide) / len(pitched), 0.9, delta=0.04)
        self.assertTrue(all(0.75 <= s.eave <= 1.0 for s in wide))
        self.assertGreater(max(s.eave for s in wide) - min(s.eave for s in wide), 0.2)
        self.assertFalse([s for s in specs if s.roof == "flat" and s.eave])
        for kw in ({"w": 4, "d": 6}, {"w": 25, "d": 30}, {"at": {"class": "retail"}},
                   {"where": (-33.87, 151.21), "at": {"class": "house"}}):
            self.assertFalse([s for s in self.plans(n=60, **kw) if s.eave], kw)

    def eaved(self, ring, roof, eave=0.9, lite=False, **want):
        """The roof's vertices of a house on ring, drawn with and without wide eaves."""
        for k in range(400):
            s = bld.plan(ring, {"class": "house", "seed_id": f"e{k}", "roof_shape": roof}, 0, *self.WELLINGTON)
            if s.eave and all(getattr(s, n) == v for n, v in want.items()):
                break
        else:
            self.fail(f"no such house: {roof} {want}")
        s.eave = eave
        mesh = bld.Mesh()
        bld._roof(mesh, s, s.ring, 3.0, bld._Looks(s.seed), lite)
        P, _uv, tris, mat, _c = mesh.arrays()
        return s, np.asarray(P), np.asarray(tris), np.asarray(mat)

    def check_eaves(self, ring, roof, **want):
        s, P, T, M = self.eaved(ring, roof, **want)
        walls = bld.drawn_ring(s)
        lo, hi = walls.min(0), walls.max(0)
        self.assertTrue(np.all(P[:, :2].min(0) < lo - 0.85) and np.all(P[:, :2].max(0) > hi + 0.85), "0.9 m out")
        self.assertTrue(np.all(P[:, :2].min(0) > lo - 0.9 * bld.EAVE_MITRE) and np.all(P[:, :2].max(0) < hi + 2.3))
        self.assertLess(P[:, 2].min(), 3.0 - 0.15, "the eave drops with the slope (a lean-to: 12 degrees)")
        self.assertGreater(P[:, 2].min(), 3.0 - 0.9 * 1.2)
        self.check_faces(P, T, M)

    def check_faces(self, P, T, M):
        """A soffit facing down, the roof facing up (steep faces, the walls, left out)."""
        soffit = bld._Looks(0)[bld.SOFFIT_MAT][0]       # (its white look's material; walls are left out as steep)
        a, b, c = (P[T[:, i]] for i in range(3))
        nz = np.cross(b - a, c - a)[:, 2]
        area = np.linalg.norm(np.cross(b - a, c - a), axis=1)
        under = (M == soffit) & (area > 1e-6) & (np.abs(nz) > 0.3 * area)
        self.assertTrue(under.any(), "a soffit")
        self.assertTrue(np.all(nz[under] < 0), "facing down")
        roofm = (M != soffit) & (area > 1e-6) & (np.abs(nz) > 0.3 * area)
        self.assertTrue(np.all(nz[roofm] > 0), "the roof facing up")

    def test_eaves_on_box_roofs(self):
        for roof in ("gabled", "hipped", "half-hipped", "pyramidal", "skillion"):
            with self.subTest(roof=roof):
                self.check_eaves(rect(0, 0, 8, 12), roof, hf=False)
        _s, _P, _T, M = self.eaved(rect(0, 0, 8, 12), "hipped", lite=True)
        self.assertNotIn(bld._Looks(0)[bld.SOFFIT_MAT][0], M.tolist(), "far meshes: no soffit")

    def test_eaves_on_outline_roofs(self):
        ell = np.array([(0, 0), (14, 0), (14, 7), (7, 7), (7, 13), (0, 13)], np.float64)
        for roof in ("hipped", "gabled"):
            for skel in (True, False):
                with self.subTest(roof=roof, skel=skel):
                    for k in range(400):
                        s = bld.plan(ell, {"class": "house", "seed_id": f"e{k}", "roof_shape": roof}, 0,
                                     *self.WELLINGTON)
                        if s.eave:
                            break
                    self.assertTrue(s.hf, "an L-shaped house's roof is on its outline")
                    s.eave, s.skel = 0.9, skel
                    mesh, looks = bld.Mesh(), bld._Looks(s.seed)
                    if skel:
                        self.assertTrue(bld._skel_roof(mesh, s, ell, 3.0, looks[s.roof_mat], looks[s.facade],
                                                       looks[bld.SOFFIT_MAT]))
                    else:
                        bld._hf_roof(mesh, s, ell, 3.0, looks[s.roof_mat], looks[s.facade], looks[bld.SOFFIT_MAT])
                    P, _uv, T, M, _c = (np.asarray(a) if i != 4 else a for i, a in enumerate(mesh.arrays()))
                    np.testing.assert_allclose(P[:, :2].min(0), (-0.9, -0.9), atol=0.05)
                    np.testing.assert_allclose(P[:, :2].max(0), (14.9, 13.9), atol=0.05)
                    self.check_faces(P, T, M)

    @staticmethod
    def u_house(recess):
        """An 8 x 10 m footprint with an 8 m deep recess, recess m wide: a U (too far from its box to be drawn as one)."""
        a, b = 4 - recess / 2, 4 + recess / 2
        return np.array([(0, 0), (8, 0), (8, 10), (b, 10), (b, 2), (a, 2), (a, 10), (0, 10)], np.float64)

    @staticmethod
    def court_house(mouth):
        """A court 8 x 5 m inside a footprint, open through a mouth mouth m wide: no edge as short as it is narrow."""
        a, b = 7 - mouth / 2, 7 + mouth / 2
        return np.array([(0, 0), (14, 0), (14, 10), (b, 10), (b, 8), (11, 8), (11, 3), (3, 3), (3, 8), (a, 8), (a, 10),
                         (0, 10)], np.float64)

    def test_more_houses_keep_their_own_shape(self):
        """A house with a small wing missing from its box's corner is drawn on its outline in New Zealand."""
        notched = np.array([(0, 0), (12, 0), (12, 6), (9, 6), (9, 9), (0, 9)], np.float64)       # 92 % of its box
        for where, outline in ((self.WELLINGTON, True), ((-33.87, 151.21), False)):
            specs = [bld.plan(notched, {"class": "house", "seed_id": f"n{k}", "roof_shape": "gabled"}, 0, *where)
                     for k in range(20)]
            self.assertEqual({bool(s.hf) for s in specs}, {outline}, where)

    def test_eave_clear(self):
        ell = np.array([(0, 0), (14, 0), (14, 7), (7, 7), (7, 13), (0, 13)], np.float64)
        for ring in (rect(0, 0, 8, 12), ell, self.u_house(3.0), self.u_house(1.9), self.court_house(3.0)):
            self.assertTrue(bld.eave_clear(ring, 0.9), ring.tolist())
            self.assertTrue(bld.eave_clear(np.vstack([ring, ring[:1]])[::-1], 0.9), "closed and clockwise")
        for ring in (self.u_house(1.7), self.u_house(0.5), self.court_house(1.7), self.court_house(1.2),
                     self.court_house(1.8)):        # (1.8: the two sides' eaves just touch)
            self.assertFalse(bld.eave_clear(ring, 0.9), ring.tolist())
        self.assertIsNotNone(bld.eave_ring(self.court_house(1.2), 0.9), "eave_ring alone takes the narrow mouth")
        self.assertTrue(bld.eave_clear(self.court_house(1.2), bld.EAVE_M))

    def drawn_roof(self, ring, roof, skel, eave):
        for k in range(400):
            s = bld.plan(ring, {"class": "house", "seed_id": f"u{k}", "roof_shape": roof}, 0, *self.WELLINGTON)
            if s.eave:
                break
        self.assertTrue(s.hf, "its roof is on its outline")
        s.eave, s.skel = eave, skel
        m = bld.Mesh()
        bld._roof(m, s, ring, 3.0, bld._Looks(s.seed))
        self.assertEqual(s.eave, eave, "the Spec as it was")
        return [np.asarray(v) for v in m.arrays()[:4]]

    def test_no_wide_eaves_where_they_would_overlap(self):
        """A recess or a court's mouth narrower than two eaves: the roof as without wide eaves."""
        for ring in (self.u_house(1.2), self.court_house(1.2)):
            for roof in ("hipped", "gabled"):
                for skel in (True, False):
                    with self.subTest(corners=len(ring), roof=roof, skel=skel):
                        wide, plain = self.drawn_roof(ring, roof, skel, 0.9), self.drawn_roof(ring, roof, skel, None)
                        for got, want in zip(wide, plain):
                            np.testing.assert_array_equal(got, want)
        P = self.drawn_roof(self.u_house(3.0), "gabled", False, 0.9)[0]
        np.testing.assert_allclose(P[:, :2].min(0), (-0.9, -0.9), atol=0.05)        # (a wide recess keeps them)

    def test_elsewhere_unchanged(self):
        self.assertEqual([k for k, s in bld.STYLES.items()
                          if s.one_storey or s.wall_paints or s.roof_paints or s.eaves],
                         ["new_zealand"])
        sydney = self.plans(where=(-33.87, 151.21))
        self.assertLess(self.single(sydney), 0.4)

    def test_attached_school_elsewhere_keeps_its_big_box(self):
        """Codex r1 P2-1 on S1 of #1574: the attached-roof branch's own `low` overwrote the one-storey flag, so a
        Sydney school with one mapped storey and a shared wall got windows (the NZ schools' exemption). Since schools
        are institutions (INSTITUTION_CLASSES: never a big box, windows everywhere) the check is that it takes the
        institutions' rules, not New Zealand's: their storey height, no NZ low-building floor."""
        s = bld.plan(rect(0, 0, 30, 50), {"class": "school", "num_floors": 1, "seed_id": "s1"}, 1, -33.87, 151.21)
        self.assertEqual(s.roof, "flat")
        self.assertIsNot(s.windows, False, "an institution's windows")
        self.assertIsNone(s.wall, "no big box's panel walls")
        self.assertAlmostEqual(s.floor_h, bld.INSTITUTION_FLOOR_M + 0.6, delta=0.01)      # (and a flat roof's parapet)
        self.assertNotIn(round(s.floor_h, 2), {round(m, 2) for _, m in bld.NZ_LOW_FLOOR_M} | {bld.NZ_LOW_UPPER_FLOOR_M})

    def test_a_long_building_is_one_height_across_a_tile_seam(self):
        """Codex r1 P2-3: a level 440 x 20 m Wellington warehouse, no mapped height, across two 256 m tiles, one of
        them over the town-centre coverage and the other under it: its pieces were classed by their own tile's
        coverage (5.1 m on one side, 4.2 m on the other). One height, dev's, on both sides."""
        import geodesy
        f = geodesy.EnuFrame(-41.29, 174.78)

        def ll(x, y, w, d):
            e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
            la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
            return np.stack([lo, la], 1)
        # (the first tile covered 0.90, the second 0.28: both over TOWN_COVERAGE, where dev draws the pieces alike)
        b = Feats(["W", "A", "B", "C"], [ll(36, 100, 440, 20), ll(0, 0, 250, 95), ll(0, 125, 250, 125),
                                         ll(300, 140, 200, 70)], **{"class": ["", "", "", ""]})
        flat = lambda la, lo: np.zeros(np.shape(la))    # noqa: E731
        got = {}
        for x0 in (0, 256):
            items = bld.tile_buildings(f, x0, 0, x0 + 256, 256, [b], flat)
            pieces = [s for s, _, _ in items if abs(float(np.ptp(s.ring[:, 1])) - 20.0) < 0.5]
            self.assertGreater(len(pieces), 4, x0)
            got[x0] = {(round(s.height, 3), s.floors, s.roof) for s in pieces}
        self.assertEqual(len(got[0] | got[256]), 1, got)


    def ell_house(self, roof, **at):
        ell = np.array([(0, 0), (14, 0), (14, 7), (7, 7), (7, 13), (0, 13)], np.float64)
        for k in range(400):
            s = bld.plan(ell, dict({"class": "house", "seed_id": f"e{k}", "roof_shape": roof}, **at), 0,
                         *self.WELLINGTON)
            if s.eave:
                break
        self.assertTrue(s.hf, "an L-shaped house's roof is on its outline")
        s.eave = 0.9
        return s, ell

    def test_far_outline_roofs_keep_their_eaves(self):
        """Codex r1 P2-5: the far mesh dropped the whole outer roof strip with the soffit (the roof 0.9 m smaller each
        side when the LOD swapped). Only the soffit goes."""
        for roof in ("hipped", "gabled"):
            for skel in (True, False):
                with self.subTest(roof=roof, skel=skel):
                    s, ell = self.ell_house(roof)
                    s.skel = skel
                    looks = bld._Looks(s.seed)
                    m = bld.Mesh()
                    bld._roof(m, s, ell, 3.0, looks, lite=True)
                    P, _uv, T, _m, _c = m.arrays()
                    P, T = np.asarray(P), np.asarray(T)
                    np.testing.assert_allclose(P[:, :2].min(0), (-0.9, -0.9), atol=0.05)
                    np.testing.assert_allclose(P[:, :2].max(0), (14.9, 13.9), atol=0.05)
                    a, b, c = (P[T[:, i]] for i in range(3))      # (the soffit's white is the gables' material too)
                    n = np.cross(b - a, c - a)
                    self.assertFalse((n[:, 2] < -0.3 * np.linalg.norm(n, axis=1)).any(), "no soffit: none faces down")

    def test_outline_skillion_eaves_follow_its_plane(self):
        """Codex r1 P2-6: a mapped skillion (direction 0, rise 2.6 m over the L's 13 m) on the outline: its high edge's
        eave took the wall's 5.60 m, a flat lip. The eave carries the plane on, to 5.78 m 0.9 m out."""
        s, ell = self.ell_house("skillion", roof_direction=0, roof_height=2.6)
        for lite in (False, True):
            looks = bld._Looks(s.seed)
            m = bld.Mesh()
            bld._roof(m, s, ell, 3.0, looks, lite=lite)
            P, _uv, T, M, _c = m.arrays()
            P, T, M = np.asarray(P), np.asarray(T), np.asarray(M)
            self.assertAlmostEqual(P[:, 2].max(), 5.78, places=6, msg=lite)
            roof = np.unique(T[M == looks[s.roof_mat][0]].ravel())
            np.testing.assert_allclose(P[roof, 2], 5.6 - 0.2 * P[roof, 1], atol=1e-6, err_msg=str(lite))

    def test_photo_roof_bytes_do_not_depend_on_planning_order(self):
        """Codex r2 P3: a corrugated roof in the photo's (39/255,)*3 drew 48 or 49 by whether a mapped #2e2e2e steel
        roof had registered the rounded key it shares first."""
        snap = dict(bld.LOOKS)
        photo = {"class": "house", "_roof_photo": (39 / 255,) * 3, "seed_id": "roofp8"}
        got = []
        try:
            for first in (False, True):
                bld.LOOKS.clear()
                bld.LOOKS.update(snap)
                if first:
                    bld.plan(rect(0, 0, 10, 15), {"class": "house", "roof_color": "#2e2e2e", "roof_material": "metal",
                                                  "seed_id": "m1"}, 0, *self.WELLINGTON)
                s = bld.plan(rect(0, 0, 10, 15), dict(photo), 0, *self.WELLINGTON)
                self.assertEqual(bld.LOOKS[s.roof_mat][0], bld.ROOF_CORRUGATED)
                got.append(bld._Looks(s.seed)[s.roof_mat])
        finally:
            bld.LOOKS.clear()
            bld.LOOKS.update(snap)
        self.assertEqual(got[0], got[1])

    def test_a_wide_eaved_house_has_no_porch(self):
        """Codex r4 on #1574 S1: dev's porch roof (3.05-3.23 m) under S1's wide eave crossed the house's roof (8 x 12 m
        gabled, seed porch-2, mapped height 5.181 m: the roof 3.177 m 0.5 m out). A house with wide eaves has no
        porch, whichever wall its door is on (doors() places it on a porch's wall only)."""
        porches = eaved = 0
        for k in range(300):
            for h in (4.6, 5.181, 5.6, 6.0, None):
                for roof in ("gabled", "hipped", "skillion"):
                    at = {"class": "house", "roof_shape": roof, "seed_id": f"porch-{k}"}
                    if h is not None:
                        at["height"] = h
                    s = bld.plan(rect(0, 0, 8, 12), at, 0, *self.WELLINGTON)
                    porches += bld.has_porch(s)
                    if bld.drawn_eave_spec(s, bld.drawn_ring(s)).eave:     # (the eave its roof draws)
                        eaved += 1
                        self.assertFalse(bld.has_porch(s), (k, h, roof))
        self.assertGreater(eaved, 1000)
        self.assertGreater(porches, 20, "houses without wide eaves keep theirs")

def _dev_buildings():
    """origin/dev's buildings.py (BNGE_PARITY_REF: another ref) as a module of its own, or None (no git, no ref): the
    region rules of S1 of #1574 must leave every place outside New Zealand byte-identical to it."""
    import subprocess
    import types
    explicit = os.environ.get("BNGE_PARITY_REF")
    ref = explicit or "origin/dev"
    try:
        src = subprocess.run(["git", "show", f"{ref}:server/buildings.py"], cwd=Path(bld.__file__).parent,
                             capture_output=True, text=True, check=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        if explicit:            # (a ref asked for by name: its absence is a failure, not a skip)
            raise
        return None
    mod = types.ModuleType("buildings_parity_ref")
    mod.__file__ = bld.__file__
    sys.modules[mod.__name__] = mod
    try:
        exec(compile(src, f"{ref}:server/buildings.py", "exec"), mod.__dict__)
    except Exception:           # (a ref whose buildings.py no longer loads with today's modules)
        sys.modules.pop(mod.__name__, None)
        if explicit:
            raise
        return None
    return mod


class ElsewhereParityTest(unittest.TestCase):
    """Outside New Zealand, plan() and the meshes are what origin/dev makes (S1 of #1574, Codex r1)."""
    PLACES = ((-33.87, 151.21), (-37.81, 144.96), (-27.47, 153.03), (-33.9, 172.7), (-40.0, 179.5), (-43.95, -176.56),
              (-18.14, 178.44), (40.71, -74.0), (51.5, -0.12), (35.68, 139.69), (52.52, 13.4))
    ELL = np.array([(0, 0), (14, 0), (14, 7), (7, 7), (7, 13), (0, 13)], np.float64)

    @classmethod
    def setUpClass(cls):
        cls.dev = _dev_buildings()
        if cls.dev is None:
            raise unittest.SkipTest("no origin/dev buildings.py to compare with")
        cls.looks = dict(bld.LOOKS)     # (the looks registered here leave with the class: the others' order as before)

    @classmethod
    def tearDownClass(cls):
        bld.LOOKS.clear()
        bld.LOOKS.update(cls.looks)

    def cases(self):
        rings = (rect(0, 0, 10, 15), rect(0, 0, 30, 50), rect(0, 0, 6, 16), rect(0, 0, 4, 6), self.ELL)
        attrs = ({"class": ""}, {"class": "house"}, {"class": "school", "num_floors": 1}, {"class": "retail"},
                 {"class": "warehouse"}, {"class": "house", "facade_material": "wood", "facade_color": "#d1d1cc"},
                 {"class": "house", "roof_material": "metal"}, {"class": "house", "roof_shape": "skillion",
                                                               "roof_direction": 0, "roof_height": 2.6},
                 {"class": "", "roof_shape": "gabled", "height": 4.6}, {"class": "apartments"})
        k = 0
        for where in self.PLACES:
            for ring in rings:
                for at in attrs:
                    for neighbours in (0, 1):
                        k += 1
                        yield ring, dict(at, seed_id=f"p{k}"), neighbours, where, dict(town=k % 5 == 0,
                                                                                       dense=k % 3 == 0)

    def assert_same_spec(self, got, want, msg):
        for name in self.dev.Spec.__slots__:
            g, w = getattr(got, name, None), getattr(want, name, None)
            if isinstance(w, np.ndarray) or isinstance(g, np.ndarray):
                np.testing.assert_array_equal(np.asarray(g), np.asarray(w), err_msg=f"{name} {msg}")
            elif isinstance(w, float) and isinstance(g, float) and math.isnan(w):
                self.assertTrue(math.isnan(g), f"{name} {msg}")
            else:
                self.assertEqual(g, w, f"{name} {msg}")
            if name in ("roof_mat", "facade", "wall") and isinstance(w, str):
                self.assertEqual(bld._Looks(got.seed)[g], self.dev._Looks(want.seed)[w], f"{name}'s bytes {msg}")
        self.assertIsNone(got.eave, msg)

    def assert_same_mesh(self, got, want, msg):
        for lite in (False, True):
            a, b = bld.build([(got, 0.0, 0.0)], lite), self.dev.build([(want, 0.0, 0.0)], lite)
            self.assertEqual(a is None, b is None, msg)
            if a is None:
                continue
            for x, y in zip(a[:4] + a[5:], b[:4] + b[5:]):         # (and the vertex colours' bytes)
                np.testing.assert_array_equal(np.asarray(x), np.asarray(y), err_msg=f"lite={lite} {msg}")
            self.assertEqual(len(a), len(b), msg)
            used = np.unique(np.asarray(a[3])).tolist()
            self.assertEqual([a[4][i] for i in used], [b[4][i] for i in used], msg)

    def run_cases(self):
        n = 0
        # (a base from before the institutions' own rules, INSTITUTION_CLASSES: its schools were houses or big boxes by
        # size, changed on purpose everywhere; compared again once the base has them)
        skip = set() if hasattr(self.dev, "INSTITUTION_CLASSES") else set(bld.INSTITUTION_CLASSES)
        for ring, at, neighbours, where, kw in self.cases():
            if at.get("class") in skip:
                continue
            msg = (at, neighbours, where, kw, ring.tolist())
            got = bld.plan(ring, dict(at), neighbours, *where, cover=0.6 if kw["dense"] else 0.3, **kw)
            want = self.dev.plan(ring, dict(at), neighbours, *where, **kw)
            self.assert_same_spec(got, want, msg)
            if n % 4 == 0:      # (a quarter of them drawn: the meshes cost the time)
                self.assert_same_mesh(got, want, msg)
            n += 1
        self.assertGreater(n, 900 if skip else 1000)

    def test_plans_and_meshes_match_dev(self):
        self.run_cases()

    def test_after_new_zealand_too(self):
        """Codex r1 P2-2: the NZ paints in the process-wide look registry under a mapped colour's rounded key (light
        grey 0.82, 0.82, 0.80 and #d1d1cc) made a Sydney house's bytes depend on which was planned first."""
        for i in range(400):
            bld.plan(rect(0, 0, 10, 15), {"class": "", "seed_id": f"b{i}"}, i % 2, -41.31, 174.78)
            bld.plan(rect(0, 0, 4, 6), {"class": "", "seed_id": f"b{i}"}, 0, -41.31, 174.78)
        self.run_cases()

    def test_planning_order(self):
        sydney = {"class": "house", "facade_material": "wood", "facade_color": "#d1d1cc", "seed_id": "b3"}
        got = []
        for first in (False, True):
            bld.LOOKS.clear()
            bld.LOOKS.update(self.looks)
            if first:
                bld.plan(rect(0, 0, 10, 15), {"class": "", "seed_id": "b12"}, 0, -41.31, 174.78)
            s = bld.plan(rect(0, 0, 10, 15), dict(sydney), 0, -33.87, 151.21)
            got.append(bld._Looks(s.seed)[s.wall])
        self.assertEqual(got[0], got[1])
        self.assertEqual(got[0][1][:3], (217, 217, 212), "dev's bytes")


    def test_new_zealand_pieces_plan_as_dev(self):
        """Codex r3 on #1574 S1: a long footprint's piece (tile_buildings' _piece) is planned on dev's code path, byte
        for byte, inside New Zealand too: its tile's coverage, shared walls and town flags read as dev reads them, none
        of the region's rules (they read the tile, which differs either side of a seam)."""
        rings = (rect(0, 0, 24, 15), rect(0, 0, 24, 8), rect(0, 0, 25, 30), rect(0, 0, 24, 15)[::-1].copy(),
                 rect(3, 1, 22, 12))
        k = 0
        for where in ((-41.29, 174.78), (-36.85, 174.76), (-43.53, 172.62)):
            for ring in rings:
                for at in ({"class": ""}, {"class": "house"}, {"class": "retail"}, {"class": "", "height": 4.0}):
                    for neighbours in (0, 1, 2):
                        for town, dense, cover in ((False, False, 0.25), (True, False, 0.05), (False, True, 0.6)):
                            k += 1
                            a = dict(at, seed_id=f"q{k}", _piece=True)
                            got = bld.plan(ring, dict(a), neighbours, *where, town=town, dense=dense, cover=cover)
                            want = self.dev.plan(ring, dict(a), neighbours, *where, town=town, dense=dense)
                            msg = (a, neighbours, where, town, dense, ring.tolist())
                            self.assert_same_spec(got, want, msg)
                            if k % 6 == 0:
                                self.assert_same_mesh(got, want, msg)
        self.assertGreater(k, 500)

    def tile_pieces(self, mod, feats, frame):
        flat = lambda la, lo: np.zeros(np.shape(la))    # noqa: E731
        out = {}
        for x0 in (0, 256):
            items = mod.tile_buildings(frame, x0, 0, x0 + 256, 256, [feats], flat)
            out[x0] = sorted((round(s.height, 3), s.floors, s.roof, s.roof_mat, s.facade, s.wall) for s, _, _ in items
                             if abs(float(np.ptp(s.ring[:, 1])) - 8.0) < 0.5)
        return out

    def test_new_zealand_seam_pieces_are_devs(self):
        """Codex r3: a flat 264 x 8 m footprint across x = 256 between two 240 x 100 m neighbours: dev's row-house
        rule reads the pieces' shared walls (12.6 m both sides); S1 cleared `dense` for pieces (12.6 m and 6.6 m)."""
        import geodesy
        f = geodesy.EnuFrame(-41.29, 174.78)

        def ll(x, y, w, d, rev=False):
            e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
            la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
            r = np.stack([lo, la], 1)
            return r[::-1] if rev else r
        for rev in (False, True):
            b = Feats(["W", "A", "B"], [ll(8, 120, 264, 8, rev), ll(0, 0, 240, 100), ll(270, 0, 240, 100)],
                      **{"class": ["", "", ""]})
            got, want = self.tile_pieces(bld, b, f), self.tile_pieces(self.dev, b, f)
            self.assertTrue(got[0] and got[256], got)
            self.assertEqual(got, want, rev)

    def test_new_zealand_porch_is_devs(self):
        """Codex r1-r4 on #1574 S1: a porch under a wide eave crossed the door or the house's roof; New Zealand's houses
        without wide eaves have dev's porch, byte for byte (its shape)."""
        n = 0
        for k in range(800):
            s = bld.plan(rect(0, 0, 8, 12), {"class": "house", "roof_shape": ("gabled", "hipped", "half-hipped",
                                                                               "skillion")[k % 4],
                                             "height": (4.6, 5.0, 5.3, 5.6, 6.0)[k % 5], "seed_id": f"porch-{k}"},
                         0, -41.31, 174.78)
            if not bld.has_porch(s):      # (wide-eaved houses have none: test_a_wide_eaved_house_has_no_porch)
                continue
            ring = bld.drawn_ring(s)
            edges = [float(np.hypot(*(ring[(i + 1) % len(ring)] - ring[i]))) for i in range(len(ring))]
            for edge in range(len(ring)):
                s.door = (edge, edges[edge] / 2)
                got, want = bld.Mesh(), self.dev.Mesh()
                bld._porch(got, s, 0.0, bld._Looks(s.seed))
                self.dev._porch(want, s, 0.0, self.dev._Looks(s.seed))
                # (its shape: positions and triangles; its corrugated roof's look and UV scale are S1's, unknown to dev)
                for x, y in zip(got.arrays()[0:3:2], want.arrays()[0:3:2]):
                    np.testing.assert_array_equal(np.asarray(x), np.asarray(y), err_msg=str((k, edge)))
                n += 1
        self.assertGreater(n, 20)

    def test_a_porch_stays_where_the_roof_rejects_the_wide_eave(self):
        """Codex r5 on #1574 S1: a 16 x 3.8 m Wellington house with a 1.2 x 2 m rear notch, a mapped skillion, height
        5.181 m: its roof cannot take the 0.94 m overhang (the eaves meet across the notch) and draws none, yet plan()
        had taken its porch away, the door at grade. Without a drawn wide eave: dev's porch and door (0.35 m up)."""
        notched = np.array([(0, 0), (16, 0), (16, 3.8), (8.6, 3.8), (8.6, 1.8), (7.4, 1.8), (7.4, 3.8), (0, 3.8)],
                           np.float64)
        road = (np.array([(-20.0, -8.0), (40.0, -8.0)]), 3.0)
        for ring in (notched, bld.clean_ring(np.vstack([notched, notched[:1]])[::-1])):     # (as tile_buildings has it)
            at = {"class": "house", "roof_shape": "skillion", "height": 5.181, "seed_id": "porch-2"}
            got = bld.plan(ring, dict(at), 0, -41.31, 174.78)
            want = self.dev.plan(ring, dict(at), 0, -41.31, 174.78)
            self.assertTrue(got.eave and want.porch, "a wide eave planned, dev's porch")
            self.assertIsNone(bld.drawn_eave_spec(got, bld.drawn_ring(got)).eave, "the roof rejects it")
            rows, dev_rows = bld.doors([(got, 0.0, 0.0)], [road], 0.0, 0.0), self.dev.doors([(want, 0.0, 0.0)], [road],
                                                                                            0.0, 0.0)
            self.assertEqual(rows, dev_rows)
            self.assertAlmostEqual(rows[0][3], bld.PORCH_DECK_M, msg="the door on the porch's deck")
            got_m, want_m = bld.build([(got, 0.0, 0.0)]), self.dev.build([(want, 0.0, 0.0)])
            porch_top = bld.PORCH_DECK_M + bld.PORCH_H_M
            self.assertTrue(np.isclose(np.asarray(got_m[0])[:, 2], porch_top).any(), "its porch roof drawn")
            self.assertTrue(np.isclose(np.asarray(want_m[0])[:, 2], porch_top).any())

class PlanTest(unittest.TestCase):
    def test_hut_above_the_tree_line_is_stone(self):
        # the user, 2026-10-14: Mount Whitney's stone summit shelter was a plain grey box
        self.assertAlmostEqual(bld.tree_line_m(36.6), 3600 - 110 * 4.6, places=6)
        self.assertGreater(bld.tree_line_m(46.0), 1900)
        self.assertLess(bld.tree_line_m(46.0), 2200)
        self.assertEqual(bld.tree_line_m(75.0), 0.0)
        hut = bld.plan(rect(0, 0, 4, 6), {"class": ""}, 0, 36.58, -118.29, alpine=True)
        self.assertTrue(str(hut.wall).startswith(bld.STONE))
        self.assertTrue(str(hut.facade).startswith(bld.STONE))
        town = bld.plan(rect(0, 0, 4, 6), {"class": ""}, 0, 36.58, -118.29)
        self.assertFalse(str(town.wall).startswith(bld.STONE), "the same hut down in a town: unchanged")
        big = bld.plan(rect(0, 0, 20, 20), {"class": ""}, 0, 36.58, -118.29, alpine=True)
        self.assertFalse(str(big.wall).startswith(bld.STONE), "a big building up there: unchanged")

    def test_given_height_kept(self):
        s = bld.plan(rect(0, 0, 20, 20), {"class": "", "height": 18.0})
        self.assertAlmostEqual(s.height, 18.0)
        self.assertEqual(s.floors, 6)

    def test_row_house_three_storeys_or_two_flat(self):
        s = bld.plan(rect(0, 0, 5, 18), {"class": ""}, neighbours=2)
        self.assertIn(s.floors, (2, 3))
        self.assertEqual(s.roof, "flat")

    def test_west_town_one_storey_main_street(self):
        shops = [bld.plan(rect(x * 30, 0, 7, 25), {"class": ""}, 2, 37.36, -118.39, west_town=True)
                 for x in range(40)]
        self.assertTrue(all(s.floors in (1, 2) for s in shops), "attached shops, not 2-4 storey row houses")
        self.assertGreater(sum(s.floors == 1 for s in shops), 20)
        one = next(s for s in shops if s.floors == 1)
        self.assertGreater(one.height, bld.FLOOR_M + 0.6 + 1.0, "a false front's parapet")
        city = [bld.plan(rect(x * 30, 0, 5, 18), {"class": ""}, 2) for x in range(10)]
        self.assertTrue(all(s.floors >= 2 for s in city), "a city's row houses unchanged")
        given = bld.plan(rect(0, 0, 20, 20), {"class": "", "height": 18.0}, 0, west_town=True)
        self.assertEqual(given.floors, 6, "data heights win")

    def test_district_coverage(self):
        from test_roads import features
        f = features([[(0, 0), (10, 0)]], ["x"])
        lat, lon = f.lonlat[0, 1], f.lonlat[0, 0]
        # one 100 x 100 m square footprint at the centre, as a buildings layer
        sq = features([[(-50, -50), (50, -50), (50, 50), (-50, 50)]], ["x"])
        bld._cell_stats.clear()
        c = bld.district_coverage(lat, lon, [("k1", sq)])
        self.assertAlmostEqual(c, 10000.0 / (np.pi * bld.DISTRICT_M ** 2), delta=1e-4)
        self.assertAlmostEqual(bld.district_coverage(lat, lon, [("k1", None)]), c, msg="cached by cell")

    def test_parking_structure_not_a_barn(self):
        g = bld.plan(rect(0, 0, 60, 60), {"class": "parking"}, 0, 39.2, -76.86)
        self.assertGreaterEqual(g.floors, 4)
        self.assertFalse(g.facade.startswith(bld.SIDING), "garage panels, not barn siding")
        c = bld.plan(rect(0, 0, 8, 6), {"class": "parking"}, 0, 39.2, -76.86)
        self.assertEqual(c.floors, 1, "a carport")

    def test_small_house_pitched(self):
        roofs = {bld.plan(rect(x * 50, 0, 10, 8), {"class": "house"}).roof for x in range(20)}
        self.assertEqual(roofs, {"gabled", "hipped"})

    def test_big_box_blank_walls_one_storefront(self):
        s = bld.plan(rect(0, 0, 60, 40), {"class": "retail"}, 0, 38.57, -109.55, town=True)
        self.assertFalse(s.windows)
        self.assertTrue(s.wall.startswith(bld.PANEL))
        rows = bld.doors([(s, 0.0, 0.0)], [(np.array([(-50.0, -10.0), (200.0, -10.0)]), 6.0, "trunk", True)], 0.0, 0.0)
        self.assertEqual(rows, [])
        self.assertEqual(s.front, 0, "the south wall faces the road")
        P, UV, T, M, mats, C = bld.build([(s, 0.0, 0.0)])
        self.assertIn(bld.MATERIALS.index(bld.SHOP), set(M.tolist()))

    def test_big_school_or_hospital_has_windows_not_a_big_box(self):
        # (a 1,500 m2 school or a 3,200 m2 hospital of one or two storeys came out a blank precast box with a store's
        # sign, the same as a retail big box)
        road = [(np.array([(-50.0, -10.0), (9000.0, -10.0)]), 6.0, "primary", True)]
        for cls, w, d in (("school", 60, 25), ("hospital", 80, 40), ("university", 70, 30), ("government", 50, 30)):
            for town in (False, True):
                for k in range(20):
                    s = bld.plan(rect(k * 200, 0, w, d), {"class": cls, "seed_id": f"{cls}{k}"}, 0, 39.3, -76.6,
                                 town=town)
                    self.assertIsNot(s.windows, False, (cls, town, k))
                    self.assertFalse(str(s.wall or "").startswith(bld.PANEL), (cls, town, k))
                    rows = bld.doors([(s, 0.0, 0.0)], road, 0.0, 0.0)
                    self.assertFalse([r for r in rows if str(r[0]).startswith("wallsign")], (cls, town, k))
                    self.assertIsNone(s.sign, (cls, town, k))
        # (a plain building of that size keeps the big box)
        blank = [bld.plan(rect(k * 200, 0, 60, 25), {"class": "", "seed_id": f"b{k}"}, 0, 39.3, -76.6, town=True)
                 for k in range(10)]
        self.assertTrue(all(s.windows is False for s in blank))

    def test_small_institution_not_a_house(self):
        # (a kindergarten, a small school, a mosque or a fire station under 260 m2 got siding, a porch and a driveway)
        road = (np.array([(-50.0, -10.0), (9000.0, -10.0)]), 6.0, "residential", True)
        for cls in ("kindergarten", "school", "mosque", "fire_station", "civic"):
            for k in range(30):
                s = bld.plan(rect(k * 200, 0, 16, 14), {"class": cls, "seed_id": f"{cls}{k}"}, 0, 39.3, -76.6)
                self.assertFalse(s.porch, (cls, k))
                self.assertFalse(str(s.facade or "").startswith(bld.SIDING), (cls, k))
                self.assertIsNone(s.wall, (cls, k))
                drives = []
                bld.doors([(s, 0.0, 0.0)], [road], 0.0, 0.0, drives=drives)
                self.assertEqual(drives, [], (cls, k))
        # (a house of that size still is one)
        houses = [bld.plan(rect(k * 200, 0, 16, 14), {"class": "house", "seed_id": f"h{k}"}, 0, 39.3, -76.6)
                  for k in range(30)]
        self.assertTrue(any(s.porch for s in houses))
        self.assertTrue(any(str(s.facade or "").startswith(bld.SIDING) for s in houses))

    def test_civic_building_no_shopfront(self):
        # (a town hall, OSM building=civic, had shop windows and sign bands as a store's; nor a hospital in a dense
        # core, nor an institution on a main street)
        main = [(np.array([(-50.0, -6.0), (9000.0, -6.0)]), 6.0, "primary", True)]
        for k in range(30):
            c = bld.plan(rect(k * 200, 0, 30, 20), {"class": "civic", "seed_id": f"c{k}"}, 0, 39.3, -76.6)
            self.assertFalse(c.shop, k)
            h = bld.plan(rect(k * 200, 0, 40, 30), {"class": "hospital", "num_floors": 8, "seed_id": f"h{k}"}, 0,
                         40.75, -73.99, dense=True)
            self.assertFalse(h.shop, k)
            for s in (c, h):
                bld.doors([(s, 0.0, 0.0)], main, 0.0, 0.0)
                self.assertFalse(s.shop, k)
                self.assertIsNone(s.sign, k)
        # (a retail building there still has its shopfront)
        self.assertTrue(bld.plan(rect(0, 0, 30, 20), {"class": "retail"}, 0, 39.3, -76.6).shop)

    def test_institution_storeys_by_class(self):
        # (a 3,200 m2 hospital with no height mapped came out two storeys in a city, one in a small town)
        def floors(cls, w, d, town=False, n=40):
            return [bld.plan(rect(k * 300, 0, w, d), {"class": cls, "seed_id": f"{cls}{k}"}, 0, 39.3, -76.6,
                             town=town).floors for k in range(n)]
        city, small = floors("hospital", 80, 40), floors("hospital", 80, 40, town=True)
        self.assertTrue(all(3 <= f <= 6 for f in city), city)
        self.assertGreater(len(set(city)), 2, "hashed per building")
        self.assertTrue(all(2 <= f <= 3 for f in small), small)
        self.assertTrue(all(2 <= f <= 3 for f in floors("school", 60, 25)))
        self.assertTrue(all(1 <= f <= 2 for f in floors("school", 60, 25, town=True)))
        self.assertTrue(all(f == 1 for f in floors("kindergarten", 30, 20, town=True)))
        # (a small footprint: at most two, a huge campus building with no height: the class's range)
        self.assertTrue(all(f <= bld.INSTITUTION_SMALL_FLOORS for f in floors("hospital", 18, 15)))
        self.assertTrue(all(3 <= f <= 6 for f in floors("hospital", 300, 120, n=10)))
        # (a mapped height: storeys of the class's height; mapped floors win)
        s = bld.plan(rect(0, 0, 60, 25), {"class": "school", "height": 12.0}, 0, 39.3, -76.6)
        self.assertEqual(s.floors, 3)
        h = bld.plan(rect(0, 0, 80, 40), {"class": "hospital", "num_floors": 5}, 0, 39.3, -76.6)
        self.assertEqual(h.floors, 5)
        self.assertAlmostEqual(h.floor_h * 5, 5 * bld.HOSPITAL_FLOOR_M + 0.6, places=6)
        self.assertEqual(bld.plan(rect(0, 0, 60, 25), {"class": "school", "height": 12.0, "num_floors": 4}, 0, 39.3,
                                  -76.6).floors, 4)
        # (in a dense core a small one is no row house of up to four storeys; a plain building there is)
        self.assertTrue(all(1 <= bld.plan(rect(k * 300, 0, 15, 15), {"class": "kindergarten", "seed_id": f"d{k}"}, 0,
                                          39.3, -76.6, dense=True).floors <= 2 for k in range(40)))
        self.assertTrue(any(bld.plan(rect(k * 300, 0, 15, 15), {"class": "", "seed_id": f"d{k}"}, 0, 39.3, -76.6,
                                     dense=True).floors > 2 for k in range(40)))
        # (New Zealand's low schools keep their own storeys, a mapped height's too)
        nz = bld.plan(rect(0, 0, 40, 20), {"class": "school", "height": 9.0}, 0, -36.85, 174.76)
        self.assertEqual(nz.floors, 3)
        # (homes, offices and places of worship keep theirs)
        self.assertEqual(bld.plan(rect(0, 0, 60, 25), {"class": "office", "height": 12.0}, 0, 39.3, -76.6).floors, 4)
        self.assertEqual(bld.plan(rect(0, 0, 20, 20), {"class": "mosque", "height": 12.0}, 0, 39.3, -76.6).floors, 4)

    def test_named_kinds(self):
        big = rect(0, 0, 200, 60)
        t = bld.plan(big, {"class": "", "name": "Main Terminal"}, 0, 39.17, -76.67)
        self.assertEqual((t.floors, t.facade), (2, bld.OFFICE))
        g = bld.plan(big, {"class": "", "name": "Hourly Garage"}, 0, 39.17, -76.67)
        self.assertIn(g.floors, (4, 5))
        self.assertLess(g.height, 18.0)
        h = bld.plan(big, {"class": "", "name": "Hangar 4"}, 0, 39.17, -76.67)
        self.assertTrue(h.wall.startswith(bld.METALWALL))
        c = bld.plan(rect(0, 0, 30, 14), {"class": "church"}, 0, 37.36, -118.39)
        self.assertTrue(c.steeple)
        P = bld.build([(c, 0.0, 0.0)])[0]
        self.assertGreater(P[:, 2].max(), 25.0, "a spire over the nave")

    def test_church_towers_by_region(self):
        """Rome's churches: campanili (a tall square tower, a low tiled pyramid) on some, no slate spires; the US's
        and northern Europe's: spires."""
        kinds = set()
        for k in range(40):
            c = bld.plan(rect(37 * k, 11 * k, 30, 14), {"class": "church"}, 0, 41.889, 12.469)
            kinds.add(c.steeple)
            if c.steeple:
                P, _UV, _T, M = bld.build([(c, 0.0, 0.0)])[:4]
                self.assertIn(bld.MATERIALS.index(bld.ROOF_TILES), set(M.tolist()), "a tiled tower roof")
        self.assertIn("campanile", kinds)
        self.assertIn(False, kinds, "some without a tower")
        self.assertNotIn("spire", kinds)
        self.assertEqual(bld.plan(rect(0, 0, 30, 14), {"class": "church"}, 0, 39.28, -76.6).steeple, "spire")

    def test_dense_core_small_buildings_are_row_houses(self):
        s = bld.plan(rect(0, 0, 8, 12), {"class": "house"}, 0, 39.28, -76.59, dense=True)
        self.assertEqual(s.roof, "flat")
        self.assertIsNone(s.wall)

    def test_barn_gabled_metal(self):
        s = bld.plan(rect(0, 0, 30, 15), {"class": "barn"}, 0, 40.0, -76.1)
        self.assertEqual(s.roof, "gabled")
        self.assertTrue(s.roof_mat.startswith(bld.ROOF_METAL))
        self.assertGreater(s.height, 5.0)

    def test_deterministic(self):
        a = bld.plan(rect(3, 7, 12, 9), {"class": ""})
        b = bld.plan(rect(3, 7, 12, 9), {"class": ""})
        self.assertEqual((a.floors, a.roof, a.facade, a.band), (b.floors, b.roof, b.facade, b.band))


class TowerShopTest(unittest.TestCase):
    def test_city_towers_have_a_shop_ground_floor(self):
        # Midtown, 2026-10-14: classless towers had their curtain wall down to the pavement
        t = bld.plan(rect(0, 0, 40, 30), {"class": "", "height": 120.0}, 2, 40.758, -73.985, dense=True)
        self.assertTrue(t.shop)
        low = bld.plan(rect(0, 0, 40, 30), {"class": "", "height": 9.0}, 2, 40.758, -73.985, dense=True)
        self.assertFalse(low.shop, "a low building keeps its own rules")
        suburb = bld.plan(rect(0, 0, 40, 30), {"class": "", "height": 120.0}, 0, 40.758, -73.985)
        self.assertFalse(suburb.shop, "outside a dense core")


class MidriseTest(unittest.TestCase):
    def test_midrises_are_mostly_masonry_towers_glass(self):
        # Midtown's theatre district: 5-15 storey brick and stone, not glass (street photos 2026-10-14)
        mid = [bld.plan(rect(x * 40, 0, 25, 30), {"class": "", "height": 40.0}, 2, 40.76, -73.99, dense=True)
               for x in range(40)]
        glass = sum(1 for sp in mid if sp.facade.startswith(bld.OFFICE))
        self.assertEqual(glass, 0, "unclassed 12-storey buildings: masonry")
        towers = [bld.plan(rect(x * 40, 0, 40, 40), {"class": "", "height": 200.0}, 2, 40.76, -73.99, dense=True)
                  for x in range(20)]
        self.assertTrue(all(sp.facade.startswith(bld.OFFICE) for sp in towers), "60 floors: glass")
        old = [bld.plan(rect(x * 40, 0, 40, 40), {"class": "", "height": 90.0}, 2, 40.76, -73.99, dense=True)
               for x in range(60)]
        share = sum(1 for sp in old if sp.facade.startswith(bld.OFFICE)) / len(old)
        self.assertTrue(0.45 < share < 0.85, f"27 floors: mostly glass, some stone ({share:.2f})")
        tints = {sp.facade for sp in towers}
        self.assertGreaterEqual(len(tints), 4, "towers in several glass colours")


class ParkingDeckTest(unittest.TestCase):
    def deck(self, w, d, gmax=0.0):
        spec = bld.plan(rect(0, 0, w, d), {"class": "parking", "num_floors": 3, "height": 9.0}, 0, 39.28, -76.59)
        return spec, bld.build([(spec, 0.0, gmax)])

    def tops(self, P, T, z, tol=0.05):
        """Triangles lying flat at height z."""
        tri = P[T]
        return tri[(np.abs(tri[:, :, 2] - z) < tol).all(1)]

    def covered(self, tris, x, y):
        for a, b, c in tris[:, :, :2]:
            d = [(b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0]),
                 (c[0] - b[0]) * (y - b[1]) - (c[1] - b[1]) * (x - b[0]),
                 (a[0] - c[0]) * (y - c[1]) - (a[1] - c[1]) * (x - c[0])]
            if min(d) >= -1e-9 or max(d) <= 1e-9:
                return True
        return False

    def test_skin_tower_and_entrance(self):
        # reports #51/#52 (2026-10-17): a brick or precast skin, a stair tower over the roof, a driveway from the road
        spec, (P, UV, T, M, mats, C) = self.deck(60, 40)
        used = {mats[k] for k in np.unique(M)}
        self.assertTrue(used & {bld.BRICK_WALL, bld.CONCRETE}, used)
        self.assertGreater(P[:, 2].max(), 9.0 + bld.STAIR_TOWER_UP - 0.2, "a stair tower over the top deck")
        # a road 8 m south of the garage's south edge (y = 0), running east-west
        road = (np.array([[-50.0, -12.0], [120.0, -12.0]]), 4.0)
        drives = bld.garage_drives([(spec, 0.0, 0.0)], [road], 0.0, 0.0)
        self.assertEqual(len(drives), 1)
        n = np.array(drives[0]["n"])[:, :2]
        self.assertGreater(n[:, 1].max(), 0.0, "into the ground deck")
        self.assertAlmostEqual(n[:, 1].min(), -12.0 + 4.1, places=1, msg="to the road's edge")

    def test_a_big_garage_is_open_decks_with_a_ramp_well(self):
        # the user, 2026-10-14: "garage buildings ... are solid"
        spec, (P, UV, T, M, mats, C) = self.deck(60, 40)
        self.assertTrue(spec.deck)
        zs = [0.03 + k * 3.0 for k in range(4)]
        for z in zs:
            self.assertGreaterEqual(len(self.tops(P, T, z)), 2, f"a deck at {z} m")
        # the longest edge is along x (y = 0): the well is cut from it on the upper decks, the ground deck is whole
        xs, ys = 30.0, bld.DECK_EDGE_M + 1.5 * bld.DECK_LANE_M        # the middle of the second lane
        self.assertTrue(self.covered(self.tops(P, T, zs[0]), xs, ys), "the ground deck under the ramps")
        self.assertFalse(self.covered(self.tops(P, T, zs[1]), xs, ys), "the well open on deck 1")
        self.assertTrue(self.covered(self.tops(P, T, zs[1]), 30.0, 30.0), "deck 1 beyond the well")
        self.assertEqual(bld.collider_boxes([(spec, 0.0, 0.0)], 0, 0), [], "driven into: no keep-out box")

    def test_deck_undersides_face_down(self):
        _, (P, UV, T, M, mats, C) = self.deck(60, 40)
        tri = P[T]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        flat_low = (np.abs(tri[:, :, 2] - (3.03 - bld.DECK_SLAB_M)) < 0.01).all(1)
        self.assertGreater(int(flat_low.sum()), 1, "deck 1 has an underside")
        self.assertTrue(np.all(n[flat_low][:, 2] < 0), "facing down")

    def test_ramps_are_drivable(self):
        _, (P, UV, T, M, mats, C) = self.deck(60, 40)
        tri = P[T]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        up = n[:, 2] / np.maximum(np.linalg.norm(n, axis=1), 1e-9)
        sloped = (up > 0.9) & (up < 0.9999)
        self.assertGreaterEqual(int(sloped.sum()), 6, "three ramps facing up")
        self.assertTrue(np.all(np.sqrt(1 - up[sloped] ** 2) / up[sloped] <= bld.DECK_SLOPE + 1e-6), "not too steep")

    def test_too_short_or_sloped_keeps_the_box(self):
        spec, (P, UV, T, M, mats, C) = self.deck(30, 30)
        self.assertNotEqual(bld.collider_boxes([(spec, 0.0, 0.0)], 0, 0), [], "falls back")
        self.assertFalse(len(self.tops(P, T, 3.03)), "no decks: the closed box")
        spec, (P, UV, T, M, mats, C) = self.deck(60, 40, gmax=4.0)
        self.assertFalse(len(self.tops(P, T, 7.03)), "on a slope: the closed box")


    def test_ramp_along_another_edge_when_the_longest_is_a_thin_leg(self):
        # an L whose longest edge runs along a 6 m leg: the ramp goes along the 50 m side (2026-10-17: 3 of
        # downtown Baltimore's 15 garages were boxes)
        ring = np.array([(0, 0), (80, 0), (80, 6), (20, 6), (20, 50), (0, 50)], np.float64)
        lay = bld._deck_layout(ring, 3.0)
        self.assertIsNotNone(lay)
        self.assertEqual(lay[0], 5)

    def test_mapped_multi_storey_car_park_is_a_garage(self):
        r = rect(0, 0, 60, 40)
        self.assertTrue(bld.plan(r, {"class": "commercial", "garage": True}, 0, 39.28, -76.59).deck)
        self.assertTrue(bld.plan(r, {"class": "garage", "garage": True, "num_floors": 4}, 0, 39.28, -76.59).deck)
        self.assertFalse(bld.plan(r, {"class": "commercial"}, 0, 39.28, -76.59).deck)
        # apartments over a car park podium stay apartments
        self.assertFalse(bld.plan(r, {"class": "apartments", "garage": True}, 0, 39.28, -76.59).deck)
        self.assertTrue(bld._covers_garage(r, [rect(-5, -5, 70, 50)]))
        self.assertTrue(bld._covers_garage(rect(0, 0, 100, 100), [rect(40, 40, 10, 10)]))
        self.assertFalse(bld._covers_garage(r, [rect(200, 0, 60, 40)]))

    def test_split_levels_counted_as_floors_still_make_decks(self):
        spec = bld.plan(rect(0, 0, 60, 40), {"class": "parking", "num_floors": 10, "height": 20.8}, 0, 39.28, -76.59)
        p = bld.deck_plan(spec, 0.0, 0.0)
        self.assertIsNotNone(p)
        self.assertEqual(p[1], 6)


class SplitTest(unittest.TestCase):
    def test_split_under_the_index_limit(self):
        items = [(bld.plan(rect(x * 30, 0, 20, 12), {"class": ""}), 0.0, 0.0) for x in range(30)]
        one = bld.build(items)
        parts = bld.build_parts(items, max_verts=len(one[0]) // 3)
        self.assertGreaterEqual(len(parts), 3)
        self.assertTrue(all(len(p[0]) <= len(one[0]) // 3 for p in parts))
        self.assertEqual(sum(len(p[2]) for p in parts), len(one[2]), "every triangle in exactly one part")
        self.assertEqual(len(bld.build_parts(items)), 1, "a small tile stays one mesh")

    def test_parts_carry_their_lite_mesh(self):
        # a near tile's shape draws the far tiles' lite mesh while it is small on screen (camera LOD)
        items = [(bld.plan(rect(x * 30, 0, 20, 12), {"class": ""}), 0.0, 0.0) for x in range(4)]
        (part,) = bld.build_parts(items, with_lod=True)
        lite = bld.build(items, lite=True)
        self.assertEqual(len(part[6][2]), len(lite[2]))
        with tempfile.TemporaryDirectory() as d:
            bld.write(os.path.join(d, "t.cdae"), part)
            shape = cdae.read(os.path.join(d, "t.cdae"))
            self.assertEqual(shape["names"][1:], [f"detail{int(bld.BLD_LOD_PX)}", "detail2"])
            self.assertEqual(len(shape["meshes"]), 2)

    def test_batched_coarse_shape_matches_individual_meshes(self):
        import shells

        classes = ("house", "commercial", "industrial", "garage", "shed", "apartments", "office", "bridge")
        items = [(bld.plan(rect(i * 30, 0, 20, 12), {"class": cls, "height": 12.3}, lat=35.0, lon=-85.0),
                  -.4, .5) for i, cls in enumerate(classes)]
        for watertight in (False, True):
            with self.subTest(watertight=watertight), mock.patch.object(shells, "ON", watertight):
                expected = bld._concat([bld.build([item], lite=True) for item in items])
                with mock.patch.object(bld, "build", wraps=bld.build) as build:
                    (part,) = bld.build_parts(items, with_lod=True)
                coarse_calls = [call for call in build.call_args_list if call.kwargs.get("lite") is True]
                self.assertEqual(len(coarse_calls), len(items) if watertight else 1)
                for i, (before, after) in enumerate(zip(expected, part[6])):
                    if i == 4:  # material names
                        self.assertEqual(before, after)
                    else:
                        self.assertEqual((before.shape, before.dtype), (after.shape, after.dtype))
                        self.assertEqual(before.tobytes(), after.tobytes())

    def _same_part(self, new, old):
        self.assertEqual(len(new), len(old))
        for i, (a, b) in enumerate(zip(new, old)):
            if i == 4:                                      # (the material list)
                self.assertEqual(a, b)
            elif i == 6 and (a is None or b is None):       # (no coarse mesh)
                self.assertIs(a, b)
            elif i == 6:
                self._same_part(a, b)
            else:
                self.assertEqual((a.shape, a.dtype), (b.shape, b.dtype), i)
                self.assertEqual(a.tobytes(), b.tobytes(), i)

    def test_build_parts_equal_the_old_per_building_coarse_meshes(self):
        # PR #1693 batched coarse (LOD) meshes: the same parts, bytes and dtypes as joining each building's own,
        # with the parts split by the vertex budget too; watertight shells keep the per-building path
        import shells

        for watertight, cases in ((False, 40), (True, 6)):
            for case, items in enumerate(_lod_corpus(cases, seed=1693 + watertight)):
                with self.subTest(watertight=watertight, case=case), mock.patch.object(shells, "ON", watertight):
                    one = bld.build(items)
                    budgets = [bld.MAX_MESH_VERTS] + ([max(1, len(one[0]) // 3)] if one is not None else [])
                    for max_verts in budgets:
                        new = bld.build_parts(items, max_verts=max_verts, with_lod=True)
                        old = _old_build_parts(items, max_verts=max_verts, with_lod=True)
                        self.assertEqual(len(new), len(old))
                        for a, b in zip(new, old):
                            self._same_part(a, b)
                        self.assertEqual(len(bld.build_parts(items, lite=True, max_verts=max_verts)),
                                         len(_old_build_parts(items, lite=True, max_verts=max_verts)))


def _round(x, y, r=15.0, n=48):
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.stack([x + r * np.cos(a), y + r * np.sin(a)], 1)


def _dense_items(count=40, corners=48):
    """Round towers (~2k lite vertices each): 40 of them are past the 16-bit indices in one mesh."""
    return [(bld.plan(_round((i % 8) * 40.0, (i // 8) * 40.0, n=corners), {"class": "", "height": 30, "num_floors": 10}),
             0.0, 0.0) for i in range(count)]


def _shape_meshes(path):
    return [cdae.mesh_arrays(m) for m in cdae.read(path)["meshes"] if m["type"] == 0]


class FarIndexLimitTest(unittest.TestCase):
    """Players' "spiderweb" reports (2026-11-14): long thin triangles from buildings across the scene in dense cities.
    The far building tiles and packs were one mesh of build(items, lite=True): a Manhattan pack 705k vertices, a far
    tile 80k, past the engine's 16-bit indices. Every shape's mesh stays under them (several meshes in one shape)."""

    def check(self, path, items):
        ms = _shape_meshes(path)
        self.assertTrue(all(len(m["verts"]) <= 65535 for m in ms), [len(m["verts"]) for m in ms])
        self.assertGreater(len(ms), 1)
        self.assertTrue(all(int(m["indices"].max()) < len(m["verts"]) for m in ms))
        lite = bld.build(items, lite=True)
        self.assertEqual(sum(len(m["indices"]) // 3 for m in ms), len(lite[2]), "every building drawn")

    def test_far_tile(self):
        items = _dense_items()
        self.assertGreater(len(bld.build(items, lite=True)[0]), 65535)
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(bld, "far_items", return_value=(items, [], (0.0, 0.0, 256.0, 256.0))):
            vfs, n = bld.far_tile(None, 0, 0, None, None, d, "/x", "a")
            self.assertEqual(n, len(items))
            self.check(os.path.join(d, "bldfar_a_0_0.cdae"), items)

    def test_far_geotile_and_pack(self):
        import blockworker
        import geotiles
        items = _dense_items()
        for kind in ("bldfar", "bldpack"):
            z = blockworker.far_geo_zoom(kind)
            tile = geotiles.geobox(*geotiles.tile_of(40.758, -73.985, z), z)
            with tempfile.TemporaryDirectory() as d, \
                    mock.patch.object(blockworker, "_far_cells_ready", return_value=True), \
                    mock.patch.object(blockworker, "_s", mock.Mock(md=None, widths=None, surface=None)), \
                    mock.patch.object(bld, "far_items", return_value=(items, [], tile.box)), \
                    mock.patch.object(bld, "PACK_STYLE", "lite"):      # (the lite mesh: past the 16-bit indices)
                data, shapes, n = blockworker._far_geo_build(kind, tile, 15, d, "/x", None)
                self.assertEqual(n, len(items))
                self.check(os.path.join(d, shapes["shape"]), items)
        self.assertEqual(bld.PACK_STYLE, "sky", "the packs as the skyline's walls by default")

    def test_skyline_meshes_cut_between_buildings(self):
        items = _dense_items(120, corners=200)     # (~1k skyline vertices each)
        meshes = bld._sky_mesh(items)
        self.assertGreater(len(meshes), 1)
        self.assertTrue(all(len(m[0]) <= bld.MAX_MESH_VERTS for m in meshes))
        with tempfile.TemporaryDirectory() as d:
            bld.write(os.path.join(d, "s.cdae"), meshes)
            ms = _shape_meshes(os.path.join(d, "s.cdae"))
        self.assertEqual([len(m["verts"]) for m in ms], [len(m[0]) for m in meshes])
        self.assertEqual(sum(len(m["indices"]) for m in ms), sum(3 * len(m[2]) for m in meshes))
        (one,) = bld._sky_mesh(items[:3])
        self.assertLess(len(one[0]), bld.MAX_MESH_VERTS, "a small skyline stays one mesh")

    def test_watertight_skyline_cut_by_its_closed_vertices(self):
        """BNE_WATERTIGHT: closing adds each building's caps after the cut (Codex review of b2b87e51: 2900 boxes fit
        sky_items' 60000-vertex estimate open, past 65535 closed, and the whole skyline was dropped)."""
        import shells
        items = [(bld.plan(rect((i % 60) * 25.0, (i // 60) * 25.0, 12, 10), {"class": "", "height": 12}), 0.0, 0.0)
                 for i in range(2900)]
        (opened,) = bld._sky_mesh(items)
        self.assertLessEqual(len(opened[0]), bld.MAX_MESH_VERTS)
        with mock.patch.object(shells, "ON", True):
            meshes = bld._sky_mesh(items)
            self.assertIsNotNone(meshes)
            self.assertGreater(sum(len(m[0]) for m in meshes), 65535, "(the case: past the indices once closed)")
            self.assertTrue(all(len(m[0]) <= 65535 for m in meshes), [len(m[0]) for m in meshes])
            self.assertEqual(sum(len(m[2]) for m in meshes), len(shells.close(
                *[np.asarray(a) for a in (opened[0], opened[2], opened[3])], (opened[1], opened[5]), skirt=False)[1]))

    def test_watertight_far_tile(self):
        """build_parts counts each building closed (build closes it) before its cut: the far tile under the indices."""
        import shells
        items = _dense_items()
        with mock.patch.object(shells, "ON", True), tempfile.TemporaryDirectory() as d, \
                mock.patch.object(bld, "far_items", return_value=(items, [], (0.0, 0.0, 256.0, 256.0))):
            bld.far_tile(None, 0, 0, None, None, d, "/x", "a")
            self.check(os.path.join(d, "bldfar_a_0_0.cdae"), items)

    def test_building_larger_than_group_budget_kept(self):
        items = _dense_items(3)
        with mock.patch.object(bld, "VERTS_MAX", 3):
            parts = bld.build_parts(items, lite=True, max_verts=3)
        self.assertEqual(len(parts), len(items))
        self.assertEqual(sum(len(m[2]) for m in parts), len(bld.build(items, lite=True)[2]))


class PackStyleTest(unittest.TestCase):
    """BNE_FARPACK_STYLE (2026-11-14): the far packs as the skyline's walls with day windows; the engine's shape load
    grows with the vertices (Midtown's pack 728k lite: 86.5 ms on Windows DX11, 35k sky: 6.4 ms)."""

    def items(self):
        tall = [(bld.plan(rect((i % 6) * 40.0, (i // 6) * 40.0, 24, 18), {"class": "office", "height": 120,
                                                                         "num_floors": 30}), 0.0, 0.0)
                for i in range(12)]
        low = [(bld.plan(rect(300.0 + i * 12.0, 0.0, 10, 8), {"class": "house", "height": 7, "num_floors": 2}),
                0.0, 0.0) for i in range(6)]
        return tall + low

    def verts(self, meshes):
        return sum(len(m[0]) for m in meshes)

    def test_lite_is_build_parts(self):
        items = self.items()
        a, b = bld.pack_meshes(items, "lite"), bld.build_parts(items, lite=True)
        self.assertEqual(len(a), len(b))
        for x, y in zip(a, b):
            np.testing.assert_array_equal(x[0], y[0])

    def test_sky_fewer_vertices_day_windows(self):
        items = self.items()
        floors = [int(s.floors or 0) for s, _a, _b in items]
        lite = self.verts(bld.pack_meshes(items, "lite"))
        sky = bld.pack_meshes(items, "sky")
        self.assertLess(self.verts(sky), lite / 3)
        day = bld.MATERIALS.index(bld.SKY_WALL_DAY)
        self.assertTrue(any((np.asarray(m[3]) == day).any() for m in sky), "walls in the day-window material")
        self.assertEqual([int(s.floors or 0) for s, _a, _b in items], floors, "the items' specs not changed")
        tall = bld.pack_meshes(items, "tall")
        self.assertLessEqual(self.verts(sky), self.verts(tall))     # (sloped houses lite in both)
        self.assertLess(self.verts(tall), lite)

    def test_a_mapped_dome_keeps_its_dome_and_height(self):
        """A domed building in a sky pack keeps the lite mesh: its dome and its whole height (the skyline's simplify
        flattens the roof, and plan() took the dome's rise off the height: 40 m came out 20 m, Codex 2026-11-14)."""
        dome = [(bld.plan(rect(0.0, 0.0, 40, 40), {"class": "civic", "height": 40, "roof_shape": "dome",
                                                   "roof_height": 20}), 0.0, 0.0)]
        top = lambda meshes: max(float(np.asarray(m[0])[:, 2].max()) for m in meshes)
        lite, sky = bld.pack_meshes(dome, "lite"), bld.pack_meshes(dome, "sky")
        self.assertAlmostEqual(top(sky), top(lite), places=3)
        self.assertGreater(top(sky), 39.0)

    def test_sky_top_matches_lite_for_every_roof(self):
        """Only flat roofs without a steeple take the sky style: every sloped, domed or steepled building keeps the
        lite mesh, so its top is the same in both (the review rounds' cases, 2026-11-14)."""
        top = lambda meshes: max(float(np.asarray(m[0])[:, 2].max()) for m in meshes)
        L = np.array([(0, 0), (20, 0), (20, 6), (6, 6), (6, 20), (0, 20)], float)
        cases = [
            (rect(0.0, 0.0, 40, 40), {"class": "civic", "height": 40, "roof_shape": "gabled", "roof_height": 20}),
            (rect(0.0, 0.0, 40, 40), {"class": "civic", "height": 40, "roof_shape": "hipped", "roof_height": 20}),
            (L, {"class": "house", "height": 20, "roof_shape": "hipped"}),
            (rect(0.0, 0.0, 20, 10), {"class": "house", "height": 20, "roof_shape": "gabled",
                                      "roof_orientation": "across"}),
            (rect(0.0, 0.0, 20, 10), {"class": "house", "height": 80, "roof_shape": "gabled", "roof_height": 20}),
            (rect(0.0, 0.0, 20, 10), {"class": "house", "height": 80, "roof_shape": "mansard", "roof_height": 20}),
            (rect(0.0, 0.0, 20, 10), {"class": "house", "height": 80, "roof_shape": "round", "roof_height": 20}),
            (L, {"class": "house", "height": 40, "roof_shape": "pyramidal", "roof_height": 10}),
            (np.array([(0, 0), (10, 0), (10, 8), (0, 8)], float), {"class": "greenhouse", "height": 4,
                                                                    "roof_shape": "gabled"}),
            (rect(0.0, 0.0, 30, 15), {"class": "church", "height": 18}),
            (rect(0.0, 0.0, 30, 20), {"class": "house", "height": 15, "roof_shape": "skillion", "roof_height": 7,
                                      "roof_direction": 45}),
            (rect(0.0, 0.0, 40, 30), {"class": "office", "height": 60}),          # (flat: sky, the same top)
        ]
        for ring, attrs in cases:
            b = [(bld.plan(ring, attrs), 0.0, 0.0)]
            self.assertAlmostEqual(top(bld.pack_meshes(b, "sky")), top(bld.pack_meshes(b, "lite")), delta=0.05,
                                   msg=str(attrs))

    def test_revisit_key_lite_unchanged(self):
        import blockworker
        import geotiles
        import revisit
        seen = []
        with mock.patch.object(revisit, "load", side_effect=lambda _c, kind, k: seen.append((kind, k)) or None), \
                mock.patch.object(blockworker, "_far_geo_build", return_value=None), \
                mock.patch.object(blockworker, "_s", mock.Mock(cache_dir="/nonexistent", md=None, airports=None)), \
                mock.patch.object(blockworker, "_md_versions", return_value="v"), \
                mock.patch.object(blockworker, "_nyc_key", return_value=None):
            gx, gy = geotiles.tile_of(40.758, -73.985, geotiles.SKY_Z)
            for style in ("lite", "sky", "tall"):
                with mock.patch.object(bld, "PACK_STYLE", style):
                    blockworker.far_geo("bldpack", gx, gy, 15, "/tmp/x", "/x")
                    blockworker.far_geo("bldfar", gx * 4, gy * 4, 15, "/tmp/x", "/x")
        packs = [k for kind, k in seen if kind == "bldpack"]
        fars = [k for kind, k in seen if kind == "bldfar"]
        self.assertEqual(len(set(packs)), 3, "a pack's key changes with the style")
        self.assertEqual(len(set(fars)), 1, "the far tiles' keys do not")
        with mock.patch.object(bld, "PACK_STYLE", "lite"):
            self.assertEqual(packs[0], revisit.key("bldpack", "g", geotiles.key(gx, gy, geotiles.SKY_Z), 15, "v", None,
                                                   None), "the lite key as before")


class MeshTest(unittest.TestCase):
    def check_outward(self, ring, attrs):
        spec = bld.plan(ring, attrs)
        import shells
        with unittest.mock.patch.object(shells, "ON", True):       # (BNE_WATERTIGHT on: a closed solid)
            P, UV, T, M, mats, C = bld.build([(spec, 0.0, 0.0)])
        self.assertEqual(shells.open_loops(P, T), [], "a closed solid")
        self.assertAlmostEqual(P[:, 2].min(), -bld.SKIRT_M)      # its bottom closed at the skirt's foot
        close = shells.close        # the faces as drawn before closing (the closing's own caps face the backs)
        shells.close = lambda P, T, TM=None, per_vertex=(), **k: (P, T, TM, list(per_vertex))
        try:
            P, UV, T, M, mats, C = bld.build([(spec, 0.0, 0.0)])
        finally:
            shells.close = close
        c = np.append(ring.mean(0), spec.height / 2)
        n = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
        mid = P[T].mean(1)
        good = ((mid - c) * n).sum(1) > 0
        nz = n[:, 2] / np.maximum(np.linalg.norm(n, axis=1), 1e-12)
        good |= (nz < -0.99) & (mid[:, 2] > spec.height - 1.0)     # a cornice's underside faces down
        good |= mid[:, 2] > spec.height + bld.CORNICE_UP_M + 0.01   # roof boxes: their own outsides
        lip = (mid[:, 2] > spec.height) & (mid[:, 2] < spec.height + bld.CORNICE_UP_M + 0.01) & (np.abs(nz) < 0.01)
        good |= lip                                                   # the cornice lip's inner face, above the roof
        self.assertTrue(good.all(), f"{(~good).sum()} of {len(T)} triangles face in ({spec.roof})")
        self.assertLess(M.max(), len(mats))
        return spec, P

    def test_flat_box(self):
        spec, P = self.check_outward(rect(0, 0, 30, 20), {"class": "retail", "height": 9.0})
        self.assertAlmostEqual(P[:, 2][P[:, 2] < 9.5].max(), 9.0 + bld.CORNICE_UP_M)
        self.assertGreater(P[:, 2].max(), 10.0, "boxes on a 600 m2 flat roof")
        # the walls reach SKIRT_M under the ground (hidden; fills the gap where the far field's coarse ground runs lower)
        self.assertAlmostEqual(P[:, 2].min(), -bld.SKIRT_M)
        self.assertAlmostEqual(bld.build([(spec, 0.0, 0.0)], lite=True)[0][:, 2].min(), -bld.SKIRT_LITE_M)

    def test_gabled_and_hipped(self):
        for shape in ("gabled", "hipped"):
            spec, P = self.check_outward(rect(0, 0, 12, 8), {"class": "house", "roof_shape": shape})
            self.assertEqual(spec.roof, shape)
            self.assertGreater(P[:, 2].max(), spec.height + 1.5, "a ridge above the eaves")


    # domes from the map's roof:shape (#593's thread: landmarks from the map data, not hand-made); a gable before
    @staticmethod
    def circle(r, n=24):
        a = np.linspace(0.0, 2 * math.pi, n, endpoint=False)
        return np.column_stack((r * np.cos(a), r * np.sin(a)))

    def test_a_mapped_dome_is_a_dome(self):
        ring = self.circle(10.0)
        spec, P = self.check_outward(ring, {"class": "church", "height": 30.0, "roof_shape": "dome",
                                            "roof_height": 9.0})
        self.assertEqual(spec.roof, "dome")
        self.assertAlmostEqual(spec.height, 21.0, delta=0.01)            # the drum: the mapped height less the roof's
        self.assertAlmostEqual(P[:, 2].max(), 30.0, delta=0.05)          # its top where the map puts it
        top = P[P[:, 2] > spec.height + 0.01]
        r = np.hypot(top[:, 0], top[:, 1])
        self.assertLessEqual(r.max(), 10.0 + 0.01)                       # never wider than its drum
        # a sphere's quarter: at half the rise its radius is ~cos(asin(0.5)) of the drum's
        mid = top[np.abs(top[:, 2] - (spec.height + 4.5)) < 1.2]
        self.assertTrue(len(mid))
        far = bld.build([(spec, 0.0, 0.0)], lite=True)[0]
        self.assertAlmostEqual(far[:, 2].max(), 30.0, delta=0.05)        # far away the same dome

    def test_an_onion_dome_bulges_and_comes_to_a_point(self):
        ring = self.circle(4.0)
        spec, P = self.check_outward(ring, {"class": "church", "height": 20.0, "roof_shape": "onion"})
        self.assertEqual(spec.roof, "onion")
        rise = 20.0 - spec.height
        self.assertAlmostEqual(rise, bld.DOME_RISE["onion"] * 4.0, delta=0.4)   # no roof:height: 1.6 x its radius
        top = P[P[:, 2] > spec.height + 0.01]
        self.assertGreater(np.hypot(top[:, 0], top[:, 1]).max(), 4.0 * 1.1)     # the bulge over the drum
        self.assertAlmostEqual(P[:, 2].max(), 20.0, delta=0.05)

    def test_a_dome_in_the_skyline(self):
        spec = bld.plan(self.circle(12.0), {"class": "church", "height": 40.0, "roof_shape": "dome"})
        (P, *_), = bld._sky_mesh([(spec, 0.0, 0.0)])
        self.assertAlmostEqual(P[:, 2].max(), 40.0, delta=0.05)

    def test_a_round_roof_is_a_barrel_not_a_dome(self):
        spec = bld.plan(rect(0, 0, 12, 8), {"class": "house", "roof_shape": "round"})
        self.assertEqual(spec.roof, "round")            # (OSM's round: a barrel vault along the ridge, RoundRoofTest)
        self.assertNotIn(spec.roof, bld.DOME_ROOFS)


class NightWindowsTest(unittest.TestCase):
    """Each lit window its own brightness at night (the user 2026-11-08; S-moreo's PR #916 reworked): a floor of a
    window sheet's band starts at a hashed cell of it, near tiles in runs; one material per sheet; far tiles' quads as
    many as before; the same every build."""

    class _Mats(dict):
        def __missing__(self, k):
            return bld._Looks(1.0)[k]

    def _wall(self, w=30.0, lite=False, **kw):
        ring = rect(0, 0, w, 14)
        args = dict(ring=ring, floors=6, floor_h=3.0, roof="flat", facade="bne_bld_fac_white", band=bld.BAND_BRICK,
                    shop=False, plain=False, wall=None, door=(0, 10.0), windows=None, front=0, seed=0.37)
        args.update(kw)
        m = bld.Mesh()
        bld._walls(m, bld.Spec(**args), ring, 0.0, args["floors"] * 3.0, self._Mats(), lite=lite)
        return m

    def _plain(self, w, lite, band, facade="bne_bld_fac_white", floors=6, shop=False):
        """The kernel's quads without the cells (the walls as they were)."""
        P, UV, mid = bld.fast._ef.building_walls(
            rect(0, 0, w, 14), 0.0, floors * 3.0, False, False, band[0], band[1], [], floors, 3.0, shop, 0, 10.0,
            True, 0.37, False, 0, lite, bld._WALL_CONSTS, [], [])
        return np.array(P).reshape(-1, 4, 3), np.array(UV).reshape(-1, 8), list(mid)

    def test_shop_front_on_street_walls_only(self):
        """A shop's ground floor is a shopfront on the walls facing a street (spec.street: doors()), its other walls
        drawn as its upper floors; no street known: every wall, as before."""
        shop = bld.MATERIALS.index(bld.SHOP)

        def shop_tris(street):
            m = self._wall(shop=True, street=street, door=None)
            M = np.asarray(m.M)
            P = np.asarray(m.P, np.float64).reshape(-1, 3)
            T = np.asarray(m.T).reshape(-1, 3)
            return P[T[M == shop]].reshape(-1, 3)
        every = shop_tris(None)
        front = shop_tris((0,))
        self.assertGreater(len(every), len(front))
        self.assertGreater(len(front), 0)
        e0 = rect(0, 0, 30.0, 14)[:2]                   # (edge 0 of the ring)
        d = e0[1] - e0[0]
        n = np.array([-d[1], d[0]]) / np.hypot(*d)
        self.assertLess(float(np.abs((front[:, :2] - e0[0]) @ n).max()), 1e-6, "shopfronts only on edge 0")

    @staticmethod
    def _area(P):
        q = np.asarray(P).reshape(-1, 4, 3)
        return float(np.linalg.norm(np.cross(q[:, 1] - q[:, 0], q[:, 3] - q[:, 0]), axis=1).sum())

    def _floors(self, m, band):
        """{(wall, floor): [u0 of each quad of the band]} of the walls' sheet quads of whole bays (not the door's plain
        strip), wall: its direction (the rect's four)."""
        P = np.array(m.P).reshape(-1, 4, 3)
        uv = np.array(m.UV).reshape(-1, 8)
        v1 = 1.0 - band[0] / bld.BANDS - 1.5 / 1024
        out = {}
        for q, u in zip(P, uv):
            span = (u[2] - u[0]) * band[1]
            if abs(u[5] - v1) < 1e-6 and abs(u[1] - (v1 - 1.0 / bld.BANDS + 3.0 / 1024)) < 1e-6 \
                    and abs(span - round(span)) < 1e-6:
                d = q[1, :2] - q[0, :2]
                out.setdefault((tuple(np.sign(np.round(d, 3)).tolist()), round(float(q[0, 2]) / 3.0)),
                               []).append(float(u[0]))
        return out

    def test_one_material_per_sheet(self):
        """The window sheets stay one material each (#916's three per sheet cost 9 % of the frame rate)."""
        for kw in ({}, dict(facade=f"{bld.OFFICE}|1", band=bld.BAND_OFFICE, floors=20, shop=True)):
            for lite in (False, True):
                names = {bld.MATERIALS[i] for i in self._wall(lite=lite, **kw).M}
                self.assertLessEqual(names, {bld.FACADE, bld.OFFICE, bld.SHOP, bld.LOBBY}, names)
        self.assertFalse([n for n in bld.MATERIALS if n.endswith(("_b", "_c")) and n.startswith("bne_bld_")])

    def test_floors_start_apart(self):
        """A wall's floors start at cells of their band hashed apart, whole bays (every floor began at the band's
        first: a lit window lit from street to roof)."""
        for kw, band in (({}, bld.BAND_BRICK), (dict(facade=f"{bld.OFFICE}|1", band=bld.BAND_OFFICE, floors=20),
                                                  bld.BAND_OFFICE)):
            for lite in (False, True):
                fl = self._floors(self._wall(lite=lite, **kw), band)
                first = [us[0] for (d, _), us in sorted(fl.items()) if d == (1.0, 0.0)]
                self.assertGreater(len(set(first)), 2, first)
                for us in fl.values():
                    for u in us:
                        self.assertAlmostEqual(u * band[1], round(u * band[1]), 6)
            self.assertEqual(self._wall(**kw).UV, self._wall(**kw).UV)

    def test_same_cells_in_every_frame_and_tile(self):
        """A building's cells hashed from its seed, wall, floor and bay: the same in another tile's frame (a near and a
        far tile's), and a far tile's floor starting where the near tile's does (no lit windows jumping as a
        building's tile changes)."""
        band, facade = bld.BAND_OFFICE, f"{bld.OFFICE}|1"
        ring = rect(0, 0, 61.0, 14)

        def build(r, lite):
            m = bld.Mesh()
            bld._walls(m, bld.Spec(ring=r, floors=8, floor_h=3.0, roof="flat", facade=facade, band=band, shop=False,
                                   plain=False, wall=None, door=None, windows=None, front=0, seed=0.61),
                       r, 0.0, 24.0, self._Mats(), lite=lite)
            return m
        self.assertEqual(build(ring, False).UV, build(ring + (1234.5, -678.25), False).UV)
        near, far = self._floors(build(ring, False), band), self._floors(build(ring, True), band)
        self.assertEqual(near.keys(), far.keys())
        self.assertTrue(all(near[k][0] == far[k][0] for k in near), (near, far))

    def test_tall_band_as_it_was(self):
        """The plaster sheet's tall band (bays of uneven width) left starting at its first cell."""
        m = self._wall(band=bld.BAND_TALL)
        _, UV0, _ = self._plain(30.0, False, bld.BAND_TALL)
        self.assertTrue(np.allclose(np.array(m.UV).reshape(-1, 8), UV0))

    def test_far_tiles_as_many_quads(self):
        """Far tiles (lite) keep a floor one quad: the same quads, the same corners, only their cells."""
        for w in (30.0, 61.0):
            for band, facade in ((bld.BAND_BRICK, "bne_bld_fac_white"), (bld.BAND_OFFICE, f"{bld.OFFICE}|1")):
                m = self._wall(w=w, lite=True, band=band, facade=facade)
                P0, _, mid0 = self._plain(w, True, band)
                self.assertEqual(len(m.M), 2 * len(mid0))
                self.assertTrue(np.allclose(np.array(m.P).reshape(-1, 4, 3), P0))

    def test_runs_keep_the_wall(self):
        """Near tiles: a floor wider than two band lengths cut into runs that cover it exactly, at the sheet's scale,
        a run no longer than two band lengths; a narrow wall's floors not cut."""
        band = bld.BAND_BRICK
        m = self._wall(w=61.0, band=band)
        P0, _, mid0 = self._plain(61.0, False, band)
        self.assertGreater(len(m.M), 2 * len(mid0))
        self.assertAlmostEqual(self._area(m.P), self._area(P0), 6)
        q, uv = np.array(m.P).reshape(-1, 4, 3), np.array(m.UV).reshape(-1, 8)
        sel = (np.abs(uv[:, 5] - (1.0 - band[0] / bld.BANDS - 1.5 / 1024)) < 1e-6) & (uv[:, 2] - uv[:, 0] > 1e-6)
        m_per_u = np.linalg.norm(q[sel, 1, :2] - q[sel, 0, :2], axis=1) / (uv[sel, 2] - uv[sel, 0])
        self.assertTrue(np.all(np.abs(m_per_u / bld.TILE_PX_M - 1.0) < 0.15), m_per_u)
        bays = np.round((uv[sel, 2] - uv[sel, 0]) * band[1]).astype(int)
        self.assertGreater(len(set(bays.tolist())), 1)
        narrow = self._wall(w=20.0, band=band)
        self.assertEqual(len(narrow.M), 2 * len(self._plain(20.0, False, band)[2]))

    def test_shopfront_bays_apart(self):
        """A shopfront's bays (two a sheet) each a hashed one: some bays bright, some dim (SHOP_LEVELS)."""
        m = self._wall(w=61.0, facade=f"{bld.OFFICE}|1", band=bld.BAND_OFFICE, floors=8, shop=True, cls="retail")
        fl = self._floors(m, bld.BAND_SHOP)
        self.assertTrue(any(len(us) > 1 for us in fl.values()), fl)

    def test_office_tower_lobby(self):
        """An office tower's street floor is the corporate lobby sheet's lower half (LOBBY_BAND), whole repeats; a
        retail one keeps its shopfront."""
        lobby, shop = bld.MATERIALS.index(bld.LOBBY), bld.MATERIALS.index(bld.SHOP)
        m = self._wall(w=34.0, facade=f"{bld.OFFICE}|1", band=bld.BAND_OFFICE, floors=12, shop=True)
        M = np.asarray(m.M)
        self.assertIn(lobby, M)
        self.assertNotIn(shop, M)
        uv = np.asarray(m.UV).reshape(-1, 8)
        q = np.asarray(m.M)[::2] == lobby
        self.assertTrue(np.all((uv[q][:, 1::2] >= bld.LOBBY_BAND[0] - 1e-9) & (uv[q][:, 1::2] <= bld.LOBBY_BAND[1] + 1e-9)))
        r = self._wall(w=34.0, facade=f"{bld.OFFICE}|1", band=bld.BAND_OFFICE, floors=12, shop=True, cls="retail")
        self.assertIn(shop, np.asarray(r.M))

    def test_laid_over_windows_take_the_sash_cells(self):
        m = self._wall(floors=2, roof="gable", band=(2, 1), plain=True, wall="siding", door=(0, 0.5))
        uv = np.array(m.UV).reshape(-1, 8)
        win = uv[np.isclose(uv[:, 1], bld.WIN_UV[2]) & np.isclose(uv[:, 5], bld.WIN_UV[3])]
        self.assertGreater(len(win), 6)
        cells = {(round(a, 6), round(b, 6)) for a, b in bld.WIN_CELLS}
        got = {(round(a, 6), round(b, 6)) for a, b in win[:, [0, 2]].tolist()}
        self.assertTrue(got <= cells and len(got) > 1, got)

    def test_skyline_buildings_start_apart(self):
        ring = rect(0, 0, 40, 30)
        starts = set()
        for seed in (0.1, 0.2, 0.3, 0.4, 0.5):
            sp = bld.Spec(ring=ring, floors=10, floor_h=3.0, roof="flat", facade="bne_bld_fac_white", cls="office",
                          seed=seed, min_h=0.0, height=30.0, windows=None, roof_mat=None)
            UV = np.asarray(bld._sky_mesh([(sp, 0.0, 0.0)])[0][1])
            starts.add((round(float(UV[0, 0]), 6), round(float(UV[0, 1] % 1.0), 6)))
            self.assertAlmostEqual(UV[0, 0] * bld.SKY_WIN_BAYS, round(UV[0, 0] * bld.SKY_WIN_BAYS), 6)
        self.assertGreater(len(starts), 3)


class DoorTest(unittest.TestCase):
    def test_door_faces_the_road(self):
        spec = bld.plan(rect(0, 0, 10, 8), {"class": "house"})
        road = (np.array([(-50.0, -6.0), (50.0, -6.0)]), 4.0)        # south of the house
        rows = bld.doors([(spec, 0.0, 0.0)], [road], 0.0, 0.0)
        self.assertEqual(len(rows), 1)
        g, x, y, z, yaw, sc, h, r = rows[0]
        self.assertEqual(g, "door")
        self.assertAlmostEqual(y, -bld.DOOR_OUT_M, places=2)            # on the south wall (its panel just out of it)
        self.assertAlmostEqual(yaw, 0.0)                               # the wall runs +x

    def test_no_door_under_a_building_off_the_ground(self):
        # a building over the street (OSM min_level 1, a passage's part over its way): its door stood alone in the road
        # under it (London's Sherwood Street, 2026-11-12)
        spec = bld.plan(rect(0, 0, 10, 8), {"class": "house"})
        spec.min_h = 4.5
        road = (np.array([(-50.0, -6.0), (50.0, -6.0)]), 4.0)
        self.assertEqual(bld.doors([(spec, 0.0, 0.0)], [road], 0.0, 0.0), [])
        self.assertIsNone(spec.door)

    def test_main_street_shopfronts(self):
        shops = signed = 0
        for k in range(20):
            spec = bld.plan(rect(k * 30, 0, 10, 14), {"class": ""}, 2, 39.4, -77.4)
            street = (np.array([(-50.0, -7.0), (900.0, -7.0)]), 6.0, "tertiary", True)
            rows = bld.doors([(spec, 0.0, 0.0)], [street], 0.0, 0.0)
            if spec.shop:
                shops += 1
                self.assertEqual(rows, [], "a shopfront, no house door")
                if not spec.plain:
                    self.assertEqual(spec.sign, 0, "the sign band over the street (south) wall")
                    m = bld.Mesh()
                    bld._signs(m, spec, spec.ring, 4.2, bld._Looks(spec.seed))
                    if m.n:                     # a few shops have none (hashed)
                        signed += 1
                        ys = m.arrays()[0][:, 1]
                        self.assertTrue((ys < 0.01).all() and (ys > -bld.SIGN_OUT - 0.01).all(),
                                        "boxes just out from the south wall")
        self.assertGreater(shops, 8)
        self.assertGreater(signed, shops // 2)

    def test_driveway_to_the_road(self):
        for k in range(40):                                  # a house with a siding wall (hashed)
            spec = bld.plan(rect(k * 40, 20, 12, 9), {"class": "house"}, 0, 39.2, -76.9)
            if spec.wall:
                break
        self.assertIsNotNone(spec.wall)
        drives = []
        bld.doors([(spec, 0.0, 0.0)], [(np.array([(-50.0, 6.0), (2000.0, 6.0)]), 4.0, "residential", True)], 0.0, 0.0,
                  drives)
        self.assertEqual(len(drives), 1)
        n = np.array(drives[0]["n"])
        self.assertAlmostEqual(n[0, 1], 19.8, delta=0.3, msg="from the front wall")
        self.assertAlmostEqual(n[-1, 1], 10.1, delta=0.3, msg="to the road's edge")

    def test_porches_on_the_front_of_some_houses(self):
        with_porch = 0
        for k in range(40):
            spec = bld.plan(rect(k * 40, 0, 10, 8), {"class": "house"}, 0, 39.4, -77.4)
            bld.doors([(spec, 0.0, 0.0)], [(np.array([(-50.0, -8.0), (2000.0, -8.0)]), 4.0, "residential", True)], 0.0, 0.0)
            if not spec.porch or not spec.door:
                continue
            with_porch += 1
            m = bld.Mesh()
            bld._porch(m, spec, 1.0, bld._Looks(spec.seed))
            P = m.arrays()[0]
            self.assertTrue(m.n > 0)
            self.assertAlmostEqual(P[:, 1].min(), -(bld.PORCH_DEPTH_M + 0.2), delta=0.01, msg="out in front of the south wall")
            self.assertGreaterEqual(P[:, 1].max(), -0.01)
            self.assertAlmostEqual(P[:, 2].max(), 1.0 + bld.PORCH_DECK_M + bld.PORCH_H_M + 0.18, places=3)
        self.assertTrue(10 < with_porch < 35, with_porch)

    def test_front_fence_with_a_gate(self):
        a, d = np.array([0.0, 20.0]), np.array([1.0, 0.0])         # a 12 m house front 20 m from a road at y = 0
        rows = bld._front_fence(type("S", (), {"seed": 0.3})(), a, d, 12.0, 0.5, np.array([-100.0, 0.0]),
                                np.array([300.0, 0.0]), 300.0 ** 2, 4.0, 1.5, False)
        self.assertTrue(rows)
        for g, x, y, z, yaw, sc, h, r in rows:
            self.assertEqual(g, bld.G_FENCE)
            self.assertAlmostEqual(y, 4.0 + bld.FENCE_BACK_M, places=2)
            self.assertEqual(yaw, 0.0)
            self.assertGreater(abs(x - 6.0), bld.FENCE_SEG_M / 2, "a gap in front of the door")
        self.assertEqual(bld._front_fence(type("S", (), {"seed": 0.3})(), np.array([0.0, 8.0]), d, 12.0, 0.5,
                                          np.array([-100.0, 0.0]), np.array([300.0, 0.0]), 300.0 ** 2, 4.0, 1.5,
                                          False), [], "no fence without a front yard")

    def test_front_fence_keeps_off_other_roads(self):
        """A corner house: its fence along the front road stops short of the side street (GitHub #105)."""
        a, d = np.array([0.0, 20.0]), np.array([1.0, 0.0])
        args = (type("S", (), {"seed": 0.3})(), a, d, 12.0, 0.5, np.array([-100.0, 0.0]), np.array([300.0, 0.0]),
                300.0 ** 2, 4.0, 1.5, False)
        front = (np.array([[-100.0, 0.0]]), np.array([[300.0, 0.0]]), np.array([4.0]))
        side = (np.array([[-100.0, 0.0], [-4.0, -50.0]]), np.array([[300.0, 0.0], [-4.0, 50.0]]), np.array([4.0, 4.0]))
        alone = bld._front_fence(*args, front)
        self.assertEqual(alone, bld._front_fence(*args), "its own road: as before")
        cut = bld._front_fence(*args, side)
        self.assertLess(len(cut), len(alone))
        for row in cut:
            self.assertGreater(row[1] - bld.FENCE_SEG_M / 2, -4.0 + 4.0 + bld.FENCE_CLEAR_M - 1e-9)

    def test_company_sign_on_a_warehouse_front(self):
        seen = 0
        for k in range(30):
            spec = bld.plan(rect(k * 200, 0, 60, 40), {"class": "industrial"}, 0, 39.4, -77.4)
            if spec.windows is not False:
                continue
            rows = bld.doors([(spec, 0.0, 0.0)], [(np.array([(-50.0, -10.0), (9000.0, -10.0)]), 6.0, "primary", True)],
                             0.0, 0.0)
            for g, x, y, z, yaw, sc, h, r in rows:
                if g.startswith("wallsign"):
                    seen += 1
                    self.assertAlmostEqual(y, -0.35, places=2, msg="on the south (street) wall")
                    self.assertLess(z + h / 2, spec.height + 0.01)
        self.assertGreater(seen, 3)

    def test_no_door_without_a_road(self):
        spec = bld.plan(rect(0, 0, 10, 8), {"class": "house"})
        self.assertEqual(bld.doors([(spec, 0.0, 0.0)], [(np.array([(500.0, 0), (600.0, 0)]), 4.0)], 0, 0), [])


class Feats:
    def __init__(self, ids, rings, **attrs):
        self.ids = np.array(ids, object)
        self.kind = np.full(len(ids), 3, np.uint8)
        self.rings = rings
        self.attrs = {k: np.array(v, object if isinstance(v[0], str) else np.float64) for k, v in attrs.items()}

    def parts(self, i):
        return [[np.asarray(self.rings[i], np.float64)]]


class PartsTest(unittest.TestCase):
    def test_tower_on_podium(self):
        import geodesy
        f = geodesy.EnuFrame(39.28, -76.59)

        def ll(x, y, w, d):
            e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
            la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
            return np.stack([lo, la], 1)
        b = Feats(["B"], [ll(10, 10, 40, 40)], **{"class": ["commercial"], "height": [90.0],
                                                   "has_parts": [1.0], "min_height": [np.nan]})
        parts = Feats(["p1", "p2", "p3"], [ll(10, 10, 40, 40), ll(20, 20, 20, 20), ll(10, 10, 40, 8)],
                      building_id=["B", "B", "B"], height=[15.0, np.nan, 30.0], min_height=[np.nan, np.nan, 20.0],
                      num_floors=[np.nan, np.nan, np.nan], min_floor=[np.nan, np.nan, np.nan])
        items = bld.tile_buildings(f, 0, 0, 256, 256, [b], lambda la, lo: np.zeros(np.shape(la)), part_layers=[parts])
        self.assertEqual(len(items), 3, "the parts, not the footprint")
        tops = sorted(round(s.height + s.min_h) for s, _, _ in items)
        self.assertEqual(tops, [15, 30, 90], "the podium, a floating part, the tower at the building's height")
        self.assertEqual(len({s.seed for s, _, _ in items}), 1, "one look")
        P = bld.build(items)[0]
        self.assertAlmostEqual(P[:, 2][P[:, 2] < 90.5].max(), 90.0, delta=0.01)

    def _items(self, part_rect, part_bottom=np.nan, height=10.0, part_top=5.0,
               floors=np.nan, part_floors=np.nan, part_min_floor=np.nan, height_src=""):
        import geodesy
        f = geodesy.EnuFrame(59.42, 24.79)

        def ll(x, y, w, d):
            e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
            la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
            return np.stack([lo, la], 1)
        b = Feats(["B"], [ll(-100, -125, 200, 250)], **{"class": ["retail"], "height": [height], "has_parts": [1.0],
                                                         "min_height": [np.nan], "num_floors": [floors],
                                                         "height_src": [height_src]})
        parts = Feats(["p1"], [ll(*part_rect)], building_id=["B"], height=[part_top], min_height=[part_bottom],
                      num_floors=[part_floors], min_floor=[part_min_floor])
        return bld.tile_buildings(f, -256, -256, 256, 256, [b], lambda la, lo: np.zeros(np.shape(la)),
                                  part_layers=[parts])

    def test_a_stray_part_does_not_erase_its_building(self):
        """Ülemiste keskus, Tallinn (GitHub #608): a 51,000 m² mall mapped with height 10 and one 452 m² building
        part (height 5) was drawn as that part alone, the rest of it bare ground. Parts covering under PARTS_COVER_MIN
        of the outline: the outline is drawn too, the parts on it."""
        items = self._items((60, 60, 21, 22))
        tops = sorted(round(s.height + (s.min_h or 0.0)) for s, _, _ in items)
        self.assertEqual(tops, [5, 10], "the part and the building")
        whole = max(items, key=lambda it: abs(bld._area2(it[0].ring)))
        self.assertAlmostEqual(abs(bld._area2(whole[0].ring)) / 2, 50000.0, delta=500.0)
        with unittest.mock.patch.object(bld, "PARTS_COVER_ON", False):
            self.assertEqual([round(s.height) for s, _, _ in self._items((60, 60, 21, 22))], [5], "(off: as before)")

    def test_parts_covering_most_of_it_still_draw_it(self):
        items = self._items((-100, -125, 200, 150))         # (60 % of the outline)
        self.assertEqual([round(s.height) for s, _, _ in items], [5], "the parts, not the footprint")

    def test_a_structure_in_parts_off_the_ground_keeps_its_gaps(self):
        """A part off the ground (an arcade's roof, a tower's platform): the building is modelled in parts, its
        outline its overall box: not drawn, however little the parts cover."""
        items = self._items((60, 60, 21, 22), part_bottom=3.0)
        self.assertEqual(len(items), 1, "the part alone")
        self.assertEqual(len(self._items((60, 60, 21, 22), height=1.0)), 1, "(an outline mapped as a base: its part)")

    def test_rooftop_part_keeps_the_building_below_it(self):
        """Overture's Belgorod apartments have a 51 m outline and a 51–57 m rooftop part."""
        items = self._items((-30, -20, 60, 40), part_bottom=51.0, height=51.0, part_top=57.0)
        spans = sorted((round(s.min_h), round(s.height + s.min_h)) for s, _, _ in items)
        self.assertEqual(spans, [(0, 51), (51, 57)])

    def test_rooftop_part_and_body_mapped_in_floors(self):
        """Four Belgorod apartment blocks have 17 floors and rooftop parts spanning floors 17–19."""
        items = self._items((-30, -20, 60, 40), height=np.nan, floors=17,
                            part_top=np.nan, part_floors=19, part_min_floor=17)
        spans = sorted((s.min_h, s.height + s.min_h) for s, _, _ in items)
        self.assertEqual(spans, [(0, 51), (51, 57)])

    def test_elevated_part_below_the_roof_does_not_fill_the_outline(self):
        items = self._items((-30, -20, 60, 40), height=np.nan, floors=17,
                            part_top=np.nan, part_floors=19, part_min_floor=3)
        self.assertEqual([s.min_h for s, _, _ in items], [9.0])

    def test_rooftop_parts_use_the_parent_floor_scale(self):
        cases = [
            (24.916, "Microsoft ML Buildings", np.nan, np.nan, 14, [(0, 42), (42, 48)]),
            (49.0, "OpenStreetMap", np.nan, np.nan, 14, [(0, 49), (49, 56)]),
            (49.0, "OpenStreetMap", np.nan, 57.0, 14, [(0, 49), (49, 57)]),
            (49.0, "OpenStreetMap", 42.0, 57.0, 14, [(42, 57)]),
            (49.0, "OpenStreetMap", np.nan, np.nan, 3, [(9, 48)]),
            (49.0, "OpenStreetMap", np.nan, 57.0, 3, [(0, 49), (0, 57)]),
        ]
        for height, source, bottom, top, min_floor, expected in cases:
            with self.subTest(height=height, bottom=bottom, top=top, min_floor=min_floor):
                items = self._items((-30, -20, 60, 40), height=height, floors=14, height_src=source,
                                    part_top=top, part_bottom=bottom, part_floors=16, part_min_floor=min_floor)
                self.assertEqual(sorted((s.min_h, s.height + s.min_h) for s, _, _ in items), expected)

    def test_rooftop_parts_at_different_heights_keep_the_body(self):
        """A Belgorod apartment block has a dome at 55 m and a second rooftop part at 58 m."""
        import geodesy
        frame = geodesy.EnuFrame(50.5945, 36.5815)

        def ll(x, y, w, d):
            ring = rect(x, y, w, d)
            ring = np.vstack((ring, ring[0]))
            lat, lon, _ = frame.enu_to_geodetic(ring[:, 0], ring[:, 1], 0.0)
            return np.stack((lon, lat), axis=1)

        body = Feats(["B"], [ll(-20, -20, 40, 40)], **{"class": ["apartments"], "height": [55.0],
                                                     "num_floors": [16]})
        for second_base, expected in [(58.0, [0.0, 55.0, 58.0]), (20.0, [20.0, 55.0])]:
            with self.subTest(second_base=second_base):
                parts = Feats(["p1", "p2"], [ll(-10, -10, 20, 20), ll(-4, -4, 8, 8)],
                              building_id=["B", "B"], height=[65.0, 73.0], min_height=[55.0, second_base],
                              roof_shape=["dome", "pyramidal"], roof_height=[np.nan, 5.0])
                items = bld.tile_buildings(frame, -128, -128, 128, 128, [body], lambda lat, lon: np.zeros_like(lat),
                                          part_layers=[parts])
                self.assertEqual(sorted(s.min_h for s, _, _ in items), expected)
                if second_base == 58.0:
                    self.assertEqual(next(s.height for s, _, _ in items if s.min_h == 0), 55.0)

    def test_rooftop_parts_stand_on_the_body_on_a_slope(self):
        """A 40 m body and a 10 m part on its roof on ground falling 1 in 10: each took its own highest ground, so the
        part's bottom was 1.5 m under the roof. Drawn and driven into, the part starts at the body's roof."""
        import geodesy
        frame = geodesy.EnuFrame(50.5945, 36.5815)

        def ll(x, y, w, d):
            ring = rect(x, y, w, d)
            ring = np.vstack((ring, ring[0]))
            lat, lon, _ = frame.enu_to_geodetic(ring[:, 0], ring[:, 1], 0.0)
            return np.stack((lon, lat), axis=1)

        def slope(lat, lon):
            e, _n, _u = frame.geodetic_to_enu(np.asarray(lat, float), np.asarray(lon, float), np.zeros(np.shape(lat)))
            return 0.1 * e
        for shape, bottom in (("", 51.0), ("flat", 51.4), ("flat", 50.6)):
            with self.subTest(shape=shape, bottom=bottom):
                body = Feats(["B"], [ll(-20, -20, 40, 40)], **{"class": ["apartments"], "height": [51.0],
                                                             "roof_shape": [shape]})
                parts = Feats(["p1"], [ll(-5, -5, 10, 10)], building_id=["B"], height=[57.0], min_height=[bottom])
                items = bld.tile_buildings(frame, -128, -128, 128, 128, [body], slope, part_layers=[parts])
                (low, low_g0, low_g1), (top, top_g0, top_g1) = sorted(items, key=lambda it: it[0].min_h)
                roof = bld.base_z(low, low_g0, low_g1) + low.height
                self.assertAlmostEqual(low_g1, 2.0, delta=0.05)
                self.assertAlmostEqual(roof, 2.0 + bottom, delta=0.05)
                self.assertAlmostEqual(bld.base_z(top, top_g0, top_g1) + top.min_h, roof, places=6)
                self.assertAlmostEqual(top.height, 57.0 - bottom, places=6)
                P = bld.build([(top, top_g0, top_g1)])[0]
                self.assertAlmostEqual(float(P[:, 2].min()), roof, delta=0.02)
                C = bld.collision_mesh([(top, top_g0, top_g1)])[0]
                self.assertAlmostEqual(float(np.asarray(C)[:, 2].min()), roof, delta=0.02)

    def test_parts_over_a_pitched_roof_do_not_match_it(self):
        """A gabled outline's mapped height is its ridge's: a part starting there would hang over the slopes."""
        import geodesy
        frame = geodesy.EnuFrame(50.5945, 36.5815)

        def ll(x, y, w, d):
            ring = rect(x, y, w, d)
            ring = np.vstack((ring, ring[0]))
            lat, lon, _ = frame.enu_to_geodetic(ring[:, 0], ring[:, 1], 0.0)
            return np.stack((lon, lat), axis=1)
        for shape, n in (("gabled", 1), ("flat", 2), ("", 2)):
            body = Feats(["B"], [ll(-20, -8, 40, 16)], **{"class": ["apartments"], "height": [51.0],
                                                        "roof_shape": [shape], "roof_height": [5.0]})
            parts = Feats(["p1"], [ll(-18, -7, 6, 4)], building_id=["B"], height=[57.0], min_height=[51.0])
            items = bld.tile_buildings(frame, -128, -128, 128, 128, [body], lambda la, lo: np.zeros(np.shape(la)),
                                      part_layers=[parts])
            self.assertEqual(len(items), n, shape)

    def _dome(self, num_floors, part_rect=(-6, -6, 12, 12)):
        """A 60 x 40 m building, height 54 to its lantern, with a dome part mapped without a height."""
        import geodesy
        f = geodesy.EnuFrame(38.9787, -76.491)

        def ll(x, y, w, d):
            e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
            la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
            return np.stack([lo, la], 1)
        b = Feats(["B"], [ll(-30, -20, 60, 40)], **{"class": ["civic"], "height": [54.0], "has_parts": [1.0],
                                                     "num_floors": [num_floors], "min_height": [np.nan]})
        parts = Feats(["p1"], [ll(*part_rect)], building_id=["B"], height=[np.nan], min_height=[np.nan],
                      num_floors=[np.nan], min_floor=[np.nan], roof_shape=["dome"])
        return bld.tile_buildings(f, -256, -256, 256, 256, [b], lambda la, lo: np.zeros(np.shape(la)),
                                  part_layers=[parts])

    def test_parts_without_heights_rise_from_a_body_of_its_levels(self):
        """The Maryland State House (OSM w50319294): height 54.31 m, 3 levels, and its dome's parts mapped without
        heights. Drawn as its outline at full height it was a 54 m block; the dome goes up to the building's height,
        the outline stays at its levels."""
        items = self._dome(3.0)
        by_area = sorted(items, key=lambda it: abs(bld._area2(it[0].ring)))
        dome, body = by_area[0][0], by_area[-1][0]
        self.assertEqual(len(items), 2, "the dome and the body")
        self.assertGreater(dome.height + (dome.min_h or 0.0), 45.0, "(its walls; its roof on them up to 54)")
        self.assertLessEqual(dome.height + (dome.min_h or 0.0), 54.0)
        self.assertLess(body.height + (body.min_h or 0.0), 12.0)
        self.assertAlmostEqual(abs(bld._area2(body.ring)) / 2, 2400.0, delta=30.0)

    def test_parts_without_heights_and_no_levels_keep_the_outline(self):
        """Without levels there is no body height to go by: the outline at the building's height, as before."""
        items = self._dome(np.nan)
        self.assertEqual([round(s.height + (s.min_h or 0.0)) for s, _, _ in items], [54])


class OverRoadTest(unittest.TestCase):
    def setUp(self):
        import geodesy
        self.f = geodesy.EnuFrame(39.28, -76.59)

    def ll(self, x, y, w, d):
        e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
        la, lo, _ = self.f.enu_to_geodetic(e, n, 0.0)
        return np.stack([lo, la], 1)

    def test_underground_buildings_are_left_out(self):
        # Shot Tower Metro (Baltimore): level -2, drawn as a box across the street the AI then drove into
        b = Feats(["S", "T"], [self.ll(10, 10, 60, 40), self.ll(100, 10, 30, 30)],
                  **{"class": ["train_station", ""], "height": [np.nan, 9.0], "level": [-2.0, np.nan]})
        items = bld.tile_buildings(self.f, 0, 0, 256, 256, [b], lambda la, lo: np.zeros(np.shape(la)))
        self.assertEqual(len(items), 1)

    def test_a_level_below_zero_building_with_parts_above_ground_is_kept(self):
        # Warszawa Centralna: layer=-1 under location=surface, its parts up to 41 m; Shot Tower (no parts) stays out
        b = Feats(["W", "S"], [self.ll(10, 10, 60, 40), self.ll(100, 10, 30, 30)],
                  **{"class": ["train_station", "train_station"], "height": [np.nan, np.nan],
                     "level": [-1.0, -2.0], "has_parts": [1.0, 0.0], "num_floors": [3.0, 3.0]})
        parts = Feats(["p1"], [self.ll(10, 10, 60, 40)], building_id=["W"], height=[15.0], min_height=[np.nan],
                      num_floors=[np.nan], min_floor=[np.nan])
        ground = lambda la, lo: np.zeros(np.shape(la))
        items = bld.tile_buildings(self.f, 0, 0, 256, 256, [b], ground, part_layers=[parts])
        self.assertEqual(len(items), 1)
        self.assertAlmostEqual(items[0][0].height, 15.0, delta=0.01)
        # no part layer: has_parts with a mapped height; storeys alone are an underground station's as well
        self.assertEqual(len(bld.tile_buildings(self.f, 0, 0, 256, 256, [b], ground)), 0)
        b.attrs["height"] = np.array([15.0, np.nan])
        self.assertEqual(len(bld.tile_buildings(self.f, 0, 0, 256, 256, [b], ground)), 1)

    def test_a_level_below_zero_building_with_only_underground_parts_stays_out(self):
        # parts mapped underground carry a levels-derived 3.5 m height: no proof of anything above ground
        b = Feats(["U"], [self.ll(10, 10, 60, 40)],
                  **{"class": ["train_station"], "height": [np.nan], "level": [-1.0], "has_parts": [1.0]})
        ground = lambda la, lo: np.zeros(np.shape(la))
        for extra in ({"level": [-1.0], "is_underground": [0.0]}, {"level": [np.nan], "is_underground": [1.0]}):
            parts = Feats(["p1"], [self.ll(10, 10, 60, 40)], building_id=["U"], height=[3.5], min_height=[np.nan],
                          num_floors=[np.nan], min_floor=[np.nan], **extra)
            items = bld.tile_buildings(self.f, 0, 0, 256, 256, [b], ground, part_layers=[parts])
            self.assertEqual(len(items), 0, extra)

    def test_a_level_below_zero_building_is_drawn_as_its_parts_above_ground_alone(self):
        # one tall part, a concourse mapped by its storeys (7.5 m of them), a low part and one with no height: the
        # tall one is drawn, near and in the skyline, with no outline round it where it covers little of it
        ground = lambda la, lo: np.zeros(np.shape(la))
        b = Feats(["W"], [self.ll(10, 10, 100, 80)],
                  **{"class": ["train_station"], "height": [200.0], "level": [-1.0], "has_parts": [1.0],
                     "num_floors": [3.0]})
        parts = Feats(["p1", "p2", "p3", "p4"], [self.ll(10, 10, 20, 20), self.ll(40, 10, 60, 60),
                                                 self.ll(10, 40, 20, 20), self.ll(10, 65, 20, 20)],
                      building_id=["W"] * 4, height=[200.0, np.nan, 3.5, np.nan], min_height=[np.nan] * 4,
                      num_floors=[np.nan, 2.5, np.nan, np.nan], min_floor=[np.nan] * 4)
        for sky in (None, bld.SKY_PARTS_MIN_M, 500.0):
            items = bld.tile_buildings(self.f, 0, 0, 256, 256, [b], ground, part_layers=[parts], parts_min_top=sky)
            self.assertEqual([round(it[0].height, 2) for it in items], [200.0], sky)

    def test_a_level_below_zero_building_with_storeys_only_parts_stays_out(self):
        ground = lambda la, lo: np.zeros(np.shape(la))
        b = Feats(["U"], [self.ll(10, 10, 60, 40)],
                  **{"class": ["train_station"], "height": [np.nan], "level": [-1.0], "has_parts": [1.0]})
        parts = Feats(["p1"], [self.ll(10, 10, 60, 40)], building_id=["U"], height=[np.nan], min_height=[np.nan],
                      num_floors=[3.0], min_floor=[np.nan])
        self.assertEqual(bld.tile_buildings(self.f, 0, 0, 256, 256, [b], ground, part_layers=[parts]), [])

    def test_a_footprint_over_a_street_is_lifted_over_it(self):
        b = Feats(["O", "H"], [self.ll(10, 10, 80, 60), self.ll(150, 10, 30, 30)],
                  **{"class": ["", ""], "height": [16.0, 9.0]})
        street = np.array([[0.0, 40.0], [256.0, 40.0]])         # through the first, past the second
        items = bld.tile_buildings(self.f, 0, 0, 256, 256, [b], lambda la, lo: np.zeros(np.shape(la)),
                                            roads_xy=[street])
        by_area = sorted(items, key=lambda it: -bld._area2(it[0].ring))
        over, house = by_area[0][0], by_area[1][0]
        self.assertEqual(over.min_h, bld.OVER_ROAD_CLEAR_M)
        self.assertAlmostEqual(over.min_h + over.height, 16.0, delta=0.01, msg="its top where it was")
        self.assertEqual(house.min_h, 0.0)
        self.assertAlmostEqual(bld.road_through(over.ring, [street - 0]), 80.0, delta=2.5)

    def test_a_footprint_mapped_over_the_ground_is_lifted_over_a_road_at_its_edge(self):
        # Noranda Station over Tonkin Highway (Perth, GitHub #914): OSM layer 1, no min_height, one carriageway runs
        # 6 m through its corner; at ground level it stood across the lanes. Mapped over the ground, LEVEL_THROUGH_M of
        # road in it lifts it; the same footprint without a level, or a road outside it, stays on the ground
        ring = self.ll(10, 10, 80, 60)
        corner = np.array([[0.0, 68.0], [16.0, 68.0]])            # 6 m inside it, by its (10, 70) corner
        ground = lambda la, lo: np.zeros(np.shape(la))
        self.assertLess(bld.road_through(np.array([[10, 10], [90, 10], [90, 70], [10, 70], [10, 10]], float),
                                         [corner]), bld.ROAD_THROUGH_M)

        def min_h(level, roads):
            b = Feats(["N"], [ring], **{"class": ["train_station"], "height": [8.0], "level": [level]})
            return bld.tile_buildings(self.f, 0, 0, 256, 256, [b], ground, roads_xy=roads)[0][0].min_h
        self.assertEqual(min_h(1.0, [corner]), bld.OVER_ROAD_CLEAR_M)
        self.assertEqual(min_h(1.0, [corner - [3.0, 0.0]]), 0.0, "a road clipping it by under LEVEL_THROUGH_M: mapping slack")
        self.assertEqual(min_h(np.nan, [corner]), 0.0, "no level: a road at its edge is no road through it")
        self.assertEqual(min_h(1.0, [np.array([[0.0, 200.0], [256.0, 200.0]])]), 0.0, "no road in it")

    def test_a_huge_footprint_with_streets_in_it_is_a_site_left_out(self):
        # OSM's 1.35 km2 "Blueberry Commons" by I-94 (Huntley MT, 2026-11-05): a planned development tagged building,
        # its streets inside, lifted over them as a 15 m wall over the prairie. A footprint over SITE_M2 that public
        # roads run through is left out; the same size without a road in it (a real warehouse) stays
        side = 400.0                                            # 16 ha
        b = Feats(["S"], [self.ll(-72, -72, side, side)], **{"class": ["retail"], "height": [15.0]})
        street = np.array([[-100.0, 128.0], [400.0, 128.0]])
        ground = lambda la, lo: np.zeros(np.shape(la))
        self.assertGreater(side * side, bld.SITE_M2)
        self.assertEqual(bld.tile_buildings(self.f, 0, 0, 256, 256, [b], ground, roads_xy=[street]), [])
        far = np.array([[-100.0, 600.0], [400.0, 600.0]])
        self.assertEqual(len(bld.tile_buildings(self.f, 0, 0, 256, 256, [b], ground, roads_xy=[far])), 1)

    def test_a_geosearch_hit_is_returned_as_custom(self):
        # a 3dmr.eu model found by geo-search (road_tile_items, threedmr.search_ids/model_info): the footprints
        # stay procedural, the model is returned alongside them as custom
        b = Feats(["M", "H"], [self.ll(10, 10, 20, 15), self.ll(100, 100, 12, 10)],
                  **{"class": ["", "house"], "height": [8.0, 6.0]})

        class MD:
            def cell(self, key, layers=None, kind=None):
                return type("C", (), {"layers": {"buildings": b}})()

        mx, my = 50.0, 60.0
        mlat, mlon, _ = self.f.enu_to_geodetic(mx, my, 0.0)

        def model_position(mid, cache_dir, iface=None, timeout=30.0, near=None):
            return (float(mlat), float(mlon), False, "api")

        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("threedmr.region_ids", return_value=[24]), \
             mock.patch("threedmr.model_position", side_effect=model_position):
            items, custom = bld.road_tile_items(self.f, 0, 0, MD(), ground, cache_dir="/tmp/whatever")
            self.assertEqual(len(items), 2, "both footprints stay procedural")
            self.assertEqual(len(custom), 1)
            self.assertEqual(custom[0]["id"], 24)
            x, y = custom[0]["xy"]
            self.assertAlmostEqual(x, mx, places=4)
            self.assertAlmostEqual(y, my, places=4)
            self.assertTrue(0 <= x < 256 and 0 <= y < 256, "inside the tile bbox")

            _items, custom_none = bld.road_tile_items(self.f, 0, 0, MD(), ground, cache_dir=None)
            self.assertEqual(custom_none, [], "no cache_dir: geo-search skipped")

    def test_a_model_whose_info_failed_faults_the_tile(self):
        # (tq515: model_position raising - its 3dmr.eu record not fetched or unusable, a reply cut short - leaves the
        # model out of this tile, as before, and the tile built without it is not kept: revisit.fault, built again)
        b = Feats(["H"], [self.ll(100, 100, 12, 10)], **{"class": ["house"], "height": [6.0]})

        class MD:
            def cell(self, key, layers=None, kind=None):
                return type("C", (), {"layers": {"buildings": b}})()

        mlat, mlon, _ = self.f.enu_to_geodetic(50.0, 60.0, 0.0)
        ground = lambda la, lo: np.zeros(np.shape(la))
        for err in (ValueError("3dmr info 24: not a usable record"), http.client.IncompleteRead(b"<osm", 4096)):
            def model_position(mid, cache_dir, iface=None, timeout=30.0, near=None):
                if mid == 24:
                    raise err
                return (float(mlat), float(mlon), False, "api")

            with self.subTest(err=err), tempfile.TemporaryDirectory() as d, \
                    mock.patch("threedmr.region_ids", return_value=[24, 25]), \
                    mock.patch("threedmr.model_position", side_effect=model_position), revisit.scope() as sc:
                _items, custom = bld.road_tile_items(self.f, 0, 0, MD(), ground, cache_dir=d)
            self.assertEqual([c["id"] for c in custom], [25])
            self.assertFalse(sc.complete)

    def test_geotile_box_owns_its_buildings(self):
        # (tile_buildings' own=: a geotile's quad overlaps its neighbours' bounding boxes; without its exact ownership a
        # footprint in the overlap was built by both tiles - lost in our rebuild, restored at the 1.7.3 merge)
        class Owned(tuple):
            def owns(self, x, y):
                return x < 50.0

        class MD:
            def cell(self, key, layers=None, kind=None):
                return type("C", (), {"layers": {}})()

        got = {}

        def tile_buildings(*a, **kw):
            got.update(kw)
            return []

        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("roads.tile_bbox", return_value=Owned((0.0, 0.0, 256.0, 256.0))), \
             mock.patch("roads.cells_of_tile", return_value=[]), \
             mock.patch.object(bld, "tile_buildings", side_effect=tile_buildings), \
             mock.patch.object(bld, "district_town", return_value=False):
            bld.road_tile_items(self.f, 0, 0, MD(), ground)
            self.assertTrue(hasattr(got.get("own"), "owns"), "a geotile's box is passed as own")
        with mock.patch("roads.cells_of_tile", return_value=[]), \
             mock.patch.object(bld, "tile_buildings", side_effect=tile_buildings), \
             mock.patch.object(bld, "district_town", return_value=False):
            bld.road_tile_items(self.f, 0, 0, MD(), ground)
            self.assertIsNone(got.get("own"), "an anchor tile's square: its half-open box")

    def test_geosearch_uses_corrected_desc_coords(self):
        # threedmr.model_position (id 22's fix): when it returns corrected coordinates (its api point is far
        # from its desc's own osmgo.org link), both xy and custom["latlon"] must come from those corrected
        # coordinates, not the api's - latlon in particular feeds osm_yaw's OSM lookup, which must look
        # around the model's real position, not wherever the stale api point sits
        b = Feats(["M"], [self.ll(10, 10, 20, 15)], **{"class": [""], "height": [8.0]})

        class MD:
            def cell(self, key, layers=None, kind=None):
                return type("C", (), {"layers": {"buildings": b}})()

        mx, my = 50.0, 60.0
        mlat, mlon, _ = self.f.enu_to_geodetic(mx, my, 0.0)
        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("threedmr.region_ids", return_value=[22]), \
             mock.patch("threedmr.model_position", return_value=(float(mlat), float(mlon), True, "desc")):
            _items, custom = bld.road_tile_items(self.f, 0, 0, MD(), ground, cache_dir="/tmp/whatever")
            self.assertEqual(len(custom), 1)
            x, y = custom[0]["xy"]
            self.assertAlmostEqual(x, mx, places=4)
            self.assertAlmostEqual(y, my, places=4)
            self.assertAlmostEqual(custom[0]["latlon"][0], float(mlat))
            self.assertAlmostEqual(custom[0]["latlon"][1], float(mlon))
            self.assertEqual(custom[0]["source"], "desc")

    def test_geosearch_falls_back_to_the_wide_corrected_search(self):
        # id 22 (Dragon Bridge, Da Nang): its api point sits ~26 km from the real bridge, outside any tile's
        # own small search_ids radius, so the first (tile-radius) search never finds it at all - only the
        # region's own search, reaching threedmr.SEARCH_CORRECT_R_M past its corners, does, and only because
        # model_position corrects it
        b = Feats(["H"], [self.ll(100, 100, 12, 10)], **{"class": ["house"], "height": [6.0]})

        class MD:
            def cell(self, key, layers=None, kind=None):
                return type("C", (), {"layers": {"buildings": b}})()

        mx, my = 50.0, 60.0
        mlat, mlon, _ = self.f.enu_to_geodetic(mx, my, 0.0)
        ground = lambda la, lo: np.zeros(np.shape(la))

        # (the region's search reaches SEARCH_CORRECT_R_M past its corners: id 22 is in it, placed where corrected)
        with mock.patch("threedmr.region_ids", return_value=[22]), \
             mock.patch("threedmr.model_position", return_value=(float(mlat), float(mlon), True, "desc")):
            _items, custom = bld.road_tile_items(self.f, 0, 0, MD(), ground, cache_dir="/tmp/whatever")
            self.assertEqual(len(custom), 1)
            self.assertEqual(custom[0]["id"], 22)
            x, y = custom[0]["xy"]
            self.assertAlmostEqual(x, mx, places=4)
            self.assertAlmostEqual(y, my, places=4)

    def test_wide_search_hit_without_correction_is_dropped(self):
        # a model only found by the wide search whose model_position did NOT correct it (corrected False) is
        # not trusted that far out - an api point 20+ km away is not "this tile's" model
        b = Feats(["H"], [self.ll(100, 100, 12, 10)], **{"class": ["house"], "height": [6.0]})

        class MD:
            def cell(self, key, layers=None, kind=None):
                return type("C", (), {"layers": {"buildings": b}})()

        mx, my = 50.0, 60.0
        mlat, mlon, _ = self.f.enu_to_geodetic(mx, my, 0.0)
        ground = lambda la, lo: np.zeros(np.shape(la))

        # (one region search: a model counts where model_position puts it; its api point 20 km off, uncorrected,
        # is not in this tile)
        flat, flon, _ = self.f.enu_to_geodetic(20000.0, 0.0, 0.0)
        with mock.patch("threedmr.region_ids", return_value=[22]), \
             mock.patch("threedmr.model_position", return_value=(float(flat), float(flon), False, "api")):
            _items, custom = bld.road_tile_items(self.f, 0, 0, MD(), ground, cache_dir="/tmp/whatever")
            self.assertEqual(custom, [], "a region model far from the tile is not this tile's")

    def test_one_region_search_a_tile(self):
        # one cached search for the tile's region (threedmr.region_ids), not two per tile; its model added once
        b = Feats(["H"], [self.ll(100, 100, 12, 10)], **{"class": ["house"], "height": [6.0]})

        class MD:
            def cell(self, key, layers=None, kind=None):
                return type("C", (), {"layers": {"buildings": b}})()

        mx, my = 50.0, 60.0
        mlat, mlon, _ = self.f.enu_to_geodetic(mx, my, 0.0)
        ground = lambda la, lo: np.zeros(np.shape(la))
        seen_ranges = []

        def region_ids(lat, lon, cache_dir):
            seen_ranges.append((lat, lon))
            return [24]

        with mock.patch("threedmr.region_ids", side_effect=region_ids), \
             mock.patch("threedmr.model_position", return_value=(float(mlat), float(mlon), False, "api")):
            _items, custom = bld.road_tile_items(self.f, 0, 0, MD(), ground, cache_dir="/tmp/whatever")
            self.assertEqual(len(custom), 1, "added once")
            self.assertEqual(len(seen_ranges), 1, "one region search")

    def test_local_model_in_bbox_is_returned_as_custom(self):
        # a local (no-3dmr-base) model (threedmr.local_models) whose own lat/lon falls in the tile is folded
        # into custom exactly like a geo-search hit, but with a string id (never a numeric 3dmr one) and a
        # "local" key (_custom_tile_entries' signal to skip fetch_model/gltf_mesh for it)
        b = Feats(["H"], [self.ll(100, 100, 12, 10)], **{"class": ["house"], "height": [6.0]})

        class MD:
            def cell(self, key, layers=None, kind=None):
                return type("C", (), {"layers": {"buildings": b}})()

        mx, my = 50.0, 60.0
        mlat, mlon, _ = self.f.enu_to_geodetic(mx, my, 0.0)
        entry = {"id": "local_fire_tower_20m", "file": "fire_tower_20m.stl",
                  "lat": float(mlat), "lon": float(mlon), "factor": [0.784, 0.063, 0.18]}
        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("threedmr.region_ids", return_value=[]), \
             mock.patch("threedmr.local_models", return_value=[entry]):
            _items, custom = bld.road_tile_items(self.f, 0, 0, MD(), ground, cache_dir="/tmp/whatever")
            self.assertEqual(len(custom), 1)
            self.assertEqual(custom[0]["id"], "local_fire_tower_20m")
            self.assertIsInstance(custom[0]["id"], str)
            self.assertIs(custom[0]["local"], entry)
            x, y = custom[0]["xy"]
            self.assertAlmostEqual(x, mx, places=4)
            self.assertAlmostEqual(y, my, places=4)

            _items, custom_none = bld.road_tile_items(self.f, 0, 0, MD(), ground, cache_dir=None)
            self.assertEqual(custom_none, [], "no cache_dir: local catalog skipped too")


class CustomModelSuppressionTest(unittest.TestCase):
    """A baked 3dmr.eu model suppresses the procedural footprints under it (_suppress_under_models) - the
    user's report at Baghdad's Al-Shaheed Monument: two OSM "sector" footprints (the domes' lower tiers)
    stayed and intersected model 24's real mesh once it loaded."""

    def setUp(self):
        import geodesy
        self.f = geodesy.EnuFrame(39.28, -76.59)

    @staticmethod
    def _gltf_mesh(pos_bbox, height=1.0):
        """A fake threedmr.gltf_mesh returning a one-triangle mesh whose horizontal bbox is pos_bbox (dx, dy)."""
        dx, dy = pos_bbox
        pos = np.array([[0.0, 0.0, 0.0], [dx, 0.0, 0.0], [0.0, dy, height]])
        return (pos, np.zeros((3, 2)), np.array([[0, 1, 2]]), None, [(None, None, None, False, None)],
               np.zeros(1, np.int64))

    def test_custom_model_suppresses_procedural(self):
        # the model stands at (10, 10); one footprint's centre is 4.2 m away (under it), the other 127 m away
        near = bld.Spec(ring=rect(5, 5, 4, 4), height=6.0, min_h=0.0, cls="")
        far = bld.Spec(ring=rect(100, 100, 4, 4), height=6.0, min_h=0.0, cls="")
        items = [(near, 0.0, 6.0), (far, 0.0, 6.0)]
        radii = [(24, 10.0, 10.0, 20.0)]
        out = bld._suppress_under_models(items, radii, 0.0, 0.0)
        self.assertEqual([s for s, _, _ in out], [far], "only the footprint under the model is dropped")

    def test_toll_booths_are_never_suppressed(self):
        booth = bld.Spec(ring=rect(5, 5, 4, 4), height=4.0, min_h=0.0, cls="toll_booth")
        items = [(booth, 0.0, 4.0)]
        out = bld._suppress_under_models(items, [(24, 7.0, 7.0, 20.0)], 0.0, 0.0)
        self.assertEqual(out, items, "a toll island's booth is kept even under a model's radius")

    def test_no_suppression_without_a_model(self):
        # a failed geo-search / download leaves radii empty (_custom_tile_entries): items untouched
        house = bld.Spec(ring=rect(5, 5, 4, 4), height=6.0, min_h=0.0, cls="")
        items = [(house, 0.0, 6.0)]
        out = bld._suppress_under_models(items, [], 0.0, 0.0)
        self.assertEqual(out, items)

    def test_storefront_overlay_keeps_host_and_is_visual_only(self):
        model = {"id": "local_sign", "xy": (10., 10.), "local": {"storefront_overlay": True}}
        shape = {"shape": "sign.cdae", "texture": None, "material": "sign",
                 "has_alpha": False, "alpha_cutoff": None}
        with mock.patch("threedmr.load_local_model", return_value=self._gltf_mesh((8., 1.))), \
             mock.patch("threedmr.write_model", return_value=shape), \
             mock.patch("threedmr.update_materials"):
            entries, radii, _ = bld._custom_tile_entries(
                self.f, [model], lambda la, lo: np.zeros(np.shape(la)), "/tmp/s1", "/temp/beamngEarth/s1")
        self.assertEqual(len(entries), 1)
        self.assertIs(entries[0]["col"], False)
        self.assertEqual(radii, [])

    def _lod_bake(self, model, kernel=lambda *_: (2, 48)):
        """(the baked shape, the radii, what the kernel was asked) of model over one real house, detail levels on."""
        house = bld.plan(rect(7, 8, 7, 7), {"class": "house", "height": 6.}, 0, 39.28, -76.59)
        asked = []

        def ask(*a):
            asked.append(a)
            return kernel(*a)
        with (tempfile.TemporaryDirectory() as tmp,
              mock.patch.dict(os.environ, {threedmr.LOD_ENV: "on"}),
              mock.patch.object(threedmr, "_model_lod_kernel", return_value=ask),
              mock.patch("buildings._model_mesh", return_value=self._gltf_mesh((7., 7.), 6.)),
              mock.patch("threedmr.update_materials")):
            entries, radii, _ = bld.custom_models(
                self.f, [dict({"id": 90011, "xy": (110., 212.)}, **model)], lambda la, lo: np.zeros(np.shape(la)),
                tmp, "/world", items=[(house, 0., 0.)], origin=(100., 200.))
            shape = cdae.read(Path(tmp, Path(entries[0]["shape"]).name))
        return shape, radii, asked, bld.build([(house, 0., 0.)], lite=True)

    def test_a_real_procedural_building_is_the_far_detail(self):
        shape, radii, asked, house = self._lod_bake({})
        pos, _, tris, ids, names, colors = house
        self.assertIsNotNone(colors)            # (the house has vertex colours, the imported mesh has none)
        self.assertEqual(asked, [(1, 1, 0, len(tris), len(np.unique(ids)))])
        self.assertEqual([d for d in shape["names"] if d.startswith("detail")], ["detail48", "detail2"])
        near, far = shape["meshes"][:2]
        self.assertEqual((near["indices"][0], far["indices"][0]), (3, 3 * len(tris)))
        # the house stands where the procedural one would: its ENU position less the entry's own
        want = pos + [100. - 110., 200. - 212., 0.]
        got = np.frombuffer(far["verts"][2], "<f4").reshape(-1, 3)
        np.testing.assert_allclose(got.min(0), want.min(0), atol=1e-3)
        np.testing.assert_allclose(got.max(0), want.max(0), atol=1e-3)
        used = {m["name"] for m in shape["materials"]}
        self.assertLessEqual({names[i] for i in np.unique(ids)} | {"threedmr_90011"}, used)
        self.assertEqual(len(radii), 1)

    def test_storefronts_never_switch_to_a_procedural_building(self):
        for model, circles in (({"local": {"storefront_overlay": True}}, 0),
                               ({"local": {"branded_storefront": True}}, 1),
                               ({"storefront_host": (110.5, 211.5)}, 1)):
            with self.subTest(model=model):
                shape, radii, asked, _ = self._lod_bake(model)
                self.assertEqual(asked, [])
                self.assertEqual([d for d in shape["names"] if d.startswith("detail")], ["detail2"])
                self.assertEqual(len(radii), circles)

    def test_flag_without_native_lod_keeps_the_import(self):
        near = bld.plan(rect(7, 8, 7, 7), {"class": "house", "height": 6.}, 0, 39.28, -76.59)
        with (tempfile.TemporaryDirectory() as tmp,
              mock.patch.dict(os.environ, {threedmr.LOD_ENV: "on"}),
              mock.patch.object(threedmr, "_model_lod_kernel", return_value=None),
              mock.patch("buildings._model_mesh", return_value=self._gltf_mesh((7., 7.))),
              mock.patch("threedmr.update_materials")):
            entries, radii, _ = bld.custom_models(
                self.f, [{"id": 90011, "xy": (110., 212.)}], lambda la, lo: np.zeros(np.shape(la)),
                tmp, "/world", items=[(near, 0., 0.)], origin=(100., 200.))
            shape = cdae.read(Path(tmp, Path(entries[0]["shape"]).name))
        self.assertEqual(shape["smallestVisibleSize"], 2.)
        self.assertEqual(len(radii), 1)

    @unittest.skipUnless(hasattr(threedmr.fast._ef, "model_lod_sizes"), "requires the locally rebuilt model LOD kernel")
    def test_model_bake_uses_its_procedural_replacement_only_with_lod_on(self):
        near = bld.plan(rect(7, 8, 7, 7), {"class": "house", "height": 6.}, 0, 39.28, -76.59)
        far = bld.plan(rect(70, 80, 7, 7), {"class": "house", "height": 6.}, 0, 39.28, -76.59)
        items = [(near, 0., 0.), (far, 0., 0.)]
        custom = [{"id": 90011, "xy": (110., 212.)}, {"id": 90012, "xy": (110., 212.)}]
        ground = lambda la, lo: np.zeros(np.shape(la))
        with (tempfile.TemporaryDirectory() as tmp,
              mock.patch("buildings._model_mesh", return_value=self._gltf_mesh((7., 7.), 6.)),
              mock.patch("threedmr.update_materials")):
            def bake(flag):
                with mock.patch.dict(os.environ, {threedmr.LOD_ENV: flag}):
                    entries, radii, _ = bld.custom_models(self.f, custom, ground, tmp, "/world", items=items,
                                                          origin=(100., 200.))
                shapes = [cdae.read(Path(tmp, Path(e["shape"]).name)) for e in entries]
                self.assertEqual(bld._suppress_under_models(items, radii, 100., 200.), items[1:])
                return [shape["smallestVisibleSize"] for shape in shapes]

            self.assertEqual(bake("off"), [2., 2.])
            self.assertEqual(bake("on"), [1., 2.])

    def test_far_version_only_where_the_footprints_resemble_the_model(self):
        # at (110, 210), 10 x 10 m; the circle it clears is wider than its box
        ground = lambda la, lo: np.zeros(np.shape(la))
        plan = lambda ring, h: (bld.plan(ring, {"class": "house", "height": h}, 0, 39.28, -76.59), 0., 0.)
        house, kiosk = plan(rect(5, 5, 10, 10), 9.), plan(rect(8, 8, 3, 3), 3.)
        beside = plan(rect(15.5, 6, 4, 4), 9.)
        halves = [plan(rect(5, 5, 5, 10), 9.), plan(rect(10, 5, 5, 10), 9.)]

        def far(items, height):
            seen = []

            def write_model(*_a, procedural_lod=None, **_kw):
                seen.append(procedural_lod)
                return {"shape": "threedmr_x.cdae", "texture": None, "material": "threedmr_x", "has_alpha": False,
                        "alpha_cutoff": None}

            with (mock.patch.dict(os.environ, {threedmr.LOD_ENV: "on"}),
                  mock.patch.object(threedmr, "_model_lod_kernel", return_value=lambda *_: (2, 64)),
                  mock.patch("buildings._model_mesh", return_value=self._gltf_mesh((10., 10.), height)),
                  mock.patch("threedmr.write_model", side_effect=write_model),
                  mock.patch("threedmr.update_materials", return_value=None)):
                _e, radii, _b = bld._custom_tile_entries(
                    self.f, [{"id": 90013, "xy": (110., 210.)}], ground, "/tmp/s1", "/temp/beamngEarth/s1",
                    items=items, origin=(100., 200.))
            self.assertEqual(bld._suppress_under_models(items, radii, 100., 200.), [], "all of them are replaced")
            self.assertEqual(len(seen), 1)
            return seen[0]

        for items, height in (([house], 9.), (halves, 9.), ([house, beside], 9.)):
            mesh = far(items, height)
            self.assertIsNotNone(mesh)
            self.assertLess(np.abs(mesh[0][:, :2]).max(), 7., "round the model's own place, nothing from beside it")
        self.assertIsNone(far([kiosk], 60.), "a tower over a kiosk")
        self.assertIsNone(far([kiosk], 3.), "a kiosk's plan is too small")
        self.assertIsNone(far([house], 60.), "the same plan, far lower")
        self.assertIsNone(far([house], 3.), "the same plan, far higher")
        self.assertIsNone(far([beside], 9.), "only a footprint beside the model")
        self.assertIsNone(far(halves[:1], 9.), "half of its plan")

    def test_suppress_radius_clamped(self):
        custom = [{"id": 41, "xy": (10.0, 10.0)}, {"id": 3, "xy": (20.0, 20.0)}]

        def gltf_mesh(glb, model_id=None):
            return self._gltf_mesh((0.5, 0.5) if model_id == 41 else (900.0, 900.0))

        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("threedmr.fetch_model", return_value=b"glb"), \
             mock.patch("threedmr.gltf_mesh", side_effect=gltf_mesh), \
             mock.patch("threedmr.write_model",
                       return_value={"shape": "threedmr_x.cdae", "texture": None, "material": "threedmr_x",
                                    "has_alpha": False, "alpha_cutoff": None}), \
             mock.patch("threedmr.update_materials", return_value=None):
            _entries, radii, _boxes = bld._custom_tile_entries(self.f, custom, ground, "/tmp/s1", "/temp/beamngEarth/s1")
        by_id = {cid: r for cid, _cx, _cy, r in radii}
        self.assertEqual(by_id[41], bld.SUPPRESS_MIN_M, "a 0.5 m model: radius clamped up to the minimum")
        self.assertEqual(by_id[3], bld.SUPPRESS_MAX_M, "a 900 m model: radius clamped down to the maximum")

    def test_model_wider_than_a_km_not_placed(self):
        # 3dmr.eu id 29 (a district, 61 km) and ids 6 / 7 (stray geometry 1.4-1.9 km round a building): not placed,
        # nothing suppressed; a model up to MODEL_MAX_M (the Dragon Bridge, 842 m) is
        custom = [{"id": 29, "xy": (10.0, 10.0)}, {"id": 22, "xy": (20.0, 20.0)}]

        def gltf_mesh(glb, model_id=None):
            return self._gltf_mesh((61000.0, 37000.0) if model_id == 29 else (842.0, 83.0))

        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("threedmr.fetch_model", return_value=b"glb"), \
             mock.patch("threedmr.gltf_mesh", side_effect=gltf_mesh), \
             mock.patch("threedmr.bridge_deck_surface", return_value=None), \
             mock.patch("threedmr.write_model",
                       return_value={"shape": "threedmr_x.cdae", "texture": None, "material": "threedmr_x",
                                    "has_alpha": False, "alpha_cutoff": None}), \
             mock.patch("threedmr.update_materials", return_value=None):
            _entries, radii, _boxes = bld._custom_tile_entries(self.f, custom, ground, "/tmp/s1", "/temp/beamngEarth/s1")
        self.assertEqual([cid for cid, _cx, _cy, _r in radii], [22])

    def test_failed_model_yields_no_radius(self):
        custom = [{"id": 24, "xy": (10.0, 10.0)}]
        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("threedmr.fetch_model", side_effect=RuntimeError("network down")), \
             mock.patch("revisit.fault") as fault:
            entries, radii, _b = bld._custom_tile_entries(self.f, custom, ground, "/tmp/s1", "/temp/beamngEarth/s1")
        self.assertEqual(entries, [])
        self.assertEqual(radii, [], "no mesh downloaded: no suppression circle, the procedural stand-in stays")
        fault.assert_called_once()

    def test_split_sections_each_get_an_entry_and_their_materials_updated(self):
        # a model too big for Torque's 16-bit IBO comes back from write_model with "sections": every section
        # must land its own {"shape", "pos"} entry (same pos) and have its own materials registered, while
        # the suppression radius stays a single one, measured off the model's own full (pre-split) bbox
        custom = [{"id": 8, "xy": (10.0, 10.0)}]
        ground = lambda la, lo: np.zeros(np.shape(la))
        section0 = {"shape": "threedmr_8.cdae", "texture": "threedmr_8.png", "material": "threedmr_8",
                   "has_alpha": False, "alpha_cutoff": None}
        section1 = {"shape": "threedmr_8_s1.cdae", "textures": ["threedmr_8_s1_0.png"],
                   "materials": ["threedmr_8_s1_0"], "has_alpha": [False], "alpha_cutoff": [None]}
        write_result = dict(section0, sections=[section0, section1])
        updated = []
        with mock.patch("threedmr.fetch_model", return_value=b"glb"), \
             mock.patch("threedmr.gltf_mesh", side_effect=lambda glb, model_id=None: self._gltf_mesh((569.0, 81.0))), \
             mock.patch("threedmr.write_model", return_value=write_result), \
             mock.patch("threedmr.update_materials", side_effect=lambda *a, **k: updated.append(a[1])):
            entries, radii, _b = bld._custom_tile_entries(self.f, custom, ground, "/tmp/s1", "/temp/beamngEarth/s1")
        self.assertEqual([e["shape"] for e in entries],
                        ["/temp/beamngEarth/s1/threedmr_8.cdae", "/temp/beamngEarth/s1/threedmr_8_s1.cdae"])
        self.assertEqual(entries[0]["pos"], entries[1]["pos"], "every section placed at the same pos")
        self.assertEqual(updated, ["threedmr_8", "threedmr_8_s1_0"], "both sections' materials registered")
        self.assertEqual(len(radii), 1, "one suppression radius for the whole model, not per section")
        self.assertAlmostEqual(radii[0][3], bld.SUPPRESS_MAX_M, delta=0.01)

    def test_override_yaw_forces_rotation_without_osm_lookup(self):
        # id 22 (Dragon Bridge)'s POSITION_OVERRIDES entry carries a forced yaw - _custom_tile_entries must
        # use it as-is and never call osm_yaw's OSM lookup at all (temporarily overridden to a non-zero yaw
        # here so the rotation itself is observable, rather than the real 0.0 which would look like "no
        # rotation happened" either way)
        custom = [{"id": 22, "xy": (10.0, 10.0), "latlon": (16.06120, 108.22790)}]
        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch.dict(threedmr.POSITION_OVERRIDES, {22: (16.06120, 108.22790, 30.0)}), \
             mock.patch("threedmr.fetch_model", return_value=b"glb"), \
             mock.patch("threedmr.gltf_mesh", side_effect=lambda glb, model_id=None: self._gltf_mesh((2.0, 2.0))), \
             mock.patch("threedmr.osm_yaw") as osm_yaw, \
             mock.patch("threedmr.write_model",
                       return_value={"shape": "threedmr_22.cdae", "texture": None, "material": "threedmr_22",
                                    "has_alpha": False, "alpha_cutoff": None}) as write_model, \
             mock.patch("threedmr.update_materials", return_value=None):
            bld._custom_tile_entries(self.f, custom, ground, "/tmp/s1", "/temp/beamngEarth/s1")
        osm_yaw.assert_not_called()
        rotated_pos = write_model.call_args[0][2]
        self.assertFalse(np.allclose(rotated_pos[1], [2.0, 0.0, 0.0]), "the forced 30 degree yaw was applied")

    def test_bridge_shaped_model_is_not_carved(self):
        # FV=18: an is_bridge model (BRIDGE_ASPECT, BRIDGE_MIN_SPAN_M) no longer has its deck carved out
        # (threedmr.carve_bridge_deck_mask) - it is baked exactly like any other model, deck triangles and
        # all, and the stub road underneath is left to carry its own collision
        pos = np.array([[0.0, 0.0, 0.0], [150.0, 0.0, 0.0], [0.0, 10.0, 0.0], [150.0, 10.0, 0.0]])
        tris = np.array([[0, 1, 2], [1, 3, 2]])  # a flat, low deck: exactly what the old carve dropped
        mesh = (pos, np.zeros((4, 2)), tris, None, [(None, None, None, False, None)], np.zeros(2, np.int64))
        custom = [{"id": 22, "xy": (10.0, 10.0)}]
        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("threedmr.fetch_model", return_value=b"glb"), \
             mock.patch("threedmr.gltf_mesh", return_value=mesh), \
             mock.patch("threedmr.carve_bridge_deck_mask") as carve, \
             mock.patch("threedmr.write_model",
                       return_value={"shape": "threedmr_22.cdae", "texture": None, "material": "threedmr_22",
                                    "has_alpha": False, "alpha_cutoff": None}) as write_model, \
             mock.patch("threedmr.update_materials", return_value=None):
            bld._custom_tile_entries(self.f, custom, ground, "/tmp/s1", "/temp/beamngEarth/s1")
        carve.assert_not_called()
        self.assertEqual(write_model.call_args[0][3].tolist(), tris.tolist(),
                         "every tri (including the deck) reaches write_model unchanged")

    def test_local_model_is_baked_without_fetch(self):
        # a "local" custom entry (road_tile_items') skips fetch_model/gltf_mesh entirely - the mesh comes
        # from threedmr.load_local_model instead, and its material/shape names come straight from the
        # string id ("local_fire_tower_20m"), the same naming scheme write_model always uses for a numeric
        # 3dmr one
        factor = (0.784, 0.063, 0.18)
        pos = np.array([[0.0, 0.0, 0.0], [1.24, 0.0, 0.0], [0.0, 1.24, 20.22]])
        local_mesh = (pos, np.zeros((3, 2)), np.array([[0, 1, 2]]), None,
                      [(None, None, factor, False, None)], np.zeros(1, np.int64))
        entry = {"id": "local_fire_tower_20m", "file": "fire_tower_20m.stl", "factor": list(factor)}
        custom = [{"id": "local_fire_tower_20m", "xy": (10.0, 10.0), "local": entry}]
        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("threedmr.fetch_model") as fetch_model, \
             mock.patch("threedmr.load_local_model", return_value=local_mesh) as load_local_model, \
             mock.patch("threedmr.write_model",
                       return_value={"shape": "threedmr_local_fire_tower_20m.cdae", "texture": None,
                                    "material": "threedmr_local_fire_tower_20m",
                                    "has_alpha": False, "alpha_cutoff": None}) as write_model, \
             mock.patch("threedmr.update_materials", return_value=None) as update_materials:
            entries, radii, _b = bld._custom_tile_entries(self.f, custom, ground, "/tmp/s1", "/temp/beamngEarth/s1")
        fetch_model.assert_not_called()
        load_local_model.assert_called_once_with("/tmp", entry)
        self.assertEqual(write_model.call_args[0][1], "local_fire_tower_20m", "shape/material name from the id")
        self.assertEqual(entries[0]["shape"], "/temp/beamngEarth/s1/threedmr_local_fire_tower_20m.cdae")
        update_materials.assert_called_once()
        call_args = update_materials.call_args[0]
        self.assertEqual(call_args[1], "threedmr_local_fire_tower_20m")
        self.assertEqual(call_args[3], factor, "the catalog's own factor reaches the material")
        self.assertEqual(len(radii), 1)




class CustomModelTextureSurvivesSweepTest(unittest.TestCase):
    """The "NO MATERIAL" bug: a session's out_dir (<user_dir>/temp/beamngEarth/<sid>) is wiped whenever the
    anchor changes (sweep_sessions), and a tile that later comes back from the revisit cache restores only
    its .cdae (revisit.shapes_in matches a tile JSON's own "shape" field, never a materials.json colorMap) -
    so a texture _custom_tile_entries wrote beside the .cdae in that same out_dir goes dead, and every
    material using it falls back to the engine's own "NO MATERIAL" stand-in. write_model's tex_cache_dir
    (threedmr._persistent_png_dir) keeps the texture in cache_dir/threedmr_cache instead, which a session
    sweep never touches - this exercises the real (non-mocked) threedmr.write_model/update_materials through
    _custom_tile_entries to prove the file the materials.json entry points at survives the session's own
    out_dir being removed."""

    @staticmethod
    def _gltf_mesh(glb, model_id=None):
        pos = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 1.0]])
        uvs = np.zeros((3, 2))
        tris = np.array([[0, 1, 2]])
        textures = [(b"\x89PNGfake", "png", None, False, None)]
        return pos, uvs, tris, None, textures, np.zeros(1, np.int64)

    def test_texture_outlives_its_session_dir(self):
        import geodesy
        f = geodesy.EnuFrame(39.28, -76.59)
        ground = lambda la, lo: np.zeros(np.shape(la))
        custom = [{"id": 4, "xy": (10.0, 10.0)}]
        with tempfile.TemporaryDirectory() as user_dir:
            cache_dir = os.path.join(user_dir, "temp", "beamngEarth")
            out_dir_a = os.path.join(cache_dir, "AAA")
            os.makedirs(out_dir_a)
            os.makedirs(os.path.join(user_dir, *threedmr.MOD_MATERIALS_REL[:3]))

            with mock.patch("threedmr.fetch_model", return_value=b"glb"), \
                 mock.patch("threedmr.gltf_mesh", side_effect=self._gltf_mesh):
                entries, _radii, _b = bld._custom_tile_entries(f, custom, ground, out_dir_a,
                                                            "/temp/beamngEarth/AAA")

            materials_path = os.path.join(user_dir, *threedmr.MOD_MATERIALS_REL, threedmr.MATERIALS_FILE)
            with open(materials_path) as fh:
                data = json.load(fh)
            color_map = data["threedmr_4"]["Stages"][0]["colorMap"]
            self.assertEqual(color_map, "/temp/beamngEarth/threedmr_cache/threedmr_4.png",
                             "the texture is registered under the persistent cache, not the session dir")
            self.assertEqual(entries[0]["shape"], "/temp/beamngEarth/AAA/threedmr_4.cdae")

            shutil.rmtree(out_dir_a)       # sweep_sessions: an anchor change wipes the session folder

            self.assertTrue(os.path.exists(os.path.join(user_dir, color_map.lstrip("/"))),
                            "the texture the materials.json entry names must still be on disk")
            self.assertFalse(os.path.exists(os.path.join(user_dir, entries[0]["shape"].lstrip("/"))),
                             "only the .cdae lived in the swept session dir - a revisit cache hit re-creates "
                             "that one from its own stored blob, not from here")


class PhotoFillTest(unittest.TestCase):
    def test_big_footprint_fills_from_the_ground_around(self):
        rgb = np.zeros((512, 512, 3), np.uint8)
        rgb[:] = (40, 160, 60)
        mask = np.zeros((512, 512), bool)
        mask[10:500, 10:500] = True         # far wider than the first blur
        rgb[mask] = (200, 200, 200)
        out = bld.fill_photo(rgb, mask, 256.0, 512)
        self.assertTrue(np.allclose(out[mask].astype(int), (40, 160, 60), atol=4), "no black holes, no roof colour")


class StoopStreetTest(unittest.TestCase):
    def test_steps_reach_the_street(self):
        # the house's floor 1 m over the sidewalk (its highest ground): steps all the way down, no white block
        ring = np.array([[0.0, 0.0], [6.0, 0.0], [6.0, 12.0], [0.0, 12.0]])
        spec = bld.plan(ring, {"class": "house"})
        spec.stoop = (0, 3.0)
        m = bld.Mesh()
        bld._stoop(m, spec, ring, 10.0, 11.0, bld._Looks(spec.seed))
        P = m.arrays()[0]
        tops = sorted({round(float(z), 3) for z in P[:, 2] if z > 10.0})
        self.assertAlmostEqual(tops[-1], 11.0 + bld.STOOP_H)
        self.assertLessEqual(tops[0] - 10.0, bld.STOOP_RISE_MAX + 1e-6, "the bottom step one riser over the street")


class BridgePassageTest(unittest.TestCase):
    """A road bridge through a bridge's tower (Tower Bridge): the tower splits round a passage at its bottom."""

    def test_passage(self):
        ring = np.array([[-10, -10], [10, -10], [10, 10], [-10, 10], [-10, -10]], float)
        road = [np.array([[0.0, -50.0], [0.0, 50.0]])]
        R, A, L, M = bld._passages([ring], [{"bridge_masonry": "stone", "height": 40.0}], [None], [9.0], road)
        self.assertEqual(len(R), 3)
        sides = [r for r, m in zip(R, M) if m == 9.0]
        self.assertEqual(len(sides), 2)
        for r in sides:                 # clear of the road's PASSAGE_W
            self.assertGreaterEqual(np.abs(r[:, 0]).min(), bld.PASSAGE_W / 2 - 1e-6)
        self.assertIn(9.0 + bld.PASSAGE_H, M)
        # another building: only with the deck's height, where the deck passes through it (Southern Gate, 22 m, the
        # deck 9 m up: solid under it, the sides, the top); under a viaduct (8 m tall, deck 12 m up) it stays whole
        deck = [(road[0], np.array([12.0, 12.0]))]
        R2, A2, L2, M2 = bld._passages([ring], [{"height": 22.0}], [None], [0.0], road, deck, lambda c: 3.0)
        self.assertEqual(len(R2), 4)
        self.assertIn(9.0 + bld.PASSAGE_CLEAR, M2)
        R4, *_ = bld._passages([ring], [{"height": 8.0}], [None], [0.0], road, deck, lambda c: 3.0)
        self.assertEqual(len(R4), 1)
        R5, *_ = bld._passages([ring], [{"height": 22.0}], [None], [0.0], road)      # (no decks: left whole)
        self.assertEqual(len(R5), 1)
        R3, *_ = bld._passages([ring], [{"bridge_masonry": "stone", "height": 10.0}], ["k"], [47.0], road)
        self.assertEqual(len(R3), 1)

    def test_a_double_deck_bridge_s_way_spans_both_decks(self):
        """The Bay Bridge's W6 tower (bridge_structure, 160 m): its upper deck 64 m up got the way through it, the lower
        one 9 m under it ran into the solid foot under that way (Discord 2026-11-10). With both decks through it the way
        reaches from under the lower one to PASSAGE_CLEAR over the upper one."""
        ring = np.array([[-15, -3], [15, -3], [15, 3], [-15, 3], [-15, -3]], float)
        road = [np.array([[0.0, -50.0], [0.0, 50.0]])]
        decks = [(road[0], np.array([64.0, 64.0]), 20.0), (road[0] + [0.5, 0.0], np.array([55.0, 55.0]), 18.0)]
        R, A, L, M = bld._passages([ring], [{"height": 160.0}], [None], [0.0], road, decks, lambda c: 0.0)
        whole = [(m, a["height"]) for r, a, m in zip(R, A, M) if np.ptp(r[:, 0]) > 29.0]
        sides = [(r, m) for r, m in zip(R, M) if np.ptp(r[:, 0]) < 29.0]
        self.assertEqual([m for m, _h in whole if m == 0.0], [0.0], "one solid foot")
        self.assertLessEqual(dict(whole)[0.0], 55.0 - 1.0, "the foot stops under the lower deck")
        self.assertIn(64.0 + bld.PASSAGE_CLEAR, M, "the whole footprint again over the upper deck's way")
        self.assertEqual(len(sides), 2)
        for r, m in sides:              # (beside both decks, from under the lower one)
            self.assertGreaterEqual(np.abs(r[:, 0]).min(), 10.0 - 1e-6)
            self.assertLessEqual(m, 55.0 - 1.0)

    def test_a_wide_deck_s_passage_is_as_wide_as_the_deck(self):
        """GitHub #1032: the Golden Gate Bridge's north tower, a strut mapped 73-75 m over its base 4 m over the six-lane
        deck: through an 11 m passage its two halves stood over the outer lanes. With the deck's width the way is the
        whole deck and PASSAGE_MARGIN_M either side."""
        ring = np.array([[-20, -12], [20, -12], [20, 12], [-20, 12], [-20, -12]], float)
        road = [np.array([[0.0, -50.0], [0.0, 50.0]])]
        deck = [(road[0], np.array([70.0, 70.0]), 22.0)]
        R, A, L, M = bld._passages([ring], [{"height": 1.7}], ["k"], [73.0], road, deck, lambda c: 0.0)
        sides = [r for r in R if np.abs(r[:, 0]).min() > 1.0]
        self.assertEqual(len(sides), 2)
        for r in sides:
            self.assertGreaterEqual(np.abs(r[:, 0]).min(), 11.0 + bld.PASSAGE_MARGIN_M - 1e-6)
        # a slab at the deck's own level poking up to 0.6 m over it (the Golden Gate's roadway in its tower): cut too
        R3, A3, L3, M3 = bld._passages([ring], [{"height": 1.6}], ["k"], [69.0], road, deck, lambda c: 0.0)
        self.assertGreater(len(R3), 1)
        self.assertFalse(any(np.abs(r[:, 0]).min() < 11.0 for r, m in zip(R3, M3) if m < 70.6 and len(R3) > 1
                             and np.abs(r[:, 0]).max() > 11.0 and np.abs(r[:, 0]).min() < 1.0))
        # two carriageways side by side: one way over both
        deck2 = [(road[0] + [-6.0, 0.0], np.array([70.0, 70.0]), 10.0), (road[0] + [6.0, 0.0], np.array([70.0, 70.0]), 10.0)]
        R2, *_ = bld._passages([ring], [{"height": 1.7}], ["k"], [73.0], [d[0] for d in deck2], deck2, lambda c: 0.0)
        for r in [r for r in R2 if np.abs(r[:, 0]).min() > 1.0]:
            self.assertGreaterEqual(np.abs(r[:, 0]).min(), 11.0 + bld.PASSAGE_MARGIN_M - 1e-6)

    def test_a_tunnel_through_a_portal_building_gets_its_way(self):
        """Fort Pitt Tunnel's east portal building (2026-11-09): on the hill over the mouth, from its lowest ground (a
        portal building's base) up past the tube's floor, it closed the tunnel 20 m before the bridge. With the tube's
        floor as a deck: solid under the floor, the sides of a way over it. Measured from its highest ground (another
        building's base) the floor was under it and it stayed whole."""
        ring = np.array([[-10, -15], [10, -15], [10, 15], [-10, 15], [-10, -15]], float)
        road = [np.array([[0.0, -60.0], [0.0, 60.0]])]
        tube = [(road[0], np.array([244.0, 244.0]), 11.0)]
        ground = lambda c, lowest=False: 200.0 if lowest else 260.0      # (a hillside: 60 m across the footprint)
        R, A, L, M = bld._passages([ring], [{"height": 50.0, "portal": True}], [None], [2.0], road, tube, ground)
        self.assertGreater(len(R), 1)
        self.assertIn(44.0 - 1.5, M)                    # the way's sides from just under the floor
        for r, m in zip(R, M):
            if m >= 42.0:                               # nothing over the floor across the tube
                self.assertGreaterEqual(np.abs(r[:, 0]).min(), 5.5 + bld.PASSAGE_MARGIN_M - 1e-6)
        R2, *_ = bld._passages([ring], [{"height": 50.0}], [None], [2.0], road, tube, ground)
        self.assertEqual(len(R2), 1)                    # (not a portal building: on its highest ground, over the tube)

    def test_walls_over_a_tunnel_stay_out_of_its_lanes(self):
        """New York's ventilation building over the Hugh L. Carey Tunnel's mouth: its footprint's lowest ground is the
        road in the trench, and its walls stood in the lanes down to it. Behind the mouth (Perth) the walls end over
        the tube."""
        ring = np.array([[-20, -15], [20, -15], [20, 15], [-20, 15], [-20, -15]], float)
        road = [np.array([[0.0, -60.0], [0.0, 60.0]])]
        tube = [(road[0], np.array([-3.6, -3.6]), 11.0)]

        def at(lowest):
            return bld._passages([ring], [{"height": 26.0}], [None], [0.0], road, tube,
                                 lambda c, low=False: lowest if low else 3.2)
        R, A, L, M = at(-3.6)
        for r, m in zip(R, M):
            if m <= bld.PASSAGE_FOOT_M:                 # (walls down to the lowest ground: beside the lanes)
                self.assertGreaterEqual(np.abs(r[:, 0]).min(), 5.5 + bld.PASSAGE_MARGIN_M - 1e-6)
        self.assertGreater(max(M), bld.PASSAGE_FOOT_M, "the rest over the way")
        R, A, L, M = at(3.0)
        self.assertEqual((len(R), M), (1, [0.0]), "on the ground over the tube: whole")
        spec = types.SimpleNamespace(foot=A[0]["wall_foot"])
        self.assertLessEqual(bld._foot(spec, bld.SKIRT_LITE_M), 0.2 + 1e-9)
        self.assertEqual(bld._foot(types.SimpleNamespace(foot=None), bld.SKIRT_M), bld.SKIRT_M)
        tube[0] = (road[0], np.array([-30.0, -30.0]), 11.0)
        self.assertNotIn("wall_foot", at(3.0)[1][0], "far over it: as any other")

    def test_ground_pieces(self):
        import geodesy
        f = geodesy.EnuFrame(37.41, -122.21)

        def elev_of(fn):        # ground by the point's east (m) in f
            def elev(la, lo):
                e = f.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)[0]
                return fn(np.asarray(e, np.float64))
            return elev
        gallery = np.array([[0, 0], [1000, 0], [1000, 11], [0, 11], [0, 0]], float)
        trench = elev_of(lambda e: np.where(np.abs(e - 500) < 40, 89.6, 99.7))
        pieces, drop = bld.ground_pieces(f, gallery, 0.0, 0.0, trench)
        self.assertAlmostEqual(drop, 10.1, places=3)       # (the slope its mapped height spans)
        self.assertGreater(len(pieces), 2)
        self.assertAlmostEqual(sum(bld._area2(r) / 2 for r in pieces), 11000.0, delta=1.0)    # the whole of it, no overlap
        for r in pieces:            # at most PIECE_LEN_M long
            self.assertLessEqual(float(np.ptp(r[:, 0])), bld.PIECE_LEN_M + 1.0 + 1e-6)
        # the same cuts whichever tile asks (its rings relative to another corner) and however its outline is drawn
        cuts = sorted(round(float(r[:, 0].max()), 6) for r in pieces)
        shifted, _ = bld.ground_pieces(f, gallery - [512.0, 256.0], 512.0, 256.0, trench)
        self.assertEqual(sorted(round(float(r[:, 0].max()) + 512.0, 6) for r in shifted), cuts)
        redrawn = np.roll(gallery[:-1], 2, axis=0)      # (clean_ring's: counter-clockwise, no closing point)
        flipped, _ = bld.ground_pieces(f, redrawn, 0.0, 0.0, trench)
        self.assertEqual(sorted(round(float(r[:, 0].max()), 6) for r in flipped), cuts)
        # longer than a road tile: in pieces on flat ground too (its far ends are other tiles')
        self.assertGreater(len(bld.ground_pieces(f, gallery, 0.0, 0.0, elev_of(lambda e: 0.002 * e))[0]), 2)
        # left whole: shorter than a tile on flat ground, short, or wide
        mid = np.array([[0, 0], [200, 0], [200, 11], [0, 11], [0, 0]], float)
        self.assertEqual(bld.ground_pieces(f, mid, 0.0, 0.0, elev_of(lambda e: 0.002 * e)), ([mid], 0.0))
        short = np.array([[0, 0], [80, 0], [80, 11], [0, 11], [0, 0]], float)
        self.assertEqual(len(bld.ground_pieces(f, short, 0.0, 0.0, elev_of(lambda e: 0.5 * e))[0]), 1)
        wide = np.array([[0, 0], [1000, 0], [1000, 60], [0, 60], [0, 0]], float)
        self.assertEqual(len(bld.ground_pieces(f, wide, 0.0, 0.0, trench)[0]), 1)

    def test_long_building_on_a_grade_keeps_its_height_over_its_ground(self):
        # the SLAC Klystron Gallery: 18.3 m mapped (lowest ground to top) over a steady grade along it; in pieces, each
        # on its own ground, its height is what is left of that over the grade (~3 m), not 18.3 m over every piece
        import geodesy
        import mapgeom
        f = geodesy.EnuFrame(37.41, -122.21)
        e = np.array([-372.0, 628.0, 628.0, -372.0, -372.0]); n = np.array([120.0, 120.0, 131.0, 131.0, 120.0])
        la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
        cell = mapgeom.Features(layer="buildings", ids=np.array(["w162058026"]), kind=np.full(1, mapgeom.POLYGON, np.uint8),
                                part_off=np.arange(2, dtype=np.int64), ring_off=np.arange(2, dtype=np.int64),
                                coord_off=np.array([0, 5], np.int64), lonlat=np.stack([lo, la], 1).astype(np.float64),
                                attrs={"height": np.array([18.3])})

        def elev(lat, lon):         # 102.6 m at the west end, 0.5 % down to the east (the linac's grade)
            ee = f.geodetic_to_enu(np.asarray(lat), np.asarray(lon), 0.0)[0]
            return 100.74 - 0.015 * (np.asarray(ee, np.float64) + 372.0) + 1.86
        items = bld.tile_buildings(f, 0.0, 0.0, 256.0, 256.0, [cell], elev)
        self.assertGreater(len(items), 2)
        for spec, gmin, gmax in items:
            self.assertAlmostEqual(spec.height, 18.3 - 15.0, delta=0.1)
            self.assertLessEqual(gmax - gmin, 0.015 * bld.PIECE_LEN_M + 0.2)
        # every tile it crosses draws the pieces whose centre is its own (the one by I-280 collidable there, its
        # centre's tile 1.1 km off): each piece once, all of it
        area, n = 0.0, 0
        for tx in range(-2, 3):
            got = bld.tile_buildings(f, 256.0 * tx, 0.0, 256.0 * (tx + 1), 256.0, [cell], elev)
            for spec, _g0, _g1 in got:
                c = spec.ring.mean(0)
                self.assertFalse(np.allclose(spec.ring[0], spec.ring[-1]), "a clean ring, not closed")
                # its whole roof: a closed ring triangulated to half of it (a hole the car's front dropped into)
                self.assertAlmostEqual(sum(bld._area2(spec.ring[list(t)]) / 2 for t in bld.triangulate(spec.ring)),
                                       bld._area2(spec.ring) / 2, delta=0.01)
                self.assertTrue(0 <= c[0] < 256 and 0 <= c[1] < 256, (tx, c))
                area += bld._area2(spec.ring) / 2
            n += len(got)
        self.assertGreaterEqual(n, 1000 / bld.PIECE_LEN_M)
        self.assertAlmostEqual(area, 1000.0 * 11.0, delta=2.0)


class MachineLearnedFootprintTest(unittest.TestCase):
    """Microsoft's machine-learned footprints on a road bridge or on water are its deck or a boat (Tower Bridge's
    river, 2026-10-18); on an island in the river, a building."""

    def test_deck_boat_island(self):
        sq = lambda cx, cy: np.array([[cx - 5, cy - 5], [cx + 5, cy - 5], [cx + 5, cy + 5], [cx - 5, cy + 5]], float)
        bridge = [np.array([[0.0, 50.0], [100.0, 50.0]])]
        river = [(np.array([[0, 0], [100, 0], [100, 100], [0, 100]], float),
                  [np.array([[60, 60], [90, 60], [90, 90], [60, 90]], float)])]
        self.assertTrue(bld._ml_false(sq(20, 50), bridge, None))
        self.assertTrue(bld._ml_false(sq(20, 20), None, river))
        self.assertFalse(bld._ml_false(sq(75, 75), bridge, river))
        self.assertFalse(bld._ml_false(sq(150, 20), bridge, river))

    def test_vehicle_on_a_road(self):
        """GitHub #2: a lorry on a Norwegian trunk road (Microsoft's footprint 4 x 17 m) stood as a white building
        over the lanes; a house beside the road stays."""
        road = [np.array([[0.0, 0.0], [200.0, 0.0]])]
        lorry = np.array([[50, 0.5], [67, 0.5], [67, 4.5], [50, 4.5]], float)      # in the outer lane
        house = np.array([[50, 9], [62, 9], [62, 19], [50, 19]], float)
        self.assertTrue(bld._ml_false(lorry, None, None, road))
        self.assertFalse(bld._ml_false(house, None, None, road))
        self.assertFalse(bld._ml_false(lorry, None, None, None))

    def test_vehicle_in_a_wide_roads_outer_lane(self):
        """I-280 at Cupertino (2026-11-08, Overture aed44c00-9b91-4017-848a-55432a14efa4): Microsoft's 8 x 30 m outline
        of a lorry 7.0 m from the centre line of a 5-lane, 26 m wide carriageway stood as a house in the fast lane
        (ML_ROAD_M alone reached its middle two lanes). With the road's drawn half-width it is on the lanes; a house
        past the road's edge stays, and so does everything ML_ROAD_M did not reach on a road without a width."""
        road = bld.RoadLines([np.array([[0.0, 0.0], [200.0, 0.0]])])
        road.half.append(13.0)
        lorry = np.array([[50, 2.95], [80.1, 2.95], [80.1, 11.05], [50, 11.05]], float)     # centre 7.0 m out
        self.assertTrue(bld._ml_false(lorry, None, None, road))
        house = np.array([[50, 15], [62, 15], [62, 25], [50, 25]], float)                  # centre 20 m out
        self.assertFalse(bld._ml_false(house, None, None, road))
        edge = np.array([[50, 13.0], [62, 13.0], [62, 15.4], [50, 15.4]], float)           # centre 14.2 m out
        self.assertFalse(bld._ml_false(edge, None, None, road), "past half-width + ML_ROAD_EDGE_M")
        self.assertFalse(bld._ml_false(lorry, None, None, [road[0]]), "(no width known: ML_ROAD_M as before)")
        lane = bld.RoadLines([road[0]])
        lane.half.append(2.5)                                                           # a 5 m lane: ML_ROAD_M still
        car = np.array([[50, 1.5], [55, 1.5], [55, 5.5], [50, 5.5]], float)                # centre 3.5 m out
        self.assertTrue(bld._ml_false(car, None, None, lane))
        lane.half[0] = None
        self.assertTrue(bld._ml_false(car, None, None, lane), "(a line without a spec: ML_ROAD_M)")

    def test_vehicle_in_a_bridges_outer_lane(self):
        """GitHub #1709, NH34's flyover at Sikandarabad: a lorry's 9 x 2.5 m outline 2.3 m right of a 3-lane deck's
        centre line (half-width 5.25 m) stood as a building: the line runs beside it, not 6 m through it (ML_BRIDGE_M),
        and road_lines holds only the roads' ground parts. With the deck's half-width it is on the lanes; a house past
        the deck's edge stays, and a line without a width (a plain list, a footbridge) drops nothing beside it."""
        deck = bld.RoadLines([np.array([[0.0, 0.0], [200.0, 0.0]])])
        deck.half.append(5.25)
        lorry = np.array([[50, -3.55], [59, -3.55], [59, -1.05], [50, -1.05]], float)       # centre 2.3 m right
        self.assertTrue(bld._ml_false(lorry, deck, None, bld.RoadLines()))
        self.assertFalse(bld._ml_false(lorry, [deck[0]], None, bld.RoadLines()), "(a plain line: the 6 m test alone)")
        house = np.array([[50, -16], [62, -16], [62, -8], [50, -8]], float)                 # centre 12 m out
        self.assertFalse(bld._ml_false(house, deck, None, bld.RoadLines()))
        foot = bld.RoadLines([deck[0]])
        foot.half.append(None)
        self.assertFalse(bld._ml_false(lorry, foot, None, bld.RoadLines()), "(no deck width: not a road's lanes)")


    def test_in_a_median(self):
        """GitHub #90: a 10 x 9 m footprint between the carriageways of Moscow's Bolshaya Tulskaya (7.6 m from each)
        stood as a house in the road; a house between two streets of a block stays, as does one beside a single road."""
        sq = lambda cx, cy: np.array([[cx - 5, cy - 4.5], [cx + 5, cy - 4.5], [cx + 5, cy + 4.5], [cx - 5, cy + 4.5]],
                                     float)
        dual = [np.array([[0.0, 7.6], [200.0, 7.6]]), np.array([[200.0, -7.6], [0.0, -7.6]])]
        self.assertTrue(bld._ml_false(sq(100, 0), None, None, dual))
        block = [np.array([[0.0, 30.0], [200.0, 30.0]]), np.array([[0.0, -30.0], [200.0, -30.0]])]
        self.assertFalse(bld._ml_false(sq(100, 0), None, None, block))
        self.assertFalse(bld._ml_false(sq(100, 0), None, None, dual[:1]))
        crossing = [np.array([[0.0, 7.6], [200.0, 7.6]]), np.array([[100.0 - 7.6, -100.0], [100.0 - 7.6, -50.0]])]
        self.assertFalse(bld._ml_false(sq(100, 0), None, None, crossing), "(a corner between two crossing streets)")


class BridgeStructureTest(unittest.TestCase):
    """A bridge's tower (Overture bridge_structure: the Queensboro Bridge's, 33 x 4.6 x 110 m) is an open steel frame
    the decks run through, not a glass tower (2026-10-17)."""

    def test_part_on_a_bridge_support_is_painted_steel(self):
        """A building part over a mapped bridge support (the Golden Gate Bridge's towers): a plain box in the
        support's paint, not a glass tower; it builds (its roof look too: a KeyError dropped the whole road tile)."""
        ring = np.array([[0.0, 0.0], [6.0, 0.0], [6.0, 6.0], [0.0, 6.0]])
        sp = bld.plan(ring, {"class": "", "height": 225.0, "bridge_part": "orange"})
        self.assertEqual(sp.facade, f"{bld.STEEL}|orange")
        self.assertFalse(sp.windows)
        self.assertIsNotNone(bld.build([(sp, 0.0, 0.0)]))
        sup = [(ring * 2 - 3, "orange")]
        self.assertEqual(bld._on_support(ring, sup), "orange")
        self.assertIsNone(bld._on_support(ring + 50, sup))

    def ring(self, hl, hw):
        return np.array([[-hl, -hw], [hl, -hw], [hl, hw], [-hl, hw]], np.float64)

    def test_thin_tower_is_two_legs_and_top_beams(self):
        spec = bld.plan(self.ring(16.7, 2.3), {"class": "bridge_structure", "height": 110.0})
        self.assertEqual(spec.cls, "bridge_structure")
        self.assertFalse(spec.door)
        P, UV, T, M, mats, C = bld.build([(spec, 5.0, 6.0)])
        c = P[T].mean(1)
        low = c[:, 2] < 5.0 + bld.STEEL_TOP_SHARE * 110.0 - 1.0
        self.assertTrue((np.abs(c[low, 0]) > 16.7 - 2 * 2.3 - 0.01).all(), "below the top only the legs at the ends")
        self.assertAlmostEqual(P[:, 2].max(), 115.0, places=3)
        self.assertEqual(bld.collider_boxes([(spec, 5.0, 6.0)], 0.0, 0.0), [], "driven through")
        Pc = bld.collision_mesh([(spec, 5.0, 6.0)])[0]
        self.assertTrue((np.abs(Pc[:, 0]) > 16.7 - 2 * 2.3 - 0.01).all(), "it collides at its legs only")

    def test_small_footprint_is_a_pier(self):
        spec = bld.plan(self.ring(3.0, 2.0), {"class": "bridge_structure", "height": 12.0})
        P = bld.build([(spec, 0.0, 0.0)])[0]
        self.assertAlmostEqual(P[:, 2].max(), 12.0, places=3)



class StoopTest(unittest.TestCase):
    def test_steps_reach_the_lowest_ground(self):
        # a row house on a street falling 1.5 m along it: its front steps go down to the lowest ground (they floated)
        spec = bld.plan(rect(0, 0, 6, 14), {"class": "house"}, 1, 39.28, -76.59)
        spec.roof, spec.band, spec.stoop = "flat", bld.BAND_BRICK, (0, 3.0)
        P, UV, T, M, mats, C = bld.build([(spec, 10.0, 11.5)])
        front = (P[:, 1] < 0.0) & (P[:, 1] > -2.0)          # out from the wall y = 0 (edge 0 runs along +x)
        self.assertTrue(front.any())
        self.assertLessEqual(P[front, 2].min(), 10.0 - 0.3 + 1e-6)


class PortalSkipTest(unittest.TestCase):
    def test_a_service_tunnel_lifts_no_building(self):
        # GitHub #60: a 15 m drive-through (a service road tunnel) under an Oklahoma City church floated it 10 m up
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_roads import features, FRAME
        f = features([[(-100, 0), (100, 0)], [(-100, 50), (100, 50)]], ["service", "secondary"],
                     flags=[(0, "is_tunnel", 0.4, 0.6), (1, "is_tunnel", 0.4, 0.6)], ids=["dock", "street"])
        lines = bld.tunnel_lines(FRAME, [f], -128.0, -128.0)
        self.assertEqual(len(lines), 1, "the street's tunnel only")
        self.assertAlmostEqual(float(lines[0][:, 1].mean()), 50.0 + 128.0, delta=0.5)


class TollBoothTest(unittest.TestCase):
    """A toll plaza's islands (low mapped "buildings") with booths on them are West Coast USA's toll booth (the user's
    report at the Golden Gate, 2026-10-21: bare boxes on slabs)."""

    @staticmethod
    def box(cx, cy, length, width, angle_deg):
        u = np.array([math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))])
        v = np.array([-u[1], u[0]])
        c = np.array([cx, cy])
        return np.array([c - u * length / 2 - v * width / 2, c + u * length / 2 - v * width / 2,
                         c + u * length / 2 + v * width / 2, c - u * length / 2 + v * width / 2])

    def test_island_with_booth_becomes_the_stock_booth(self):
        island = bld.Spec(ring=self.box(50, 50, 16, 1.5, 40), height=0.2, min_h=0.0, cls="")
        booth = bld.Spec(ring=self.box(50.5, 50.4, 3, 1.5, 40), height=4.75, min_h=0.0, cls="")
        plaza = bld.Spec(ring=self.box(50, 50, 34, 8, 40), height=0.01, min_h=0.0, cls="")
        house = bld.Spec(ring=self.box(90, 90, 10, 8, 0), height=6.0, min_h=0.0, cls="")
        isl = [bld.oriented_box(island.ring)]
        items = bld._toll_mark([(island, 1.0, 1.2), (booth, 1.0, 1.2), (plaza, 1.0, 1.2), (house, 1.0, 1.5)],
                                     isl)
        self.assertEqual([s for s, _, _ in items], [island, plaza, house], "the booth on the island left out")
        self.assertEqual(island.cls, "toll_booth")
        self.assertEqual(plaza.cls, "", "a plaza's flat footprint round the islands stays as it is")
        rows = bld.toll_booth_rows(items, 100.0, 200.0)
        self.assertEqual(len(rows), 1)
        g, x, y, z, yaw = rows[0][:5]
        self.assertEqual(g, bld.G_TOLLBOOTH)
        self.assertAlmostEqual(x, 150.0, places=1)
        self.assertAlmostEqual(y, 250.0, places=1)
        self.assertAlmostEqual(z, 1.0)
        self.assertAlmostEqual(yaw, 310.0, places=0, msg="its local y along the island (40 deg): yaw 40 - 90")
        self.assertIsNone(bld.build([(island, 1.0, 1.2)]), "the island itself not built")



class RoadLinesTest(unittest.TestCase):
    def test_directed_service_lanes_require_consistent_one_way_coverage(self):
        from test_roads import FRAME, features, rules
        for spans, expected in (
            ([(0, 1., 0., .3)], 0),
            ([(0, 1., 0., .5), (0, -1., .5, 1.)], 0),
            ([(0, 1., 0., .3), (0, 1., .5, 1.)], 0),
            ([(0, -1., .4, 1.), (0, -1., 0., .4)], -1),
            ([(0, 1., 0., 1.)], 1),
        ):
            with self.subTest(spans=spans):
                f = features([[(10, 20), (80, 20)]], ["service"])
                f.rules["oneway"] = rules(spans, "float")
                lines = bld.road_lines(FRAME, [f], 0., 0., classes={"service"}, directed=True)
                self.assertEqual(len(lines), int(bool(expected)))
                if expected:
                    self.assertEqual(np.sign(lines[0][-1,0]-lines[0][0,0]), expected)

    def test_a_road_with_a_bridge_in_it_keeps_its_ground_pieces(self):
        """A motorway segment with a short overpass in it (the A7, GitHub #239): its pieces on the ground are public
        road lines (they were left out whole, and lorries machine-learned as buildings stood on its lanes)."""
        from test_roads import FRAME, features
        f = features([[(-100, 128), (356, 128)]], ["motorway"], levels=[(0, 1.0, 0.45, 0.5)],
                     flags=[(0, "is_bridge", 0.45, 0.5)])
        lines = bld.road_lines(FRAME, [f], 0.0, 0.0)
        self.assertEqual(len(lines), 2, "the two ground pieces either side of the bridge")
        xs = np.concatenate([ln[:, 0] for ln in lines])
        self.assertFalse(((xs > 110) & (xs < 120)).any(), "nothing on the bridge's stretch")
        ring = np.array([[20, 126.8], [35, 126.8], [35, 129.2], [20, 129.2], [20, 126.8]], np.float64)
        self.assertTrue(bld._ml_false(ring, [], [], lines), "a lorry-sized outline on its lanes: not a building")
        self.assertEqual(len(lines.half), len(lines), "a half-width per line")

    def test_a_machine_learned_outline_on_a_racetrack_is_not_a_building(self):
        """Laguna Seca under the Perimeter Road's bridge: Microsoft's 49 x 12 m outline
        along the track (its lanes and the pit wall's shadow) stood as a 5.5 m building across it. The ML test's lines
        (ML_ROAD_CLASSES) hold the raceway; the public roads' (roads_xy: lifts, sites, passages) do not."""
        from test_roads import FRAME, features
        f = features([[(-100, 128), (356, 128)]], ["raceway"])
        self.assertEqual(bld.road_lines(FRAME, [f], 0.0, 0.0), [], "a racetrack is no public road")
        lines = bld.road_lines(FRAME, [f], 0.0, 0.0, classes=bld.ML_ROAD_CLASSES)
        self.assertEqual(len(lines), 1)
        strip = np.array([[48.7, 125.2], [48.7, 137.5], [24.3, 137.0], [-0.2, 136.5], [-0.2, 125.0], [19.0, 125.5],
                          [18.5, 133.2], [47.7, 133.6]], np.float64)
        self.assertTrue(bld._ml_false(strip, [], [], lines))
        house = np.array([[20, 150], [32, 150], [32, 160], [20, 160]], np.float64)
        self.assertFalse(bld._ml_false(house, [], [], lines), "a hut beside the track stays")
        # the road tiles' and the far tiles' buildings ask with them
        src = Path(bld.__file__).read_text(encoding="utf-8")
        self.assertEqual(src.count("classes=ML_ROAD_CLASSES"), 2)

    def test_lines_carry_the_drawn_half_width(self):
        """road_lines' half-widths are road_specs' width / 2 (a 26 m carriageway: 13 m), and the I-280 lorry's outline
        7 m off its centre line is left out with them (ML_ROAD_EDGE_M)."""
        from test_roads import FRAME, features
        f = features([[(-100, 128), (356, 128)], [(-100, 60), (356, 60)]], ["motorway", "residential"],
                     widths=[(0, 26.0)])
        lines = bld.road_lines(FRAME, [f], 0.0, 0.0)
        self.assertEqual(len(lines), 2)
        self.assertAlmostEqual(lines.half[0], 13.0, places=3)
        self.assertLess(lines.half[1], 13.0, "the street its own (narrower) width")
        lorry = np.array([[20, 131], [50.1, 131], [50.1, 139.1], [20, 139.1], [20, 131]], np.float64)
        self.assertTrue(bld._ml_false(lorry, [], [], lines))
        self.assertFalse(bld._ml_false(lorry, [], [], list(lines)), "(the plain lines: ML_ROAD_M alone missed it)")

    def test_bridge_lines_carry_the_decks_half_width(self):
        """bridge_lines' half-widths are the decks' (bridge_specs' width / 2) for the public roads' bridges, and the
        NH34 lorry 2.3 m right of a 3-lane trunk deck's centre line is left out with them (GitHub #1709); road_lines
        has no line on the deck at all."""
        from test_roads import FRAME, features
        f = features([[(-100, 128), (356, 128)], [(-100, 200), (356, 200)]], ["trunk", "residential"],
                     widths=[(0, 10.5)], levels=[(0, 1.0, 0.0, 1.0), (1, 1.0, 0.0, 1.0)],
                     flags=[(0, "is_bridge", 0.0, 1.0), (1, "is_bridge", 0.0, 1.0)])
        decks = bld.bridge_lines(FRAME, [f], 0.0, 0.0)
        self.assertEqual(len(decks), 2)
        self.assertEqual(len(decks.half), 2, "a half-width per line")
        self.assertAlmostEqual(decks.half[0], 5.25, places=3)
        self.assertLess(decks.half[1], 5.25, "the street's own (narrower) deck")
        roads = bld.road_lines(FRAME, [f], 0.0, 0.0, classes=bld.ML_ROAD_CLASSES)
        self.assertEqual(len(roads), 0, "(no ground part)")
        y = float(decks[0][:, 1].mean()) - 2.3
        lorry = np.array([[20, y - 1.25], [29, y - 1.25], [29, y + 1.25], [20, y + 1.25], [20, y - 1.25]], np.float64)
        self.assertTrue(bld._ml_false(lorry, decks, [], roads))
        self.assertFalse(bld._ml_false(lorry, list(decks), [], roads), "(the plain lines: the 6 m test missed it)")



class SteepMachineLearnedTest(unittest.TestCase):
    """GitHub #242: machine-learned outlines on a volcano's bare slopes (rocks, shadows) are left out; huts are not."""
    def ring(self, x=100.0, y=100.0, s=6.0):
        return np.array([[x, y], [x + s, y], [x + s, y + s], [x, y + s], [x, y]], np.float64)

    def test_slope_and_access(self):
        r = self.ring()
        flat = np.full(5, 10.0)
        steep30 = 10.0 + np.tan(np.radians(30)) * r[:, 0]       # 30 deg rising east
        steep40 = 10.0 + np.tan(np.radians(40)) * r[:, 0]
        far = [np.array([[0.0, 0.0], [0.0, 10.0]])]             # a path ~140 m away
        near = [np.array([[90.0, 0.0], [90.0, 300.0]])]          # a path 13 m away
        self.assertFalse(bld._ml_steep(r, flat, far), "flat: kept")
        self.assertTrue(bld._ml_steep(r, steep30, far), "30 deg, no way near: out")
        self.assertFalse(bld._ml_steep(r, steep30, near), "30 deg beside a path: kept (a hut on the trail)")
        self.assertTrue(bld._ml_steep(r, steep40, near), "40 deg: out wherever it is")
        self.assertTrue(bld._ml_steep(r, steep30, []), "no ways at all")




class FarLampTest(unittest.TestCase):
    """The far and skyline tiles' street lamps (buildings.far_lamps; the user, 2026-10-27: "extend the street and
    window lights as far as the buildings render"): town streets in built-up squares, at the region's spacing; every
    ramp; nothing in empty country."""

    def test_far_lamps(self):
        import furniture
        from test_roads import features, rules, FRAME
        f = features([[(-100, 50), (400, 50)], [(-100, 150), (400, 150)]], ["residential", "motorway"])
        f.rules["subclass"] = rules([(1, "link")])
        ground = lambda la, lo: np.zeros(np.shape(la))          # noqa: E731
        lamps = bld.far_lamps(FRAME, [f], 0.0, 0.0, 256.0, {(0, 0)}, ground)
        res = [p for p in lamps if abs(p[1] - 50) < 10]
        ramp = [p for p in lamps if abs(p[1] - 150) < 10]
        gaps = np.diff(sorted(p[0] for p in res))
        self.assertTrue(np.allclose(gaps, furniture.LAMP_SPACING["residential"][0], atol=0.5), gaps)
        self.assertTrue(all(p[2] == bld.FAR_LAMP_Z for p in lamps))
        self.assertGreater(len(ramp), 3)
        na = [p for p in bld.far_lamps(FRAME, [f], 0.0, 0.0, 256.0, {(0, 0)}, ground, "na") if abs(p[1] - 50) < 10]
        self.assertLess(len(na), len(res), "North America: sparser")
        empty = bld.far_lamps(FRAME, [f], 0.0, 0.0, 256.0, set(), ground)
        self.assertEqual(empty, [], "no built-up square: none, the ramp's either (nothing to light past)")
        country = bld.far_lamps(FRAME, [f], 0.0, 0.0, 256.0, {(5, 5)}, ground)
        self.assertTrue(country and all(abs(p[1] - 150) < 10 for p in country), "elsewhere built-up: the ramp only")

    def test_skyline_windows(self):
        spec = bld.plan(rect(0, 0, 30, 20), {"class": "", "height": 30.0}, 0)
        (P, UV, T, M, mats, C), = bld._sky_mesh([(spec, 0.0, 0.0)])
        wall = mats.index(bld.SKY_WALL)
        self.assertIn(wall, set(M.tolist()), "the walls take the night window map")
        self.assertGreater(float(np.ptp(UV[:, 0])), 0.1, "spread along the walls")




class MappedRoofShapesTest(unittest.TestCase):
    """roof:shape forms drawn as what they are, not bent to a gable or a hip."""
    SHAPES = ("skillion", "half-hipped", "pyramidal", "mansard", "gambrel")

    def spec(self, shape, seed=None):
        ring = np.array([[0.0, 0.0], [14.0, 0.0], [14.0, 9.0], [0.0, 9.0]])
        return bld.plan(ring, {"class": "house", "roof_shape": shape, "height": 11.0}, lat=50.0, lon=9.0, look=seed)

    def faces(self, spec):
        P, _, T, *_ = bld.build([(spec, 0.0, 0.0)])
        return P[T]

    def test_the_mapped_shape_is_kept(self):
        for shape in self.SHAPES:
            self.assertEqual(self.spec(shape).roof, shape)

    def test_the_mapped_height_is_the_ridge(self):
        for shape in self.SHAPES + ("gabled",):
            s = self.spec(shape)
            rise = bld.roof_rise(s.roof, bld.oriented_box(s.ring)[3], bld.roof_pitch(s))
            self.assertAlmostEqual(s.height + rise, 11.0, delta=0.01, msg=shape)
            self.assertAlmostEqual(self.faces(s)[:, :, 2].max(), 11.0, delta=0.15, msg=shape)

    # (the faces as drawn: shells.close's bottom caps face down by design, the watertight PR)
    @unittest.mock.patch("shells.close", lambda P, T, TM=None, per_vertex=(), **k: (P, T, TM, list(per_vertex)))
    def test_every_face_looks_outwards(self):
        for shape in self.SHAPES:
            for seed in (0.2, 0.8):
                s = self.spec(shape, seed)
                f = self.faces(s)
                f = f[f[:, :, 2].min(1) >= s.height - 0.5]          # the roof and the walls under it
                n = np.cross(f[:, 1] - f[:, 0], f[:, 2] - f[:, 0])
                f, n = f[np.linalg.norm(n, axis=1) > 1e-6], n[np.linalg.norm(n, axis=1) > 1e-6]
                out = (f.mean(1) - np.array([7.0, 4.5, 0.0]))[:, :2]
                ok = (n[:, 2] > 1e-6) | ((n[:, :2] * out).sum(1) > 0)
                self.assertTrue(ok.all(), f"{shape}: {int((~ok).sum())} of {len(ok)} faces look inwards")

    def test_each_form_is_its_own_shape(self):
        tops = {}
        for shape in self.SHAPES + ("gabled", "hipped"):
            f = self.faces(self.spec(shape, 0.2))
            v = np.unique(np.round(f.reshape(-1, 3), 2), axis=0)
            tops[shape] = len(v)
        self.assertEqual(len({tops[s] for s in ("pyramidal", "mansard", "half-hipped")}), 3, tops)

    def test_a_lean_to_rises_from_one_wall_to_the_other(self):
        lows = []
        for seed in (0.2, 0.8):
            s = self.spec("skillion", seed)
            f = self.faces(s).reshape(-1, 3)
            top = f[np.argmax(f[:, 2])]
            lows.append(top[1] > 4.5)
        self.assertEqual(set(lows), {True, False}, "the high side differs from building to building")

    def test_a_nearly_square_house_can_be_a_pyramid(self):
        ring = np.array([[0.0, 0.0], [9.0, 0.0], [9.0, 9.0], [0.0, 9.0]])
        s = bld.plan(ring, {"class": "house", "roof_shape": "pyramidal"}, lat=50.0, lon=9.0)
        f = self.faces(s).reshape(-1, 3)
        top = f[np.argmax(f[:, 2])]
        self.assertAlmostEqual(top[0], 4.5, delta=0.01)
        self.assertAlmostEqual(top[1], 4.5, delta=0.01)


class IndustrialLandTest(unittest.TestCase):
    """Plain buildings on industrial / port land are industrial (a refinery's stores, not houses with porches)."""

    def test_land_makes_plain_buildings_industrial(self):
        ring = np.array([[0, 0], [14, 0], [14, 10], [0, 10]], float)
        def pitched(attrs):
            return sum(bld.plan(ring + k * 0.37, dict(attrs), 1, 51.88, 4.37).roof not in ("flat", "dome")
                       for k in range(60))
        self.assertGreater(pitched({}), 0, "a small unclassified building: some pitched roofs")
        self.assertEqual(pitched({"_land": "industrial"}), 0, "on industrial land: flat, industrial")
        self.assertGreater(pitched({"class": "house", "_land": "industrial"}), 0, "a mapped house stays a house")

    def test_rings_and_tile_tagging(self):
        class Land:
            kind = np.array([3, 3])
            ids = np.array([1, 2])
            attrs = {"class": np.array(["industrial", "residential"], object)}
            def parts(self, i):
                return [[np.zeros((4, 2))]]
        import mapgeom
        sq = np.array([[-100, -100], [400, -100], [400, 400], [-100, 400]], float)
        orig = mapgeom.enu_xy
        mapgeom.enu_xy = lambda f, frame, pts: (sq[:, 0], sq[:, 1])
        try:
            rings = bld.industrial_rings(None, [Land()], 0.0, 0.0)
        finally:
            mapgeom.enu_xy = orig
        self.assertEqual(len(rings), 1, "the industrial area only")


class GreenhouseTest(unittest.TestCase):
    """A greenhouse is glazing: a Venlo block 6 m to the gutter under a flat roof, a garden one a small glass gable."""

    def test_venlo_block_and_garden_greenhouse(self):
        big = np.array([[0, 0], [200, 0], [200, 120], [0, 120]], float)
        sp = bld.plan(big, {"class": "greenhouse"}, 0, 52.01, 4.26)
        self.assertEqual((sp.cls, sp.roof, sp.height), ("greenhouse", "flat", bld.GREENHOUSE_H))
        self.assertTrue(sp.facade.startswith(bld.GLASSHOUSE) and sp.roof_mat == sp.facade)
        self.assertFalse(sp.windows)
        small = np.array([[0, 0], [6, 0], [6, 3.5], [0, 3.5]], float)
        g = bld.plan(small, {"class": "greenhouse"}, 0, 52.01, 4.26)
        self.assertEqual((g.roof, g.height), ("gabled", bld.GREENHOUSE_SMALL_H))
        self.assertEqual(bld.plan(big, {"class": "greenhouse", "height": 7.5}, 0, 52.01, 4.26).height, 7.5)

    def test_the_aerial_sets_the_tone(self):
        big = np.array([[0, 0], [200, 0], [200, 120], [0, 120]], float)
        dark = bld.plan(big, {"class": "greenhouse", "_roof_photo": (0.30, 0.32, 0.33)}, 0, 52.01, 4.26)
        white = bld.plan(big, {"class": "greenhouse", "_roof_photo": (0.85, 0.86, 0.86)}, 0, 52.01, 4.26)
        self.assertLess(bld.LOOKS[dark.facade][1][0], 0.5)
        self.assertGreater(bld.LOOKS[white.facade][1][0], 0.95)
        self.assertIn(bld.GLASSHOUSE, bld.MATERIALS)


class SpireTest(unittest.TestCase):
    """A slender steel part is a mast; a pyramidal roof rising several times its half span is a spire at full height
    (One World Trade Center's mast: 5 x 5 m, 121 m, roof:height 80); the skyline keeps parts and pyramidal crowns."""

    def test_mast_and_spire(self):
        ring = np.array([[0, 0], [5, 0], [5, 5], [0, 5]], float)
        sp = bld.plan(ring, {"class": "commercial", "height": 121.0, "facade_material": "metal",
                             "roof_shape": "pyramidal", "roof_height": 80.0}, 0, 40.713, -74.013)
        self.assertEqual((sp.cls, sp.roof, sp.windows), ("mast", "pyramidal", False))
        self.assertAlmostEqual(sp.height + 2.5 * math.tan(math.radians(sp.pitch)), 121.0, places=1)
        stone = bld.plan(np.array([[0, 0], [6, 0], [6, 6], [0, 6]], float),
                         {"class": "church", "height": 30.0, "facade_material": "stone"}, 0, 48.1, 11.5)
        self.assertNotEqual(stone.cls, "mast", "a stone bell tower is not steel")
        house = bld.mapped_pitch("gabled", 4.0, 30.0)
        self.assertEqual(house, bld.MAPPED_PITCH[1], "a 30 m gable on a house: still capped")

    def test_skyline_pyramid(self):
        ring = np.array([[0, 0], [5, 0], [5, 5], [0, 5]], float)
        sp = bld.plan(ring, {"class": "commercial", "height": 121.0, "facade_material": "metal",
                             "roof_shape": "pyramidal", "roof_height": 80.0}, 0, 40.713, -74.013)
        (P, *_), = bld._sky_mesh([(sp, 0.0, 0.0)])
        self.assertAlmostEqual(float(np.max(np.asarray(P)[:, 2])), 121.0, places=0)


class WaterTankTest(unittest.TestCase):
    """New York's mid-rise flat roofs carry cedar water tanks on steel legs (water_tank / _water_tank); nowhere else."""

    def test_rule_and_mesh(self):
        ring = np.array([[0, 0], [30, 0], [30, 20], [0, 20]], float)
        specs = [bld.plan(ring + i * 0.37, {"class": "apartments", "num_floors": 12, "seed_id": str(i)}, 1,
                          40.718, -73.999) for i in range(120)]
        share = np.mean([bld.water_tank(sp, 40.718, -73.999, 600.0) for sp in specs])
        self.assertTrue(0.35 < share < 0.75, share)
        self.assertFalse(any(bld.water_tank(sp, 48.85, 2.35, 600.0) for sp in specs), "Paris: none")
        low = bld.plan(ring, {"class": "house", "num_floors": 2}, 0, 40.718, -73.999)
        self.assertFalse(bld.water_tank(low, 40.718, -73.999, 600.0), "two storeys: none")
        glass = bld.plan(ring, {"class": "office", "num_floors": 20, "facade_material": "glass"}, 0, 40.718, -73.999)
        self.assertFalse(bld.water_tank(glass, 40.718, -73.999, 600.0), "a curtain wall: none")
        sp = next(sp for sp in specs if bld.water_tank(sp, 40.718, -73.999, 600.0))
        sp.min_h, sp.tank = 0.0, True
        (row,) = bld.tank_rows([(sp, 10.0, 10.5)], 100.0, 200.0)
        self.assertEqual(row[0], "rooftank")
        self.assertAlmostEqual(row[3], bld.base_z(sp, 10.0, 10.5) + sp.height, places=1)
        self.assertTrue(100.0 < row[1] < 131.0 and 200.0 < row[2] < 221.0, row)


class TowerMetalTest(unittest.TestCase):
    """A tower's metal is a curtain wall, a supertall with no material one too (New York by Gehry was a brown plaster
    sheet and a corrugated shed); a shed's metal stays sheeting."""

    def test_tower_metal(self):
        ring = np.array([[0, 0], [40, 0], [40, 30], [0, 30]], float)
        def look(**at):
            return bld.plan(ring, dict(at, **{"class": "apartments"}), 0, 40.711, -74.0058, dense=True).facade
        self.assertTrue(look(facade_material="metal", height=200.0).startswith(bld.OFFICE))
        self.assertTrue(look(height=271.0).startswith(bld.OFFICE))
        self.assertTrue(look(facade_material="metal", height=8.0).startswith(bld.METALWALL))
        self.assertFalse(look(height=40.0).startswith(bld.OFFICE))


if __name__ == "__main__":
    unittest.main()


class PyramidTest(unittest.TestCase):
    def test_a_mapped_pyramid_is_a_pyramid(self):
        # GitHub #47: Menkaure's pyramid (66 m, roof pyramidal 66 m high) was a 66 m box with windows
        s = bld.plan(rect(0, 0, 100, 100), {"class": "", "height": 66.0, "roof_shape": "pyramidal",
                                            "roof_height": 66.0}, 0, 29.97, 31.13)
        self.assertEqual((s.cls, s.roof), ("pyramid", "hipped"))
        P = bld.build([(s, 0.0, 0.0)])[0]
        self.assertAlmostEqual(float(np.max(P[:, 2])), 66.0, delta=2.0)
        house = bld.plan(rect(0, 0, 8, 8), {"class": "house", "roof_shape": "pyramidal", "height": 8.0,
                                            "roof_height": 3.0}, 0, 29.97, 31.13)
        self.assertNotEqual(house.cls, "pyramid", "a house's pyramidal roof: a house")


class ElevatorTest(unittest.TestCase):
    def test_a_tall_slender_footprint_in_a_plains_town_is_a_grain_elevator(self):
        # Strasburg, CO: two 25 m tall footprints by the railroad came out as 8-storey brick apartments
        s = bld.plan(rect(0, 0, 11, 11), {"class": "", "height": 25.0}, 0, 39.73, -104.35, town=True)
        self.assertEqual(s.cls, "elevator")
        self.assertTrue(s.plain)
        self.assertFalse(s.windows)
        P = bld.build([(s, 0.0, 0.0)])[0]          # (a roof look without its tint failed the whole road tile)
        self.assertAlmostEqual(float(np.max(P[:, 2])), 25.0, delta=0.5)
        city = bld.plan(rect(0, 0, 11, 11), {"class": "", "height": 25.0}, 0, 39.73, -104.35)
        self.assertNotEqual(city.cls, "elevator", "in a city: a tower")
        motel = bld.plan(rect(0, 0, 50, 30), {"class": "", "height": 15.0}, 0, 39.73, -104.35, town=True)
        self.assertNotEqual(motel.cls, "elevator", "a long low block")
        floors = bld.plan(rect(0, 0, 11, 11), {"class": "", "height": 25.0, "num_floors": 8}, 0, 39.73, -104.35,
                          town=True)
        self.assertNotEqual(floors.cls, "elevator", "mapped with floors: a building of floors")


class RoadAcrossTest(unittest.TestCase):
    def test_a_narrow_footprint_across_a_road_is_over_it(self):
        # GitHub #48: the 69th Street station's 3 m wide shelters across the Dan Ryan (a road runs only their width
        # inside them, under ROAD_THROUGH_M)
        shelter = rect(-18, -1.5, 36, 3)
        across = [np.array([(0.0, -50.0), (0.0, 50.0)])]
        self.assertLess(bld.road_through(shelter, across), bld.ROAD_THROUGH_M)
        self.assertTrue(bld.road_across(shelter, across))
        self.assertFalse(bld.road_across(shelter, [np.array([(-50.0, 10.0), (50.0, 10.0)])]), "a road beside it")
        self.assertFalse(bld.road_across(shelter, [np.array([(25.0, -50.0), (25.0, 50.0)])]), "a road past its end")
        self.assertFalse(bld.road_across(rect(-18, -10, 36, 20), across), "a wide one: road_through decides")

    def test_a_long_shelter_is_a_canopy_not_a_barn(self):
        s = bld.plan(rect(0, 0, 11, 140), {"class": "shelter"}, 0, 41.77, -87.63)
        self.assertEqual(s.floors, 1)
        self.assertLess(s.height, 5.0)


class CurvatureTest(unittest.TestCase):
    def test_ground_in_the_anchor_frame(self):
        # 8 km from the anchor's origin the ground (h = 100 m everywhere) lies d^2 / 2R = ~5 m lower in the frame, as the
        # terrain and the roads have it: the building stands on that (it floated 5 m, Santa Maria Val Muestair 2026-10-18)
        import geodesy
        f = geodesy.EnuFrame(46.53, 10.45)
        x0, y0 = 0.0, 8000.0

        def ll(x, y, w, d):
            e = np.array([x, x + w, x + w, x, x]) + x0; n = np.array([y, y, y + d, y + d, y]) + y0
            la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
            return np.stack([lo, la], 1)
        b = Feats(["B"], [ll(10, 10, 20, 15)], **{"class": ["house"], "height": [8.0]})
        items = bld.tile_buildings(f, x0, y0, x0 + 256, y0 + 256, [b], lambda la, lo: np.full(np.shape(la), 100.0))
        (spec, gmin, gmax), = items
        r = np.hypot(x0 + 20, y0 + 17)
        self.assertAlmostEqual(gmin, 100.0 - r * r / (2 * 6371000.0), delta=0.2)

    def test_a_flat_area_is_not_a_building(self):
        # the Golden Gate toll plaza's 0.01 m footprint drew a slab with a rim round the booths (2026-10-21)
        import geodesy
        f = geodesy.EnuFrame(37.807, -122.476)

        def ll(x, y, w, d):
            e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
            la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
            return np.stack([lo, la], 1)
        b = Feats(["P", "K"], [ll(10, 10, 30, 30), ll(100, 100, 10, 10)], **{"class": ["", ""], "height": [0.01, 0.2]})
        items = bld.tile_buildings(f, 0.0, 0.0, 256.0, 256.0, [b], lambda la, lo: np.full(np.shape(la), 5.0))
        self.assertEqual([round(bld._area2(s.ring) / 2) for s, _, _ in items], [100], "the plaza left out, the 0.2 m one kept")


class PhotoMaskTest(unittest.TestCase):
    """photo_mask: the buildings over a ground photo's square, grown; one piece per id across the cells."""

    def setUp(self):
        import geodesy
        self.f = geodesy.EnuFrame(39.28, -76.59)

    def cell(self, ids, boxes, heights):
        import mapgeom
        coords, coord_off = [], [0]
        for x, y, w, d in boxes:
            e = np.array([x, x + w, x + w, x, x], float); n = np.array([y, y, y + d, y + d, y], float)
            la, lo, _ = self.f.enu_to_geodetic(e, n, 0.0)
            coords.extend(zip(lo, la))
            coord_off.append(len(coords))
        k = len(ids)
        return mapgeom.Features(layer="buildings", ids=np.array(ids), kind=np.full(k, mapgeom.POLYGON, np.uint8),
                                part_off=np.arange(k + 1, dtype=np.int64), ring_off=np.arange(k + 1, dtype=np.int64),
                                coord_off=np.array(coord_off, np.int64), lonlat=np.array(coords, np.float64),
                                attrs={"height": np.array(heights, np.float64)})

    def mask(self, cells):
        class MD:
            calls = 0

            def cell(self, key, layers=None, kind=None):
                c = cells[min(MD.calls, len(cells) - 1)]
                MD.calls += 1
                return type("C", (), {"layers": {"buildings": c}})()
        return bld.photo_mask(self.f, 0.0, 0.0, 512.0, 512, MD())

    def at(self, m, e, n):
        return bool(m[int(512 - n), int(e)])      # (row 0 = north, 1 m a pixel)

    def test_inside_drawn_outside_not(self):
        a = self.cell(["A", "B", "C"], [(100, 100, 20, 20), (2000, 2000, 20, 20), (505, 300, 30, 10)], [8, 8, np.nan])
        m = self.mask([a])
        self.assertTrue(self.at(m, 110, 110), "inside")
        self.assertTrue(self.at(m, 98, 110), "grown by its edge and lean (1.5 m + 12 % of 8 m)")
        self.assertFalse(self.at(m, 95, 110))
        self.assertTrue(self.at(m, 508, 305), "one across the square's edge")
        self.assertIsNone(self.mask([self.cell(["B"], [(2000, 2000, 20, 20)], [8])]), "none over the square")

    def test_one_piece_per_id(self):
        first = self.cell(["A", "A"], [(100, 100, 20, 20), (300, 300, 20, 20)], [8, 8])
        second = self.cell(["A", "D"], [(200, 200, 20, 20), (400, 100, 20, 20)], [8, 8])
        m = self.mask([first, second])
        self.assertTrue(self.at(m, 110, 110), "the first cell's first piece")
        self.assertFalse(self.at(m, 310, 310), "not a second row of the same id")
        self.assertFalse(self.at(m, 210, 210), "nor another cell's piece of it")
        self.assertTrue(self.at(m, 410, 110), "the next building")


class RealTagsTest(unittest.TestCase):
    def test_parse_color(self):
        self.assertEqual(bld.parse_color("#fff"), (1.0, 1.0, 1.0))
        self.assertEqual(bld.parse_color("#10ee20"), (16 / 255, 238 / 255, 32 / 255))   # (a mapper's own hex)
        # (Overture's canonical hexes of OSM's names read as those names: grey #778899 was a blue slate)
        self.assertEqual(bld.parse_color("#00ff00"), bld.COLOR_NAMES["lime"])
        self.assertEqual(bld.parse_color("#778899"), bld.COLOR_NAMES["grey"])
        self.assertEqual(bld.parse_color("#FF0000"), bld.COLOR_NAMES["red"])
        self.assertEqual(bld.parse_color("red"), (0.75, 0.15, 0.15))
        self.assertEqual(bld.parse_color("terracotta"), (0.78, 0.40, 0.26))
        self.assertEqual(bld.parse_color("copper"), (0.55, 0.75, 0.65))
        self.assertEqual(bld.parse_color("steel-blue"), (0.28, 0.45, 0.60))
        self.assertEqual(bld.parse_color("Dark Green"), (0.10, 0.35, 0.12))
        self.assertEqual(bld.parse_color("DarkGreen"), (0.10, 0.35, 0.12))
        self.assertEqual(bld.parse_color("light_gray"), bld.COLOR_NAMES["lightgray"])     # (OSM spellings)
        self.assertEqual(bld.parse_color("dark-grey"), bld.COLOR_NAMES["darkgrey"])
        self.assertIsNone(bld.parse_color("invalid_color_xyz"))
        self.assertIsNone(bld.parse_color(None))
        self.assertIsNone(bld.parse_color(""))

    def test_facade_materials(self):
        # wood
        sw = bld.plan(rect(0, 0, 10, 10), {"class": "house", "facade_material": "wood"}, 0, 39.2, -76.6)
        self.assertTrue(str(sw.wall).startswith(f"{bld.SIDING}|w"), "wood facade maps to stained siding boards")
        # concrete
        sc = bld.plan(rect(0, 0, 10, 10), {"class": "house", "facade_material": "concrete"}, 0, 39.2, -76.6)
        self.assertTrue(str(sc.wall).startswith(bld.CONCRETE), "concrete facade maps to concrete")
        # plaster
        sp = bld.plan(rect(0, 0, 10, 10), {"class": "house", "facade_material": "plaster"}, 0, 39.2, -76.6)
        self.assertTrue(str(sp.wall).startswith(bld.STUCCO), "plaster facade maps to stucco")
        # metal
        sm = bld.plan(rect(0, 0, 10, 10), {"class": "house", "facade_material": "metal"}, 0, 39.2, -76.6)
        self.assertTrue(str(sm.wall).startswith(bld.METALWALL), "metal facade maps to metalwall")
        # stone
        ss = bld.plan(rect(0, 0, 10, 10), {"class": "house", "facade_material": "stone"}, 0, 39.2, -76.6)
        self.assertTrue(str(ss.wall).startswith(bld.STONE), "stone facade maps to stone")
        # glass
        sg = bld.plan(rect(0, 0, 20, 20), {"class": "office", "facade_material": "glass"}, 0, 39.2, -76.6)
        self.assertTrue(str(sg.facade).startswith(bld.OFFICE), "glass facade maps to office curtain wall")

    def test_facade_color(self):
        s = bld.plan(rect(0, 0, 10, 10), {"class": "house", "facade_color": "red"}, 0, 39.2, -76.6)
        mat_idx = bld._Looks(s.seed)
        _, rgba = mat_idx[s.facade]
        # Red component should be significantly higher than green or blue
        self.assertGreater(rgba[0], 150)
        self.assertLess(rgba[1], 80)
        self.assertLess(rgba[2], 80)

        # Hex color
        s2 = bld.plan(rect(0, 0, 10, 10), {"class": "house", "facade_color": "#10ee20"}, 0, 39.2, -76.6)
        mat_idx2 = bld._Looks(s2.seed)
        _, rgba2 = mat_idx2[s2.facade]
        # (a saturated mapped colour muted toward its grey, facade_tone: still a strong green)
        self.assertLess(rgba2[0], 90)
        self.assertGreater(rgba2[1], 200)
        self.assertLess(rgba2[2], 90)

    def test_roof_tiles_own_repeat(self):
        """Clay roof tiles repeat every ROOF_TILES_UV_M (about four tiles across), the other roofs every ROOF_UV_M."""
        m = bld.Mesh()
        looks = bld._Looks(0.5)
        quad = ((0, 0, 0), (6, 0, 0), (6, 6, 0), (0, 6, 0)), ((0, 0), (1, 0), (1, 1), (0, 1))
        m.quad(*quad[0], *quad[1], looks[f"{bld.ROOF_TILES}|0"])
        m.quad(*quad[0], *quad[1], looks[f"{bld.ROOF_SLATE}|0"])
        _P, UV, _T, M, _C = m.arrays()
        self.assertAlmostEqual(float(UV[:4].max()), bld.ROOF_UV_M / bld.ROOF_TILES_UV_M)
        self.assertAlmostEqual(float(UV[4:].max()), 1.0)

    def test_roof_material_and_color(self):
        # Metal roof
        sm = bld.plan(rect(0, 0, 10, 10), {"class": "house", "roof_material": "metal"}, 0, 39.2, -76.6)
        self.assertTrue(str(sm.roof_mat).startswith(bld.ROOF_METAL))

        # Copper roof has copper patina tint
        sc = bld.plan(rect(0, 0, 10, 10), {"class": "house", "roof_material": "copper"}, 0, 39.2, -76.6)
        self.assertTrue(str(sc.roof_mat).startswith(bld.ROOF_METAL))
        mat_idx = bld._Looks(sc.seed)
        _, rgba = mat_idx[sc.roof_mat]
        self.assertGreater(rgba[1], rgba[0])  # green tint from copper patina

        # Tile roof
        st = bld.plan(rect(0, 0, 10, 10), {"class": "house", "roof_material": "tile"}, 0, 39.2, -76.6)
        self.assertTrue(str(st.roof_mat).startswith(bld.ROOF_TILES), "clay tiles, not tinted slate")

        # Slate roof
        ss = bld.plan(rect(0, 0, 10, 10), {"class": "house", "roof_material": "slate"}, 0, 39.2, -76.6)
        self.assertTrue(str(ss.roof_mat).startswith(bld.ROOF_SLATE))

        # Shingle roof
        ssh = bld.plan(rect(0, 0, 10, 10), {"class": "house", "roof_material": "shingle"}, 0, 39.2, -76.6)
        self.assertTrue(str(ssh.roof_mat).startswith(bld.ROOF_SHINGLE))

        # Roof color hex
        s_rc = bld.plan(rect(0, 0, 10, 10), {"class": "house", "roof_material": "metal", "roof_color": "#1a2b3c"}, 0, 39.2, -76.6)
        mat_idx = bld._Looks(s_rc.seed)
        _, rgba = mat_idx[s_rc.roof_mat]
        self.assertAlmostEqual(rgba[0] / 255.0, 0x1a / 255.0, delta=0.08)
        self.assertAlmostEqual(rgba[1] / 255.0, 0x2b / 255.0, delta=0.08)
        self.assertAlmostEqual(rgba[2] / 255.0, 0x3c / 255.0, delta=0.08)

    def test_building_part_color_and_roof(self):
        import geodesy
        f = geodesy.EnuFrame(37.8, -122.4)
        def ll(x, y, w, d):
            e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
            la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
            return np.stack([lo, la], 1)
        # Parent building with two parts
        b = Feats(["B1"], [ll(10, 10, 20, 20)], **{"class": ["commercial"], "height": [30.0],
                                                    "facade_color": ["#ff0000"], "roof_color": ["#0000ff"]})
        parts = Feats(["P1", "P2"], [ll(10, 10, 20, 20), ll(12, 12, 16, 16)],
                      **{"building_id": ["B1", "B1"], "height": [10.0, 30.0], "min_height": [0.0, 10.0],
                         "roof_shape": ["flat", "hipped"], "facade_color": ["#ff0000", "#10ee20"],
                         "roof_color": ["#0000ff", "#ffff00"]})
        items = bld.tile_buildings(f, 0.0, 0.0, 256.0, 256.0, [b], lambda la, lo: np.zeros(np.shape(la)),
                                   part_layers=[parts])
        self.assertEqual(len(items), 2)
        p1_spec, p2_spec = items[0][0], items[1][0]
        # P1 has red facade and blue roof (Overture's #ff0000: the muted red of "red")
        _, p1_rgba = bld._Looks(p1_spec.seed)[p1_spec.facade]
        self.assertGreater(p1_rgba[0], 130)     # (pure red muted toward its grey: facade_tone)
        self.assertLess(p1_rgba[1], 50)
        # P2 has green facade (overridden on the part) and yellow roof
        _, p2_rgba = bld._Looks(p2_spec.seed)[p2_spec.facade]
        self.assertLess(p2_rgba[0], 90)         # (muted toward its grey: facade_tone)
        self.assertGreater(p2_rgba[1], 200)
        self.assertEqual(p2_spec.roof, "hipped")

    def test_bare_part_takes_the_first_of_equally_common_colours(self):
        """A part without a colour takes its siblings' most common one; of equally common ones the first part's, in
        every process: the choice went by a set's order (the process's string hashing), and a tile's buildings changed
        from run to run (I-83, Baltimore: bld_p_-2_-1_2 in 1 of 6 hash seeds, 2026-11-12)."""
        import subprocess
        code = ("import sys; sys.path[:0] = [%r, %r]; import numpy as np, geodesy, buildings as bld; "
                "from test_buildings import Feats; f = geodesy.EnuFrame(37.8, -122.4)\n"
                "def ll(x, y, w, d):\n"
                "    e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])\n"
                "    la, lo, _ = f.enu_to_geodetic(e, n, 0.0); return np.stack([lo, la], 1)\n"
                "b = Feats(['B1'], [ll(10, 10, 30, 30)], **{'class': ['commercial'], 'height': [30.0]})\n"
                "parts = Feats(['P1', 'P2', 'P3'], [ll(10, 10, 10, 30), ll(20, 10, 10, 30), ll(30, 10, 10, 30)], "
                "**{'building_id': ['B1'] * 3, 'height': [10.0, 20.0, 30.0], 'min_height': [0.0, 0.0, 0.0], "
                "'facade_color': ['#ff0000', '#10ee20', '']})\n"
                "items = bld.tile_buildings(f, 0.0, 0.0, 256.0, 256.0, [b], lambda la, lo: np.zeros(np.shape(la)), "
                "part_layers=[parts])\n"
                "s = {round(sp.height): sp for sp, _g0, _g1 in items}\n"
                "print(bld._Looks(s[30].seed)[s[30].facade][1] == bld._Looks(s[10].seed)[s[10].facade][1])\n"
                ) % (str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent))
        for seed in range(8):
            out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                 env=dict(os.environ, PYTHONHASHSEED=str(seed)), timeout=120)
            self.assertEqual(out.stdout.strip(), "True", f"hash seed {seed}: {out.stdout} {out.stderr[-2000:]}")


class ModelBridgeTest(unittest.TestCase):
    """A 3dmr model bridge carries the road (FV=24): _custom_tile_entries bakes it leaned onto the mapped bridge's
    ends, drawn without collision ("col": False) beside its deck slab (threedmr.write_bridge_deck); the procedural
    bridge under it is left out of every tile (bridge_stub_*), wherever its footprint reaches."""

    FP = {"bridge": True, "ax": 0, "u0": -100.0, "du": 2.0, "cols": [[-10.0, 10.0]] * 101}

    def setUp(self):
        import geodesy
        self.f = geodesy.EnuFrame(16.0612, 108.2279)

    @staticmethod
    def _slab(length=200.0, width=20.0):
        P, T = [], []
        for z in (5.0, 3.0):        # a flat two-sided deck slab: top and its lower skin, each face doubled
            n = len(P)
            P += [[-length / 2, -width / 2, z], [length / 2, -width / 2, z], [length / 2, width / 2, z],
                  [-length / 2, width / 2, z]]
            T += [[n, n + 1, n + 2], [n, n + 2, n + 3], [n, n + 2, n + 1], [n, n + 3, n + 2]]
        P = np.array(P, np.float64)
        return (P, np.zeros((len(P), 2)), np.array(T, np.int64), None, [(None, None, None, False, None)],
                np.zeros(len(T), np.int64))

    def _bake(self, **patches):
        custom = [{"id": 22, "xy": (10.0, 10.0)}]
        ground = lambda la, lo: np.zeros(np.shape(la))
        res = {"shape": "threedmr_22.cdae", "texture": None, "material": "threedmr_22", "has_alpha": False,
               "alpha_cutoff": None}
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "s1")
            os.makedirs(out)
            with mock.patch("threedmr.fetch_model", return_value=b"glb"), \
                 mock.patch("threedmr.gltf_mesh", return_value=self._slab()), \
                 mock.patch("threedmr.write_model", return_value=res) as write_model, \
                 mock.patch("threedmr.update_materials", return_value=None), \
                 mock.patch("revisit.fault") as fault:
                with mock.patch.multiple("threedmr", **patches) if patches else mock.patch("os.sep", os.sep):
                    entries, radii, _b = bld._custom_tile_entries(
                        self.f, custom, ground, out, "/temp/beamngEarth/s1",
                        road_ends={22: [(-80.0, 10.0, 1.0), (100.0, 10.0, 2.0)]})
                files = sorted(os.listdir(out))
        return entries, write_model, fault, files

    def test_bridge_drawn_without_collision_beside_its_deck_slab(self):
        entries, write_model, fault, files = self._bake()
        self.assertEqual([(e["shape"].rsplit("/", 1)[1], e.get("col", True)) for e in entries],
                         [("threedmr_22.cdae", False), ("threedmr_22_deck.cdae", True)])
        self.assertIn("threedmr_22_deck.cdae", files)
        tilt = write_model.call_args.kwargs["tilt"]
        self.assertEqual(tilt[4], (-90.0, 90.0), "the deck's span: the mapped bridge's ends (model frame)")
        top = 5.0 - threedmr._support_z(np.array([5.0] * 4 + [3.0] * 4)) - 0.2     # (the deck's top as bedded)
        self.assertAlmostEqual(threedmr.tilt_dz(tilt, [[-90.0, 0.0]])[0] + top, 1.0 + threedmr.BRIDGE_END_EPS_M,
                               delta=0.01)
        fault.assert_not_called()

    def test_a_failed_slab_keeps_the_models_own_collision(self):
        entries, _w, fault, _f = self._bake(write_bridge_deck=mock.Mock(side_effect=OSError("disk")))
        self.assertEqual([(e["shape"].rsplit("/", 1)[1], e.get("col", True)) for e in entries],
                         [("threedmr_22.cdae", True)])
        fault.assert_called()

    def test_stub_chunks_under_the_model_left_out(self):
        fps = [(self.FP, (0.0, 0.0), 22)]
        line = np.c_[np.linspace(-50, 50, 11), np.zeros(11), np.full(11, 9.0)]
        chunks = [{"deck": True, "fixed": True, "n": line}, {"fixed": True, "m": "line_white", "n": line},
                  {"m": "road", "n": line}, {"fixed": True, "tunnel": True, "deck": True, "n": line},
                  {"deck": True, "fixed": True, "n": line + [0.0, 60.0, 0.0]}]
        kept = bld.bridge_stub_chunks(fps, chunks)
        self.assertEqual([i for i, c in enumerate(chunks) if any(c is k for k in kept)], [2, 3, 4],
                         "the deck and its line under the model go; a ground road, a tunnel, a deck beside stay")
        self.assertIs(bld.bridge_stub_chunks([], chunks), chunks)

    def test_stub_parts_piers_props_left_out(self):
        fps = [(self.FP, (0.0, 0.0), 22)]
        parts = [("a", None, np.array([[-50.0, 0.0], [50.0, 0.0]]), np.array([9.0, 9.0]), None),
                 ("b", None, np.array([[-50.0, 60.0], [50.0, 60.0]]), np.array([1.0, 1.0]), None)]
        self.assertEqual([p[0] for p in bld.bridge_stub_parts(fps, parts)], ["b"])
        piers, beams = bld.bridge_stub_piers(fps, [(0.0, 0.0, 1.0), (0.0, 50.0, 1.0)],
                                             [((-5.0, 0.0, 9.0), (5.0, 0.0, 9.0)), ((-5.0, 50.0, 9.0), (5.0, 50.0, 9.0))])
        self.assertEqual((len(piers), piers[0][1], len(beams), beams[0][0][1]), (1, 50.0, 1, 50.0))
        props = [[0, 10.0, 0.0, 9.0], [0, 10.0, 40.0, 1.0]]
        self.assertEqual(bld.bridge_stub_props(fps, props), [[0, 10.0, 40.0, 1.0]])

    def test_road_ends_of_the_mapped_bridge_under_the_model(self):
        class Bridges:
            def parts(self, cells, box):
                self.box = box
                return [("a", None, np.array([[-80.0, 2.0], [0.0, 2.0], [90.0, 2.0]]), np.array([1.0, 7.0, 2.0]), None),
                        ("b", None, np.array([[-50.0, 60.0], [50.0, 60.0]]), np.array([1.0, 1.0]), None)]
        b = Bridges()
        got = bld.bridge_road_ends([(self.FP, (1000.0, 0.0), 22)], b, [])
        self.assertEqual(b.box, (900.0, -10.0, 1100.0, 10.0))
        self.assertEqual(got, {})       # (the parts are near the origin, the model at x 1000: none under it)
        got = bld.bridge_road_ends([(self.FP, (0.0, 0.0), 22)], b, [])
        self.assertEqual(got, {22: [(-80.0, 2.0, 1.0), (90.0, 2.0, 2.0)]})


def _turn(xy, deg):
    a = math.radians(deg)
    xy = np.asarray(xy, np.float64)
    return np.c_[xy[:, 0] * math.cos(a) - xy[:, 1] * math.sin(a), xy[:, 0] * math.sin(a) + xy[:, 1] * math.cos(a)]


class ModelBridgeAlignTest(unittest.TestCase):
    """GitHub #1071 (Perth): a model bridge is told by its 3dmr.eu record or its turned bounding box, laid onto its
    mapped bridge (its upload's point ~18 m off along it: the deck ended short of the road leaving it), and baked
    where every tile round it leaves the procedural bridge out."""

    FP = {"bridge": True, "ax": 0, "u0": -100.0, "du": 2.0, "cols": [[-10.0, 10.0]] * 101}    # (u -100..100)

    def test_a_bridge_by_its_record_or_its_turned_box(self):
        box = lambda w, h, deg=0.0: np.c_[_turn([[x, y] for x in (-w / 2, w / 2) for y in (-h / 2, h / 2)], deg),
                                          np.zeros(4)]
        s_curve = box(88.0, 60.0)               # (Elizabeth Quay Bridge, id 55: an S, its box no deck's shape)
        self.assertFalse(bld._is_bridge(s_curve))
        self.assertTrue(bld._is_bridge(s_curve, {"tags": {"bridge": "yes", "highway": "cycleway"}}))
        self.assertTrue(bld._is_bridge(s_curve, {"tags": {}, "categories": ["Bridge", "Foot Bridge"]}))
        self.assertFalse(bld._is_bridge(s_curve, {"tags": {"building": "office"}}))
        self.assertTrue(bld._is_bridge(box(690.0, 45.0, 63.0)), "Mount Henry Bridge (id 53): 28 degrees off north")
        self.assertTrue(bld._is_bridge(box(370.0, 65.0, 81.0)))
        self.assertFalse(bld._is_bridge(box(200.0, 150.0, 30.0)), "a building")
        self.assertFalse(bld._is_bridge(box(60.0, 8.0, 10.0)), "a wall (short)")

    def test_shift_along_onto_the_mapped_bridge(self):
        line = np.c_[np.arange(-82.0, 119.0, 4.0), np.zeros(51)]          # (the mapped bridge: 18 m on)
        du, dv = bld.bridge_shift(self.FP, (0.0, 0.0), [line, line + [0.0, 6.0]])
        self.assertAlmostEqual(du, 18.0, delta=1.0)
        self.assertAlmostEqual(dv, 0.0, delta=0.5)

    def test_no_shift_when_the_deck_covers_it(self):
        line = np.c_[np.arange(-90.0, 91.0, 4.0), np.full(46, 3.0)]
        self.assertEqual(bld.bridge_shift(self.FP, (0.0, 0.0), [line]), (0.0, 0.0))
        self.assertEqual(bld.bridge_shift(self.FP, (0.0, 0.0), []), (0.0, 0.0))
        far = np.c_[np.arange(-90.0, 91.0, 4.0), np.full(46, 60.0)]     # (another bridge, 50 m beside it)
        self.assertEqual(bld.bridge_shift(self.FP, (0.0, 0.0), [far]), (0.0, 0.0))

    def test_shift_across_and_a_longer_mapped_bridge_centred(self):
        line = np.c_[np.arange(-90.0, 91.0, 4.0), np.full(46, 16.0)]      # (its deck's side at 10)
        du, dv = bld.bridge_shift(self.FP, (0.0, 0.0), [line])
        self.assertAlmostEqual(du, 0.0, delta=1.0)
        self.assertAlmostEqual(dv, 6.0 - threedmr.BRIDGE_FOOT_MARGIN_M, delta=0.6)   # (onto its side)
        longer = np.c_[np.arange(-106.0, 127.0, 4.0), np.zeros(59)]       # (232 m: past both ends)
        du, _dv = bld.bridge_shift(self.FP, (0.0, 0.0), [longer])
        self.assertAlmostEqual(du, 10.0, delta=2.5)

    def test_shift_of_a_turned_deck(self):
        fp = dict(self.FP, ang=math.radians(63.0))
        line = _turn(np.c_[np.arange(-83.0, 118.0, 4.0), np.zeros(51)], 63.0) + [500.0, 200.0]
        du, dv = bld.bridge_shift(fp, (500.0, 200.0), [line])
        self.assertAlmostEqual(du, 17.0, delta=1.0)
        self.assertAlmostEqual(dv, 0.0, delta=0.5)

    def test_align_moves_the_centre_once_per_model_and_place_bakes_it_there(self):
        import geodesy
        f = geodesy.EnuFrame(-31.9635, 115.8469)
        line = np.c_[np.arange(-82.0, 119.0, 4.0) + 100.0, np.full(51, 50.0)]
        bld._ALIGN_MEMO.clear()
        key = (54, -31.9631, 115.8479)
        with mock.patch.object(bld, "mapped_bridge_lines", return_value=[line]) as lines:
            x, y = bld.bridge_align(f, self.FP, (100.0, 50.0), key, lambda k: None)
            self.assertAlmostEqual(x, 118.0, delta=1.0)
            self.assertAlmostEqual(y, 50.0, delta=0.5)
            self.assertEqual(bld.bridge_align(f, self.FP, (100.0, 50.0), key, lambda k: []), (x, y))
            self.assertEqual(lines.call_count, 2, "a map cell not had: asked again")
            self.assertEqual(bld.bridge_align(f, self.FP, (100.0, 50.0), key, lambda k: []), (x, y))
            self.assertEqual(lines.call_count, 2, "the other tiles take the same answer")
        bld._ALIGN_MEMO.clear()
        custom = [{"id": 54, "xy": (100.0, 50.0), "source": "api"}, {"id": 52, "xy": (0.0, 0.0)},
                  {"id": 54, "xy": (1.0, 1.0), "local": {"file": "x.stl"}}]
        got = bld.place_bridge_models(custom, [(self.FP, (x, y), 54)])
        self.assertEqual(got[0]["xy"], (x, y))
        self.assertEqual(got[0]["source"], "api")
        self.assertIs(got[1], custom[1])
        self.assertIs(got[2], custom[2], "a player's own model stays where they put it")

    def test_align_of_a_short_roads_cell_is_not_kept_for_the_next_tile(self):
        """tq533: two tiles in one worker process. Tile 1 reads the model's roads cell short (a parquet stand-in,
        its fault said as mapdata._cell_collect says it; a row replayed short in the level ranges; a stand-in or
        short-marked layer); its alignment is returned, its fault in its build's scope, but not kept in _ALIGN_MEMO:
        tile 2, its roads whole, gets the clean alignment, its build complete. Before, tile 2 took tile 1's from the
        memo with no fault (the degraded position baked into kept bytes)."""
        import time
        import geodesy
        f = geodesy.EnuFrame(-31.9635, 115.8469)
        key = (54, -31.9631, 115.8479)
        clean = np.c_[np.arange(-82.0, 119.0, 4.0) + 100.0, np.full(51, 50.0)]      # (18 m on along the deck)

        class Layer:
            pass

        def standin_cell(_k):           # (mapdata._cell_collect: a _bnge_fallback layer, revisit.fault(here=True))
            lay = Layer()
            lay.__dict__["_bnge_fallback"] = time.monotonic()
            revisit.fault(here=True)
            return lay

        def lidar_cell(_k):             # (a roads layer on the lidar rule: fault(lidar=True))
            lay = Layer()
            lay.__dict__["_lidar_rule"] = True
            revisit.fault(lidar=True)
            return lay

        def unsaid_standin(_k):         # (a stand-in whose fault was said elsewhere: its mark alone)
            lay = Layer()
            lay.__dict__["_bnge_fallback"] = time.monotonic()
            return lay

        def unsaid_short(_k):           # (a layer marked short, roads._mark)
            lay = Layer()
            lay.__dict__["_bnge_short"] = [time.monotonic()]
            return lay

        def replayed_lines(_frame, _layers, _box):      # (a short row replayed in level_ranges: roads._replay)
            revisit.fault(here=True)
            return []

        cases = [("stand-in", standin_cell, None), ("lidar rule", lidar_cell, None),
                 ("short row", lambda k: Layer(), replayed_lines), ("stand-in mark", unsaid_standin, None),
                 ("short mark", unsaid_short, None)]
        for name, cell1, lines1 in cases:
            with self.subTest(name):
                bld._ALIGN_MEMO.clear()
                with mock.patch.object(bld, "mapped_bridge_lines",
                                       side_effect=lines1 or (lambda *_a: [])):        # (short: no bridge seen)
                    with revisit.scope() as b1:
                        x1, y1 = bld.bridge_align(f, self.FP, (100.0, 50.0), key, cell1)
                self.assertAlmostEqual(x1, 100.0, delta=0.01, msg="tile 1: its degraded answer returned")
                if name in ("stand-in", "lidar rule", "short row"):
                    self.assertFalse(b1.complete, "tile 1: its fault in its build's scope")
                kept1 = dict(bld._ALIGN_MEMO)
                with mock.patch.object(bld, "mapped_bridge_lines", return_value=[clean]):
                    with revisit.scope() as b2:
                        x2, y2 = bld.bridge_align(f, self.FP, (100.0, 50.0), key, lambda k: Layer())
                self.assertAlmostEqual(x2, 118.0, delta=1.0, msg="tile 2: the clean alignment")
                self.assertAlmostEqual(y2, 50.0, delta=0.5)
                self.assertEqual(kept1, {}, "tile 1's short alignment not kept")
                self.assertTrue(b2.complete)
                self.assertEqual(len(bld._ALIGN_MEMO), 1, "tile 2's clean alignment kept")
                with mock.patch.object(bld, "mapped_bridge_lines", return_value=[]) as lines:
                    self.assertEqual(bld.bridge_align(f, self.FP, (100.0, 50.0), key, lambda k: Layer()), (x2, y2))
                    self.assertEqual(lines.call_count, 0, "tile 3 takes tile 2's from the memo")
        bld._ALIGN_MEMO.clear()

    def test_a_footbridge_s_ends_on_the_ground_when_no_road_crosses(self):
        """Perth's Elizabeth Quay Bridge (id 55): no road bridge under it, its deck was leaned onto the ground at its
        own ends (the inlet's water); now onto the walkway's ends on the quays."""
        from test_roads import FRAME, features

        class NoRoads:
            def parts(self, cells, box):
                return []
        walk = features([[(-90.0, 0.0), (90.0, 0.0)]], ["footway"], subtypes=["road"], flags=[(0, "is_bridge")])
        got = bld.bridge_road_ends([(self.FP, (0.0, 0.0), 55)], NoRoads(), [walk], FRAME,
                                   lambda x, y: 2.0 + 0.01 * np.asarray(x))
        self.assertEqual(sorted((round(x), round(z, 1)) for x, _y, z in got[55]), [(-90, 1.1), (90, 2.9)])
        self.assertEqual(bld.bridge_road_ends([(self.FP, (0.0, 0.0), 55)], NoRoads(), [walk]), {},
                         "without a ground: none (the deck's own ends then)")

    def test_mapped_bridge_lines_of_roads_rails_and_walkways(self):
        from test_roads import FRAME, features
        roads_ = features([[(0.0, 0.0), (100.0, 0.0)], [(0.0, 30.0), (100.0, 30.0)], [(0.0, 60.0), (100.0, 60.0)],
                           [(0.0, 90.0), (100.0, 90.0)]], ["primary", "standard_gauge", "footway", "primary"],
                          subtypes=["road", "rail", "road", "road"], flags=[(0, "is_bridge"), (1, "is_bridge"),
                                                                            (2, "is_bridge")])
        got = bld.mapped_bridge_lines(FRAME, [roads_, roads_], (-10.0, -10.0, 110.0, 100.0))
        self.assertEqual(sorted(round(float(xy[:, 1].mean())) for xy in got), [0, 30, 60],
                         "the bridges of a road, a railway and a walkway, once each; no ground road")
        self.assertEqual(bld.mapped_bridge_lines(FRAME, [roads_], (500.0, 500.0, 600.0, 600.0)), [])


class RoadPassageTest(unittest.TestCase):
    """A road mapped inside a building with no tunnel tag is a passage through it (Ülemiste keskus, Tallinn: the
    service roads at the back of the mall run in under it, and the wall stood across them)."""

    def setUp(self):
        import geodesy
        self.f = geodesy.EnuFrame(59.42, 24.79)
        self.ground = lambda la, lo: np.zeros(np.shape(la))

    def ll(self, x, y, w, d):
        e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
        la, lo, _ = self.f.enu_to_geodetic(e, n, 0.0)
        return np.stack([lo, la], 1)

    def items(self, road, height=10.0, **kw):
        b = Feats(["B"], [self.ll(20, 20, 100, 60)], **{"class": ["retail"], "height": [height]})
        return bld.tile_buildings(self.f, 0, 0, 256, 256, [b], self.ground, passage_xy=[np.asarray(road, float)], **kw)

    @staticmethod
    def covers(items, x, y, z):
        """Is the point (x, y, z) inside one of the drawn pieces?"""
        from polygon import Path
        for s, _, _ in items:
            lo = s.min_h or 0.0
            if lo <= z <= lo + s.height and Path(s.ring).contains_points(np.array([[x, y]]))[0]:
                return True
        return False

    def test_a_road_through_a_building_is_left_open_under_a_lintel(self):
        items = self.items([[0.0, 50.0], [256.0, 50.0]])
        self.assertTrue(self.covers(items, 40, 60, 2.0), "the building stands beside the way")
        self.assertFalse(self.covers(items, 70, 50, 2.0), "nothing across the road")
        self.assertFalse(self.covers(items, 70, 52.5, 3.0), "the way is as wide as ROAD_PASSAGE_W")
        self.assertTrue(self.covers(items, 70, 50, 6.0), "the building goes on over it")
        self.assertFalse(self.covers(items, 70, 50, 10.5), "to its own top")
        area = sum(abs(bld._area2(s.ring)) / 2 for s, _, _ in items if not s.min_h)
        lintel = sum(abs(bld._area2(s.ring)) / 2 for s, _, _ in items if s.min_h)
        self.assertAlmostEqual(area + lintel, 6000.0, delta=10.0, msg="the footprint's own area, cut not lost")
        self.assertAlmostEqual(lintel, 100.0 * bld.ROAD_PASSAGE_W, delta=20.0)

    def test_a_low_building_is_open_all_through(self):
        items = self.items([[0.0, 50.0], [256.0, 50.0]], height=bld.ROAD_PASSAGE_H + 0.5)
        self.assertFalse(self.covers(items, 70, 50, 1.0))
        self.assertFalse(self.covers(items, 70, 50, 4.0), "no room for a lintel over the clearance")
        self.assertTrue(self.covers(items, 40, 60, 1.0))

    def test_a_road_along_its_edge_cuts_nothing(self):
        """Mapped lines are metres off the buildings' edges: a road just inside the outline is the outline's slop."""
        self.assertEqual(len(self.items([[0.0, 21.0], [256.0, 21.0]])), 1)
        self.assertEqual(len(self.items([[0.0, 50.0], [25.0, 50.0]])), 1, "a road 5 m into it: a driveway")

    def test_a_winding_way_leaves_the_building_whole(self):
        """The aisles of a lot wind about; a footprint they would cut to pieces is left as it is."""
        road = [[30, 30], [60, 30], [60, 40], [90, 40], [90, 50], [60, 50], [60, 60], [100, 60]]
        self.assertEqual(len(self.items(road)), 1)

    def test_a_building_that_holds_a_car_park_still_gets_its_passage(self):
        """Ulemiste keskus holds a multi-storey car park, so its footprint is flagged a garage: a 51,000 m2 building
        is not a car park (its way was left whole). A car park's own, small footprint still has none."""
        garage = np.array([[100.0, 40.0], [140.0, 40.0], [140.0, 70.0], [100.0, 70.0], [100.0, 40.0]])
        road = np.array([[0.0, 90.0], [256.0, 90.0]])

        def run(w, d):
            b = Feats(["B"], [self.ll(20, 20, w, d)], **{"class": ["retail"], "height": [10.0]})
            return bld.tile_buildings(self.f, 0, 0, 256, 256, [b], self.ground, passage_xy=[road], garages_xy=[garage])
        self.assertGreater(len(run(220, 120)), 1, "a big building holding a car park: a passage")
        self.assertEqual(len(run(100, 100)), 1, "a car park's own footprint: whole")

    def test_the_switch_gives_the_old_wall(self):
        with unittest.mock.patch.object(bld, "ROAD_PASSAGE_ON", False):
            self.assertEqual(len(self.items([[0.0, 50.0], [256.0, 50.0]])), 1)

    def test_roads_of_the_passage_classes_only(self):
        """A service road is looked for, not a car park's aisle (road_lines' classes, not the through classes)."""
        from test_roads import FRAME, features
        f = features([[(0, 128), (256, 128)]], ["service"])
        self.assertEqual(bld.road_lines(FRAME, [f], 0.0, 0.0), [], "a service road is not a through road")
        self.assertEqual(len(bld.road_lines(FRAME, [f], 0.0, 0.0, classes=bld.ROAD_PASSAGE_CLASSES)), 1)
        self.assertEqual(bld.road_lines(FRAME, [f], 0.0, 0.0, classes={"residential"}), [])


class MappedRoofAttributesTest(unittest.TestCase):
    """Research 2026-11-10: Overture's half_hipped, mapped roof heights, roof:orientation and roof:direction."""

    def test_overtures_half_hipped_is_drawn(self):
        s = bld.plan(rect(0, 0, 12, 8), {"class": "house", "roof_shape": "half_hipped"}, 0, 48.1, 11.5)
        self.assertEqual(s.roof, "half-hipped")

    def test_a_mapped_roof_height_sets_the_roof_top(self):
        # 12 x 8 m house, 12 m tall with a 6 m roof: walls 6 m, the ridge at 12 m (was: the region's pitch on 6 m walls)
        attrs = {"class": "house", "height": 12.0, "roof_shape": "gabled", "roof_height": 6.0}
        s = bld.plan(rect(0, 0, 12, 8), attrs, 0, 48.1, 11.5)
        self.assertAlmostEqual(s.height, 6.0, delta=0.01)
        self.assertAlmostEqual(math.tan(math.radians(s.pitch)) * 4.0, 6.0, delta=0.05)
        m = bld.Mesh()
        mat = bld._Looks(s.seed)
        bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, mat)
        zs = np.asarray(m.P).reshape(-1, 3)[:, 2]
        self.assertAlmostEqual(zs.max(), 12.0, delta=0.05)

    def test_across_turns_the_ridge(self):
        def ridge_axis(attrs):
            s = bld.plan(rect(0, 0, 12, 8), dict({"class": "house", "roof_shape": "gabled"}, **attrs), 0, 48.1, 11.5)
            m = bld.Mesh()
            bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, bld._Looks(s.seed))
            P = np.asarray(m.P).reshape(-1, 3)
            top = P[P[:, 2] > P[:, 2].max() - 1e-6]
            return np.ptp(top[:, 0]), np.ptp(top[:, 1])
        dx, dy = ridge_axis({})
        self.assertGreater(dx, dy)                      # (along the 12 m side: x)
        dx, dy = ridge_axis({"roof_orientation": "across"})
        self.assertGreater(dy, dx)                      # (across: along y)

    def test_a_lean_to_slopes_toward_its_direction(self):
        for d, low_south in ((180.0, True), (0.0, False)):
            s = bld.plan(rect(0, 0, 12, 8), {"class": "house", "roof_shape": "skillion", "roof_direction": d},
                         0, 48.1, 11.5)
            m = bld.Mesh()
            bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, bld._Looks(s.seed))
            P = np.asarray(m.P).reshape(-1, 3)
            south, north = P[P[:, 1] < 1.0], P[P[:, 1] > 7.0]
            self.assertEqual(south[:, 2].min() < north[:, 2].min(), low_south, d)


class OutlineRoofTest(unittest.TestCase):
    """An L-shaped house: its pitched roof on its own outline (heightfield_roof), not flat (box fill under 0.8)."""
    L = np.array([[0, 0], [12, 0], [12, 8], [5, 8], [5, 14], [0, 14]], float)

    def test_an_l_house_keeps_its_gabled_roof_on_its_outline(self):
        s = bld.plan(self.L, {"class": "house", "roof_shape": "gabled"}, 0, 48.1, 11.5)
        self.assertEqual(s.roof, "gabled")
        self.assertTrue(s.hf)
        self.assertEqual(len(bld.drawn_ring(s)), len(self.L))          # (its walls on the outline, not a box)
        m = bld.Mesh()
        bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, bld._Looks(s.seed))
        P = np.asarray(m.P).reshape(-1, 3)
        self.assertGreater(P[:, 2].max(), s.height + 1.0)              # (a pitched roof over the eave)
        self.assertGreaterEqual(P[:, 2].min(), s.height - 1e-6)        # (nothing under the eave)
        xy = P[:, :2]                                                   # (inside the outline's box, no overhang)
        self.assertTrue((xy.min(0) >= -1e-6).all() and (xy.max(0) <= [12 + 1e-6, 14 + 1e-6]).all())

    def test_a_rectangle_keeps_the_box_roof(self):
        s = bld.plan(np.array([[0, 0], [12, 0], [12, 8], [0, 8]], float), {"class": "house", "roof_shape": "gabled"},
                     0, 48.1, 11.5)
        self.assertFalse(s.hf)


class CanopyTest(unittest.TestCase):
    """building=roof / carport / shelter: a roof on posts, driven under (they were walled sheds)."""

    def test_a_fuel_canopy_is_open_underneath(self):
        ring = np.array([[0, 0], [24, 0], [24, 12], [0, 12]], float)
        s = bld.plan(ring, {"class": "roof"}, 0, 39.2, -76.6)
        self.assertEqual(s.roof, "flat")
        self.assertAlmostEqual(s.height, bld.CANOPY_H["roof"])
        for mesh in (bld.build([(s, 0.0, 0.0)]), bld.collision_mesh([(s, 0.0, 0.0)])):
            P = np.asarray(mesh[0], np.float64).reshape(-1, 3)
            T = np.asarray(mesh[2], np.int64).reshape(-1, 3)
            # nothing at a car's height (0.5-1.5 m) except the posts: every such vertex within a post of one
            mid = P[(P[:, 2] > 0.5) & (P[:, 2] < 1.5)]
            posts = bld.canopy_posts(ring)
            for p in mid:
                self.assertLess(np.hypot(*(posts - p[:2]).T).min(), bld.CANOPY_POST_HALF_M * 1.5 + 1e-6)
            self.assertGreater(len(T), 0)
            self.assertAlmostEqual(P[:, 2].max(), bld.CANOPY_H["roof"], delta=0.01)
        self.assertEqual(len(bld.canopy_posts(ring)), 4 + 2 * 3 + 2 * 1)    # (corners; 24 m edges: 3 more, 12 m: 1)

    def test_a_mapped_height_and_a_carport(self):
        ring = np.array([[0, 0], [6, 0], [6, 5], [0, 5]], float)
        self.assertAlmostEqual(bld.plan(ring, {"class": "carport"}, 0, 39.2, -76.6).height, bld.CANOPY_H["carport"])
        self.assertAlmostEqual(bld.plan(ring, {"class": "roof", "height": 7.0}, 0, 39.2, -76.6).height, 7.0)


class TileRoofAttrsTest(unittest.TestCase):
    def test_the_maps_ridge_orientation_reaches_plan(self):
        import geodesy
        f = geodesy.EnuFrame(48.1, 11.5)
        e = np.array([20.0, 32.0, 32.0, 20.0, 20.0]); n = np.array([20.0, 20.0, 28.0, 28.0, 20.0])
        la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
        b = Feats(["B1"], [np.stack([lo, la], 1)], **{"class": ["house"], "roof_shape": ["gabled"],
                                                       "roof_orientation": ["across"]})
        items = bld.tile_buildings(f, 0.0, 0.0, 256.0, 256.0, [b], lambda la_, lo_: np.zeros(np.shape(la_)))
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0][0].across)


class HoledFeats(Feats):
    def parts(self, i):
        return [[np.asarray(r, np.float64) for r in self.rings[i]]]


class CourtyardTest(unittest.TestCase):
    """A city block round a yard: its inner ring kept open, walls facing the yard (only the outer ring was drawn)."""

    def test_a_block_keeps_its_courtyard(self):
        import geodesy
        f = geodesy.EnuFrame(52.52, 13.40)

        def ll(pts):
            pts = np.asarray(pts, float)
            la, lo, _ = f.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            return np.stack([lo, la], 1)
        outer = ll([[20, 20], [60, 20], [60, 50], [20, 50], [20, 20]])
        yard = ll([[30, 28], [50, 28], [50, 42], [30, 42], [30, 28]])
        b = HoledFeats(["B"], [[outer, yard]], **{"class": ["apartments"], "height": [18.0], "roof_shape": ["flat"]})
        items = bld.tile_buildings(f, 0.0, 0.0, 256.0, 256.0, [b], lambda la_, lo_: np.zeros(np.shape(la_)))
        self.assertEqual(len(items), 1)
        spec = items[0][0]
        self.assertTrue(spec.holes)
        for mesh in (bld.build([(spec, 0.0, 0.0)]), bld.collision_mesh([(spec, 0.0, 0.0)])):
            P = np.asarray(mesh[0], np.float64).reshape(-1, 3)
            T = np.asarray(mesh[2], np.int64).reshape(-1, 3)
            # the lid: up-facing triangles at the top cover the block less its yard (40 x 30 - 20 x 14 = 920 m2)
            top = spec.height                                           # (the lid: at the eave; cornices stand over it)
            A = P[T]
            up = (np.abs(A[:, :, 2] - top) < 1e-6).all(1)
            a = 0.5 * ((A[:, 1, 0] - A[:, 0, 0]) * (A[:, 2, 1] - A[:, 0, 1]) - (A[:, 2, 0] - A[:, 0, 0]) * (A[:, 1, 1] - A[:, 0, 1]))
            self.assertAlmostEqual(float(a[up & (a > 0)].sum()), 920.0, delta=15.0)
            # nothing over the yard's middle
            self.assertFalse(((np.abs(P[:, 0] - 40.0) < 5) & (np.abs(P[:, 1] - 35.0) < 3)).any())


class RoundRoofTest(unittest.TestCase):
    def test_a_barrel_roof(self):
        s = bld.plan(rect(0, 0, 30, 12), {"class": "hangar", "roof_shape": "round", "height": 10.0}, 0, 48.1, 11.5)
        self.assertEqual(s.roof, "round")
        m = bld.Mesh()
        bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, bld._Looks(s.seed))
        P = np.asarray(m.P).reshape(-1, 3)
        self.assertAlmostEqual(P[:, 2].max(), 10.0, delta=0.05)        # (its top at the mapped height)
        self.assertAlmostEqual(P[:, 2].min(), s.height, delta=1e-6)
        mid = P[np.abs(P[:, 1] - 6.0) < 0.7]                           # (the crown along the middle)
        self.assertAlmostEqual(mid[:, 2].max(), 10.0, delta=0.05)

    def test_a_wide_mapped_vault_keeps_its_vault(self):
        """A mapped barrel vault wider than the box forms' 14 m half span (Chernobyl's New Safe Confinement, mapped
        roof:shape=round, 110 m, its arch 257 m wide) was a flat box of window rows; it keeps its vault, one hall
        with plain metal walls, its top at the mapped height."""
        s = bld.plan(rect(0, 0, 250, 160), {"roof_shape": "round", "height": 110.0}, 0, 51.39, 30.1)
        self.assertEqual(s.roof, "round")
        self.assertEqual(s.floors, 1)
        self.assertFalse(s.windows)
        self.assertFalse(s.shop)
        self.assertTrue(s.facade.startswith(bld.METALWALL))
        m = bld.Mesh()
        bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, bld._Looks(s.seed))
        P = np.asarray(m.P).reshape(-1, 3)
        self.assertAlmostEqual(P[:, 2].max(), 110.0, delta=0.5)
        hangar = bld.plan(rect(0, 0, 80, 40), {"class": "hangar", "roof_shape": "round", "height": 18.0}, 0, 48.1, 11.5)
        self.assertEqual(hangar.roof, "round")                          # (a 20 m half span: was flat)
        self.assertGreater(hangar.height, 2.5)                          # (walls under the vault)

    def _top(self, s):
        m = bld.Mesh()
        bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, bld._Looks(s.seed))
        return float(np.asarray(m.P).reshape(-1, 3)[:, 2].max())

    def test_a_wide_vault_over_storeys_keeps_its_windows(self):
        """An office tower or a block of flats under a wide mapped round roof keeps the vault, and its floors and
        windows: only a hall (its class, its proportions, two mapped floors at most) is one blank metal storey."""
        for at in ({"class": "office", "height": 120.0}, {"class": "apartments", "height": 30.0},
                   {"height": 30.0, "num_floors": 8}, {"height": 90.0}):
            with self.subTest(at=at):
                s = bld.plan(rect(0, 0, 60, 40), dict(at, roof_shape="round"), 0, 48.1, 11.5)
                self.assertEqual(s.roof, "round")
                self.assertGreater(s.floors, 4)
                self.assertIsNot(s.windows, False)
                self.assertFalse(str(s.facade).startswith(bld.METALWALL))
                self.assertAlmostEqual(self._top(s), at["height"], delta=0.5)

    def test_a_low_wide_vault_ends_at_its_mapped_height(self):
        """A 120 x 100 m hall 15 m high: 0.45 x its 50 m half span is 22.5 m of vault, which stood on 2.5 m walls to
        25 m. The vault is as high as the walls leave it, with a mapped roof height above that too."""
        for more in ({}, {"roof_height": 14.5}):
            s = bld.plan(rect(0, 0, 120, 100), dict(more, roof_shape="round", height=15.0), 0, 48.1, 11.5)
            self.assertEqual((s.roof, s.height), ("round", bld.VAULT_WALL_MIN_M))
            self.assertAlmostEqual(self._top(s), 15.0, delta=0.05)
        s = bld.plan(rect(0, 0, 120, 100), {"roof_shape": "round", "height": 15.0, "roof_height": 5.0}, 0, 48.1, 11.5)
        self.assertAlmostEqual(s.height, 10.0)
        self.assertAlmostEqual(self._top(s), 15.0, delta=0.05)
        self.assertEqual(bld.plan(rect(0, 0, 120, 100), {"roof_shape": "round", "height": 3.0}, 0, 48.1, 11.5).roof,
                         "flat")

    def test_a_wide_vault_round_a_yard_stays_flat(self):
        hole = rect(30, 30, 40, 20)[::-1]
        s = bld.plan(rect(0, 0, 100, 80), {"roof_shape": "round", "height": 20.0, "_holes": [hole]}, 0, 48.1, 11.5)
        self.assertEqual(s.roof, "flat")

    def test_a_vault_outline_that_does_not_fill_its_box_stays_flat(self):
        L = np.array([[0, 0], [80, 0], [80, 20], [20, 20], [20, 80], [0, 80]], float)
        s = bld.plan(L, {"roof_shape": "round", "height": 20.0}, 0, 48.1, 11.5)
        self.assertEqual(s.roof, "flat")
        self.assertIsNot(s.windows, False)


class MlHeightTest(unittest.TestCase):
    def test_mapped_floors_overrule_an_implausible_ml_height(self):
        r = np.array([[0, 0], [20, 0], [20, 15], [0, 15]], float)
        ml = bld.plan(r, {"class": "apartments", "height": 9.4, "num_floors": 6,
                          "height_src": "Microsoft ML Buildings"}, 0, 40.7, -74.0)
        self.assertGreater(ml.height, 15.0)                         # (6 floors, not 1.57 m each)
        osm = bld.plan(r, {"class": "apartments", "height": 9.4, "num_floors": 6, "height_src": "OpenStreetMap"},
                       0, 40.7, -74.0)
        self.assertAlmostEqual(osm.height, 9.4, delta=0.01)         # (the map's own height kept)
        ok = bld.plan(r, {"class": "apartments", "height": 19.0, "num_floors": 6,
                          "height_src": "Microsoft ML Buildings"}, 0, 40.7, -74.0)
        self.assertAlmostEqual(ok.height, 19.0, delta=0.01)         # (a plausible one kept)


class SkeletonRoofTest(unittest.TestCase):
    """The straight skeleton's roofs: an L house hipped over its own outline, a pitched block round its yard."""

    def test_an_l_house_hipped_to_its_mapped_top(self):
        L = np.array([[0, 0], [12, 0], [12, 8], [5, 8], [5, 14], [0, 14]], float)
        s = bld.plan(L, {"class": "house", "roof_shape": "hipped", "height": 9.0, "roof_height": 3.0}, 0, 48.1, 11.5)
        self.assertTrue(s.skel)
        m = bld.Mesh()
        bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, bld._Looks(s.seed))
        P = np.asarray(m.P).reshape(-1, 3)
        self.assertAlmostEqual(s.height, 6.0, delta=0.01)               # (walls to the eave)
        self.assertAlmostEqual(P[:, 2].max(), 9.0, delta=0.05)          # (the roof's top at the mapped height)
        # (its eaves: EAVE_M out past the walls, as low as the slope carried on down that far)
        k = math.tan(math.radians(bld.roof_pitch(s)))
        self.assertAlmostEqual(P[:, 2].min(), 6.0 - bld.EAVE_M * k, delta=1e-6)
        self.assertAlmostEqual(P[:, 0].min(), -bld.EAVE_M, delta=1e-6)
        self.assertAlmostEqual(P[:, 1].max(), 14.0 + bld.EAVE_M, delta=1e-6)

    def test_an_l_houses_eaves_round_its_inside_corner(self):
        """Hipped skeleton roofs overhang their walls by EAVE_M as the box roofs do (an L house's roof stopped at its
        walls, the only pitched roof without eaves; 450-600 mm eaves are most of an Australian brick house's look)."""
        L = np.array([[0, 0], [12, 0], [12, 8], [5, 8], [5, 14], [0, 14]], float)
        e = bld.eave_ring(L, 0.35)
        np.testing.assert_allclose(e, [[-.35, -.35], [12.35, -.35], [12.35, 8.35], [5.35, 8.35], [5.35, 14.35],
                                       [-.35, 14.35]], atol=1e-9)
        s = bld.plan(L, {"class": "house"}, 0, -33.7, 151.1)
        self.assertTrue(s.skel)
        m = bld.Mesh()
        bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, bld._Looks(s.seed))
        P = np.asarray(m.P).reshape(-1, 3)
        self.assertLess(P[:, 2].min(), s.height)                        # (the eave under the walls' top)
        self.assertLessEqual(P[:, 2].max() - s.height, bld.SKEL_CAP_M + 1e-6)   # (the cap: the same top as before)

    def test_no_eaves_where_they_cannot_be_drawn(self):
        sliver = np.array([[0, 0], [10, 0], [0, 0.3]], float)         # a corner sharper than SKEL_EAVE_MIN_COS
        self.assertIsNone(bld.eave_ring(sliver, 0.35))
        notch = np.array([[0, 0], [10, 0], [10, 5], [5.2, 5], [5.2, 4.8], [4.8, 4.8], [4.8, 5], [0, 5]], float)
        self.assertIsNone(bld.eave_ring(notch, 0.35))                   # (its 0.4 m edge would turn over)

    def test_a_pitched_block_keeps_its_yard(self):
        import geodesy
        f = geodesy.EnuFrame(52.52, 13.40)

        def ll(pts):
            pts = np.asarray(pts, float)
            la, lo, _ = f.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            return np.stack([lo, la], 1)
        outer = ll([[20, 20], [60, 20], [60, 50], [20, 50], [20, 20]])
        yard = ll([[30, 28], [50, 28], [50, 42], [30, 42], [30, 28]])
        b = HoledFeats(["B"], [[outer, yard]], **{"class": ["apartments"], "height": [20.0], "roof_shape": ["hipped"]})
        items = bld.tile_buildings(f, 0.0, 0.0, 256.0, 256.0, [b], lambda la_, lo_: np.zeros(np.shape(la_)))
        spec = items[0][0]
        self.assertTrue(spec.skel and spec.holes)
        P = np.asarray(bld.build([(spec, 0.0, 0.0)])[0], np.float64).reshape(-1, 3)
        self.assertGreater(P[:, 2].max(), spec.height + 1.0)             # (pitched)
        self.assertFalse(((np.abs(P[:, 0] - 40.0) < 5) & (np.abs(P[:, 1] - 35.0) < 3)).any())     # (the yard open)


class SkeletonGableTest(unittest.TestCase):
    def test_an_l_house_mapped_gabled_has_gables(self):
        L = np.array([[0, 0], [12, 0], [12, 8], [5, 8], [5, 14], [0, 14]], float)
        s = bld.plan(L, {"class": "house", "roof_shape": "gabled", "height": 9.0, "roof_height": 3.0}, 0, 48.1, 11.5)
        self.assertTrue(s.skel)
        looks = bld._Looks(s.seed)
        m = bld.Mesh()
        bld._roof(m, s, np.asarray(s.ring, np.float64), s.height, looks)
        fac = looks[s.facade][0]
        M = np.asarray(m.M)
        self.assertGreaterEqual(int((M == fac).sum()), 2)               # (two gable walls: the arms' ends)
        P = np.asarray(m.P).reshape(-1, 3)
        self.assertAlmostEqual(P[:, 2].max(), 9.0, delta=0.05)
        self.assertAlmostEqual(P[:, 2].min(), 6.0, delta=1e-6)          # (gables stand on the walls: no eaves)


class SkeletonValidTest(unittest.TestCase):
    def test_a_footprint_the_skeleton_gets_wrong_keeps_a_house_sized_roof(self):
        """A house's outline cut at a carriageway's edge, its LoD2
        roof gabled 6.3 m on its 7.05 m height: the skeleton rose 18 km (an event of near-parallel edges far off) and the
        walls were cut to 2.5 m under it. The skeleton fails now (a node over its distance to the walls): the house's
        heightfield roof, its walls and roof the house's."""
        ring = np.array([[18.9178692467, 0.0452073521], [20.6767692372, 1.7992849494], [21.8247669715, 0.2728416349],
                         [24.5034039463, 2.5625249972], [22.9727422795, 4.0889654141], [28.712666233, 9.8131666211],
                         [22.9726911617, 15.9189168255], [13.1434547151, 6.1166355389]])
        self.assertLess(bld.skeleton_rise(ring), 10.0)          # (12,157 m before: 0, failed)
        s = bld.plan(ring, {"class": "house", "height": 7.0488, "roof_shape": "gabled", "roof_height": 6.3}, 0,
                     50.243, 6.9358)
        got = bld.build([(s, 400.0, 400.5)])
        P = np.asarray(got[0])
        self.assertLess(P[:, 2].max() - 400.0, 15.0)
        self.assertFalse(s.skel, "the heightfield roof, not the failed skeleton")


class OnBridgeOverWaterTest(unittest.TestCase):
    def test_a_building_mapped_on_a_bridge_over_a_river_is_left_out(self):
        """Blackfriars station: OSM's building, layer 1, along the railway bridge across
        the Thames, drawn from the water up as a 300 m block. A layer 1 footprint mostly over water is left out; its part
        on land, one at ground level over the water (a moored ship's, a pier's tests are their own) and a part mapped with
        its own bottom up (the platforms' canopy) stay."""
        river = np.array([[-500.0, -300.0], [500.0, -300.0], [500.0, -40.0], [-500.0, -40.0]])
        water = [(river, [])]
        on_bridge = np.array([[-100.0, -315.0], [-54.0, -315.0], [-54.0, 30.0], [-100.0, 30.0]])
        on_land = np.array([[-77.0, 4.0], [-46.0, 4.0], [-46.0, 62.0], [-77.0, 62.0]])
        self.assertTrue(bld.on_bridge_over_water(on_bridge, 1.0, water))
        self.assertFalse(bld.on_bridge_over_water(on_bridge, 0.0, water), "at ground level: as before")
        self.assertFalse(bld.on_bridge_over_water(on_bridge, np.nan, water), "no level mapped: as before")
        self.assertFalse(bld.on_bridge_over_water(on_land, 1.0, water))
        self.assertFalse(bld.on_bridge_over_water(on_bridge, 1.0, water, 9.0), "a canopy 9 m up")
        self.assertFalse(bld.on_bridge_over_water(on_bridge, 1.0, None))

    def test_tile_buildings_leave_out_the_station_but_keep_a_bridge_support(self):
        """In tile_buildings: the layer 1 footprint over the river goes, the same footprint on a mapped bridge support
        (a Tower Bridge tower: support_rings) stays (Codex's review)."""
        import geodesy
        f = geodesy.EnuFrame(51.51, -0.10)

        def ll(x, y, w, d):
            e = np.array([x, x + w, x + w, x, x]); n = np.array([y, y, y + d, y + d, y])
            la, lo, _ = f.enu_to_geodetic(e, n, 0.0)
            return np.stack([lo, la], 1)
        river = np.array([[-50.0, 40.0], [300.0, 40.0], [300.0, 200.0], [-50.0, 200.0]])
        flat = lambda la, lo: np.zeros(np.shape(la))
        b = Feats(["S", "L"], [ll(20, 60, 40, 120), ll(150, 10, 20, 20)],
                  **{"class": ["train_station", ""], "height": [15.0, 9.0], "level": [1.0, 1.0]})
        items = bld.tile_buildings(f, 0, 0, 256, 256, [b], flat, water_xy=[(river, [])])
        self.assertEqual(len(items), 1, "the station over the river left out, the one on land kept")
        support = np.array([[10.0, 50.0], [70.0, 50.0], [70.0, 190.0], [10.0, 190.0]])
        items = bld.tile_buildings(f, 0, 0, 256, 256, [b], flat, water_xy=[(river, [])],
                                   supports=[(support, "grey")])
        self.assertEqual(len(items), 2, "a bridge's own support stays")


import genground  # noqa: E402


@mock.patch.object(genground, "ON", False)      # (the 1 m photos' path, BNE_GEN_GROUND=off)
class RoofPhotoTest(unittest.TestCase):
    """Roof colours from the aerial photo (RoofPhoto, native roof_photo_colours)."""

    def test_a_tile_near_the_car_fetches_its_photo_urgent(self):
        # the road tiles round the car (blockworker.roads_geo: urgent_photos) ask for their roof photo ahead of the far
        # field's photos from the same host; the others as before
        import geodesy
        asked = []

        class Reader:
            @staticmethod
            def urgent():
                import contextlib
                asked.append("urgent")
                return contextlib.nullcontext()

            @staticmethod
            def fetch_lazy(frame, x0, y0, size, px):
                asked.append("fetch_lazy")
                return 0

            @staticmethod
            def render(frame, x0, y0, size, px):
                asked.append("render")
                return np.zeros((px, px, 3), np.uint8), {"france": px * px}

            @staticmethod
            def lazy_state(frame, x0, y0, size, px):
                return True, None, []

        frame = geodesy.EnuFrame(46.17, 1.87)
        with mock.patch.object(bld, "_photo_sources", return_value=("france",)), \
                mock.patch.object(bld, "_photo_reader_live", return_value=Reader()):
            with bld.urgent_photos(True):
                f = bld.RoofPhotoFuture(frame, 0.0, 0.0, 100.0, 100.0, tempfile.gettempdir())
            self.assertIsNotNone(f.fut.result(5)[0])
            self.assertEqual(asked, ["urgent", "fetch_lazy", "render"])
            asked.clear()
            f = bld.RoofPhotoFuture(frame, 0.0, 0.0, 100.0, 100.0, tempfile.gettempdir())
            self.assertIsNotNone(f.fut.result(5)[0])
            self.assertEqual(asked, ["fetch_lazy", "render"])

    class _Reader:
        """A stand-in photo reader: render's texel counts (used), lazy_state's answer (ready, the deciding answers'
        expiry), an ImageryError to raise."""

        def __init__(self, used_share=1.0, ready=True, error=False, expiry=None):
            self.used_share, self.ready, self.error, self.expiry = used_share, ready, error, expiry
            self.asked = []

        def urgent(self):
            import contextlib
            return contextlib.nullcontext()

        def fetch_lazy(self, frame, x0, y0, size, px):
            self.asked.append("fetch_lazy")
            if self.error:
                import imagery
                raise imagery.ImageryError("md6in: HTTP 503")
            return 1

        def render(self, frame, x0, y0, size, px):
            self.asked.append("render")
            n = int(px * px * self.used_share)
            return np.zeros((px, px, 3), np.uint8), {"md6in": n, "none": px * px - n}

        def lazy_state(self, frame, x0, y0, size, px):
            return self.ready, self.expiry, ([] if self.ready else [("md6in", 17, 0, 0)])

    def photo_final(self, reader, online=True):
        import geodesy
        with mock.patch.object(bld, "_photo_sources", return_value=("md6in",)), \
                mock.patch.object(bld, "_photo_reader_live", return_value=reader), \
                mock.patch("streetfront._photo_reader", lambda *_a: reader):
            return bld.roof_photo_final(geodesy.EnuFrame(39.2833, -76.5967), 0.0, 0.0, 100.0, 100.0,
                                        tempfile.gettempdir(), online)

    def test_a_photo_too_short_once_decided_is_final_until_its_answers_expire(self):
        # 2026-11-13: every road tile of a Fells Point session faulted on its roofs' photo (797 not kept): md6in was
        # remembered missing there. Online the lazy tiles are fetched first; a None is a fault only when the photo
        # could not be had (a fetch failed, a lazy tile not decided yet); where the sources hold too little of the tile
        # once all is decided it is final, but only until the first "nothing there" answer expires (a miss's TTL, and
        # within NEG_RECHECK_S for the non-lazy sources' misses)
        import time as _time
        r = self._Reader()
        ph, final, until = self.photo_final(r)
        self.assertIsNotNone(ph)
        self.assertEqual((final, until), (True, None))
        self.assertEqual(r.asked, ["fetch_lazy", "render"])
        now = _time.time()
        ph, final, until = self.photo_final(self._Reader(used_share=0.5, ready=True))
        self.assertEqual((ph, final), (None, True))
        self.assertAlmostEqual(until, now + bld.NEG_RECHECK_S, delta=60)
        ph, final, until = self.photo_final(self._Reader(used_share=0.5, ready=True, expiry=now + 600))
        self.assertEqual((ph, final, until), (None, True, now + 600), "the miss that decides expires first")
        ph, final, until = self.photo_final(self._Reader(used_share=0.5, ready=False))
        self.assertEqual((ph, final), (None, False), "a lazy tile not decided: not yet")
        ph, final, until = self.photo_final(self._Reader(error=True))
        self.assertEqual((ph, final), (None, False), "a failed fetch: not had")
        ph, final, until = self.photo_final(self._Reader(expiry=now + 900))
        self.assertIsNotNone(ph)
        self.assertEqual(until, now + 900, "a later source's photo where an earlier one's miss expires")
        r = self._Reader(used_share=0.0, ready=False)
        ph, final, until = self.photo_final(r, online=False)
        self.assertEqual((ph, final), (None, False))
        self.assertEqual(r.asked, ["render"], "offline: nothing fetched")
        import geodesy
        with mock.patch.object(bld, "_photo_sources", return_value=()):
            self.assertEqual(bld.roof_photo_final(geodesy.EnuFrame(10.0, 10.0), 0, 0, 10, 10, "/nowhere", True),
                             (None, True, None), "no regional photo there: for good")

    def test_only_a_photo_not_had_faults_the_tile_and_an_expiring_answer_bounds_its_keep(self):
        import time as _time
        import geodesy
        import revisit
        frame = geodesy.EnuFrame(39.2833, -76.5967)
        soon = _time.time() + 600
        ring = [np.array([[10, 10], [30, 10], [30, 30], [10, 30]], float)]
        for reader, faults, until in ((self._Reader(), 0, None),
                                      (self._Reader(used_share=0.3, ready=True, expiry=soon), 0, soon),
                                      (self._Reader(expiry=soon), 0, soon),
                                      (self._Reader(used_share=0.3, ready=False), 1, None),
                                      (self._Reader(error=True), 1, None)):
            with mock.patch.object(bld, "_photo_sources", return_value=("md6in",)), \
                    mock.patch.object(bld, "_photo_reader_live", return_value=reader):
                f = bld.RoofPhotoFuture(frame, 0.0, 0.0, 100.0, 100.0, tempfile.gettempdir())
                with revisit.scope() as b:
                    f.colours(ring)
                self.assertEqual((b.n, b.until), (faults, until), (reader.used_share, reader.ready, reader.error))
                self.assertEqual(b.complete, faults == 0 and until is None)
                self.assertEqual(b.kept_until(), (faults == 0, until))

    def test_a_photo_late_past_the_wait_faults_the_tile(self):
        import concurrent.futures
        import revisit
        f = bld.RoofPhotoFuture.__new__(bld.RoofPhotoFuture)
        f.fut = concurrent.futures.Future()         # (never done)
        with mock.patch.object(bld, "ROOF_PHOTO_WAIT_S", 0.05), revisit.scope() as b:
            self.assertIsNone(f.colours([np.array([[0, 0], [5, 0], [5, 5]], float)]))
        self.assertEqual(b.n, 1)

    def test_a_tile_the_car_is_about_to_reach_does_not_wait_out_the_photo(self):
        import concurrent.futures
        import revisit
        import time
        import townentry
        import waits
        f = bld.RoofPhotoFuture.__new__(bld.RoofPhotoFuture)
        f.fut = concurrent.futures.Future()         # (never done)
        ring = [np.array([[0, 0], [5, 0], [5, 5]], float)]
        t0 = time.monotonic()
        with townentry.patience(0.1), waits.collect() as w, revisit.scope() as b:
            self.assertIsNone(f.colours(ring))
        self.assertLess(time.monotonic() - t0, 2.0, "not ROOF_PHOTO_WAIT_S")
        self.assertEqual(b.n, 1, "not kept: built again with its photo for the next visit")
        self.assertGreater(w.get("roof photo", 0.0), 0.05)
        # a tile the car is still far from gives way as soon as other jobs wait for its process
        import pools
        with townentry.patience(30.0), mock.patch.object(pools, "backlog", lambda: 1), revisit.scope() as b:
            t0 = time.monotonic()
            self.assertIsNone(f.colours(ring))
            self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(b.n, 1)
        with mock.patch.object(pools, "backlog", lambda: 1), mock.patch.object(bld, "ROOF_PHOTO_WAIT_S", 0.3):
            t0 = time.monotonic()           # (nobody moving: no patience, the whole wait whatever the pool does)
            self.assertIsNone(f.colours(ring))
            self.assertGreater(time.monotonic() - t0, 0.25)
        with townentry.patience(0.0):               # (a photo that is here is read whatever the hurry)
            f.fut.set_result((None, True, None))
            with waits.collect() as w, revisit.scope() as b:
                self.assertIsNone(f.colours(ring))
        self.assertEqual((b.n, w), (0, {}))

    def test_which_geotiles_are_near_the_car(self):
        import blockworker
        import geotiles
        gx, gy = geotiles.tile_of(46.1714, 1.8714)
        self.assertTrue(blockworker._geo_near(gx, gy, 46.1714, 1.8714))
        self.assertFalse(blockworker._geo_near(gx + 4, gy, 46.1714, 1.8714))

    def photo(self, roof=(180, 70, 50), tree=None):
        rgb = np.full((100, 100, 3), (90, 90, 90), np.uint8)           # 1 m pixels over [0, 100] x [0, 100]
        rgb[40:60, 30:70] = roof                                       # a 40 x 20 m roof: x 30..70, y 40..60
        if tree is not None:
            rgb[40:60, 30:30 + tree] = (40, 110, 40)
        return bld.RoofPhoto(rgb, 0.0, 0.0, 100.0)

    def test_the_roof_s_median_colour(self):
        ring = np.array([[30, 40], [70, 40], [70, 60], [30, 60]], float)
        c = self.photo().colours([ring])
        np.testing.assert_allclose(c[0], np.array([180, 70, 50]) / 255.0, atol=1e-9)

    def test_the_outline_s_edge_and_a_tree_left_out(self):
        # (an outline 2 m too big still reads the roof inside its inset; a tree over a third of it is left out)
        ring = np.array([[28, 38], [72, 38], [72, 62], [28, 62]], float)
        c = self.photo(tree=12).colours([ring])
        self.assertTrue(np.isfinite(c[0]).all())
        self.assertGreater(c[0][0], c[0][1] + 0.2, "the red roof, not the tree or the street")

    def test_a_roof_under_trees_has_none(self):
        ring = np.array([[30, 40], [70, 40], [70, 60], [30, 60]], float)
        self.assertTrue(np.isnan(self.photo(tree=30).colours([ring])[0]).all())

    def test_the_tint_shows_the_photo_s_colour(self):
        t = bld.photo_tint(bld.ROOF_SHINGLE, (0.5, 0.29, 0.23))
        mean = bld.ROOF_TEX_MEAN[bld.ROOF_SHINGLE]
        shown = [a * b for a, b in zip(t, mean)]
        np.testing.assert_allclose(shown, (0.5, 0.29, 0.23), atol=0.02)
        self.assertEqual(bld.photo_tint(bld.ROOF_FLAT, (0.95, 0.95, 0.95)), (1.0, 1.0, 1.0), "at most the texture")

    def test_a_mapped_colour_wins(self):
        ring = np.array([[0, 0], [12, 0], [12, 9], [0, 9]], float)
        mapped = bld.plan(ring, {"class": "house", "roof_color": "red", "_roof_photo": (0.2, 0.2, 0.6)})
        photo = bld.plan(ring, {"class": "house", "_roof_photo": (0.2, 0.2, 0.6)})
        self.assertNotEqual(mapped.roof_mat, photo.roof_mat)
        self.assertIn("|c_", photo.roof_mat)

    def test_a_white_flat_roof_takes_the_light_texture(self):
        ring = np.array([[0, 0], [40, 0], [40, 30], [0, 30]], float)
        white = bld.plan(ring, {"class": "retail", "roof_shape": "flat", "_roof_photo": (0.9, 0.9, 0.9)})
        dark = bld.plan(ring, {"class": "retail", "roof_shape": "flat", "_roof_photo": (0.3, 0.3, 0.32)})
        self.assertTrue(white.roof_mat.startswith(bld.ROOF_BRIGHT_MAT + "|c_"), white.roof_mat)
        self.assertTrue(dark.roof_mat.startswith(bld.ROOF_FLAT + "|c_"), dark.roof_mat)


class TankTest(unittest.TestCase):
    """Round tanks and silos (TANK_CLASSES): painted steel or concrete with a shallow dome, not a shed."""

    def ring(self, r=10.0, n=24):
        t = np.linspace(0, 2 * np.pi, n + 1)[:-1]
        return np.c_[r * np.cos(t), r * np.sin(t)]

    def test_a_round_tank(self):
        sp = bld.plan(self.ring(), {"class": "storage_tank"})
        self.assertEqual((sp.cls, sp.roof, sp.windows), ("tank", "dome", False))
        self.assertLess(sp.pitch, 20.0, "a shallow dome")
        P, UV, T, M, mats, C = bld.build([(sp, 0.0, 0.0)])
        top = float(np.asarray(P)[:, 2].max())
        self.assertAlmostEqual(top, sp.height + 0.12 * 20.0, delta=0.6)
        self.assertIsNotNone(bld.collision_mesh([(sp, 0.0, 0.0)]))

    def test_a_silo_and_what_is_not_a_tank(self):
        silo = bld.plan(self.ring(4.0), {"class": "silo"})
        self.assertEqual(silo.cls, "tank")
        self.assertGreater(silo.height, 8.0, "a silo is tall")
        square = np.array([[0, 0], [20, 0], [20, 20], [0, 20]], float)
        self.assertNotEqual(bld.plan(square, {"class": "storage_tank"}).cls, "tank")
        self.assertNotEqual(bld.plan(self.ring(), {"class": "storage_tank", "roof_shape": "flat"}).cls, "tank",
                            "a mapped roof shape: as mapped")


class ChimneyTest(unittest.TestCase):
    """Pitched-roof houses: CHIMNEY_SHARE of them have a stack over the ridge; never sheds or barns."""

    def test_some_houses_have_one(self):
        ring = np.array([[0, 0], [12, 0], [12, 8], [0, 8]], float)
        over, n = 0, 0
        for k in range(60):
            sp = bld.plan(ring + k * 0.37, {"class": "house", "roof_shape": "gabled", "height": 7.0,
                                            "roof_height": 2.5})
            if sp.roof != "gabled":
                continue
            n += 1
            P = np.asarray(bld.build([(sp, 0.0, 0.0)])[0])
            ridge = 7.0 + 0.1           # (the ridge 7 m up, the eave's overhang aside)
            over += P[:, 2].max() > ridge + 0.5
        self.assertGreater(n, 40)
        self.assertTrue(0.35 * n < over < 0.75 * n, f"{over} of {n} with a chimney")

    def test_not_on_a_barn(self):
        ring = np.array([[0, 0], [12, 0], [12, 8], [0, 8]], float)
        for k in range(20):
            sp = bld.plan(ring + k * 0.37, {"class": "barn", "roof_shape": "gabled", "height": 7.0, "roof_height": 2.5})
            P = np.asarray(bld.build([(sp, 0.0, 0.0)])[0])
            self.assertLessEqual(P[:, 2].max(), 7.0 + 0.5)


class TankInfraTest(unittest.TestCase):
    """Storage tanks mapped as infrastructure (tank_rings, _tank_items)."""

    def ring(self, r=10.0, n=24):
        t = np.linspace(0, 2 * np.pi, n + 1)[:-1]
        return np.c_[r * np.cos(t), r * np.sin(t)]

    def test_a_mapped_tank_with_no_building_is_drawn(self):
        # (tank_rings: a storage tank mapped as infrastructure; one a building stands over is that building's)
        import geodesy
        frame = geodesy.EnuFrame(51.884, 4.3765)
        ring = self.ring(12.0) + [100.0, 100.0]
        elev = lambda la, lo: np.full(np.shape(la), 2.0)
        got = bld._tank_items(frame, 0.0, 0.0, 256.0, 256.0, elev, [(ring, {"class": "storage_tank", "height": 14.0})],
                              set())
        self.assertEqual(len(got), 1)
        sp, g0, g1 = got[0]
        self.assertEqual((sp.cls, sp.roof), ("tank", "dome"))
        self.assertAlmostEqual(sp.height + 0.12 * 24.0, 14.0, delta=0.3)
        self.assertEqual(bld._tank_items(frame, 0.0, 0.0, 256.0, 256.0, elev,
                                         [(ring, {"class": "storage_tank"})], {0}), [], "used by a building: not again")
        self.assertEqual(bld._tank_items(frame, 0.0, 0.0, 256.0, 256.0, elev,
                                         [(ring + [300.0, 0.0], {"class": "storage_tank"})], set()), [],
                         "another tile's")


class EraTest(unittest.TestCase):
    """A known construction year (3DBAG's, OSM's start_date) biases the facade: old brick, post-war panels."""

    def share(self, year, test):
        ring = np.array([[0, 0], [40, 0], [40, 14], [0, 14]], float)
        n = 0
        for k in range(150):
            sp = bld.plan(ring + k * 0.31, {"class": "apartments", "num_floors": 6, "_year": year}, 1, 52.37, 4.89)
            n += test(str(sp.facade))
        return n / 150.0

    def test_eras(self):
        self.assertEqual(bld.era(1890), "old")
        self.assertEqual(bld.era(1972), "postwar")
        self.assertEqual(bld.era("2015"), "new")
        self.assertIsNone(bld.era(1940))
        self.assertIsNone(bld.era(None))
        brick = lambda f: "brick" in f
        self.assertGreater(self.share(1890, brick), self.share(None, brick) + 0.1, "old: more brick")
        self.assertGreater(self.share(1970, lambda f: f.startswith(bld.PANEL)), 0.4, "post-war: panel slabs")
        self.assertEqual(self.share(None, lambda f: f.startswith(bld.PANEL)), 0.0)


class TurbineBaseTest(unittest.TestCase):
    """A wind turbine's base mapped as a building is left out (GitHub #1085: Herzogenrath's R90004, a 10 m round
    building=yes round the tower, stood in the turbine)."""

    def setUp(self):
        import geotiles
        self.f = geotiles.WorldFrame(50.8949989, 6.1405846)     # (OSM node 251685395, in the bundled index)

    def ring(self, cx, cy, r, k):
        a = np.linspace(0, 2 * np.pi, k, endpoint=False)
        return np.c_[cx + r * np.cos(a), cy + r * np.sin(a)]

    def feats(self, rings):
        import mapgeom
        coords, off = [], [0]
        for r in rings:
            r = np.vstack([r, r[:1]])
            la, lo, _ = self.f.enu_to_geodetic(r[:, 0], r[:, 1], 0.0)
            coords.extend(zip(lo, la))
            off.append(len(coords))
        k = len(rings)
        return mapgeom.Features(layer="buildings", ids=np.array([f"w{i}" for i in range(k)]),
                                kind=np.full(k, mapgeom.POLYGON, np.uint8),
                                part_off=np.arange(k + 1, dtype=np.int64), ring_off=np.arange(k + 1, dtype=np.int64),
                                coord_off=np.array(off, np.int64), lonlat=np.array(coords, np.float64),
                                attrs={"height": np.full(k, np.nan)})

    def kept(self, rings):
        items = bld.tile_buildings(self.f, -128, -128, 128, 128, [self.feats(rings)],
                                   lambda la, lo: np.zeros(np.shape(la)))
        return len(items)

    def test_the_base_round_the_tower_is_left_out_a_hut_beside_it_kept(self):
        base = self.ring(0.0, 0.0, 4.8, 10)                 # (the mapped base: 10 nodes, 9.6 m across)
        hut = self.ring(14.0, 6.0, 2.5, 4)                  # (a transformer hut beside it)
        self.assertEqual(self.kept([base]), 0)
        self.assertEqual(self.kept([hut]), 1)
        self.assertEqual(self.kept([base, hut]), 1)

    def test_a_large_footprint_round_a_turbine_and_the_switch_off_keep_it(self):
        self.assertEqual(self.kept([self.ring(0.0, 0.0, 15.0, 4)]), 1)     # (450 m²: a building, not a base)
        old = bld.TURBINE_BASE_ON
        bld.TURBINE_BASE_ON = False
        try:
            self.assertEqual(self.kept([self.ring(0.0, 0.0, 4.8, 10)]), 1)
        finally:
            bld.TURBINE_BASE_ON = old

    def test_a_small_turbine_on_a_house_leaves_the_house(self):
        import windturbines
        t = windturbines.Turbine("osm:node:1", 50.8949989, 6.1405846, {"rotor:diameter": "3"}, 0)
        real = windturbines.near
        windturbines.near = lambda *a: (t,)
        try:
            self.assertEqual(self.kept([self.ring(0.0, 0.0, 6.0, 4)]), 1)
        finally:
            windturbines.near = real


class MappedRoofTest(unittest.TestCase):
    """A roof shape the map gives on a part is drawn, not downgraded (streets.gl study, 2026-11-11: One World Trade
    Center's corner triangles, skillions 362 m tall facing roof:direction)."""

    def test_tall_walls_above_a_sloped_eave_have_floors_of_windows(self):
        # One World Trade Center's corner walls rise 362 m over their eave: floors of the window sheet, not the plain
        # sliver (streets.gl study proposal 3); a house's gable stays plain
        tri = np.array([(0.0, 0.0), (32.0, 0.0), (0.0, 32.0)])
        attrs = {"class": "", "height": 417.0, "roof_shape": "skillion", "roof_height": 362.0,
                 "roof_direction": 225.0, "seed_id": 7}
        spec = bld.plan(tri, attrs, lat=40.713, lon=-74.013, dense=True)
        spec.plain, spec.wall = False, False
        fac = (bld._FACADE_MI, (255, 255, 255, 255))
        m = bld.Mesh()
        bld._hf_roof(m, spec, tri, 55.0, (bld._TILES_MI, (255, 255, 255, 255)), fac)
        P, UV = m.arrays()[:2]
        T, M = np.asarray(m.T).reshape(-1, 3), np.asarray(m.M)
        wall = np.zeros(len(P), bool)
        wall[T[M == bld._FACADE_MI].ravel()] = True
        high = wall & (P[:, 2] > 55.0 + 10.0)
        self.assertTrue(high.any())
        self.assertFalse(np.any(UV[high, 1] > 0.99), "no sliver strip up the tall walls")
        self.assertGreater(np.ptp(UV[high, 0]), 1.0, "bays along the wall")
        house = bld.plan(rect(0, 0, 12, 8), {"class": "house", "roof_shape": "skillion", "roof_direction": 180.0},
                         0, 48.1, 11.5)
        self.assertFalse(bld._slope_floors(bld.Mesh(), house, np.zeros((1, 6)), 6.0, fac))

    def test_triangle_skillion_kept_and_sloped_along_its_direction(self):
        tri = np.array([(0.0, 0.0), (32.0, 0.0), (0.0, 32.0)])          # a right triangle, legs along the axes
        for d in (225.0, 45.0):
            attrs = {"class": "", "height": 417.0, "roof_shape": "skillion", "roof_height": 362.0,
                     "roof_direction": d, "seed_id": 7}
            spec = bld.plan(tri, attrs, lat=40.713, lon=-74.013, dense=True)
            self.assertEqual(spec.roof, "skillion", d)
            self.assertTrue(spec.hf)
            self.assertAlmostEqual(spec.slope_dir, d)
            m = bld.Mesh()
            bld._hf_roof(m, spec, tri, 55.0, (0, (255, 255, 255, 255)), (1, (255, 255, 255, 255)))
            P = m.arrays()[0]
            top = P[np.argmax(P[:, 2])]
            self.assertAlmostEqual(float(P[:, 2].max()), 55.0 + 362.0, delta=0.5, msg="the mapped rise")
            # (faces 225, south-west: high at the north-east corner(s), the hypotenuse; faces 45: high at the origin)
            if d == 225.0:
                self.assertGreater(float(top[0] + top[1]), 30.0)
            else:
                self.assertLess(float(top[0] + top[1]), 2.0)

    def test_slender_crown_fin_keeps_its_skillion(self):
        fin = np.array([(0.0, 0.0), (18.0, 0.0), (18.0, 2.6), (0.0, 2.6)])
        attrs = {"class": "", "height": 40.0, "roof_shape": "skillion", "roof_height": 6.0, "roof_direction": 119.0,
                 "seed_id": 3}
        spec = bld.plan(fin, attrs, lat=40.75, lon=-73.98, dense=True)
        self.assertEqual(spec.roof, "skillion")
        self.assertNotEqual(spec.cls, "mast")

    def test_skyline_keeps_the_skillion_slope(self):
        tri = np.array([(0.0, 0.0), (32.0, 0.0), (0.0, 32.0)])
        attrs = {"class": "", "height": 417.0, "roof_shape": "skillion", "roof_height": 362.0,
                 "roof_direction": 225.0, "seed_id": 7}
        spec = bld.plan(tri, attrs, lat=40.713, lon=-74.013, dense=True)
        rise = bld.skillion_rise(spec, tri)
        self.assertAlmostEqual(float(rise.min()), 0.0)
        self.assertAlmostEqual(float(rise.max()), 362.0, delta=0.5)
        self.assertAlmostEqual(float(rise[0]), 0.0, msg="low at the corner it faces (south-west)")
        (mesh,) = bld._sky_mesh([(spec, 0.0, 0.0)])
        P = mesh[0]
        self.assertAlmostEqual(float(P[:, 2].max() - spec.height - spec.min_h), 362.0, delta=1.5)


class TileModelsTest(unittest.TestCase):
    """tq529 D1: the tile's 3dmr.eu / local model discovery (road_tile_items' old tail) is buildings.tile_models, run
    by blockworker._tile_parts before worldprops.tile_props and handed to road_tile_items as custom=; road_tile_items
    without custom= still runs it itself, at its end (earthd's no-pool path and the fallback caller, as before). Each
    model of either scan (tile_models, bridge_footprints) first asks whether the job is still wanted
    (xproc.check_cancel, outside the per-model try: pools.Abandoned is an Exception)."""

    def setUp(self):
        import geodesy
        self.f = geodesy.EnuFrame(39.28, -76.59)
        self.addCleanup(self._uncancel)

    @staticmethod
    def _uncancel():
        import xproc
        xproc.set_thread_cancel(None)

    class MD:
        def cell(self, key, layers=None, kind=None):
            return type("C", (), {"layers": {}})()

    def at(self, x, y):
        la, lo, _ = self.f.enu_to_geodetic(x, y, 0.0)
        return float(la), float(lo)

    def test_tile_models_is_road_tile_items_custom(self):
        inside = self.at(50.0, 60.0)
        outside = self.at(900.0, 60.0)
        pos = {24: inside, 25: outside, 26: inside}
        local = {"id": "local_x", "lat": inside[0], "lon": inside[1]}

        def model_position(mid, cache_dir, iface=None, timeout=30.0, near=None):
            return (pos[mid][0], pos[mid][1], False, "api")

        ground = lambda la, lo: np.zeros(np.shape(la))
        with mock.patch("threedmr.region_ids", return_value=[26, 24, 25]), \
             mock.patch("threedmr.model_position", side_effect=model_position), \
             mock.patch("threedmr.local_models", return_value=[local]):
            want = bld.road_tile_items(self.f, 0, 0, self.MD(), ground, cache_dir="/tmp/whatever")[1]
            got = bld.tile_models(self.f, 0, 0, "/tmp/whatever")
        self.assertEqual([c["id"] for c in got], [26, 24, "local_x"], "region order, then the local catalog's")
        self.assertEqual(got, want)
        self.assertEqual(bld.tile_models(self.f, 0, 0, None), [], "no cache_dir: no search, no catalog")

    def test_road_tile_items_takes_the_custom_it_is_given(self):
        # (blockworker._tile_parts ran tile_models before tile_props: road_tile_items returns that very list and asks
        # 3dmr.eu nothing more)
        ground = lambda la, lo: np.zeros(np.shape(la))
        given = [{"id": 24, "xy": (50.0, 60.0), "latlon": self.at(50.0, 60.0), "source": "api"}]
        with mock.patch("threedmr.region_ids", return_value=[24]) as rid, \
             mock.patch("threedmr.model_position") as mp, \
             mock.patch("threedmr.local_models", return_value=[]) as lm:
            _items, custom = bld.road_tile_items(self.f, 0, 0, self.MD(), ground, cache_dir="/tmp/whatever",
                                                 custom=given)
            self.assertIs(custom, given)
            self.assertEqual((rid.call_count, mp.call_count, lm.call_count), (0, 0, 0))
            _items, empty = bld.road_tile_items(self.f, 0, 0, self.MD(), ground, cache_dir="/tmp/whatever",
                                                custom=[])
            self.assertEqual(empty, [], "an empty list given is the answer too (not None: no search)")
            self.assertEqual(rid.call_count, 0)

    def _cancel_run(self, scan, cancel_at):
        """The model ids model_position was asked for when the job is cancelled at model cancel_at (0: before the
        first), and whether the scan raised pools.Abandoned."""
        import pools
        import xproc
        flag = [cancel_at == 0]
        asked = []
        xproc.set_thread_cancel(lambda: flag[0])
        near = self.at(50.0, 60.0)

        def model_position(mid, cache_dir, iface=None, timeout=30.0, near=None):
            asked.append(mid)
            if mid == cancel_at:
                flag[0] = True          # (a teleport leaves the place while this model's requests are in flight)
            return (near[0], near[1], False, "api")

        try:
            with mock.patch("threedmr.region_ids", return_value=[1, 2, 3]), \
                 mock.patch("threedmr.model_position", side_effect=model_position), \
                 mock.patch("threedmr.local_models", return_value=[]), \
                 mock.patch("threedmr.bridge_footprint", return_value={"bridge": False}):
                scan()
        except pools.Abandoned:
            return asked, True
        finally:
            xproc.set_thread_cancel(None)
        return asked, False

    def test_a_cancel_stops_the_scans_before_the_next_model(self):
        ground = lambda la, lo: np.zeros(np.shape(la))
        scans = {
            "road_tile_items": lambda: bld.road_tile_items(self.f, 0, 0, self.MD(), ground, cache_dir="/tmp/whatever"),
            "bridge_footprints": lambda: bld.bridge_footprints(self.f, 0, 0, "/tmp/whatever",
                                                               cell_fn=lambda key: None),
        }
        scans["tile_models"] = lambda: bld.tile_models(self.f, 0, 0, "/tmp/whatever")
        for name, scan in scans.items():
            with self.subTest(scan=name):
                self.assertEqual(self._cancel_run(scan, 1), ([1], True),
                                 "cancelled during model 1: Abandoned before model 2's first request")
                self.assertEqual(self._cancel_run(scan, 2), ([1, 2], True))
                self.assertEqual(self._cancel_run(scan, 0), ([], True), "cancelled before: no request at all")
                self.assertEqual(self._cancel_run(scan, 99), ([1, 2, 3], False), "not cancelled: every model")

    def test_a_shielded_or_unset_check_changes_nothing(self):
        # (byte-neutral when not cancelled: a thread whose own check says False, and one with none)
        import xproc
        near = self.at(50.0, 60.0)
        outs = []
        for check in (None, lambda: False):
            xproc.set_thread_cancel(check)
            with mock.patch("threedmr.region_ids", return_value=[1, 2]), \
                 mock.patch("threedmr.model_position", return_value=(near[0], near[1], False, "api")), \
                 mock.patch("threedmr.local_models", return_value=[]):
                outs.append(bld.road_tile_items(self.f, 0, 0, self.MD(), lambda la, lo: np.zeros(np.shape(la)),
                                                cache_dir="/tmp/whatever")[1])
        self.assertEqual(outs[0], outs[1])
        self.assertEqual([c["id"] for c in outs[0]], [1, 2])


class PorchRoadTest(unittest.TestCase):
    """A detached house's front porch stays clear of nearby carriageways (doors())."""

    RING = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 8.0], [0.0, 8.0]], np.float64)

    def spec(self, ring=None):
        r = self.RING if ring is None else ring
        s = bld.plan(r, {"class": "house", "roof_shape": "gabled", "seed_id": "porch-road-1"}, 0, 39.4, -77.4)
        s.porch, s.stoop, s.eave, s.fr_house = True, None, None, None
        return s

    def run_doors(self, lines, ring=None):
        s = self.spec(ring)
        rows = bld.doors([(s, 10.0, 10.0)], lines, 0.0, 0.0, infer_fences=False)
        door = [r for r in rows if r[0] == bld.G_DOOR]
        self.assertEqual(len(door), 1)
        return s, door[0]

    def test_room_enough_keeps_porch_and_deck_door(self):
        # 5.0 m from south wall (y=0) to road edge (y=-5.0) > 2.4 m porch roof + 0.3 m tolerance
        road = (np.array([(-50.0, -8.0), (60.0, -8.0)]), 3.0, "residential", False)
        s, door = self.run_doors([road])
        self.assertTrue(s.porch)
        self.assertAlmostEqual(door[3], 10.0 + bld.PORCH_DECK_M, places=2)

    def test_close_front_road_drops_porch_and_grounds_door(self):
        # 2.0 m from south wall (y=0) to road edge (y=-2.0): a 2.4 m porch roof would stand 0.4 m in the lane
        road = (np.array([(-50.0, -6.0), (60.0, -6.0)]), 4.0, "residential", True)
        s, door = self.run_doors([road])
        self.assertFalse(s.porch)
        self.assertAlmostEqual(door[3], 10.0, places=2)
        built = bld.build([(s, 10.0, 10.0)])
        # Only the gabled roof's 0.35 m eave overhangs south of y=0; no 2.4 m porch deck/roof is built.
        self.assertGreater(float(np.asarray(built[0])[:, 1].min()), -0.5)

    def test_clearance_boundary_matches_roof_plus_tolerance(self):
        # Porch roof reaches PORCH_DEPTH_M + 0.2 = 2.40 m; with ROAD_CLEAR_TOL_M = 0.30 m, 2.70 m is required.
        clear_road = (np.array([(-50.0, -5.75), (60.0, -5.75)]), 3.0, "residential", False)
        tight_road = (np.array([(-50.0, -5.65), (60.0, -5.65)]), 3.0, "residential", False)
        s_ok, d_ok = self.run_doors([clear_road])
        s_no, d_no = self.run_doors([tight_road])
        self.assertTrue(s_ok.porch)
        self.assertAlmostEqual(d_ok[3], 10.0 + bld.PORCH_DECK_M, places=2)
        self.assertFalse(s_no.porch)
        self.assertAlmostEqual(d_no[3], 10.0, places=2)

    def test_side_street_clipping_porch_corner_drops_porch(self):
        # Front road is 5.0 m away, but a service stub south of the wall clips the west roof edge (x=1.10, y=-2.40).
        front = (np.array([(-50.0, -8.0), (60.0, -8.0)]), 3.0, "residential", False)
        side = (np.array([(0.0, -12.0), (0.0, -2.0)]), 1.5, "service", False)
        s, door = self.run_doors([front, side])
        self.assertFalse(s.porch)
        self.assertAlmostEqual(door[3], 10.0, places=2)

    def test_footway_does_not_drop_porch(self):
        footway = (np.array([(-50.0, -4.0), (60.0, -4.0)]), 2.0, "footway", False)
        s, door = self.run_doors([footway])
        self.assertTrue(s.porch)
        self.assertAlmostEqual(door[3], 10.0 + bld.PORCH_DECK_M, places=2)

    def test_narrow_wall_uses_clamped_porch_center(self):
        # 8.0 m front wall (Le < 9.0 -> door at 0.22 or 0.78 of Le): porch width w=6.0 clamps c0 into [3.0, 5.0],
        # roof spans [c0 - 3.15, c0 + 3.15]. Verify a side stub clipping that clamped roof drops the porch.
        ring = np.array([[0.0, 0.0], [8.0, 0.0], [8.0, 8.0], [0.0, 8.0]], np.float64)
        front = (np.array([(-50.0, -8.0), (60.0, -8.0)]), 3.0, "residential", False)
        s0, _ = self.run_doors([front], ring=ring)
        self.assertTrue(s0.porch)
        w = min(8.0 * 0.75, 7.5)
        c0 = float(np.clip(s0.door[1], w / 2.0, 8.0 - w / 2.0))
        roof_right = c0 + w / 2.0 + 0.15
        clip_stub = (np.array([(roof_right + 1.4, -12.0), (roof_right + 1.4, -2.0)]), 1.5, "service", False)
        clear_stub = (np.array([(roof_right + 2.5, -12.0), (roof_right + 2.5, -2.0)]), 1.5, "service", False)
        s_clip, d_clip = self.run_doors([front, clip_stub], ring=ring)
        s_clear, d_clear = self.run_doors([front, clear_stub], ring=ring)
        self.assertFalse(s_clip.porch)
        self.assertAlmostEqual(d_clip[3], 10.0, places=2)
        self.assertTrue(s_clear.porch)
        self.assertAlmostEqual(d_clear[3], 10.0 + bld.PORCH_DECK_M, places=2)

