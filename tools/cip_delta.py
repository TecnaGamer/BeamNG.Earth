"""Read-only CIP update experiment (Python 3.14 and the local earthfast module).

Compare two .../mapdata/raw/cip/<release>/<build> folders. No network or
cache writes. The digest used by the experiment comes from the local builder.
A real client must obtain it from an authenticated index before applying a patch.
"""
import argparse
from compression import zstd
from hashlib import sha256
from pathlib import Path
import statistics
import struct
import time
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import earthfast

# Experimental limits. Unsupported cells use the full product.
MAX_FILE = 8 << 20
MAX_RAW = 32 << 20
IDENTITY = struct.Struct("<4sHH8s8s")  # z14, old and new CIP build ids
PREFIX = IDENTITY.size + 64


def identity(x, y, old, new):
    if not (0 <= x < 16384 and 0 <= y < 16384):
        raise ValueError("outside z14")
    before, after = bytes.fromhex(old), bytes.fromhex(new)
    if len(before) != 8 or len(after) != 8 or before == after:
        raise ValueError("expected two different CIP build ids")
    return IDENTITY.pack(b"BCD1", x, y, before, after)


def unpack(cell, dictionary=None):
    if len(cell) > MAX_FILE:
        raise ValueError("oversized cell")
    version, sections = earthfast.cip_cell_info(cell)
    if version != 1 or len(sections) > 256:
        raise ValueError("unsupported CIP directory")
    # BCIP v1 has an 8-byte prefix, then a str8, codec byte and two u32s per section.
    end = 8 + sum(10 + len(name.encode()) for name, _, _ in sections)
    size = sum(n for _, _, n in sections)
    if size > MAX_RAW:
        raise ValueError("oversized output")
    decoder = zstd.ZstdDecompressor(zstd_dict=dictionary,
                                     options={zstd.DecompressionParameter.window_log_max: 25})
    raw = decoder.decompress(cell[end:], max_length=size + 1)
    if len(raw) != size or not decoder.eof or decoder.unused_data:
        raise ValueError("wrong length, incomplete or trailing frame")
    return cell[:end], raw


def digest(directory, raw):
    h = sha256(directory)
    h.update(raw)
    return h.digest()


def make_delta(base, target, key):
    old, before = unpack(base)
    new, after = unpack(target)
    dictionary = zstd.ZstdDict(before, is_raw=True)
    diff = zstd.compress(after, level=5, zstd_dict=dictionary)
    return key + digest(old, before) + digest(new, after) + new + diff


def restore(base, patch, key, expected):
    """Return a standalone CIP cell. None means use the full current cell."""
    if not base or not patch or not PREFIX < len(patch) <= MAX_FILE + PREFIX:
        return None
    if patch[:IDENTITY.size] != key or sha256(patch).digest() != expected:
        return None
    try:
        old, before = unpack(base)
        if digest(old, before) != patch[IDENTITY.size:PREFIX-32]:
            return None
        new, after = unpack(patch[PREFIX:], zstd.ZstdDict(before, is_raw=True))
        if digest(new, after) != patch[PREFIX-32:PREFIX]:
            return None
        result = new + zstd.compress(after, level=3)
        return result if len(result) <= MAX_FILE else None
    except (ValueError, zstd.ZstdError):
        return None


def cells(build):
    root = build / "cells" / "tiles" / "14"
    out = {}
    for p in root.glob("*/*.cip"):
        if p.is_symlink() or p.parent.is_symlink() or not p.is_file():
            continue
        if p.parent.name.isdecimal() and p.stem.isdecimal() and 0 < p.stat().st_size <= MAX_FILE:
            out[int(p.parent.name), int(p.stem)] = p
    return out


def compare(old, new, limit, native=False):
    if native and getattr(earthfast, "CIP_DELTA_ABI", 0) != 1:
        raise RuntimeError("rebuild earthfast with BCD1 support")
    apply_cpu, stored = [], 0
    older, newer = cells(old), cells(new)
    common = older.keys() & newer.keys()
    if not common or limit < 1:
        raise ValueError("need overlapping nonempty cached cells and a positive sample size")
    def rank(xy):
        return sha256(f"14/{xy[0]}/{xy[1]}.cip".encode()).digest()
    sent = full = smaller = count = skipped = 0
    for xy in sorted(common, key=rank)[:limit]:
        key = identity(*xy, old.name, new.name)
        try:
            with older[xy].open("rb") as f:
                base = f.read(MAX_FILE + 1)
            with newer[xy].open("rb") as f:
                target = f.read(MAX_FILE + 1)
            patch = (earthfast.cip_make_delta if native else make_delta)(base, target, key)
        except (OSError, ValueError, zstd.ZstdError):
            skipped += 1
            continue
        expected = sha256(patch).digest()
        if native and len(patch) + 128 < len(target):
            start = time.thread_time_ns()
            restored = earthfast.cip_apply_delta(base, patch, key, expected)
            apply_cpu.append((time.thread_time_ns() - start) / 1e6)
            stored += len(restored)
        elif native:
            restored = target
            stored += len(target)
        else:
            restored = restore(base, patch, key, expected)
        if restored is None or unpack(target) != unpack(restored):
            raise ValueError("failed exact reconstruction")
        count += 1
        full += len(target)
        # Include a patch digest. Skip updates that would cost more than a full cell.
        use_patch = len(patch) + (128 if native else 32) < len(target)
        sent += len(patch) + 32 if use_patch else len(target)
        smaller += use_patch
    if not count:
        raise ValueError("no usable pairs")
    print(f"{count} checked pairs, {skipped} skipped, {smaller} smaller updates")
    if apply_cpu:
        print(f"{len(apply_cpu)} native restores, {sum(apply_cpu):.2f} ms CPU total, "
              f"{statistics.median(apply_cpu):.3f} ms median, {stored:,} bytes cached including full cells")
    print(f"{full:,} full bytes vs {sent:,} with updates ({1 - sent/full:.1%} saved, excluding transport)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--limit", type=int, default=96)
    parser.add_argument("--native", action="store_true",
                        help="time BCD1 application on this thread, excluding patch creation, verification replay and I/O")
    args = parser.parse_args()
    compare(args.old, args.new, args.limit, args.native)
