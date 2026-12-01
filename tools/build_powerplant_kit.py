"""build_powerplant_kit.py SOURCE: the generic power plant kit's shapes (the halls, boilers, towers, chimneys ... the
server's earthfast pp_layout places for a plant nothing of which is mapped: server/powerplants.py, the mod's
powerplants.lua) from devo343's Earth Power Plants add-on (its generated models and textures, used with the author's
permission, 2026-11-27; their generator is the add-on's source/build_assets.py).

    python3 tools/build_powerplant_kit.py ~/bnge-tests/pr1580src/nested/epp/levels/beamng_earth/art/shapes/earthPowerPlants
    python3 tools/mod_textures_dds.py mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/power_plants/kit/*.png

What it does: copies the kit's DAE (not the add-on's billows, pylons and wires: plumes.lua has its own billows, the
server's power lines draw the real pylons) as bne_pp_<name>.dae, its materials renamed bne_pp_* (one namespace with
ours), and the textures they use; writes the folder's main.materials.json naming them. The textures are PNG here:
tools/mod_textures_dds.py (run after this, as for every build tool) turns them into the mod's lossless sources and
rewrites the materials to the DDS the installer encodes (the engine's run-time cooking of a PNG has deadlocked the game:
memory pmtiles-freeze). Each DAE is checked to be plain COLLADA geometry (no images, no external references)."""
import json
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "mod", "beamng_earth", "levels", "beamng_earth", "art", "shapes", "beamngEarth", "power_plants",
                   "kit")
VFS = "/levels/beamng_earth/art/shapes/beamngEarth/power_plants/kit/"
SHAPES = ("tower", "stack", "hall", "boiler", "esp", "cells", "hrsg", "dome", "aux", "fgd", "coalyard", "conveyor",
          "duct", "tank", "switchyard", "light")
BAD = re.compile(r"<image|init_from|<extra|<script|xlink|href=\"(?!#)", re.I)


def main(src):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(src, "main.materials.json"), encoding="utf-8") as f:
        mats = json.load(f)
    used = set()
    for base in SHAPES:
        for suffix in ("", "_old"):
            name = f"epp_{base}{suffix}.dae"
            path = os.path.join(src, name)
            if not os.path.exists(path):
                continue
            text = open(path, encoding="ascii").read()
            if BAD.search(text):
                sys.exit(f"{name}: not plain geometry")
            used |= set(re.findall(r'<material id="(epp_[a-z0-9_]+)"', text))
            text = re.sub(r"\bepp_", "bne_pp_", text)
            with open(os.path.join(OUT, f"bne_pp_{base}{suffix}.dae"), "w", encoding="ascii", newline="\n") as f:
                f.write(text)
    out = {}
    for m in sorted(used):
        if m not in mats:
            sys.exit(f"material {m} is not in the add-on's materials")
        v = json.loads(json.dumps(mats[m]))
        new = "bne_pp_" + m[4:]
        v["name"], v["mapTo"] = new, new
        v.pop("persistentId", None)
        for st in v.get("Stages", []):
            for k, val in list(st.items()):
                if isinstance(val, str) and val.endswith(".png"):
                    png = os.path.basename(val)
                    dst = "bne_pp_" + png[4:]
                    shutil.copyfile(os.path.join(src, png), os.path.join(OUT, dst))
                    st[k] = VFS + dst
        out[new] = v
    with open(os.path.join(OUT, "main.materials.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, indent=1, sort_keys=True)
        f.write("\n")
    print(len(os.listdir(OUT)), "files in", OUT)


if __name__ == "__main__":
    main(sys.argv[1])
