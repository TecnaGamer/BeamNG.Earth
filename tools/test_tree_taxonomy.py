#!/usr/bin/env python3
"""Run natural.rs's production taxonomy helpers/tests without the GPU/PyO3 link dependencies.

Use after compiling earthfast's dependencies. This does not replace native integration tests.
No kernel is duplicated: the harness is extracted from the current Rust source each run.
"""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CRATE = ROOT / "native" / "earthfast"


def main():
    source = (CRATE / "src" / "natural.rs").read_text(encoding="utf-8")
    helpers = source[source.index("pub const S_DECIDUOUS"):source.index("/// Per feature's tags")]
    tests = source[source.index("#[cfg(test)]\nmod tests {"):]
    target = CRATE / "target"
    harness = target / "tree-taxonomy-tests.rs"
    harness.parent.mkdir(parents=True, exist_ok=True)
    harness.write_text(helpers + "\n" + tests, encoding="utf-8")
    deps = target / "debug" / "deps"
    serde = sorted(deps.glob("libserde_json-*.rlib"))
    if not serde:
        raise SystemExit("Compile earthfast dependencies first (cargo test or cargo build).")
    exe = target / "tree-taxonomy-tests.exe"
    subprocess.run(["rustc", "--edition=2021", "--test", str(harness), "-L", f"dependency={deps}",
                    "--extern", f"serde_json={serde[0]}", "-o", str(exe)], check=True)
    subprocess.run([str(exe), "--nocapture"], check=True)


if __name__ == "__main__":
    main()
