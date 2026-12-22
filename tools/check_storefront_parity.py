"""Compare Windows/Linux bakes. Change the fixture in test_storefront_export_bytes.py.

Regenerate each manifest from server/ using:
    python -m tests.test_storefront_export_bytes --manifest <output>
The two outputs must match; there is no platform-specific golden to update.

A baked CDAE is compared by its exact bytes. A GLB is compared by glb_parity_digest: every byte of it exactly,
except its embedded sign images, which are compared by their decoded pixels. A PNG's compressed bytes depend on the
zlib in the platform's Pillow build (zlib-ng on the Windows wheel, the system zlib on Linux), not on what was drawn.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct


def glb_parity_digest(blob):
    """SHA-256 of a GLB with each embedded image reduced to its decoded pixels.

    Covered exactly: the JSON document (the buffer views' byte offsets, the buffer's length and the image views'
    byte lengths are left out, since all of them move with a PNG's compressed size), the bytes of every other buffer view in order, and the
    bytes no view covers (zero padding, whose length follows the images' sizes, counts as nothing; anything else is hashed). Pillow is imported only when an image
    is present, so the parity job itself needs no Pillow."""
    if len(blob) < 28 or struct.unpack_from("<4sII", blob) != (b"glTF", 2, len(blob)):
        raise ValueError("not a GLB 2.0 file")
    chunks, offset = {}, 12
    while offset < len(blob):
        length, kind = struct.unpack_from("<I4s", blob, offset)
        chunks[kind] = blob[offset + 8:offset + 8 + length]
        offset += 8 + length
    if set(chunks) != {b"JSON", b"BIN\0"}:
        raise ValueError("a storefront GLB has one JSON and one BIN chunk")
    doc, binary = json.loads(chunks[b"JSON"]), chunks[b"BIN\0"]
    views = doc.get("bufferViews", [])
    images = {image["bufferView"] for image in doc.get("images", []) if "bufferView" in image}
    digest = hashlib.sha256()
    canonical = json.loads(chunks[b"JSON"])
    for buffer in canonical.get("buffers", []):
        buffer.pop("byteLength", None)           # the whole buffer's length moves with the image's size too
    for number, view in enumerate(canonical.get("bufferViews", [])):
        view.pop("byteOffset", None)
        if number in images:
            view.pop("byteLength", None)
    digest.update(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode())
    covered = bytearray(len(binary))
    for number, view in enumerate(views):
        start, length = view.get("byteOffset", 0), view["byteLength"]
        if start < 0 or length < 0 or start + length > len(binary):
            raise ValueError("buffer view outside the BIN chunk")
        covered[start:start + length] = b"\1" * length
        data = binary[start:start + length]
        if number in images:
            import io
            from PIL import Image
            with Image.open(io.BytesIO(data)) as picture:
                rgba = picture.convert("RGBA")
                data = b"pixels %d %d " % rgba.size + rgba.tobytes()
        digest.update(b"view %d %d\0" % (number, len(data)) + data)
    stray = bytes(b for b, mark in zip(binary, covered) if not mark)
    digest.update(b"gaps\0" + (b"zero" if not any(stray) else stray))
    return digest.hexdigest()


def read_manifest(path):
    with path.open(encoding="utf-8") as stream:
        result = json.load(stream)
    if not isinstance(result, dict) or not result:
        raise ValueError(f"{path}: expected nonempty path to SHA-256 mapping")
    if {Path(name).suffix for name in result} != {".glb", ".cdae"}:
        raise ValueError(f"{path}: need both a generated GLB and a baked CDAE")
    if any(not isinstance(h, str) or not re.fullmatch(r"[0-9a-f]{64}", h) for h in result.values()):
        raise ValueError(f"{path}: invalid storefront artifact digest")
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("linux", type=Path)
    cli.add_argument("windows", type=Path)
    args = cli.parse_args()
    try:
        linux = read_manifest(args.linux)
        windows = read_manifest(args.windows)
    except (OSError, ValueError) as exc:
        cli.exit(1, f"Storefront byte parity unavailable: {exc}\n")
    differences = [f"{key}: Linux={linux.get(key, 'missing')} Windows={windows.get(key, 'missing')}"
                   for key in sorted(linux.keys() | windows.keys()) if linux.get(key) != windows.get(key)]
    if differences:
        cli.exit(1, "Storefront byte parity failed:\n" + "\n".join(differences) + "\n")
    print(f"Storefront byte parity verified: {len(linux)} matching GLB/CDAE files")


if __name__ == "__main__":
    main()
