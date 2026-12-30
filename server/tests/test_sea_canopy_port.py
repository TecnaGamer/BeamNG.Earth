"""The sea cells' rasters (searaster.rs, seapolygons.rs) and the canopy's tops (vegcanopy.rs) against the Python they
replaced, bit for bit, on random and edge inputs."""
import math
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import fast  # noqa: E402
import seacarve  # noqa: E402
import seacarve_reference as old  # noqa: E402
import vegetation as veg  # noqa: E402

X, Y = 4823, 6160               # a z14 cell in Maryland


def bits(a):
    a = np.asarray(a)
    return a.dtype, a.shape, a.tobytes()


class Same(unittest.TestCase):
    def same(self, got, want, msg=None):
        if want is None or got is None:
            self.assertIs(got, want, msg)
        else:
            self.assertEqual(bits(got), bits(want), msg)


def blobs(rng, shape, n=6, r=(2, 9)):
    """Random discs and boxes: a mask with lakes, islands, narrow necks and pixels on the raster's edge."""
    y, x = np.indices(shape)
    m = np.zeros(shape, bool)
    for k in range(n):
        cy, cx, s = rng.integers(0, shape[0]), rng.integers(0, shape[1]), rng.integers(*r)
        d = (y - cy) ** 2 + (x - cx) ** 2 <= s * s if k % 2 else (abs(y - cy) <= s) & (abs(x - cx) <= s // 2)
        m = m & ~d if k % 5 == 4 else m | d
    return m


class Dem:
    """Deterministic heights by position; every question kept. kind: one of KINDS (zero: levels of both signed zeros)."""

    def __init__(self, kind, base=0.0):
        self.kind, self.base, self.asked = kind, base, []

    def sample(self, lat, lon, zoom):
        self.asked.append((bits(lat), bits(lon), zoom))
        if self.kind == "fail":
            raise OSError("no DEM")
        lat, lon = np.asarray(lat), np.asarray(lon)
        u = (np.abs(lat * 1.0e5) * 7.31 + np.abs(lon * 1.0e5) * 3.17) % 1.0
        z = {"flat": 0.0 * u, "rough": 9.0 * u, "steps": 0.12 * np.floor(4 * u), "nan": 0.1 * u, "tilt": 0.6 * u,
             "zero": np.where(u < 0.5, -0.04, 0.04), "minus": 0.0 * u - 0.0}[self.kind] + (self.base or 0.0)
        if self.kind == "minus":
            z = np.full(lat.shape, -0.0)
        if self.kind == "nan":
            z = np.where(u < 0.02, np.nan, z)
        return z


def carver(cls, dem):
    sc = cls.__new__(cls)
    sc.dem, sc._lock, sc._band_short = dem, threading.Lock(), set()
    return sc


KINDS = ("flat", "rough", "steps", "nan", "tilt", "zero", "minus", "fail")


class RasterTest(Same):
    def test_touches(self):
        rng = np.random.default_rng(1)
        for k in range(120):
            shape = tuple(rng.integers(3, 50, 2))
            m, other = blobs(rng, shape, 3, (1, 5)), blobs(rng, shape, 2, (1, 4))
            if k % 10 == 0:
                m[:] = False
            for reach in (0, 1, 2, 7, 8):
                self.assertIs(seacarve._touches(m, other, reach), old._touches(m, other, reach))

    def test_remove_wide(self):
        rng = np.random.default_rng(2)
        for _ in range(60):
            shape = tuple(rng.integers(8, 60, 2))
            river, k = blobs(rng, shape, 7, (2, 12)), int(rng.integers(1, 9))
            outline = river | (rng.random(shape) < 0.1)
            want = outline.copy()
            wide = seacarve.shore_steps(river, k) >= k
            for _ in range(k):
                q = np.pad(wide, 1)
                wide = (q[1:-1, 1:-1] | q[:-2, 1:-1] | q[2:, 1:-1] | q[1:-1, :-2] | q[1:-1, 2:]) & river
            want &= ~wide
            seacarve._raster_native().sea_remove_wide(river, seacarve.shore_steps(river, k), outline, k)
            self.same(outline, want)

    def test_river_levels_and_dry_lake_pixels(self):
        rng = np.random.default_rng(3)
        for t in range(48):
            m = blobs(rng, tuple(rng.integers(20, 150, 2)), 8, (4, 40))
            if not m.any():
                continue
            kind = KINDS[t % len(KINDS)]
            got, want = (carver(c, Dem(kind, 3.03 * (t % 3))) for c in (seacarve.SeaCarver, old.OldCarver))
            ox, oy = X * 1024 - 32 + t, Y * 1024 - 32
            self.same(got._river_levels(m, ox, oy), want._river_levels(m, ox, oy), kind)
            self.same(got._lake_dry(m, 0.4, ox, oy), want._lake_dry(m, 0.4, ox, oy), kind)
            self.assertEqual(got.dem.asked, want.dem.asked)

    def test_finish(self):
        rng = np.random.default_rng(4)
        nan = np.float32(np.nan)
        for t in range(80):
            n = 64
            sea = blobs(rng, (n, n), 5, (2, 14)) if t % 4 else np.zeros((n, n), bool)
            depth = (rng.random((n, n)) * 4).astype(np.float32)
            level = np.where(rng.random((n, n)) < (0.0, 0.02, 0.3)[t % 3], rng.choice([0.0, -0.0, 0.1, 5.3], (n, n)),
                             nan).astype(np.float32)
            outline = rng.random((n, n)) < (0.0, 0.03)[t % 2]
            bathy = rng.choice([np.nan, -0.5, -1.0, -1.01, -7.3, -95.0, 3.0], (n, n)).astype(np.float32)
            band = rng.choice([np.nan, np.inf, 0.4, 1.0, 12.7, 200.0], (n, n)).astype(np.float32)
            px, out = float(rng.uniform(0.4, 2.4)), []
            for cls in (seacarve.SeaCarver, old.OldCarver):
                sc = carver(cls, None)
                sc._bathy = lambda *a: bathy.copy() if t % 5 else None
                sc._bands = lambda *a: band.copy() if t % 3 else None
                sc._band_short.add((X, Y)) if t % 7 == 0 else None
                planes = depth.copy(), level.copy(), outline.copy()
                with mock.patch.multiple(seacarve, CELL_PX=56, PAD_PX=4), \
                        mock.patch.multiple(old, CELL_PX=56, PAD_PX=4), \
                        mock.patch.object(seacarve.natural, "BATHY", bool(t % 2)):
                    r = sc._finish(sea, *planes, (X - 1) * 56, (Y - 1) * 56, n, px, bool(t % 6))
                out.append((r and [bits(a) for a in r[:3]] + [r[3]], [bits(a) for a in planes[:2]]))
            self.assertTrue(out[0] == out[1], t)


def features(rng, ox, oy, n, count):
    """Random water polygons (holes, several parts, off the raster, on pixel centres) as mapgeom.Features-like."""
    polys = []
    for k in range(count):
        parts = []
        for _ in range(1 + k % 2):
            c, r = rng.uniform(-0.1, 1.1, 2) * n, rng.uniform(3, max(4.0, 0.35 * n))
            rings = []
            for s in (1.0, 0.45)[:1 + k % 3 % 2]:
                a = np.sort(rng.uniform(0, 2 * math.pi, int(rng.integers(3, 14))))
                p = c + (r * s * rng.uniform(0.6, 1.0, len(a)))[:, None] * np.column_stack((np.cos(a), np.sin(a)))
                p = np.floor(p) + 0.5 if k % 4 == 0 else p
                p = np.concatenate((p, p[:1])) if k % 2 else p
                lat, lon = seacarve._lonlat(p[:, 0] + ox, p[:, 1] + oy)
                rings.append(np.column_stack((lon, lat)))
            parts.append(rings)
        polys.append(parts)
    pick = lambda values: np.array([values[i] for i in rng.integers(0, len(values), count)], object)  # noqa: E731
    return SimpleNamespace(
        parts=lambda i: polys[i], ids=np.array([f"w{i // 2}" for i in range(count)], object),
        kind=np.where(rng.random(count) < 0.9, 3, 2).astype(np.uint8),
        attrs={"subtype": pick(["ocean", "lake", "pond", "water", "river", "stream", "canal", None]),
               "class": pick(["", "lake", "basin", "drain", "ditch", None]),
               "tags": pick(["", None, '{"water": "bay"}', '{"water":"harbour"}', '{"tidal": "yes"}', "{}"]),
               "name": pick(["", None, "Trevi FOUNTAIN", "Fountain", "Severn"]),
               "is_intermittent": rng.random(count) < 0.15})


class PolygonTest(Same):
    def test_rows(self):
        rng = np.random.default_rng(5)
        for t in range(60):
            f = features(rng, 0, 0, 40, int(rng.integers(0, 40)))
            for key in ("class", "tags", "name", "is_intermittent")[:t % 5]:
                del f.attrs[key]
            got = seacarve._water_rows(f, True)
            o = old.OldCarver
            for a, b in zip(got, (o._sea_rows(f), o._river_rows(f), o._lake_rows(f))):
                self.same(a, b)
            sea, rivers, lakes = seacarve._water_rows(f, False)
            self.same(sea, got[0])
            self.assertEqual((len(rivers), len(lakes)), (0, 0))

    def test_rasterise(self):
        rng = np.random.default_rng(6)
        ox, oy = X * 1024 - 32, Y * 1024 - 32
        for n in (1, 31, 64, 65, 130):
            f = features(rng, ox, oy, n, 40)
            got, want = np.zeros((n, n), bool), np.zeros((n, n), bool)
            for i in range(40):         # (each on its own, then all of them over one another)
                a, b = np.zeros((n, n), bool), np.zeros((n, n), bool)
                for g, w in ((a, b), (got, want)):
                    seacarve.SeaCarver._rasterise(f, i, g, ox, oy)
                    old.OldCarver._rasterise(f, i, w, ox, oy)
                    self.same(g, w, (n, i))

    def test_probes_and_levels(self):
        rng = np.random.default_rng(7)
        for t in range(64):
            shape = tuple(rng.integers(12, 200, 2))
            m = blobs(rng, shape, 7, (2, 60 if t % 2 else 7))
            if t % 16 == 0:
                m[:] = False
            wet = m | blobs(rng, shape, 3)
            kind, base = KINDS[t % len(KINDS)], (0.0, 14.8, 176.0)[t % 3]
            got, want = (carver(c, Dem(kind, base)) for c in (seacarve.SeaCarver, old.OldCarver))
            at = m, X * 1024 + t, Y * 1024
            self.assertEqual(got._near_sea_level(*at), want._near_sea_level(*at))
            out = []
            for sc in (got, want):
                for call in (lambda: sc._shore_ground(*at, wet), lambda: sc._shore_ground(*at),
                             lambda: sc._lake_level(*at, 1.5, wet=wet)):
                    try:
                        out.append(repr(call()).replace("np.float64(", "").rstrip(")"))
                    except ValueError as e:         # (a NaN height in a lake: as before)
                        out.append(str(e))
            self.assertEqual(out[:3], out[3:], (t, kind))
            self.assertEqual(got.dem.asked, want.dem.asked, "the same heights asked in the same order")


class CellTest(Same):
    def test_whole_cells(self):
        """_build_cell with rivers, lakes, islands, tagged harbours, the sea; with and without bathymetry."""
        n = seacarve.CELL_PX + 2 * seacarve.PAD_PX
        ox, oy = X * seacarve.CELL_PX - seacarve.PAD_PX, Y * seacarve.CELL_PX - seacarve.PAD_PX
        dems = ("flat", 3.0), ("steps", 0.0), ("zero", 0.0), ("rough", 20.0), ("tilt", 1.0)
        for t, (kind, base) in enumerate(dems):
            rng = np.random.default_rng(80 + t)
            cells = {(X + dx, Y + dy): features(rng, ox, oy, n, 9 if (dx, dy) == (0, 0) else 1)
                     for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
            bathy = np.where(rng.random((n, n)) < 0.5, -9.5, 2.0).astype(np.float32)
            out = []
            for cls in (seacarve.SeaCarver, old.OldCarver):
                sc = carver(cls, Dem(kind, base))
                sc._water = lambda key: cells[key[1:]]
                sc._waters = lambda keys: [cells[k[1:]] for k in keys]
                sc._river_line_px = lambda *a: None
                sc._carve_lines = lambda *a: None
                sc._bathy = lambda *a: bathy.copy()
                sc._bands = lambda *a: None
                r, pre = sc._build_cell(X, Y, bool(t % 2))
                out.append((r and [bits(a) for a in r[:3]] + [r[3]], pre and [bits(a) for a in pre[:4]], sc.dem.asked))
            self.assertIsNotNone(out[1][0])
            self.assertTrue(out[0] == out[1], kind)


def old_tops(data, nodata, ci, rj, blocked, deck, road, curb, push, k):
    """vegetation._build_items' smoothing, maxima and street trees before vegcanopy.rs (a5dc53468)."""
    h = np.where(data == (nodata if nodata is not None else 255), 0, data).astype(np.float32)
    n_r, n_c = h.shape
    p = np.pad(h, 1, mode="edge")
    hs = sum(p[a:a + n_r, b:b + n_c] for a in range(3) for b in range(3)) / 9.0
    tops = np.zeros(h.shape, bool)
    bands = (veg.BUSH_MIN_M, veg.TREE_MIN_M, 1), (veg.TREE_MIN_M, 8.0, 2), (8.0, 15.0, 3), (15.0, 1e9, 4)
    for lo_m, hi_m, r in bands:
        band = (hs >= lo_m) & (hs < hi_m)
        if band.any():
            tops |= band & (hs >= fast._ef.disc_max(np.ascontiguousarray(hs, np.float32), max(1, int(round(r * k)))))
    tops &= ~blocked
    tops[~rj, :] = False
    tops[:, ~ci] = False
    tops &= ~deck
    blocked = blocked | deck
    on_road = tops & road
    tops &= ~road
    rj_, ri_ = np.nonzero(on_road)
    if len(rj_):
        nc = np.rint(ri_ + push[0, rj_, ri_]).astype(np.int64)
        nr = np.rint(rj_ + push[1, rj_, ri_]).astype(np.int64)
        ok = (nc >= 0) & (nc < n_c) & (nr >= 0) & (nr < n_r)
        ok[ok] &= ~blocked[nr[ok], nc[ok]] & ~curb[nr[ok], nc[ok]]
        moved = np.zeros(h.shape, bool)
        moved[nr[ok], nc[ok]] = True
        moved[~rj, :] = False
        moved[:, ~ci] = False
        hs = hs.copy()
        hs[nr[ok], nc[ok]] = np.maximum(hs[nr[ok], nc[ok]], hs[rj_[ok], ri_[ok]])
        tops |= moved
    return (hs, *np.nonzero(tops))


class CanopyPortTest(Same):
    def test_tops(self):
        rng = np.random.default_rng(9)
        for t in range(90):
            shape = tuple(rng.integers(1, 90, 2))
            top = (4, 12, 30, 255)[t % 4]
            data = rng.integers(0, top + 1, shape).astype(np.uint8)
            if t % 3 == 0:              # (flat crowns, plateaus: ties)
                data = np.kron(data, np.ones((5, 7), np.uint8))[:shape[0], :shape[1]]
            if t % 5 == 0:              # (a float raster, gaps in it, signed zeros)
                data = data.astype(np.float32) * np.float32(0.7) - np.float32(0.0)
                data[rng.random(shape) < 0.004] = np.nan
                data[rng.random(shape) < 0.3] = -0.0
            nodata = (None, 255, 0, -9999.0, 7)[t // 5 % 5]
            blocked, deck, road, curb = (rng.random(shape) < q for q in (0.1, 0.05, 0.4, 0.2))
            push = (rng.normal(0, 4, (3, *shape))).astype(np.float32)
            push[:2, rng.random(shape) < 0.3] = np.float32(0.5)
            push[2] = np.inf
            ci, rj = rng.random(shape[1]) < 0.9, rng.random(shape[0]) < 0.9
            k = veg._merc_k((0.0, 39.3, 52.0, 69.0, 84.9)[t % 5])
            want = old_tops(data, nodata, ci, rj, blocked, deck, road, curb, push, k)
            # (row-major, as Vegetation makes it before the call: the crops above are views)
            got = veg._canopy_kernel().veg_canopy(np.ascontiguousarray(data), nodata, ci, rj, blocked, deck, road, curb, push, k,
                                                  veg.BUSH_MIN_M, veg.TREE_MIN_M)
            for name, a, b in zip(("heights", "rows", "columns"), got, want, strict=True):
                if a.dtype == np.float32:       # (a NaN is a NaN: its sign bit is the CPU's)
                    a, b = (np.where(np.isnan(v), np.float32(np.nan), v) for v in (a, b))
                self.same(a, b, (t, name))

    def test_window(self):
        rng = np.random.default_rng(10)
        for t in range(40):
            grid = np.zeros(tuple(rng.integers(1, 40, 2)), np.uint8)
            x0, y0 = rng.uniform(-2e7, 2e7, 2).tolist()
            dx, dy = (1.194, 1.194) if t % 2 else (1.0, 0.5)
            if t % 4 == 0:              # (pixel centres on the cell's edges)
                x0, y0 = float(round(x0)), float(round(y0))
            box = x0 + 2.5 * dx, y0 - 20.5 * dy, x0 + rng.integers(1, 30) * dx + 0.5 * dx, y0 - 1.5 * dy
            mx = x0 + (np.arange(grid.shape[1]) + 0.5) * dx
            my = y0 - (np.arange(grid.shape[0]) + 0.5) * dy
            ci, rj = (mx >= box[0]) & (mx < box[2]), (my > box[1]) & (my <= box[3])
            got = veg._canopy_kernel().veg_canopy_window(grid, (x0, y0, dx, dy), box)
            if not ci.any() or not rj.any():
                self.assertIsNone(got)
                continue
            for a, b in zip(got, (mx, my, ci, rj)):
                self.same(a, b)


if __name__ == "__main__":
    unittest.main()
