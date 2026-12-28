"""Outside stairs, ramps and cheek walls keep off the roads: the 3-D models' (modelstairs, buildings._model_off_roads) and
the row houses' stoops (buildings.doors)."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import buildings as bld  # noqa: E402
import modelstairs  # noqa: E402
import threedmr  # noqa: E402


def box(x0, x1, y0, y1, z0, z1):
    """A closed box, its faces outward (counter-clockwise seen from outside)."""
    P = np.array([[x, y, z] for z in (z0, z1) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))], float)
    q = [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return P, [t for a, b, c, d in q for t in ((a, b, c), (a, c, d))]


def join(parts):
    P, T, k = [], [], 0
    for p, t in parts:
        P.append(p)
        T.append(np.array(t) + k)
        k += len(p)
    return np.concatenate(P), np.concatenate(T)


def house(run=0.6, steps=10, rise=0.18, y=5.0, z=-2.0):
    """A 20 x 30 x 12 m building with its east stairs: steps down from its wall at x = 10, a cheek wall each side."""
    parts = [box(-10, 10, -15, 15, z, 12)]
    top = steps * rise
    for k in range(steps):
        parts.append(box(10, 10 + (k + 1) * run, -y, y, z, top - k * rise))
    far = 10 + steps * run
    for s in (-1, 1):
        a, b = sorted((s * y, s * (y + 1)))
        parts.append(box(10, far, a, b, z, top + 0.8))
    return join(parts)


FLAT = staticmethod(lambda q: np.zeros(len(q)))


def road(x, half=2.0):
    return np.array([[x, -60.0, x, 0.0], [x, 0.0, x, 60.0]]), np.array([half, half])


def standing(P, T, x, half):
    """The model's highest point over a north-south road's strip at x (EDGE_M beside it), lower than a wall's."""
    st = modelstairs._strips(np.array([[x, -60.0, x, 60.0]]), np.array([half]))[0]
    pieces = modelstairs._in_strip(modelstairs._local(P, st), T, np.arange(len(T)), st)
    return max([float(p[:, 2].max()) for _, p in pieces] + [-9.0])


class ModelStairsTest(unittest.TestCase):
    flat = FLAT

    def clear(self, P, T, seg, half, **k):
        return modelstairs.clear_roads(P, T, k.get("uv"), k.get("N"), k.get("mats"), seg, half, self.flat)

    def test_shortened_to_the_road(self):
        P, T = house()                      # its foot at x = 16, the road's free strip from 14.7
        seg, half = road(17.0)
        self.assertGreater(standing(P, T, 17.0, 2.0), 0.1)
        N = np.tile([1.0, 0.0, 0.0], (len(P), 1))
        P2, T2, _uv, N2, _m, info = self.clear(P, T, seg, half, N=N)
        self.assertEqual(info, {"shortened": 1, "cut": 0})
        self.assertLessEqual(standing(P2, T2, 17.0, 2.0), modelstairs.TOL_M)
        self.assertEqual(len(T2), len(T))
        self.assertTrue(np.array_equal(P2[:8], P[:8]), "the building stays where it is")
        self.assertTrue(np.array_equal(P2[:, 1:], P[:, 1:]), "as high and as wide as before")
        self.assertAlmostEqual(float(P2[:, 0].max()), 14.7, delta=0.02)
        self.assertTrue(np.allclose(np.linalg.norm(N2, axis=1), 1.0))

    def test_too_steep_is_cut(self):
        P, T = house()
        seg, half = road(13.5)              # free up to 11.2: 1.8 m up in 1.2 m
        P2, T2, _uv, _n, _m, info = self.clear(P, T, seg, half)
        self.assertEqual(info["shortened"], 0)
        self.assertGreater(info["cut"], 0)
        self.assertLessEqual(standing(P2, T2, 13.5, 2.0), modelstairs.TOL_M)
        tri = P2[T2]                        # a face along the cut, looking at the road
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        face = np.abs(tri[:, :, 0] - 11.2).max(1) < 1e-6
        self.assertTrue(face.any())
        self.assertTrue((n[face, 0] > 0).all())
        self.assertAlmostEqual(float(tri[face][:, :, 2].max()), 2.6, places=6)
        self.assertIsNone(self.clear(P2, T2, seg, half), "nothing left to do")

    def test_with_a_terrace_beside_it_is_cut(self):
        P, T = house()
        k = len(P)
        P, T = join([(P, T), box(10, 12, 6, 14, -2, 1.0)])
        T = np.concatenate([T, [[k - 2, k + 2, k + 6]]])            # (a sheet from the cheek wall's foot to the terrace)
        seg, half = road(16.0)
        P2, T2, _uv, _n, _m, info = self.clear(P, T, seg, half)
        self.assertEqual(info["shortened"], 0)
        self.assertLessEqual(standing(P2, T2, 16.0, 2.0), modelstairs.TOL_M)

    def test_free_road_and_walls_change_nothing(self):
        P, T = house()
        self.assertIsNone(self.clear(P, T, *road(18.5)))
        self.assertIsNone(self.clear(P, T, *road(-10.0)), "a road along the wall: the wall is no stair")
        deck = join([box(-10, -8, -5, 5, -2, 12), box(8, 10, -5, 5, -2, 12), box(-10, 10, -5, 5, 5, 12)])
        self.assertIsNone(self.clear(*deck, *road(0.0)), "an arch over the road")

    def test_the_roads_order_does_not_matter(self):
        P, T = house()
        for x in (17.0, 13.5):
            seg, half = road(x)
            a, b = self.clear(P, T, seg, half), self.clear(P, T, seg[::-1], half[::-1])
            self.assertEqual(a[0].tobytes(), b[0].tobytes())
            self.assertEqual(a[1].tobytes(), b[1].tobytes())

    def test_a_bent_road(self):
        P, T = house()
        seg = np.array([[18.0, -60.0, 17.0, 0.0], [17.0, 0.0, 18.0, 60.0]])
        P2, T2, _uv, _n, _m, info = self.clear(P, T, seg, np.array([2.0, 2.0]))
        self.assertEqual(info, {"shortened": 1, "cut": 0})

    def test_attributes_and_materials_follow_a_cut(self):
        P, T = house()
        uv, N = P[:, :2] * 0.5, np.tile([0.0, 0.0, 1.0], (len(P), 1))
        mats = np.arange(len(T)) % 3
        P2, T2, uv2, N2, m2, _i = self.clear(P, T, *road(13.5), uv=uv, N=N, mats=mats)
        self.assertEqual((len(uv2), len(N2), len(m2)), (len(P2), len(P2), len(T2)))
        flat = N2[:, 2] == 1.0
        self.assertTrue(np.allclose(uv2[flat], P2[flat, :2] * 0.5))


class Frame:
    def enu_to_geodetic(self, e, n, u):
        return np.asarray(n, float) / 1e5, np.asarray(e, float) / 1e5, np.zeros(np.shape(e))


class ModelPlaceTest(unittest.TestCase):
    """The model stays where it stood though its box got smaller (write_model centres that box)."""

    def baked(self, roads):
        P, T = house(z=0.0)
        got = []

        def section(out_dir, model_id, pos, *a, **k):
            got.append(np.array(pos))
            return {"shape": "s.cdae", "textures": [None], "materials": ["m"], "has_alpha": [False], "alpha_cutoff": [None]}
        mesh = (P + [500.0, 0.0, 40.0], np.zeros((len(P), 2)), T, np.tile([0.0, 0.0, 1.0], (len(P), 1)),
                [(None, None, None, False, None)], None)
        with mock.patch.object(bld, "_model_mesh", return_value=mesh), \
                mock.patch.object(threedmr, "_write_section", side_effect=section), \
                mock.patch.object(threedmr, "update_materials"), mock.patch.object(threedmr, "cached_info", return_value=None):
            entries, _r, _b = bld._custom_tile_entries(Frame(), [{"id": 7, "xy": (100.0, 200.0)}],
                                                       lambda la, lo: np.full(np.shape(la), 30.0), "/x/temp/b/s", "/v/s",
                                                       roads=roads)
        self.assertEqual(entries[0]["pos"], [100.0, 200.0, 0.0])
        return got[0]

    def test_place(self):
        # the model's box x -10..16 is centred on x = 100 (its wall x = 10 at 107, its foot at 113); the road at 114
        asked = []

        def roads(x0, y0, x1, y1):
            asked.append((x0, y0, x1, y1))
            seg, half = road(114.0)
            return seg + [0.0, 200.0, 0.0, 200.0], half
        before, after = self.baked(None), self.baked(roads)
        self.assertTrue(asked[0][0] <= 87.0 and asked[0][2] >= 113.0 and asked[0][1] <= 185.0 and asked[0][3] >= 215.0)
        self.assertTrue(np.allclose(before[:8], after[:8], atol=1e-9), "walls and height as before")
        self.assertAlmostEqual(float(before[:, 0].max()), 13.0)
        self.assertLess(float(after[:, 0].max()), 12.0)


class StoopRoadTest(unittest.TestCase):
    """A row house's marble steps against the street: 2.0 m of 0.18 m steps where there is room."""

    RING = np.array([[0.0, 0.0], [6.0, 0.0], [6.0, 12.0], [0.0, 12.0]])

    def spec(self):
        s = bld.plan(self.RING, {"class": "house"})
        s.cls, s.roof, s.band, s.plain, s.floors, s.wall, s.shop, s.windows = "house", "flat", bld.BAND_BRICK, False, 3, None, False, None
        s.porch, s.stoop, s.fr_house = False, None, None
        return s

    def stoop(self, y, cls="residential", half=3.0, line=None):
        s = self.spec()
        line = np.array([(-50.0, y), (60.0, y)]) if line is None else line
        with mock.patch.object(bld, "STOOP_SHARE", 1.1):
            rows = bld.doors([(s, 10.0, 10.0)], [(line, half, cls, False)], 0.0, 0.0)
        door = [r for r in rows if r[0] == bld.G_DOOR]
        self.assertEqual(len(door), 1)
        self.assertAlmostEqual(door[0][3], 10.0 + (bld.STOOP_H if s.stoop else 0.0), places=2)
        self.assertAlmostEqual(door[0][1], s.door[1], places=1)
        if not s.stoop:
            return None
        m = bld.Mesh()
        bld._stoop(m, s, self.RING, 10.0, 10.0, bld._Looks(s.seed))
        return -float(m.arrays()[0][:, 1].min())

    def test_room_enough(self):
        self.assertAlmostEqual(self.stoop(-6.0), 1.2, places=3)

    def test_shorter_before_a_road(self):
        d = self.stoop(-4.4)                    # 1.4 m to the carriageway, 1.1 without its edge
        self.assertIsNotNone(d)
        self.assertLessEqual(d, 1.1)

    def test_none_without_room(self):
        self.assertIsNone(self.stoop(-3.5))

    def test_a_footway_is_no_road(self):
        self.assertAlmostEqual(self.stoop(-3.5, "footway"), 1.2, places=3)

    def test_moved_to_the_free_side(self):
        s = self.spec()
        with mock.patch.object(bld, "STOOP_SHARE", 1.1):
            bld.doors([(s, 10.0, 10.0)], [(np.array([(-50.0, -9.0), (60.0, -9.0)]), 3.0, "residential", False)], 0.0, 0.0)
        at = s.door[1]
        # a driveway's end right before that door, the other side of the wall free
        s2 = self.spec()
        with mock.patch.object(bld, "STOOP_SHARE", 1.1):
            bld.doors([(s2, 10.0, 10.0)], [(np.array([(-50.0, -9.0), (60.0, -9.0)]), 3.0, "residential", False),
                                           (np.array([(at, -9.0), (at, -1.0)]), 0.6, "service", False)], 0.0, 0.0)
        self.assertAlmostEqual(s2.door[1], 6.0 - at)
        self.assertEqual(s2.stoop[:2], s2.door)


class StairRoadsTest(unittest.TestCase):
    def test_an_open_passage_counts_a_tunnel_does_not(self):
        lines = bld.RoadLines()
        lines.append(np.array([[1.0, 2.0], [1.0, 12.0], [1.0, 30.0]]))
        lines.append(np.array([[5.0, 2.0], [5.0, 12.0]]))
        lines.half += [2.0, 3.0]
        md = mock.Mock()
        with mock.patch.object(bld, "carriageway_segments", return_value=None), \
                mock.patch.object(bld, "tunnel_lines", return_value=lines), \
                mock.patch.object(bld, "_open_tunnels", return_value=np.array([True, False])):
            seg, half = bld.model_roads(Frame(), md, None)(100.0, 200.0, 140.0, 240.0)
        self.assertEqual(seg.tolist(), [[101.0, 202.0, 101.0, 212.0], [101.0, 212.0, 101.0, 230.0]])
        self.assertEqual(half.tolist(), [2.0, 2.0])

    def test_classes(self):
        for c in ("service", "residential", "track", "motorway", "unclassified"):
            self.assertIn(c, bld.STAIR_ROAD_CLASSES)
        for c in ("footway", "pedestrian", "path", "steps", "cycleway", "bridleway"):
            self.assertNotIn(c, bld.STAIR_ROAD_CLASSES)


if __name__ == "__main__":
    unittest.main()
