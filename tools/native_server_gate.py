#!/usr/bin/env python3
"""Build and test the crates of the native (Python-free) world server, with the feature sets listed below.

Needs Rust (https://rustup.rs) and a C compiler. Runs in tools/quality_gate.py on Linux and Windows. All crates share
one target folder, build/native-server, unless CARGO_TARGET_DIR is set. Stops at the first failure.

    python3 tools/native_server_gate.py                    # every crate
    python3 tools/native_server_gate.py native/launcher    # only the named ones
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "build" / "native-server"
# Tested here: each crate with the feature sets it is tested with ("" = the default features).
CRATES = {
    # Desktop helpers land independently. Each one present must stay Python-free
    # and run its release tests, including when the other helpers are absent.
    "native/consent": ("",),
    "native/gamequery": ("",),
    "native/picker": ("",),
    "native/world-server": ("",),
    "native/elevation": ("",),
    "native/earthfast/transport": ("",),
    "native/earthfast/float-cache": ("",),
    "native/earthfast/ground-query": ("",),
    "native/texdds": ("",),
    "native/o3i": ("",),
    "native/earthfast/world-host": ("map-tiles,country-bands,worldcover,wet-roads,snowpack-field",),
    "native/launcher": ("", "cached-world",
                        "bundled-mod,weather-http,elevation-http,snowpack-reader,shader-stamp"),
}
# Tested by the other jobs of quality.yml or by quality_gate.py itself.
ELSEWHERE = ("native/earthfast", "native/radio", "native/serverlist", "native/weathersynth", "native/wxrelay")
# No CI job runs these crates' tests.
UNTESTED = ("native/dempack", "native/roadscan", "native/roadsys", "native/satdecode", "native/viewer",
            "native/wxsky_frames")
STARTED = re.compile(rb"^running (\d+) tests?$")
RESULT = re.compile(rb"^test result: .*?(\d+) passed; (\d+) failed; (\d+) ignored;")


def present():
    """The folder of every crate under native/, without vendored crates and build output."""
    found = set()
    for folder, subs, files in os.walk(ROOT / "native"):
        subs[:] = [s for s in subs if s not in ("vendor", "target")]
        if "Cargo.toml" in files:
            found.add(Path(folder).relative_to(ROOT).as_posix())
    return found


def python_packages(crate):
    """The PyO3 and NumPy packages in the crate's dependency tree: all features, all platforms, tests included."""
    command = ["cargo", "tree", "--locked", "--manifest-path", f"{crate}/Cargo.toml", "--all-features",
               "--target", "all", "--prefix", "none", "--format", "{p}"]
    tree = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, encoding="utf-8")
    if tree.returncode:
        sys.exit(f"native server gate: FAILED: cargo tree for {crate} (exit {tree.returncode})")
    packages = (" ".join(line.split()[:2]) for line in tree.stdout.splitlines())
    return sorted({p for p in packages if re.match(r"(pyo3|numpy)\b", p)})


def cargo_test(crate, features):
    command = ["cargo", "test", "--release", "--locked", "--manifest-path", f"{crate}/Cargo.toml"]
    return command + ["--features", features] if features else command


def test(crate, features):
    """Run one crate's tests and pass their output on. Returns the numbers passed and ignored."""
    command = cargo_test(crate, features)
    print("+ " + " ".join(command), flush=True)
    started, counts = 0, [0, 0, 0]
    # (bytes, not text: a Windows console encoding cannot print every test's output)
    with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE) as run:
        for line in run.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            if m := STARTED.match(line.rstrip()):
                started += int(m[1])
            elif m := RESULT.match(line):
                counts = [a + int(b) for a, b in zip(counts, m.groups())]
    label = f"{crate} [{features or 'default'}]"
    if run.returncode:
        sys.exit(f"native server gate: FAILED: {label}: exit {run.returncode}, {counts[1]} tests failed")
    # (code under test that calls exit(0) ends its test binary early, and cargo still reports success)
    if started != sum(counts):
        sys.exit(f"native server gate: FAILED: {label}: {started} tests started, {sum(counts)} have a result")
    if not counts[0]:
        sys.exit(f"native server gate: FAILED: {label} ran 0 tests")
    return counts[0], counts[2]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("crates", nargs="*", metavar="crate", help="crate folders; default: all")
    args = ap.parse_args()
    if unknown := sorted(set(args.crates) - set(CRATES)):
        ap.error("not tested here: " + ", ".join(unknown))
    found = present()
    if unlisted := sorted(found - set(CRATES) - set(ELSEWHERE) - set(UNTESTED)):
        sys.exit("native server gate: FAILED: in none of the lists in tools/native_server_gate.py: " +
                 ", ".join(unlisted))
    wanted = args.crates or list(CRATES)
    crates = [c for c in wanted if c in found]
    for crate in wanted:
        if crate not in found:
            print(f"native server gate: ABSENT, not tested: {crate}", flush=True)
    if not crates:
        sys.exit("native server gate: FAILED: no crate to test")
    os.environ.setdefault("CARGO_TARGET_DIR", str(TARGET))
    for crate in crates:
        if bad := python_packages(crate):
            sys.exit(f"native server gate: FAILED: {crate} must not depend on Python: " + ", ".join(bad))
    rows = [(crate, features, *test(crate, features)) for crate in crates for features in CRATES[crate]]
    print("native server gate: passed (no PyO3 or NumPy in any dependency tree)")
    for crate, features, passed, ignored in rows:
        print(f"  {passed:4} passed, {ignored} ignored  {crate} [{features or 'default'}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
