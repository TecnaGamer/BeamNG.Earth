# Native launcher

The `earth-launcher` crate contains reusable Rust launch policies and a source-only command-line executable. It uses this repository’s `earth-world` crate and the same locked `serde_json` release as `earthfast`. The existing launcher still starts the packaged application and calls the policies through `earthfast`.

From the repository root, build the native command-line tool and run its tests with

```sh
cargo test --locked --offline --manifest-path native/world-server/Cargo.toml
cargo test --locked --offline --manifest-path native/launcher/Cargo.toml
cargo test --locked --offline --manifest-path native/launcher/Cargo.toml --features shader-stamp
cargo run --locked --offline --manifest-path native/launcher/Cargo.toml -- --help
cargo run --locked --offline --manifest-path native/launcher/Cargo.toml -- --server --help
```

## Offline console language

With `cached-world`, pass `--language pl-PL` before the separator to translate the supervisor’s status lines. Selection uses the first nonempty preference from `--language`, `BNE_LANGUAGE`, the launcher's game profile, then the system locale. The profile may be explicit or an existing saved user folder with a mods directory. A server-only path after `--` does not change the language. The launcher reads `settings/cloud/settings.json` before `settings/settings.json` and recognizes community language IDs such as `ru_community` only for game settings. An unknown selection falls back to English. No preference is saved.

The build embeds the ordered manifest and six existing messages per language from the mod. The supervisor writes status to stderr and preserves the listener line on stdout. Direct launches omit the instructions to start the game manually. Child startup phases, restart explanations and diagnostic errors keep their source text.

## Direct offline game session

Build with `--features bundled-mod`. For a trusted desktop installation, an existing profile with the mod installed and a local elevation pack, run

```sh
earth-launcher --launch direct --game-dir "/absolute/path/to/BeamNG.drive" \
  --user-dir "/absolute/path/to/profile/current" --keep-mod \
  --no-update-check --no-beammp --no-gcpatch -- \
  --offline --near-visual terrain --imagery off --surface off --airports off \
  --cache-dir "/absolute/path/to/cache"
```

This experimental path uses the effective server profile and the selected game copy for this session only. Omit `--keep-mod` to prepare the adjacent mod bundle before starting the server. The launcher checks for a running game before installation and again after the server has bound its port. Only then does it start the game. Windows runs the Bin64 game with the selected renderer. Linux runs BinLinux in a new session, using the adjacent sniper runtime when installed under steamapps/common. The game must remain open for at least 20 seconds. A later exit allows time for process replacement. Closing the supervisor stops the server and leaves the game running.

The default game port is 47613. A different nonzero `--port` after the separator is passed through the game's `-bngeport` argument. Keep this port stable across server restarts. This mode does not import Steam options, change saved game preferences, check for updates, start BeamMP or load engine patches. Use the manual server for a separately started game. Direct startup from Proton, Gamescope, sandboxed Steam or custom wrappers is outside this mode.

### Linux hybrid graphics

Use `--gpu auto` (the default), `--gpu discrete` or `--gpu off` before the separator. Automatic selection uses the existing NVIDIA driver or reported video memory to choose render offload. With two Mesa devices and no memory figures, only `discrete` requests offload. A nonempty driver override such as `DRI_PRIME=0` takes precedence. In that case, or with `off`, the launcher skips device discovery.

The offline launcher applies the choice to the directly launched game and every supervised server generation. With `--no-game` only the server inherits it. A separately started game needs its own settings. The launcher writes the decision to stderr and leaves the listening address on stdout. This option does not enable GPU kernels in the server.

### Profile diagnostics

The game reports its user folder on the first connection. When a visible local directory differs from the server profile the native launcher sends that client a `user_dir_mismatch` warning with `saved: false`. The Lua adapter displays it through the game's warning and restart interfaces. Pass the indicated folder as `--user-dir` when relaunching. An explicit `--user-dir` after the separator takes precedence.

The server leaves app.json alone. Only the supervisor can save an explicit launcher cache choice. It never selects a write destination from a socket message. A matching path needs no filesystem lookup. An alternative absolute path requires a directory identity check at hello. Inaccessible paths, non-directories and Windows UNC and mapped network drives do not trigger a warning. This does not cover sandboxed profile translation.

## Offline first terrain

The optional `cached-world` feature connects the source launcher's `--server` route to a native loopback server. It supports a ticketed initial join, unpainted provisional terrain, commits, ground queries, explicit teleports, adjacent raw terrain and file release. With an active car, a map request creates just a frame. A map request before the initial join needs terrain. Returning to the car with `carback` restores a full raw block at its saved position. Only the latest successfully delivered preparation on the same connection can be committed. A failed jump leaves the current frame in place. Its on-disk source is a single pinned, processed elevation mirror. There is no network fallback. Startup does not install a mod or start the game.

Run the process test from the repository root. It creates synthetic cache files, starts the launcher with a private profile, connects two clients and verifies every byte of the Torque terrain against dev. It also checks a missing tile, a ground sample after commit, ticket ownership and graceful shutdown.

```sh
cargo test --locked --manifest-path native/launcher/Cargo.toml --features cached-world --test cached_join
```

To use an existing offline cache, set `--cache-dir` to the game server cache. The launcher reads up to 256 KiB from `cdn/cdn.json`, including a stale copy when offline. It takes the enabled `dem.bngmt.release` once at startup. An explicit `BNGE_DEM_CDN` overrides that switch. It must name a pack release. A disabled switch or an invalid release cannot select an endpoint directory. Endpoint sessions require the regular answer ledger.

For example, use an existing pinned cache in a separate Linux profile.

```sh
cargo run --release --locked --manifest-path native/launcher/Cargo.toml \
  --features cached-world -- --server --offline --port 0 \
  --cache-dir "$HOME/earth-cache" --user-dir "$HOME/earth-cached-test" \
  --near-visual terrain --cells 32 --block 2048 --surface off --airports off --imagery off
```

The selected path under the cache is `dem/decoded/v5m3/<source>/g1<filters>`. The source identifier includes the pack release, class map digest for 0.0.13 and ground filter parameters. Update the Rust constants with changes to `dem._source_cache_id`, the class map or the cache generation. The optional suffixes are h for Hong Kong tiles at zoom 15 or 16, b for British Columbia lidar and n for near HRDEM. The regional switches follow `BNE_HKDTM`, `BNE_HRDEM`, `BNE_LIDARBC` and `BNE_HRDEM_NEAR`. A missing regional tile fails the job. The resolver never searches a different pack or filter directory. Automatic selection uses compressed, ground-filtered mirrors with limited recovery from original Mapterhorn files.

For a manually prepared mirror, `BNGE_PINNED_DEM` selects the directory immediately above the zoom folders. This explicit override uses a single directory for all tiles. The caller is responsible for the release and regional filter identity. For example, on Linux with Bash and a separate profile run

```sh
BNGE_PINNED_DEM=/absolute/path/to/processed-mirror \
cargo run --release --locked --manifest-path native/launcher/Cargo.toml \
  --features cached-world -- --server --offline --port 0 \
  --user-dir "$HOME/.local/share/beamng-earth-cached-test" \
  --near-visual terrain --cells 32 --block 2048 --surface off --airports off --imagery off
```

For a one-metre grid the 2048 metre terrain uses 2048 samples per side. The survey reads z10. Fine tiles use the latitude-dependent zoom with a default cap of 16, adjustable through `BNE_DEM_ZOOM`. Each processed 512² float tile is stored at `zoom/x/y.f32z`. Corrupt and expired processed tiles fail the job. Missing tiles require an eligible local original. The local mirror must correspond to the configured source. The worker cannot infer the release from a bare folder path.

The server prints the actual bound port and unique session directory after startup. Send SIGINT or SIGTERM on Linux or signal the supervisor's named stop event on Windows. The listener wakes when a worker finishes. Capacity covers queued, active and completed requests, but not those that wait for a download (see below). Disconnected jobs cancel and late results cannot reach a replacement connection. The output worker maintains the session marker and retires only files the host releases. Up to 256 terrain paths can be reserved, held by clients or awaiting deletion in total. Each build reserves two. A slow remover or missing release can temporarily prevent new builds. A permanent deletion error consumes that path’s capacity until restart. Map-only views need no file capacity.

After commit, the active driver can request another block on the same frame with `prepare_terrain`. A successful `terrain_ready` carries its own ticket. Send `commit_terrain` when the block is installed and release each ticket when the game no longer needs those files. Follow requests reuse the anchor survey, share the same workers and are limited to the active driveable frame. View-only frames have no physics terrain.

Player poses update position, velocity and the camera target. A pose or matching terrain commit can acknowledge the most recent frame prepared for that connection. Delayed poses from the immediately previous frame are projected into the current one while it remains available. A driving rebase or resync can use a new frame without a teleport when the destination is near the player.

This mode does not provide refinement, map streaming, live providers, settings restarts, full multiplayer or distribution packaging. It does not claim the other services enabled by the general-purpose CLI defaults. Without the feature and an explicit pinned mirror the launcher retains its original behavior.

## Manual startup with the installed mod

The same cached-world build can supervise a second copy of itself as a server. Run the following with an existing BeamNG profile and a populated pinned cache. Replace the profile and cache paths with the local directories.

```sh
cargo run --release --locked --manifest-path native/launcher/Cargo.toml \
  --features cached-world -- --no-game --keep-mod --user-dir "/path/to/profile" \
  -- --offline --cache-dir "/path/to/cache" --near-visual terrain \
  --surface off --airports off --imagery off
```

Use the same cache layout as the direct server. The launcher reads saved app.json paths when omitted. Give any per-session cache override after the separator. The server option takes precedence and suppresses any launcher cache change. This mode leaves the installed mod untouched. It does not install assets, choose a game, clear caches, check for updates, launch BeamMP or start the game. The supervisor rejects cache deletion and changes to saved game paths.

To remember a folder, move `--cache-dir PATH` before the separator. Use `--cache-dir default` there to forget it. Both manual and direct offline sessions apply this choice once, after validating the first child command and acquiring the supervisor log lock. Restarts read the current preference. The launcher never moves or deletes existing downloads. Use a Unicode path, relative to the launch directory or absolute. A leading `~/` expands to your home directory. Use absolute paths for other accounts. A failed read of an existing app.json, invalid settings or a document larger than 1 MiB stops the change and preserves the old file.

The parent starts its own executable with the server arguments and the selected profile's settings. It relays the validated loopback address from the log, including the assigned port if you passed `--port 0`. The app data directory holds `logs/cached-server.log` and its lock. Only one supervisor per app directory can use this log. The parent waits for the child on shutdown. Linux accepts SIGTERM or SIGINT and Windows uses the existing named stop event. The child also watches for parent loss. Normal game startup, online services and production release packaging still require work.

### Local gravity

The cached server sends each player a version 1 gravity message after the first accepted pose. Use `--gravity off` to disable this service. Normal WGS84 gravity needs no additional files. For EGM2008 use a trusted cache from the development server under `<cache-dir>/gravity`. The converted model and its JSON sidecar are required. Set `BNGE_GRAVITY_NMAX` to a positive truncation degree if needed (default and maximum 2190). No network requests, archive conversion or automatic installation take place. The first reading can arrive after the terrain commits. The model worker does not participate in ground queries or terrain preparation.

## Manual startup from a trusted bundle

Build with `--features bundled-mod` to include the staged installer and the cached world server in the same executable. Place the complete mod directory beside the executable. The required layout is `mod/beamng_earth` and `mod/texture_sources`. The path comes from the actual executable, independently of the working directory and the child environment. Pass `--keep-mod` to skip all installation steps and process checks.

Without `--keep-mod` this command replaces the selected profile's unpacked BeamNG.Earth directory, including untracked files there. It can re-enable the mod and the game's post-update mod setting. Use a test profile for development.

```sh
./earth-launcher --no-game --user-dir "$TEST_PROFILE" \
  -- --offline --cache-dir "$CACHE" --near-visual terrain \
  --surface off --airports off --imagery off
```

The supervisor checks the effective server options and elevation directory before installing. The installer uses the same chosen profile and frozen settings as the first child process. A failed installation stops the launch. The supervisor sets up the bundle once, including when the child later requests a restart. A short-lived copy of the same executable runs the installer with the frozen child environment. It checks for parent loss and cancellation before each texture batch and before committing the staged tree. The supervisor waits for it to exit before starting the server, so codec allocations cannot remain resident in the launcher. The installer needs no extra shipped binary. As with the direct server, a usable cache directory is no guarantee of coverage for a particular destination.

Linux checks process names, arguments and executable links. Windows enumerates process names and conservatively counts a same-name helper as a possible running game. An unknown or positive result leaves the post-update setting alone. Manual mode does not launch or reload BeamNG. Restart an already running game to pick up changed files. See the [installer documentation](../texdds/README.md) for backup recovery and trusted source assumptions.

## Default behavior

The executable reads OS arguments, recognizes the existing child modes, and parses interactive options using the same option table as the packaged launcher. It does not install files, start processes, or load Python.

| Request | Exit code | Result |
| --- | --- | --- |
| `-h` or `--help` | 0 | Write launcher help to standard output. |
| `--server --help` or `-- --help` | 0 | Write the server option table to standard output. |
| Invalid interactive options or direct `--server` options | 2 | Write usage and a specific diagnostic to standard error. |
| Invalid server options after `--` | 2 | Print the supervisor’s refusal to standard output. |
| Valid session or child request | 1 | Report the missing runtime handler and stop. |

Rust consumers can call `entry::parse` with the argument tail, excluding the program name. Paths and forwarded arguments retain their OS representation. A leading `--server`, `--run-addon FILE`, `--check-numpy`, or `--multiprocessing-fork` selects a child request before ordinary launcher parsing. A session keeps its `--` separator until the server handoff. `Options::forwarded` consumes one leading separator. As in the packaged app, the supervisor checks forwarded options on the one-metre grid. A direct `--server` request resolves its startup plan from the argument tail and environment, including `BNGE_GROUND_SQUARE`. It uses the cache preference from the launcher’s `app.json` unless the server options supply a cache path. This source build stops before executing the plan.

The direct server path calls `player::prepare` after option parsing. It consumes the supervisor’s settings snapshot or reads the selected profile once for a direct start. Invalid snapshots use defaults and never trigger a second file read. It prepares the server core count, preferred core type, RAM limit, model downloads and borrowing settings in a private environment. The result contains the priority, boost decision, fixed restart fields and startup notes. The host remains responsible for affinity, worker configuration and process creation.

`Performance::view` provides the restart page with the settings in force when the server started. The active grid and ground source come from the running configuration. The supervisor can supply typed experimental switches and cliff choices. A direct launch reports the actual switches from the environment. The page receives a sorted list of settings fixed by overrides. The supervisor marker alone cannot authorize a restart.

With pinning enabled, `Performance::placement` holds an `earth_world::placement::Policy` for the resolved core count and class. Pass one host-supplied topology snapshot and the small-machine flag from installed memory to `Policy::plan`. It reports the proposed server and game CPU sets, thread limit and grouping to reuse for boosts. Missing or overlapping sibling coverage produces no split. The host must apply and verify a hybrid split before publishing it. The source executable performs no affinity changes.

For a complete allocation plan, call `Performance::resources` with installed RAM in decimal GB, the initial cache capacities and a callback supplying the CPU snapshot. The callback is skipped with `--pin off`. The result includes the proposed cache sizes, eviction and worker rotation thresholds, available-memory reserve and memory tier. The player’s GiB limit controls worker sizing. Installed memory determines the CPU share independently, subject to the existing explicit tier override.

The read-only `app_settings::AppSettings` API checks a single file under `.cache/beamng-earth` in the home directory on Linux and `beamng-earth` under local application data on Windows. It falls back to defaults for missing or invalid settings, non-regular files and files larger than 1 MiB. Game and user directory probes run only when explicitly requested. The native launcher never rewrites this file.

## Server-only library API

For a parsed `--no-game` session, `service::run` supervises one direct child at a time. The caller provides a dedicated log in a trusted directory, a port and a `service::Host`. On each generation the host constructs a trusted server command using validated settings and the forwarded arguments. The supervisor sets the parent and restart environment, rotates logs, checks the current child's listener announcement and applies the shared restart window. It reads at most 64 KiB of log records plus one boundary byte per startup check. Once ready, it releases the log reader.

A host can use `command::Installation::prepare` to construct that command. Supply absolute paths for the application root, launcher working directory and trusted executable. Choose `Program::Launcher` for a combined executable with a `--server` route or `Program::Server` for a dedicated world server. The returned plan carries the exact parsed options, selected profile and port. Forwarded server paths stay relative to the application root. The host owns cache preferences, telemetry defaults, child settings and process-group setup.

Use `Plan::snapshot` once for each generation. It reads `settings/beamngEarth.json` under the final server profile and tries the lowercase spelling only when the first path is absent. The input limit is 1 MiB. It resolves the ground grid, including older quality presets, and the source choice from that read. The snapshot keeps the sorted ASCII JSON sent to the child. If it exceeds 30,000 characters, both the host and the child receive empty settings.

Call `Plan::into_command` with one environment snapshot and the result of `Snapshot::settings`. It applies child overrides and scopes the offline flag to asset preparation. A failed asset step returns an error before spawning. The launcher bounds each serialized settings object to 30,000 UTF-16 units and removes stale restart markers. The launcher uses the same read to apply experimental switches and derive cliff choices. It computes the effective and fixed settings for the restart page after developer overrides. Hosts with a precomputed view can still supply validated objects. The launcher embeds the feature table from `src/experiments.json`. The Python bridge tests compare this table with the existing server settings. Restart availability requires an explicit start view.

The host reports cancellation and requests a graceful stop. If the child does not exit in time the supervisor kills and reaps it. A test-only subprocess in `tests/service.rs` exercises the lifecycle without binding a port, running a game or adding a test mode to the executable.

## Remaining work before packaging

1. **Wire up the production host.** Extend the manual offline host to normal game sessions with asset preparation, installation and saved preference updates. Verify worker cleanup and listening-port release on each exit with a real server.
2. **Connect the production server.** Implement the native world-server and worker entry points and preserve their option and exit contracts. Verify the separation between launcher and server options, working directories, status output and the existing settings and cache formats. Decide how externally provided add-ons run without bundling a Python runtime.
3. **Finish the platform integrations.** Connect installation discovery, localization, settings, consent, updates, BeamMP, game launch and shutdown. Validate Windows and Linux with the same launch scenarios, including Steam, direct start, a running game and a user-selected install. Keep the original game and UI adapters that the game requires.
4. **Verify release artifacts.** Switch the package entry points only after the native handlers work. Replace the NumPy smoke check with native startup and server checks in the same release change. Inspect both the Windows executable and the AppImage for bundled scripts, Python libraries, PyO3 bindings and unaudited dependencies. Compare cold startup time, CPU time, peak resident memory and generation throughput against the previous release on the same workload.

### Adjacent terrain reuse

For the offline server, the worker pool can keep one sliding window of raw heights across requests on the same anchor. A 512 m step across a 2048 m block at one metre per sample can reuse three quarters of the samples. Both game files are still written in full. This saves projection work on movement. It does not accelerate the initial survey.

The decoded elevation budget follows the installed RAM and any smaller cgroup limit, or `BNGE_TOTAL_GB` in tests, with the same tiers as the Python server. Each terrain worker gets at least 48 MiB of it, so a small budget means fewer workers. A job with more tiles than that, as near 58 degrees of latitude, holds the most recently used ones and reads a dropped tile again if it needs it. The launcher reserves 14 MiB from the decoded elevation budget for retained data only when at least eight one-MiB tiles remain per terrain and ground worker. The smaller tile allowance can matter for large or high-latitude jobs. Set `BNGE_TERRAIN_REUSE=0` before launching to return all of it to the tile pool and recompute every block. Temporary output, decoder and worker allocations are separate. Retention can increase idle memory after a single request. The worker checks for 30 seconds of inactivity on access and during periodic cleanup.

### Cache identifier dependencies

The cached-world feature now uses the existing locked sha2 0.10.9 at runtime for the first 16 hexadecimal characters of the SHA-256 digest of the source settings. This identifies a cache namespace. It does not authenticate tile content. digest, crypto-common, block-buffer, generic-array and typenum supply the digest API and buffers. cpufeatures selects available CPU acceleration. version_check is a build dependency. The eight source archives matched the Cargo lockfile checksums and declared MIT or MIT/Apache-2.0 licenses. No optional assembly package is enabled. Final distribution license and binary audits are separate.

### Missing processed elevations

An automatic pack selection also knows its original tile directory under `dem/mapterhorn/<release>/<zoom>/<x>/<y>.webp`. Uppercase letters and a final dot in the release are percent-escaped. When a processed file is absent, the native workers can read a local, native-size Terrarium tile from this exact release. A changed or newly processed dependency invalidates the shared height window. No download, mirror write or search through other releases occurs.

For zoom 13 through 16 the worker applies the same 24 rounds of lidar hole filling and shoreline restoration as the dev source. A zoom 10 survey can use the original for a fully populated tile or an entirely zero tile. For mixed data the worker also uses the class map for release 0.0.13. Class G leaves the survey unchanged. Classes D and P fill using the radius calculated at the tile row's centre. For unclassified mixed surveys and other pack releases the worker checks the local provider files described below. Zooms 0 to 9 and 11, which ground questions far from the anchor need, go by the class of the zoom 12 tile in their middle in the same way. Regional overrides still need a processed tile. Canada also requires processed data at zoom 12 through 14: there the dev source shifts the heights to Canada's lidar mosaic, in all tiles that touch its outline (`hrdem.covers`), which ends about 17 km south of the border and at 62 degrees north. `BNE_HRDEM=0` turns that off. With `BNE_LIDARBC=1` or `BNE_HRDEM_NEAR=1` a wider rectangle, which also has most of the United States in it, requires processed data at zoom 12 through 16. Hong Kong correction tiles cannot fall back to the original. The manual BNGE_PINNED_DEM path remains processed-only. Each encoded original is limited to 2 MiB. Mixed fine tiles need one additional byte per pixel for the fill operation.

### Survey classification at build time

With cached-world enabled, Cargo reads the tracked `server/data/class12.bin` file. Include it in sparse checkouts. The build script derives the class digest for cache compatibility, then builds a quadtree in which identical regions share an entry. The complete z12 lookup uses a 512-byte root table, 84,080 bytes of child indices and 6,484 bytes of packed 4 × 4 leaves at this release. Each z10 survey samples its centre at z12 and uses one of 1,024 precomputed row radii. The running process never allocates the full 4 MiB class map. Only the matching pack may use it. The build uses the existing locked sha2, zstd and libm packages. Recheck the full decision digest against dev before changing the class map, pack or hole-fill parameters.

### Local evidence for unclassified surveys

For an original z12 tile, D and P select the 24-round lidar fill. G selects the surface filter. Without a classification the worker checks the two diagonal z13 children at (2x, 2y) and (2x + 1, 2y + 1). A valid child selects lidar, two recorded misses select surface filtering and incomplete evidence stops generation. Surface filtering requires 96 pixels of context on each side. Columns wrap around the world, rows beyond its limits copy the nearest centre edge, and only confirmed provider misses supply sea level for missing neighbours. The worker decodes one neighbouring tile at a time and rechecks the compressed sources before reuse. The same 3 MiB source budget applies to all retained tiles combined.

For a mixed z10 tile at (x, y), the server checks the two diagonal z13 children of its centre z12 tile in the same release. Their coordinates are (8x + 4, 8y + 4) and (8x + 5, 8y + 5). One valid 512 × 512 WebP confirms lidar for the row's fill radius. A missing or corrupt local copy cannot establish that the provider has no lidar. If both children have recorded provider misses, the server leaves the survey unchanged. With inconclusive evidence the mixed survey needs its processed tile. The offline worker makes no network request. When validating reuse it checks the evidence again. The other zooms below 12 use the same evidence for the zoom 12 tile in their middle.

Offline sessions use the same recorded 404s as an unavailable provider in dev. The last valid complete line for the row in the column's `_misses` file wins. A zero timestamp clears the entry. Older `.404` markers count until the release directory has a `_misses_migrated` flag. The reader rejects an unreadable index, one that changes size during the read or one over 256 KiB. These rules apply only in offline mode. A live provider must also enforce its expiry policy.

### Fine terrain from an ancestor

In offline mode a recorded provider miss for z13–16 can use the closest verified ancestor. Every skipped level needs its own recorded miss. Missing local files alone do not permit a fallback. The z12 ground model can come from the processed mirror or from the original tiles described above. The reader stays within a single pinned release and filter, and rejects a path that crosses a regional override. An intermediate z13 or z14 mirror alone cannot establish that original data exists at that depth.

Zoom 16 first loads z15, including any fallback to a lower level. Conversion to f32 after each pass preserves the same rounding as the game server. The worker expands a 512 × 512 tile in its original allocation using two interpolated rows and a deferred output row. The terrain window checks the source bytes and interpolation path again before reuse. No derived tiles are written to the player's cache.

## Linux package experiment

This is an unsigned, internal test of the offline feature set. It does not change the release workflow. Build the launcher from a full clean checkout using the locked dependencies and a Linux x86-64 toolchain. Use Python 3.11 or later and Pillow on the build host for the existing icon conversion. The Python tooling stays outside the AppImage.

```sh
cargo build --manifest-path native/launcher/Cargo.toml --locked --release --features bundled-mod
python3 tools/build_offline.py --launcher native/launcher/target/release/earth-launcher \
  --notices "$REVIEWED_NOTICES" --tool "$APPIMAGETOOL" --runtime "$TYPE2_RUNTIME" \
  --output BeamNG.Earth-Offline.AppImage
```

The builder verifies the official AppImage releases by SHA-256 before use. Use appimagetool asset 715388534 and type2-runtime asset 657374641 on GitHub. Supply the reviewed third-party notices for this exact binary and runtime. The AppRun link targets the Rust program directly. Only committed files in mod/beamng_earth and mod/texture_sources are selected. The build writes a separate JSON manifest with the executable, package and input file digests.

On systems without FUSE, use `--appimage-extract-and-run` as the first argument. Start each test with a new private executable directory as `TMPDIR`. The pinned runtime can leave the whole tree there after normal exit, even for `--help`. The tested build retained 1,514 regular files (about 160 MiB). After all processes exit, remove only the directory created for that test. Never share this path between concurrent tests. The builder isolates its own tool in the private build directory and cleans it up when the build ends.

The test package needs the same offline arguments and elevation data as the source binary. Check each file against the adjacent build manifest after extraction. Do not publish this prototype. Runtime dependencies, including the statically linked libfuse source and relinking requirements, toolchain support libraries and adapter inventory require release review.

## Windows package experiment

Use an x86-64 GNU cross toolchain and GNU objcopy on the Linux build host. Supply the Windows third-party notices separately. Build from the full checkout and keep the resulting EXE and adjacent manifest together for testing.

```sh
cargo build --manifest-path native/launcher/Cargo.toml --locked --release \
  --target x86_64-pc-windows-gnu --features embedded-mod
python3 tools/build_offline.py \
  --launcher native/launcher/target/x86_64-pc-windows-gnu/release/earth-launcher.exe \
  --notices "$REVIEWED_NOTICES" --output offline.exe
BEAMNG_PREVIEW_EXE="$PWD/offline.exe" cargo test --manifest-path native/launcher/Cargo.toml \
  --locked --release --features embedded-mod --bin earth-launcher embedded:: -- --include-ignored
```

Only the Windows installer uses the embedded reader. It streams the committed mod and texture sources out of the read-only .bngmod PE section under the player's temporary directory. Files have a stable source time across extraction. The installer checks the archive digest and rejects malformed entries before staging. Each normal return removes its private directory. A crash during preparation can leave temporary files. The EXE is unsigned and the integrity digest does not authenticate the publisher. The regular server and supervisor do not extract assets. The installer skips extraction with --keep-mod.

The test command validates every entry against the manifest and runs the Rust installer twice on the host. This does not start Windows. Run the finished EXE under Windows and verify the actual BeamNG session before proposing a release switch. The existing distribution workflow remains unchanged.

### Optional forecast transport in the pinned preview

The `weather-http` feature adds a direct HTTPS client to the pinned terrain server. It is absent from the default and offline preview builds. To try it, use the manually prepared mirror example with `--features weather-http`, set `BNGE_LIVE_WEATHER=1`, and replace `--offline` with `--weather on`. The normal weather setting defaults to on. This preview also requires `BNGE_PINNED_DEM` and direct `--server` mode. Use `--offline` to keep all weather requests disabled even if that environment variable is present. Manual and supervised game launches stay offline. Imagery, surface and airport downloads remain unavailable.

**Privacy** Any client on the local loopback interface can submit a pose. In live mode this can send a location rounded to a 0.1° grid to Open-Meteo, along with the project user agent and the caller’s public IP address. A game preset change does not disable retrieval. Check the startup banner and the greeting attribution. Weather data by [Open-Meteo.com](https://open-meteo.com/) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The game receives a derived weather message. Use only within the provider’s current terms and quotas.

One worker serves all drivers. It shares responses per cell and 15-minute slot and checks a driver again after 10 minutes or 25 km. A single attempt has a ten-second timeout. Failure keeps the last weather and delays that driver at least two minutes. The cache directory holds `open-meteo-v1.lock` and `open-meteo-v1.json` with admission counters, timing and backoff only. One attempt consumes one reservation, capped at 800 background attempts per UTC day including observed legacy usage. Other processes’ unflushed counts are invisible. A busy lock defers the attempt. Current weather and optional `BNE_PUDDLES=v2` history share a request. Hourly snow forcing remains separate.

The HTTPS client uses ureq, rustls, ring and Mozilla roots compiled into the binary. It accepts no implicit proxy or redirect. Limit decoded responses to 256 KiB. Update and rebuild to refresh roots. This feature adds 19 registry dependencies on each x86-64 GNU target. Rustls marks this ring provider deprecated for lack of post-quantum key exchange. Review the provider, root data license, third-party notices, Windows preassembled objects and advisories before release. The original offline package notices alone do not cover this feature.

### Offline winter scenarios

Set `BNE_WINTER` to `light`, `heavy` or `ice` before starting the cached server. Each selects the same fixed hourly records and simulation site as dev. The server computes this state once at startup. It derives each player's position from the accepted pose and terrain anchor and sends the corresponding `snowstate` message. The server replays only that connection’s last result on another greeting. Use `BNE_WINTER_ROADS=off` to omit the optional appearance fields.

These presets need no external service. They exercise the road grip and winter message path. Shared snow cover on terrain imagery, local road patches, the global snow pack and in-game rendering remain separate work. The optional current-weather HTTPS client does not turn on these features.

### Hourly wet roads in the pinned preview

Set `BNE_WET_ROADS=on` with the optional live weather settings above and leave `BNE_WINTER` unset. This enables a second type of request to Open-Meteo for 24 past hours and six forecast hours. Both types share the worker, daily allowance and server backoff. The server uses the accepted anchor and pose to calculate the site position. It sends only the rounded cell coordinates and the forecast parameters. `--offline` always disables these requests. A winter preset takes priority. For the full point simulation see the no-pack mode below.

The cache shares hourly readings across drivers in the same cell and UTC hour. It retains at most 64 cells and 1,920 hourly records (120 KiB of readings and timestamps, plus indexing). Each driver has a separate state. A new anchor, hour, move over 5 km or elevation change of at least 25 m triggers an update on the next accepted pose. Failed attempts back off for 15 seconds to five minutes or longer if the provider requests it. Late results from replaced anchors are discarded.

Site climate comes from [Beck et al. (2023), Köppen-Geiger 1991–2020](https://doi.org/10.1038/s41597-023-02549-6) at 0.1°, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The build fills coastal cells by neighborhood vote and compresses the class map into read-only runs. See the repository’s CREDITS.md for data provenance.

### Hourly winter without a snow pack

Use the same direct server and live-weather opt-in with `BNE_WINTER=on` and `BNGE_SNOWPACK=off`. The explicit opt-out is required in this preview. Unset or pinned pack settings leave hourly winter disabled. The `--offline` switch prevents all weather traffic. The fixed light, heavy and ice scenarios remain available offline.

The worker requests 240 past hours and six forecast hours from Open-Meteo for the rounded cell. This replaces the short wet-road request and shares the current forecast’s daily budget. Up to 64 cell windows and 15,744 records are retained (984 KiB for readings and timestamps, plus indexing). A driver receives the private snowstate before any shared snow update. The host keeps individual depth history, shared elevation bands, lake ice and road bank history. Slow readers retain only the most recent unsent shared view.

Use `BNE_WINTER_ROADS=off` to omit road appearance. With the default snow mode the server announces real snow in the greeting and broadcasts shared changes to attached players. The legacy `BNE_WINTER=real` alias enables point conditions without the shared cover greeting or broadcasts. Imagery and road skin updates, local road patches and in-game validation remain separate work.

Where the pinned mirror contains processed zoom 9 tiles, the worker samples 41 × 41 points across the weather cell and caps the shared snow bands at 200 m above the rounded-up highest ground. The worker reserves up to 6 MiB from the decoded elevation budget while preserving the minimum terrain worker allowance. It releases the tiles after each estimate and keeps only the latest 512 successful cell maxima in FIFO order. Missing tiles, insufficient memory budget, unsupported polar coverage or no finite heights leave the bands uncut. The next eligible update can retry the sample. No terrain downloads are triggered.

### Local v1 snow packs

Build the cached server with `--features snowpack-reader`. Set `BNE_WINTER=on` and `BNGE_SNOWPACK` to the local directory containing `index.json` and the build directories. Use the pinned DEM arguments above with `--offline`. The server selects one verified build at startup, shares its decoded shards across drivers and replays the state at each accepted site. Only a 24-hour hold on the last valid hour is allowed. An unusable directory leaves pack delivery disabled. Missing cells and expired sessions give a clear point state. No automatic download or fallback to hourly weather occurs.

Use a trusted local directory. Checksums ensure internal consistency but do not authenticate the publisher. Up to 48 shards and 128 MiB of decoded data can remain cached in addition to the terrain budget. A read may need extra memory during decompression. A new session may select a newer build.

The road appearance and cover settings above apply. The current forecast remains available only with separate live-weather opt-in. Pack-driven texture and road rendering, the network provider, and cross-process pin sharing remain separate work.

For the offline CDN cache, use `BNGE_SNOWPACK=v1` instead of a directory. Leaving it unset selects that cache only if `cdn/cdn.json` contains `"snowpack": {"enabled": true, "version": "v1"}`. The cached switch may be stale. The existing `BNGE_CDN_BASE` chooses a cache namespace and defaults to `https://tiles.tgforever.net`. This lookup never contacts the host. It verifies the index candidates against digest-named manifests and reads digest-named shards on demand. An invalid manifest can fall back to an older eligible build. Once a session selects a build, a missing shard in that build gives a temporary clear reading and cannot switch builds. Set `BNGE_SNOWPACK=off` to skip both pack sources.

### Reusing a run's snow pack decision

A server or helper with `BNGE_PAGES_SESSION` pointing to an existing session directory under `<cache>/pagesdata/session/` can reuse a snow pack decision. Use a distinct, trusted directory for each run. The first verified choice for each directory or CDN namespace wins, including a decision to use no pack. A helper reopens the same manifest and checks its digest. A missing or changed manifest disables the pack for that helper. A later index cannot replace the decision. Replay hours still expire normally.

Without a shared session the cached launcher keeps its original process-local choice. This preview does not create or prune pagesdata sessions or publish unrelated datasets.

## Offline slope preview

Use the direct `--server` example with an explicit `BNGE_PINNED_DEM`. Set `BNGE_SLOPE_ONLY=1` and `BNE_WINTER=off`. Change `--surface off` to `--surface on` and keep `--offline --imagery off --airports off --near-visual terrain`. Only the direct server accepts this combination. Manual mode still requires surfaces off.

This exercises the missing WorldCover case on purpose, even where raster files exist. The worker samples the DEM once per block and classifies steep rock against dirt before quantization. It keeps two rows of elevation scratch and one byte per material sample. It folds rare rock patches unless `BNE_LAYER_FOLD=off`. It bypasses the sliding window because the cached height codes discard precision needed for the slope threshold. With surfaces off, the existing sliding window remains available.

With winter off the game gets a heightmap, a Torque file and one or two north-first masks per ticket. Pending work reserves four paths per job out of 256. Files still awaiting deletion count toward the limit. This preview does not read land cover, roads, imagery, sea or winter layers.

## Cached WorldCover preview

For a direct offline server, set `BNGE_WORLDCOVER=1` and leave `BNGE_SLOPE_ONLY` unset. Use a pinned processed DEM and `BNE_WINTER=off`. Run with `--server --offline --surface on --near-visual terrain --imagery off --airports off`. This uses the existing `--cache-dir` for the WorldCover cells. The two surface previews are mutually exclusive. Live weather and snow packs cannot activate this path.

The worker reads standard v2 WorldCover v200-2021 NPZ files. Missing, damaged, unsupported and over-budget cells follow the same dirt or rock fallback as uncached land. No files are downloaded or rewritten. Each job starts with a fresh view of the cache. CIP-only and packed mirror data, vector paint, ocean bathymetry, hole generation, snow updates and imagery remain outside this preview.

Classification uses exact projected coordinates and unrounded heights. The terrain includes climate-sensitive grass, lawns, beaches, rock, snow and forest, including the New Zealand bush cutoff. `BNE_LAYER_FOLD=off` keeps rare materials. Each worker reserves 15 paths to cover all 13 possible ground layers, even with folding disabled. The server advertises the source credits in its welcome message.

For this WorldCover preview, the terrain thread limit includes projection helpers. One to three threads work on a block. With a four- or five-thread limit, two pairs can work on separate blocks when the cache and path budgets allow it. A single thread uses the serial path. This division leaves the original request queue capacity in place. The server still applies its file limits before starting jobs.

### Fixed winter with terrain surfaces

In either offline surface preview you can replace `BNE_WINTER=off` with `light`, `heavy` or `ice`. The greeting reports the snow look from `BNE_SNOW`, defaulting to `real`. The fixed winter supplies the driving conditions. These choices are independent. Even `BNE_SNOW=none` leaves the winter material reservation in place.

The worker lists a snow slot when the original terrain could receive deep snow. The slope preview reserves five file paths per job, including the snow mask. WorldCover already budgets for snow. Existing snow retains its own mask and loose-ground fallback. A reserved slot alone has an empty mask and does not add loose ground. No imagery is rendered and the server does not repaint the terrain or switch winter modes during play.

## What the game shows while it waits

All modes of the server send these as the Python server does:

- `anchor_progress` at once and then every two seconds until the answer to `prepare_anchor`. A newer request ends the messages of the older one. The server looks five times a second, so a message can be up to 0.2 s late.
- `koppen` in `anchor_ready`, the climate class of the place for the seasons of the trees. The frame of a map view has none. The class map is part of the program, and the greeting names its source.
- `load_progress` after a pose of the active anchor, only when it changes and at most twice a second. This server has no roads, trees or far tiles to count. The counts are complete, except while the finished block of a teleport is still due (see the Python worker below). Without the message the mod shows "Loading" for ten minutes after each teleport. The numbers of running downloads stay at zero, even in a session that downloads its elevation.

## Finished terrain from a Python worker

`BNGEARTH_JOB_WORKER` is for developers of a direct offline `cached-world` server. One Python process then builds all terrain blocks of the session, first and next ones, with roads, grading, land cover and sea as the server options ask for. They equal the finished blocks of the Python server. If one is late, the game first gets a raw block of this server. The value is a JSON list with the program and its first arguments. The program needs an absolute path:

```bash
BNGEARTH_JOB_WORKER='["/path/to/.venv/bin/python", "/path/to/BeamNG.Earth/launcher.py"]' \
cargo run --release --locked --manifest-path native/launcher/Cargo.toml \
  --features cached-world -- --server --offline --imagery off --airports off \
  --near-visual terrain --user-dir "$TEST_PROFILE" --cache-dir "$FILLED_CACHE"
```

- The server starts to listen when the worker is ready. A wrong value, a program that is missing or is no worker, a two-metre grid, and the previews `BNGE_SLOPE_ONLY`, `BNGE_WORLDCOVER` and `BNGE_ROAD_RELEASE` end the start with an error. It never goes on with native blocks alone.
- The worker reads map data from the cache and downloads nothing. Fill the cache with the Python server first, or let this server download the map cells and the elevation (see below). Ground queries still read the elevation as described above.
- A raw block has the elevation alone, without roads, grading and paint. If the finished block of a teleport (or of the first place) is not there after 5 seconds, or that of a next block after 2.5 seconds, the raw one is built, too. The first that is ready answers the game. After a raw answer the finished block follows as `terrain_refresh`, and the mod swaps it in. **The ground can then drop or rise under the car**, by about a metre at one test place and up to five elsewhere on that block, and the look of the ground changes. Nobody has tried this in the game yet.
- The Python server sends its provisional block of a teleport at once. That block is smoother than a raw one. Here a teleport waits 5 seconds, because after 2.5 seconds the raw block often came just before the finished one, even at a place in the cache.
- `BNGE_PROVISIONAL_FOLLOW_S` sets the wait of next blocks, and 0 means that they never get a raw block. `BNGE_PROVISIONAL=0` and `--grading off` turn all raw blocks off. A rebase and the way back to the car get one only if the worker failed.
- While the worker is busy, only the newest next block of each player waits for it. An older one that has not begun keeps its raw ground. A next block is refused while three requests of the player have no answer, the one for a new place included. A teleport ends the older jobs of the player, and a map view those of places that are not ready.
- If the worker fails, the raw block is built at once and stays. The game gets an error only if both fail, or if map cells that the block needs cannot be downloaded (see below) before a raw block has answered. If they fail after it, the raw block stays and only the log tells it.
- A block that lacked map data or land cover stays as it is, and the log names it. Unlike the Python server, the replies have no `fuelShapes` with `--gas-stations on`. The greeting names no Overture release. With a car position (`px`, `py`) on the block, `groundZ` is the finished block's height there, not the ungraded ground. Sea and lakes are carved, but no water is sent.
- A worker that dies or hangs is replaced and its block repeated once. Without raw blocks the game then gets the usual error and can ask again. After a block, a worker that holds more memory than `BNGE_ROTATE_MB` is replaced. Its default is the Python server's for its block workers, by the RAM tier: 800 MB (emergency), 1000 MB (lean), 1800 MB (small), and 1800 to 4000 MB (desktop).
- The worker gets this server's environment, the saved RAM limit, and as `BNGE_NATIVE_THREADS` the server's share of the CPUs. It uses the block cache's default size, or a tenth of `--cache-cap`. The cap saved on the settings page is not read.

## Downloading the elevation packs

`BNGEARTH_FETCH_ELEVATION=1` is for developers of a direct `cached-world` server built with the feature `elevation-http`. The server then downloads the Mapterhorn packs of zoom 0 to 12 that a place needs, their index and Mapterhorn's file list, from the same tile host and into the same cache files as the Python server. Regional lidar (zoom 13 to 16) comes tile by tile from Mapterhorn's archives at `data.source.coop` and `download.mapterhorn.com`. It can start with an empty cache:

```bash
BNGEARTH_FETCH_ELEVATION=1 BNGE_DEM_CDN=0.0.13 \
cargo run --release --locked --manifest-path native/launcher/Cargo.toml \
  --features elevation-http -- --server --weather off --imagery off --surface off \
  --airports off --near-visual terrain --roads off --grading off \
  --user-dir "$TEST_PROFILE" --cache-dir "$TEST_CACHE"
```

- Without `--offline` the server needs all of these flags. The option goes with `BNGEARTH_JOB_WORKER` only together with `BNGEARTH_FETCH_CELLS=1`, and then `--surface`, `--roads` and `--grading` are free (see below). It does not go with `BNGE_PINNED_DEM`, `BNGE_ROAD_RELEASE`, `BNGE_LIVE_WEATHER`, `BNGE_SLOPE_ONLY` and `BNGE_WORLDCOVER`, nor with two settings of the Python server that this one cannot follow: `BNGE_DEM_ARCHIVES=0` and `BNGE_MT_BINDINGS`. Anything else ends the start with an error.
- `BNGE_DEM_CDN` names the release. Without it the server reads the project's switch file (`cdn.json`) as the Python server does: from `cdn/cdn.json` in the cache if that is less than an hour old, else from the data repository (or from `BNGE_CDN_SWITCH`), else the old copy. It waits five seconds for it at most. `BNGE_CDN_BASE` names another tile host. It needs https, except on this computer.
- With `--offline` the option sends no request. It lets the server read the downloaded file list, which shows that a place has no finer tiles than zoom 12. A cache that this server filled needs the option for that, also offline.
- A lidar tile that does not come ends its block with an error, never with coarser heights. While an archive host hangs or sends a byte now and then, that takes about 20 to 65 seconds, and 90 at the most. Blocks in Canada up to 62 degrees north and about 17 km south of its border, in Hong Kong and the polar areas, and at sea where Mapterhorn has no tile, fail without a line in the log. So does a place that the file list gives lidar without a size and checksum, but the log names its zoom 6 cell.
- A block or teleport first fetches all its elevation and has no worker meanwhile, so the others go on, also with one worker (a computer with 16 GB) and also those of the same player. It starts to compute when all tiles are there. Sixteen in all can wait. A 17th ends with an error at once, and the mod asks again after five seconds or more. A third block of a player ends his oldest one that waits, and a teleport ends all his older ones. A block that needs no download can overtake an older one that waits.
- A host of the regional archives that failed gets no request for 30 seconds. The Python server waits 300 seconds and reads another source meanwhile. This server has no other source, and nearly all archives have only one host.
- A processed tile (`.f32z`) that is damaged or older than 30 days still hides its original. The log names it. Delete it, or let the Python server make it again. An original (`.webp`) that is damaged but not cut to a few bytes is not downloaded again either, and the log does not name it.
- Ground questions work at every distance, except beyond 84.9 degrees north or south. The further away a point is, the coarser the tiles that answer. A question gets an empty answer if one of its tiles is missing at sea or needs the shift to Canada's lidar. If a coarse tile mixes land and sea and its class is unknown, the server downloads one or two lidar tiles from its middle to decide. The Python server only looks them up, so offline from its cache such a question or survey can have no answer.
- A question further than about 1.8 km times the cosine of the latitude from the anchor can need packs of its own. While it waits for them, all other questions, blocks and teleports go on, also those of the same player. If a pack does not come, the answer is empty: after about a minute if the tile host hangs, and after 90 seconds for each pack at the latest. A pack that comes later serves the next question. One whose download has not begun is not asked for if nobody waits for it any more. Four questions of a player and 16 in all can wait. A fifth one of a player ends the oldest with an empty answer, but only when that is five seconds old or belongs to another anchor, because the mod has given it up by then. A 17th has an empty answer at once. Packs that only such questions read take at most two of the four downloads, together with the tiles of AWS that a worker reads (see below).
- The client uses no system proxy and no system certificates. A failed download leaves no partial file and no record of absence, and is tried again after ten seconds or when the host allows it.
- Each request names a pack, so the tile host learns the area of the player: about 80 km wide at the equator. Requests for lidar name single tiles, so the archive hosts learn the place to a few hundred metres, as with the Python server.
- Do not run two servers on the same cache with this option.

## Downloading the published map cells

`BNGEARTH_FETCH_CELLS=1` lets the server download the project's map cells itself. For developers, and also only with the feature `elevation-http`. Put it in front of the command above, or of the one for a Python worker: alone it does not make this server run. When the server starts, it finds the build of the map cells that fits it, reads the build's index (3 MB) and names both in the log. For each new block it then downloads the cells that the block touches and one ring around them, in the background. They lie in the cache where the Python server looks for them. Only the blocks of a Python worker use them so far. For such a worker the server also downloads what the build leaves out, see below.

- The Overture release is `BNGE_OVERTURE_RELEASE`, else the switch file's, else the one of this version of the app. Unlike the Python server, it does not ask Overture's catalogue whether the release exists. It only uses a release together with an index that names it.
- `BNE_V2_CIP`, `BNE_V2_CIP_BUILD` and `BNE_V2_CIP_URL` work as in the Python server, but the address must be https or on this computer. Without a build by name, the server asks the tile host for the release's `latest.json`. It keeps its own copy as `cdn/cip_latest_<release>.json`, which the Python server does not read.
- The start waits for these files: five seconds at most for the switch file and for `latest.json`, and 60 for the index. The index is asked for only once, but one that does not fit the elevation release is asked for at each start.
- An index is only kept and used if it is whole, if its build is named after what it was made from, and if it was made for the session's Overture and elevation release. Otherwise, or if it cannot be written to the cache, the log says why, and the server goes on without the cells. It cannot check the versions of the other rules that a build was made with.
- An answer is only used if it has the asked size and place, the file size from the index and, if it names an ETag, the one of the file's directories. A cell must also start like one. If the ETag changes, the directories are read again; the cells that came before stay. The bodies have no checksum of their own: the index has one for each file, but only parts of a file are read. All that is so in the Python server, too, but for the check of a cell's start.
- 9 to 36 cells for a block up to 71 degrees north or south, 100 at the most near the poles. In cities they have more than 25 MB. The cache grows without a limit, as this server never deletes anything from it.
- Each request names the bytes of single cells, so the tile host learns the place of the player to a few kilometres, as with the Python server. The log names neither the file nor the cell of a failed download.
- A file without content is only believed if the archive has none for that cell either: a power cut can leave one. What the host does not have, or has damaged, is asked for again after 10 seconds, then after 20, 40 and so on up to 640.
- With `--offline` the option sends no request.

With `BNGEARTH_JOB_WORKER`:

- The session needs no `--offline`, but then `--weather off`. Without `BNGEARTH_FETCH_ELEVATION=1` only the map data is downloaded, and the elevation must be on disk (`BNGE_PINNED_DEM`, and the same tiles in the cache for the worker).
- **With `BNGEARTH_FETCH_ELEVATION=1` the session can start with an empty cache.** The worker asks this server for each elevation tile that is not on disk, and for Mapterhorn's file list. They come as described in the section above, once for the worker, the raw blocks and the ground questions together. The worker decides itself which tiles it reads, as in the Python server. So a block has the heights that the Python server makes of the same tiles.
  - Where Mapterhorn has no tile, which is at sea, the worker reads AWS's terrain tiles (`s3.amazonaws.com/elevation-tiles-prod`), as the Python server does. Only the worker does so: the raw block of such a place still fails. With a `BNGE_CDN_BASE` on this computer they are asked for there.
  - A block waits for its tiles for 90 seconds at the most for each question. If one does not come, or is damaged, the block ends with an error and the worker is replaced, as with the map cells. It is never built with coarser heights instead, and nothing made without the tile is stored for later sessions.
  - Not downloaded: the lidar of Canada (HRDEM) and of Hong Kong, which the Python server lays over or beside Mapterhorn's heights, and the elevation of the polar areas. Blocks in Canada and Hong Kong are sent with Mapterhorn's heights alone, and nothing made from them is stored for later sessions. Blocks beyond 84.9 degrees north or south end with an error.
- The worker gets the build, the Overture release and the elevation release that this server has chosen, whatever its environment says. It checks the build once more, now with the versions of all rules. If it does not take it, the log says why, no cell is downloaded ahead, and the blocks have what else is on disk.
- **Cells without a road, building or place are not in the build**, as at a coast or in the wilderness. Their land use and water are in the project's four second archives (`bnwt2/<release>` on the tile host), together with everything else that the map has there. The switch file turns them on, or `BNGE_BNWT_URL` names their address (`off`: none). At the start the server reads their four indexes (0.7 MB together, 20 seconds at most). If one of them is missing or cannot be written to the cache, the log says so, and none is used in this session. The worker asks for whole squares of 4 x 4 cells, as the Python server reads them.
- **The ground cover of every cell** (ESA WorldCover: forest, grass, fields, built-up land and so on) comes from its own host at Amazon, in blocks of 256 KB. For each 3 x 3 degrees there is one file of about 100 MB, and a new place needs a few blocks of it. Where the host has no file (HTTP 404) there is only sea. `BNGEARTH_WORLDCOVER_URL` is another address, for tests.
- A block asks for all it needs and waits for it. It waits as long as something keeps coming, but no longer than a minute for the next piece. After one such wait in vain, the next block waits 15 seconds. Then, or at once if the host does not have a file, the game gets an error with the reason, and the worker is replaced. What is damaged is deleted, and the block repeated once. After failures a host is left alone for 30 seconds each time, or for as long as it asks for itself. So one more block can fail just after the host is back.
- When a block fails a second time in a row for lack of map data, no block of that place, centre and size is built again at once: the next try comes after 10 seconds at the earliest, then after 20, 40 and 60. Until then the game gets the same error again, and no worker is replaced for it.
- A block that lacks a cell, a tile, its ground cover or its road tags is not sent, and nothing made without it is stored for later sessions. There are two exceptions to the first half. A session without road tags is one (below). The other: without the second archives (`off`, or no index) a cell that is not in the build is looked for at its original source, which the worker cannot reach. Such a block is sent, the log says `map data or land cover was missing`, and it is not stored either.
- A few cells of a build from before 22 December 2026 have a long road that is cut short, with its bridges and tunnels in the wrong place. The Python server reads such a cell from Overture's own tiles. This server does not have them: the block comes with the short road, the log says that map data was missing, and nothing made from it is stored.
- **The OpenStreetMap tags of the roads** (lanes, widths, speed limits, race tracks) come from the project's weekly files on the tile host, in tiles of 4 x 4 cells. The server reads their manifest (2 KB, `osmtags/manifest.json` on the project's data pages) at the start and waits five seconds at most. The copy in the cache is used for a day, and longer if the host does not answer. The worker is told the name of that week's build and only asks for its tiles; it checks the columns itself. `BNE_OSMTAGS_SHARDS=off` and `BNE_RAILTAGS=off` turn the tags off, as in the Python server. `BNE_OSMTAGS_BASE` and `BNE_DATA_PAGES` name other addresses, here only with https, or http on this computer: with another one the server does not start. Of the manifests, only those are read that have zoom 12 and all files in one folder. Tiles of older weeks stay in the cache.
- A session has no road tags if there is no manifest (the log says `no road tags`), if they are turned off, or if the worker reads another build than the server or none (the log says `the worker does not take the road tags`, and none are downloaded ahead). Blocks are sent then. The roads have the widths of their class, and the Python server's block cache keeps no block that was built so.
- This server streams no trees yet, so nothing here downloads the tree heights.
- With `--offline` nothing is asked for, and a block has what is on disk.

## Optional prebuilt textures for offline previews

To trade a larger download and more extraction I/O for a faster first install, build all settings variants once in a clean directory. Run from a full checkout with default cliff choices.

```sh
stage=$(mktemp -d)
env -u BNGEARTH_CLIFF_CHOICES -u BNGEARTH_START_SETTINGS BNE_CLIFFS=on \
  cargo run --release --locked --manifest-path native/texdds/Cargo.toml \
  --bin earth-textures -- mod/texture_sources "$stage"
python3 -B -m unittest tools.test_build_offline
```

Add `--prebuilt-textures "$stage"` to either offline packaging command above. Use a trusted local encoder and keep its output private until packaging finishes. The builder checks the exact manifest, keys, DDS headers, mip lengths and stamp digests. Five duplicate outputs in the current set share storage. The three cliff detail images used by the far-cliff sampler remain available. The other manifest WebPs are replaced with DDS files. Game assets and notices are unchanged.

This option requires a launcher with prebuilt texture support. Skip the flag for the default source bundle, source overrides or smaller downloads. The Windows preview still extracts the whole payload into private temporary storage at each installation check. The build script and its tests run only on the build machine.

### Provisional roads from a local Overture release

Use the direct offline `cached-world` server with a pinned DEM. Set `BNGE_ROAD_RELEASE` to the name of an existing release below `<cache>/mapdata/raw/overture-pmtiles/`. Keep the snapshot stable for the session. This option reads only local `transportation/tiles/14/<x>/<y>.mvt` files. No extra process, download or cache write is involved. Leave the release unset, set `BNGE_L0_ROADS=0` or set `BNGE_PROVISIONAL=0` to disable this path.

The preview grades provisional anchors and follow blocks from the original unrounded DEM. With `--surface off` only the physics heights change. The slope and WorldCover options above also work. They classify the adjusted terrain. WorldCover additionally supplies urban land-cover votes. The greeting advertises the selected release and transportation credits. A missing release directory fails startup. Missing, corrupt or partially decoded cells are skipped for this block. They are tried again on the next request. The code does not infer bridge levels from surrounding geometry, fill gaps from OSM or lidar, paint road textures, or schedule final grading.

Each job releases decoded elevation tiles before reading roads. It holds an exact 8 MiB height plane for 1024-square blocks or 32 MiB for 2048-square blocks. A local batch retains up to 8 MiB of expanded map tiles, shared within this job. Release that cache before smoothing. Concurrency takes the plane, map batch and optional cover sampler into account. Temporary geometry, decoder and smoothing scratch are additional. The sliding window is disabled while this option is active because its compact elevations have already discarded information needed for grading.
