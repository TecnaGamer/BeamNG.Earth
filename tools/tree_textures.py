#!/usr/bin/env python3
"""Acquire a small CC0 tree-material library, with pinned sources and offline verification.

python tools/tree_textures.py fetch
python tools/tree_textures.py build
python tools/tree_textures.py verify

Asset preparation only: no stock UV/material overrides or runtime downloads.
"""
import argparse
import hashlib
import json
from pathlib import Path
import urllib.request

from PIL import Image, ImageOps, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "assets" / "trees"
LOCK = ROOT / "tools" / "tree_assets" / "sources.json"
RAW = LIB / "raw"
OUT = ROOT / "dist" / "tree-textures"
SELECTION = ("pine_tree_01", "fir_tree_01", "bark_willow", "pine_bark")
AGENT = "BeamNG.Earth-tree-assets/0.1"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=90) as response:
        return response.read()


def api(route):
    return json.loads(get("https://api.polyhaven.com/" + route))


def pin_sources():
    """Run explicitly to select upstream files; ordinary fetches keep the existing lock."""
    records = []
    for asset in SELECTION:
        meta, files = api("info/" + asset), api("files/" + asset)
        if asset.endswith("_tree_01"):
            includes = files["blend"]["2k"]["blend"]["include"]
            chosen = []
            for name, f in includes.items():
                stem = Path(name).stem
                # Keep authored branch/bark atlases, not redundant trunk variants or displacement.
                if any(stem == f"{asset}_{part}_{channel}_2k" for part in ("bark", "twig")
                       for channel in ("diff", "alpha", "nor_gl", "rough")):
                    chosen.append((Path(name).name, f))
        else:
            chosen = [(Path(files[c]["2k"]["png"]["url"]).name, files[c]["2k"]["png"])
                      for c in ("Diffuse", "nor_gl", "Rough")]
        if not chosen:
            raise ValueError(f"No selected maps for {asset}; inspect the upstream schema")
        expected = 7 if asset.endswith("_tree_01") else 3
        if len(chosen) != expected:
            raise ValueError(f"Incomplete map set for {asset}: {len(chosen)} / {expected}")
        for name, f in sorted(chosen):
            records.append({"asset": asset, "file": name, "url": f["url"], "md5": f["md5"],
                            "size": f["size"], "authors": meta.get("authors", {}),
                            "source": "https://polyhaven.com/a/" + asset,
                            "license": "CC0-1.0", "license_url": "https://polyhaven.com/license"})
    write_json(LOCK, {"resolution": "2k", "files": records})


def records():
    return json.loads(LOCK.read_text(encoding="utf-8"))["files"]


def check_raw(record):
    path = RAW / record["file"]
    data = path.read_bytes()
    if len(data) != record["size"] or hashlib.md5(data).hexdigest() != record["md5"]:
        raise ValueError(f"Source checksum mismatch: {path}")
    with Image.open(path) as im:
        im.load()
        if max(im.size) != 2048:
            raise ValueError(f"Unexpected source dimensions: {path}: {im.size}")
    return hashlib.sha256(data).hexdigest()


def fetch():
    if not LOCK.exists():
        pin_sources()
    RAW.mkdir(parents=True, exist_ok=True)
    for r in records():
        p = RAW / r["file"]
        if p.exists():
            check_raw(r)  # fail visibly on corrupt cache; never silently trust it
            continue
        print("Download", r["file"], flush=True)
        data = get(r["url"])
        if len(data) != r["size"] or hashlib.md5(data).hexdigest() != r["md5"]:
            raise ValueError(f"Download checksum mismatch: {r['file']}")
        temp = p.with_suffix(".part")
        temp.write_bytes(data)
        temp.replace(p)
        check_raw(r)


def dx_normal(im):
    r, g, b = im.convert("RGB").split()
    return Image.merge("RGB", (r, ImageOps.invert(g), b))


def build():
    rows, generated = [], []
    for r in records():
        sha = check_raw(r)
        p = RAW / r["file"]
        name = p.stem
        # Separate alpha is preserved and also embedded in the matching colour texture.
        target = OUT / r["asset"] / p.name
        target.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(p) as src:
            im = src.copy()
        if "_nor_gl_" in name:
            im = dx_normal(im)
            target = target.with_name(p.name.replace("_nor_gl_", "_nor_dx_"))
        elif "_diff_" in name:
            alpha = RAW / p.name.replace("_diff_", "_alpha_")
            if alpha.exists():
                im = im.convert("RGBA")
                with Image.open(alpha) as mask:
                    if mask.size != im.size:
                        raise ValueError(f"Alpha size mismatch: {p.name}")
                    im.putalpha(mask.convert("L"))
            tile = Image.new("RGB", (300, 330), "#4b4b4b")
            preview = im.copy()
            preview.thumbnail((300, 300))
            tile.paste(preview, (0, 0), preview.getchannel("A") if preview.mode == "RGBA" else None)
            ImageDraw.Draw(tile).text((5, 307), r["asset"] + (" twig" if "twig" in name else " bark"))
            rows.append(tile)
        im.save(target)
        generated.append({**r, "source_sha256": sha, "output": target.relative_to(OUT).as_posix(),
                          "output_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                          "dimensions": list(im.size), "mode": im.mode})
    sheet = Image.new("RGB", (900, ((len(rows) + 2) // 3) * 330), "#252525")
    for i, tile in enumerate(rows):
        sheet.paste(tile, ((i % 3) * 300, (i // 3) * 330))
    sheet.save(OUT / "preview.jpg")
    write_json(OUT / "manifest.json", {"status": "prepared_not_integrated", "files": generated})
    print(f"Prepared {len(generated)} maps in {OUT}")


def verify():
    for r in records():
        check_raw(r)
    manifest = json.loads((OUT / "manifest.json").read_text(encoding="utf-8"))
    if len(manifest["files"]) != len(records()):
        raise ValueError("Incomplete output manifest")
    for r in manifest["files"]:
        path = OUT / r["output"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != r["output_sha256"]:
            raise ValueError(f"Output checksum mismatch: {path}")
        with Image.open(path) as im:
            im.load()
            if list(im.size) != r["dimensions"] or im.mode != r["mode"]:
                raise ValueError(f"Output image mismatch: {path}")
            if "_twig_diff_" in path.name:
                if im.mode != "RGBA" or im.getchannel("A").getextrema() != (0, 255):
                    raise ValueError(f"Missing foliage alpha: {path}")
    print(f"Verified {len(manifest['files'])} source and output maps")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pin", "fetch", "build", "verify"))
    args = parser.parse_args()
    {"pin": pin_sources, "fetch": fetch, "build": build, "verify": verify}[args.action]()
