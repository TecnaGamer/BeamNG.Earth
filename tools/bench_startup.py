#!/usr/bin/env python3
"""Startup benchmark: the numbers a change to the launch path has to move.

    python tools/bench_startup.py run --label before-<change>     measure, write build/bench/<label>.json
    python tools/bench_startup.py compare before-x after-x         the two runs side by side
    python tools/bench_startup.py show <label>                     one run

Measured (median / p95 over --runs, cold *and* warm where the process keeps a cache):

  launcher      python <launcher> --help: a cold launcher start (imports, the module's own work, argparse)
  server        python -c "import earthd": the world server's import graph (skipped when numpy / duckdb are missing)
  mod-scan      install.py's fingerprint of mod/beamng_earth (tree_hash): what every start does to know whether the
                copy in the game's folder is current, cold (no cache) and warm (the cache a second start finds)
  mod-textures  modtextures.plan() + current(): the same question for the mod's DDS textures, cold and warm
  tree          the working tree: tracked files, Python modules, lines, bytes (source only, no build output)

No game, no server, no network. Nothing here changes a file outside build/bench.
"""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BENCH = os.path.join(ROOT, "build", "bench")
SERVER = os.path.join(ROOT, "server")


def launcher_path():
    """The launcher, wherever this version keeps it (app/ since the tidy-up, the root before)."""
    for rel in (os.path.join("app", "launcher.py"), "launcher.py"):
        p = os.path.join(ROOT, rel)
        if os.path.isfile(p):
            return p
    raise SystemExit("no launcher.py found")


def python_paths():
    """The folders a start puts on sys.path (the root, server/ and, since the tidy-up, app/)."""
    out = [ROOT, SERVER]
    app = os.path.join(ROOT, "app")
    if os.path.isdir(app):
        out.insert(0, app)
    return out


def stats(values):
    """median / p95 / min of a list of seconds, rounded for reading."""
    v = sorted(values)
    if not v:
        return None
    p95 = v[min(len(v) - 1, int(round(0.95 * (len(v) - 1))))]
    return {"median": round(statistics.median(v), 4), "p95": round(p95, 4), "min": round(v[0], 4),
            "n": len(v), "runs": [round(x, 4) for x in values]}


def time_runs(fn, runs):
    out = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t0)
    return stats(out)


def bench_launcher(runs):
    cmd = [sys.executable, launcher_path(), "--help"]
    out = []
    for _ in range(runs):
        t0 = time.perf_counter()
        r = subprocess.run(cmd, capture_output=True, cwd=ROOT, timeout=300)
        if r.returncode != 0:
            raise SystemExit(f"launcher --help failed: {r.stderr[-400:]!r}")
        out.append(time.perf_counter() - t0)
    return stats(out)


def bench_server_import(runs):
    """The world server's import graph, in a fresh process (its start's largest single cost)."""
    code = ("import sys, time\n"
            "for p in %r:\n"
            "    sys.path.insert(0, p)\n"
            "t0 = time.perf_counter()\n"
            "import earthd\n"
            "print(time.perf_counter() - t0)\n") % (python_paths(),)
    out = []
    for _ in range(runs):
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=SERVER, timeout=600)
        if r.returncode != 0:
            return {"skipped": (r.stderr.strip().splitlines() or ["failed"])[-1][:200]}
        out.append(float(r.stdout.strip().splitlines()[-1]))
    return stats(out)


def bench_mod_scan(runs, warm):
    """install.tree_hash(mod/beamng_earth): the fingerprint every start takes of the mod folder."""
    script = ("import sys, json, time\n"
              "for p in %r:\n"
              "    sys.path.insert(0, p)\n"
              "import install, filehash\n"
              "t0 = time.perf_counter()\n"
              "install.tree_hash(install.MOD_SRC)\n"
              "dt = time.perf_counter() - t0\n"
              "filehash.save()\n"      # (a real start writes what it proved: the next one is warm)
              "print(json.dumps(dt))\n") % (python_paths(),)
    return _timed_script(script, runs, warm, "mod-scan")


def bench_mod_textures(runs, warm):
    """modtextures.plan(): the DDS textures the installed mod needs (the other per-start question)."""
    script = ("import sys, json, time\n"
              "for p in %r:\n"
              "    sys.path.insert(0, p)\n"
              "import modtextures, filehash\n"
              "t0 = time.perf_counter()\n"
              "todo = modtextures.plan()\n"
              "dt = time.perf_counter() - t0\n"
              "filehash.save()\n"
              "print(json.dumps({'t': dt, 'n': len(todo)}))\n") % (python_paths(),)
    return _timed_script(script, runs, warm, "mod-textures")


def _timed_script(script, runs, warm, name):
    out = []
    for i in range(runs):
        if not warm and i == 0:
            clear_caches()
        r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, cwd=ROOT, timeout=900)
        if r.returncode != 0:
            return {"skipped": (r.stderr.strip().splitlines() or ["failed"])[-1][:200]}
        v = json.loads(r.stdout.strip().splitlines()[-1])
        out.append(v["t"] if isinstance(v, dict) else float(v))
    return stats(out)


def clear_caches():
    """The digest cache the launch path keeps between starts (nothing else): a cold run is a first start."""
    for path in (os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth"),
                 os.path.join(os.environ.get("LOCALAPPDATA") or "", "beamng-earth")):
        f = os.path.join(path, "file-hashes.json")
        if os.path.isfile(f):
            os.remove(f)


def tree_numbers():
    """Tracked files and their bytes, the Python modules and their lines: the project's own size."""
    def git(*args):
        r = subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""
    files = [f for f in git("ls-files").splitlines() if f]
    py = [f for f in files if f.endswith(".py")]
    lines = 0
    bytes_ = 0
    for f in files:
        p = os.path.join(ROOT, f)
        try:
            bytes_ += os.path.getsize(p)
        except OSError:
            continue
    for f in py:
        try:
            with open(os.path.join(ROOT, f), encoding="utf-8", errors="replace") as fh:
                lines += fh.read().count("\n")
        except OSError:
            pass
    root_files = len([f for f in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, f))])
    return {"tracked_files": len(files), "python_files": len(py), "python_lines": lines,
            "tracked_mb": round(bytes_ / 1e6, 1), "root_files": root_files}


def cmd_run(args):
    os.makedirs(BENCH, exist_ok=True)
    result = {"label": args.label, "when": time.strftime("%Y-%m-%dT%H:%M:%S"),
              "python": sys.version.split()[0], "runs": args.runs}
    steps = [("launcher", lambda: bench_launcher(args.runs)),
             ("server", lambda: bench_server_import(1)),
             ("mod-scan-cold", lambda: bench_mod_scan(1, warm=False)),
             ("mod-scan-warm", lambda: bench_mod_scan(args.runs, warm=True)),
             ("mod-textures-cold", lambda: bench_mod_textures(1, warm=False)),
             ("mod-textures-warm", lambda: bench_mod_textures(args.runs, warm=True)),
             ("tree", tree_numbers)]
    for name, fn in steps:
        t0 = time.perf_counter()
        result[name] = fn()
        print(f"  {name:<18} {time.perf_counter() - t0:6.2f} s", flush=True)
    path = os.path.join(BENCH, args.label + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, sort_keys=True)
    print(f"wrote {path}")
    show(result)


def _get(run, key):
    v = run.get(key)
    if not isinstance(v, dict) or "skipped" in v:
        return None
    return v["median"]


def show(run, base=None):
    rows = [("launcher start (s)", "launcher"), ("server import (s)", "server"),
            ("mod scan cold (s)", "mod-scan-cold"), ("mod scan warm (s)", "mod-scan-warm"),
            ("mod textures cold (s)", "mod-textures-cold"), ("mod textures warm (s)", "mod-textures-warm")]
    print(f"\n{run['label']}" + (f"  vs  {base['label']}" if base else ""))
    print("  " + "-" * 62)
    for label, key in rows:
        a = _get(run, key)
        b = _get(base, key) if base else None
        if a is None:
            print(f"  {label:<22} {'n/a':>9}")
            continue
        if b:
            print(f"  {label:<22} {b:9.3f} -> {a:9.3f}   {(a - b) / b * 100:+7.1f} %")
        else:
            print(f"  {label:<22} {a:9.3f}")
    ta, tb = run.get("tree", {}), (base or {}).get("tree", {})
    for label, key, unit in (("tracked files", "tracked_files", ""), ("python modules", "python_files", ""),
                             ("python lines", "python_lines", ""), ("tracked size (MB)", "tracked_mb", ""),
                             ("root files", "root_files", "")):
        a, b = ta.get(key), tb.get(key)
        if a is None:
            continue
        print(f"  {label:<22} {b:9} -> {a:9}   {a - b:+d}" if b is not None and isinstance(a, int) else
              f"  {label:<22} {a}")


def cmd_compare(args):
    runs = []
    for label in args.labels:
        path = os.path.join(BENCH, label + ".json") if not os.path.isfile(label) else label
        with open(path, encoding="utf-8") as f:
            runs.append(json.load(f))
    for i, run in enumerate(runs):
        show(run, runs[i - 1] if i else None)


def cmd_show(args):
    path = os.path.join(BENCH, args.label + ".json")
    with open(path, encoding="utf-8") as f:
        show(json.load(f))


def main():
    ap = argparse.ArgumentParser(description="BeamNG.Earth startup benchmark.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="measure this worktree")
    r.add_argument("--label", required=True)
    r.add_argument("--runs", type=int, default=5)
    c = sub.add_parser("compare", help="two or more runs, each against the one before it")
    c.add_argument("labels", nargs="+")
    s = sub.add_parser("show", help="one run")
    s.add_argument("label")
    a = ap.parse_args()
    {"run": cmd_run, "compare": cmd_compare, "show": cmd_show}[a.cmd](a)


if __name__ == "__main__":
    main()
