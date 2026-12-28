#!/usr/bin/env python3
"""Build the reader of open3dEarth's instruction files (native/o3i) and put it where server/o3ilib.py finds it:
native/o3i/o3i_native.so, or .dll on Windows (not in server, which tools/package.py packs whole). For this machine only
and never committed. A release is meant to have the same functions in earthfast; until then this is the only way to get
them. Needs Rust (https://rustup.rs).

    python3 tools/build_o3i.py              # the crates come from crates.io, pinned in Cargo.lock
    python3 tools/build_o3i.py --offline    # ... or only from cargo's own store
    python3 tools/build_o3i.py --check      # build nothing: does the built library load, and in this server's version?
"""
import argparse
import ctypes
import os
import re
import subprocess
import sys

from build_native import install

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CRATE = os.path.join(ROOT, "native", "o3i")
# (what cargo names it, what the server looks for: the .so name on macOS too)
BUILT, NAME = {"win32": ("o3i_native.dll", "o3i_native.dll"),
               "darwin": ("libo3i_native.dylib", "o3i_native.so")}.get(sys.platform, ("libo3i_native.so", "o3i_native.so"))
LIBRARY = os.path.join(CRATE, NAME)


def build(offline=False):
    target = os.path.abspath(os.environ.get("CARGO_TARGET_DIR") or os.path.join(CRATE, "target"))
    subprocess.run(["cargo", "build", "--release", "--locked", *(["--offline"] if offline else [])], cwd=CRATE, check=True,
                   env=dict(os.environ, CARGO_TARGET_DIR=target))
    install(os.path.join(target, "release", BUILT), LIBRARY)
    print("built", LIBRARY)


def check():
    # (read, not imported: it needs the server's packages)
    with open(os.path.join(ROOT, "server", "o3ilib.py"), encoding="utf-8") as f:
        abi = int(re.search(r"^ABI = (\d+)", f.read(), re.M).group(1))
    if not os.path.isfile(LIBRARY):
        sys.exit(f"{LIBRARY} is not built")
    lib = ctypes.CDLL(LIBRARY)
    if lib.o3i_abi() != abi:
        sys.exit(f"{LIBRARY} speaks interface {lib.o3i_abi()}, the server {abi}: build it again")
    print("the library loads, interface", abi)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--offline", action="store_true", help="no download: the crates are in cargo's store")
    ap.add_argument("--check", action="store_true", help="only check the library that is there")
    a = ap.parse_args()
    if not a.check:
        build(a.offline)
    check()


if __name__ == "__main__":
    main()
