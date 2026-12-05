#!/usr/bin/env python3
"""Build snowground/v2/X/Y.bsg and snowground/v2/manifest.json on the PC.

Use --dem-cache DIR for a frozen snapshot, --out ROOT, and --shard X Y or --planet.
Stage the raw tiles, their source-selection inputs and ocean absence markers, or
complete decoded tiles for the chosen DEM settings. Include Copernicus polar inputs.
The builder samples a private temporary copy. Set TMPDIR (TEMP on Windows) to a
volume with room for one copy of the snapshot. Use a separate output directory.
Build the kernel with cargo build --locked --manifest-path native/earthfast/Cargo.toml
--features snowground-build --bin snowground_build and pass its path with --kernel.

Every cell uses zoom 9 and 0.002 degrees. S1 far-ring relief and IMS use zoom 8
and 0.004 degrees. Far-ring use of this pack is an open J5 decision.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import os
import shutil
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

RES = snowfield.GROUND_RES
HALO = 2 * RES
SIDE = round((snowfield.CELL_DEG + 2 * HALO) / RES)


def sample_cell(dem, ci, cj):
    """Marshal the near-ring _ground sample including its two-sample halo."""
    _, west, north, _ = snowfield.cell_box(ci, cj)
    offsets = (np.arange(SIDE) + 0.5) * RES
    lat = (north + HALO) - offsets
    lon = (west - HALO) + offsets
    z = np.asarray(dem.sample(lat[:, None], lon[None, :], snowfield.GROUND_ZOOM), dtype="<f4")
    if z.shape != (SIDE, SIDE):
        raise ValueError(f"cell {(ci, cj)} returned DEM shape {z.shape}")
    return z


def encode_shard(kernel, x, y, cells, dem, ground_id):
    """Submit a bounded batch. The Rust process validates order, membership and length."""
    data = bytearray(bytes.fromhex(ground_id))
    data.extend(struct.pack("<H", len(cells)))
    for ci, cj in cells:
        data.extend(struct.pack("<HH", ci, cj))
        data.extend(sample_cell(dem, ci, cj).tobytes())
    output = subprocess.run([kernel, str(x), str(y)], input=data, stdout=subprocess.PIPE, check=True).stdout
    if len(output) <= 32:
        raise ValueError("truncated snowground kernel output")
    return output[:32].hex(), output[32:]


def kernel_metadata(kernel):
    metadata = json.loads(subprocess.check_output([kernel, "--metadata"]))
    constants = metadata["constants"]
    lattice = (constants["RES"], constants["HALO"], constants["SIDE"])
    if metadata["format"] != "BSGR-v2" or lattice != (RES, HALO, SIDE):
        raise ValueError("snowground kernel format or sample lattice differs from the Python builder")
    return metadata


def copy_snapshot(cache, work):
    """Copy the immutable input and hash its relative file names and content hashes in walk order."""
    tree = hashlib.sha256()

    def walk_error(error):
        raise error

    for directory, dirs, files in os.walk(cache, onerror=walk_error):
        relative = Path(directory).relative_to(cache)
        if relative == Path(".") and "locks" in dirs:
            dirs.remove("locks")
        dirs.sort()
        dest = work / relative
        dest.mkdir(parents=True, exist_ok=True)
        for name in dirs:
            if (Path(directory) / name).is_symlink():
                raise ValueError(f"stage directory contents in place of symlink {relative / name}")
        for name in sorted(files):
            # Fresh working-copy mtimes also keep staged decoded tiles inside S1's mirror TTL.
            digest = hashlib.sha256()
            with (Path(directory) / name).open("rb") as src, (dest / name).open("wb") as dst:
                for block in iter(lambda: src.read(1 << 20), b""):
                    dst.write(block)
                    digest.update(block)
            tree.update((relative / name).as_posix().encode("utf-8") + b"\0" + digest.digest())
    return tree.hexdigest()


def release_identity(metadata, dem_sha256):
    import dem
    import fast
    import polardem

    ground = {
        "format": metadata["format"], "kernel_sha256": metadata["kernel_sha256"],
        "constants": metadata["constants"], "ground_version": snowfield.GROUND_VERSION,
        "zoom": snowfield.GROUND_ZOOM, "earthfast_version": fast._ef.VERSION,
        "dem": {"snapshot_sha256": dem_sha256, "elevation_id": dem.ELEVATION_ID,
                "decoded_version": dem.DECODED_VERSION, "mirror_gen": dem.MIRROR_GEN,
                "use_mirror": dem.MIRROR_MB > 0, "mirror_zstd": dem.MIRROR_ZSTD,
                "cdn_release": dem.mtrelease.MT_CDN_RELEASE, "polar_source": polardem.SOURCE,
                "hrdem": dem.HRDEM, "hrdem_near": dem.HRDEM_NEAR, "lidarbc": dem.LIDARBC,
                "fine_zoom": dem.FINE_ZOOM, "hkdtm": dem.hkdtmmod.ON},
    }
    ground_id = hashlib.sha256(json.dumps(ground, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {**ground, "ground_id": ground_id, "zstd": metadata["zstd"]}


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.chmod(tmp, 0o644)
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if os.name == "posix":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


def write_manifest(path, manifest):
    atomic_write(path, (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())


@contextmanager
def release_writer(out):
    """Hold one writer lock through shard and manifest replacement, including restart cleanup."""
    import xproc

    root = out / "snowground" / "v2"
    root.parent.mkdir(parents=True, exist_ok=True)
    with (root.parent / ".v2-build.lock").open("a+b") as lock:
        if not xproc._try_lock(lock.fileno()):
            raise RuntimeError(f"another writer holds {root}")
        yield root


@contextmanager
def private_snapshot(cache, root):
    # The release lock covers cleanup of this output's scratch copies after a killed writer.
    temp_dir = Path(tempfile.gettempdir())
    prefix = "snowground-dem-" + hashlib.sha256(os.fsencode(root.resolve())).hexdigest() + "-"
    for stale in temp_dir.glob(prefix + "*"):
        if stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=temp_dir) as temp:
        work = Path(temp) / "dem"
        yield work, copy_snapshot(cache, work)


def load_manifest(root, identity):
    path = root / "manifest.json"
    if path.exists():
        manifest = json.loads(path.read_bytes())
        if ({k: v for k, v in manifest.items() if k != "inflated_sha256"} != identity
                or not isinstance(manifest.get("inflated_sha256"), dict)):
            raise ValueError(f"release manifest differs at {path}")
    else:
        if any(root.glob("*/*.bsg")):
            raise ValueError(f"found existing shards without {path}")
        manifest = {**identity, "inflated_sha256": {}}
    path.with_suffix(".json.part").unlink(missing_ok=True)
    for part in root.glob("*/*.bsg.part"):
        part.unlink()
    if not path.exists():
        write_manifest(path, manifest)
    return path, manifest


def build_shards(kernel, root, shards, dem, identity):
    path, manifest = load_manifest(root, identity)
    hashes = manifest["inflated_sha256"]
    for x, y in shards:
        cells = [(ci, cj) for cj in range(y * 16, (y + 1) * 16) for ci in range(x * 16, (x + 1) * 16)]
        digest, frame = encode_shard(kernel, x, y, cells, dem, identity["ground_id"])
        key = f"{x}/{y}.bsg"
        if key in hashes and hashes[key] != digest:
            raise ValueError(f"rebuilt inflated payload differs for {key}")
        target = path.parent / key
        atomic_write(target, frame)
        # Only indexed shards are published. A crash here leaves a complete,
        # unlisted shard. Retrying the shard installs it and records its digest.
        if key not in hashes:
            hashes[key] = digest
            write_manifest(path, manifest)
        print(target, flush=True)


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
        def _ahead(self, keys):
            # Prefetch only warms the cache. Record misses from required reads alone.
            return []

        def _mirror_claim(self, key):
            # Keep every staged mirror tile available, including in a small disk budget.
            return False

        def sample(self, lat, lon, zoom):
            heights = super().sample(lat, lon, zoom)
            if self.fetcher.missing:
                raise OSError(f"incomplete DEM release at {self.fetcher.missing}")
            return heights

    return ReleaseDem(str(cache), fetcher=LocalFiles(offline=True))


def main():
    import fast

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kernel", type=Path, default=KERNEL)
    parser.add_argument("--dem-cache", required=True, type=Path, help="frozen snapshot of one DEM release")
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
    shards = [args.shard] if args.shard else ((x, y) for y in range(45) for x in range(90))
    cache = args.dem_cache.resolve()
    if args.out.resolve().is_relative_to(cache) or Path(tempfile.gettempdir()).resolve().is_relative_to(cache):
        parser.error("output and temporary directories must be outside the frozen DEM snapshot")
    metadata = kernel_metadata(kernel)
    with release_writer(args.out) as root, private_snapshot(cache, root) as (work, snapshot_id):
        identity = release_identity(metadata, snapshot_id)
        build_shards(kernel, root, shards, staged_dem(work), identity)


if __name__ == "__main__":
    main()
