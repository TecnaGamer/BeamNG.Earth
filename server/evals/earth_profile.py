#!/usr/bin/env python3
"""Where an eval's build spends its time: a py-spy profile of every junction's after side (#814).

earth_eval.py records one for every junction it builds the after side of (no flag): py-spy attached to the side's
earth_view process and the processes it starts, every thread, until the process ends or is stopped at the side limit.
It stops at once without py-spy (`pip install py-spy`): an eval run never goes without its traces.

  <out>/<name>/after/profile.raw   py-spy's samples, one collapsed stack and its count a line (flamegraph.pl reads it)
  <out>/<name>/after/profile.txt   the summary: the build's wall time, the sampled seconds, the top functions inclusive
                                   (ours), the top leaves (anyone's) and our deepest frames
  <out>/profile.md                 the run's roll-up: the junctions, the ones over the 2 minutes (invariant 13), the top
                                   functions by their total over the junctions

    python server/evals/earth_profile.py <out>          (the roll-up again, from the profiles a run left)

A sampled second is one thread busy for a second (py-spy leaves idle threads out): they add up over the threads and
processes, so a build's sampled seconds can exceed its wall time.
"""
import collections
import os
import re
import shutil
import subprocess
import sys

RATE_HZ = 10            # samples a second: --nonblocking reads the process without pausing it, and at this rate the
                        # build time with a profile was the build time without: after side, without / with, alternated
                        # (2026-12-18, #814) kawazu_nanadaru_loop 38, 31 / 30, 33 s, fuji_lot_junction 25, 22 / 27, 22 s
RAW, TXT, ROLLUP = "profile.raw", "profile.txt", "profile.md"
TOP = 25                # functions a summary lists
END_S = 120.0           # s py-spy may take to write its profile once its process ended
FRAME = re.compile(r"^(.*) \((.*?)(?::(\d+))?\)$")


def pyspy():
    """py-spy's path; the run stops without it."""
    path = shutil.which("py-spy")
    if not path:
        sys.exit("earth_eval: py-spy is not installed (pip install py-spy): every eval records a profile of its builds (#814)")
    return path


def start(pid, raw):
    """py-spy recording process pid and its subprocesses into raw; it ends when the process does."""
    cmd = [pyspy(), "record", "--pid", str(pid), "--subprocesses", "--nonblocking", "--full-filenames", "--rate",
           str(RATE_HZ), "--format", "raw", "--output", raw]
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace")


def finish(spy, raw):
    """Wait for py-spy to write its profile: None, or what went wrong."""
    try:
        _out, err = spy.communicate(timeout=END_S)
    except subprocess.TimeoutExpired:
        spy.kill()
        _out, err = spy.communicate()
        return f"py-spy did not end {END_S:g} s after its process"
    if not os.path.isfile(raw) or os.path.getsize(raw) == 0:
        tail = " ".join((err or "").split())[-300:]
        return f"py-spy wrote no profile (exit {spy.returncode}): {tail}"
    return None


def _norm(path):
    return os.path.normcase(path).replace("\\", "/")


def _root(tree):
    return _norm(os.path.abspath(tree)).rstrip("/") + "/" if tree else None


def short(path, tree):
    """A frame's file as the summary names it: relative to the Earth tree, or to the library folder it is in."""
    p, t = path.replace("\\", "/"), _root(tree)
    if t and _norm(p).startswith(t):
        return p[len(t):]
    for mark in ("/site-packages/", "/Lib/", "/lib/"):
        i = p.rfind(mark)
        if i >= 0:
            return p[i + len(mark):]
    return p


def ours(path, tree):
    """Whether a frame's file is the Earth tree's own code."""
    t, p = _root(tree), _norm(path)
    return bool(t) and p.startswith(t) and "/site-packages/" not in p


def read(raw, tree):
    """The counts of a raw profile: {"samples", "inclusive": Counter of our functions (each once a sample), "self":
    Counter of the leaf functions, "deepest": Counter of our deepest frame with its line}."""
    inc, own, deep, n = collections.Counter(), collections.Counter(), collections.Counter(), 0
    with open(raw, encoding="utf-8", errors="replace") as f:
        for line in f:
            stack, _, cnt = line.rstrip("\n").rpartition(" ")
            if not stack or not cnt.isdigit():
                continue
            c = int(cnt)
            n += c
            frames = []
            for fr in stack.split(";"):
                if fr.startswith("process ") or fr.startswith("thread ("):
                    continue
                m = FRAME.match(fr)
                frames.append((m.group(1), m.group(2), m.group(3)) if m else (fr, "", None))
            if not frames:
                continue
            seen = set()
            for name, path, _ln in frames:
                if ours(path, tree):
                    k = f"{name} ({short(path, tree)})"
                    if k not in seen:
                        seen.add(k)
                        inc[k] += c
            name, path, _ln = frames[-1]
            own[f"{name} ({short(path, tree)})"] += c
            for name, path, ln in reversed(frames):
                if ours(path, tree):
                    deep[f"{name} ({short(path, tree)}:{ln})"] += c
                    break
    return {"samples": n, "inclusive": inc, "self": own, "deepest": deep}


def summary(name, raw, tree, wall_s):
    """A junction's profile.txt: its wall time, sampled seconds and top functions."""
    p = read(raw, tree)
    tot = max(p["samples"], 1)
    wall = "-" if wall_s is None else f"{wall_s:.1f}"
    out = [f"{name}: after side {wall} s wall, {p['samples'] / RATE_HZ:.1f} s sampled (all threads and processes, "
           f"{RATE_HZ} Hz; {os.path.basename(raw)})", ""]
    for key, what in (("inclusive", "inclusive, our functions"), ("self", "self, the leaf (any code)"),
                      ("deepest", "our deepest frame")):
        out.append(f"{what}:")
        out += [f"  {v / RATE_HZ:8.1f} s {100.0 * v / tot:5.1f} %  {k}" for k, v in p[key].most_common(TOP)]
        out.append("")
    return "\n".join(out)


def write_summary(name, raw, tree, wall_s):
    txt = os.path.join(os.path.dirname(raw), TXT)
    with open(txt, "w", encoding="utf-8") as f:
        f.write(summary(name, raw, tree, wall_s))
    return txt


def rollup(out, results, tree, gate_s):
    """<out>/profile.md: the junctions' sampled seconds, the ones over gate_s, the top functions over all of them."""
    inc, own, deep = collections.Counter(), collections.Counter(), collections.Counter()
    where = collections.defaultdict(collections.Counter)        # (a function's seconds in each junction)
    rows, total = [], 0
    for r in results:
        wall = (r.get("seconds") or {}).get("after")
        raw = os.path.join(out, r["name"], "after", RAW)
        over = "after" in (r.get("timed_out") or []) or (wall is not None and wall > gate_s)
        if not os.path.isfile(raw) or os.path.getsize(raw) == 0:
            rows.append((r["name"], wall, None, over, r.get("profile_error") or "no profile"))
            continue
        p = read(raw, tree)
        total += p["samples"]
        inc.update(p["inclusive"])
        own.update(p["self"])
        deep.update(p["deepest"])
        for k, v in p["inclusive"].items():
            where[k][r["name"]] = v
        rows.append((r["name"], wall, p["samples"] / RATE_HZ, over, r.get("profile_error") or ""))
    md = [f"# Where the build's time goes: {len(rows)} junctions", "",
          f"py-spy of each junction's after side ({RATE_HZ} Hz, all threads and processes); a sampled second is one thread "
          f"busy a second. Each junction's own: `<name>/after/{TXT}`, its samples `<name>/after/{RAW}`.", "",
          f"## Over {gate_s:g} s (invariant 13)", ""]
    slow = [(n, w) for n, w, _s, o, _e in rows if o]
    md += [f"- **{n}**: " + ("timed out" if w is None else f"{w:.0f} s") for n, w in slow] or ["None."]
    md += ["", "## Junctions", "", "| junction | after wall (s) | sampled (s) | |", "|---|---|---|---|"]
    for n, w, s, o, e in sorted(rows, key=lambda t: -(t[2] or 0.0)):
        md.append(f"| {n} | {'-' if w is None else f'{w:.0f}'}{' **over**' if o else ''} | "
                  f"{'-' if s is None else f'{s:.0f}'} | {e} |")
    tot = max(total, 1)
    for title, c, most in (("Top functions by total, inclusive (ours)", inc, True),
                           ("Top leaves by total, self (any code)", own, False),
                           ("Our deepest frames by total", deep, False)):
        md += ["", f"## {title}", "", "| s | % | function |" + (" most in |" if most else ""),
               "|---|---|---|" + ("---|" if most else "")]
        for k, v in c.most_common(TOP):
            cell = ""
            if most:
                top = where[k].most_common(3)
                cell = " " + ", ".join(f"{n} {s / RATE_HZ:.0f}" for n, s in top) + " |"
            md.append(f"| {v / RATE_HZ:.0f} | {100.0 * v / tot:.1f} | `{k}` |{cell}")
    path = os.path.join(out, ROLLUP)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")
    return path


def main(argv=None):
    """The roll-up again from a run's folder (its report.json and the profiles it left)."""
    import json
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        sys.exit("earth_profile.py <an eval run's --out>")
    out = os.path.abspath(args[0])
    with open(os.path.join(out, "report.json"), encoding="utf-8") as f:
        rep = json.load(f)
    print(rollup(out, rep["junctions"], rep["after"], rep.get("gate", {}).get("limit_s", 120.0)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
