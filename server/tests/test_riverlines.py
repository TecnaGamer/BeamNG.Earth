"""riverlines: river / stream centrelines chained in flow order, resampled, their surface from the channel's
DEM never rising downstream, cut into pieces on a lattice with stable keys, left out where tiles are water."""
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import geodesy  # noqa: E402
import riverlines  # noqa: E402

LAT, LON = 40.0, -77.0
M_LON = 1.0 / (111320.0 * math.cos(math.radians(LAT)))


class Lines:
    """mapgeom.Features-like: water lines (kind 2)."""

    def __init__(self, rows):          # (id, subtype, class, [(lon, lat), ...])
        self.ids = np.array([r[0] for r in rows])
        self.kind = np.full(len(rows), 2, np.uint8)
        self.attrs = {"subtype": np.array([r[1] for r in rows]), "class": np.array([r[2] for r in rows]),
                      "is_intermittent": np.zeros(len(rows), bool)}
        self.rows = rows

    def __len__(self):
        return len(self.rows)

    def parts(self, i):
        return [[np.asarray(self.rows[i][3], np.float64)]]


def east(m):
    return (LON + m * M_LON, LAT)


class SurfaceTest(unittest.TestCase):
    class Frame:
        def enu_to_geodetic(self, x, y, z):
            return y, x, z

        def geodetic_to_enu(self, lat, lon, z):
            return lon, lat, z

    def test_bank_probe_order_and_carved_clearance(self):
        p = np.array([[0., 0.], [20., 0.], [40., 0.]])
        calls = []

        def outline(lat, lon):
            calls.append(float(lat[0]))
            return (lat < 6.) & (lat > -2.)

        def level(lat, lon):
            np.testing.assert_allclose(lat, 2.)
            return np.array([np.nan, 8., np.nan])

        rv = riverlines._nodes(self.Frame(), ("c",), "river", p, lambda a, b: np.zeros_like(a),
                               lambda a, b: np.full_like(a, 10.), outline, level, lambda q: np.full(len(q), 3.))
        self.assertEqual(calls, [0., 2., -2.])
        np.testing.assert_allclose(rv["centre"][:, 1], 2.)
        np.testing.assert_array_equal(rv["z"], [10.25, 8.05, 10.25])
        np.testing.assert_array_equal(rv["width"], [4.] * 3)


class ChainTest(unittest.TestCase):
    def test_continuing_ways_chained_in_order(self):
        a = ("a", "stream", np.array([east(0), east(100)]))
        b = ("b", "stream", np.array([east(100), east(250)]))
        c = ("c", "stream", np.array([east(250), east(400)]))
        out = riverlines.chains([c, a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][0], ("a", "b", "c"))
        self.assertEqual(len(out[0][2]), 4)

    def test_confluence_not_chained_through(self):
        a = ("a", "stream", np.array([east(0), east(100)]))
        b = ("b", "stream", np.array([(LON, LAT + 0.001), east(100)]))
        c = ("c", "stream", np.array([east(100), east(200)]))
        self.assertEqual(sorted(ids for ids, _, _ in riverlines.chains([a, b, c])), [("a",), ("b",), ("c",)])


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.f = geodesy.EnuFrame(LAT, LON)
        self.lines = Lines([("s1", "stream", "stream", [east(-1500), east(-200)]),
                            ("s2", "stream", "stream", [east(-200), east(1500)]),
                            ("d1", "canal", "ditch", [(LON, LAT + 0.002), east(300)])])

    def plan(self, wet=lambda la, lo: np.zeros(np.shape(la))):
        # the channel falls 1 m per 100 m eastwards, with a 2 m bump the surface must not follow up
        def dem(la, lo):
            x = (np.asarray(lo) - LON) / M_LON
            return 50.0 - x / 100.0 + np.where(np.abs(x - 500) < 15, 2.0, 0.0)
        return riverlines.plan(self.f, 0.0, 0.0, lambda k: self.lines, wet, dem)

    def test_pieces_downstream_never_rising(self):
        rv = self.plan()
        self.assertTrue(rv)
        self.assertTrue(all(r.kind == "stream" and r.flow == riverlines.FLOW_MS["stream"] for r in rv), "no ditch")
        nodes = sorted((n for r in rv for n in r.nodes), key=lambda n: n[0])
        z = np.array([n[2] for n in nodes])
        self.assertTrue(np.all(np.diff(z) <= 1e-6), "never rises downstream (the bump is not followed)")
        for r in rv:
            xs = [n[0] for n in r.nodes]
            self.assertTrue(all(b > a for a, b in zip(xs, xs[1:])), "flow order")
            self.assertAlmostEqual(r.nodes[0][3], riverlines.WIDTH_M["stream"] * riverlines.WIDTH_PAD
                                   + riverlines.WIDTH_PAD_M)
        self.assertEqual(sorted(r.key for r in rv), sorted(r.key for r in self.plan()), "stable keys")

    def test_left_out_where_tiles_are_water_but_reaching_in(self):
        wet = lambda la, lo: ((np.asarray(lo) - LON) / M_LON > 0).astype(float)    # noqa: E731
        rv = self.plan(wet)
        self.assertTrue(rv)
        xs = [n[0] for r in rv for n in r.nodes]
        self.assertTrue(all(v <= riverlines.SPACING_M["stream"] + 1e-6 for v in xs), "stops at the lake")
        self.assertGreater(max(xs), 0.0, "one node into it: no gap at the mouth")

    def test_confluence_narrow_ends_in_wide(self):
        f = geodesy.EnuFrame(LAT, LON)
        lines = Lines([("big", "river", "river", [(LON - 0.004, LAT + 0.003), (LON + 0.004, LAT + 0.003)]),
                       ("trib", "stream", "stream", [(LON, LAT - 0.004), (LON, LAT + 0.003)])])
        outline = lambda la, lo: np.abs((np.asarray(la) - (LAT + 0.003)) * 111320.0) < 40.0   # noqa: E731
        rv = riverlines.plan(f, 0.0, 0.0, lambda k: lines, lambda la, lo: np.zeros(np.shape(la)),
                             lambda la, lo: np.full(np.shape(la), 20.0), outline)
        big_y = 0.003 * 111320.0
        trib = [n for r in rv if r.kind == "stream" for n in r.nodes]
        self.assertTrue(trib)
        inside = [n for n in trib if abs(n[1] - big_y) < 40.0]
        self.assertLessEqual(len(inside), 1, "the stream stops at the river (one node into it)")

    def test_chains_kept_between_plans_give_the_pieces_planned_afresh(self):
        # plan's memo: a chain's nodes are measured once and give, wherever the player is and whatever roads are at
        # hand, the pieces a plan measuring every chain gives; a chain measured while water was not at hand is not kept
        f = geodesy.EnuFrame(LAT, LON)
        lines = Lines([("big", "river", "river", [(LON - 0.03, LAT + 0.003), (LON + 0.03, LAT + 0.003)]),
                       ("trib", "stream", "stream", [(LON, LAT - 0.004), (LON, LAT + 0.003)]),
                       ("far", "stream", "stream", [(LON + 0.05, LAT - 0.004), (LON + 0.05, LAT + 0.003)])])
        outline = lambda la, lo: np.abs((np.asarray(la) - (LAT + 0.003)) * 111320.0) < 40.0   # noqa: E731
        wet = lambda la, lo: np.zeros(np.shape(la))                                           # noqa: E731
        probes = []

        def dem(la, lo):
            probes.append(np.size(la))
            return 20.0 - np.asarray(lo) * 50.0
        road = riverlines.RoadClearance([(-900.0, 345.0, 900.0, 345.0, 4.0)])
        memo, n = {}, [0]
        for k, (x, y, rc) in enumerate([(0.0, 0.0, None), (500.0, 100.0, None), (500.0, 100.0, road),
                                        (3000.0, 0.0, road), (0.0, 0.0, None)]):
            plain = riverlines.plan(f, x, y, lambda key: lines, wet, dem, outline, road_clear=rc)
            before = sum(probes)
            got = riverlines.plan(f, x, y, lambda key: lines, wet, dem, outline, road_clear=rc, memo=memo,
                                  settled=lambda: n[0])
            self.assertEqual(got, plain, (x, y))
            self.assertTrue(plain)
            if k in (1, 2):         # (the chains measured before: no probe again, the road's clearance all the same)
                self.assertEqual(sum(probes), before)
        self.assertNotEqual(riverlines.plan(f, 500.0, 100.0, lambda key: lines, wet, dem, outline, road_clear=road),
                            riverlines.plan(f, 500.0, 100.0, lambda key: lines, wet, dem, outline))

        def unsettled(la, lo):      # (water not at hand yet: asked for, the count moves on)
            n[0] += 1
            return np.zeros(np.shape(la))
        memo = {}
        riverlines.plan(f, 0.0, 0.0, lambda key: lines, unsettled, dem, outline, memo=memo, settled=lambda: n[0])
        self.assertEqual(memo, {})

    def test_tributary_wide_at_its_mouth_never_outranks_the_river(self):
        """GitHub #323: a 30 m river whose last nodes measured 780 m (probed along the river it joins) left that
        river's nodes out under itself; ranked by the median width, the main river keeps its water there."""
        n = 40
        main = {"kind": "river", "ids": ("main",), "centre": np.stack([np.arange(n) * 20.0, np.zeros(n)], -1),
                "width": np.full(n, 150.0), "into": np.zeros(n, bool)}
        trib = {"kind": "river", "ids": ("trib",), "centre": np.stack([np.full(n, 400.0), 800.0 - np.arange(n) * 20.0], -1),
                "width": np.r_[np.full(n - 3, 30.0), [780.0, 780.0, 780.0]], "into": np.zeros(n, bool)}
        riverlines._confluences([main, trib])
        self.assertFalse(main["into"].any(), "the main river keeps every node")
        self.assertTrue(trib["into"][-3:].all(), "the tributary ends where it enters the main river")


class WidthsTest(unittest.TestCase):
    def reference(self, frame, kind, pts, outline_at):
        """_widths' banks with every sample out to 1 km looked at at once."""
        t = np.gradient(pts, axis=0)
        t /= np.maximum(riverlines.dnp.hypot(t[:, 0], t[:, 1]), 1e-9)[:, None]
        nrm = np.stack([-t[:, 1], t[:, 0]], -1)
        steps = np.arange(riverlines.WIDTH_STEP_M / 2, riverlines.WIDTH_MAX_M / 2, riverlines.WIDTH_STEP_M)
        here = outline_at(*riverlines._lalo(frame, pts))
        side = []
        for sgn in (1.0, -1.0):
            q = pts[:, None, :] + sgn * nrm[:, None, :] * steps[None, :, None]
            inside = outline_at(*riverlines._lalo(frame, q.reshape(-1, 2))).reshape(len(pts), -1)
            s = steps[np.where(inside.all(axis=1), len(steps) - 1, np.argmin(inside, axis=1))]
            side.append(np.where(here, s, 0.0))
        measured = side[0] + side[1]
        w = np.where(here & (measured > 0), np.maximum(measured, riverlines.WIDTH_M[kind] / 2), riverlines.WIDTH_M[kind])
        centre = pts + nrm * riverlines._smooth(np.where(here, (side[0] - side[1]) / 2, 0.0))[:, None]
        return np.clip(riverlines._smooth(w), 1.0, riverlines.WIDTH_MAX_M), centre

    def test_looked_for_outward(self):
        f = geodesy.EnuFrame(LAT, LON)
        x = np.arange(-1500.0, 1500.0, 20.0)
        pts = np.stack([x, 60.0 * np.sin(x / 200.0)], -1)
        # (narrow, 30 m to 800 m wide, wider than looked at, no water at all)
        for wide in (lambda e: 6.0, lambda e: 15.0 + 400.0 * (e > 0) * np.abs(np.sin(e / 300.0)), lambda e: 1e6,
                     lambda e: -1.0):
            def outline(la, lo):
                e, n, _ = f.geodetic_to_enu(la, lo, np.zeros(len(la)))
                return np.abs(n - 60.0 * np.sin(np.asarray(e) / 200.0)) <= wide(np.asarray(e))
            got, want = riverlines._widths(f, "river", pts, outline), self.reference(f, "river", pts, outline)
            for g, r in zip(got, want):
                self.assertEqual(np.asarray(g).tobytes(), np.asarray(r).tobytes())


class ClearanceGridTest(unittest.TestCase):
    def test_segments_and_squares(self):
        rng = np.random.default_rng(5)
        f = geodesy.EnuFrame(LAT, LON)
        rows = [(str(i), "road", c, [(LON + a * M_LON, LAT + b / 111320.0) for a, b in
                                     np.cumsum(rng.normal(0, 90, (int(rng.integers(1, 9)), 2)), axis=0)])
                for i, c in enumerate(rng.choice(["motorway", "service", "footway", "residential"], 60))]
        feats = [Lines(rows[:35]), None, Lines(rows[35:])]
        segs = []
        with mock.patch("roads.ground_parts", lambda f_, i: [np.asarray(f_.rows[i][3], np.float64)]):
            rc = riverlines.RoadClearance.from_features(f, feats)
        for _, _, c, ll in rows:
            hw, ll = riverlines.ROAD_HALF_M.get(c), np.asarray(ll)
            if hw is None or len(ll) < 2:
                continue
            e, n, _ = f.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
            segs += [(e[k], n[k], e[k + 1], n[k + 1], hw) for k in range(len(ll) - 1)]
        self.assertGreater(len(segs), 100)
        self.assertEqual(rc.segs.tobytes(), np.array(segs, np.float64).tobytes())
        grid, g = {}, riverlines.CLEAR_GRID_M
        for k, (x0, y0, x1, y1, hw) in enumerate(segs):
            for gx in range(math.floor((min(x0, x1) - hw) / g), math.floor((max(x0, x1) + hw) / g) + 1):
                for gy in range(math.floor((min(y0, y1) - hw) / g), math.floor((max(y0, y1) + hw) / g) + 1):
                    grid.setdefault((gx, gy), []).append(k)
        self.assertEqual(rc.grid, grid)
        self.assertEqual(riverlines.RoadClearance.from_features(f, [None]).grid, {})


if __name__ == "__main__":
    unittest.main()


class RoadClearanceTest(unittest.TestCase):
    """Rivers keep off the roads beside them (Lauterbrunnen valley, 2026-10-15: the AI drove into a river
    drawn over the valley road)."""

    def test_distance_to_road_edges(self):
        rc = riverlines.RoadClearance([(0.0, 0.0, 100.0, 0.0, 4.0)])        # a road along x, 8 m wide
        d = rc(np.array([[50.0, 10.0], [50.0, 3.0], [500.0, 0.0]]))
        self.assertAlmostEqual(d[0], 6.0)
        self.assertEqual(d[1], 0.0)
        self.assertTrue(np.isinf(d[2]), "no road within the search radius")

    def test_every_square_a_segment_touches_lists_it(self):
        """The grid is made for all segments at once: each square lists, in order, the segments whose box with the
        road's half width reaches into it (as the loop per segment and square listed them)."""
        rng = np.random.default_rng(3)
        a = rng.uniform(-900.0, 900.0, (300, 2))
        b = a + rng.uniform(-260.0, 260.0, (300, 2))
        segs = np.column_stack([a, b, rng.choice([2.5, 4.0, 7.0], 300)])
        segs[0] = (-64.0, 0.0, 64.0, 128.0, 4.0)                    # (ends on the grid's lines)
        want, g = {}, riverlines.CLEAR_GRID_M
        for k, (x0, y0, x1, y1, hw) in enumerate(segs):
            for gx in range(math.floor((min(x0, x1) - hw) / g), math.floor((max(x0, x1) + hw) / g) + 1):
                for gy in range(math.floor((min(y0, y1) - hw) / g), math.floor((max(y0, y1) + hw) / g) + 1):
                    want.setdefault((gx, gy), []).append(k)
        self.assertEqual(riverlines.RoadClearance(segs).grid, want)
        self.assertEqual(riverlines.RoadClearance([]).grid, {})

    def test_width_capped_beside_a_road(self):
        """A river along y = 0 with a road along y = 10: its width stops short of the road; without the road
        it keeps its width by class."""
        frame = geodesy.EnuFrame(46.6, 7.9, 0.0)
        pts = np.stack([np.arange(0.0, 200.0, 20.0), np.zeros(10)], -1)
        water = lambda la, lo: np.zeros(np.shape(la))              # noqa: E731
        dem = lambda la, lo: np.full(np.shape(la), 600.0)          # noqa: E731
        free = riverlines._nodes(frame, ("w",), "river", pts, water, dem, None)
        rc = riverlines.RoadClearance([(-50.0, 10.0, 250.0, 10.0, 3.0)])
        kept = riverlines._nodes(frame, ("w",), "river", pts, water, dem, None, road_clear=rc)
        self.assertGreater(free["width"].min(), 14.0)
        self.assertLessEqual(kept["width"].max(), 2 * (7.0 - riverlines.ROAD_MARGIN_M) + 1e-6)


class UndergroundTest(unittest.TestCase):
    """Rivers piped underground (OSM tunnel=* / location=underground, in Overture's source tags) are neither drawn nor
    carved: Novosibirsk's Kamenka under its streets was a strip of water along a dual carriageway (2026-10-25)."""

    @staticmethod
    def lines(tags):
        f = Lines([("s1", "stream", "stream", [east(-1500), east(-200)]),
                   ("s2", "stream", "stream", [east(-200), east(1500)])])
        f.attrs["tags"] = np.array(tags, object)
        return f

    def test_tags(self):
        f = self.lines(['{"waterway":"river","tunnel":"yes"}', '{"waterway":"stream","tunnel":"culvert"}'])
        self.assertTrue(riverlines.underground(f, 0) and riverlines.underground(f, 1))
        f = self.lines(['{"waterway":"river","location":"underground"}', '{"waterway":"river","tunnel":"no"}'])
        self.assertTrue(riverlines.underground(f, 0))
        self.assertFalse(riverlines.underground(f, 1), "tunnel=no: open")
        f = self.lines(['{"waterway":"river","layer":"-1"}', None])
        self.assertFalse(riverlines.underground(f, 0), "a layer alone (under a bridge) is open water")
        self.assertFalse(riverlines.underground(f, 1), "no tags")
        self.assertFalse(riverlines.underground(Lines([("a", "river", "river", [east(0), east(10)])]), 0),
                         "no tags column")
        f = self.lines(['{not json "tunnel"', ''])
        self.assertFalse(riverlines.underground(f, 0) or riverlines.underground(f, 1))

    def test_piped_part_not_drawn(self):
        f = geodesy.EnuFrame(LAT, LON)

        def dem(la, lo):
            return 50.0 - (np.asarray(lo) - LON) / M_LON / 100.0

        def plan(lines):
            return riverlines.plan(f, 0.0, 0.0, lambda k: lines, lambda la, lo: np.zeros(np.shape(la)), dem)

        both = plan(self.lines(['{"waterway":"stream"}', '{"waterway":"stream"}']))
        piped = plan(self.lines(['{"waterway":"stream"}', '{"waterway":"stream","tunnel":"culvert"}']))
        xs = lambda rv: [x for r in rv for x, _, _, _, _ in r.nodes]      # noqa: E731
        self.assertGreater(max(xs(both)), 1000.0, "open: drawn on to its end")
        self.assertTrue(piped, "the open part is still drawn")
        self.assertLess(max(xs(piped)), -150.0, "the piped part (from -200 m on) is not")
