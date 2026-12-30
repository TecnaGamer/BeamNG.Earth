"""open3dEarth's terrain files in the elevation (o3iground.py, dem.Dem._instructions): the same ground as open3dEarth's own
program draws, faded at the border, in keys of their own, and nothing at all while they are off.

data/o3i/ground was written by open3dEarth's compiler.instr.terrain_site: an invented field of 1024 x 768 m near
Baltimore (posts every 2 m, a rough patch in it) and a small invented slope in the southern hemisphere. Needs the native
library (tools/build_o3i.py); without it only Off runs.
"""
import contextlib
import hashlib
import logging
import math
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import credits as creditsmod  # noqa: E402
import dem as demmod  # noqa: E402
import hrdem  # noqa: E402
import lidarz  # noqa: E402
import o3iground as G  # noqa: E402
import o3ilib  # noqa: E402
import revisit  # noqa: E402

SITE = Path(__file__).resolve().parent / "data" / "o3i" / "ground"
SURFACE = "dd986a0ffc9125c8ccce2a795b94a687e98bed21dcd0f64edad53dbb256dec64"      # terrain_site.surface's bytes
LAT, LON = 39.29186, -76.61664          # inside the field
E0, N0, WIDE, HIGH = 360000.0, 4350000.0, 1024.0, 768.0
USUAL = 25.0
SEA, LAND = slice(340, 380), np.r_[0:340, 380:512]           # rows of a tile

try:
    o3ilib._load()
    BUILT = True
except o3ilib.Refused:
    BUILT = False


def smooth(e, n):
    """The invented field without its rough patch."""
    return 40 + 0.02 * (e - E0) + 6 * np.sin((e - E0) / 170) * np.cos((n - N0) / 140)


def key_at(z, lat=LAT, lon=LON):
    return (z, *(int(v) for v in demmod._tile_xy(lat, lon, z)))


@contextlib.contextmanager
def installed(folder, freeze=True):
    """A server's process on the files in folder (None: off); everything put back afterwards."""
    with mock.patch.dict(os.environ), mock.patch.object(G, "_open", {}), \
            mock.patch.dict(creditsmod.ELEVATION), mock.patch.dict(creditsmod.SHORT):
        for name in (G.DIR, G.PIN):
            os.environ.pop(name, None)
        if folder is not None:
            os.environ[G.DIR] = str(folder)
        G._meets.cache_clear()
        revisit._switches.clear()
        try:
            if freeze:
                G.freeze(logging.getLogger("earthd.o3iground"))
            yield
        finally:
            G._meets.cache_clear()
            revisit._switches.clear()


class FlatDem(demmod.Dem):
    """No network: 25 m everywhere, a sea of exactly 0 in some rows of every tile."""

    def _make_tile0(self, key):
        self.served[key] = demmod.MAPTERHORN["name"]
        a = np.full((demmod.TILE, demmod.TILE), USUAL, np.float32)
        a[SEA] = 0
        return a


class Coarse(FlatDem):
    """25 m, tiles past z12 made from their z12 ancestor."""

    def _make_tile0(self, key):
        self.served[key] = demmod.MAPTERHORN["name"]
        if key[0] > 12:
            return self._from_ancestor(*key, 12)
        return np.full((demmod.TILE, demmod.TILE), USUAL, np.float32)


class Folder(unittest.TestCase):
    def setUp(self):
        logging.getLogger("earthd.o3iground").setLevel(logging.ERROR)
        self.addCleanup(logging.getLogger("earthd.o3iground").setLevel, logging.NOTSET)
        self.tmp = tempfile.mkdtemp(prefix="o3iground-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def copy(self):
        return Path(shutil.copytree(SITE, os.path.join(self.tmp, "a site")))

    def dem(self, kind=FlatDem):
        d = kind(os.path.join(self.tmp, "dem"), fetch_workers=2)
        self.addCleanup(d.pool.shutdown)
        return d


class Off(Folder):
    """The setting not used: the elevation, its keys and names as without this module. Runs without the library too."""

    def test_as_before(self):
        key = key_at(15)
        with installed(None), mock.patch.object(o3ilib, "_load", side_effect=AssertionError("loaded")):
            for kind in (FlatDem, Coarse):
                d = self.dem(kind)
                a = np.zeros((2, 2), np.float32)
                self.assertIs(d._instructions(key, a), a)
                self.assertIs(G.put_in(key, a), a)
                want = d._usual(key)
                with mock.patch.object(d, "_without_files", side_effect=AssertionError("asked")):
                    np.testing.assert_array_equal(d._make_tile(key), want)
            self.assertFalse(G.meets(key) or G.drawn(key) or G.active())
            self.assertEqual(G.tag(), "")
            self.assertNotIn("o3g", d._mirror_path(key) + demmod.provenance_id() + str(lidarz.lkey()))
            self.assertFalse(demmod._measured_files(np.array([LAT]), np.array([LON])).any())
            before = revisit.switches_key()
            revisit._switches.clear()
            os.environ[G.PIN] = "1-ab;field:" + "0" * 64
            self.assertNotEqual(revisit.switches_key(), before, "(on: another key)")

    def test_no_library(self):
        """The folder is named and the library is not built: off for the run, with a warning."""
        with mock.patch.object(o3ilib, "_load", side_effect=G.Refused("not built")), \
                self.assertLogs("earthd.o3iground", "WARNING"), installed(SITE):
            self.assertFalse(G.active())
            self.assertEqual(G.tag(), "")


@unittest.skipUnless(BUILT, "native/o3i is not built (tools/build_o3i.py)")
class Ground(Folder):
    # ---- the library

    def heights(self, a, level, *box):
        return a.call("heights", {"level": level, "box": box})[1]["mm"].reshape(box[3], box[2])

    def test_the_ground_open3dearth_draws(self):
        a = G.Area(str(SITE), "field")
        whole = self.heights(a, 3, 0, 0, 513, 385)
        self.assertEqual(hashlib.sha256(whole.astype("<i4").tobytes()).hexdigest(), SURFACE)
        rng = np.random.default_rng(1)
        for _ in range(60):             # any window, its edges on tile borders too, is a piece of it
            c, r = int(rng.integers(0, 32)) * 16, int(rng.integers(0, 24)) * 16
            w, h = int(rng.integers(1, 513 - c + 1)), int(rng.integers(1, 385 - r + 1))
            np.testing.assert_array_equal(self.heights(a, 3, c, r, w, h), whole[r:r + h, c:c + w])
        for level in range(3):
            g = 8 >> level
            np.testing.assert_array_equal(self.heights(a, level, 0, 0, 512 // g + 1, 384 // g + 1), whole[::g, ::g])

    def test_requests_that_are_not_proper(self):
        a = G.Area(str(SITE), "field")
        for level, box in ((4, (0, 0, 1, 1)), (-1, (0, 0, 1, 1)), (3, (0, 0, 514, 1)), (3, (0, 0, 0, 1)), (3, (0.5, 0, 1, 1)),
                           (3, (0, 385, 1, 1)), (3, (-1, 0, 1, 1)), (3, (0, 0, 1)), (3, (2 ** 32 - 1, 0, 2 ** 32 - 1, 1))):
            with self.subTest(level=level, box=box), self.assertRaises(G.Refused):
                a.call("heights", {"level": level, "box": list(box)})
        with self.assertRaises(G.Refused):
            a.call("mesh", {})
        for area in ("../field", "", None):
            with self.assertRaises((G.Refused, G.Unread)):
                G.Area(str(SITE), area)

    def test_damaged_files(self):
        site = self.copy()
        sha = G.Area(str(site), "field").sha
        index = site / "terrain" / "field" / sha[:16] / "index.json"
        good = index.read_bytes()
        index.write_bytes(good.replace(b"EPSG:26918", b"EPSG:26917"))
        with self.assertRaisesRegex(G.Unread, "not the pinned one"):
            G.Area(str(site), "field")
        index.write_bytes(good)
        a = G.Area(str(site), "field")
        for f in (site / "terrain" / "objects").rglob("*.o3i"):
            b = bytearray(f.read_bytes())
            b[-9] ^= 1
            f.write_bytes(b)
        with self.assertRaisesRegex(G.Unread, "not the one of the index"):
            self.heights(a, 3, 0, 0, 5, 5)
        shutil.rmtree(site / "terrain" / "objects")
        with self.assertRaises(G.Unread) as e:
            self.heights(a, 3, 0, 0, 5, 5)
        self.assertNotIn(self.tmp, str(e.exception), "no path in a reason")

    # ---- places

    def test_projection(self):
        """Against PROJ 9 (pyproj), one point of each family of zones."""
        for crs, lat, lon, e, n in (("EPSG:26918", 39.28987991641665, -76.62222415739006, 360100, 4350200),
                                    ("EPSG:6347", 39.28987991734152, -76.62222415739006, 360100, 4350200),
                                    ("EPSG:25832", 48.753012997393824, 9.001360479468786, 500100, 5400000),
                                    ("EPSG:32601", 63.11548986996494, -178.98230200486782, 400000, 7000000),
                                    ("EPSG:32756", -33.87640533007605, 151.2062369293569, 334100, 6250100)):
            with self.subTest(crs):
                a = G.Area.__new__(G.Area)
                a._handle = None
                a.zone, a.north0 = G._zone(crs)
                got = a.project([lat, lat], [lon, lon + 180.0])
                self.assertAlmostEqual(float(got[0][0]), e, 3)
                self.assertAlmostEqual(float(got[1][0]), n, 3)
                self.assertTrue(np.isnan(got[0][1]) and np.isnan(got[1][1]), "the other side of the Earth")
        for crs in ("EPSG:4326", "EPSG:3857", "EPSG:26924", "EPSG:2690", "utm", "EPSG:26918+5703"):
            with self.subTest(crs), self.assertRaises(G.Refused):
                G._zone(crs)

    def test_heights_of_every_zoom(self):
        a = G.Area(str(SITE), "field")
        for z, most in ((16, 0.07), (15, 0.07), (14, 0.09), (13, 0.35), (12, 1.3)):
            with self.subTest(z=z):
                key = key_at(z)
                h, w = a.tile(*key)
                e, n = a.project(*hrdem.tile_lat_lon(*key))
                rough = np.hypot(e - E0 - 300, n - N0 - 420) < 230
                inside = (w > 0) & ~rough
                self.assertGreater(inside.sum(), 1000)
                self.assertLess(np.abs(h - smooth(e, n))[inside].max(), most)
                # the weight: how deep in the area, over 60 m, the same whichever tile asks
                deep = np.minimum(np.minimum(e - E0, E0 + WIDE - e), np.minimum(n - N0, N0 + HIGH - n))
                np.testing.assert_allclose(w, np.clip(deep / 60, 0, 1), atol=1e-6)
        self.assertIsNone(a.tile(*key_at(15, LAT + 0.1)))
        s = G.Area(str(SITE), "south")
        h, w = s.tile(*key_at(16, -33.87640533007605, 151.2062369293569))
        e, n = s.project(*hrdem.tile_lat_lon(*key_at(16, -33.87640533007605, 151.2062369293569)))
        ok = w > 0
        self.assertLess(np.abs(h - (20 + (e - 334000) * 0.05 + (n - 6250000) * 0.1))[ok].max(), 0.03)

    def test_neighbouring_tiles_agree(self):
        """Averaged for the distance, both sides of a tile border still come from the same posts."""
        a = G.Area(str(SITE), "field")
        e, n = np.meshgrid(np.linspace(E0 + 262, E0 + 700, 40), np.linspace(N0 + 230, N0 + 600, 40))
        for px in (1.0, 3.0, 9.0, 16.0, 40.0, 70.0):
            whole = a.grid(px, e, n)
            part = a.grid(px, e[:, 20:], n[:, 20:])
            with self.subTest(px=px):
                self.assertEqual(whole[1], part[1])
                c, r = (round((part[k] - whole[k]) / whole[1]) for k in (2, 3))
                h = part[0]
                # (a grid's own outermost posts are its margin: read by no point)
                np.testing.assert_array_equal(h[1:-1, 1:-1], whole[0][r:, c:][:h.shape[0], :h.shape[1]][1:-1, 1:-1])
                self.assertTrue(whole[1] == 2 or px / 2 < whole[1] <= px, whole[1])
                # and each height stands where the field has it (the rough patch is west of these)
                y, x = np.mgrid[:h.shape[0], :h.shape[1]] * part[1]
                self.assertLess(np.abs(h - smooth(part[2] + x, part[3] + y))[1:-1, 1:-1].max(), 0.45 if px > 16 else 0.07)

    # ---- in the elevation

    def test_in_the_dem(self):
        with installed(SITE):
            d = self.dem()
            for z in (15, 16):
                key = key_at(z)
                got = d._load_tile(key)
                self.assertEqual(got.dtype, np.float32)
                a = G._areas()[0]
                h, w = a.tile(*key)
                self.assertGreater((w[SEA] > 0).sum(), 1000)
                np.testing.assert_array_equal(got[SEA], 0, "the sea stays")
                np.testing.assert_allclose(got[LAND], (USUAL * (1 - w) + h * w)[LAND], atol=1e-4)
            np.testing.assert_array_equal(d._load_tile(key_at(15, LAT + 0.1))[LAND], USUAL)
            np.testing.assert_array_equal(d._load_tile(key_at(11))[LAND], USUAL, "the far field")
            got = float(d.sample(np.array([39.2899]), np.array([-76.6222]), 15)[0])
            e, n = a.project(39.2899, -76.6222)
            self.assertAlmostEqual(got, float(smooth(e, n)), delta=0.1)

    def test_measured_ground_is_lidar(self):
        """What asks for national lidar gets yes on measured files, whatever Mapterhorn has; not on derived ones."""
        with installed(SITE):
            d = self.dem()
            with mock.patch.object(d, "_coverage", return_value={}), mock.patch.object(d, "_download", return_value=None):
                self.assertFalse(d.coarse_at(LAT, LON))
                self.assertTrue(d.coarse_at(LAT + 0.1, LON))
                self.assertTrue(d.coarse_at(-33.8764, 151.2062))
                self.assertEqual(d.deep_at([LAT, LAT + 0.1, -33.8764], [LON, LON, 151.2062]).tolist(), [True, False, False])
        with installed(None):
            with mock.patch.object(d, "_coverage", return_value={}), mock.patch.object(d, "_download", return_value=None):
                self.assertTrue(d.coarse_at(LAT, LON))
                self.assertEqual(d.deep_at([LAT], [LON]).tolist(), [False])

    # ---- what is kept

    def names(self, d):
        near, by, away = key_at(15), key_at(16, 39.2985), key_at(15, LAT + 0.1)
        return {"near": d._mirror_path(near), "by": d._mirror_path(by), "away": d._mirror_path(away),
                "heights": demmod.provenance_id(), "switches": revisit.switches_key(), "lidar": lidarz.lkey()[0]}

    def test_keys(self):
        d = self.dem()
        with installed(None):
            off = self.names(d)
        with installed(SITE):
            on = self.names(d)
            self.assertFalse(G.Area(str(SITE), "field").meets(*key_at(16, 39.2985), 0), "beside the field")
        for name in off:
            (self.assertEqual if name == "away" else self.assertNotEqual)(on[name], off[name], name)
        # the same files elsewhere are the same; other files are not
        moved = self.copy()
        with installed(moved):
            self.assertEqual(self.names(d), on)
        shutil.rmtree(moved / "terrain" / "south")
        with installed(moved):
            other = self.names(d)
        for name in ("near", "heights", "switches", "lidar"):
            self.assertEqual(len({off[name], on[name], other[name]}), 3, name)
        # a folder named but nothing taken, or a pin left in the shell: as off
        with installed(None, freeze=False):
            os.environ[G.PIN] = "1;field:" + "0" * 64
            G.freeze()
            self.assertEqual(self.names(d), off)

    def test_the_mirror_holds_both(self):
        """A tile kept with the files is never read without them, nor the other way round."""
        key = key_at(15)
        with installed(None):
            usual = np.array(self.dem()._load_tile(key))
        with installed(SITE):
            ours = np.array(self.dem()._load_tile(key))
            d = self.dem()
            with mock.patch.object(d, "_make_tile", side_effect=AssertionError("made again")):
                np.testing.assert_array_equal(d._load_tile(key), ours)
        self.assertFalse(np.array_equal(usual, ours))
        with installed(None):
            d = self.dem()
            with mock.patch.object(d, "_make_tile", side_effect=AssertionError("made again")):
                np.testing.assert_array_equal(d._load_tile(key), usual)

    def test_a_missing_object_is_not_kept(self):
        site = self.copy()
        key = key_at(15)
        with installed(site):
            os.rename(site / "terrain" / "objects", site / "terrain" / "away")
            d = self.dem()
            with revisit.scope() as made:
                np.testing.assert_array_equal(d._load_tile(key)[LAND], USUAL)
            self.assertTrue(made.n)
            self.assertFalse(os.path.exists(d._mirror_path(key)))
            os.rename(site / "terrain" / "away", site / "terrain" / "objects")
            with revisit.scope() as made:
                self.assertGreater(np.abs(d._load_tile(key)[LAND] - USUAL).max(), 5)
            self.assertFalse(made.n)
            self.assertTrue(os.path.exists(d._mirror_path(key)))

    def test_a_worker_reads_the_frozen_build(self):
        """The site gets a newer build while the server runs: a process that starts later still reads the old one."""
        site = self.copy()
        with installed(site):
            sha = G._areas()[0].sha
            G._open.clear()
            pin = '{"build":"%s","manifest_sha256":"%s"}' % ("0" * 16, "0" * 64)
            (site / "terrain" / "field" / "latest.json").write_text(pin)
            self.assertEqual(G._areas()[0].sha, sha)
            G._open.clear()
            shutil.rmtree(site / "terrain" / "field")
            with self.assertLogs("earthd.o3iground", "WARNING"), self.assertRaises(G.Unread):
                G._areas()
            self.assertTrue(G.meets(key_at(15, LAT + 0.1)), "not known now: kept apart")

    # ---- the start

    def test_freeze(self):
        with installed(SITE):
            self.assertRegex(os.environ[G.PIN], r"\A1-[0-9a-f]{16};field:[0-9a-f]{64},south:[0-9a-f]{64}\Z")
            self.assertEqual(creditsmod.label("dem:o3i"),
                             "open3dEarth terrain files: Invented field (none needed); Invented slope (none needed)")
        site = self.copy()
        (site / "terrain" / "field" / "latest.json").write_bytes(b"{}")
        with self.assertLogs("earthd.o3iground", "WARNING") as said, installed(site):
            self.assertRegex(os.environ[G.PIN], r"\A1-[0-9a-f]{16};south:[0-9a-f]{64}\Z", "the good one alone")
        self.assertIn("area field", said.output[0])
        for folder in (self.tmp + "/none", self.tmp):
            with self.assertLogs("earthd.o3iground", "WARNING") as said, installed(folder):
                self.assertFalse(G.active())
                self.assertEqual(G.tag(), "")
                self.assertFalse(G.meets(key_at(15)))
            self.assertIn("off for this run", said.output[-1])

    def test_another_library(self):
        """Another build of the library: keys of its own; a worker that meets one after the start keeps nothing."""
        key, d = key_at(15), self.dem()
        with installed(SITE):
            one = self.names(d)
        load = o3ilib._load

        def other():
            lib = load()
            lib.digest = "0" * 16
            return lib
        with mock.patch.object(o3ilib, "_load", other), installed(SITE):
            two = self.names(d)
        for name in ("near", "heights", "switches", "lidar"):
            self.assertNotEqual(one[name], two[name], name)
        with installed(SITE), mock.patch.object(o3ilib, "_load", other):
            G._open.clear()
            with revisit.scope() as made:
                np.testing.assert_array_equal(self.dem()._load_tile(key)[LAND], USUAL)
            self.assertTrue(made.n)

    def test_the_border_fades_once(self):
        """A tile made from a coarser one that has the files' heights: the same fade as beside it, where the source is
        deep enough."""
        with installed(SITE):
            for z in (14, 16):
                area = G._areas()[0]
                d = self.dem(Coarse)
                x, y = key_at(z)[1:]
                key = next((z, x - i, y) for i in range(40) if (area.tile(z, x - i, y) or (0, np.ones(1)))[1].min() == 0)
                d._load_tile((12, key[1] >> z - 12, key[2] >> z - 12))      # (the ancestor, blended, in the LRU)
                h, w = area.tile(*key)
                self.assertGreater(((w > 0.2) & (w < 0.8)).sum(), 500)
                np.testing.assert_allclose(d._load_tile(key), USUAL * (1 - w) + h * w, atol=1e-4)

    def test_credit(self):
        class Frame:
            def enu_to_geodetic(self, e, n, _z):
                return LAT + n / 111000, LON + e / (111000 * math.cos(math.radians(LAT))), 0

        d = self.dem()
        d.served[key_at(15)] = demmod.MAPTERHORN["name"]
        for folder, want in ((SITE, True), (None, False)):
            with installed(folder):
                self.assertEqual("dem:o3i" in creditsmod.tile_sources(Frame(), (-50, -50, 50, 50), d, 15, None), want)


if __name__ == "__main__":
    unittest.main()
