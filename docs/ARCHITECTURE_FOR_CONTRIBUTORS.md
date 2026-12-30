# BeamNG.Earth code map

For contributors and AI agents who need to find their way around quickly. The long design record is
[ARCHITECTURE.md](ARCHITECTURE.md) (written as the project grew, so parts are historical); the CDN and backend are in
[HOSTING.md](HOSTING.md). How to contribute: [CONTRIBUTING.md](../CONTRIBUTING.md).

## The big picture

The game's Lua cannot reach the internet, so BeamNG.Earth has two halves:

- **The world server** (`server/`, Python, with the heavy work in Rust in `native/earthfast`) runs on the player's PC.
  It downloads elevation, imagery and map data, builds terrain, roads, buildings, trees and the rest in a local
  flat frame around a moving origin, caches them on disk, and streams them to the game over a local socket.
- **The mod** (`mod/beamng_earth/`, Lua and Vue) loads what the server sends as meshes, keeps a physics terrain under
  the car, moves the world origin as you drive, and blends level-of-detail changes.

The launcher (`launcher.py`, `start.py`, `install.py`) finds the game, copies the mod in, starts the server and the game.

## Where to look

| Area | Start here |
|---|---|
| Server entry point, sessions, messages | `server/earthd.py`, `server/protocol.py`, `server/protocol_table.json` |
| Rust kernels used by the server | `native/earthfast/src/` (loaded through `server/fast.py`; `fast.MIN_VERSION` is the oldest kernel version the server starts with) |
| Elevation | `server/dem.py` |
| Ground imagery and textures | `server/imagery.py` (DDS writers: `write_dds`, `write_picture_dds`) |
| Map data (Overture, OpenStreetMap) | `server/mapdata.py` |
| Roads, road facts | `server/roads.py` (`FACTS_FORMAT`) |
| Road plans and grading | `server/grading.py`, `server/plancache.py` (`PLANS_FORMAT`) |
| New road surface and bridges | `native/roadsys/` (behind `BNE_ROADSYS`) |
| Buildings, trees | `server/buildings.py`, `server/vegetation.py` |
| Downloads, rate limits, the CDN | `server/netfetch.py`, `server/cdn.py` |
| Disk cache and revisits | `server/cache.py`, `server/revisit.py` |
| Deterministic maths | `server/dnp.py`, `server/dmath.py`, `native/earthfast/src/dm.rs` |
| Updates and self-update | `server/updates.py`, `server/selfupdate.py` |
| Telemetry and reports | `server/telemetry.py`, [TELEMETRY.md](../TELEMETRY.md) |
| Mod core and connection | `mod/beamng_earth/lua/ge/extensions/beamngEarth/core.lua` |
| Mod far tiles, roads, trees | `farfield.lua`, `roads.lua`, `trees.lua` in the same folder |
| Mod settings and reports | `settings.lua`, `report.lua` in the same folder |
| Map and settings UI | `mod/beamng_earth/ui/ui-vue/mods/beamngEarth/` |
| BeamMP server plugin | `beammp/` (Lua 5.3) |
| Native world server without Python (in work, not shipped) | `native/world-server/`, `native/launcher/`, `native/elevation/`, `native/texdds/` and `transport/`, `float-cache/`, `ground-query/`, `world-host/` in `native/earthfast/`; test them with `tools/native_server_gate.py`; compare with the Python server: `tools/native_compare.py`; copied Python that changed: `tools/native_drift.py` |
| Other Rust crates | `native/<crate>/`; most `Cargo.toml` files have a one-line description |
| Data builders, packaging, test runners | `tools/` (`build_*.py`, `package.py`, `build_app.py`, `run_tests.py`, `run_lua_tests.py`, `quality_gate.py`) |
| Look at, check and measure a generated world without the game | `tools/worldlab/` ([WORLDLAB.md](WORLDLAB.md)) |
| Tests | `server/tests/` (Python), `mod/tests/` (Lua and `.mjs`), `cargo test` in each crate, but not plain: `native/earthfast` needs libpython linker flags and each crate its feature flags, so copy the `cargo` step in quality.yml (CONTRIBUTING.md, "The Rust kernels"); what CI runs: `.github/workflows/quality.yml` |

Topic notes for many features (bridges, signs, traffic, clouds, regional details) are in `docs/`. Search there for
the feature name before you start; the note often explains a choice that looks odd in the code.

## Things that span both halves

- **The protocol.** Every message field is listed in `server/protocol_table.json`.
  `server/tests/test_protocol_agreement.py` checks the server and the mod against it. A field change touches both
  sides and the table; discuss it first.
- **Cache keys and format numbers.** Many cached outputs (road plans, road facts and others) carry a format number,
  a `FORMAT`-style constant in the module that writes them. Change what the output contains and you bump it, or
  players keep the old output. Keys made with `server/revisit.py`'s `key()` also hash the server code and selected
  `BNE_*` switches, once per process, but baked packs are read without that hash. `server/tests/test_bake_formats.py` holds goldens for the
  plan and facts formats only.
- **Determinism.** The same map data must give the same plans and tiles on every platform.
  `server/tests/test_determinism.py` explains why and refuses platform maths; a call that cannot affect output
  carries a `# det-ok: <why>` comment on its line.
- **Settings and switches.** Server switches are `BNE_*` / `BNGE_*` environment variables, and many features are off
  by default behind one. In-game settings live in the mod's settings page. New features usually start off or opt-in.
