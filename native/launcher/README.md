# Native launcher

The `earth-launcher` crate contains reusable Rust launch policies and a source-only command-line executable. It uses this repository’s standard-library-only `earth-world` crate and the same locked `serde_json` release as `earthfast`. The existing launcher still starts the packaged application and calls the policies through `earthfast`.

From the repository root, build the native command-line tool and run its tests with

```sh
cargo test --locked --offline --manifest-path native/world-server/Cargo.toml
cargo test --locked --offline --manifest-path native/launcher/Cargo.toml
cargo run --locked --offline --manifest-path native/launcher/Cargo.toml -- --help
cargo run --locked --offline --manifest-path native/launcher/Cargo.toml -- --server --help
```

## Current behavior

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

1. **Wire up the production host.** Connect the executable to `service::run` with real settings, profile and command preparation. Add platform cancellation and parent-loss handling. Verify worker cleanup and listening-port release on each exit with a real server.
2. **Connect the production server.** Implement the native world-server and worker entry points and preserve their option and exit contracts. Verify the separation between launcher and server options, working directories, status output and the existing settings and cache formats. Decide how externally provided add-ons run without bundling a Python runtime.
3. **Finish the platform integrations.** Connect installation discovery, localization, settings, consent, updates, BeamMP, game launch and shutdown. Validate Windows and Linux with the same launch scenarios, including Steam, direct start, a running game and a user-selected install. Keep the original game and UI adapters that the game requires.
4. **Verify release artifacts.** Switch the package entry points only after the native handlers work. Replace the NumPy smoke check with native startup and server checks in the same release change. Inspect both the Windows executable and the AppImage for bundled scripts, Python libraries, PyO3 bindings and unaudited dependencies. Compare cold startup time, CPU time, peak resident memory and generation throughput against the previous release on the same workload.
