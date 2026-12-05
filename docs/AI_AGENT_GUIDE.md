# Guide for AI coding agents

For AI coding agents (Claude, Codex, Copilot, Gemini and others) working on BeamNG.Earth for a contributor, and for
the person running them. Read [CONTRIBUTING.md](../CONTRIBUTING.md) too; this page adds hard rules and a checklist.

In a fork, you may copy this file to `AGENTS.md` or `CLAUDE.md` at the root so your agent loads it automatically.
Do not include that copy in a PR.

## The repo in one minute

- `server/`: the world server (Python glue). Entry point `server/earthd.py`. Tests in `server/tests/`.
- `native/earthfast/`: the server's Rust kernels, loaded through `server/fast.py`. Other crates in `native/`.
- `mod/beamng_earth/`: the in-game mod. Lua in `lua/ge/extensions/beamngEarth/`, UI in `ui/ui-vue/mods/beamngEarth/`.
  Tests in `mod/tests/`.
- `beammp/`: the BeamMP server plugin (Lua 5.3).
- `tools/`: data builders, packaging, test runners.
- `launcher.py`, `start.py`, `install.py`: start and install.
- `docs/`: design notes. Map of the code: [ARCHITECTURE_FOR_CONTRIBUTORS.md](ARCHITECTURE_FOR_CONTRIBUTORS.md).

## Hard rules

1. **Deterministic output.** Plans and tiles must be bit-identical on Linux, Windows and any CPU.
   - Server maths through `server/dnp.py` / `server/dmath.py`; Rust maths through `native/earthfast/src/dm.rs`.
     Not `math.sin`, `numpy` trig, `@`, `np.dot`, `np.linalg.norm` or `**` on floats where the result reaches output.
   - No new float reduction order (parallel sums, reordered loops, fast-math).
   - No hash map or set iteration order in output. Sort, or use an ordered map (`BTreeMap`).
   - No thread or completion order deciding the order of results.
2. **Cache keys complete.** Every input that changes an output is in its cache key. Changing what a cached output
   contains bumps that cache's format number in the same commit (`PLANS_FORMAT`, `FACTS_FORMAT`, a module's `FORMAT`),
   then refresh goldens: `BNGE_UPDATE_GOLDEN=1 python3 tools/run_tests.py test_bake_formats`. Keys made with
   `revisit.key()` also hash the server code and `BNE_*` switches (not every such cache has a `FORMAT`), but baked
   packs are read without that hash, so plans and road facts still need their bump. Any other input must be in the
   key's parts. Prove it with a test that fills the cache, changes the input, and checks the old result is not
   served. The goldens cover plans (within 1 mm) and road facts only; they do not prove byte identity.
3. **Mod frame time.** No per-frame work when a feature is off. No full-tile loops each frame. Time-slice big jobs.
   No engine calls that rebuild Forest or collision in a loop. Mind LuaJIT's limits: 200 locals and 60 upvalues
   per function (some mod functions are close; check before adding file-scope locals).
4. **Rust for new server logic.** New server algorithms go in `native/earthfast`. Python only marshals and calls.
   Do not add a Python copy of a Rust kernel. The mod stays Lua.
5. **General rules only.** No code keyed to a place, coordinates, a road name or an OSM id.
6. **Security.** Anything that downloads, runs, unpacks or deserialises data uses fixed hosts (checked again after
   every redirect), size limits (on what it unpacks too) and paths kept inside the cache. For code or other
   security-sensitive files, the expected digest comes from authenticated release metadata, or a signature is checked
   with a trusted key. Never `eval`, `exec`, `loadstring` or `pickle` downloaded data.
7. **Textures for the game are DDS** (`imagery.write_dds`), never PNG.
8. **Licences.** New code, data or assets need terms that allow what the project does with them (shipping them, the
   player's PC downloading them, any repackaging); they keep their own licence and attribution. Record them in
   `CREDITS.md` (and `SOURCES.md` for a data source).

## Do not

- Read, print or commit secrets: tokens, keys, `.env` files, credentials.
- Commit binaries or build output: `server/earthfast.abi3.so`, `server/earthfast.pyd`, `.exe`, `.dll`, `target/`.
  After a local rebuild, `git restore server/earthfast.abi3.so server/earthfast.pyd`. If the change needs a new
  kernel, say so in the PR; do not raise the kernel version numbers unless a maintainer asks
  ([CONTRIBUTING.md](../CONTRIBUTING.md#the-rust-kernels) says why, and which CI failure to expect if they are raised).
- Edit `VERSION`, tag, or touch release files.
- Change `.github/workflows/`, dependency lists or lockfiles unless that is the task.
- Refactor broadly, rename, move files, or reformat code you did not need to change.
- Edit generated files by hand. Change their generator and say how to rerun it.
- Add downloads, telemetry or new network hosts without an issue that agreed to it.
- Force-push to someone else's branch, or open PRs against `main`.
- Copy player reports, logs with names or locations, or private messages into code, tests or PR text.

## How to scope a change

- One problem per PR. If you find a second one, note it in the PR; do not fix it there.
- Read the code around the change and its tests first. Search `docs/` for the feature's note.
- Find every caller of a function you change (`grep -rn`) and every writer of shared state you rely on.
- Prefer the smallest change that is correct everywhere, not only at the example place.
- If the task needs a protocol, cache or pipeline change, stop and ask the contributor to open an issue first.

## Before you open the PR

Run these from the repo root (with the Python that has the test packages, see
[CONTRIBUTING.md](../CONTRIBUTING.md#tests)) and paste the real output (last lines) into the PR:

```sh
git remote add upstream https://github.com/TecnaGamer/BeamNG.Earth.git   # once, in a fork clone
git fetch upstream && git rebase upstream/dev         # base must be current dev
git diff --stat upstream/dev...                       # only files you meant to change
python3 tools/run_tests.py test_<module> ...          # the modules for the area you changed and its importers
python3 tools/run_lua_tests.py test_<name>            # if you changed mod Lua
cargo test --locked --manifest-path native/<crate>/Cargo.toml   # other Rust crates; earthfast: CONTRIBUTING.md
python3 tools/build_taginfo.py --check                # if you read new OSM tags
```

CI's gate (`tools/quality_gate.py`) runs only a selection of the server test modules, so passing it does not cover
the area you changed. What CI runs is defined in `.github/workflows/quality.yml`.

Then check by hand, and answer each line in the PR:
- Determinism: any new maths, sorting, hashing, threading or float accumulation? Which helper did you use?
- Cache: does any cached output change? Which inputs feed each affected key or format number, which number did you
  bump, and which test changes an input after the cache is filled and shows the old result is not reused?
- Frame time: what does the mod do per frame with the feature off? With it on, in the worst case?
- Security: does the change download, run, unpack or deserialise anything?
- Equivalence: if you claim "same output" or "same order", is it exact? Which test covers ties and edge cases?
- Stale state: is anything computed once and kept that a runtime setting change could make wrong?

## Honest reporting

- Say what you did **not** verify. "Not tested in game" is a normal and useful line.
- Never claim a game test, a screenshot check or a drive you did not run.
- Never invent or estimate numbers and present them as measured. A performance claim needs real before and after
  numbers with the machine and method ([CONTRIBUTING.md](../CONTRIBUTING.md#performance-claims)).
- If a test failed or was skipped, say which and why. Do not delete or weaken a test to make it pass.
- If you are unsure about a rule here, write the question in the PR instead of guessing.

## PR description template

```markdown
## What and why
<one paragraph; link the issue: Fixes #N / GitHub #N>

## How it was tested
- Tests run: <commands and their result lines>
- In game: <what you checked, or "not tested in game">
- Not tested: <list>

## Checks
- Base: rebased on dev at <commit>
- Determinism: <none touched / how kept>
- Cache keys / format numbers: <none / inputs to each affected key; bumped X from A to B; the warm-cache test>
- Mod frame time: <no per-frame work when off / measured ...>
- Security: <no downloads or execution / what is checked>
- Performance: <no claim / before, after, machine, method, runs>
- Licences / credits: <none new / added to CREDITS.md>
- Changelog: <line added / not user-visible>

## AI assistance
<tool and model used, and what the human reviewed>
```
