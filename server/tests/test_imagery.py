"""server/imagery.py (docs/V1_3_SPEC.md §A): reprojection (a known lat/lon lands on the right
texel), the source chain with coverage detection (404 / blank tiles), the disk cache with
remembered 404s (and their TTL), unreachable sources (netfetch circuit breakers), prefetch
priorities, the tone curve and the DXT1 DDS with its mip chain. Synthetic tile servers behind a
netfetch.Fetcher with a fake transport, no network, except NetworkImageryTest (a few real tiles,
cached in <tmp>/beamng-earth-test-cache/imagery; skipped when offline)."""
import io
import math
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from concurrent import futures
from dataclasses import replace
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import geodesy as g  # noqa: E402
import imagery  # noqa: E402
import missindex  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import standins  # noqa: E402,F401  (the stand-in second layer, "s2other")
import netfetch  # noqa: E402

LAT0, LON0 = 36.5785, -118.2923
CACHE = os.path.join(tempfile.gettempdir(), "beamng-earth-test-cache", "imagery")
URL = re.compile(r"/(\d+)/(\d+)/(\d+)(?:\.jpg)?$")


def png(a):
    b = io.BytesIO()
    Image.fromarray(np.asarray(a, np.uint8), "RGB").save(b, "PNG")
    return b.getvalue()


def background(z, x, y):
    """A non-uniform dark pattern (so a tile is never 'blank')."""
    i = np.arange(256)
    return np.stack(np.broadcast_arrays(np.full((256, 256), 20), (i[None, :] + x) % 40 + 10,
                                        (i[:, None] + y) % 40 + 10), -1).astype(np.uint8)


# The real host policies without their rates (the tests count requests, not seconds); retry delays
# are not slept (FakeNet's fetcher sleeps nothing).
FAST = {h: replace(p, rate=1e9, burst=1e9) for h, p in netfetch.POLICIES.items()}


class _All:
    """A set holding everything (the old render: every tile of the footprint from the next source)."""
    def __contains__(self, _):
        return True


class ServeTransport:
    """netfetch transport over a function source_name -> (z, x, y) -> (status, body); logs
    (name, z, x, y) of every request into `requests`."""

    def __init__(self, serve, requests):
        self.serve, self.requests = serve, requests
        self.headers = []

    def request(self, url, headers, timeout):
        name = next(n for n, s in imagery.SOURCES.items() if url.startswith(s.url.split("{z}")[0]))
        z, a, b = (int(v) for v in URL.search(url).groups())
        x, y = b, a                                         # both are .../{z}/{y}/{x}
        self.requests.append((name, z, x, y))
        self.headers.append(headers)
        status, body = self.serve(name, z, x, y)
        return status, {}, body


# The base chain with a second global layer before EOX 2016 (the stand-in "s2other": the fallback between two layers of
# one host; the base chain had EOX 2023 there until 2026-11-23)
CHAIN = tuple(n for n in imagery.BASE_CHAIN if n != "eox2016") + (standins.ALT, "eox2016")


class FakeNet(imagery.Imagery):
    """Imagery whose network is a function source_name -> (z, x, y) -> (status, body), behind a
    netfetch.Fetcher (host policies without rate limits unless `policies` is given)."""

    def __init__(self, cache_dir, serve, chain=None, policies=None, clock=None, **kw):
        chain = CHAIN if chain is None else chain
        self.requests = []
        self.transport = ServeTransport(serve, self.requests)
        net = netfetch.Fetcher(transport=self.transport, sleep=lambda s: None, policies=policies or FAST,
                               **({"clock": clock} if clock else {}))
        super().__init__(cache_dir, chain, fetcher=net, **kw)
        self.serve = serve


class ImageryCase(unittest.TestCase):
    """A temporary cache folder, removed after every Imagery the test made has stopped writing in it (close(wait=True)):
    their prefetches and warm threads still wrote tiles when it went (gate 293, "Directory not empty")."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._made = []
        init = imagery.Imagery.__init__
        made = self._made

        def tracked(im, *a, **kw):
            made.append(im)
            init(im, *a, **kw)
        patch = mock.patch.object(imagery.Imagery, "__init__", tracked)
        patch.start()
        self.addCleanup(patch.stop)

    def stop_imagery(self):
        while self._made:
            self._made.pop().close(wait=True)

    def tearDown(self):
        self.stop_imagery()
        self.tmp.cleanup()


class ShutdownTest(ImageryCase):
    def test_wait_drains_deferred_batches_before_rejecting_submissions(self):
        im = imagery.Imagery(self.tmp.name, chain=("usgs",), fetch_workers=1)
        im._load_kind = lambda *args: None
        im._later_pool = futures.ThreadPoolExecutor(1)
        draining = threading.Event()
        key = (im.chain[0], 12, 0, 0)

        def batch():
            if not draining.wait(3):
                raise AssertionError("deferred queue did not drain")
            with im._lock:
                return im._future(key, "background")

        queued = im._later_pool.submit(batch)
        shutdown = im._later_pool.shutdown

        def drain(**kw):
            draining.set()
            shutdown(**kw)

        with mock.patch.object(im._later_pool, "shutdown", side_effect=drain):
            im.close(wait=True)
        self.assertIsNone(queued.result().result(timeout=1))
        self.assertFalse(im._inflight)
        with im._lock:
            with self.assertRaises(RuntimeError):
                im._future(key, "urgent")

    def test_cancellation_cannot_overlap_fetch_submission(self):
        im = imagery.Imagery(self.tmp.name, chain=("usgs",), fetch_workers=1)
        im._load_kind = lambda *args: None  # no network even if cancellation regresses
        key = (im.chain[0], 12, 0, 0)
        gate = threading.Event()
        active = threading.Event()

        def occupy():
            active.set()
            gate.wait(5)

        pool = im.pool.of(netfetch.host_of(key[0].url))
        pool.submit(occupy)
        try:
            self.assertTrue(active.wait(2))
            with im._lock:
                queued = im._future(key)
            shutdown = im.pool.shutdown

            def cancel(**kw):
                # Exercise the submission side at the last safe point before
                # shutdown takes the executor lock. Never deadlock a failed test.
                with im._lock:
                    with self.assertRaises(RuntimeError):
                        im._future((key[0], 12, 0, 1))
                shutdown(**kw)

            with mock.patch.object(im.pool, "shutdown", side_effect=cancel):
                im.close()
            self.assertTrue(queued.cancelled())
            self.assertFalse(im._inflight)
        finally:
            gate.set()


class ReprojectionTest(ImageryCase):
    def test_mercator_px_of_a_number_is_the_arrays(self):
        """One place (route_keys, on the event loop) worked out without arrays: the same bits, or a tile's key moves."""
        rng = np.random.default_rng(1328)
        lat = np.concatenate([rng.uniform(-85.05, 85.05, 4000), [0.0, -0.0, 1e-12, 85.05, -85.05]])
        lon = np.concatenate([rng.uniform(-180.0, 180.0, 4000), [0.0, -180.0, 180.0, 1e-12, 179.999999]])
        for z in (0, 9, 16, 19, 23):
            fx, fy = imagery.mercator_px(lat, lon, z)
            got = np.array([imagery.mercator_px(float(a), float(b), z) for a, b in zip(lat, lon)])
            self.assertEqual(got[:, 0].tobytes(), np.ascontiguousarray(fx).tobytes())
            self.assertEqual(got[:, 1].tobytes(), np.ascontiguousarray(fy).tobytes())

    def landmark_server(self, lat, lon):
        """Tiles with a 3 x 3 white mark centred on the pixel that contains (lat, lon)."""
        def serve(name, z, x, y):
            if name != "usgs":
                return 404, b""
            a = background(z, x, y)
            fx, fy = imagery.mercator_px(lat, lon, z)
            px, py = int(math.floor(float(fx))) - 256 * x, int(math.floor(float(fy))) - 256 * y
            a[max(0, py - 1):max(0, py + 2), max(0, px - 1):max(0, px + 2)] = 255
            return 200, png(a)
        return serve

    def check(self, frame, e, n, x0, y0, size, px):
        lat, lon, h = frame.enu_to_geodetic(e, n, 0.0)
        im = FakeNet(tempfile.mkdtemp(dir=self.tmp.name), self.landmark_server(float(lat), float(lon)),
                     chain=("usgs",), tone=0.0)
        rgb, used = im.render(frame, x0, y0, size, px)
        self.assertEqual(set(used), {"usgs"})
        t = size / px
        # The mark is centred on the source pixel containing the landmark: map that pixel's
        # centre back (inverse Mercator, then into the frame) to get where it must appear.
        z = max(r[1] for r in im.requests)
        W = 256 * 2 ** z
        fx, fy = imagery.mercator_px(float(lat), float(lon), z)
        cx_px, cy_px = math.floor(float(fx)) + 0.5, math.floor(float(fy)) + 0.5
        clon = cx_px / W * 360.0 - 180.0
        clat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * cy_px / W))))
        ce, cn, _ = frame.geodetic_to_enu(clat, clon, float(h))
        col, row = (ce - x0) / t - 0.5, (y0 + size - cn) / t - 0.5      # texel centres at +0.5
        # (above the background's 20 by more than the finished tiles' JPEG ringing round the mark: imagery.FIN_QUALITY)
        lum = rgb[..., 0].astype(float) - 40
        w = np.clip(lum, 0, None)
        rr, cc = np.mgrid[0:px, 0:px]
        cy, cx = (w * rr).sum() / w.sum(), (w * cc).sum() / w.sum()
        # The 3 x 3 mark is symmetric around that centre, so its centroid sits on it (a
        # half-pixel convention error would move it by ~0.5 source pixel = ~1 m here).
        self.assertLess(math.hypot((cx - col) * t, (cy - row) * t), 0.2, (cx, cy, col, row))
        self.assertTrue(abs(cx * t - (e - x0)) < 2.5 and abs(cy * t - (y0 + size - n)) < 2.5)
        return im

    def test_landmark_on_its_texel(self):
        f = g.EnuFrame(LAT0, LON0)
        im = self.check(f, 123.4, -56.7, 64.0, -128.0, 128.0, 128)
        self.assertEqual({r[1] for r in im.requests}, {10, 12, 16})    # 1 m texels: max zoom (+ probes)
        # a far-off footprint in another frame (curvature / meridian convergence matter there)
        f2 = g.EnuFrame(LAT0 + 0.15, LON0 - 0.2)
        self.check(f2, 17890.0, -16720.0, 17856.0, -16768.0, 64.0, 64)

    def test_orientation(self):
        """Row 0 is north, column 0 is west: a mark north-east of the centre shows up top right."""
        f = g.EnuFrame(LAT0, LON0)
        self.check(f, 50.0, 40.0, 0.0, 0.0, 64.0, 64)

    def test_zoom_choice(self):
        self.assertEqual(imagery.zoom_for(LAT0, imagery.ground_res(LAT0, 15)), 15)
        self.assertEqual(imagery.zoom_for(LAT0, imagery.ground_res(LAT0, 9) * 1.3), 9)
        self.assertEqual(imagery.zoom_for(0.0, 0.01), 19)


class ChainTest(ImageryCase):
    @staticmethod
    def colour(name):
        return {"usgs": (200, 30, 30), "s2other": (30, 200, 30), "eox2016": (30, 30, 200)}[name]

    def tile(self, name, z, x, y, uniform=False):
        a = np.zeros((256, 256, 3), np.uint8) + np.array(self.colour(name), np.uint8)
        if not uniform:
            a[::2, ::2] += 6
        return 200, png(a)

    def render(self, im, x0=0.0):
        rgb, used = im.render(g.EnuFrame(LAT0, LON0), x0, 0.0, 256.0, 64)
        return rgb, used

    def test_fallback_on_404_and_blank(self):
        def serve(name, z, x, y):
            if name == "usgs":
                return (404, b"") if x % 2 else self.tile(name, z, x, y, uniform=True)   # white-tile style
            return self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, tone=0.0)
        rgb, used = self.render(im)
        self.assertEqual(set(used), {"s2other"})
        self.assertLess(np.abs(rgb.reshape(-1, 3).mean(0) - (31.5, 201.5, 31.5)).max(), 2)
        # usgs: only its z10 coverage probe (blank / 404 here); eox at its max z14
        self.assertEqual({(r[0], r[1]) for r in im.requests}, {("usgs", 10), ("s2other", 14)})

    def test_next_source_only_under_the_holes(self):
        """An all-sea (uniform) tile of the first source: the next one is asked only for the tiles under the texels it
        left, not the whole footprint again (Bergen: 1347 EOX 2016 tiles for 1792 of 2023), and the picture is the
        same as when the whole footprint was taken."""
        from unittest import mock

        def serve(name, z, x, y):
            if name == "s2other" and x == serve.x0:
                return self.tile(name, z, x, y, uniform=True)
            return self.tile(name, z, x, y)
        frame = g.EnuFrame(LAT0, LON0)
        im = FakeNet(self.tmp.name, serve, chain=("s2other", "eox2016"), tone=0.0)
        lat, lon, _ = frame.enu_to_geodetic(np.array([-20000.0]), np.array([0.0]), 0.0)
        z = imagery.zoom_for(LAT0, 40000.0 / 512)
        serve.x0 = int(imagery.mercator_px(lat, lon, z)[0][0] // imagery.TILE)
        rgb, used = im.render(frame, -20000.0, -20000.0, 40000.0, 512)
        self.assertLessEqual({"s2other", "eox2016"}, set(used))
        asked23 = {(r[2], r[3]) for r in im.requests if r[0] == "s2other" and r[1] == z}
        asked16 = {(r[2], r[3]) for r in im.requests if r[0] == "eox2016" and r[1] == z}
        self.assertGreater(len(asked23), 4)
        self.assertTrue(asked16 and all(abs(x - serve.x0) <= 1 for x, _ in asked16), asked16)
        self.assertLess(len(asked16), len(asked23))
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(imagery, "_unfilled_tiles", lambda *a: _All()):
            ref = FakeNet(d, serve, chain=("s2other", "eox2016"), tone=0.0)
            rgb_all, used_all = ref.render(frame, -20000.0, -20000.0, 40000.0, 512)
            self.assertGreater(len({(r[2], r[3]) for r in ref.requests if r[0] == "eox2016" and r[1] == z}),
                               len(asked16), "the whole footprint again, before")
        np.testing.assert_array_equal(rgb, rgb_all)
        self.assertEqual(used, used_all)

    def test_open_sea_is_data(self):
        """EOX serves open sea as one deep blue (imagery.SEA_RGB): that is the picture, not a blank, so the next layer
        is not fetched for the same water (Bergen: 374 such tiles of EOX 2023, each fetched again from 2016)."""
        sea = np.zeros((256, 256, 3), np.uint8) + np.array(imagery.SEA_RGB, np.uint8)
        self.assertFalse(imagery.is_uniform(sea))
        self.assertTrue(imagery.is_uniform(np.full((256, 256, 3), 255, np.uint8)), "a white blank stays a blank")

        def serve(name, z, x, y):
            if name == "s2other":
                return 200, png(sea)
            return self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, chain=("s2other", "eox2016"), tone=0.0)
        rgb, used = self.render(im)
        self.assertIn("s2other", used)
        self.assertNotIn("eox2016", used)
        self.assertFalse([r for r in im.requests if r[0] == "eox2016"])

    def test_coverage_probe(self):
        """usgs tiles are only asked for where their z10 and z12 ancestors have data, and never
        below z10 (its global low-zoom basemap would differ from EOX on the far rings)."""
        def serve(name, z, x, y):
            if name == "usgs" and z == 12:
                return (404, b"") if self.outside else self.tile(name, z, x, y)
            return self.tile(name, z, x, y)
        for outside in (True, False):
            with self.subTest(outside=outside):
                self.outside = outside
                im = FakeNet(tempfile.mkdtemp(dir=self.tmp.name), serve, tone=0.0)
                _, used = self.render(im)
                zs = {(r[0], r[1]) for r in im.requests}
                if outside:     # the probes, no 404 storm at z15
                    self.assertEqual(zs, {("usgs", 10), ("usgs", 12), ("s2other", 14)})
                    self.assertEqual(set(used), {"s2other"})
                else:           # 4 m texels: usgs at z15 (3.9 m pixels here)
                    self.assertEqual(zs, {("usgs", 10), ("usgs", 12), ("usgs", 15)})
                    self.assertEqual(set(used), {"usgs"})
        # a far tile with 600 m texels (z8) never asks usgs
        im = FakeNet(tempfile.mkdtemp(dir=self.tmp.name), serve, tone=0.0)
        _, used = im.render(g.EnuFrame(LAT0, LON0), 0.0, 0.0, 153600.0, 256)
        self.assertEqual(set(used), {"s2other"})
        self.assertFalse([r for r in im.requests if r[0] == "usgs"])

    def test_black_part_of_a_tile_from_the_next_source(self):
        """A regional photo ending mid-tile with black past its edge (New Jersey's over Manhattan, GitHub #251): the black
        part comes from the next source, the rest of the tile stays."""
        def serve(name, z, x, y):
            if name == "usgs" and z >= 15:
                a = np.zeros((256, 256, 3), np.uint8) + np.array(self.colour(name), np.uint8)
                a[::2, ::2] += 6
                a[:, :128] = 0              # its west half outside the data
                return 200, png(a)
            return self.tile(name, z, x, y)
        rgb, used = self.render(FakeNet(self.tmp.name, serve, tone=0.0))
        self.assertIn("usgs", used)
        self.assertIn("s2other", used, "the black part from the next source")
        self.assertFalse((rgb.reshape(-1, 3).max(1) <= imagery.NODATA_MAX).any(), "no black texels left")

    def test_nodata_mask(self):
        rng = np.random.default_rng(1)
        a = rng.integers(20, 200, (256, 256, 3), dtype=np.uint8)
        self.assertIsNone(imagery.nodata_mask(a))
        a[30, 30] = 0
        a[50:55, 50:55] = 2             # a speck and a small deep shadow: data
        self.assertIsNone(imagery.nodata_mask(a))
        a[100:180, :60] = 0
        m = imagery.nodata_mask(a)
        self.assertTrue(m[100:180, :60].all())
        self.assertTrue(m[100:180, 60:62].all(), "its JPEG fringe too")
        self.assertFalse(m[100:180, 62:].any())
        self.assertFalse(m[50:55, 50:55].any())

    def test_blank_last_source_is_used(self):
        """EOX draws the open ocean as one uniform colour: accepted from the last source."""
        def serve(name, z, x, y):
            return (404, b"") if name == "usgs" else self.tile(name, z, x, y, uniform=True)
        rgb, used = self.render(FakeNet(self.tmp.name, serve, tone=0.0))
        self.assertEqual(set(used), {"eox2016"})
        self.assertTrue((rgb == self.colour("eox2016")).all())

    def test_nothing_anywhere(self):
        rgb, used = self.render(FakeNet(self.tmp.name, lambda *a: (404, b""), tone=0.0))
        self.assertEqual(set(used), {"none"})
        self.assertTrue((rgb == imagery.FALLBACK_RGB).all())

    def test_disk_cache_and_remembered_404(self):
        def serve(name, z, x, y):
            return (404, b"") if name == "usgs" else self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, tone=0.0)
        a, _ = self.render(im)
        n = len(im.requests)
        self.assertTrue(n)
        b, _ = self.render(im)                     # memory LRU: no requests
        self.assertEqual(len(im.requests), n)

        def offline(*a):
            raise AssertionError("network used")
        im2 = FakeNet(self.tmp.name, offline, tone=0.0)
        c, used = self.render(im2)                 # disk: tiles and 404 markers
        self.assertEqual(im2.requests, [])
        self.assertTrue((a == b).all() and (a == c).all())
        self.assertEqual(set(used), {"s2other"})
        stats = im2.stats_snapshot()
        self.assertGreater(stats.get("finished:disk", 0), 0)    # (the finished tiles: no raw tile read again)
        indexes = [f for _, _, fs in os.walk(os.path.join(self.tmp.name, "usgs")) for f in fs if f == missindex.NAME]
        self.assertTrue(indexes)
        self.assertFalse([f for _, _, fs in os.walk(self.tmp.name) for f in fs if f.endswith(".404")], "no marker files")

    def test_unreachable_source_falls_back(self):
        def serve(name, z, x, y):
            if name == "usgs":
                return 503, b"busy"
            return self.tile(name, z, x, y)
        rgb, used = self.render(FakeNet(self.tmp.name, serve, tone=0.0))
        self.assertEqual(set(used), {"s2other"})

    def test_memory_shed_keeps_rendered_pixels_and_disk_cache(self):
        im = FakeNet(self.tmp.name, self.tile, chain=(standins.ALT,), tone=0.0)
        first = self.render(im)
        count = len(im.requests)
        self.assertTrue(im._lru and im._fin and im._fin_rgb)
        im.clear_memory()
        self.assertFalse(im._lru or im._fin or im._fin_rgb)
        self.assertEqual(im._fin_bytes, 0)
        second = self.render(im)
        np.testing.assert_array_equal(first[0], second[0])
        self.assertEqual(first[1], second[1])
        self.assertEqual(count, len(im.requests))
        self.assertGreater(im.stats_snapshot().get("finished:disk", 0), 0)

    def test_memory_shed_during_a_batch_keeps_the_selected_overzoom(self):
        im = FakeNet(self.tmp.name, self.tile, chain=(standins.ALT, "eox2016"))
        overview, fallback = im.chain
        parent = overview, 10, 250, 280
        child = overview, 11, 501, 560
        other = fallback, 11, 501, 560
        im.tiles([parent])
        expected = imagery._overzoom(im._lru[parent], child, 1).rgb
        result = im._result

        def shed_before_result(*args):
            im.clear_memory()
            return result(*args)

        with im.quick(), mock.patch.object(im, "_result", side_effect=shed_before_result):
            tiles = im.tiles([child, other])
        self.assertIsNotNone(tiles[other])
        np.testing.assert_array_equal(tiles[child].rgb, expected)

    def test_all_unreachable_raises(self):
        def serve(*a):
            raise OSError("network down")
        with self.assertRaises(imagery.ImageryError):
            self.render(FakeNet(self.tmp.name, serve, tone=0.0))
        # nothing was remembered as missing
        self.assertFalse([f for _, _, fs in os.walk(self.tmp.name) for f in fs])

    def test_unreachable_source_backs_off(self):
        """After failed attempts open the host's circuit, the source is skipped (no requests, no retry
        delays) until the open time ran out; then one probe, and it is used again."""
        up = {"usgs": False}
        clock = [1000.0]

        def serve(name, z, x, y):
            if name == "usgs" and not up["usgs"]:
                raise OSError("network down")
            return self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, tone=0.0, clock=lambda: clock[0])
        pol = netfetch.POLICIES["basemap.nationalmap.gov"]
        for x0 in (0.0, 2000.0):            # 3 attempts per tile: the second texture opens the circuit
            _, used = self.render(im, x0=x0)
            self.assertEqual(set(used), {"s2other"})
        n = sum(1 for r in im.requests if r[0] == "usgs")
        self.assertEqual(n, pol.breaker_threshold)     # the 6th attempt met the open circuit
        self.assertTrue(im.fetcher.host("basemap.nationalmap.gov").breaker.is_open())
        _, used = self.render(im, x0=5000.0)            # other source tiles: skipped, no requests
        self.assertEqual(set(used), {"s2other"})
        self.assertEqual(sum(1 for r in im.requests if r[0] == "usgs"), n)
        self.assertGreater(im.stats_snapshot().get("usgs:skipped", 0), 0)
        self.assertEqual(im.fetcher.unavailable_hosts(), ["basemap.nationalmap.gov"])
        up["usgs"] = True
        clock[0] += pol.breaker_open + 1                # the open time has run out
        _, used = self.render(im, x0=10000.0)
        self.assertEqual(set(used), {"usgs"})
        self.assertEqual(im.fetcher.unavailable_hosts(), [])

    def test_open_eox_host_skips_both_layers(self):
        """s2other and eox2016 share one host and so one breaker: while it is open neither is asked
        and the next source of the chain fills the texture."""
        def serve(name, z, x, y):
            return self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, chain=("s2other", "eox2016", "usgs"), tone=0.0)
        im.fetcher.host("tiles.maps.eox.at").breaker.trip(60.0)
        _, used = self.render(im)
        self.assertEqual(set(used), {"usgs"})
        self.assertFalse([r for r in im.requests if r[0] != "usgs"])
        st = im.stats_snapshot()
        self.assertGreater(st.get("s2other:skipped", 0), 0)
        self.assertGreater(st.get("eox2016:skipped", 0), 0)

    def test_400_is_not_a_miss(self):
        """Only 404 means "no coverage": a 400 (an overloaded ArcGIS server) leaves no marker."""
        def serve(name, z, x, y):
            return (400, b"bad request") if name == "usgs" else self.tile(name, z, x, y)
        _, used = self.render(FakeNet(self.tmp.name, serve, tone=0.0))
        self.assertEqual(set(used), {"s2other"})
        self.assertFalse([f for _, _, fs in os.walk(self.tmp.name) for f in fs if f.endswith(".404")
                          or f == missindex.NAME])

    def test_miss_marker_ttl(self):
        """A remembered 404 is valid for the host's miss_ttl (90 days): older ones are asked again (and remembered
        anew). An old-style marker file works the same way."""
        def serve(name, z, x, y):
            return (404, b"") if name == "usgs" else self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, tone=0.0)
        self.render(im)
        cols = [d for d, _, fs in os.walk(os.path.join(self.tmp.name, "usgs")) if missindex.NAME in fs]
        self.assertTrue(cols)
        misses = [missindex.marker(d, y) for d in cols for y in missindex.column(d)]
        self.assertTrue(misses)
        n = len(im.requests)
        im2 = FakeNet(self.tmp.name, serve, tone=0.0)
        self.render(im2)
        self.assertEqual(sum(1 for r in im2.requests if r[0] == "usgs"), 0)     # fresh misses
        old = time.time() - netfetch.POLICIES["basemap.nationalmap.gov"].miss_ttl - 60
        missindex.record(misses, t=old)
        im3 = FakeNet(self.tmp.name, serve, tone=0.0)
        self.render(im3)
        self.assertTrue([r for r in im3.requests if r[0] == "usgs"])            # expired: asked again
        self.assertTrue(all(time.time() - missindex.when(m) < 60 for m in misses if missindex.known(m)))
        # old marker files instead of the index lines: the same
        for d in cols:
            os.remove(os.path.join(d, missindex.NAME))
        for m in misses:
            open(m, "wb").close()
        im4 = FakeNet(self.tmp.name, serve, tone=0.0)
        self.render(im4)
        self.assertEqual(sum(1 for r in im4.requests if r[0] == "usgs"), 0)     # fresh old markers
        for m in misses:
            os.utime(m, (old, old))
        im5 = FakeNet(self.tmp.name, serve, tone=0.0)
        self.render(im5)
        self.assertTrue([r for r in im5.requests if r[0] == "usgs"])            # expired: asked again
        self.assertTrue(n)

    def test_prefetch_dropped_then_fetched_on_demand(self):
        """A prefetch the limiter drops (bucket below half) is not an error: render fetches the tile."""
        def serve(name, z, x, y):
            return (404, b"") if name == "usgs" else self.tile(name, z, x, y)
        pol = netfetch.with_policy(FAST, "basemap.nationalmap.gov", rate=1e-6, burst=60.0)
        im = FakeNet(self.tmp.name, serve, tone=0.0, policies=pol)
        b = im.fetcher.host("basemap.nationalmap.gov").bucket
        for _ in range(31):                              # 29 of 60 left: below the prefetch reserve
            self.assertTrue(b.try_take())
        f = g.EnuFrame(LAT0, LON0)
        im.prefetch(f, 0.0, 0.0, 256.0, 64)
        time.sleep(0.2)
        self.assertEqual(im.requests, [])
        # a prefetch future that was submitted and then dropped: the demand fetch replaces it
        key = (imagery.SOURCES["usgs"], 10, 175, 408)
        with im._lock:
            fut = im._future(key, "prefetch")
        with self.assertRaises(imagery.ImageryError) as cm:
            fut.result()
        self.assertTrue(cm.exception.deferred)
        _, used = self.render(im)
        self.assertEqual(set(used), {"s2other"})
        self.assertTrue([r for r in im.requests if r[0] == "usgs"])
        self.assertGreater(im.stats_snapshot().get("usgs:deferred", 0), 0)

    def test_prefetch_skips_an_open_host(self):
        """While USGS's circuit is open render fails over to EOX, so prefetch warms the EOX tiles
        instead of stopping at USGS (and asks USGS nothing)."""
        im = FakeNet(self.tmp.name, self.tile, tone=0.0)
        im.fetcher.host("basemap.nationalmap.gov").breaker.trip(60.0)
        im.prefetch(g.EnuFrame(LAT0, LON0), 0.0, 0.0, 256.0, 64)
        self.idle(im)
        self.assertEqual({r[0] for r in im.requests}, {"s2other"})
        n = len(im.requests)
        _, used = self.render(im)
        self.assertEqual(set(used), {"s2other"})
        self.assertEqual(len(im.requests), n)                   # render found everything prefetched

    def test_dropped_prefetch_refetched_once(self):
        """Two renders waiting on the same dropped prefetch future fetch the tile once, together (the
        dropped future may still be in _inflight: its done callback runs after the waiters wake)."""
        gate = threading.Event()

        def serve(name, z, x, y):
            gate.wait(5)
            return self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, chain=("s2other",), tone=0.0)
        key = (imagery.SOURCES["s2other"], 14, 100, 200)
        stale = futures.Future()
        stale.set_exception(imagery.ImageryError("dropped", deferred=True))
        calls = []
        future = im._future

        def counted(*a, **kw):
            calls.append(a)
            return future(*a, **kw)
        im._future = counted
        with im._lock:
            im._inflight[key] = stale
        out = []
        threads = [threading.Thread(target=lambda: out.append(im._result(key, stale, "demand"))) for _ in range(2)]
        for t in threads:
            t.start()
        t0 = time.monotonic()
        while len(calls) < 2 and time.monotonic() - t0 < 5:
            time.sleep(0.01)
        gate.set()
        for t in threads:
            t.join(5)
        self.assertEqual(len(out), 2)
        self.assertIs(out[0], out[1])
        self.assertEqual(len(im.requests), 1)

    @staticmethod
    def idle(im, timeout=5.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            with im._lock:
                if not im._inflight:
                    return
            time.sleep(0.01)

    def test_user_agent(self):
        def serve(name, z, x, y):
            return self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, tone=0.0)
        self.render(im)
        self.assertTrue(im.transport.headers)
        self.assertTrue(all(h == {"User-Agent": netfetch.USER_AGENT} for h in im.transport.headers))

    def test_undecodable_tile_is_an_error(self):
        def serve(name, z, x, y):
            return 200, b"<html>maintenance</html>"
        with self.assertRaises(imagery.ImageryError):
            self.render(FakeNet(self.tmp.name, serve, chain=("s2other",), tone=0.0))
        self.assertFalse([f for _, _, fs in os.walk(self.tmp.name) for f in fs if f.endswith(".jpg")])

    def test_prefetch(self):
        def serve(name, z, x, y):
            return (404, b"") if name == "usgs" else self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, tone=0.0)
        f = g.EnuFrame(LAT0, LON0)
        im.prefetch(f, 0.0, 0.0, 256.0, 64)
        time.sleep(0.3)
        self.assertTrue(im.requests and all(r[0] == "usgs" for r in im.requests))
        im.prefetch(f, 0.0, 0.0, 256.0, 64)      # usgs known missing there: s2other next
        time.sleep(0.3)
        self.assertIn("s2other", {r[0] for r in im.requests})
        n = len(im.requests)
        self.render(im)
        self.assertEqual(len(im.requests), n)     # render found everything prefetched

    def test_prefetch_soon_past_the_budget(self):
        """A host that takes no prefetch (past 80 % of its daily budget): the far field's next tiles (soon) still go,
        as demand; a plain prefetch does not (GitHub #116)."""
        def serve(name, z, x, y):
            return self.tile(name, z, x, y)
        im = FakeNet(self.tmp.name, serve, chain=("s2other",), tone=0.0)
        im.fetcher.allow = lambda host, kind="prefetch": kind == "demand"
        f = g.EnuFrame(LAT0, LON0)
        im.prefetch(f, 0.0, 0.0, 256.0, 64)
        time.sleep(0.3)
        self.assertFalse(im.requests, "a plain prefetch past the budget: nothing")
        im.prefetch(f, 0.0, 0.0, 256.0, 64, soon=True)
        self.stop_imagery()                 # (its fetches done, not 0.3 s of a loaded machine)
        self.assertTrue(im.requests and all(r[0] == "s2other" for r in im.requests))

    def test_packs_second_place_draws_only_finer_views(self):
        """bngs2fine (2026-11-23, after USGS in the chain): bngs2's tiles, folder and packs, used only for the views
        finer than their zoom there (its first place draws the rest, USGS's sharper tiles come between in the US)."""
        from dataclasses import replace
        s2, fine = imagery.SOURCES["bngs2"], imagery.SOURCES["bngs2fine"]
        self.assertEqual((fine.url, fine.pack, imagery.store_of(fine), imagery.store_of(s2)),
                         (s2.url, s2.pack, "bngs2", "bngs2"))
        self.assertTrue(fine.enlarge_only and not s2.enlarge_only)
        for src, want in ((s2, {12: True, 14: False, 17: False}), (fine, {12: False, 14: True, 17: True})):
            src = replace(src, max_zoom=13, max_view_zoom=13 if src is s2 else 99)
            mz, mv = imagery.zoom_caps(src, 40.0)
            self.assertEqual({z: imagery.view_ok(src, z, mz, mv) for z in want}, want, src.name)
        # z14 packs to 50 degrees: north of it the z13 ones, and the second place takes the z14 views there
        s2l = replace(s2, max_zoom=14, max_view_zoom=14, zoom_max_lat=((14, 50.0),))
        finel = replace(fine, max_zoom=14, zoom_max_lat=((14, 50.0),))
        for lat, first, second in ((40.0, True, False), (60.0, False, True)):
            self.assertEqual(imagery.view_ok(s2l, 14, *imagery.zoom_caps(s2l, lat)), first, lat)
            self.assertEqual(imagery.view_ok(finel, 14, *imagery.zoom_caps(finel, lat)), second, lat)
        self.assertEqual(imagery.zoom_caps(finel, 60.0), (13, 99))
        im = imagery.Imagery(self.tmp.name, ("bngs2", "usgs", "bngs2fine", "eox2016"),
                             fetcher=netfetch.Fetcher(offline=True))
        self.assertEqual(im._paths(fine, 13, 1, 2), im._paths(s2, 13, 1, 2))
        self.assertEqual(im._fin_path((fine, 13, 1, 2)), im._fin_path((s2, 13, 1, 2)))

    def test_parse_chain_and_attribution(self):
        self.assertIsNone(imagery.parse_chain("off"))
        self.assertEqual(imagery.parse_chain("usgs,eox2016"), ("usgs", "eox2016"))
        with self.assertRaises(ValueError):
            imagery.parse_chain("google")
        self.assertEqual(imagery.Imagery(self.tmp.name).attribution(), imagery.ATTRIBUTION)
        self.assertIn("CT ECO 2023 orthoimagery (CC0)", imagery.ATTRIBUTION, "the regional sources too")
        self.assertIn("CC BY 4.0", imagery.Imagery(self.tmp.name, ("eox2016",)).attribution())
        # EOX's required wording (June 2026, docs/research/2026-10-10-rate-limits.md)
        eox = "EOxCloudless https://cloudless.eox.at by EOX IT Services GmbH (Contains modified Copernicus Sentinel data "
        self.assertEqual(imagery.SOURCES["eox2016"].attribution, eox + "2016 & 2017), CC BY 4.0")
        # EOX 2023 (CC BY-NC-SA 4.0) left the chain 2026-11-23: not a source; the name is accepted and left out
        self.assertNotIn("eox2023", imagery.SOURCES)
        self.assertEqual(imagery.parse_chain("usgs,eox2023,eox2016"), ("usgs", "eox2016"))
        self.assertNotIn("NC-SA", imagery.ATTRIBUTION)
        self.assertNotIn("2023)", imagery.ATTRIBUTION.split("EOxCloudless", 1)[-1])
        # the packs' second place shares their credit, once
        two = imagery.Imagery(self.tmp.name, ("bngs2", "usgs", "bngs2fine", "eox2016")).attribution()
        self.assertEqual(two.count(imagery.SOURCES["bngs2"].attribution), 1)
        self.assertEqual(imagery.Imagery(self.tmp.name, imagery.BASE_CHAIN).attribution(),
                         "Imagery: State of Maryland, MD iMAP / DoIT six-inch imagery; "
                         "USDA NAIP (public domain); "
                         "USDA NAIP via USGS The National Map; Map services and data available from U.S. Geological Survey, National Geospatial Program (public domain); "
                         "USGS The National Map; Map services and data available from U.S. Geological Survey, National Geospatial Program (public domain); " + eox
                         + "2016 & 2017), CC BY 4.0")
        self.assertNotIn("Sentinel-2 cloudless", imagery.ATTRIBUTION)
        for n in imagery.DEFAULT_CHAIN:                     # the overlay's font is ASCII only
            imagery.SOURCES[n].attribution.encode("ascii")

    def test_holes_on_opposite_borders_and_strided_rgba(self):
        rgb = np.full((37, 45, 4), 255, np.uint8)[:, ::-1]
        rgb[:8, -8:, :3] = 6
        rgb[-8:, :8, :3] = 0
        rgb[12:19, 15:23, :3] = 0
        expected = np.zeros(rgb.shape[:2], bool)
        expected[:10, -10:] = True
        expected[-10:, :10] = True
        np.testing.assert_array_equal(imagery.nodata_mask(rgb), expected)

    def test_blank_channel_range_includes_last_pixel(self):
        a = np.full((32, 32, 4), 252, np.uint8)
        a[-1, -1, 3] = 254
        self.assertTrue(imagery.is_uniform(a))
        a[-1, -1, 3] = 255
        self.assertFalse(imagery.is_uniform(a))
        self.assertTrue(imagery.is_uniform(a[:, :, 0]))


class ExportTransport:
    """netfetch transport for an export source ("naip": bbox + size in the URL) and XYZ tiles for the rest:
    serve_export(z, x, y, size) -> (status, body) for the parent tile the bbox is; XYZ as ServeTransport."""
    BBOX = re.compile(r"bbox=([-\d.]+),([-\d.]+),([-\d.]+),([-\d.]+).*size=(\d+),")

    def __init__(self, serve_export, serve_xyz, requests, by_name=False):
        self.serve_export, self.serve_xyz, self.requests = serve_export, serve_xyz, requests
        self.by_name = by_name          # serve_export(z, x, y, size, source name)

    def request(self, url, headers, timeout):
        m = self.BBOX.search(url)
        if m:
            x0, y0, x1, y1, size = (float(v) for v in m.groups())
            z = round(math.log2(imagery.EARTH_CIRC / (x1 - x0)))
            tile = imagery.EARTH_CIRC / 2 ** z
            x, y = round((x0 + imagery.EARTH_CIRC / 2) / tile), round((imagery.EARTH_CIRC / 2 - y1) / tile)
            name = "naipusda" if "fpac.usda.gov" in url else "md6in" if "mdgeodata" in url else "naip"
            self.requests.append((name, z, x, y))
            status, body = (self.serve_export(z, x, y, int(size), name) if self.by_name
                            else self.serve_export(z, x, y, int(size)))
            return status, {}, body
        name = next(n for n, s in imagery.SOURCES.items() if url.startswith(s.url.split("{z}")[0]))
        z, a, b = (int(v) for v in URL.search(url).groups())
        self.requests.append((name, z, b, a))
        status, body = self.serve_xyz(name, z, b, a)
        return status, {}, body


class ExportImageryTest(ImageryCase):
    """The NAIP source: one exportImage per 4 x 4 tiles split on disk, lazy (a render never waits for it:
    USGS until its tiles are on disk), black areas count as missing, warm() fetches ahead."""
    LAT, LON = 39.2834, -76.5934        # Fells Point (the USGS probes say "covered" in the fakes)

    def setUp(self):
        super().setUp()
        self.frame = g.EnuFrame(self.LAT, self.LON)

    @staticmethod
    def child_colour(x, y):
        return (50 + x % 7 * 20, 60 + y % 5 * 30, 210)

    def make(self, black=False, xyz_status=200):
        def serve_export(z, x, y, size):
            n = size // 256
            a = np.zeros((size, size, 3), np.uint8)
            for j in range(n):
                for i in range(n):
                    a[j * 256:(j + 1) * 256, i * 256:(i + 1) * 256] = self.child_colour(x * n + i, y * n + j)
            a[::2, ::2] += 3                # not uniform
            if black:
                a[:, : size // 2] = 0       # the west half outside the flights
            b = io.BytesIO()
            Image.fromarray(a).save(b, "JPEG", quality=95)
            return 200, b.getvalue()

        def serve_xyz(name, z, x, y):
            if xyz_status != 200 and z > 12:        # (its coverage probes, z10 / z12, say covered)
                return xyz_status, b""
            a = np.zeros((256, 256, 3), np.uint8) + np.array((200, 30, 30), np.uint8)
            a[::2, ::2] += 6
            return 200, png(a)
        self.requests = []
        net = netfetch.Fetcher(transport=ExportTransport(serve_export, serve_xyz, self.requests),
                               sleep=lambda s: None, policies=FAST)
        return imagery.Imagery(self.tmp.name, ("naip", "usgs"), fetcher=net, tone=0.0)

    def test_no_colour_match_to_a_reference_with_no_data(self):
        # the lazy source's colours are matched to the rest of the chain's; where that has no data the reference is
        # the fallback colour, and matching to it pulled every texel toward it (the roofs' photo in Maryland: md6in
        # then Virginia's blank service). Then the lazy source as served
        im = self.make(xyz_status=404)
        im.fetch_lazy(self.frame, 0.0, 0.0, 256.0, 256)
        rgb, used = im.render(self.frame, 0.0, 0.0, 256.0, 256)
        self.assertEqual(set(used), {"naip"})
        raw, _ = im._render(imagery.EnuSquare(self.frame, 0.0, 0.0, 256.0), 256)
        self.assertTrue((rgb == raw).all())
        self.stop_imagery()
        self.tmp.cleanup()              # (a cache of its own: the first one remembers the reference's misses)
        self.tmp = tempfile.TemporaryDirectory()
        im2 = self.make()               # (a reference with data: matched, as before)
        im2.fetch_lazy(self.frame, 0.0, 0.0, 256.0, 256)
        rgb2, _ = im2.render(self.frame, 0.0, 0.0, 256.0, 256)
        raw2, _ = im2._render(imagery.EnuSquare(self.frame, 0.0, 0.0, 256.0), 256)
        self.assertFalse((rgb2 == raw2).all())

    def wait(self, im):
        for _ in range(200):
            with im._lock:
                busy = bool(im._inflight)
            if not busy:
                return
            time.sleep(0.02)

    def warm(self, im, points, radius=300.0):
        im.warm(self.frame, points, radius, 1.0)
        for _ in range(1500):       # (30 s: a full test run loads every core, 6 s were not enough once)
            with im._warm_cv:
                left = [k for k in im._warm_want if not im._warm_done(k)]
            if not left:
                return left
            time.sleep(0.02)
        return left

    def test_warm_with_children_evicted(self):
        # the cache cap evicted a parent's last child but not its first: warming read the first one in a loop (it
        # was on disk, the key never done: 170 s of the server's CPU in a drive, 2026-10-20). Now the parent is
        # fetched again and the thread rests.
        im = self.make()
        self.assertEqual(self.warm(im, [(128.0, 128.0)]), [])
        n = len([r for r in self.requests if r[0] == "naip"])
        keys = list(im._warm_want)
        for src, z, x, y in keys:
            last = (1 << src.export) - 1
            path, _ = im._paths(src, z, x | last, y | last)
            os.remove(path)
        self.assertTrue(keys and all(not im._warm_done(k) for k in keys))
        im._warm_want = []
        self.assertEqual(self.warm(im, [(128.0, 128.0)]), [])
        self.assertEqual(len([r for r in self.requests if r[0] == "naip"]), n + len(keys), "each parent once more")
        reads = []
        orig = im.disk.read
        im.disk.read = lambda path: reads.append(path) or orig(path)
        time.sleep(0.3)
        self.assertEqual(reads, [], "the warm thread rests")

    def test_far_warm_fetches_a_far_squares_best_photos(self):
        # a far tile larger than its level's (farpvs.UP_ON): its NAIP photos after the near list, its callback once in
        im = self.make()
        rgb, used = im.render(self.frame, 2000.0, 2000.0, 512.0, 512)
        self.assertEqual(set(used), {"usgs"})               # (a render never fetches NAIP)
        self.wait(im)
        done = threading.Event()
        im.far_warm("t", 2000.0, self.frame, 2000.0, 2000.0, 512.0, 512, done.set)
        self.assertTrue(done.wait(10.0), "its callback once its photos are in")
        self.assertTrue(all(im._warm_done(k) for k in im.lazy_keys(self.frame, 2000.0, 2000.0, 512.0, 512)))
        rgb, used = im.render(self.frame, 2000.0, 2000.0, 512.0, 512)
        self.assertEqual(set(used), {"naip"})               # the best photos now
        self.assertEqual(im._far_warm, {})

    def test_far_warm_keeps_half_the_budget(self):
        im = self.make()
        im.fetcher.budget_share = lambda url: 0.6           # (past FAR_BUDGET_SHARE today)
        done = threading.Event()
        im.far_warm("t", 0.0, self.frame, 0.0, 0.0, 512.0, 512, done.set)
        for _ in range(200):
            with im._warm_cv:
                if not im._far_warm:
                    break
            time.sleep(0.02)
        self.assertEqual(im._far_warm, {})
        self.assertFalse([r for r in self.requests if r[0] == "naip"], "the rest of the budget for the near photos")
        self.assertFalse(done.is_set(), "nothing fetched: nothing to render again")

    def test_sharp_zoom_counts_the_lazy_sources(self):
        im = self.make()
        z = im.sharp_zoom(*self.frame.enu_to_geodetic(0.0, 0.0, 0.0)[:2])
        for _ in range(100):                                # (its probes fetched meanwhile)
            z = im.sharp_zoom(*self.frame.enu_to_geodetic(0.0, 0.0, 0.0)[:2])
            if z == 17:
                break
            time.sleep(0.05)
        self.assertEqual(z, 17)                             # NAIP's, not USGS's 16

    def test_sharp_zoom_reach_skips_unreachable_regional_probes(self):
        # a far tile that can never come to a regional tile cache's zooms (REGIONAL_XYZ_MIN_ZOOM) asks no coverage probe
        # of it: inside its box the answer is its zoom, as a probe would say where it covers; a reachable one probes
        reqs = []

        def serve(name, z, x, y):
            reqs.append((name, z))
            return 200, png(background(z, x, y))
        with tempfile.TemporaryDirectory() as d:
            im = FakeNet(d, serve, chain=("czechia", "s2other"), tone=0.0)
            lat, lon = 50.0, 15.0
            self.assertEqual(im.sharp_zoom(lat, lon, reach=14), 17)
            self.assertEqual(im.sharp_zoom(43.0, 20.0, reach=14), 14)        # (outside its box: EOX's)
            self.assertEqual(reqs, [])
            im.sharp_zoom(lat, lon, reach=17)
            im.pool.shutdown(wait=True)
            self.assertEqual(reqs, [("czechia", 12)])                         # (the probe, for the reachable)

    def test_lazy_then_split_tiles(self):
        im = self.make()
        # 1 m texels: z17 (0.93 m pixels here), NAIP's zoom
        rgb, used = im.render(self.frame, 0.0, 0.0, 256.0, 256)
        self.assertEqual(set(used), {"usgs"})               # never waited for, never fetched by a render
        self.wait(im)
        self.assertFalse([r for r in self.requests if r[0] == "naip"])
        self.assertEqual(self.warm(im, [(128.0, 128.0)]), [])
        naip = [r for r in self.requests if r[0] == "naip"]
        self.assertTrue(naip)
        self.assertTrue(all(r[1] == 15 for r in naip))      # parents two levels up
        rgb, used = im.render(self.frame, 0.0, 0.0, 256.0, 256)
        self.assertEqual(set(used), {"naip"})
        self.assertEqual(len([r for r in self.requests if r[0] == "naip"]), len(naip))   # no new fetch
        # each child is its own part of the parent image
        key = next(k for k in im._lru if k and k[0].name == "naip")
        tile = im._lru[key]
        self.assertLess(np.abs(tile.rgb.reshape(-1, 3).mean(0) - (np.array(self.child_colour(key[2], key[3])) + 0.75)).max(), 3)
        self.assertEqual(len(os.listdir(os.path.join(self.tmp.name, "naip", "17", str(key[2])))) % 4, 0)   # whole parents

    def test_black_is_missing(self):
        im = self.make(black=True)
        self.assertEqual(self.warm(im, [(128.0, 128.0)]), [])
        _, used = im.render(self.frame, 0.0, 0.0, 256.0, 256)
        self.wait(im)
        _, used = im.render(self.frame, 0.0, 0.0, 256.0, 256)
        self.assertIn("naip", used)
        self.assertIn("usgs", used)             # the black half: USGS
        n = len(self.requests)
        im.render(self.frame, 0.0, 0.0, 256.0, 256)
        self.wait(im)
        self.assertEqual(len(self.requests), n)     # the missing children are remembered

    def test_two_naip_services(self):
        """naipusda first; where it is black (no flights there), naip; the look-ahead asks naip only there,
        and lazy_ready counts the first source with data."""
        def serve_export(z, x, y, size, name):
            a = np.zeros((size, size, 3), np.uint8) + np.array((90, 120, 60) if name == "naip" else (60, 90, 120), np.uint8)
            a[::2, ::2] += 3
            if name == "naipusda" and x % 2:        # every other parent: USDA has nothing (black)
                a[:] = 0
            b = io.BytesIO()
            Image.fromarray(a).save(b, "JPEG", quality=95)
            return 200, b.getvalue()

        def serve_xyz(name, z, x, y):
            a = np.zeros((256, 256, 3), np.uint8) + np.array((200, 30, 30), np.uint8)
            a[::2, ::2] += 6
            return 200, png(a)
        self.requests = []
        net = netfetch.Fetcher(transport=ExportTransport(serve_export, serve_xyz, self.requests, by_name=True),
                               sleep=lambda s: None, policies=FAST)
        im = imagery.Imagery(self.tmp.name, ("naipusda", "naip", "usgs"), fetcher=net, tone=0.0)
        self.assertEqual(self.warm(im, [(0.0, 0.0), (1500.0, 0.0)], radius=700.0), [])
        usda = {r[2:] for r in self.requests if r[0] == "naipusda"}
        usgs_naip = {r[2:] for r in self.requests if r[0] == "naip"}
        self.assertTrue(usda and usgs_naip)
        self.assertTrue(all(x % 2 for x, y in usgs_naip), "USGS NAIP only where USDA was black")
        self.assertLessEqual(usgs_naip, usda)
        self.assertTrue(im.lazy_ready(self.frame, -512.0, -512.0, 1024.0, 1024))
        _, used = im._render(imagery.EnuSquare(self.frame, -512.0, -512.0, 1024.0), 1024)
        self.assertIn("naipusda", used)
        # where a USDA tile meets a USGS-NAIP one, neither has all four bilinear taps: a texel line of USGS
        self.assertLess(used.get("usgs", 0), 0.001 * 1024 * 1024)

    def test_state_source_bounds_and_white(self):
        """md6in: only asked inside its bounds; white (outside the state, inside the box) is missing, the
        next source fills it; big white roofs below the share are kept."""
        def serve_export(z, x, y, size, name):
            a = np.zeros((size, size, 3), np.uint8) + np.array((70, 100, 80), np.uint8)
            a[::2, ::2] += 3
            if name == "md6in":
                if x % 2:
                    a[:] = 253                  # outside the state: white (253 in MD iMAP's JPEGs)
                else:
                    a[:size // 8, :size // 8] = 255     # a white roof: 1.6 % of the image
            b = io.BytesIO()
            Image.fromarray(a).save(b, "JPEG", quality=95)
            return 200, b.getvalue()

        def serve_xyz(name, z, x, y):
            a = np.zeros((256, 256, 3), np.uint8) + np.array((200, 30, 30), np.uint8)
            a[::2, ::2] += 6
            return 200, png(a)
        self.requests = []
        net = netfetch.Fetcher(transport=ExportTransport(serve_export, serve_xyz, self.requests, by_name=True),
                               sleep=lambda s: None, policies=FAST)
        im = imagery.Imagery(self.tmp.name, ("md6in", "naipusda", "usgs"), fetcher=net, tone=0.0)
        self.assertEqual(self.warm(im, [(0.0, 0.0), (1500.0, 0.0)], radius=700.0), [])
        md = {r[2:] for r in self.requests if r[0] == "md6in"}
        usda = {r[2:] for r in self.requests if r[0] == "naipusda"}
        self.assertTrue(md and usda)
        self.assertTrue(all(x % 2 for x, y in usda), "USDA only where Maryland's image was white")
        _, used = im._render(imagery.EnuSquare(self.frame, -512.0, -512.0, 1024.0), 1024)
        self.assertIn("md6in", used)
        self.assertIn("naipusda", used)
        # far from Maryland: never asked
        n = len(self.requests)
        far = g.EnuFrame(LAT0, LON0)        # California
        im.warm(far, [(0.0, 0.0)], 300.0, 1.0)
        for _ in range(100):
            with im._warm_cv:
                if all(im._warm_done(k) for k in im._warm_want):
                    break
            time.sleep(0.02)
        self.assertFalse([r for r in self.requests[n:] if r[0] == "md6in"])

    def test_regional_source_never_probed_outside_its_area(self):
        """A regional source's coverage probe is not fetched for a tile outside its bounds (2026-10-15: Vermont,
        Ohio, NJ ... servers got hundreds of probe requests from a session in Maryland and Switzerland)."""
        im = imagery.Imagery(self.tmp.name, ("vermont", "usgs"), tone=0.0)      # (nothing may be fetched)
        src = imagery.SOURCES["vermont"]
        z = 17
        x, y = imagery.mercator_px(np.array([39.29]), np.array([-76.61]), z)       # Baltimore
        key = (src, z, int(x[0]) // imagery.TILE, int(y[0]) // imagery.TILE)
        with im._lock:
            self.assertEqual(im._probe_status(key), "outside")
        self.assertFalse(im._inflight)
        self.assertFalse(imagery.range_in_bounds(src, z, key[2], key[2] + 3, key[3], key[3] + 3))
        x, y = imagery.mercator_px(np.array([44.26]), np.array([-72.58]), z)       # Montpelier
        self.assertTrue(imagery.range_in_bounds(src, z, int(x[0]) // imagery.TILE, int(x[0]) // imagery.TILE,
                                                int(y[0]) // imagery.TILE, int(y[0]) // imagery.TILE))

    def test_colours_from_the_chain(self):
        """A rendered NAIP texture keeps its detail but takes the next source's large-scale colour (no seam
        against far tiles in USGS colours)."""
        im = self.make()
        self.assertEqual(self.warm(im, [(128.0, 128.0)]), [])
        rgb, used = im.render(self.frame, 0.0, 0.0, 256.0, 256)
        raw, _ = im._render(imagery.EnuSquare(self.frame, 0.0, 0.0, 256.0), 256)
        ref, _ = im._render(imagery.EnuSquare(self.frame, 0.0, 0.0, 256.0), 256, None, skip_lazy=True)
        self.assertEqual(set(used), {"naip"})
        far, near = np.abs(raw.mean((0, 1)) - ref.mean((0, 1))), np.abs(rgb.mean((0, 1)) - ref.mean((0, 1)))
        self.assertGreater(far.max(), 50)
        self.assertTrue((near < 0.35 * far + 2).all(), (near, far))                # USGS's colour (the gain clip
        # stops the extreme fake blue short) ...
        hi = lambda a: np.abs(np.diff(a.astype(float), axis=1)).mean()
        self.assertGreater(hi(rgb), 0.5 * hi(raw))                                  # ... NAIP's detail
        same = imagery.match_colours(raw, raw, 10)
        self.assertTrue((same == raw).all(), "matching an image to itself changes nothing")

    def test_fetch_lazy_fetches_what_a_render_would_skip(self):
        # the roofs' photo (buildings.roof_photo online): a render reads a lazy tile from disk only, so its lazy tiles
        # are fetched first, in the calling thread, as demand requests; once each, then nothing more to fetch
        im = self.make()
        self.assertFalse(im.lazy_ready(self.frame, 0.0, 0.0, 256.0, 256))
        kinds = []
        get = im.fetcher.get
        im.fetcher.get = lambda url, kind="demand", **kw: (kinds.append(kind) if "bbox=" in url else None) or \
            get(url, kind=kind, **kw)     # (the exports' kinds: not the coverage probes' background requests)
        n = im.fetch_lazy(self.frame, 0.0, 0.0, 256.0, 256)
        self.assertGreater(n, 0)
        self.assertTrue(kinds and set(kinds) == {"demand"}, kinds)
        self.assertTrue(im.lazy_ready(self.frame, 0.0, 0.0, 256.0, 256))
        rgb, used = im.render(self.frame, 0.0, 0.0, 256.0, 256)
        self.assertEqual(set(used), {"naip"})
        asked = len(self.requests)
        self.assertEqual(im.fetch_lazy(self.frame, 0.0, 0.0, 256.0, 256), 0, "on disk: nothing again")
        self.assertEqual(len(self.requests), asked)
        kinds.clear()
        with im.urgent():               # (a tile round the car: urgent_photos)
            im.fetch_lazy(self.frame, 3000.0, 0.0, 256.0, 256)
        self.assertTrue(kinds and set(kinds) == {"urgent"})
        self.assertEqual(getattr(im._local, "kind", "demand"), "demand", "the thread's kind put back")

    def test_lazy_ready(self):
        im = self.make()
        self.assertFalse(im.lazy_ready(self.frame, 0.0, 0.0, 256.0, 256))
        self.assertTrue(im.lazy_ready(self.frame, 0.0, 0.0, 256.0, 64), "4 m texels: no NAIP zoom")
        self.assertEqual(self.warm(im, [(128.0, 128.0)]), [])
        self.assertTrue(im.lazy_ready(self.frame, 0.0, 0.0, 256.0, 256))
        self.assertFalse(im.lazy_ready(self.frame, 5000.0, 0.0, 256.0, 256), "elsewhere: not fetched")

    def test_warm_fetches_ahead(self):
        im = self.make()
        self.assertEqual(self.warm(im, [(0.0, 0.0), (3000.0, 0.0)]), [])
        parents = {r for r in self.requests if r[0] == "naip"}
        self.assertGreaterEqual(len(parents), 2)            # both ends of the path
        _, used = im.render(self.frame, 3000.0, 0.0, 256.0, 256)
        self.assertEqual(set(used), {"naip"})               # on disk before any render


class GutterTest(unittest.TestCase):
    """Tile textures carry a border of real imagery (the engine's sampler wraps)."""

    def test_footprint_maps_to_inner_texels(self):
        for px in (64, 256, 512):
            g = imagery.gutter(px)
            self.assertTrue(1 <= g <= 8)
            x0, y0, size = imagery.gutter_square(1000.0, -64.0, 64.0, px)
            t = size / px
            # the footprint [1000, 1064] covers texels g .. px - g exactly
            self.assertAlmostEqual(1000.0 - x0, g * t, places=9)
            self.assertAlmostEqual(x0 + size - 1064.0, g * t, places=9)
            self.assertAlmostEqual(-64.0 - y0, g * t, places=9)
            # UV0 of a footprint point = its position in the rendered square
            for f in (0.0, 0.3, 1.0):
                u = float(imagery.gutter_uv(f, px))
                self.assertAlmostEqual(u * size + x0, 1000.0 + f * 64.0, places=9)
            self.assertGreater(float(imagery.gutter_uv(0.0, px)), 0.5 / px)        # off the wrap seam
            self.assertLess(float(imagery.gutter_uv(1.0, px)), 1 - 0.5 / px)

    def _serve_all(self, name, z, x, y):
        return 200, png(background(z, x, y))

    def _with_gutter_fetch(self, on, fn):
        old = imagery.GUTTER_FETCH
        imagery.GUTTER_FETCH = on
        try:
            return fn()
        finally:
            imagery.GUTTER_FETCH = old

    def test_merc_tile_asks_only_its_own_photo_tile(self):
        # a global far tile's footprint ends on photo tile edges: its gutter asks for no photo of its own (before: the
        # 8 tiles round it); the footprint's texels are the same, the gutter is its edge clamped
        z, x, y = 10, 300, 400
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            new = FakeNet(d1, self._serve_all, chain=("s2other",), tone=0.0)
            old = FakeNet(d2, self._serve_all, chain=("s2other",), tone=0.0)
            for px in (128, 256, 512):
                gp = imagery.gutter(px)
                new.requests.clear()
                old.requests.clear()
                a, used = new.render_merc(z, x, y, px)
                b, _ = self._with_gutter_fetch(True, lambda: old.render_merc(z, x, y, px))
                zs = {r[1] for r in new.requests}
                self.assertEqual(len(zs), 1)
                dz = zs.pop() - z
                k = 2 ** max(dz, 0)
                want = sorted((x * k + i, y * k + j) for i in range(k) for j in range(k)) if dz >= 0 else \
                    [(x >> -dz, y >> -dz)]
                self.assertEqual(sorted(r[2:] for r in new.requests), want)
                self.assertGreater(len(old.requests), len(new.requests))
                np.testing.assert_array_equal(a[gp:-gp, gp:-gp], b[gp:-gp, gp:-gp])
                if dz >= 0:     # (at 128 px the photo tile is its parent's: the gutter's inner sides are in it)
                    np.testing.assert_array_equal(a[:gp, gp:-gp], np.broadcast_to(a[gp, gp:-gp],
                                                                                 (gp, px - 2 * gp, 3)))
                    np.testing.assert_array_equal(a[gp:-gp, -gp:], np.broadcast_to(a[gp:-gp, -gp - 1:-gp],
                                                                                    (px - 2 * gp, gp, 3)))
                self.assertEqual(set(used), {"s2other"})
                # neighbours on hand (fetched before): the gutter takes them, as before
                new.tiles([r[1:] and (imagery.SOURCES[r[0]],) + r[1:] for r in old.requests])
                new.requests.clear()
                c, _ = new.render_merc(z, x, y, px)
                self.assertEqual(new.requests, [])
                np.testing.assert_array_equal(c, b)

    def test_enu_gutter_across_a_tile_edge(self):
        # an anchor tile whose gutter crosses a photo tile's edge but whose footprint does not: the prefetch, the
        # fetch and the render ask for the footprint's tiles alone, and its texels are those of the old render
        f = g.EnuFrame(LAT0, LON0)
        z = 16
        tx = int((LON0 + 180.0) / 360.0 * 2 ** z) + 1
        e_b, _, _ = f.geodetic_to_enu(LAT0, tx * 360.0 / 2 ** z - 180.0, 0.0)
        px = 256
        sq = imagery.gutter_square(float(e_b) + 1.0, -32.0, 64.0, px)
        gp = imagery.gutter(px)
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            new = FakeNet(d1, self._serve_all, chain=("usgs",), tone=0.0)
            old = FakeNet(d2, self._serve_all, chain=("usgs",), tone=0.0)
            for _ in range(3):              # (the coverage probes first)
                new.prefetch(f, *sq, px, gutter=True)
                new.pool.shutdown(wait=True)
                new.pool = futures.ThreadPoolExecutor(4)
            pre = sorted(r for r in new.requests if r[1] == z)
            self.assertTrue(pre and all(r[2] >= tx for r in pre), pre)
            n = len(new.requests)
            a, _ = new.render(f, *sq, px, gutter=True)
            self.assertEqual(new.requests[n:], [])          # nothing the prefetch did not ask
            b, _ = self._with_gutter_fetch(True, lambda: old.render(f, *sq, px, gutter=True))
            self.assertTrue(any(r[1] == z and r[2] < tx for r in old.requests))
            np.testing.assert_array_equal(a[gp:-gp, gp:-gp], b[gp:-gp, gp:-gp])
            self.assertTrue(new.fetch_needed(f, *sq, px, gutter=True))
            self.assertEqual(new.requests[n:], [])

    def test_prefetch_goes_past_an_out_of_area_regional_source(self):
        # a regional tile cache first in the chain (Connecticut's from z16) whose box misses the square: the prefetch
        # carries on to the source render draws from (before: it ended there, no z16+ texture was ever prefetched)
        f = g.EnuFrame(LAT0, LON0)
        old = imagery.PREFETCH_STOP_REGIONAL
        imagery.PREFETCH_STOP_REGIONAL = False      # (BNGE_PREFETCH_PAST_REGIONAL=1)
        self.addCleanup(setattr, imagery, "PREFETCH_STOP_REGIONAL", old)
        with tempfile.TemporaryDirectory() as d:
            im = FakeNet(d, self._serve_all, chain=("czechia", "usgs"), tone=0.0)
            sq = imagery.gutter_square(0.0, 0.0, 256.0, 256)
            for _ in range(3):              # (the coverage probes first)
                im.prefetch(f, *sq, 256, soon=True, gutter=True)
                im.pool.shutdown(wait=True)
                im.pool = futures.ThreadPoolExecutor(4)
            self.assertTrue([r for r in im.requests if r[0] == "usgs" and r[1] == 16])
            self.assertFalse([r for r in im.requests if r[0] == "czechia"])

    def test_one_hosts_queue_never_holds_anothers(self):
        # imagery's fetch threads are per photo host: a host whose tiles wait (its rate) keeps no other's queued
        pools = imagery.HostPools(1, "t")
        pools._one = False                  # (BNGE_IMG_HOST_POOLS=1)
        gate = threading.Event()
        try:
            for _ in range(3):
                pools.of("ign").submit(gate.wait, 5.0)
            self.assertEqual(pools.of("eox").submit(lambda: 7).result(timeout=2.0), 7)
        finally:
            gate.set()
            pools.shutdown(wait=True)

    def test_shape_uv_inset(self):
        import farfield as ff
        import cdae
        frame = g.EnuFrame(36.0, -118.0)

        class Flat:
            def sample(self, lat, lon, zoom, progress=None):
                return np.zeros(np.shape(lat))
        tile = ff.Tile(-2, 0, 0)
        b = ff.build_tile(frame, Flat(), tile, 15, 1 / 64, with_sink=False)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.cdae")
            ff.write_built(path, b, "cdae", material="m", textured=True, tex_px=256)
            m = cdae.mesh_arrays(cdae.read(path)["meshes"][0])
        local = m["verts"].astype(np.float64)[:, :2] / tile.size
        np.testing.assert_allclose(m["tverts"][:, 0], imagery.gutter_uv(local[:, 0], 256), atol=1e-6)
        np.testing.assert_allclose(m["tverts"][:, 1], 1 - imagery.gutter_uv(local[:, 1], 256), atol=1e-6)


class ToneTest(unittest.TestCase):
    def test_lut(self):
        self.assertTrue((imagery.tone_lut(0.0) == np.arange(256)).all())
        lut = imagery.tone_lut(1.0).astype(int)
        self.assertTrue((np.diff(lut) >= 0).all())
        self.assertEqual((lut[0], lut[255]), (15, 230))
        self.assertLessEqual(abs(lut[128] - 128), 2)
        self.assertTrue((np.diff(imagery.tone_lut(3.0).astype(int)) >= 0).all())


def bc1_decode(data, w, h):
    """Minimal BC1 (DXT1) decoder for the tests: RGB [h, w, 3] float."""
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    blocks = np.frombuffer(data, np.uint8).reshape(bh * bw, 8)
    c0 = blocks[:, 0].astype(np.uint32) | (blocks[:, 1].astype(np.uint32) << 8)
    c1 = blocks[:, 2].astype(np.uint32) | (blocks[:, 3].astype(np.uint32) << 8)
    idx = (blocks[:, 4].astype(np.uint32) | (blocks[:, 5].astype(np.uint32) << 8)
           | (blocks[:, 6].astype(np.uint32) << 16) | (blocks[:, 7].astype(np.uint32) << 24))

    def rgb565(c):
        return np.stack([(c >> 11 & 31) * 255 / 31, (c >> 5 & 63) * 255 / 63, (c & 31) * 255 / 31], -1)
    p0, p1 = rgb565(c0), rgb565(c1)
    four = (c0 > c1)[:, None]
    pal = np.stack([p0, p1, np.where(four, (2 * p0 + p1) / 3, (p0 + p1) / 2),
                    np.where(four, (p0 + 2 * p1) / 3, 0.0)], 1)              # (n, 4, 3)
    sel = (idx[:, None] >> (2 * np.arange(16, dtype=np.uint32))) & 3          # (n, 16)
    px = np.take_along_axis(pal, sel[:, :, None].astype(np.int64), 1)        # (n, 16, 3)
    img = px.reshape(bh, bw, 4, 4, 3).transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 3)
    return img[:h, :w]


import genground  # noqa: E402


@mock.patch.object(genground, "ON", False)      # (the 1 m photos' path, BNE_GEN_GROUND=off)
class LazyStateTest(ImageryCase):
    """imagery.lazy_state / fetch_lazy (the roofs' photo, buildings.roof_photo_final): each lazy tile decided by itself
    (on disk, or known to hold nothing), not by its export parent's last child; an evicted tile and an expired miss
    asked again; the expiry of the "nothing there" answers that decide."""
    LAT, LON = 39.2834, -76.5934

    def setUp(self):
        super().setUp()
        self.frame = g.EnuFrame(self.LAT, self.LON)
        missindex.reset_memo()

    def tearDown(self):
        missindex.reset_memo()
        super().tearDown()

    def make(self, usda_black=lambda i, j: False, naip_black=lambda i, j: False):
        """naipusda then naip (both lazy exports, 4 x 4 tiles a parent) then usgs; usda_black(i, j) / naip_black: the
        parent's child (i, j) black (no flights there: a miss)."""
        def serve_export(z, x, y, size, name):
            n = size // 256
            a = np.zeros((size, size, 3), np.uint8) + np.array((90, 120, 60) if name == "naip" else (60, 90, 120),
                                                               np.uint8)
            a[::2, ::2] += 3
            black = usda_black if name == "naipusda" else naip_black
            for j in range(n):
                for i in range(n):
                    if black(i, j):
                        a[j * 256:(j + 1) * 256, i * 256:(i + 1) * 256] = 0
            b = io.BytesIO()
            Image.fromarray(a).save(b, "JPEG", quality=95)
            return 200, b.getvalue()

        def serve_xyz(name, z, x, y):
            a = np.zeros((256, 256, 3), np.uint8) + np.array((200, 30, 30), np.uint8)
            a[::2, ::2] += 6
            return 200, png(a)
        self.requests = []
        net = netfetch.Fetcher(transport=ExportTransport(serve_export, serve_xyz, self.requests, by_name=True),
                               sleep=lambda s: None, policies=FAST)
        return imagery.Imagery(self.tmp.name, ("naipusda", "naip", "usgs"), fetcher=net, tone=0.0)

    def exports(self, name=None):
        return [r for r in self.requests if r[1] == 15 and (name is None or r[0] == name)]

    def square(self):
        return self.frame, 0.0, 0.0, 256.0, 256

    def test_mixed_children_decided_one_by_one(self):
        # USDA's parents hold data in their east half only, the last child among them: by the last child the parent
        # looked done and NAIP was never asked for the west half; per tile, NAIP is asked where USDA has nothing
        im = self.make(usda_black=lambda i, j: i < 2)
        im.fetch_lazy(*self.square())
        self.assertTrue(self.exports("naipusda"))
        kids = [k for s, z, k in im._lazy_children(*self.square()) if s.name == "naipusda"][0]
        if any(tx % 4 < 2 for tx, ty in kids):
            self.assertTrue(self.exports("naip"), "NAIP for USDA's empty tiles")
        resolved, expiry, todo = im.lazy_state(*self.square())
        self.assertTrue(resolved)
        self.assertEqual(todo, [])
        _, used = im.render(*self.square())
        self.assertNotIn("usgs", {k for k, v in used.items() if v > 0.01 * 256 * 256})

    def test_nothing_there_decides_with_its_expiry(self):
        im = self.make(usda_black=lambda i, j: True, naip_black=lambda i, j: True)
        t0 = time.time()
        im.fetch_lazy(*self.square())
        resolved, expiry, todo = im.lazy_state(*self.square())
        self.assertTrue(resolved, todo)
        ttl = FAST["apps.geo.fpac.usda.gov"].miss_ttl
        self.assertIsNotNone(expiry)
        self.assertAlmostEqual(expiry, t0 + ttl, delta=120)
        n = len(self.requests)
        self.assertEqual(im.fetch_lazy(*self.square()), 0, "decided: nothing asked again")
        self.assertEqual(len(self.requests), n)

    def test_an_evicted_tile_is_fetched_again(self):
        im = self.make()
        im.fetch_lazy(*self.square())
        self.assertTrue(im.lazy_state(*self.square())[0])
        src, z, kids = im._lazy_children(*self.square())[0]
        tx, ty = kids[0]
        last = (1 << src.export) - 1
        if (tx | last, ty | last) == (tx, ty):
            tx, ty = kids[-1]
        os.remove(im._paths(src, z, tx, ty)[0])         # (the cache cap: one tile, not its parent's last)
        resolved, _e, todo = im.lazy_state(*self.square())
        self.assertFalse(resolved)
        self.assertEqual(todo, [(src, z, tx, ty)])
        n = len(self.exports())
        self.assertEqual(im.fetch_lazy(*self.square()), 1)
        self.assertEqual(len(self.exports()), n + 1)
        self.assertTrue(os.path.exists(im._paths(src, z, tx, ty)[0]))
        self.assertTrue(im.lazy_state(*self.square())[0])

    def test_an_expired_miss_reused_while_its_host_is_down_bounds_a_later_source_s_photo(self):
        # (review of 172d8032: an expired preferred miss reused while its host could not be asked decided with no expiry,
        # so a later source's photo was kept for good and the preferred source's return never seen)
        from unittest import mock
        import buildings
        im = self.make()
        src, z, kids = im._lazy_children(*self.square())[0]
        ttl = FAST["apps.geo.fpac.usda.gov"].miss_ttl
        missindex.record([im._paths(src, z, tx, ty)[1] for tx, ty in kids], t=time.time() - ttl - 3600)
        missindex.reset_memo()
        br = im.fetcher.host("apps.geo.fpac.usda.gov").breaker
        br.trip(600.0)
        t0 = time.time()
        st = im._child_state(src, z, *kids[0])
        self.assertEqual(st[0], "none")
        self.assertAlmostEqual(st[1], t0 + imagery.UNAVAILABLE_RETRY_S, delta=60)
        im.fetch_lazy(*self.square())
        self.assertFalse(self.exports("naipusda"), "not asked while down")
        self.assertTrue(self.exports("naip"), "the later source fills in")
        resolved, expiry, _todo = im.lazy_state(*self.square())
        self.assertTrue(resolved)
        self.assertAlmostEqual(expiry, t0 + imagery.UNAVAILABLE_RETRY_S, delta=60)
        with mock.patch.object(buildings, "_photo_sources", return_value=("naipusda", "naip")), \
                mock.patch.object(buildings, "_photo_reader_live", return_value=im):
            ph, final, until = buildings.roof_photo_final(self.frame, 8.0, 8.0, 248.0, 248.0, self.tmp.name, True)
        self.assertIsNotNone(ph, "the later source's photo")
        self.assertTrue(final)
        self.assertIsNotNone(until, "kept only until the preferred source is asked again")
        self.assertLessEqual(until, time.time() + imagery.UNAVAILABLE_RETRY_S + 60)

    def test_map_tile_under_a_down_host_s_expired_miss_is_a_stand_in_until_it_recovers(self):
        # (review of a9a978a9: the map tile from a later source under an expiring "nothing there" was written as the
        # tile for good, and the mod never asked for it again)
        import maptiles
        im = self.make()
        src, z, kids = im._lazy_children(*self.square())[0]
        self.assertEqual(src.name, "naipusda")
        ttl = FAST["apps.geo.fpac.usda.gov"].miss_ttl
        missindex.record([im._paths(src, z, tx, ty)[1] for tx, ty in kids], t=time.time() - ttl - 3600)
        missindex.reset_memo()
        br = im.fetcher.host("apps.geo.fpac.usda.gov").breaker
        br.trip(600.0)
        t0 = time.time()
        tx, ty = kids[0]
        mt = maptiles.MapTiles(im)
        _, name, final, until = mt.tile(z, tx, ty)
        self.assertEqual(name, "naip", "the later source fills in")
        self.assertFalse(final, "a stand-in: the preferred source may come back")
        self.assertAlmostEqual(until, t0 + imagery.UNAVAILABLE_RETRY_S, delta=60)
        self.assertFalse(self.exports("naipusda"), "not asked while down")
        from unittest import mock
        with mock.patch.object(br, "clock", return_value=br.open_until):
            self.assertEqual(br.allow()[:2], (True, True))
            self.assertTrue(br.success())
        _, name, final, until = mt.tile(z, tx, ty)
        self.assertEqual((name, final, until), ("naipusda", True, None), "asked again: its photo is the tile")
        self.assertTrue(self.exports("naipusda"))

    def test_an_expired_outside_probe_is_asked_again_and_recovered_coverage_used(self):
        # (review of 6cbcfd2b: a probe's 404 kept in memory as None for the process's life, and "outside" renewed with
        # a fresh deadline at every look; now its own deadline, and once past it the probe is fetched again)
        state = {"usgs": 404, "now": time.time()}

        def serve_export(z, x, y, size, name):
            a = np.zeros((size, size, 3), np.uint8) + np.array((90, 120, 60), np.uint8)
            a[::2, ::2] += 3
            b = io.BytesIO()
            Image.fromarray(a).save(b, "JPEG", quality=95)
            return 200, b.getvalue()

        def serve_xyz(name, z, x, y):
            if state["usgs"] != 200:
                return state["usgs"], b""
            a = np.zeros((256, 256, 3), np.uint8) + np.array((200, 30, 30), np.uint8)
            a[::2, ::2] += 6
            return 200, png(a)
        self.requests = []
        net = netfetch.Fetcher(transport=ExportTransport(serve_export, serve_xyz, self.requests, by_name=True),
                               sleep=lambda s: None, policies=FAST, wall=lambda: state["now"])
        im = imagery.Imagery(self.tmp.name, ("naip", "usgs"), fetcher=net, tone=0.0)

        def settle():
            for _ in range(200):
                with im._lock:
                    if not im._inflight:
                        return
                time.sleep(0.02)
        src, z, kids = im._lazy_children(*self.square())[0]
        tx, ty = kids[0]
        for _ in range(4):                      # (the probes fetched: z10, then z12)
            st = im._child_state(src, z, tx, ty)
            settle()
        st = im._child_state(src, z, tx, ty)
        self.assertEqual(st[0], "none", "the probe says outside")
        ttl = FAST["basemap.nationalmap.gov"].miss_ttl
        self.assertAlmostEqual(st[1], time.time() + ttl, delta=120, msg="the probe's own deadline")
        first = st[1]
        state["now"] += ttl / 2
        self.assertEqual(im._child_state(src, z, tx, ty), ("none", first), "not renewed at a later look")
        probes = len([r for r in self.requests if r[0] == "usgs"])
        state["usgs"], state["now"] = 200, first + 10       # (coverage there now, and the 404 expired)
        st = im._child_state(src, z, tx, ty)
        self.assertEqual(st[0], "todo", "undecided while the probe is asked again")
        for _ in range(4):
            settle()
            im._child_state(src, z, tx, ty)
        settle()
        self.assertGreater(len([r for r in self.requests if r[0] == "usgs"]), probes, "the probe asked again")
        self.assertEqual(im._child_state(src, z, tx, ty)[0], "todo", "covered: the tile itself to fetch")
        im.fetch_lazy(*self.square())
        self.assertTrue([r for r in self.requests if r[0] == "naip"], "the recovered source asked")
        self.assertEqual(im._child_state(src, z, tx, ty), ("data", None))
        _, used = im.render(*self.square())
        self.assertIn("naip", used)

    def test_an_expired_miss_is_asked_again(self):
        im = self.make()
        src, z, kids = im._lazy_children(*self.square())[0]
        ttl = FAST["apps.geo.fpac.usda.gov"].miss_ttl
        old = time.time() - ttl - 3600
        missindex.record([im._paths(src, z, tx, ty)[1] for tx, ty in kids], t=old)
        missindex.reset_memo()
        resolved, _e, todo = im.lazy_state(*self.square())
        self.assertFalse(resolved, "an expired miss decides nothing")
        self.assertEqual({k[0].name for k in todo}, {"naipusda"})
        im.fetch_lazy(*self.square())
        self.assertTrue(self.exports("naipusda"), "asked again")
        self.assertTrue(all(os.path.exists(im._paths(src, z, tx, ty)[0]) for tx, ty in kids), "its photo now")
        self.assertTrue(im.lazy_state(*self.square())[0])
        # (a miss within its time decides, with its expiry)
        im2_dir = tempfile.TemporaryDirectory()
        try:
            self.tmp, keep = im2_dir, self.tmp
            im2 = self.make()
            recent = time.time() - 3600
            missindex.record([im2._paths(src, z, tx, ty)[1] for tx, ty in kids], t=recent)
            missindex.reset_memo()
            st = [im2._child_state(src, z, tx, ty) for tx, ty in kids]
            self.assertTrue(all(s == "none" and abs(e - (recent + ttl)) < 2 for s, e in st), st)
        finally:
            self.tmp = keep
            self.stop_imagery()
            im2_dir.cleanup()


class DdsTest(unittest.TestCase):
    def test_mips_linear_light(self):
        # a black / white checker averages to the linear mid grey (186 in sRGB), not 128
        rgb = np.zeros((8, 8, 3), np.uint8)
        rgb[0::2, 0::2] = rgb[1::2, 1::2] = 255
        lv = imagery.mip_arrays(rgb)
        self.assertEqual([a.shape[0] for a in lv], [8, 4, 2, 1])
        self.assertTrue(180 <= int(lv[1][1, 1, 0]) <= 192, int(lv[1][1, 1, 0]))
        flat = np.full((16, 16, 3), 90, np.uint8)
        self.assertTrue(all(int(np.abs(a.astype(int) - 90).max()) <= 1 for a in imagery.mip_arrays(flat)),
                        "a flat image stays flat (the sharpening adds no ringing)")

    def test_dxt1_with_full_mip_chain(self):
        n = 128
        # smooth, imagery-like content (BC1 is lossy; this tests the chain, not the encoder)
        low = (np.random.default_rng(5).random((8, 8, 3)) * 100 + 60).astype(np.uint8)
        rgb = np.asarray(Image.fromarray(low, "RGB").resize((n, n), Image.BICUBIC))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.dds")
            size = imagery.write_dds(path, rgb)
            data = Path(path).read_bytes()
            self.assertEqual(size, len(data))
            w, h, mips, fourcc, sizes = imagery.read_dds_info(data)
            self.assertEqual((w, h, mips, fourcc), (n, n, 8, b"DXT1"))     # 128 .. 1
            self.assertEqual(len(data), imagery.DDS_HEADER + sum(sizes))
            self.assertEqual(sizes[0], n * n // 2)
            caps = int.from_bytes(data[108:112], "little")
            self.assertTrue(caps & imagery.DDSCAPS_MIPMAP and caps & imagery.DDSCAPS_COMPLEX)
            with Image.open(path) as im:                                    # a standard reader accepts it
                self.assertEqual(im.size, (n, n))
            # level k is the BC1 encoding (ISPC's, earthfast bc1fast.rs) of mip_arrays' level k (linear light,
            # sharpened; in integers: within one sRGB step of it) ...
            off = imagery.DDS_HEADER
            ef = imagery.fast._ef
            ints = [rgb] + list(ef.mip_levels_fast(rgb, imagery._TO_LIN, float(imagery.MIP_SHARPEN)))
            for k, (sz, lv, iv) in enumerate(zip(sizes, imagery.mip_arrays(rgb), ints)):
                self.assertLessEqual(int(np.abs(lv.astype(int) - iv.astype(int)).max()), 1, k)
                self.assertEqual(data[off:off + sz], ef.bc1_encode_fast(np.ascontiguousarray(iv)), k)
                off += sz
            # ... and decodes to the image (row 0 first, as the source image)
            got = bc1_decode(data[imagery.DDS_HEADER:imagery.DDS_HEADER + sizes[0]], n, n)
            self.assertLess(np.abs(got - rgb).mean(), 4.0)
            last = bc1_decode(data[-8:], 1, 1)[0, 0]
            lin_mean = ((rgb.reshape(-1, 3) / 255.0) ** 2.2).mean(0) ** (1 / 2.2) * 255.0
            np.testing.assert_allclose(last, lin_mean, atol=6.0)        # the linear-light mean, one RGB565 step

    def test_sizes(self):
        for px, want in ((512, 128 + sum(max(1, (512 >> k) // 4) ** 2 * 8 for k in range(10))),
                         (256, 128 + sum(max(1, (256 >> k) // 4) ** 2 * 8 for k in range(9)))):
            self.assertEqual(len(imagery.encode_dds(np.zeros((px, px, 3), np.uint8))), want)

    def test_srgb_tag(self):
        """The far tiles' sRGB tag (FAR_SRGB): the same BC1 blocks under a DX10 header, BC1_UNORM_SRGB (72)."""
        import struct
        rgb = (np.arange(64 * 64 * 3).reshape(64, 64, 3) % 251).astype(np.uint8)
        plain, tagged = imagery.encode_dds(rgb), imagery.encode_dds(rgb, srgb=True)
        self.assertEqual(plain[84:88], b"DXT1")
        self.assertEqual(tagged[84:88], b"DX10")
        self.assertEqual(struct.unpack_from("<5I", tagged, 128), (72, 3, 0, 1, 0))
        self.assertEqual(tagged[148:], plain[128:], "the blocks themselves unchanged")
        self.assertEqual(tagged[:84], plain[:84])


class PictureDdsTest(unittest.TestCase):
    """A drawn sign face goes out as a DDS (never a PNG the engine's texture cooker takes at run time: it deadlocked the
    game), its sides stretched up to powers of two."""

    def test_any_size_to_a_power_of_two_dds(self):
        import io
        import tempfile
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (300, 70), (10, 60, 160)).save(buf, format="PNG")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "face.color.dds")
            n = imagery.write_picture_dds(p, buf.getvalue())
            with open(p, "rb") as f:
                data = f.read()
        self.assertEqual(n, len(data))
        w, h, mips, fourcc, _ = imagery.read_dds_info(data)
        self.assertEqual((w, h, fourcc), (512, 128, b"DXT1"))
        self.assertGreater(mips, 1)


class NetworkImageryTest(unittest.TestCase):
    """Real sources (a handful of tiles, cached across runs)."""

    def render(self, lat, lon, size=256.0, px=64):
        im = imagery.Imagery(CACHE)
        try:
            return im.render(g.EnuFrame(lat, lon), -size / 2, -size / 2, size, px)
        except imagery.ImageryError as e:
            self.skipTest(f"imagery sources unreachable: {e}")
        finally:
            im.close()

    def test_us_uses_usgs(self):
        rgb, used = self.render(LAT0, LON0)
        self.assertEqual(set(used), {"usgs"})
        self.assertGreater(rgb.std(), 5)

    def test_outside_us_falls_back_to_eox(self):
        rgb, used = self.render(48.0, 70.0)             # Kazakhstan: no regional source either
        self.assertEqual(set(used), {"eox2016"})
        self.assertGreater(rgb.std(), 5)

    def test_open_ocean(self):
        rgb, used = self.render(30.0, -140.0, size=4096.0)
        # EOX's open-sea blue (its sea is the picture, not a blank: e2ff61f5): EOX 2016's
        self.assertTrue(used and set(used) <= {"eox2016"}, used)
        self.assertLess(rgb.reshape(-1, 3).std(0).max(), 2)
        self.assertGreater(int(rgb[..., 2].mean()), int(rgb[..., 0].mean()))


class LatLonBboxTest(unittest.TestCase):
    def test_wms_4326_box(self):
        """A WMS without Web Mercator gets the tile's extent as south,west,north,east in degrees (WMS 1.3.0)."""
        s, w, n, e = map(float, imagery.lat_lon_bbox(imagery.mercator_bbox(15, 18296, 10771)).split(","))
        self.assertLess(s, n)
        self.assertLess(w, e)
        self.assertAlmostEqual(w, 18296 / 2 ** 15 * 360 - 180, places=6)
        self.assertTrue(52.0 < s < 52.5 and 20.9 < w < 21.1, "Warsaw")
        self.assertIn("{bbox4326}", imagery.SOURCES["poland"].url)



class GermanStatesTest(unittest.TestCase):
    """The German states' orthophoto services (imagery_regional.REGIONAL: all 16 states): each well-formed, a city
    state before the state whose box holds it, Hamburg's own 2024 flight pinned."""
    STATES = ("de_bayern", "de_nrw", "de_bw", "de_hamburg", "de_bremen", "de_nds", "de_berlin", "de_hessen", "de_sh",
              "de_mv", "de_bb", "de_st", "de_sn", "de_th", "de_saarland", "de_rp")

    def test_entries(self):
        import imagery_regional as r
        self.assertEqual(sorted(n for n in r.REGIONAL if n.startswith("de_")), sorted(self.STATES))
        for n in self.STATES:
            url, attr, (s, w, n_, e), kind, leaf = r.REGIONAL[n]
            self.assertEqual(kind, "export", n)
            self.assertTrue(url.startswith("https://") and url.endswith(r.WMS) and "LAYERS=" in url, n)
            self.assertTrue(47.0 < s < n_ < 55.5 and 5.5 < w < e < 15.5, n)
            self.assertTrue(attr.isascii() and attr, n)
            self.assertIsInstance(leaf, bool)
            self.assertIn(n, r.PLACE)
            src = imagery.SOURCES[n]
            self.assertEqual((src.export, src.lazy, src.nodata, src.min_zoom), (2, True, "white", 17), n)
            self.assertIn(n, imagery.DEFAULT_CHAIN)

    def test_order(self):
        """A source's box holding another state: the smaller one first (where it has nothing, white, the next one
        fills in; the larger one's service paints its own state only)."""
        chain = list(imagery.DEFAULT_CHAIN)
        for first, then in (("de_hamburg", "de_nds"), ("de_bremen", "de_nds"), ("de_hamburg", "de_sh"),
                            ("de_berlin", "de_bb"), ("de_saarland", "de_rp")):
            self.assertLess(chain.index(first), chain.index(then), (first, then))

    def test_each_states_credit_shown(self):
        # (review of #1542) each state's own wording: in the app's credit line (hello.attribution: the settings page,
        # and the data credits overlay's full label) and in CREDITS.md
        import credits
        md = (Path(__file__).resolve().parents[2] / "CREDITS.md").read_text(encoding="utf-8")
        line = imagery.ATTRIBUTION
        for n in self.STATES:
            attr = imagery.SOURCES[n].attribution
            self.assertIn(attr, line, n)
            self.assertEqual(credits.full_label(f"img:{n}"), attr, n)
            self.assertIn(f"img:{n}", credits.SHORT, n)
            self.assertIn(attr, md, n)

    def test_hamburg_pinned_to_its_2024_flight(self):
        # (its time series also holds Pleiades 2022 and Maxar 2023 under closed licences)
        self.assertIn("&TIME=2024&", imagery.SOURCES["de_hamburg"].url)

    def test_margin_only_where_a_mark_is_burnt_in(self):
        import imagery_regional as r
        self.assertEqual(set(r.MARGIN), {"de_mv"})
        self.assertEqual({n for n, s in imagery.SOURCES.items() if s.margin}, {"de_mv"})


class ExportMarginTest(ImageryCase):
    """Source.margin (M-V burns "(c) GeoBasis-DE/M-V" into the top-left corner of every GetMap answer): the request
    reaches margin px past the parent's top and left edges and that strip is cut off before the split; a source
    without one asks for the parent's box at 1024 px as before."""
    BOX = re.compile(r"BBOX=([-\d.]+),([-\d.]+),([-\d.]+),([-\d.]+)&WIDTH=(\d+)&HEIGHT=(\d+)")

    def serve(self, url, headers, timeout):
        x0, y0, x1, y1, w, h = (float(v) for v in self.BOX.search(url).groups())
        self.asked.append((x0, y0, x1, y1, int(w), int(h)))
        n = int(w)
        i = np.arange(n)
        a = np.empty((n, n, 3), np.uint8)
        a[..., 0] = 60 + i[None, :] % 50
        a[..., 1] = 80 + i[:, None] % 50
        a[..., 2] = 90
        a[:12, :100] = (255, 0, 0)              # the burnt-in copyright, whatever the size
        a[-8:, -8:] = (0, 0, 250)               # a mark at the box's bottom-right corner
        b = io.BytesIO()
        Image.fromarray(a).save(b, "JPEG", quality=98)      # (the format the WMS asks for: export_format)
        return 200, {}, b.getvalue()

    def fetch(self, name, lat, lon):
        self.asked = []
        transport = mock.Mock()
        transport.request.side_effect = self.serve
        net = netfetch.Fetcher(transport=transport, sleep=lambda s: None, policies=FAST)
        im = imagery.Imagery(self.tmp.name, (name,), fetcher=net, tone=0.0)
        src = imagery.SOURCES[name]
        fx, fy = imagery.mercator_px(np.array([lat]), np.array([lon]), 17)
        x, y = int(fx[0]) // imagery.TILE & ~3, int(fy[0]) // imagery.TILE & ~3     # a parent's top-left child
        tiles = {}
        for j in range(4):
            for i in range(4):
                b = im.raw(src, 17, x + i, y + j)
                tiles[i, j] = np.asarray(Image.open(io.BytesIO(b)).convert("RGB")).astype(int)
        return src, imagery.mercator_bbox(15, x >> 2, y >> 2), tiles

    def test_corner_mark_cut_off(self):
        src, mb, tiles = self.fetch("de_mv", 53.63, 11.41)         # Schwerin
        m = src.margin
        self.assertEqual(len(self.asked), 1, "one request for the parent")
        x0, y0, x1, y1, w, h = self.asked[0]
        self.assertEqual((w, h), (1024 + m, 1024 + m))
        px = (mb[2] - mb[0]) / 1024
        self.assertAlmostEqual(x0, mb[0] - m * px, delta=0.01)    # m px further west and north
        self.assertAlmostEqual(y1, mb[3] + m * px, delta=0.01)
        self.assertAlmostEqual(x1, mb[2], delta=0.01)             # the east and south edges as they were
        self.assertAlmostEqual(y0, mb[1], delta=0.01)
        corner = tiles[0, 0]
        self.assertLess(int((corner[..., 0] - corner[..., 2]).max()), 100, "no red copyright in the corner tile")
        # the served image's texel (m, m) is the parent's top-left one (no shift): the pattern there
        self.assertLessEqual(abs(corner[0, 0, 0] - (60 + m % 50)), 6)
        self.assertLessEqual(abs(corner[0, 0, 1] - (80 + m % 50)), 6)
        self.assertGreater(int(tiles[3, 3][-1, -1, 2]), 200, "the bottom-right corner kept")

    def test_no_margin_as_before(self):
        src, mb, tiles = self.fetch("de_th", 50.98, 11.03)         # Erfurt
        self.assertEqual(src.margin, 0)
        x0, y0, x1, y1, w, h = self.asked[0]
        self.assertEqual((w, h), (1024, 1024))
        for got, want in zip((x0, y0, x1, y1), mb):
            self.assertAlmostEqual(got, want, delta=0.001)
        self.assertGreater(int(tiles[0, 0][0, 0, 0]) - int(tiles[0, 0][0, 0, 2]), 100, "the mark is in this one")


def jpeg_with_size(w, h):
    """A small JPEG whose header says w x h px (its SOF0 frame patched): an answer that would take w * h * 3 bytes to
    decode, without making one."""
    b = io.BytesIO()
    Image.new("RGB", (8, 8), (40, 90, 140)).save(b, "JPEG")
    d = bytearray(b.getvalue())
    i = d.index(bytes((0xFF, 0xC0)))
    d[i + 5:i + 7] = h.to_bytes(2, "big")
    d[i + 7:i + 9] = w.to_bytes(2, "big")
    return bytes(d)


class ExportGuardTest(ImageryCase):
    """An export answer is read up to EXPORT_MAX_BYTES and decoded only when it is the asked format at a sane size
    (review of #1542: a faulty or hostile WMS must not exhaust the server's memory)."""

    def fetch(self, name, lat, lon, body):
        self.asked = []
        transport = mock.Mock()
        transport.request.side_effect = lambda url, headers, timeout: self.asked.append(url) or (200, {}, body)
        net = netfetch.Fetcher(transport=transport, sleep=lambda s: None, policies=FAST)
        im = imagery.Imagery(self.tmp.name, (name,), fetcher=net, tone=0.0)
        src = imagery.SOURCES[name]
        fx, fy = imagery.mercator_px(np.array([lat]), np.array([lon]), 17)
        x, y = int(fx[0]) // imagery.TILE, int(fy[0]) // imagery.TILE
        return im, src, x, y

    def assert_refused(self, name, lat, lon, body, why):
        im, src, x, y = self.fetch(name, lat, lon, body)
        convert = mock.patch.object(Image.Image, "convert", side_effect=AssertionError("decoded"))
        with convert, self.assertRaisesRegex(imagery.ImageryError, why):
            im._download(src, 17, x, y)
        path, miss = im._paths(src, 17, x, y)
        self.assertFalse(os.path.exists(path), "no tile written")
        self.assertFalse(missindex.known(miss), "a refused answer is not a missing tile")

    def test_oversized_body_refused(self):
        body = bytes((0xFF, 0xD8, 0xFF)) + bytes(imagery.EXPORT_MAX_BYTES + 1)
        self.assert_refused("de_th", 50.98, 11.03, body, "past")

    def test_oversized_header_refused_before_decoding(self):
        # (4000 px: under PIL's own decompression bomb limit, past EXPORT_MAX_SIDE)
        self.assert_refused("de_th", 50.98, 11.03, jpeg_with_size(4000, 4000), "4000x4000")

    def test_wrong_format_refused(self):
        self.assert_refused("de_th", 50.98, 11.03, png(np.zeros((1024, 1024, 3))), "PNG where JPEG")

    def test_formats_asked(self):
        self.assertEqual(imagery.export_format(imagery.SOURCES["pt_dgt2021"].url), "PNG")
        for n in ("de_th", "de_mv", "naip", "virginia"):
            self.assertEqual(imagery.export_format(imagery.SOURCES[n].url), "JPEG", n)

    def test_sane_answer_still_split(self):
        b = io.BytesIO()
        Image.new("RGB", (1024, 1024), (40, 90, 140)).save(b, "JPEG")
        im, src, x, y = self.fetch("de_th", 50.98, 11.03, b.getvalue())
        self.assertIsNotNone(im._download(src, 17, x, y))


class WarmRetryTest(ImageryCase):
    """warm()'s thread and a failing source (review of #1542): Hamburg's host failing at a place Lower Saxony's box also
    covers. Lower Saxony's photo there is fetched meanwhile, Hamburg's key is asked again only after its deadline,
    and its failure is not remembered as a missing tile."""
    LAT, LON = 53.55, 10.0              # Hamburg (inside Lower Saxony's box)

    def serve(self, url, headers, timeout):
        name = "de_hamburg" if "hamburg" in url else "de_nds"
        self.asked.append(name)
        if name == "de_hamburg" and self.hamburg_down:
            return 500, {}, b"down"
        b = io.BytesIO()
        Image.new("RGB", (1024, 1024), (40, 90, 140) if name == "de_nds" else (90, 40, 140)).save(b, "JPEG")
        return 200, {}, b.getvalue()

    def make(self):
        self.asked, self.hamburg_down = [], True
        transport = mock.Mock()
        transport.request.side_effect = self.serve
        net = netfetch.Fetcher(transport=transport, sleep=lambda s: None, policies=FAST)
        im = imagery.Imagery(self.tmp.name, ("de_hamburg", "de_nds"), fetcher=net, tone=0.0)
        self.frame = g.EnuFrame(self.LAT, self.LON)
        return im

    def until(self, cond, s=6.0):
        for _ in range(int(s / 0.02)):
            if cond():
                return True
            time.sleep(0.02)
        return False

    def test_failing_first_source_then_healthy_one(self):
        im = self.make()
        im.warm(self.frame, [(0.0, 0.0)], 300.0, 1.0)
        keys = list(im._warm_want)
        ham = [k for k in keys if k[0].name == "de_hamburg"]
        nds = [k for k in keys if k[0].name == "de_nds"]
        self.assertTrue(ham and nds)
        self.assertTrue(self.until(lambda: all(im._warm_done(k) for k in nds)), "Lower Saxony fetched meanwhile")
        self.assertTrue(all(k in im._warm_failed for k in ham))
        time.sleep(0.3)
        n = self.asked.count("de_hamburg")
        time.sleep(0.5)
        self.assertEqual(self.asked.count("de_hamburg"), n, "not asked again before its deadline")
        for k in ham:
            src, z, x, y = k
            last = (1 << src.export) - 1
            self.assertFalse(missindex.known(im._paths(src, z, x | last, y | last)[1]), "transient, not a miss")
        # the deadline passed and the host is back: Hamburg's photo is fetched
        self.hamburg_down = False
        im._warm_host_wait.clear()
        for k in ham:
            im._warm_failed[k] = (1, 0.0)
        with im._warm_cv:
            im._warm_cv.notify()
        self.assertTrue(self.until(lambda: all(im._warm_done(k) for k in ham)), "asked again after the deadline")
        self.assertFalse(any(k in im._warm_failed for k in ham))

    def test_given_up_after_the_last_retry(self):
        im = self.make()
        src = imagery.SOURCES["de_hamburg"]
        key = (src, 17, 0, 0)
        e = imagery.ImageryError("x")
        for _ in imagery.WARM_RETRY_S:
            im._warm_fail(key, e)
        now = time.monotonic()
        self.assertEqual(im._warm_not_before(key, now), math.inf)
        self.assertIsNone(im._warm_not_before(key, now + imagery.WARM_RETRY_S[-1] + 1), "asked again later")
        down = imagery.ImageryError("y", unavailable=True)
        other = (src, 17, 4, 0)
        im._warm_fail(other, down)
        self.assertGreater(im._warm_not_before((src, 17, 8, 0), now) or 0, now, "the host's other keys wait too")


if __name__ == "__main__":
    unittest.main()
