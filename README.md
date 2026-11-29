# BeamNG.Earth

Drive the whole planet in [BeamNG.drive](https://www.beamng.com/): 1:1 scale, real elevation, real
roads and buildings, satellite colour, and the real curvature of the Earth, streamed while you drive.

**Status:** beta (`VERSION`). Tested on BeamNG.drive 0.40.x (Linux, Vulkan) and 0.40.3 (Steam Deck).
What is coming next: [docs/ROADMAP.md](docs/ROADMAP.md).

**Community:** [discord.gg/tgf](https://discord.gg/tgf), channel #beamng-earth: help, bug reports, servers.
You can also [report an issue](https://github.com/TecnaGamer/BeamNG.Earth/issues) or
[donate](https://ko-fi.com/tecnagamer).

## What you get

- **The world.** National lidar elevation where it exists (Mapterhorn, USGS 3DEP, HRDEM, LidarBC),
  Copernicus 30 m elsewhere; ground colour from 10 m Sentinel-2 and the map, or real orthophotos;
  roads, sidewalks, curbs and rail painted into the terrain; buildings from Overture/OpenStreetMap
  with regional styles, real heights and roofs; trees from a canopy height model; water with real
  depth; airports, racetracks, bridges and tunnels; a view distance out to the horizon.
- **Time, weather, physics.** Real sun, moon, stars and time zone; live weather from Open-Meteo
  (cloud, fog, wind, rain, snow, storms); WGS84 gravity; real seasons.
- **Driving.** A 1 km terrain block at 1 m around the car, a floating origin, streaming ahead of you,
  the stock AI on real lanes and speed limits, stock traffic and parked cars, GPS routes with
  Autodrive, a world map and an experimental 3D map.
- **Multiplayer.** BeamMP servers listed in their own BeamNG.Earth category (in testing).

Full feature list: [CHANGELOG.md](CHANGELOG.md). How it is built: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Play

1. Download your file from [Releases](https://github.com/TecnaGamer/BeamNG.Earth/releases):
   `BeamNG.Earth-<version>.exe` (Windows) or `BeamNG.Earth-<version>-x86_64.AppImage` (Linux,
   `chmod +x` it first). Windows may warn about an unsigned app: **More info → Run anyway**.
2. Run it with Steam running. A console window opens, copies the mod into the game, starts the world
   server and starts BeamNG.drive. Closing the game stops the server.
3. In the game: **Freeroam → BeamNG.Earth**. Press **M** for the world map, search a place, teleport,
   or left-click for a GPS route and **Autodrive**.

You need BeamNG.drive (Steam, tested with 0.40.x), an internet connection (the world is downloaded
while you play) and disk space for the cache (20 GB by default; **Settings → Storage** changes it).

**From the source** (Python 3.10+): unzip the project, then `python install.py` once, and
`scripts/run_server.bat` / `scripts/run_server.sh` to start the server, or `python app/launcher.py`
to start the game too. Details: [docs/QUICKSTART.md](docs/QUICKSTART.md).

**Useful switches:** `--cache-dir PATH` (cache on another drive), `--clear-cache`, `--game-dir PATH`,
`--choose-game`, `--launch direct` (without Steam), `--no-beammp`, `--no-update-check`. Run
`app/launcher.py --help` for all of them.

**Updating:** the mod tells you in game when a release is newer; download it and run it. Development
builds are published as GitHub pre-releases from the `dev` branch: newest fixes, less tested.

**Uninstalling:** delete `<BeamNG user folder>/current/mods/unpacked/beamng_earth` and the app, then the
cache (`~/.cache/beamng-earth`, or `%LOCALAPPDATA%\beamng-earth`).

## Multiplayer

BeamNG.Earth runs on [BeamMP](https://beammp.com/) servers: every player runs the app, which starts
BeamMP with the game. Servers appear in BeamMP's **BeamNG.Earth** category (players without the app do
not see them), or join by Direct Connect. Hosting: unzip
`BeamNG.Earth-BeamMP-Server-<version>.zip` (on the Releases page) into a BeamMP server folder, set
`Map = "/levels/beamng_earth/info.json"`, forward the port, start it. Docker:
`ghcr.io/tecnagamer/beamng.earth-server:<version>`.

Ask about multiplayer on the Discord, **not** the BeamMP team: this app runs beside the game, and a
BeamMP problem on a BeamNG.Earth server is almost always ours.

## Troubleshooting

- The game cannot find the server: start the app (or `scripts/run_server.bat`), wait a few seconds;
  the banner clears by itself.
- Slow first visit, blurry ground: it is downloading. Coming back is fast (cached).
- Something slow or broken: in game **Ctrl+Shift+E** (or **Ctrl+Shift+Y** for a 30 s performance
  recording) writes a report, and **Send to the developers** sends it privately after showing exactly
  what goes. The world server's log (`%LOCALAPPDATA%\beamng-earth\logs\server.log`,
  `~/.cache/beamng-earth/logs/server.log`) has the details.
- More: [docs/QUICKSTART.md](docs/QUICKSTART.md#troubleshooting).

## Privacy

Nothing is sent until you choose. The welcome page asks once about anonymous usage statistics
(player count, data-source load; optionally frame rate and hardware). In-game reports are sent only
when you click Send. Every field: [docs/TELEMETRY.md](docs/TELEMETRY.md).

## Data and credits

The repository holds code only; all map data is downloaded at runtime and cached. Imagery: national
and state orthophoto services, USDA NAIP and USGS, and Sentinel-2 (ESA WorldCover, EOX cloudless).
Elevation: Mapterhorn, AWS Terrain Tiles, Copernicus DEM for the poles, USGS 3DEP, HRDEM, LidarBC.
Roads, buildings, water and places: Overture Maps and OpenStreetMap contributors. Full list, licences
and attribution: [docs/CREDITS.md](docs/CREDITS.md); what each source contributes:
[docs/SOURCES.md](docs/SOURCES.md).

## For developers

```
app/          the launcher, the installer's pieces and the launch screen (Python)
server/       the world server (Python; the hot loops in native/earthfast, Rust)
native/       Rust: earthfast kernels, Earth Radio, weather synth, the viewer
mod/          the BeamNG.drive mod (Lua, shaders, UI)
tools/        build, packaging, tests and probes
docs/         design, quick start, hosting, credits
scripts/      the double-click starters
```

- Build the Rust module: `python tools/build_native.py` (checkout carries Linux `.abi3.so` and
  Windows `.pyd` builds). Server packages: `server/requirements.txt`.
- Tests: `python tools/run_tests.py` (or `cd server && python -m unittest discover -s tests -t tests`),
  Lua: `python tools/run_lua_tests.py`.
- Quality gate: `python tools/quality_gate.py`. Player builds: `python tools/build_app.py`. Source zip:
  `python tools/package.py`.
- Start-up benchmark: `python tools/bench_startup.py run --label x` and `compare a b`.

## License

Code: MIT ([LICENSE](LICENSE)). BeamNG.drive is a trademark of BeamNG GmbH; this is an unofficial fan
project and contains no BeamNG assets.
