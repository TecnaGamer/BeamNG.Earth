"""A global far tile's texture is the same bytes whoever renders it (tq792): the far-tile process
(blockworker.far_global_tile, on its geometry's own size) and the server (earthd.Server.finish_tile_texture, tile_where)
keep it under one key that names no anchor, so no input of it may come from the anchor that selected the tile. The
server drew its rock and snow over the tile's mean edge in the anchor's flat plane: 4 to 23 cm off at a z13 tile 78 to
300 km away, other bytes under the same key. An anchor's own tiles (Tile, Piece) keep their square, bytes and key."""
import math
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import blockworker  # noqa: E402
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import geodesy  # noqa: E402
import geotiles  # noqa: E402
import imagery  # noqa: E402
import revisitpack  # noqa: E402
import rockface  # noqa: E402
import season  # noqa: E402
from test_snowcover import winter  # noqa: E402

LAY = ff.Layout(64, 1024, True)
Z, X, Y = 13, 4733, 2277
PX = 512
AWAY = (0.0, 0.7, -2.7)         # the selecting anchors: degrees north of the tile (0, 78, 300 km)


class SteepDem:
    """Slopes all round the rock's and the snow's thresholds."""

    def sample(self, lat, lon, zoom, progress=None):
        lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
        return 1500 + 260 * np.sin(lat * 2500) * np.cos(lon * 1900) + 30 * np.sin(lat * 21000)


def photo(*a, **k):
    return imagery.FarPhoto(np.random.default_rng(5).integers(0, 255, (PX, PX, 3), np.uint8), None), {"eox2016": 16}


def anchor_at(dlat):
    lat, lon = ff.global_frame_ll(Z, X, Y)
    return types.SimpleNamespace(id=1, lat=lat + dlat, lon=lon, frame=geodesy.EnuFrame(lat + dlat, lon),
                                 zooms={k: 16 - k for k in range(-2, 12)})


def tile_from(anchor, z=Z, x=X, y=Y):
    """The global tile as that anchor's selection makes it (farglobal.rs edge_mean: its size in the anchor's plane)."""
    q = np.asarray(geotiles.quad(anchor.frame, x, y, z), np.float64)
    size = sum(math.hypot(*(q[(k + 1) % 4] - q[k])) for k in range(4)) / 4.0
    return ff.GTile(z, x, y, 3, tuple(q.ravel().tolist()), size)


def make_server(out):
    s = earthd.Server.__new__(earthd.Server)
    s.__dict__.update(out_dir=out, layout=LAY, tone=1.0, tex_modes=(), airports=None, far_pool=None, surface=None,
                      mapdata=None, road_widths=None, road_masks=False,
                      imagery=types.SimpleNamespace(chain=[types.SimpleNamespace(name="eox2016")], leaf_on=True,
                                                    season_mode="10-20"))
    s.write_road_mask = lambda *a, **k: None
    return s


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        revisitpack.reset()
        self.addCleanup(revisitpack.reset)
        self.server = make_server(self.tmp.name)

    def bytes_of(self, name):
        with open(os.path.join(self.tmp.name, name), "rb") as fh:
            return fh.read()


class GlobalTest(Base):
    def setUp(self):
        super().setUp()
        state = types.SimpleNamespace(cache_dir=self.tmp.name, dem=SteepDem(), md=None, sea=None, airports=None)
        self.enterContext(mock.patch.object(blockworker, "_s", state))
        self.enterContext(mock.patch.object(blockworker, "_imagery", lambda tex: types.SimpleNamespace(render_merc=None)))
        self.enterContext(mock.patch.object(imagery, "render_far", photo))

    def worker(self, snow, *shape):
        """(Built or None, the file) of the far-tile process."""
        built, got = blockworker.far_global_tile(Z, X, Y, ff.global_dem_zoom(Z, 64), ff.global_dem_zoom(Z + 1, 64), LAY,
                                                 {"path": os.path.join(self.tmp.name, "w.dds"), "px": PX, "snow": snow},
                                                 *shape)
        self.assertIsNotNone(got)
        return built, self.bytes_of("w.dds")

    def check(self):
        """Both processes, each with the snow its own anchor gives it: one file, one key."""
        s = self.server
        anchors = [anchor_at(d) for d in AWAY]
        tiles = [tile_from(a) for a in anchors]
        self.assertGreater(len({t.size for t in tiles}), 1, "control: the anchors' planes give it other edges")
        built, want = self.worker(s.far_snow(anchors[0], tiles[0], PX))
        self.assertEqual(self.worker(s.far_snow(anchors[0], tiles[0], PX), (built.grid, built.size))[1], want)
        keys = set()
        for a, t, d in zip(anchors, tiles, AWAY):
            snow = s.far_snow(a, t, PX)
            s.finish_tile_texture(a, t, PX, photo()[0], built.grid, "s.dds", snow)
            got = np.frombuffer(self.bytes_of("s.dds"), np.uint8)
            self.assertEqual(got.size, len(want))
            self.assertEqual(int((got != np.frombuffer(want, np.uint8)).sum()), 0,
                             f"bytes differing from the far-tile process's, anchor {d} degrees off")
            keys.add(s.tex_key(a, t, PX, snow))
        self.assertEqual(len(keys), 1)
        return built, want

    def test_same_bytes_by_both_processes(self):
        with winter(on=False):
            built, want = self.check()
            # control: the size is in the bytes (what an anchor 78 km off gave it)
            off = tile_from(anchor_at(0.7)).size
            self.assertNotEqual(self.worker(None, (built.grid, off))[1], want)

    def test_same_bytes_by_both_processes_with_snow(self):
        with winter(on=False):
            dry = self.worker(None)[1]
        with winter("heavy"):
            self.assertNotEqual(self.check()[1], dry, "control: the snow is drawn")

    def test_rgb_photo_from_two_anchors(self):
        """The provider-RGB path (rock_faces, snowcover.apply_kept) takes the same square."""
        rgb = np.random.default_rng(5).integers(0, 255, (PX, PX, 3), np.uint8)
        with winter(on=False):
            grid = self.worker(None)[0].grid
        for on in (False, True):
            with winter("heavy") if on else winter(on=False):
                out = set()
                for d in AWAY:
                    a = anchor_at(d)
                    t = tile_from(a)
                    self.server.finish_tile_texture(a, t, PX, rgb, grid, "s.dds", self.server.far_snow(a, t, PX))
                    out.add(self.bytes_of("s.dds"))
                self.assertEqual(len(out), 1, f"snow {on}")

    def test_the_square_is_the_geometrys(self):
        """Bit for bit Built.size, at every level and latitude, whatever the anchor."""
        for z, x, y in ((14, 8715, 5736), (13, X, Y), (12, 696, 1610), (10, 759, 430), (7, 21, 60), (7, 70, 30)):
            size = ff.build_global(SteepDem(), z, x, y, 8, 9, LAY).size
            for lat, lon in ((46.58, 7.93), (0.0, 0.0), (-33.9, 151.2)):
                a = types.SimpleNamespace(frame=geodesy.EnuFrame(lat, lon))
                f, x0, y0, s = self.server.tile_where(a, tile_from(a, z, x, y))
                self.assertEqual((x0, y0, s), (-size / 2, -size / 2, size), (z, x, y))
                self.assertIs(f, geotiles.frame(x, y, z))

    def test_the_edge_is_the_geometrys_everywhere(self):
        """global_edge asks the kernel itself, on a small flat mesh: bit for bit build_global's size on the tile's real
        heights and its own cells, at every zoom of the global levels and past them, at the poles and the date line."""
        class Rough:
            def sample(self, lat, lon, zoom):
                return 4000 * np.sin(np.asarray(lat) * 91 + np.asarray(lon) * 57)

        def off(edge, tiles, cells):
            lay = types.SimpleNamespace(cells=cells)
            return [t for t in tiles if edge(*t) != ff.build_global(Rough(), *t, 8, 9, lay).size]

        def corners_mean(z, x, y):
            """Nearly it: the mean edge of the tile's quad in its own frame, other last bits for some tiles."""
            q = np.asarray(geotiles.quad(geotiles.frame(x, y, z), x, y, z), np.float64)
            return sum(math.hypot(*(q[(k + 1) % 4] - q[k])) for k in range(4)) / 4.0
        rng = np.random.default_rng(792)
        tiles = []
        for z in range(1, 16):
            n = 2 ** z
            ends = (0, 1, n // 2 - 1, n // 2, n - 2, n - 1)
            tiles += [(z, x, y) for x in ends for y in ends]
            tiles += [(z, int(x), int(y)) for x, y in rng.integers(0, n, (180, 2))]
        tiles = sorted({t for t in tiles if min(t) >= 0})
        self.assertGreater(len(tiles), 2500)
        self.assertEqual(off(earthd.global_edge, tiles, 4), [])
        self.assertEqual(off(earthd.global_edge, tiles[::25], LAY.cells), [])
        self.assertTrue(off(corners_mean, tiles, 4), "control: an edge wrong in its last bits is seen")

    def test_the_key_holds_the_edge(self):
        """The one new part of the key: a texture kept before (drawn over an anchor's edge) is never taken again."""
        a = anchor_at(0.7)
        with mock.patch.object(earthd.revisitmod, "key", lambda *p: p):
            parts = self.server.tex_key(a, tile_from(a), PX)
        size = ff.build_global(SteepDem(), Z, X, Y, 8, 9, LAY).size
        self.assertEqual([p for p in parts if isinstance(p, tuple) and p[:1] == ("edge",)], [("edge", size)])


class LocalTest(Base):
    """An anchor's own tiles: the node's square in the anchor's frame, and no new key part."""

    def test_square_bytes_and_key(self):
        s, a = self.server, anchor_at(0.0)
        node = ff.Tile(5, 1, -2)
        x0, y0, x1, y1 = node.bbox
        piece = ff.Piece(5, 1, -2, 10, 0, 0, (x0, y0, x1, y0, x1, y1), (0.0,) * 8)
        n = 65
        e, nn = np.meshgrid(np.linspace(x0, x1, n), np.linspace(y0, y1, n))
        grid = (900 + 500 * np.sin(e / 700) * np.cos(nn / 900)).astype(np.float32)
        rock = rockface.tile_inputs(a.frame, x0, y0, node.size, PX, grid)
        with winter(on=False):
            photo()[0].write(os.path.join(self.tmp.name, "want.dds"), rock, imagery.FAR_SRGB, snow=None)
            keys = set()
            for t in (node, piece):
                self.assertEqual(s.tile_where(a, t), (a.frame, x0, y0, node.size))
                s.finish_tile_texture(a, t, PX, photo()[0], grid, "s.dds")
                self.assertEqual(self.bytes_of("s.dds"), self.bytes_of("want.dds"))
                with mock.patch.object(earthd.revisitmod, "key", lambda *p: p):
                    parts = s.tex_key(a, t, PX)
                self.assertFalse([p for p in parts if isinstance(p, tuple) and p[:1] == ("edge",)])
                # (every part as before tq792: roads and masks off, no pads, no tag)
                self.assertEqual(parts, (
                    "fartex", *earthd.revisitmod.frame_parts(a.lat, a.lon), node.key, PX, 0,
                    imagery.place_chain(["eox2016"], a.lat, a.lon, imagery.box_reach_deg(*node.bbox)), 1.0, True,
                    season.season_key("10-20", float(a.lat)), (), earthd.roadsmod.ROADS_IN_GROUND, None,
                    False, False, 64, a.zooms[5], *earthd.snowcovermod.key_parts(None),
                    ("pads", earthd.surfacemod.pads_key(None))))
                keys.add(s.tex_key(a, t, PX))
            self.assertEqual(len(keys), 1)


if __name__ == "__main__":
    unittest.main()
