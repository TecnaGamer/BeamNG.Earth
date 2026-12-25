"""The searches that measure only what is near give what measuring everything gave (exact, never close to): buildings and
rails, ground and corrected bridge decks, roads under a deck, loops, tunnels, gores, signs, pavement fades."""
import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import buildings  # noqa: E402
import countrybounds  # noqa: E402
import fast  # noqa: E402
import franceroads  # noqa: E402
import grading  # noqa: E402
import islands  # noqa: E402
import mapgeom  # noqa: E402
import markings  # noqa: E402
import railways  # noqa: E402
import roadmesh  # noqa: E402
import roads  # noqa: E402
import speedsigns  # noqa: E402


def every_segment(ring, rails_xy, step=1.0):
    """on_rail_bed as it was: every outline sample against every segment."""
    pts = [ring.mean(0)[None]]
    for a, b in zip(ring, np.roll(ring, -1, axis=0)):
        n = max(1, int(np.ceil(float(np.sqrt(((b - a) ** 2).sum())) / step)))
        pts.append(a + (b - a) * (np.arange(n) / n)[:, None])
    allp = np.vstack(pts)
    for ln in rails_xy:
        a, d = ln[:-1], ln[1:] - ln[:-1]
        t = np.clip(((allp[:, None] - a[None]) * d[None]).sum(2) / np.maximum((d * d).sum(1), 1e-12)[None], 0.0, 1.0)
        q = a[None] + t[:, :, None] * d[None]
        if float(np.sqrt(((q - allp[:, None]) ** 2).sum(2)).min()) <= buildings.RAIL_BED_CLEAR_M:
            return True
    return False


class NearOnly(unittest.TestCase):
    def test_buildings_against_the_rails(self):
        r = np.random.default_rng(3)
        rails = [np.cumsum(np.vstack([r.uniform(0, 600, 2), r.uniform(-25, 25, (int(n), 2))]), 0)
                 for n in r.integers(1, 40, 12)] + [np.array([[5.0, 5.0], [5.0, 5.0]])]
        table = buildings.RailSegments(rails)
        hits = 0
        for _ in range(600):
            c, (w, h), t = r.uniform(-50, 650, 2), r.uniform(1, 30, 2), r.uniform(0, np.pi)
            rot = np.array([[np.cos(t), np.sin(t)], [-np.sin(t), np.cos(t)]])
            ring = np.array([[-w, -h], [w, -h], [w, h], [-w, h]]) @ rot + c
            want = every_segment(ring, rails)
            self.assertEqual(buildings.on_rail_bed(ring, table), want)
            self.assertEqual(buildings.on_rail_bed(ring, rails), want)
            hits += want
        self.assertTrue(50 < hits < 550, hits)
        self.assertFalse(buildings.on_rail_bed(ring, []))

    def test_at_the_very_distance(self):
        rail = [np.array([[0.0, 0.0], [100.0, 0.0]])]
        c = buildings.RAIL_BED_CLEAR_M
        for d, on in ((c - 1e-9, True), (c, True), (c + 1e-6, False), (c + 0.02, False)):
            ring = np.array([[10.0, d], [20.0, d], [20.0, d + 5], [10.0, d + 5]])
            self.assertEqual(buildings.on_rail_bed(ring, rail), on, d)

    def test_boxes_holding_a_point(self):
        r = np.random.default_rng(3)
        for n in (1, 40, 64, 65, 900):
            lo = r.uniform(0, 1000, (200, 2))
            boxes = np.concatenate([lo, lo + r.uniform(0, 60, (200, 2))], axis=1)
            e, m = r.uniform(0, 1000, (2, n))
            want = [bool(((e >= b[0] - 9.0) & (e <= b[2] + 9.0) & (m >= b[1] - 9.0) & (m <= b[3] + 9.0)).any())
                    for b in boxes]
            self.assertEqual(grading._boxes_hold(boxes, e, m, 9.0).tolist(), want, n)

    def test_the_reach_of_a_deck_corrected_in_part(self):
        """A long deck with a weight at a few stations changes no ground past _deck_reach, bends and repeated points or
        not, and most of its box is past it."""
        r = np.random.default_rng(1)
        some = past = 0
        for t in range(600):
            k, turn = int(r.integers(2, 25)), (0.05, 0.6, 1.0, 2.5)[t % 4]
            h, step = np.cumsum(r.uniform(-turn, turn, k)) + r.uniform(0, 6), r.uniform(1, 40, k)
            step[r.random(k) < 0.02] = 0.0
            line = np.ascontiguousarray(np.cumsum(np.c_[step * np.cos(h), step * np.sin(h)], 0) + r.uniform(-9e3, 9e3, 2))
            m, a = int(r.integers(1, 14)), int(r.integers(0, 14))
            rows = np.zeros((m, 6))
            rows[:, 0] = np.linspace(0, np.hypot(*np.diff(line, axis=0).T).sum(), m)
            rows[:, 1:3] = 1.0
            rows[:, 3:5] = r.uniform(5, 30, (m, 2))
            rows[a:a + 3, 5] = r.uniform(0.1, 1)
            p = r.uniform(line.min(0) - 45, line.max(0) + 45, (400, 2))
            e, n, z = p[:, 0].copy(), p[:, 1].copy(), np.full(400, 50.0)
            got = fast.deck_ground_apply(e, n, z, np.array([0, k], np.int64), line, np.array([5.0]),
                                         np.array([0, m], np.int64), rows, grading.DECK_GROUND_BLEND_M,
                                         grading.DECK_GROUND_END_M)
            b = grading._deck_reach(line, 5.0, rows)
            far = (e < b[0]) | (e > b[2]) | (n < b[1]) | (n > b[3])
            past += int(far.sum())
            if got is not None:
                some += int((got != z).sum())
                self.assertTrue((got == z)[far].all(), t)
        self.assertTrue(some > 5000 and past > 20000, (some, past))

    def test_ground_against_the_decks(self):
        r = np.random.default_rng(5)
        act = []
        for n in r.integers(2, 12, 40):
            line = np.cumsum(np.vstack([r.uniform(0, 2000, 2), r.uniform(-30, 30, (int(n), 2))]), 0)
            m = int(r.integers(1, 9))
            rows = np.column_stack([np.sort(r.uniform(0, 200, m)), r.uniform(0, 4, (m, 2)), r.uniform(5, 40, (m, 2)),
                                    r.uniform(0, 1, m)])
            act.append((line, float(r.uniform(2, 9)), rows))
        off, xy, half = fast._lines_flat([(p[0], p[1]) for p in act])
        soff = np.r_[0, np.cumsum([len(p[2]) for p in act])].astype(np.int64)
        pack = grading._DeckPack((None, off, xy, half, soff, np.ascontiguousarray(np.concatenate([p[2] for p in act]))))
        ends = (grading.DECK_GROUND_BLEND_M, grading.DECK_GROUND_END_M)
        changed = passed = 0
        for i, k in enumerate([1] * 900 + [5, 40, 400, 3000]):
            c = r.uniform(-200, 2200, 2) if i % 3 == 0 else xy[r.integers(len(xy))] + r.uniform(-15, 15, 2)
            e, n = c[0] + r.uniform(-1, 1, k) * k, c[1] + r.uniform(-1, 1, k) * k
            base = r.uniform(0, 12, k)
            whole = fast.deck_ground_apply(e, n, base, *pack[1:], *ends)
            parts = grading._decks_reaching(pack, e, n)
            got = None if parts is None else fast.deck_ground_apply(e, n, base, *parts, *ends)
            passed += parts is None
            if whole is None:
                self.assertIsNone(got)
            else:
                changed += 1
                self.assertEqual(whole.tobytes(), got.tobytes())
        self.assertTrue(changed > 20 and passed > 20, (changed, passed))
        self.assertIs(grading._decks_reaching(pack, np.array([np.nan]), np.array([0.0]))[0], off)


class NearOnlyRandom(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(7)

    def walk(self, k, step, at):
        return np.cumsum(self.rng.uniform(-step, step, (k, 2)), 0) + self.rng.uniform(-at, at, 2)

    def test_crossed_by_any_is_each_near_edge_asked(self):
        some = 0
        for _ in range(300):
            t = np.sort(self.rng.uniform(0, 2 * np.pi, 9))
            poly = np.c_[np.cos(t), np.sin(t)] * self.rng.uniform(5, 40) + self.rng.uniform(-60, 60, 2)
            edges = [(str(k), None, np.pad(self.walk(int(self.rng.integers(2, 7)), 25, 90), ((0, 0), (0, 1))), 0, 1, 1.0)
                     for k in range(8)]
            members = set(self.rng.integers(0, 8, 2).tolist())
            boxes = islands._edge_boxes(edges)
            want = any(islands._crosses(poly, edges[j][2]) for j in islands._near_edges(boxes, poly) if j not in members)
            some += want
            self.assertEqual(islands._crossed_by_any(boxes, edges, poly, members, []), want)
        self.assertTrue(20 < some < 280, some)

    def test_over_tunnels_is_each_tunnel_asked(self):
        some = 0
        for keep in (0.0, 8.0):
            for _ in range(40):
                e, n = self.rng.uniform(-200, 200, (2, 3000))
                e[5], n[9] = np.nan, np.inf
                zones = [(self.walk(int(self.rng.integers(1, 12)), 60, 500), float(self.rng.uniform(3, 15)))
                         for _k in range(9)]
                want = np.zeros(len(e), bool)
                for xy, hw in zones:
                    if len(xy) < 2:
                        continue
                    seg = np.hypot(*np.diff(xy, axis=0).T)
                    s = np.r_[0.0, np.cumsum(seg)]
                    for j in range(len(seg)):
                        a, ab = xy[j], xy[j + 1] - xy[j]
                        with np.errstate(invalid="ignore"):
                            t = ((e - a[0]) * ab[0] + (n - a[1]) * ab[1]) / seg[j] ** 2
                            d = np.abs((e - a[0]) * ab[1] - (n - a[1]) * ab[0]) / seg[j]
                            at = s[j] + t * seg[j]
                            want |= (t > 0) & (t < 1) & (at > keep) & (at < s[-1] - keep) & (d <= hw)
                one = np.zeros(len(e), bool)
                for xy, hw in zones:
                    fast._ef.over_tunnel(one, e, n, np.ascontiguousarray(xy), hw, keep)
                got = grading._over_lines(e, n, zones, keep)
                got = np.zeros(len(e), bool) if got is None else got
                np.testing.assert_array_equal(got, want)
                np.testing.assert_array_equal(one, want)
                some += int(want.sum())
        self.assertGreater(some, 1000)

    def test_a_gore_is_found_where_the_ramp_lies_on_the_motorway(self):
        main = roads.Spec(11.0, "paved", True, "motorway", True, 3.5, 1)
        ramp = roads.Spec(5.0, "paved", True, "motorway", True, 3.5, 1)._replace(link=True)
        x = np.arange(0.0, 401.0, 20.0)
        road = np.c_[x, np.zeros(len(x)), np.zeros(len(x))]
        off = np.c_[x[5:], -((x[5:] - 100.0) / 300.0) ** 1.2 * 40.0, np.zeros(len(x) - 5)]
        far = road + np.r_[5000.0, 5000.0, 0.0]
        rows = [("m", main, road, 0.0), ("r", ramp, off, 0.0)]
        got = markings.gores(rows)
        self.assertTrue(got)
        more = markings.gores([("f", main, far, 0.0)] + rows)
        self.assertEqual(len(got), len(more))
        for a, b in zip(got, more):
            np.testing.assert_array_equal(a[2], b[2])
        self.assertEqual(markings.gores([("f", main, far, 0.0), rows[1]]), [])

    def test_rail_segments_with_long_ones(self):
        rails = [self.walk(8, 30, 800) for _ in range(60)] + [np.array([[-900.0, y], [900.0, y + 40]]) for y in (0, 300)]
        table = buildings.RailSegments(rails)
        for _ in range(200):
            ring = self.walk(5, 12, 800)
            a, b = table.near(ring, 6.0)
            lo, hi = ring.min(0) - 6.0, ring.max(0) + 6.0
            want = {(*p, *q) for ln in rails for p, q in zip(ln[:-1], ln[1:])
                    if (np.maximum(p, q) >= lo).all() and (np.minimum(p, q) <= hi).all()}
            self.assertEqual({(*p, *q) for p, q in zip(a, b)}, want)

    def test_frontage_weights_read_at_once(self):
        for _ in range(20):
            val = (np.kron(self.rng.uniform(0, 1.6, (8, 8)), np.ones((12, 12))).clip(0, 1)).astype(np.float32)
            mask = np.array([-3.0, -3.0]), val
            tris = self.rng.uniform(-2, 18, (200, 1, 2)) + self.rng.uniform(-3, 3, (200, 3, 2))
            tris[3, 1] = tris[3, 0]
            tris[4] = tris[4, :1] + self.rng.uniform(0, 0.2, (3, 2))
            fan, kept = np.array([[0, 1, 2]]), 0
            for p, w in zip(tris, roadmesh._frontage_edges(tris, mask)):
                want = roadmesh._frontage_mesh(p, fan, mask)
                kept += w is None
                self.assertEqual(w is None, want[0] is p)
                if w is not None:
                    got = roadmesh._frontage_mesh(p, fan, mask, w)
                    np.testing.assert_array_equal(got[0], want[0])
                    np.testing.assert_array_equal(got[1], want[1])
            self.assertTrue(0 < kept < 200)

    def test_bridge_lifts_hands_over_only_the_near_roads(self):
        """bridge_lifts and _under_trusted with every line handed to the kernel give the same answers."""
        def all_of(boxes, lo, hi):
            return np.ones(len(boxes), bool)
        some = 0
        for k in range(60):
            x = np.linspace(0.0, float(self.rng.uniform(60, 400)), 9)
            deck = np.c_[x, 12.0 * np.sin(x / 70.0)]
            chain = [deck, np.c_[x + x[-1], 12.0 * np.sin((x + x[-1]) / 70.0)]]
            # (whole metres in every third round: shared ends, boxes that just touch)
            cast = np.round if k % 3 == 0 else (lambda v: v)
            ground = [cast(self.walk(int(self.rng.integers(2, 7)), 60, 300)) for _ in range(40)]
            rails = [cast(self.walk(4, 90, 300)) for _ in range(6)]
            classes = [("residential", "motorway", "service")[j % 3] for j in range(len(ground))]

            def z_at(p):
                p = np.asarray(p, np.float64).reshape(-1, 2)
                return 0.01 * p[:, 0] + 2.0 * np.sin(p[:, 1] / 40.0)

            def lifts():
                got = grading.bridge_lifts(deck, chain, ground, z_at, chain, rails, half=5.0, classes=classes)
                under = grading._Planner._under_trusted(ground, 5.0, z_at)
                pts = np.concatenate([g[:2] for g in ground])
                got2 = grading.bridge_lifts(deck, chain, ground, z_at, chain, rails, under_z=under, classes=classes)
                return [(tuple(e), float(v)) for e, v in got + got2], under(pts).tobytes()
            got = lifts()
            with mock.patch.object(grading, "_boxes_meet", all_of):
                self.assertEqual(got, lifts())
            some += len(got[0])
        self.assertGreater(some, 60)

    def test_the_ground_under_a_deck_at_each_crossing(self):
        """ground_under_deck, the deck's segments made once, against deck_capped of the plain deck at each crossing."""
        capped = 0
        for _ in range(60):
            deck = self.walk(int(self.rng.integers(2, 9)), 60, 200)
            roads_ = [self.walk(int(self.rng.integers(2, 6)), 90, 200) for _k in range(12)]
            cr = [(c[2], ln) for ln in roads_ for c in roads._crossings([deck], [ln])]

            def z_at(p):
                return 6.0 * np.sin(p[:, 0] / 9.0) + 0.02 * p[:, 1]
            got, real = grading.ground_under_deck(deck, 5.0, cr, z_at), grading.deck_capped
            with mock.patch.object(grading, "deck_capped", lambda p, z, decks: real(p, z, list(decks))):
                want = grading.ground_under_deck(deck, 5.0, cr, z_at)
            self.assertEqual(got.tobytes(), want.tobytes())
            capped += sum(float(z) != float(z_at(c[None])[0]) for (c, _ln), z in zip(cr, got))
        self.assertGreater(capped, 60)

    def test_a_deck_end_s_neighbours_by_their_boxes(self):
        some = 0
        for k in range(400):
            deck = np.c_[np.linspace(0, 200, 11), np.zeros(11)]
            others = [self.walk(3, 40, 230) for _ in range(4)]
            if k % 4 == 0:          # (a deck exactly DECK_GROUND_JOINT_M from the point past the end)
                j = grading.DECK_GROUND_JOINT_M
                others.append(np.array([[200.0 + j + 2.0, j], [260.0, j]]))
            elif k % 4 == 1:        # (... and one about that far)
                at = np.array([200.0 + grading.DECK_GROUND_JOINT_M + 2.0, 0.0])
                others.append(at + self.rng.uniform(-1.4, 1.4, 2) * grading.DECK_GROUND_JOINT_M + [[0.0, 0.0], [50.0, 9.0]])
            s = np.linspace(0, 200, 9)
            want = grading.deck_ground_abut_taper(deck, s, others)
            got = grading.deck_ground_abut_taper(deck, s, others, boxes=grading._line_boxes(others))
            self.assertEqual(got.tobytes(), want.tobytes())
            some += float(want[-1]) == 1.0
        self.assertTrue(20 < some < 380, some)

    def test_a_cell_s_decks_near_a_point(self):
        for _ in range(50):
            decks = [self.walk(int(self.rng.integers(1, 7)), 60, 400) for _ in range(30)] + [np.zeros((0, 2))]
            cell = {"bridges": decks}
            for _k in range(20):
                xy = self.rng.uniform(-400, 400, 2)
                got = grading._reaching(cell, xy, 60.0)
                want = [b for b in decks if len(b) and float(np.sqrt(((b - xy) ** 2).sum(1)).min()) <= 60.0]
                near = [b for b in got if float(np.sqrt(((b - xy) ** 2).sum(1)).min()) <= 60.0]
                self.assertEqual([id(b) for b in near], [id(b) for b in want])

    def test_roads_crossing_the_tracks_asked_at_once(self):
        some = 0
        for _ in range(60):
            rails = [np.cumsum(np.r_[self.rng.uniform(-90, 90, (1, 2)), np.tile(self.rng.uniform(-4, 4, 2), (30, 1))], 0)
                     for _k in range(3)]
            cr = [(self.walk(int(self.rng.integers(1, 6)), 40, 120), float(self.rng.uniform(2, 6))) for _k in range(25)]
            want = [k for k, (ln, _h) in enumerate(cr) if len(ln) >= 2 and (
                roads._crossings(rails, [ln]) or railways.street_along(rails, cr)[k] is not None)]
            got = railways.true_crossers(rails, cr)
            self.assertEqual([id(ln) for ln, _h in got], [id(cr[k][0]) for k in want])
            some += len(want)
        self.assertGreater(some, 60)

    def test_sign_roads_by_their_boxes(self):
        box, m = (-100.0, -50.0, 120.0, 80.0), 30.0
        for _ in range(60):
            lines = [self.walk(int(self.rng.integers(1, 8)), 40, 260) for _k in range(20)]
            lines += [np.array([[150.0, 0.0], [170.0, 0.0]]), np.array([[150.0 + 1e-9, 0.0], [170.0, 0.0]]),
                      np.array([[0.0, -80.0], [0.0, -90.0]]), np.array([[np.nan, 0.0], [1.0, 1.0]])]
            want = [not (p[:, 0].max() < box[0] - m or p[:, 0].min() > box[2] + m or p[:, 1].max() < box[1] - m or
                         p[:, 1].min() > box[3] + m) for p in lines]
            self.assertEqual(speedsigns.near(lines, box, m), want)
        self.assertEqual(speedsigns.near([], box, m), [])

    def test_roads_outside_france_are_not_looked_into(self):
        rng, rings = self.rng, []
        for k in range(200):
            at = rng.uniform((-8, 40), (12, 53)) if k % 2 else rng.uniform((1, 45), (4, 48))
            rings.append(at + np.cumsum(rng.uniform(-0.01, 0.01, (int(rng.integers(1, 6)), 2)), 0))
        off, one = np.r_[0, np.cumsum([len(r) for r in rings])], np.arange(len(rings) + 1)
        f = mapgeom.Features("roads", np.arange(len(rings)).astype(str), np.full(len(rings), mapgeom.LINE), one, one, off,
                             np.concatenate(rings))
        maybe = franceroads._maybe_french(f)
        borders = types.SimpleNamespace(at=lambda la, lo: "FR" if 0 < lo < 7 and 43 < la < 49 else "DE")
        with mock.patch.object(countrybounds, "bundled", lambda: borders):
            french = [franceroads.french_feature(f, i) for i in range(len(rings))]
        self.assertTrue(all(m for m, fr in zip(maybe, french) if fr))
        self.assertTrue(20 < sum(french) < sum(maybe) < 200, (sum(french), sum(maybe)))


if __name__ == "__main__":
    unittest.main()
