"""Far textures and the gas station / bus yard / runway pads (tq276, hole 2 of tq274-verify): the pads a far tile's
photo is painted with are the ones kept so far this session (road tiles publish them as they finish), so a far
texture rendered before a station's road tile and one rendered after it differ. One snapshot per render
(Server.tile_pads) goes to the render and to both far texture keys (blockworker._far_tile_key, Server.tex_key):
the render never reads the live pads again, and the keys tell the two apart. No pads: the key part is a constant
(None and [] alike: nothing painted either way, and the bulk restore's spec carries no pads)."""
import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import blockworker  # noqa: E402
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import genground as gg  # noqa: E402
import revisit  # noqa: E402
import revisitpack  # noqa: E402
import roads as roadsmod  # noqa: E402
import surface as surfacemod  # noqa: E402
from test_rule_k import _ServerCase  # noqa: E402

RING = (np.array([40.0, 40.001, 40.001]), np.array([-77.0, -77.0, -77.001]))
RING2 = (np.array([40.0, 40.002, 40.002]), np.array([-77.0, -77.0, -77.002]))


class PadsKeyTest(unittest.TestCase):
    def test_digest(self):
        k = surfacemod.pads_key
        self.assertEqual(k(None), k([]), "no pads: one constant")
        self.assertEqual(k([]), k(()), "no pads: one constant")
        self.assertNotEqual(k([]), k([RING]))
        self.assertNotEqual(k([RING]), k([RING2]))
        self.assertNotEqual(k([RING]), k([RING, RING2]))
        self.assertEqual(k([RING]), k([([float(v) for v in RING[0]], [float(v) for v in RING[1]])]),
                         "lists after the pickling: the same pads")
        self.assertNotEqual(k(blockworker.PADS_SHORT), k([]), "short: its own (never kept anyway)")
        self.assertNotEqual(k((blockworker.PADS_SHORT, [RING])), k([RING]))


class FarTileKeyTest(unittest.TestCase):
    def setUp(self):
        saved = blockworker._s
        blockworker._s = types.SimpleNamespace(cache_dir="/nonexistent", md=None, sea=None, airports=None,
                                               widths=None, surface=None)
        self.addCleanup(setattr, blockworker, "_s", saved)

    def key(self, pads, **kw):
        tex = {"px": 256, "mask": None, "chain": ["usgs"], "tone": 1.0, "leaf_on": True, "season_mode": "auto"}
        if pads is not ...:
            tex["pads"] = pads
        tex.update(kw)
        return blockworker._far_tile_key(40.0, -77.0, ff.Tile(3, 1, 2), 14, None, 13, False, ff.V131, tex)

    def test_pads_in_the_key(self):
        self.assertEqual(self.key(...), self.key(None), "(the restore's spec: no pads)")
        self.assertEqual(self.key(None), self.key([]), "empty pads: stable")
        self.assertNotEqual(self.key([]), self.key([RING]), "pads published between two renders: another key")
        self.assertNotEqual(self.key([RING]), self.key([RING, RING2]))


class TexKeyTest(unittest.TestCase):
    def server(self, pads):
        im = types.SimpleNamespace(chain=[types.SimpleNamespace(name="eox2016")], leaf_on=True, season_mode="off")
        md = types.SimpleNamespace(versions=lambda buildings=False: {"overture": "x"})
        surf = types.SimpleNamespace(fuel_pads=lambda *a, **k: list(pads))
        s = types.SimpleNamespace(imagery=im, tone="auto", tex_modes=(), road_masks=False, mapdata=md,
                                  road_widths=None, surface=surf, layout=types.SimpleNamespace(cells=64),
                                  veg=None, road_mask_px=lambda lvl: 0, airports=None)
        s._far_tex_tag = earthd.Server._far_tex_tag.__get__(s)     # (the real one: no airports, no key part)
        return s

    def test_pads_in_the_key(self):
        anchor = types.SimpleNamespace(lat=40.877, lon=-77.566, zooms={k: 16 - k for k in range(9)})
        near = types.SimpleNamespace(key=(1, 0, 0), level=1, size=512.0, bbox=(0.0, 0.0, 512.0, 512.0))
        tk = earthd.Server.tex_key
        s = self.server([])
        self.assertEqual(earthd.Server._far_tex_tag(s, anchor, near), (), "airports off: dev's key, no airport part")
        self.assertEqual(tk(s, anchor, near, 256), tk(s, anchor, near, 256, pads=None))
        self.assertEqual(tk(s, anchor, near, 256, pads=None), tk(s, anchor, near, 256, pads=[]), "empty: stable")
        self.assertNotEqual(tk(s, anchor, near, 256, pads=[]), tk(s, anchor, near, 256, pads=[RING]))
        # (the key is the snapshot's: pads the server keeps later do not change a key made from an older snapshot)
        self.assertEqual(tk(self.server([RING2]), anchor, near, 256, pads=[RING]), tk(s, anchor, near, 256, pads=[RING]))


class RenderUsesTheSnapshotTest(unittest.TestCase):
    """road_faces / write_road_mask / finish_tile_texture paint the snapshot handed in, never the live pads."""

    def stub(self, far_pool=None):
        live = types.SimpleNamespace(fuel_pads=mock.Mock(return_value=[RING2]), gas_pads=True, bus_pads=True,
                                     extra_pads=None)
        return types.SimpleNamespace(far_pool=far_pool, surface=live, road_widths=None, road_masks=True,
                                     road_mask_px=lambda lvl: 64, out_dir="/nonexistent",
                                     _pad_rings=earthd.Server._pad_rings)

    def test_road_faces_paints_the_snapshot(self):
        tile = ff.tile_of("2_1_0")
        anchor = types.SimpleNamespace(frame=None, lat=40.0, lon=-77.0)
        seen = []

        def paint(rgb, *a, pads=None, **k):
            seen.append(pads)
            return rgb
        rgb = np.zeros((8, 8, 3), np.uint8)
        for paint_worker in (False, True):
            seen.clear()
            pool = None
            if paint_worker:
                pool = types.SimpleNamespace(submit=lambda fn, *a: types.SimpleNamespace(
                    result=lambda: (seen.append(a[-1]) or rgb, 0, 0)))
            s = self.stub(pool)
            with mock.patch.object(roadsmod, "ROADS_IN_GROUND", True), \
                    mock.patch.object(surfacemod, "PHOTO_ROADS_MAX_TEXEL", 1e12), \
                    mock.patch.object(earthd, "PAINT_WORKER", paint_worker), \
                    mock.patch.object(surfacemod, "paint_square", paint):
                earthd.Server.road_faces(s, anchor, tile, 8, rgb, pads=[RING])
            self.assertEqual(len(seen), 1, paint_worker)
            self.assertEqual(len(seen[0]), 1)
            self.assertIs(seen[0][0], RING, "the snapshot, not the live pads")
            s.surface.fuel_pads.assert_not_called()

    def test_road_mask_draws_the_snapshot(self):
        tile = ff.tile_of("2_1_0")
        anchor = types.SimpleNamespace(frame=None)
        seen = []

        def mask(*a, pads=None, **k):
            seen.append(pads)
            return None
        s = self.stub()
        with mock.patch.object(surfacemod, "road_mask", mask):
            earthd.Server.write_road_mask(s, anchor, tile, 8, "far_1_x.dds", pads=[RING])
        self.assertEqual(seen, [[RING]])

    def test_short_snapshot_faults_the_render(self):
        with revisit.scope() as b:
            self.assertEqual(earthd.Server._pad_rings((blockworker.PADS_SHORT, [RING])), [RING])
        self.assertFalse(b.complete)
        with revisit.scope() as b:
            self.assertEqual(earthd.Server._pad_rings(blockworker.PADS_SHORT), [])
        self.assertFalse(b.complete)
        with revisit.scope() as b:
            self.assertEqual(earthd.Server._pad_rings(None), [])
            self.assertEqual(earthd.Server._pad_rings([RING]), [RING])
        self.assertTrue(b.complete)

    def test_worker_mask_draws_the_snapshot(self):
        built = types.SimpleNamespace(grid=None)
        seen = []

        def mask(*a, pads=None, **k):
            seen.append(pads)
            return None
        import imagery
        with mock.patch.object(blockworker, "_far_geometry", lambda *a: built), \
                mock.patch.object(blockworker, "_imagery",
                                  lambda tex: types.SimpleNamespace(quick_all=False, render=None)), \
                mock.patch.object(blockworker, "_paint_surface", lambda: None), \
                mock.patch.object(blockworker, "_s", types.SimpleNamespace(widths=None)), \
                mock.patch.object(imagery, "render_far", mock.Mock(return_value=(np.zeros((8, 8, 3), np.uint8), ()))), \
                mock.patch.object(roadsmod, "ROADS_IN_GROUND", False), \
                mock.patch.object(gg, "ON", False), \
                mock.patch.object(surfacemod, "road_mask", mask), \
                mock.patch.object(gg, "write_far_dds", lambda *a: 1):
            blockworker._far_tile_(1, 0.0, 0.0, ff.tile_of("2_1_0"), 14, None, None, False, ff.V131,
                                   {"px": 8, "pads": [RING], "path": "x"}, ("m.dds", 16))
        self.assertEqual(seen, [[RING]])


class SnowMasksUseTheSnapshotTest(unittest.TestCase):
    """The winter snow's road mask inside a far render (earthd.Server.snow_masks in finish_tile_texture, the worker's
    snowcover.masks in blockworker._far_tile_) draws the render's snapshot: pads a road tile publishes mid-render
    (the live Surface.fuel_pads) never change the bytes, and the worker's mask has the pads its photo has."""
    FRAME = (40.0005, -77.0005)
    DEM = types.SimpleNamespace(sample=lambda *a: None)

    def live(self, rings):
        return types.SimpleNamespace(fuel_pads=mock.Mock(return_value=list(rings)), gas_pads=True, bus_pads=True,
                                     extra_pads=None, roads=lambda la, lo: ([], True), urban=None)

    def tile(self):
        return types.SimpleNamespace(bbox=(-500.0, -500.0, 500.0, 500.0), size=1000.0, level=0, key="t")

    def patches(self, snowroad_on):
        import snowroad
        return [mock.patch.object(roadsmod, "ROADS_IN_GROUND", True),
                mock.patch.object(surfacemod, "PHOTO_ROADS_MAX_TEXEL", 1e12),
                mock.patch.object(surfacemod, "ROAD_MASK_MAX_TEXEL", 1e12),
                mock.patch.object(snowroad, "ON", snowroad_on),
                mock.patch.object(gg, "ON", False),
                mock.patch.object(gg, "write_far_dds", lambda *a: 1)]

    def run_patched(self, fn, snowroad_on):
        import contextlib
        import snowcover
        got = []

        def apply_kept(spec, rgb, *a):
            got.append(None if a[8] is None else np.asarray(a[8]).tobytes())
            self.assertIs(a[10], self.DEM.sample)       # (the ground round a frozen lake: snowcover.lake_ground)
            return rgb
        with contextlib.ExitStack() as st:
            for p in self.patches(snowroad_on):
                st.enter_context(p)
            st.enter_context(mock.patch.object(snowcover, "apply_kept", apply_kept))
            fn()
        self.assertEqual(len(got), 1)
        return got[0]

    def in_process(self, live, snowroad_on):
        import geodesy
        s = types.SimpleNamespace(out_dir="/nonexistent", surface=live, road_widths=None, mapdata=None, dem=self.DEM,
                                  _pad_rings=earthd.Server._pad_rings)
        s.snow_masks = lambda *a, **k: earthd.Server.snow_masks(s, *a, **k)
        frame = geodesy.EnuFrame(*self.FRAME)
        s.tile_where = s.snow_where = lambda anchor, t: (frame, -500.0, -500.0, 1000.0)
        s.rock_faces = lambda anchor, t, px, rgb, grid: rgb
        s.road_faces = lambda anchor, t, px, rgb, pads=None: rgb
        s.write_road_mask = lambda *a, **k: None
        anchor = types.SimpleNamespace(frame=frame, lat=self.FRAME[0], lon=self.FRAME[1])
        return self.run_patched(lambda: earthd.Server.finish_tile_texture(
            s, anchor, self.tile(), 64, np.zeros((64, 64, 3), np.uint8), None, "far_x.dds", snow={"s": 1},
            pads=[RING]), snowroad_on)

    def worker(self, live, snowroad_on):
        import imagery
        built = types.SimpleNamespace(grid=None)
        with mock.patch.object(blockworker, "_far_geometry", lambda *a: built), \
                mock.patch.object(blockworker, "_imagery",
                                  lambda tex: types.SimpleNamespace(quick_all=False, render=None)), \
                mock.patch.object(blockworker, "_paint_surface", lambda: live), \
                mock.patch.object(blockworker, "_s", types.SimpleNamespace(widths=None, md=None, dem=self.DEM)), \
                mock.patch.object(imagery, "render_far", mock.Mock(return_value=(np.zeros((64, 64, 3), np.uint8), ()))), \
                mock.patch.object(surfacemod, "paint_square", lambda rgb, *a, **k: rgb):
            return self.run_patched(lambda: blockworker._far_tile_(
                1, *self.FRAME, self.tile(), 14, None, None, False, ff.V131,
                {"px": 64, "pads": [RING], "path": "x", "snow": {"s": 1}}, None), snowroad_on)

    def check(self, render):
        for snowroad_on in (False, True):
            before = self.live([])
            after = self.live([RING2])              # (a station's road tile published its pads mid-render)
            a = render(before, snowroad_on)
            b = render(after, snowroad_on)
            self.assertIsNotNone(a, "the snapshot's pad is in the snow's road mask")
            self.assertEqual(a, b, f"pads published mid-render changed the bytes (snowroad.ON={snowroad_on})")
            before.fuel_pads.assert_not_called()
            after.fuel_pads.assert_not_called()

    def test_in_process(self):
        self.check(self.in_process)

    def test_worker(self):
        self.check(self.worker)

    def test_genground_far_draws_no_pads(self):
        """genground.render_far's squares (far_texel: FAR_MIN_T..FAR_MAX_T m) are coarser than the road mask's texel,
        so its inputs() never reads a pad (surface.road_mask returns before them). Were that to change, its square
        memo (_far_square, shared by tiles with different snapshots) would need the snapshot in its key."""
        self.assertGreater(gg.FAR_MIN_T, surfacemod.ROAD_MASK_MAX_TEXEL)


@mock.patch.object(gg, "ON", False)
class OneSnapshotPerRenderTest(_ServerCase):
    """_make_tile and _retexture take the pads once: the key the texture is kept under and the render both get that
    snapshot, though a road tile publishes more pads meanwhile."""

    def run_one(self, retexture):
        s, a = self.server()
        tile = ff.tile_of("2_1_0")
        snaps = iter([[RING], [RING, RING2], [RING, RING2], [RING, RING2]])
        calls = []

        def tile_pads(anchor, t, px):
            calls.append(px)
            return next(snaps)
        s.tile_pads = tile_pads
        keyed, painted = [], []
        real_key, real_finish = s.tex_key, s.finish_tile_texture

        def tex_key(anchor, t, px, snow=None, pads=None):
            keyed.append(pads)
            return real_key(anchor, t, px, snow, pads=pads)

        def finish(*a, pads=None, **k):
            painted.append(pads)
            return real_finish(*a, pads=pads, **k)
        if retexture:
            with mock.patch.object(revisit, "store"):
                info = s.make_tile(a, tile)
            calls.clear()
            snaps = iter([[RING]])
            s.tex_key, s.finish_tile_texture = tex_key, finish
            s._retexture(a, tile, info)
        else:
            s.tex_key, s.finish_tile_texture = tex_key, finish
            s.make_tile(a, tile)
        self.assertEqual(len(calls), 1, "one snapshot per render")
        self.assertTrue(keyed and all(p == [RING] for p in keyed), keyed)
        self.assertTrue(painted and all(p == [RING] for p in painted), painted)
        revisitpack.reset()
        px = s.tile_tex_px(a, tile)
        self.assertIsNotNone(revisit.load(self.cache, "fartex", real_key(a, tile, px, s.far_snow(a, tile),
                                                                         pads=[RING])))
        self.assertIsNone(revisit.load(self.cache, "fartex", real_key(a, tile, px, s.far_snow(a, tile))),
                          "kept under its snapshot's key, not the no-pads one")

    def test_make_tile(self):
        self.run_one(False)

    def test_retexture(self):
        self.run_one(True)


if __name__ == "__main__":
    unittest.main()
