#!/usr/bin/env python3
"""Inventory tracked source inputs to tools/build_app.py, even in a sparse checkout.

This is a review queue. Only inspection of both built artifacts and their
dependency graphs can establish what code actually ships.
"""
import argparse
import json
from pathlib import Path, PurePosixPath
import subprocess


def group(path):
    p = PurePosixPath(path)
    if p.parent == PurePosixPath("server") and p.suffix == ".py":
        return "server_hidden_imports"
    if len(p.parts) == 1 and p.suffix == ".py":
        # Includes source entry points until the freezer import graph rules them out.
        return "root_python_candidates"
    if p.parent == PurePosixPath("tools/gcpatch") and p.name.startswith("bngearth_") and p.suffix in (".c", ".h"):
        return "linux_helper" + p.suffix
    if any(p.is_relative_to(root) for root in ("mod/beamng_earth", "mod/texture_sources", "server/data")):
        # Include every extension, so new kinds of executable data are visible.
        return "payload" + (p.suffix.lower() or ".extensionless")
    if p.is_relative_to("native/earthfast/transport/src") and p.suffix == ".rs":
        return "rust_sources.earth-transport"
    if len(p.parts) >= 4 and p.parts[0] == "native" and p.parts[2] == "src" and p.suffix == ".rs":
        if p.parts[1] in ("earthfast", "roadsys", "radio", "weathersynth", "launcher", "texdds"):
            return "rust_sources." + p.parts[1]
    return None


def inventory(paths):
    result = {}
    for path in sorted(paths):
        category = group(path)
        if category:
            result.setdefault(category, []).append(path)
    return result


def source_lines(report, read_counts):
    """Count physical lines, including blanks, comments and tests inside source modules."""
    groups = {}
    for name, files in report.items():
        if name.startswith("rust_sources."):
            language = "Rust"
        elif name in ("root_python_candidates", "server_hidden_imports"):
            language = "Python"
        elif name in ("linux_helper.c", "linux_helper.h"):
            language = "C and headers"
        else:
            continue
        groups.setdefault(language, []).extend(files)
    totals = {key: sum(read_counts(files)) for key, files in groups.items()}
    total = sum(totals.values())
    return {"lines": totals, "rust_source_percent": round(100 * totals.get("Rust", 0) / total, 3) if total else None}


def indexed_counts(root, paths):
    # Limit the command line also on Windows. git grep omits empty files.
    for i in range(0, len(paths), 64):
        command = ["git", "--literal-pathspecs", "grep", "--cached", "-z", "-c", "-e", "^", "--"]
        result = subprocess.run(command + paths[i:i + 64], stdout=subprocess.PIPE, cwd=root)
        if result.returncode not in (0, 1):
            result.check_returncode()
        for row in result.stdout.splitlines():
            yield int(row.rsplit(b"\0", 1)[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--lines", action="store_true", help="count indexed Rust, Python and helper C source lines")
    flags.add_argument("--files", action="store_true", help="include paths instead of counts")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    report = inventory(tracked.decode("utf-8").split("\0"))
    if args.lines:
        report = source_lines(report, lambda paths: indexed_counts(root, paths))
    elif not args.files:
        report = {key: len(paths) for key, paths in report.items()}
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
