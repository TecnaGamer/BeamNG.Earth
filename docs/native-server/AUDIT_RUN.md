# Running the native world server (#2120, 7d546373)

2026-12-27. Everything here comes from commands run in this session unless marked "claim". Raw logs: `nhlogs/`.

## Result

- `native/world-server` and `native/launcher` build and start. The process serves hello, a ticketed first block, ground queries, a neighbour block, ticket release and a clean stop. No Python is involved.
- For the same synthetic elevation mirror, terrain files and ground replies are byte-equal to dev's Python server at every place tried (12 blocks, 3,400 ground heights, details below).
- It is far from a world server. It answers 5 of 44 routed request types and only runs with `--offline --imagery off --surface off --airports off --near-visual terrain` and an already filled elevation cache. No far field, roads (one opt-in preview apart), buildings, trees, map, search or downloads.
- A staged copy of the #2059 AppImage content runs in a root without Python and installs the mod. The AppImage file itself was not built (tool and runtime are outside downloads).

## Build

Copy of `native server mod` from the head (VERSION, tools, LICENSE, CREDITS.md, SOURCES.md added later), rustc 1.100.1, release profile, LTO off, 2 jobs, nice 15, `--locked` from crates.io.

| Step | Result |
|---|---|
| world-server tests, build | 1 min 26 s |
| launcher `--features cached-world` | about 3.5 min in total, 7,631,272 byte ELF |
| launcher `--features bundled-mod` | 67 s more, 9,307,240 byte ELF |

First launcher build failed because my export lacked `VERSION`, which `native/launcher/src/cached_world.rs:369` includes. This is not a fault of the branch. The crates are not self-contained: `build.rs` also reads `server/data/class12.bin`.

`world-server` is a library. The executable is `native/launcher` (`earth-launcher --server`), and it needs the optional feature `cached-world`. Without that feature `--server` ends with "this source build cannot run the world server yet" (`native/launcher/src/main.rs:133`).

`.github/workflows` and `tools/*.py` do not name `native/launcher`, `world-server` or `world-host`. So these crates are not built or tested by dev's CI as it stands in this head.

## Tests

| Suite | Passed | Failed | Ignored |
|---|---|---|---|
| world-server | 273 | 0 | 0 |
| launcher, `cached-world` (175 + 14 + 15 + 7 + 9) | 220 | 0 | 1 |
| launcher, `bundled-mod` (175 + 17 + 17 + 7 + 9) | 225 | 1 | 1 |

The failure is `direct_launch_uses_the_served_profile_and_reaps_on_early_exit` (`native/launcher/tests/cached_join.rs:1196`): "cannot confirm that BeamNG.drive is closed". It fails every time here (4 of 4). Cause: this container's process 1 has the same user (root) and refuses `readlink /proc/1/exe` (EACCES). `linux::scan` in `native/launcher/src/cached_world/presence.rs` then reports "unknown" and the launcher refuses. In a private process namespace the test passes. So it is an effect of running as root here. Ordinary users should not hit it, since a process that hides its exe belongs to another uid from their view (reasoned, not tested).

`world-host`, `transport`, `elevation` and `texdds` have their own suites. I did not run them.

## No Python, shown three ways

1. `ldd`: libgcc_s, libc and the loader only. No `pyo3`, `PyObject`, `libpython` or `python` string in the binary.
2. `/proc/<pid>/maps` and the process tree, sampled every 0.1 s in 12 runs: one process, one executable, those three libraries.
3. Started in a chroot that holds only the ELF, the three libraries and the fixture, under `strace -f`: one exec besides chroot, no other program, no Python path opened, bind to 127.0.0.1 only, and the only connect goes to its own port at shutdown. The block had the same SHA-256 as dev's. Log: `nhlogs/jail.txt`.

## Same bytes as dev

Harness: `hostrun_common.py`, `hostrun_one.py`, `hostrun_places.py`. The elevation mirror is synthetic and was written with dev's own `Dem._mirror_put`. The native program found it under the same path (`dem/decoded/v5m3/f858b3afb604ec39/g1`), so the cache key and `.f32z` format agree too. dev = c329067d with its committed `earthfast.abi3.so` (20f330f7...), real `earthd.py` process.

| Check | Result |
|---|---|
| First block 2048 x 2048 at 46.5, 8.0, `.ter` | equal, 12,582,937 bytes, sha256 `5e81a3d9903a...` |
| Neighbour block 512 m east, `.ter` | equal, `e7953cde62dd...` |
| Height PNG, both blocks | pixels equal. File bytes differ: native about 4.98 MB, dev 4.00 MB (24 % larger) |
| 400 ground heights | equal |
| 5 more places (34 S, 64 N, 3,000 m amplitude, equator, 179.995 E), z14 | `.ter`, ground (300 each) and reply fields equal |
| Same 5 places at the default zoom (z15/z16 tiles present) | equal |
| Negative control: one sample of one tile raised by 1 m | block hash changes |
| Repeatability | one hash over all 30 runs of both servers |

Differences seen in replies: native has no `koppen` in `anchor_ready` and always says `provisional: true` (dev says false when roads and grading are off). Native's hello lacks `startFixed`, `startSettings`, `turbineGeo`, `wetPacks`, has empty `apiCaps` (dev: `placeDetails`) and an empty `overtureRelease`.

dev kept the first block's files for more than 5 s after `terrain_release` with roads off, native removed them at once. Not explained.

## What it does not answer

I sent 35 of the 44 routed types to both servers with rough generic arguments (9 left out: they install, update, or switch the anchor). Native replied to `prepare_terrain` and `ground`. dev replied to 21 (one of them late), among them geocode, route, places, stations, plants, map labels, areas, cache map, air traffic. In native everything else falls into `_ => {}` (`native/launcher/src/cached_world/backend.rs:188`): silent, no error reply, so the mod gets no answer to a map or search request. After the first pose native sent only `gravity`. dev sent `far_tile`, `far_swap`, `far_done`, `ground_ahead`, `credits` and more.

Option gate: `native/launcher/src/cached_world.rs:84`. `main.rs:101,145-147` still refuse normal game sessions, worker processes and add-ons.

## Speed and memory

Fresh process, fresh copy of the cache and profile for every run, order rotated. OS file cache and dev's `.pyc` files warm. Memory is the PSS sum of the process tree sampled every 0.1 s. CPU is user + system of the tree. Medians, minimum to maximum in brackets.

Series A, 6 rounds, load average 10 to 17 from other jobs. "dev min" has roads, grading, traffic, map tiles, trees and prefetch switched off. "dev default" keeps them on, but offline they find no data.

| | native | dev min | dev default |
|---|---|---|---|
| Start to listening, s | 0.013 (0.010-0.039) | 2.50 (1.70-3.00) | 3.00 (2.31-3.51) |
| Start to first block, s | 2.15 (1.61-3.04) | 8.16 (5.00-8.85) | 10.65 (9.10-17.09) |
| CPU to first block, s | 1.18 (1.13-1.20) | 3.27 (2.96-3.52) | 4.58 (4.32-4.80) |
| Peak memory to first block, MB | 19.5 | 396 | 488 |

In series A dev lowers itself (nice 10, idle scheduling, two cores), native does not. On a busy machine that makes dev's wall time look worse. Series B removes it: "dev flat" = dev min plus `--nice 0 --pin off --sched normal --load-boost off`, 6 interleaved rounds, load 9 to 11.

| | native | dev flat |
|---|---|---|
| Start to listening, s | 0.010 (0.005-0.015) | 1.78 (1.52-1.93) |
| Start to first block, s | 1.48 (1.31-1.68) | 4.59 (4.37-4.92) |
| CPU to first block, s | 1.17 (1.08-1.18) | 3.08 (2.87-3.49) |
| Peak memory to first block, MB | 19.4 (19.3-19.6) | 400 (399-403) |
| Processes | 1 | 4 |

Series B is the fairer one: about 3.1 times faster to the first block, 2.6 times less CPU, 20 times less memory. In dev about 1.8 s of the 4.6 s is startup.

Do not read this as the gain of a finished port:
- Native does a small part of the work. dev loads and starts everything it needs later (all modules, worker pools, NumPy, climate, far field). Native's memory will grow with each moved subsystem.
- dev's block code is already Rust (earthfast). Most of the difference is interpreter start, worker processes and orchestration, not terrain arithmetic. dev's log gives about 1.1 s CPU for the block's heights (`heightsCpu`), against 1.17 s for native's whole run to the first block.
- After the first block dev also builds a far field, so whole-session CPU (9.7 s against 1.5 s), peak (732 MB against 26 MB) and next-block time (5.5 s against 0.5 s) compare different work.
- Left out: downloads and decoding of source tiles (the mirror was ready), roads, grading, surfaces, imagery, buildings, several players, long drives, the game, Windows, release LTO.
- The machine was shared and busy. Trust CPU and memory more than seconds.
- Native sets no niceness, idle class or core pinning (the README leaves this to the host). dev does, to protect the game. This has to come before real use.

## Python-free AppImage prototype (#2059)

State: open PR, checks green at c9bcf11f. Those checks do not cover the launcher crates (see Build). Builder: `tools/build_offline.py`, also present in #2120, extended there for the Windows EXE and prebuilt textures. It is Python and stays on the build machine.

Contents by its own input rules, staged with its `package_inputs()`:
- `AppRun`, a symlink straight to the Rust ELF, plus `usr/lib/BeamNG.Earth-Offline/`
- 1,506 mod files, 161.4 MB (836 .dae, 249 .webp, 153 .lua, 90 .ogg, 88 .json, ...)
- LICENSE, CREDITS.md, SOURCES.md, THIRD_PARTY.txt (must be supplied), icon, desktop file
- no .py, .pyc, .so or wheel, and one ELF
- 46 crates in the dependency tree (own ones included)

I ran the staged folder through `AppRun --no-game` in a root without Python (own /proc and /dev/null bound in):

| | First start | Second start |
|---|---|---|
| Mod | installed, 1,513 files with logs and block, 250.8 MB | "current" |
| Listening after | 230 s | 0.69 s |
| First block after | 232 s | 2.22 s |
| CPU | 154 s | 1.25 s |
| Peak memory | 277 MB | 21.7 MB |

Same block hash as dev, exit 0. The long first start is texture encoding (LTO off, nice 10, busy machine). The PR claims 56 s fresh. The optional prebuilt textures of #2097 are meant to remove it, not tested here.

It needs /proc and /dev/null. Without them it stops with a one-line error.

Missing for a release:
1. The world server itself: 39 of 44 request types, all online providers, far field, final graded terrain and everything placed on it.
2. Normal launcher work: game sessions other than direct offline ones, updates, BeamMP, add-ons, consent and settings dialogs, engine patch.
3. Data that `tools/build_app.py:170-265` ships and this package does not: bridge, tree, turbine, power plant, oil well, lidar and sign tables, `server/data`, weather sound files and helper, certificates. The class map is compiled in.
4. glibc: the ELF built here needs 2.39. A release has to be built on the oldest supported system (2.35, per the plan).
5. Signing, reviewed third-party notices, and the static libfuse source and relinking duty (named open in the PR).
6. Extract mode leaves about 160 MB behind per start (claim in the README). I did not test mounted start, the live game or Windows.
7. CI that builds and tests these crates, and a release workflow that uses them.

## Repeat it

Binaries: `hostrun/earth-launcher-cached`, `hostrun/earth-launcher-bundled`. Scripts: `hostrun_*.py`, `appdir.py`, `series*.sh`. I removed the source copies, the fixture and the target folder. To run again, export `server` and `VERSION` of c329067d to `hostrun/dev`, run `hostrun_fixture.py`, then `hostrun_one.py native 1` and `hostrun_one.py devflat 1`.
