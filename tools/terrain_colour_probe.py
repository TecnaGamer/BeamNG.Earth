#!/usr/bin/env python3
"""Compare near and far terrain paint offline. Run python tools/terrain_colour_probe.py.

Two controlled inputs isolate rock tint and capture lighting. The same texels are
compared before DDS encoding, material lighting, mip selection or terrain movement.
These numbers measure the colour stages only. They cannot predict frame rate.
"""
import argparse
from pathlib import Path
from statistics import median
import sys
from time import perf_counter
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import genground as gg  # noqa: E402
import geodesy  # noqa: E402
import imagery  # noqa: E402
import rockface  # noqa: E402

FRAME = geodesy.EnuFrame(46.59, 7.91, 0.0)


def cliff(shared):
    """Same 128 m crop, with the mesh's gutter, inside a shifted 1 km block."""
    px = 256
    sq = imagery.gutter_square(0, 0, 128, px)
    photo = np.full((px, px, 3), (70, 140, 80), np.uint8)

    def heights(x, y):
        y = y[:, None]
        return 0.98 * x + 4 * np.sin(x / 6) + 6 * np.cos(y / 10) + 2 * np.sin((x + y) / 12)

    xs, ys, step = rockface.block_axes(-512.5, -512.5, 1024, shared)
    near = rockface.rock(photo, FRAME, *sq, heights(xs, ys), xs[0], ys[0], step)
    axis = np.arange(65) * 2.
    far = rockface.tile_rock(photo, FRAME, sq, heights(axis, axis), 0., 0., 128, shared)
    g = imagery.gutter(px)
    return near[g:-g, g:-g], far[g:-g, g:-g]


class Ridge:
    """A 200 m step east of a valley floor, as in test_genground_v5."""
    def has(self, *args):
        return True

    def prefetch(self, keys):
        raise AssertionError("offline fixture")

    def sample(self, lat, lon, zoom):
        east, _, _ = FRAME.geodetic_to_enu(lat, lon, 0.)
        return np.where(east > 300, 200., 0.)


def valley(shared):
    n = 400
    photo = np.full((n, n, 3), 140, np.uint8)
    photo[:, 200:290] = 50
    kind = np.full((n, n), gg.GRASS, np.uint8)
    # Fix the sun fit to a 45 degree sun in the east. No buildings or trees to fit.
    sun = np.array([1, 0, 1, 2**-0.5, 2**-0.5, 2, 0, .4, .4, .4], np.float32)
    # The texels' data cells, from the same grid as the server's (genground.inputs).
    _, _, mx, my = gg._grid(FRAME, 0., 0., float(n), n)
    code = gg._shade_codes(mx, my)
    with patch.object(gg, "cell_sun", return_value=(None if shared else sun, {})):
        near, _ = gg.shade(photo, FRAME, 0., 0., float(n), n, kind, kind.astype(np.uint32),
                           np.full_like(kind, gg.CANOPY_NODATA), None, None if shared else Ridge(),
                           None, set(), [], -n, 0, code)
    # The far generator skips the relight pass. Measure the valley in the ridge's shadow.
    return near[:, 220:280], photo[:, 220:280]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5, help="timed repeats after warmup")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    for scene in (cliff, valley):
        for shared in (False, True):
            scene(shared)
            times = []
            for _ in range(args.runs):
                start = perf_counter()
                near, far = scene(shared)
                times.append(1000 * (perf_counter() - start))
            delta = np.abs(near.astype(np.int16) - far)
            label = "shared" if shared else "legacy"
            print(f"{scene.__name__:6} {label}  absolute RGB difference (0-255) "
                  f"mean {delta.mean():.3f}  max {delta.max()}  fixture median {median(times):.2f} ms")


if __name__ == "__main__":
    main()
