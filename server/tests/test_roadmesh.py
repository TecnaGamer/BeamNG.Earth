"""Road surfaces and markings as a mesh (roadmesh.py): ribbons laid on the ground, facing up, lifted by
layer, one material per chunk material, written as a cdae."""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cdae  # noqa: E402
import fast  # noqa: E402
import roadmesh  # noqa: E402
import math  # noqa: E402
from test_roads import FRAME, LAT, LON, M_LAT, M_LON  # noqa: E402


def chunk(m, w, pts, tl=10.0):
    return {"m": m, "w": w, "tl": tl, "p": 20, "n": [list(p) for p in pts]}


def slope(la, lo):
    """A 5 % slope east (via the frame): heights from the points' ENU x."""
    e, _, _ = FRAME.geodetic_to_enu(np.asarray(la), np.asarray(lo), 0.0)
    return 10.0 + 0.05 * e


class RoadMeshTest(unittest.TestCase):
    def test_paint_on_a_neighbour_cannot_trim_a_driving_surface(self):
        road = dict(chunk("road_asphalt_2lane", 12., [(0, 0, 10), (40, 0, 10)]), fixed=True, deck=True)
        line = dict(chunk("line_white", .15, [(4, 5, 11), (36, 5, 11)]), fixed=True, layer="mark")

        def pavement(chunks, context=()):
            p, t, _, mats, mi = roadmesh.build(FRAME, chunks, slope, (0., 0., 0.), context=context)
            return p[t[mi == mats.index("road_asphalt_2lane")]]

        for coplanar in (False, True):
            with self.subTest(coplanar=coplanar), patch.object(roadmesh, "_coplanar_decks", return_value=coplanar):
                control = pavement([road])
                for surface in (pavement([road, line]), pavement([road], [line])):
                    np.testing.assert_allclose(surface, control)


    def test_own_marking_still_ends_at_trimmed_deck_edge(self):
        road = dict(chunk("road_asphalt_2lane", 12., [(0, 0, 10), (40, 0, 10)]),
                    fixed=True, deck=True, fid="road")
        ramp = dict(chunk("road_asphalt_2lane", 12., [(0, 8, 11), (48, 8, 11)]),
                    fixed=True, deck=True, fid="ramp")

        for coplanar in (False, True):
            with self.subTest(coplanar=coplanar), patch.object(roadmesh, "_coplanar_decks", return_value=coplanar):
                with patch.object(roadmesh.shells, "ON", True):
                    line = dict(chunk("line_white", .15, [(0, 3.7, 10), (50, 3.7, 10)]),
                                fixed=True, layer="mark", fid="road")
                    p, t, _, mats, mi = roadmesh.build(FRAME, [road, ramp, line], slope, (0., 0., 0.))
                    pavement = p[t[(mi == mats.index(road["m"])) & (p[t[:, 0], 2] < 10.5)]]
                    mark = p[t[mi == mats.index(line["m"])]]
                    self.assertAlmostEqual(pavement[:, :, 1].max(), 4. - roadmesh.TRIM_GAP_M)
                    self.assertAlmostEqual(mark[:, :, 0].max(), 40.)
                    self.assertAlmostEqual(mark[:, :, 1].max(), 3.775)

                    outside = dict(line, n=[[0., 4.25, 10.], [50., 4.25, 10.]])
                    _, _, _, mats, mi = roadmesh.build(FRAME, [road, ramp, outside], slope, (0., 0., 0.))
                    self.assertNotIn(line["m"], [mats[i] for i in mi])
    def test_sharp_ground_ribbon_covers_both_arms_without_miter_pinching(self):
        """#740: every interior point of both mapped road rectangles remains covered at an isolated hairpin."""
        for degrees in (121, 130, 150, -130, -150):
            for half in (0.075, 1.75, 4.0):
                angle = math.radians(degrees)
                # Unequal non-lattice lengths also exercise an apex between resampling stations.
                pts = np.array([[0., 0., 0.], [80.3, 0., 0.],
                                [80.3 + 83.7 * math.cos(angle), 83.7 * math.sin(angle), 0.]])
                with self.subTest(degrees=degrees, half=half):
                    left, right, v, *_ = roadmesh.ribbons([chunk("road_asphalt_2lane", half * 2, pts)])[0]
                    xy = np.r_[left, right]
                    triangles = roadmesh._keep_up(roadmesh._quads(0, len(left), 0, 1), xy, 0)
                    samples = []
                    for a, b in zip(pts[:-1, :2], pts[1:, :2]):
                        tangent = (b - a) / np.linalg.norm(b - a)
                        normal = np.array([-tangent[1], tangent[0]])
                        stations = np.r_[np.linspace(.001, .999, 65), .99999, .00001]
                        for across in (-.999, -.5, 0., .5, .999):
                            samples.extend(a + stations[:, None] * (b - a) + across * half * normal)
                    samples = np.asarray(samples)
                    tri = xy[triangles]
                    edge = np.roll(tri, -1, axis=1) - tri
                    delta = samples[:, None, None, :] - tri[None]
                    cross = edge[None, :, :, 0] * delta[:, :, :, 1] - edge[None, :, :, 1] * delta[:, :, :, 0]
                    covered = ((cross >= -1e-8).all(2) | (cross <= 1e-8).all(2)).any(1)
                    self.assertTrue(covered.all(), f"{np.count_nonzero(~covered)} road samples missing")
                    # The area of a butt-capped, bevel-joined constant-width polyline (no folded/overlapping fan).
                    expected = 2 * half * 164 - half ** 2 * (math.tan(abs(angle) / 2) - math.sin(abs(angle)) / 2)
                    e1, e2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
                    area = np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]).sum() / 2
                    self.assertAlmostEqual(area, expected, places=6)
                    self.assertTrue(np.isfinite(xy).all())
                    self.assertTrue((np.diff(v) >= 0).all(), "texture distance stays monotone through the bevel")
                    np.testing.assert_allclose((left[[0, -1]] + right[[0, -1]]) / 2, pts[[0, -1], :2])

    def test_sharp_ribbon_never_extrudes_a_miter_past_short_arms(self):
        angle = math.radians(175)
        pts = [[0, 0, 0], [4, 0, 0], [4 + 4 * math.cos(angle), 4 * math.sin(angle), 0]]
        left, right, *_ = roadmesh.ribbons([chunk("road_asphalt_2lane", 8, pts)])[0]
        self.assertLess(np.abs(np.r_[left, right]).max(), 12, "no unbounded intersection at a near reversal")

    def test_beveled_hairpin_mesh_keeps_its_area_across_a_tile_seam(self):
        angle = math.radians(150)
        pts = [[176, 0, 0], [256, 0, 0], [256 + 80 * math.cos(angle), 80 * math.sin(angle), 0]]
        chunks = [chunk("road_asphalt_2lane", 8, pts)]
        flat = lambda la, lo: np.zeros(np.shape(la))
        area = 0.
        for box in ((0., -100., 256., 100.), (256., -100., 512., 100.)):
            p, t, *_ = roadmesh.build(FRAME, chunks, flat, (0., 0., 0.), clip=box)
            tri = p[t, :2]
            a, b = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
            area += np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]).sum() / 2
        expected = 8 * 160 - 16 * (math.tan(angle / 2) - math.sin(angle) / 2)
        self.assertAlmostEqual(area, expected, delta=.01)

    def test_ribbons_drape_face_up_and_lift(self):
        chunks = [chunk("road_asphalt_2lane", 6.0, [(0, 0, 0), (40, 0, 0), (80, 20, 0)]),
                  chunk("line_yellow", 0.12, [(0, 0.12, 0), (40, 0.12, 0)])]
        P, T, UV, mats, M = roadmesh.build(FRAME, chunks, slope, (0.0, 0.0, 0.0))
        self.assertEqual(mats, ["road_asphalt_2lane", "line_yellow"])
        n = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
        self.assertTrue((n[:, 2] > 0).all(), "counter-clockwise seen from above")
        base = P[np.unique(T[M == 0])]
        want = 10.0 + 0.05 * base[:, 0] + roadmesh.LIFT["base"]
        self.assertLess(np.abs(base[:, 2] - want).max(), 0.01, "on the ground, lifted (frame curvature ~mm)")
        mark = P[np.unique(T[M == 1])]
        self.assertGreater((mark[:, 2] - (10.0 + 0.05 * mark[:, 0])).min(), roadmesh.LIFT["base"] + 0.5 * roadmesh.LIFT["mark"],
                           "markings above the asphalt")
        self.assertLessEqual(np.diff(np.unique(np.round(base[:, 0], 3))).max(), roadmesh.DRAPE_STEP + 1e-6)
        self.assertTrue(set(np.unique(UV[:, 0])) <= {0.0, 1.0}, "u across the width")

    def test_skipped_cluster_wear_preserves_ground_strip_fade(self):
        from types import SimpleNamespace

        wear = dict(chunk("bne_wear_patch", 1., [(0, 0, 10), (20, 0, 10)]), fixed=True, fid="deck")
        strip = dict(chunk("bne_dirt_gravel", 5., [(0, 20, 0), (20, 20, 0)]), slen=20., fends=(0, 1))
        origin = (0., 0., 0.)
        with patch.object(roadmesh, "SURFACE_V2", True), patch.object(
                roadmesh, "_junction_surfaces", return_value={"deck": SimpleNamespace(cluster=True)}):
            self.assertIsNone(roadmesh.build(FRAME, [wear], slope, origin))
            expected = roadmesh.build(FRAME, [strip], slope, origin)
            actual = roadmesh.build(FRAME, [wear, strip], slope, origin)
            for a, b in zip(actual, expected, strict=True):
                np.testing.assert_array_equal(a, b)
            self.assertGreater(np.ptp(actual[5][:, 1]), 0.)

    def test_writes_one_primitive_per_material(self):
        chunks = [chunk("road_asphalt_2lane", 6.0, [(0, 0, 0), (30, 0, 0)]),
                  chunk("gutter1", 0.5, [(0, 3, 0), (30, 3, 0)]),
                  chunk("road_asphalt_2lane", 6.0, [(10, -20, 0), (10, 20, 0)])]
        mesh = roadmesh.build(FRAME, chunks, lambda la, lo: np.zeros(np.shape(la)), (0.0, 0.0, 0.0))
        with tempfile.TemporaryDirectory() as d:
            roadmesh.write(os.path.join(d, "r.cdae"), mesh)
            shape = cdae.read(os.path.join(d, "r.cdae"))
        self.assertEqual([m["name"] for m in shape["materials"]], ["road_asphalt_2lane", "gutter1"])
        self.assertEqual(roadmesh.layer_of({"m": "line_white"}), "mark")
        self.assertIsNone(roadmesh.build(FRAME, [], lambda la, lo: la, (0, 0, 0)))


    def test_clipped_to_the_tile(self):
        """Two tiles' ribbons each reach roads.OVERLAP past their edge; overlapping at one height they flickered along
        every seam (the user, 2026-10-20): each is cut exactly at its tile's edge, the two together cover the road
        once."""
        flat = lambda la, lo: np.zeros(np.shape(la))     # noqa: E731
        area = 0.0
        for box in ((0.0, 0.0, 256.0, 256.0), (256.0, 0.0, 512.0, 256.0)):
            chunks = [chunk("road_asphalt_2lane", 6.0, [(box[0] - 2, 98, 0), (box[2] + 2, 130, 0)])]  # oblique
            P, T, UV, mats, M = roadmesh.build(FRAME, chunks, flat, (box[0], box[1], 0.0), clip=box)
            xy = P[:, :2] + box[:2]
            used = xy[np.unique(T)]
            self.assertTrue((used[:, 0] >= box[0] - 1e-6).all() and (used[:, 0] <= box[2] + 1e-6).all())
            self.assertTrue(np.isfinite(UV).all())
            a = xy[T]
            e1, e2 = a[:, 1] - a[:, 0], a[:, 2] - a[:, 0]
            area += float(np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]).sum() / 2)
        L = np.hypot(512.0 - 0.0 + 4.0, 32.0) * 512.0 / 516.0       # the road's length over both tiles
        self.assertAlmostEqual(area, 6.0 * L, delta=6.0 * L * 0.01)

    def test_slanted_road_covered_at_the_seam(self):
        """A road crossing the seam at 50 degrees (the E6 in Norway): no triangle of it left uncovered between the
        two tiles' square ribbon ends."""
        flat = lambda la, lo: np.zeros(np.shape(la))     # noqa: E731
        k = 1.2                                          # y = k x
        area = 0.0
        for box in ((0.0, -1000.0, 256.0, 1000.0), (256.0, -1000.0, 512.0, 1000.0)):
            a, b = box[0] - 2.0, box[2] + 2.0           # cut roads.OVERLAP past the tile, as roads.build_tile does
            chunks = [chunk("road_asphalt_2lane", 11.0, [(a, k * a, 0), (b, k * b, 0)])]
            P, T, UV, mats, M = roadmesh.build(FRAME, chunks, flat, (box[0], 0.0, 0.0), clip=box)
            xy = P[:, :2] + [box[0], 0.0]
            t = xy[T]
            e1, e2 = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
            area += float(np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]).sum() / 2)
        L = 512.0 * np.hypot(1.0, k)
        self.assertAlmostEqual(area, 11.0 * L, delta=1.0)


class FollowTest(unittest.TestCase):
    """The road surface on the terrain block's own triangles (the user, 2026-10-20: the tyres sank into a road
    drawn 5 cm over the ground)."""

    def bumpy(self):
        def elev(la, lo):
            e = (np.asarray(lo) - LON) * M_LON
            n = (np.asarray(la) - LAT) * M_LAT
            return 10.0 + 0.8 * np.sin(e / 3.1) * np.cos(n / 2.3) + 0.05 * e
        return elev

    def test_drawn_ground_is_the_road_surfaces_ground(self):
        # the sidewalks' curbs on the ground the road surfaces lie on (the user, 2026-10-21): drawn_ground at every
        # point follow_ground (the kernel the road mesh uses) cuts the triangles into is the height it gives them,
        # on the cells' edges, diagonals and corners too
        rng = np.random.default_rng(7)
        P = np.r_[rng.uniform(-30, 30, (80, 2)), rng.integers(-15, 16, (20, 2)) * 2.0]
        T = np.array([rng.choice(len(P), 3, replace=False) for _ in range(60)], np.int64)
        grid, i0, j0 = roadmesh._height_grid(FRAME, self.bumpy(), P, 1 / 32)
        fP, _, fT, _ = roadmesh.follow_ground(P, np.zeros((len(P), 2)), T, grid, i0, j0)
        self.assertGreater(len(fP), len(P), "cut along the ground's triangles")
        z = roadmesh.drawn_ground(FRAME, self.bumpy(), fP[:, :2], 1 / 32)
        self.assertTrue(np.isfinite(z).all())
        np.testing.assert_allclose(z, fP[:, 2], rtol=0, atol=1e-6)

    def test_with_filled_polygons(self):
        """A tile with corner asphalt (a filled polygon) follows the ground too: the polygon's points once took the
        name of the height quantum and every such road tile failed (a Steam Deck in Baltimore, 2026-10-20)."""
        chunks = [chunk("road_asphalt_2lane", 9.0, [(3.3, 1.7, 0), (61.9, 40.2, 0)]),
                  {"m": "road_asphalt_2lane", "tl": 10.0, "poly": [(0.0, 0.0, 0), (8.0, 0.0, 0), (8.0, 6.0, 0)], "n": []}]
        P, T, UV, mats, M = roadmesh.build(FRAME, chunks, self.bumpy(), (0.0, 0.0, 0.0), 0.015, follow=True,
                                           q=1 / 32)
        self.assertGreater(len(T), 0)

    def test_paved_frontage_covers_the_gravel_edge_on_uneven_ground(self):
        from roads import EDGE_DECAL
        from streetfront import _paving

        apron = _paving(np.array([[0., 3.], [30., 3.], [30., 8.], [0., 8.]]), "concrete")
        gravel = {**EDGE_DECAL, "n": [[0., 3.3, 0.], [30., 3.3, 0.]]}
        P, T, _, mats, M = roadmesh.build(FRAME, [gravel, apron], self.bumpy(), (0., 0., 0.),
                                         .025, follow=True, q=1 / 32)
        xy = np.c_[np.linspace(.1, 29.9, 80), np.linspace(3.01, 4.09, 80)]

        def height(material):
            a, b, c = P[T[M == mats.index(material)]].transpose(1, 0, 2)
            e, f = b - a, c - a
            dx, dy = (xy[:, None, :] - a[None, :, :2]).transpose(2, 0, 1)
            det = e[:, 0] * f[:, 1] - e[:, 1] * f[:, 0]
            s = (dx * f[:, 1] - dy * f[:, 0]) / det
            t = (dy * e[:, 0] - dx * e[:, 1]) / det
            inside = (s >= -1e-7) & (t >= -1e-7) & (s + t <= 1. + 1e-7)
            self.assertTrue(inside.any(axis=1).all())
            return np.max(np.where(inside, a[:, 2] + s * e[:, 2] + t * f[:, 2], -np.inf), axis=1)

        self.assertGreater(float((height(apron["m"]) - height(gravel["m"])).min()), .002)

    def test_asphalt_blends_at_the_boundary_but_not_at_the_internal_join(self):
        from streetfront import _paving

        def flat(la, lo):
            return np.zeros_like(la)

        chunks = [_paving(np.array([[a, 2.], [b, 2.], [b, 8.], [a, 8.]]), "road_asphalt")
                  for a, b in [(0., 6.), (6., 12.)]]
        P, T, _, mats, M, opacity = roadmesh.build(FRAME, chunks, flat, (0., 0., 0.), .025, follow=True, q=1 / 32)
        self.assertEqual(mats, [roadmesh.FRONTAGE_ASPHALT])
        used = np.unique(T[M == 0])
        at_border = used[np.isclose(P[used, 1], 2.)]
        join = used[np.isclose(P[used, 0], 6.) & (P[used, 1] > 3.) & (P[used, 1] < 7.)]
        self.assertTrue(len(at_border) and len(join))
        self.assertLess(float(opacity[at_border, 0].max()), .05)
        self.assertLess(float(np.abs(P[at_border, 2]).max()), .005)
        self.assertGreater(float(opacity[join, 0].min()), .49)
        self.assertGreater(float(P[join, 2].min()), .04)

    def test_on_the_ground_everywhere(self):
        elev = self.bumpy()
        chunks = [chunk("road_asphalt_2lane", 9.0, [(3.3, 1.7, 0), (61.9, 40.2, 0), (90.0, 20.0, 0)])]
        P, T, UV, mats, M = roadmesh.build(FRAME, chunks, elev, (0.0, 0.0, 0.0), 0.015, follow=True, q=1 / 32)
        # the engine's terrain: samples every GRID_M (1 m, rounded to 1/32 m), each square cut south-west to north-east
        sq = roadmesh.GRID_M
        def ground(x, y):
            i, j = math.floor(x / sq), math.floor(y / sq)
            def s(a, b):
                la_, lo_, _ = FRAME.enu_to_geodetic(np.array([sq * a]), np.array([sq * b]), 0.0)
                return round(float(FRAME.geodetic_to_enu(la_, lo_, elev(la_, lo_))[2][0]) * 32) / 32
            u, v = x / sq - i, y / sq - j
            if v > u:
                return s(i, j) + v * (s(i, j + 1) - s(i, j)) + u * (s(i + 1, j + 1) - s(i, j + 1))
            return s(i, j) + u * (s(i + 1, j) - s(i, j)) + v * (s(i + 1, j + 1) - s(i + 1, j))
        rng = np.random.default_rng(2)
        worst = 0.0
        for t in T[rng.choice(len(T), 300)]:
            w = rng.dirichlet((1, 1, 1))
            p = (P[t] * w[:, None]).sum(0)
            worst = max(worst, abs(p[2] - 0.015 - ground(p[0], p[1])))
        self.assertLess(worst, roadmesh.FOLLOW_TOL + 1e-6, "the surface is the drawn ground + the lift")
        a = P[T][:, :, :2]
        e1, e2 = a[:, 1] - a[:, 0], a[:, 2] - a[:, 0]
        self.assertTrue((e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0] > 0).all(), "facing up")


    def test_no_climbing_a_step(self):
        """A strip beside a cutting's wall: in the lattice cells holding the step it stays at the road's level instead
        of climbing the lattice's teeth (FOLLOW_STEP_M / FOLLOW_MAX_UP), elsewhere it follows the ground."""
        sq = roadmesh.GRID_M                                # (1 m squares)
        grid = np.zeros((10, 10))
        grid[:, 5:] = 4.0                                   # a 4 m step between x = 4 sq and x = 5 sq
        grid[:, :5] += np.arange(5) * 0.1                   # a gentle slope before it (followed)
        P = np.array([[0.5, 0.5], [4.75, 0.5], [4.75, 7.5], [0.5, 7.5]]) * sq
        T = np.array([[0, 1, 2], [0, 2, 3]])
        UV = np.zeros((4, 2))
        Q, _, U, _ = roadmesh.follow_ground(P, UV, T, grid, 0, 0)
        step = Q[:, 0] > 4.0 * sq
        self.assertTrue(step.any())
        self.assertLessEqual(Q[step, 2].max(), 0.4 + roadmesh.FOLLOW_MAX_UP + 1e-9, "held down at the step")
        flat = Q[:, 0] < 3.95 * sq
        self.assertGreater(Q[flat, 2].max(), 0.25, "the slope before it followed")


class GroundOverDeckTest(unittest.TestCase):
    """The ground standing over a deck's road (roadmesh._over_decks): bare ground showed inside a lane where a
    carriageway on the ground runs beside a deck a few cm lower."""

    DECK_Z = 10.0

    def deck(self, **kw):
        return {**chunk("road_asphalt_2lane", 12.0, [(0.0, 0.0, self.DECK_Z), (40.0, 0.0, self.DECK_Z)]),
                "fixed": True, "deck": True, "fid": "deck", **kw}

    def line(self, y):
        return {**chunk("line_white", 0.15, [(0.0, y, self.DECK_Z), (40.0, y, self.DECK_Z)]), "p": 6, "fixed": True}

    def beside(self, step):
        """The ground of a road north of the deck, graded: step over the deck's top at the deck's edge (y 6), falling
        away 1 : 40 under the deck."""
        def elev(la, lo):
            n = (np.asarray(la) - LAT) * M_LAT
            return self.DECK_Z + step + np.minimum(n - 6.0, 0.0) / 40.0
        return elev

    def build(self, elev, chunks, **kw):
        return roadmesh.build(FRAME, chunks, elev, (0.0, 0.0, 0.0), 0.025, follow=True, q=1 / 256, **kw)

    def top(self, mesh, xy, material):
        """The highest surface of the material over each point (-inf: none)."""
        P, T, _uv, mats, M = mesh
        if material not in mats:
            return np.full(len(xy), -np.inf)
        a, b, c = P[T[np.asarray(M) == mats.index(material)]].transpose(1, 0, 2)
        e, f = b - a, c - a
        dx, dy = (xy[:, None, :] - a[None, :, :2]).transpose(2, 0, 1)
        det = e[:, 0] * f[:, 1] - e[:, 1] * f[:, 0]
        s, t = (dx * f[:, 1] - dy * f[:, 0]) / det, (dy * e[:, 0] - dx * e[:, 1]) / det
        ok = (s >= -1e-7) & (t >= -1e-7) & (s + t <= 1.0 + 1e-7)
        return np.where(ok, a[:, 2] + s * e[:, 2] + t * f[:, 2], -np.inf).max(axis=1)

    def points(self):
        x, y = np.meshgrid(np.linspace(1.13, 38.9, 23), np.linspace(-5.87, 5.83, 41))
        return np.c_[x.ravel(), y.ravel()]

    def test_no_bare_ground_in_a_lane(self):
        elev, xy = self.beside(0.06), self.points()
        ground = roadmesh.drawn_ground(FRAME, elev, xy, 1 / 256)
        self.assertGreater(float((ground - self.DECK_Z).max()), 0.05, "the ground stands over the deck's edge")
        mesh = self.build(elev, [self.deck()])
        top = self.top(mesh, xy, "road_asphalt_2lane")
        self.assertGreater(float((top - ground).min()), 0.0, "asphalt over the ground everywhere on the deck")
        want = np.maximum(ground, self.DECK_Z) + roadmesh.DECK_SKIN
        np.testing.assert_allclose(top, want, rtol=0, atol=2e-3, err_msg="the higher of the two, no step between")

    def test_the_ground_of_a_carriageway_beside_the_deck(self):
        # the input the grading gives: a carriageway on the ground whose edge lies 1 m over the deck's, 15 cm higher.
        # Its shoulder and slope (grading.grade_points, which knows no deck) stand over 3 m more of the deck
        import grading
        xs = np.arange(-60.0, 101.0, 2.0)
        plan = grading.Plan(np.c_[xs, np.full(len(xs), 14.0)], np.full(len(xs), self.DECK_Z + 0.15),
                            9.0 + grading.SHOULDER_M, road_half=9.0)

        def elev(la, lo):
            la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
            e, n, _ = FRAME.geodetic_to_enu(la.ravel(), lo.ravel(), 0.0)
            z = grading.grade_points(e, n, np.full(la.size, self.DECK_Z - 0.1), [plan], lift=grading.ROAD_LIFT)
            return np.asarray(z).reshape(la.shape)
        xy = self.points()
        ground = roadmesh.drawn_ground(FRAME, elev, xy, 1 / 256)
        lane = xy[:, 1] < 5.0                       # (off the other road's own pavement)
        self.assertGreater(float((ground[lane] - self.DECK_Z).max()), 0.1)
        top = self.top(self.build(elev, [self.deck()]), xy, "road_asphalt_2lane")
        self.assertGreater(float((top - ground)[lane].min()), 0.0)

    def test_the_markings_there_too(self):
        elev = self.beside(0.06)
        xy = np.c_[np.linspace(1.1, 38.7, 40), np.full(40, 5.5)]
        mesh = self.build(elev, [self.deck(), self.line(5.5)])
        up = self.top(mesh, xy, "line_white") - self.top(mesh, xy, "road_asphalt_2lane")
        np.testing.assert_allclose(up, roadmesh.LIFT["mark"], rtol=0, atol=1e-6)

    def test_a_deck_given_as_faces(self):
        # Revamped roads' decks: triangles at their own heights (deck_z), the markings' with their lift in it
        def faces(m, layer, y0, y1, up):
            xy = np.array([[0.0, y0], [40.0, y0], [40.0, y1], [0.0, y1]])
            return {"m": m, "tl": 10.0, "p": 20, "w": 0.0, "n": [], "layer": layer, "tri": True, "fixed": True,
                    "xy": xy, "T": np.array([[0, 1, 2], [0, 2, 3]]), "uv": xy / 10.0,
                    "deck_z": np.full(4, self.DECK_Z + up)}
        elev, xy = self.beside(0.06), self.points()
        mesh = self.build(elev, [faces("road_asphalt_2lane", "base", -6.0, 6.0, 0.0),
                                 faces("line_white", "mark", 5.4, 5.6, roadmesh.LIFT["mark"])])
        ground = roadmesh.drawn_ground(FRAME, elev, xy, 1 / 256)
        np.testing.assert_allclose(self.top(mesh, xy, "road_asphalt_2lane"),
                                   np.maximum(ground, self.DECK_Z) + roadmesh.DECK_SKIN, rtol=0, atol=2e-3)
        at = np.c_[np.linspace(1.1, 38.7, 40), np.full(40, 5.5)]
        up = self.top(mesh, at, "line_white") - self.top(mesh, at, "road_asphalt_2lane")
        np.testing.assert_allclose(up, roadmesh.LIFT["mark"], rtol=0, atol=1e-6)

    def test_ground_under_the_deck_changes_nothing(self):
        import roadsys
        chunks = [self.deck(), self.line(5.5)]
        with patch.object(roadmesh, "_over_decks", lambda *a: None):
            low, high = (self.build(self.beside(step), chunks) for step in (-0.02, 0.06))
        with patch.object(roadsys, "CEIL", True):       # (Revamped roads lower the ground there: left to that)
            revamped = self.build(self.beside(0.06), chunks)
        for got, want in ((self.build(self.beside(-0.02), chunks), low), (revamped, high)):
            for a, b in zip(got, want):
                np.testing.assert_array_equal(a, b)

    def test_a_bank_stays_ground(self):
        xy = self.points()
        mesh = self.build(self.beside(1.5), [self.deck()])
        np.testing.assert_allclose(self.top(mesh, xy, "road_asphalt_2lane"), self.DECK_Z + roadmesh.DECK_SKIN,
                                   rtol=0, atol=1e-6)

    def test_a_tunnels_floor_is_no_deck(self):
        for chunks in ([self.deck(tunnel=True)], [self.deck(tunnel=True), self.line(5.5)]):
            P, _T, _uv, _mats, _M = self.build(self.beside(0.06), chunks)
            self.assertLess(float(P[:, 2].max()), self.DECK_Z + roadmesh.DECK_SKIN + 0.01)

    def test_cut_at_the_tiles_edge(self):
        box = (3.3, -4.4, 20.2, 5.1)
        poly = [(3.3, -4.4), (20.2, -4.4), (20.2, 5.1), (3.3, 5.1)]
        P, T, _uv, _mats, _M = self.build(self.beside(0.06), [self.deck()], clip=box, clip_poly=poly)
        used = P[np.unique(T)]
        self.assertGreaterEqual(float(used[:, 0].min()), box[0] - 1e-6)
        self.assertLessEqual(float(used[:, 1].max()), box[3] + 1e-6)
        self.assertGreater(float(used[:, 2].max()), self.DECK_Z + 0.03)


class TrimOverlapsTest(unittest.TestCase):
    """A ramp leaving its mainline lower, their decks overlapping in plan: each ends halfway between their centre
    lines (US-101's exit 1E over the Los Angeles River: the mainline's side stood in the ramp's lanes)."""

    def ribbon(self, y, half, z, fid):
        x = np.arange(0.0, 50.0, 5.0)
        mid = np.c_[x, np.full(len(x), y)]
        left, right = mid + [0, half], mid - [0, half]
        return ((left, right, x / 10, "m", "base", np.full(len(x), z)), {"fid": fid})

    def test_halfway_between_decks_at_another_height(self):
        main = self.ribbon(10.0, 9.4, 95.0, "main")
        ramp = self.ribbon(0.0, 5.8, 92.6, "ramp")
        (m, _), (r, _) = roadmesh.trim_overlaps([main, ramp])
        np.testing.assert_allclose(m[1][:, 1], 5.0 + roadmesh.TRIM_GAP_M)     # the mainline's right edge
        np.testing.assert_allclose(r[0][:, 1], 5.0 - roadmesh.TRIM_GAP_M)     # the ramp's left edge
        np.testing.assert_allclose(m[0][:, 1], 19.4)                            # the far edges as they were
        np.testing.assert_allclose(r[1][:, 1], -5.8)


    @unittest.skipUnless(hasattr(fast._ef, "deck_follow_held"), "a kernel from before the rule")
    def test_a_deck_running_on_from_another_keeps_its_width(self):
        # two ramps' decks end where one wide deck goes on from them, falling: past the joint nothing is beside it
        # (Perth, Cincinnati, Pittsburgh: its edges were cut toward the ramps' ends, a bite of up to 7 m)
        def deck(x0, x1, y, half, z, fid):
            x = np.linspace(x0, x1, 11)
            mid = np.c_[x, np.full(11, y)]
            return (mid + [0, half], mid - [0, half], x / 10, "m", "base", np.asarray(z, np.float64)), {"fid": fid}
        ramps = [deck(-50.0, 0.0, y, 4.0, np.full(11, 10.0), f"ramp{y}") for y in (-2.4, 2.4)]
        wide = deck(0.0, 50.0, 0.0, 6.5, np.linspace(10.0, 8.0, 11), "wide")
        got = roadmesh.trim_overlaps([*ramps, wide])[2][0]
        np.testing.assert_allclose(got[0], wide[0][0])
        np.testing.assert_allclose(got[1], wide[0][1])
        # the piece of it a tile holds past the joint, the joint in the context alone: the same
        part = tuple(v[4:] if isinstance(v, np.ndarray) else v for v in wide[0]), wide[1]
        got = roadmesh.trim_overlaps([part], [*ramps, wide])[0][0]
        np.testing.assert_allclose(got[0], wide[0][0][4:])
        # a ramp ending beside the middle of a deck still cuts it there
        beside = deck(-30.0, 20.0, 8.0, 4.0, np.full(11, 10.0), "beside")
        got = roadmesh.trim_overlaps([wide, beside])[0][0]
        self.assertLess(float(got[0][4, 1]), 6.4)


    def test_raw_deck_extents_still_participate_in_trim(self):
        # roads._deck_reach has physical extents but no material or layer.
        main, ramp = self.ribbon(10., 9.4, 95., "main"), self.ribbon(0., 5.8, 92.6, "ramp")
        extents = [(r[:2] + (None, None, None, r[5]), c) for r, c in (main, ramp)]
        (m, _), (r, _) = roadmesh.trim_overlaps(extents)
        np.testing.assert_allclose(m[1][:, 1], 5. + roadmesh.TRIM_GAP_M)
        np.testing.assert_allclose(r[0][:, 1], 5. - roadmesh.TRIM_GAP_M)
    def test_one_surface_or_stacked_kept(self):
        for dz in (0.1, 6.0):            # (one surface at a split; an upper roadway over a lower one)
            main = self.ribbon(10.0, 9.4, 95.0, "main")
            ramp = self.ribbon(0.0, 5.8, 95.0 - dz, "ramp")
            (m, _), (r, _) = roadmesh.trim_overlaps([main, ramp])
            np.testing.assert_allclose(m[1], main[0][1])
            np.testing.assert_allclose(r[0], ramp[0][0])

    def crossing(self, angle_deg, dz, half=3.25):
        """A deck along x at z 100 and another deck 1.75 m half wide crossing it at the origin, angle_deg off its way,
        dz under it (the B 254 over a farm track's bridge at Trutzhain: 6.5 m wide, 49 degrees, 4.1 m)."""
        x = np.arange(-30.0, 30.01, 1.0)
        main = ((np.c_[x, np.full(len(x), half)], np.c_[x, np.full(len(x), -half)], x / 10, "m", "base",
                 np.full(len(x), 100.0)), {"fid": "b254"})
        a = np.radians(angle_deg)
        s = np.arange(-30.0, 30.01, 1.0)
        mid = np.c_[s * np.cos(a), s * np.sin(a)]
        n = np.array([-np.sin(a), np.cos(a)])
        track = ((mid + 1.75 * n, mid - 1.75 * n, s / 10, "m", "base", np.full(len(s), 100.0 - dz)), {"fid": "track"})
        return main, track

    def test_crossing_deck_leaves_the_carriageway_whole(self):
        """A deck crossing over or under another one at another height is an overpass: neither is cut round the
        crossing. Before, the B 254's deck kept a tenth of its half width there (0.65 m of 6.5 m): a hole 4 m deep across
        both lanes the autodrive fell into at 80 km/h (50.8968, 9.2746, two survey drives)."""
        for angle in (49.0, 90.0, 35.0):
            main, track = self.crossing(angle, 4.1)
            (m, _), (t, _) = roadmesh.trim_overlaps([main, track])
            np.testing.assert_allclose(m[0], main[0][0])
            np.testing.assert_allclose(m[1], main[0][1])
            np.testing.assert_allclose(t[0], track[0][0])
            np.testing.assert_allclose(t[1], track[0][1])

    def test_shallow_ramp_trimmed_as_before(self):
        """A ramp leaving its mainline at a shallow angle (within TRIM_ALONG_DEG) is cut exactly as before the angle
        test (every overlapping piece counted: TRIM_ALONG_COS -1)."""
        main, ramp = self.crossing(8.0, 2.4)
        got = roadmesh.trim_overlaps([main, ramp])
        old = roadmesh.TRIM_ALONG_COS
        try:
            roadmesh.TRIM_ALONG_COS = -1.0
            before = roadmesh.trim_overlaps([main, ramp])
        finally:
            roadmesh.TRIM_ALONG_COS = old
        for (r, _), (b, _) in zip(got, before):
            np.testing.assert_array_equal(r[0], b[0])
            np.testing.assert_array_equal(r[1], b[1])
        width = np.hypot(*(got[0][0][0] - got[0][0][1]).T)
        self.assertLess(width.min(), 4.0)           # (the gore: cut where the ramp's line runs under the deck's)


class DeckWalkTest(unittest.TestCase):
    origin = (0., 0., 0.)

    def setUp(self):
        import roadsys
        import roadsurf3
        self.roadsys = roadsys
        for module, name, value in ((roadsys, "STRUCTURES", False), (roadsys, "HEIGHTS", False),
                                    (roadmesh.shells, "ON", False), (roadmesh._roadshape, "PROFILE_BUILT", False),
                                    (roadmesh, "SURFACE_V2", False), (roadsurf3, "ON", False),
                                    (cdae, "PACKED", False), (cdae, "COLLIDER_UNALIGN_M", .001)):
            switch = patch.object(module, name, value)
            switch.start()
            self.addCleanup(switch.stop)

    @staticmethod
    def roadway(fid, y, z):
        import roads

        def ribbon(material, width, offset, height):
            return dict(chunk(material, width, [(0, y + offset, height), (40, y + offset, height)]),
                        fid=fid, fixed=True)

        return [dict(ribbon("road_asphalt_2lane", 16., 0., z), deck=True),
                *(ribbon(roads.DECK_WALK["m"], 3., off, z + roads.DECK_WALK_LIFT_M) for off in (6.5, -6.5))]

    def skin(self, chunks, **kwargs):
        return roadmesh.build(FRAME, chunks, slope, self.origin, **kwargs)

    @staticmethod
    def triangles(mesh, material):
        p, t, _, mats, mi = mesh
        return p[t[mi == mats.index(material)]]

    def digest(self, mesh, collider=False):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mesh.cdae"
            roadmesh.write(str(path), mesh, collider=collider)
            return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_stacked_walks_supported(self):
        import roads
        chunks = self.roadway("low", 0., 10.) + self.roadway("high", 12., 13.)
        walks = self.triangles(self.skin(chunks), roads.DECK_WALK["m"])
        # All four walks survive, including the two which lose part of their width.
        centers = walks.mean(axis=1)
        for y0, y1 in ((-8., -5.), (5., 6.), (6., 7.), (17., 20.)):
            self.assertTrue(((centers[:, 1] > y0) & (centers[:, 1] < y1)).any(), (y0, y1))
        self.assert_walks_supported(walks, roadmesh.deck(chunks, self.origin))

    def assert_walks_supported(self, walks, deck):
        # Intersect a vertical ray with the up-facing slab triangles at each walk centroid.
        self.assertGreater(len(walks), 0)
        tops = self.triangles(deck, roadmesh.DECK_TOP)
        a, b, c = tops.transpose(1, 0, 2)
        normals = np.cross(b - a, c - a)
        up = normals[:, 2] > 0.
        a, b, c, nz = a[up], b[up], c[up], normals[up, 2]
        for q in walks.mean(axis=1):
            u = ((q[0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (q[1] - a[:, 1]) * (c[:, 0] - a[:, 0])) / nz
            v = ((b[:, 0] - a[:, 0]) * (q[1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (q[0] - a[:, 0])) / nz
            inside = (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1. + 1e-9)
            gap = (q[2] - (a[:, 2] + u * (b[:, 2] - a[:, 2]) + v * (c[:, 2] - a[:, 2])))[inside]
            self.assertTrue(((gap >= 0.) & (gap <= .05)).any(), (q, gap))

    def test_curved_deck_walks(self):
        import roads
        angle = np.linspace(0., 1.2, 19)
        centre = np.c_[25. * np.sin(angle), 25. * (1. - np.cos(angle)), np.full(len(angle), 10.)]
        deck, left, right = self.roadway("bend", 0., 10.)
        deck["n"] = centre
        for walk, offset in ((left, 6.5), (right, -6.5)):
            walk["n"] = roads.offset_polyline(centre, offset) + [0., 0., roads.DECK_WALK_LIFT_M]
        other = dict(deck, fid="upper", n=roads.offset_polyline(centre, 12.) + [0., 0., 3.])
        areas = []
        for neighbours in ([], [other]):
            walks = self.triangles(self.skin([deck, left, right], context=neighbours), left["m"])
            self.assert_walks_supported(walks, roadmesh.deck([deck], self.origin, context=neighbours))
            a, b, c = walks.transpose(1, 0, 2)
            areas.append(np.cross(b - a, c - a)[:, 2].sum() / 2)
        self.assertGreater(areas[0] - areas[1], 10., "the upper deck cuts the inside walk on the bend")

    def test_one_sided_walk_on_tapered_deck(self):
        import roads
        from types import SimpleNamespace
        for side in (-1, 1):
            with self.subTest(side=side):
                width, dc = roads._deck_frame(SimpleNamespace(width=10.), (3., [side]))
                deck, left, right = self.roadway("one", 0., 10.)
                walk = left if side == 1 else right
                deck.update(w=width, ws=[width, width - 4.], n=[[0., dc, 10.], [40., dc, 10.]])
                walks = self.triangles(self.skin([deck, walk]), walk["m"])
                self.assert_walks_supported(walks, roadmesh.deck([deck], self.origin))
                x, y = walks[:, :, 0], side * walks[:, :, 1]
                self.assertAlmostEqual(y[x == 0.].max(), 8.)
                self.assertAlmostEqual(y[x == 40.].max(), 6. + roadmesh.PARAPET_W)

    def test_walk_enters_tile_without_owner(self):
        import roads
        from test_roads import features
        spec = roads.road_specs(features([[(0, 0), (60, 0)]], ["residential"]))[0]._replace(width=10.)
        line = np.array([[-10., 0., 10.], [50., 0., 10.]])
        box = (0., 4., 40., 20.)
        chunks = roads._deck_chunks([("owner", spec, line, LON), ("upper", spec, line + [0., 12., 3.], LON)],
                                    box, walks={"owner": (3., [1])})
        local = [c for c in chunks if not c.get("ctx")]
        ctx = [c for c in chunks if c.get("ctx")]
        self.assertFalse(any(c.get("deck") and c["fid"] == "owner" for c in local))
        owner = [c for c in ctx if c["fid"] == "owner"]
        self.assertTrue(owner)
        walks = self.triangles(self.skin(local, context=ctx, clip=box), roads.DECK_WALK["m"])
        self.assert_walks_supported(walks, roadmesh.deck(owner, self.origin, context=ctx))
        # Halfway from the offset deck centre (y=1.5) to the upper deck at y=12.
        self.assertAlmostEqual(walks[:, :, 1].min(), 5.)
        self.assertAlmostEqual(walks[:, :, 1].max(), 6.75 - roadmesh.TRIM_GAP_M + roadmesh.PARAPET_W)

    def test_negative_median_reach(self):
        deck, walk, _ = self.roadway("owner", 0., 10.)
        deck["tdir"] = 1
        other = dict(self.roadway("opposite", 15., 10.)[0], tdir=-1, ctx=True)
        walks = self.triangles(self.skin([deck, walk], context=[other]), walk["m"])
        slab = roadmesh.deck([deck], self.origin, context=[other])
        self.assert_walks_supported(walks, slab)
        tops = self.triangles(slab, roadmesh.DECK_TOP)
        for tris in (tops, walks):
            y = tris[:, :, 1][(tris[:, :, 0] > 10.) & (tris[:, :, 0] < 30.)]
            self.assertAlmostEqual(y.max(), 7.5, msg="barrier halfway across the 1 m overlap")

    def test_walk_split_by_context_on_second_slab_piece(self):
        low, walk, _ = self.roadway("low", 0., 10.)
        first = dict(low, n=[[0., 0., 10.], [40., 0., 10.]])
        second = dict(low, n=[[40., 0., 10.], [80., 0., 10.]])
        walk = dict(walk, n=[[0., 6.5, 10.03], [80., 6.5, 10.03]])
        neighbor = dict(low, fid="high", n=[[50., 6., 13.], [55., 6., 13.]])
        p, t, _, mats, mi = roadmesh.build(FRAME, [first, walk, second], slope, self.origin, context=[neighbor])
        x = p[t[mi == mats.index(walk["m"])], 0]
        self.assertTrue((x.max(axis=1) <= 40.).any())
        self.assertTrue((x.min(axis=1) >= 65.).any())
        self.assertTrue(((x.max(axis=1) < 50.) | (x.min(axis=1) > 55.)).all(),
                        "no triangle may bridge the dropped rows on the second piece")

    def test_single_deck_skin_bytes(self):
        # Plain CDAE hashes captured on 8eceb7858 with the same chunks and writer.
        self.assertEqual(self.digest(self.skin(self.roadway("low", 0., 10.))), "71077b7e4879a80a4eb265f24afc4bf37c7775c686b168d2cc744e76c505c110")

    def test_surface_skin_and_slab_bytes(self):
        # Surface can retain fallback decks. They exercise the explicit gate even with visible walks.
        chunks = self.roadway("low", 0., 10.) + self.roadway("high", 12., 13.)
        chunks.extend(dict(c, rs_hide=True) for c in self.roadway("hidden", 6., 11.))
        with patch.multiple(self.roadsys, MODE="surface", STRUCTURES=True, SURFACE=True, HEIGHTS=True):
            self.assertEqual(self.digest(self.skin(chunks)), "a902a5209de5febeb9c1ceff473780f8271b065bb74de30b9cd5a7f22fd8a004")
            self.assertEqual(self.digest(roadmesh.deck(chunks, self.origin), collider=True), "cfaa6569d15165bf53a5d87652eaafb33e29e65e08cd9b9c7dfe0e5703dbbf87")


class MedianGapTest(unittest.TestCase):
    """The gap from a deck's edge to another deck's across a median: beside it and outside it only (a merge on I-95 by
    the Middle Branch, 2026-10-31: the decks going on from the joint counted as a median growing behind it, the slab
    filled out past the road and the parapet gone)."""

    def ribbon(self, x0, x1, y, half, fid, z=50.0):
        x = np.arange(x0, x1 + 1e-9, 2.0)
        mid = np.c_[x, np.full(len(x), y)]
        return ((mid + [0, half], mid - [0, half], x / 10, "m", "base", np.full(len(x), z)), {"fid": fid})

    def test_side_by_side_decks_have_their_gap(self):
        a, b = self.ribbon(0, 40, 0.0, 4.0, "a"), self.ribbon(0, 40, 10.0, 4.0, "b")
        (gl, gr, _, _, _, _), _ = roadmesh._median_gaps([a, b])
        np.testing.assert_allclose(gl[2:-2], 2.0)
        self.assertFalse(gr.any())

    def test_deck_going_on_is_no_median(self):
        a, b = self.ribbon(0, 40, 0.0, 4.0, "a"), self.ribbon(40, 80, 0.0, 4.0, "b")
        for gl, gr, _, _, _, _ in roadmesh._median_gaps([a, b]):
            self.assertFalse(gl.any() or gr.any())

    def test_wider_deck_behind_a_merge_is_no_median(self):
        # two narrower decks ending side by side where a wider one goes on: its edges see their ends behind
        on = self.ribbon(0, 40, 0.0, 8.4, "on")
        left, right = self.ribbon(-40, 0, 4.4, 4.0, "l"), self.ribbon(-40, 0, -2.6, 5.8, "r")
        (gl, gr, _, _, _, _), _, _ = roadmesh._median_gaps([on, left, right])
        self.assertFalse(gl.any() or gr.any(), (gl, gr))

    def test_edge_over_another_deck_is_no_median(self):
        a, b = self.ribbon(0, 40, 0.0, 4.0, "a"), self.ribbon(0, 40, 6.0, 4.0, "b")    # overlapping by 2 m
        for gl, gr, _, _, _, _ in roadmesh._median_gaps([a, b]):
            self.assertFalse(gl.any() or gr.any())

    def test_opposite_traffic_over_each_other_keeps_its_median(self):
        a, b = self.ribbon(0, 40, 0.0, 4.0, "a"), self.ribbon(0, 40, 7.0, 4.0, "b")    # overlapping by 1 m
        a[1]["tdir"], b[1]["tdir"] = 1, -1
        (gl, _, ol, _, vl, _), (_, gr, _, orr, _, vr) = roadmesh._median_gaps([a, b])
        self.assertTrue(gl[2:-2].all() and ol[2:-2].all(), "a's left edge: the median toward b's traffic")
        self.assertTrue(gr[2:-2].all() and orr[2:-2].all())
        # (their edges over each other's slab: the barrier in the middle of the 1 m overlap, 0.5 m within each edge,
        # not at a's edge 1 m on b's lanes; GitHub #1025)
        self.assertTrue(vl[2:-2].all() and vr[2:-2].all())
        ext, _cov = roadmesh._opposite(gl, ol, *roadmesh._noses(gl), vl)
        np.testing.assert_allclose(ext[2:-2], -0.5, atol=0.05)
        self.assertTrue((roadmesh._reach(roadmesh.PARAPET_W, ext)[2:-2] < 0).all())


class ParapetCoverTest(unittest.TestCase):
    """No parapet where another deck's surface lies: over it, not past its square end (two ramps merging into a new
    road on I-95 by the Middle Branch, 2026-10-31: each deck's round end hid the other's parapet for 7 m)."""

    def ribbon(self, x0, x1, y, half, fid):
        x = np.arange(x0, x1 + 1e-9, 2.0)
        mid = np.c_[x, np.full(len(x), y)]
        return ((mid + [0, half], mid - [0, half], x / 10, "m", "base", np.full(len(x), 50.0)), {"fid": fid})

    def test_deck_going_on_keeps_both_parapets(self):
        on, ramp = self.ribbon(0, 40, 0.0, 8.4, "on"), self.ribbon(-40, 0, 2.6, 5.8, "ramp")    # left edges flush
        (cl, _), (cl2, _) = roadmesh._parapet_cover([on, ramp])
        self.assertFalse(cl.any(), "the wider deck's left edge past the ramp's end")
        self.assertFalse(cl2.any())

    def test_ground_road_ending_on_a_deck_covers_it(self):
        # a driveway meeting a deck's side at grade ends on its edge: no parapet across it (rampcheck.py, the JFX)
        deck = self.ribbon(0, 40, 0.0, 6.5, "deck")
        x = np.arange(0.0, 20.1, 2.0)
        mid = np.c_[np.full(len(x), 20.0), 6.5 + x]                    # its end on the deck's left edge
        drive = ((mid + [-2.0, 0], mid + [2.0, 0], x / 10, "m", "base", np.full(len(x), 50.0)), {"fid": "drive"})
        (cl, _), = roadmesh._parapet_cover([deck], [drive])
        k = int(np.argmin(np.abs(deck[0][0][:, 0] - 20.0)))
        self.assertTrue(cl[k], "covered where the driveway meets it")

    def ground(self, start, deg, w=8.0, length=40.0, fid="road"):
        t, a = np.arange(0.0, length + 1e-9, 2.0), np.radians(deg)
        mid = np.array(start) + np.c_[t * np.cos(a), t * np.sin(a)]
        n = np.array([-np.sin(a), np.cos(a)]) * w / 2
        return ((mid + n, mid - n, t / 10, "m", "base", np.full(len(t), 50.0)), {"fid": fid})

    def test_ground_road_going_on_keeps_both_parapets(self):
        # the road going on from a bridge's end hid both parapets for half its width, in either direction it is drawn
        deck = self.ribbon(0, 40, 0.0, 6.5, "deck")
        road = self.ground((40.0, 0.0), 0.0, 13.0)
        turned = (tuple(np.asarray(a)[::-1] for a in (road[0][1], road[0][0], road[0][2])) + road[0][3:], road[1])
        for r in (road, turned):
            (cl, cr), = roadmesh._parapet_cover([deck], [r])
            self.assertFalse(cl.any() or cr.any())
        between = self.ground((40.0, 0.0), 0.0, 13.0, 20.0)
        (cl, cr), (cl2, cr2) = roadmesh._parapet_cover([deck, self.ribbon(60, 100, 0.0, 6.5, "next")], [between])
        self.assertFalse(cl.any() or cr.any() or cl2.any() or cr2.any(), "one road between two bridges")

    def test_side_road_at_a_deck_end_stays_open(self):
        # (one leaving across the deck's end, and one leaving back beside the deck: open where they lie over its edge)
        deck, on = self.ribbon(0, 40, 0.0, 6.5, "deck"), self.ground((40.0, 0.0), 0.0, 13.0)
        (cl, cr), = roadmesh._parapet_cover([deck], [on, self.ground((40.0, 0.0), 90.0, 8.0, fid="side")])
        self.assertTrue(cl[-2:].all(), "the street across the end")
        self.assertFalse(cr.any(), "the side it does not leave to")
        (cl, cr), = roadmesh._parapet_cover([deck], [on, self.ground((40.0, 0.0), 150.0, 8.0, fid="back")])
        self.assertTrue(cl[[k for k, x in enumerate(deck[0][0][:, 0]) if 28.0 <= x <= 32.0]].all())

    def test_road_turning_back_beside_the_deck_still_covers_it(self):
        # the road going on turns round and comes back at the deck's height over its edge: only its start is square
        deck = self.ribbon(0, 60, 0.0, 6.5, "deck")
        a = np.radians(np.arange(-90.0, 91.0, 10.0))
        mid = np.concatenate([np.c_[np.arange(60.0, 100.0, 2.0), np.zeros(20)],
                              np.c_[100 + 4 * np.cos(a), 4 + 4 * np.sin(a)],
                              np.c_[np.arange(98.0, 19.0, -2.0), np.full(40, 8.0)]])
        d = np.gradient(mid, axis=0)
        n = np.c_[-d[:, 1], d[:, 0]] / np.hypot(*d.T)[:, None] * 4.0
        road = ((mid + n, mid - n, np.arange(len(mid)) / 10, "m", "base", np.full(len(mid), 50.0)), {"fid": "loop"})
        (cl, cr), = roadmesh._parapet_cover([deck], [road])
        self.assertTrue(cl[12:].all())
        self.assertFalse(cr.any())
        # ... also where it ends at another deck's end beside this one: each end square for itself
        other = self.ribbon(-40, 20, 8.0, 4.0, "other")
        (cl, cr), (_, right) = roadmesh._parapet_cover([deck, other], [road])
        self.assertTrue(cl[12:].all())
        self.assertFalse(cr.any())

    def test_drive_from_a_narrow_decks_edge_is_no_road_going_on(self):
        deck = self.ribbon(0, 60, 0.0, 1.75, "deck")
        drive = self.ground((59.5, 1.75), 55.0, 4.0)
        (cl, _), = roadmesh._parapet_cover([deck], [drive])
        self.assertTrue(cl[-2:].all(), "open over the drive's mouth")

    def test_wider_road_going_on(self):
        for half, w in ((4.0, 16.0), (8.0, 6.0)):
            (cl, cr), = roadmesh._parapet_cover([self.ribbon(0, 40, 0.0, half, "deck")],
                                                [self.ground((40.0, 0.0), 0.0, w)])
            self.assertFalse(cl.any() or cr.any())

    def test_side_by_side_still_covered(self):
        a, b = self.ribbon(0, 40, 0.0, 4.0, "a"), self.ribbon(0, 40, 7.0, 4.0, "b")    # overlapping by 1 m
        (cl, cr), (cl2, cr2) = roadmesh._parapet_cover([a, b])
        self.assertTrue(cl[1:-1].all() and cr2[1:-1].all(), "(their end points alone open: no run of their own)")
        self.assertFalse(cr.any() or cl2.any())


class BridgeCurbSelectionTest(unittest.TestCase):
    def test_low_curb_is_limited_to_decks_with_mapped_support(self):
        chunks = [
            {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20,
             "deck": True, "fixed": True, "fid": "supported",
             "n": [[0.0, 0.0, 20.0], [50.0, 0.0, 20.0]]},
            {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 30,
             "deck": True, "fixed": True, "fid": "unsupported",
             "n": [[100.0, 0.0, 30.0], [150.0, 0.0, 30.0]]},
        ]
        P, T, UV, mats, M = roadmesh.deck(chunks, (0.0, 0.0, 0.0), low_parapet_decks={0})
        low = P[(P[:, 0] >= 0.0) & (P[:, 0] <= 50.0)]
        high = P[(P[:, 0] >= 100.0) & (P[:, 0] <= 150.0)]
        self.assertAlmostEqual(float(low[:, 2].max() - 20.0), roadmesh.BRIDGE_CURB_H, places=6)
        self.assertAlmostEqual(float(high[:, 2].max() - 30.0), roadmesh.PARAPET_H, places=6)

if __name__ == "__main__":
    unittest.main()


class BridgeTest(unittest.TestCase):
    def test_fixed_deck_inserted_rows_do_not_fold_at_corners(self):
        # Unequal arm lengths put the regular resampling lattice close to each mapped turn.
        pts = np.array([[0., 0., 10.], [19.7, 0., 12.], [23.7, 16., 14.], [43.7, 16., 16.]])
        cross = lambda a, b: a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
        for width in (1.2, 2.5, 6.):
            with self.subTest(width=width):
                c = chunk("road_asphalt_2lane", width, pts)
                c.update(deck=True, fixed=True)
                left, right, _, _, _, _ = roadmesh.ribbons([c])[0]
                a = cross(right[:-1] - left[:-1], left[1:] - left[:-1])
                b = cross(right[:-1] - left[1:], right[1:] - left[1:])
                self.assertGreaterEqual(min(a.min(), b.min()), -1e-8)
                xy, _, z = roadmesh._resample(pts, roadmesh.DRAPE_STEP, keep_vertices=True,
                                               corner_half=width / 2 + roadmesh.PARAPET_W)
                for knot in pts:
                    j = np.argmin(np.linalg.norm(xy - knot[:2], axis=1))
                    np.testing.assert_allclose(xy[j], knot[:2], atol=1e-10)
                    self.assertAlmostEqual(z[j], knot[2], places=10)

    def test_straight_deck_sampling_is_unchanged(self):
        pts = np.array([[0., 0., 10.], [10.3, 0., 12.], [30., 0., 11.]])
        old = roadmesh._resample(pts, roadmesh.DRAPE_STEP, keep_vertices=True)
        new = roadmesh._resample(pts, roadmesh.DRAPE_STEP, keep_vertices=True, corner_half=2.)
        for a, b in zip(old, new):
            np.testing.assert_array_equal(a, b)

    def test_deck_heights_straight_between_abutments(self):
        import roads
        parts = [np.array([[0.0, 0], [60, 0], [100, 0]]), np.array([[100.0, 0], [200, 0]])]
        z = roads.deck_heights(parts, lambda xy: 10.0 + 0.1 * xy[:, 0])     # abutments at x 0 and 200
        self.assertTrue(np.allclose(z[0], [10.0, 16.0, 20.0]), z[0])
        self.assertTrue(np.allclose(z[1], [20.0, 30.0]), z[1])
        loop = [np.array([[0.0, 0], [10, 0]]), np.array([[10.0, 0], [0, 0]])]
        self.assertTrue(np.isnan(roads.deck_heights(loop, lambda xy: xy[:, 0])[0]).all(), "no abutment known")

    def test_closed_slab_and_girders_follow_a_sag(self):
        # At Highway 104 a cap from the ends of a girder rose through the driving surface.
        deck = dict(chunk("road_asphalt_2lane", 12., [[0, 0, 20], [50, 0, 16], [100, 0, 20]]),
                    deck=True, fixed=True, kr=True)
        with patch.object(roadmesh.shells, "ON", True), tempfile.TemporaryDirectory() as directory:
            mesh = roadmesh.deck([deck], (0., 0., 0.), parapets=[])
            path = os.path.join(directory, "sag.cdae")
            roadmesh.write(path, mesh)
            shape = cdae.read(path)
        arr = cdae.mesh_arrays(next(m for m in shape["meshes"] if m["type"] == 0))
        vertices = np.asarray(arr["verts"])
        tris = np.asarray(arr["indices"]).reshape(-1, 3)
        self.assertFalse(roadmesh.shells.open_loops(vertices, tris))
        # On either linear half, triangle clearance is linear. Its extrema can only occur at
        # a vertex or where an edge crosses the knot. Check both windings, including the soffit.
        faces = vertices[tris]
        for edge in range(3):
            a, b = faces[:, edge], faces[:, (edge + 1) % 3]
            on_knot = (a[:, 0] - 50.) * (b[:, 0] - 50.) < 0.
            lo, hi = a[on_knot], b[on_knot]
            u = (50. - lo[:, 0]) / (hi[:, 0] - lo[:, 0])
            self.assertTrue(np.all(lo[:, 2] + u * (hi[:, 2] - lo[:, 2]) <= 16.00001))
        # Every underside stays at least one slab thickness below the top. The top itself
        # has the asphalt material. Limit this check to concrete faces facing up or down.
        for start, count, flags in np.asarray(arr["primitives"]).reshape(-1, 3):
            if shape["materials"][flags & cdae.PRIM_MATERIAL_MASK]["name"] != roadmesh.DECK_SIDE:
                continue
            concrete = faces[start // 3:(start + count) // 3]
            centres = concrete.mean(axis=1)
            normal = np.cross(concrete[:, 1] - concrete[:, 0], concrete[:, 2] - concrete[:, 0])
            internal = (np.abs(normal[:, 2]) > 1e-5) & (np.abs(centres[:, 1]) < 6.)
            clearance = 16. + .08 * np.abs(centres[internal, 0] - 50.) - centres[internal, 2]
            self.assertGreater(len(clearance), 0)
            self.assertGreaterEqual(float(clearance.min()), roadmesh.DECK_DEPTH - 1e-5)

    def test_deck_slab_collides_and_closes(self):
        deck = {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20, "deck": True, "fixed": True,
                "n": [[0, 0, 20.0], [50, 0, 22.0]]}
        P, T, UV, mats, M = roadmesh.deck([deck], (0.0, 0.0, 0.0))
        self.assertEqual(mats, list(dict.fromkeys([roadmesh.DECK_SIDE, roadmesh.DECK_TOP])),
                         "an opaque slab, a plain asphalt top")
        n = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
        n /= np.linalg.norm(n, axis=1)[:, None]
        flat = np.abs(n[:, 2]) > 0.5
        c = P[T].mean(1)
        high = c[:, 2] > 20.0 + 0.04 * c[:, 0] - roadmesh.DECK_DEPTH / 2   # the top rises 20 -> 22 m
        # (the parapets are closed solids since 2026-10-27: their undersides, on the slab's edge, face down)
        road = np.abs(c[:, 1]) < 4.0
        self.assertTrue((n[flat & high & road, 2] > 0).all() and (flat & high & road).any(), "the top faces up")
        self.assertTrue((n[flat & ~high, 2] < 0).all() and (flat & ~high).any(), "the underside faces down")
        self.assertAlmostEqual(P[:, 2].max(), 22.0 + roadmesh.PARAPET_H, msg="a parapet on each edge")
        self.assertAlmostEqual(P[:, 2].min(), 20.0 - roadmesh.DECK_DEPTH - roadmesh.GIRDER_D, msg="girders under it")
        Pr, Tr, _, mr, _ = roadmesh.build(FRAME, [deck], lambda la, lo: la, (0, 0, 0))
        self.assertEqual(mr, ["road_asphalt_2lane"], "the asphalt is in the road mesh ...")
        self.assertAlmostEqual(Pr[:, 2].max(), 22.0 + roadmesh.DECK_SKIN, msg="... just over the slab")


class BridgeLookTest(unittest.TestCase):
    """Girders, parapets and piers (2026-10-17, the user: "Bridges need a lot of work in general")."""

    def deck(self, y, fid, z=20.0):
        return {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20, "deck": True, "fixed": True, "fid": fid,
                "n": [[0, y, z], [50, y, z]]}

    def parapet_tops(self, P):
        return P[np.abs(P[:, 2] - (20.0 + roadmesh.PARAPET_H)) < 1e-6]

    def test_parapet_runs_are_the_drawn_concrete_wall_lines(self):
        runs = roadmesh.parapet_runs([self.deck(0.0, "a")])
        self.assertEqual(len(runs), 2)
        ys = sorted(float(np.mean(run["line"][:, 1])) for run in runs)
        offset = 4.0 + roadmesh.PARAPET_W / 2
        np.testing.assert_allclose(ys, [-offset, offset], atol=0.02)

    def test_deck_accepts_xy_outward_normals_for_generated_parapets(self):
        deck = self.deck(0.0, "a")
        runs = roadmesh.parapet_runs([deck])
        self.assertTrue(runs)
        self.assertEqual(runs[0]["out"].shape[1], 2, "parapet runs store horizontal normals")
        P, T, UV, mats, M = roadmesh.deck([deck], (0.0, 0.0, 0.0), parapets=runs)
        self.assertEqual(P.shape[1], 3)
        self.assertGreater(len(T), 0)

    def test_parapet_runs_exclude_the_centre_between_adjacent_decks(self):
        runs = roadmesh.parapet_runs([self.deck(0.0, "a"), self.deck(8.0, "b")])
        self.assertEqual(len(runs), 2)
        ys = sorted(float(np.mean(run["line"][:, 1])) for run in runs)
        self.assertLess(ys[0], -4.0)
        self.assertGreater(ys[1], 12.0)

    def test_no_parapet_between_decks_side_by_side(self):
        P = roadmesh.deck([self.deck(0.0, "a"), self.deck(8.0, "b")], (0.0, 0.0, 0.0))[0]
        ys = np.unique(np.round(self.parapet_tops(P)[:, 1], 2))
        self.assertTrue(ys.min() < -4.0 and ys.max() > 12.0, "the outer edges have one")
        self.assertFalse(((ys > 0.5) & (ys < 7.5)).any(), "none between them: %s" % ys)

    def test_no_parapets_across_a_median(self):
        """A divided road's two decks a narrow median apart (3 m): no parapets facing each other across it (two walls and
        a dark gap stood in the median), the slabs meet in its middle; the outer edges keep theirs."""
        P = roadmesh.deck([self.deck(0.0, "a"), self.deck(11.0, "b")], (0.0, 0.0, 0.0))[0]
        ys = np.unique(np.round(self.parapet_tops(P)[:, 1], 2))
        self.assertTrue(ys.min() < -4.0 and ys.max() > 15.0, "the outer edges have one")
        self.assertFalse(((ys > 0.5) & (ys < 10.5)).any(), "none in the median: %s" % ys)
        top = P[np.abs(P[:, 2] - 20.0) < 1e-6]
        self.assertTrue(((top[:, 1] > 5.3) & (top[:, 1] < 5.7)).any(), "the slabs reach the median's middle")

    def test_parapets_beside_a_deck_well_apart(self):
        P = roadmesh.deck([self.deck(0.0, "a"), self.deck(20.0, "b")], (0.0, 0.0, 0.0))[0]
        ys = np.unique(np.round(self.parapet_tops(P)[:, 1], 2))
        self.assertTrue(((ys > 4.0) & (ys < 5.0)).any() and ((ys > 15.0) & (ys < 16.0)).any(),
                        "12 m apart: each keeps its own: %s" % ys)

    def test_parapet_where_a_deck_runs_under(self):
        P = roadmesh.deck([self.deck(0.0, "a"), self.deck(8.0, "b", z=12.0)], (0.0, 0.0, 0.0))[0]
        ys = np.unique(np.round(self.parapet_tops(P)[:, 1], 2))
        self.assertTrue(((ys > 3.0) & (ys < 5.0)).any(), "over a lower deck the edge is free")

    def test_no_parapet_across_a_road_at_grade(self):
        """GitHub #96: a ramp's deck at grade over a road stood its parapets across the road's lanes; over a road well
        under it the parapets stay."""
        road = lambda z: {"m": "road_asphalt_2lane", "w": 10.0, "tl": 11.0, "p": 10,
                          "n": [[25.0, -30.0, z], [25.0, 30.0, z]]}
        def tops_over_road(z_road):
            P = roadmesh.deck([self.deck(0.0, "a"), road(z_road)], (0.0, 0.0, 0.0))[0]
            t = self.parapet_tops(P)
            return ((t[:, 0] > 21.0) & (t[:, 0] < 29.0)).sum()
        self.assertEqual(tops_over_road(19.5), 0, "at grade: no wall across the road")
        self.assertGreater(tops_over_road(12.0), 0, "a road 8 m below: the parapets stay")
        # the roads painted into the ground (no ground chunks drawn): the carriageway comes as ground= (GitHub #258)
        P = roadmesh.deck([self.deck(0.0, "a")], (0.0, 0.0, 0.0), ground=[road(19.5)])[0]
        t = self.parapet_tops(P)
        self.assertEqual(((t[:, 0] > 21.0) & (t[:, 0] < 29.0)).sum(), 0, "ground=: no wall across the road either")

    def test_tunnel_floor_is_a_slab(self):
        d = self.deck(0.0, "a")
        d["tunnel"] = True
        P = roadmesh.deck([d], (0.0, 0.0, 0.0))[0]
        self.assertAlmostEqual(P[:, 2].max(), 20.0)
        self.assertAlmostEqual(P[:, 2].min(), 20.0 - roadmesh.DECK_DEPTH)

    def test_piers_reach_the_ground(self):
        p = (25.0, 0.0, 1.0, 0.0, 17.8, 3.0, 8.0)
        P, T, UV, mats, M = roadmesh.deck([], (0.0, 0.0, 0.0), [p])
        self.assertAlmostEqual(P[:, 2].max(), 17.8)
        self.assertAlmostEqual(P[:, 2].min(), 3.0)
        c = P[T].mean(1)
        n = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
        out = c - np.array([25.0, 0.0, 10.0])
        self.assertTrue(((n * out).sum(1) > 0).all(), "faces outward")
        wide = roadmesh.deck([], (0.0, 0.0, 0.0), [(25.0, 0.0, 1.0, 0.0, 17.8, 3.0, 24.0)])[0]
        self.assertGreater(len(wide), len(P), "a wide deck: a bent of columns")


class PierSitesTest(unittest.TestCase):
    def test_spacing_roads_and_low_decks(self):
        import roads
        xy = np.c_[np.arange(0.0, 200.1, 4.0), np.zeros(51)]
        z = np.full(51, 20.0)
        flat = lambda q: np.zeros(len(q))          # noqa: E731
        ps = roads.pier_sites(xy, z, 10.0, flat)
        self.assertGreaterEqual(len(ps), 3)
        xs = sorted(p[0] for p in ps)
        self.assertTrue(all(b - a > 20.0 for a, b in zip(xs, xs[1:])))
        self.assertAlmostEqual(ps[0][4], 20.0 - roadmesh.DECK_DEPTH - roadmesh.GIRDER_D)
        # a road under the deck at x = 100: no pier on it
        road = [np.array([[100.0, -50.0], [100.0, 50.0]])]
        ps2 = roads.pier_sites(xy, z, 10.0, flat, road)
        self.assertTrue(all(abs(p[0] - 100.0) > roads.PIER_ROAD_M for p in ps2))
        # a deck lying on the ground: none
        self.assertEqual(roads.pier_sites(xy, np.full(51, 1.0), 10.0, flat), [])
        # a short bridge: none
        self.assertEqual(roads.pier_sites(xy[:6], z[:6], 10.0, flat), [])

    @unittest.skipUnless(hasattr(fast._ef, "bridge_pier_arcs"), "a kernel without bridge_pier_arcs")
    def test_clear_of_the_width_of_the_roads_under(self):
        # GitHub #1744: 7 m from any road's centre line stood in a motorway's outer lanes
        import roads
        xy = np.c_[np.arange(0.0, 200.1, 4.0), np.zeros(51)]
        z = np.full(51, 20.0)
        flat = lambda q: np.zeros(len(q))          # noqa: E731
        road = [np.array([[100.0, -50.0], [100.0, 50.0]])]
        wide = roads.pier_sites(xy, z, 10.0, flat, road, road_half=[11.0])
        self.assertTrue(all(abs(p[0] - 100.0) >= 11.0 + roads.PIER_SIDE_M for p in wide))
        self.assertGreaterEqual(len(wide), 3, "moved, not left out")
        xs = [p[0] for p in wide]
        self.assertTrue(all(b - a > 0.35 * 32.0 for a, b in zip(xs, xs[1:])), xs)
        # a road along the bridge under one end of a pier's wall (7 m wide): no room anywhere for a wall, room for one
        # column 3 m from the road's edge (nothing stood there: 200 m of deck in the air)
        beside = [np.array([[-10.0, 7.0], [210.0, 7.0]])]
        slim = roads.pier_sites(xy, z, 10.0, flat, beside, road_half=[4.0])
        self.assertEqual([p[8] for p in slim], [(0.0,)] * len(slim))
        # a wider road: none
        self.assertEqual(roads.pier_sites(xy, z, 10.0, flat, beside, road_half=[7.0]), [])

    @staticmethod
    def _feet(p):
        return [(p[0] - p[3] * o, p[1] + p[2] * o) for o in p[8]]

    def test_columns_where_a_wall_has_no_room(self):
        # GitHub #1551, #1743, #1751: decks of 100 to 200 m over a motorway along them, with nothing under them
        import roads
        xy = np.c_[np.arange(0.0, 200.1, 4.0), np.zeros(51)]
        z = np.full(51, 20.0)
        flat = lambda q: np.zeros(len(q))          # noqa: E731
        # its two carriageways, 14 m wide, a median of 8 m under the deck
        ways = [np.array([[-50.0, y], [250.0, y]]) for y in (-11.0, 11.0)]
        ps = roads.pier_sites(xy, z, 12.0, flat, ways, road_half=[7.0, 7.0])
        at = [0.0] + [p[0] for p in ps] + [200.0]
        self.assertLess(max(np.diff(at)), 60.0)
        for p in ps:
            self.assertTrue(all(abs(abs(y) - 11.0) >= 7.0 + roads.PIER_SIDE_M for _x, y in self._feet(p)))
            self.assertTrue(p[9], "15 m over the ground: a crossbeam has room")
        # turning lanes 3.1 m wide, drawn up to 7.7 m at their junction: none between two of them 13 m apart
        turns = [np.array([[-50.0, y], [250.0, y]]) for y in (-6.5, 6.5)]
        self.assertEqual(roads.pier_sites(xy, z, 12.0, flat, turns, road_half=[1.55, 1.55]), [])
        # one road along under a wide deck, in its bent's middle column: a column at each side of it
        ps = roads.pier_sites(xy, z, 24.0, flat, [np.array([[-50.0, 0.0], [250.0, 0.0]])], road_half=[3.5])
        self.assertTrue(ps and all(len(p) > 8 and len(p[8]) == 2 and p[8][0] < -6.4 and p[8][1] > 6.4 for p in ps), ps)
        # a low deck: no crossbeam into the traffic under it
        low = roads.pier_sites(xy, np.full(51, 7.5), 12.0, flat, ways, road_half=[7.0, 7.0])
        self.assertTrue(low and not any(p[9] for p in low))
        # a short span left out stays as it was: walls alone
        road = [np.array([[100.0, -50.0], [100.0, 50.0]])]
        self.assertTrue(all(len(p) == 7 for p in roads.pier_sites(xy, z, 10.0, flat, road, road_half=[11.0])))

    def test_columns_are_drawn_where_they_stand(self):
        import roadmesh
        ends = {}
        for beam in (True, False):
            P, T, UV, M = [], [], [], []
            roadmesh._pier((50.0, 0.0, 1.0, 0.0, 10.0, -2.0, 20.0, None, (-6.0, 7.0), beam), (0.0, 0.0, 0.0), P, T, UV,
                           M, 0)
            ends[beam] = [(float(v[:, 1].min()), float(v[:, 1].max()), float(v[:, 2].max())) for v in P]
        half = roadmesh.PIER_T / 2
        self.assertEqual(ends[False], [(-6.0 - half, -6.0 + half, 10.0), (7.0 - half, 7.0 + half, 10.0)])
        self.assertEqual(len(ends[True]), 3)
        self.assertEqual(ends[True][1][2], 10.0 - roadmesh.PIER_CAP_H)

    def test_a_column_beside_a_lower_deck_stays(self):
        # (its wall would reach the deck beside it; it has none)
        import roadmesh
        n = 11
        x = np.linspace(0.0, 100.0, n)
        lower = (np.c_[x, np.full(n, 9.0)], np.c_[x, np.full(n, 5.0)], np.zeros(n), None, 1, np.full(n, 3.0))
        rb = [(lower, {"tunnel": False})]
        wall = (50.0, 0.0, 1.0, 0.0, 10.0, -2.0, 14.0)
        self.assertEqual(roadmesh._piers_clear([wall], rb), [])
        slim = wall + (None, (-1.0,), True)
        self.assertEqual(roadmesh._piers_clear([slim], rb), [slim])
        self.assertEqual(roadmesh._piers_clear([wall + (None, (5.0,), True)], rb), [])

    @unittest.skipUnless(hasattr(fast._ef, "bridge_pier_arcs"), "a kernel without bridge_pier_arcs")
    def test_clear_of_a_lower_deck(self):
        import roads
        xy = np.c_[np.arange(0.0, 200.1, 4.0), np.zeros(51)]
        z = np.full(51, 20.0)
        flat = lambda q: np.zeros(len(q))          # noqa: E731
        free = [p[0] for p in roads.pier_sites(xy, z, 10.0, flat)]
        cross = np.array([[free[1], -50.0], [free[1], 50.0]])
        lower = roads.pier_sites(xy, z, 10.0, flat, decks=[(cross, np.array([10.0, 10.0]), 6.0)])
        self.assertTrue(all(abs(p[0] - free[1]) >= 6.0 + roads.PIER_SIDE_M for p in lower))
        # its twin at its own height, or one over it, is not in the way
        for h in (20.0, 30.0):
            same = roads.pier_sites(xy, z, 10.0, flat, decks=[(cross, np.array([h, h]), 6.0)])
            self.assertEqual([p[0] for p in same], free)


class DeckRulesTest(unittest.TestCase):
    def test_upper_deck_over_the_lower_one(self):
        # two roadways on one line, levels 2 and 3 (the Queensboro Bridge): the upper clears the lower
        import roads
        xy = np.c_[np.arange(0.0, 600.1, 4.0), np.zeros(151)]
        flat = lambda q: np.full(len(q), 2.0)      # noqa: E731
        zs = roads.deck_profile([xy, xy + [0.0, 3.0]], flat, levels=[2.0, 3.0], widths=[10.0, 10.0])
        mid = slice(40, 110)
        self.assertTrue((zs[1][mid] - zs[0][mid] >= roads.DECK_ROAD_CLEAR - 0.6).all(),
                        float((zs[1][mid] - zs[0][mid]).min()))

    def test_ramp_of_a_higher_level_starts_at_the_fork(self):
        # I-83, Baltimore (2026-10-21): a ramp (level 2) leaving the mainline (level 1) overlaps it from the fork on; it
        # was lifted to clear it there and started 2.2 m over the fork, a ledge across the lanes
        import roads
        flat = lambda q: np.full(len(q), 2.0)      # noqa: E731
        main_in = np.c_[np.zeros(51), np.arange(-200.0, 0.1, 4.0)]
        main_on = np.c_[np.zeros(51), np.arange(0.0, 200.1, 4.0)]
        t = np.arange(0.0, 200.1, 4.0)
        ramp = np.c_[0.0004 * t ** 2, t]            # diverging slowly: 4 m apart after 100 m
        zs = roads.deck_profile([main_in, main_on, ramp], flat, [(0, 100.0, 2.0)], levels=[1.0, 1.0, 2.0],
                                widths=[11.0, 11.0, 6.0])
        self.assertLess(abs(zs[2][0] - zs[0][-1]), 0.3, (zs[0][-1], zs[1][0], zs[2][0]))
        self.assertLess(abs(zs[1][0] - zs[0][-1]), 0.3)

    def test_no_step_onto_a_steep_abutment(self):
        # Lombard Street, Baltimore (2026-10-20): the map's bridge line ends down its east embankment, whose top stands
        # over the deck's climb cap from that end; the deck met it in a 0.86 m step in 4 m and cars stopped dead there
        import roads
        s = np.arange(0.0, 164.1, 4.0)
        xy = np.c_[s, np.zeros_like(s)]
        g = np.interp(s, [0, 20, 24, 128, 133, 137, 164], [20.4, 22.0, 18.4, 18.4, 25.0, 24.7, 22.2])
        zs = roads.deck_profile([xy], lambda q: np.interp(q[:, 0], s, g))
        z = zs[0]
        self.assertTrue((z >= g - 1e-6).all(), "never under the ground")
        top = int(np.argmax(z))
        self.assertAlmostEqual(s[top], 132.0, delta=4.0)
        self.assertTrue((np.diff(z[top - 8:top + 1]) >= -1e-6).all(), f"no dip before the top: {z[top - 8:top + 1]}")
        self.assertLess(abs(np.diff(z[top - 3:top + 4], 2)).max(), 0.4, "rounded over the embankment's top (1.06 before)")

    def test_water_clearance(self):
        import roads
        self.assertEqual(roads.water_clear(10.0), roads.WATER_SMALL_MIN, "a stream: the road's own level")
        self.assertLess(roads.water_clear(17.0), 1.0)
        self.assertLess(roads.water_clear(25.0), roads.water_clear(35.0))
        self.assertLessEqual(roads.water_clear(39.9), roads.water_clear(40.0) + 1e-6, "no step into the full rule")
        self.assertAlmostEqual(roads.water_clear(40.0), 6.0)
        self.assertAlmostEqual(roads.water_clear(250.0), 37.5)
        self.assertEqual(roads.water_clear(5000.0), roads.WATER_CAUSEWAY_CLEAR, "a causeway")


class BridgeProfilesTest(unittest.TestCase):
    def test_chain_across_cells_and_clearance(self):
        import mapcells
        import roads
        from test_roads import features
        # a bridge in two parts (two features) over a street at x = 0; the ground is flat at 10 m
        f = features([[(-300, 0), (0, 0)], [(0, 0), (300, 0)], [(0, -200), (0, 200)]],
                     ["primary", "primary", "residential"],
                     levels=[(0, 1.0, 0.5, 1.0), (1, 1.0, 0.0, 0.5)], ids=["a", "b", "street"])
        calls = []

        def cell_fn(key):
            calls.append(str(key))
            return f
        flat = lambda la, lo: np.full(np.shape(la), 10.0)
        bp = roads.BridgeProfiles(FRAME, cell_fn, flat)
        got1 = {fid: (xy, z) for fid, spec, xy, z, lon in bp.parts([f], (-256, -128, 0, 128))}
        self.assertEqual(set(got1), {"a", "b"}, "both halves of the chain")
        za = got1["a"][1]
        self.assertAlmostEqual(za[0], 10.0, delta=0.2, msg="an abutment on the ground")
        k = int(np.argmin(np.abs(got1["a"][0][:, 0] - 0.0)))
        self.assertGreaterEqual(za[k], 10.0 + roads.DECK_ROAD_CLEAR - 0.6, "headroom over the street")
        bp2 = roads.BridgeProfiles(FRAME, cell_fn, flat)        # another tile asking first: same deck
        got2 = {fid: (xy, z) for fid, spec, xy, z, lon in bp2.parts([f], (0, -128, 256, 128))}
        self.assertTrue(np.allclose(got2["a"][1], got1["a"][1]) and np.allclose(got2["b"][1], got1["b"][1]))
        ea, eb = got1["a"], got1["b"]
        self.assertAlmostEqual(float(ea[1][-1]), float(eb[1][0]), places=6, msg="the halves meet")

    def test_chain_the_same_whichever_cell_asks_first(self):
        """A chain across two map cells whose cells hold different copies of a road under it (each cell's own clip):
        the deck is the same whichever part, so whichever cell, is asked first (BridgeProfiles.CANON_LOAD). Before,
        the first cell loaded gave the road's copy: 5 of Fells Point's far-bridge tiles moved up to 3.9 m between two
        runs of the same code (tools/portcheck, 2026-11-16)."""
        import mapcells
        import roads
        from test_roads import features
        home = mapcells.cell_of(LAT, LON)
        east = (home.bounds()[2] - LON) * M_LON             # m: the cell's east edge
        lines = [[(east - 300, 0), (east + 20, 0)], [(east + 20, 0), (east + 340, 0)]]
        levels = [(0, 1.0, 0.5, 1.0), (1, 1.0, 0.0, 0.5)]
        street = [(east - 60, -200), (east - 60, 200)]       # under the deck, in the west cell
        stub = [(east - 60, 120), (east - 60, 200)]          # the east cell's clip of it: not under the deck
        west = features(lines + [street], ["primary", "primary", "residential"], levels=levels,
                        ids=["a", "b", "street"])
        eastf = features(lines + [stub], ["primary", "primary", "residential"], levels=levels,
                         ids=["a", "b", "street"])
        cell_fn = lambda key: west if key == home else eastf
        flat = lambda la, lo: np.full(np.shape(la), 10.0)
        box_a, box_b = (east - 200, -50, east - 100, 50), (east + 200, -50, east + 300, 50)
        decks = []
        for first in (box_a, box_b):        # the chain solved from part a (west cell first), then from part b (east)
            bp = roads.BridgeProfiles(FRAME, cell_fn, flat)
            bp.parts([west, eastf], first)
            decks.append({fid: z for box in (box_a, box_b)
                          for fid, spec, xy, z, lon in bp.parts([west, eastf], box)})
        self.assertEqual(set(decks[0]), {"a", "b"})
        self.assertEqual(set(decks[1]), {"a", "b"})
        for fid in ("a", "b"):
            self.assertEqual(decks[0][fid].tobytes(), decks[1][fid].tobytes(), fid)
        # (over the street the west cell holds: the east cell's stub alone left the deck on the ground, 9.9 m)
        self.assertGreater(float(decks[0]["a"].max()), 15.0, "over the street")

    def test_piece_drawn_whatever_was_solved_before(self):
        """A bridge piece that the asking copy of its road keys otherwise than the cells it lies in (each copy's own
        level ranges) is drawn, or not, the same whether or not some earlier solve published it under the asking
        copy's key (_held_in): at Fells Point such a piece was drawn only after another tile's solve had read the
        asking cell, a far-bridge tile's part count changing with the asking order (2026-11-16)."""
        import mapcells
        import roads
        from test_roads import features
        home = mapcells.cell_of(LAT, LON)
        east = (home.bounds()[2] - LON) * M_LON
        c = [(east + 50, 0), (east + 350, 0)]                    # wholly in the east cell
        west = features([c], ["primary"], levels=[(0, 1.0, 0.0, 1.0)], ids=["c"])
        eastf = features([c], ["primary"], levels=[(0, 1.0, 0.05, 1.0)], ids=["c"])     # (another key there)
        self.assertNotEqual(roads.part_keys(west, 0, "bridge"), roads.part_keys(eastf, 0, "bridge"))
        flat = lambda la, lo: np.full(np.shape(la), 10.0)
        box_c = (east + 150, -50, east + 250, 50)
        got = []
        for published in (False, True):
            bp = roads.BridgeProfiles(FRAME, lambda key: west if key == home else eastf, flat)
            if published:       # (a solve that read the west cell published the west copy's piece)
                other = roads.BridgeProfiles(FRAME, lambda key: west, flat)
                other.parts([west], box_c)
                bp.done.update(other.done)
            got.append(sorted((fid, z.tobytes()) for fid, spec, xy, z, lon in bp.parts([west], box_c)))
        self.assertEqual(got[0], got[1])
        self.assertEqual(got[0], [], "the east cell's copy has no piece under the west copy's key")

    def test_long_chain_the_same_from_either_end(self):
        """A viaduct over more than CHAIN_CELLS map cells: every piece's deck the same whichever end is asked first
        (the windows of roads.CHAIN_BLOCK blocks; capped at the cells nearest the asker, the decks were the asker's)."""
        import mapcells
        import roads
        from test_roads import features
        step, n = 1000.0, 28                                # 28 km: ~15 cells of 1.9 km at 39.3 N
        lines = [[(-14000 + i * step, 0), (-14000 + (i + 1) * step, 0)] for i in range(n)]
        cells_of = [{mapcells.cell_of(LAT, LON + e / M_LON) for e, _n in ln} for ln in lines]
        memo = {}

        def cell_fn(key):           # (each cell's copy: the pieces with an end in it)
            if key not in memo:
                ids = [i for i in range(n) if key in cells_of[i]]
                memo[key] = features([lines[i] for i in ids], ["primary"] * len(ids),
                                     levels=[(j, 1.0, 0.0, 1.0) for j in range(len(ids))],
                                     ids=[f"v{i:02d}" for i in ids]) if ids else None
            return memo[key]
        hilly = lambda la, lo: 10.0 + 25.0 * np.sin((np.asarray(lo) - LON) * M_LON / 2300.0)
        every = [cell_fn(k) for k in sorted({c for cs in cells_of for c in cs}, key=str)]
        self.assertGreater(len(every), roads.CHAIN_CELLS)
        decks = []
        for first in ((-13900, -50, -13700, 50), (13700, -50, 13900, 50)):     # the west end first, the east end first
            bp = roads.BridgeProfiles(FRAME, cell_fn, hilly)
            bp.parts(every, first)
            decks.append({fid: z.tobytes() for fid, spec, xy, z, lon in bp.parts(every, (-14100, -50, 14100, 50))})
        self.assertEqual(len(decks[0]), n)
        self.assertEqual(decks[0], decks[1])

    def test_crossing_decks_stack_by_level(self):
        import roads
        from test_roads import features
        # two bridges crossing at (0, 0): level 1 east-west, level 2 north-south; ground flat at 10 m
        f = features([[(-300, 0), (300, 0)], [(0, -300), (0, 300)]], ["primary", "motorway"],
                     levels=[(0, 1.0, 0.2, 0.8), (1, 2.0, 0.2, 0.8)], ids=["low", "high"])
        flat = lambda la, lo: np.full(np.shape(la), 10.0)
        bp = roads.BridgeProfiles(FRAME, lambda key: f, flat)
        got = {fid: (xy, z) for fid, spec, xy, z, lon in bp.parts([f], (-128, -128, 128, 128))}
        lo_xy, lo_z = got["low"]
        hi_xy, hi_z = got["high"]
        zl = lo_z[int(np.argmin(np.abs(lo_xy[:, 0])))]
        zh = hi_z[int(np.argmin(np.abs(hi_xy[:, 1])))]
        # (the upper deck's own depth: roads.deck_depth of its span)
        self.assertGreaterEqual(zh - zl, roads.deck_road_clear(bp.depth_of("high")) - 0.6, (zl, zh))

    def test_short_bridge_no_wall_and_splits_merge(self):
        import roads
        flat = lambda xy: np.full(len(xy), 10.0)
        # a 60 m bridge over a road at its middle: capped at 6 % from each abutment, not 6.5 m high
        ln = np.c_[np.arange(0.0, 61.0, 4.0), np.zeros(16)]
        (z,) = roads.deck_profile([ln], flat, [(0, 30.0, 10.0)])
        s = ln[:, 0]
        self.assertLessEqual(np.abs(np.diff(z) / np.diff(s)).max(), roads.DECK_MAX_GRADE + 0.02)
        self.assertLess(z.max(), 10.0 + 0.06 * 30 + 0.1)
        # a ramp starting in the intersection it climbs from (Queens Plaza, report #55): flush with the cross street
        (z,) = roads.deck_profile([ln], flat, [(0, 6.0, 10.0), (0, 30.0, 10.0)])
        self.assertLess(float(np.interp(6.0, s, z)), 10.0 + 0.15, "no hump across the cross street")
        self.assertGreater(z.max(), 10.0 + 0.06 * 18 - 0.3, "the crossing farther on still lifts the deck")
        # abutments 3.5 m apart in height over 44 m (8 %), the roads meeting them listed as crossings at its ends: both
        # ends keep their ground, no step onto the deck (the I-20 bridge near Temple, GA, its approaches raised)
        ln3 = np.c_[np.arange(0.0, 44.1, 4.0), np.zeros(12)]
        slope = lambda xy: 10.0 + 3.5 * (np.asarray(xy)[:, 0] > 22.0)
        (z3,) = roads.deck_profile([ln3], slope, [(0, 0.0, 10.0), (0, 20.0, 5.0), (0, 44.0, 13.5)])
        self.assertAlmostEqual(float(z3[0]), 10.0, places=6)
        self.assertAlmostEqual(float(z3[-1]), 13.5, places=6)
        # no sag between two crossings 120 m apart (the Queensboro Bridge over Roosevelt Island)
        ln2 = np.c_[np.arange(0.0, 401.0, 4.0), np.zeros(101)]
        (z2,) = roads.deck_profile([ln2], flat, [(0, 140.0, 10.0, 20.0), (0, 260.0, 10.0, 20.0)])
        mid = float(np.interp(200.0, ln2[:, 0], z2))
        self.assertGreater(mid, min(float(np.interp(140.0, ln2[:, 0], z2)), float(np.interp(260.0, ln2[:, 0], z2))) - 0.5)
        # a mainline at 18 m with a ramp leaving it at a shallow angle: heights match where they overlap
        main = np.c_[np.arange(0.0, 201.0, 4.0), np.zeros(51)]
        ramp = np.c_[np.arange(100.0, 301.0, 4.0), (np.arange(100.0, 301.0, 4.0) - 100.0) * 0.12]
        zs = [np.full(len(main), 18.0), np.linspace(18.0, 10.0, len(ramp))]
        out = roads._merge_overlaps([main, ramp], zs, [12.0, 6.0], [1.0, 1.0])
        k = 5                                   # ramp point 20 m from the split, 2.4 m off the mainline
        j = int(np.argmin(np.abs(main[:, 0] - ramp[k, 0])))
        self.assertLess(abs(out[1][k] - out[0][j]), abs(zs[1][k] - zs[0][j]) / 2 + 1e-9)

    def test_abutment_blend_zero_step(self):
        deck = {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20, "deck": True, "fixed": True,
                "n": [[10, 0, 20.0], [50, 0, 20.0]]}
        ground = chunk("road_asphalt_2lane", 8.0, [[0, 0, 0], [10, 0, 0]])
        elev = lambda la, lo: np.full(len(la), 20.0)
        res = roadmesh.build(FRAME, [deck, ground], elev, (0.0, 0.0, 0.0), lift=0.04)
        self.assertIsNotNone(res)
        P, T, UV, mats, M = res
        at_abut = np.isclose(P[:, 0], 10.0, atol=0.05)
        self.assertTrue(at_abut.sum() >= 4)
        z_abut = P[at_abut, 2]
        self.assertLess(np.ptp(z_abut), 0.005, f"Step at abutment: {np.ptp(z_abut)}")

    def test_a_ground_line_is_not_snapped_to_the_deck_asphalt(self):
        """GitHub #739: a ground centre line ending at a deck's end takes the deck's line's edges (its layer, its width),
        not the deck asphalt's 8 m ones (the nearest of any kind: the line fanned out at the bridge's end)."""
        deck = {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20, "deck": True, "fixed": True,
                "n": [[10, 0, 20.0], [50, 0, 20.0]]}
        dline = {**chunk("line_yellow", 0.12, [[10, 0, 20.0], [50, 0, 20.0]]), "deck": True, "fixed": True,
                 "layer": "mark"}
        gline = {**chunk("line_yellow", 0.12, [[0, 0, 0], [10, 0, 0]]), "layer": "mark"}
        elev = lambda la, lo: np.full(len(la), 20.0)
        res = roadmesh.build(FRAME, [deck, dline, gline], elev, (0.0, 0.0, 0.0), lift=0.04)
        P, T, UV, mats, M = res[:5]
        ki = mats.index("line_yellow")
        verts = np.unique(T[np.asarray(M) == ki].ravel())
        ys = P[verts, 1]
        self.assertLess(float(np.ptp(ys)), 0.5, f"the yellow line spread to {np.ptp(ys):.2f} m")

    def test_median_barrier_kept_when_facing_different_decks(self):
        # Two parallel decks side by side: when each side faces a different target, medians are not suppressed
        x = np.linspace(0.0, 50.0, 15)
        left1 = np.c_[x, np.full_like(x, -4.0)]
        right1 = np.c_[x, np.full_like(x, 0.0)]
        z1 = np.full_like(x, 20.0)
        c1 = {"fid": ("road", 1), "tdir": 1}
        rb1 = ((left1, right1, np.linspace(0.0, 50.0, 15), "deck_asphalt", 1, z1), c1)

        left2 = np.c_[x, np.full_like(x, 1.0)]
        right2 = np.c_[x, np.full_like(x, 5.0)]
        z2 = np.full_like(x, 20.0)
        c2 = {"fid": ("road", 2), "tdir": 1}
        rb2 = ((left2, right2, np.linspace(0.0, 50.0, 15), "deck_asphalt", 1, z2), c2)

        gaps = roadmesh._median_gaps([rb1, rb2])
        self.assertEqual(len(gaps), 2)
        # rb1 right edge faces rb2 left edge (gap ~ 1.0m <= MEDIAN_BARRIER_M)
        gl1, gr1, opp_l1, opp_r1, _, _ = gaps[0]
        gl2, gr2, opp_l2, opp_r2, _, _ = gaps[1]
        self.assertTrue((gr1 > 0).any(), "deck 1 right median detected")
        self.assertTrue((gl2 > 0).any(), "deck 2 left median detected")


def _bend(turn_deg, arm=80.0):
    turn = math.radians(turn_deg)
    end = np.array([arm, 0.0]) + arm * np.array([math.cos(turn), math.sin(turn)])
    return np.array([[0.0, 0.0, 0.0], [arm, 0.0, 0.0], [end[0], end[1], 0.0]])


def _turns(xy):
    d = np.diff(np.asarray(xy, np.float64)[:, :2], axis=0)
    d = d[np.hypot(d[:, 0], d[:, 1]) > 0.05]
    t = d / np.hypot(d[:, 0], d[:, 1])[:, None]
    return np.abs(np.degrees(np.arctan2(t[:-1, 0] * t[1:, 1] - t[:-1, 1] * t[1:, 0], (t[:-1] * t[1:]).sum(1))))


def _strip(pts, w=3.5, slen=100.0, s0=0.0, s1=None, fends=(1, 1), m="bne_dirt_variation_01"):
    c = chunk(m, w, pts, tl=56.0)
    L = float(np.hypot(*np.diff(np.asarray(pts, np.float64)[:, :2], axis=0).T).sum())
    c.update(slen=slen, s0=s0, s1=s0 + L if s1 is None else s1, fends=list(fends))
    return c


class DirtCornerTest(unittest.TestCase):
    """A dirt or gravel strip's sharp bend is a wide arc (from PR #455): the ruts do not kink at the mapped corner."""

    def test_a_moderate_bend_sweeps_wide_of_the_corner(self):
        out = roadmesh.round_dirt_centerline(_bend(50), 1.75)
        self.assertGreater(np.hypot(out[:, 0] - 80, out[:, 1]).min(), 2.0, "the ruts leave the mapped corner")
        self.assertLess(_turns(out).max(), roadmesh.DIRT_BEND_STEP_DEG + 0.5)
        left, right = roadmesh.ribbons([_strip(out)])[0][:2]
        self.assertLess(max(_turns(left).max(), _turns(right).max()), roadmesh.DIRT_BEND_STEP_DEG + 1.0)
        self.assertTrue(np.allclose(out[[0, -1]], _bend(50)[[0, -1]]), "the ends stay")

    def test_a_square_corner_on_long_arms_and_a_right_turn(self):
        out = roadmesh.round_dirt_centerline(_bend(90), 1.75)
        self.assertGreater(np.hypot(out[:, 0] - 80, out[:, 1]).min(), 6.0)
        self.assertLess(_turns(out).max(), roadmesh.DIRT_BEND_STEP_DEG + 0.5)
        self.assertLess(roadmesh.round_dirt_centerline(_bend(-50), 1.75)[:, 1].min(), -1.0, "rounds to its side")

    def test_gentle_bends_and_short_arms_keep_the_point(self):
        src = _bend(6)
        self.assertTrue(np.array_equal(roadmesh.round_dirt_centerline(src, 1.75), src))
        short = _bend(130, arm=5.0)
        self.assertLess(np.hypot(*(roadmesh.round_dirt_centerline(short, 1.75)[:, :2] - [5.0, 0.0]).T).min(), 0.05)

    def test_heights_run_along_the_arc(self):
        src = _bend(70)
        src[:, 2] = [0.0, 8.0, 16.0]
        out = roadmesh.round_dirt_centerline(src, 2.0)
        self.assertTrue((np.diff(out[:, 2]) >= -1e-9).all(), "z climbs monotonically through the bend")


class DirtFadeTest(unittest.TestCase):
    """A strip in a road mesh: four rows (the feathered sides), a sixth element (the fade uv on the second uv),
    the strips' materials first; a mesh without one is as before."""

    def test_a_strip_has_the_fade_uv_and_others_do_not(self):
        flat = lambda la, lo: np.zeros(np.shape(la))      # noqa: E731
        paved = [chunk("road_asphalt_2lane", 6.0, [(0, 0, 0), (60, 0, 0)])]
        self.assertEqual(len(roadmesh.build(FRAME, paved, flat, (0.0, 0.0, 0.0))), 5)
        mesh = roadmesh.build(FRAME, paved + [chunk("line_white", 0.12, [(0, 20, 0), (60, 20, 0)]),
                                              _strip([(0, 40, 0), (60, 40, 0)], slen=60.0)], flat, (0.0, 0.0, 0.0))
        self.assertEqual(len(mesh), 6)
        P, T, UV, mats, M, F = mesh
        self.assertEqual(mats[0], "bne_dirt_variation_01", "the strip's material first: the lines draw over it")
        self.assertEqual(F.shape, (len(P), 2))
        mine = np.zeros(len(P), bool)
        mine[T[M == 0].ravel()] = True
        self.assertTrue(np.allclose(F[~mine], 0.5), "the rest samples the solid middle")
        self.assertEqual(sorted(set(np.round(UV[mine, 0], 4))),
                         sorted({0.0, 1.0, round(1.2 / 3.5, 4), round(1 - 1.2 / 3.5, 4)}), "four rows across")
        self.assertEqual(sorted(set(np.round(F[mine, 0], 4))), [0.0, 0.5, 1.0])
        s = UV[mine, 1] * 56.0
        self.assertTrue(np.allclose(F[mine][s <= 1e-6, 1], 0.0) and np.allclose(F[mine][s >= 60 - 1e-6, 1], 1.0))
        mids = (s > roadmesh.END_FADE_SHARE * 60 + 0.1) & (s < 60 - roadmesh.END_FADE_SHARE * 60 - 0.1)
        self.assertTrue(np.allclose(F[mine][mids, 1], 0.5))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "road.cdae")
            roadmesh.write(p, mesh)
            a = cdae.mesh_arrays(cdae.decode(open(p, "rb").read())["meshes"][0])
            self.assertEqual(len(a["tverts2"]), len(a["verts"]), "the fade uv written as the second uv")

    def test_a_joined_end_and_the_cuts_keep_the_fade(self):
        flat = lambda la, lo: np.zeros(np.shape(la))      # noqa: E731
        c = _strip([(0, 0, 0), (100, 0, 0)], slen=100.0, fends=(1, 0))
        P, T, UV, mats, M, F = roadmesh.build(FRAME, [c], flat, (0.0, 0.0, 0.0), clip=(-50, -50, 50, 50))
        self.assertTrue(np.allclose(F[np.abs(P[:, 0] - 50) < 1e-6, 1], 0.5), "solid at the tile's edge")
        self.assertLess(float(F[P[:, 0] < 0.5, 1].max()), 0.05, "the open start fades")
        c = _strip([(0, 0, 0), (100, 0, 0)], slen=100.0, fends=(0, 0))
        P, T, UV, mats, M, F = roadmesh.build(FRAME, [c], flat, (0.0, 0.0, 0.0), clip=(-50, -50, 150, 50))
        inner = (UV[:, 0] > 0.4) & (UV[:, 0] < 0.6)
        self.assertTrue(np.allclose(F[inner, 1], 0.5), "joined ends: no fade along")

    def test_plazas_merge_keeps_the_fade(self):
        import plazas
        flat = lambda la, lo: np.zeros(np.shape(la))      # noqa: E731
        road = roadmesh.build(FRAME, [_strip([(0, 0, 0), (60, 0, 0)])], flat, (0.0, 0.0, 0.0))
        pm = (np.zeros((3, 3)), np.array([[0, 1, 2]]), np.zeros((3, 2)), ["m_gm_concrete_plain"], np.array([0]))
        out = plazas.merge(road, pm)
        self.assertEqual(len(out), 6)
        self.assertEqual(len(out[5]), len(out[0]))
        self.assertTrue(np.allclose(out[5][-3:], 0.5))
        self.assertEqual(len(plazas.merge(pm, pm)), 5)
