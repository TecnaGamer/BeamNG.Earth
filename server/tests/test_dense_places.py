"""The cheaper steps of dense places against the ones they replaced (kept here as the reference), bit for bit."""
import math
import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import buildings
import dmath
import dnp
import europewalks
import fast
import francehouses
import geodesy
import house_regions
import mapgeom
import picnic
import roadmesh
import roads
import sidewalks
import signplacement


def without(name):
    """fast._ef without one kernel."""
    real = fast._ef

    class Less:
        def __getattr__(self, key):
            if key == name:
                raise AttributeError(key)
            return getattr(real, key)
    return mock.patch.object(fast, "_ef", Less())


class OddInputTest(unittest.TestCase):
    def same(self, name, call):
        got = call()
        with without(name):
            want = call()
        self.assertEqual((got.dtype, got.shape), (want.dtype, want.shape))
        np.testing.assert_array_equal(got, want)        # (a NaN equals a NaN)

    def test_nan_infinite_empty_and_zero_length(self):
        rng = np.random.default_rng(9)

        def spoil(x, v):
            x = x.copy()
            if x.size:
                x[tuple(int(rng.integers(0, n)) for n in x.shape)] = v
            return x
        with np.errstate(all="ignore"):
            for _ in range(300):
                n = int(rng.integers(0, 6))
                p, a, b = (rng.normal(0, 9, (k, 2)) for k in (int(rng.integers(0, 5)), n, n))
                self.same("seg_dists", lambda: roads._seg_dist(p, a[:0], b[:0]))
                self.same("seg_dists", lambda: roads._seg_dist(p, a, a.copy()))
                line = np.cumsum(rng.normal(0, 1, (int(rng.integers(3, 14)), 3)), axis=0)
                lines = [np.ones_like(line), np.repeat(line, 2, axis=0)]
                for v in (np.nan, np.inf, -np.inf):
                    for q in ((spoil(p, v), a, b), (p, spoil(a, v), b), (p, a, spoil(b, v))):
                        self.same("seg_dists", lambda: roads._seg_dist(*q))
                    lines.append(spoil(line, v))
                for pts in lines:
                    self.same("line_thin", lambda: sidewalks.simplify(pts, .2))
                    for ztol in (None, .1):
                        self.same("line_thin_xy", lambda: roads.simplify(pts, .2, ztol))


class CoversTest(unittest.TestCase):
    frame = geodesy.EnuFrame(39.2834, -76.5934, 0.0)

    def layer(self, rng, n):
        """n boxes at random, some with a hole, roofs, repeated ids and slivers among them."""
        part, ring, coord, xy = [0], [0], [0], []
        for _ in range(n):
            x, y, w, h = *rng.uniform(-60, 60, 2), *rng.uniform(.5, 40, 2)
            rings = [(x, y, w, h)] + ([(x + w / 4, y + h / 4, w / 2, h / 2)] if rng.random() < .4 else [])
            for a, b, c, d in rings:
                xy += [[a, b], [a + c, b], [a + c, b + d], [a, b + d], [a, b]]
                coord.append(len(xy))
            ring.append(len(coord) - 1)
            part.append(len(ring) - 1)
        xy = np.array(xy)
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], np.zeros(len(xy)))
        ids = np.array([f"b{int(v)}" for v in rng.integers(0, 40, n)])
        attrs = {"class": np.array(["roof" if v < .2 else "house" for v in rng.random(n)])}
        return mapgeom.Features("buildings", ids, np.full(n, mapgeom.POLYGON, np.uint8), np.array(part), np.array(ring),
                                np.array(coord), np.c_[lo, la], None, None, None, attrs)

    def reference(self, layers):
        """Every footprint made, in row order, an id once."""
        covers, seen = [], set()
        for feats in layers:
            for i in range(len(feats)):
                if not picnic._drawn_building(feats, i) or str(feats.ids[i]) in seen:
                    continue
                seen.add(str(feats.ids[i]))
                covers.extend(picnic._row_covers(self.frame, feats, i))
        return covers

    def test_the_same_points_are_covered(self):
        rng, counts = np.random.default_rng(5), [0, 0]
        for _ in range(12):
            layers = {k: self.layer(rng, 25) for k in range(3)}
            lazy = picnic._covers(self.frame, layers.get, [0, 1, 2, 1])
            eager = self.reference([layers[k] for k in (0, 1, 2, 1)])
            for x, y in rng.uniform(-70, 100, (150, 2)):
                want = picnic._covered(eager, x, y)
                self.assertEqual(picnic._covered(lazy, x, y), want)
                counts[want] += 1
        self.assertGreater(min(counts), 100)
        self.assertFalse(picnic._covers(self.frame, layers.get, [7]))


class FrontageTest(unittest.TestCase):
    def test_the_same_refined_pavement(self):
        rng, grown = np.random.default_rng(4), 0
        for _ in range(40):
            val = np.kron(rng.uniform(0, 1.6, (8, 8)), np.ones((12, 12))).clip(0, 1).astype(np.float32)
            mask = np.array([-3.0, -3.0]), val
            n = 200
            P = np.c_[(rng.uniform(-2, 18, (n, 1, 2)) + rng.uniform(-3, 3, (n, 3, 2))).reshape(-1, 2),
                      rng.normal(40, 1, 3 * n)]
            T = np.arange(3 * n).reshape(-1, 3)
            P[T[3, 1]] = P[T[3, 0]]
            P[T[4, 2]] = 2 * P[T[4, 1]] - P[T[4, 0]]
            args = P, T, rng.uniform(0, 9, (3 * n, 2)), rng.integers(0, 2, n), np.arange(n), 1, mask, 3.7
            got = roadmesh._refine_frontage(*args)
            with without("frontage_refine"):
                want = roadmesh._refine_frontage(*args)
            for a, b in zip(got, want):
                self.assertEqual((a.dtype, a.shape, a.tobytes()), (b.dtype, b.shape, b.tobytes()))
            grown += len(got[0]) - len(P)
        self.assertGreater(grown, 1000)


class ThinTest(unittest.TestCase):
    def test_the_same_points_stay(self):
        rng, dropped = np.random.default_rng(6), 0
        for n in range(4000):
            k, cols = int(rng.integers(2, 60)), int(rng.integers(2, 5))
            p = np.cumsum(rng.normal(0, rng.choice([.02, .3, 3.]), (k, cols)) + rng.normal(0, 1, cols), axis=0)
            if n % 5 == 0:
                p[-1] = p[0]
            if n % 7 == 0:
                p = np.round(p)
            tol, ztol = float(rng.choice([.02, .1, .5])), [None, .05, .3][n % 3]
            got = sidewalks.simplify(p, tol), roads.simplify(p, tol, ztol)
            with without("line_thin"):
                want = sidewalks.simplify(p, tol)
            np.testing.assert_array_equal(got[0], want)
            self.assertEqual(got[0].dtype, want.dtype)
            with without("line_thin_xy"):
                want = roads.simplify(p, tol, ztol)
            self.assertEqual((got[1].shape, got[1].tobytes()), (want.shape, want.tobytes()))
            dropped += k - len(want)
        self.assertGreater(dropped, 1000)


class SegDistTest(unittest.TestCase):
    def test_the_same_distances(self):
        rng = np.random.default_rng(7)
        for _ in range(2000):
            p, a, b = (rng.normal(0, 40, (int(n), 2)) for n in (rng.integers(0, 6), *[rng.integers(0, 40)] * 2))
            if len(a) > 2:
                b[1] = a[1]
            got = roads._seg_dist(p, a, b)
            with without("seg_dists"):
                want = roads._seg_dist(p, a, b)
            self.assertEqual((got.dtype, got.shape, got.tobytes()), (want.dtype, want.shape, want.tobytes()))


class AreaTest(unittest.TestCase):
    def test_the_same_area(self):
        def reference(p):
            x, y = p[:, 0], p[:, 1]
            return float(dnp.dot(x, np.concatenate((y[1:], y[:1]))) - dnp.dot(np.concatenate((x[1:], x[:1])), y))
        rng = np.random.default_rng(3)
        self.assertIsNotNone(buildings._ring_area2)
        for k in range(3000):
            p = rng.normal(0, 10.0 ** rng.integers(-3, 6), (int(rng.integers(1, 12 if k % 3 else 400)), 2 + k % 2))
            for q in (p, p[::-1], np.asfortranarray(p), p[::2]):
                self.assertEqual(np.float64(buildings._area2(q)).tobytes(), np.float64(reference(q)).tobytes())
        self.assertEqual(buildings._area2(np.array([[0, 0], [2, 0], [2, 2], [0, 2]])), 8.0)
        self.assertEqual(buildings._area2(np.empty((0, 2))), 0.0)


class FranceTest(unittest.TestCase):
    def test_outside_is_never_a_region(self):
        rng = np.random.default_rng(2)
        for lat, lon in np.c_[rng.uniform(38, 54, 400), rng.uniform(-8, 13, 400)].tolist() + [[None, 2.], [np.nan, 2.]]:
            if house_regions.outside(lat, lon):
                self.assertIsNone(house_regions.profile(lat, lon))
        self.assertFalse(house_regions.outside(48.58, 7.75))
        self.assertTrue(house_regions.outside(41.04, 28.98))

    def test_the_ring_is_not_measured_outside(self):
        spec = types.SimpleNamespace(seed=1)
        with mock.patch.object(francehouses, "ON", True), mock.patch.object(francehouses, "eligible") as asked:
            self.assertIs(francehouses.adapt(spec, {"_fr_location": (41.04, 28.98)}, 48.58, 7.75), spec)
            asked.assert_not_called()
            asked.return_value = False
            self.assertIs(francehouses.adapt(spec, {"_fr_location": (48.58, 7.75)}, None, None), spec)
            asked.assert_called_once()


class LocalityTest(unittest.TestCase):
    def reference(self, country, lon, lat):
        radius = europewalks.PLACE_RADIUS
        scale = 111_195. * dmath.cos(math.radians(lat))
        candidates = []
        for place in europewalks._places(math.floor(lon * 20), math.floor(lat * 20)):
            kind = place.get("place")
            if kind not in radius or place.get("country") not in (None, country):
                continue
            dist = math.hypot((lon - place["lon"]) * scale, (lat - place["lat"]) * 111_195.)
            if dist <= radius[kind]:
                candidates.append((dist / radius[kind], str(place["name"]), kind))
        return min(candidates, default=(0., "", ""))[1:]

    def test_the_same_locality(self):
        rng, named = np.random.default_rng(1), 0
        for country, lon, lat in (("TR", 28.98, 41.04), ("DE", 13.4, 52.5), ("FR", 7.75, 48.6), ("RO", 24.1, 45.8),
                                  ("GB", -0.1, 51.5)):
            for dlon, dlat in rng.uniform(-.25, .25, (300, 2)):
                got = europewalks._locality(country, lon + dlon, lat + dlat)
                self.assertEqual(got, self.reference(country, lon + dlon, lat + dlat))
                named += got[1] != ""
        self.assertGreater(named, 100)


class SignRingTest(unittest.TestCase):
    def test_the_same_rings_and_distances(self):
        def ring_of(points):
            p = np.asarray(points, np.float64)[:, :2]
            if not np.isfinite(p).all():
                return None
            if len(p) > 1:
                p = p[dnp.norm(p - np.roll(p, 1, axis=0), axis=1) > 1e-6]
            if len(p) < 3:
                return None
            area = float(np.sum(p[:, 0] * np.roll(p[:, 1], -1) - p[:, 1] * np.roll(p[:, 0], -1)))
            if abs(area) < 1e-5:
                return None
            return p if area > 0 else p[::-1]

        def inside(p, a):
            b = np.roll(a, -1, axis=0)
            dy = b[:, 1] - a[:, 1]
            crossings = (a[:, 1] > p[1]) != (b[:, 1] > p[1])
            x = a[:, 0] + (p[1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / np.where(abs(dy) > 1e-12, dy, 1.0)
            return bool(np.count_nonzero(crossings & (p[0] < x)) & 1)

        def distance(p, a):
            d = np.roll(a, -1, axis=0) - a
            t = np.clip(((p - a) * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0, 1)
            return float(dnp.norm(p - a - t[:, None] * d, axis=1).min())
        rng, seen = np.random.default_rng(8), [0, 0, 0]
        for n in range(3000):
            p = rng.normal(0, 10, (int(rng.integers(1, 14)), 2 + n % 2))
            if n % 4 == 0:
                p = np.concatenate((p, p[:1]))
            if n % 7 == 0:
                p = np.repeat(p, 2, axis=0)
            got, want = signplacement.ring_of(p), ring_of(p)
            self.assertEqual(got is None, want is None)
            if want is None:
                seen[2] += 1
                continue
            self.assertEqual((got.shape, got.tobytes()), (want.shape, want.tobytes()))
            q = rng.normal(0, 8, 2)
            self.assertEqual(signplacement.inside(q, got), inside(q, want))
            self.assertEqual(signplacement.distance(q, got), distance(q, want))
            seen[inside(q, want)] += 1
        self.assertGreater(min(seen), 100)


if __name__ == "__main__":
    unittest.main()
