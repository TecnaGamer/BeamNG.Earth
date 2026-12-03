#!/usr/bin/env python3
"""Synthetic region-edge compare (tq259 r259c): a square line's pins at a region edge, round 694's rule (each region run
of the line its own member, voted by its own stations only: ce76e7022) against roadgen's (a0c0d7c66 on: one member per
line, every station voting, the other region's stations missing knots), through the native field
(earthfast.profile_pin_field, the arguments grading._Planner._pin_field passes), at points of the evaluated region
beside the line and beside a neighbour line dug 5 m all along (Codex r259c's case: -4.985 vs -1.612 m).

Random lines, by category:
  in      one crossing, a yes-vote (a dig) on the evaluated region's run: expected bit-identical
  across  one crossing, the yes-votes only on the other region's run: the line is now a member here (its zero change
          holds its own ground against the neighbour's dig taper): expected to change
  none    one crossing, no yes-vote: no member either way: expected bit-identical
  twice   two crossings (the evaluated region, the other, the evaluated again): one member, not one per run
Reports per category the cases, identical, changed and the largest |change| (m). Pure synthetic: the real-corpus
compare (wide corpus region-edge squares, BNE_ROADSYS=heights, dev vs branch) is separate.

  python3 tools/roadsys_region_edge.py [--n 400] [--seed 259]
"""
import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

NK = 81             # stations, 2.5 m apart (square.rs PIN_STEP_M)
STEP = 2.5
NEIGH_Y = 15.0      # m: the neighbour line dug 5 m all along


def _field(pins, pxy):
    """The change at pxy (ENU) of pins [(x (n,), y (n,), dz, h, half, w, share, taper)] (MISSING_MARK knots)."""
    import fast
    import grading
    import roadshape
    if not pins:
        return np.zeros(len(pxy))
    qxy, qoff = [], [0]
    for p in pins:
        qxy.append(np.stack([p[0], p[1]], axis=1))
        qoff.append(qoff[-1] + len(p[0]))
    cat = lambda c: np.ascontiguousarray(np.concatenate([np.asarray(p[c], np.float64) for p in pins]))
    cfg = [grading.PIN_TAPER_M, *grading.PIN_GATE_M] + ([0.0] if roadshape.ROBUST_PROFILE else [])
    return np.asarray(fast._ef.profile_pin_field(
        np.ascontiguousarray(pxy, np.float64), np.full(len(pxy), 7.0), np.ascontiguousarray(np.concatenate(qxy)), qoff,
        cat(2), cat(3), cat(5), cat(6), [float(p[4]) for p in pins],
        cfg, qtaper=cat(7)), np.float64)


def _pack(x, y, hand, low, w, z, keep):
    """roadsys.pins_near's packing of a line's knots (today 7 m), knots outside keep missing."""
    import roadsys
    n = len(x)
    t = np.full(n, 7.0)
    share = np.ones(n)
    with np.errstate(invalid="ignore"):
        dz = (1.0 - hand) * low * np.minimum(z - t, 0.0)
    xx, yy = np.where(keep, x, roadsys.MISSING_MARK), np.where(keep, y, roadsys.MISSING_MARK)
    ok, (pdz, pt, pw, psh) = roadsys.knots(keep & roadsys.finite(xx, yy, t, z, hand, low, w, share, dz), (dz, 4), (t, 4),
                                           (w, None), (share, None))
    tp = np.where(ok, roadsys.dig_taper(pdz), roadsys.MISSING_MARK)
    return (xx, yy, pdz, pt, 4.0, pw, psh, tp)


def case(rng, cat):
    """(old field, new field) at the evaluated region's points for one random line of category cat."""
    import roadsys
    x = STEP * np.arange(NK)
    y = np.zeros(NK)
    if cat == "twice":
        c1, c2 = sorted(rng.choice(np.arange(8, NK - 8), 2, replace=False))
        if c2 - c1 < 4:
            c2 = min(NK - 4, c1 + 4)
        own = (np.arange(NK) < c1) | (np.arange(NK) >= c2)
    else:
        c = int(rng.integers(12, NK - 12))
        own = np.arange(NK) < c                     # (the evaluated region: stations before the crossing)
    hand = np.ones(NK)
    low = np.zeros(NK)
    z = np.full(NK, 7.0)
    if cat != "none":
        pool = np.flatnonzero(own if cat == "in" else ~own) if cat in ("in", "across") else np.arange(NK)
        a = int(rng.choice(pool))
        b = min(NK, a + int(rng.integers(2, 12)))
        if cat in ("in", "across"):                 # (the dig wholly on its side)
            b = a + 1
            while b < NK and (own[b] if cat == "in" else not own[b]) and b - a < 12:
                b += 1
        hand[a:b], low[a:b], z[a:b] = 0.0, 1.0, 2.0
    w = np.ones(NK)
    neigh = _pack(x, np.full(NK, NEIGH_Y), np.zeros(NK), np.ones(NK), np.ones(NK), np.full(NK, 2.0), np.ones(NK, bool))
    # (round 694: each run of the evaluated region's stations its own member, voted by its own stations)
    old = [neigh]
    idx = np.flatnonzero(own)
    for run in np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1):
        if len(run) < 2 or not roadsys.could_dig(hand[run], low[run], w[run]).any():
            continue
        sl = slice(int(run[0]), int(run[-1]) + 1)
        old.append(_pack(x[sl], y[sl], hand[sl], low[sl], w[sl], z[sl], np.ones(len(run), bool)))
    # (roadgen: one member, every station voting, the other region's stations missing knots)
    new = [neigh]
    if roadsys.could_dig(hand, low, w).any():
        new.append(_pack(x, y, hand, low, w, z, own))
    ex = x[own]
    pts = np.array([(float(rng.choice(ex)) + float(rng.uniform(-1.0, 1.0)), float(rng.uniform(0.5, NEIGH_Y - 0.5)))
                    for _ in range(6)])
    return _field(old, pts), _field(new, pts)


def compare(n=400, seed=259):
    rng = np.random.default_rng(seed)
    out = {}
    for cat in ("in", "across", "none", "twice"):
        same = changed = 0
        worst = 0.0
        for _ in range(n):
            a, b = case(rng, cat)
            if a.tobytes() == b.tobytes():
                same += 1
            else:
                changed += 1
                worst = max(worst, float(np.max(np.abs(a - b))))
        out[cat] = {"cases": n, "identical": same, "changed": changed, "max_abs_m": round(worst, 4)}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--n", type=int, default=400)
    ap.add_argument("--seed", type=int, default=259)
    a = ap.parse_args()
    print(json.dumps(compare(a.n, a.seed), indent=1))


if __name__ == "__main__":
    main()
