#!/usr/bin/env python3
"""build_plume_assets.py: the power plants' steam billows (beamngEarth/plumes.lua), pre-built into the mod.

    python3 tools/build_plume_assets.py          # shapes, materials and textures into OUT (below)

Ported from devo343's "Earth Power Plants" add-on (earthPowerPlants.lua billowMesh / billowDae and the steam atlas of
source/build_assets.py), used with their written permission (confirmed by the user 2026-11-27). There the billows were
written in game to <user folder>/temp; here they are made once, seeded, and shipped (no runtime file writes).

Output (OUT = mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/power_plants/plumes/):
  bne_plume_<tag>_<age><k>.dae   POOL shapes per steam kind (tag) and age; tags n nuclear, c coal / oil / biomass towers,
                                 g gas cells, t geothermal, f flue gas (chimneys), v cold-only vapour (gas stacks); ages
                                 y young (a cauliflower head at the mouth), m rising (fraying), o bent over (sheared,
                                 torn), t the tail (a few wisps). Radius about 1 (scaled in game), +x downwind.
                                 Two detail levels: the whole billow (LOD_NEAR px and up) and its biggest puffs only
                                 (down to LOD_FAR px), named with the "_L" separator (memory dae-lod-names).
  plumes.materials.json          bne_plume_<tag>: translucent, instanceOpacity (the game fades each billow with its
                                 instanceColor alpha), one 4 x 4 atlas for all
  bne_plume_steam.color.dds      the atlas' colour (RGB; BC7 sRGB) and its opacity (one channel; BC4) ...
  bne_plume_steam_o.data.dds     ... made at install from their lossless sources (tools/mod_textures_dds.py: this tool
                                 draws PNGs and hands them to it, which writes mod/texture_sources and removes them: the
                                 game must never load a PNG, memory pmtiles-freeze)
The level loader loads every *materials.json under the level folder; plumes.lua also loads it on demand.
Everything is seeded: the same files on every run (numpy's generator, PIL's resize).
"""
import json
import math
import os
import sys

try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:
    pass
import numpy as np
from PIL import Image

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
VFS = "/levels/beamng_earth/art/shapes/beamngEarth/power_plants/plumes/"
OUT = os.path.join(ROOT, "mod", "beamng_earth", VFS.strip("/"))
MATERIALS = "plumes.materials.json"
COLOR, OPACITY = "bne_plume_steam.color", "bne_plume_steam_o.data"

POOL = 4                   # shapes per tag and age (plumes.lua M.POOL)
AGES = ("y", "m", "o", "t")
LOD_NEAR, LOD_FAR = 40, 1  # px: the whole billow from LOD_NEAR px across, its biggest puffs below (down to 1 px)
CELL_PX = 256              # atlas cell size (4 x 4 cells: 1024 x 1024)

# steam kind -> (billow style, tint, opacity) (EPP STEAM_MATS: epp_steam_n/c/g/t, epp_flue, epp_vapor)
TAGS = {
    "n": ("dense", (1.0, 1.0, 1.0), 0.95),        # nuclear: bright, dense, the biggest
    "c": ("dense", (0.95, 0.94, 0.915), 0.9),     # coal / oil / biomass towers: a shade warmer
    "g": ("wispy", (1.0, 1.0, 1.0), 0.42),        # gas cooling cells: thin, wispy, gone soon
    "t": ("wispy", (0.98, 0.985, 0.99), 0.72),    # geothermal: white wisps
    "f": ("flue", (0.80, 0.78, 0.74), 0.42),      # coal / oil / biomass chimneys: grey-buff flue gas
    "v": ("wispy", (1.0, 1.0, 1.0), 0.32),        # gas stacks: vapour, only in the cold
}

# atlas cells by group (EPP M.ATLAS_CELLS) and the mix of groups a billow's puffs take by style and age
CELLS = {"dense": (0, 1, 2, 3, 4, 5), "fray": (6, 7, 8), "torn": (9, 10, 11), "wisp": (12, 13, 14), "flue": (15,)}
CELL_MIX = {
    "dense": {"y": (("dense", 1),), "m": (("dense", 0.8), ("fray", 0.2)), "o": (("dense", 0.45), ("fray", 0.55)),
              "t": (("fray", 0.7), ("wisp", 0.3))},
    "wispy": {"y": (("fray", 0.6), ("wisp", 0.4)), "m": (("fray", 0.4), ("wisp", 0.6)), "o": (("wisp", 1),),
              "t": (("wisp", 1),)},
    "flue": {"y": (("flue", 0.6), ("fray", 0.4)), "m": (("flue", 0.5), ("torn", 0.5)),
             "o": (("torn", 0.5), ("wisp", 0.5)), "t": (("wisp", 1),)},
}
AGE_A = {"y": 0.0, "m": 0.35, "o": 0.7, "t": 1.0}


# --- EPP's seeded helpers (the same numbers as its Lua) ----------------------------------------------------------
def djb2(s):
    h = 5381
    for ch in s.encode("utf-8"):
        h = (h * 33 + ch) % 4294967296
    return h


def rng(seed):
    """EPP M.rng: a Park-Miller stream; r() in 0..1, r(a, b) in a..b."""
    s = seed % 2147483647
    if s <= 0:
        s += 2147483646
    state = [s]

    def r(a=None, b=None):
        state[0] = (state[0] * 16807) % 2147483647
        f = (state[0] - 1) / 2147483646
        if a is None:
            return f
        return a + (b - a) * f
    return r


def shape_name(tag, age, k):
    return f"bne_plume_{tag}_{age}{k}"


def lod_name(name, size):
    """A detail level's node name: the engine reads its size as the name's trailing number; a name ending in a digit
    gets the stock "_L" separator (tools/build_rail_crossing_props.lod_name; memory dae-lod-names)."""
    return f"{name}_L{size}" if name[-1:].isdigit() else f"{name}{size}"


def pick_cell(r, style, age):
    mix = CELL_MIX[style][age]
    x, acc = r(), 0.0
    for group, w in mix:
        acc += w
        if x <= acc:
            g = CELLS[group]
            return g[math.floor(r(1, len(g) + 1 - 1e-9)) - 1]
    return CELLS[mix[-1][0]][0]


def billow_puffs(style, seed, age):
    """EPP billowMesh's puffs: [(cx, cy, cz, radius, fringe)], before the shear."""
    r = rng(seed)
    a = AGE_A[age]
    puffs = []
    if style == "dense":
        # the head: a base lobe, a ring of lobes round its shoulders, smaller lobes heaped on top (cauliflower)
        puffs.append([0.0, 0.0, -0.05, 0.6 - 0.15 * a, False])
        ring = math.floor(r(5, 8) - 2 * a + 0.5)
        for k in range(1, ring + 1):
            az = (k + r(-0.3, 0.3)) / ring * 2 * math.pi
            d = r(0.32, 0.48) * (1 + 0.5 * a)
            puffs.append([d * math.cos(az) * (1 + 0.35 * a), d * math.sin(az), r(-0.15, 0.12) * (1 - a),
                          r(0.34, 0.48) * (1 - 0.15 * a), False])
        crown = math.floor(r(3, 6) * (1 - 0.6 * a) + 0.5)
        for _ in range(crown):
            az, d = r(0, 2 * math.pi), r(0, 0.3)
            puffs.append([d * math.cos(az), d * math.sin(az), r(0.3, 0.55) * (1 - 0.5 * a), r(0.26, 0.4), False])
    elif style == "flue":
        puffs.append([0.0, 0.0, 0.0, 0.55 - 0.1 * a, False])
        for _ in range(math.floor(r(4, 7) + 0.5)):
            puffs.append([r(-0.45, 0.45) * (1 + 0.6 * a), r(-0.35, 0.35), r(-0.25, 0.35) * (1 - 0.4 * a),
                          r(0.3, 0.48), False])
    else:
        for _ in range(math.floor(r(4, 7) + 0.5)):
            puffs.append([r(-0.6, 0.6) * (1 + 0.6 * a), r(-0.5, 0.5), r(-0.22, 0.25) * (1 - 0.4 * a),
                          r(0.33, 0.58) * (1 - 0.15 * a), False])
    if style != "flue" and age in ("m", "o", "t"):
        # its fringe: soft wisps round the dense core, more as it ages (the edge frays and evaporates first)
        nf = 3 if age == "m" else 5 if age == "o" else 4
        for _ in range(nf):
            az = r(0, 2 * math.pi)
            d = r(0.62, 0.9) * (1 + 0.3 * a)
            puffs.append([d * math.cos(az) * (1 + 0.3 * a), d * math.sin(az), r(-0.2, 0.35), r(0.3, 0.45), True])
    if age == "t":                                    # the tail: fewer pieces, softer
        puffs = [pf for i, pf in enumerate(puffs) if i == 0 or r() < 0.75]
    return puffs, r


def billow_mesh(tag, seed, age, far=False):
    """One billow as (positions, normals, uvs, triangles): each puff three crossed quads on one atlas cell, its
    normal half up, half out from the billow's middle (lit on top, a touch of shade on the sides). far: only the
    biggest half of the puffs (at least 3) and no fringe: the detail level for a few pixels across."""
    style = TAGS[tag][0]
    puffs, r = billow_puffs(style, seed, age)
    a = AGE_A[age]
    shear = r(0.35, 0.7) if a >= 0.7 else a * 0.3          # bent over: the top runs ahead downwind
    puffs.sort(key=lambda p: p[2])
    P, N, T, I = [], [], [], []
    keep = None
    if far:
        core = sorted((i for i, p in enumerate(puffs) if not p[4]), key=lambda i: (-puffs[i][3], i))
        keep = set(core[:max(3, (len(core) + 1) // 2)])
    for i, (px, py, pz, prr, fringe) in enumerate(puffs):
        # (each puff's random draws are taken whether it is drawn or not: both levels pick the same cells and turns)
        cx, cy, cz, pr = px + shear * pz, py, pz, prr * (1.15 + 0.25 * a)
        cell = CELLS["wisp"][math.floor(r(1, len(CELLS["wisp"]) + 1 - 1e-9)) - 1] if fringe else pick_cell(r, style, age)
        u0, v0 = (cell % 4) * 0.25, (cell // 4) * 0.25
        uv = [(u0 + 0.003, v0 + 0.003), (u0 + 0.247, v0 + 0.003), (u0 + 0.247, v0 + 0.247), (u0 + 0.003, v0 + 0.247)]
        if r() < 0.5:
            uv = [uv[1], uv[0], uv[3], uv[2]]
        ox, oy, oz = cx, cy, cz + 0.25
        ol = math.sqrt(ox * ox + oy * oy + oz * oz)
        ox, oy, oz = (ox / ol, oy / ol, oz / ol) if ol > 1e-6 else (0.0, 0.0, 1.0)
        nx, ny, nz = 0.18 * ox, 0.18 * oy, 0.92 + 0.08 * oz
        nl = math.sqrt(nx * nx + ny * ny + nz * nz)
        nx, ny, nz = nx / nl, ny / nl, nz / nl
        rot = r(0, math.pi)
        squash = 1.0 if (style == "dense" and a < 0.5) else (1 - 0.3 * a * r())
        stretch = 1 + 0.4 * a * r()                       # old ones drawn out along the wind
        if keep is not None and i not in keep:
            continue
        for j in range(3):
            an = rot + j * math.pi / 3
            dx, dy = math.cos(an) * pr * stretch, math.sin(an) * pr
            nv = len(P)
            for vx, vy, vz in ((cx - dx, cy - dy, cz - pr * squash), (cx + dx, cy + dy, cz - pr * squash),
                               (cx + dx, cy + dy, cz + pr * squash), (cx - dx, cy - dy, cz + pr * squash)):
                P.append((vx, vy, vz))
                N.append((nx, ny, nz))
            T.extend(uv)
            I.append((nv, nv + 1, nv + 2))
            I.append((nv, nv + 2, nv + 3))
    return P, N, T, I


def _f(vals, nd):
    out = []
    for v in vals:
        s = f"{v:.{nd}f}".rstrip("0").rstrip(".")
        out.append("0" if s in ("-0", "") else s)
    return " ".join(out)


def _geom(gid, mesh, mat):
    P, N, T, I = mesh
    n = len(P)

    def acc(sid, cnt, names):
        return (f'<technique_common><accessor source="#{sid}-a" count="{cnt}" stride="{len(names)}">'
                + "".join(f'<param name="{x}" type="float"/>' for x in names) + "</accessor></technique_common>")
    return (f'<geometry id="{gid}"><mesh>\n'
            f'<source id="{gid}-p"><float_array id="{gid}-p-a" count="{n * 3}">{_f([c for p in P for c in p], 3)}'
            f'</float_array>{acc(gid + "-p", n, "XYZ")}</source>\n'
            f'<source id="{gid}-n"><float_array id="{gid}-n-a" count="{n * 3}">{_f([c for p in N for c in p], 3)}'
            f'</float_array>{acc(gid + "-n", n, "XYZ")}</source>\n'
            f'<source id="{gid}-uv"><float_array id="{gid}-uv-a" count="{n * 2}">{_f([c for p in T for c in p], 4)}'
            f'</float_array>{acc(gid + "-uv", n, "ST")}</source>\n'
            f'<vertices id="{gid}-v"><input semantic="POSITION" source="#{gid}-p"/></vertices>\n'
            f'<triangles count="{len(I)}" material="{mat}-mat">'
            f'<input semantic="VERTEX" source="#{gid}-v" offset="0"/>'
            f'<input semantic="NORMAL" source="#{gid}-n" offset="0"/>'
            f'<input semantic="TEXCOORD" source="#{gid}-uv" offset="0" set="0"/>'
            f'<p>{" ".join(str(i) for t in I for i in t)}</p></triangles>\n'
            f'</mesh></geometry>\n')


def billow_dae(name, mat, near, far):
    """A billow as a Collada document of one material: two detail levels, no collision (render only)."""
    geoms = _geom(f"{name}-g{LOD_NEAR}", near, mat) + _geom(f"{name}-g{LOD_FAR}", far, mat)
    nodes = "".join(
        f'<node id="{lod_name(name, size)}" name="{lod_name(name, size)}"><instance_geometry url="#{name}-g{size}">'
        f'<bind_material><technique_common><instance_material symbol="{mat}-mat" target="#{mat}-mat"/>'
        f'</technique_common></bind_material></instance_geometry></node>\n'
        for size in (LOD_NEAR, LOD_FAR))
    return f"""<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
<asset><contributor><authoring_tool>BeamNG.Earth tools/build_plume_assets.py (after devo343's Earth Power Plants)</authoring_tool></contributor>
<unit meter="1" name="meter"/><up_axis>Z_UP</up_axis></asset>
<library_effects><effect id="{mat}-fx"><profile_COMMON><technique sid="common"><lambert><diffuse><color>0.9 0.9 0.9 1</color></diffuse></lambert></technique></profile_COMMON></effect></library_effects>
<library_materials><material id="{mat}-mat" name="{mat}"><instance_effect url="#{mat}-fx"/></material></library_materials>
<library_geometries>
{geoms}</library_geometries>
<library_visual_scenes><visual_scene id="scene" name="scene">
<node id="base00" name="base00"><node id="start01" name="start01">
{nodes}</node></node>
</visual_scene></library_visual_scenes>
<scene><instance_visual_scene url="#scene"/></scene>
</COLLADA>
"""


def billow_seed(tag, age, k):
    return djb2(shape_name(tag, age, k)) + 7919 * k


def material_name(tag):
    return "bne_plume_" + tag


# --- the steam atlas (EPP build_assets.py: fbm, lobe_puff, wisp_puff, torn_puff, flue_puff, tex_steam_atlas) -------
def fbm(h, w, seed, octaves=6, base=4, persistence=0.55):
    g_rng = np.random.default_rng(seed)
    out = np.zeros((h, w), np.float32)
    amp, tot = 1.0, 0.0
    for o in range(octaves):
        gh, gw = base * 2 ** o, base * 2 ** o
        g = g_rng.random((gh, gw)).astype(np.float32)
        out += amp * np.asarray(Image.fromarray(g).resize((w, h), Image.BICUBIC))
        tot += amp
        amp *= persistence
    out /= tot
    return (out - out.min()) / (out.max() - out.min() + 1e-6)


def lobe_puff(size, seed, n_lobes=14, spread=0.22, crown=0.14, shade=0.82):
    """A cauliflower puff: round lobes, each sunlit on top (a bright rim), its underside in cool shade."""
    p_rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:size, 0:size].astype(np.float32) / size
    n = fbm(size, size, seed, octaves=7, base=3)
    n2 = fbm(size, size, seed + 99, octaves=5, base=9)
    a = np.zeros((size, size), np.float32)
    lit = np.full((size, size), shade + 0.02, np.float32)
    lobes = [(0.5, 0.56, 0.25)] + [(0.5 + p_rng.uniform(-spread, spread),
                                    0.5 + p_rng.uniform(-spread - crown, spread * 0.5),
                                    p_rng.uniform(0.09, 0.19)) for _ in range(n_lobes)]
    lobes.sort(key=lambda lo: -lo[1])          # lower lobes first: upper ones cover them
    for (lx, ly, lr) in lobes:
        d = np.sqrt((x - lx) ** 2 + (y - ly) ** 2) / lr
        d = d * (0.88 + 0.28 * (n2 - 0.5))
        la = np.clip((1.0 - d) / 0.32, 0, 1)
        la = la * la * (3 - 2 * la)
        up = np.clip(((ly - y) / lr) * 0.5 + 0.5, 0, 1)
        rim = np.clip(1 - np.abs(d - 0.8) / 0.25, 0, 1) * up
        ls = shade + (0.94 - shade) * up ** 0.7 + 0.08 * rim + 0.04 * (1 - np.clip(d, 0, 1))
        lit = lit * (1 - la) + ls * la
        a = np.maximum(a, la)
    a *= 0.72 + 0.28 * n
    r = np.sqrt((x - 0.5) ** 2 + (y - 0.5) ** 2)
    a *= np.clip((0.5 - r) / 0.08, 0, 1)
    lit += 0.05 * (n - 0.5)
    rgb = np.stack([lit * (0.975 + 0.03 * lit), lit * (0.985 + 0.015 * lit), lit * 1.01], -1)
    return np.clip(rgb, 0, 1), np.clip(a, 0, 1)


def wisp_puff(size, seed):
    """Wisps: thin stretched streaks, ragged and see-through."""
    y, x = np.mgrid[0:size, 0:size].astype(np.float32) / size
    n = fbm(size, size, seed, octaves=7, base=4)
    streak = fbm(size // 8, size, seed + 7, octaves=5, base=3)
    streak = np.asarray(Image.fromarray(streak).resize((size, size), Image.BICUBIC))
    r = np.sqrt(((x - 0.5) / 0.5) ** 2 + ((y - 0.5) / 0.32) ** 2)
    a = np.clip((1.0 - r) / 0.6, 0, 1) ** 1.5
    a *= np.clip((n * 0.6 + streak * 0.7) - 0.35, 0, 1) * 1.6
    lit = 0.80 + 0.15 * (1 - y) + 0.05 * (n - 0.5)
    return np.clip(np.stack([lit, lit, lit * 1.02], -1), 0, 1), np.clip(a, 0, 0.85)


def torn_puff(size, seed, shear=0.35):
    """A billow tearing apart downwind: lobes sheared over (the top ahead), eroded by noise into ragged edges."""
    rgb, a = lobe_puff(size, seed, n_lobes=12, spread=0.24, crown=0.08)
    y, x = np.mgrid[0:size, 0:size].astype(np.float32) / size
    sx = np.clip((x - shear * (0.5 - y)) * size, 0, size - 1).astype(int)
    yi = (y * size).astype(int)
    rgb, a = rgb[yi, sx], a[yi, sx]
    n = fbm(size, size, seed + 5, octaves=6, base=6)
    return rgb, a * np.clip((n - 0.32) * 2.2, 0, 1)


def flue_puff(size, seed):
    """Flue gas: a narrow, stringy, slightly darker core with soft edges."""
    f_rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:size, 0:size].astype(np.float32) / size
    n = fbm(size, size, seed, octaves=7, base=5)
    cx = 0.5 + 0.08 * np.sin(y * 9 + f_rng.uniform(0, 6))
    r = np.abs(x - cx) / (0.18 + 0.12 * n)
    a = np.clip(1 - r, 0, 1) ** 1.4 * np.clip((0.5 - np.abs(y - 0.5)) / 0.12, 0, 1) * (0.6 + 0.5 * n)
    lit = 0.70 + 0.12 * (1 - y) + 0.08 * (n - 0.5)
    return np.clip(np.stack([lit, lit * 0.985, lit * 0.96], -1), 0, 1), np.clip(a, 0, 0.9)


# the 16 cells by row from the image's bottom (v up): six dense heads, three fraying, three torn, three wisps, a flue
ATLAS4 = (
    ("dense", 2000, 14, 0.22, 0.14), ("dense", 2017, 16, 0.25, 0.14), ("dense", 2034, 18, 0.2, 0.18),
    ("dense", 2051, 11, 0.18, 0.10), ("dense", 2068, 20, 0.27, 0.16), ("dense", 2085, 9, 0.16, 0.08),
    ("medium", 2102, 10, 0.2, 0.06), ("medium", 2119, 12, 0.24, 0.05), ("medium", 2136, 8, 0.26, 0.04),
    ("torn", 2153, 0.35), ("torn", 2170, 0.5), ("torn", 2187, 0.25),
    ("wisp", 2204), ("wisp", 2221), ("wisp", 2238), ("flue", 2255),
)


def steam_atlas(S=CELL_PX):
    """(rgb float HxWx3, alpha float HxW) of the 4 x 4 atlas."""
    rgb = np.zeros((4 * S, 4 * S, 3), np.float32)
    al = np.zeros((4 * S, 4 * S), np.float32)
    for k, spec in enumerate(ATLAS4):
        kind = spec[0]
        if kind in ("dense", "medium"):
            c, a = lobe_puff(S, spec[1], n_lobes=spec[2], spread=spec[3], crown=spec[4])
            if kind == "medium":            # softened at its edges, not holed
                n = fbm(S, S, spec[1] + 3, octaves=6, base=4)
                yy, xx = np.mgrid[0:S, 0:S] / S
                r_ = np.sqrt((yy - 0.5) ** 2 + (xx - 0.5) ** 2)
                a = a * np.clip(1.0 - np.clip(r_ - 0.22, 0, 1) * (1.0 - n) * 3.0, 0.15, 1)
        elif kind == "torn":
            c, a = torn_puff(S, spec[1], spec[2])
        elif kind == "wisp":
            c, a = wisp_puff(S, spec[1])
        else:
            c, a = flue_puff(S, spec[1])
        row, col = k // 4, k % 4
        r0, c0 = (3 - row) * S, col * S
        rgb[r0:r0 + S, c0:c0 + S] = c
        al[r0:r0 + S, c0:c0 + S] = a
    return rgb, al


def materials():
    out = {}
    for tag, (_style, tint, op) in TAGS.items():
        name = material_name(tag)
        out[name] = {
            "name": name, "mapTo": name, "class": "Material", "version": 1.5,
            "Stages": [{"baseColorMap": VFS + COLOR + ".dds", "opacityMap": VFS + OPACITY + ".dds",
                        "baseColorFactor": [tint[0], tint[1], tint[2], 1], "opacityFactor": op,
                        "metallicFactor": 0, "roughnessFactor": 1.0, "instanceOpacity": True}, {}, {}, {}],
            "translucent": True, "translucentZWrite": False, "translucentBlendOp": "LerpAlpha",
            "doubleSided": True, "castShadows": False,
        }
    return out


def shapes():
    """{file name: Collada text} of every billow."""
    out = {}
    for tag in TAGS:
        for age in AGES:
            for k in range(1, POOL + 1):
                name = shape_name(tag, age, k)
                seed = billow_seed(tag, age, k)
                out[name + ".dae"] = billow_dae(name, material_name(tag), billow_mesh(tag, seed, age),
                                                billow_mesh(tag, seed, age, far=True))
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):                    # (a smaller pool or a renamed shape leaves nothing behind)
        if f.endswith(".dae"):
            os.remove(os.path.join(OUT, f))
    for fname, text in shapes().items():
        with open(os.path.join(OUT, fname), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    with open(os.path.join(OUT, MATERIALS), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(materials(), fh, indent=2)
        fh.write("\n")
    rgb, al = steam_atlas()
    pngs = [os.path.join(OUT, COLOR + ".png"), os.path.join(OUT, OPACITY + ".png")]
    Image.fromarray(np.clip(rgb * 255 + 0.5, 0, 255).astype(np.uint8), "RGB").save(pngs[0])
    Image.fromarray(np.clip(al * 255 + 0.5, 0, 255).astype(np.uint8), "L").save(pngs[1])
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import mod_textures_dds                     # the PNGs -> lossless sources + manifest entries; PNGs removed
    # (its prune_sources would also remove files under mod/texture_sources that no manifest entry names, such as the
    # cliff folder's README.md; this tool's two sources keep their names, so it never orphans one)
    mod_textures_dds.prune_sources = lambda: None
    mod_textures_dds.convert(pngs)
    n = len([f for f in os.listdir(OUT) if f.endswith(".dae")])
    size = sum(os.path.getsize(os.path.join(OUT, f)) for f in os.listdir(OUT))
    print(f"{n} billow shapes, {MATERIALS}: {size / 1e6:.2f} MB in {os.path.relpath(OUT, ROOT)}")


if __name__ == "__main__":
    main()
