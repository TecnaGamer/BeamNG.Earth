"""Offline generated-ground benchmark. Run once per fresh process on Linux for peak RSS.
Use --incomplete to force uncached fields and --empty for no map data. Compare digests across revisions.
"""
import argparse
from functools import lru_cache
import hashlib
from pathlib import Path
import resource
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import genground as gg
import geodesy
import maprasters
import surface


class Map:
    def versions(self):
        return {}

    def has(self, key, layer):
        return True

    def cell(self, key, layers, kind="background"):
        return self._cell(key)

    @lru_cache(None)
    def _cell(self, key):
        w, s, e, n = key.bounds()
        rng = np.random.default_rng([key.z, key.x, key.y])
        classes = rng.choice(np.array([10, 30, 40, 50], np.uint8), (256, 256))
        span = 2 * np.pi * gg.R_MERC / (1 << key.z)
        left = key.x * span - np.pi * gg.R_MERC
        top = np.pi * gg.R_MERC - key.y * span
        canopy = rng.integers(0, 22, (512, 512), np.uint8)
        return SimpleNamespace(layers={
            "landcover": maprasters.Raster(classes, "EPSG:4326", w, n, (e - w) / 256, (n - s) / 256),
            "canopy": maprasters.Raster(canopy, "EPSG:3857", left, top, span / 512, span / 512),
        })


class Incomplete(surface.Surface):
    def classes(self, lat, lon):
        return super().classes(lat, lon)[0], False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--incomplete", action="store_true")
    group.add_argument("--empty", action="store_true")
    parser.add_argument("--no-relight", action="store_true", help="control run without the shadow pass")
    args = parser.parse_args()
    frame = geodesy.EnuFrame(40.877, -77.566)
    md = None if args.empty else Map()
    sf = None if args.empty else (Incomplete if args.incomplete else surface.Surface)(md)
    rgb = np.random.default_rng(42).integers(40, 190, (1280, 1280, 3), np.uint8)
    digest = hashlib.sha256()
    # Fixed capture sun, no network, road geometry, DEM, or vector layers.
    sun = np.array([1, 0, 1, 0.707107, 0.707107, 0, 1, 0.4, 0.4, 0.4], np.float32)
    with patch.object(gg, "cell_sun", return_value=(sun, {})), patch.object(surface, "road_mask", return_value=None):
        start, cpu = time.perf_counter(), time.process_time()
        for i in range(5):
            out, complete = gg.generate(rgb, frame, -640.5 + i * 128, -640.5, 1280., 1280, md, sf,
                                        imagery=object(), pending=set(), relight=not args.no_relight)
            assert complete == (not args.incomplete)
            digest.update(out)
        print(f"wall {time.perf_counter()-start:.3f}s cpu {time.process_time()-cpu:.3f}s "
              f"peak {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024:.1f} MiB {digest.hexdigest()}")
    if sf is not None:
        sf.close()


if __name__ == "__main__":
    main()
