---
name: vilnius-realtime-streamer
description: >-
  Maintains the real-time 2-tier Pastatai_3D + pure-Python facadebake LoD streamer
  (BNE_VILNIUS_STREAM=1) for Vilnius in BeamNG.Earth. Use when editing pastataibld.py,
  buildings.py tile streaming hooks, bldfaces.lua material registration, run_vilnius.bat,
  or debugging missing textures, slope/battlement alignment, sRGB gamma, or load times.
---

# Vilnius Real-Time 2-Tier Building Streamer

Streams real Vilnius LoD2/LoD3 buildings (`Pastatai_3D`) and street-level `Vilnius_mesh_2022` photomesh textures in real time (<600 MB RAM, zero Blender) as `earthd.py` generates road tiles.

## Key Files
- Server streamer: `BeamNG.Earth/server/pastataibld.py` (`CACHE_VERSION = 5`)
- Tile hook: `BeamNG.Earth/server/buildings.py` (`road_tile`, `_exclude_vilnius_custom`)
- Lua material & trim loader: `BeamNG.Earth/mod/beamng_earth/lua/ge/extensions/beamngEarth/bldfaces.lua` (synced to unpacked mod)
- Static chunk overlap guard: `BeamNG.Earth/mod/beamng_earth/lua/ge/extensions/beamngEarth/vilniuslod2.lua` (`stream_mode`)
- Launcher: `run_vilnius.bat` (`BNE_VILNIUS_STREAM=1`, `BNE_VILNIUS_LOD2_STATIC=0`, `BNGE_BUDGET=lean`, `--cache-cap 50`, `BNE_REVISIT_MB=20000`, `--deshadow off`)
- Persistent tile atlas cache: `cache/facades_stream/` (via `BNGE_CACHE_DIR`)

## Non-Blocking 2-Tier Architecture
1. **Cold Load (Instant Tier-1, `< 400 ms`):** `build_tile()` returns clean `Pastatai_3D` geometry seated on LiDAR DTM (`-1.5 m` skirt) with our 10 shared PBR trim sheets (`vilnius_panel_5f/9f/12f`, `vilnius_wall_oldtown_plaster`, `vilnius_roof_clay_tile`, etc.) and calls `revisit.fault("pastataibld_tier1")` so `revisit` does not freeze the tile as Tier-1.
2. **Background Tier-2 Bake (`_BG_EXEC`, 2 threads):** Downloads any missing `Vilnius_mesh_2022` `L-1` `.bin`/`.jpg` resources on-demand from `manifest.json` (9,819 nodes) into `data/lithuania/i3s_vilnius/{geom,tex}/`, runs vectorized 7-point + barycentric planar projection (`5 px/m` within 65 m of roads, `2.5 px/m` roofs, `256 px` max patch), packs an adaptive `1024×1024` (`<= 45` patches) or `2048×2048` atlas, encodes `DXGI_FORMAT_BC1_UNORM_SRGB` (`.color.dds`) via `tools/texconv.exe`, and saves `.npz` + `.color.dds` to `cache/facades_stream/`.
3. **Warm Hit (`~7–11 ms`):** Subsequent loads serve the cached Tier-2 `.npz` + `.color.dds` directly.

## Critical Alignment & Engine Invariants
- **Unshifted Slope Baking:** Always bake `Vilnius_mesh_2022` against **unshifted** `Pastatai_3D` elevation (`P_bake`), and apply terrain seating (`P_out`) afterward so sloped landmarks (e.g., Gediminas' Hill) never shift textures downward.
- **Exact WGS84 XY:** Convert `Pastatai_3D` local meters using `geodesy.EnuFrame(vc.ORIGIN_LAT, vc.ORIGIN_LON, 0.0).enu_to_geodetic(...)` (not spherical `r_earth`).
- **Keep Underside Triangles:** Never cull `fn[:, 2] < -0.5` in `_assemble_and_save` — architectural soffits and overhanging cornices (Cathedral pediment, Bell Tower tiers) are visible from street level.
- **No Black Missed Edges:** Pre-fill `~hit_mask` pixels with the patch's median hit color before `cv2.inpaint(..., 6, cv2.INPAINT_TELEA)`.
- **`bldfaces.lua` v1.0 Material:** Use `createObject('Material')` with `colorMap` and standard fields only (no v1.5-only `detailNormalMap`/`detailScale` fields, which break shader binding on dynamic Lua materials).
- **`revisit.SHAPE_RE` packing:** `bld_faces` MUST return `{mat_name: {"texture": f"{vfs_dir}/{dds_name}"}}`.
- **No double-drawing:** Keep `"stream_mode": true` in `chunks_manifest.json` while `BNE_VILNIUS_STREAM=1`.

## Verification
Run `pastataibld.build_tile(...)` on Cathedral Square (`geobox(74741, 41655)`) or Gediminas' Tower (`geotiles.tile_of(54.68671, 25.29130, 17)`) with `sync_bake=True` and `sync_bake=False`:
1. Cold non-blocking call returns Tier-1 in `< 0.5 s` (`faces=None`).
2. Background/sync Tier-2 emits `.color.dds` (`DXGI_FMT == 72`), matches `revisit.SHAPE_RE`, and warm reload takes `~10 ms`.
