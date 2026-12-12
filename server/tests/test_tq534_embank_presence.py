"""tq534 (Codex p1 P1-1): embankfield.Field._make's "is there lidar here" (dem.Dem.deep_at) answers from the pinned
Mapterhorn release (its tiles through Dem._download: disk, memory, archive or network), never from which raw files
happen to be on this disk. Before: os.path.exists of a z13-z16 raw tile, memoised for the process (False included),
so the same map and heights gave a 2 m embankment lift on a cold cache and none on a warm one, under one plan key."""
import io
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dem as demmod          # noqa: E402
import embankfield as ef      # noqa: E402
import mapcells               # noqa: E402
import netfetch               # noqa: E402
import revisit                # noqa: E402
import roads                  # noqa: E402

LAT, LON0, LON1 = 54.0, 12.6002, 12.6008     # a 40 m east-west primary road inside one map cell
LON = (LON0 + LON1) / 2


def tile_of(z, lat=LAT, lon=LON):
    n = 2 ** z
    x = int(np.floor((lon + 180.0) / 360.0 * n))
    y = int(np.floor((1.0 - np.arcsinh(np.tan(np.radians(lat))) / np.pi) / 2.0 * n))
    return z, x, y


class FakeDem:
    """Heights as Codex's P1-1: fine = filtered z12 = 100 m everywhere, the raw z12 crest 102 m on the road, 100 m at
    the sides. deep_at is the REAL dem.Dem.deep_at; has(z) says which zooms the release has tiles at (the stand-in for
    Dem._download's answer: bytes or None), whatever lies in the raw-tile folder root."""

    release = demmod.MT_RELEASE

    def __init__(self, root, has=(), fail=False):
        self.root, self.has, self.fail, self.asked = root, set(has), fail, []

    def _path(self, src, z, x, y):
        return os.path.join(self.root, str(z), str(x), f"{y}.webp")

    def _download(self, src, z, x, y, kind="demand"):
        self.asked.append((z, x, y))
        if self.fail:
            raise netfetch.FetchFailed("simulated", f"mapterhorn/{z}/{x}/{y}", "tiles.mapterhorn.com")
        return b"tile" if z in self.has else None

    deep_at = demmod.Dem.deep_at

    def sample(self, la, lo, z):
        return np.full(np.shape(la), 100.0)

    def sample_raw12(self, la, lo):
        la = np.asarray(la, np.float64)
        return np.where(np.abs(la - LAT) < 2e-5, 102.0, 100.0)


def _patches():
    ring = np.array([[LON0, LAT], [LON1, LAT]], np.float64)
    spec = types.SimpleNamespace(cls="primary", kind="paved", width=10.0)
    return (mock.patch.object(roads, "road_specs", lambda f, a, b: [spec]),
            mock.patch.object(roads, "tag_level_ranges", lambda f, i: []),
            mock.patch.object(roads, "_parts_by_level_new", lambda f, i, lvl, rngs=None: [ring]))


def _field(dem):
    md = types.SimpleNamespace(cell=lambda k, layers, kind: types.SimpleNamespace(layers={"roads": [0]}))
    return ef.Field(md, dem, None)


def lines(dem):
    a, b, c = _patches()
    with a, b, c:
        return _field(dem)._make(mapcells.cell_of(LAT, LON))


def max_lift(ls):
    return max((float(np.max(lf)) for _la, _lo, lf, _h in ls), default=0.0)


def touch(root, z):
    _z, x, y = tile_of(z)
    p = os.path.join(root, str(z), str(x), f"{y}.webp")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "wb").close()


class T1SameLiftWhateverIsOnDisk(unittest.TestCase):
    """The witness: one empty z16 raw file under the road in one cache folder is the only difference."""

    def _pair(self, has):
        with tempfile.TemporaryDirectory() as cold, tempfile.TemporaryDirectory() as warm:
            touch(warm, 16)         # (another process / an earlier visit fetched the road's z16 raw tile)
            a, b = lines(FakeDem(cold, has)), lines(FakeDem(warm, has))
            return max_lift(a), max_lift(b)

    def test_release_has_lidar(self):
        cold, warm = self._pair({16})
        self.assertEqual((cold, warm), (0.0, 0.0), "lidar under the road in the release: no lift on either disk")

    def test_release_has_no_lidar(self):
        cold, warm = self._pair(())
        self.assertEqual(cold, warm, "the lift follows the raw cache's contents, not the DEM's data")
        self.assertEqual(cold, 2.0)


class Fetcher:
    """netfetch.Fetcher stand-in for Mapterhorn's tiles: has (a set of (z, x, y)) served as terrarium PNGs (100 m),
    the rest 404; fail=True: every tile request fails."""

    def __init__(self, has=(), fail=False):
        self.has, self.fail, self.calls = set(has), fail, []

    def get(self, url, *, kind="demand", headers=None, max_bytes=None, lane=None):
        from PIL import Image
        z, x, y = url.rsplit(".", 1)[0].rsplit("/", 3)[1:]
        k = (int(z), int(x), int(y))
        self.calls.append(k)
        if self.fail:
            raise netfetch.FetchFailed("simulated", url, netfetch.host_of(url))
        if k not in self.has:
            raise netfetch.NotFound("404", url, netfetch.host_of(url))
        v = 100 + 32768
        a = np.zeros((512, 512, 3), np.uint8)
        a[..., 0], a[..., 1] = v // 256, v % 256
        buf = io.BytesIO()
        Image.fromarray(a).save(buf, "PNG")
        return types.SimpleNamespace(body=buf.getvalue())

    def miss_alive(self, path, url):
        return False

    def register_chain(self, name, urls):
        pass


class RealDem(unittest.TestCase):
    """A real dem.Dem: no file list (every deeper tile listed unless the test says), no archives, no tile host packs;
    its release the endpoint's (no stand-in)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.dems = []
        p = mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        for d in self.dems:
            for pool in (d.pool, d.urgent_pool, d.probe_pool):
                pool.shutdown(wait=True)
        self.tmp.cleanup()

    def dem(self, fetcher, listed=True):
        d = demmod.Dem(self.root, fetch_workers=1, fetcher=fetcher)
        d.archives, d.cdn_release, d.ground_filter = None, None, False
        d._listed = lambda z, x, y: listed
        self.dems.append(d)
        return d

    def raw(self, d, key):
        return d._path(demmod.MAPTERHORN, *key)

    def deep(self, d):
        return bool(np.asarray(d.deep_at(np.array([LAT]), np.array([LON])), bool)[0])


class T2CachedAnswerIgnoresDisk(RealDem):
    def test_raw_file_appears_and_goes(self):
        k16 = tile_of(16)
        f = Fetcher({k16})
        d = self.dem(f)
        self.assertFalse(os.path.exists(self.raw(d, k16)))
        self.assertTrue(self.deep(d), "the release has the z16 tile: lidar, though no raw file was on disk")
        self.assertTrue(os.path.exists(self.raw(d, k16)), "(fetched through _download: kept on disk)")
        n = len(f.calls)
        os.remove(self.raw(d, k16))
        self.assertTrue(self.deep(d), "the raw file gone: the same (clean) answer")
        self.assertEqual(len(f.calls), n, "the clean answer is kept: no request again")
        self.assertTrue(all(k[0] == d.release for k in d._deep_memo), "the answers kept per release")

    def test_written_after_a_clean_no(self):
        f = Fetcher(())             # (no deeper tile in the release here)
        d = self.dem(f)
        self.assertFalse(self.deep(d))
        touch_dir = os.path.dirname(self.raw(d, tile_of(16)))
        os.makedirs(touch_dir, exist_ok=True)
        open(self.raw(d, tile_of(16)), "wb").close()
        self.assertFalse(self.deep(d), "a file landing on disk later does not change the kept clean answer")


class T3MirrorWithoutRawFile(RealDem):
    def test_decoded_tile_served_from_the_mirror(self):
        if demmod.MIRROR_MB <= 0:
            self.skipTest("no decoded mirror in this configuration")
        k16 = tile_of(16)
        f = Fetcher({k16})
        self.dem(f)._load_tile(k16)
        d = self.dem(f)
        self.assertIsNotNone(d._mirror_get(k16), "(the decoded tile is in the mirror)")
        os.remove(self.raw(d, k16))         # (the cache's size cap evicted the raw file)
        self.assertTrue(self.deep(d), "a tile read from the mirror is still lidar")


class T4FetchErrorFaultsAndIsNotKept(RealDem):
    def test_error(self):
        k16 = tile_of(16)
        f = Fetcher({k16}, fail=True)
        d = self.dem(f)
        with revisit.scope() as outer:
            with revisit.scope() as inner:
                self.assertFalse(self.deep(d))
        self.assertFalse(inner.complete, "the probe failed: the reading build is short")
        self.assertFalse(outer.complete, "and so is the build around it (the plan)")
        self.assertFalse(any(k[1:] == k16 for k in getattr(d, "_deep_memo", {})), "a failed probe is not kept")
        f.fail = False
        n = len(f.calls)
        with revisit.scope() as again:
            self.assertTrue(self.deep(d), "asked again: the release's answer")
        self.assertGreater(len(f.calls), n)
        self.assertTrue(again.complete)

    def test_field_lines_not_kept(self):
        """Through Field._lines (its own scope): the cell's lines are not kept and the plan's scope is short."""
        dem = FakeDem(self.root, (), fail=True)
        a, b, c = _patches()
        with a, b, c:
            fld = _field(dem)
            key = mapcells.cell_of(LAT, LON)
            with revisit.scope() as plan:
                fld._lines(key)
        self.assertFalse(plan.complete)
        self.assertEqual(fld.cells, {}, "lines made on a failed probe are not kept")


class T5NoRequestsWithoutLidar(RealDem):
    def test_unlisted(self):
        f = Fetcher(())
        d = self.dem(f, listed=False)
        with revisit.scope() as rd:
            self.assertFalse(self.deep(d))
        self.assertEqual(f.calls, [], "the file list says no deeper tile: no request")
        self.assertTrue(rd.complete)


class T6PlansKeyMoves(unittest.TestCase):
    def test_switch_version(self):
        """Plans are format-keyed and kept across updates: those made with EMBANK on before (a lift from the disk's
        state) are not read again. Unset (the default), nothing moves."""
        self.assertTrue(revisit.keyed_env("BNE_ROADSYS_EMBANK"))
        self.assertEqual(revisit.keyed_value("BNE_ROADSYS_EMBANK", "on"), "BNE_ROADSYS_EMBANK=on@v1")


class Fetcher404Expiring(Fetcher):
    """A remembered 404 (a pinned archive's miss) for every tile while alive; after it expires the endpoint serves
    the tiles in has."""

    alive = True

    def miss_alive(self, path, url):
        return self.alive


class T7EndpointSessionNotAuthoritative(RealDem):
    """(Codex e1 P1) In an endpoint session the live endpoint is the source: a z16 miss about to expire answers None
    before it is reached, a worker asking after expiry gets the endpoint's bytes. Neither answer may be kept: the
    probe faults the reading build (its lines and plan not kept) and nothing is memoised, before and after expiry."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(demmod, "ENDPOINT_RELEASE", None)     # (the endpoint publishes no release)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(revisit, "endpoint_session", lambda: True)
        p.start()
        self.addCleanup(p.stop)

    def _probe_lines(self, f):
        d = self.dem(f)
        d.sample = FakeDem.sample.__get__(d)          # (the same decoded fine heights in both workers)
        d.sample_raw12 = FakeDem.sample_raw12.__get__(d)
        a, b, c = _patches()
        with a, b, c:
            fld = _field(d)
            with revisit.scope() as plan:
                fld._lines(mapcells.cell_of(LAT, LON))
        return d, fld, plan

    def test_miss_crossing_expiry(self):
        f = Fetcher404Expiring({tile_of(16)})
        for alive in (True, False):         # (worker A before the miss expires, worker B after)
            f.alive = alive
            d, fld, plan = self._probe_lines(f)
            self.assertFalse(plan.complete, f"miss alive={alive}: the plan read a non-authoritative answer")
            self.assertEqual(fld.cells, {}, f"miss alive={alive}: the cell's lines are not kept")
            self.assertEqual(getattr(d, "_deep_memo", {}), {}, f"miss alive={alive}: nothing memoised")


if __name__ == "__main__":
    unittest.main()
