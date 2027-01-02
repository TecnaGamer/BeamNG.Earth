"""Publish or install an incremental update between two build_cip_region directories.

Only the three public packs are eligible. A release channel must authenticate
the SHA-256 of the entire update independently before installation. This tool
does no networking and never modifies the previous installation.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import zlib

MAGIC = b"BNGE-CIP-UPDATE1\n"
# Payloads after the elevation digest and stamp, or fact digest, can be reused
# with a fresh header. The manifest includes every new range and whole-file hash.
PACKS = (("plans", "cip-plans.cipp", 0), ("elevation", "cip-elevation.cipe", 40),
         ("facts", "cip-facts.cipf", 32))
U32 = struct.Struct("<I")
MAX_META = 32 << 20
MAX_RECORD = 64 << 20
MAX_PACK = 4 << 30
MAX_WIRE = 3 * MAX_PACK + (128 << 20)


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
    if result["format"] != 1 or not {"plans", "elevation"} <= result.keys():
        raise ValueError("not a region manifest")
    for kind, name, prefix in PACKS:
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


def _verify(path, info):
    if path.stat().st_size != info["packed_bytes"] or _digest(path) != info["sha256"]:
        raise ValueError(f"wrong pack size or digest for {path.name}")


def _base(root, raw):
    manifest = _manifest(raw)
    for kind, name, _ in PACKS:
        if kind in manifest:
            _verify(root / "bake" / name, manifest[kind])
    return manifest


def _encode(stream, src, prior, dst, info, prefix):
    # One instruction per destination record, in physical order. References
    # are record numbers in the authenticated base, never paths or byte ranges.
    lookup = {}
    if prior:
        with src.open("rb") as f:
            f.seek(prior["index_bytes"])
            for number, entry in enumerate(prior["ranges"]):
                data = _read(f, entry["length"])
                lookup[hashlib.sha256(memoryview(data)[prefix:]).digest()] = number, data[:prefix]
    copied = count = changed_headers = 0
    with dst.open("rb") as f:
        stream.write(_read(f, info["index_bytes"]))
        for entry in info["ranges"]:
            data = _read(f, entry["length"])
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


def build(old, new, update):
    """Create a version-pinned delta and return publication metadata."""
    before, after = _metadata(old), _metadata(new)
    base, target = _base(old, before), _base(new, after)
    if update.exists():
        raise FileExistsError(update)
    update.parent.mkdir(parents=True, exist_ok=True)
    stats = {}
    with tempfile.TemporaryDirectory(dir=update.parent) as temp:
        path = Path(temp) / "update"
        with path.open("xb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0, compresslevel=6) as out:
            out.write(MAGIC + hashlib.sha256(before).digest() + U32.pack(len(after)) + after)
            for kind, name, prefix in PACKS:
                if kind not in target:
                    continue
                prior, info = base.get(kind), target[kind]
                if prior and prior["sha256"] == info["sha256"]:
                    stats[kind] = dict(unchanged=True, reused_bytes=info["packed_bytes"])
                    continue
                stats[kind] = _encode(out, old / "bake" / name, prior, new / "bake" / name, info, prefix)
        if path.stat().st_size > MAX_WIRE:
            raise ValueError("oversize update")
        size = len(after) + sum(target[k]["packed_bytes"] for k in stats)
        result = dict(base=hashlib.sha256(before).hexdigest(), target=hashlib.sha256(after).hexdigest(),
                      sha256=_digest(path), wire_bytes=path.stat().st_size, full_bytes=size, packs=stats)
        path.rename(update)
    return result


def _decode(stream, src, prior, dst, info, prefix):
    with dst.open("xb") as out, open(src if prior else os.devnull, "rb") as f:
        out.write(_read(stream, info["index_bytes"]))
        for entry in info["ranges"]:
            n = entry["length"]
            op = _read(stream, 1)
            if op == b"L":
                out.write(_read(stream, n))
                continue
            if not prior or op not in (b"H", b"C") or (op == b"H" and not prefix):
                raise ValueError("invalid copy instruction")
            number, = U32.unpack(_read(stream, U32.size))
            if number >= len(prior["ranges"]):
                raise ValueError("unknown source record")
            record = prior["ranges"][number]
            if record["length"] != n:
                raise ValueError("source length mismatch")
            cut = prefix if op == b"H" else 0
            out.write(_read(stream, cut))
            f.seek(record["offset"] + cut)
            out.write(_read(f, n - cut))


def apply(old, update, output, sha256):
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
            if _read(stream, len(MAGIC) + 32) != MAGIC + hashlib.sha256(before).digest():
                raise ValueError("wrong version or base manifest")
            base = _base(old, before)
            n, = U32.unpack(_read(stream, U32.size))
            if n > MAX_META:
                raise ValueError("oversize manifest")
            after = _read(stream, n)
            target = _manifest(after)
            output.parent.mkdir(parents=True, exist_ok=True)
            linked = []
            with tempfile.TemporaryDirectory(dir=output.parent) as temp:
                stage = Path(temp) / "region"
                (stage / "bake").mkdir(parents=True)
                for kind, name, prefix in PACKS:
                    if kind not in target:
                        continue
                    prior, info = base.get(kind), target[kind]
                    src, dst = old / "bake" / name, stage / "bake" / name
                    if prior and prior["sha256"] == info["sha256"]:
                        try:
                            os.link(src, dst)
                            linked.append(kind)
                        except (OSError, NotImplementedError):
                            shutil.copyfile(src, dst)
                    else:
                        _decode(stream, src, prior, dst, info, prefix)
                    _verify(dst, info)
                if stream.read(1):
                    raise ValueError("trailing update data")
                (stage / "manifest.json").write_bytes(after)
                if output.exists():
                    raise FileExistsError(output)
                stage.rename(output)
    return dict(target=hashlib.sha256(after).hexdigest(), linked=linked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode, names in (("build", ("old", "new", "update")), ("apply", ("old", "update", "output"))):
        sub = modes.add_parser(mode)
        for name in names:
            sub.add_argument(name, type=Path)
        if mode == "apply":
            sub.add_argument("--sha256", required=True, help="authenticated SHA-256 of the update")
    kwargs = vars(parser.parse_args())
    action = build if kwargs.pop("mode") == "build" else apply
    try:
        print(json.dumps(action(**kwargs), sort_keys=True, indent=2))
    except (OSError, ValueError, KeyError, TypeError, EOFError, zlib.error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
