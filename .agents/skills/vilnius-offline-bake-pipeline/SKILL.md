---
name: vilnius-offline-bake-pipeline
description: >-
  Maintains the offline headless Blender Cycles raycast-bake and resumable batch
  orchestrator (scripts/vilnius_batch_pipeline.py, vilnius_builder.bat) for static
  Vilnius LoD2/LoD3 .dae chunks. Use when modifying ingestion, Cycles baking, OpenCV
  inpainting, BC1_UNORM_SRGB / BC7_UNORM_SRGB conversion, zone activation, or
  switching between static and live-stream modes.
---

# Vilnius Offline Batch Bake Pipeline

Builds static 250 m (Old Town) and 500 m (outer city) `.dae` + `.color.dds` chunks using isolated headless Blender 3.2.2 (`OPTIX`) subprocesses safe for 16 GB system RAM.

## Key Scripts
- Batch orchestrator & CLI: `scripts/vilnius_batch_pipeline.py` (user wrapper: `vilnius_builder.bat`)
- `Pastatai_3D` ingestion: `scripts/ingest_vilnius_pastatai.py`
- District & Soviet panel classifier: `scripts/vilnius_classifier.py`
- Trim sheet generator: `scripts/generate_vilnius_trim_sheets.py`
- Blender geometry + UV prep: `scripts/process_vilnius_lod2.py`
- Headless Cycles bake: `scripts/bake_vilnius_lod2_textures.py`
- OpenCV postprocess + `texconv`: `scripts/postprocess_baked_atlas.py`

## Non-Negotiable Rules
1. **Existing Buildings Only:** Only ingest `Hosted/Pastatai_3D` (`Esamos situacijos pastatai`). Reject `Vizija_3D`, proposals, permits, `osta_statusas == "22"`, and `statybos_metai > 2026`.
2. **Landmark & Corrupt Z Fixes:**
   - Fall back to mesh `z_max - z_min` when `f_8` (`geom_height`) is `0.0` (preserves Cathedral `bld_323667` and Bell Tower `bld_245314`).
   - Clamp corrupt `z = 0.0` base vertices (`z < 10.0` or `z < z_max - f8_h - 3.0`, fixing Tilto g. `bld_347389`).
3. **16 GB RAM Subprocess Isolation:** Always run each chunk in a fresh `subprocess.run()` (`--workers 1` default) so Blender memory is reclaimed by the OS between chunks. Track progress in `data/lithuania/build_state.json`.
4. **Lightweight Texture & Bake Settings:**
   - Split wall (`1.5 m`) and roof (`3.0 m`) raycast passes, `max_ray_distance = 8.0 m`, `(0,0,0,0)` alpha miss-mask.
   - `cv2.INPAINT_TELEA` (radius 8, 3 px dilation) + LAB dark-outlier check, S-curve + contrast `1.18` + saturation `1.20`, `>25%` missed-ray vanilla PBR fallback.
   - **Default lightweight format:** `BC1_UNORM_SRGB` (`dxgiFormat = 72`, 4 bpp, `.color.dds`, no alpha needed) with adaptive `--atlas-size` (`2048` for 250 m Old Town and photomesh-covered 500 m chunks, `1024` for sparse outer chunks). Optional `--dds-format BC7_UNORM_SRGB` and `--atlas-size 4096` remain available.

## Common Commands & Mode Switching
- Dry-run coverage check: `venv\Scripts\python.exe scripts/vilnius_batch_pipeline.py --dry-run`
- Activate zones for static mode: `venv\Scripts\python.exe scripts/vilnius_batch_pipeline.py --activate-zones old_town,snipiskes`
- To use static chunks in-game, ensure `"stream_mode": false` (or absent) in `chunks_manifest.json` and `BNE_VILNIUS_LOD2_STATIC=1`, `BNE_VILNIUS_STREAM=0` in `run_vilnius.bat`.
