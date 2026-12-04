"""A far texture's file set (its photo and its road mask, far_<a>_<key>[_r<n>]_road.dds) is a pure function of its
key, and the key holds every input that changes it (tq276 round 2, Codex r276a). The mask file is written, placed
or removed by one function (surface.put_road_mask) before every write or placement of its texture, one per texture
revision (surface.road_mask_name, the mod's satmat.maskOf), and the revisit keeps record the mask the render said it
made, never a file found there: a render with no mask after one with a mask left the earlier one beside the new
texture and in its cache entry (P1). Also here: the pad digest is canonical (P2c), the server's texture key holds the
aerial road surface verdicts as the worker's (P1b, one helper: blockworker.far_surf_tags), the piece memo hands on a
sibling's texture only under its own key and with its mask (P2b), and the bulk restore leaves the tiles with pads now
to the usual build (P2a). SidecarSitesTest lists every reader and writer of the mask file."""
import os
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import blockworker  # noqa: E402
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import genground as gg  # noqa: E402
import revisit  # noqa: E402
import revisitpack  # noqa: E402
import roadsurf  # noqa: E402
import surface as surfacemod  # noqa: E402
from test_rule_k import _Cache, _ServerCase  # noqa: E402
import geodesy  # noqa: E402
import imagery  # noqa: E402
import inspect  # noqa: E402
import mapcells  # noqa: E402

RING = (np.array([40.0, 40.001, 40.001]), np.array([-77.0, -77.0, -77.001]))
RING2 = (np.array([40.0, 40.002, 40.002]), np.array([-77.0, -77.0, -77.002]))


class PadsDigestCanonicalTest(unittest.TestCase):
    def test_order_free(self):
        k = surfacemod.pads_key
        self.assertEqual(k([RING, RING2]), k([RING2, RING]), "a station published again moves to the end")
        self.assertEqual(k([RING]), k([(RING[0].astype(">f8"), RING[1].astype(">f8"))]), "byte order: one digest")
        self.assertNotEqual(k([RING, RING2]), k([RING]))
        self.assertNotEqual(k((blockworker.PADS_SHORT, [RING, RING2])), k([RING, RING2]))
        self.assertEqual(k((blockworker.PADS_SHORT, [RING, RING2])), k((blockworker.PADS_SHORT, [RING2, RING])))


class MaskFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=os.environ.get("BNGE_TEST_TMP"))

    def test_one_per_revision(self):
        n = surfacemod.road_mask_name
        self.assertEqual(n("/s/far_3_1_0_0.dds"), "/s/far_3_1_0_0_road.dds")
        self.assertEqual(n("/s/far_3_1_0_0_r2.dds"), "/s/far_3_1_0_0_r2_road.dds")
        self.assertNotEqual(n("far_1_x_r1.dds"), n("far_1_x_r2.dds"))

    def test_put(self):
        tex = os.path.join(self.dir, "far_1_x.dds")
        mp = surfacemod.road_mask_name(tex)
        self.assertEqual(surfacemod.put_road_mask(tex, np.full((8, 8), 255, np.uint8)), mp)
        self.assertTrue(os.path.exists(mp))
        self.assertIsNone(surfacemod.put_road_mask(tex, None))
        self.assertFalse(os.path.exists(mp), "no mask: the earlier one removed")
        self.assertIsNone(surfacemod.put_road_mask(tex, None), "none there: still none")
        self.assertEqual(surfacemod.put_road_mask(tex, b"M"), mp)
        with open(mp, "rb") as f:
            self.assertEqual(f.read(), b"M")


def _fake_mask(*a, pads=None, **k):
    """surface.road_mask with only the pads paved: a mask with pads, none without."""
    return np.full((16, 16), 255, np.uint8) if pads else None


@mock.patch.object(gg, "ON", False)
class ServerSidecarTest(_ServerCase):
    """make_tile / _retexture: the mask beside a texture is its render's or none, and the fartex entry keeps the
    same (P1)."""

    def setup(self, snaps):
        s, a = self.server()
        s.road_masks = True
        s.road_mask_px = lambda lvl: 16
        it = iter(snaps)
        s.tile_pads = lambda anchor, t, px: next(it)
        p = mock.patch.object(surfacemod, "road_mask", _fake_mask)
        p.start()
        self.addCleanup(p.stop)
        return s, a

    def entry(self, s, a, tile, pads):
        revisitpack.reset()
        hit = revisit.load(self.cache, "fartex", s.tex_key(a, tile, s.tile_tex_px(a, tile), s.far_snow(a, tile),
                                                           pads=pads))
        self.assertIsNotNone(hit)
        return hit[0]

    def test_rebuild_without_pads(self):
        tile = ff.tile_of("2_1_0")
        s, a = self.setup([[RING], [], [RING], []])
        info = s.make_tile(a, tile)
        mp = os.path.join(s.out_dir, surfacemod.road_mask_name(info.texture))
        self.assertTrue(os.path.exists(mp), "the pad's mask")
        self.assertIn("mask.dds", self.entry(s, a, tile, [RING]))
        info2 = s.make_tile(a, tile)            # (the same slot built again, its snapshot empty now)
        self.assertEqual(info2.texture, info.texture)
        self.assertFalse(os.path.exists(mp), "no pads, no mask: the earlier render's is not this texture's")
        self.assertNotIn("mask.dds", self.entry(s, a, tile, []), "an empty-pad entry keeps no mask")
        s.make_tile(a, tile)                    # (cache hits: each entry's own mask, or none)
        self.assertTrue(os.path.exists(mp))
        s.make_tile(a, tile)
        self.assertFalse(os.path.exists(mp), "a hit with no mask removes the one left")

    def test_retexture_has_its_own_mask(self):
        tile = ff.tile_of("2_1_0")
        s, a = self.setup([[RING], []])
        info = s.make_tile(a, tile)
        info2 = s._retexture(a, tile, info)
        self.assertNotEqual(info2.texture, info.texture)
        self.assertTrue(os.path.exists(os.path.join(s.out_dir, surfacemod.road_mask_name(info.texture))),
                        "the shown revision keeps its mask")
        self.assertFalse(os.path.exists(os.path.join(s.out_dir, surfacemod.road_mask_name(info2.texture))))
        self.assertNotIn("mask.dds", self.entry(s, a, tile, []))
        files = s.tile_files(s.tile_name(*s.far_ck(a.id, tile.key)), rev=info2.rev)
        self.assertIn(os.path.join(s.out_dir, surfacemod.road_mask_name(info2.texture)), files,
                      "a revision's mask goes with the tile's files")


@mock.patch.object(gg, "ON", False)
class PieceMemoKeyTest(_ServerCase):
    """A sibling piece takes the node's texture from the memo only under its own key (its snapshot), and its mask
    with it (P2b)."""

    def pieces(self):
        x0, y0, x1, y1 = ff.tile_of("2_1_0").bbox
        q = (x0, y0, x1, y0, x1, y1, x0, y1)
        return ff.Piece(2, 1, 0, 9, 3, 4, q, q), ff.Piece(2, 1, 0, 9, 3, 5, q, q)

    def run_two(self, snaps):
        s, a = self.server()
        s.road_masks = True
        s.road_mask_px = lambda lvl: 16
        it = iter(snaps)
        s.tile_pads = lambda anchor, t, px: next(it)
        renders = []
        real = s.render_tile
        s.render_tile = lambda *x, **k: renders.append(1) or real(*x, **k)
        pa, pb = self.pieces()
        self.assertNotEqual(pa.key, pb.key)
        with mock.patch.object(surfacemod, "road_mask", _fake_mask):
            s.make_tile(a, pa)
            self.assertIsNotNone(s.piece_parts[(a.id, pa.base.key)]["tex"])
            info = s.make_tile(a, pb)
        return s, info, len(renders)

    def test_other_snapshot_renders(self):
        s, info, n = self.run_two([[RING], []])
        self.assertEqual(n, 2, "a sibling with another snapshot does not take the memo's texture")
        self.assertFalse(os.path.exists(os.path.join(s.out_dir, surfacemod.road_mask_name(info.texture))))

    def test_same_snapshot_takes_texture_and_mask(self):
        s, info, n = self.run_two([[RING], [RING]])
        self.assertEqual(n, 1, "the memo's texture")
        self.assertTrue(os.path.exists(os.path.join(s.out_dir, surfacemod.road_mask_name(info.texture))),
                        "the memo's mask with it")


class WorkerSidecarTest(unittest.TestCase):
    """blockworker.far_tile: the hit places the entry's mask or removes the file there; a render's keeps record
    the mask _far_tile_ made (built.road_mask), never a file found there (P1)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=os.environ.get("BNGE_TEST_TMP"))
        self.tex = os.path.join(self.dir, "far_1_x.dds")
        self.mp = surfacemod.road_mask_name(self.tex)
        with open(self.mp, "wb") as f:
            f.write(b"STALE")
        p = mock.patch.object(blockworker, "_s", types.SimpleNamespace(cache_dir=self.dir, widths=None,
                                                                       surface=None, md=None))
        p.start()
        self.addCleanup(p.stop)

    def args(self):
        tile = types.SimpleNamespace(bbox=(0.0, 0.0, 512.0, 512.0), size=512.0, level=1, key="x", i=0, j=0)
        tex = {"path": self.tex, "px": 64, "mask": (self.mp, 16), "chain": ["usgs"], "tone": 1.0,
               "leaf_on": True, "season_mode": "auto", "pads": [], "keep_fin": 8}
        return (1, 40.0, -77.0, tile, 14, None, 13, False, ff.V131, tex)

    def test_hit_without_mask_removes_the_file(self):
        kept = []
        built = types.SimpleNamespace()
        with mock.patch.object(blockworker, "_far_tile_key", lambda *a: "k"), \
                mock.patch.object(revisit, "load", lambda *a: ({"tex.dds": b"T", "built.npz": b""},
                                                               {"tex_bytes": 1, "used": {}})), \
                mock.patch.object(blockworker, "_built_from", lambda *a: built), \
                mock.patch.object(blockworker, "_keep_fin", lambda k, b, tex, m, *a: kept.append(m)):
            blockworker.far_tile(*self.args())
        self.assertFalse(os.path.exists(self.mp), "the entry has no mask: none beside its texture")
        self.assertEqual(kept, [None])

    def test_render_keeps_what_it_made(self):
        stored, kept = [], []
        built = types.SimpleNamespace(road_mask=None)

        def far_tile_(*a):
            with open(self.tex, "wb") as f:
                f.write(b"T")
            return built, (1, {})
        with mock.patch.object(blockworker, "_far_tile_key", lambda *a: "k"), \
                mock.patch.object(revisit, "load", lambda *a: None), \
                mock.patch.object(revisit, "ON", True), \
                mock.patch.object(blockworker, "_far_tile", far_tile_), \
                mock.patch.object(blockworker, "_built_blob", lambda b: (b"", {})), \
                mock.patch.object(blockworker, "_where_enu", lambda *a, **k: None), \
                mock.patch.object(revisit, "store", lambda c, kind, k, blobs, *a, **kw: stored.append(blobs)), \
                mock.patch.object(blockworker, "_keep_fin", lambda k, b, tex, m, *a: kept.append(m)):
            blockworker.far_tile(*self.args())
        self.assertEqual(len(stored), 1)
        self.assertNotIn("mask.dds", stored[0], "a file left there is not this render's mask")
        self.assertEqual(kept, [None])

    def test_render_removes_an_earlier_mask(self):
        import imagery
        built = types.SimpleNamespace(grid=None)
        with mock.patch.object(blockworker, "_far_geometry", lambda *a: built), \
                mock.patch.object(blockworker, "_imagery",
                                  lambda tex: types.SimpleNamespace(quick_all=False, render=None)), \
                mock.patch.object(blockworker, "_paint_surface", lambda: None), \
                mock.patch.object(imagery, "render_far", mock.Mock(return_value=(np.zeros((64, 64, 3), np.uint8),
                                                                                 ()))), \
                mock.patch.object(surfacemod, "paint_square", lambda rgb, *a, **k: rgb), \
                mock.patch.object(surfacemod, "road_mask", _fake_mask), \
                mock.patch.object(gg, "ON", False), mock.patch.object(gg, "write_far_dds", lambda *a: 1):
            a = self.args()
            got = blockworker._far_tile_(*a, a[-1]["mask"])
        self.assertIsNotNone(got[1])
        self.assertFalse(os.path.exists(self.mp), "no pads, no mask: the earlier render's removed")
        self.assertIsNone(got[0].road_mask)


class SurfaceVerdictKeyTest(unittest.TestCase):
    """Both far texture keys hold the aerial road surface verdicts their paint uses (blockworker.far_surf_tags; the
    server's had none, P1b)."""

    def test_both_keys(self):
        anchor = types.SimpleNamespace(lat=40.0, lon=-77.0, zooms={k: 16 - k for k in range(9)})
        tile = ff.Tile(1, 0, 0)
        im = types.SimpleNamespace(chain=[types.SimpleNamespace(name="eox2016")], leaf_on=True, season_mode="off")
        s = types.SimpleNamespace(imagery=im, tone="auto", tex_modes=(), road_masks=True, mapdata=None,
                                  road_widths=None, surface=None, layout=types.SimpleNamespace(cells=64), veg=None,
                                  road_mask_px=lambda lvl: 512)
        tex = {"px": 256, "mask": ("m", 512), "chain": ["usgs"], "tone": 1.0, "leaf_on": True,
               "season_mode": "auto"}
        keys = []
        for tags in (("a",), ("b",)):
            with mock.patch.object(roadsurf, "square_tags", lambda *a, t=tags: t), \
                    mock.patch.object(roadsurf, "ON", True), \
                    mock.patch.object(blockworker, "_s", types.SimpleNamespace(
                        cache_dir="/nonexistent", md=None, sea=None, airports=None, widths=None, surface=None)):
                keys.append((earthd.Server.tex_key(s, anchor, tile, 256),
                             blockworker._far_tile_key(40.0, -77.0, tile, 14, None, 13, False, ff.V131, tex)))
        self.assertNotEqual(keys[0][0], keys[1][0], "the server's key")
        self.assertNotEqual(keys[0][1], keys[1][1], "the worker's key")


class RestorePadsTest(unittest.TestCase):
    """The bulk restore finds only no-pad renders (its spec carries no pads): the tiles with pads now go to the usual
    build, their slots released at once (P2a)."""

    def test_padded_tiles_left_out(self):
        tiles = [ff.Tile(0, 0, 0), ff.Tile(0, 1, 0), ff.Tile(0, 2, 0), ff.GTile(3, 1, 1, 4, (), 1.0)]
        snaps = {tiles[0].key: [RING], tiles[1].key: [], tiles[2].key: None}
        asked = []

        def tile_pads(anchor, t, px):
            asked.append(px)
            return snaps[t.key]
        s = types.SimpleNamespace(tile_tex_px=lambda anchor, t: 256, tile_pads=tile_pads, road_masks=False,
                                  far_ck=lambda aid, key: (aid, key), _restored=lambda *a: None)
        s.restore_padless = lambda anchor, ts: earthd.Server.restore_padless(s, anchor, ts)
        anchor = types.SimpleNamespace(id=7)
        sent, published = [], []
        loop = types.SimpleNamespace(call_soon_threadsafe=lambda fn, *a: published.append(a))
        with mock.patch.object(earthd.fast, "require_far_lease", lambda *a: None), \
                mock.patch.object(earthd.fast, "_ef", types.SimpleNamespace(
                    restore_batches=lambda srv, an, ts, *a: sent.append(list(ts)))):
            earthd.Server.restore_far(s, anchor, tiles, loop, {})
        self.assertEqual(sent, [tiles[1:]])
        self.assertEqual(published, [([(7, tiles[0].key)], {})], "its slot released: the usual build")
        self.assertEqual(asked[0], 32, "the widest square first (the first size whose tile_pads is not None decides)")


class _Roads:
    """A roads layer of one line (lon, lat points): its home cell is its first point's (roads._home_cells)."""

    def __init__(self, pts):
        self.lonlat = np.asarray(pts, np.float64)
        self.coord_off = np.array([0, len(pts)])
        self.ring_off = np.array([0, 1])
        self.part_off = np.array([0, 1])

    def __len__(self):
        return 1


class _Md:
    def __init__(self, feats, missing=False):
        self.feats, self.missing = feats, missing

    def has(self, key, layer):
        return not self.missing

    def versions(self):
        return {}

    def cell(self, key, layers=(), kind=None):
        return types.SimpleNamespace(layers={"roads": self.feats})


class VerdictHomeCellTest(unittest.TestCase):
    """Both far texture keys hold the verdicts of every road the painters read over the guttered square
    (blockworker.far_paint_square), also one whose verdict lies in a home cell cells away: a road keeps its whole line
    in each cell it crosses (Codex r276b P1)."""
    FAR = (-77.0, 40.2)         # (lon, lat: ~22 km north of the tile, far past the ring round its cells)

    def keys(self, digests, md):
        anchor = types.SimpleNamespace(lat=40.0, lon=-77.0, zooms={k: 16 - k for k in range(9)})
        tile = ff.Tile(1, 0, 0)
        im = types.SimpleNamespace(chain=[types.SimpleNamespace(name="eox2016")], leaf_on=True, season_mode="off")
        s = types.SimpleNamespace(imagery=im, tone="auto", tex_modes=(), road_masks=True, mapdata=None,
                                  road_widths=None, surface=types.SimpleNamespace(md=md),
                                  layout=types.SimpleNamespace(cells=64), veg=None, road_mask_px=lambda lvl: 512)
        tex = {"px": 256, "mask": ("m", 512), "chain": ["usgs"], "tone": 1.0, "leaf_on": True,
               "season_mode": "auto"}
        with mock.patch.object(roadsurf, "ON", True), \
                mock.patch.object(roadsurf, "digest", lambda c: digests.get(str(c), "")), \
                mock.patch.object(blockworker, "_s", types.SimpleNamespace(
                    cache_dir="/nonexistent", md=md, sea=None, airports=None, widths=None, surface=None)):
            return (earthd.Server.tex_key(s, anchor, tile, 256),
                    blockworker._far_tile_key(40.0, -77.0, tile, 14, None, 13, False, ff.V131, tex))

    def test_far_home_cell(self):
        md = _Md(_Roads([self.FAR, (-77.0, 40.0)]))
        far = str(mapcells.cell_of(self.FAR[1], self.FAR[0]))
        a, b, none = self.keys({far: "a"}, md), self.keys({far: "b"}, md), self.keys({}, md)
        self.assertNotEqual(a[0], b[0], "the server's key: the road's verdict changed")
        self.assertNotEqual(a[1], b[1], "the worker's key")
        self.assertNotEqual(a[0], none[0])
        self.assertNotEqual(a[1], none[1])

    def test_cell_not_cached(self):
        roads = _Roads([self.FAR, (-77.0, 40.0)])
        here, missing = self.keys({}, _Md(roads)), self.keys({}, _Md(roads, missing=True))
        self.assertNotEqual(here[0], missing[0], "painted without a cell: never served a kept entry")
        self.assertNotEqual(here[1], missing[1])

    def test_the_painters_square(self):
        tile = ff.Tile(1, 0, 0)
        x0, y0, _, _ = tile.bbox
        sq = imagery.gutter_square(x0, y0, tile.size, 256)
        self.assertEqual(blockworker.far_paint_square(tile, 256), sq)
        got = []
        with mock.patch.object(roadsurf, "ON", True), \
                mock.patch.object(roadsurf, "square_tags", lambda la, lo, md: got.append((la, lo)) or ()):
            blockworker.far_surf_tags(40.0, -77.0, tile, 256, 512)
        want = surfacemod._square_pts(geodesy.EnuFrame(40.0, -77.0), *sq)
        np.testing.assert_array_equal(got[0][0], want[0])
        np.testing.assert_array_equal(got[0][1], want[1])
        for fn in (earthd.Server.tile_pads, earthd.Server.road_faces, earthd.Server.write_road_mask,
                   earthd.Server.snow_masks, blockworker._far_tile_):
            src = inspect.getsource(fn)
            self.assertIn("far_paint_square(", src, fn.__name__)
            self.assertNotIn("gutter_square(", src, fn.__name__)


class RestoreWidestGutterTest(unittest.TestCase):
    """The bulk restore may publish a coarser kept size whose gutter reaches farther (256 px of a 256 m tile:
    ~8.5 m, 1024 px: ~2 m): the pads are looked for over the widest square whose texels draw them (Codex r276b
    P2)."""

    def test_pad_in_the_coarse_gutter(self):
        tile = ff.Tile(0, 0, 0)

        def tile_pads(anchor, t, px):
            return None if px < 256 else [RING] if px == 256 else []     # (finer: the pad outside their gutter)
        s = types.SimpleNamespace(tile_tex_px=lambda anchor, t: 512, tile_pads=tile_pads, road_masks=False,
                                  far_ck=lambda aid, key: (aid, key))
        keep, padded = earthd.Server.restore_padless(s, types.SimpleNamespace(id=7), [tile])
        self.assertEqual((keep, padded), ([], [(7, tile.key)]))


class RestoreMaskOrphanTest(unittest.TestCase):
    """A retexture that wrote its next revision's road mask and then failed (its cliff shape write) leaves that mask
    unpublished at the revision a later restore is given: the restore removes it before its photo goes in, so the
    photo stands with the entry's own mask or none; one it cannot remove goes to the usual build (Codex r276b P2)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=os.environ.get("BNGE_TEST_TMP"))
        self.tile = ff.Tile(0, 0, 0)
        ck = (7, self.tile.key)
        self.s = types.SimpleNamespace(
            tile_tex_px=lambda anchor, t: 256, tile_pads=lambda anchor, t, px: None, road_masks=True,
            out_dir=self.dir, far_ck=lambda aid, key: (aid, key), tex_rev={ck: 2}, _restored=lambda *a: None,
            texture_name=lambda aid, key, rev: f"far_{aid}_{key}" + (f"_r{rev}" if rev else "") + ".dds")
        self.s.restore_padless = lambda anchor, ts: earthd.Server.restore_padless(self.s, anchor, ts)
        self.published_mask = surfacemod.road_mask_name(os.path.join(self.dir, self.s.texture_name(*ck, 1)))
        # the retexture: rev 2's mask written (finish_tile_texture), then its cliff shape write failed
        surfacemod.put_road_mask(os.path.join(self.dir, self.s.texture_name(*ck, 1)), np.full((8, 8), 255, np.uint8))
        self.orphan = surfacemod.put_road_mask(os.path.join(self.dir, self.s.texture_name(*ck, 2)),
                                               np.full((8, 8), 255, np.uint8))

    def restore(self):
        seen, sent, published = [], [], []
        loop = types.SimpleNamespace(call_soon_threadsafe=lambda fn, *a: published.append(a))

        def batches(srv, an, ts, *a):
            sent.append(list(ts))
            seen.append(os.path.exists(self.orphan))
        with mock.patch.object(earthd.fast, "require_far_lease", lambda *a: None), \
                mock.patch.object(earthd.fast, "_ef", types.SimpleNamespace(restore_batches=batches)):
            earthd.Server.restore_far(self.s, types.SimpleNamespace(id=7), [self.tile], loop, {})
        return seen, sent, published

    def test_retexture_fails_after_mask_write(self):
        seen, sent, published = self.restore()
        self.assertEqual(seen, [False], "the failed render's mask gone before the native restore writes")
        self.assertEqual(sent, [[self.tile]])
        self.assertTrue(os.path.exists(self.published_mask), "the published revision's own mask is not touched")

    def test_not_removed_goes_to_the_build(self):
        def refuse(path, mask):
            raise PermissionError("locked")
        with mock.patch.object(surfacemod, "put_road_mask", refuse):
            seen, sent, published = self.restore()
        self.assertEqual(sent, [[]])
        self.assertEqual(published, [([(7, self.tile.key)], {})])


class CacheSideMaskTest(_Cache):
    """A kept item with no road mask leaves none beside it in the cache (the bulk restore places the side files it
    finds: revisit.locate; Codex r276b P2)."""

    def test_store_without_mask_removes_one(self):
        tex, mask = os.path.join(self.root, "t.dds"), os.path.join(self.root, "m.dds")
        for p in (tex, mask):
            with open(p, "wb") as f:
                f.write(b"DDS " + bytes(124))
        revisit.store(self.cache, "fartex", "k", {"tex.dds": revisit.Side(tex), "mask.dds": revisit.Side(mask)}, {})
        revisitpack.reset()
        self.assertIn("mask.dds", revisit.locate(self.cache, "fartex", "k")[1])
        revisit.store(self.cache, "fartex", "k", {"tex.dds": revisit.Side(tex)}, {})
        revisitpack.reset()
        self.assertNotIn("mask.dds", revisit.locate(self.cache, "fartex", "k")[1])


class SidecarSitesTest(unittest.TestCase):
    """Every reader and writer of a far texture's road mask file, by file and function. A new one is added here
    with a reason: it must go through surface.put_road_mask (writers) or take the path a render or kept entry
    reported (keeps), never a check of the file."""
    SITES = {
        # (writers: put_road_mask alone)
        ("server/surface.py", "road_mask_name"): "the name, one per texture revision",
        ("server/surface.py", "put_road_mask"): "the one writer: write, place or remove",
        ("server/earthd.py", "write_road_mask"): "a render here: put_road_mask",
        ("server/earthd.py", "_make_tile"): "fartex hit: put_road_mask(entry's or None); worker job's mask path",
        ("server/earthd.py", "_retexture"): "the worker job's mask path (the worker writes it)",
        ("server/earthd.py", "restore_padless"): "bulk restore: put_road_mask(None) at the revision restored to",
        ("server/revisit.py", "_write_sides"): "a kept item with no mask: its cache side file removed",
        ("server/earthd.py", "tile_files"): "deletes: every revision's mask",
        ("server/earthd.py", "keep_texture"): "keeps the mask the render reported (mask=)",
        ("server/blockworker.py", "far_tile"): "hit: put_road_mask; keeps built.road_mask",
        ("server/blockworker.py", "_far_tile_"): "a render in the worker: put_road_mask",
        ("server/blockworker.py", "_keep_fin"): "keeps the mask far_tile reported",
        ("server/farrestore.py", "keep"): "(docstring: the sides it is handed)",
        ("server/revisit.py", "SIDE_NAMES"): "(the side's name)",
        ("native/earthfast/src/host/restore_tiles.rs", "prepare"): "spec: road_mask_name (the worker key's)",
        ("native/earthfast/src/host/restore_tiles.rs", "write"): "restore: places the entry's mask side if any",
        ("mod/beamng_earth/lua/ge/extensions/beamngEarth/satmat.lua", "maskOf"): "the mod: maskOf, by existence",
    }
    PAT = re.compile(r"road_mask_name|put_road_mask|mask\.dds|_road\.dds|_road%\.dds|\"_road\"|'_road'|road_mask\b")
    DEF = {".py": re.compile(r"^(?:    )?(?:def|class)\s+(\w+)|^(\w+)\s*="),     # (module and method level)
           ".rs": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?fn\s+(\w+)"),
           ".lua": re.compile(r"^\s*(?:local\s+)?function\s+(?:\w+[.:])?(\w+)")}

    def scan(self):
        root = os.path.abspath(os.path.join(HERE, "..", ".."))
        found = {}
        for d, exts in (("server", (".py",)), ("native/earthfast/src", (".rs",)), ("mod/beamng_earth", (".lua",))):
            for dp, _dn, fns in os.walk(os.path.join(root, d)):
                if "tests" in dp.split(os.sep):
                    continue
                for fn in fns:
                    ext = os.path.splitext(fn)[1]
                    if ext not in exts:
                        continue
                    path = os.path.join(dp, fn)
                    rel = os.path.relpath(path, root)
                    where = None
                    with open(path, encoding="utf-8", errors="replace") as f:
                        for line in f:
                            m = self.DEF[ext].match(line)
                            if m:
                                where = m.group(1) or (m.group(2) if m.lastindex and m.lastindex > 1 else None)
                            if self.PAT.search(line.split("#")[0] if ext == ".py" else line) and \
                                    not line.lstrip().startswith(("--", "//")):
                                found.setdefault((rel, where), []).append(line.strip())
        return found

    def test_every_site_known(self):
        found = self.scan()
        sidecar = {k: v for k, v in found.items()
                   if any(t in "".join(v) for t in ("road_mask_name", "put_road_mask", "mask.dds", "_road.dds",
                                                    "_road%.dds", "_road\""))}
        unknown = sorted(set(sidecar) - set(self.SITES))
        self.assertEqual(unknown, [], "a new reader or writer of the road mask file: through put_road_mask, "
                                      "then listed here")
        self.assertEqual(sorted(set(self.SITES) - set(sidecar)), [], "a listed site gone: the list is exact")

    def test_no_keep_by_existence(self):
        for rel in ("server/earthd.py", "server/blockworker.py"):
            with open(os.path.join(HERE, "..", "..", rel), encoding="utf-8") as f:
                src = f.read()
            for m in re.finditer(r"os\.path\.exists\(([^)]*)\)", src):
                self.assertNotIn("mask", m.group(1), f"{rel}: a keep by the file's existence: {m.group(0)}")


if __name__ == "__main__":
    unittest.main()
