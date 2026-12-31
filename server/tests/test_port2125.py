"""The kernels of PR 2125 (cog, farcover, farhorizon, farpvs/prepare, featurebounds, buildingfilter) against the Python
they replaced (old_*: wave 4's text), bit for bit."""
import math
import sys
import types
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(SERVER / "tests"))
import cog  # noqa: E402
import dem as demmod  # noqa: E402
import dmath  # noqa: E402
import dnp  # noqa: E402
import farfield  # noqa: E402
import farpvs  # noqa: E402
import fast  # noqa: E402
import mapgeom  # noqa: E402
import rangeread  # noqa: E402

FIX = SERVER / "tests" / "fixtures"
NATIVE = all(getattr(fast._ef, n, None) == 1 for n in (
    "COG_ABI", "FAR_COVER_ABI", "FAR_HORIZON_ABI", "FAR_VISIBILITY_ABI", "FEATURE_BOUNDS_ABI", "BUILDING_FILTER_ABI"))


def old_packbits(data, size):
    out = bytearray()
    i, n = (0, len(data))
    while i < n and len(out) < size:
        c = data[i]
        i += 1
        if c < 128:
            out += data[i:i + c + 1]
            i += c + 1
        elif c > 128:
            out += bytes([data[i]]) * (257 - c)
            i += 1
    return bytes(out)


def old_groups(self, idx):
    have = sorted((i for i in idx if self.counts[i] > 0 and self.offsets[i] > 0), key=lambda i: self.offsets[i])
    groups, cur, end = ([], [], 0)
    for i in have:
        o, e = (int(self.offsets[i]), int(self.offsets[i] + self.counts[i]))
        if cur and o - end > cog.MERGE_GAP:
            groups.append(cur)
            cur = []
        end = e if not cur else max(end, e)
        cur.append(i)
    if cur:
        groups.append(cur)
    return groups


def old_sample_bilinear(self, col, row):
    col = np.asarray(col, np.float64).ravel()
    row = np.asarray(row, np.float64).ravel()
    shape = np.shape(col)
    c0 = np.floor(col).astype(np.int64)
    r0 = np.floor(row).astype(np.int64)
    fu, fv = ((col - c0).astype(np.float32), (row - r0).astype(np.float32))
    out = np.zeros(shape, np.float32)
    ok = (r0 >= 0) & (r0 + 1 < self.height) & (c0 >= 0) & (c0 + 1 < self.width)
    if not ok.any():
        return (out, ok)
    th, tw = (self.tile_h, self.tile_w)
    rr, cc = (r0[ok], c0[ok])
    blks = []
    for dr, dc in ((0, 0), (0, 1), (1, 0), (1, 1)):
        blks.append((rr + dr) // th * self.tiles_x + (cc + dc) // tw)
    uniq = np.unique(np.concatenate(blks))
    present = (self.counts[uniq] > 0) & (self.offsets[uniq] > 0)
    blocks = self._blocks([int(b) for b in uniq[present]])
    fill = np.float32(np.nan)
    stack = np.full((len(uniq), th, tw), fill, np.float32)
    for k, b in enumerate(uniq.tolist()):
        a = blocks.get(b)
        if a is not None:
            stack[k, :a.shape[0], :a.shape[1]] = a
    v = []
    for (dr, dc), blk in zip(((0, 0), (0, 1), (1, 0), (1, 1)), blks):
        pos = np.searchsorted(uniq, blk)
        r, c = (rr + dr, cc + dc)
        x = stack[pos, r - blk // self.tiles_x * th, c - blk % self.tiles_x * tw]
        if self.nodata is not None:
            x[x == np.float32(self.nodata)] = np.nan
        v.append(x)
    a00, a01, a10, a11 = v
    fu_, fv_ = (fu[ok], fv[ok])
    h = (a00 * (1 - fu_) + a01 * fu_) * (1 - fv_) + (a10 * (1 - fu_) + a11 * fu_) * fv_
    good = np.isfinite(h)
    idx = np.nonzero(ok)[0]
    ok[idx[~good]] = False
    out[idx[good]] = h[good]
    return (out, ok)


def old_sample_nearest(self, col, row):
    c = np.floor(np.asarray(col, np.float64).ravel()).astype(np.int64)
    r = np.floor(np.asarray(row, np.float64).ravel()).astype(np.int64)
    out = np.zeros(c.shape, np.float32)
    ok = (r >= 0) & (r < self.height) & (c >= 0) & (c < self.width)
    if not ok.any():
        return (out, ok)
    rr, cc = (r[ok], c[ok])
    blk = rr // self.tile_h * self.tiles_x + cc // self.tile_w
    uniq = np.unique(blk)
    present = (self.counts[uniq] > 0) & (self.offsets[uniq] > 0)
    blocks = self._blocks([int(b) for b in uniq[present]])
    v = np.full(rr.shape, np.nan, np.float32)
    for b, a in blocks.items():
        m = blk == b
        ty, tx = divmod(b, self.tiles_x)
        v[m] = a[rr[m] - ty * self.tile_h, cc[m] - tx * self.tile_w]
    if self.nodata is not None:
        v[v == np.float32(self.nodata)] = np.nan
    good = np.isfinite(v)
    idx = np.nonzero(ok)[0]
    ok[idx[~good]] = False
    out[idx[good]] = v[good]
    return (out, ok)


def old_merc(lat, lon, zoom):
    w = 2 ** zoom * demmod.TILE
    lat = np.clip(lat, -demmod.MAX_LAT, demmod.MAX_LAT)
    fx = (np.asarray(lon, np.float64) / 360.0 + 0.5) * w
    fy = (0.5 - dnp.arcsinh(dnp.tan(np.radians(lat))) / (2 * np.pi)) * w
    return (fx, fy)


def old_horizon_grid(frame, dem, half, zoom=farfield.HORIZON_DEM_ZOOM, block=farfield.HORIZON_BLOCK, cache=None):
    s = farfield.level_size(farfield.HORIZON_GRID_LEVEL)
    n = int(round(2 * half / s))
    e = (np.arange(2 * n + 1) - n) * (s / 2.0)
    X, Y = np.meshgrid(e, e)
    lat, lon, _ = frame.enu_to_geodetic(X, Y, 0.0)
    nb = demmod.TILE // block
    while True:
        w = 2 ** zoom * demmod.TILE
        fx, fy = old_merc(lat, lon, zoom)
        fx = fx - w * np.round((fx - fx[n, n]) / w)
        bx = np.floor(fx / block).astype(np.int64)
        by = np.clip(np.floor(fy / block).astype(np.int64), 0, 2 ** zoom * nb - 1)
        tx0, tx1 = (int(bx.min() - 1) // nb, int(bx.max() + 1) // nb)
        ty0, ty1 = (max(0, int(by.min() - 1) // nb), min(2 ** zoom - 1, int(by.max() + 1) // nb))
        if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) <= farfield.HORIZON_DEM_TILES or zoom == 0:
            break
        zoom -= 1
    keys = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]
    todo = [(zoom, tx % 2 ** zoom, ty) for tx, ty in keys if cache is None or (zoom, tx % 2 ** zoom, ty, block) not in cache]
    if todo and hasattr(dem, 'tiles'):
        dem.tiles(todo)
    m = np.empty(((ty1 - ty0 + 1) * nb, (tx1 - tx0 + 1) * nb))
    for tx, ty in keys:
        k = (zoom, tx % 2 ** zoom, ty, block)
        a = cache.get(k) if cache is not None else None
        if a is None:
            a = farfield.dem_block_max(dem, *k)
            if cache is not None:
                cache[k] = a
        m[(ty - ty0) * nb:(ty - ty0 + 1) * nb, (tx - tx0) * nb:(tx - tx0 + 1) * nb] = a
    bx, by = (bx - tx0 * nb, by - ty0 * nb)
    views = [(bx[dj:dj + 2 * n:2, di:di + 2 * n:2], by[dj:dj + 2 * n:2, di:di + 2 * n:2]) for dj in range(3) for di in range(3)]
    x0 = np.clip(np.minimum.reduce([v[0] for v in views]) - 1, 0, m.shape[1] - 1)
    x1 = np.clip(np.maximum.reduce([v[0] for v in views]) + 1, 0, m.shape[1] - 1)
    y0 = np.clip(np.minimum.reduce([v[1] for v in views]) - 1, 0, m.shape[0] - 1)
    y1 = np.clip(np.maximum.reduce([v[1] for v in views]) + 1, 0, m.shape[0] - 1)
    base = np.empty((n, n))
    for cj in range(n):
        for ci in range(n):
            base[cj, ci] = m[y0[cj, ci]:y1[cj, ci] + 1, x0[cj, ci]:x1[cj, ci] + 1].max()
    merc = (zoom + int(round(dmath.log2(nb))), tx0 * nb, ty0 * nb, np.ascontiguousarray(m, np.float64))
    return base, zoom, merc


def old_cover_sink(grid, tbbox, heights, bx0, by0, square, margin=farfield.COVER_MARGIN):
    g = np.asarray(grid, np.float64)
    n = g.shape[0] - 1
    tx0, ty0, tx1, ty1 = tbbox
    sp = (tx1 - tx0) / n
    N = heights.shape[0]
    gx0 = max(0, int(math.ceil((tx0 - bx0) / square - 1e-09)))
    gx1 = min(N - 1, int(math.floor((tx1 - bx0) / square + 1e-09)))
    gy0 = max(0, int(math.ceil((ty0 - by0) / square - 1e-09)))
    gy1 = min(N - 1, int(math.floor((ty1 - by0) / square + 1e-09)))
    if gx0 > gx1 or gy0 > gy1:
        return None
    u = (bx0 + np.arange(gx0, gx1 + 1) * square - tx0) / sp
    i = np.clip(np.floor(u).astype(np.int64), 0, n - 1)
    fu = u - i
    worst = -math.inf
    for r0 in range(gy0, gy1 + 1, 128):
        r1 = min(gy1 + 1, r0 + 128)
        v = (by0 + np.arange(r0, r1) * square - ty0) / sp
        j = np.clip(np.floor(v).astype(np.int64), 0, n - 1)
        fv = (v - j)[:, None]
        z00, z10 = (g[j[:, None], i[None, :]], g[j[:, None], i[None, :] + 1])
        z01, z11 = (g[j[:, None] + 1, i[None, :]], g[j[:, None] + 1, i[None, :] + 1])
        bil = z00 * (1 - fu) * (1 - fv) + z10 * fu * (1 - fv) + z01 * (1 - fu) * fv + z11 * fu * fv
        top = bil + np.abs(z00 - z10 - z01 + z11) * 0.25
        worst = max(worst, float((top - heights[r0:r1, gx0:gx1 + 1]).max()))
    return max(0.0, worst) + margin


def old_group_deltas(group_tiles):
    adds, removes = group_tiles
    if not adds or not removes:
        return (0.0, 0.0)
    adds = [(t, np.asarray(g, np.float64)) for t, g in adds]
    removes = [(t, np.asarray(g, np.float64)) for t, g in removes]
    sp = min((t.size / (g.shape[0] - 1) for t, g in adds + removes))
    d_in = d_out = 0.0
    for ta, ga in adds:
        ab = ta.bbox
        for tr, gr in removes:
            rb = tr.bbox
            x0, y0, x1, y1 = (max(ab[0], rb[0]), max(ab[1], rb[1]), min(ab[2], rb[2]), min(ab[3], rb[3]))
            if x0 >= x1 or y0 >= y1:
                continue
            X, Y = np.meshgrid(x0 + np.arange(int(round((x1 - x0) / sp)) + 1) * sp, y0 + np.arange(int(round((y1 - y0) / sp)) + 1) * sp)
            z_new = farfield.surface_at(ga, ta.size / (ga.shape[0] - 1), X - ab[0], Y - ab[1])
            z_old = farfield.surface_at(gr, tr.size / (gr.shape[0] - 1), X - rb[0], Y - rb[1])
            dz = z_new - z_old
            d_in = max(d_in, float(dz.max()))
            d_out = max(d_out, float(-dz.min()))
    return (d_in, d_out)


def old_spread(a, f):
    b = a.copy()
    f(b[1:], a[:-1], out=b[1:])
    f(b[:-1], a[1:], out=b[:-1])
    c = b.copy()
    f(c[:, 1:], b[:, :-1], out=c[:, 1:])
    f(c[:, :-1], b[:, 1:], out=c[:, :-1])
    return c


def old_lonlat_boxes(self):
    got = self.__dict__.get('_ll_boxes')
    if got is None:
        n = len(self.part_off) - 1
        got = np.empty((max(n, 0), 4))
        got[:, :2], got[:, 2:] = (np.inf, -np.inf)
        if n > 0 and len(self.lonlat):
            c = self.coord_off[self.ring_off[self.part_off]]
            c0, c1 = (c[:-1], c[1:])
            ll = np.asarray(self.lonlat, np.float64)
            has = c1 > c0
            if has.any():
                got[has, 0] = mapgeom._reduce(np.minimum, ll[:, 0], c0[has], c1[has])
                got[has, 1] = mapgeom._reduce(np.minimum, ll[:, 1], c0[has], c1[has])
                got[has, 2] = mapgeom._reduce(np.maximum, ll[:, 0], c0[has], c1[has])
                got[has, 3] = mapgeom._reduce(np.maximum, ll[:, 1], c0[has], c1[has])
        self.__dict__['_ll_boxes'] = got
    return got


def old_ranges(a, b):
    ln = np.asarray(b, np.int64) - np.asarray(a, np.int64)
    total = int(ln.sum())
    if total == 0:
        return np.zeros(0, np.int64)
    first = np.concatenate([[0], np.cumsum(ln)[:-1]])
    return np.repeat(np.asarray(a, np.int64) - first, ln) + np.arange(total, dtype=np.int64)


def old_drop_huge(f, max_m2):
    n = len(f)
    if not n or not len(f.lonlat):
        return f
    part_off = np.asarray(f.part_off, np.int64)
    ring_off = np.asarray(f.ring_off, np.int64)
    coord_off = np.asarray(f.coord_off, np.int64)
    ok = (np.asarray(f.kind)[:n] == mapgeom.POLYGON) & (part_off[1:n + 1] > part_off[:n])
    cand = np.flatnonzero(ok)
    r0 = ring_off[part_off[cand]]
    a, b = (coord_off[r0], coord_off[r0 + 1])
    keep = b - a >= 3
    cand, a, b = (cand[keep], a[keep], b[keep])
    huge = []
    if len(cand):
        ln = b - a
        first = np.concatenate([[0], np.cumsum(ln)[:-1]])
        idx = np.repeat(a - first, ln) + np.arange(int(ln.sum()))
        nxt = idx + 1
        ends = np.cumsum(ln) - 1
        nxt[ends] = a
        ll = np.asarray(f.lonlat, np.float64)
        lat_mean = np.add.reduceat(ll[idx, 1], first) / ln
        k = np.repeat(dnp.cos(np.radians(lat_mean)) * 111320.0, ln)
        x, y = (ll[idx, 0] * k, ll[idx, 1] * 110540.0)
        xn, yn = (ll[nxt, 0] * k, ll[nxt, 1] * 110540.0)
        area = 0.5 * np.abs(np.add.reduceat(x * yn - y * xn, first))
        huge = [int(i) for i in cand[area > max_m2]]
    if not huge:
        return f
    lonlat = np.array(f.lonlat, np.float64, copy=True)
    en = None if f.en is None else np.array(f.en, np.float64, copy=True)
    for i in huge:
        a = f.coord_off[f.ring_off[f.part_off[i]]]
        b = f.coord_off[f.ring_off[f.part_off[i + 1]]]
        lonlat[a:b] = lonlat[a]
        if en is not None:
            en[a:b] = en[a]
    return replace(f, lonlat=lonlat, en=en)


def old_take(f, keep):
    keep = np.asarray(keep, bool)
    if len(keep) != len(f):
        raise ValueError('take: keep needs a value per feature')
    if keep.all():
        return f
    rows = np.flatnonzero(keep)
    part_off = np.asarray(f.part_off, np.int64)
    ring_off = np.asarray(f.ring_off, np.int64)
    coord_off = np.asarray(f.coord_off, np.int64)
    p0, p1 = (part_off[rows], part_off[rows + 1])
    parts = old_ranges(p0, p1)
    r0, r1 = (ring_off[parts], ring_off[parts + 1])
    rings = old_ranges(r0, r1)
    c0, c1 = (coord_off[rings], coord_off[rings + 1])
    coords = old_ranges(c0, c1)
    new_part_off = np.r_[0, np.cumsum(p1 - p0)].astype(np.int64)
    new_ring_off = np.r_[0, np.cumsum(r1 - r0)].astype(np.int64)
    new_coord_off = np.r_[0, np.cumsum(c1 - c0)].astype(np.int64)
    out = mapgeom.Features(f.layer, f.ids[rows], np.asarray(f.kind)[rows], new_part_off, new_ring_off, new_coord_off, np.asarray(f.lonlat, np.float64).reshape(-1, 2)[coords], None if f.en is None else np.asarray(f.en)[coords], None if f.own is None else np.asarray(f.own)[rows], None if f.clipped is None else np.asarray(f.clipped)[rows])
    out.attrs = {k: np.asarray(v)[rows] for k, v in f.attrs.items()}
    new_index = np.full(len(f), -1, np.int64)
    new_index[rows] = np.arange(len(rows))
    for k, r in f.rules.items():
        fi = new_index[np.asarray(r.feature, np.int64)] if len(r.feature) else np.zeros(0, np.int64)
        m = fi >= 0
        out.rules[k] = mapgeom.RuleTable(fi[m].astype(np.int32), np.asarray(r.value)[m], np.asarray(r.start)[m], np.asarray(r.end)[m])
    return out


def old_centres(self):
    frame = None
    n = len(self.part_off) - 1
    cx = np.full(n, np.nan)
    cy = np.full(n, np.nan)
    if n > 0 and len(self.lonlat):
        p0 = self.part_off[:-1]
        ok = self.part_off[1:] > p0
        r0 = self.ring_off[np.minimum(p0, len(self.ring_off) - 2)]
        ok &= self.ring_off[np.minimum(p0 + 1, len(self.ring_off) - 1)] > r0
        c0 = self.coord_off[np.minimum(r0, len(self.coord_off) - 2)]
        c1 = self.coord_off[np.minimum(r0 + 1, len(self.coord_off) - 1)]
        ok &= (c1 - c0) >= 4
        xy = self.xy_in(frame)
        cs = np.vstack([np.zeros((1, 2)), np.cumsum(xy, axis=0)])
        k = np.maximum(c1 - c0 - 1, 1)
        sx = cs[np.where(ok, c1 - 1, 0), 0] - cs[np.where(ok, c0, 0), 0]
        sy = cs[np.where(ok, c1 - 1, 0), 1] - cs[np.where(ok, c0, 0), 1]
        cx = np.where(ok, sx / k, np.nan)
        cy = np.where(ok, sy / k, np.nan)
    return cx, cy


class Dem:
    """Heights by position, one NaN pixel; the tiles asked for are noted."""

    def __init__(self):
        self.asked = []

    def tiles(self, keys):
        self.asked.append(list(keys))

    def sample(self, lat, lon, zoom):
        a = 900.0 * np.sin(np.asarray(lat) * 40.0) + 500.0 * np.cos(np.asarray(lon) * 31.0) - 100.0
        return a.astype(np.float32)


class Frame:
    def __init__(self, lat, lon):
        self.lat, self.lon = lat, lon

    def enu_to_geodetic(self, x, y, z):
        lon = self.lon + x / (111320.0 * math.cos(math.radians(min(abs(self.lat), 89.0))))
        return self.lat + y / 110540.0, (lon + 180.0) % 360.0 - 180.0, z


@unittest.skipUnless(NATIVE, "needs an earthfast with PR 2125's kernels")
class Port2125Test(unittest.TestCase):

    def same(self, a, b, note=""):
        a, b = np.asarray(a), np.asarray(b)
        self.assertEqual((a.dtype, a.shape), (b.dtype, b.shape), note)
        self.assertEqual(a.tobytes(), b.tobytes(), note)

    def test_cog_samples_and_reads(self):
        rng = np.random.default_rng(1)
        files = sorted(FIX.glob("dem_cog*.tif")) + sorted(FIX.glob("dem_strips*.tif"))
        self.assertTrue(files)
        for path in files:
            for nodata in ("own", "sampled"):
                c = cog.Cog(rangeread.MemoryRange(path.read_bytes()))
                if c.bands > 1:
                    continue
                if nodata == "sampled":         # (a value the image holds: whole neighbourhoods drop out)
                    c.nodata = float(np.asarray(c.read_window(0, 0, 8, 8))[3, 3])
                n = 3000
                col = np.r_[rng.uniform(-3, c.width + 3, n), 0.0, -0.0, c.width - 1.0, c.tile_w - 0.5, c.tile_w - 1.0]
                row = np.r_[rng.uniform(-3, c.height + 3, n), -0.0, 0.0, c.height - 1.0, c.tile_h - 0.5, 1.0]
                for old, new in ((old_sample_bilinear, c.sample_bilinear), (old_sample_nearest, c.sample_nearest)):
                    for (a, b) in zip(old(c, col, row), new(col, row)):
                        self.same(a, b, path.name)
                idx = [int(i) for i in rng.permutation(len(c.counts))]
                groups = old_groups(c, idx)
                runs = c._runs(idx)
                self.assertEqual([[i for i, _, _ in g] for _, _, g in runs], groups)
                self.assertEqual([(s, e) for s, e, _ in runs],
                                 [(int(c.offsets[g[0]]), max(int(c.offsets[i] + c.counts[i]) for i in g))
                                  for g in groups])

    def test_packbits(self):
        rng = np.random.default_rng(2)
        for _ in range(200):
            data = rng.integers(0, 256, 60, dtype=np.uint8).tobytes()
            for size in (0, 7, 5000):
                try:
                    want = old_packbits(data, size)
                except IndexError:
                    with self.assertRaises(IndexError):
                        cog._packbits(data, size)
                    continue
                self.assertEqual(cog._packbits(data, size), want)

    def test_horizon_grid(self):
        half = farfield.level_size(farfield.HORIZON_MAX_LEVEL)
        for lat, lon in ((46.0, 7.0), (0.0, 179.99), (84.9, -30.0)):
            old_dem, new_dem, old_cache, new_cache = Dem(), Dem(), {}, {}
            frame = Frame(lat, lon)
            base, zoom, merc = old_horizon_grid(frame, old_dem, half, cache=old_cache)
            got = farfield.horizon_grid(frame, new_dem, half, cache=new_cache)
            self.same(got.base, base)
            self.assertEqual((got.zoom, got.merc[:3]), (zoom, merc[:3]))
            self.same(got.merc[3], merc[3])
            self.assertEqual(new_dem.asked, old_dem.asked)
            self.assertEqual(list(new_cache), list(old_cache))

    def test_cover_and_deltas(self):
        rng = np.random.default_rng(3)
        heights = rng.uniform(0, 300, (256, 256))
        holed = heights.copy()
        holed[130, 40] = np.nan
        for bb in ((-100.0, -50.0, 156.0, 206.0), (200.0, 10.0, 712.0, 522.0), (900.0, 0.0, 1000.0, 100.0)):
            g = rng.uniform(0, 300, (33, 33)).astype(np.float32)
            for h in (heights, holed):
                self.assertEqual(farfield.cover_sink(g, bb, h, 0.0, 0.0, 1.0), old_cover_sink(g, bb, h, 0.0, 0.0, 1.0))
        q = rng.integers(0, 65536, (256, 256)).astype("<u2")
        want = old_cover_sink(g, (-100.0, -50.0, 156.0, 206.0), 5.5 + q[::-1] * (700.0 / 65536), 0.0, 0.0, 1.0)
        got = farfield.cover_block([("k", (-100.0, -50.0, 156.0, 206.0), g)], q[::-1], (0.0, 0.0), 1.0, 5.5, 700.0 / 65536)
        self.assertEqual(got, {"k": math.ceil(want * 100) / 100})

        def tile(x, y, size, n):
            return types.SimpleNamespace(bbox=(x, y, x + size, y + size), size=size), rng.uniform(0, 50, (n, n))
        sides = ([tile(0.0, 0.0, 512.0, 17)], [tile(256.0 * i, 256.0 * j, 256.0, 17) for i in (0, 1) for j in (0, 1)])
        self.assertEqual(farfield.group_deltas(sides), old_group_deltas(sides))

    @unittest.skipIf(getattr(fast._ef, "VERSION", 0) < 743, "needs an earthfast with FAR_DELTA_ABI 1 (743)")
    def test_deltas_of_single_precision_grids(self):
        """PR #2441: the swap worker's float32 grids go to Rust as they are, each vertex widened before the subtraction."""
        self.assertEqual(getattr(fast._ef, "FAR_DELTA_ABI", None), 1)
        rng = np.random.default_rng(2441)

        def tile(x, y, size, n, dtype=np.float32):
            return (types.SimpleNamespace(bbox=(x, y, x + size, y + size), size=size),
                    (900.0 + rng.uniform(0, 50, (n, n))).astype(dtype))

        def quarters(n, dtype=np.float32):
            return [tile(256.0 * i, 256.0 * j, 256.0, n, dtype) for i in (0, 1) for j in (0, 1)]
        finer = 0
        for n in (17, 9, 33) * 4:
            for sides in (([tile(0.0, 0.0, 512.0, 17)], quarters(n)), (quarters(n), [tile(0.0, 0.0, 512.0, 17)]),
                          ([tile(0.0, 0.0, 512.0, 17)], quarters(n, np.float64)),     # (mixed: both widened)
                          ([tile(0.0, 0.0, 512.0, 17, np.float64)], quarters(n))):
                want = old_group_deltas(sides)
                self.assertEqual([v.hex() for v in farfield.group_deltas(sides)], [v.hex() for v in want])
                self.assertGreater(min(want), 0.0)
                finer += any(float(np.float32(v)) != v for v in want)
        # (the witness: sums in single precision could not give these answers)
        self.assertGreater(finer, 10)

    def test_slope_rings(self):
        a = np.random.default_rng(4).uniform(-50, 900, (40, 40)).astype(np.float32)
        cell, pad = 90.0, 12.5
        lo, hi = old_spread(a, np.minimum), old_spread(a, np.maximum)
        hi += np.float32(pad)
        g = np.zeros_like(a)
        g[:, 1:-1] = np.abs(a[:, 2:] - a[:, :-2]) / (2 * cell)
        g[1:-1, :] = dnp.hypot(g[1:-1, :], np.abs(a[2:, :] - a[:-2, :]) / (2 * cell))
        g = np.maximum(g, (hi - lo - np.float32(pad)) / np.float32(3 * cell))
        sl = np.minimum(old_spread(g, np.maximum) * np.float32(1.3) + np.float32(0.05), np.float32(2.0))
        for x, y in zip(farpvs._visibility().far_pvs_raster(a, cell, pad, (True, 1.3, 0.05, 2.0)), (lo, hi, sl)):
            self.same(x, y)

    def features(self, seed, n=60):
        rng = np.random.default_rng(seed)
        parts, rings, coords, pts = [0], [0], [0], []
        for _ in range(n):
            for _ in range(int(rng.integers(0, 3))):
                for _ in range(int(rng.integers(1, 3))):
                    k = int(rng.integers(3, 25))
                    c = rng.uniform((7.0, 46.0), (7.1, 46.1))
                    p = c + rng.normal(0, float(rng.choice([1e-4, 1e-2])), (k, 2))
                    pts.append(np.r_[p, p[:1]])
                    coords.append(coords[-1] + k + 1)
                rings.append(len(coords) - 1)
            parts.append(len(rings) - 1)
        f = mapgeom.Features("buildings", np.arange(n), np.where(np.arange(n) % 7 == 0, 0, mapgeom.POLYGON),
                             np.array(parts), np.array(rings), np.array(coords), np.concatenate(pts), None,
                             np.arange(n) % 2 == 0, None)
        f.attrs = {"h": np.arange(n) * 1.5}
        at = np.sort(rng.integers(0, n, 40)).astype(np.int32)
        f.rules["r"] = mapgeom.RuleTable(at, np.arange(40), np.zeros(40), np.ones(40))
        return f

    def test_feature_filters(self):
        for seed in range(6):
            f = self.features(seed)
            keep = np.random.default_rng(seed).random(len(f)) < 0.5
            a, b = mapgeom.take(f, keep), old_take(f, keep)
            for k in ("ids", "kind", "part_off", "ring_off", "coord_off", "lonlat", "own"):
                self.same(getattr(a, k), getattr(b, k), k)
            self.same(a.attrs["h"], b.attrs["h"])
            for k in ("feature", "value", "start", "end"):
                self.same(getattr(a.rules["r"], k), getattr(b.rules["r"], k), k)
            self.same(mapgeom.drop_huge(f, 5000.0).lonlat, old_drop_huge(f, 5000.0).lonlat)

    def test_feature_bounds(self):
        for case in ("plain", "nan", "zero", "none"):
            f = self.features(9)
            if case == "nan":
                f.lonlat[5] = np.nan
            elif case == "zero":
                f.lonlat[::3, 0] = -0.0
                f.lonlat[1::3, 0] = 0.0
            elif case == "none":
                f = f.__class__("buildings", f.ids[:0], f.kind[:0], np.zeros(1, np.int64), np.zeros(1, np.int64),
                                np.zeros(1, np.int64), np.zeros((0, 2)), None, None, None)
            g = replace(f)
            self.same(f.lonlat_boxes(), old_lonlat_boxes(g), case)
            for a, b in zip(mapgeom.Features._measure(_Plane(f), object(), centres=True), old_centres(_Plane(f))):
                self.same(a, b, case)


class _Plane:
    """The features with their lon/lat as the frame's plane."""

    def __init__(self, f):
        self.part_off, self.ring_off, self.coord_off, self.lonlat = f.part_off, f.ring_off, f.coord_off, f.lonlat

    def xy_in(self, frame):
        return self.lonlat


if __name__ == "__main__":
    unittest.main()
