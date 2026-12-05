# Contributing to BeamNG.Earth

For anyone who wants to send a fix, a feature, data or docs: people, and AI coding agents working for them.
If you are an AI agent, also read [docs/AI_AGENT_GUIDE.md](docs/AI_AGENT_GUIDE.md) before you change anything.

Thank you for helping. The aim of this page is that your pull request (PR) can be merged on the first round.

## Quick path

1. Fork the repo and branch off the current `dev` branch (not `main`).
2. Make one focused change. Add or update a test for it.
3. Run the tests for what you touched (see [Tests](#tests)).
4. Rebase on the latest `dev` right before you open the PR.
5. Open the PR against `dev` and fill in the template, including what you did not test.

## What is easy to accept, and what needs a talk first

Usually accepted without discussion:
- Bug fixes with a test that fails before and passes after.
- Docs, typos, clearer error messages.
- Map details that follow existing patterns (a country's signs or markings, a new mapped prop) and are off or
  limited to the places they belong to.
- Tests for code that has none.

Open an issue or ask in the Discord first (the `#beamng-earth` channel at [discord.gg/tgf](https://discord.gg/tgf)) for:
- New data sources or new downloads of any kind.
- The road, bridge, grading or terrain pipeline.
- The server-mod protocol (`server/protocol_table.json`).
- Anything that touches the cache, cache keys or format numbers, or plan determinism.
- The launcher, installer, updater or anything that downloads or runs code.
- Telemetry, reports or anything that sends data off the player's PC.
- Large refactors, renames or moving files.

A short issue that says what you want to change and why saves you from writing code we cannot take.
Something that could live outside the core (a tool, a vehicle, a UI app) may fit better as an add-on:
see [docs/ADDONS.md](docs/ADDONS.md).

## Where things are

A one-page map of the code: [docs/ARCHITECTURE_FOR_CONTRIBUTORS.md](docs/ARCHITECTURE_FOR_CONTRIBUTORS.md).
The full design notes are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (long and partly historical) and the CDN
and backend in [docs/HOSTING.md](docs/HOSTING.md).

Project direction you should know before writing code:
- New server logic goes in Rust (`native/earthfast`). Python in `server/` is thin glue around it.
- The in-game mod stays Lua (`mod/beamng_earth/`). Its UI is Vue (`mod/beamng_earth/ui/ui-vue/mods/beamngEarth/`).
- No place-specific code. A fix must be a general rule that also works elsewhere; test places are only examples.

## Development setup

You need Python 3.10 or newer, Git and BeamNG.drive. Rust ([rustup.rs](https://rustup.rs)) only if you change
`native/`. Node.js 22 only if you change the map UI scripts.

**Linux.** `python3 install.py` from the checkout finds the game, copies the mod into it and creates `.venv`. Then
`./run_server.sh` (or `python3 start.py`) starts the server, replacing the game's copy of the mod when yours differs.
By hand: `python3 -m pip install -r server/requirements.txt`, copy `mod/beamng_earth/` to
`<BeamNG user folder>/current/mods/unpacked/beamng_earth/`, then `python3 server/earthd.py` and start the game.

**Windows.** Double-click `run_server.bat` (it installs the first time, then starts the server), then start the game.
`python launcher.py` starts the server and the game together, like the release download does.

**macOS.** The server runs natively and the game runs in CrossOver. Follow
[docs/MACOS_CROSSOVER.md](docs/MACOS_CROSSOVER.md). The repo carries the Rust module built for Linux and Windows only,
so build it first: `python3 tools/build_native.py`.

**The Rust module.** The server needs `server/earthfast.abi3.so` (Linux) or `server/earthfast.pyd` (Windows). Both
are checked in. After changing `native/earthfast`, rebuild with `python3 tools/build_native.py`
(`--fast` for a quicker development build). Never commit the rebuilt module; see [Pull requests](#pull-requests).

**Logs.**
- World server: `~/.cache/beamng-earth/logs/server.log` (Linux, Steam Deck) or
  `%LOCALAPPDATA%\beamng-earth\logs\server.log` (Windows). It starts over each time the app starts.
- The game: `beamng.log` in the BeamNG user folder.
- In game, Ctrl+Shift+E saves a report and Ctrl+Shift+Y records a 30 s performance profile
  ([docs/QUICKSTART.md](docs/QUICKSTART.md)).

Remove names, home folders and exact home locations before you paste a log in public.

## Tests

Install the test extras once: `python3 -m pip install -r server/requirements.txt lupa==2.8 scipy zstandard`.

| What you changed | Run (from the repo root) |
|---|---|
| Server Python | `python3 tools/run_tests.py test_<module> ...` (one module or several; no names runs all) |
| Mod Lua | `cd mod/tests && luajit test_<name>.lua`, or without luajit `python3 tools/run_lua_tests.py test_<name>` |
| Map UI scripts | `node --test mod/tests/test_<name>.mjs` |
| Rust kernels | `cargo test --locked --manifest-path native/earthfast/Cargo.toml --lib` (Linux needs libpython; see `.github/workflows/quality.yml`) |
| Other Rust crates | `cargo test --locked --manifest-path native/<crate>/Cargo.toml` |
| OSM tags read | `python3 tools/build_taginfo.py --check` |
| Everything CI runs | `python3 tools/build_native.py` then `python3 tools/quality_gate.py` |

The full server suite is long. Run the modules for the code you touched and the ones that import it; CI runs the rest.

**CI green** means every job in `.github/workflows/quality.yml` passed on your PR, on Linux and Windows. GitHub may
hold the first run of a new contributor until a maintainer starts it. A red job you believe is unrelated: say so in
the PR, with the failing test name. Do not hide it.

Name the tests you ran in the PR, and say what you could not run (for example: "not tested in game").

## Pull requests

- Target `dev`. `main` only receives releases.
- One topic per PR. Small diffs are reviewed first. Split a large change into steps that each work on their own.
- Rebase on the latest `dev` before opening and before asking for another review. Code moves quickly here: a
  function you call may have a new signature by the time you open the PR. Rebase, then run the tests again.
- Do not merge `main` or `dev` into your branch. Rebase instead.
- Do not reformat or rename code you did not otherwise need to change.
- Do not commit binaries: the Rust module (`.so`, `.pyd`), `.exe`, `.dll`, build output or large generated data.
  If your change needs a rebuilt Rust module, say so in the PR and a maintainer rebuilds it from your source.
- Do not edit `VERSION`. Maintainers set it when they release.
- Do not change `.github/workflows/`, dependency lists or lockfiles unless the PR is about that. Explain why if you do.

**Commit messages.** The first line says what changed, plainly ("Trees: skip settled far tiles in the per-tile
pass"). The body says why, what you tested, and `GitHub #N` for a related issue. Commits are kept in history, so
squash "fix typo" commits before review.

## Changelog

A change players can notice needs a line in `CHANGELOG.md` under `## Unreleased`, in `### Added`, `### Changed` or
`### Fixed`. Write it for players, not for developers. Say what they will see and where the setting is.
Fixes you could not confirm in the game are hedged: "Reduced the chance of trees floating on steep slopes", not
"Fixed floating trees". New features say what has not been tested yet.

## Performance claims

"Should be faster" is not a measurement. If the PR says it is faster or lighter, include:
- before and after numbers from the same machine, the same place, the same settings and the same route or camera;
- the machine (CPU, GPU, OS, game renderer) and how many runs (3 or more; give the median);
- what was measured: frame time (the in-game profiler or the 30 s profile, or the server log's `game: perf minute`
  lines) or world build time (the tile build times in the server log).

Test the worst case too, not only the case your change helps. Microbenchmarks are welcome, but they do not replace an
in-game number for a frame-time claim. If you cannot measure in game, say so, and maintainers will compare on their side.

## What reviewers check

- **Determinism.** Plans and tiles must be bit-identical on Linux, Windows and any CPU. Server maths goes through
  `server/dnp.py` / `server/dmath.py`, Rust maths through `native/earthfast/src/dm.rs`, not the platform's libm or
  numpy's SIMD paths. No change in float reduction order, no hash map or set iteration order reaching output (sort it,
  or use an ordered map), no threads deciding the order of results. `server/tests/test_determinism.py` checks some of this.
- **Cache keys and format numbers.** A cache key missing an input that changes the output builds a wrong world and
  keeps it. If your change alters a cached output, bump that cache's format number in the same commit
  (`PLANS_FORMAT` in `server/plancache.py` for road plans, `FACTS_FORMAT` in `server/roads.py` for road facts, the
  module's `FORMAT` otherwise) and refresh the goldens with `BNGE_UPDATE_GOLDEN=1` for `server/tests/test_bake_formats.py`.
  Speed work keeps the number only if you show the output is byte-identical. Watch for old and new data meeting at
  tile seams. Values computed once and kept (in the mod too) must be recomputed when a setting they depend on changes.
- **Frame time in the mod.** No per-frame work for a feature that is off. No loops over every tile each frame.
  Spread big jobs over frames. Avoid engine calls that rebuild Forest or collision; batch them. LuaJIT allows 200
  locals and 60 upvalues per function, and some mod functions are near those limits.
- **Security.** Anything that downloads, runs, unpacks or deserialises data: fixed hosts, size limits, checked
  digests or signatures, no `eval`/`exec`/`loadstring` on downloaded data, paths kept inside the cache.
- **Privacy.** No player data, names, locations or secrets in code, tests or logs. New telemetry or new data sent
  anywhere needs a discussion first and an update to [TELEMETRY.md](TELEMETRY.md) before the code.
- **Licences.** New data, assets or code must allow redistribution (or be downloaded by the player's own PC, as the
  data sources are). Add the source and its licence to [CREDITS.md](CREDITS.md), and to [SOURCES.md](SOURCES.md) for
  a new data source. Textures the server writes for the game must be DDS, never PNG (runtime PNG textures have frozen
  the game).
- **Exact claims.** "Same output" or "same order" must be exactly true, with a test on the edge cases (ties, empty
  input, a setting changed at runtime). If it is only approximately true, say how close.

## What we push back on

PRs based on an old `dev`; claims without evidence; place-specific fixes; new Python algorithms where Rust is
expected; features on by default that cost frame time; unrelated reformatting; binaries; new downloads or telemetry
that were not discussed; PR text that says something was tested when it was not.

## Reviews: what to expect

Maintainers review every PR; automated review may be used too. The team is small, so review times vary, and we
cannot promise one. Small, well-tested PRs with a clear description go fastest. We may ask for changes, merge your PR
together with others, or merge it and make small fixes on top ourselves. Big changes may be taken in parts.
If a PR goes quiet for a long time, a polite ping on the PR or in the Discord is fine.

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
