import gc
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dem as demmod  # noqa: E402
import imagery  # noqa: E402

PINNED_LIST = f"{imagery.CDN_BASE}/dem/mapterhorn/{demmod.MT_RELEASE}/download_urls.json"


class TerrariumDecodeTest(unittest.TestCase):
    def test_truncated_lossless_webp_is_rejected(self):
        # A one-pixel sea-level tile. Its odd VP8L chunk requires a final RIFF pad.
        data = bytes.fromhex("524946461c000000574542505650384c0f0000002f000000000710058cfe0722a2ff0100")
        self.assertEqual(demmod.decode_terrarium(data, 1).item(), 0.0)
        with self.assertRaises(OSError):
            demmod.decode_terrarium(data[:-1], 1)


class FlakyDem(demmod.Dem):
    """No network: the first load of every tile fails, later loads succeed."""

    def __init__(self, cache_dir):
        super().__init__(cache_dir, fetch_workers=4)
        self.calls = {}
        self.calls_lock = threading.Lock()

    def _load_tile(self, key):
        with self.calls_lock:
            n = self.calls[key] = self.calls.get(key, 0) + 1
        if n == 1:
            raise IOError(f"simulated fetch failure {key}")
        return np.full((demmod.TILE, demmod.TILE), key[1], np.float32)


class DemCacheTest(unittest.TestCase):
    def test_cached_sample_only_allocates_missing_heights_on_a_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            dem = demmod.Dem(directory)
            self.addCleanup(dem.pool.shutdown)
            key = (16, 10, 20)
            tile = np.zeros((demmod.TILE, demmod.TILE), np.float32)
            dem._lru[key] = tile
            with mock.patch.object(demmod.np, 'full', side_effect=AssertionError('unneeded NaN tile')):
                self.assertIs(dem._cached_sample_tiles([key])[0], tile)
            with mock.patch.object(dem, '_mirror_get', return_value=None), \
                 mock.patch.object(dem, '_cached_raw', return_value=None):
                a, b = dem._cached_sample_tiles([(16, 11, 20), (16, 12, 20)])
            self.assertIs(a, b)
            self.assertTrue(np.isnan(a).all())

    def test_raw_decode_reuse_is_bounded_and_tracks_the_actual_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            dem = demmod.Dem(d)
            self.addCleanup(dem.pool.shutdown)
            decoded = {}

            def sample():
                return dem.sample([46.58], [7.92], 16, cached_only=True, decoded=decoded)[0]

            def decode(raw, size):
                return np.full((size, size), int(raw), np.float32)

            with mock.patch.object(dem, '_mirror_get', return_value=None), \
                    mock.patch.object(dem, '_cached_raw', return_value=b'1') as disk, \
                    mock.patch.object(demmod, 'decode_terrarium', side_effect=decode) as codec:
                self.assertEqual(sample(), 1)
                self.assertEqual(sample(), 1)
                self.assertEqual(codec.call_count, 1)
                for n in range(2, 8):
                    disk.return_value = str(n).encode()
                    self.assertEqual(sample(), n)
                self.assertEqual(len(decoded), 4)
                disk.return_value = b'1'
                self.assertEqual(sample(), 1)
                self.assertEqual(codec.call_count, 7)

    def test_neighbour_probes_reuse_only_the_same_raw_height_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            dem = demmod.Dem(directory, mem_tiles=2)
            self.addCleanup(dem.pool.shutdown)
            key = (16, 10, 20)

            def decode(raw, size):
                if raw == b'bad':
                    raise ValueError('bad tile')
                return np.full((size, size), int(raw), np.float32)

            def probe():
                # A neighbouring build always has a fresh local dictionary.
                return dem._cached_sample_tiles([key], decoded={})[0]

            with mock.patch.object(dem, '_mirror_get', return_value=None), \
                 mock.patch.object(dem, '_cached_raw', return_value=b'1') as source, \
                 mock.patch.object(demmod, 'decode_terrarium', side_effect=decode) as codec:
                first = probe()
                self.assertIs(probe(), first)
                self.assertFalse(first.flags.writeable)
                self.assertEqual(source.call_count, 2)
                self.assertEqual(codec.call_count, 1)
                source.return_value = b'bad'
                self.assertTrue(np.isnan(probe()).all())
                self.assertTrue(np.isnan(probe()).all())
                self.assertEqual(codec.call_count, 3)
                for raw in (b'2', b'3', b'1'):
                    source.return_value = raw
                    self.assertEqual(probe()[0, 0], int(raw))
                self.assertEqual(codec.call_count, 6)
                self.assertNotIn(key, dem._lru)
                dem.clear_memory()
                self.assertEqual(probe()[0, 0], 1)
                self.assertEqual(codec.call_count, 7)

    def test_a_probe_says_when_it_read_heights_as_the_source_sent_them(self):
        with tempfile.TemporaryDirectory() as directory:
            dem = demmod.Dem(directory)
            self.addCleanup(dem.pool.shutdown)
            key, tile = (14, 10, 20), np.zeros((demmod.TILE, demmod.TILE), np.float32)

            def raw_read(mirror=None, raw=None, aws=None):
                decoded = demmod.ProbeTiles()
                with mock.patch.object(dem, '_mirror_get', return_value=mirror), \
                     mock.patch.object(dem, '_cached_raw', return_value=raw), \
                     mock.patch.object(demmod.fast, '_ef', mock.Mock(dem_aws=lambda *a: aws)), \
                     mock.patch.object(demmod, 'decode_terrarium', side_effect=lambda *a: tile.copy()):
                    dem._cached_sample_tiles([key], decoded)
                return decoded.raw

            self.assertTrue(raw_read(raw=b'1'), "Mapterhorn's file, without the lidar the terrain has")
            self.assertTrue(raw_read(aws=tile), "the AWS tile")
            self.assertFalse(raw_read(mirror=tile), "the terrain's own copy")
            self.assertFalse(raw_read(), "nothing on disk: NaN says so")
            dem._lru[key] = tile
            self.assertFalse(raw_read(raw=b'1'), "in memory: the terrain's own")

    def test_failed_fetch_is_retried(self):
        with tempfile.TemporaryDirectory() as d:
            dem = FlakyDem(d)
            keys = [(5, x, 3) for x in range(6)]
            with self.assertRaises(IOError):
                dem.tiles(keys)
            dem.pool.shutdown(wait=True)        # let the other failing loads finish
            dem.pool = demmod.ThreadPoolExecutor(4)
            # A failure must not be cached: the retry loads every tile again.
            got = dem.tiles(keys)
            self.assertEqual(sorted(got), keys)
            self.assertEqual(dem._inflight, {})
            self.assertTrue(all(dem.calls[k] == 2 for k in keys), dem.calls)
            self.assertTrue(all(float(got[k][0, 0]) == k[1] for k in keys))
            # Third call is served from memory.
            dem.tiles(keys)
            self.assertTrue(all(dem.calls[k] == 2 for k in keys))


class FakeFetcher:
    """netfetch.Fetcher stand-in: records (url, kind); refuses prefetches after `allow` of them."""

    def __init__(self, allow=1000):
        self.calls, self.allow = [], allow

    def get(self, url, *, kind="demand", headers=None, max_bytes=None):
        import netfetch
        if url.endswith("/download_urls.json"):      # (no file list here: every tile asked)
            raise netfetch.HostUnavailable("no coverage list in this test")
        if kind == "prefetch" and sum(1 for _, k in self.calls if k == "prefetch") >= self.allow:
            raise netfetch.Deferred("no spare tokens")
        self.calls.append((url, kind))

        class R:
            body = b"png"
        return R()

    def miss_alive(self, path, url):
        return False

    def register_chain(self, name, urls):
        pass


class TerrariumFetcher:
    """Terrarium PNG tiles (height = 100 + x, the whole tile), Mapterhorn 512 px, AWS 256 px; Mapterhorn can be
    made to fail."""

    def __init__(self, mapterhorn_fails=False):
        self.calls, self.mapterhorn_fails = [], mapterhorn_fails

    def get(self, url, *, kind="demand", headers=None, max_bytes=None):
        import io
        import netfetch
        from PIL import Image
        self.calls.append(url)
        if "mapterhorn" in url and self.mapterhorn_fails:
            raise netfetch.HostUnavailable("down")
        size = 512 if "mapterhorn" in url else 256
        x = int(url.rsplit("/", 2)[1])
        v = (100 + x % 1000) + 32768
        a = np.zeros((size, size, 3), np.uint8)
        a[..., 0], a[..., 1] = v // 256, v % 256
        buf = io.BytesIO()
        Image.fromarray(a).save(buf, "PNG")

        class R:
            body = buf.getvalue()
        return R()

    def miss_alive(self, path, url):
        return False

    def register_chain(self, name, urls):
        pass


@mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE)
class MirrorTest(unittest.TestCase):
    """The decoded mirror: a tile decoded once is read by another process memory-mapped, the same numbers; a tile
    made from a stand-in (Mapterhorn failing: AWS) is not kept."""

    def test_mirror(self):
        with tempfile.TemporaryDirectory() as d:
            f = TerrariumFetcher()
            key = (15, 9300, 12500)
            a = demmod.Dem(d, fetcher=f)._load_tile(key)
            self.assertEqual(float(a[0, 0]), 100 + 9300 % 1000)
            n = len(f.calls)
            other = demmod.Dem(d, fetcher=f)
            got = []
            orig = demmod.decode_terrarium
            demmod.decode_terrarium = lambda *a_: got.append(1) or orig(*a_)
            try:
                b = other._load_tile(key)
            finally:
                demmod.decode_terrarium = orig
            self.assertEqual((len(f.calls), got), (n, []), "neither fetched nor decoded")
            np.testing.assert_array_equal(a, b)
            self.assertTrue(demmod.MIRROR_ZSTD or not (b.flags.owndata or b.flags.writeable), "the mirror's mapping")
            self.assertEqual(other.served[key], demmod.MAPTERHORN["name"])
            k2 = (15, 9301, 12500)
            down = demmod.Dem(d, fetcher=TerrariumFetcher(mapterhorn_fails=True))
            down._load_tile(k2)
            self.assertEqual(down.served[k2], demmod.AWS["name"])
            self.assertFalse(Path(down._mirror_path(k2)).exists(), "a failover tile is not kept")
            del a, b, other, down
            gc.collect()  # the mirror's mappings closed: Windows deletes no mapped file


class LidarDepthFetcher(TerrariumFetcher):
    """Mapterhorn with lidar to z14 (height = 100 + zoom, the whole tile) and nothing at z15 (404)."""

    def get(self, url, *, kind="demand", headers=None, max_bytes=None):
        import io
        import netfetch
        from PIL import Image
        self.calls.append(url)
        z = int(url.rsplit("/", 3)[1])
        if "mapterhorn" in url and z > 14:
            raise netfetch.NotFound("no lidar this deep")
        size = 512 if "mapterhorn" in url else 256
        v = 100 + z + 32768
        a = np.zeros((size, size, 3), np.uint8)
        a[..., 0], a[..., 1] = v // 256, v % 256
        buf = io.BytesIO()
        Image.fromarray(a).save(buf, "PNG")

        class R:
            body = buf.getvalue()
        return R()


class LidarDepthTest(unittest.TestCase):
    """A tile deeper than the lidar goes is its deepest lidar tile upsampled, not the z12 ground (Rotterdam: AHN to
    z14, z15 404; z12 gave 19 m steps on city roads)."""

    def test_from_deepest_lidar(self):
        saved, demmod.MIRROR_MB = demmod.MIRROR_MB, 0      # no memory-mapped files (Windows cannot delete them)
        try:
            with tempfile.TemporaryDirectory() as d:
                a = demmod.Dem(d, fetcher=LidarDepthFetcher())._load_tile((15, 16790, 10839))
                self.assertAlmostEqual(float(a.mean()), 114.0, places=3, msg="the z14 ancestor's heights, not z12's")
        finally:
            demmod.MIRROR_MB = saved


class CoverageTest(unittest.TestCase):
    """Mapterhorn's file list (download_urls.json): a tile deeper than it has under a z6 tile is not asked for."""

    DOC = {"version": demmod.MT_RELEASE, "items": [{"name": "planet.pmtiles", "min_zoom": 0, "max_zoom": 12},
                     {"name": "6-10-22.pmtiles", "min_zoom": 13, "max_zoom": 16},
                     {"name": "6-11-22.pmtiles", "min_zoom": 13, "max_zoom": 13}]}

    def test_index(self):
        self.assertEqual(demmod.coverage_index(self.DOC), {(10, 22): 16, (11, 22): 13})

    def test_malformed_z6_entry_is_a_bad_list(self):
        """Codex r205m P2-2: a z6 entry the native parser would misread (a zoom no JSON integer in range: 1e999 its
        int(inf) OverflowError, a float or a string truncated or parsed, a tile out of z6's range) makes the list
        malformed (ValueError, checked before any conversion: the normal fallback); an entry without max_zoom is left
        out as before, a name the parser does not key (planet, 4 parts) is not looked at."""
        import json
        it = self.DOC["items"][1]
        for raw in ("1e999", "-1e999", "Infinity", "NaN", "16.0", "7.5", '"16"', "true", "null", "[]", "{}", "31",
                    "-1", "1" + "0" * 30):
            body = json.dumps(dict(self.DOC, items=[dict(it, max_zoom="Z")])).replace('"Z"', raw)
            with self.assertRaises(ValueError, msg=raw):
                demmod.read_file_list(body.encode(), demmod.MT_RELEASE)
        for name in ("6-a-22.pmtiles", "6-64-22.pmtiles", "6-10-99999999999.pmtiles", "6-1_0-22.pmtiles",
                     "6-\u0661-22.pmtiles", "6- 10-22.pmtiles", "6--22.pmtiles", "6-000000010-22.pmtiles"):
            body = json.dumps(dict(self.DOC, items=[dict(it, name="N")])).replace('"N"', f'"{name}"')
            with self.assertRaises(ValueError, msg=name):
                demmod.read_file_list(body.encode(), demmod.MT_RELEASE)
        ok = [{"name": "planet.pmtiles", "max_zoom": "x"}, {"name": "6-1-2-3.pmtiles", "max_zoom": 1e300},
              {"name": "6-12-22.pmtiles"}, {"name": "6-010-22.pmtiles", "max_zoom": 30}, it]
        self.assertEqual(demmod.coverage_index({"items": ok}), {(10, 22): 16})
        self.assertEqual(demmod.coverage_index({"items": [dict(it, max_zoom=0), dict(it, name="6-63-0.pmtiles")]}),
                         {(10, 22): 0, (63, 0): 16})

    def test_malformed_pinned_list_falls_back_to_the_live_list(self):
        """Codex r205m P2-2: the CDN's list with a max_zoom of 1e999 is unusable (one warning), the live list read."""
        import json
        import netfetch
        bad = json.dumps(self.DOC).replace('"max_zoom": 16', '"max_zoom": 1e999').encode()
        good = json.dumps(self.DOC).encode()

        class F:
            calls = []

            def get(self, url, *, kind="demand", headers=None, max_bytes=None):
                self.calls.append(url)

                class R:
                    body = bad if url == PINNED_LIST else good
                return R()
        with netfetch.stale_ok():
            body, _doc, idx = demmod.fetch_file_list(F(), demmod.MT_RELEASE, None)
        self.assertEqual((body, idx), (good, {(10, 22): 16, (11, 22): 13}))
        self.assertEqual(F.calls, [PINNED_LIST, demmod.COVERAGE_URL])

    def test_unlisted_tiles_are_not_asked(self):
        import json

        class Fetcher(LidarDepthFetcher):
            def get(self, url, *, kind="demand", headers=None, max_bytes=None):
                if url.endswith("/download_urls.json"):
                    self.calls.append(url)

                    class R:
                        body = json.dumps(CoverageTest.DOC).encode()
                    return R()
                return super().get(url, kind=kind, headers=headers)
        saved = dict(demmod._coverage)
        demmod._coverage.update(index=None, at=-1e18, failed=False)
        try:
            with tempfile.TemporaryDirectory() as d:
                f = Fetcher()
                dem = demmod.Dem(d, fetcher=f)
                self.assertIsNone(dem._download(demmod.MAPTERHORN, 16, (12 << 10) + 5, 22 << 10), "unlisted z6 tile")
                self.assertIsNone(dem._download(demmod.MAPTERHORN, 14, (11 << 8) + 5, 22 << 8), "deeper than its file")
                self.assertEqual(f.calls, [PINNED_LIST], "neither asked; the list read once")
                self.assertIsNotNone(dem._download(demmod.MAPTERHORN, 14, (10 << 8) + 5, 22 << 8))
                self.assertIsNotNone(dem._download(demmod.MAPTERHORN, 12, 12 << 6, 22 << 6), "the planet: every z12")
                self.assertEqual(len(f.calls), 3)
                self.assertTrue(os.path.exists(os.path.join(d, "mapterhorn", demmod.MT_RELEASE, "download_urls.json")), "kept on disk")
                # routeahead's progress: a tile Mapterhorn does not list never lands on disk, and counts as done
                self.assertTrue(dem.has(16, (12 << 10) + 5, 22 << 10), "unlisted: nothing to download")
                self.assertFalse(dem.has(14, (10 << 8) + 6, 22 << 8), "listed, not fetched yet")
        finally:
            demmod._coverage.clear()
            demmod._coverage.update(saved)


    def test_oversized_list_is_never_read_nor_saved(self):
        """Codex r205k P2-1: a file list past mtarchive.LIST_MAX_BYTES, on disk or from either host, is no list (a
        failed read; the older copy on disk kept and not replaced)."""
        import json
        import netfetch
        big = json.dumps(self.DOC).encode() + b" " * demmod.mtarchive.LIST_MAX_BYTES

        class Big(LidarDepthFetcher):
            def get(self, url, *, kind="demand", headers=None, max_bytes=None):
                if url.endswith("/download_urls.json"):
                    self.calls.append(url)
                    if max_bytes is not None and len(big) > max_bytes:
                        raise netfetch.TooLarge(f"{url}: body past {max_bytes} bytes", url, "host")

                    class R:
                        body = big
                    return R()
                return super().get(url, kind=kind, headers=headers)
        with netfetch.stale_ok(), self.assertRaises(netfetch.TooLarge):
            demmod.fetch_file_list(Big(), demmod.MT_RELEASE, None)
        saved = dict(demmod._coverage)
        try:
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "mapterhorn", demmod.MT_RELEASE, "download_urls.json")
                os.makedirs(os.path.dirname(path))
                with open(path, "wb") as fh:
                    fh.write(big)                       # (fresh, valid but for its size)
                demmod._coverage.clear()
                demmod._coverage.update(index=None, at=-1e18, failed=False, lock=saved["lock"])
                f = Big()
                self.assertIsNone(demmod.Dem(d, fetcher=f)._coverage(), "neither the copy nor an answer")
                self.assertEqual(f.calls, [PINNED_LIST, demmod.COVERAGE_URL])
                with open(path, "rb") as fh:
                    self.assertEqual(fh.read(), big, "nothing saved over it")
        finally:
            demmod._coverage.clear()
            demmod._coverage.update(saved)

    def test_stale_list_kept_when_refresh_fails(self):
        """A list on disk older than COVERAGE_MAX_AGE_S is still used when the refresh fails (offline, the host down, a
        frozen test cache): plans don't change with whether one download worked."""
        import json

        class Down(LidarDepthFetcher):
            def get(self, url, *, kind="demand", headers=None, max_bytes=None):
                if url.endswith("/download_urls.json"):
                    self.calls.append(url)
                    raise OSError("offline")
                return super().get(url, kind=kind, headers=headers)
        saved = dict(demmod._coverage)
        demmod._coverage.update(index=None, at=-1e18, failed=False)
        try:
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "mapterhorn", demmod.MT_RELEASE, "download_urls.json")
                os.makedirs(os.path.dirname(path))
                with open(path, "w") as fh:
                    json.dump(CoverageTest.DOC, fh)
                old = time.time() - demmod.COVERAGE_MAX_AGE_S - 86400
                os.utime(path, (old, old))
                f = Down()
                dem = demmod.Dem(d, fetcher=f)
                self.assertEqual(dem._coverage(), {(10, 22): 16, (11, 22): 13}, "the stale list, not none")
                self.assertEqual(f.calls, [PINNED_LIST, demmod.COVERAGE_URL], "a refresh was tried")
                self.assertEqual(dem._coverage(), {(10, 22): 16, (11, 22): 13})
                self.assertEqual(len(f.calls), 2, "not asked again before COVERAGE_RETRY_S")
                self.assertIsNone(dem._download(demmod.MAPTERHORN, 16, (12 << 10) + 5, 22 << 10), "unlisted z6 tile")
        finally:
            demmod._coverage.clear()
            demmod._coverage.update(saved)

    def test_stale_list_refresh_faults_no_build(self):
        """The stale list's refresh failing as the real Fetcher fails (a netfetch error, offline at once; a malformed
        answer): no build that read the list is short (2026-11-24: every corpus plan offline was, through dem._coverage),
        asked again after COVERAGE_RETRY_S, then twice as long; an answer replaces the copy on disk. No list at all and
        a failure: the build is short, as before."""
        import json
        import netfetch
        import revisit

        class Site(LidarDepthFetcher):
            answer = netfetch.Offline

            def get(self, url, *, kind="demand", headers=None, max_bytes=None):
                if url.endswith("/download_urls.json"):
                    self.calls.append(url)
                    a = self.answer
                    if isinstance(a, type):
                        raise a(f"offline: {url}", url, "download.mapterhorn.com")

                    class R:
                        body = a
                    return R()
                return super().get(url, kind=kind, headers=headers)
        saved = dict(demmod._coverage)
        cov = demmod._coverage
        try:
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "mapterhorn", demmod.MT_RELEASE, "download_urls.json")
                os.makedirs(os.path.dirname(path))
                with open(path, "w") as fh:
                    json.dump(CoverageTest.DOC, fh)
                old = time.time() - demmod.COVERAGE_MAX_AGE_S - 86400
                os.utime(path, (old, old))
                for answer in (netfetch.Offline, netfetch.FetchFailed, b"<html>", b'{"items": []}',
                               json.dumps(dict(self.DOC, version="0.0.14")).encode()):
                    cov.clear()
                    cov.update(index=None, at=-1e18, failed=False, lock=saved["lock"])
                    f = Site()
                    f.answer = answer
                    dem = demmod.Dem(d, fetcher=f)
                    f0 = revisit.faults()
                    with revisit.scope() as b:
                        self.assertEqual(dem._coverage(), {(10, 22): 16, (11, 22): 13}, "the stale list")
                    self.assertEqual(f.calls, [PINNED_LIST, demmod.COVERAGE_URL], "a refresh was tried")
                    self.assertTrue(b.complete, f"{answer}: the build is complete ({b.why_not()})")
                    self.assertEqual(revisit.faults(), f0, f"{answer}: no fault")
                    self.assertAlmostEqual(cov["at"] + demmod.COVERAGE_MAX_AGE_S - time.time(),
                                           demmod.COVERAGE_RETRY_S, delta=5, msg="asked again after COVERAGE_RETRY_S")
                # the backoff: once COVERAGE_RETRY_S passed, asked again; then twice as long
                cov["at"] -= demmod.COVERAGE_RETRY_S + 1
                f.answer = netfetch.Offline
                self.assertEqual(dem._coverage(), {(10, 22): 16, (11, 22): 13})
                self.assertEqual(len(f.calls), 4, "asked again")
                self.assertAlmostEqual(cov["at"] + demmod.COVERAGE_MAX_AGE_S - time.time(),
                                       2 * demmod.COVERAGE_RETRY_S, delta=5, msg="then after twice as long")
                self.assertEqual(dem._coverage(), {(10, 22): 16, (11, 22): 13})
                self.assertEqual(len(f.calls), 4, "not before")
                # back online: the answer replaces the copy and the backoff starts over
                cov["at"] -= 2 * demmod.COVERAGE_RETRY_S + 1
                f.answer = json.dumps(dict(CoverageTest.DOC, items=CoverageTest.DOC["items"][:2])).encode()
                self.assertEqual(dem._coverage(), {(10, 22): 16})
                self.assertEqual(len(f.calls), 5)
                self.assertLess(time.time() - os.path.getmtime(path), 60, "the fresh list kept on disk")
                self.assertEqual(cov["backoff"].failures, 0)
                # no list at all: a failure is a missing input (a fault in the build), every tile asked
                os.remove(path)
                cov.clear()
                cov.update(index=None, at=-1e18, failed=False, lock=saved["lock"])
                f.answer = netfetch.Offline
                with revisit.scope() as b:
                    self.assertIsNone(dem._coverage())
                self.assertFalse(b.complete, "no list: short, as before")
        finally:
            cov.clear()
            cov.update(saved)

    def test_cold_cache_after_upstream_advances_then_offline(self):
        item = dict(self.DOC["items"][1], size=1234, md5sum="1" * 32)
        body = json.dumps(dict(self.DOC, items=[item])).encode()
        live = json.dumps(dict(self.DOC, version="0.0.14")).encode()
        fetcher = mock.Mock()
        fetcher.get.side_effect = lambda url, **kw: mock.Mock(body={PINNED_LIST: body, demmod.COVERAGE_URL: live}[url])
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(demmod._coverage, release=None):
            reader = demmod.Dem(root, fetcher=fetcher)
            tile = (14, 10 << 8, 22 << 8)
            raw = Path(reader._path(demmod.MAPTERHORN, *tile))
            raw.parent.mkdir(parents=True)
            raw.write_bytes(b"pinned")
            with demmod.revisit.scope() as build:
                self.assertTrue(reader.coarse_at(0, 0))
                self.assertFalse(reader._listed(14, 0, 0))
                self.assertEqual(reader._archive_items()[(10, 22)]["md5"], item["md5sum"])
            self.assertTrue(build.complete)
            fetcher.get.assert_called_once_with(PINNED_LIST, kind="demand", max_bytes=demmod.mtarchive.LIST_MAX_BYTES)

            # A fresh release snapshot serves both hot callers even while a refresh holds the lock.
            lock = mock.MagicMock()
            lock.__enter__.side_effect = AssertionError("unexpected coverage lock")
            with mock.patch.dict(demmod._coverage, lock=lock):
                self.assertEqual(reader._download(demmod.MAPTERHORN, *tile), b"pinned")
                self.assertTrue(reader.coarse_at(0, 0))
            demmod._coverage.update(release=None)
            offline = demmod.Dem(root, fetcher=fetcher)
            with demmod.revisit.scope() as build:
                self.assertTrue(offline.coarse_at(0, 0))
                self.assertEqual(offline._download(demmod.MAPTERHORN, *tile), b"pinned")
            self.assertTrue(build.complete)
            self.assertEqual(fetcher.get.call_count, 1)

    def test_pinned_list_falls_back_to_matching_live_list(self):
        good = json.dumps(self.DOC).encode()
        wrong = json.dumps(dict(self.DOC, version="0.0.14")).encode()
        for first in (None, wrong, b"<html>", json.dumps(dict(self.DOC, items=[None])).encode()):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as root, mock.patch.dict(
                    demmod._coverage, release=None):
                def response(url, **kwargs):
                    if url == PINNED_LIST and first is None:
                        raise demmod.netfetch.HostUnavailable("CDN down")
                    return mock.Mock(body=first if url == PINNED_LIST else good)

                fetcher = mock.Mock()
                fetcher.get.side_effect = response
                reader = demmod.Dem(root, fetcher=fetcher)
                with demmod.revisit.scope() as build:
                    self.assertTrue(reader.coarse_at(0, 0))
                self.assertTrue(build.complete)
                self.assertEqual(fetcher.get.call_args_list,
                                 [mock.call(url, kind="demand", max_bytes=demmod.mtarchive.LIST_MAX_BYTES)
                                  for url in (PINNED_LIST, demmod.COVERAGE_URL)])
                self.assertEqual(Path(reader._src_dir(demmod.MAPTERHORN), "download_urls.json").read_bytes(), good)

    def test_list_from_another_release_cannot_supply_archives_or_depths(self):
        item = dict(self.DOC["items"][1], size=1234, md5sum="1" * 32)
        body = json.dumps(dict(self.DOC, items=[item])).encode()
        fetcher = mock.Mock()
        fetcher.get.return_value.body = body
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(demmod._coverage, release=None):
            reader = demmod.Dem(root, fetcher=fetcher)
            self.assertEqual(reader._archive_items()[(10, 22)]["md5"], item["md5sum"])
            good = Path(root, "mapterhorn", reader.release, "download_urls.json")
            self.assertEqual(good.read_bytes(), body)

            with mock.patch.object(demmod.mtrelease, "MT_CDN_RELEASE", "0.0.14"):
                other = demmod.Dem(root, fetcher=fetcher)
            bad = Path(root, "mapterhorn", other.release, "download_urls.json")
            bad.parent.mkdir()
            bad.write_bytes(body)
            for reply in (body, json.dumps({"items": [item]}).encode()):
                fetcher.get.return_value.body = reply
                self.assertIsNone(other._coverage())
                self.assertIsNone(other._archive_items())
                with demmod.revisit.scope() as build:
                    self.assertFalse(other.coarse_at(15, 16))
                self.assertFalse(build.complete)
                self.assertEqual(bad.read_bytes(), body)
                self.assertEqual(reader._coverage(), {(10, 22): 16})
            self.assertEqual(fetcher.get.call_count, 5)

class FillHolesTest(unittest.TestCase):
    def test_small_hole_filled_sea_kept(self):
        a = np.full((64, 64), -1.5, np.float32)
        a[10:14, 10:14] = 0.0                   # a building's footprint without lidar ground
        a[:, 40:] = 0.0                         # the sea
        out = demmod.fill_holes(a, k=4)
        self.assertTrue(np.allclose(out[10:14, 10:14], -1.5), "the hole takes its surroundings' height")
        self.assertTrue((out[:, 40:] == 0).all(), "the sea stays at 0, its rim too")
        self.assertTrue((out[:, :40][a[:, :40] != 0] == -1.5).all(), "the land is untouched")

    def test_rounds_by_zoom(self):
        self.assertEqual(demmod.hole_px(14, 5419), demmod.HOLE_FILL_MAX_PX)     # Rotterdam z14: capped
        self.assertTrue(2 <= demmod.hole_px(9, 169) < demmod.HOLE_FILL_MAX_PX)  # z9: a few pixels

    def test_nothing_to_fill(self):
        a = np.full((8, 8), 3.0, np.float32)
        np.testing.assert_array_equal(demmod.fill_holes(a), a)
        z = np.zeros((8, 8), np.float32)
        np.testing.assert_array_equal(demmod.fill_holes(z), z)


@mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE)
class DemPrefetchTest(unittest.TestCase):
    def test_downloads_missing_tiles_at_prefetch_priority(self):
        with tempfile.TemporaryDirectory() as d:
            f = FakeFetcher()
            dem = demmod.Dem(d, fetcher=f)
            keys = [(15, 100, 200), (15, 101, 200)]
            self.assertEqual(dem.prefetch(keys), (2, False))
            self.assertTrue(all(k == "prefetch" for _, k in f.calls))
            self.assertEqual(dem.prefetch(keys), (0, False))      # on disk now: nothing asked again
            self.assertEqual(len(f.calls), 2)

    def test_stops_when_refused(self):
        with tempfile.TemporaryDirectory() as d:
            f = FakeFetcher(allow=1)
            dem = demmod.Dem(d, fetcher=f)
            self.assertEqual(dem.prefetch([(15, 1, 1), (15, 2, 1), (15, 3, 1)]), (1, True))

    def test_has_is_a_cheap_exists_check(self):
        with tempfile.TemporaryDirectory() as d:
            dem = demmod.Dem(d, fetcher=FakeFetcher())
            self.assertFalse(dem.has(15, 100, 200))
            dem.prefetch([(15, 100, 200)])
            self.assertTrue(dem.has(15, 100, 200))
            miss = os.path.join(d, "mapterhorn", demmod.MT_RELEASE, "15", "101", "200.404")
            os.makedirs(os.path.dirname(miss), exist_ok=True)
            open(miss, "w").close()
            self.assertTrue(dem.has(15, 101, 200), "a remembered 404: nothing to download")

    def test_keys_around(self):
        with tempfile.TemporaryDirectory() as d:
            dem = demmod.Dem(d, fetcher=FakeFetcher())
            keys = dem.keys_around(36.17, -115.145, 500.0, 15)
            z15 = [k for k in keys if k[0] == 15]
            self.assertTrue(2 <= len(z15) <= 9, z15)
            import mapcells
            cx, cy = mapcells.tile_xy(36.17, -115.145, 15)
            self.assertEqual(z15[0][1:], (int(cx), int(cy)), "nearest first")
            self.assertEqual(keys[0][0], demmod.GLOBAL_ZOOM, "z12 ground parents first (ground filter)")



@mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE)
class MirrorClaimTest(unittest.TestCase):
    """One process makes and writes a mirrored tile (its claim); another asking meanwhile waits for it and maps it, or
    after CLAIM_WAIT_S makes it without writing; a stale claim (a process that ended) is taken over."""

    def test_waits_for_the_claimer(self):
        import threading
        with tempfile.TemporaryDirectory() as d:
            key = (15, 9400, 12500)
            maker, waiter = demmod.Dem(d, fetcher=TerrariumFetcher()), demmod.Dem(d, fetcher=TerrariumFetcher())
            self.assertTrue(maker._mirror_claim(key))                 # (the other process is making it)
            made = maker._make_tile(key)

            def finish():
                maker._mirror_put(key, made)
                os.remove(maker._mirror_path(key) + ".claim")
            threading.Timer(0.05, finish).start()
            got = []
            orig = demmod.decode_terrarium
            demmod.decode_terrarium = lambda *a_: got.append(1) or orig(*a_)
            try:
                b = waiter._load_tile(key)
            finally:
                demmod.decode_terrarium = orig
            self.assertEqual(got, [], "not decoded again: waited for the claimer's")
            self.assertEqual(waiter.stats["dem:mirror_waited"], 1)
            self.assertTrue(demmod.MIRROR_ZSTD or not (b.flags.owndata or b.flags.writeable), "the mirror's mapping")
            del b
            gc.collect()

    def test_claimer_too_slow_makes_without_writing(self):
        with tempfile.TemporaryDirectory() as d:
            key = (15, 9401, 12500)
            other = demmod.Dem(d, fetcher=TerrariumFetcher())
            self.assertTrue(other._mirror_claim(key))                 # never finishes
            old = demmod.CLAIM_WAIT_S
            demmod.CLAIM_WAIT_S = 0.05
            try:
                me = demmod.Dem(d, fetcher=TerrariumFetcher())
                a = me._load_tile(key)
            finally:
                demmod.CLAIM_WAIT_S = old
            self.assertEqual(float(a[0, 0]), 100 + 9401 % 1000)
            self.assertFalse(Path(me._mirror_path(key)).exists(), "the claimer writes it, not this one")
            self.assertEqual(me.stats["dem:mirror_put"], 0)

    def test_stale_claim_taken_over(self):
        with tempfile.TemporaryDirectory() as d:
            key = (15, 9402, 12500)
            dem = demmod.Dem(d, fetcher=TerrariumFetcher())
            claim = dem._mirror_path(key) + ".claim"
            os.makedirs(os.path.dirname(claim), exist_ok=True)
            open(claim, "w").close()
            old = time.time() - demmod.CLAIM_STALE_S - 5
            os.utime(claim, (old, old))
            a = dem._load_tile(key)
            self.assertTrue(Path(dem._mirror_path(key)).exists())
            self.assertFalse(Path(claim).exists())
            del a
            gc.collect()

@mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE)
class NoWriteTest(unittest.TestCase):
    """A cache that cannot be written (a full disk): the downloaded tile is kept in memory and used, not failed and
    downloaded again at its next try; a 404 that cannot be recorded is remembered in memory too."""

    def test_full_disk(self):
        import netfetch

        class F(TerrariumFetcher):
            def get(self, url, *, kind="demand", headers=None, max_bytes=None):
                if "/9/" in url:
                    self.calls.append(url)
                    raise netfetch.NotFound(url)
                return super().get(url, kind=kind, headers=headers)
        saved = dict(demmod._coverage)
        demmod._coverage.update(release=demmod.MT_RELEASE, index=None, at=time.time(), failed=True)         # (no file list: every tile asked)
        try:
            with tempfile.TemporaryDirectory() as d:
                f = F()
                dem = demmod.Dem(d, fetcher=f)
                real_open = open

                def full(path, mode="r", *a, **k):
                    if "w" in mode and str(path).endswith(".tmp"):
                        raise OSError(28, "No space left on device")
                    return real_open(path, mode, *a, **k)
                with mock.patch("builtins.open", full), \
                        mock.patch.object(demmod.missindex, "_append", side_effect=OSError(28, "full")):
                    a = dem._download(demmod.MAPTERHORN, 12, 700, 1500)
                    b = dem._download(demmod.MAPTERHORN, 12, 700, 1500)
                    self.assertIsNone(dem._download(demmod.MAPTERHORN, 9, 87, 187))
                    self.assertIsNone(dem._download(demmod.MAPTERHORN, 9, 87, 187))
                self.assertIs(a, b)
                self.assertEqual(len(f.calls), 2, f.calls)
                self.assertEqual(dem.stats["dem:nowrite"], 1)
                self.assertEqual(dem.stats["mapterhorn:memory"], 1)
                self.assertFalse(os.path.exists(dem._path(demmod.MAPTERHORN, 12, 700, 1500)))
        finally:
            demmod._coverage.clear()
            demmod._coverage.update(saved)


class PackFetcher(TerrariumFetcher):
    """The tile host's Mapterhorn packs (dem.MT_CDN_*): an index listing the packs in `packs`, each pack holding the
    tiles TerrariumFetcher would give for the endpoint except those in `holes`; the endpoint itself as
    TerrariumFetcher."""

    def __init__(self, packs, holes=(), fail=False):
        super().__init__()
        self.packs, self.holes, self.fail = set(packs), set(holes), fail

    def miss_alive(self, path, url):
        import netfetch
        return netfetch.miss_alive(path, None)

    def get(self, url, *, kind="demand", headers=None, max_bytes=None):
        import netfetch
        import tilepack
        if "/dem/mapterhorn/" not in url:
            return super().get(url, kind=kind, headers=headers)
        self.calls.append(url)
        if self.fail:
            raise netfetch.HostUnavailable("down")
        if url.endswith("/index.bin"):
            body = tilepack.index_build(3, 12, self.packs)
        else:
            z, px, py = (int(v) for v in url[:-len(".bngp")].rsplit("/", 3)[1:])
            if (z, px, py) not in self.packs:
                raise netfetch.NotFound(url)
            k = min(3, z)
            tiles = {}
            for i in range((1 << k) ** 2):
                tz, tx, ty = tilepack.tile_at(z, px, py, k, i)
                if (tz, tx, ty) not in self.holes:
                    tiles[i] = TerrariumFetcher.get(self, f"https://tiles.mapterhorn.com/{tz}/{tx}/{ty}.webp").body
                    self.calls.pop()
            body = tilepack.build(z, px, py, k, tiles)

        class R:
            pass
        R.body = body
        return R()


class CdnPackTest(unittest.TestCase):
    """Mapterhorn's z0-12 from the tile host's packs: one request for 64 tiles, every one written where the endpoint's
    would be (the same bytes); a tile the pack lacks and every tile of a pack the index does not list are 404s without
    asking the endpoint; z13+ and a failing host go to the endpoint."""

    def setUp(self):
        self.saved = dict(demmod._coverage)
        demmod._coverage.update(release=demmod.MT_RELEASE, index=None, at=time.time(), failed=True)

    def tearDown(self):
        demmod._coverage.clear()
        demmod._coverage.update(self.saved)

    def test_packs(self):
        with tempfile.TemporaryDirectory() as d:
            f = PackFetcher(packs={(12, 87, 187), (2, 0, 0)}, holes={(12, 701, 1501)})
            dem = demmod.Dem(d, fetcher=f)
            dem.cdn_release = "0.0.13"
            a = dem._download(demmod.MAPTERHORN, 12, 700, 1500)
            self.assertEqual(f.calls, [demmod.mt_cdn_base("0.0.13") + "/index.bin",
                                       demmod.mt_cdn_base("0.0.13") + "/12/87/187.bngp"])
            ref = TerrariumFetcher().get("https://tiles.mapterhorn.com/12/700/1500.webp").body
            self.assertEqual(a, ref, "the endpoint's bytes")
            n = len(f.calls)
            self.assertEqual(dem._download(demmod.MAPTERHORN, 12, 703, 1499), TerrariumFetcher().get(
                "https://tiles.mapterhorn.com/12/703/1499.webp").body, "a tile of the same pack: from disk")
            self.assertIsNone(dem._download(demmod.MAPTERHORN, 12, 701, 1501), "not in its pack: a 404")
            self.assertTrue(demmod.missindex.known(os.path.join(d, "mapterhorn", demmod.MT_RELEASE, "12", "701", "1501.404")))
            self.assertIsNone(dem._download(demmod.MAPTERHORN, 12, 0, 0), "a pack the index does not list")
            self.assertTrue(demmod.missindex.known(os.path.join(d, "mapterhorn", demmod.MT_RELEASE, "12", "7", "7.404")), "all 64")
            self.assertEqual(len(f.calls), n, "none of those asked anything")
            self.assertIsNotNone(dem._download(demmod.MAPTERHORN, 2, 1, 3))
            self.assertIsNotNone(dem._download(demmod.MAPTERHORN, 13, 1400, 3000))
            self.assertEqual(f.calls[n:], [demmod.mt_cdn_base("0.0.13") + "/2/0/0.bngp",
                                           "https://tiles.mapterhorn.com/13/1400/3000.webp"])
            # another process: the index read from disk, nothing asked
            f2 = PackFetcher(packs={(12, 87, 187)})
            dem2 = demmod.Dem(d, fetcher=f2)
            dem2.cdn_release = "0.0.13"
            self.assertIsNone(dem2._download(demmod.MAPTERHORN, 12, 8, 8))
            self.assertIsNotNone(dem2._download(demmod.MAPTERHORN, 12, 702, 1502))
            self.assertEqual(f2.calls, [])

    def test_host_down_falls_back_to_the_endpoint(self):
        with tempfile.TemporaryDirectory() as d:
            f = PackFetcher(packs={(12, 87, 187)}, fail=True)
            dem = demmod.Dem(d, fetcher=f)
            dem.cdn_release = "0.0.13"
            self.assertIsNotNone(dem._download(demmod.MAPTERHORN, 12, 700, 1500))
            self.assertIsNotNone(dem._download(demmod.MAPTERHORN, 12, 700, 1501))
            self.assertEqual(f.calls, [demmod.mt_cdn_base("0.0.13") + "/index.bin",
                                       "https://tiles.mapterhorn.com/12/700/1500.webp",
                                       "https://tiles.mapterhorn.com/12/700/1501.webp"],
                             "the index asked once, then the endpoint for MT_CDN_RETRY_S")

    def test_another_process_fetching_the_pack(self):
        """A pack another process is fetching (its claim): this one waits for the tile on disk instead of asking."""
        with tempfile.TemporaryDirectory() as d:
            f = PackFetcher(packs={(12, 87, 187)})
            dem = demmod.Dem(d, fetcher=f)
            dem.cdn_release = "0.0.13"
            dem._cdn_index()
            n = len(f.calls)
            claim = os.path.join(d, "bngmt", "0.0.13", "claims", "12_87_187")
            os.makedirs(os.path.dirname(claim))
            open(claim, "w").close()
            path = dem._path(demmod.MAPTERHORN, 12, 700, 1500)

            def other():
                time.sleep(0.2)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(b"theirs")
            t = threading.Thread(target=other)
            t.start()
            self.assertEqual(dem._download(demmod.MAPTERHORN, 12, 700, 1500), b"theirs")
            t.join()
            self.assertEqual(len(f.calls), n, "nothing asked")
            self.assertEqual(dem.stats["bngmt:waited"], 1)
            os.utime(claim, (time.time() - 60, time.time() - 60))      # a stale claim: fetched here
            self.assertIsNotNone(dem._download(demmod.MAPTERHORN, 12, 701, 1500))
            self.assertEqual(len(f.calls), n + 1)
            self.assertFalse(os.path.exists(claim), "its claim removed after the fetch")


class TileSetFetcher:
    """Mapterhorn with the tiles exists(z, x, y) says (others 404; fails(z, x, y): HostUnavailable), each a Terrarium
    PNG whose heights vary over the tile (so upsampling shows), optionally slow; thread-safe call log. Remembered 404s
    are read back (netfetch.miss_alive), as the real Fetcher does."""

    def __init__(self, exists, fails=lambda z, x, y: False, delay=0.0):
        self.exists, self.fails, self.delay = exists, fails, delay
        self.calls = []
        self.lock = threading.Lock()

    def get(self, url, *, kind="demand", headers=None, max_bytes=None):
        import io
        import netfetch
        from PIL import Image
        if url.endswith("/download_urls.json"):
            raise netfetch.HostUnavailable("no coverage list in this test")
        with self.lock:
            self.calls.append(url)
        if self.delay:
            time.sleep(self.delay)
        z, x, y = (int(v) for v in url.rsplit(".", 1)[0].rsplit("/", 3)[1:])
        if self.fails(z, x, y):
            raise netfetch.HostUnavailable("down")
        if not self.exists(z, x, y):
            raise netfetch.NotFound("no tile")
        size = 512 if "mapterhorn" in url else 256
        col = np.arange(size)[None, :] + np.arange(size)[:, None] * 2
        v = 32768 + 100 + (x * 7 + y * 3 + z * 11) % 500 + col % 97
        a = np.zeros((size, size, 3), np.uint8)
        a[..., 0], a[..., 1], a[..., 2] = v // 256, v % 256, (col * 37) % 256
        buf = io.BytesIO()
        Image.fromarray(a).save(buf, "PNG")

        class R:
            body = buf.getvalue()
        return R()

    def miss_alive(self, path, url):
        import netfetch
        return netfetch.miss_alive(path, None)

    def register_chain(self, name, urls):
        pass

    def asked(self):
        with self.lock:
            return [tuple(int(v) for v in u.rsplit(".", 1)[0].rsplit("/", 3)[1:]) for u in self.calls]


class _Quiet(unittest.TestCase):
    """No coverage list (every tile asked), no decoded mirror."""

    def setUp(self):
        saved_cov = dict(demmod._coverage)
        demmod._coverage.update(index=None, at=-1e18, failed=False)
        saved_mb, demmod.MIRROR_MB = demmod.MIRROR_MB, 0

        def restore():
            demmod._coverage.clear()
            demmod._coverage.update(saved_cov)
            demmod.MIRROR_MB = saved_mb
        self.addCleanup(restore)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)


class OldParentAheadDem(demmod.Dem):
    """The z16 load as it was before 2026-11-15: its z15 parent downloaded ahead alongside, unconditionally."""

    def _make_tile0(self, key):
        z, x, y = key
        if z > demmod.MAX_ZOOM:
            self._ahead([(demmod.MAX_ZOOM, x >> (z - demmod.MAX_ZOOM), y >> (z - demmod.MAX_ZOOM))])
        return super()._make_tile0(key)


@mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE)
class ParentOnlyWhenMissingTest(_Quiet):
    """A z16 tile's z15 parent is asked only when the z16 tile is missing; the heights are the same bytes as when it
    was downloaded ahead of every z16 tile."""

    def test_parent_only_when_needed_and_the_same_heights(self):
        have16 = {(16, 37500, 25000), (16, 37501, 25000)}
        f_exists = lambda z, x, y: z <= 15 or (z, x, y) in have16       # noqa: E731
        keys = [(16, 37500, 25000), (16, 37501, 25000), (16, 37502, 25000), (16, 37503, 25001)]
        out = {}
        for name, cls in (("old", OldParentAheadDem), ("new", demmod.Dem)):
            d = os.path.join(self.tmp.name, name)
            f = TileSetFetcher(f_exists)
            dem = cls(d, fetcher=f, fetch_workers=2)
            got = {k: np.array(dem._load_tile(k)) for k in keys}
            dem.probe_pool.shutdown(wait=True)
            out[name] = (got, sorted(f.asked()))
        for k in keys:
            self.assertEqual(out["old"][0][k].tobytes(), out["new"][0][k].tobytes(), f"{k}: byte-identical heights")
        old_asked, new_asked = out["old"][1], out["new"][1]
        self.assertIn((15, 18750, 12500), old_asked, "the old way: the parent of a z16 tile that is there")
        self.assertEqual(set(new_asked) - set(old_asked), set())
        self.assertEqual(sorted(set(new_asked)), new_asked, "no tile asked twice")
        # the z16 tiles that are there (37500/37501 under parent 18750) no longer ask theirs; the missing ones'
        # parents (18751) are asked as before
        self.assertNotIn((15, 18750, 12500), new_asked)
        self.assertIn((15, 18751, 12500), new_asked)
        self.assertEqual(len(old_asked) - len(new_asked), 1)


def _old_lidar(dem, x, y):
    """Dem._lidar as it was before 2026-11-15 (both z13 children downloaded at once), the reference."""
    import netfetch
    dem._wait(dem._ahead([(13, 2 * x, 2 * y), (13, 2 * x + 1, 2 * y + 1)]))
    for cx, cy in ((2 * x, 2 * y), (2 * x + 1, 2 * y + 1)):
        try:
            if dem._download(demmod.MAPTERHORN, 13, cx, cy) is not None:
                return True
        except netfetch.FetchError:
            dem._partial()
    return False


@mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE)
class LidarProbeTest(_Quiet):
    """The lidar test of a z12 tile (its two diagonal z13 children): the second child asked only when the first is
    missing, a child on disk answers without a request; the same answer as both asked at once, in every case."""

    def test_same_answer_fewer_requests(self):
        x, y = 1200, 1500
        a, b = (13, 2 * x, 2 * y), (13, 2 * x + 1, 2 * y + 1)
        states = ("there", "missing", "failing")
        saved_old = saved_new = 0
        for sa in states:
            for sb in states:
                for b_on_disk in (False, True):
                    if b_on_disk and sb != "there":
                        continue
                    got = {}
                    for name in ("old", "new"):
                        d = os.path.join(self.tmp.name, f"{name}-{sa}-{sb}-{b_on_disk}")
                        st = {a: sa, b: sb}
                        f = TileSetFetcher(lambda z, x_, y_: st.get((z, x_, y_), "there") == "there",
                                           fails=lambda z, x_, y_: st.get((z, x_, y_)) == "failing")
                        dem = demmod.Dem(d, fetcher=f, fetch_workers=2)
                        if b_on_disk:
                            dem._download(demmod.MAPTERHORN, *b)
                            f.calls.clear()
                        res = _old_lidar(dem, x, y) if name == "old" else dem._lidar(x, y)
                        dem.probe_pool.shutdown(wait=True)
                        got[name] = (res, len(f.calls))
                    case = f"a {sa}, b {sb}{' (on disk)' if b_on_disk else ''}"
                    self.assertEqual(got["old"][0], got["new"][0], case)
                    self.assertLessEqual(got["new"][1], got["old"][1], case)
                    saved_old += got["old"][1]
                    saved_new += got["new"][1]
                    if sa == "there" and not b_on_disk:
                        self.assertEqual(got["new"][1], 1, f"{case}: the second child not asked")
                    if b_on_disk:
                        self.assertEqual(got["new"][1], 0, f"{case}: answered from the disk")
        self.assertLess(saved_new, saved_old)

class Class12Test(unittest.TestCase):
    def test_bundled_class_map_matches_default_release(self):
        self.assertEqual(demmod.CLASS12_RELEASE, demmod.mtrelease.MT_RELEASE)

    def test_source_key_tracks_only_the_applicable_class_map_sha(self):
        cache_id = demmod._source_cache_id
        self.addCleanup(cache_id.cache_clear)
        pinned, alternate = demmod.CLASS12_RELEASE, "0.0.14"
        pinned_id, alternate_id = cache_id(pinned, True), cache_id(alternate, True)
        cache_id.cache_clear()
        with mock.patch.object(demmod, "_class12_sha", return_value="f" * 64) as sha:
            self.assertEqual(cache_id(alternate, True), alternate_id)
            sha.assert_not_called()
            self.assertNotEqual(cache_id(pinned, True), pinned_id)

    def test_known_classes_skip_z13_probes(self):
        cases = {
            (12, 2322, 1255): "holes",       # Riga
            (12, 3420, 1764): "holes",       # Taichung
            (12, 920, 1822): "ground",       # Mexico City
            (12, 2, 0): "holes",             # synthetic D below
            (11, 1161, 627): "holes",        # centre tile near Riga (P)
            (11, 460, 911): "raw",           # centre tile near Mexico City (G)
            (13, 1840, 3644): "holes",       # deeper archive remains hole-filled
        }
        with tempfile.TemporaryDirectory() as root, mock.patch.object(demmod.mtrelease, "MT_CDN_RELEASE", None):
            dem = demmod.Dem(root, fetcher=FakeFetcher())
            data = np.full((512, 512), 100, np.float32)
            data[200, 200] = 0
            table = bytearray(dem._class12)
            table[0] |= 2 << 4
            with (mock.patch.object(demmod, "_class12_decoded", return_value=bytes(table)),
                  mock.patch.object(dem, "_download", return_value=b"fixture"),
                  mock.patch.object(dem, "_decode", return_value=data),
                  mock.patch.object(dem, "_lidar", side_effect=AssertionError("unexpected z13 probe")),
                  mock.patch.object(dem, "_ground12", return_value="ground") as ground):
                for key, expected in cases.items():
                    with self.subTest(key=key):
                        got = dem._make_tile0(key)
                        if expected == "ground":
                            self.assertEqual(got, "ground")
                        elif expected == "raw":
                            self.assertIs(got, data)
                        else:
                            filled = demmod.fill_holes(data, demmod.hole_px(key[0], key[2]))
                            self.assertEqual(got.tobytes(), filled.tobytes())
                ground.assert_called_once()
                dem.ground_filter = False
                self.assertIs(dem._make_tile0((12, 920, 1822)), data)

    def test_class_zero_or_missing_map_uses_legacy_probe(self):
        cases = {
            (12, 796, 882): (796, 882),       # class 0 at 71°N
            (11, 398, 441): (797, 883),       # class 0 at the z12 centre
        }
        data = np.full((512, 512), 100, np.float32)
        data[200, 200] = 0
        with tempfile.TemporaryDirectory() as root:
            for release in (demmod.CLASS12_RELEASE, "0.0.14"):
                with mock.patch.object(demmod.mtrelease, "MT_CDN_RELEASE", release):
                    dem = demmod.Dem(root, fetcher=FakeFetcher())
                self.assertEqual(dem._class12 is not None, release == demmod.CLASS12_RELEASE)
                for key, centre in cases.items():
                    for has_lidar in (True, False):
                        with (self.subTest(release=release, key=key, has_lidar=has_lidar),
                              mock.patch.object(dem, "_download", return_value=b"fixture"),
                              mock.patch.object(dem, "_decode", return_value=data),
                              mock.patch.object(dem, "_lidar", return_value=has_lidar) as probe,
                              mock.patch.object(dem, "_ground12", return_value="ground") as ground):
                            got = dem._make_tile0(key)
                            probe.assert_called_once_with(*centre)
                            if has_lidar:
                                filled = demmod.fill_holes(data, demmod.hole_px(key[0], key[2]))
                                np.testing.assert_array_equal(got, filled)
                                ground.assert_not_called()
                            elif key[0] == 12:
                                self.assertEqual(got, "ground")
                                ground.assert_called_once_with(*centre, data)
                            else:
                                self.assertIs(got, data)
                                ground.assert_not_called()

    def test_decoder_rejects_invalid_frame(self):
        with self.assertRaises(ValueError):
            demmod.fast._ef.dem_class12(b"bad class12 frame")


@mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE)
class SingleFlightTest(_Quiet):
    """One download of a raw tile on the machine at a time: several "processes" (Dem instances on one cache, no
    shared in-process registry) and their threads asking the same cold tile at once make one request."""

    def _race(self, f, key, n_dems=3, n_threads=3):
        dems = [demmod.Dem(self.tmp.name, fetcher=f, fetch_workers=2) for _ in range(n_dems)]
        out, errs = [], []
        go = threading.Barrier(n_dems * n_threads)

        def one(dem):
            go.wait()
            try:
                out.append(dem._download(demmod.MAPTERHORN, *key))
            except Exception as e:              # noqa: BLE001
                errs.append(e)
        ts = [threading.Thread(target=one, args=(dm,)) for dm in dems for _ in range(n_threads)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(60)
        return out, errs, dems

    def test_one_request_for_a_tile(self):
        f = TileSetFetcher(lambda z, x, y: True, delay=0.3)
        out, errs, _ = self._race(f, (14, 5000, 6000))
        self.assertEqual(errs, [])
        self.assertEqual(len(f.calls), 1, "one download however many asked")
        self.assertEqual(len(out), 9)
        self.assertEqual(len({bytes(b) for b in out}), 1)
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, "locks")), [], "the lock removed")
        self.assertEqual(sorted(os.listdir(os.path.join(self.tmp.name, "mapterhorn", demmod.MT_RELEASE, "14", "5000"))), ["6000.webp"],
                         "nothing beside the tile")

    def test_one_request_for_a_404(self):
        f = TileSetFetcher(lambda z, x, y: False, delay=0.3)
        out, errs, _ = self._race(f, (14, 5001, 6000))
        self.assertEqual((errs, len(f.calls)), ([], 1))
        self.assertEqual(out, [None] * 9)

    def test_a_failed_holder_lets_the_next_one_try(self):
        n = [0]
        lk = threading.Lock()

        def fails(z, x, y):
            with lk:
                n[0] += 1
                return n[0] == 1                # (the first download fails, a later one succeeds)
        f = TileSetFetcher(lambda z, x, y: True, fails=fails, delay=0.2)
        out, errs, _ = self._race(f, (14, 5002, 6000), n_dems=2, n_threads=2)
        self.assertEqual(len(errs), 1, "the holder's own failure")
        self.assertEqual(len(f.calls), 2, "then one more download, the waiters share it")
        self.assertEqual(len(out), 3)

    def test_probes_prefetch_and_loads_share_it(self):
        f = TileSetFetcher(lambda z, x, y: True, delay=0.3)
        dem, other = (demmod.Dem(self.tmp.name, fetcher=f, fetch_workers=2) for _ in range(2))
        key = (15, 9000, 9000)
        futs = dem._ahead([key])                                # a probe in one process ...
        time.sleep(0.05)
        got, deferred = other.prefetch([key])                   # ... a prefetch in another ...
        a = other._download(demmod.MAPTERHORN, *key)            # ... and a load
        dem._wait(futs)
        self.assertEqual((len(f.calls), deferred), (1, False))
        self.assertIsNotNone(a)

    def test_the_caller_and_outcome_counted(self):
        import netfetch
        f = TileSetFetcher(lambda z, x, y: True)
        dem = demmod.Dem(self.tmp.name, fetcher=f, fetch_workers=2)
        before = netfetch.process_details()
        dem.sample(np.array([47.0, 47.001]), np.array([8.0, 8.001]), 14)
        dem.clear_memory()
        dem2 = demmod.Dem(self.tmp.name, fetcher=f, fetch_workers=2)
        dem2.sample(np.array([47.0]), np.array([8.0]), 14)
        after = netfetch.process_details()
        d = {k: after[k] - before.get(k, 0) for k in after if after[k] != before.get(k, 0)}
        self.assertEqual(d.get("mapterhorn:test_dem:14:net"), 1, d)
        self.assertEqual(d.get("mapterhorn:test_dem:14:disk"), 1, d)
        self.assertTrue(all(len(k) <= 64 and k.count(":") == 3 for k in d), d)


class ReleaseIsolationTest(unittest.TestCase):
    def test_distinct_release_paths_on_case_insensitive_filesystems(self):
        with tempfile.TemporaryDirectory() as root:
            folders, mirrors = set(), set()
            for pin in ("1.0", "1.0.", "1.0-RC", "1.0-rc", "1.0-Rc"):
                with mock.patch.object(demmod.mtrelease, "MT_CDN_RELEASE", pin):
                    reader = demmod.Dem(root, fetcher=FakeFetcher())
                    folder = Path(reader._src_dir(demmod.MAPTERHORN)).name
                    self.assertEqual(demmod.mapterhorn_cache_prefix(), f"dem/mapterhorn/{folder}/")
                    mirror = Path(reader._mirror_path((12, 0, 0)))
                    self.assertEqual(mirror.parts[-5], demmod.source_cache_id())
                    mirrors.add(mirror.parts[-5])
                    self.assertTrue(demmod.mt_cdn_base(pin).endswith("/" + pin))
                    folders.add(folder.rstrip(".").casefold())
            self.assertEqual(len(folders), 5)
            self.assertEqual(len(mirrors), 5)

    def test_standin_neighbour_prevents_ground_mirror_until_pinned(self):
        key = (12, 920, 1822)
        missing = (12, 921, 1822)
        src = demmod.MAPTERHORN
        fake = TerrariumFetcher()
        tile = fake.get(src["url"].format(z=12, x=920, y=1822)).body
        fake.calls.clear()

        with tempfile.TemporaryDirectory() as root, mock.patch.dict(demmod._coverage, release=None):
            with mock.patch.object(demmod.mtrelease, "MT_CDN_RELEASE", "0.0.12"):
                old = demmod.Dem(root, fetcher=fake)
            with mock.patch.object(demmod.mtrelease, "MT_CDN_RELEASE", demmod.CLASS12_RELEASE):
                new = demmod.Dem(root, fetcher=fake)
                self.assertEqual(Path(new._mirror_path(key)).parts[-5], demmod.source_cache_id())
            self.assertNotEqual(old._mirror_path(key), new._mirror_path(key))
            old._mirror_put(key, np.full((512, 512), 900, np.float32))
            # The same neighbour in both historical layouts. Neither can complete the new ground tile.
            for folder in (Path(root, "mapterhorn"), Path(root, "mapterhorn", old.release)):
                path = folder / "12/921/1822.webp"
                path.parent.mkdir(parents=True)
                path.write_bytes(b"wrong release")
            old_miss = old._miss(src, *missing)
            demmod.missindex.record(old_miss)
            self.assertFalse(new._known_miss(*missing))
            self.assertFalse(new.has(*missing))
            self.assertNotEqual(old._raw_lock(old._mkey(src, *key)), new._raw_lock(new._mkey(src, *key)))

            # All but one of the nine inputs are pinned.
            for x in range(919, 922):
                for y in range(1821, 1824):
                    if (12, x, y) != missing:
                        path = Path(new._path(src, 12, x, y))
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(tile)
            doc = Path(root, "mapterhorn", new.release, "download_urls.json")
            doc.write_text(json.dumps(dict(CoverageTest.DOC, version=new.release)))
            with mock.patch.object(new, "_download_pack", return_value=False):
                for _ in range(2):
                    with demmod.revisit.scope() as build:
                        new.tiles([key])
                    self.assertFalse(build.complete)
                self.assertEqual(fake.calls, [src["url"].format(z=12, x=921, y=1822)])
                self.assertFalse(Path(new._mirror_path(key)).exists())
                self.assertFalse(Path(new._path(src, *missing)).exists())
                Path(new._path(src, *missing)).write_bytes(tile)
                with mock.patch.object(demmod, "SHORT_RETRY_S", -1), demmod.revisit.scope() as build:
                    result = new.tiles([key])[key]
                self.assertTrue(build.complete)
                np.testing.assert_array_equal(result, np.full((512, 512), 1020, np.float32))
                self.assertTrue(Path(new._mirror_path(key)).is_file())

    def test_endpoint_answers_and_misses_only_fault_their_readers(self):
        src = demmod.MAPTERHORN
        with tempfile.TemporaryDirectory() as root:
            fake = TileSetFetcher(lambda z, x, y: x == 2)
            reader = demmod.Dem(root, fetcher=fake)
            counter = "mapterhorn:standin"
            before = demmod.netfetch.process_details().get(counter, 0)
            for x in (1, 2):
                key = (11, x, 3)
                for _ in range(2):
                    with demmod.revisit.scope() as build:
                        self.assertEqual(reader._download(src, *key) is None, x == 1)
                    self.assertFalse(build.complete)
                self.assertFalse(reader.has(*key))
                self.assertFalse(reader._known_miss(*key))
                self.assertFalse(Path(reader._path(src, *key)).exists())
                for kind in ("predownload", "background", "prefetch"):
                    with self.assertRaises(demmod.Unpinned):
                        reader._download(src, *key, kind=kind)
            self.assertEqual(fake.asked(), [(11, 1, 3), (11, 2, 3)])
            self.assertEqual(reader.stats_snapshot()[counter], 4)
            self.assertEqual(demmod.netfetch.process_details()[counter] - before, 4)

    def test_endpoint_memory_expires_and_stays_bounded(self):
        with tempfile.TemporaryDirectory() as root:
            fake = FakeFetcher()
            reader = demmod.Dem(root, fetcher=fake)
            # FakeFetcher returns three bytes. A second tile evicts the first even within its TTL.
            with mock.patch.object(demmod, "STANDIN_BYTES", 3):
                for x in (1, 2, 1, 1):
                    reader._download(demmod.MAPTERHORN, 11, x, 3)
            self.assertEqual(len(fake.calls), 3)
            with mock.patch.object(demmod, "STANDIN_TTL_S", 0):
                for _ in range(2):
                    reader._download(demmod.MAPTERHORN, 11, 3, 3)
            self.assertEqual(len(fake.calls), 5)

    def test_endpoint_memory_entry_cap_and_expired_entries_leave_first(self):
        with tempfile.TemporaryDirectory() as root:
            fake = FakeFetcher()
            reader = demmod.Dem(root, fetcher=fake)
            with mock.patch.object(demmod, "STANDIN_ENTRIES", 2):
                for x in (1, 2, 3):
                    reader._download(demmod.MAPTERHORN, 11, x, 3)
            self.assertEqual(len(reader._standins), 2)
            for mk, (_, data) in list(reader._standins.items()):
                reader._standins[mk] = (0.0, data)      # (both expired)
            reader._download(demmod.MAPTERHORN, 11, 9, 3)   # (the insert drops what expired)
            self.assertEqual(len(reader._standins), 1)

    def test_speculative_endpoint_only_tile_raises_before_the_lock(self):
        with tempfile.TemporaryDirectory() as root:
            fake = FakeFetcher()
            reader = demmod.Dem(root, fetcher=fake)
            with mock.patch.object(demmod.xproc, "once", side_effect=AssertionError("locked")):
                for kind in ("prefetch", "background", "predownload"):
                    with self.assertRaises(demmod.Unpinned):
                        reader._fetch_raw(demmod.MAPTERHORN, 11, 1, 3, "https://x/11/1/3.webp", "p", "m",
                                          ("k", 11, 1, 3), kind)
            self.assertEqual(fake.calls, [])

    def test_bad_endpoint_answer_leaves_pinned_replacement_intact(self):
        src, key = demmod.MAPTERHORN, (12, 701, 1500)
        with tempfile.TemporaryDirectory() as root:
            reader = demmod.Dem(root, fetcher=FakeFetcher())
            bad = reader._download(src, *key)
            path = Path(reader._path(src, *key))
            path.parent.mkdir(parents=True)
            path.write_bytes(b"pinned replacement")
            with self.assertRaises(demmod.netfetch.BadResponse):
                reader._decode(src, *key, bad)
            self.assertEqual(path.read_bytes(), b"pinned replacement")
            self.assertFalse(reader._standins)

    def test_prefetch_continues_to_next_pinned_pack(self):
        with tempfile.TemporaryDirectory() as root:
            fake = PackFetcher(packs={(12, 87, 187)})
            reader = demmod.Dem(root, fetcher=fake)
            reader.cdn_release = demmod.MT_RELEASE
            reader.archives = None
            with mock.patch.object(reader, "_listed", return_value=True):
                self.assertEqual(reader.prefetch([(13, 1400, 3000), (12, 700, 1500)]), (1, False))
            self.assertTrue(reader.has(12, 700, 1500))
            self.assertFalse(any(url.startswith("https://tiles.mapterhorn.com/") for url in fake.calls))

    def test_raw12_standin_never_becomes_a_complete_sample(self):
        with tempfile.TemporaryDirectory() as root:
            reader = demmod.Dem(root, fetcher=TerrariumFetcher())
            for _ in range(2):
                with demmod.revisit.scope() as build:
                    h = reader.sample_raw12(np.array([4.5]), np.array([4.5]))
                self.assertTrue(np.isfinite(h).all())
                self.assertFalse(build.complete)
                self.assertFalse(reader._raw12_kept)
            self.assertEqual(len(reader.fetcher.calls), 1)


if __name__ == "__main__":
    unittest.main()
