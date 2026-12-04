# Invariants

- Read `AGENTS.md` before changing the 3D solve, the grading or the builders. It holds the user's standing decisions on how the world is built.

# Testing

- **Long runs.** Start any long run (tests, drivability, an eval build) as a background command and wait for its exit notification. Then read the end of its output.
  - Never wait by polling a file for a success line (`until grep ...`, a Monitor watching for "steps" or "ok"). A run that crashes never prints that line, and the loop waits for hours.
- **Limits.** Every run has a time limit, either its own (`--timeout`) or `timeout N cmd`. A run that ends with no result is a failure to read, not a wait.
- **A pull request's tests.** Run `python tools/run_tests.py --changed <files> [test_x ...]` only: no drivability, never the whole suite (`AGENTS.md` 7).
  - The files are the ones the branch changes against main: the work tools' `git_diff` (`against_default`), or `git diff --name-only main...`.
  - The runner picks each test module that imports one of them (itself or through the tests' helpers) or names a changed data file. Name the area's other modules too.
- **Drivability and the whole suite run on main after merges**, by the one merge agent (`AGENTS.md` 7): the suite with `--slow`. It bisects each regression to its merge and sends the cause to that merge's owner. Don't run either for a pull request.
- **Too slow to run unasked.** The tests in `bnge_timeouts.SLOW` (the long integration drives, the geotile RealData builds) are skipped unless `--slow` (`BNGE_SLOW=1`).
- **One heavy run per machine.** Drivability, an eval build and the whole suite (`tools/run_tests.py` with no modules) each take the machine's heavy-run lock (`server/tests/heavylock.py`).
  - So does any test that builds sites in worker processes (test_drivability, test_plan_order): its class is marked `@pytest.mark.heavy_run`, and its session takes the lock before its first test. Its pool is `drivability.site_pool` or `measure_all`, never a bare `ProcessPoolExecutor`.
  - The waiters queue first come, first served. A waiter prints who holds the lock and who is ahead of it.
  - An eval build gives its turn between junctions: a run queued behind it goes in between, and the build goes on after.
  - Bound a heavy run by its own limit (drivability's `--timeout`), which counts from when it has the lock. An outer `timeout N` also counts the wait in the queue: if you add one, make it generous.
- **Drivability.** `python server/tests/drivability.py [SITE ...]` (BNE_SHAPES=1) measures all sites in minutes.
  - Its last line is the summary. It exits 1 when a site failed, crashed, timed out or got worse.
  - The baseline (`server/tests/fixtures/drivability_baseline.json`) is main's measurement, and `_measured_on` names the commit. The merge agent measures main against it.
  - When main moves, the merge agent rewrites the baseline in its own PR with `--update`, after bisecting each site that got worse.
- **Junction evals.** `server/evals/` is run by hand only, never by CI or `tools/run_tests.py`: `earth_eval.py --before-from <upstream capture> --out <dir>` draws each junction of `junctions.json` against upstream (source `eval_lock.sh` first and run the build as `rr_run ...`, so a signal stops it with its processes), `junction_page.py` makes its page, and `python -m pytest server/evals/tests` tests the tools.
- **Linux native module.** Build `server/earthfast.abi3.so` against glibc 2.35 in WSL or Linux (never the host's glibc, never `--host-glibc`): clone into the Linux filesystem (not `/mnt/c`), have rustup stable, `pip install --user ziglang`, `cargo install --locked cargo-zigbuild`, cmake, build-essential and nasm, run `python3 tools/build_native.py` (about 7 min), then check `objdump -T server/earthfast.abi3.so | grep -o 'GLIBC_[0-9.]*' | sort -V | tail -1` is 2.35 or lower, `cd server && python3 -c "import earthfast; print(earthfast.VERSION)"`, and `PYTHONPATH=server python3 -m pytest server/tests/test_linenet.py -q`; delete the clone's `native/earthfast/target` afterwards (about 700 MB).
- **No ad-hoc copies.** Don't keep a copy of a test runner pinned to one worktree's path. Run the repository's own scripts from the worktree you are testing.
- **Clean up.** Kill your own background loops and processes before you stop.
