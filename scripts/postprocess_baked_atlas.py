"""Post-process a baked 4096x4096 RGBA atlas:
1. Rasterize UV-island polygons from uv_tris_json into an exact UV-island mask.
2. Build inpaint mask from:
   - alpha < 128 inside UV islands (missed rays against 2022 m. photomesh)
   - dark LAB outliers (L < 50 in OpenCV 0..255 LAB surrounded by bright L_nb > 110)
   Dilate mask by 3px and run cv2.inpaint(..., 8, cv2.INPAINT_TELEA).
3. Apply mild S-curve shadow deepening + 1.18 contrast + 1.20 saturation,
   and save opaque RGB PNG (.color.png) for texconv -f BC7_UNORM_SRGB -srgb.
"""
import json
import sys

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance


def build_uv_mask(uv_tris_path, width, height):
    with open(uv_tris_path, encoding="utf-8") as f:
        uv_tris = json.load(f)
    mask_img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(mask_img)
    for tri in uv_tris:
        # Blender UV v=0 is bottom; PIL y=0 is top
        pts = [(u * width, (1.0 - v) * height) for u, v in tri]
        draw.polygon(pts, fill=255)
    return np.asarray(mask_img, dtype=np.uint8)


def apply_scurve(rgb_u8):
    x = np.arange(256, dtype=np.float32) / 255.0
    # Mild S-curve: deepens shadows slightly while preserving midtones/highlights
    y = x - 0.045 * np.sin(2.0 * np.pi * x)
    lut = np.clip(np.round(y * 255.0), 0, 255).astype(np.uint8)
    return lut[rgb_u8]


def main():
    if len(sys.argv) < 4:
        raise SystemExit("Usage: postprocess_baked_atlas.py <raw_rgba_png> <uv_tris_json> <out_color_png>")
    raw_png, uv_tris_json, out_png = sys.argv[1], sys.argv[2], sys.argv[3]

    bgra = cv2.imread(raw_png, cv2.IMREAD_UNCHANGED)
    if bgra is None:
        raise RuntimeError(f"Failed to read {raw_png}")
    h, w = bgra.shape[:2]

    uv_mask = build_uv_mask(uv_tris_json, w, h)
    uv_island = uv_mask > 128

    if bgra.ndim == 3 and bgra.shape[2] == 4:
        alpha = bgra[:, :, 3]
        bgr = bgra[:, :, :3]
        alpha_miss = uv_island & (alpha < 128)
    else:
        bgr = bgra
        alpha_miss = uv_island & (bgr[:, :, 0] < 8) & (bgr[:, :, 1] < 8) & (bgr[:, :, 2] < 8)

    # Detect dark charcoal/occluded mismatch outliers inside bright UV islands
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_chan = lab[:, :, 0]
    l_nb = cv2.blur(l_chan.astype(np.float32), (31, 31))
    dark_outlier = uv_island & (~alpha_miss) & (l_chan < 50) & (l_nb > 110)

    inpaint_bin = (alpha_miss | dark_outlier).astype(np.uint8) * 255
    n_alpha_miss = int(np.count_nonzero(alpha_miss))
    n_dark = int(np.count_nonzero(dark_outlier))
    n_island = max(1, int(np.count_nonzero(uv_island)))

    if n_alpha_miss + n_dark > 0:
        kernel = np.ones((3, 3), dtype=np.uint8)
        inpaint_dilated = cv2.dilate(inpaint_bin, kernel, iterations=1)
        bgr = cv2.inpaint(bgr, inpaint_dilated, 8, cv2.INPAINT_TELEA)

    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    rgb = apply_scurve(rgb)
    im = Image.fromarray(rgb, mode="RGB")
    im = ImageEnhance.Contrast(im).enhance(1.18)
    im = ImageEnhance.Color(im).enhance(1.20)
    im.save(out_png, format="PNG")

    print(
        f"[postprocess] {out_png}: uv_px={n_island:,}, alpha_miss={n_alpha_miss:,} "
        f"({100.0 * n_alpha_miss / n_island:.2f}%), dark_outlier={n_dark:,} "
        f"({100.0 * n_dark / n_island:.2f}%), s-curve+contrast=1.18+sat=1.20"
    )


if __name__ == "__main__":
    main()
