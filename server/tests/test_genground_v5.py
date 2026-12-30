"""The generated ground's stage 5 (earthfast 314, ggshade.rs): the capture sun's shadows out of the Sentinel-2 colour.
The buildings' and canopy's cast shadows (a sweep over their heights, the receiver at its own height), the terrain's
(a bounded march on a DEM grid) and slope shading; a matte from the geometry and the image (no dark patch: nothing
changes); the relight; the unrecoverable texels lost (filled by gen_ground from the kind's lit texels); every block
alike (a texel's result from the data within the halo); the sun fit per data cell."""
import math
import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast  # noqa: E402
import genground as gg  # noqa: E402
import geodesy  # noqa: E402

fast.require(gg.NEED, "generated ground")
EF = fast._ef


def sun(az_deg, el_deg, terrain=0.0, buildings=1.0, k=(0.4, 0.4, 0.4)):
    a, e = math.radians(az_deg), math.radians(el_deg)
    return [math.sin(a), math.cos(a), math.tan(e), math.sin(e), math.cos(e), terrain, buildings, *k]


def scene(n=200, h=20.0, dark=60, lit=150, k=0.4):
    """A 10 x 10 m building of height h in a lawn of grey lit, its shadow under a sun from the east at 45 degrees
    (h m to the west) darkened to dark."""
    rgb = np.full((n, n, 3), lit, np.uint8)
    kind = np.full((n, n), gg.GRASS, np.uint8)
    occ = np.zeros((n, n), np.float32)
    c = n // 2
    occ[c - 5:c + 5, c - 5:c + 5] = h
    kind[c - 5:c + 5, c - 5:c + 5] = gg.ROOF
    rgb[c - 5:c + 5, c - 5:c + 5] = (200, 80, 70)
    if dark is not None:
        rgb[c - 5:c + 5, c - 5 - int(h) + 2:c - 5] = dark
    return rgb, kind, occ


def relight(rgb, kind, occ, suns, cell=None, dem=None, r0=0, c0=0, step=16, steps=96, t=1.0, gr=0, gc=0):
    if occ.shape == kind.shape:         # (no margin given: none there)
        m = gg.shade_margin(t)
        occ = np.pad(occ, m)
    out = np.array(rgb, copy=True)
    cell = np.zeros(kind.shape, np.uint8) if cell is None else cell
    lost = EF.gg_relight(out, kind, occ, cell, np.asarray(suns, np.float32), gg.RELIT, t, dem, r0, c0, step, steps,
                         gg.SHADE_REACH_M, gr, gc)
    return out, lost


class GridTest(unittest.TestCase):
    def test_cell_codes_at_and_around_edges(self):
        nz = 1 << gg.mapcells.ZOOM
        half = np.pi * gg.R_MERC
        edges = np.arange(nz + 1) * (2 * half / nz) - half
        x = np.stack((np.nextafter(edges, -np.inf), edges, np.nextafter(edges, np.inf)), axis=1)
        y = -x[::-1]
        tx = np.clip(np.floor((x + half) / (2 * half) * nz), 0, nz - 1).astype(np.int64)
        ty = np.clip(np.floor((half - y) / (2 * half) * nz), 0, nz - 1).astype(np.int64)
        np.testing.assert_array_equal(gg._shade_codes(x, y), tx * nz + ty)

    def test_one_grid_even_when_incomplete(self):
        frame = geodesy.EnuFrame(40.877, -77.566)
        rgb = np.zeros((128, 128, 3), np.uint8)
        real = gg.texel_fields

        def incomplete(*args):
            return real(*args)[0], False

        self.addCleanup(gg._fields_last.clear)
        with mock.patch.object(gg, "texel_fields", side_effect=incomplete) as fields, \
                mock.patch.object(gg, "cell_sun", return_value=(None, {})) as fit:
            out, complete = gg.generate(rgb, frame, -64.25, -64.25, 128., 128, None, None, imagery=object())
            self.assertFalse(complete)
            self.assertTrue(fit.called)
            self.assertEqual(fields.call_count, 1)
        with mock.patch.object(gg, "_shade_codes") as codes:
            plain, _ = gg.generate(rgb, frame, -64.25, -64.25, 128., 128, None, None, imagery=object(), relight=False)
            codes.assert_not_called()
        np.testing.assert_array_equal(out, plain)

    def test_canopy_overlaps_and_band_edges(self):
        import maprasters
        y, x = np.indices((135, 7), dtype=np.float64)
        x[:, 0] = np.nextafter(0., -1.)
        a = maprasters.Raster(np.full((135, 6), 4, np.uint8), "EPSG:3857", 0., 134., 1., 1.)
        b = maprasters.Raster(np.full((65, 3), 9, np.uint8), "EPSG:3857", 3., 128., 1., 1.)
        expected = np.full(x.shape, gg.CANOPY_NODATA, np.uint8)
        expected[:, 1:6] = 4
        expected[64:129, 3:6] = 9
        np.testing.assert_array_equal(gg.canopy_grid(x, y, [a, None, b]), expected)
        grid = np.arange(135 * 7, dtype=np.uint8).reshape(x.shape)
        full = maprasters.Raster(grid, "EPSG:3857", -1., 134., 1., 1.)
        np.testing.assert_array_equal(gg.canopy_grid(x - 1, y, [full]), grid[::-1])

    def test_canopy_none_is_all_nodata(self):
        y, x = np.indices((3, 2), dtype=np.float64)
        none = gg.canopy_grid(x, y, None)
        np.testing.assert_array_equal(none, gg.canopy_grid(x, y, []))
        np.testing.assert_array_equal(none, np.full(x.shape, gg.CANOPY_NODATA, np.uint8))

    def test_raster_inside_and_mixed_batches(self):
        import maprasters
        data = np.arange(8, dtype=np.uint8).reshape(2, 4)
        raster = maprasters.Raster(data, "EPSG:3857", 0., 2., 1., 1., nodata=255)
        x = np.array([0., np.nextafter(1., 0.), 1., np.nextafter(4., 0.), 4.])
        y = np.array([2., 1., 1., 2., 2.])
        inside = raster.sample(x[:-1], y[:-1])
        np.testing.assert_array_equal(inside, [0, 4, 5, 3])
        inside[:] = 99
        np.testing.assert_array_equal(raster.sample(x, y), [0, 4, 5, 3, 255])

    def test_no_outer_canopy_keeps_inner_and_buildings(self):
        frame = geodesy.EnuFrame(40.877, -77.566)
        inner = np.array([[3, 255], [8, 0]], np.uint8)
        inner.flags.writeable = False
        seen = []
        with mock.patch.object(gg, "building_heights", return_value=np.full((4, 4), 5, np.float32)), \
                mock.patch.object(gg, "_grid_rect") as grid:
            got = gg._occluders(frame, -2, -2, 4, 4, None, [], inner=(1, inner), seen=seen)
            grid.assert_not_called()
        self.assertTrue(any(layer == "canopy" and r is None for _, layer, r in seen))
        expected = np.full((4, 4), 5, np.float32)
        expected[2, 1] = 8
        np.testing.assert_array_equal(got, expected)


class RelightTest(unittest.TestCase):
    def test_building_shadow_relit_roof_and_sunny_side_untouched(self):
        rgb, kind, occ = scene()
        out, lost = relight(rgb, kind, occ, [sun(90, 45)])
        c = 100
        sh = out[c - 4:c + 4, c - 20:c - 7].astype(float)
        self.assertAlmostEqual(sh.mean(), 150, delta=15, msg="the shadow lit like the lawn round it")
        np.testing.assert_array_equal(out[:, c + 6:], rgb[:, c + 6:], "the sunny side's texels, their very bytes")
        np.testing.assert_array_equal(out[c - 5:c + 5, c - 5:c + 5], rgb[c - 5:c + 5, c - 5:c + 5], "the roof")
        self.assertFalse(lost.any())

    def test_no_dark_patch_in_the_image_no_change(self):
        rgb, kind, occ = scene(dark=None)
        out, lost = relight(rgb, kind, occ, [sun(90, 45)])
        np.testing.assert_array_equal(out, rgb, "the geometry alone never darkens or lights anything")
        self.assertFalse(lost.any())

    def test_no_sun_no_change(self):
        rgb, kind, occ = scene()
        out, _ = relight(rgb, kind, occ, [sun(90, 45)], cell=np.full(kind.shape, 255, np.uint8))
        np.testing.assert_array_equal(out, rgb)

    def test_clipped_umbra_lost_and_filled_by_gen_ground(self):
        rgb, kind, occ = scene(dark=4)
        out, lost = relight(rgb, kind, occ, [sun(90, 45)])
        c = 100
        self.assertTrue(lost[c - 3:c + 3, c - 18:c - 8].all(), "too dark to recover: lost, not boosted")
        region = np.where(lost > 0, kind.astype(np.uint32) | np.uint32(gg.LOST), kind.astype(np.uint32))
        canopy = np.full(kind.shape, 255, np.uint8)
        g = EF.gen_ground(out, kind, region, canopy, np.zeros(kind.shape, np.uint32), np.zeros((0, 2)), np.zeros(0),
                          0.0, 0.0, 1.0, 0, 0, None, 0).astype(float)
        ref = EF.gen_ground(np.full_like(rgb, 150), kind, kind.astype(np.uint32), canopy,
                            np.zeros(kind.shape, np.uint32), np.zeros((0, 2)), np.zeros(0), 0.0, 0.0, 1.0, 0, 0,
                            None, 0).astype(float)
        self.assertAlmostEqual(g[c - 3:c + 3, c - 18:c - 8].mean(), ref[c - 3:c + 3, c - 18:c - 8].mean(), delta=12,
                               msg="the lawn's lit colour round it")

    def test_every_block_alike(self):
        # two overlapping windows of a city (their occluders shade_margin further out) agree on their common texels
        # at least HALO_M inside both
        rng = np.random.default_rng(5)
        n = 900
        occ = np.zeros((n, n), np.float32)
        kind = np.full((n, n), gg.GRASS, np.uint8)
        for _ in range(140):
            r, c = rng.integers(0, n - 30, 2)
            occ[r:r + 20, c:c + 20] = rng.integers(5, 300)
            kind[r:r + 20, c:c + 20] = gg.ROOF
        rgb = rng.integers(40, 200, (n, n, 3)).astype(np.uint8)
        rgb[occ == 0] //= 2
        s = [sun(130, 35)]
        m = gg.shade_margin(1.0)
        a0, b0, w = 150, 250, 500

        def win(o):
            return relight(rgb[o:o + w, o:o + w], kind[o:o + w, o:o + w], occ[o - m:o + w + m, o - m:o + w + m], s,
                           gr=o, gc=o)
        a, la = win(a0)
        b, lb = win(b0)
        self.assertTrue((a != rgb[a0:a0 + w, a0:a0 + w]).any(), "(something relit)")
        h, d = 128, b0 - a0
        np.testing.assert_array_equal(a[d + h:w - h, d + h:w - h], b[h:w - d - h, h:w - d - h])
        np.testing.assert_array_equal(la[d + h:w - h, d + h:w - h], lb[h:w - d - h, h:w - d - h])

    def test_terrain_cast_shadow_and_alignment(self):
        # a ridge 200 m high east of a valley floor, the sun low in the east: the floor next to it in its shadow,
        # relit where the image is dark there; two windows on the same global node grid agree
        n, step = 400, 16
        rows = cols = (n + 2 * 512) // step + 1
        r0 = c0 = -512
        jj = c0 + step * np.arange(cols)
        dem = np.tile(np.where(jj > 300, 200.0, 0.0).astype(np.float32), (rows, 1))
        rgb = np.full((n, n, 3), 140, np.uint8)
        rgb[:, 200:290] = 50                                # (the ridge's shadow: 200 m west of it at 45 deg)
        kind = np.full((n, n), gg.GRASS, np.uint8)
        occ = np.zeros((n, n), np.float32)
        s = [sun(90, 45, terrain=2.0, buildings=0.0)]
        out, _ = relight(rgb, kind, occ, s, dem=np.ascontiguousarray(dem), r0=r0, c0=c0, step=step, steps=32)
        self.assertGreater(out[:, 220:280].mean(), 110, "the ridge's shadow relit")
        self.assertLess(abs(out[:, 40:120].astype(float).mean() - 140), 3, "the open floor as it was")


class FitTest(unittest.TestCase):
    def test_candidates(self):
        cands, meta = gg.sun_candidates(40.758)
        self.assertGreater(len(cands), 30)
        self.assertTrue(all(100 <= d <= 260 for _h, d in meta), "(the northern summer half: the composite's days)")
        el = np.degrees(np.arctan(cands[:, 2]))
        self.assertTrue((el >= gg.EL_MIN_DEG - 0.01).all())
        np.testing.assert_allclose(np.hypot(cands[:, 0], cands[:, 1]), 1.0, atol=1e-5)
        i = min(range(len(meta)), key=lambda j: abs(meta[j][1] - 169) + 10 * abs(meta[j][0] - 10.5))
        az = math.degrees(math.atan2(cands[i, 0], cands[i, 1])) % 360
        self.assertAlmostEqual(el[i], 63, delta=4, msg="Manhattan, late June, 10:30: high in the south-east")
        self.assertAlmostEqual(az, 122, delta=8)
        again, _ = gg.sun_candidates(40.758)
        np.testing.assert_array_equal(cands, again)

    def test_fit_finds_the_sun_of_the_shadows(self):
        n = 160
        occ = np.zeros((n, n), np.float32)
        rgb = np.full((n, n, 3), 150, np.uint8)
        for r in range(10, n - 20, 25):
            for c in range(20, n - 20, 25):
                occ[r:r + 5, c:c + 5] = 24.0                # (24 m: 6 texels of shadow at 45 degrees, 4 m texels)
                rgb[r:r + 5, c - 6:c] = 50                  # (to the west: a sun from the east)
        cands = np.asarray([sun(270, 45)[:5], sun(90, 45)[:5], sun(180, 45)[:5]], np.float32)
        scores, _ = EF.gg_sun_fit(None, 32.0, 0, None, occ, 4.0, rgb, cands, gg.SHADE_REACH_M, 0, False)
        self.assertEqual(int(np.argmax(scores[:, 1])), 1)
        self.assertGreater(scores[1, 1], 0.8)
        _, sums = EF.gg_sun_fit(None, 32.0, 0, None, occ, 4.0, rgb, cands[1:2], gg.SHADE_REACH_M, 0, True)
        self.assertGreater(sums[0][3], 0)
        k = sums[0][0] * sums[0][7] / (sums[0][4] * sums[0][3])
        self.assertAlmostEqual(k, 50 / 150, delta=0.05, msg="the shadow / lit ratio across the edges")


class PendingFitTest(unittest.TestCase):
    def setUp(self):
        gg._retries.clear()
        gg._fits.clear()
        self.addCleanup(gg._retries.clear)
        self.addCleanup(gg._fits.clear)

    def test_fit_with_a_tile_the_block_already_waits_for(self):
        # (Codex review of a8da6b7b, high) the block's photo is rendered first: a tile missing for both is already in
        # the caller's pending set, so the fit's render adds nothing new; it must still count as partial and be made
        # again once the tile is here
        TILE = ("lazy", 14, 1, 2)
        state = {"missing": True}

        class Im:
            def render(self, frame, x0, y0, size, px, pending=None):
                if state["missing"] and pending is not None:
                    pending.add(TILE)
                return np.full((px, px, 3), 120, np.uint8), {"eox2016": px * px}

        key = gg.mapcells.cell_of(40.758, -73.985)
        now = [1000.0]
        with mock.patch.object(gg, "_now", lambda: now[0]):
            pending, missing = {TILE}, []
            _row, info = gg.cell_sun(key, Im(), None, None, pending, missing)
            self.assertTrue(info["partial"], "the tile still to come: a partial fit")
            self.assertIn((key, gg.SHADE_LAYER), missing)
            self.assertIn(TILE, pending)
            state["missing"] = False
            now[0] += gg.FIT_PARTIAL_S + 1
            missing = []
            _row, info = gg.cell_sun(key, Im(), None, None, set(), missing)
            self.assertFalse(info["partial"], "made again once it is here: final")
            self.assertEqual(missing, [])


class KeptFitTest(unittest.TestCase):
    """The sun fits kept on disk (genground.FIT_KIND, the Steam Deck 2026-11-27): a complete fit read back is the one
    made, bit for bit; its photo, ground or map data changed, or it was partial, it is made (and not read)."""
    KEY = None

    def setUp(self):
        import tempfile
        import revisit
        self.revisit = revisit
        gg._retries.clear()
        gg._fits.clear()
        self.addCleanup(gg._retries.clear)
        self.addCleanup(gg._fits.clear)
        self.tmp = tempfile.mkdtemp(prefix="ggfit")
        old = revisit.CACHE_DIR
        self.addCleanup(setattr, revisit, "CACHE_DIR", old)
        revisit.CACHE_DIR = None
        self.key = gg.mapcells.cell_of(39.2826, -76.5927)
        lon0, lat0, lon1, lat1 = self.key.bounds()
        cands, _meta = gg.sun_candidates((lat0 + lat1) / 2)
        self.sun = cands[len(cands) // 2]
        self.dark = 60
        self.stamp = "100 1"
        self.occ_calls = 0
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(gg, "_occluders", self._occluders).start()

    def _scene(self, px):
        """(occ, rgb) of a town of 6 m x 6 m buildings 20 m tall at 4 m texels, its shadows away from self.sun."""
        occ = np.zeros((px, px), np.float32)
        rgb = np.full((px, px, 3), 150, np.uint8)
        se, sn, tan = (float(v) for v in self.sun[:3])
        n = int(round(20.0 / max(tan, 0.2) / gg.FIT_RES_B))
        for r in range(12, px - 24, 14):
            for c in range(12, px - 24, 14):
                occ[r:r + 2, c:c + 2] = 20.0
        rr, cc = np.nonzero(occ)
        for d in range(1, n + 1):
            r2 = np.clip(rr + int(round(sn * d)), 0, px - 1)
            c2 = np.clip(cc - int(round(se * d)), 0, px - 1)
            rgb[r2, c2] = self.dark
        rgb[occ > 0] = (200, 80, 70)
        return occ, rgb

    def _occluders(self, frame, x0, y0, size, px, md, missing, inner=None, seen=None):
        self.occ_calls += 1
        if seen is not None:            # (the layers it read, each with the stamp of the file it was decoded from)
            for k in gg._occluder_keys(frame, x0, y0, size):
                for layer in ("buildings", "canopy"):
                    seen.append((str(k), layer, types.SimpleNamespace(stamp=self.decoded)))
        return self._scene(px)[0]

    def _md(self):
        test = self
        self.decoded = self.stamp if not hasattr(self, "decoded_override") else self.decoded_override
        return types.SimpleNamespace(has=lambda k, layer: True, layer_stamp=lambda k, layer: test.stamp,
                                     layer_stamp_read=lambda cell, layer, obj: obj.stamp,
                                     versions=lambda buildings=False: {"overture": "x", "buildings": buildings},
                                     cache_dir="")

    def _im(self, pending_tile=None):
        test = self

        class Im:
            def render(self, frame, x0, y0, size, px, pending=None):
                if pending_tile is not None and pending is not None:
                    pending.add(pending_tile)
                return test._scene(px)[1], {"bngs2": px * px}
        return Im()

    def _fit(self, im=None, md=None):
        gg._fits.clear()
        missing = []
        row, info = gg.cell_sun(self.key, im or self._im(), md or self._md(), None, set(), missing)
        return row, info, missing

    def test_a_kept_fit_is_the_one_made(self):
        row0, info0, _ = self._fit()            # (no cache folder: made, not kept)
        self.assertIsNotNone(row0, f"the scene's buildings fit a sun ({info0})")
        self.assertEqual(self.occ_calls, 1)
        self.revisit.CACHE_DIR = self.tmp
        row1, info1, _ = self._fit()            # (made and kept)
        self.assertEqual(self.occ_calls, 2)
        row2, info2, missing = self._fit()      # (read back: no occluders read)
        self.assertEqual(self.occ_calls, 2, "a kept fit is read, not made")
        self.assertEqual(missing, [])
        for row in (row1, row2):
            self.assertEqual(row.dtype, np.float32)
            self.assertEqual(row.tobytes(), row0.tobytes(), "bit for bit the fit made without the disk")
        self.assertEqual(info2, info1)
        self.assertEqual(info2, info0)
        # (its in-memory memo, from the disk: the next ask reads neither)
        gg.cell_sun(self.key, self._im(), self._md(), None, set(), [])
        self.assertEqual(self.occ_calls, 2)

    def test_a_new_build_of_measured_roofs_elsewhere_keeps_the_fits(self):
        """Its key names the measured roofs of the countries its square lies in alone: a new build of Germany's made
        every kept fit of the world again (the review of PR #1577, 2026-12-27)."""
        import geodesy
        from types import SimpleNamespace
        self.revisit.CACHE_DIR = self.tmp

        def key(lat, lon, built):
            md = SimpleNamespace(versions=lambda buildings: {"pipeline": 1, "lod2": f"lod2/r3@{built},lod2-ch"})
            return gg.fit_disk_key("k", md, None, None, [], geodesy.EnuFrame(lat, lon), (0.0, 0.0, 400.0, 400.0))
        self.assertIsNotNone(key(39.29, -76.61, "2027-01-10"))
        self.assertEqual(key(39.29, -76.61, "2027-01-10"), key(39.29, -76.61, "2027-02-10"))
        self.assertNotEqual(key(48.78, 9.18, "2027-01-10"), key(48.78, 9.18, "2027-02-10"))

    def test_changed_inputs_are_made_again(self):
        self.revisit.CACHE_DIR = self.tmp
        self._fit()
        self.assertEqual(self.occ_calls, 1)
        self.stamp = "100 2"                    # (a buildings / canopy file written again)
        self._fit()
        self.assertEqual(self.occ_calls, 2, "another map data file: made again")
        self.dark = 70                          # (another photo)
        row, _info, _ = self._fit()
        self.assertEqual(self.occ_calls, 3, "another photo: made again")
        self._fit()
        self.assertEqual(self.occ_calls, 3, "and kept under its own key")

    def test_partial_fits_are_not_kept(self):
        self.revisit.CACHE_DIR = self.tmp
        _row, info, _ = self._fit(im=self._im(pending_tile=("lazy", 14, 1, 2)))
        self.assertTrue(info["partial"])
        self._fit()                             # (the tile here now: made, not read)
        self.assertEqual(self.occ_calls, 2)
        self.stamp = None                       # (a layer not on disk: not asked, not kept)
        self._fit()
        self._fit()
        self.assertEqual(self.occ_calls, 4)

    def test_a_fault_in_its_scope_is_not_kept(self):
        self.revisit.CACHE_DIR = self.tmp
        base = self._occluders

        def faulty(*a, **k):
            self.revisit.fault()                # (a cell read failed: a stand-in, an unreadable file)
            return base(*a, **k)
        with mock.patch.object(gg, "_occluders", faulty):
            self._fit()
        self._fit()
        self.assertEqual(self.occ_calls, 2, "made with a fault: not kept")

    def test_a_layer_decoded_from_an_older_file_is_not_kept(self):
        # (the key review: a layer kept in memory from a file written again since; the key would name the new file)
        self.revisit.CACHE_DIR = self.tmp
        self.decoded_override = "100 0"         # (decoded from another file than the one on disk now)
        self._fit()
        del self.decoded_override
        self._fit()
        self.assertEqual(self.occ_calls, 2, "made from an older file's layer: not kept")
        self._fit()
        self.assertEqual(self.occ_calls, 2, "made from the file's own: kept")

    def test_no_kept_fits_in_bd_topos_area(self):
        # (France's buildings take BD TOPO's measured heights once its records are on disk, apart from the files)
        md = self._md()
        md.bdtopo = object()
        self.assertIsNone(gg._occluder_stamps(md, [gg.mapcells.cell_of(48.8566, 2.3522)]))
        self.assertIsNotNone(gg._occluder_stamps(md, [self.key]))

    def test_no_kept_fits_in_the_lands_departments_area(self):
        # (Hong Kong's buildings take the Lands Department's heights once its records are on disk, as France's)
        md = self._md()
        md.hkbuildings = object()
        self.assertIsNone(gg._occluder_stamps(md, [gg.mapcells.cell_of(22.3193, 114.1694)]))
        self.assertIsNotNone(gg._occluder_stamps(md, [self.key]))


class ReadyTest(unittest.TestCase):
    def setUp(self):
        gg._retries.clear()
        self.addCleanup(gg._retries.clear)

    def test_data_ready_waits_for_the_dem(self):
        frame = geodesy.EnuFrame(46.53, 10.45)
        md = types.SimpleNamespace(has=lambda k, layer: True)
        asked = []
        dem = types.SimpleNamespace(has=lambda z, x, y: False, prefetch=lambda keys: asked.extend(keys),
                                    sample=None)
        self.assertFalse(gg.data_ready(md, frame, -500.0, -500.0, 1000.0, None, None, dem))
        have = types.SimpleNamespace(has=lambda z, x, y: True, prefetch=None, sample=None)
        self.assertTrue(gg.data_ready(md, frame, -500.0, -500.0, 1000.0, None, None, have))
        self.assertTrue(gg.data_ready(md, frame, -500.0, -500.0, 1000.0, None, None, None))


if __name__ == "__main__":
    unittest.main()
