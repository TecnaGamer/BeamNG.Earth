"""Generate shared 1024x1024 seamless PBR trim-sheet .dds textures
(albedo, normal, roughness) for all materials in vilnius_classifier.MATERIAL_CATALOG.
"""
import os
import sys

import numpy as np
from scipy import ndimage

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
SERVER_DIR = os.path.join(ROOT_DIR, "BeamNG.Earth", "server")
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(0, SERVER_DIR)

import imagery
import vilnius_classifier as vc

OUT_TEX_DIR = (
    r"K:\SteamLibrary\steamapps\common\beamNG.drive.mods\current\mods\unpacked"
    r"\beamng_earth\levels\beamng_earth\art\shapes\vilnius_lod2\textures"
)
SIZE = 1024


def tile_noise(seed, scale_px=16, amp=0.06):
    rng = np.random.default_rng(seed)
    small = rng.normal(0.0, 1.0, (SIZE // scale_px, SIZE // scale_px)).astype(np.float32)
    up = ndimage.zoom(small, scale_px, order=1, mode="wrap")[:SIZE, :SIZE]
    fine = rng.normal(0.0, 0.35, (SIZE, SIZE)).astype(np.float32)
    return (up + fine) * amp


def height_to_normal(h_map, strength=3.0):
    gx = (np.roll(h_map, -1, axis=1) - np.roll(h_map, 1, axis=1)) * strength
    gy = (np.roll(h_map, -1, axis=0) - np.roll(h_map, 1, axis=0)) * strength
    nz = np.ones_like(h_map)
    norm = np.sqrt(gx * gx + gy * gy + nz * nz)
    nx = (-gx / norm) * 0.5 + 0.5
    ny = (-gy / norm) * 0.5 + 0.5
    nz_c = (nz / norm) * 0.5 + 0.5
    rgb = np.stack((nx, ny, nz_c), axis=-1)
    return np.clip(rgb * 255.0, 0, 255).astype(np.uint8)


def make_facade(kind, seed):
    """Build (albedo_u8, height_f32, rough_f32) for wall trim sheets (1024px = ~2 floors x 6m)."""
    h = np.full((SIZE, SIZE), 0.55, dtype=np.float32) + tile_noise(seed, 32, 0.03)
    rough = np.full((SIZE, SIZE), 0.85, dtype=np.float32)

    if kind in ("panel_5f", "panel_9f", "panel_12f"):
        base = np.full((SIZE, SIZE, 3), 212.0, dtype=np.float32)
        # Vertical & horizontal concrete panel seams
        cols = 4 if kind == "panel_5f" else (4 if kind == "panel_9f" else 3)
        rows = 2
        cw, ch = SIZE // cols, SIZE // rows
        for c in range(cols):
            x0 = c * cw
            base[:, max(0, x0 - 3) : min(SIZE, x0 + 3)] *= 0.72
            h[:, max(0, x0 - 3) : min(SIZE, x0 + 3)] -= 0.25
        for r in range(rows):
            y0 = r * ch
            base[max(0, y0 - 4) : min(SIZE, y0 + 4), :] *= 0.70
            h[max(0, y0 - 4) : min(SIZE, y0 + 4), :] -= 0.25

        # Windows / loggias inside each panel
        for r in range(rows):
            for c in range(cols):
                x0, y0 = c * cw, r * ch
                # Window opening
                wx0, wx1 = x0 + int(cw * 0.20), x0 + int(cw * 0.80)
                wy0, wy1 = y0 + int(ch * 0.18), y0 + int(ch * 0.68)
                if kind == "panel_9f" and c == 1:
                    # Stairwell vertical strip
                    wx0, wx1 = x0 + int(cw * 0.30), x0 + int(cw * 0.70)
                    wy0, wy1 = y0 + int(ch * 0.06), y0 + int(ch * 0.94)
                # Frame
                base[wy0 - 6 : wy1 + 6, wx0 - 6 : wx1 + 6] = [195, 195, 192]
                h[wy0 - 6 : wy1 + 6, wx0 - 6 : wx1 + 6] += 0.12
                # Glass pane
                base[wy0:wy1, wx0:wx1] = [44, 54, 66]
                h[wy0:wy1, wx0:wx1] -= 0.22
                rough[wy0:wy1, wx0:wx1] = 0.16
                # Mullion cross
                mx = (wx0 + wx1) // 2
                base[wy0:wy1, mx - 3 : mx + 3] = [175, 175, 172]
                rough[wy0:wy1, mx - 3 : mx + 3] = 0.65
                # Balcony/loggia slab on 5f/9f/12f
                if kind in ("panel_5f", "panel_12f") or c in (0, 2):
                    by0, by1 = y0 + int(ch * 0.68), y0 + int(ch * 0.92)
                    base[by0:by1, wx0 - 8 : wx1 + 8] = [178, 176, 172]
                    h[by0:by1, wx0 - 8 : wx1 + 8] += 0.22
                    rough[by0:by1, wx0 - 8 : wx1 + 8] = 0.90

    elif kind == "oldtown_plaster":
        base = np.full((SIZE, SIZE, 3), 228.0, dtype=np.float32)
        rows, cols = 2, 3
        cw, ch = SIZE // cols, SIZE // rows
        # Cornice bands
        for r in range(rows):
            y0 = r * ch
            base[y0 : y0 + 14, :] = [210, 206, 198]
            h[y0 : y0 + 14, :] += 0.20
            for c in range(cols):
                x0 = c * cw
                wx0, wx1 = x0 + int(cw * 0.26), x0 + int(cw * 0.74)
                wy0, wy1 = y0 + int(ch * 0.20), y0 + int(ch * 0.76)
                base[wy0 - 8 : wy1 + 8, wx0 - 8 : wx1 + 8] = [240, 236, 228]
                h[wy0 - 8 : wy1 + 8, wx0 - 8 : wx1 + 8] += 0.16
                base[wy0:wy1, wx0:wx1] = [48, 56, 64]
                h[wy0:wy1, wx0:wx1] -= 0.20
                rough[wy0:wy1, wx0:wx1] = 0.14
                mx, my = (wx0 + wx1) // 2, (wy0 + wy1) // 2
                base[wy0:wy1, mx - 3 : mx + 3] = [230, 226, 218]
                base[my - 3 : my + 3, wx0:wx1] = [230, 226, 218]

    elif kind == "glass_curtain":
        base = np.full((SIZE, SIZE, 3), 68.0, dtype=np.float32)
        base[:, :, 0] = 52.0
        base[:, :, 1] = 70.0
        base[:, :, 2] = 86.0
        rough[:] = 0.10
        rows, cols = 2, 6
        cw, ch = SIZE // cols, SIZE // rows
        # Spandrel bands
        for r in range(rows):
            y0 = r * ch
            base[y0 : y0 + int(ch * 0.22), :] = [42, 48, 56]
            rough[y0 : y0 + int(ch * 0.22), :] = 0.28
            h[y0 : y0 + int(ch * 0.22), :] += 0.08
        # Aluminum mullions
        for c in range(cols):
            x0 = c * cw
            base[:, max(0, x0 - 5) : min(SIZE, x0 + 5)] = [148, 154, 160]
            rough[:, max(0, x0 - 5) : min(SIZE, x0 + 5)] = 0.38
            h[:, max(0, x0 - 5) : min(SIZE, x0 + 5)] += 0.15

    else:  # urban_masonry
        base = np.full((SIZE, SIZE, 3), 214.0, dtype=np.float32)
        rows, cols = 2, 4
        cw, ch = SIZE // cols, SIZE // rows
        for r in range(rows):
            y0 = r * ch
            for c in range(cols):
                x0 = c * cw
                wx0, wx1 = x0 + int(cw * 0.22), x0 + int(cw * 0.78)
                wy0, wy1 = y0 + int(ch * 0.22), y0 + int(ch * 0.72)
                base[wy0 - 5 : wy1 + 5, wx0 - 5 : wx1 + 5] = [188, 186, 182]
                h[wy0 - 5 : wy1 + 5, wx0 - 5 : wx1 + 5] += 0.10
                base[wy0:wy1, wx0:wx1] = [50, 58, 66]
                h[wy0:wy1, wx0:wx1] -= 0.18
                rough[wy0:wy1, wx0:wx1] = 0.16

    n = tile_noise(seed + 100, 16, 10.0)
    base = np.clip(base + n[:, :, None], 0, 255).astype(np.uint8)
    nrm = height_to_normal(h, strength=4.0)
    r_u8 = np.clip(np.repeat(rough[:, :, None], 3, axis=2) * 255.0, 0, 255).astype(np.uint8)
    return base, nrm, r_u8


def make_roof(kind, seed):
    """Build (albedo_u8, normal_u8, rough_u8) for roof trim sheets."""
    h = np.full((SIZE, SIZE), 0.5, dtype=np.float32) + tile_noise(seed, 16, 0.04)
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    if kind == "clay_tile":
        base = np.full((SIZE, SIZE, 3), [158, 72, 48], dtype=np.float32)
        wave = 0.08 * np.sin(xx * (2.0 * np.pi / 32.0)) + 0.06 * ((yy % 48) / 48.0)
        h += wave.astype(np.float32)
        base *= (0.88 + 0.22 * ((yy % 48) < 42))[:, :, None]
        rough = np.full((SIZE, SIZE), 0.78, dtype=np.float32)
    elif kind == "metal_seam":
        base = np.full((SIZE, SIZE, 3), [82, 92, 96], dtype=np.float32)
        seam = (xx % 64) < 5
        h[seam] += 0.25
        base[seam] *= 0.80
        rough = np.full((SIZE, SIZE), 0.42, dtype=np.float32)
    elif kind == "slate_sheet":
        base = np.full((SIZE, SIZE, 3), [98, 102, 106], dtype=np.float32)
        wave = 0.07 * np.sin(xx * (2.0 * np.pi / 24.0))
        h += wave.astype(np.float32)
        rough = np.full((SIZE, SIZE), 0.82, dtype=np.float32)
    else:  # flat_membrane
        base = np.full((SIZE, SIZE, 3), [66, 68, 72], dtype=np.float32)
        seam = ((yy % 128) < 3) | ((xx % 256) < 2)
        base[seam] *= 0.82
        h[seam] += 0.05
        rough = np.full((SIZE, SIZE), 0.90, dtype=np.float32)

    n = tile_noise(seed + 200, 16, 8.0)
    base = np.clip(base + n[:, :, None], 0, 255).astype(np.uint8)
    nrm = height_to_normal(h, strength=3.5)
    r_u8 = np.clip(np.repeat(rough[:, :, None], 3, axis=2) * 255.0, 0, 255).astype(np.uint8)
    return base, nrm, r_u8


def main():
    os.makedirs(OUT_TEX_DIR, exist_ok=True)
    kind_map = {
        "vilnius_panel_5f": ("facade", "panel_5f"),
        "vilnius_panel_9f": ("facade", "panel_9f"),
        "vilnius_panel_12f": ("facade", "panel_12f"),
        "vilnius_wall_oldtown_plaster": ("facade", "oldtown_plaster"),
        "vilnius_wall_glass_curtain": ("facade", "glass_curtain"),
        "vilnius_wall_urban_plaster": ("facade", "urban_masonry"),
        "vilnius_roof_clay_tile": ("roof", "clay_tile"),
        "vilnius_roof_metal_seam": ("roof", "metal_seam"),
        "vilnius_roof_flat_dark": ("roof", "flat_membrane"),
        "vilnius_roof_slate": ("roof", "slate_sheet"),
    }
    count = 0
    for idx, (mat_name, spec) in enumerate(vc.MATERIAL_CATALOG.items()):
        cat, sub = kind_map[mat_name]
        alb, nrm, rgh = make_facade(sub, idx * 17 + 1) if cat == "facade" else make_roof(sub, idx * 17 + 1)
        prefix = spec["map_prefix"].replace("/", os.sep)
        for suffix, img_arr in (("albedo", alb), ("normal", nrm), ("roughness", rgh)):
            out_path = os.path.join(OUT_TEX_DIR, f"{prefix}_{suffix}.dds")
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            imagery.write_dds(out_path, img_arr)
            count += 1
        print(f"[trim] {mat_name:30s} -> {spec['map_prefix']}_(albedo|normal|roughness).dds")
    print(f"[trim] Generated {count} DDS files in {OUT_TEX_DIR}")


if __name__ == "__main__":
    main()
