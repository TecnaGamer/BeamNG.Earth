"""bridgetypes: a bridge's structure from a tagged outline, the NBI or the size rule; the truss beside its decks."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridgetypes as bt  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import roadmesh  # noqa: E402

LAT, LON = 45.0, 10.0
FRAME = geodesy.EnuFrame(LAT, LON)


def deck(x0=-150.0, x1=150.0, z=30.0, y=0.0, w=10.0):
    xs = np.arange(x0, x1 + 1e-6, 4.0)
    return (np.c_[xs, np.full(len(xs), y)], np.full(len(xs), z), w)


def db_with(*rows):
    """An inventory of rows (east m, north m, type, span) in FRAME."""
    e = np.array([r[0] for r in rows], np.float64)
    n = np.array([r[1] for r in rows], np.float64)
    la, lo, _ = FRAME.enu_to_geodetic(e, n, np.zeros(len(e)))
    o = np.argsort(la)
    return {"lat": np.asarray(la, np.float32)[o], "lon": np.asarray(lo, np.float32)[o],
            "type": np.array([r[2] for r in rows], np.uint8)[o], "span": np.array([r[3] for r in rows], np.float32)[o],
            "length": np.full(len(rows), 300.0, np.float32), "width": np.full(len(rows), 20.0, np.float32),
            "nav": np.array([r[4] if len(r) > 4 else 0.0 for r in rows], np.float32)[o]}


class Outline:
    """Infrastructure Features: one bridge outline (lon/lat ring) with tags."""
    def __init__(self, box, tags):
        x0, y0, x1, y1 = box
        e = np.array([x0, x1, x1, x0, x0], np.float64)
        n = np.array([y0, y0, y1, y1, y0], np.float64)
        la, lo, _ = FRAME.enu_to_geodetic(e, n, np.zeros(5))
        self.ring = np.c_[lo, la]
        self.kind = np.array([3], np.uint8)
        self.attrs = {"tags": np.array([json.dumps(tags)], object), "subtype": np.array(["bridge"], object)}

    def __len__(self):
        return 1

    def parts(self, i):
        return [[self.ring]]


class StructureTest(unittest.TestCase):
    def tearDown(self):
        bt._db = None

    def test_nbi_record_on_the_bridge(self):
        bt._db = db_with((20.0, 5.0, bt.NBI_THROUGH_TRUSS, 180.0))
        info = bt.chain_structure(FRAME, [deck()])
        self.assertEqual((info["type"], info["src"]), (bt.NBI_THROUGH_TRUSS, "nbi"))

    def test_inventory_without_a_record_is_plain(self):
        bt._db = db_with((5000.0, 0.0, bt.NBI_THROUGH_TRUSS, 180.0))      # 5 km off: covered, not this bridge
        self.assertIsNone(bt.chain_structure(FRAME, [deck()], lambda xy: np.ones(len(xy), bool)))

    def test_size_rule_outside_the_inventory(self):
        bt._db = db_with((90000.0, 0.0, bt.NBI_THROUGH_TRUSS, 180.0))
        wet = lambda xy: np.abs(xy[:, 0]) < 200                          # 400 m of water
        self.assertEqual(bt.chain_structure(FRAME, [deck(-300.0, 300.0)], wet)["src"], "size")
        self.assertIsNone(bt.chain_structure(FRAME, [deck(-300.0, 300.0)], lambda xy: np.abs(xy[:, 0]) < 100))

    def test_size_rule_not_on_a_network(self):
        """A city's elevated network is one long chain (Tokyo's: 76 km): no truss for its runs over water."""
        bt._db = db_with((90000.0, 0.0, bt.NBI_THROUGH_TRUSS, 180.0))
        wet = lambda xy: np.abs(xy[:, 0]) < 200
        self.assertEqual(bt.chain_structures(FRAME, [deck(-5000.0, 5000.0)], wet), [])

    def test_wikidata_corrects_the_tag(self):
        """OSM calls Tokyo's Rainbow Bridge cable-stayed; Wikidata, a suspension bridge with a 570 m span."""
        bt._db = db_with((90000.0, 0.0, 1, 0.0))
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0, 5000.0]), np.array([0.0, 0.0]), np.zeros(2))
        bt._wd = {"lat": np.asarray(la, np.float32), "lon": np.asarray(lo, np.float32),
                  "type": np.array([bt.NBI_SUSPENSION, bt.PLAIN], np.uint8),
                  "span": np.array([570.0, 0.0], np.float32), "length": np.array([800.0, 0.0], np.float32)}
        try:
            o = Outline((-160, -10, 160, 10), {"bridge:structure": "cable-stayed"})
            got = bt.chain_structures(FRAME, [deck()], None, [o])
            self.assertEqual([(g["type"], g["span"]) for g in got], [(bt.NBI_SUSPENSION, 570.0)])
            # a Wikidata girder bridge: a plain deck, and no size rule there
            wet = lambda xy: np.abs(xy[:, 0] - 5000.0) < 200
            self.assertEqual(bt.chain_structures(FRAME, [deck(4700.0, 5300.0)], wet), [])
        finally:
            bt._wd = None

    def test_wikidata_of_another_kind_does_not_replace_the_tag(self):
        """GitHub #65: Wikidata's Port Mann Bridge kept the 1964 tied arch (366 m span) over the 2012 cable-stayed
        bridge the map tags: the map's kind stands, without Wikidata's span."""
        bt._db = db_with((90000.0, 0.0, 1, 0.0))
        la, lo, _ = FRAME.enu_to_geodetic(np.array([0.0]), np.array([0.0]), np.zeros(1))
        bt._wd = {"lat": np.asarray(la, np.float32), "lon": np.asarray(lo, np.float32),
                  "type": np.array([bt.NBI_THROUGH_ARCH], np.uint8),
                  "span": np.array([366.0], np.float32), "length": np.array([2093.0], np.float32)}
        try:
            o = Outline((-160, -10, 160, 10), {"bridge:structure": "cable-stayed"})
            got = bt.chain_structures(FRAME, [deck()], None, [o])
            self.assertEqual([(g["type"], g["span"]) for g in got], [(bt.NBI_STAYED, 0.0)])
        finally:
            bt._wd = None

    def test_members_keep_clear_of_the_lanes(self):
        """GitHub #65: a stay reaching across the other carriageway down to car height is dropped; one over the
        deck's edge or high over it stays."""
        P = [(np.c_[np.arange(0.0, 101.0, 4.0), np.zeros(26)], np.full(26, 30.0), 12.0)]
        low = (np.array([50.0, 20.0, 80.0]), np.array([50.0, -2.0, 32.0]), 0.25, 0.25)     # into the lanes at 2 m
        high = (np.array([10.0, 20.0, 80.0]), np.array([10.0, -20.0, 80.0]), 0.25, 0.25)
        edge = (np.array([90.0, 20.0, 80.0]), np.array([90.0, 6.0, 30.0]), 0.25, 0.25)    # anchored at the edge
        kept = bt._clear_of_decks([low, high, edge], P)
        self.assertEqual([b[0][0] for b in kept], [10.0, 90.0])

    def test_each_tagged_outline_its_own_site(self):
        bt._db = db_with((90000.0, 0.0, 1, 0.0))
        a = Outline((-1900, -10, -1500, 10), {"bridge:structure": "suspension", "colour": "orange"})
        b = Outline((1500, -10, 1900, 10), {"bridge:structure": "truss"})
        got = bt.chain_structures(FRAME, [deck(-2000.0, 2000.0)], None, [a, b])
        self.assertEqual(sorted(g["type"] for g in got), sorted([bt.NBI_SUSPENSION, bt.NBI_THROUGH_TRUSS]))
        self.assertEqual({g["type"]: g["paint"] for g in got}[bt.NBI_SUSPENSION], "orange")
        beams, _ = bt.structure_members([deck(-2000.0, 2000.0)], [g for g in got if g["type"] == bt.NBI_SUSPENSION][0],
                                        lambda xy: np.zeros(len(xy)))
        xs = np.array([p[0] for bm in beams for p in bm[:2]])
        self.assertTrue(len(xs) and xs.max() < -1000.0, "the suspension span on its own outline")

    def test_osm_tag_first(self):
        bt._db = db_with((20.0, 5.0, bt.NBI_THROUGH_TRUSS, 180.0))
        beam = Outline((-160, -10, 160, 10), {"man_made": "bridge", "bridge:structure": "beam"})
        self.assertIsNone(bt.chain_structure(FRAME, [deck()], None, [beam]))
        bt._db = db_with((90000.0, 0.0, 1, 0.0))
        truss = Outline((-160, -10, 160, 10), {"man_made": "bridge", "bridge:structure": "truss"})
        self.assertEqual(bt.chain_structure(FRAME, [deck()], None, [truss])["type"], bt.NBI_THROUGH_TRUSS)


class NavTest(unittest.TestCase):
    def tearDown(self):
        bt._db = None

    def test_nav_clearance_of_the_bridge(self):
        bt._db = db_with((20.0, 5.0, 2, 60.0, 41.1), (3000.0, 0.0, 2, 60.0, 9.0))
        self.assertAlmostEqual(bt.nav_clearance(FRAME, [deck()[0]]), 41.1, places=3)
        self.assertEqual(bt.nav_clearance(FRAME, [deck(y=500.0)[0]]), 0.0)

    def test_girder_record_is_not_a_truss(self):
        bt._db = db_with((20.0, 5.0, 2, 60.0, 41.1))
        info = bt.chain_structure(FRAME, [deck()])
        self.assertEqual(bt.truss_members([deck()], info, lambda xy: np.zeros(len(xy))), [])


class TrussTest(unittest.TestCase):
    def test_through_truss_beside_the_decks(self):
        info = {"type": bt.NBI_THROUGH_TRUSS, "span": 180.0}
        parts = [deck(y=0.0, w=10.0), deck(y=12.0, w=8.0)]            # two carriageways side by side
        beams = bt.truss_members(parts, info, lambda xy: np.zeros(len(xy)))
        self.assertGreater(len(beams), 40)
        ends = np.array([p for b in beams for p in b[:2]])
        upright = [b for b in beams if abs(b[0][0] - b[1][0]) < 1e-6 and abs(b[0][1] - b[1][1]) < 1e-6]
        ys = np.array([b[0][1] for b in upright])
        self.assertTrue(((ys < -5.0 - roadmesh.PARAPET_W) | (ys > 16.0 + roadmesh.PARAPET_W)).all(),
                        "posts outside both decks, none between them")
        self.assertGreaterEqual(ends[:, 2].max(), 30.0 + bt.HEADROOM_M - 1e-6)

    def test_plain_or_low_deck_no_truss(self):
        self.assertEqual(bt.truss_members([deck()], None, lambda xy: np.zeros(len(xy))), [])
        info = {"type": bt.NBI_THROUGH_TRUSS, "span": 180.0}
        self.assertEqual(bt.truss_members([deck(z=3.0)], info, lambda xy: np.zeros(len(xy))), [])

    def test_big_truss_over_the_water_only(self):
        info = {"type": bt.NBI_THROUGH_TRUSS, "span": 100.0}
        long = deck(-600.0, 600.0)
        beams = bt.truss_members([long], info, lambda xy: np.zeros(len(xy)), lambda xy: np.abs(xy[:, 0]) < 100)
        xs = np.array([p[0] for b in beams for p in b[:2]])
        self.assertLessEqual(np.abs(xs).max(), 100.0 + 100.0 + bt.PANEL_M)

    def test_anchor_piers_off_the_roads(self):
        info = {"type": bt.NBI_THROUGH_TRUSS, "span": 100.0}
        long = deck(-600.0, 600.0)
        wet = lambda xy: np.abs(xy[:, 0]) < 100
        beams, piers = bt.truss_members([long], info, lambda xy: np.zeros(len(xy)), wet, with_piers=True)
        self.assertEqual(len(piers), 2)
        x_end = piers[0][0]
        road = [np.array([[x_end, -50.0], [x_end, 50.0]])]          # a street under that end
        _, moved = bt.truss_members([long], info, lambda xy: np.zeros(len(xy)), wet, with_piers=True,
                                    road_lines=road)
        self.assertTrue(all(abs(p[0] - x_end) > bt.ROAD_GAP_M for p in moved))

    @unittest.skipUnless(hasattr(fast._ef, "deck_truss_depths"), "a kernel without deck_truss_depths")
    def test_deck_truss_over_a_motorway(self):
        # GitHub #1744: a truss an eighth of its span deep hung into the lanes of the motorway under it
        info = {"type": bt.NBI_DECK_TRUSS, "span": 100.0}
        flat = lambda xy: np.zeros(len(xy))                         # noqa: E731
        road = [(np.array([[7.0, -80.0], [7.0, 80.0]]), 10.0)]      # (its line and half its width)

        def low(beams, inside):
            z = [p[2] for b in beams for p in b[:2] if inside(abs(p[0] - 7.0))]
            return min(z) if z else None

        part = [deck(z=17.0)]
        plain = bt.truss_members(part, info, flat)
        self.assertLess(low(plain, lambda d: d < 10.0), bt.HEADROOM_M, "the case: into the lanes")
        beams = bt.truss_members(part, info, flat, road_lines=road)
        self.assertGreaterEqual(low(beams, lambda d: d < 10.0), bt.HEADROOM_M - 1e-6)
        self.assertAlmostEqual(low(beams, lambda d: d > 60.0), low(plain, lambda d: d > 60.0), msg="its full depth away")
        # no room for one over the road: none there, the rest stays
        part = [deck(z=17.0)]
        high = [(np.array([[7.0, -80.0], [7.0, 80.0]]), 10.0)]
        bank = lambda xy: np.where(np.abs(np.asarray(xy)[:, 0] - 7.0) < 12.0, 10.0, 0.0)     # noqa: E731
        beams = bt.truss_members(part, info, bank, road_lines=high)
        self.assertIsNone(low(beams, lambda d: d < 10.0))
        self.assertGreater(len(beams), 10)
        # a lower deck of the same chain counts too
        under = (np.array([[7.0, -80.0], [7.0, 80.0]]), np.array([4.0, 4.0]), 12.0)
        beams = bt.truss_members([deck(z=17.0), under], info, flat)
        self.assertGreaterEqual(low(beams, lambda d: d < 6.0), 4.0 + bt.HEADROOM_M - 1e-6)

    def test_mesh(self):
        info = {"type": bt.NBI_THROUGH_TRUSS, "span": 180.0}
        beams = bt.truss_members([deck()], info, lambda xy: np.zeros(len(xy)))
        P, T, UV, mats, M = roadmesh.deck([], (0.0, 0.0, 0.0), beams=beams)
        self.assertIn(roadmesh.TRUSS_STEEL, mats)
        self.assertEqual(len(T), 8 * len(beams))
        self.assertEqual(len(P), 8 * len(beams))


class SpanTest(unittest.TestCase):
    wet = staticmethod(lambda xy: np.abs(xy[:, 0]) < 200)                # 400 m of water under the middle
    flat = staticmethod(lambda xy: np.zeros(len(xy)))

    def test_through_arch_over_the_water(self):
        beams, _ = bt.structure_members([deck(-400.0, 400.0, z=40.0)], {"type": bt.ARCH_ANY, "span": 0.0,
                                                                         "src": "osm"}, self.flat, self.wet)
        z = np.array([p[2] for b in beams for p in b[:2]])
        self.assertGreater(z.max(), 40.0 + bt.THROUGH_TOP * 400 - 5)   # the crown over the deck
        x = np.array([p[0] for b in beams for p in b[:2]])
        self.assertLess(np.abs(x).max(), 0.6 * bt.ARCH_SPAN_SHARE * 400 + 5)

    def test_deck_arch_under_a_high_deck(self):
        beams, _ = bt.structure_members([deck(-400.0, 400.0, z=200.0)], {"type": bt.ARCH_ANY, "span": 0.0,
                                                                          "src": "osm"}, self.flat, self.wet)
        z = np.array([p[2] for b in beams for p in b[:2]])
        self.assertLess(z.max(), 200.0)

    def test_suspension_and_stayed_towers(self):
        for kind, share in ((bt.NBI_SUSPENSION, bt.SUSP_TOWER), (bt.NBI_STAYED, bt.STAYED_TOWER)):
            beams, _ = bt.structure_members([deck(-600.0, 600.0, z=50.0)], {"type": kind, "span": 0.0, "src": "osm"},
                                            self.flat, self.wet)
            self.assertGreater(len(beams), 20)
            z = np.array([p[2] for b in beams for p in b[:2]])
            L = bt.SPAN_SHARE * 400
            self.assertAlmostEqual(z.max(), 50.0 + share * L, delta=0.05 * share * L + 1.0)

    def test_plain_draws_nothing(self):
        self.assertEqual(bt.structure_members([deck()], None, self.flat, self.wet), ([], []))
        self.assertEqual(bt.structure_members([deck()], {"type": bt.PLAIN, "span": 50.0, "src": "nbi"}, self.flat,
                                              self.wet), ([], []))


class SparseTwinTest(unittest.TestCase):
    def test_tower_spans_a_sparse_twin_carriageway(self):
        # a suspension span's ways can run a kilometre between nodes: the twin is beside it at the tower, though its
        # nearest node is 500 m off (a leg stood in its lanes on 25 de Abril and the Bay Bridge)
        import numpy as np
        import bridgetypes as bt
        a = (np.array([[0.0, 0.0], [1000.0, 0.0]]), np.array([60.0, 60.0]), 12.0)
        b = (np.array([[0.0, 20.0], [1000.0, 20.0]]), np.array([60.0, 60.0]), 12.0)
        P, arcs, tans = bt._prep([a, b])
        _, _, _, lo, hi, _, _ = bt._station(P, tans, 0, 500.0, arcs)
        self.assertTrue(lo < -6.0 and hi > 26.0, (lo, hi))


class OwnRecordTest(unittest.TestCase):
    """A record belongs to a tagged bridge only near its outline: the Brooklyn Bridge's record, 0.8 km from the
    Manhattan Bridge's outline, was taken for the Manhattan Bridge's (half its 1.9 km length from its centre)."""

    def test_near_sites(self):
        import numpy as np
        outline = [np.array([[0.0, 0.0], [600.0, 0.0], [600.0, 30.0], [0.0, 30.0]])]
        self.assertTrue(bt._near_sites(np.array([300.0, 250.0]), [outline]))
        self.assertFalse(bt._near_sites(np.array([300.0, 800.0]), [outline]))


class MappedTowersTest(unittest.TestCase):
    """A suspension span between the towers the map has: the pair either side of its centre on its part; a tower
    mapped as parts is one tower with its tallest top."""

    def test_span_between_mapped_towers(self):
        xy = np.c_[np.linspace(0.0, 1000.0, 101), np.zeros(101)]
        P = [(xy, np.full(101, 40.0), 20.0)]
        arcs = [np.linspace(0.0, 1000.0, 101)]
        ms, tops = bt.mapped_towers(P, arcs, (0, 500.0, 480.0), [(np.array([230.0, 5.0]), 120.0),
                                                                   (np.array([760.0, -5.0]), 118.0)])
        self.assertEqual(ms[0], 0)
        self.assertAlmostEqual(ms[1], 495.0, delta=10.0)
        self.assertAlmostEqual(ms[2], 530.0, delta=10.0)
        self.assertEqual(tops, [120.0, 118.0])
        same, none = bt.mapped_towers(P, arcs, (0, 500.0, 480.0), [(np.array([230.0, 5.0]), 120.0)])
        self.assertEqual((same, none), ((0, 500.0, 480.0), None), "one tower only: as before")


def seg_dist(q, xy):
    a, b = xy[:-1], xy[1:]
    ab = b - a
    u = np.clip(((q - a) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
    return float(np.hypot(*(a + ab * u[:, None] - q).T).min())


class SkippedWorkTest(unittest.TestCase):
    """What lies away from a deck's supports is left out unread: the answers are those of everything read."""

    def lines(self, rng, n):
        out = []
        for _ in range(n):
            k = int(rng.integers(2, 40))
            at = rng.uniform(-400.0, 400.0, 2)
            out.append(at + np.cumsum(rng.normal(0.0, 30.0, (k, 2)), axis=0))
        return out

    def test_clear_of_roads(self):
        rng = np.random.default_rng(4)
        seen = set()
        for _ in range(300):
            lines = [(ln, float(rng.uniform(2.0, 12.0))) if rng.random() < 0.5 else ln
                     for ln in self.lines(rng, int(rng.integers(0, 4)))]
            foot = rng.uniform(-300.0, 300.0, 2) + rng.uniform(-6.0, 6.0, (6, 2))
            want = all(min(seg_dist(q, ln[0] if isinstance(ln, tuple) else ln) for q in foot)
                       >= 25.0 + (ln[1] if isinstance(ln, tuple) else 0.0) for ln in lines)
            self.assertEqual(bt._clear_of_roads(foot, lines, 25.0), want)
            seen.add(want)
        self.assertEqual(seen, {True, False})

    def test_clear_of_roads_at_the_gap(self):
        foot = np.array([[0.0, 0.0], [4.0, 0.0]])
        for x, clear in ((14.0 - 1e-6, False), (14.0 + 1e-6, True)):
            road = np.array([[x, -500.0], [x, 500.0]])
            self.assertIs(bt._clear_of_roads(foot, [road], 10.0), clear)
            self.assertIs(bt._clear_of_roads(foot, [(road, 3.0)], 7.0), clear)

    def test_near_box(self):
        # (a piece that only touches the box counts, one a hair past it does not; a point of two pieces once)
        near = fast._ef.lines_near_box
        pts = np.array([[-50.0, 10.0], [0.0, 10.0], [50.0, 90.0], [10.0 + 1e-9, 0.0], [90.0, 0.0]])
        first, line, used = near(pts, [0, 3, 5], (0.0, 0.0), (10.0, 10.0))
        self.assertEqual((first.tolist(), line.tolist(), used.tolist()), ([0, 1], [0, 0], [0, 1, 2]))
        rng = np.random.default_rng(5)
        for _ in range(50):
            lines = self.lines(rng, int(rng.integers(0, 6)))
            pts = np.concatenate(lines) if lines else np.zeros((0, 2))
            off = [0] + np.cumsum([len(ln) for ln in lines]).tolist()
            lo = rng.uniform(-300.0, 200.0, 2)
            hi = lo + 120.0
            want = [(i, k) for k in range(len(lines)) for i in range(off[k], off[k + 1] - 1)
                    if (np.maximum(pts[i], pts[i + 1]) >= lo).all() and (np.minimum(pts[i], pts[i + 1]) <= hi).all()]
            first, line, used = near(pts, off, tuple(lo.tolist()), tuple(hi.tolist()))
            self.assertEqual(list(zip(first.tolist(), line.tolist())), want)
            self.assertEqual(used.tolist(), sorted({j for i, _k in want for j in (i, i + 1)}))

    def test_a_road_just_near_enough_still_bars_a_pier(self):
        # every place a road alongside the deck, across it or past its end can take, a pier's foot by a pier's foot: the
        # sites are those with every road read (what pier_obstacles hands on, against all of the lines' pieces)
        import roads
        ef = fast._ef
        kept, every = ef.pier_obstacles, []

        def all_of(lines, lo, hi, reach):
            every.append(len(kept(lines, lo, hi, reach)[0]))
            return kept(lines, lo, hi, 1e9)

        class Everything:
            pier_obstacles = staticmethod(all_of)

            def __getattr__(self, name):
                return getattr(ef, name)

        xy = np.c_[np.arange(0.0, 200.1, 4.0), np.zeros(51)]
        z = np.full(51, 20.0)

        def flat(q):
            return np.zeros(len(q))

        def sites(line, half):
            return roads.pier_sites(xy, z, 10.0, flat, [line], road_half=[half])

        cases = [np.array([[-500.0, y], [500.0, y]]) for y in np.arange(-40.0, 40.1, 0.5)]
        cases += [np.array([[x, 0.4 * d], [x, 60.0]]) for x in np.arange(-20.0, 220.1, 2.5) for d in (-20, 0, 9, 12, 20)]
        free = roads.pier_sites(xy, z, 10.0, flat)
        barred = 0
        for line in cases:
            got = sites(line, 4.0)
            with mock.patch.object(fast, "_ef", Everything()):
                self.assertEqual(got, sites(line, 4.0), line)
            barred += got != free
        self.assertGreater(barred, 100)
        self.assertGreater(every.count(0), 20)          # (... and far ones are left out)

    def test_a_pier_not_at_its_best_place_asks_its_own_ground(self):
        # the ground under the best places is asked at once: a place on a mound is passed over for the next one, whose
        # own ground it takes
        import roads
        xy = np.c_[np.arange(0.0, 200.1, 4.0), np.zeros(51)]
        z = np.full(51, 20.0)
        first = roads.pier_sites(xy, z, 10.0, lambda q: np.zeros(len(q)))[1]

        def mound(q):
            x = np.asarray(q)[:, 0]
            return np.where(np.abs(x - first[0]) < 1.0, 19.0, x * 0.01)
        sites = roads.pier_sites(xy, z, 10.0, mound)
        self.assertGreaterEqual(min(abs(p[0] - first[0]) for p in sites), 1.0)
        self.assertGreaterEqual(len(sites), 3)
        for p in sites:
            self.assertEqual(p[5], float(mound(np.array([p[:2]]))[0]) - roadmesh.FOOTING_M)

    def test_an_older_module_is_refused(self):
        class Older:
            VERSION = fast._ef.VERSION
        with mock.patch.object(fast, "_ef", Older()):
            with self.assertRaisesRegex(fast.NativeMissing, f"BRIDGE_SUPPORTS_ABI {bt.SUPPORTS_ABI}"):
                bt.supports_api("clear_of_lines")

    def test_a_pier_keeps_off_the_widest_its_cells_measured(self):
        import types

        import roads
        xy = np.c_[np.arange(0.0, 200.1, 4.0), np.zeros(51)]
        part = (types.SimpleNamespace(width=10.0), xy, np.full(51, 20.0), None)
        gk, line = ("a", "g"), np.array([[100.0, -50.0], [100.0, 50.0]])
        halves, got = {"c1": 5.0, "c2": 9.0}, []
        for order in (("c1", "c2"), ("c2", "c1")):
            ground = {("lim", "c1"): [], gk: [line], **{("drawn", c): ({gk: halves[c]}, {}) for c in order}}
            me = types.SimpleNamespace(_ground=lambda q: np.zeros(len(q)), _wet_at=None, _open_tunnels=lambda q: [],
                                       _ghw={gk: 30.0})         # (the last cell this process read: another chain's)
            got.append(roads.BridgeProfiles._precommit(me, "k", part, ground))
        self.assertEqual(got[0], got[1])
        gap = min(abs(p[0] - 100.0) for p in got[0])
        self.assertGreaterEqual(gap, 9.0 + roads.PIER_SIDE_M)
        self.assertLess(gap, 30.0)
        # a lane section drawn 12 m beside the map's line: off the road, not the map's line
        moved = roads.BridgeProfiles._precommit(me, "k", part, {gk: [line], ("drawn", "c1"): (
            {gk: 9.0}, {gk: [line + [12.0, 0.0]]})})
        self.assertGreaterEqual(min(abs(p[0] - 112.0) for p in moved), 9.0 + roads.PIER_SIDE_M)

    def test_a_short_read_never_replaces_the_roads_widths_of_a_whole_one(self):
        """Two threads read one cell: the whole read is kept, the short one, done last, answers its own chain alone."""
        import types

        import mapgeom
        import revisit
        import roads
        line = np.array([[100.0, -50.0], [100.0, 50.0]])
        feats = types.SimpleNamespace(ids=["a"], attrs={}, rules={})
        feats = type("Feats", (), {"__len__": lambda s: 1, **vars(feats)})()
        store = roads.BridgeProfiles(None, None, None)
        store.specs_of, store._cell_limits = (lambda f: [None]), (lambda key: [])
        reads = []

        def cell(key):
            reads.append(key)
            if len(reads) > 1:
                return feats
            store._load("c1", {}, {})       # (the other thread's, whole, while this one waits)
            revisit.fault(here=True)
            return None
        store.cell_fn = cell
        with mock.patch.object(roads, "road_specs", lambda f: [types.SimpleNamespace(width=18.0, cls="motorway")]), \
                mock.patch.object(roads, "ground_parts", lambda f, i: [line]), \
                mock.patch.object(mapgeom, "enu_rings", lambda f, fr, rings: list(rings)):
            grounds = []
            for _ in range(2):
                grounds.append({})
                with revisit.scope() as read:
                    store._load("c1", {}, grounds[-1])
        self.assertEqual(len(reads), 2)
        self.assertTrue(read.complete)
        self.assertEqual(store._roads_under(grounds[0]), [])
        (_ln, half), = store._roads_under(grounds[1])
        self.assertEqual(half, 9.0)

    def test_an_older_module_never_draws_a_bridge_without_piers(self):
        import types

        import roads
        xy = np.c_[np.arange(0.0, 200.1, 4.0), np.zeros(51)]
        part = (types.SimpleNamespace(width=10.0), xy, np.full(51, 20.0), None)
        me = types.SimpleNamespace(_ground=lambda q: np.zeros(len(q)), _wet_at=None)
        self.assertGreater(len(roads.BridgeProfiles._precommit(me, "k", part)), 3)
        ef = fast._ef

        class Older:
            def __getattr__(self, name):
                if name == "BRIDGE_SUPPORTS_ABI":
                    raise AttributeError(name)
                return getattr(ef, name)
        with mock.patch.object(fast, "_ef", Older()), self.assertRaises(fast.NativeMissing):
            roads.BridgeProfiles._precommit(me, "k", part)


class GroundAskedOnceTest(unittest.TestCase):
    def test_a_truss_asks_only_for_the_ground_near_it(self):
        run = [(np.array([x, 5.0]), np.array([x, -5.0]), 10.0, 16.0, 0.0) for x in np.arange(0.0, 101.0, 10.0)]
        road = np.c_[np.full(201, 50.0), np.linspace(-10000.0, 10000.0, 201)]
        asked = []

        def ground(q):
            asked.append(np.asarray(q))
            return np.zeros(len(q))
        bt._room_under(run, 8.0, [], ground, [(road, 4.0)])
        self.assertEqual(len(asked), 1)
        self.assertLess(float(np.abs(asked[0][:, 1]).max()), 200.0)

    def test_the_ground_asked_is_the_ground_used(self):
        # a road under a truss at the end of a long line, on ground of its own: the depth is that of the short road
        run = [(np.array([x, 5.0]), np.array([x, -5.0]), 10.0, 16.0, 0.0) for x in np.arange(0.0, 101.0, 10.0)]

        def ground(q):
            return np.where(np.abs(np.asarray(q)[:, 1]) < 70.0, 4.0, -500.0)
        long = np.array([[50.0, -9000.0], [50.0, -60.0], [50.0, 60.0], [50.0, 9000.0]])
        got = [d for _r, d in bt._room_under(run, 8.0, [], ground, [(long, 4.0)])]
        self.assertEqual(got, [d for _r, d in bt._room_under(run, 8.0, [], ground, [(long[1:3], 4.0)])])
        self.assertLess(min(got), min(d for _r, d in bt._room_under(run, 8.0, [], ground, [])))


if __name__ == "__main__":
    unittest.main()
