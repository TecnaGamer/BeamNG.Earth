"""The cheaper steps of dense places against the ones they replaced (kept here as the reference), bit for bit."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast
import geodesy
import mapgeom
import picnic
import roadmesh


def without(name):
    """fast._ef without one kernel."""
    real = fast._ef

    class Less:
        def __getattr__(self, key):
            if key == name:
                raise AttributeError(key)
            return getattr(real, key)
    return mock.patch.object(fast, "_ef", Less())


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


if __name__ == "__main__":
    unittest.main()
