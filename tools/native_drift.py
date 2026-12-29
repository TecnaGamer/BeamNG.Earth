#!/usr/bin/env python3
"""Report the Python code that changed since its native copy (the Python-free world server and launcher) was checked.

tools/native_sources.txt has one line per copied function, class or constant:

    <native file> <Python file>:<name> <hash of its Python source>
    <native file> <Rust file>:* <hash of the whole file>            (the released module's own Rust version of the rules)

"unchecked" instead of a hash: the native copy is known to be behind this source. A changed source is only reported, it
never fails: the native copy may need the same change. Bring the copy in line, or see that it needs nothing, then write
the new hash with --update.

    python3 tools/native_drift.py
    python3 tools/native_drift.py --update restart_view.rs      # the lines with this text only
"""
import argparse
import ast
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "tools" / "native_sources.txt"


def hashes(path):
    """{name: hash of its source lines} of a Python file's functions, classes and constants ("Class.method" too); of a
    Rust file {"*": the hash of all of it}."""
    text = path.read_text(encoding="utf-8")     # (a Windows checkout's line ends: read as \n)
    if path.suffix == ".rs":
        return {"*": hashlib.sha256(text.encode()).hexdigest()[:12]}
    lines, found = text.split("\n"), {}

    def visit(body, prefix=""):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names, first = [node.name], min([node.lineno, *(d.lineno for d in node.decorator_list)])
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names, first = [n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)], node.lineno
            else:
                continue
            source = "\n".join(lines[first - 1:node.end_lineno])
            for name in names:
                found[prefix + name] = hashlib.sha256(source.encode()).hexdigest()[:12]
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + ".")

    visit(ast.parse(text).body)
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--update", metavar="TEXT", nargs="?", const="",
                    help="write the hashes of today's source (of the lines with TEXT)")
    args = ap.parse_args()
    files, rows, reports = {}, [], []
    for line in SOURCES.read_text(encoding="utf-8").splitlines():
        native, source, known = line.split()
        file, name = source.split(":")
        if file not in files:
            files[file] = hashes(ROOT / file) if (ROOT / file).is_file() else {}
        now = files[file].get(name)
        if args.update is not None and args.update in line and now:
            known = now
        if now != known:
            what = "is gone" if not now else "is not in the native copy yet" if known == "unchecked" else "changed"
            reports.append(f"{source} {what}: see {native}")
        if not (ROOT / native).is_file():
            reports.append(f"{native} is gone: remove or correct its line for {source}")
        rows.append(f"{native} {source} {known}\n")
    if args.update is not None:
        SOURCES.write_text("".join(sorted(rows)), encoding="utf-8", newline="\n")
    if reports:
        print("native drift: REPORT ONLY, does not fail. Look at these native copies (how: tools/native_drift.py):\n  " +
              "\n  ".join(reports))
    else:
        print(f"native drift: none: the {len(rows)} sources in tools/native_sources.txt are unchanged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
