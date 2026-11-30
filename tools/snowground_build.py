#!/usr/bin/env python3
"""Build static snowground/v1 on the PC from a staged S1 DEM release.

Build the kernel with cargo build --release --locked --manifest-path native/earthfast/Cargo.toml
--features snowground-build --bin snowground_build. Pass --dem-cache the release's working
copy of the server DEM cache, --out a directory specific to that DEM release, and either
--shard X Y or --planet. The output is snowground/v1/X/Y.bsg, including empty ocean shards.
Each completed shard replaces its previous file atomically. CI needs only the .bsg files.
"""
import argparse
from pathlib import Path
import os
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import npyguard  # noqa: E402
npyguard.apply()
import numpy as np  # noqa: E402

import snowfield  # noqa: E402

KERNEL = ROOT / "native/earthfast/target/release" / ("snowground_build.exe" if os.name == "nt" else "snowground_build")


def sample_cell(dem, ci, cj):
    """Marshal the near-ring _ground sample including its two-sample halo."""
    _, west, north, _ = snowfield.cell_box(ci, cj)
    res = snowfield.GROUND_RES
    offsets = (np.arange(129) + 0.5) * res
    lat = (north + 2 * res) - offsets
    lon = (west - 2 * res) + offsets
    z = np.asarray(dem.sample(lat[:, None], lon[None, :], snowfield.GROUND_ZOOM), dtype="<f4")
    if z.shape != (129, 129):
        raise ValueError(f"cell {(ci, cj)} returned DEM shape {z.shape}")
    return z


def encode_shard(kernel, x, y, cells, dem):
    """Submit a bounded batch. The Rust process validates order, membership and length."""
    data = bytearray(struct.pack("<H", len(cells)))
    for ci, cj in cells:
        data.extend(struct.pack("<HH", ci, cj))
        data.extend(sample_cell(dem, ci, cj).tobytes())
    return subprocess.run([kernel, str(x), str(y)], input=data, stdout=subprocess.PIPE, check=True).stdout


def build_shard(kernel, out, x, y, dem):
    cells = [(ci, cj) for cj in range(y * 16, (y + 1) * 16) for ci in range(x * 16, (x + 1) * 16)]
    frame = encode_shard(kernel, x, y, cells, dem)
    target = out / "snowground" / "v1" / str(x) / f"{y}.bsg"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(frame)
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return target


def staged_dem(cache):
    import dem as terrain
    import netfetch

    # Some S1 adapters catch a failed request and substitute sea level or another
    # source. Remember even a caught miss so it cannot enter a static release.
    class LocalFiles(netfetch.Fetcher):
        missing = None

        def get(self, url, **kwargs):
            self.missing = url
            raise OSError(f"DEM release is missing a local input for {url}")

        head = get

    class ReleaseDem(terrain.Dem):
        def sample(self, lat, lon, zoom):
            heights = super().sample(lat, lon, zoom)
            if self.fetcher.missing:
                raise OSError(f"incomplete DEM release at {self.fetcher.missing}")
            return heights

    return ReleaseDem(str(cache), fetcher=LocalFiles())


def main():
    import fast

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kernel", type=Path, default=KERNEL)
    parser.add_argument("--dem-cache", required=True, type=Path, help="working copy of one frozen DEM release")
    parser.add_argument("--out", required=True, type=Path, help="root for this DEM release")
    region = parser.add_mutually_exclusive_group(required=True)
    region.add_argument("--planet", action="store_true")
    region.add_argument("--shard", nargs=2, type=int, metavar=("X", "Y"))
    args = parser.parse_args()
    kernel = args.kernel.resolve()
    if not kernel.is_file() or not args.dem_cache.is_dir():
        parser.error("both a built snowground kernel and a staged DEM directory are required")
    if args.shard and not (0 <= args.shard[0] < 90 and 0 <= args.shard[1] < 45):
        parser.error("shard indices must satisfy 0 <= X < 90 and 0 <= Y < 45")
    fast.require(snowfield.NATIVE, "the static snowground builder")
    dem = staged_dem(args.dem_cache)
    shards = [args.shard] if args.shard else ((x, y) for y in range(45) for x in range(90))
    for x, y in shards:
        print(build_shard(kernel, args.out, x, y, dem), flush=True)


if __name__ == "__main__":
    main()
