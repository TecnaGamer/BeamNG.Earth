"""Publish or install an incremental update between two build_cip_region directories.

Only the five named public data packs are eligible. A release channel must authenticate
the SHA-256 of the entire update independently before installation. This tool
does no networking and never modifies the previous installation.
"""
import argparse
import gzip
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import cipoverlay as view

MAGIC = b"BNGE-CIP-UPDATE1\n"
METADATA_MAGIC = b"BNGE-CIP-UPDATE2\n"
SPAN = struct.Struct("<III")  # literal length, source offset, copy length
MATCH = 32
# Payloads after the elevation digest and stamp, or fact digest, can be reused
# with a fresh header. The manifest includes every new range and whole-file hash.
PACKS = (("plans", "cip-plans.cipp", 0), ("elevation", "cip-elevation.cipe", 40),
         ("facts", "cip-facts.cipf", 32))
# These two readers need a physical pack even on a compact install.
EXTRAS = (("forecourts", "cip-forecourts.cipf", 0), ("water", "cip-water.cipw", 0))
U32 = struct.Struct("<I")
MAX_META = 32 << 20
MAX_RECORD = 64 << 20
MAX_PACK = 4 << 30
MAX_WIRE = (len(PACKS) + len(EXTRAS)) * MAX_PACK + (128 << 20)


def _read(f, n):
    data = f.read(n)
    if len(data) != n:
        raise ValueError("truncated CIP data")
    return data


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _metadata(path):
    with (path / "manifest.json").open("rb") as f:
        return f.read(MAX_META + 1)


def _manifest(raw):
    if len(raw) > MAX_META:
        raise ValueError("oversize manifest")
    result = json.loads(raw)
    version = 2 if any(kind in result for kind, _, _ in EXTRAS) else 1
    if result["format"] != version or not {"plans", "elevation"} <= result.keys():
        raise ValueError("not a region manifest")
    for kind, name, prefix in PACKS + EXTRAS:
        if kind not in result:
            continue
        info = result[kind]
        if info["file"] != name or len(bytes.fromhex(info["sha256"])) != 32:
            raise ValueError("invalid pack identity")
        off = info["index_bytes"]
        if type(off) is not int or not 0 < off <= MAX_META:
            raise ValueError("invalid index length")
        entries = sorted(info["ranges"].values(), key=lambda item: item["offset"])
        for entry in entries:
            size = entry["length"]
            if (type(entry["offset"]) is not int or entry["offset"] != off or type(size) is not int
                    or not prefix < size <= MAX_RECORD):
                raise ValueError("invalid pack range")
            off += size
        if off != info["packed_bytes"] or off > MAX_PACK:
            raise ValueError("invalid pack length")
        info["ranges"] = entries
    return result


def _overlay(path):
    with path.open("rb") as f:
        if f.read(len(view.MAGIC)) == view.MAGIC:
            return view.Overlay(f, path)


def _records(path, info, overlay):
    if overlay:
        yield overlay.index
        for entry in info["ranges"]:
            yield overlay.get(path, entry["offset"], entry["length"])
    else:
        with path.open("rb") as f:
            yield _read(f, info["index_bytes"])
            for entry in info["ranges"]:
                yield _read(f, entry["length"])


def _verify(path, info, *, allow_overlay=False):
    overlay = _overlay(path) if allow_overlay else None
    if overlay:
        h = hashlib.sha256()
        for block in _records(path, info, overlay):
            h.update(block)
        size, digest = overlay.size, h.hexdigest()
    else:
        size, digest = path.stat().st_size, _digest(path)
    if size != info["packed_bytes"] or digest != info["sha256"]:
        raise ValueError(f"wrong pack size or digest for {path.name}")
    return overlay


def _base(root, raw, *, allow_overlay=False):
    manifest = _manifest(raw)
    for kind, name, prefix in PACKS + EXTRAS:
        if kind in manifest:
            # The physical layout comes from the verified file, never from a manifest field.
            manifest[kind]["overlay"] = _verify(root / "bake" / name, manifest[kind],
                                                 allow_overlay=allow_overlay and (kind, name, prefix) in PACKS)
    return manifest


def _write_spans(stream, base, target):
    """Copy matching runs in opaque metadata, even after an insertion shifts offsets."""
    # Bound the publisher's lookup even at MAX_META. No per-byte index on the client.
    stride = max(MATCH, len(base) // 262144)
    chunks = {base[i:i + MATCH]: i for i in range(0, len(base) - MATCH + 1, stride)}
    left = pos = 0
    while chunks and pos + MATCH <= len(target):
        offset = chunks.get(target[pos:pos + MATCH])
        if offset is None:
            pos += 1
            continue
        end = pos + MATCH
        while pos > left and offset and base[offset - 1] == target[pos - 1]:
            pos -= 1
            offset -= 1
        stop = min(len(target), pos + len(base) - offset)
        while end < stop and target[end] == base[offset + end - pos]:
            end += 1
        stream.write(SPAN.pack(pos - left, offset, end - pos))
        stream.write(target[left:pos])
        left = pos = end
    if left < len(target):
        stream.write(SPAN.pack(len(target) - left, 0, 0))
        stream.write(target[left:])


def _read_spans(stream, base, size):
    """Read exactly size bytes. Every span must advance by a match or end the field."""
    if not 0 < size <= MAX_META:
        raise ValueError("invalid metadata size")
    result = bytearray()
    while len(result) < size:
        literal, offset, count = SPAN.unpack(_read(stream, SPAN.size))
        left = size - len(result)
        tail = not count and not offset and literal == left
        if not tail and (count < MATCH or literal + count > left or offset + count > len(base)):
            raise ValueError("invalid metadata span")
        result.extend(_read(stream, literal))
        result.extend(memoryview(base)[offset:offset + count])
    return bytes(result)


def _encode(stream, src, prior, dst, info, prefix, delta_metadata):
    # One instruction per destination record, in physical order. References
    # are record numbers in the authenticated base, never paths or byte ranges.
    lookup = {}
    old_index = b""
    if prior:
        records = _records(src, prior, prior.get("overlay"))
        old_index = next(records)
        for number, data in enumerate(records):
            lookup[hashlib.sha256(memoryview(data)[prefix:]).digest()] = number, data[:prefix]
    copied = count = changed_headers = 0
    records = _records(dst, info, info.get("overlay"))
    if delta_metadata:
        _write_spans(stream, old_index, next(records))
    else:
        stream.write(next(records))
    for data in records:
        match = lookup.get(hashlib.sha256(memoryview(data)[prefix:]).digest())
        if match is None:
            stream.write(b"L")
            stream.write(data)
            continue
        number, head = match
        fresh = head != data[:prefix]
        stream.write((b"H" if fresh else b"C") + U32.pack(number))
        if fresh:
            stream.write(data[:prefix])
            changed_headers += 1
        copied += len(data) - (prefix if fresh else 0)
        count += 1
    return dict(reused_records=count, fresh_headers=changed_headers, reused_bytes=copied)


def build(old, new, update, *, delta_metadata=False):
    """Create a version-pinned delta and return publication metadata."""
    before, after = _metadata(old), _metadata(new)
    base, target = _base(old, before, allow_overlay=True), _base(new, after, allow_overlay=True)
    if update.exists():
        raise FileExistsError(update)
    update.parent.mkdir(parents=True, exist_ok=True)
    stats = {}
    with tempfile.TemporaryDirectory(dir=update.parent) as temp:
        path = Path(temp) / "update"
        with path.open("xb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0, compresslevel=6) as out:
            magic = METADATA_MAGIC if delta_metadata else MAGIC
            out.write(magic + hashlib.sha256(before).digest() + U32.pack(len(after)))
            if delta_metadata:
                out.write(hashlib.sha256(after).digest())
                _write_spans(out, before, after)
            else:
                out.write(after)
            for kind, name, prefix in PACKS + EXTRAS:
                if kind not in target:
                    continue
                prior, info = base.get(kind), target[kind]
                if prior and prior["sha256"] == info["sha256"]:
                    stats[kind] = dict(unchanged=True, reused_bytes=info["packed_bytes"])
                    continue
                stats[kind] = _encode(out, old / "bake" / name, prior, new / "bake" / name, info, prefix,
                                      delta_metadata)
        if path.stat().st_size > MAX_WIRE:
            raise ValueError("oversize update")
        size = len(after) + sum(target[k]["packed_bytes"] for k in stats)
        result = dict(base=hashlib.sha256(before).hexdigest(), target=hashlib.sha256(after).hexdigest(),
                      sha256=_digest(path), wire_bytes=path.stat().st_size, full_bytes=size, packs=stats)
        path.rename(update)
    return result


def _link(path, dst):
    try:
        os.link(path, dst)
        return True
    except (OSError, NotImplementedError):
        return False


def _materialize(path, info, dst):
    with dst.open("xb") as out:
        for block in _records(path, info, info.get("overlay")):
            out.write(block)


def _instructions(stream, src, prior, info, prefix):
    # Flatten references directly into the original full pack. A literal
    # from an earlier delta has to move with us, even on a header change.
    old = prior.get("overlay") if prior else None
    for entry in info["ranges"]:
        n = entry["length"]
        op = _read(stream, 1)
        if op == b"L":
            yield None, n, _read(stream, n)
            continue
        if not prior or op not in (b"H", b"C") or (op == b"H" and not prefix):
            raise ValueError("invalid copy instruction")
        number, = U32.unpack(_read(stream, U32.size))
        if number >= len(prior["ranges"]):
            raise ValueError("unknown source record")
        record = prior["ranges"][number]
        if record["length"] != n:
            raise ValueError("source length mismatch")
        offset, cut, head = record["offset"], 0, b""
        if old:
            offset, _, cut, head = old.locate(offset, n)
        if op == b"H":
            head = _read(stream, prefix)
        if cut == view.LITERAL:
            with src.open("rb") as original:
                original.seek(offset + len(head))
                yield None, n, head + _read(original, n - len(head))
        else:
            yield offset, n, head


def _decode(stream, src, prior, dst, info, prefix, compact, delta_metadata):
    old = prior.get("overlay") if prior else None
    backing = view.backing(src) if old else src
    count = len(info["ranges"])
    if delta_metadata:
        old_index = next(_records(src, prior, old)) if prior else b""
        index = _read_spans(stream, old_index, info["index_bytes"])
    else:
        index = _read(stream, info["index_bytes"])
    instructions = _instructions(stream, src, prior, info, prefix)
    linked = False
    if compact and prior and 0 < count <= view.MAX_ROWS:
        # Decide *before* writing payloads. Retain a base only if we can
        # save at least half its size, accounting for the new lookup table.
        # Cap lookahead at 8 MiB of literals plus the current record. For
        # larger early changes prefer writing a clean full pack once.
        needed = (os.stat(backing).st_size + 1) // 2 + count * view.ROW.size + len(view.MAGIC) + view.HEADER.size
        pending, buffered = [], 0
        for offset, n, data in instructions:
            pending.append((offset, n, data))
            if offset is None:
                buffered += n
                if buffered >= 8 << 20:
                    break
            else:
                needed -= n - len(data)
                if needed <= 0:
                    linked = _link(backing, view.backing(dst))
                    break
        instructions = itertools.chain(pending, instructions)
    table = bytearray()
    with dst.open("xb") as out, open(backing if prior else os.devnull, "rb") as f:
        if linked:
            out.write(view.MAGIC + view.HEADER.pack(len(index), count))
        out.write(index)
        start = out.tell()
        if linked:
            out.seek(count * view.ROW.size, 1)
        for offset, n, data in instructions:
            if linked:
                if offset is not None:
                    table.extend(view.ROW.pack(offset, n, len(data), data))
                    continue
                table.extend(view.ROW.pack(out.tell(), n, view.LITERAL, b""))
            out.write(data)
            if offset is not None:
                f.seek(offset + len(data))
                out.write(_read(f, n - len(data)))
        if linked:
            out.seek(start)
            out.write(table)


def apply(old, update, output, sha256, *, compact=False):
    """Verify the exact transfer and all base and result packs before publishing."""
    if output.exists():
        raise FileExistsError(output)
    if update.stat().st_size > MAX_WIRE:
        raise ValueError("oversize update")
    before = _metadata(old)
    with update.open("rb") as raw:
        if hashlib.file_digest(raw, "sha256").hexdigest() != sha256:
            raise ValueError("wrong update digest")
        raw.seek(0)
        with gzip.GzipFile(fileobj=raw) as stream:
            magic = _read(stream, len(MAGIC))
            delta_metadata = magic == METADATA_MAGIC
            if magic not in (MAGIC, METADATA_MAGIC) or _read(stream, 32) != hashlib.sha256(before).digest():
                raise ValueError("wrong version or base manifest")
            base = _base(old, before, allow_overlay=True)
            n, = U32.unpack(_read(stream, U32.size))
            if n > MAX_META:
                raise ValueError("oversize manifest")
            if delta_metadata:
                expected = _read(stream, 32)
                after = _read_spans(stream, before, n)
                if hashlib.sha256(after).digest() != expected:
                    raise ValueError("wrong target manifest")
            else:
                after = _read(stream, n)
            target = _manifest(after)
            output.parent.mkdir(parents=True, exist_ok=True)
            linked, overlays = [], {}
            with tempfile.TemporaryDirectory(dir=output.parent) as temp:
                stage = Path(temp) / "region"
                (stage / "bake").mkdir(parents=True)
                for kind, name, prefix in PACKS + EXTRAS:
                    if kind not in target:
                        continue
                    prior, info = base.get(kind), target[kind]
                    src, dst = old / "bake" / name, stage / "bake" / name
                    overlay_ok = compact and (kind, name, prefix) in PACKS
                    if prior and prior["sha256"] == info["sha256"]:
                        if prior.get("overlay"):
                            if compact and _link(view.backing(src), view.backing(dst)):
                                if _link(src, dst):
                                    linked.append(kind)
                                else:
                                    shutil.copyfile(src, dst)
                            else:
                                _materialize(src, prior, dst)
                        elif _link(src, dst):
                            linked.append(kind)
                        else:
                            shutil.copyfile(src, dst)
                    else:
                        _decode(stream, src, prior, dst, info, prefix, overlay_ok, delta_metadata)
                    overlay = _verify(dst, info, allow_overlay=overlay_ok)
                    if overlay:
                        overlays[kind] = dst.stat().st_size
                if stream.read(1):
                    raise ValueError("trailing update data")
                (stage / "manifest.json").write_bytes(after)
                if output.exists():
                    raise FileExistsError(output)
                stage.rename(output)
    return dict(target=hashlib.sha256(after).hexdigest(), linked=linked, overlay_bytes=overlays)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode, names in (("build", ("old", "new", "update")), ("apply", ("old", "update", "output"))):
        sub = modes.add_parser(mode)
        for name in names:
            sub.add_argument(name, type=Path)
        if mode == "build":
            sub.add_argument("--delta-metadata", action="store_true",
                             help="reuse the base manifest and pack indexes (requires update v2 support)")
        else:
            sub.add_argument("--compact", action="store_true",
                             help="install local overlays referencing immutable base packs where possible")
            sub.add_argument("--sha256", required=True, help="authenticated SHA-256 of the update")
    kwargs = vars(parser.parse_args())
    action = build if kwargs.pop("mode") == "build" else apply
    try:
        print(json.dumps(action(**kwargs), sort_keys=True, indent=2))
    except (OSError, ValueError, KeyError, TypeError, EOFError, zlib.error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
