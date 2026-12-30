"""server/roads.py's bridge deck profiles in Rust (the tie of a branch to its deck, the vertical curve, the path and
branch solvers, the easing) against the Python they replaced (bridgecurve_reference.py), bit for bit, on seeded
chains: forks, loops, parts apart, reversed parts, held and levelled ends, crossings of every kind, NaN ground."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import bridgecurve_reference as ref  # noqa: E402
import roads  # noqa: E402
from portcompare import Reached, answer  # noqa: E402


def road(rng, a, heading, length, n):
    """A polyline from a: its heading (radians) wanders."""
    d = np.full(n - 1, length / (n - 1)) * rng.uniform(0.5, 1.5, n - 1)
    h = heading + np.cumsum(rng.normal(0, 0.04, n - 1))
    return np.r_[a[None], a + np.cumsum(np.c_[d * np.cos(h), d * np.sin(h)], axis=0)]


def ground_of(rng, nan=0.0):
    k, ph, up = rng.uniform(0.004, 0.03, 4), rng.uniform(0, 6, 2), rng.uniform(0.5, 7)
    hole = rng.random() < nan

    def ground(xy):
        xy = np.asarray(xy, np.float64)
        z = up * (np.sin(xy[:, 0] * k[0] + xy[:, 1] * k[1] + ph[0]) + np.cos(xy[:, 1] * k[2] - xy[:, 0] * k[3] + ph[1]))
        if hole:
            z[xy[:, 0] > 60.0] = np.nan
        return z
    return ground


def network(rng, n=None):
    """Bridge parts: a path, with forks, a loop or a part apart at times; some reversed, some with a third column."""
    n = int(rng.integers(1, 7)) if n is None else n
    at, head, lines = np.array([0.0, 0.0]), rng.uniform(0, 6.28), []
    for k in range(n):
        kind = rng.random()
        if lines and kind < 0.35:           # (from a joint already there)
            b = lines[int(rng.integers(len(lines)))]
            at, h = b[-1, :2], head + rng.uniform(-0.6, 0.6)
        elif lines and kind < 0.45:         # (apart)
            at, h = rng.uniform(-300, 300, 2), rng.uniform(0, 6.28)
        else:
            at, h = (lines[-1][-1, :2] if lines else at), head
        lines.append(road(rng, at, h, rng.uniform(4, 40) if rng.random() < 0.2 else rng.uniform(40, 320),
                          int(rng.integers(2, 25))))
    if n > 2 and rng.random() < 0.2:        # (back to a joint: a loop)
        lines[-1] = np.r_[lines[-1], lines[0][:1]]
    lines = [ln[::-1].copy() if rng.random() < 0.3 else ln for ln in lines]
    return [np.c_[ln, np.zeros(len(ln))] if rng.random() < 0.1 else ln for ln in lines]


def length(ln):
    return float(np.hypot(*np.diff(ln[:, :2], axis=0).T).sum())


def crossings_of(rng, lines, ground):
    out, spans = [], []
    for _ in range(int(rng.integers(0, 5))):
        k = int(rng.integers(len(lines)))
        arc, z = float(rng.uniform(0, length(lines[k]))), float(rng.uniform(-6, 9))
        own = (None, roads.RoadClear(4.9), 7.5, 1.0)[int(rng.integers(4))]
        out.append((k, arc, z) if rng.random() < 0.5 else (k, arc, z, own))
    for _ in range(int(rng.integers(0, 2))):
        k = int(rng.integers(len(lines)))
        a, b = (float(v) for v in rng.uniform(0, length(lines[k]), 2))
        spans.append((k, a, b, float(rng.uniform(2, 20))))
    return out, spans


def crest_of(rng, lines):
    if rng.random() < 0.4:
        return None
    return [None if rng.random() < 0.2 else float(rng.choice([900.0, 2500.0, 8000.0])) for _ in lines]


class BridgeCurvePort(unittest.TestCase):
    def speeds(self):
        """DECK_K_SPEED off and on, in both modules."""
        for on in (False, True):
            with mock.patch.object(ref, "DECK_K_SPEED", on), mock.patch.object(roads, "DECK_K_SPEED", on):
                yield on

    def test_tie_beside(self):
        rng = np.random.default_rng(901)
        tied = held = locked = 0
        with Reached(roads, "_bridge_kernel") as names:
            for case in range(400):
                main = road(rng, np.zeros(2), 0.0, rng.uniform(80, 400), int(rng.integers(3, 30)))
                lines, specs = [main], [SimpleNamespace(width=float(rng.uniform(9, 16)), link=False)]
                zs = [6.0 + np.cumsum(rng.normal(0, 0.2, len(main)))]
                for _ in range(int(rng.integers(1, 4))):
                    k = int(rng.integers(len(main)))
                    a = main[k] + rng.uniform(-3, 3, 2) * (rng.random() < 0.6)
                    ln = road(rng, a, rng.uniform(-0.3, 0.3) + (np.pi if rng.random() < 0.3 else 0.0),
                              rng.uniform(15, 220), int(rng.integers(2, 30)))
                    z = zs[0][k] + rng.uniform(-1.8, 1.8) + np.cumsum(rng.normal(0, 0.15, len(ln)))
                    more = road(rng, ln[-1], rng.uniform(0, 6.28), 60.0, 7) if rng.random() < 0.4 else None
                    back = road(rng, a, rng.uniform(2.6, 3.6), 70.0, 8) if rng.random() < 0.4 else None
                    for p, pz in ((ln, z), (more, z[-1] + np.arange(7) * 0.05), (back, z[0] + np.arange(8) * 0.04)):
                        if p is None:
                            continue
                        turn = rng.random() < 0.4
                        lines.append(p[::-1].copy() if turn else p)
                        zs.append(pz[::-1].copy() if turn else pz)
                        specs.append(SimpleNamespace(width=float(rng.uniform(4, 9)), link=bool(rng.random() < 0.7)))
                if case % 40 == 0:
                    lines.append(np.array([[3.0, 1.0]]))
                    zs.append(np.array([2.0]))
                    specs.append(SimpleNamespace(width=6.0))
                if case % 25 == 0:
                    zs[-1][0] = np.nan
                measured = None if case % 3 else [bool(v) for v in rng.random(len(lines)) < 0.4]
                levelled = None if case % 4 else [bool(v) for v in rng.random(len(lines)) < 0.4]
                args = (lines, zs, specs, measured, levelled)
                want = answer(ref._tie_beside, *args)
                self.assertEqual(want, answer(roads._tie_beside, *args), case)
                tied += want != answer(lambda: list(zs))
                held_ends = []

                def follow(pts, z, own, ends, levelled):
                    held_ends.append(bool(ends.any()))
                    return z
                with mock.patch.object(ref, "_follow_held", follow):
                    alone = answer(ref._tie_beside, *args)
                held += alone != want
                locked += levelled is not None and any(held_ends)
            self.assertEqual(answer(ref._tie_beside, [], [], []), answer(roads._tie_beside, [], [], []))
        self.assertIn("bridge_tie", names)
        self.assertGreater(tied, 200)
        self.assertGreater(held, 30)            # (a deck going on from a held end followed it)
        self.assertGreater(locked, 30)

    def test_curve_profile(self):
        chords = curves = 0
        with Reached(roads, "_curve_kernel", "_easing_kernel") as names:
            for on in self.speeds():
                rng = np.random.default_rng(911)
                for case in range(250):
                    n = (1, 2, 3)[case] if case < 3 else int(rng.integers(3, 260))
                    s = np.linspace(0.0, float(rng.uniform(5, 4.0 * n + 6)), n)
                    dip = 0.0 if case % 4 == 1 else rng.uniform(0, 12)       # (some on level ground: the straight line)
                    g = np.cumsum(rng.normal(0, 0.1 if dip else 0.002, n))
                    g -= dip * np.sin(np.pi * s / s[-1] if s[-1] else s)
                    req = g + 0.3
                    if dip and rng.random() < 0.7:
                        m = np.abs(s - rng.uniform(0, s[-1] + 1e-9)) < rng.uniform(3, 25)
                        req[m] = np.maximum(req[m], rng.uniform(0, 14))
                    if case % 30 == 29:
                        (g, req)[case % 2][n // 2] = np.nan
                    cap = None if case % 3 else np.where(rng.random(n) < 0.05, rng.uniform(1, 9), np.inf)
                    g0, gL = (float(v) for v in rng.uniform(-0.06, 0.06, 2) * (1.0 if dip else 0.1))
                    args = (s, g, req, float(g[0]), float(g[-1]), g0, gL, (None, 0.05)[case % 2],
                            (None, 0.0)[case % 5 == 0], 20, cap, (None, 2500.0, 9000.0, np.inf)[case % 4])
                    want = answer(ref.curve_profile, *args)
                    self.assertEqual(want, answer(roads.curve_profile, *args), (on, case))
                    lift = roads.DECK_CLEAR if args[8] is None else args[8]
                    chord = (s, g, req - lift, *args[3:7], 0.08, cap)
                    line = answer(ref._chord, *chord)
                    self.assertEqual(line, answer(roads._chord, *chord), (on, case))
                    chords += line[0] == "array"
                    curves += want[0] == "array" and line[0] == "NoneType"
            none = np.zeros(0)
            self.assertEqual(answer(ref.curve_profile, none, none, none, 0.0, 0.0),
                             answer(roads.curve_profile, none, none, none, 0.0, 0.0))
        self.assertLessEqual({"deck_curve_profile", "deck_chord"}, names)
        self.assertGreater(chords, 20)
        self.assertGreater(curves, 200)

    def test_path_curve(self):
        solved = 0
        with Reached(roads, "_deck_path_kernel", "_curve_kernel", "_easing_kernel") as names:
            for on in self.speeds():
                rng = np.random.default_rng(921)
                for case in range(200):
                    lines, at, head = [], np.zeros(2), rng.uniform(0, 6.28)
                    for _ in range(int(rng.integers(1, 5))):
                        lines.append(road(rng, at, head, rng.uniform(0.2, 260), int(rng.integers(2, 20))))
                        at = lines[-1][-1]
                    order = [(k, bool(rng.random() < 0.4)) for k in range(len(lines))]
                    lines = [ln[::-1].copy() if rev else ln for ln, (_, rev) in zip(lines, order)]
                    ground = ground_of(rng, 0.05)
                    crossings, spans = crossings_of(rng, lines, ground)
                    ends = tuple(None if rng.random() < 0.6 else (float(rng.uniform(2, 9)), float(rng.normal(0, 0.03)))
                                 for _ in range(2))
                    args = (lines, order, ground, crossings, spans, 5.3, 0.3, (None, 0.06)[case % 2],
                            crest_of(rng, lines), ends)
                    want = answer(ref._path_curve, *args)
                    self.assertEqual(want, answer(roads._path_curve, *args), (on, case))
                    solved += want[0] == "tuple"
            short = ([np.array([[0.0, 0.0], [0.4, 0.0]])], [(0, False)], ground_of(rng), (), (), 5.3, 0.3, None)
            self.assertEqual(answer(ref._path_curve, *short), answer(roads._path_curve, *short))
        self.assertIn("deck_path", names)
        self.assertGreater(solved, 300)

    def test_deck_curve(self):
        solved = branched = none = 0
        with Reached(roads, "_branch_kernel", "_deck_path_kernel", "_curve_kernel", "_easing_kernel", "_bridge_kernel",
                     "_overlap_kernel", "_deck_fit_kernel") as names:
            for on in self.speeds():
                rng = np.random.default_rng(931)
                for case in range(200):
                    lines, ground = network(rng), ground_of(rng, 0.03)
                    crossings, spans = crossings_of(rng, lines, ground)
                    ends = [ln[k, :2] for ln in lines for k in (0, -1)]
                    pins = None if case % 3 else [e + rng.uniform(-0.4, 0.4, 2) for e in ends if rng.random() < 0.3]
                    args = (lines, ground, crossings, spans, (None, 6.0)[case % 2], None, None, pins,
                            crest_of(rng, lines), bool(case % 2))
                    want = answer(ref.deck_curve, *args)
                    self.assertEqual(want, answer(roads.deck_curve, *args), (on, case))
                    solved += want[0] == "list"
                    none += want[0] == "NoneType"
                    branched += want[0] == "list" and ref._simple_path(lines) is None
            self.assertEqual(answer(ref.deck_curve, [], ground), answer(roads.deck_curve, [], ground))
        self.assertIn("DeckBranches", names)
        self.assertGreater(solved, 200)
        self.assertGreater(branched, 100)

    def test_deck_heights(self):
        rng = np.random.default_rng(951)
        joints = 0
        with Reached(roads, "_bridge_kernel") as names:
            for case in range(200):
                lines, ground = network(rng), ground_of(rng)
                ends = [ln[k, :2] for ln in lines for k in (0, -1)]
                pins = None if case % 3 else [e + rng.uniform(-0.4, 0.4, 2) for e in ends if rng.random() < 0.3]
                self.assertEqual(answer(ref.deck_heights, lines, ground, pins),
                                 answer(roads.deck_heights, lines, ground, pins), case)
                want = ref._end_dists(lines, ground, pins)
                self.assertEqual(answer(lambda: want), answer(roads._end_dists, lines, ground, pins), case)
                joints += len(want[1]) > 2
            self.assertEqual(answer(ref._end_dists, [], ground), answer(roads._end_dists, [], ground))
        self.assertIn("BridgeChain", names)
        self.assertGreater(joints, 50)

    def test_easing(self):
        rng = np.random.default_rng(941)
        eased = raised = 0
        with Reached(roads, "_easing_kernel") as names:
            for case in range(300):
                lines, ground = network(rng), ground_of(rng, 0.03)
                zs = [ground(ln) + rng.uniform(-1, 6) + np.cumsum(rng.normal(0, 0.3, len(ln))) for ln in lines]
                if case % 20 == 0:
                    zs[0][-1] = np.nan
                args = (lines, zs, ground, (None, 0.8)[case % 2])
                want = answer(ref._ease, *args)
                self.assertEqual(want, answer(roads._ease, *args), case)
                eased += want != answer(lambda: list(zs))
                n = int(rng.integers(0, 60))
                s = np.cumsum(rng.uniform(0, 9, n)) if case % 9 else np.zeros(n)
                s = s - s[0] if n else s
                z = np.cumsum(rng.normal(0, 0.4, n))
                floor = z + rng.normal(-1.0, 1.0, n)
                if n > 4 and case % 30 == 0:
                    floor[2] = np.nan
                want = answer(ref._lift_smooth, s, z, floor)
                self.assertEqual(want, answer(roads._lift_smooth, s, z, floor), case)
                raised += want != answer(lambda: z)
                self.assertEqual(answer(ref._no_sag, s, z), answer(roads._no_sag, s, z), case)
                self.assertEqual(answer(ref._no_sag, s, np.round(z)), answer(roads._no_sag, s, np.round(z)), case)
            self.assertEqual(answer(ref._ease, [], [], ground), answer(roads._ease, [], [], ground))
        self.assertLessEqual({"deck_ease", "deck_lift_smooth", "deck_no_sag"}, names)
        self.assertGreater(eased, 150)
        self.assertGreater(raised, 150)


if __name__ == "__main__":
    unittest.main()
