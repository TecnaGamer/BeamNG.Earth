# Architecture

How BeamNG.Earth is put together, and why each piece is where it is. Measurements and the long
design record live in [CHANGELOG.md](../CHANGELOG.md), [docs/research/](research/) and the specs
([V1_4_SPEC.md](V1_4_SPEC.md)).

## The three programs

```
BeamNG.drive ── mod (Lua, shaders, UI) ── local socket, port 47613 ── world server (Python + Rust)
                                                                          │
                                                                     internet: DEM, imagery, Overture
                                                                          │
                                                                    download cache (disk)
```

**The mod** (`mod/beamng_earth/`) runs inside the game. The game's Lua cannot open sockets to the
internet, so the mod only reads what the server has already written: tiles as meshes, a physics
terrain block under the car, a floating origin that moves with you, and LOD blends so nothing pops.
It also carries the UI apps (status bar, map, settings pages) and the shaders.

**The world server** (`server/earthd.py`) is the engine. Around the car's origin it downloads and
caches elevation, imagery and map data, builds terrain, roads, sidewalks, buildings, trees and the
rest in one flat local frame, and streams the results as swap groups. Everything slow is batched and
run in worker processes (`blockworker.py`, `budget.py` sizes them from the memory limit).

**The launcher** (`app/launcher.py`) is the player's entry point: it copies the mod into the game,
starts the server, starts BeamNG.drive with the engine patches, and stops the server when the game
closes. `install.py` is the one-time setup (mod copy, `.venv`, packages); `start.py` is the
server-only start for a source install.

## Python and Rust

Python owns the pipeline: decisions, data sources, caching, the protocol. The hot loops are Rust, in
`native/earthfast` (a PyO3 extension, ~116k lines) and reached through `server/fast.py`:

- **Geometry**: road lanes and profiles, grading, sidewalks, curbs, bridges, tunnels, walls.
- **Terrain and imagery**: block photos, colour matching, de-shadowing, BC1/BC7 encoding, far tiles.
- **World data**: map feature indexes, building and vegetation massing, sign faces, radar.
- **Determinism**: `dm.rs` provides the maths, so every player computes the same bits (no
  platform `sin`/`exp`, no `mul_add`, no hash-order output).
- **Other crates**: `native/radio` (Earth Radio: stations, propagation, tuner), `native/weathersynth`
  (the live weather sounds), `native/viewer` (a browser view of what the server sends),
  `native/serverlist`, `native/roadsys`, `native/roadscan`.

New kernels are registered in `lib.rs`, versioned by `VERSION`, and required by the Python that calls
them (`fast.require(version, what)`): a module too old to carry one fails loudly instead of silently
falling back. Ports follow [the port skill](https://github.com/TecnaGamer/BeamNG.Earth): a production
witness captured on the clean base, the same inputs replayed through the Rust, byte equality, then the
Python deleted.

## Data flow of one tile

1. **Pose** from the mod (position, heading, speed) sets the anchor and the radius.
2. **Plan**: map features near the anchor are read (Overture's tiles first, the large files as a
   fallback), projected into the frame and simplified.
3. **Build**: roads and their grading, sidewalks, buildings, vegetation, props, signs, and the far
   terrain pieces are built from those features (in worker processes).
4. **Paint and texture**: ground photos, road surfaces, colour matching, de-shadowing, BC encoding.
5. **Stream**: a swap group is announced to the mod, which swaps it in one frame.

Each step is cached: the download cache for raw data, per-cell caches for plans, and the revisit
store for whole built areas (up to `BNE_REVISIT_MB`, 2 GB by default).

## Layout

```
app/       launcher, installer pieces, launch screen (console.py), digest cache (filehash.py)
server/    earthd.py and the pipeline modules (355 modules: one concern each)
  tests/   the unit and integration tests (unittest, one process per module)
mod/       the BeamNG.drive mod: lua/ge/extensions/beamngEarth/, shaders/, ui/, levels/
native/    Rust crates (earthfast is the one the server loads)
tools/     build (native, app, packages), tests, benchmarks, probes and one-off builders
docs/      design, quick start, hosting, credits, research notes
scripts/   the double-click starters (run_server.*, run_viewer.*)
docker/, hosting/, beammp/   server hosting and the BeamMP plugin
```

## Rules the code keeps

- **Determinism**: the same place, settings and version build the same world on every computer.
- **The game comes first**: the server's work is bounded in CPU cores, priority and memory, and backs
  off while the game loads or runs short of memory.
- **Nothing is lost**: a place you have been loads from disk; a server restart adopts the sessions the
  game still uses.
- **Offline and degraded modes are visible**: status lines say what is cached, what is degraded and
  which source did not answer.
- **No hidden traffic**: every download goes through one fetcher with per-host limits, budgets and
  circuit breakers; nothing is sent anywhere unless the player chose it (see [TELEMETRY.md](TELEMETRY.md)).

## Testing

`server/tests/` holds the server's tests, `mod/tests/` the mod's (Lua, run through `lupa`). The
quality gate (`tools/quality_gate.py`) runs the foundation modules and checks the shipped packages;
CI (`.github/workflows/quality.yml`) runs the Rust kernel tests, the radio crate on both platforms,
and the Python regressions on Linux and Windows.
