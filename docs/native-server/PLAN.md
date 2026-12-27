# Route: the world server 100 % in Rust, Python dropped

Goal and definition of done: `GOAL.md`. This plan replaces `PLAN-1.md` (kept). It builds on the native server that already exists in the open rust/* PRs.
Audits: `AUDIT_PRS.md` (PRs), `AUDIT_COVERAGE.md` (coverage), `AUDIT_RUN.md` (built and run).
State read: 2026-12-27, dev c329067d; native head #2120 = 7d546373; merge base 8c09ea1d. New numbers here come from the commands in section 15. **Estimate** and **proposal** mark the rest. No dates are promised.
Checked once more against the code; corrections are listed in `PLAN_CHECK.md`.

## 1. In short

1. **Build on #2120. Do not start a second native server.** The new `native/world` workspace, its host crate and the `earthworld place-details` first PR of PLAN-1 are dropped.
2. **What exists:** a Rust program without Python that serves offline terrain. 12 of 12 `.ter` blocks and 3,400 ground heights equal dev's bytes. It handles 9 of 76 incoming message kinds (2 fully, 7 partly) and 1 of 26 worker jobs, partly.
3. **What is missing:** nearly all world content, every download, and any way to use the Python that still does this work. The seam to Python workers (N5) is the most important new piece.
4. **First draft to publish now (N1):** build and test the eight native crates in CI on Linux and Windows. About 110 lines, based on #2120's own branch. Today CI runs none of their 724 tests.
5. **Landing without new PRs:** read ten existing PRs of the chain in order instead of 71. All ten are green, and all ten merge with today's dev without a text conflict (checked).
6. **Reading list for the maintainers: 246 PRs become 10 + 5 batches + 11 leftovers.** 225 of the 246 could be closed, if they agree. We close nothing. Not in this count: seven older batches to decide on and 29 open Python-bound batch drafts (section 11).
7. **Stop publishing Python-bound function batches.** Feed their pure parts and recorded cases into the native server.
8. **Python lines in dev hardly fall until late.** N8 (native owner of the sessions) takes the first 15,106 lines out of the package, not out of the repository. The repository falls only with the scenery and road ports.
9. **The size is larger than the Python count.** `earthfast` is Rust, but about 72,600 of its 157,361 non-test lines stand in items with Python types (PLAN-1). They have to be freed as well (section 6).

## 2. Why build on it: the check

| Question | Existing server (#2120) | New host (PLAN-1) |
|---|---|---|
| Runs without Python | yes: 3 system libraries, one process, also in a chroot (run) | nothing written |
| Output equal to dev | 12 `.ter`, 3,400 heights equal; a changed sample is noticed (run) | to be proved |
| Session owner, leases, file tickets, anchors, rebase | written, tested over real sockets | up to 16,042 Python lines to port (H3) |
| Time and memory to the first block, medians of 6 | 1.48 s, 19.4 MB, 1 process; dev 4.59 s, 400 MB, 4 processes. Dev does far more work, so this is no forecast | unknown |
| Drift against dev after 5 days | 6 stale places, all small | none, as nothing exists |
| Python seam | **none** | designed, not written |
| CI | **none** | planned |
| Review load | 71 open PRs, +70,347 lines, readable in 10 portions | the same work again, on top of the 71 |

**Result:** the audits do not show that building on it is worse. A new host would need the two missing pieces, seam and CI, too. Starting again would add a second host to a repository whose guide forbids second copies.
What would change this: the maintainers reject the native line (D1), or Windows needs a new design (N1).
Two ideas of PLAN-1 fall away because of what exists:
- **The relay in front of Python (F1b, H1).** The Python server can already record a session (`BNGE_HOST_RECORD`, protocol.py:29; only with `BNGE_HOST=on`, which is off by default) and `tools/hostreplay.py` sends the frames to any port. It is a sender, not a comparer: the recorded anchor numbers, tickets and session claims are the old server's. A comparison needs a player that puts in the new ones and matches the answers; that work belongs to N6. A second process between game and server is not needed for proof. The old and the new server are chosen per start, not per message.
- **The key tag in `revisit.py`.** Variables named `BNE_*` are already part of the keys of kept items, plans and facts, and unlisted `BNGE_*` variables of the block key (revisit.py:655-668, 1085-1116; blockcache.py:228). The native host only has to set two for its Python workers (section 9).

## 3. What is taken over

Eight crates, 61,536 lines with tests, fixtures and lock files. None uses PyO3 (their lock files name neither pyo3 nor numpy).

| Crate | Role from now on | From the plan's view |
|---|---|---|
| `native/earthfast/transport` | sockets, frames, pose merging, session recorder | done, except a time limit for a stuck client |
| `native/world-server` | pure rules: options, geodesy, terrain, roads, gravity, queues, memory, CPU | home for new pure world code until a second crate is justified |
| `native/earthfast/world-host` | session thread, elevation, land cover, map tiles, weather, snow | the host (old H3) |
| `native/elevation`, `float-cache`, `ground-query` | decoding, heights at points | done |
| `native/launcher` | launcher, and today also the server's backend (`cached_world*`, 3,624 lines) | the backend moves to its own crate (N4) |
| `native/texdds` | textures at install | needs dev's update in place (N3) |

**Doubled code: which version wins** (batch crates compared with #2120, file by file; #2123 conflicts only in `mapcells.rs`, to decide by hand).

| Draft | Overlap | Lines (18+ characters) not in #2120's file | Winner |
|---|---|---:|---|
| #2133 `transport` | 807 lines | 6 | #2120 (adds queueing without a copy and wake-ups) |
| #2131 `world-server`, `elevation`, `float-cache` | 752 lines | 65, mostly `geodesy.rs` (34) and an older `resident.rs` (26) | #2120, plus `checked_distance` and the rule for non-finite input from `geodesy.rs` |
| #2134 `launcher` | 254 lines | 18 | #2120, plus the path helpers in `app_paths.rs` |
| #2122 `texdds` | 304 lines | 14, older form | #2120 |
| #2127 | flattening core | 97 % of its new Rust is in #2120 | #2120 |

## 4. How it gets onto dev

Rules kept: no force push, no merge into dev by us, no duplicate PR, nothing closed by us.

The chain is straight: each PR contains the one before. So a maintainer can read only these ten; each shows the next portion once the previous one is in dev. The heads exist already and nothing new is opened.

| Portion | Read PR | Files touched / lines added (lines without lock files) | Contains PRs | Content |
|---|---|---:|---:|---|
| 1 | #2018 | 42 / 8,319 | 1 | pure core: options, terrain, geodesy |
| 2 | #2023 | 44 / 6,823 | 1 | session host, transport, elevation |
| 3 | #2025 | 75 / 12,225 | 2 | first block, launcher |
| 4 | #2052 | 37 / 4,674 | 17 | moves, rebase, elevation sources |
| 5 | #2058 | 41 / 3,935 | 4 | mod install, direct game start |
| 6 | #2070 | 41 / 5,844 | 1 + 10 (#2059-#2066, #2068, #2069) | AppImage, gravity, weather |
| 7 | #2084 | 38 / 4,388 | 10 | winter and snow |
| 8 | #2091 | 27 / 2,955 | 5 | land cover materials |
| 9 | #2112 | 71 / 13,260 | 14 | road rules |
| 10 | #2120 | 31 / 6,666 | 6 | map tiles, roads in the first block |

Checked twice with `git merge-tree`: all ten merge with dev without a text conflict. Portions 1-8 also merge with the heads of #2161, #2136, #2141 and #2213, and portion 8 with dev plus all three road PRs together. Portion 9 conflicts with #2141 (`specs.rs`); portion 10 with #2161 (`pmtiles.rs`) and #2141.

- **Order:** reading can start now. By the user's rule the road PRs #2161, #2136, #2141 land first; after that dev is merged once, as an ordinary commit, into #2120's branch. Portions 1-8 need no commit from us unless dev changes under them.
- **How a portion is taken matters.** Taken as a merge commit, the next PR shrinks by itself. Taken as a squash ("take of #N"), the next one shows add/add conflicts. The answer is always "keep the later version", checked by comparing the crate folders with the PR head.
- **Risk to players is small:** nothing in the shipped app starts these crates. The portions do edit sources of the shipped kernel (portions 4-7, 9 and 10: `native/earthfast/src`, for example 24 files, +3,234/-1,833 in portion 9) to split pure cores from bindings. The number of `wrap_pyfunction!` lines stays 1,163. In all, the ten portions change 48 kernel files (+8,369/-4,430). The checked-in module changes only when it is rebuilt, but that happens for other reasons too (3 commits in the last 30 days of dev), and these edits then reach players. In favour: CI rebuilds the kernel from source (`tools/build_native.py`) before its tests, and all ten are green. Portion 5 also changes one message of the mod (`core.lua`, the note about a wrong game folder) and adds an optional field to `protocol_table.json`.

**What could be replaced (for the maintainers to decide)**

| Of the 246 | Count | Proposal |
|---|---:|---|
| The ten portions | 10 | read |
| Other PRs of the chain | 51 | contained by commit; could be closed |
| #2059-#2066, #2068, #2069 | 10 | 99 % the same Rust lines; could be closed |
| Listed as replaced by the 12 batches | 164 | could be closed once the maintainers accept that: 74 through the five world-builder batches to read, 90 through the seven that mostly repeat #2120 (section 11) |
| In neither line | 11 | #1809 (goal text, needs an update), #1815, #1816 (licences), #1852, #1918, #1940, #2032, #2042 to read; #1897, #1917, #1932 not needed as Python bindings |

## 5. First step to publish now: N1

**Draft: "Native world server: build and test its crates in CI on Linux and Windows"**
Base branch: `rust/cached-road-terrain` (#2120), head `native/ci-native-server`. Not based on dev, because the crates are not there: against dev it would show 70,000 lines and duplicate #2120. `quality.yml` runs for a PR to any base (`on: pull_request` without a branch filter). When #2120 has landed, its base is set to dev.

| File | Content | Lines (estimate) |
|---|---|---:|
| `tools/native_server_gate.py` (new) | runs `cargo test --release --locked` for the crates below (as the wxrelay job does; all known results are from the release profile, and texture encoding is slow without it), one shared target folder; stops at the first failure; prints the test count per crate; fails if a crate ran 0 tests; fails if a `native/**/Cargo.toml` outside `vendor/` is in none of three lists: tested here, tested elsewhere (earthfast, radio, weathersynth, wxrelay, serverlist), known as untested (dempack, roadscan, roadsys, satdecode, viewer, wxsky_frames); prints absent crates, so it also works on portions 1-9; `cargo tree` must not show pyo3 or numpy | 85 |
| `tools/quality_gate.py` | one line in `commands`, after the Lua tests; runs on both systems in the job "regression" | 1 |
| `.gitignore` | target folders of the new crates | 8 |
| `docs/ARCHITECTURE_FOR_CONTRIBUTORS.md` | one row: what the crates are, not shipped, how to test | 2 |
| fixes for Windows failures that the first run shows | only faults in tests or paths; anything larger gets its own draft | 0-50 |

| Crate | Features tested | `#[test]` today |
|---|---|---:|
| `world-server`, `elevation`, `earthfast/transport`, `float-cache`, `ground-query`, `texdds` | none | 259, 3, 19, 2, 4, 13 |
| `earthfast/world-host` | `map-tiles,country-bands,worldcover,wet-roads,snowpack-field` | 178 |
| `launcher` | default; `cached-world`; `bundled-mod,weather-http,snowpack-reader` | 246 |

**Proof in the PR**
1. Local Linux run as a normal user, with the numbers per crate. Known so far: world-server 273 passed; launcher 220 passed with `cached-world`; with `bundled-mod` 225 passed and 1 failed, only because process 1 of that container has the same user. `world-host`, `transport`, `elevation` and `texdds` have never been run by us.
2. CI green on Linux and Windows, with those counts in the log.
3. Negative controls, run locally and reported: one changed constant in `terrain.rs`, one crate missing from the list, one pyo3 dependency. Each must turn the gate red.
4. CI time before and after. The regression job on Windows took 24 min of its 45 min limit, on Linux 16 min (#2218). If Windows goes above 38 min, move the step into its own job in `quality.yml`. That is a workflow edit and needs a maintainer.
5. The same gate on a local throwaway merge of #2120 with dev, not pushed, in a clone of its own. CI on this base says nothing about dev. This answers the largest open question: whether the merged tree compiles and which fixed snow values change. (By reading, the kernel files that the crates include changed in dev only in `snow.rs` and `snowpack.rs`, and gained no new `crate::` use.)

**It does not claim** speed, coverage or readiness. No Python, protocol, cache, `VERSION` or kernel number changes.
**Why this first:** every later proof depends on it, it is small, it touches no road or batch file, and it tells the maintainers whether the 71 PRs work on Windows, which nobody has shown.

## 6. The next steps

Sizes are estimates in changed lines unless marked "Python": code lines to port, from PLAN-1's count. The W, N6 and N7 rows sum to 165,180 of 180,285; the other 15,105 are the shared base (F2, F4, F5, F7), named below the W table. Every kind goes through: ported (bytes equal on recorded cases), opt-in, default, removed.

### N: the native server

| Step | Content | Size | Needs | Proof |
|---|---|---:|---|---|
| N2 | **Compare the native with the Python server in the gate:** synthetic elevation written by `dem.py`, both servers started, `.ter`, decoded height PNG, ground replies and reply fields compared; accepted differences in a list. From the working scripts `hostrun_*.py` (487 lines). Plus the drift list: every native function with its Python source and a hash; reports, does not block | 500 | N1 | equal on both systems; one changed height sample must fail |
| N3 | **Catch up and repair:** the 6 stale rows of `AUDIT_PRS.md` section 7 (German imagery sources, season help, season date, New Zealand scrub, mod update in place, greeting) and the defects of `AUDIT_COVERAGE.md` section 6: catch a panic in a terrain build; free a crashed game's files; read the RAM; first point outside the block; answer or log unknown requests. (The HTTP defect waits for F5.) | 600, two drafts | N1, N2 for the scrub | a failing test first for each; the scrub block equal to dev |
| N4 | The backend leaves the launcher: crate `native/earthfast/world-app` with the program loop; the launcher only calls it. Pure move | 3,700 moved, 100 new | portion 10 landed or no open edits there | same tests, same bytes |
| N5 | **Seam to Python workers** (section 7), first with one job: `build`. The worker then makes **all** blocks of the session, provisional and graded (`build` does both), because the two sides number materials differently (section 9). Swapping graded for provisional under the car waits for N6 (a). The native start check has to be opened for this mode: today it accepts only offline, without imagery, surface and airports (`cached_world.rs:73-87`) | 1,300, likely more | N2, N4, P2, P3 for this job | graded block files equal to the Python server's; worker killed, hung or out of memory: job repeated, session lives |
| N6 | Session parts, one draft each: (a) ready set, refresh, block base, staged swap, `terrain_patch`; (b) far field; (c) tile streams, 20 kinds; (d) sea, bridge spans, turbines, plants, ground ahead; (e) map and place answers; (f) add-ons, updates, reports, telemetry, restart; (g) radio, live sound, saved areas, preload, sharing | Python 25,903 (PLAN-1's H2, H2b, H3, H3b, H5), less what exists (not measured) | N5; F5 for (f), (g); P3 for the kinds used; P4 or the native kind for (d), (e); W1 for saved areas; road PRs for (c), (d) | recorded event traces: same frames in the same order; per file the comparers of `tools/portcheck` |
| N7 | Supervisor and scheduler: priority classes, late and warm queues, memory tiers and watchdog, low priority and core choice so that the game is not slowed, clean-up of shared caches. The rules exist without a caller (`world-server/src/host`, `membudget`, `placement`) | Python 8,674, partly there | N5 | each memory tier, 3-hour run, frame times with the game on Windows |
| N8 | **Native server becomes the default owner,** one memory tier at a time; the Python server stays in the package as a switch for one release | small | N6 complete, N7, W1 (with F4, F5), P1-P4, D2, D11 | full sessions on both systems; no job, message or file missing against dev |
| N9 | Remaining kinds native, Python workers gone; the pure cores of `earthfast` freed from Python types and linked by the native crates | W steps, plus the kernel (about 72,600 lines of Rust in items with Python types, to split or replace) | W2-W7, F6, F7 | section 8 |

### P: small preparations in Python (from PLAN-1, still valid)

| Step | Content | When |
|---|---|---|
| P1 | `raise_open_files` out of earthd.py and `Abandoned` out of pools.py into small modules, old names kept. Without it neither file can leave the package: `blockworker.py:60`, xproc, grading, roadsys and deckseat import pools, `sharehelper.py:45` imports earthd | after the road PRs, before N8 |
| P2 | One `is_worker()` helper: dem.py:779, 1791, mtarchive.py:967, xproc.py:1004 now; mapdata.py:2081, 3724 after #2161. Without it a Python worker started by a Rust program would act as the main process and clean shared files. Its parent guard (blockworker.py:600) must get the host's process id handed in: under Wine the fallback `os.getppid()` ends the worker at once (its own comment, issue 1389) | with N5 |
| P3 | Described, versioned formats instead of pickles: job arguments and results, the airports run file, skin inputs, warm list. Written and read by Python first | per job; blockworker.py after the road PRs |
| P4 | H0 of PLAN-1: world work that the Python server does in its own process (sea, spans, turbines, plants, map answers) becomes callable as a worker job, without changing the output | with N6 (d), (e) |

### W: world content (order and sizes of PLAN-1 kept)

| Step | Python code lines | What exists natively | Rest | Needs |
|---|---:|---|---|---|
| W1 elevation, block heights | 6,365 | mostly: sampling, coding, filters, reading the mirror | downloads and answer ledger, polar source, Canada's corrections, sea carving, writing the mirror | F4, F5 |
| W2 far field, imagery | 8,076 | zoom choice only | all | W1, F6 |
| W3 map data | 10,248 | nine layers from map tiles | joined tags, OSM, Parquet | F5, F7 |
| W5 roads, plans, grading (with W4, shared queries) | 35,803 | road rules and provisional flattening (portions 9, 10) | plans, joints, decks, tunnels, grading | W3; road PRs |
| W6 buildings, furniture, rail, road surface, signs, plants | 57,205 | pure parts in the batches | all | W5 or W4 |
| W7 blocks | 12,906 | provisional block | graded block, base photo, patches | W1-W6 |

Foundations: F4 (locks, packs, keys; the recordings of batches 41-46 help), F5 (one HTTP client with netfetch's rules, replaces `forecast.rs`), F6 (JPEG, WebP lossy, TIFF, AVIF), F7 (own Parquet reader). F2, F4, F5 and F7 replace 15,105 Python code lines (base 3,068, files and network 3,061 and 8,976). F1 is dropped. F2 (numbers as Python and NumPy give them) becomes one shared module in `world-server`, first by removing its own doubles. F3 is N2 plus `hostreplay.py`.

### L: launcher, package, end

| Step | Content | Needs |
|---|---|---|
| L1/L2 | `native/launcher` (15,470 lines) becomes the launcher: online sessions, updates, BeamMP, consent, add-ons, engine patch are missing. Python: 6,514 lines at the top level, 2,595 in server modules | N8, D7, D8 |
| L3 | One package without PyInstaller, from the prototype `tools/build_offline.py`; glibc 2.35, data tables, signing, notices, release checks for Python files | L2, N9 |
| L4 | Native builder for the decision archive (`tools/build_decisions.py`, `hosting/decisions-builder/run.py`) | W5, F5 |
| L5 | Remove `server/*.py`, top-level `.py`, their tests, `earthfast`'s bindings | L3 stable, L4 |

**Order of drafts:** N1, N2, N3a, N3b, then N4, P2, N5; then N6 (a) and (b) beside F5 and W1. At most four native drafts open at once, N2 and N3 each on N1. N4 and later wait for the answer to D1 before they are published; work can go on locally.
**Count (estimate):** 120 PRs is 180,285 divided by 1,500 **Python** lines each (PLAN-1: 129 to 143). It is a lower bound, not a forecast: a PR also holds the new Rust, its tests and, later, the removal. The 41 open batches add 105,867 Rust lines and remove 19,884 Python lines, about 5 to 1, tests and bindings included. If 1,500 **changed** lines is the limit, expect about 240 (2 to 1) to 640 (5 to 1); at 25 ports each about 440. D13 must say which lines are meant.

## 7. The seam to Python workers (N5)

- **Shape:** the native host starts `BeamNG.Earth --job-worker` (Python, from the same package). Frames on stdin and stdout: job number, kind, described arguments; answer: result, fault record, files written. No pickle, no shared Python object.
- **Python side:** `server/jobworker.py` (about 250 lines) calls `blockworker.init` and the 26 existing functions unchanged. So output, caches and keys are dev's own. It also has to do what earthd.py does before it starts workers: run id, shared tables, airports file. That may double its size.
- **Rust side** (about 700 lines): start, credits, cancel flag, time limit, kill and replace, memory per process, log lines. Later the same supervisor runs native workers (D14).
- **First job `build`** (blockworker.py:1025): its result is a file plus a small record, and the native host already has tickets for such files. It is the most visible gain: finished instead of provisional ground.
- **Messages without a native handler** become a worker job (map answers) or get a clear refusal. Nothing is dropped in silence as today (`backend.rs:188`).
- **Roll-out:** a start option for developers, then testers. Players keep the Python server until N8. Both servers never run in one session.
- **Not possible this way:** a native process cannot share the Python server's 287 and 164 session attributes. That is why the owner changes once, at start, and not message by message.

## 8. When Python can be deleted

| Python | Code lines | Leaves the package | Leaves the repository |
|---|---:|---|---|
| `earthd.py`, `pools.py`, nine small modules | 15,106 | N8 default on all tiers, switch removed one release later, **P1 done, the share helper native** (it imports earthd) and the launcher no longer calling `earthd.main` (`launcher.py:550`) | after W7 and the last importer; 118 test modules import earthd |
| Rest of the process and host modules | 6,870 | with the last Python worker (N9) | same |
| Elevation, far field, imagery, map data | 24,689 | when no Python worker reads them: after W5-W7 | same |
| Roads; blocks | 35,803; 12,906 | road and block kinds native by default | same |
| Scenery | 57,205 | each group once its tile kinds are native by default | same PR |
| Shared base and services (the rest) | 27,706 | with N6 and N9 | same |
| Launcher; `earthfast` bindings | 6,514; 1,163 exports | L3; N9 | L5 |
| Hosting (`aerial-builder`, `decisions-builder`), build tools, test runners | not shipped; hosting is 1,371 raw lines | never in it | L4 for the decision builder; the rest by D12. After L5 the Lua tests and release checks need a runner that is not Python, or Python stays as a development tool |

Conditions each time: the kind has been the default for one release without an open fault; no importer is left; every Python test of it has a named Rust test or a reason (retirement list). A Python function that a batch already replaced by a binding counts as still Python here.

## 9. Caches, keys, files

- **Today the native server keeps no built world item,** so it can leave no wrong one behind. It does write its session folder, the installed mod and, with live weather, a request journal shared between processes (`forecast/rate.rs:22`). This stays so until a kind is proven.
- **Python workers under the native host, no native world kind on:** keys as today; both servers share kept items.
- **As soon as one native kind is opt-in,** the host sets `BNE_NATIVE_KINDS` and `BNGE_NATIVE_KINDS` (kinds and revision) for its workers. By reading, this separates kept items, plans, facts and blocks without a code change. To check first: stores with keys of their own (vegetation cells, lidar height files) and `test_env_keys.py`. BeamMP plan sharing is off in this mode. The price: the tag also changes the plans' switch key, which the decision archives and the baked packs share (revisit.py:1047). Testers in this mode miss those too and build every plan themselves, so its times say nothing about players.
- **When a kind is the default,** it leaves the tag and writes Python's key, because its bytes are proven equal. The id of the native program goes into `REVISIT_ID` and `CODE_ID` from the first shipped build that writes kept items.
- **Native release:** the last Python ids and the `VERSION` text in the block key as constants, or one rebuild for everyone (D3).
- **Material files:** native numbers only the materials it uses; dev's repaint code cannot read that. A session therefore uses one side for all blocks; N6 (a) must end this difference before the graded block is mixed in.
- PLAN-1 section 9 stays valid for pickles, npz, updates from Python and the `.exe` hand-over.

## 10. Tests, determinism, speed, package

- Test rules of PLAN-1 section 10 stay: Python tests unchanged while their code exists; record and replay with a negative control; fail instead of skip; retirement list. N2 is the outside comparison.
- Snow: `world-host` includes dev's `snow.rs` by path and dev changed it (+158 lines). Fixed snow values in native tests may need new numbers after the merge; check them against `snowpack.rs`' own test, do not just overwrite.
- Determinism: `libm` pinned to 0.2.16, already the case; no platform sine or power was found in these crates. Both systems must give the committed digests.
- Speed: same machine, place and cache state, three or more runs, medians. Measured per step that becomes default: first driveable ground, CPU per block and tile, peak and settled memory of all processes. A mixed session has two runtimes and may need more memory than today; that blocks N8 on that tier, not the draft.
- Native sets no low priority, idle class or cores yet. N7 has to do so before any tester plays with it.
- Package rules of PLAN-1 section 11 stay. The prototype holds one ELF, 1,506 mod files and no Python; first start took 232 s, mostly texture encoding; the ELF built here needs glibc 2.39, the target is 2.35.

## 11. The batches: finish, stop or feed

**The 12 older batches,** with the share of their new Rust (files without PyO3) that #2120 already has:

| Group | Drafts (share in #2120) | Proposal |
|---|---|---|
| **Feed** the world builders | #2123 routing (7 %), #2125 maps (15 %), #2128 roads (6 %), #2129 water (9 %), #2132 ground (18 %); together 8,318 lines without PyO3 | read after the ten portions; the only place this code exists. Replaces 74 PRs |
| **Mostly contained** | #2133 (95 %), #2127 (97 %), #2134 (77 %), #2122 (67 %), #2135 (64 %), #2124 (63 %), #2131 (58 %) | do not land before the chain. Afterwards take only the missing pure lines in N and L steps. Whether their Python bindings are still wanted in the meantime is the maintainers' choice. They stand for 90 PRs |

**Drafts #2140-#2171** (Python-bound, 6 % of their Rust without Python types): leave as they are; use as recorded cases.
**This session's drafts** #2207, #2209-#2211, #2216, #2218-#2220: finish CI and the known small fixes (#2209's error text), answer reviews, then stop.

These 21 and 8 drafts are the 29 of section 1. If the maintainers want no more Python-bound code, closing them is their choice too; the user decides whether we suggest it.

**Unpublished:**

| Batch | Proposal |
|---|---|
| 40 cover map, 47-48 and 49-50 models | **hold.** Publishing adds three PRs for Python that N9 deletes anyway. Keep branches, recorded cases and proofs; port the pure part in W6 or N6 (e). Publish only if the user wants fewer Python lines in dev sooner (D4) |
| 39 lane evidence | hold; `lanes.rs` and `specs.rs` of portion 9 cover this subject natively. Compare the recorded cases with them: a useful test for N2 |
| 41-46 revisit (106 functions) | **stop.** Slower than dev; 86 of 6,654 lines are free of Python types. Use the recordings in F4 |

**No new batch** passes Python objects into Rust. Still worth doing: fixes, and splitting a mixed kernel file if no open PR edits it.

## 12. Staying clear of other work

- **Road PRs #2161, #2136, #2141 (their owner lands them).** N1-N3 change none of their files (N3's scrub is in `world-server/src/terrain/cover.rs`). After they land, port to native: `grading.profile_sigma`, `profile_median` and the class table; `pmtiles.Reader.query` for long roads; `_road_specs`, `_spec_prm`, `dual_carriageways`, `_measured_widths`, `_tapers` and the rest of the list in `AUDIT_PRS.md` section 6; and #2136's rule that a road stops where its lengthened tunnel begins, which causes no text conflict and would be missed. Waiting: P1, P3 and P4 in blockworker.py and earthd.py, P2 in mapdata.py, N6 (c) and (d), W5, most of W6.
- **The configured watch that refreshes #2122-#2125, #2127-#2129, #2131-#2135 and #2140 when the roads land.** We never push to these branches and do not merge dev into them. Six conflict with #2120: #2131 from portion 1 on, #2133 from 2, #2134 from 3, #2122 from 5, #2123 from 9, #2127 at 10. Tell the owner of the watch the winners in section 3. If a batch lands first, we resolve it on #2120's branch with an ordinary merge of dev. First verify whether the watch still runs; the handoff leaves that open.
- Follow-up road PRs: #2206 (and #2151, which is inside #2161) also conflict with #2120 in `pmtiles.rs`; #2200, #2201 and #2203 do not.
- **#2213** also changes blockworker, grading, heightmap and worldprops; read again before P3 and W7. **#2166** stays with its reviewer. Seven of the 13 failed rust/* heads fail one Lua memory limit (`test_townsigns.lua:105`); #1980 and #2032 edit that test.
- After each foreign merge: run the drift list, merge dev in as an ordinary commit (`CONTRIBUTING.md:132` asks for a rebase, which needs a force push; the PR says so), repeat N2.

## 13. Decisions needed

| | Decision | Who | Recommendation |
|---|---|---|---|
| D1 | Is the separate native server wanted, outside the kernel module, with a port living beside its Python until the kind is removed? `CONTRIBUTING.md:34` and the port rules say otherwise. And: fixes only in the Python of a subsystem being moved | maintainers | yes to all. No recorded answer exists. Ask in N1's text, with the ten-portion list |
| D15 | How the chain is taken: ten portions or #2120 whole; merge commits or squash; which PRs may be closed | maintainers | ten portions, merge commits, close the 51 + 10, and the 164 when they accept the batches |
| D16 | N1 is a draft on #2120's branch, not on dev; after the road PRs one merge of dev into that branch. The other way without a duplicate: put N1's commit straight onto #2120's branch, no new PR, but it changes a PR marked ready. Note: the goal's own rule says drafts go to dev, so this is an exception the user must allow | user | the draft |
| D4 | Hold the unpublished batches, publish no more Python-bound ones | user | yes |
| D13 | PR size: whole modules with up to 1,500 Python lines replaced (several thousand changed lines) and one proof; or 1,500 changed lines; or 25 ports | user | whole modules, 1,500 Python lines |
| D2 | Ship and sign the native program in dev builds: first off, then opt-in, then default | maintainers | yes, after N7 |
| D14 | Native world jobs as threads or processes | user, then maintainers | threads for ground queries and the provisional block; child processes of the same program for large jobs, with the N5 supervisor. A crash or leak then costs a job, not the session. Confirm with measured memory |
| D3 | Cache ids at the native release | maintainers | constants while bytes are equal, else one rebuild |
| D5, D6 | TLS with system certificates, regex, Unicode tables, own Parquet reader; AVIF and sign text: link the C libraries or accept other pixels | maintainers | yes, `libduckdb` as fallback; link |
| D7 | Add-ons that are Python files run by our Python (`launcher.py:562`) | maintainers | end with one release's notice |
| D8, D9 | Replace the old Windows `.exe` after the hand-over; source installs download the program or build it | maintainers | yes, with a backup; download, cargo for developers |
| D10 | Accepted differences: PNG and npz file bytes with equal content (native height PNG is 24 % larger); no plan sharing between old and new players only if a test shows the need | maintainers | accept; then try dev's PNG settings |
| D11, D12 | Retire old switches, in-process job copies, the SQLite sign index; scope of tools and hosted builders | maintainers; user | yes, before N8; what ships plus the decision builder, the rest later |

**Decided by the user on 2026-12-27:** D16 yes (the N1 draft may be based on #2120's branch), D4 yes (batches 39, 40 and 47-50 on hold, 41-46 stopped, no new Python-bound batches), D13 whole modules with up to about 1,500 Python lines replaced per PR. The decisions of 27 December are in section 16. The other maintainers' decisions are still open.

N1-N3 need only D16. If D1 is answered no: the pure code moves into `native/earthfast` with bindings, and the user has to be told that the goal is then out of reach in this form.

## 14. Risks and progress

| Risk | Stop signal | Answer |
|---|---|---|
| Nobody reviews the chain | no reply on N1 and the ten portions | no new native PRs beyond four; work on locally; ask the user |
| Windows fails in many places | more than 50 lines of fixes in N1 | own draft; N4 waits |
| Dev grows faster than ports: +38,069 / -5,690 raw lines in 30 days | net growth in two counts after D1 | freeze one subsystem at a time; if refused, say so to the user |
| Native copies drift: 6 stale places in 5 days, found by hand | drift list shows rows older than a release | catch up before new ports |
| Mixed session needs too much memory | peak above today's on a tier | that tier keeps the Python server |
| The work is larger than counted: kernel lines bound to Python, Rust and tests per Python line | the first two W ports exceed twice their estimate | new estimate to the user before going on |
| Two versions of one core land | N1 or N2 red after a batch lands | winner table, resolve on #2120's branch |
| Native mode stays a demo | N5 not working after its size doubles | show one graded block by hand first; then decide again |

**Report after every step, all together** (only merged work counts as done):

| | Now |
|---|---:|
| Native tests run by CI | 0 of 724 |
| Incoming messages: native in full / partly / none, of 76 | 2 / 7 / 67 |
| Outgoing messages produced, of 101 | 13, mostly partial |
| Job kinds in the native server: native / by Python worker / none, of 26 | 1 partly / 0 / 25 |
| Stale native places against dev | 6 known |
| Python code lines in `server/`: on dev; in the package | 180,285; 180,285 |
| Open rust/* PRs a maintainer has to read | 246, proposed 21 plus 5 batches (36 more batch drafts open) |
| Portions of the chain in dev | 0 of 10 |
| Python tests with a named Rust replacement, of 12,383 | not counted |

## 15. Sources and limits

- New here, read only: portion sizes with `git diff --numstat` between chain heads (added lines; lock files left out); conflicts with `git merge-tree --write-tree` in a private object folder, since deleted; overlap of batches by line text (18+ characters; same file for crates, any native file for the table in section 11); `#[test]` lines by text; CI times and PR states by `gh api` GET.
- Line overlap is not equal behaviour, and a clean text merge is not a compiling tree. Nobody has compiled #2120 merged with dev.
- From the audits, not repeated: all run results, coverage counts, stale rows, defects (by reading). From PLAN-1: Python sizes, growth, H0's list.
- The key separation in section 9 is from reading; the memory of a mixed session, everything on Windows, and any speed beyond the first block are unknown.
- The old steps: F1, H1 dropped; F3 = N2; H0 = P4; H2, H2b, H3, H3b, H5 = N6; H4 = N7 + N8; W, F4-F7, L kept.

## 16. Decisions of 27 December 2026 (user)

- D1: yes, a separate native server is wanted. Six native drafts may be open (#2224, #2227, #2229, #2231, #2234, #2237).
- Road rules: the native copy (`native/world-server/src/terrain/roads*`, 33 files, about 9,800 lines) is frozen. When #2161, #2136 and #2141 are in dev, one shared Rust version is made that both servers use: a core without Python types, called by the `earthfast` bindings and by the native crates. This replaces the line-by-line catching up of the native copy in N3 (second part) and is the first part of W5. Until then no change to road rules on the native side.
