# Contributing to BeamNG.Earth

For anyone who sends a fix, a feature, data or docs, and for AI coding agents working for them (an agent also reads
[docs/AI_AGENT_GUIDE.md](docs/AI_AGENT_GUIDE.md)). The aim: your pull request (PR) can be merged on the first round.

## Quick path

1. Fork the repo and branch off the current `dev` branch (not `main`).
2. Make one focused change. Add or update a test for it.
3. Run the tests for what you touched (see [Tests](#tests)).
4. Rebase on the latest `dev` right before you open the PR.
5. Open the PR against `dev` and fill in the template, including what you did not test.

## What is easy to accept, and what needs a talk first

Usually accepted without discussion: bug fixes with a test that fails before and passes after; docs, typos and
clearer error messages; map details that follow existing patterns (a country's signs or markings, a new mapped prop)
and are off or limited to the places they belong to; tests for code that has none.

Open an issue or ask in the Discord first (the `#beamng-earth` channel at [discord.gg/tgf](https://discord.gg/tgf)) for:
- new data sources or new downloads of any kind; the road, bridge, grading or terrain pipeline;
- the server-mod protocol (`server/protocol_table.json`); the cache, cache keys, format numbers or plan determinism;
- the launcher, installer, updater or anything that downloads or runs code;
- telemetry, reports or anything that sends data off the player's PC; large refactors, renames or moving files.

A short issue that says what you want to change and why saves you from writing code we cannot take.
Something that could live outside the core (a tool, a vehicle, a UI app) may fit better as an add-on:
see [docs/ADDONS.md](docs/ADDONS.md).

## Where things are

A one-page map of the code: [docs/ARCHITECTURE_FOR_CONTRIBUTORS.md](docs/ARCHITECTURE_FOR_CONTRIBUTORS.md). Design
notes: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (long, partly historical), [docs/HOSTING.md](docs/HOSTING.md). Direction:
- New server logic goes in Rust (`native/earthfast`). Python in `server/` is thin glue around it.
- The in-game mod stays Lua (`mod/beamng_earth/`). Its UI is Vue (`mod/beamng_earth/ui/ui-vue/mods/beamngEarth/`).
- No place-specific code. A fix must be a general rule that also works elsewhere; test places are only examples.

## Development setup

You need Python 3.10 or newer, Git and BeamNG.drive. Rust ([rustup.rs](https://rustup.rs)) if you change `native/`.
Node.js 22 if you change the map UI scripts. Running CI's gate locally needs both (see [Tests](#tests)).

**Linux.** From the checkout, `python3 install.py` finds the BeamNG.drive user folder (or pass `--user-dir`), copies
the mod into it, makes the mod's DDS textures there and creates `.venv`. Then `./run_server.sh` starts the server with
the recommended options (it runs the installer first if `.venv` is missing); start the game after it. Each start
copies your changed mod into the game, textures included. Do not copy `mod/beamng_earth/` by hand (the copy has no
generated textures) or start `server/earthd.py` directly (no recommended options, and maybe another user folder).

**Windows.** Double-click `run_server.bat` (it installs the first time, then starts the server), then start the game.
`python launcher.py` starts the server and the game together, like the release download does.

**macOS.** The server runs natively, the game in CrossOver: follow [docs/MACOS_CROSSOVER.md](docs/MACOS_CROSSOVER.md).
The repo carries the Rust module for Linux and Windows only, so build it first: `python3 tools/build_native.py`.

**Logs.** The world server: `~/.cache/beamng-earth/logs/server.log` (Linux, Steam Deck) or
`%LOCALAPPDATA%\beamng-earth\logs\server.log` (Windows), started over each time the app starts. The game: `beamng.log`
in the BeamNG user folder. In game, Ctrl+Shift+E saves a report and Ctrl+Shift+Y records a 30 s performance profile
([docs/QUICKSTART.md](docs/QUICKSTART.md)). Remove names, home folders and exact locations before posting a log.

## Tests

Install the test packages once into the installer's `.venv` (`.venv/bin/python`, on Windows `.venv\Scripts\python`):
`python -m pip install -r server/requirements.txt lupa==2.8 scipy zstandard`. Run the commands below with that Python.

| What you changed | Run (from the repo root) |
|---|---|
| Server Python | `python tools/run_tests.py test_<module> ...` (no names runs all 600+ modules, which takes long) |
| Mod Lua | `python tools/run_lua_tests.py test_<name>` (no names runs all) |
| Map UI scripts | `node --test mod/tests/test_<name>.mjs` |
| Rust | `native/earthfast`: [The Rust kernels](#the-rust-kernels); others: `cargo test --locked --manifest-path native/<crate>/Cargo.toml` |
| OSM tags read | `python tools/build_taginfo.py --check` |

Always run the test modules for the area you changed and for the code that imports it. CI does not run them all:
its Python gate selects 64 of the 600+ server test modules (`test_areas` and `test_addons`, for example, are outside).

**What CI runs.** The source of truth is `.github/workflows/quality.yml`; every job in it must pass ("CI green"). In
short: on Linux and Windows, the OSM tag check, a check of the checked-in Rust module (below), a rebuild of it, then
`tools/quality_gate.py` (the selected server modules, every Lua test, some `.mjs` tests, the server list crate's tests
and a package build). Separate jobs test the Rust kernels and the snow and cloud builders (Linux), the radio crates
(Linux, Windows) and the radar replay crate (Linux, Windows). To run the gate locally, build the Rust module (below),
then `python tools/quality_gate.py` (it needs Node.js 22 and Rust too). GitHub may hold a new contributor's first
run until a maintainer starts it. A red job you believe is unrelated: say so in the PR, with the failing test name.
Name the tests you ran in the PR, and what you could not run ("not tested in game").

### The Rust kernels

The server loads `server/earthfast.abi3.so` (Linux) or `server/earthfast.pyd` (Windows), both checked in. After
changing `native/earthfast`, rebuild: `python3 tools/build_native.py --fast` (a development build for this machine),
or without `--fast` (the release build: on Linux it targets glibc 2.35 through `zig` and `cargo-zigbuild`, stops
without them on a newer glibc, and `--host-glibc` builds for this machine only). Test as CI does (Linux):

```sh
PYV=$(python3 -c 'import sysconfig; print(sysconfig.get_config_var("LDVERSION"))')
PYLIB=$(python3 -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')
RUSTFLAGS="-L native=$PYLIB -C link-arg=-lpython$PYV -C link-arg=-lstdc++" \
  cargo test --locked --manifest-path native/earthfast/Cargo.toml --lib --features radio
```

Never commit a rebuilt module: `git restore server/earthfast.abi3.so server/earthfast.pyd` puts the checked-in ones
back; a maintainer rebuilds both platforms' modules from your source.

**A change that needs a newer kernel** (a new or changed Rust function the Python calls). Version numbers make the
server refuse an older module: `m.add("VERSION", N)` in `native/earthfast/src/lib.rs`, `MIN_VERSION` in
`server/fast.py` and the `N` in `fast.require(N, ...)` / `fast.native(N, ...)`. Do not raise them unless a maintainer
asks: other branches take numbers too, so they are assigned at merge. Write "needs a new kernel" in the PR and name
the functions. If `MIN_VERSION` or a `require` / `native` number is raised above the checked-in module's, the CI step
"Verify the checked-in native module before rebuilding it" (`test_shipped_kernel_meets_server_calls` in `test_fast`)
fails on Linux and Windows until a maintainer commits rebuilt modules. That is expected, not your fault. A locally
rebuilt module hides this failure: the test checks the module on disk.

## Pull requests

- Target `dev`. `main` only receives releases.
- One topic per PR; small diffs are easier to review. Split a large change into steps that each work on their own.
  Do not reformat or rename code you did not otherwise need to change.
- Rebase on the latest `dev` (never merge `main` or `dev` into your branch) before opening and before asking for
  another review. Code moves quickly: a function you call may have a new signature. Rebase, then run the tests again.
- Do not commit binaries: the Rust module (`.so`, `.pyd`), `.exe`, `.dll`, build output or large generated data.
  If your change needs a rebuilt Rust module, say so in the PR ([The Rust kernels](#the-rust-kernels)).
- Do not edit `VERSION` (set at release), `.github/workflows/`, dependency lists or lockfiles unless the PR is about
  that. Explain why if you do.

**Commit messages.** The first line says what changed, plainly ("Trees: skip settled far tiles in the per-tile
pass"). The body says why, what you tested, and `GitHub #N` for a related issue. Commits are kept in history, so
squash "fix typo" commits before review.

## Changelog

A change players can notice needs a line in `CHANGELOG.md` under `## Unreleased` (`### Added`, `### Changed` or
`### Fixed`), written for players: what they will see and where the setting is. Fixes not confirmed in game are
hedged ("Reduced the chance of trees floating on steep slopes", not "Fixed floating trees"). New features say what
has not been tested yet.

## Performance claims

"Should be faster" is not a measurement. If the PR says it is faster or lighter, include:
- before and after numbers from the same machine, the same place, the same settings and the same route or camera;
- the machine (CPU, GPU, OS, game renderer) and how many runs (3 or more; give the median);
- what was measured: frame time (the in-game profiler or the 30 s profile, or the server log's `game: perf minute`
  lines) or world build time (the tile build times in the server log).

Test the worst case too, not only the case your change helps. Microbenchmarks are welcome, but they do not replace an
in-game number for a frame-time claim. If you cannot measure in game, say so; maintainers may measure it on their side.

## What reviewers check

- **Determinism.** Plans and tiles must be bit-identical on Linux, Windows and any CPU. Server maths goes through
  `server/dnp.py` / `server/dmath.py`, Rust maths through `native/earthfast/src/dm.rs`, not the platform's libm or
  numpy's SIMD paths. No change in float reduction order, no hash map or set iteration order reaching output (sort it,
  or use an ordered map), no threads deciding the order of results. `server/tests/test_determinism.py` checks some of this.
- **Cache keys and format numbers.** A cache key missing an input that changes the output builds a wrong world and
  keeps it. If your change alters a cached output, bump that cache's format number in the same commit
  (`PLANS_FORMAT` in `server/plancache.py` for road plans, `FACTS_FORMAT` in `server/roads.py` for road facts, the
  module's `FORMAT` otherwise) and refresh the goldens with `BNGE_UPDATE_GOLDEN=1` for `server/tests/test_bake_formats.py`.
  Speed work keeps the number only if you show the output is byte-identical. Keys made with `revisit.key()` also hash
  the server code and `BNE_*` switches (baked packs are read without that hash: plans and facts still need the bump);
  any other input (a setting, a data version) must be in the key's parts. Show it with a test that fills the cache,
  changes the input and checks the old result is not reused. Watch for old and new data meeting at tile seams.
  Values computed once and kept (in the mod too) must be recomputed when a setting they depend on changes.
- **Frame time in the mod.** No per-frame work for a feature that is off. No loops over every tile each frame.
  Spread big jobs over frames. Avoid engine calls that rebuild Forest or collision; batch them. LuaJIT allows 200
  locals and 60 upvalues per function, and some mod functions are near those limits.
- **Security.** Anything that downloads, runs, unpacks or deserialises data: fixed hosts, checked again after every
  redirect; size limits on the download and on what it unpacks; paths kept inside the cache; no `eval`, `exec`,
  `loadstring` or `pickle` on downloaded data. For code or other security-sensitive files, the expected digest comes
  from authenticated release metadata, or a signature is checked with a trusted key (a digest from the same place
  as the file proves nothing).
- **Privacy.** No player data, names, locations or secrets in code, tests or logs. New telemetry or new data sent
  anywhere needs a discussion first and an update to [TELEMETRY.md](TELEMETRY.md) before the code.
- **Licences.** New code, data or assets need terms that allow what the project does with them: redistribution if
  they ship in the repo or a release; the download and use if the player's PC fetches them; and any repackaging or
  hosting the project does. Third-party material keeps its own licence and attribution. Add the source and its
  licence to [CREDITS.md](CREDITS.md), and to [SOURCES.md](SOURCES.md) for a new data source.
- **Textures** the server writes for the game are DDS, never PNG (runtime PNG textures have frozen the game).
- **Exact claims.** "Same output" or "same order" must be exactly true, with a test on the edge cases (ties, empty
  input, a setting changed at runtime). If it is only approximately true, say how close.

## Reviews: what to expect

Maintainers review PRs, and automated review may be used too. The team is small, so review times vary and we cannot
promise one; small, well-tested PRs with a clear description are usually quickest. We may ask for changes, merge your
PR together with others, merge it and fix small things on top, or take a big change in parts. If a PR goes quiet for
a long time, a polite ping on the PR or in the Discord is fine.

## Credit

Contributions are under the project's MIT licence ([LICENSE](LICENSE)). Authors of merged PRs are listed on the
mod's About page, built from the merged history; link your commit e-mail to your GitHub account so your commits
count. Features from contributors are credited by name in `README.md` and `CHANGELOG.md`.

## Conduct

Be kind and patient. Criticise code, not people. No harassment, slurs or personal attacks, here or in the Discord.
Assume good faith; many contributors are new to this. Maintainers may hide comments, close PRs or block accounts that
break this. Report problems privately to a maintainer in the Discord.

## Security problems

Do not open a public issue for a vulnerability. See [SECURITY.md](SECURITY.md).
