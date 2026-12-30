"""server/roads.py's tunnel portals carried clear of the roads over them, in Rust, against the Python they replaced
(portalclear_reference.py), bit for bit: seeded short tubes under one to five roads, racetracks and joined roads
among them. The layer is a stand-in: its specs and parts are given, the clearing is what is compared."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import portalclear_reference as ref  # noqa: E402
import racedig  # noqa: E402
import roads  # noqa: E402
from portcompare import Reached, answer  # noqa: E402

M = np.array([111320.0 * np.cos(np.radians(39.29)), 111320.0])      # m per degree there
AT = np.array([-76.61, 39.29])


class Layer:
    """Feature 0 a tunnel (lines[0]), the others ground roads; ends: other tunnel parts' ends (_tunnel_ends' rows)."""

    def __init__(self, specs, lines, width, ends):
        self.specs, self.lines, self.width, self.ends = specs, lines, width, ends

    def __len__(self):
        return len(self.specs)


def polyline(rng, a, b, n, bow):
    t = np.linspace(0, 1, n)[:, None]
    d = (b - a) / max(np.hypot(*(b - a)), 1e-9)
    return a + t * (b - a) + np.sin(np.pi * t) * bow * np.array([[-d[1], d[0]]])


def layer(rng):
    long = rng.random() < 0.25
    size = rng.uniform(110, 480) if long else rng.uniform(0.5, 98)
    ang = rng.uniform(0, 2 * np.pi)
    u, v = np.array([np.cos(ang), np.sin(ang)]), np.array([-np.sin(ang), np.cos(ang)])
    tube = polyline(rng, -u * size / 2, u * size / 2, int(rng.integers(2, 9)), rng.uniform(-4, 4))
    specs, lines = [None], [tube]
    for _ in range(int(rng.integers(0, 6))):
        end = (tube[0], tube[-1])[int(rng.integers(2))]
        mid = end - np.sign(end @ u) * u * rng.uniform(0.0, 12.0)
        cross = np.cos(rng.uniform(-0.6, 0.6)) * v + rng.uniform(-0.5, 0.5) * u
        road = polyline(rng, mid - cross * rng.uniform(5, 60), mid + cross * rng.uniform(5, 60),
                        int(rng.integers(2, 7)), rng.uniform(-3, 3))
        if rng.random() < 0.15:
            road = np.r_[end[None], road[len(road) // 2:]]          # (joined at the end)
        lines.append(road[::-1] if rng.random() < 0.3 else road)
        specs.append(None if rng.random() < 0.05 else SimpleNamespace(
            cls=str(rng.choice(["motorway", "primary", "secondary", "trunk", "raceway", "residential"])),
            width=float(rng.uniform(5, 16))))
    lines = [AT + p / M for p in lines]
    ends = np.zeros((0, 4))
    if rng.random() < 0.15:                 # (another part of the tunnel goes on from its end)
        ends = np.r_[lines[0][-1], lines[0][-1] + u * (1, -1)[int(rng.integers(2))] * 20 / M][None]
    return Layer(specs, lines, None if rng.random() < 0.04 else float(rng.uniform(4, 14)), ends)


def parts_of(feats, j, want):
    return [feats.lines[j]] if j % 2 or len(feats.lines[j]) < 4 else [feats.lines[j][:3], feats.lines[j][2:]]


class PortalClearPort(unittest.TestCase):
    def setUp(self):
        fakes = {"tunnel_specs": lambda f: [None if f.width is None else SimpleNamespace(width=f.width)] * len(f),
                 "road_specs": lambda f: f.specs, "_parts_by_level": parts_of,
                 "_layer_memo": lambda f, name, make: f.__dict__.setdefault(name, make())}
        patches = [mock.patch.object(m, k, v) for m in (ref, roads) for k, v in fakes.items()]
        patches.append(mock.patch.object(roads, "_tunnel_ends", lambda f: f.ends))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_clear_portals(self):
        moved = kept = 0
        for race in (False, True):
            rng = np.random.default_rng(801 + race)
            with mock.patch.object(racedig, "ON", race), Reached(roads, "_portal_kernel") as names:
                for case in range(300):
                    f = layer(rng)
                    parts = [f.lines[0]] if case % 3 else [f.lines[0], f.lines[0][::-1]]
                    if case % 10 == 0:
                        parts = [np.asfortranarray(p) for p in parts]
                    if case == 5:
                        parts = []
                    want = answer(ref._clear_portals, f, 0, parts)
                    f.__dict__.pop("_portal_roads", None)       # (each makes its own index)
                    self.assertEqual(want, answer(roads._clear_portals, f, 0, parts), (race, case))
                    longer = want != answer(list, parts)
                    moved += longer
                    kept += not longer
            self.assertLessEqual({"portal_bounds", "portal_end", "portal_length"}, names)
        self.assertGreater(moved, 100)
        self.assertGreater(kept, 100)

    def test_portal_roads(self):
        found = 0
        for race in (False, True):
            rng = np.random.default_rng(811)
            with mock.patch.object(racedig, "ON", race):
                for case in range(150):
                    f = layer(rng)
                    want = ref._portal_roads(f)
                    f.__dict__.pop("_portal_roads", None)
                    self.assertEqual(answer(lambda: want), answer(roads._portal_roads, f), (race, case))
                    found += len(want["j"])
        self.assertGreater(found, 300)

    def test_clear_end(self):
        rng = np.random.default_rng(821)
        moved = 0
        for case in range(300):
            f = layer(rng)
            args = (f, 0, f.lines[0], bool(case % 2), float(rng.uniform(2, 9)), case % 5 == 0)
            want = answer(ref._clear_end, *args)
            f.__dict__.pop("_portal_roads", None)
            self.assertEqual(want, answer(roads._clear_end, *args), case)
            moved += want != answer(lambda: f.lines[0])
        self.assertGreater(moved, 50)

    def test_crosses(self):
        rng = np.random.default_rng(831)
        hits = 0
        with Reached(roads, "_portal_kernel") as names:
            for case in range(400):
                a, b = (np.round(rng.uniform(-9, 9, (int(rng.integers(0, 7)), 2)), case % 3) for _ in range(2))
                if case % 11 == 0 and len(a) > 1:
                    b = a[::-1]                     # (the same line reversed: parallel everywhere)
                if case % 37 == 0 and len(b):
                    b[0] = np.nan
                want = answer(ref._crosses, a, b)
                self.assertEqual(want, answer(roads._crosses, a, b), case)
                hits += want == ("bool", True)
        self.assertIn("portal_crosses", names)
        self.assertTrue(80 < hits < 380, hits)


if __name__ == "__main__":
    unittest.main()
