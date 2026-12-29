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


def split(P, T, z):
    """The mesh with every triangle cut at the height z (a wall whose panels end there)."""
    V, out = list(P), []
    for t in T:
        for below in (True, False):
            q = modelstairs._clip([P[i] for i in t], 2, z, below)
            k = len(V)
            V += q
            out += [(k, k + i, k + i + 1) for i in range(1, len(q) - 1)]
    return np.array(V), np.array(out)


def open_views(P, T, x, out=1.0):
    """How many looks from a road at x at the model west of it (east: out -1), straight and from the sides, meet the back
    of a surface first: an opening. And how many meet the model."""
    tri = P[T]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ok = np.linalg.norm(n, axis=1) > 1e-9
    tri, n = tri[ok], n[ok]
    bad = met = 0
    e1, e2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    for d in ((-1.0, 0.013, 0.007), (-1.0, 0.7, -0.06), (-1.0, -0.7, -0.06), (-1.0, 0.1, -0.2)):
        d = np.array(d) * [out, 1.0, 1.0]
        h = np.cross(d, e2)
        det = (e1 * h).sum(1)
        use = np.abs(det) > 1e-9
        for y in np.arange(-9.013, 9.0, 0.31):
            for z in np.arange(0.033, 2.9, 0.17):
                s = np.array([x, y, z]) - tri[use][:, 0]
                u = (s * h[use]).sum(1) / det[use]
                q = np.cross(s, e1[use])
                v = (q @ d) / det[use]
                t = (q * e2[use]).sum(1) / det[use]
                hit = np.flatnonzero((u >= 0) & (v >= 0) & (u + v <= 1) & (t > 1e-6))
                if len(hit):
                    k = hit[np.argmin(t[hit])]
                    met += 1
                    bad += (n[use][k] @ d) > 0.0
    return bad, met


class ModelStairsTest(unittest.TestCase):
    flat = FLAT

    def clear(self, P, T, seg, half, **k):
        return modelstairs.clear_roads(P, T, k.get("uv"), k.get("N"), k.get("mats"), seg, half, self.flat)

    def same(self, P, T, seg, half, msg="left as it is"):
        self.assertTrue(self.clear(P, T, seg, half) is None, msg)

    def left_alone(self, parts, x, half=2.0):
        """The model stays as it is, though it does stand in the road."""
        P, T = join(parts)
        st = modelstairs._strips(np.array([[x, -60.0, x, 60.0]]), np.array([half]))[0]
        L = modelstairs._local(P, st)
        B, _p = modelstairs._pieces(L, T, np.arange(len(T)), st, self.flat)
        self.assertGreater(float(B[:, 5].max()), modelstairs.TOL_M)
        self.same(P, T, *road(x, half))

    def test_steps_are_cut_at_the_road(self):
        P, T = house()                              # its foot at x = 16
        for x in (13.5, 17.0):
            self.assertGreater(standing(P, T, x, 2.0), 0.1)
            P2, T2, _uv, _n, _m, cuts = self.clear(P, T, *road(x))
            self.assertGreater(cuts, 0)
            self.assertLessEqual(standing(P2, T2, x, 2.0), modelstairs.TOL_M)
            bad, met = open_views(P2, T2, x)
            self.assertEqual(bad, 0, "every cut is closed")
            self.assertGreater(met, 1000)
            tri = P2[T2]                            # a face along the cut, looking at the road
            n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
            face = np.abs(tri[:, :, 0] - (x - 2.3)).max(1) < 1e-6
            self.assertTrue(face.any())
            self.assertTrue((n[face, 0] > 0).all())
            self.assertAlmostEqual(float(tri[face][:, :, 2].max()), 2.6, places=6)
            self.same(P2, T2, *road(x), "nothing left to do")
            # the building: every triangle of it as it was
            self.assertTrue(np.array_equal(P2[T2[:12]], P[T[:12]]))

    def test_a_house_without_steps(self):
        for x in (18.5, 11.0, 10.0, 0.0):
            self.same(*box(-10, 10, -15, 15, -2, 12), *road(x))
        self.same(*house(), *road(18.5), "a free road")
        self.same(*house(), *road(-10.0), "a road along the wall")

    def test_a_wall_with_plinths(self):
        # the review's case: a wall 0.4 m wide and 10 m high across the road, a low plinth on each side
        self.left_alone([box(5, 25, -0.2, 0.2, -2, 10), box(5, 25, -0.7, -0.2, -2, 0.5), box(5, 25, 0.2, 0.7, -2, 0.5)], 17.0)
        # ... with steps for plinths, and one in the middle of a flight
        steps = [box(5, 25, s * 0.2 - (0.3 * k + 0.3) * (s < 0), s * 0.2 + (0.3 * k + 0.3) * (s > 0), -2, 0.9 - 0.18 * k)
                 for s in (-1, 1) for k in range(5)]
        self.left_alone([box(5, 25, -0.2, 0.2, -2, 10)] + steps, 17.0)
        self.left_alone([house(), box(10, 20, -0.2, 0.2, -2, 10)], 15.0)

    def test_a_separate_block(self):
        P, T = house()
        self.left_alone([(P, T), box(15.5, 18.5, -1, 1, -2, 10)], 17.0)
        self.left_alone([(P, T), box(17.5, 18.5, -1, 1, -2, 2.0)], 17.0)        # (a low one, apart from the steps)
        # beside the flight: it stays, whole, whatever becomes of the steps
        B, U = box(15, 19, 12, 16, -2, 10)
        P2, T2, *_ = self.clear(*join([(P, T), (B, U)]), *road(17.0))
        self.assertTrue((P2[T2] == B[np.array(U)][:, None]).all((2, 3)).any(1).all())

    def test_a_split_column(self):
        P, T = split(*join([house(), box(15, 15.6, -0.3, 0.3, -2, 9)]), 3.0)
        self.left_alone([(P, T)], 16.0)
        self.left_alone([split(*box(14, 14.6, -0.3, 0.3, -2, 9), 3.0)], 14.0)

    def test_an_upright_surface_only(self):
        P, T = house()
        sheet = np.array([[10, 0, -2], [16, 0, -2], [16, 0, 2.8], [10, 0, 2.8]], float), [(0, 1, 2), (0, 2, 3)]
        self.left_alone([(P, T), sheet], 15.0)
        # cheek walls without a top
        n = len(T) - 24
        keep = [i for i in range(len(T)) if not (i >= n and (P[T[i]][:, 2] > 2.0).all())]
        self.left_alone([(P, T[keep])], 15.0)
        self.left_alone([sheet], 15.0)

    def test_arcade_gate_and_bridge(self):
        pillars = [box(9, 10, y, y + 1, -2, 5) for y in range(-14, 15, 4)]
        self.left_alone(pillars + [box(-10, 10, -14, 15, 5, 12), box(8.8, 10.2, -14, 15, -2, 0.3)], 9.0)
        P, T = join([box(-10, -8, -5, 5, -2, 12), box(8, 10, -5, 5, -2, 12), box(-10, 10, -5, 5, 5, 12)])
        self.same(P, T, *road(0.0), "a gate over the road")
        self.same(P, T, *road(6.5), "one pier in it")
        self.left_alone([house(), box(10, 30, -3, 3, 5, 8), box(30, 40, -15, 15, -2, 12)], 15.0)   # (a skyway over the steps)

    def test_what_is_no_flight(self):
        self.left_alone([box(10, 16, -5, 5, -2, 1.0)], 15.0)                                    # a terrace
        self.left_alone([box(10, 16 - 2 * k, -5, 5, -2, 0.18 * (k + 1)) for k in range(3)], 15.0)       # deep slabs
        self.left_alone([box(10, 16 - 0.4 * k, -5, 5, -2, 0.5 * (k + 1)) for k in range(4)], 15.0)      # seats
        self.left_alone([house(), box(10, 16, 6, 12, -2, 1.0)], 15.0)       # a terrace wider than any cheek wall
        ramp = np.array([[10, -2, 2], [20, -2, 0], [20, 2, 0], [10, 2, 2]], float), [(0, 1, 2), (0, 2, 3)]
        self.left_alone([ramp], 15.0)

    def test_a_wall_in_the_edge_beside_the_road(self):
        """Something high within the 0.3 m beside the carriageway: the cut stays clear of it."""
        parts = [house(), box(10, 11.35, -6, 6, 5, 8)]                      # a canopy 0.15 m into the edge
        P, T = join(parts)
        P2, T2, *_ = self.clear(P, T, *road(13.5))
        self.assertLessEqual(standing(P2, T2, 13.5, 1.8), modelstairs.TOL_M)
        self.assertEqual(open_views(P2, T2, 13.5)[0], 0)
        k = len(house()[1])
        self.assertTrue((P2[T2] == P[T[k:]][:, None]).all((2, 3)).any(1).all(), "the canopy as it was")

    def test_the_roads_order_does_not_matter(self):
        P, T = house()
        for x in (17.0, 13.5):
            seg, half = road(x)
            a, b = self.clear(P, T, seg, half), self.clear(P, T, seg[::-1], half[::-1])
            self.assertEqual(a[0].tobytes(), b[0].tobytes())
            self.assertEqual(a[1].tobytes(), b[1].tobytes())

    def test_a_bent_road(self):
        P, T = house()
        for turn in (1.0, 10.0, 20.0):
            seg = np.array([[17.0 + turn, -60.0, 17.0, 0.0], [17.0, 0.0, 17.0 + turn, 60.0]])
            P2, T2, _uv, _n, _m, cuts = self.clear(P, T, seg, np.array([2.0, 2.0]))
            self.assertEqual(cuts, 2)
            bad, met = open_views(P2, T2, 17.5)
            self.assertLess(bad, met / 500.0)       # (the two faces meet within a millimetre or so)
            for i in (0, 1):                        # (nothing is left in either piece)
                st = modelstairs._strips(seg, np.array([2.0, 2.0]))[i]
                B, _p = modelstairs._pieces(modelstairs._local(P2, st), T2, np.arange(len(T2)), st, self.flat)
                self.assertLessEqual(float(B[:, 5].max()) if len(B) else 0.0, modelstairs.TOL_M)

    def test_one_stretch_in_doubt_leaves_the_flight(self):
        """A wall across the flight in the road's second piece: the first piece's stretch stays too."""
        self.left_alone([house(y=12.0), box(10, 20, 8, 8.4, -2, 10)], 15.0)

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
