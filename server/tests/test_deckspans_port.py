"""deckspans.py's kernels (PRs #2449, #2450 and #2452: bridgelane.rs, deckspans.rs, bridge_steps.rs) against the numpy they
replaced, kept here as the reference (849ec3e82): the same bits, types and order. The old functions read the same
constants as the new ones (deckspans.PATH_TOL_M ...)."""
import math
import random
import sys
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deckspans as ds  # noqa: E402
import dmath  # noqa: E402
import dnp  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import geotiles  # noqa: E402

ABIS = ("BRIDGE_LANE_ABI", "DECK_SPANS_ABI", "BRIDGE_STEPS_ABI")


def old_end(xy, i):
    p = xy[i]
    return (int(round(float(p[0]) / ds.JOIN_Q)), int(round(float(p[1]) / ds.JOIN_Q)))


def old_chains(pieces):
    ends = {}
    for k, (_fid, xy) in enumerate(pieces):
        for side, i in ((0, 0), (1, len(xy) - 1)):
            ends.setdefault(old_end(xy, i), []).append((k, side))
    used = [False] * len(pieces)

    def other(node, k):
        at = ends.get(node, ())
        if len(at) != 2:
            return None
        a, b = at
        nxt = b if a[0] == k else a
        return None if nxt[0] == k or used[nxt[0]] else nxt

    out = []
    for k0, (_fid, xy0) in enumerate(pieces):
        if used[k0]:
            continue
        used[k0] = True
        pts = [p for p in np.asarray(xy0, np.float64)]
        # forwards from the last end, then backwards from the first
        for forward in (True, False):
            k = k0
            while True:
                node = old_end(np.asarray(pts), len(pts) - 1 if forward else 0)
                nxt = other(node, k)
                if nxt is None:
                    break
                k, side = nxt
                used[k] = True
                xy = np.asarray(pieces[k][1], np.float64)
                seq = list(xy) if side == 0 else list(xy[::-1])     # (from the shared end on)
                if forward:
                    pts.extend(seq[1:])
                else:
                    pts[:0] = seq[::-1][:-1]
        arr = np.asarray(pts, np.float64)
        bits = (1 if len(ends.get(old_end(arr, 0), ())) == 1 else 0) | (2 if len(ends.get(old_end(arr, len(arr) - 1), ()))
                                                                          == 1 else 0)
        out.append((arr, bits))
    return out


def old_thin(xy, n=ds.MAX_PTS):
    if len(xy) <= n:
        return xy
    idx = np.unique(np.round(np.linspace(0, len(xy) - 1, n)).astype(np.int64))
    return xy[idx]


def old_line_dist(xy, x, y):
    a, b = xy[:-1], xy[1:]
    ab = b - a
    L2 = np.maximum((ab * ab).sum(1), 1e-12)
    t = np.clip(((x - a[:, 0]) * ab[:, 0] + (y - a[:, 1]) * ab[:, 1]) / L2, 0.0, 1.0)
    return float(np.min(dnp.hypot(a[:, 0] + t * ab[:, 0] - x, a[:, 1] + t * ab[:, 1] - y)))


def old_message(aid, x, y, pieces, radius=ds.RADIUS_M):
    seen, uniq = set(), []
    for fid, xy in sorted(pieces, key=lambda p: (p[0], float(p[1][0][0]), float(p[1][0][1]))):
        key = (fid, tuple(np.round(xy[0], 2)), tuple(np.round(xy[-1], 2)), len(xy))
        if key in seen:                 # (a feature listed by several cells: once)
            continue
        seen.add(key)
        uniq.append((fid, xy))
    near = []
    for xy, bits in old_chains(uniq):
        d = old_line_dist(xy, x, y)
        if d <= radius:
            near.append((d, len(near), xy, bits))
    near.sort(key=lambda t: (t[0], t[1]))
    spans, abut = [], []
    for _d, _k, xy, bits in near[:ds.MAX_SPANS]:
        xy = old_thin(xy)
        spans.append([round(float(v), 1) for v in xy.reshape(-1)])
        abut.append(int(bits))
    return {"type": "deck_spans", "anchorId": int(aid), "cx": round(float(x), 1), "cy": round(float(y), 1),
            "r": float(radius), "spans": spans, "abut": abut}


def old_bridge_tiles(frame, pieces):
    segs = []
    for _fid, xy in pieces:
        xy = np.asarray(xy, np.float64)
        for i in range(len(xy) - 1):
            a, b = xy[i], xy[i + 1]
            n = max(1, int(math.ceil(dmath.hypot(float(b[0] - a[0]), float(b[1] - a[1])) / ds.LANE_STEP_M)))
            t = np.arange(n + 1, dtype=np.float64) / n
            p = a[None, :] + t[:, None] * (b - a)[None, :]
            segs.append(np.concatenate([p[:-1], p[1:]], 1))
    if not segs:
        return {}
    segs = np.concatenate(segs, 0)
    mid = np.zeros((len(segs), 3))
    mid[:, 0] = (segs[:, 0] + segs[:, 2]) * 0.5
    mid[:, 1] = (segs[:, 1] + segs[:, 3]) * 0.5
    lla = geotiles.world_to_geodetic(frame, mid)
    gx, gy = geotiles.tile_of(np.asarray(lla[0], np.float64), np.asarray(lla[1], np.float64))
    out = {}
    for k in sorted(set(zip(np.asarray(gx).tolist(), np.asarray(gy).tolist()))):
        m = (np.asarray(gx) == k[0]) & (np.asarray(gy) == k[1])
        out[(int(k[0]), int(k[1]))] = segs[m]
    return out


def old_on_path(segs, path):
    a, b = path[:-1, :2], path[1:, :2]
    ea, eb = path[:-1, 2], path[1:, 2]
    ab = b - a
    L = dnp.hypot(ab[:, 0], ab[:, 1])
    ok = L > 1e-6
    if not ok.any():
        return False
    a, ab, L, ea, eb = a[ok], ab[ok], L[ok], ea[ok], eb[ok]
    # (only the legs whose box comes within ds.PATH_TOL_M of the steps' box: a few of the path's ~100-160)
    lo = np.minimum(segs[:, 0:2].min(0), segs[:, 2:4].min(0)) - ds.PATH_TOL_M
    hi = np.maximum(segs[:, 0:2].max(0), segs[:, 2:4].max(0)) + ds.PATH_TOL_M
    e = a + ab
    ok = (np.maximum(a[:, 0], e[:, 0]) >= lo[0]) & (np.minimum(a[:, 0], e[:, 0]) <= hi[0]) & \
        (np.maximum(a[:, 1], e[:, 1]) >= lo[1]) & (np.minimum(a[:, 1], e[:, 1]) <= hi[1])
    if not ok.any():
        return False
    a, ab, L, ea, eb = a[ok], ab[ok], L[ok], ea[ok], eb[ok]
    mx = (segs[:, 0] + segs[:, 2]) * 0.5
    my = (segs[:, 1] + segs[:, 3]) * 0.5
    t = np.clip(((mx[:, None] - a[None, :, 0]) * ab[None, :, 0] + (my[:, None] - a[None, :, 1]) * ab[None, :, 1])
                / (L * L)[None, :], 0.0, 1.0)
    d = dnp.hypot(a[None, :, 0] + t * ab[None, :, 0] - mx[:, None], a[None, :, 1] + t * ab[None, :, 1] - my[:, None])
    j = np.argmin(d, 1)                         # each step's nearest path leg
    n = np.arange(len(segs))
    near = d[n, j] <= ds.PATH_TOL_M
    if not near.any():
        return False
    sx, sy = segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1]
    sl = np.maximum(dnp.hypot(sx, sy), 1e-9)
    cos = np.abs((sx * ab[j, 0] + sy * ab[j, 1]) / (sl * L[j]))
    eta = ea[j] + t[n, j] * (eb[j] - ea[j])
    return bool((near & (cos >= ds.PATH_ALIGN) & (eta <= ds.LANE_S)).any())


def old_lane_pick(tr, aid, x, y, vx, vy, lane, path, car, guard, ground_busy, now, inflight=0, anchor=None, conn=None):
    if not ds.LANE_ON or guard or ground_busy or lane is None:
        return None, []
    laid, lx, ly, bridges = lane
    if laid != aid or not bridges or getattr(tr, "aid", None) != aid:
        return None, []
    if ds.swap_busy(tr, anchor, conn):
        return None, []             # (a swap waits for every start and for its terrain: ds.swap_busy)
    v = dmath.hypot(vx, vy)
    if v < ds.LANE_MIN_V or dmath.hypot(x - lx, y - ly) > ds.RADIUS_M:
        return None, []
    path = np.asarray(path, np.float64)
    if path.ndim != 2 or len(path) < 2 or path.shape[1] < 3:
        return None, []
    if callable(car):
        car = car()
    if not car:
        return None, []
    reach_m = ds.LANE_S * v
    sent, building = getattr(tr, "sent", ()), getattr(tr, "building", ())
    retry = getattr(tr, "retry", None) or {}
    capped = inflight >= ds.LANE_MAX
    order = sorted((float(d), k) for k, d in ((k, car.get(k)) for k in bridges)
                   if d is not None and float(d) <= reach_m and k not in sent)
    plan, promote = [], None
    for _d, k in order[:ds.LANE_TESTS]:    # (nearest first; the path test only until both answers are known)
        if len(plan) >= ds.LANE_MAX and (promote is not None or capped):
            break
        segs = bridges[k]
        ahead = ((segs[:, 0] - x) * vx + (segs[:, 1] - y) * vy >= 0.0) | \
            ((segs[:, 2] - x) * vx + (segs[:, 3] - y) * vy >= 0.0)
        if not (ahead.any() and old_on_path(segs[ahead], path)):
            continue
        if len(plan) < ds.LANE_MAX:
            plan.append(k)
        # (cooling down after a failure: never the guard's one immediate retry, roads.GeoTracker.on_pose)
        if promote is None and not capped and k not in building and retry.get(k, 0.0) <= now:
            promote = k
    return promote, plan


def exact(v):
    """v with every float as its bits and every type kept: 0.0 and -0.0, 1 and 1.0 and True differ, NaN equals NaN."""
    if isinstance(v, np.ndarray):
        return ["array", str(v.dtype), v.shape, v.tobytes()]
    if isinstance(v, float):
        return "nan" if v != v else float(v).hex()
    if isinstance(v, dict):
        return [[exact(k), exact(x)] for k, x in v.items()]     # (its order too)
    if isinstance(v, (list, tuple)):
        return [type(v).__name__, *(exact(x) for x in v)]
    return [type(v).__name__, v]


def answer(call, *args):
    """What a call gives, exactly, or the type of its error."""
    try:
        return exact(call(*args))
    except Exception as error:
        return type(error).__name__


def moved(a):
    """a with one of its coordinates one bit off."""
    a = np.array(a, np.float64)
    a.flat[a.size // 2] = np.nextafter(a.flat[a.size // 2], np.inf)
    return a


def network(rng, n=40):
    """Pieces [(fid, xy)] on a coarse lattice, so that ends meet: chains, forks, rings, reversed and doubled pieces."""
    at = {}

    def node(i, j):
        if (i, j) not in at:
            at[i, j] = np.array([i * 300.0 + rng.uniform(-9, 9), j * 300.0 + rng.uniform(-9, 9)])
        return at[i, j]
    out = []
    for k in range(n):
        i, j = rng.randrange(-4, 4), rng.randrange(-4, 4)
        di, dj = rng.choice([(1, 0), (0, 1), (1, 1), (-1, 0), (0, 0)])
        a, b = node(i, j), node(i + di, j + dj)
        t = np.linspace(0.0, 1.0, rng.choice([2, 3, 9, 64, 65, 130]))[:, None]
        xy = a + t * (b - a) + np.sin(t * math.pi) * rng.uniform(-30, 30)
        xy[0], xy[-1] = a, b + rng.choice([0.0, 0.0, 0.01, 0.06])       # (0.01 m off: one point mostly; 0.06: another)
        out.append((f"w{k:03d}", xy[::-1].copy() if rng.random() < 0.4 else xy))
    if out and rng.random() < 0.7:
        out.append(out[rng.randrange(len(out))])                         # (a feature two cells list)
    return out


def line(*points):
    return np.array(points, np.float64)


EDGES = {   # (small networks, each with its trap)
    "none": [],
    "ring": [("a", line((0, 0), (50, 0))), ("b", line((50, 50), (50, 0))), ("c", line((50, 50), (0, 0)))],
    "closed on itself": [("a", line((0, 0), (50, 0), (50, 50), (0, 0)))],
    "fork": [("a", line((0, 0), (50, 0))), ("b", line((50, 0), (90, 9))), ("c", line((50, 0), (90, -9)))],
    "reversed": [("b", line((50, 0), (0, 0))), ("a", line((50, 0), (99, 1))), ("c", line((150, 5), (99, 1)))],
    "signed zero": [("a", line((-0.0, 0.0), (40, -0.0))), ("b", line((0.0, -0.0), (-40, -0.04)))],
    "half tenths": [("a", line((0.05, 0.15), (0.25, 0.35), (1.45, -2.65), (1000.05, 7.95)))],
    "half quanta": [("a", line((0, 0), (0.125, 0.075))), ("b", line((0.1, 0.1), (9, 9)))],
    "64 points": [("a", np.column_stack([np.arange(64.0), np.zeros(64)]))],
    "65 points": [("a", np.column_stack([np.arange(65.0), np.zeros(65)]))],
    "no length": [("a", line((5, 5), (5, 5)))],
    "one point": [("a", line((5, 5)))],
    "NaN inside": [("a", line((0, 0), (math.nan, 5), (9, 9)))],
    "NaN end": [("a", line((0, 0), (math.nan, 5)))],
    "infinite end": [("a", line((0, 0), (math.inf, 5)))],
}


@unittest.skipIf(getattr(fast._ef, "VERSION", 0) < 743,
                 "needs an earthfast with " + ", ".join(f"{a} 1" for a in ABIS) + " (743)")
class AgainstNumpyTest(unittest.TestCase):
    def networks(self, count=60):
        yield from EDGES.values()
        rng = random.Random(2450)
        for _ in range(count):
            yield network(rng, rng.randrange(1, 60))

    def test_a_module_of_743_has_the_interfaces(self):
        self.assertEqual({a: getattr(fast._ef, a, None) for a in ABIS}, dict.fromkeys(ABIS, 1))

    def test_the_start_refuses_a_module_without_one(self):
        """earthd.run asks each of these: the number alone cannot tell another branch's 743."""
        for name, ask in zip(ABIS, (ds.require_lane, ds.require_spans, ds.require_steps)):
            self.assertIs(ask(), fast._ef)
            for have in (None, 2):
                module = SimpleNamespace(**{k: getattr(fast._ef, k) for k in dir(fast._ef) if not k.startswith("__")})
                setattr(module, name, have)
                with self.subTest(name, have=have), mock.patch.object(fast, "_ef", module), \
                        self.assertRaisesRegex(fast.NativeMissing, name):
                    ask()

    def test_chains(self):
        seen = Counter()
        for pieces in self.networks():
            want = answer(old_chains, pieces)
            self.assertEqual(answer(ds.chains, pieces), want)
            if isinstance(want, str):
                seen["refused"] += 1
                continue
            got = old_chains(pieces)
            seen["joined"] += len(got) < len(pieces)
            for _, bits in got:
                seen[bits] += 1
        self.assertGreater(min(seen[k] for k in ("joined", 0, 1, 2, 3)), 5, seen)
        self.assertGreaterEqual(seen["refused"], 2, seen)
        pieces = network(random.Random(1))
        off = [(pieces[0][0], moved(pieces[0][1])), *pieces[1:]]
        self.assertNotEqual(answer(ds.chains, off), answer(old_chains, pieces), "the witness: one bit off is seen")

    def test_thin(self):
        thinned = 0
        for k in (*range(0, 200), 1000, 4097):
            xy = np.arange(2.0 * k).reshape(k, 2)
            for n in (2, 3, 7, 64, 65):
                self.assertEqual(answer(ds.thin, xy, n), answer(old_thin, xy, n), (k, n))
                thinned += k > n
        self.assertGreater(thinned, 500)
        self.assertNotEqual(answer(ds.thin, xy, 64), answer(old_thin, xy, 65))

    def test_line_dist(self):
        rng, values = random.Random(2451), set()
        lines = [xy for pieces in self.networks(12) for _, xy in pieces]
        for xy in lines:
            for x, y in ((0.0, 0.0), tuple(xy[0]), (rng.uniform(-2e3, 2e3), rng.uniform(-2e3, 2e3)), (math.nan, 1.0)):
                want = answer(old_line_dist, xy, float(x), float(y))
                self.assertEqual(answer(ds.line_dist, xy, float(x), float(y)), want)
                values.add(str(want))
        self.assertGreater(len(values), 500)
        self.assertNotEqual(answer(ds.line_dist, line((0, 0), (9, 0)), 4.0, 3.0),
                            answer(old_line_dist, line((0, 0), (9, 0)), 4.0, math.nextafter(3.0, 4.0)))

    def test_message(self):
        rng, seen = random.Random(2452), Counter()
        for pieces in self.networks():
            for radius, most in ((1200.0, 400), (300.0, 400), (1200.0, 3)):
                x, y = rng.choice([(0.0, 0.0), (0.05, -0.25), (rng.uniform(-900, 900), rng.uniform(-900, 900))])
                with mock.patch.object(ds, "MAX_SPANS", most):
                    want = answer(old_message, 7, x, y, pieces, radius)
                    self.assertEqual(answer(ds.message, 7, x, y, pieces, radius), want)
                    if isinstance(want, str):
                        seen["refused"] += 1
                        continue
                    spans = old_message(7, x, y, pieces, radius)["spans"]
                seen["spans"] += len(spans)
                seen["thinned"] += any(len(s) == 2 * ds.MAX_PTS for s in spans)
                seen["cut"] += len(spans) == most
        self.assertGreater(min(seen[k] for k in ("spans", "thinned", "cut")), 20, seen)
        self.assertGreaterEqual(seen["refused"], 2, seen)
        pieces = EDGES["half tenths"]
        off = [("a", pieces[0][1] + 0.1)]
        self.assertNotEqual(answer(ds.message, 7, 0.0, 0.0, off), answer(old_message, 7, 0.0, 0.0, pieces))

    def test_bridge_tiles(self):
        seen = Counter()
        frames = [geodesy.EnuFrame(lat, lon)
                  for lat, lon in ((0.0, 0.0), (39.28, -76.6), (-33.86, 151.2), (69.65, 18.96), (51.5, 179.9999))]
        for frame in frames:
            for pieces in self.networks(12):
                want = answer(old_bridge_tiles, frame, pieces)
                self.assertEqual(answer(ds.bridge_tiles, frame, pieces), want)
                if isinstance(want, str):
                    seen["refused"] += 1
                    continue
                got = old_bridge_tiles(frame, pieces)
                seen["tiles"] += len(got)
                seen["steps"] += sum(map(len, got.values()))
                seen["several"] += len(got) > 1
        self.assertGreater(seen["steps"], 5000, seen)
        self.assertGreater(min(seen["tiles"], seen["several"]), 20, seen)
        # (steps of exactly LANE_STEP_M, one bit more, and there and back over a tile's border)
        for xy in (line((-16, 5), (16, 5)), line((0, 0), (math.nextafter(32.0, 33.0), 0)), line((-40, 1), (40, 1), (-40, 1))):
            self.assertEqual(answer(ds.bridge_tiles, frames[0], [("a", xy)]), answer(old_bridge_tiles, frames[0], [("a", xy)]))
            self.assertNotEqual(answer(ds.bridge_tiles, frames[0], [("a", xy + 1e-9)]),
                                answer(old_bridge_tiles, frames[0], [("a", xy)]))

    @staticmethod
    def route(rng):
        """A predicted path (k, 3), turning, some of its points doubled."""
        k, heading = rng.randrange(2, 40), rng.uniform(-math.pi, math.pi)
        x = y = s = 0.0
        out = [(x, y, s)]
        for _ in range(k):
            step = rng.choice([0.0, 12.0, 45.0, 120.0])
            heading += rng.uniform(-0.4, 0.4)
            x, y, s = x + step * math.cos(heading), y + step * math.sin(heading), s + step / 25.0
            out.append((x, y, s))
        return np.array(out, np.float64)

    @staticmethod
    def steps_near(rng, path, n):
        """Bridge steps (n, 4) by the path: along it, across it, off it, some without length."""
        out = []
        for _ in range(n):
            x, y, _s = path[rng.randrange(len(path))]
            a, r = rng.uniform(-math.pi, math.pi), rng.choice([0.0, 8.0, 16.0])
            x, y = x + rng.uniform(-28, 28), y + rng.uniform(-28, 28)
            out.append((x, y, x + r * math.cos(a), y + r * math.sin(a)))
        return np.array(out, np.float64)

    def test_on_path(self):
        rng, seen = random.Random(2449), Counter()
        for _ in range(1500):
            path = self.route(rng)
            segs = self.steps_near(rng, path, rng.randrange(1, 5))
            if rng.random() < 0.05:
                segs[0, rng.randrange(4)] = math.nan
            want = old_on_path(segs, path)
            self.assertIs(ds._on_path(segs, path), want)
            seen[want] += 1
        self.assertGreater(min(seen[True], seen[False]), 200, seen)
        there = line((0, 0, 0), (100, 0, 4))
        corner = line((0, 0, 0), (100, 0, 4), (100, 100, 8))    # (a step as near to both legs: the first one's)
        cases = {"on it": (line((40, 0, 56, 0)), there), "across": (line((50, -8, 50, 8)), there),
                 "a tie": (line((92, 8, 92, 8.5)), corner), "a tie, along the second": (line((90, 5, 90, 15)), corner),
                 "at the limit": (line((40, 20, 56, 20)), there), "past it": (line((40, 20, 56, 20.001)), there),
                 "too late": (line((40, 0, 56, 0)), line((0, 0, 29), (100, 0, 33))),
                 "in time": (line((40, 0, 60, 0)), line((0, 0, 28), (100, 0, 32))),
                 "a leg without length": (line((0, 0, 9, 0)), line((0, 0, 0), (0, 0, 1), (50, 0, 2))),
                 "no legs": (line((0, 0, 9, 0)), line((0, 0, 0), (0, 0, 1))),
                 "a step without length": (line((5, 0, 5, 0)), there), "NaN": (line((5, 0, math.nan, 0)), there),
                 "minus zero": (line((-0.0, -0.0, 16, -0.0)), there)}
        for name, (segs, path) in cases.items():
            with self.subTest(name):
                self.assertIs(ds._on_path(segs, path), old_on_path(segs, path))
        self.assertEqual([old_on_path(*cases[n]) for n in ("on it", "across", "at the limit", "past it", "too late", "in time")],
                         [True, False, True, False, False, True])

    def test_lane_pick(self):
        rng, seen = random.Random(2453), Counter()
        for _ in range(1200):
            path = self.route(rng)
            keys = [(rng.randrange(-3, 3), rng.randrange(-3, 3)) for _ in range(rng.randrange(1, 30))]
            bridges = {k: self.steps_near(rng, path, rng.randrange(1, 6)) for k in keys}
            car = {k: rng.choice([0.0, 120.0, 120.0, rng.uniform(0, 1500)]) for k in bridges if rng.random() < 0.9}

            def some(share):
                return {k for k in bridges if rng.random() < share}
            tracker = SimpleNamespace(aid=5, sent=some(0.2), building=some(0.2),
                                      retry={k: rng.choice([99.0, 100.0, 101.0]) for k in some(0.3)})
            v = rng.choice([7.0, 12.0, 30.0])
            args = (tracker, 5, 1.0, -2.0, v * 0.6, v * 0.8, (5, 0.0, 0.0, bridges), path, car, False, False, 100.0,
                    rng.randrange(0, 3))
            want = old_lane_pick(*args)
            self.assertEqual(exact(ds.lane_pick(*args)), exact(want))
            seen["start"] += want[0] is not None
            seen["full"] += len(want[1]) == ds.LANE_MAX
            seen["planned, none to start"] += want[0] is None and bool(want[1])
            seen["nothing"] += not want[1]
        self.assertGreater(min(seen[k] for k in ("start", "full", "planned, none to start", "nothing")), 50, seen)
        # (the witness: equal distances go by key, and the budget of tests counts tiles off the path)
        path, on, off = line((0, 0, 0), (900, 0, 30)), line((40, 0, 56, 0)), line((40, 500, 56, 500))

        def ask(pick, bridges):
            return pick(SimpleNamespace(aid=5), 5, 0.0, 0.0, 30.0, 0.0, (5, 0.0, 0.0, bridges), path,
                        dict.fromkeys(bridges, 50.0), False, False, 0.0)
        for before, want in ((ds.LANE_TESTS - 1, (99, 0)), (ds.LANE_TESTS, None)):
            bridges = {(99, 0): on, **{(k, 0): off for k in range(before)}}
            self.assertEqual(ask(old_lane_pick, bridges)[0], want)
            self.assertEqual(ask(ds.lane_pick, bridges)[0], want)


if __name__ == "__main__":
    unittest.main()
