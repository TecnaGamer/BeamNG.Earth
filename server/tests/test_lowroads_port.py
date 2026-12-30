"""server/seatiles.py's points of the roads under the sea in Rust against the Python they replaced
(lowroads_reference.py), bit for bit, in both frames; low_cells and road_cell against the lines of earthd.py's
low_roads() they took over."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import geodesy  # noqa: E402
import geotiles  # noqa: E402
import lowroads_reference as ref  # noqa: E402
import seatiles  # noqa: E402
from portcompare import Reached, answer, bits  # noqa: E402

LA, LO = 52.37, 4.9


def lines(rng, n):
    """Lon/lat polylines: equal points, one-point and empty ones, some the reversed line before."""
    out = []
    for _ in range(n):
        if out and rng.random() < 0.15:
            out.append(out[-1][::-1])
            continue
        k = int(rng.choice([0, 1, 2, 3, 8, 30]))
        p = [LO, LA] + rng.uniform(-0.03, 0.03, 2) + np.cumsum(rng.normal(0, 4e-4, (k, 2)), axis=0)
        if k > 2 and rng.random() < 0.3:
            p[1] = p[0]
        out.append(p if rng.random() < 0.8 else p.tolist())
    return out


def ground(la, lo):
    return 3.0 * np.sin(la * 900.0) + 3.0 * np.cos(lo * 700.0) - 1.0


def raw(la, lo):
    return ground(la, lo) + 2.0 * np.sin(la * 5000.0)


def sea(la, lo):
    return np.sin(la * 2500.0) * np.cos(lo * 1900.0) > 0.6


class LowRoadsPort(unittest.TestCase):
    def setUp(self):
        self.frames = (geodesy.EnuFrame(LA, LO), geotiles.WorldFrame(LA, LO))

    def test_road_points(self):
        rng = np.random.default_rng(701)
        total = 0
        with Reached(seatiles) as names:
            for case in range(300):
                ll, fr = lines(rng, case % 12), self.frames[case % 2]
                step = (seatiles.LOW_ROAD_STEP_M, 7.5, 400.0)[case % 3]
                want = ref.road_points(fr, ll, step)
                self.assertEqual(bits(want), bits(seatiles.road_points(fr, ll, step)), case)
                total += len(want)
        self.assertIn("low_road_samples", names)
        self.assertGreater(total, 5000)

    def test_low_points(self):
        rng = np.random.default_rng(702)
        kept = tubes = 0
        with Reached(seatiles) as names:
            for case in range(300):
                fr = self.frames[case % 2]
                n = (0, 1)[case] if case < 2 else int(rng.integers(1, 600))
                pts = rng.uniform(-2600, 2600, (n, 2))
                x, y = (float(v) for v in rng.uniform(-300, 300, 2))
                z = tunnel = None
                if case % 4:
                    la, lo, _ = fr.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(n))
                    z = raw(la, lo)
                    if case % 8 == 1:
                        z[::5] = np.nan
                    if case % 4 > 1:
                        tunnel = rng.random(n) < (0.3 if case % 3 else 1.0)
                want = ref.low_points(fr, x, y, pts, ground, sea, z, tunnel=tunnel)
                got = seatiles.low_points(fr, x, y, pts, ground, sea, z, tunnel=tunnel)
                self.assertEqual(bits(want), bits(got), case)
                kept += len(want)
                tubes += tunnel is not None and len(want) > 0
        self.assertIn("low_road_filter", names)
        self.assertGreater(kept, 3000)
        self.assertGreater(tubes, 50)

    def test_low_roads(self):
        rng = np.random.default_rng(703)
        kept = 0
        with Reached(seatiles) as names:
            for case in range(200):
                args = (self.frames[case % 2], 40.0, -90.0, lines(rng, case % 25), ground, sea,
                        raw if case % 3 else None)
                want = answer(ref.low_roads, *args)
                self.assertEqual(want, answer(seatiles.low_roads, *args), case)
                kept += want[0] == "array" and want[2][0] > 0
        self.assertLessEqual({"low_road_samples", "low_road_raw", "low_road_filter"}, names)
        self.assertGreater(kept, 80)

    def test_cells(self):
        rng = np.random.default_rng(704)
        kept = gaps = 0
        for case in range(150):
            fr, cells, new = self.frames[case % 2], [], []
            for _ in range(case % 5):
                road, bores = lines(rng, int(rng.integers(0, 9))), lines(rng, int(rng.integers(0, 4)))
                hole = rng.random() < 0.1

                def raw_at(la, lo):
                    z = raw(la, lo)
                    if hole:
                        z[-1:] = np.nan
                    return z
                # (earthd.py's low_roads() at 55183a9a4)
                pts, under = ref.road_points(fr, road), ref.road_points(fr, bores)
                bore = np.r_[np.zeros(len(pts), bool), np.ones(len(under), bool)]
                pts = np.concatenate([pts, under])
                la, lo, _ = fr.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
                z = np.asarray(raw_at(la, lo), np.float64).reshape(-1)
                want = (pts, z, bore) if np.isfinite(z).all() else None
                got = seatiles.road_cell(fr, road, raw_at, bores)
                self.assertEqual(bits(want), bits(got), case)
                gaps += want is None
                if want is not None:
                    cells.append(want)
                    new.append(got)
            pts = np.concatenate([c[0] for c in cells]) if cells else np.zeros((0, 2))
            z = np.concatenate([c[1] for c in cells]) if cells else np.zeros(0)
            bore = np.concatenate([c[2] for c in cells]) if cells else np.zeros(0, bool)
            want = ref.low_points(fr, 5.0, 9.0, pts, ground, sea, z, tunnel=bore)
            self.assertEqual(bits(want), bits(seatiles.low_cells(fr, 5.0, 9.0, new, ground, sea)), case)
            kept += len(want)
        self.assertGreater(kept, 500)
        self.assertGreater(gaps, 5)


if __name__ == "__main__":
    unittest.main()
