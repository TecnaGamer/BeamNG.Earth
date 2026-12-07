---
name: vilnius-mod-sync-and-guardrails
description: >-
  Enforces workspace safety guardrails, mod syncing rules, read-only LiDAR paths,
  selective LiDAR downloading, 50 GB cache config, and Vilnius VVT traffic bus/trolleybus
  zones in BeamNG.Earth. Use before modifying any Lua file, vehicle mod, data/lithuania
  directory, or running deployment/build commands.
---

# Vilnius Mod Sync, Guardrails & VVT Traffic

## Strict Guardrails
1. **NEVER run `install.py`:** It wipes `K:\SteamLibrary\steamapps\common\beamNG.drive.mods\current\mods\unpacked\beamng_earth` and would destroy exported `vilnius_lod2/` `.dae`/`.dds` assets and mounted `vehicles/citybus/LTBUS*` skins.
2. **Sync Lua & Asset Edits to Both Locations:** Whenever editing mod files under `BeamNG.Earth\mod\beamng_earth\...`, apply the identical edit to `K:\SteamLibrary\steamapps\common\beamNG.drive.mods\current\mods\unpacked\beamng_earth\...`.
3. **Strictly Read-Only Terrain Directories:** NEVER modify, move, delete, or re-download `data/lithuania/raw`, `data/lithuania/terrarium`, or `data/lithuania/terrarium_parts` inside agent sessions.
4. **Never Write to Base Game or AppData:** Keep all edits inside `K:\SteamLibrary\steamapps\common\BeamNG.drive.earth\` and `K:\SteamLibrary\steamapps\common\beamNG.drive.mods\current\mods\unpacked\beamng_earth\`.

## LiDAR Selective Downloader (User-Run)
- `download_lidar.bat` + `scripts/select_lidar.py` wrap `tools_lt_lidar.py` to selectively download/convert remaining Geoportal.lt 1 m DTM sheets (`12/23` merged in `terrarium/.done_sheets.txt`, `4` converted in `terrarium_parts/lidar-1..4`, `7` southern/outer sheets remaining).
- Note for `cmd.exe`: keep `for /f` backtick commands free of nested quotes (`venv\Scripts\python.exe scripts\select_lidar.py --resolve %PICK%`).

## 50 GB Vilnius Cache & Launcher (`run_vilnius.bat`)
- Sets `BNGE_BUDGET=lean` (single recycled road worker + smaller per-process DEM/mapdata caches to keep server RAM ~1–1.5 GB on 16 GB PCs), `--cache-cap 50` (50 GB total disk cache including `blockcache`, `imagery`, `dem`, `mapdata`, `revisit`) and `BNE_REVISIT_MB=20000` (20 GB revisit packs).
- Uses `--deshadow off` for fast streaming and `BNE_VILNIUS_STREAM=1`, `BNE_VILNIUS_LOD2_STATIC=0`.

## Environment & Shell Notes
- Python interpreter: `K:\SteamLibrary\steamapps\common\BeamNG.drive.earth\venv\Scripts\python.exe` (`numpy`, `Pillow`, `scipy`, `pyproj`, `cv2`, `laspy`; no `shapely`, `matplotlib`, or `psutil`).
- Texture encoder: `K:\SteamLibrary\steamapps\common\BeamNG.drive.earth\tools\texconv.exe`.
- Windows PowerShell 5.1: use `;` instead of `&&`/`||`, and pipe multi-line Python scripts via `@' ... '@ | & "...python.exe" -`.

## Vilnius VVT Traffic Bus/Trolleybus Skins
- Skins `LTBUS`, `LTBUS2` (trolleybus), `LTBUS3`, `LTBUS4` live in `mods\unpacked\beamng_earth\vehicles\citybus\`.
- `lua/ge/extensions/beamngEarth/vilniusbus.lua` (hooked from `core.lua` on `onVehicleSpawned`, `onVehicleActiveChanged`, `onVehicleDestroyed`):
  - **Inner Vilnius trolleybus zone** (`lat 54.660..54.725`, `lon 25.210..25.335`): spawns all 4 skins including `LTBUS2`.
  - **Vilnius outskirts** (`lat 54.580..54.820`, `lon 25.000..25.500`): spawns buses only (`LTBUS`, `LTBUS3`, `LTBUS4`).
