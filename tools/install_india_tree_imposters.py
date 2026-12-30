#!/usr/bin/env python3
"""Copy the engine's own baked imposters of the Indian trees into the mod (so the game need not bake them at first use).

BeamNG bakes a shape's imposter (the billboard views drawn at distance, asset.json "imposters") the first time the shape is
used and keeps it next to the cooked shape in its temp folder: <user folder>/current/temp/levels/beamng_earth/art/shapes/
beamngEarth/in_trees/<shape>.dae.imposter.dds and .imposter_normals.dds (512 x 512: 16 views of 128 px, the stock layout,
checked against east_coast_usa's tree_oak_sml_a). Stock shapes ship those two files beside the .dae. A bake takes ~200 ms
a shape (a hitch), and is redone after the game clears its temp folder.

  1. build the shapes (tools/build_india_trees.py), start the game, fly past each species once (or spawn the forest);
  2. python tools/install_india_tree_imposters.py [--temp DIR]   (copies every in_trees imposter newer than its .dae)
  3. rebuild / reinstall the mod.

Re-run it after every rebuild of the shapes: an imposter baked from an older shape is not the shape's (bounds, crown).
"""
import argparse
import os
import shutil
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/in_trees"
REL = Path("levels/beamng_earth/art/shapes/beamngEarth/in_trees")


def game_temp():
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "BeamNG" / "BeamNG.drive" / "current" / "temp"
    return base


def check(path):
    d = path.read_bytes()
    h, w = struct.unpack("<2I", d[12:20])
    return d[:4] == b"DDS " and (h, w) == (512, 512)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--temp", help="the game's temp folder (default: the user folder's current/temp)")
    a = ap.parse_args(argv)
    src = Path(a.temp or game_temp()) / REL
    done = stale = 0
    for dae in sorted(ART.glob("*.dae")):
        for suffix in (".imposter.dds", ".imposter_normals.dds"):
            f = src / (dae.name + suffix)
            if not f.exists():
                print("missing:", f.name)
                continue
            if f.stat().st_mtime < dae.stat().st_mtime:
                print("older than the shape (rebuilt since): skipped", f.name)
                stale += 1
                continue
            if not check(f):
                print("not a 512 x 512 DDS: skipped", f.name)
                continue
            shutil.copyfile(f, ART / f.name)
            done += 1
    print(f"copied {done} files, {stale} stale")
    return 0 if done and not stale else 1


if __name__ == "__main__":
    sys.exit(main())
