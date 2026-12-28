"""Build a bounded regional BCD1 package from two published CIP archives.

Uses only complete immutable build ids and never follows latest.json. The
output is a staging directory for the separate data repository checker.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import cip
import cipupdates as updates
import fast
import netfetch


class Published(cip.Archive):
    def _check(self, m):
        # These are opaque, previously published inputs. No sections enter the
        # generator. Only the client checks the target against its code_inputs.
        if (m["version"], m["format"], m["archive"], m["release"], m["build"]) != (
                cip.FORMAT, "cip", "cells", self.r.release, self.r.build):
            raise ValueError("wrong source index")
        if cip.build_id(m["inputs"]) != self.r.build:
            raise ValueError("input pin mismatch")
        for part in m["parts"]:
            if not re.fullmatch(r"cells(?:\.s[0-9]+-[0-9]{4})?\.p[0-9]{3,}\.pmtiles", part["file"]):
                raise ValueError("invalid source part name")


def write(out, old_release, old, release, build, pairs):
    pin = dict(release=old_release, build=old, sha256="0"*64)
    if not updates.valid(pin, release, build):
        raise ValueError("invalid release or build")
    out.mkdir(parents=True, exist_ok=False)
    rows, sizes, part = [], [], bytearray()
    def flush():
        (out / f"p{len(sizes)}.bin").write_bytes(part)
        sizes.append(len(part))
        part.clear()
    seen = set()
    for x, y, base, target in pairs:
        if (x, y) in seen or len(seen) >= updates.MAX_COUNT:
            raise ValueError("duplicate or excess cell")
        seen.add((x, y))
        key = updates.identity(x, y, old, build)
        patch = fast._ef.cip_make_delta(base, target, key)
        # Allow for the entry in the index. A larger patch buys nothing.
        if len(patch) + 128 >= len(target):
            continue
        sha = hashlib.sha256(patch).digest()
        fast._ef.cip_apply_delta(base, patch, key, sha)
        if len(part) + len(patch) > updates.PART:
            flush()
        rows.append([x, y, len(sizes), len(part), len(patch), sha.hex()])
        part.extend(patch)
    if not rows:
        raise ValueError("no smaller updates")
    flush()
    doc = dict(identity=["BCD1", old_release, old, release, build], cells=rows)
    data = json.dumps(doc, separators=(",", ":")).encode()
    pin["sha256"] = hashlib.sha256(data).hexdigest()
    updates.parse(data, pin, release, build)
    (out / "index.json").write_bytes(data)
    return pin


def pairs(root, source, builds, box):
    x0, y0, x1, y1 = box
    if not (0 <= x0 <= x1 < 16384 and 0 <= y0 <= y1 < 16384 and (1+x1-x0)*(1+y1-y0) <= updates.MAX_COUNT):
        raise ValueError("expected a z14 box of at most 16384 cells")
    fetcher = netfetch.Fetcher()
    readers = []
    try:
        archives = []
        for release, build in builds:
            r = cip.Reader(str(root), fetcher, release, base=source, build=build)
            readers.append(r)
            archives.append(Published(r).open("demand"))
        keys = [(14, x, y) for x in range(x0, x1+1) for y in range(y0, y1+1)]
        keys = sorted((k for k in keys if all(a.covers_xy(k) for a in archives)), key=lambda k: fast._ef.pmt_tile_id(*k))
        for i in range(0, len(keys), 64):
            batch = keys[i:i+64]
            for a in archives:
                a.r.fetch_squares(a, batch, "demand")
            for k in batch:
                paths = [Path(a._tile_path(*k)) for a in archives]
                if all(0 < p.stat().st_size <= updates.CELL for p in paths):
                    yield k[1], k[2], *(updates.limited(p, updates.CELL) for p in paths)
                for p in paths:
                    p.unlink(missing_ok=True)  # in our private temporary download directory
    finally:
        for r in readers:
            r.pool.shutdown()
        fetcher.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--old", nargs=2, required=True, metavar=("RELEASE", "BUILD"))
    p.add_argument("--new", nargs=2, required=True, metavar=("RELEASE", "BUILD"))
    p.add_argument("--box", nargs=4, type=int, required=True)
    p.add_argument("--source", default="https://tiles.tgforever.net")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        stream = pairs(Path(tmp), args.source, [args.old, args.new], args.box)
        pin = write(args.out, *args.old, *args.new, stream)
        print(json.dumps(dict(enabled=True, release=args.new[0], build=args.new[1], delta=pin)))


if __name__ == "__main__":
    main()
