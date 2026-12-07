---
name: vilnius-beamng-buildings
description: Project handover overview and architecture for the Vilnius BeamNG.Earth setup (real-time 2-tier Pastatai_3D + photomesh streamer, offline LoD2 batch builder, selective LiDAR downloader, road surface differentiation, VVT traffic, and 50 GB cache).
---

# Vilnius BeamNG.Earth — Project Handover Guide

## Specialized Maintenance Skills (Read First)
Detailed runbooks, invariants, and verification commands live in `BeamNG.Earth/.agents/skills/`:
1. `vilnius-realtime-streamer/SKILL.md` — Non-blocking 2-tier `Pastatai_3D` + pure-Python `Vilnius_mesh_2022` streamer (`pastataibld.py`, `buildings.py`, `bldfaces.lua`, `vilniuslod2.lua`, `run_vilnius.bat`).
2. `vilnius-offline-bake-pipeline/SKILL.md` — 16 GB-RAM-safe headless Blender Cycles batch builder (`scripts/vilnius_batch_pipeline.py`, `vilnius_builder.bat`, `BC1_UNORM_SRGB`, adaptive `2048`/`1024` atlases).
3. `vilnius-road-surfaces/SKILL.md` — Road surface differentiation (`roads.py`, `surface.py`: `italy_sidewalk_tiles` for Gedimino pr. smooth pavers, `italy_cobblestone` for Old Town cobbles, `bne_sidewalk_brick` for bricks, drawn even with `ROADS_IN_GROUND=1`).
4. `vilnius-mod-sync-and-guardrails/SKILL.md` — Never run `install.py`, always sync Lua to both repo and unpacked mod, keep `data/lithuania/{raw,terrarium,terrarium_parts}` strictly read-only, `download_lidar.bat`, `50 GB` cache, and VVT `LTBUS*` traffic zones.

## Current Active Setup
- **Launch game server:** `run_vilnius.bat` (`BNE_VILNIUS_STREAM=1`, `BNE_VILNIUS_LOD2_STATIC=0`, `--cache-cap 50`, `BNE_REVISIT_MB=20000`, `--deshadow off`).
- **Building data:** `data/lithuania/pastatai_3d/` (7,920 existing LoD2/LoD3 buildings, zero `Vizija_3D`/under-construction) + `data/lithuania/i3s_vilnius/manifest.json` (9,819 `Vilnius_mesh_2022` `L-1` nodes fetched on-demand).
- **LiDAR 1 m DTM:** `data/lithuania/terrarium/` (12/23 sheets merged; run `download_lidar.bat` to selectively fetch remaining sheets).
- **Offline static builder (optional):** `vilnius_builder.bat` (`scripts/vilnius_batch_pipeline.py`). To switch from live streaming to static `.dae` chunks, set `"stream_mode": false` in `chunks_manifest.json` and `BNE_VILNIUS_LOD2_STATIC=1`, `BNE_VILNIUS_STREAM=0` in `run_vilnius.bat`.
