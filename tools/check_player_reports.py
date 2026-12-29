#!/usr/bin/env python3
"""Players' private reports must not reach the repository (docs/AI_AGENT_GUIDE.md, "Player reports"). Fails when a file
git tracks, or would add, is part of a pulled report's folder (tools/pull_reports.py) or names a report id in text that
speaks of a report. Run by tools/quality_gate.py; prints where, never the id or the contents. On a pull request that is
after the push, when the branch is public already: run it before you commit.

A net, not a proof: it cannot see a report's text retold, a renamed screenshot, a place, an id far from report wording
or of letters only, or PR and commit texts.
"""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 4 << 20
C = "[0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]"       # the ids' alphabet (native/serverlist reports.rs CROCKFORD); lower case is taken too
REPORT = re.compile(r"report", re.I)
DASHED = re.compile(rf"(?<![\w-]){C}{{4}}-{C}{{4}}(?![\w-])")
# without the dash (the folders' and the list's form) only right after the word ("report <id>", "reports' id: <id>")
PLAIN = re.compile(rf"reports?(?:['\u2019]s?)?(?:[ _-]?ids?)?[\s:=#/*`\"'(]{{1,12}}({C}{{8}})(?![\w-])", re.I)
HEX = re.compile("[0-9a-f]{8}")
EXAMPLE = "K7QD-3M9X"                       # the made-up id README.md and TELEMETRY.md show
# ids in comments from before this check, as sha256 prefixes (not to repeat them here), let through in KNOWN_IN alone: a
# comment there is part of the native modules' or the caches' code hashes, so they go with the next change that rebuilds
# those. Take out what is gone; do not add to either.
KNOWN = frozenset("""
    21b8dfdf910c 394aecdc4386 771e2dc87190 98971fbe5b3f 9a5063c94828 be5a37951e0b c750be9b66d7
    d4790bde2dbf f5651a7aaa33
""".split())
KNOWN_IN = frozenset(f"native/earthfast/src/{n}.rs" for n in ("lib", "places", "power", "roofs")) \
    | frozenset(f"server/{n}.py" for n in ("buildings", "guardrails", "navgraph", "powerlines", "railxing"))
PARTS = {"hardware.json", "server.json", "logs.json", "logs.gz", "screenshot.jpg", "issue.md", "meta.json"}
PULLED = {"screenshot.jpg", "logs.json", "logs.gz"}     # names nothing else in the repository has


def is_id(s):
    s = s.replace("-", "")
    # (a real id almost always mixes letters and digits; all digits is a range of years, all letters a word)
    if not any(c.isdigit() for c in s) or not any(c.isalpha() for c in s):
        return False
    return s == s.upper() or (s == s.lower() and not HEX.fullmatch(s))      # (lower case: not a commit's hash)


def known(name, s):
    return s.upper() == EXAMPLE or (name in KNOWN_IN and hashlib.sha256(s.replace("-", "").encode()).hexdigest()[:12] in KNOWN)


def ids(text):
    """(line, id) of each report id in text near report wording."""
    lines = text.split("\n")
    out = []
    for i, line in enumerate(lines):
        for m in DASHED.finditer(line):
            if is_id(m[0]) and any(REPORT.search(x) for x in lines[max(0, i - 1):i + 2]):
                out.append((i + 1, m[0]))
    for m in PLAIN.finditer(text):
        if is_id(m[1]):
            out.append((text.count("\n", 0, m.start(1)) + 1, m[1]))
    return sorted(set(out))


def is_meta(data):
    """The collector's meta.json of one report, or its list."""
    try:
        d = json.loads(data)
    except ValueError:
        return False
    d = d.get("reports") if isinstance(d, dict) and isinstance(d.get("reports"), list) else [d]
    return any(isinstance(m, dict) and {"install", "receivedAt", "kind"} <= set(m) for m in d)


def problems(root, names):
    """["path[:line]: what"] for the files names (relative, '/') under root."""
    out, folders = [], {}
    for n in names:
        folder, _, base = n.rpartition("/")
        folders.setdefault(folder, set()).add(base)
    for folder, have in sorted(folders.items()):
        if "report.json" in have and have & PARTS:
            out.append(f"{folder or '.'}/: a saved or pulled player report (report.json with its other parts)")
        else:
            out += [f"{folder + '/' if folder else ''}{b}: named like a part of a pulled player report" for b in sorted(have & PULLED)]
    for n in sorted(names):
        p = Path(root, n)
        try:
            if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_BYTES:
                continue
            data = p.read_bytes()
            text = data.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if n.endswith(".json") and "receivedAt" in text and is_meta(text):
            out.append(f"{n}: a player report's data from the collector")
        if REPORT.search(text):
            out += [f"{n}:{line}: a player report's id" for line, i in ids(text) if not known(n, i)]
    return out


def main():
    r = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                       capture_output=True)
    if r.returncode:
        print("check_player_reports: needs a git checkout", file=sys.stderr)
        return 2
    names = sorted({n for n in r.stdout.decode("utf-8", "surrogateescape").split("\0") if n})
    bad = problems(ROOT, names)
    for b in bad:
        print(b)
    if bad:
        print("Players' reports are private: take these out (also out of the branch's history) and describe the fault in "
              "general words. docs/AI_AGENT_GUIDE.md, \"Player reports\".")
    else:
        print(f"no player report in {len(names)} files")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
