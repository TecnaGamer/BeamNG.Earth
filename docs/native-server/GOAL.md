# Goal: the world server is 100% Rust and Python is dropped completely

Set by the user on 2026-12-27. Part of the wider objective (server, launcher and helpers in Rust; required Lua/UI adapters and audited third-party libraries stay).

## Done means all of this, checked on the real Windows EXE and Linux AppImage
1. The world server is a native Rust program. No Python interpreter, no .py/.pyc, no PyInstaller, no PyO3 and no Python wheel (NumPy, Pillow, DuckDB, ...) is in either artifact or started by it.
2. `server/` holds no first-party Python that ships. No fallback to Python is left.
3. Same behaviour: protocol, cache and file formats, cache keys and output bytes equal those of the last Python version on recorded inputs, on Windows and Linux, or a difference is listed and accepted by a maintainer.
4. Not slower and not hungrier: first driveable terrain, tile and block CPU, peak and retained memory measured before and after on the same work.
5. Every behaviour the Python tests cover is still tested. A Python test is retired only together with the code it tests, once a Rust test covers the same cases.
6. The launcher and its helpers no longer need Python either, because the artifacts share one runtime.

## Baseline (dev c329067d; "code" = lines carrying a Python syntax node)
| | files | code lines | functions |
|---|---|---|---|
| server (ships) | 376 | 180,285 | 11,067 |
| launcher, install, patch and hosting files | 18 | about 7,600 | about 520 |
| tests | 710 | 218,238 | 21,312 |
| tools (development, not shipped) | 309 | 58,598 | 3,182 |
Third-party in server: NumPy in 306 of 376 files, Pillow in 55, plus DuckDB, tifffile, fsspec, truststore.
Largest: roads.py 14,392; earthd.py 11,997; grading.py 8,134; buildings.py 6,303; blockworker.py 4,608.

## Progress is measured by
Python code lines left in server/ on dev, on open PRs, and on unpublished branches, kept apart. Only merged work counts as done.

## Rules carried over
Nothing is merged, closed or force pushed by this session. Draft PRs to dev, one topic each. Road PRs #2161, #2136, #2141 land first. Byte-exact replay with negative controls. Existing tests unchanged while their code exists.
