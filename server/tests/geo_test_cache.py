"""Give each offline geotile build its own writable provider data on disk."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


SOURCE = Path(os.environ.get("BNGE_GEO_TEST_SOURCE") or Path.home() / ".cache" / "beamng-earth")
# Provider inputs consumed by the Fells Point fixtures. Worker output starts empty in each copy.
PROVIDERS = ("dem", "mapdata", "mapdata-mirror", "roadz", "airports", "fra")


@contextmanager
def work_cache():
    disk = Path(os.environ.get("BNGE_GEO_TEST_TMP") or Path.home() / "bnge-tests")
    disk.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="geotile-", dir=disk) as tmp:
        for name in PROVIDERS:
            src = SOURCE / name
            if not src.is_dir():
                continue
            dst = Path(tmp) / name
            if src.is_symlink():
                raise ValueError(f"linked geotile input: {src}")
            if sys.platform.startswith("linux"):
                subprocess.run(["cp", "-R", "--reflink=auto", "--", src, dst], check=True)
            else:
                shutil.copytree(src, dst, symlinks=True)
            # cp -R preserves links. Refuse the private copy before a worker can follow one.
            if any(p.is_symlink() for p in dst.rglob("*")):
                raise ValueError(f"linked file inside geotile input: {src}")
        _adopt_legacy_mapterhorn(Path(tmp) / "dem")
        yield tmp


def _adopt_legacy_mapterhorn(dem_dir):
    """Raw Mapterhorn tiles are keyed by release (dem/mapterhorn/<release>/<z>/...). A cache warmed before that has them
    in dem/mapterhorn/<z>/..., of no known release, which the code never reads (offline: DemUnavailable). In this private
    copy only, they are renamed under dem.IDENTITY_RELEASE (the release the old layout is defined to be, ELEVATION_ID 1),
    and only while that is the active pin: the player's cache and the code's lookups are untouched, and a tile is never
    read under another release than the one it is filed under."""
    import mtrelease
    IDENTITY_RELEASE = "0.0.13"  # the release the old layout is defined to be (dem.IDENTITY_RELEASE is gone since tq153)
    root = dem_dir / "mapterhorn"
    if mtrelease.pinned_release() != IDENTITY_RELEASE or not root.is_dir():
        return
    dst = root / mtrelease.release_dir(IDENTITY_RELEASE)
    for d in sorted(root.iterdir()):
        if not (d.is_dir() and d.name.isdigit()):
            continue
        if not (dst / d.name).exists():
            dst.mkdir(exist_ok=True)
            d.rename(dst / d.name)
            continue
        # The zoom dir exists already (other runs wrote tiles there): merge per file, never overwriting.
        for f in sorted(p for p in d.rglob("*") if p.is_file()):
            target = dst / d.name / f.relative_to(d)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                f.rename(target)
