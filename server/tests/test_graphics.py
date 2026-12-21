"""The settings page's graphics knobs on the server (the user, 2026-10-28: "give player much more control in the graphics
settings (view distance, LOD quality, ETC. Also add an extreme quality setting that puts everything at max quality to
the real horizon"): the mod's 'graphics' message {lodScale, treeScale, buildingScale, photoPx} (Connection.set_graphics)
scales the far field's K (more / fewer tiles, the exact-level rule near the car unchanged), the tree tiles' and the far
buildings' / skyline's / far bridges' reach, and sets the ground photo's size (Server.set_base_px: the photo, its packed
cache entry and every size's flat AO map the level ships)."""
import asyncio
import math
import os
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import buildings  # noqa: E402
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import terraincache  # noqa: E402
import vegetation  # noqa: E402
from test_server import LAT, LON, ServerHarness  # noqa: E402

LEVEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "mod", "beamng_earth")


class _Writer:
    def write(self, data):
        pass

    def close(self):
        pass

    def get_extra_info(self, name):
        return ("127.0.0.1", 0)


class GraphicsMessageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = earthd.Server(self.tmp.name, os.path.join(self.tmp.name, "cache"), imagery=None, cells=64, block=1024,
                               near_visual="detail")
        self.addCleanup(self.s.hm_pool.shutdown)
        self.addCleanup(self.s.tile_pool.shutdown)

    def conn(self, msgs):
        async def go():
            c = earthd.Connection(self.s, None, _Writer())
            for m in msgs:
                c.dispatch(m)
            return c
        return asyncio.run(go())

    def test_graphics_invalid_values_keep_current_limits(self):
        c = self.conn([{"type": "graphics", "viewM": 1800, "treeScale": 1.1, "lodPx": 2.0}])
        c.set_graphics({"viewM": math.inf, "treeScale": True, "lodPx": float("nan")})
        self.assertEqual((c.view_cap, c.tree_scale, c.lod_px), (1800, 1.1, 2.0))
        c.set_graphics({"viewM": -1, "lodPx": -2})
        self.assertIsNone(c.view_cap)
        self.assertEqual(c.lod_px, 0.0)

    def test_open_map_reach_never_shortens_scaled_buildings(self):
        c = self.conn([{"type": "graphics", "buildingScale": 3.0}])
        c.map_open = True
        c.eye_clearance = lambda: 100000.0
        c.building_reach()
        self.assertEqual(c.far_reach(), max(3.0 * buildings.FAR_SEND_M, earthd.MAP_BLD_FAR_MAX_M))

    def test_defaults_are_todays(self):
        c = self.conn([])
        self.assertEqual((c.lod_scale, c.tree_scale, c.building_scale), (1.0, 1.0, 1.0))
        self.assertEqual(c.far.ks(c, self.s, 5)[1:], [float(self.s.kfun(lvl)) for lvl in range(1, 6)],
                         "no scale: the server's own K")
        self.assertEqual((c.veg.send_m, c.bldfar.send_m), (vegetation.SEND_M, buildings.FAR_SEND_M))
        self.assertEqual(self.s.base_px, earthd.BASE_PX)

    def test_scales(self):
        c = self.conn([{"type": "graphics", "lodScale": 2.0, "treeScale": 2.2, "buildingScale": 1.5, "photoPx": 4096}])
        ks = c.far.ks(c, self.s, 5)        # (K of levels 0..5: earthfast FarState, the selection's own)
        self.assertEqual(ks[1], 2.0 * self.s.kfun(1))
        self.assertEqual(ks[5], 2.0 * self.s.kfun(5))
        self.assertAlmostEqual(c.veg.send_m, vegetation.SEND_M * 2.2)
        self.assertAlmostEqual(c.veg.drop_m - c.veg.send_m, vegetation.DROP_M - vegetation.SEND_M, msg="its hysteresis")
        self.assertEqual(c.bldfar.send_m, buildings.FAR_SEND_M * 1.5)
        self.assertEqual(c.bldfar.drop_m - c.bldfar.send_m, buildings.FAR_DROP_M - buildings.FAR_SEND_M)
        self.assertEqual(c.bldsky.send_m, buildings.SKY_SEND_M * 1.5)
        self.assertEqual(c.bldsky.inner, (c.bldfar.send_m, buildings.SKY_UNIT), "the skyline leaves the far ones' groups")
        self.assertEqual(c.brfar.send_m, buildings.BRIDGE_FAR_SEND_M * 1.5)
        self.assertEqual(self.s.base_px, 4096)
        # back to the defaults; junk and out-of-range values
        c = self.conn([{"type": "graphics", "lodScale": 1, "treeScale": 1, "buildingScale": 1},
                       {"type": "graphics", "lodScale": "x", "treeScale": True, "buildingScale": float("nan")},
                       {"type": "graphics", "photoPx": 777}])
        self.assertEqual((c.lod_scale, c.tree_scale, c.building_scale), (1.0, 1.0, 1.0))
        self.assertEqual(c.veg.send_m, vegetation.SEND_M)
        self.assertEqual(self.s.base_px, 4096, "an unknown size: unchanged")
        c = self.conn([{"type": "graphics", "lodScale": 99, "treeScale": 0.01}])
        self.assertEqual((c.lod_scale, c.tree_scale), (earthd.GRAPHICS_SCALE[1], earthd.GRAPHICS_SCALE[0]), "clamped")

    def test_fixed_view_distance_caps_the_far_field(self):
        c = self.conn([{"type": "graphics", "viewM": 40000}])
        self.assertEqual(c.view_cap, 40000.0)
        c = self.conn([{"type": "graphics", "viewM": 1000}])
        self.assertEqual(c.view_cap, 1000.0, "1 km, the settings' least (players asked for under 20 km)")
        c = self.conn([{"type": "graphics", "viewM": 500}, {"type": "graphics", "lodScale": 1.3}])
        self.assertEqual(c.view_cap, earthd.VIEW_CAP_MIN_M, "at least 1 km; a message without it keeps it")
        c = self.conn([{"type": "graphics", "viewM": 40000}, {"type": "graphics", "viewM": 0}])
        self.assertIsNone(c.view_cap, "0: the real horizon again")

    def test_pixel_error_setting(self):
        """lodPx (the mod's Terrain pixel error): the connection's screen-space LOD tau, over the server's --lod-px;
        clamped to 0 .. LOD_PX_MAX; junk ignored; the View it builds carries it and the known tile errors."""
        c = self.conn([])
        self.assertIsNone(c.lod_px)
        self.assertEqual(c.lod_px_now(), self.s.lod_px, "not sent: the server's")
        self.s.lod_px = 3.0
        self.assertEqual(c.lod_px_now(), 3.0)
        c = self.conn([{"type": "graphics", "lodPx": 0}])
        self.assertEqual(c.lod_px_now(), 0.0, "the mod's 0 turns the server's off for its connection")
        c = self.conn([{"type": "graphics", "lodPx": 1.5}, {"type": "graphics", "lodPx": "x"},
                       {"type": "graphics", "lodPx": True}])
        self.assertEqual(c.lod_px_now(), 1.5)
        c = self.conn([{"type": "graphics", "lodPx": 99}])
        self.assertEqual(c.lod_px_now(), earthd.LOD_PX_MAX)
        c = self.conn([{"type": "graphics", "lodPx": 2}])
        self.assertIsNone(c.far.view_args(c, self.s), "no camera yet")
        a = self.s.new_anchor(40.0, -80.0)
        self.s.anchors[a.id] = a
        c.active = c.cam_aid = a.id
        c.cam = {"x": 10.0, "y": 20.0, "z": 5.0, "fovDeg": 60, "h": 1440}
        self.s.lod_errs[(a.id, (3, 1, 0))] = 0.4
        self.s.glod_errs[(14, 1, 2)] = 0.7
        v = c.far.view_args(c, self.s)      # (cx, cy, dz, ppr, tau, reach, h, cap, cells, errs, aid, gerr)
        self.assertEqual(v[4], 2.0)
        self.assertAlmostEqual(v[3], 1440 / (2 * math.tan(math.radians(30))))
        errs, aid = v[9], v[10]
        self.assertEqual(errs.get((aid, (3, 1, 0))), 0.4)
        self.assertIsNone(errs.get((aid, (3, 2, 0))))
        self.assertEqual(v[11][(14, 1, 2)], 0.7)

    def test_pixels_per_radian_smoothed_and_capped(self):
        c = self.conn([])
        base = 1440 / (2 * math.tan(math.radians(earthd.LOD_BASE_FOV_DEG) / 2))
        self.assertAlmostEqual(c.far.lod_ppr(1440, 60, 100.0), base)
        # zoomed in: at most LOD_PPR_ZOOM times the base FOV's
        self.assertAlmostEqual(c.far.lod_ppr(1440, 5, 101.0), earthd.LOD_PPR_ZOOM * base)
        # zoomed out again: the most of the last LOD_PPR_WINDOW_S seconds ...
        self.assertAlmostEqual(c.far.lod_ppr(1440, 90, 102.0), earthd.LOD_PPR_ZOOM * base)
        # ... then the new one
        wide = 1440 / (2 * math.tan(math.radians(45)))
        self.assertAlmostEqual(c.far.lod_ppr(1440, 90, 101.0 + earthd.LOD_PPR_WINDOW_S + 0.5), wide)

    def test_tile_errors_kept(self):
        s = self.s
        info = earthd.TileInfo([0, 0, 0], 3.0, None, 0.0, None, 0, 0.0, err_n=1.25)
        s.note_lod_err((7, "2_1_-3"), info)
        s.note_lod_err((earthd.GLOBAL_AID, "m14_5_6"), info)
        s.note_lod_err((7, "1_0_0_c14_5_6"), earthd.TileInfo([0, 0, 0], 3.0, None, 0.0, None, 0, 0.0,
                                                             tile=ff.Piece(1, 0, 0, 14, 5, 6, (), ())))
        self.assertEqual(s.lod_errs[(7, (2, 1, -3))], 1.25)
        self.assertEqual(s.glod_errs[(14, 5, 6)], 1.25)
        self.assertEqual(s.lod_errs[(7, (1, 0, 0))], 3.0, "no err_n: the vertical error; a piece: its node's")

    def test_terrain_detail_scales_the_far_field_but_not_the_exact_level(self):
        lay = self.s.layout
        block = ff.Block(0.0, 0.0, 512).bbox
        ring = (block[0] - 128, block[1] - 128, block[2] + 128, block[3] + 128)
        counts = {}
        for scale in (0.75, 1.0, 2.0):
            c = self.conn([{"type": "graphics", "lodScale": scale}])
            ks = c.far.ks(c, self.s, ff.HORIZON_MAX_LEVEL)     # (this connection's K by level)
            tiles, _ = ff.select(37.0, -91.0, [ring], kfun=ks.__getitem__, radius=150000.0, max_level=ff.HORIZON_MAX_LEVEL,
                                 min_level=lay.min_level, radii=self.s.near_radii, layout=lay, disc=True, forced_level=-1)
            counts[scale] = len(tiles)
            under = [t for t in tiles.values() if ff.overlaps(t.bbox, block)]
            self.assertEqual({t.level for t in under}, {lay.min_level}, f"x{scale}: the exact level under the block")
            near = [t for t in tiles.values() if t.distance(37.0, -91.0) < self.s.near_radii[lay.min_level + 1]]
            self.assertTrue(all(t.level <= lay.min_level + 1 for t in near), f"x{scale}: the near radii hold")
        self.assertLess(counts[0.75], counts[1.0])
        self.assertLess(counts[1.0], counts[2.0])
        self.assertLess(counts[2.0], 2.5 * counts[1.0])

    def test_photo_size_marks_built_blocks(self):
        a = self.s.new_anchor(40.0, -80.0)
        self.s.anchors[a.id] = a
        self.s.hm[(a.id, 0.0, 0.0)] = {}
        self.assertTrue(self.s.set_base_px(1024))
        self.assertIn((a.id, 0.0, 0.0), self.s.base_stale, "its photo again at the new size")
        self.assertFalse(self.s.set_base_px(1024), "no change")
        self.assertFalse(self.s.set_base_px("big"))

    def test_every_size_has_its_flat_maps(self):
        for px in earthd.BASE_SIZES:
            for m in ("b", "nm", "r", "ao", "h"):
                vfs = earthd.base_ao_vfs(px).replace("_ao", "_" + m)
                path = os.path.join(LEVEL, vfs.lstrip("/"))
                self.assertTrue(os.path.exists(path), vfs)
                with Image.open(path) as im:
                    self.assertEqual(im.size, (px, px), vfs)
        self.assertEqual(earthd.base_ao_vfs(earthd.BASE_PX), earthd.BASE_AO_VFS, "the default keeps today's name")


class DiscTest(unittest.TestCase):
    """The reach of every tile kind is a disc (the user, 2026-10-28: "change the quality/view distance radius from a
    square to a circle"): the far buildings' whole groups and the skyline's squares agree (no overlap, no hole), and a
    corner square inside the old square but beyond the radius is not wanted."""

    def test_far_buildings_and_skyline_meet(self):
        import roads
        far = vegetation.Tracker(buildings.FAR_SEND_M, buildings.FAR_DROP_M, 1, "bldfar", group=buildings.SKY_UNIT)
        sky = vegetation.Tracker(buildings.SKY_SEND_M, buildings.SKY_DROP_M, 1, "bldsky", unit=buildings.SKY_UNIT,
                                 inner=(buildings.FAR_SEND_M, buildings.SKY_UNIT))
        u = buildings.SKY_UNIT
        for x, y in ((0.0, 0.0), (700.0, -300.0), (1023.0, 1023.0)):
            groups = {(k[0] // u, k[1] // u) for k in far._near(x, y, far.send_m)}
            inner = set(sky._near(x, y, sky.inner[0], unit=sky.unit, group=sky.inner[1]))
            self.assertEqual(groups, inner, "the skyline leaves out exactly the far buildings' groups")
            for g in groups:        # every group within the radius by its own square's nearest point
                self.assertLessEqual(roads.box_gap(g[0] * u * 256, g[1] * u * 256, (g[0] + 1) * u * 256,
                                                   (g[1] + 1) * u * 256, x, y), far.send_m)
        # a 1 km square whose corner is 1.7 km away (each axis 1.2 km: inside the old square of 1.6 km) is not wanted
        self.assertNotIn((1, 1), sky._near(-200.0, -200.0, 1600.0))
        self.assertIn((1, 0), sky._near(-200.0, -200.0, 1600.0))

    def test_tree_tiles_disc(self):
        t = vegetation.Tracker()
        near = set(t._near(0.0, 0.0, t.send_m))
        self.assertIn((4, 0), near)                 # its side 1024 m away
        self.assertNotIn((4, 4), near)              # its corner 1448 m away (Chebyshev 1024: wanted before)
        self.assertEqual(t._dist((4, 4), 0.0, 0.0), 1024 * 2 ** 0.5)


class PhotoSizeSessionTest(ServerHarness):
    near_visual = "detail"
    with_imagery = True
    cells = 64
    block = 1024

    def test_a_1024_photo(self):
        c = self.c
        self.hello()
        c.send({"type": "graphics", "photoPx": 1024})
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        c.send({"type": "prepare_terrain", "requestId": 9, "anchorId": aid, "cx": 0.0, "cy": 0.0})
        tr, _ = c.until(lambda m: m["type"] == "terrain_ready" and m.get("requestId") == 9, timeout=60)
        im = Image.open(self.fs(tr["base"]))
        self.assertEqual(im.size, (1024, 1024))
        self.assertGreater(np.asarray(im).std(), 5.0)
        cache = os.path.join(self.tmp.name, "temp", "art", "terrainmaterialcache",
                             terraincache.base_key(tr["base"], earthd.base_ao_vfs(1024)) + ".dds")
        self.assertTrue(os.path.exists(cache), "packed under the 1024 AO map's key (the layers' aoBaseTex at 1024)")

    def test_view_cap_and_terrain_detail_in_a_session(self):
        import time
        c = self.c
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        c.send({"type": "commit_terrain", "anchorId": aid, "cx": 0, "cy": 0})
        self.pose(aid, 0.0, 0.0)

        def desired(n0=None):
            t0 = time.monotonic()
            while time.monotonic() - t0 < 10:
                d = dict(self.conn().desired)
                if d and (n0 is None or len(d) != n0):
                    return d
                time.sleep(0.05)
            return dict(self.conn().desired)
        full = desired()
        c.send({"type": "graphics", "viewM": 20000})
        capped = desired(len(full))
        self.assertLess(len(capped), len(full))
        self.assertTrue(all(ff.tile_of(k).distance(0.0, 0.0) < 20000 for k in capped), "nothing past the fixed view")
        c.send({"type": "graphics", "viewM": 0, "lodScale": 2.0})
        finer = desired(len(capped))
        self.assertGreater(len(finer), len(full), "the real horizon again, and finer")


if __name__ == "__main__":
    unittest.main()
