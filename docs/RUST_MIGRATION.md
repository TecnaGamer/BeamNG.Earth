# Rust migration of the world server and release packages

**Goal** — 100% Rust for the world server and all code delivered in the Windows EXE and Linux AppImage. Keep the current game experience, offline use, install and update paths. Measure CPU, memory and time to a driveable world throughout the migration. This goal is open.

Development tools and tests can still run outside the packages. Data such as maps, images, fonts and audio can stay in their original formats. Count code embedded in data, installers, helpers, statically linked dependencies and the packaging runtime. Record external platform requirements separately. Any exception needs an explicit decision and an updated goal.

## Starting inventory

At `a025bbd5` on `dev`, run the following in a clean checkout.

```sh
python3 tools/portcheck/shipping.py
python3 tools/portcheck/shipping.py --files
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

**Open compatibility decision.** BeamNG loads Lua extensions, UI resources and shaders through its own interfaces. Verify which can be replaced, and whether a separately delivered game integration is acceptable if the engine requires those files. Also resolve bundled third-party native code such as libjpeg-turbo and zstd, and the AppImage runtime. Keep these items open until tested and decided. Do not remove functionality, hide code in resources or move it to a download to pass a scan.

## Delivery order

Each row comprises multiple independently reviewable PRs against current `dev`. Track the remaining adapter and its caller in every PR. An algorithm port alone leaves its containing module open. A completed section has no production Python path through that section.

1. **Capture and measure.** Keep a clean baseline, a frozen offline corpus and the release input report. Record cold and warm startup, generation, steady driving, cancellation and shutdown. Save both platforms' manifests and import graphs before switching packaging.
2. **Terrain and texture generation.** Start with terrain colour, normals, roughness and occlusion. Then move codecs, resizing, archive access, texture packing and prefill. Preserve the order of operations, on-disk bytes, stamp semantics and atomic writes. Bound temporary buffers by the active job count.
3. **World builders.** Use `tools/portcheck/depmap.py` and real callers to split terrain, imagery, roads and bridges, furniture, signs, buildings, vegetation and stations. Keep stable ordering across threads. Transfer batches through owned buffers and eliminate duplicate full-tile conversions.
4. **Data and workers.** Replace Python fetch, range reads, geographic queries, array and image loaders, caches and worker supervision. Preserve offline behaviour, request restrictions, coordinate transforms and invalidation. Replace the DuckDB, fsspec, Pillow and NumPy paths only after corpus parity. Bound queues and cancel stale jobs.
5. **Standalone server.** Reuse `native/earthfast/src/host` for protocol 4 (little-endian u32 lengths, UTF-8 JSON, 16 MiB limit). Move the asyncio handlers, scheduling, state, settings, multiplayer and shutdown into Rust. Test framing, backpressure, disconnects and restart. Run the server with no interpreter, PyO3 or Python callbacks.
6. **App and integration.** Port root entry points, discovery, install, update and rollback, process supervision and platform helpers. Verify Steam, Proton and Windows paths. Resolve the engine integration and third-party decisions above. Retain notices, attribution, asset integrity checks and signing.
7. **Distribution and cutover.** Package the Rust executables directly. Keep offline assets and the expected launch options. Compare release candidates with the baseline and keep the last working release available for rollback. Retire the old distribution path only after both platforms pass the exit checks.

## Evidence for each PR

- Capture a nonempty production call and an error or edge case on unmodified `dev`. Use `tools/portcheck/replay.py` where applicable. Prove that a changed result fails. Report synthetic fixtures separately from game sessions.
- Keep the computation in a Rust core with no Python types. A temporary versioned binding can call it during migration. Require the interface explicitly and list new exports for the maintainer rebuild. Follow [the contribution guide](../CONTRIBUTING.md).
- Replay in separate processes. Compare bytes, ordering, cache hits, errors and retries. Test ties and rounding boundaries. Investigate the first difference before expanding scope. Review cache keys and refresh formats and goldens for deliberate changes.
- Compare at least three matched runs per variant on the same machine. Report medians for wall time, process CPU time and peak resident memory. For the server include workers and record retained memory, queue depth and time to first driveable block. Keep cold and warm results separate.
- Record the baseline commit, platform, build options, input provenance, what ran, remaining non-Rust dependencies and untested paths. Link the PR in the migration record as sections land.

## Exit checks

- [ ] Start, generate, drive, reconnect, cancel, restart and stop the standalone Rust server on both platforms without Python installed. Pass deterministic offline, cold and warm generation, multiplayer and in-game checks.
- [ ] Build both release artifacts from the reviewed commit. Recursively inventory the EXE and extracted AppImage, including nested archives, game payload, bootstraps, dynamically loaded helpers and downloaded runtime requirements. Reconcile every executable component against a build dependency manifest, linker inputs and runtime observations.
- [ ] Confirm zero remaining non-Rust code in scope. Check for embedded interpreters, bytecode, frozen archives, scripts, native libraries and static objects. Fail on unknown components. File suffixes or a Rust source percentage alone cannot establish this.
- [ ] Verify install, upgrade, rollback, offline and online launches and clean shutdown on Windows and Linux with BeamNG. Publish performance results, output comparisons, provenance and any explicitly approved scope decisions with the release review.
