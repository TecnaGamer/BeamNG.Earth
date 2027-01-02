"""A block's finished base photo kept in the revisit cache (Server.base_revisit_key / _base_keep / _base_revisited): a
place loaded again in a fresh server takes the photo and the game's packed copy from there instead of painting it
again (its roofs' mask alone was 12.7 s on Windows, up to 47 s on a Steam Deck, the first block of a warm level load;
game perf report 2026-11-12). Kept only when final; a photo still to come or stale is painted again."""
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import earthd  # noqa: E402
import genground  # noqa: E402
import revisit  # noqa: E402
import revisitpack  # noqa: E402
import terraincache  # noqa: E402


def fake_server(tmp, px=64):
    S = earthd.Server
    srv = SimpleNamespace(
        imagery=SimpleNamespace(chain=[SimpleNamespace(name="naip")], leaf_on=True, season_mode="auto"),
        layout=SimpleNamespace(block=512), base_px=px, tone=None, tex_modes=(None, None), buildings=True,
        mapdata=None, road_widths=None, surface=None, cache_dir=os.path.join(tmp, "cache"),
        user_dir=os.path.join(tmp, "user"), vfs_dir="/temp/beamngEarth/s1",
        out_dir=os.path.join(tmp, "user", "temp", "beamngEarth", "s1"), base_pending={}, base_stale=set(),
        base_lock=threading.Lock(), recent_full=[],
        hm_stem=lambda key: "hm_%d_%g_%g" % key,
        _photo_data_cached=lambda anchor, x0, y0, size: True, base_ready=lambda anchor, cx, cy: True)
    for name in ("base_revisit_key", "_base_pack_path", "_base_revisited", "_base_keep", "base_name", "_base_kept"):
        setattr(srv, name, getattr(S, name).__get__(srv))
    os.makedirs(srv.out_dir)
    return srv


def painted(srv, anchor, cx, cy, rgb):
    """What write_base leaves: the photo file and its packed copy in the game's cache folder."""
    name = srv.base_name((anchor.id, cx, cy))
    with open(os.path.join(srv.out_dir, name), "wb") as f:
        terraincache.write_photo(f, rgb)
    os.makedirs(terraincache.cache_dir(srv.user_dir), exist_ok=True)
    with open(srv._base_pack_path(name), "wb") as f:
        f.write(b"DDS packed")
    return name


class BasePhotoRevisitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(revisitpack.reset)
        self.on = revisit.ON
        revisit.ON = True
        self.addCleanup(setattr, revisit, "ON", self.on)

    def test_rim_lines_follow_the_terrain_axes_without_changing_pixels(self):
        rgb = np.zeros((2048, 2048, 3), np.uint8)
        rgb[:, :, 0] = np.arange(2048, dtype=np.uint8)
        rgb[:, :, 1] = np.arange(2048, dtype=np.uint8)[:, None]
        rgb[0, :, 2] = 200
        for png in (False, True):
            with self.subTest(png=png), mock.patch.object(terraincache, "PHOTO_PNG", png):
                original = terraincache.stored_photo(rgb)
                out = io.BytesIO()
                terraincache.write_photo(out, rgb)
                data = out.getvalue()
                at = 41 if png else 24 if original[6:10] == b"JFIF" else 6
                self.assertEqual(data[at:at + 8], b"BNERIM01")
                self.assertEqual(data[at + 8:at + 8 + 12288], rgb[-1, 1::2].tobytes() + rgb[0, 1::2].tobytes()
                                 + rgb[-2::-2, 0].tobytes() + rgb[-2::-2, -1].tobytes())
                with Image.open(out) as got, Image.open(io.BytesIO(original)) as before:
                    self.assertEqual(got.tobytes(), before.tobytes())

    @mock.patch.object(terraincache, "PHOTO_EXT", ".jpg")
    @mock.patch.object(terraincache, "PHOTO_PNG", False)
    def test_adaptive_revisit_replays_pre_jpeg_decisions_on_current_materials(self):
        import surface
        srv = fake_server(self.tmp.name, 128)
        srv.layout.block = 63   # exercise padding at the end of each bit plane
        a = SimpleNamespace(id=1, lat=39.28, lon=-76.59, zooms=[17])
        rgb = np.random.default_rng(22).integers(135, 215, (128, 128, 3), dtype=np.uint8)
        name = painted(srv, a, 0., 384., rgb)
        with mock.patch.object(earthd.staging, "ADAPTIVE", False):
            old = srv.base_revisit_key(a, 0., 384.)
        srv._base_kept(a, 0., 384., ())
        photo = []
        with mock.patch.object(earthd.staging, "ADAPTIVE", True):
            bk = srv.base_revisit_key(a, 0., 384.)
            self.assertNotEqual(old, bk)
            srv._base_keep(a, 0., 384., bk, name, (revisit.Build(),), rgb=rgb)
            self.assertIsNone(revisit.load(srv.cache_dir, "basephoto", old))
            self.assertIsNotNone(srv._base_revisited(a, 0., 384., bk, photo, rev=1))
        restored = photo[0]
        self.assertEqual(len(restored.classes), 2 * ((63 * 63 + 7) // 8))
        # A different road layout on a return visit must keep its asphalt, holes
        # and native dirt, even if the previous block had a lawn there.
        lay = np.resize(np.array([surface.LAWN, surface.SNOW, surface.DIRT, surface.LOOSE,
                                  surface.ASPHALT, 255], np.uint8), (63, 63))
        def apply(source, missing=False):
            local = np.arange(256, dtype=np.uint8)
            if missing:
                local[surface.DIRT] = 255
            grid = lay.copy()
            return surface._photo_changes(grid, local, source), grid.tobytes()
        self.assertNotEqual(apply(rgb), apply(restored.rgb))
        for missing in (True, False):
            self.assertEqual(apply(rgb, missing), apply(restored, missing))
        truncated = surface.ClassifiedPhoto(restored.rgb, restored.classes[:-1])
        self.assertEqual(apply(truncated), apply(restored.rgb))
        with mock.patch.object(earthd.staging, "ADAPTIVE", False):
            legacy = []
            self.assertIsNotNone(srv._base_revisited(a, 0., 384., bk, legacy, rev=2))
            np.testing.assert_array_equal(legacy[0], restored.rgb)

    @mock.patch.object(earthd.staging, "ADAPTIVE", True)
    @mock.patch.object(terraincache, "PHOTO_EXT", ".jpg")
    @mock.patch.object(terraincache, "PHOTO_PNG", False)
    @mock.patch.object(earthd.staging, "REUSE", True)
    def test_verified_pack_reuse_never_touches_the_shown_source(self):
        from pathlib import Path
        srv = fake_server(self.tmp.name, 1024)
        a = SimpleNamespace(id=1, lat=39.28, lon=-76.59, zooms=[17])
        rgb = np.zeros((1024, 1024, 3), np.uint8)
        name = painted(srv, a, 0., 384., rgb)
        data = bytearray(terraincache._bc7_bytes(1024))
        data[:4], data[84:88] = b"DDS ", b"DX10"
        pack = Path(srv._base_pack_path(name))
        pack.write_bytes(data)
        Path(srv.cache_dir).mkdir(exist_ok=True)
        bk = srv.base_revisit_key(a, 0., 384.)
        srv._base_kept(a, 0., 384., ())
        srv._base_keep(a, 0., 384., bk, name, (revisit.Build(),), rgb=rgb)
        blobs, _ = revisit.load(srv.cache_dir, "basephoto", bk)
        side = Path(blobs["base.dds"].path)
        self.assertNotIn("base.bc7x16", blobs)
        self.assertIn("dds.sha256", blobs)
        shown = Path(srv.out_dir, name)
        old = shown.stat().st_mtime_ns
        source = Path(blobs["photo"].path)
        self.assertIn("photo.sha256", blobs)
        self.assertTrue(shown.samefile(source))
        for rev in (1, 2):
            with contextlib.ExitStack() as cm:
                if rev == 2:
                    cm.enter_context(mock.patch.object(os, "link", side_effect=OSError("different drive")))
                got = srv._base_revisited(a, 0., 384., bk, [], rev=rev)
            target = Path(srv._base_pack_path(got))
            self.assertEqual(target.read_bytes(), data)
            self.assertLess(Path(srv.out_dir, got).stat().st_mtime_ns, target.stat().st_mtime_ns)
            restored = Path(srv.out_dir, got)
            self.assertEqual(restored.read_bytes(), shown.read_bytes())
            if rev == 2:
                self.assertFalse(target.samefile(side))
                self.assertFalse(restored.samefile(source))
            else:
                self.assertTrue(restored.samefile(source))
                self.assertTrue(target.samefile(side))
        revisit.locate(srv.cache_dir, "basephoto", bk)
        self.assertEqual(shown.stat().st_mtime_ns, old)
        # Coarse clocks and clock skew must not change an earlier session's inode.
        future = time.time_ns() + 60_000_000_000
        os.utime(source, ns=(future, future))
        future = source.stat().st_mtime_ns
        later = srv._base_revisited(a, 0., 384., bk, [], rev=4)
        private = Path(srv.out_dir, later)
        self.assertFalse(private.samefile(source))
        self.assertLess(private.stat().st_mtime_ns, Path(srv._base_pack_path(later)).stat().st_mtime_ns)
        self.assertEqual(source.stat().st_mtime_ns, future)
        original = source.read_bytes()
        source.write_bytes(original + b"altered but still decodes")
        self.assertIsNone(srv._base_revisited(a, 0., 384., bk, [], rev=5))
        self.assertFalse(Path(srv.out_dir, srv.base_name((a.id, 0., 384.), 5)).exists())
        source.write_bytes(original)
        data[-1] = 1
        side.write_bytes(data)
        self.assertIsNone(srv._base_revisited(a, 0., 384., bk, [], rev=3))

    def test_compact_pack_restores_the_exact_dds_after_opt_out(self):
        from pathlib import Path
        srv = fake_server(self.tmp.name, 1024)
        a = SimpleNamespace(id=1, lat=39.28, lon=-76.59, zooms=[17])
        name = painted(srv, a, 0.0, 384.0, np.zeros((1024, 1024, 3), np.uint8))
        data = bytearray(terraincache._bc7_bytes(1024))
        data[:4], data[84:88] = b"DDS ", b"DX10"
        data[148:] = bytes(range(16)) * ((len(data) - 148) // 16)
        Path(srv._base_pack_path(name)).write_bytes(data)
        bk = srv.base_revisit_key(a, 0.0, 384.0)
        srv._base_kept(a, 0.0, 384.0, ())
        with mock.patch.object(terraincache, "COMPACT_OUTPUT", True):
            srv._base_keep(a, 0.0, 384.0, bk, name, (revisit.Build(),))
        blobs, _ = revisit.load(srv.cache_dir, "basephoto", bk)
        self.assertNotIn("base.dds", blobs)
        with self.assertRaises(ValueError):
            terraincache.unpack_base(blobs["base.bc7x16"][:-1], 1024)
        with mock.patch.object(terraincache, "COMPACT_OUTPUT", False):
            got = srv._base_revisited(a, 0.0, 384.0, bk, [], rev=1)
        self.assertEqual(Path(srv._base_pack_path(got)).read_bytes(), data)

    def test_kept_and_taken_in_a_new_session(self):
        srv = fake_server(self.tmp.name, 1024)
        a1 = SimpleNamespace(id=1, lat=39.28, lon=-76.59, zooms=[17])
        rgb = np.zeros((1024, 1024, 3), np.uint8)
        rgb[:, :32] = (40, 160, 40)
        name = painted(srv, a1, 0.0, 384.0, rgb)
        bk = srv.base_revisit_key(a1, 0.0, 384.0)
        srv._base_kept(a1, 0.0, 384.0, ())
        srv._base_keep(a1, 0.0, 384.0, bk, name, (revisit.Build(),))
        with mock.patch.object(earthd, "BASE_PHOTO_VERSION", 5):
            older = srv.base_revisit_key(a1, 0.0, 384.0)
            self.assertIsNone(revisit.load(srv.cache_dir, "basephoto", older))
        # a fresh server process: another session folder, the same place as anchor 3
        srv2 = fake_server(os.path.join(self.tmp.name, "2"), 1024)
        srv2.cache_dir = srv.cache_dir
        a3 = SimpleNamespace(id=3, lat=39.28, lon=-76.59, zooms=[17])
        self.assertEqual(srv2.base_revisit_key(a3, 0.0, 384.0), bk)
        photo = []
        got = srv2._base_revisited(a3, 0.0, 384.0, bk, photo)
        self.assertEqual(got, srv2.base_name((3, 0.0, 384.0)))
        with open(os.path.join(srv2.out_dir, got), "rb") as f:
            self.assertIn(b"BNERIM01", f.read(64))
        with open(srv2._base_pack_path(got), "rb") as f:
            self.assertEqual(f.read(), b"DDS packed")
        self.assertEqual(photo[0].shape, (1024, 1024, 3))
        self.assertLess(abs(int(photo[0][10, 10, 1]) - 160), 8)        # (the JPEG's own: near enough)
        self.assertEqual(len(srv2.recent_full), 1)
        self.assertNotIn((3, 0.0, 384.0), srv2.base_stale)
        # another block, another place, another photo size: not the same item
        self.assertNotEqual(srv2.base_revisit_key(a3, 512.0, 384.0), bk)
        self.assertNotEqual(srv2.base_revisit_key(SimpleNamespace(id=3, lat=39.29, lon=-76.59, zooms=[17]), 0.0,
                                                  384.0), bk)
        srv2.base_px = 128
        self.assertNotEqual(srv2.base_revisit_key(a3, 0.0, 384.0), bk)

    def test_the_photo_on_screen_never_gets_a_new_file_time(self):
        """A load of the same place touches the kept photo (its age in the cache). Hard-linked with the session's, that
        photo became newer than its packed copy while on screen, and the game packed it again on its main thread: 7.9 s,
        "because cache outdated" (2026-12-15). With links (Linux, Windows on one drive) and without (another drive)."""
        def no_link(*_a, **_k):
            raise OSError("no hard links here")
        for i, links in enumerate((True, False)):
            with self.subTest(links=links), contextlib.ExitStack() as cm:
                if not links:
                    cm.enter_context(mock.patch.object(os, "link", no_link))
                srv = fake_server(os.path.join(self.tmp.name, f"links{i}"), 64)
                a1, a3 = (SimpleNamespace(id=n, lat=39.28, lon=-76.59, zooms=[17]) for n in (1, 3))
                rgb = np.full((64, 64, 3), 90, np.uint8)
                then = time.time() - 600

                def dated(name, t):             # (the photo, then its packed copy: the order they are written in)
                    photo, pack = os.path.join(srv.out_dir, name), srv._base_pack_path(name)
                    os.utime(photo, (t, t))
                    os.utime(pack, (t + 1, t + 1))
                    return photo, pack, os.stat(photo).st_mtime_ns

                def shown_ok(shown):
                    for photo, pack, t in shown:
                        self.assertEqual(os.stat(photo).st_mtime_ns, t, "the photo on screen got a new file time")
                        self.assertLess(os.stat(photo).st_mtime, os.stat(pack).st_mtime)
                # painted, shown and kept; then the place again under another anchor: loaded while the first is shown
                first = painted(srv, a1, 0.0, 384.0, rgb)
                bk = srv.base_revisit_key(a1, 0.0, 384.0)
                srv._base_kept(a1, 0.0, 384.0, ())
                shown = [dated(first, then)]
                srv._base_keep(a1, 0.0, 384.0, bk, first, (revisit.Build(),))
                got = srv._base_revisited(a3, 0.0, 384.0, bk, [])
                self.assertIsNotNone(got)
                shown_ok(shown)
                # ... and the one taken from the cache is on screen itself when the place is loaded once more
                shown.append(dated(got, then + 60))
                self.assertIsNotNone(srv._base_revisited(a1, 0.0, 384.0, bk, [], 1))
                shown_ok(shown)
                with open(shown[0][0], "rb") as a, open(shown[1][0], "rb") as b:
                    self.assertEqual(a.read(), b.read(), "the same photo")

    @mock.patch.object(earthd.genground, "ON", True)
    def test_slope_spacing_invalidates_both_photos(self):
        srv = fake_server(self.tmp.name)
        anchor = SimpleNamespace(id=1, lat=40.0, lon=-75.0, zooms=[17])
        name = painted(srv, anchor, 0, 0, np.zeros((64, 64, 3), np.uint8))
        key = srv.base_revisit_key(anchor, 0, 0)
        far = earthd.genground.far_key(None, False)
        srv._base_keep(anchor, 0, 0, key, name, (revisit.Build(),))
        self.assertIsNotNone(revisit.load(srv.cache_dir, "basephoto", key))
        with mock.patch.object(earthd.rockfacemod, "COLOUR_STEP_M", 16.0):
            other = srv.base_revisit_key(anchor, 0, 0)
            self.assertNotEqual(other, key)
            self.assertIsNone(srv._base_revisited(anchor, 0, 0, other, []))
            self.assertNotEqual(far, earthd.genground.far_key(None, False))

    def test_changing_the_season_date_does_not_reuse_a_painted_block(self):
        srv = fake_server(self.tmp.name)
        anchor = SimpleNamespace(id=1, lat=40.0, lon=-75.0, zooms=[17])
        srv.imagery.season_mode = "10-27"
        name = painted(srv, anchor, 0, 0, np.zeros((64, 64, 3), np.uint8))
        key = srv.base_revisit_key(anchor, 0, 0)
        srv._base_keep(anchor, 0, 0, key, name, (revisit.Build(),))
        self.assertIsNotNone(revisit.load(srv.cache_dir, "basephoto", key))
        for mode in ("10-28", "07-01", "auto"):
            srv.imagery.season_mode = mode
            other = srv.base_revisit_key(anchor, 0, 0)
            self.assertNotEqual(other, key)
            self.assertIsNone(srv._base_revisited(anchor, 0, 0, other, []))

    def test_road_tint_cannot_reuse_an_original_photo(self):
        import roadappearance

        srv = fake_server(self.tmp.name)
        anchor = SimpleNamespace(id=1, lat=39.28, lon=-76.59, zooms=[17])
        name = painted(srv, anchor, 0.0, 0.0, np.full((64, 64, 3), 100, np.uint8))
        with mock.patch.object(earthd.roadsmod, "ROADS_IN_GROUND", True), mock.patch.dict(os.environ):
            os.environ.pop(roadappearance.ENV, None)
            stock = srv.base_revisit_key(anchor, 0.0, 0.0)
            self.assertIsNotNone(stock)
            srv._base_keep(anchor, 0.0, 0.0, stock, name, (revisit.Build(),))
            self.assertTrue(revisit.has(srv.cache_dir, "basephoto", stock))
            os.environ[roadappearance.ENV] = "303030:100.0"
            tinted = srv.base_revisit_key(anchor, 0.0, 0.0)
            self.assertIsNotNone(tinted)
            self.assertNotEqual(stock, tinted)
            self.assertFalse(revisit.has(srv.cache_dir, "basephoto", tinted))

    def test_not_kept_unless_final(self):
        srv = fake_server(self.tmp.name)
        a1 = SimpleNamespace(id=1, lat=40.0, lon=-75.0, zooms=[17])
        name = painted(srv, a1, 0.0, 0.0, np.zeros((64, 64, 3), np.uint8))
        bk = srv.base_revisit_key(a1, 0.0, 0.0)
        srv.base_pending[(1, 0.0, 0.0)] = frozenset({"naip"})       # (a lazy source still to come)
        srv._base_keep(a1, 0.0, 0.0, bk, name, (revisit.Build(),))
        self.assertIsNone(revisit.load(srv.cache_dir, "basephoto", bk))
        srv.base_pending.clear()
        with revisit.scope() as f0:
            revisit.fault()                                         # (something it read failed meanwhile)
        srv._base_keep(a1, 0.0, 0.0, bk, name, (f0,))
        self.assertIsNone(revisit.load(srv.cache_dir, "basephoto", bk))
        srv._photo_data_cached = lambda *a: False                   # (a map cell under it not on disk)
        srv._base_keep(a1, 0.0, 0.0, bk, name, (revisit.Build(),))
        self.assertIsNone(revisit.load(srv.cache_dir, "basephoto", bk))
        self.assertIsNone(srv._base_revisited(a1, 0.0, 0.0, bk, []))

    def test_a_block_built_again_takes_its_kept_photo(self):
        """Daytona laps with the generated ground (2026-11-19): a fast player's block built again (evicted, then asked
        for once more) skipped its photo, went with a stand-in and had it painted again every lap. base_kept says the
        final one is kept (nothing read), _base_from_revisit takes it (a block in use: under a new rev name), and
        make_heightmap takes that path instead of skipping it."""
        srv = fake_server(self.tmp.name)
        srv.near_visual = "detail"
        a1 = SimpleNamespace(id=1, lat=29.18, lon=-81.07, zooms=[17])
        S = earthd.Server
        self.assertFalse(S.base_kept(srv, a1, 768.0, -128.0))
        name = painted(srv, a1, 768.0, -128.0, np.full((64, 64, 3), 90, np.uint8))
        bk = srv.base_revisit_key(a1, 768.0, -128.0)
        srv._base_kept(a1, 768.0, -128.0, ())
        srv._base_keep(a1, 768.0, -128.0, bk, name, (revisit.Build(),))
        self.assertTrue(S.base_kept(srv, a1, 768.0, -128.0))
        self.assertFalse(S.base_kept(srv, a1, 896.0, -128.0))
        srv.near_visual = "terrain"
        self.assertFalse(S.base_kept(srv, a1, 768.0, -128.0))
        srv.near_visual = "detail"
        # (evicted: its files gone) then built again in use: under the refresh's own rev name, the current version's
        os.remove(os.path.join(srv.out_dir, name))
        srv.base_stale.add((1, 768.0, -128.0))
        photo = []
        got, k = S._base_from_revisit(srv, a1, 768.0, -128.0, photo, 7, False)
        self.assertEqual((got, k), (srv.base_name((1, 768.0, -128.0), 7), bk))
        self.assertTrue(os.path.exists(os.path.join(srv.out_dir, got)))
        self.assertEqual(photo[0].shape, (64, 64, 3))
        self.assertNotIn((1, 768.0, -128.0), srv.base_stale)        # (final: nothing to paint again)
        self.assertEqual(srv.base_pending[(1, 768.0, -128.0)], frozenset())

    def test_a_pad_that_comes_while_the_photo_is_read_paints_it_again(self):
        """The Codex review, round 2: the pads are in the photo's key; one that came while the kept photo was read
        (pads_stale's mark cleared by _base_revisited) leaves the block stale, painted again by base_refresh."""
        srv = fake_server(self.tmp.name)
        srv.near_visual = "detail"
        frame = SimpleNamespace(enu_to_geodetic=lambda e, n, u: (np.asarray(n) * 1e-5 + 29.18,
                                                                 np.asarray(e) * 1e-5 - 81.07, u))
        a1 = SimpleNamespace(id=1, lat=29.18, lon=-81.07, zooms=[17], frame=frame)
        digests = iter([b"a", b"a", b"b"])
        srv.surface = SimpleNamespace(pad_digest=lambda *box: next(digests, b"b"))
        name = painted(srv, a1, 0.0, 0.0, np.full((64, 64, 3), 90, np.uint8))
        bk = srv.base_revisit_key(a1, 0.0, 0.0)                       # (painted with pads "a")
        srv._base_kept(a1, 0.0, 0.0, ())
        srv._base_keep(a1, 0.0, 0.0, bk, name, (revisit.Build(),))
        os.remove(os.path.join(srv.out_dir, name))
        got, k = earthd.Server._base_from_revisit(srv, a1, 0.0, 0.0, [])   # (read under "a", "b" after)
        self.assertEqual(k, bk)
        self.assertIsNotNone(got)
        self.assertIn((1, 0.0, 0.0), srv.base_stale)
        self.assertNotEqual(srv.base_revisit_key(a1, 0.0, 0.0), bk, "the pads in the key")

    def test_make_heightmap_takes_the_kept_photo_instead_of_skipping(self):
        import collections
        import concurrent.futures
        S = earthd.Server
        calls = []

        def run(kept):
            del calls[:]
            pool = concurrent.futures.ThreadPoolExecutor(1)
            self.addCleanup(pool.shutdown)
            done = concurrent.futures.Future()
            done.set_result({"stages": {}})
            srv = SimpleNamespace(
                near_visual="detail", imagery=object(), fast=True, speed=50.0, hm_committed=collections.deque(),
                base_stale=set(), base_skipped=set(), quick_futs={}, quick_early=pool, block_pools=None,
                anchor_q=lambda a: 1 / 1024, layout=SimpleNamespace(block=1024), hm_stage={}, dem=None,
                _revisit_base_pool=lambda: pool, _base_process=lambda lane: None,
                _base_photo=lambda *a: calls.append(("paint", a[1:3])) or ("x", [], 0.0),
                _base_kept_photo=lambda *a: calls.append(("photo", a[1:3])) or ("x", [], 0.0),
                _stand_in=lambda *a: calls.append(("standin", a[1:3])),
                _make_heightmap_here=lambda anchor, cx, cy, progress, t0, q, base: calls.append(
                    ("here", base is not None and base.result()[0])) or {})
            anchor = SimpleNamespace(id=6, first_base=None, stale=(), stale_fresh=())
            with mock.patch.object(S, "base_kept", lambda self, a, cx, cy: kept), \
                    mock.patch.object(S, "is_abandoned", lambda self, aid: False), \
                    mock.patch.object(S, "left_behind", lambda self, *a: False), \
                    mock.patch.object(S, "block_unwanted", lambda self, *a: False):
                S.make_heightmap(srv, anchor, 768.0, -128.0, None, earthd.LANE_PREFETCH)
            pool.shutdown(wait=True)
            return srv

        srv = run(False)                    # (not kept: skipped, painted once the mod has it, as before)
        self.assertIn((6, 768.0, -128.0), srv.base_skipped)
        self.assertNotIn(("photo", (768.0, -128.0)), calls)
        srv = run(True)                     # (kept: taken beside the heights, no stand-in, not skipped)
        self.assertNotIn((6, 768.0, -128.0), srv.base_skipped)
        self.assertEqual(calls[0], ("photo", (768.0, -128.0)))
        self.assertNotIn("standin", [c[0] for c in calls])
        self.assertNotIn("paint", [c[0] for c in calls], "the revisit threads never paint")

    def test_stale_revisit_never_takes_a_photo_painted_before_the_road_tone_cast(self):
        """tq340 (Codex r340dry P2 #3): in the opt-in stale revisit an older generation's photo is looked up under its
        code and the same other parts; a generation painted before the road tones' green-cast cap (no paint part in its
        key) is never the stand-in, so a block's old-toned photo is never shown beside a current one."""
        srv = fake_server(self.tmp.name)
        a1 = SimpleNamespace(id=1, lat=39.28, lon=-76.59, zooms=[17])
        # (an older code of this isolation epoch: its read record as generation() writes it, with "iso", tq557 iso-F)
        old_gen = {"id": "g698", "code": "old-code", "read": revisit.generation()["read"]}
        with mock.patch.object(revisit, "code_key", return_value="old-code"), \
                mock.patch.object(earthd, "BASE_PAINT_PARTS", ()):
            old_key = srv.base_revisit_key(a1, 0.0, 0.0)            # (what that generation stored its photo under)
        with revisit.stale([old_gen]):
            bk = srv.base_revisit_key(a1, 0.0, 0.0)
            alts = revisit._stale_alts("basephoto", bk)
        self.assertEqual([g for g, _ in alts], ["g698"])
        self.assertNotIn(old_key, [k for _, k in alts])
        # (without the part the old photo is the stand-in: the seam the part closes)
        with mock.patch.object(earthd, "BASE_PAINT_PARTS", ()), revisit.stale([old_gen]):
            bk0 = srv.base_revisit_key(a1, 0.0, 0.0)
            self.assertIn(old_key, [k for _, k in revisit._stale_alts("basephoto", bk0)])

    def test_a_photo_with_another_pavement_tone_is_not_reused(self):
        """A photo kept with the generated ground's earlier pavement tone (genground.PAINT_VERSION) is not taken again,
        by its key or as the stale revisit's stand-in."""
        srv = fake_server(self.tmp.name)
        a1 = SimpleNamespace(id=1, lat=39.28, lon=-76.59, zooms=[17])
        old_gen = {"id": "g1", "code": "old-code", "read": revisit.generation()["read"]}
        with mock.patch.object(genground, "ON", True):
            k = srv.base_revisit_key(a1, 0.0, 0.0)
            revisit.store(self.tmp.name, "basephoto", k, {"photo": b"old tone"})
            self.assertIsNotNone(revisit.load(self.tmp.name, "basephoto", srv.base_revisit_key(a1, 0.0, 0.0)))
            with mock.patch.object(revisit, "code_key", return_value="old-code"):
                old = srv.base_revisit_key(a1, 0.0, 0.0)
            with mock.patch.object(genground, "PAINT_VERSION", genground.PAINT_VERSION + 1):
                self.assertIsNone(revisit.load(self.tmp.name, "basephoto", srv.base_revisit_key(a1, 0.0, 0.0)))
                with revisit.stale([old_gen]):
                    alts = revisit._stale_alts("basephoto", srv.base_revisit_key(a1, 0.0, 0.0))
                self.assertNotIn(old, [x for _, x in alts])

    def test_off(self):
        revisit.ON = False
        srv = fake_server(self.tmp.name)
        self.assertIsNone(srv.base_revisit_key(SimpleNamespace(id=1, lat=1.0, lon=2.0, zooms=[17]), 0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
