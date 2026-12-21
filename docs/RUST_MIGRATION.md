# Rust migration of the world server and release packages

**Goal** — 100% Rust for all first-party world server, launcher and helper logic in the Windows EXE and Linux AppImage. Retain only required game and UI adapters and audited external libraries. Keep the current game experience, offline use, install and update paths. Measure CPU, memory and time to a driveable world throughout the migration. This goal is open.

Development tools and tests can still run outside the packages. Data such as maps, images, fonts and audio can stay in their original formats. Count code embedded in data, installers, helpers, statically linked dependencies and the packaging runtime. Record external platform requirements separately. The finished packages must run without Python, Python bytecode, PyO3 or PyInstaller.

## Starting inventory

At `a025bbd5` on `dev`, run the following in a clean checkout.

```sh
python3 tools/portcheck/shipping.py
python3 tools/portcheck/shipping.py --files
python3 tools/portcheck/shipping.py --lines
python3 tools/portcheck/test_shipping.py
```

The report uses the Git index so sparse checkouts give the same tracked file list. Compare it with [the builder](../tools/build_app.py) and [release workflow](../.github/workflows/release.yml) when either changes. It measures source inputs only. Generated code, untracked files, dependencies, enabled features, archive contents and actual runtime imports require separate inspection.

| Area | Starting point | Remaining work |
| --- | --- | --- |
| Server | All 372 top-level `server/*.py` modules are PyInstaller hidden imports. | Move every reachable handler, worker, cache and orchestration path. Retire unused entries after checking callers. |
| App | 16 root Python candidates, including source entry points. Freezing starts at `launcher.py`. | Resolve imports for each platform and port install, launch, update, localization, recovery, texture preparation and integration helpers. |
| Native | Rust already handles many kernels, transport and weather audio. `earthfast` is a Python extension. Linux builds a helper from 5 C sources. | Decouple the Rust cores from PyO3 and NumPy. Account for platform helpers, generated native code, foreign libraries and build features. |
| Bundled mod | 153 Lua, 28 JS, 8 Vue, 1 HTML, 1 CSS and 1 HLSL file across copied inputs. | Identify the game callbacks, UI and shader interfaces BeamNG requires. Check code embedded in other files too. |
| Distribution | Windows PyInstaller one-file and Linux PyInstaller directory inside an AppImage, plus weather synth and banks. | Replace the freezer and bootloader. Audit the AppImage runtime, native dependencies and signed outputs. |

### How to read the source count

The `--lines` report compares physical lines in the indexed Rust source trees, root and top-level server Python files and Linux helper C and headers. It includes blanks, comments, Rust tests inside source modules and feature-gated code. It excludes game and UI adapters, separate test directories, vendored libraries, generated files and the packaging tools. Use the same checkout for the inventory script and the code being measured.

| Source snapshot | Rust | Python | C and headers | Rust share |
| --- | ---: | ---: | ---: | ---: |
| Starting dev | 232,013 | 240,284 | 3,282 | 48.785% |
| Local combination through #1839 plus #1844 | 238,795 | 239,109 | 3,282 | 49.626% |
| Local combination through #1839 and #1844–1854 | 242,132 | 238,662 | 3,282 | 50.019% |
| Local combination through #1839 and #1844–1867 | 245,878 | 238,256 | 3,282 | 50.445% |
| Local combination through #1839 and #1844–1882 | 251,275 | 237,384 | 3,282 | 51.078% |
| Local combination through #1839, #1844–1882 and #1884–1890 | 254,028 | 236,967 | 3,282 | 51.394% |
| Local combination through #1839, #1844–1882 and #1884–1898 | 256,964 | 236,589 | 3,282 | 51.720% |
| Local combination through #1839, #1844–1882 and #1884–1906 | 260,834 | 235,904 | 3,282 | 52.165% |
| Local combination through #1839, #1844–1882 and #1884–1913 | 263,963 | 235,368 | 3,282 | 52.518% |
| Local combination through #1839, #1844–1882 and #1884–1922 | 267,972 | 234,756 | 3,282 | 52.958% |
| Local combination through #1839, #1844–1882 and #1884–1928 | 271,404 | 234,238 | 3,282 | 53.329% |
| Local combination through #1839, #1844–1882 and #1884–1938 | 276,291 | 233,524 | 3,282 | 53.848% |
| Local combination through #1839, #1844–1882 and #1884–1947 | 280,216 | 232,982 | 3,282 | 54.255% |
| Local combination through #1839, #1844–1882 and #1884–1958 | 285,014 | 232,404 | 3,282 | 54.737% |
| Local combination through #1839, #1844–1882 and #1884–1974 | 292,109 | 231,421 | 3,282 | 55.448% |

The combination through #1974 removes 12,581 lines of production Python and adds 3,718, a net reduction of 8,863 or 3.689% of the starting Python lines. It still has 368 top-level server Python modules and 16 root Python candidates. Adding Rust tests or expanding bindings can raise the Rust share even when the same Python code still runs. The release goal depends on the exit checks below.

## What may stay outside Rust

See the [game and UI adapter review](RUST_ADAPTERS.md) for the first set of interfaces and release checks.

- **Required game and UI adapters.** For each retained Lua, Vue, JavaScript or shader component, record its path, the BeamNG interface that requires it, inputs and outputs, and an in-game test. Keep only the calls, event forwarding, rendering and bindings needed by that interface. Move generation, scheduling, data processing, settings decisions and other first-party logic to Rust. Review every file in the bundled mod.
- **Audited external libraries.** Record the owner, version, verified source or digest, platform, linkage, purpose, licence, notices and review result for each component, including transitive static libraries. Audit libjpeg-turbo, zstd, audio dependencies and the AppImage runtime. Replace unaudited components before release. A library wrapper does not exempt first-party code.
- **First-party helpers.** Convert the Linux C helper and Windows integration logic to Rust. Account for generated or embedded code as well as sidecar processes. Keep install, update and rollback behaviour intact.

[PR #1815](https://github.com/TecnaGamer/BeamNG.Earth/pull/1815) checks the source notices and locked archive digests for zune-core, zune-jpeg, zstd, zstd-safe, zstd-sys and libm. Verify the actual linked versions and credits in each built package before signing off on them.

[PR #1816](https://github.com/TecnaGamer/BeamNG.Earth/pull/1816) traces the AppImage's outer runtime and AppRun symlink. Keep the handover contract and verify the embedded library versions and their redistribution terms. The runtime in the released image and the tool selected by a future build can differ.

## Published package baseline

The latest public release available during this audit was [1.11.5-beta](https://github.com/TecnaGamer/BeamNG.Earth/releases/tag/v1.11.5-beta). The `dev` baseline above is 1.11.6-beta. Matching names across these versions establishes inclusion only. Repeat this check against packages built from the final reviewed commit.

| Observed in the package | Windows EXE | Linux AppImage |
| --- | ---: | ---: |
| Size in bytes | 253,676,920 | 267,667,960 |
| Python runtime | 3.12 | 3.12 |
| PyInstaller PYZ table entries, including dependencies | 1,085 | 1,086 |
| Bytecode files in `base_library.zip` | 155 | 155 |
| Matching top-level server module names | 372 / 372 | 372 / 372 |
| Matching root Python names, including launcher | 15 / 16 | 15 / 16 |
| Lua / JavaScript / Vue / HLSL files in the mod | 153 / 28 / 8 / 1 | 153 / 28 / 8 / 1 |

Only `start.py` was absent among the root Python candidates. Both packages include `earthfast`, the weather synth, Pillow, NumPy, DuckDB, fsspec, truststore and certifi. The AppImage also carries `gcpatch/libbngearth_gcpatch.so`. These are static observations. Runtime traces, transitive native code and platform-specific functionality remain to be verified.

To repeat the inspection without starting either app, check the release asset sizes and SHA-256 values against GitHub metadata first. For these files the verified digests were

- Windows `a75ff68c10315f6c9da5136457d208cea3e3e85912620288b108d20141e63968`
- Linux `f6b56792b3fc174d1983b38c7abb82203bfc35b6175225127d0ff5a03fb2d96a`

Read the Windows CArchive directly. For Linux, list regular files in SquashFS (PySquashfsImage 0.9.0, offset 944632 for this release only) and read the CArchive in `/usr/lib/BeamNG.Earth/BeamNG.Earth`. Use PyInstaller 6.22.3's `CArchiveReader` and `open_embedded_archive("PYZ.pyz")`. Compare the PYZ keys and CArchive script names with the stems in the inventory's `--files` output. Count the separate base library ZIP's bytecode entries and inspect the copied mod tree on each platform. Keep archive handling confined to trusted releases and an isolated workspace.

## Delivery order

Each row comprises multiple independently reviewable PRs against current `dev`. Track the remaining adapter and its caller in every PR. An algorithm port alone leaves its containing module open. A completed section has no production Python path through that section.

1. **Capture and measure.** Keep a clean baseline, a frozen offline corpus and the release input report. Record cold and warm startup, generation, steady driving, cancellation and shutdown. Save both platforms' manifests and import graphs before switching packaging.
2. **Terrain and texture generation.** Start with terrain colour, normals, roughness and occlusion. Then move codecs, resizing, archive access, texture packing and prefill. Preserve the order of operations, on-disk bytes, stamp semantics and atomic writes. Bound temporary buffers by the active job count.
3. **World builders.** Use `tools/portcheck/depmap.py` and real callers to split terrain, imagery, roads and bridges, furniture, signs, buildings, vegetation and stations. Keep stable ordering across threads. Transfer batches through owned buffers and eliminate duplicate full-tile conversions.
4. **Data and workers.** Replace Python fetch, range reads, geographic queries, array and image loaders, caches and worker supervision. Preserve offline behaviour, request restrictions, coordinate transforms and invalidation. Replace the DuckDB, fsspec, Pillow and NumPy paths only after corpus parity. Bound queues and cancel stale jobs.
5. **Standalone server.** Reuse `native/earthfast/src/host` for protocol 4 (little-endian u32 lengths, UTF-8 JSON, 16 MiB limit). Move the asyncio handlers, scheduling, state, settings, multiplayer and shutdown into Rust. Test framing, backpressure, disconnects and restart. Run the server with no interpreter, PyO3 or Python callbacks.
6. **App and integration.** Port root entry points, discovery, install, update and rollback, process supervision and platform helpers. Verify Steam, Proton and Windows paths. Verify every retained adapter and complete dependency reviews. Retain notices, attribution, asset integrity checks and signing.
7. **Distribution and cutover.** Package the Rust executables directly. Keep offline assets and the expected launch options. Compare release candidates with the baseline and keep the last working release available for rollback. Retire the old distribution path only after both platforms pass the exit checks.

## Terrain work proposed for review

These are independent ports against the starting commit. Count them as landed only after merge and a native rebuild. All five still use versioned PyO3 bindings.

| PR | Rust work | Remaining work on this path |
| --- | --- | --- |
| [#1810](https://github.com/TecnaGamer/BeamNG.Earth/pull/1810) | Colour centring, normal reconstruction, roughness and occlusion | Stock archive reads, Pillow decode, resize, PNG writes and version stamp |
| [#1811](https://github.com/TecnaGamer/BeamNG.Earth/pull/1811) | Terrain cache key generation and filename stems | Photo encoding, cache I/O, orchestration and base texture writes |
| [#1812](https://github.com/TecnaGamer/BeamNG.Earth/pull/1812) | RGBA channel packing and box-filtered mip levels | Material selection, source decoding, paced scheduling, DDS assembly and writes |
| [#1813](https://github.com/TecnaGamer/BeamNG.Earth/pull/1813) | BC7 mode 6 decoding, DDS headers and direct CPU block writes | GPU dispatch, scheduling callbacks, image preparation and file writes |
| [#1814](https://github.com/TecnaGamer/BeamNG.Earth/pull/1814) | Canopy colour blending and mip preparation | Source selection, image decode, fade settings and output scheduling |

A local Linux build combining these five branches matched all 93 recorded calls with GPU encoding disabled. The four focused suites (terrain textures, prefill, terrain packs and BC7) passed all 69 tests. This comparison covers synthetic inputs and offline fixtures. Full game and hardware GPU checks remain open.

The number of Python files bundled remains unchanged at this stage. Preserve a direct Rust call path to each core as the Python adapters are removed.

## Standalone transport proposed for review

[PR #1817](https://github.com/TecnaGamer/BeamNG.Earth/pull/1817) separates the Rust TCP listener, frame queues, recording, backpressure, pose merging and statistics from the Python bindings. Run the crate on its own with

```sh
cargo test --locked --manifest-path native/earthfast/transport/Cargo.toml
cargo tree --locked --manifest-path native/earthfast/transport/Cargo.toml
```

The standalone Linux tests exercised a TCP exchange and shutdown with a paused reader. The standalone dependency graph excludes Python, PyO3 and NumPy. An optimized Linux extension passed all 34 synthetic protocol checks with the native transport enabled and again with the default asyncio path. The unoptimized default path timed out in one horizon scenario. See the PR for the shutdown leak measurement and the remaining platform checks. In the existing server, `protocol.HostServer` still passes messages to Python handlers through the extension. Keep the default server selection until both the handler port and the release tests pass. Next, connect the Rust consumer to session state and protocol handlers and compare complete message streams and file contents.

## Session and worker ports proposed for review

| PR | Rust work | Remaining integration |
| --- | --- | --- |
| [#1818](https://github.com/TecnaGamer/BeamNG.Earth/pull/1818) | Terrain ticket ownership and reconnect validation | Dispatch, release callbacks and cleanup of files |
| [#1819](https://github.com/TecnaGamer/BeamNG.Earth/pull/1819) | Client capabilities and world stream negotiation | Connection state, trackers and reply assembly |
| [#1820](https://github.com/TecnaGamer/BeamNG.Earth/pull/1820) | Local privacy defaults and installation ID retention decision | Startup, consent UI and telemetry callers |
| [#1821](https://github.com/TecnaGamer/BeamNG.Earth/pull/1821) | Background admission while urgent terrain work runs | Worker pools and job submission |
| [#1822](https://github.com/TecnaGamer/BeamNG.Earth/pull/1822) | Route sampling, elevation tile ordering, nearby map cells and download progress | Provider calls, map objects and the download loop |
| [#1823](https://github.com/TecnaGamer/BeamNG.Earth/pull/1823) | Ground clearance and curvature calculation | Elevation provider, worker scheduling and game messages |

Local integration uses the branches together without waiting for reviews or merging them into dev. Each PR still targets dev. The combination through #1823 removes three top-level server Python modules (privacyregion, urgency and groundahead). It leaves 369 of the original 372, including routeahead as an import bridge. This is a source inventory, not a percentage of work complete. The published packages have not changed.

On Linux x86-64 with GPU encoding off, an optimized extension combining these changes and the earlier terrain and transport work matched 264 recorded calls or batches. The 12 focused suites passed 244 tests, including 34 protocol checks with the Rust host enabled. An earlier combined build through #1819 passed 298 tests across 13 suites. These runs overlap. The regional policy comparison covered 3,126 decisions and the Windows lookup core was cross-checked with the MSVC target. Windows runtime testing remains open.

Five alternating process pairs compared the tracked dev extension and the combined optimized build. These medians cover warmed, synthetic inputs. Each process includes the Python runtime and the rest of the loaded server. No live downloads, in-game driving or end-to-end startup timing was included.

| Workload | Wall ms, dev → combined | Process CPU ms | Peak RSS KiB |
| --- | ---: | ---: | ---: |
| Plan 20 km of a route | 2.46 → 0.46 | 2.46 → 0.46 | 72,920 → 77,360 |
| Plan 500 km of a route | 66.84 → 9.53 | 66.75 → 9.53 | 74,108 → 78,568 |
| 3,000 clearance estimates | 215.23 → 104.59 | 215.20 → 104.60 | 72,800 → 76,972 |
| 200,000 urgent scopes | 246.57 → 59.31 | 246.53 → 59.33 | 72,580 → 76,444 |

The combined processes used more peak memory in these cases. Investigate load cost in a matched release build. In a separate native ownership test in #1818, live RSS with 24,000 deliveries of 64 repeated revisions fell from 38,252 to 9,396 KiB. That workload isolates repeated file paths and does not estimate typical server memory.

## Installer, launcher and world generation proposals

| PR | Work under review | Remaining integration |
| --- | --- | --- |
| [#1824](https://github.com/TecnaGamer/BeamNG.Earth/pull/1824) | Stream texture installation, cache validation and copy with 128 KiB buffers | Source plan, stamp serialization and Python encoder callback |
| [#1825](https://github.com/TecnaGamer/BeamNG.Earth/pull/1825) | Prepare child process environments and isolate worker settings | Launcher, worker supervision and OS process creation |
| [#1827](https://github.com/TecnaGamer/BeamNG.Earth/pull/1827) | Stream imagery correction regions and calculate priorities and wait windows | Python queues, clocks and background workers |
| [#1828](https://github.com/TecnaGamer/BeamNG.Earth/pull/1828) | Decode climate PNG, vote at coasts and look up cliff cells | Broadcast adapter, grid lock and remaining mesh generation |
| [#1829](https://github.com/TecnaGamer/BeamNG.Earth/pull/1829) | Limit decoded mip chains and write compressed strips into final DDS buffers | Batch input and output files are still held until encoding finishes |
| [#1830](https://github.com/TecnaGamer/BeamNG.Earth/pull/1830) | Discover game installations, apply store precedence and choose launch modes | Registry, user choice, platform integration and process startup |
| [#1831](https://github.com/TecnaGamer/BeamNG.Earth/pull/1831) | Route 44 world service requests and select arguments in Rust | Async task ownership, stateful messages and each service implementation |
| [#1832](https://github.com/TecnaGamer/BeamNG.Earth/pull/1832) | Stop imagery submissions before cancelling pending work | Temporary Python fix until Rust owns the worker pools |
| [#1833](https://github.com/TecnaGamer/BeamNG.Earth/pull/1833) | Read Steam settings, parse VDF and split launch options | Root discovery, path choice, launcher and platform integration |
| [#1834](https://github.com/TecnaGamer/BeamNG.Earth/pull/1834) | Guard grade rank subtraction in the absence of a higher road | Rebuild for both platforms and check road generation in game |
| [#1835](https://github.com/TecnaGamer/BeamNG.Earth/pull/1835) | Reuse height and coordinate grids with independent eviction | Python cache and disk adapters |
| [#1836](https://github.com/TecnaGamer/BeamNG.Earth/pull/1836) | Scalar geodesy, distances and grid frame transforms | Python array conversion and callers |
| [#1837](https://github.com/TecnaGamer/BeamNG.Earth/pull/1837) | Standalone Steam launch monitoring, timing and retry policy | Process control and launcher prompts |
| [#1838](https://github.com/TecnaGamer/BeamNG.Earth/pull/1838) | Plan collision patches and read strided height grids | Mesh file ownership and placement |
| [#1839](https://github.com/TecnaGamer/BeamNG.Earth/pull/1839) | Share source digests across texture plans | Manifest selection and cliff overrides |
| [#1844](https://github.com/TecnaGamer/BeamNG.Earth/pull/1844) | Simplify routes, decode guarded polylines and sample elevation profiles | DEM queries and provider clients |
| [#1845](https://github.com/TecnaGamer/BeamNG.Earth/pull/1845) | Translate waypoints, maneuvers and lane guidance | Provider JSON and Python record adapter |
| [#1846](https://github.com/TecnaGamer/BeamNG.Earth/pull/1846) | Build the shared DDS encoder without PyO3 | Connect the native installer and package it |
| [#1847](https://github.com/TecnaGamer/BeamNG.Earth/pull/1847) | Select app paths, dialogs and prompts | Settings IO, process creation and platform interaction |
| [#1848](https://github.com/TecnaGamer/BeamNG.Earth/pull/1848) | Read launcher logs in batches and decide readiness, rotation and diagnostics | Process, clock and UI integration |
| [#1849](https://github.com/TecnaGamer/BeamNG.Earth/pull/1849) | Compute worker profiles, cache ceilings and memory limits | Host probes, environment and worker pools |
| [#1850](https://github.com/TecnaGamer/BeamNG.Earth/pull/1850) | Validate localized labels, catalog selection and confirmation prompts | Platform locale, JSON and Unicode format adapters |
| [#1851](https://github.com/TecnaGamer/BeamNG.Earth/pull/1851) | Generate and select fallback highway shields | Tag normalization, index IO and state lookups |
| [#1852](https://github.com/TecnaGamer/BeamNG.Earth/pull/1852) | Probe cache folder writes without overwriting existing files | Folder settings and real Windows filesystem tests |
| [#1853](https://github.com/TecnaGamer/BeamNG.Earth/pull/1853) | Build GPS queries and apply provider retry limits | HTTP transport, JSON and response parsing |
| [#1854](https://github.com/TecnaGamer/BeamNG.Earth/pull/1854) | Manage stream claims, orphan expiry and detached terrain | Token creation, storage, event loop and IO |
| [#1855](https://github.com/TecnaGamer/BeamNG.Earth/pull/1855) | Classify server crashes and stop messages | Process supervision and UI |
| [#1856](https://github.com/TecnaGamer/BeamNG.Earth/pull/1856) | Account for memory pressure and choose when to shed work | Platform measurements, callbacks and pool actions |
| [#1857](https://github.com/TecnaGamer/BeamNG.Earth/pull/1857) | Choose among installs and launch preferences | Interactive input, game process and Steam |
| [#1858](https://github.com/TecnaGamer/BeamNG.Earth/pull/1858) | Write installed texture records with exclusive temporary files | Installer orchestration and empty-install path |
| [#1859](https://github.com/TecnaGamer/BeamNG.Earth/pull/1859) | Validate cliff manifests and read cached sources in bounded blocks | Source downloads and image processing |
| [#1860](https://github.com/TecnaGamer/BeamNG.Earth/pull/1860) | Release temporary slices in road, bus and rail kernels | PyO3 array interfaces and in-game memory checks |
| [#1861](https://github.com/TecnaGamer/BeamNG.Earth/pull/1861) | Manage protocol stream queues and dispatch events | Python event loop and service handlers |
| [#1862](https://github.com/TecnaGamer/BeamNG.Earth/pull/1862) | Track game lifetime and select game processes | Platform process queries and launch |
| [#1863](https://github.com/TecnaGamer/BeamNG.Earth/pull/1863) | Choose between Linux profiles and reuse game log scans | Steam and Proton runtime tests |
| [#1864](https://github.com/TecnaGamer/BeamNG.Earth/pull/1864) | Pack road columns and rebuild plans using array views | Python objects and cached plan consumers |
| [#1865](https://github.com/TecnaGamer/BeamNG.Earth/pull/1865) | Compare installed files without whole-file reads | Installation, rollback and Windows filesystem tests |
| [#1866](https://github.com/TecnaGamer/BeamNG.Earth/pull/1866) | Write terrain chunks from snapshots and coordinate pruning | Thread launch, metadata and validation |
| [#1867](https://github.com/TecnaGamer/BeamNG.Earth/pull/1867) | Assemble GPS replies from decoded positions | JSON objects and geometry and instruction callbacks |
| [#1868](https://github.com/TecnaGamer/BeamNG.Earth/pull/1868) | Read the game log and classify status messages | Thread waits, actual game logs and UI |
| [#1869](https://github.com/TecnaGamer/BeamNG.Earth/pull/1869) | Find and choose native, Windows and Proton user directories | Filesystem adapters, prompts and installation |
| [#1870](https://github.com/TecnaGamer/BeamNG.Earth/pull/1870) | Snapshot and restore road layers | Column descriptors, writer queue and files |
| [#1871](https://github.com/TecnaGamer/BeamNG.Earth/pull/1871) | Choose scheduler limits and coalesce road warm-up requests | Worker callbacks, JSON parsing and CellKey objects |
| [#1872](https://github.com/TecnaGamer/BeamNG.Earth/pull/1872) | Evaluate feature switches and settings dependencies | Schema metadata, JSON and early startup adapter |
| [#1873](https://github.com/TecnaGamer/BeamNG.Earth/pull/1873) | Schedule preload work and cancel superseded plans | Event loop, executor and callbacks |
| [#1874](https://github.com/TecnaGamer/BeamNG.Earth/pull/1874) | Select Linux graphics drivers and environment settings | Physical GPU and driver validation |
| [#1875](https://github.com/TecnaGamer/BeamNG.Earth/pull/1875) | Compute map coverage and feature ownership | NumPy inputs, CellKey objects and error reporting |
| [#1876](https://github.com/TecnaGamer/BeamNG.Earth/pull/1876) | Reuse road layouts and measure their memory footprint | Python container ownership and build callbacks |
| [#1877](https://github.com/TecnaGamer/BeamNG.Earth/pull/1877) | Apply restart limits and ground overrides | Supervisor, settings and OS process control |
| [#1878](https://github.com/TecnaGamer/BeamNG.Earth/pull/1878) | Share 64 server options and validation rules | Argument parser, help rendering and startup |
| [#1879](https://github.com/TecnaGamer/BeamNG.Earth/pull/1879) | Handle profiler subscriptions, expiry, backpressure and publication | Collectors, task wrappers and event loop |
| [#1880](https://github.com/TecnaGamer/BeamNG.Earth/pull/1880) | Resolve initial destinations and defer unused file reads | Game-file corpus and Windows validation |
| [#1881](https://github.com/TecnaGamer/BeamNG.Earth/pull/1881) | Admit, prioritize and retry late road work | Threading, notifications and service calls |
| [#1882](https://github.com/TecnaGamer/BeamNG.Earth/pull/1882) | Find Steam, Game Mode and sandboxed runtime paths on Linux | Launch and Steam runtime validation |
| [#1884](https://github.com/TecnaGamer/BeamNG.Earth/pull/1884) | Interpolate and project road rings and remap ranges | Layer ownership and remaining road assembly |
| [#1885](https://github.com/TecnaGamer/BeamNG.Earth/pull/1885) | Prepare stock models and terrain and stream checks on cache hits | Install orchestration and packaging |
| [#1886](https://github.com/TecnaGamer/BeamNG.Earth/pull/1886) | Choose worker limits and gate far work | Executor ownership and startup |
| [#1887](https://github.com/TecnaGamer/BeamNG.Earth/pull/1887) | Collect prewarm materials together and create triangle layouts | File decoding and task scheduling |
| [#1888](https://github.com/TecnaGamer/BeamNG.Earth/pull/1888) | Plan terrain packs and reuse source hashes | Source enumeration and image decoding |
| [#1889](https://github.com/TecnaGamer/BeamNG.Earth/pull/1889) | Track watchdog windows and saturation | Worker processes and callbacks |
| [#1890](https://github.com/TecnaGamer/BeamNG.Earth/pull/1890) | Cache launcher settings and avoid repeated parsing | Startup I/O and process orchestration |
| [#1891](https://github.com/TecnaGamer/BeamNG.Earth/pull/1891) | Fix completed jobs that raised TimeoutError in the Python baseline | Required by #1897, no Rust credit |
| [#1892](https://github.com/TecnaGamer/BeamNG.Earth/pull/1892) | Plan hybrid CPU splits, thread limits and loading boosts | Hardware discovery and affinity I/O |
| [#1893](https://github.com/TecnaGamer/BeamNG.Earth/pull/1893) | Select BeamMP settings and launcher paths | Live BeamMP and Windows validation |
| [#1894](https://github.com/TecnaGamer/BeamNG.Earth/pull/1894) | Route the console, trim logs and forward stream writes | Terminal and GUI adapters |
| [#1895](https://github.com/TecnaGamer/BeamNG.Earth/pull/1895) | Select bridge, tunnel and ground intervals and compute part keys | Height solving and road construction |
| [#1896](https://github.com/TecnaGamer/BeamNG.Earth/pull/1896) | Prepare distant terrain and accumulate packed visibility masks | DEM sampling and cache control |
| [#1897](https://github.com/TecnaGamer/BeamNG.Earth/pull/1897) | Wait for worker slots and process completion events | Process runner and cancellation |
| [#1898](https://github.com/TecnaGamer/BeamNG.Earth/pull/1898) | Assemble one RGBA pack while releasing decoded inputs | Replace Pillow callback and archive reads |
| [#1899](https://github.com/TecnaGamer/BeamNG.Earth/pull/1899) | Read hybrid CPU topology evidence and validate startup snapshots | Platform probes and affinity writes |
| [#1900](https://github.com/TecnaGamer/BeamNG.Earth/pull/1900) | Plan source server startup and restart supervision | Source entry point and process I/O. start.py was absent from both audited packages |
| [#1901](https://github.com/TecnaGamer/BeamNG.Earth/pull/1901) | Handle BeamMP consent, readiness and process ownership | Multiplayer client and user interface adapters |
| [#1902](https://github.com/TecnaGamer/BeamNG.Earth/pull/1902) | Index mounted texture replacements and filter irrelevant entries | Mod manager JSON and strict ZIP enumeration |
| [#1903](https://github.com/TecnaGamer/BeamNG.Earth/pull/1903) | Stream bridge chain distance and height calculations | Tunnel clearance and remaining road generation |
| [#1904](https://github.com/TecnaGamer/BeamNG.Earth/pull/1904) | Batch PMTiles directory lookups and coordinate cache reads | HTTP and decompression adapters |
| [#1905](https://github.com/TecnaGamer/BeamNG.Earth/pull/1905) | Project far horizon coordinates and build maximum-height pyramids | DEM providers and selection |
| [#1906](https://github.com/TecnaGamer/BeamNG.Earth/pull/1906) | Check DDS dimensions, mip chain size and freshness | Staging, writes and prefill coordination |
| [#1907](https://github.com/TecnaGamer/BeamNG.Earth/pull/1907) | Expire worker profiler jobs and copy each live row once | Queue ingestion, shared worker storage and telemetry |
| [#1908](https://github.com/TecnaGamer/BeamNG.Earth/pull/1908) | Choose update prompts, explicit approval and restart handling | Updater I/O, native dialogs and actual platform testing |
| [#1909](https://github.com/TecnaGamer/BeamNG.Earth/pull/1909) | Validate Overture catalogue releases and publish bounded session hints | Transport, JSON, gzip and thread ownership |
| [#1910](https://github.com/TecnaGamer/BeamNG.Earth/pull/1910) | Validate add-on registry, local launch options and reviewed releases | Settings I/O, JSON and regex adapters |
| [#1911](https://github.com/TecnaGamer/BeamNG.Earth/pull/1911) | Compute warm road cell order and promote bridge lanes | Bounding box adapter, distance callback and queue submission |
| [#1912](https://github.com/TecnaGamer/BeamNG.Earth/pull/1912) | Stream distant terrain cover and swap deltas | Tile source I/O and world state |
| [#1913](https://github.com/TecnaGamer/BeamNG.Earth/pull/1913) | Replace tunnel portal crossing matrices with indexed scans | Remaining tunnel and road mesh generation |
| [#1914](https://github.com/TecnaGamer/BeamNG.Earth/pull/1914) | Assemble range reads directly in the destination buffer | Filesystem, lease and executor adapters |
| [#1915](https://github.com/TecnaGamer/BeamNG.Earth/pull/1915) | Reuse parsed options for report and launcher profile selection | Parser and child process operations |
| [#1916](https://github.com/TecnaGamer/BeamNG.Earth/pull/1916) | Rank places and select nearby building outlines with bounded storage | Map data readers, cell traversal and label cleanup |
| [#1917](https://github.com/TecnaGamer/BeamNG.Earth/pull/1917) | Index Overture file bounds once per collection | Network access and catalogue storage |
| [#1918](https://github.com/TecnaGamer/BeamNG.Earth/pull/1918) | Isolate ledger tests that use the same process-wide connection | Test change only |
| [#1919](https://github.com/TecnaGamer/BeamNG.Earth/pull/1919) | Track restart generations and process ownership | Lock, subprocess and cleanup adapters |
| [#1920](https://github.com/TecnaGamer/BeamNG.Earth/pull/1920) | Plan sea and lake tiles and reuse terrain projections | Water and elevation providers |
| [#1921](https://github.com/TecnaGamer/BeamNG.Earth/pull/1921) | Resolve bridge overlap and stream profile smoothing | Road data and ground sampling |
| [#1922](https://github.com/TecnaGamer/BeamNG.Earth/pull/1922) | Plan terrain material installation and retain only requested ZIP names | ZIP decoding, image conversion and file replacement |
| [#1923](https://github.com/TecnaGamer/BeamNG.Earth/pull/1923) | Sample elevation rasters by block and group reads | TIFF metadata, window composition, caching and codec adapters |
| [#1924](https://github.com/TecnaGamer/BeamNG.Earth/pull/1924) | Classify map cache paths and legacy entries | Filesystem operations |
| [#1925](https://github.com/TecnaGamer/BeamNG.Earth/pull/1925) | Select and rank map labels in Rust | World cache, Unicode methods and array conversion |
| [#1926](https://github.com/TecnaGamer/BeamNG.Earth/pull/1926) | Dispatch prefill work and verify wet layers | Source, encoding, writing and pacing callbacks |
| [#1927](https://github.com/TecnaGamer/BeamNG.Earth/pull/1927) | Prepare world server commands and settings snapshots | Subprocess operations and cleanup |
| [#1928](https://github.com/TecnaGamer/BeamNG.Earth/pull/1928) | Filter low roads in cached elevation cells | Road providers and world data |
| [#1929](https://github.com/TecnaGamer/BeamNG.Earth/pull/1929) | Ease bridge grades and stream smoothing windows | Road callers and terrain queries |
| [#1930](https://github.com/TecnaGamer/BeamNG.Earth/pull/1930) | Select fuel and charging station candidates | Source columns and Unicode matching |
| [#1931](https://github.com/TecnaGamer/BeamNG.Earth/pull/1931) | Detect blank tiles and missing imagery with per-column state | Decoding, input contiguity and source selection |
| [#1932](https://github.com/TecnaGamer/BeamNG.Earth/pull/1932) | Parse map geometry and clip and simplify rings | Source readers, projection and column adapters |
| [#1933](https://github.com/TecnaGamer/BeamNG.Earth/pull/1933) | Search place names without concatenating neighbouring cells | Disk cache, network and language selection |
| [#1934](https://github.com/TecnaGamer/BeamNG.Earth/pull/1934) | Publish launch settings and restart state | Platform callbacks, install and process lifecycle |
| [#1935](https://github.com/TecnaGamer/BeamNG.Earth/pull/1935) | Assemble optional PNG photo rows and chunks | Platform zlib and output file operations |
| [#1936](https://github.com/TecnaGamer/BeamNG.Earth/pull/1936) | Fit vertical curves for bridge decks | Final lift and diagnostics |
| [#1937](https://github.com/TecnaGamer/BeamNG.Earth/pull/1937) | Build channel surfaces and index river confluences | Terrain providers and outline callbacks |
| [#1938](https://github.com/TecnaGamer/BeamNG.Earth/pull/1938) | Filter building footprints and copy retained feature ranges | NumPy geometry adapters |
| [#1939](https://github.com/TecnaGamer/BeamNG.Earth/pull/1939) | Fuse vegetation scatter and edge placement | Projection and sampling adapters |
| [#1940](https://github.com/TecnaGamer/BeamNG.Earth/pull/1940) | Benchmark first terrain and far tiles with synthetic elevation | Developer tool only |
| [#1941](https://github.com/TecnaGamer/BeamNG.Earth/pull/1941) | Rank geocode results, merge duplicates and find nearest roads | Unicode tables and provider requests |
| [#1942](https://github.com/TecnaGamer/BeamNG.Earth/pull/1942) | Select launcher folders, graphics and server options | Platform adapters, install and process lifecycle |
| [#1943](https://github.com/TecnaGamer/BeamNG.Earth/pull/1943) | Apply road settings and refresh affected trackers | Message dispatch and tracker callbacks |
| [#1944](https://github.com/TecnaGamer/BeamNG.Earth/pull/1944) | Index river roads and connect directional river ways | Cell and frame adapters |
| [#1945](https://github.com/TecnaGamer/BeamNG.Earth/pull/1945) | Assemble directed bridge paths and clearance intervals | Terrain and profile callbacks |
| [#1946](https://github.com/TecnaGamer/BeamNG.Earth/pull/1946) | Smooth vegetation canopy and place tree peaks | Raster reads and projection |
| [#1947](https://github.com/TecnaGamer/BeamNG.Earth/pull/1947) | Compute feature bounds and outer-ring centres | Geometry and frame caches |
| [#1948](https://github.com/TecnaGamer/BeamNG.Earth/pull/1948) | Write standard mesh records and indexed material runs | Shape assembly and shading adapters |
| [#1949](https://github.com/TecnaGamer/BeamNG.Earth/pull/1949) | Sequence launcher restarts with bounded state | Game, process, telemetry and readiness callbacks |
| [#1950](https://github.com/TecnaGamer/BeamNG.Earth/pull/1950) | Generate search requests and parse geocoder results | Network, cache and dispatch |
| [#1951](https://github.com/TecnaGamer/BeamNG.Earth/pull/1951) | Select and assemble river pieces | JSON and cache-key callbacks |
| [#1952](https://github.com/TecnaGamer/BeamNG.Earth/pull/1952) | Stream terrain photo and snow classification | Terrain decoding, file publication and provider callbacks |
| [#1953](https://github.com/TecnaGamer/BeamNG.Earth/pull/1953) | Order mesh vertices and calculate shading attributes | Mesh partitioning and input array conversion |
| [#1954](https://github.com/TecnaGamer/BeamNG.Earth/pull/1954) | Select vegetation by climate zone and elevation | Raster and elevation adapters |
| [#1955](https://github.com/TecnaGamer/BeamNG.Earth/pull/1955) | Resolve game locations and inspect installation metadata | Platform file and process callbacks |
| [#1956](https://github.com/TecnaGamer/BeamNG.Earth/pull/1956) | Split bridge branches and sample grade at junctions | Profile fitting and terrain callbacks |
| [#1957](https://github.com/TecnaGamer/BeamNG.Earth/pull/1957) | Assemble shape metadata and compress geometry directly | Input conversion and draw preparation |
| [#1958](https://github.com/TecnaGamer/BeamNG.Earth/pull/1958) | Encode and read sparse sea raster blocks | Disk storage and water level calculation |
| [#1959](https://github.com/TecnaGamer/BeamNG.Earth/pull/1959) | Classify regional terrain and bound shoreline buffers | Raster loading and output orchestration |
| [#1960](https://github.com/TecnaGamer/BeamNG.Earth/pull/1960) | Validate radio controls and order tuning commands | Event loop, audio and status delivery |
| [#1961](https://github.com/TecnaGamer/BeamNG.Earth/pull/1961) | Parse launcher arguments and select terminal behavior | Startup and terminal I/O |
| [#1962](https://github.com/TecnaGamer/BeamNG.Earth/pull/1962) | Prune mesh materials and group triangles | Mesh preparation and array conversions |
| [#1963](https://github.com/TecnaGamer/BeamNG.Earth/pull/1963) | Generate planted orchard and farm rows | Feature selection and terrain sampling |
| [#1964](https://github.com/TecnaGamer/BeamNG.Earth/pull/1964) | Index bridge segments and project deck stacks | Road inputs and profile callbacks |
| [#1965](https://github.com/TecnaGamer/BeamNG.Earth/pull/1965) | Batch vegetation shoreline probes | Shore and elevation callbacks |
| [#1966](https://github.com/TecnaGamer/BeamNG.Earth/pull/1966) | Finalize coastal rasters and river levels | Source polygons, DEM queries and file access |
| [#1967](https://github.com/TecnaGamer/BeamNG.Earth/pull/1967) | Sample terrain surfaces and write projected grids by row | Elevation and custom coordinate frames |
| [#1968](https://github.com/TecnaGamer/BeamNG.Earth/pull/1968) | Apply world graphics settings and update building reach on pose | Server state and graphics messages |
| [#1969](https://github.com/TecnaGamer/BeamNG.Earth/pull/1969) | Derive current weather and hourly rain history | Network, caching and task scheduling |
| [#1970](https://github.com/TecnaGamer/BeamNG.Earth/pull/1970) | Format launcher notices and startup diagnostics | Console, localization and special wrapping |
| [#1971](https://github.com/TecnaGamer/BeamNG.Earth/pull/1971) | Plan radio directories and choose FCC shards | Networking and JSON decoding |
| [#1972](https://github.com/TecnaGamer/BeamNG.Earth/pull/1972) | Read compiled shapes and edit vertex spans | Python callbacks, public objects and rim tooling |
| [#1973](https://github.com/TecnaGamer/BeamNG.Earth/pull/1973) | Generate vineyard placements and terrain-aligned rows | Sampling and tile emission |
| [#1974](https://github.com/TecnaGamer/BeamNG.Earth/pull/1974) | Fit deck profiles and evaluate grade constraints | Road inputs and profile callbacks |

The combined work through #1831 removes mercator.py, leaving 368 top-level server Python files and all 16 root Python candidates. These changes still require rebuilt native extensions. None of these file counts establishes readiness for either package.

Five alternating pairs per case on Linux x86-64 compared the shipped dev extension with local optimized builds, using synthetic inputs and no hardware GPU. The imagery rows are from a combined build and the other rows from individual branches. RSS is the entire process peak, including Python and any earlier stages in that benchmark.

| Workload | Median wall ms, dev → candidate | Process CPU ms | Peak RSS KiB |
| --- | ---: | ---: | ---: |
| Install one 64 MiB cached texture and stamp it | 105.09 → 66.18 | 105.08 → 66.16 | 83,588 → 22,284 |
| Prepare colour regions ten times at 84.5° N | 328.70 → 62.96 | 180.47 → 42.30 | 54,556 → 58,796 |
| Prepare shadow regions ten times at 84.5° N | 277.52 → 70.21 | 230.14 → 54.34 | 56,096 → 60,492 |
| Five 512×512 cliff climate lookups | 131.65 → 13.08 | 131.69 → 13.10 | 61,468 → 47,932 |
| Encode 24 grayscale 1024² BC4 images with four threads | 3,357.95 → 3,408.88 | 12,385.78 → 12,162.23 | 96,724 → 69,460 |
| 50 searches over synthetic Steam, Epic and manual copies | 114.01 → 18.73 | 48.42 → 9.12 | 12,364 → 23,560 |

The BC4 memory saving came with a small elapsed-time cost in an otherwise quiet run. With concurrent builds the median elapsed-time penalty grew to about one second. The imagery workloads used more peak memory. The isolated discovery process includes the cost of loading the native extension, already used elsewhere in the launcher. Compare matched release builds on both platforms before using these figures to set defaults.

The installer and launcher proposals passed 57 texture and installation tests, 292 environment and supervisor tests and 301 launch and installation tests in separate runs. Some suites overlap. The discovery core passed a Windows MSVC compile check. The request router matched 45 recorded batches with in-process services, including failures, unknown names and closed clients.

During integration the shadow worker and imagery shutdown stalled while each held the lock the other needed. A local reproducer also stalled on unmodified dev. With #1832 the reproducer completed ten times and the 11 imagery-related suites passed 341 tests with two skips. A separate optimized Linux build combining work through #1832 matched all 240 recorded calls or batches and passed 267 tests, including 36 protocol checks with the Rust host enabled.

The Steam reader matched 12 batches and passed 286 launcher and installation tests. Three warm reads of a synthetic 16 MiB configuration used a median 182 ms of process CPU, down from 2,908 ms. Peak RSS fell from 51,444 to 50,108 KiB for this case and grew from 28,084 to 33,724 KiB with 20,000 small game entries. The core compiled for Windows MSVC. The grade fix matched five recorded output arrays and passed 12 tests including AVX2 on and off and thread caps of 1, 2, 3 and 8.

### Combined and standalone checks

The optimized Linux combination through #1839 plus #1844 matched all 325 recorded calls or batches. Its 31 Python suites passed 672 tests, including the 36 protocol checks with the Rust host enabled. Rust passed 749 kernel and 17 transport tests with one ignored kernel test. This is an unmerged local combination. No compiled modules are included in these proposals.

On warm synthetic data, 160 hot 1,024² height requests fell from 526 to 337 ms and peak RSS from 105,948 to 101,652 KiB. The reopen test used about 4 MiB more. A 30,000-position scalar test fell from 204 to 47 ms, while eight full grids rose from 57 to 75 ms across fresh processes. Process CPU for those grids was 54 versus 53 ms. The grid result varied substantially with concurrent work. Reusing 100 collision patches for 500 requests took 394 versus 238 ms with 4.4 MiB more peak RSS. Four simplifications of a synthetic 6,000-point route took 319 versus 4.37 ms. These timings cover individual operations. Measure a real drive on both release targets before drawing conclusions about the whole game.

A standalone Linux test executable combined game discovery, mode choice, Steam options, child environment construction, texture planning, cache reuse, stamping and a simulated game-process event. It passed ten tests without linking Python, PyO3 or NumPy. A second executable linked the installer and source-plan cores to #1846. It encoded all 277 textures from the bundled manifest with three threads. An independent run of the dev installer with two threads produced identical paths, cache keys, lengths and SHA256 hashes. Both runs used fresh outputs. Neither exercised an actual BeamNG process. The launcher and world server in both packages still need Python.

The optimized standalone log monitor reduced process peak RSS from 68,072 to 32,784 KiB on a 22.7 MB synthetic log. A separate Linux test for 100 roads generated identical ordered signs and used 23 versus 158 ms of CPU, with 0.6 MiB more peak memory. The 44 worker profile defaults stayed unchanged. The unoptimized session sweep passed all 50 targeted tests, including two drive simulations with crashes. In an isolated optimized check, 5,000 folders took 0.95 versus 2.73 ms per sweep, while 32 took 9.16 versus 4.47 µs. Live driving remains untested.

The Linux combination through #1854, including the picker environment key classification from #1847, matched all 562 recorded calls or batches. Across 47 suites, 976 tests passed and one optional pyosmium test was skipped. The environment inventory suite passed on rerun after the key classification fix.

For #1860, 300 groups of 4,096 features grew resident memory by a median 72,556 KiB on dev and 52 KiB with the temporary slice fix across five alternating pairs. Process CPU fell from 548 to 502 ms and elapsed time rose from 735 to 767 ms. A 64 MiB file comparison in #1865 reduced peak RSS from 85,308 to 20,276 KiB. For #1866, 40 repeat terrain publications fell from 469 to 27 ms, with identical file digests. Five initial publications rose from 163 to 200 ms in the same benchmark under load and a second fresh test showed a small improvement. The effect on first generation remains uncertain.

The optimized Linux combination through #1867 matched 1,109 recorded calls or batches across 40 adapters. Across 58 suites, 1,244 tests passed and one was skipped after two reruns. The original run found five keys missing from the translation scanner after moving the crash messages to Rust. The #1855 checker fix passed all 14 locale tests. A pool test took 1.10 seconds against a 0.95 second threshold during concurrent builds. All 93 pool tests passed in isolation with the original thresholds. The combined debug build passed 809 kernel and 17 transport tests with one ignored kernel test.

A separate Linux harness joined the transport from #1817, incoming queue from #1861 and subscription policy from #1879. It answered all 24 probe requests, sent no reply for the 12 unsubscribe messages and drained all 12 connections over three start and shutdown cycles. The harness supplied the JSON glue and linked no Python runtime. It did not generate a world. The packaged server still handles dispatch and collection through Python.

Synthetic road cache results varied by operation. Four snapshots of 16 × 4 MiB arrays in #1870 reduced process CPU from 252 to 145 ms and peak RSS from 231,824 to 167,668 KiB. Restore timings were mixed. For #1875, 2,000 scalar queries fell from 38 to 4.5 ms CPU, while four batches of 100,000 boxes rose from 48.6 to 54.1 ms. Across coverage and ownership together peak RSS fell from 49,916 to 41,288 KiB. The #1878 option parser used about 0.13 ms more CPU at setup.

The combined debug build through #1882 matched 1,733 recorded calls or batches across 55 adapters. In 29 suites it passed 1,034 tests. The 12 skipped dirt-road tests ran separately with the experimental roughness and banking values (BNE_DIRT_BUMP=1 and BNE_DIRT_BANK=0.015). All 113 grading tests passed in that run. The two configurations and the earlier 58-suite run have overlapping coverage.

When applying these branches together, keep each registration in the kernel and host modules exactly once. The dispatch table in #1831 already handles report_context and report_saved beside the #1879 profiler request. Use #1822 for padded vertex selection and #1875 for box coverage and ownership. Keep the #1847 environment classification and the #1855 translation checker changes. Include #1834 before testing grading in debug builds. Each combination needs its own rebuild, source inventory and integration tests.

The optimized Linux combination through #1890 matched 2,017 recorded calls or batches across 62 adapters. All 1,079 tests passed across 34 suites after replacing the two outdated cliff-settings mocks in #1839 with local source files and rerunning that suite.

For #1896, the median process peak fell from 79,996 to 68,496 KiB across seven pairs on synthetic 250 km terrain. Creating three rings took 26.13 → 19.37 ms CPU. In #1898 the median peak for 4096² PNG decoding and assembly fell by 48,648 KiB for packed materials and 64,840 KiB for color maps. Packed-material CPU increased in five fresh process pairs and decreased over eleven warm pairs. The console and queue bindings in #1894 and #1897 also add small per-call overhead. These measurements exclude gameplay.

When combining #1812 and #1898, retain both native checks and use _collect_sources once in prefill. Keep pack_image for its direct callers. Apply #1891 once before the queue changes in #1897. The local verification branches are temporary integrations, with no change to dev or release binaries.

The optimized Linux combination through #1898 matched 2,347 recorded calls or batches across 70 adapters and passed 1,396 tests in 45 suites with no skips. These overlap earlier runs. The debug candidate with #1905 passed 16 distant-terrain tests, including three local server runs that change the geographic origin. The synthetic DEM benchmark at a half-width of 1,573 km fell from 146.13 to 36.87 ms CPU, with median peak RSS of 65,512 → 57,848 KiB.

On a synthetic fan of 500 decks in #1903, additional peak RSS fell from 3,388 to 280 KiB. For #1904, six batches of 64 tiles sharing one directory leaf in a synthetic archive took 119.3 → 68.3 ms CPU, using eight fetch workers, simulated HTTP and temporary disk writes. The cached DDS validation in #1906 took 18.75 → 8.94 ms CPU for 2,000 current files. None of these tests measures full world generation.

The optimized combination through the initial #1906 revision matched 2,703 recorded calls or batches across 78 adapters and passed all 1,384 tests in 36 suites. For the source supervisor replay we supplied the original checkout root and script path to the adapter after absolute paths differed across worktrees. The recorded outputs stayed unchanged. The later #1906 revision shares the checked size calculation with the photo ledger.

The #1907 profiler snapshot fixture with 512 active and 120 recent jobs fell from 108.51 to 50.65 ms CPU per 100 snapshots, with higher overhead when enabled but empty. For #1911, 75 synthetic road warm-up calls at 80°N took 80.90 → 16.48 ms CPU. The #1912 optimized isolated 1,024² cover fixture took 23.92 → 4.52 ms CPU. The unoptimized debug candidate was slower. The #1913 crossing fixture with two 1,001-point paths reduced peak RSS from 98,904 to 48,204 KiB.

The local Cargo index marked the existing locked serde 1.0.229 release as yanked during a standalone build check. The locked builds pass. Check the upstream reason, review a supported version and revalidate the dependency graph before release.

The #1913 Linux build passed 955 enabled Rust tests serially with one ignored. Parallel testing exposed a timeout in a shared ledger socket test. With the #1918 test mutex, all 15 ledger tests passed eight times with six test threads.

For #1914, warm unaligned 16 MiB reads took 233 → 76 ms CPU. For #1916, searching 40,000 synthetic building footprints took 129.4 → 63.0 ms CPU. The #1919 temporary process bridge added about 43 ns per mocked poll. In #1920, the mixed lake and river fixture took 200.71 → 112.52 ms CPU while the low shoreline took 227.11 → 230.06 ms. For #1921, peak process RSS fell from 108,704 to 45,444 KiB on a 4,096-point bridge envelope. For #1922, 300 warm terrain material checks took 27.91 → 10.85 ms CPU. These are local component benchmarks.

The optimized Linux combination through #1917 matched 3,521 recorded cases across 89 adapters. Of 33 suites, 32 passed initially. The bridge inventory still expected a Python write that moved to the native adapter in #1819. With the updated inventory the bridge suite passed all 54 tests, bringing the total to 1,088 passed and none skipped.

For #1923 the isolated optimized elevation sampler on 500,000 warm queries took 190 → 25 ms CPU bilinear and 320 → 9 ms nearest, with identical sample and mask hashes. Median process peak RSS fell from 139,448 to 61,800 KiB. For #1925, ten street-label calls on 1,200 features took 89.29 → 26.99 ms. For #1927, 180 mocked starts took 898 → 778 ms CPU with explicit cliff cache and 784 → 796 ms without. For #1928, filtering 162,000 cached road points took 4.38 → 1.22 ms CPU. Raw line resampling showed no consistent improvement.

The optimized Linux combination through #1928 matched 674 recorded cases across 13 adapters and passed all 852 tests in 21 suites. These suites overlap with earlier runs. For #1931, the isolated CPU median for five synthetic 1,024² half-missing imagery tiles fell from 624.24 to 19.55 ms. Incremental peak RSS went from 28,820 to 1,152 KiB. The #1932 map changes matched a nine-cell synthetic archive byte for byte.

For #1933, peak process RSS of a 48,000-row lookup fell from 98,880 to 80,196 KiB. The #1934 mocked settings path took 446 → 467 ms CPU at first launch and 527 → 453 ms at restart per 130 calls. For #1937, finding confluences in 100 synthetic 80-node rivers took 47.17 → 5.53 ms. Filtering 60,000 synthetic building footprints in #1938 took 23.89 → 2.10 ms CPU and peak RSS fell from 90,780 to 52,672 KiB. These measurements exclude game rendering and network delivery.

The optimized Linux combination through #1938 matched 1,500 calls across 23 adapters and passed 1,086 tests in 29 suites with five skips after correcting the archive source guard. #1917 and #1932 both affect the same base archive fingerprint. Keep mapgeom sources before stacindex sources and both sets of functions. The combined base fingerprint was `c129c616f00224f5`. Both STAC alone and the combination matched 106 geometry and archive calls plus 37 STAC calls and passed all 23 archive and bundle tests.

In five alternating runs of #1940 with synthetic terrain and 700 far tiles, dev and the combination through #1928 returned identical content. Median CPU was 6.030 vs 6.034 s, elapsed 7.827 vs 7.911 s, first block 3.515 vs 3.869 s and peak process RSS 334,108 vs 321,420 KiB. The runs shared the machine with other jobs and used the tracked dev kernel and a local optimized build. They do not establish an end-to-end speedup. The isolated #1946 canopy benchmark on four 1024² grids reduced median peak process RSS from 101,192 to 69,840 KiB.

#1948, #1953 and #1957 cover the three mesh writing steps. The optimized isolated #1948 writer used 176.89 → 57.97 µs CPU on 1,217 vertices and 15.45 → 5.06 ms on 65,000. The three changes together passed 59 existing CDAE and farfield tests using optimized isolated extensions. Plain and compressed synthetic shapes were checked against dev, including splits, collisions, multiple detail levels and non-ASCII names. This does not measure in-game startup.

In #1952 a synthetic 512² block with a 4096² photo required 298,696 → 99,908 KiB peak process RSS and 55.823 → 6.015 ms CPU, including terrain and PNG writes. #1958 reduced sparse plane packing from 14.77 to 3.46 ms and median incremental peak RSS from 12,520 to 1,332 KiB. The bounded launcher history in #1949 trades slower mocked starts for constant space. Median CPU for 80 launches was 283 → 295 ms and for 80 ten-restart sessions 312 → 341 ms.

The optimized Linux combination through #1955 plus #1957, #1958, #1968 and #1971 matched 2,656 recorded cases across 20 adapters. The isolated optimized graphics interface passed 82 server and graphics tests. The corresponding radio directory check passed all 34 protocol agreement tests. These are separate checks from the full integration run.

Isolated CPU results on synthetic inputs include 37.0 → 15.4 ms for 1088² coastal raster finalization (#1966), 155.02 → 125.85 ms for 1024² coordinates (#1967), 853.89 → 31.01 µs for an unchanged 65,000-vertex edit (#1972) and 219.30 → 39.42 ms for a large vineyard parcel (#1973). The graphics wrapper itself was slower in #1968. Its native pose path skips that wrapper. See each PR for workload, limitations and memory measurements. These timings cannot be added to estimate world startup.

## Evidence for each PR

- Capture a nonempty production call and an error or edge case on unmodified `dev`. Use `tools/portcheck/replay.py` where applicable. Prove that a changed result fails. Report synthetic fixtures separately from game sessions.
- Keep the computation in a Rust core with no Python types. A temporary versioned binding can call it during migration. Require the interface explicitly and list new exports for the maintainer rebuild. Follow [the contribution guide](../CONTRIBUTING.md).
- Replay in separate processes. Compare bytes, ordering, cache hits, errors and retries. Test ties and rounding boundaries. Investigate the first difference before expanding scope. Review cache keys and refresh formats and goldens for deliberate changes.
- Compare at least three matched runs per variant on the same machine. Report medians for wall time, process CPU time and peak resident memory. For the server include workers and record retained memory, queue depth and time to first driveable block. Keep cold and warm results separate.
- Record the baseline commit, platform, build options, input provenance, what ran, remaining non-Rust dependencies and untested paths. Link the PR in the migration record as sections land.

## Exit checks

- [ ] Start, generate, drive, reconnect, cancel, restart and stop the standalone Rust server on both platforms without Python installed. Pass deterministic offline, cold and warm generation, multiplayer and in-game checks.
- [ ] Build both release artifacts from the reviewed commit. Recursively inventory the EXE and extracted AppImage, including nested archives, game payload, bootstraps, dynamically loaded helpers and downloaded runtime requirements. Reconcile every executable component against a build dependency manifest, linker inputs and runtime observations.
- [ ] Confirm zero remaining non-Rust first-party server, launcher and helper logic. Match every retained adapter and external library to its review. Check for embedded interpreters, bytecode, frozen archives, scripts, native libraries and static objects. Fail on unknown components. File suffixes or a Rust source percentage alone cannot establish this.
- [ ] Verify install, upgrade, rollback, offline and online launches and clean shutdown on Windows and Linux with BeamNG. Publish performance results, output comparisons, provenance and any explicitly approved scope decisions with the release review.
