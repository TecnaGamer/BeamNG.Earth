"""Replay a WorldLab late photo against the ordinary pre-delivery classifier.

Only private copies are written. JPEG decoding and comparisons are outside the
timed region. This tests both paths with the same RGB, not the original renderer.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import sys
import tempfile

import numpy as np
from PIL import Image

from benchmark_cip_store import measure

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import surface  # noqa: E402


def read_blob(folder, key, ext):
    if not re.fullmatch(r"[a-f0-9]{64}\." + ext, key or ""):
        raise ValueError(f"missing or invalid {ext} blob")
    data = (folder / "blobs" / key).read_bytes()
    if hashlib.sha256(data).hexdigest() != key[:64]:
        raise ValueError(f"damaged {key}")
    return data


def pairs(folder):
    pending = {}
    with (folder / "messages.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            m = row["m"]
            if row["d"] != "in" or m["type"] not in ("terrain_ready", "terrain_refresh", "block_base"):
                continue
            key = m["anchorId"], m["cx"], m["cy"]
            files = row.get("f", {})
            base = m.get("base") or ""
            if m["type"] != "block_base":
                pending.pop(key, None)
                if m.get("ter") and m.get("layers") and (not base or base.endswith("_q.jpg")):
                    pending[key] = row["t"], files.get(m["ter"])
            elif key in pending and base.endswith(".jpg") and not base.endswith("_q.jpg"):
                t, ter = pending.pop(key)
                yield key, round(row["t"] - t, 3), ter, files.get(base)


def replay(folder, ter, jpg, runs):
    import io
    raw = read_blob(folder, ter, "ter")
    rgb = np.array(Image.open(io.BytesIO(read_blob(folder, jpg, "jpg"))).convert("RGB"))
    times = []
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        src = d / "original.ter"
        src.write_bytes(raw)
        ref = d / "early.ter"
        ref.write_bytes(raw)
        expected_masks = surface.mask_names("early")
        count = surface.photo_lawns(tmp, ref.name, expected_masks, rgb)
        _, _, _, grid, _ = surface._read_ter(str(src))
        _, _, _, reference, _ = surface._read_ter(str(ref))
        changed = grid != reference
        touched = {int(i) for i in set(grid[changed]) | set(reference[changed])}
        info = dict(ter=src.name, layers=surface.write_masks(grid, tmp, "original", south_first=True))
        for i in range(runs):
            names = f"late_{i}.png", f"late_{i}.ter"
            result = []
            times.append(measure(lambda: result.append(surface.photo_revision(tmp, dict(info), names, rgb))))
            out = result[0]
            if not count:
                if out is not None or (d / names[1]).exists():
                    raise ValueError("unchanged material grid was republished")
                continue
            name, layers, n = out
            if n != count or (d / name).read_bytes() != ref.read_bytes() or src.read_bytes() != raw:
                raise ValueError("terrain changed or original was overwritten")
            if touched != {j for j, pair in enumerate(zip(info["layers"], layers)) if pair[0] != pair[1]}:
                raise ValueError("incorrect mask selection")
            for j in touched:
                if (d / layers[j]).read_bytes() != (d / expected_masks[j]).read_bytes():
                    raise ValueError(f"mask {j} differs")
            if surface.photo_revision(tmp, dict(ter=name, layers=layers), ("repeat.png", "repeat.ter"), rgb):
                raise ValueError("same photo triggered a second correction")
    return dict(verified=True, samples=grid.size, changed=int(changed.sum()), masks=sorted(touched),
                median={k: round(median(r[k] for r in times), 3) for k in times[0]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    rows = [dict(block=k, delay_s=delay, **replay(args.capture, ter, jpg, args.runs))
            for k, delay, ter, jpg in pairs(args.capture)]
    if not rows:
        parser.error("no graded block with a matching late JPEG")
    print(json.dumps(dict(runs=args.runs, blocks=rows), indent=2))


if __name__ == "__main__":
    main()
