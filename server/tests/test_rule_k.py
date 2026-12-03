"""Rule K (tq265): a far texture or memo is kept for reuse only when the render that made it recorded no faults (its
revisit scope complete). "Not checked" is gone: a keep with no fault record is not a keep. Sites: Server.keep_texture
(earthd), the global far tile rendered in a far-tile process (blockworker.far_global_tile: its faults go back with its
Built), Server._retexture's render here, the piece memo (Server.piece_parts) and the generated ground's far square
memo (genground._far_square)."""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import blockworker  # noqa: E402
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import genground as gg  # noqa: E402
import geodesy  # noqa: E402
import imagery  # noqa: E402
import revisit  # noqa: E402
import revisitpack  # noqa: E402
import test_server  # noqa: E402
from test_genground_far import _Im  # noqa: E402

LAT, LON = test_server.LAT, test_server.LON


class _Toggle(_Im):
    """One photo (one memo key: the key holds the imagery) that reads short while .short."""
    short = False

    def render(self, *a, **kw):
        if self.short:
            revisit.fault(here=True)
        return super().render(*a, **kw)


def _short(fn):
    """fn, reading something short on the way (a fault with no pending marker: mapdata.py's parquet fallback)."""
    def run(*a, **kw):
        revisit.fault(here=True)
        return fn(*a, **kw)
    return run


class _Cache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.cache = os.path.join(tmp.name, "cache")
        os.makedirs(self.cache)
        p = mock.patch.object(revisit, "ON", True)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(revisitpack.reset)


class KeepTextureTest(_Cache):
    def test_kept_only_with_a_complete_record(self):
        srv = types.SimpleNamespace(out_dir=self.root, cache_dir=self.cache)
        name = "far_t.dds"
        with open(os.path.join(self.root, name), "wb") as fh:
            fh.write(b"DDS " + bytes(124))
        short = revisit.Build()
        short.n = 1
        earthd.Server.keep_texture(srv, "none", name, 128, {}, set(), None)
        earthd.Server.keep_texture(srv, "short", name, 128, {}, set(), short)
        earthd.Server.keep_texture(srv, "whole", name, 128, {}, set(), revisit.Build())
        revisitpack.reset()
        self.assertIsNone(revisit.load(self.cache, "fartex", "none"), "no fault record: not checked is not kept")
        self.assertIsNone(revisit.load(self.cache, "fartex", "short"))
        self.assertIsNotNone(revisit.load(self.cache, "fartex", "whole"))

    def test_all_complete_has_no_unchecked(self):
        self.assertFalse(revisit.all_complete([None]))
        self.assertTrue(revisit.all_complete([revisit.Build()]))


class GlobalWorkerTest(unittest.TestCase):
    """far_global_tile runs in a far-tile process: what it read short reaches the server with what it returns (round 2:
    the texture carries the whole call's record, the Built its geometry's, as far_global_geometry stamps it)."""

    def call(self, geo_short=False, tex_short=False):
        def geo(*a):        # (far_global_geometry: its Built stamped with its own scope's record)
            with revisit.scope() as f0:
                built = types.SimpleNamespace(size=100.0, grid=None)
                if geo_short:
                    revisit.fault(here=True)
            return revisit.stamp(built, f0)
        render = (lambda *a, **k: (imagery.FarPhoto(np.zeros((4, 4, 3), np.uint8), None), {"eox2016": 16}))
        with mock.patch.object(blockworker, "far_global_geometry", geo), \
                mock.patch.object(blockworker, "_imagery", lambda tex: types.SimpleNamespace(render_merc=None)), \
                mock.patch.object(imagery, "render_far", _short(render) if tex_short else render), \
                mock.patch.object(imagery.FarPhoto, "write", lambda *a, **k: 77), \
                mock.patch("rockface.tile_inputs", lambda *a, **k: None), \
                mock.patch("snowcover.look_from_rock", lambda *a, **k: None), \
                mock.patch.object(blockworker, "_keep_fin_global", lambda *a, **k: None):
            got = blockworker.far_global_tile(9, 1, 2, 9, 10, ff.V131, {"path": "x.dds", "px": 4})
        self.assertEqual(got[1], (77, {"eox2016": 16}))
        return got

    def test_faults_go_back_with_the_built(self):
        for kw, geo_whole, tex_whole in (({}, True, True), ({"geo_short": True}, False, False),
                                         ({"tex_short": True}, True, False)):
            self.assertEqual(revisit.depth(), 0)
            built, got = self.call(**kw)        # (as in the far-tile process: no scope of the server's open)
            with revisit.scope() as outer:
                self.assertEqual(revisit.received(got).complete, tex_whole, f"{kw}: the texture, the whole call's")
            self.assertEqual(outer.complete, tex_whole, f"{kw}: the server's scope that took it")
            self.assertEqual(revisit.received(built).complete, geo_whole, f"{kw}: the Built, its geometry's")

    def test_a_built_without_a_record_is_short(self):
        self.assertFalse(revisit.received(types.SimpleNamespace()).complete)


class _ServerCase(_Cache):
    def server(self):
        s = earthd.Server(self.root, self.cache, imagery=None, near_visual="mesh", cells=64)
        s.imagery = test_server.FakeImagery(os.path.join(self.cache, "imagery"))
        self.addCleanup(s.imagery.close)
        self.addCleanup(s.tile_pool.shutdown)
        self.addCleanup(s.hm_pool.shutdown)
        return s, s.new_anchor(LAT, LON)


@mock.patch.object(gg, "ON", False)
class RetextureTest(_ServerCase):
    def test_short_retexture_not_kept(self):
        s, a = self.server()
        tile = ff.tile_of("2_1_0")
        s.render_tile = _short(s.render_tile)
        info = s.make_tile(a, tile)
        tk = s.tex_key(a, tile, s.tile_tex_px(a, tile), s.far_snow(a, tile))
        revisitpack.reset()
        self.assertIsNone(revisit.load(self.cache, "fartex", tk), "the first render was short: not kept")
        s._retexture(a, tile, info)
        revisitpack.reset()
        self.assertIsNone(revisit.load(self.cache, "fartex", tk), "its render again was short too: not kept")

    def test_whole_retexture_kept(self):
        s, a = self.server()
        tile = ff.tile_of("2_1_0")
        with mock.patch.object(revisit, "store"):           # (the first render's keep left out)
            info = s.make_tile(a, tile)
        s._retexture(a, tile, info)
        tk = s.tex_key(a, tile, s.tile_tex_px(a, tile), s.far_snow(a, tile))
        revisitpack.reset()
        self.assertIsNotNone(revisit.load(self.cache, "fartex", tk))


@mock.patch.object(gg, "ON", False)
class PieceMemoTest(_ServerCase):
    def piece(self):
        x0, y0, x1, y1 = ff.tile_of("2_1_0").bbox
        q = (x0, y0, x1, y0, x1, y1, x0, y1)
        return ff.Piece(2, 1, 0, 9, 3, 4, q, q)

    def test_short_texture_not_memoized(self):
        s, a = self.server()
        s.render_tile = _short(s.render_tile)
        p = self.piece()
        s.make_tile(a, p)
        part = s.piece_parts[(a.id, p.base.key)]
        self.assertIsNotNone(part["built"])
        self.assertIsNone(part["tex"], "a short render's texture is not handed to the node's other pieces")

    def test_whole_texture_memoized(self):
        s, a = self.server()
        p = self.piece()
        s.make_tile(a, p)
        self.assertIsNotNone(s.piece_parts[(a.id, p.base.key)]["tex"])


class FarSquareMemoTest(unittest.TestCase):
    """A square whose render read something short with no pending marker (mapdata.py: the parquet fallback's
    fault(here=True)) is not a complete memo entry: a later caller's scope is short too."""

    def setUp(self):
        gg._far_sq.clear()
        self.addCleanup(gg._far_sq.clear)
        for p in (mock.patch.object(gg, "ON", True), mock.patch.object(gg, "generate", lambda rgb, *a, **kw: (rgb, True))):
            p.start()
            self.addCleanup(p.stop)

    def far(self, im):
        frame = geodesy.EnuFrame(40.877, -77.566)
        with revisit.scope() as b:
            gg.render_far(im, frame, 0.0, 0.0, 512.0, 256, None, None, pending=set())
        return b

    def test_short_square_not_complete(self):
        im = _Toggle()
        im.short = True
        self.assertFalse(self.far(im).complete)
        self.assertFalse(any(v[1] for v in gg._far_sq.values()), "the memo's entry is not complete")
        im.short = False
        self.assertFalse(self.far(im).complete, "its memo hit is short for the next caller too")

    def test_whole_square_complete(self):
        self.assertTrue(self.far(_Im()).complete)
        self.assertTrue(all(v[1] for v in gg._far_sq.values()))
        self.assertTrue(self.far(_Im()).complete)


@mock.patch.object(gg, "ON", False)
class AdversarialTest(_ServerCase):
    """Rule K's own adversarial pass (tq265): a fault after the render, a fault in one of a node's pieces, a retry after
    a fault, an older build's record on disk."""

    def test_fault_after_the_render_not_kept(self):
        s, a = self.server()
        tile = ff.tile_of("2_1_0")
        with mock.patch.object(revisit, "store"):
            info = s.make_tile(a, tile)
        s.finish_tile_texture = _short(s.finish_tile_texture)      # (the snow look / rock faces read short)
        s._retexture(a, tile, info)
        revisitpack.reset()
        self.assertIsNone(revisit.load(self.cache, "fartex", s.tex_key(a, tile, s.tile_tex_px(a, tile),
                                                                       s.far_snow(a, tile))))

    def test_fault_in_one_of_the_pieces(self):
        s, a = self.server()
        # (a node whose own grid reads no DEM stand-in at the test place: 3_0_1's reads four, and a texture drawn on a
        # short grid is not kept either way, test_rule_k2.GridTest)
        x0, y0, x1, y1 = ff.tile_of("2_1_0").bbox
        xm = (x0 + x1) / 2
        qa, qb = (x0, y0, xm, y0, xm, y1, x0, y1), (xm, y0, x1, y0, x1, y1, xm, y1)
        pa, pb = ff.Piece(2, 1, 0, 9, 3, 4, qa, qa), ff.Piece(2, 1, 0, 9, 4, 4, qb, qb)
        whole = s.render_tile
        s.render_tile = _short(whole)
        s.make_tile(a, pa)
        node = pa.base
        tk = s.tex_key(a, node, s.tile_tex_px(a, pa), s.far_snow(a, pa))
        part = s.piece_parts[(a.id, node.key)]
        self.assertEqual(part["built"].revisit_faults, (0, 0, None), "the node's grid itself whole")
        self.assertIsNone(part["tex"])
        revisitpack.reset()
        self.assertIsNone(revisit.load(self.cache, "fartex", tk))
        s.render_tile = whole
        info = s.make_tile(a, pb)           # (rendered again, whole: kept for the node, not the short one handed on)
        revisitpack.reset()
        got = revisit.load(self.cache, "fartex", tk)
        self.assertIsNotNone(got)
        with open(os.path.join(s.out_dir, info.texture), "rb") as fh:
            self.assertEqual(got[0]["tex.dds"].read(), fh.read())

    def test_retry_after_a_fault(self):
        frame = geodesy.EnuFrame(40.877, -77.566)

        im = _Toggle()
        now = [1000.0]
        with mock.patch.object(gg, "ON", True), mock.patch.object(gg, "generate", lambda rgb, *a, **kw: (rgb, True)), \
                mock.patch.object(gg, "_now", lambda: now[0]):
            gg._far_sq.clear()
            self.addCleanup(gg._far_sq.clear)
            for short, dt, want in ((True, 0.0, False), (False, 1.0, False), (False, gg.FAR_RETRY_S + 1, True),
                                    (True, 1.0, True)):
                im.short = short
                now[0] += dt
                with revisit.scope() as b:
                    gg.render_far(im, frame, 0.0, 0.0, 512.0, 256, None, None, pending=set())
                self.assertEqual(b.complete, want, (short, dt))

    def test_older_builds_record_unreachable(self):
        s, a = self.server()
        tile = ff.tile_of("2_1_0")
        args = (a, tile, s.tile_tex_px(a, tile), s.far_snow(a, tile))
        with mock.patch.object(revisit, "code_key", lambda: "an older build"):
            old = s.tex_key(*args)
        self.assertNotEqual(old, s.tex_key(*args), "the code is in the key")
        self.assertNotIn("fartex", revisit.STALE_KINDS, "and no stand-in from an older generation")


if __name__ == "__main__":
    unittest.main()
