#!/usr/bin/env python3
"""Build a standalone BeamNG asset-review ZIP without installing or changing the live game."""
import hashlib
import json
from pathlib import Path
import shutil
import zipfile

import build_tree_models as models
import modtextures
from tree_asset_audit import audit

ROOT = models.ROOT


def main():
    package = ROOT / "dist/tree-model-package"
    entries = {k: v for k, v in modtextures.manifest().items() if "/trees_europe/" in k}
    todo = modtextures.plan(entries=entries)
    keep = modtextures.reusable(str(package), todo)
    print("DDS:", modtextures.build(str(package), todo, keep=keep, threads=2))
    files = []
    art = package / models.REL
    current = {p.name for p in models.OUT.iterdir()}
    if art.exists():
        for old in art.glob('bne_tree_*'):
            if old.is_file() and old.name not in current:
                old.unlink()  # only this tool's retired model revisions in its own staging folder
    for src in sorted(models.OUT.iterdir()):
        dst = package / models.REL / src.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        files.append(dst)
    gallery = Path("lua/ge/extensions/beamngEarth/treegallery.lua")
    dst = package / gallery
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "mod/beamng_earth" / gallery, dst)
    files += [dst] + [package / rel for rel in todo]
    provenance = {
        "status": "prototype_asset_review_not_streamed_species_replacement",
        "geometry": "Original deterministic authoring: tools/build_tree_models.py",
        "original_assets_license": "MIT; see TREE_ASSETS_NOTICE.txt and LICENSE",
        "foliage": {"source": "OpenAI image_gen, generated transparent eight-cell branch atlas",
                    "generation_id": "01a22e24-bcde-7bf3-9bcf-5f0aafcace00",
                    "sha256": hashlib.sha256((ROOT / "tools/tree_assets/foliage_atlas.png").read_bytes()).hexdigest(),
                    "note": "Artistic synthesis, not a scan or botanical certification; resized to 2048x1024 for GPU DDS."},
        "bark": {"source": "https://polyhaven.com/a/bark_willow", "license": "CC0-1.0",
                 "authors": {"Dario Barresi": "Processing", "Dimitrios Savva": "Photography"},
                 "note": "Temporary orchard bark only; not species-specific bark."},
        "forest_bark": {"source": "OpenAI image_gen, four-cell oak/maple/birch/beech artistic bark atlas",
                        "sha256": hashlib.sha256((ROOT / 'tools/tree_assets/bark_atlas.png').read_bytes()).hexdigest(),
                        "note": "627px tiles downsampled to 512px DDS sources; normals and roughness artistically derived, not measured scans."},
        "limitations": ["isolated TSStatic gallery tested, streamed Forest placement pending", "no authored wind weights", "no seasonal states or fruit",
                        "no automatic species placement", "no baked imposter", "not the complete regional flora"],
    }
    (package / "tree-model-provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    instructions = (ROOT / "tools/tree_assets/MODELS.md").read_text(encoding="utf-8")
    (package / "TREE_MODELS_README.txt").write_text(instructions, encoding="utf-8")
    files += [package / "tree-model-provenance.json", package / "TREE_MODELS_README.txt"]
    for source, name in ((ROOT / 'tools/tree_assets/NOTICE.txt', 'TREE_ASSETS_NOTICE.txt'),
                         (ROOT / 'LICENSE', 'LICENSE')):
        shutil.copyfile(source, package / name)
        files.append(package / name)
    report = audit(package / models.REL)
    report_path = ROOT / 'tools/tree_assets/installed-size.json'
    report_path.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    shutil.copyfile(report_path, package / 'tree-installed-size.json')
    files.append(package / 'tree-installed-size.json')
    target = ROOT / "dist/beamng_europe_tree_models_prototype.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(files):
            info = zipfile.ZipInfo(path.relative_to(package).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, path.read_bytes())
    with zipfile.ZipFile(target) as zf:
        assert zf.testzip() is None
        print("ZIP:", target, target.stat().st_size, "bytes", len(zf.namelist()), "files")


if __name__ == "__main__":
    main()
