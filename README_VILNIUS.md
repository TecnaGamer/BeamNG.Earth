# Vilnius for BeamNG.Earth

A custom Vilnius, Lithuania enhancement suite for **BeamNG.Earth** featuring 1 m Geoportal.lt LiDAR terrain, real-time 2-tier `Pastatai_3D` + `Vilnius_mesh_2022` building streaming, differentiated Old Town cobblestone / Gedimino pr. smooth paver road surfaces, Baltasis tiltas footbridge support, VVT bus/trolleybus traffic zones, and an optional 16 GB-RAM-safe offline Blender Cycles batch baker.

---

## Quick Start

1. **Clone / copy this workspace** alongside `BeamNG.Earth` and BeamNG.drive.
2. **Run [`vilnius_manager.bat`](vilnius_manager.bat)** — the single all-in-one menu for setup, data downloads, and launching:
   - `[5]` **First-Time Python Setup** (creates `venv/` and installs `requirements-vilnius.txt`)
   - `[6]` **Check Status & Prerequisites** (verifies `venv`, `texconv.exe`, `Pastatai_3D`, `Vilnius_mesh_2022`, and LiDAR DTM)
   - `[2]` **Download Vilnius 3D Buildings (`Pastatai_3D`)**
   - `[3]` **Selective LiDAR 1 m DTM Downloader**
   - `[1]` **Start BeamNG.Earth Server** (50 GB cache, `BNGE_BUDGET=lean`, `--deshadow off`, live 2-tier streamer)

---

## Required Data & Tools (No API Keys Needed!)

All Vilnius geospatial sources are **public open data** — no paid API keys are required:

| Component | Source | Where to Place / How to Get |
| :--- | :--- | :--- |
| **DirectXTex `texconv.exe`** | [github.com/microsoft/DirectXTex/releases](https://github.com/microsoft/DirectXTex/releases) | Place `texconv.exe` in `tools/texconv.exe` (encodes `BC1_UNORM_SRGB` `.color.dds` textures). |
| **Vilnius 3D Buildings (`Pastatai_3D`)** | `opencity.idvilnius.lt` (`Hosted/Pastatai_3D/SceneServer/layers/0`) | Run `vilnius_manager.bat` → `[2]`. Downloads existing LoD2/LoD3 buildings only (no `Vizija_3D` / proposals). |
| **Vilnius 2022 Photomesh (`Vilnius_mesh_2022`)** | `opencity.idvilnius.lt` (`3D/Vilnius_mesh_2022/SceneServer/layers/0`) | Fetched automatically on-demand as you drive into `data/lithuania/i3s_vilnius/`. |
| **Lithuania 1 m LiDAR DTM (`Lidar_DR_LT`)** | [geoportal.lt](https://www.geoportal.lt/) (`Lidar_DR_LT` M1:10000 sheet index) | Place `LiDAR_lapai_URL.csv` in `data/lithuania/raw/`, then run `vilnius_manager.bat` → `[3]` to selectively download sheets. |
| **Blender 3.2.2** *(Optional)* | [blender.org](https://www.blender.org/download/releases/3-2/) | Only needed if you want to run the offline static Cycles baker (`vilnius_manager.bat` → `[4]`). |

---

## Key Features Included
- **Non-blocking 2-tier building streamer (`BeamNG.Earth/server/pastataibld.py`):** Returns instant Tier-1 `Pastatai_3D` PBR buildings (`< 400 ms`) while baking Tier-2 `Vilnius_mesh_2022` photomesh atlases (`1024`/`2048` `BC1_UNORM_SRGB`) in a single background thread into `cache/facades_stream/` (`~10 ms` warm hits).
- **Road surface differentiation (`roads.py` & `surface.py`):** Smooth pavers (`italy_sidewalk_tiles` / `ASPHALT_OLD`) on Gedimino pr., bumpy cobblestones (`italy_cobblestone` / `COBBLESTONE`) on Old Town streets (Pilies, Didžioji, Vokiečių, Šv. Jono g.), and red brick (`bne_sidewalk_brick`).
- **Baltasis tiltas footbridge fix (`footbridges.py`):** Lifts arched/river footbridge approaches cleanly over embankment ramps.
- **Vilnius VVT traffic (`vilniusbus.lua`):** Spawns `LTBUS*` skins in Vilnius while keeping trolleybuses (`LTBUS2`) inside the inner trolleybus zone.
- **16 GB RAM & 50 GB cache tuning (`run_vilnius.bat`):** `BNGE_BUDGET=lean`, `--cache-cap 50`, `BNE_REVISIT_MB=20000`, `--deshadow off`.

---

## Maintenance & AI Handover Docs
Detailed architecture, invariants, and verification commands are documented in:
- [`skill.md`](skill.md)
- `BeamNG.Earth/.agents/skills/vilnius-realtime-streamer/SKILL.md`
- `BeamNG.Earth/.agents/skills/vilnius-offline-bake-pipeline/SKILL.md`
- `BeamNG.Earth/.agents/skills/vilnius-road-surfaces/SKILL.md`
- `BeamNG.Earth/.agents/skills/vilnius-mod-sync-and-guardrails/SKILL.md`
