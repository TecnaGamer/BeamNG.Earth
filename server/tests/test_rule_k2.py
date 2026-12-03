"""Rule K round 2 (tq265): every value that shapes kept bytes carries its own fault record across each handoff and the
consumer takes it (revisit.stamp / received / taken: R1), and every catch site that lets a render go on with data put
in place of what failed records a fault there (R2). Handoffs: a far tile's geometry (made before the texture's scope
with no far-tile process, by a far-tile process that missed its photo, a sibling piece's from piece_parts, a
retexture's TileInfo.grid), the base photo's block process, the generated ground's sun-fit memo; the sibling piece's
pending tokens. R2 is enumerated by an AST lint over the store-producing functions."""
import ast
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
import imagery  # noqa: E402
import revisit  # noqa: E402
import revisitpack  # noqa: E402
import test_server  # noqa: E402
from test_rule_k import _Cache, _ServerCase, _short  # noqa: E402

SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


NODE = "2_1_0"      # (a node the test place's DEM covers whole: its grid reads no stand-in)


def _short_grid():
    """The far geometry reads something short on the way (a DEM stand-in with no marker), inside its build."""
    return mock.patch.object(ff, "build_tile", _short(ff.build_tile))


def _piece(key, i):
    x0, y0, x1, y1 = ff.tile_of(key).bbox
    xm = (x0 + x1) / 2
    q = (x0, y0, xm, y0, xm, y1, x0, y1) if i == 0 else (xm, y0, x1, y0, x1, y1, xm, y1)
    z, x, y = (int(v) for v in key.split("_"))
    return ff.Piece(z, x, y, 9, 3 + i, 4, q, q)


@mock.patch.object(gg, "ON", False)
class GridTest(_ServerCase):
    """A short geometry grid shapes the rock / snow shading: the texture it went into is not kept (P1-1)."""

    def kept(self, s, a, tile):
        revisitpack.reset()
        return revisit.load(self.cache, "fartex", s.tex_key(a, tile, s.tile_tex_px(a, tile), s.far_snow(a, tile)))

    def test_direct_grid(self):
        s, a = self.server()
        self.assertIsNone(s.far_pool, "no far-tile process: the grid is made before the texture's scope")
        tile = ff.tile_of("2_1_0")
        with _short_grid():
            s.make_tile(a, tile)
        self.assertIsNone(self.kept(s, a, tile), "the grid read short: its texture not kept")

    def test_direct_grid_whole(self):
        s, a = self.server()
        tile = ff.tile_of("2_1_0")
        s.make_tile(a, tile)
        self.assertIsNotNone(self.kept(s, a, tile), "control: a whole grid's texture is kept")

    def test_sibling_grid(self):
        s, a = self.server()
        pa, pb = _piece(NODE, 0), _piece(NODE, 1)
        with _short_grid():
            s.make_tile(a, pa)
        self.assertIsNone(s.piece_parts[(a.id, pa.base.key)]["tex"], "a texture on a short grid: not handed on")
        s.make_tile(a, pb)          # (the node's short grid from piece_parts)
        self.assertIsNone(self.kept(s, a, pa.base), "neither piece's texture kept: both drawn on the short grid")

    def test_sibling_grid_whole(self):
        s, a = self.server()
        s.make_tile(a, _piece(NODE, 0))
        self.assertIsNotNone(s.piece_parts[(a.id, NODE)]["tex"], "control: a whole grid's texture is handed on")

    def test_retexture_of_a_short_grid(self):
        s, a = self.server()
        tile = ff.tile_of("2_1_0")
        with _short_grid(), mock.patch.object(revisit, "store"):
            info = s.make_tile(a, tile)
        self.assertIsNotNone(info.grid_faults)
        self.assertFalse(revisit.taken(info.grid_faults).complete)
        s._retexture(a, tile, info)
        self.assertIsNone(self.kept(s, a, tile), "rendered again on the same short grid: not kept")

    def test_retexture_of_a_whole_grid(self):
        s, a = self.server()
        tile = ff.tile_of("2_1_0")
        with mock.patch.object(revisit, "store"):
            info = s.make_tile(a, tile)
        s._retexture(a, tile, info)
        self.assertIsNotNone(self.kept(s, a, tile))

    def test_worker_that_missed_its_photo(self):
        """blockworker.far_tile returns (Built, None) when a photo is not on disk: the server renders the texture on
        that Built's grid, whose record is the geometry's alone (not the whole call's)."""
        built = types.SimpleNamespace(grid=None)
        geo = (lambda *a: built)
        with mock.patch.object(blockworker, "_far_geometry", _short(geo)), \
                mock.patch.object(blockworker, "_imagery", lambda tex: types.SimpleNamespace(quick_all=False, render=None)), \
                mock.patch.object(imagery, "render_far", mock.Mock(side_effect=imagery.ImageryError("not on disk"))):
            with revisit.scope():
                got = blockworker._far_tile_(1, 0.0, 0.0, ff.tile_of("2_1_0"), 14, None, None, False, ff.V131,
                                             {"px": 8}, None)
        self.assertIsNone(got[1])
        self.assertFalse(revisit.received(got[0]).complete, "its grid read short: the record goes with it")
        with mock.patch.object(blockworker, "_far_geometry", geo), \
                mock.patch.object(blockworker, "_imagery", lambda tex: types.SimpleNamespace(quick_all=False, render=None)), \
                mock.patch.object(imagery, "render_far", mock.Mock(side_effect=imagery.ImageryError("not on disk"))):
            got = blockworker._far_tile_(1, 0.0, 0.0, ff.tile_of("2_1_0"), 14, None, None, False, ff.V131,
                                         {"px": 8}, None)
        self.assertTrue(revisit.received(got[0]).complete, "a whole grid whose photo was missing: whole")


@mock.patch.object(gg, "ON", False)
class PadsShortTest(unittest.TestCase):
    """The server's pads round a far tile's square failing (Server.tile_pads): the far-tile process paints the roads
    without them and keeps nothing of that render (its key has no pads in it)."""

    def test_server_side(self):
        import roads as roadsmod
        import surface as surfacemod
        stub = types.SimpleNamespace(surface=object())
        with mock.patch.object(roadsmod, "ROADS_IN_GROUND", True), \
                mock.patch.object(surfacemod, "PHOTO_ROADS_MAX_TEXEL", 1e12), \
                mock.patch.object(surfacemod, "_square_pads", mock.Mock(side_effect=RuntimeError("boom"))):
            with revisit.scope() as b:
                got = earthd.Server.tile_pads(stub, types.SimpleNamespace(frame=None), ff.tile_of(NODE), 8)
        self.assertEqual(got, blockworker.PADS_SHORT)
        self.assertFalse(b.complete)

    def test_worker_side(self):
        built = types.SimpleNamespace(grid=None)
        for pads, whole in ((blockworker.PADS_SHORT, False), (None, True)):
            with mock.patch.object(blockworker, "_far_geometry", lambda *a: built), \
                    mock.patch.object(blockworker, "_imagery",
                                      lambda tex: types.SimpleNamespace(quick_all=False, render=None)), \
                    mock.patch.object(imagery, "render_far", mock.Mock(side_effect=imagery.ImageryError("x"))):
                with revisit.scope() as b:
                    blockworker._far_tile_(1, 0.0, 0.0, ff.tile_of(NODE), 14, None, None, False, ff.V131,
                                           {"px": 8, "pads": pads}, None)
            self.assertEqual(b.complete, whole, pads)


@mock.patch.object(gg, "ON", False)
class SiblingTokenTest(_ServerCase):
    """A piece's texture handed to its sibling keeps the quick render's photo token, analyses off (P2-5)."""

    def test_token_reaches_the_sibling(self):
        s, a = self.server()
        self.assertIsNone(s.colormatch)
        self.assertIsNone(s.deshadow)
        token = (imagery.IMG_PENDING, 7)
        s.connections = [types.SimpleNamespace(map_open=True, map_view=True, active=None, cam=None, loop=None,
                                               vel=(0.0, 0.0), lod_ramp=1.0, eye_clearance=lambda: 0.0)]
        s.imagery.fetch_later = lambda *a, **k: [token]
        pa, pb = _piece(NODE, 0), _piece(NODE, 1)
        ia = s.make_tile(a, pa)
        self.assertIn(token, ia.cm_pending)
        self.assertIsNotNone(s.piece_parts[(a.id, pa.base.key)]["tex"])
        s.imagery.fetch_later = lambda *a, **k: []
        ib = s.make_tile(a, pb)
        self.assertIn(token, ib.cm_pending, "the sibling's texture waits for the same photos")


class BasePhotoWorkerTest(unittest.TestCase):
    """blockworker.base_photo's result carries its record; the server's _base_in takes it into its scope (P1-2)."""

    def call(self, short):
        def render(frame, x0, y0, size, px, pending=None):
            if short:
                revisit.fault(here=True)        # (a DEM stand-in, a short read with no marker)
            return np.full((px, px, 3), 90, np.uint8), {"eox2016": px * px}
        old = blockworker._s
        self.addCleanup(setattr, blockworker, "_s", old)
        blockworker._s = types.SimpleNamespace(dem=None, md=None, cache_dir=None, imagery=None, widths=None)
        import fast
        real = fast._ef

        class Ef:       # (the real native module, block_base_photo aside: geodesy uses it too)
            def __getattr__(self, name):
                return getattr(real, name)

            @staticmethod
            def block_base_photo(rgb, can, px, prepare, detail):
                return rgb, can
        stub = Ef()
        with mock.patch.object(gg, "ON", False), \
                mock.patch.object(blockworker, "_imagery", lambda tex: types.SimpleNamespace(render=render)), \
                mock.patch("fast.require", lambda *a: None), mock.patch("fast._ef", stub), \
                mock.patch("roads.ROADS_IN_GROUND", False), \
                mock.patch("staging.replace", lambda *a: None), mock.patch("staging.tmp_for", lambda p: os.devnull):
            return blockworker.base_photo(0.0, 0.0, 0.0, 0.0, 64.0, 16, {}, False, 14, "x.png",
                                          (None, None, None, None), pack=False)

    def test_record_goes_with_the_photo(self):
        whole, short = self.call(False), self.call(True)
        self.assertEqual(len(whole), 4)
        self.assertTrue(revisit.received(whole).complete)
        self.assertFalse(revisit.received(short).complete)

    def test_server_takes_it(self):
        S = earthd.Server
        for rec, want in (((0, 0, None), True), ((1, 0, None), False)):
            got = revisit.Stamped((np.zeros((4, 4, 3), np.uint8), {}, set(), None))
            got.revisit_faults = rec
            pool = types.SimpleNamespace(submit=lambda *a, **k: types.SimpleNamespace(result=lambda: got))
            s = types.SimpleNamespace(layout=types.SimpleNamespace(block=1), base_name=lambda key, rev: "b.png",
                                      imagery=types.SimpleNamespace(chain=[], leaf_on=True, season_mode="off"),
                                      tone=1.0, out_dir="/nonexistent", user_dir=None, vfs_dir="v", base_px=4,
                                      block_fuel_pads=lambda *a: None, buildings=False, mapdata=None,
                                      _base_kept=lambda *a: None, base_stale=set(), base_worker=0, deshadow=None,
                                      colormatch=None)
            with mock.patch.object(S, "base_snow", lambda *a: None), mock.patch.object(S, "_record_pack", lambda *a: None), \
                    mock.patch.object(S, "_none_ok", lambda *a: False), mock.patch("bc7.gpu_ok", lambda: False):
                with revisit.scope() as f0:
                    self.assertEqual(S._base_in(s, types.SimpleNamespace(id=1, lat=0.0, lon=0.0, zooms=[14]), 1, 2,
                                                pool, [], None), "b.png")
            self.assertEqual(f0.complete, want, rec)


class FitMemoTest(unittest.TestCase):
    """The sun fit's in-memory memo replays the fit's record on a hit (P1-3)."""

    def setUp(self):
        gg._retries.clear()
        gg._fits.clear()
        self.addCleanup(gg._retries.clear)
        self.addCleanup(gg._fits.clear)

    def fit(self, short):
        class Im:
            def render(self, frame, x0, y0, size, px, pending=None):
                if short:
                    revisit.fault(here=True)
                return np.full((px, px, 3), 120, np.uint8), {"eox2016": px * px}
        key = gg.mapcells.cell_of(40.758, -73.985)
        with mock.patch.object(gg, "fit_disk_on", lambda: False):
            with revisit.scope() as b:
                gg.cell_sun(key, Im(), None, None, set(), [])
        return b

    def test_hit_replays_a_fault(self):
        self.assertFalse(self.fit(True).complete)
        self.assertEqual(len(gg._fits), 1)
        self.assertFalse(self.fit(True).complete, "the memo hit: the fit's fault again")

    def test_whole_hit(self):
        self.assertTrue(self.fit(False).complete)
        self.assertTrue(self.fit(False).complete)


class ImageryFallbackTest(_Cache):
    """An undecodable photo of the chain's first source: the next source fills the tile, a fault there (P1-4)."""

    def test_fallback_records_a_fault(self):
        im = test_server.FakeImagery(os.path.join(self.cache, "imagery"))
        self.addCleanup(im.close)
        load = im._load

        def bad(key):
            if key[0].name == "usgs":
                raise imagery.ImageryError("undecodable usgs tile")
            return load(key)
        frame = earthd.geodesy.EnuFrame(test_server.LAT, test_server.LON)
        with revisit.scope() as whole:
            im.render(frame, 0.0, 0.0, 256.0, 64, set())
        self.assertTrue(whole.complete, "control")
        im2 = test_server.FakeImagery(os.path.join(self.cache, "imagery2"))
        self.addCleanup(im2.close)
        im2._load = bad
        with revisit.scope() as b:
            im2.render(frame, 0.0, 0.0, 256.0, 64, set())
        self.assertFalse(b.complete, "filled from the next source: not kept under the chain's key")


# R2: functions whose output is kept (fartex, far, basephoto, the genground memos and FIT): each except handler raises,
# records a fault (revisit.fault / revisitmod.fault) or is listed here with why it puts no data in place of what failed.
LINTED = {
    "imagery.py": ("Imagery._render", "Imagery.render_where", "Imagery.render", "Imagery.tiles", "Imagery.finished"),
    "blockworker.py": ("base_photo", "_base_photo", "_base_photo.prepare", "_base_photo.detail", "far_tile", "_far_tile_",
                       "_far_global_tile", "far_global_tile", "far_geometry", "far_global_geometry"),
    "earthd.py": ("Server.write_base", "Server.write_base.prepare", "Server.write_base.detail", "Server._base_photo",
                  "Server._base_in", "Server._base_elsewhere", "Server._make_tile", "Server.render_tile",
                  "Server.finish_tile_texture", "Server.rock_faces", "Server.road_faces", "Server.write_road_mask",
                  "Server._retexture", "Server.coarse_texture", "Server._tile_geometry", "Server.tile_pads"),
    "genground.py": ("render", "render_far", "_far_square", "inputs", "_layer", "tree_floor", "cell_sun", "_cell_sun",
                     "_render_square", "_occluders"),
    "snowcover.py": ("masks",),
}
ALLOWED = {     # (file, function, exception type, n-th such handler of the function): why
    ("blockworker.py", "_base_photo", "imagerymod.ImageryError", 0): "returns None: the server renders the photo",
    ("blockworker.py", "_base_photo", "imagerymod.ImageryError", 1): "returns None: the server renders the photo",
    ("blockworker.py", "far_tile", "Exception", 0): "the store failed: nothing kept",
    ("blockworker.py", "_far_tile_", "imagerymod.ImageryError", 0): "returns no texture: the server renders it",
    ("blockworker.py", "_far_tile_", "imagerymod.ImageryError", 1): "returns no texture: the server renders it",
    ("blockworker.py", "_far_global_tile", "imagerymod.ImageryError", 0): "returns no texture",
    ("earthd.py", "Server._base_in", "Exception", 0): "returns None: rendered here",
    ("earthd.py", "Server.write_base", "Exception", 1): "returns None: no photo",
    ("earthd.py", "Server.write_base", "OSError", 0): "the packed copy not written: the photo's own bytes are whole",
    ("earthd.py", "Server.road_faces", "Exception", 0): "the far-tile process failed: the same paint here",
    ("earthd.py", "Server._make_tile", "imagerymod.ImageryError", 0): "the palette texture, degraded, never kept",
    ("earthd.py", "Server._retexture", "imagerymod.ImageryError", 0): "the previous texture stays: nothing rendered",
    ("earthd.py", "Server.coarse_texture", "Exception", 0): "the fetch failed: the worker renders from disk or None",
    ("imagery.py", "Imagery.tiles", "ImageryError", 0): "raised after the loop",
    ("genground.py", "_layer", "Exception", 0): "_absent records the fault (revisit.fault) and asks for the layer",
    ("genground.py", "tree_floor", "Exception", 0): "waiting: revisit.fault() after the loop, no floor drawn",
    ("genground.py", "_cell_sun", "Exception", 0): "no photo: its no-fit path records the fault (revisit.fault)",
}


def _handlers(path, names):
    tree = ast.parse(open(path).read())
    out = []

    def walk(node, stack):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                walk(ch, stack + [ch.name])
                continue
            if isinstance(ch, ast.ExceptHandler):
                q = ".".join(stack)
                if q in names:
                    out.append((q, ast.unparse(ch.type) if ch.type else "*", ch))
            walk(ch, stack)
    walk(tree, [])
    return out


class CatchSiteLint(unittest.TestCase):
    def test_every_catch_records_or_is_listed(self):
        bad, seen = [], set()
        for fn, names in LINTED.items():
            hs = _handlers(os.path.join(SERVER, fn), set(names))
            found = {q for q, _, _ in hs}
            count = {}
            for q, t, h in hs:
                n = count[(q, t)] = count.get((q, t), -1) + 1
                k = (fn, q, t, n)
                if any(isinstance(x, ast.Raise) for x in ast.walk(h)):
                    continue
                calls = {ast.unparse(x.func) for x in ast.walk(h) if isinstance(x, ast.Call)}
                if calls & {"revisit.fault", "revisitmod.fault"}:
                    self.assertNotIn(k, ALLOWED, f"{k} records a fault: not an exception any more")
                    continue
                if k in ALLOWED:
                    seen.add(k)
                    continue
                bad.append(f"{fn}:{h.lineno} {q} except {t}")
            for q in names:
                self.assertTrue(q in found or q in _defined(os.path.join(SERVER, fn)), f"{fn} {q}: no such function")
        self.assertEqual(bad, [], "a catch site that goes on with data in place of what failed records no fault")
        self.assertEqual(set(ALLOWED) - seen, set(), "listed handlers that are gone")


def _defined(path):
    tree = ast.parse(open(path).read())
    out = set()

    def walk(node, stack):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.add(".".join(stack + [ch.name]))
                walk(ch, stack + [ch.name])
            else:
                walk(ch, stack)
    walk(tree, [])
    return out


if __name__ == "__main__":
    unittest.main()
