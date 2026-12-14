"""polardem.py: the polar caps' DEM (Copernicus GLO-30 past Web Mercator's limit): file names, levels, the global
pixel grid, sampling across files, the antimeridian and the pole, missing files as sea level."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cog as cogmod  # noqa: E402
import polardem  # noqa: E402
import revisit  # noqa: E402


class FakeCog:
    """A file of the caps at a level: heights as a function of the pixel centres' lat / lon."""

    def __init__(self, lat_sw, lon_sw, level, fn):
        f = 1 << level
        cpd = polardem.band_cols(lat_sw)
        self.width, self.height = cpd // f, polardem.ROWS_PER_DEG // f
        rows = np.arange(self.height) * f + (f - 1) / 2.0
        cols = np.arange(self.width) * f + (f - 1) / 2.0
        lat = lat_sw + 1 - rows / polardem.ROWS_PER_DEG
        lon = lon_sw + cols / cpd
        self.grid = fn(lat[:, None], lon[None, :]).astype(np.float32)

    def read_window(self, col0, row0, w, h):
        return self.grid[row0:row0 + h, col0:col0 + w]


class Fake(polardem.PolarDem):
    def __init__(self, fn, existing):
        super().__init__("/nonexistent", None)
        self.fn, self._files, self.opened = fn, set(existing), []

    def _cog(self, name, level, cpd):
        parts = name.split("_")
        lat = int(parts[4][1:]) * (1 if parts[4][0] == "N" else -1)
        lon = int(parts[6][1:]) * (1 if parts[6][0] == "E" else -1)
        self.opened.append((name, level))
        c = FakeCog(lat, lon, level, self.fn)
        assert c.width * (1 << level) == cpd
        return c


def plane(lat, lon):
    return 2000.0 + (lat + 90.0) * 100.0 + np.cos(np.radians(lon)) * 0.0


class PolarDemTest(unittest.TestCase):
    def test_names_and_levels(self):
        self.assertEqual(polardem.file_name(-90, 0), "Copernicus_DSM_COG_10_S90_00_E000_00_DEM")
        self.assertEqual(polardem.file_name(86, -1), "Copernicus_DSM_COG_10_N86_00_W001_00_DEM")
        self.assertEqual(polardem.level_for(10), 0)
        self.assertEqual(polardem.level_for(70), 1)
        self.assertEqual(polardem.level_for(5000), polardem.LEVELS - 1)

    def test_global_grid(self):
        gx, gy = polardem.global_px(-89.0, 0.0, 0)
        self.assertEqual((gx, gy), (180 * 360, 179 * 3600))           # a file's north-west pixel centre
        gx3, gy3 = polardem.global_px(-89.0, 0.0, 3)
        self.assertAlmostEqual(gy3 * 8 + 3.5, gy)                      # overview pixel j: full j * 8 + 3.5

    def all_files(self):
        return {polardem.file_name(a, o) for a in range(-90, -84) for o in range(-180, 180)}

    def test_bands(self):
        self.assertEqual([polardem.band_cols(a) for a in (89, 85, 84, 80, -81, -85, -86, -90)],
                         [360, 360, 720, 720, 720, 720, 360, 360])
        self.assertEqual(polardem.file_lat(np.array([85.0, 85.0001, -85.0, -84.9999, -90.0])).tolist(),
                         [84, 85, -86, -85, -90])     # 85.0 N: N84's top row; 85.0 S: S86's

    def test_across_the_bands(self):
        """Points either side of 85 S (5" columns north of it, 10" south): one smooth surface, no step."""
        d = Fake(plane, self.all_files())
        lat = np.linspace(-84.95, -85.05, 41)
        lon = np.full(41, -175.37)
        np.testing.assert_allclose(d.sample(lat, lon, 30), plane(lat, lon), atol=1e-3)

    def test_sample_across_files_and_pole(self):
        d = Fake(plane, self.all_files())
        lat = np.array([-86.5, -86.0, -87.9999, -89.995, -90.0])
        lon = np.array([10.0, 179.9995, -180.0, 45.0, 0.0])
        want = plane(np.maximum(lat, -90 + 1 / 3600), lon)            # the pole: the grid's last row (1" short)
        np.testing.assert_allclose(d.sample(lat, lon, 30), want, atol=1e-3)
        ring = np.linspace(-180, 180, 37)
        h = d.sample(np.full(37, -89.9), ring, 30)                     # round the pole: every file
        np.testing.assert_allclose(h, plane(-89.9, 0), atol=0.05)
        self.assertTrue(all(level == polardem.LEVELS - 1 for _, level in d.opened[-36:]), "the coarsest level")

    def test_missing_files_are_sea_level(self):
        d = Fake(plane, set())
        np.testing.assert_array_equal(d.sample(np.array([89.99, 87.0]), np.array([0.0, 20.0]), 30), [0.0, 0.0])
        self.assertFalse(d.covers([89.9], [0.0]))
        self.assertTrue(Fake(plane, self.all_files()).covers([-89.9], [0.0]))


class Failing(Fake):
    """Fake with some listed files failing: their open raises (a layout the validation refuses, cogmod.CogError, as
    PolarDem._cog does), or their window read does (a range read gone bad)."""

    def __init__(self, fn, existing, bad=(), bad_read=()):
        super().__init__(fn, existing)
        self.bad, self.bad_read = set(bad), set(bad_read)

    def _cog(self, name, level, cpd, kind="demand"):
        if name in self.bad:
            raise cogmod.CogError(f"Copernicus {name}: unexpected layout")
        c = super()._cog(name, level, cpd)
        if name in self.bad_read:
            def broken(*a):
                raise OSError("range read failed")
            c.read_window = broken
        return c


class PolarFaultTest(unittest.TestCase):
    """tq440 P: a LISTED file that fails (validation or a window read) is a fault of the build that sampled it (its
    heights stand in as 0 m and must not be kept); no file listed there stays the canonical 0 m with no fault."""
    X = polardem.file_name(-87, 10)
    Y = polardem.file_name(-87, 11)

    def sampled(self, d, lat, lon, **kw):
        with revisit.scope() as b:
            h = d.sample(np.asarray(lat, np.float64), np.asarray(lon, np.float64), 30, **kw)
        return h, b.n

    def test_polar_listed_file_failure_faults(self):
        for kw in ({"bad": {self.X}}, {"bad_read": {self.X}}):
            h, n = self.sampled(Failing(plane, {self.X}, **kw), [-86.5], [10.5])
            self.assertGreater(n, 0, kw)
            np.testing.assert_array_equal(h, [0.0])
        h, n = self.sampled(Failing(plane, {self.X, self.Y}, bad={self.X}), [-86.5, -86.5], [10.5, 11.5])
        self.assertGreater(n, 0, "one of two listed files failed: the mosaic is short")

    def test_polar_unavailable_returns_none_with_fault(self):
        import dem
        from types import SimpleNamespace

        def down():
            raise OSError("tile list unreachable")
        me = SimpleNamespace(polar=lambda: SimpleNamespace(sample=lambda *a, **k: down()))
        with revisit.scope() as b:
            got = dem.Dem._polar_heights(me, np.array([-86.5]), np.array([10.5]), 12)
        self.assertIsNone(got)
        self.assertGreater(b.n, 0)
        with revisit.scope() as b2:          # (the cached-only path asks the disk only: a miss there is no fault)
            got = dem.Dem._polar_heights(me, np.array([-86.5]), np.array([10.5]), 12, cached_only=True)
        self.assertIsNone(got)
        self.assertEqual(b2.n, 0)

    def test_polar_corrupt_listed_tile_decode_error_faults_once(self):
        """Codex impl P2: a listed tile whose Deflate decode raises zlib.error (or struct.error, ValueError,
        IndexError on corrupt data) escaped the per-file handler and aborted the sampling: now that file's pixels
        stand in as 0 m with one fault, the other file's window is kept, no coverage stays 0 m with none."""
        import struct
        import zlib
        for err in (zlib.error("invalid stored block lengths"), struct.error("unpack requires a buffer"),
                    ValueError("cannot reshape"), IndexError("tile 7")):
            with self.subTest(type(err).__name__):
                d = Failing(plane, {self.X, self.Y}, bad_read={self.X})
                real = d._cog

                def cog(name, level, cpd, kind="demand", real=real, err=err):
                    c = real(name, level, cpd, kind)
                    if name == self.X:
                        def corrupt(*a):
                            raise err
                        c.read_window = corrupt
                    return c
                d._cog = cog
                lat, lon = [-86.5, -86.5, 89.99], [10.5, 11.5, 0.0]
                h, n = self.sampled(d, lat, lon)
                self.assertEqual(n, 1, "one fault for the failed file")
                self.assertEqual(h[0], 0.0)
                np.testing.assert_allclose(h[1], plane(np.array(-86.5), np.array(11.5)), atol=1e-3)
                self.assertEqual(h[2], 0.0)
        h, n = self.sampled(Failing(plane, set()), [89.99], [0.0])
        self.assertEqual((h.tolist(), n), ([0.0], 0))

    # -- guards: pass before and after --------------------------------------------------------------------------
    def test_polar_no_listed_file_zero_no_fault(self):
        h, n = self.sampled(Failing(plane, set(), bad={self.X}), [-86.5, 89.99], [10.5, 0.0])
        np.testing.assert_array_equal(h, [0.0, 0.0])
        self.assertEqual(n, 0)

    def test_polar_one_of_two_fails_keeps_good_window(self):
        lat, lon = [-86.5, -86.5], [10.5, 11.5]
        h, _n = self.sampled(Failing(plane, {self.X, self.Y}, bad={self.X}), lat, lon)
        np.testing.assert_allclose(h[1], plane(np.array(lat[1]), np.array(lon[1])), atol=1e-3)
        self.assertEqual(h[0], 0.0)

    def test_polar_cached_only_unchanged(self):
        h, n = self.sampled(Failing(plane, {self.X, self.Y}, bad={self.X}), [-86.5, -86.5], [10.5, 11.5],
                            cached_only=True)
        self.assertEqual(n, 0, "cached only: a file not on disk is no fault (the caller asks again with fetches)")
        self.assertTrue(np.isnan(h[0]) or h[0] == 0.0)
        np.testing.assert_allclose(h[1], plane(np.array(-86.5), np.array(11.5)), atol=1e-3)


if __name__ == "__main__":
    unittest.main()
