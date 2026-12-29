"""Heights corrected round bridge decks: measuring only the decks near the points gives what measuring all of them gave."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fast  # noqa: E402
import grading  # noqa: E402


class NearDecks(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(7)

    def walk(self, k, step, at):
        return np.cumsum(self.rng.uniform(-step, step, (k, 2)), 0) + self.rng.uniform(-at, at, 2)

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


if __name__ == "__main__":
    unittest.main()
