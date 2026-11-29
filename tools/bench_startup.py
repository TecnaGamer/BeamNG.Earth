#!/usr/bin/env python3
"""Startup/resource benchmark: the numbers a launch-path or optimization change has to move.

    python tools/bench_startup.py run --label before-<change>     measure, write build/bench/<label>.json
    python tools/bench_startup.py compare before-x after-x        print deltas (negative = faster/smaller)
    python tools/bench_startup.py show before-x

Measures import/warmup timings, RSS memory after key imports, native earthfast availability,
disk footprint (__pycache__, build artifacts), and codebase size. All metrics are best-effort:
a missing dependency or unsupported platform records "skipped" instead of failing the run.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH = os.path.join(ROOT, "build", "bench")


def stats(samples):
    samples = sorted(float(s) for s in samples)
    if not samples:
        return {"skipped": "no samples"}
    mean = sum(samples) / len(samples)
    return {
        "min_s": round(samples[0], 4),
        "median_s": round(samples[len(samples) // 2], 4),
        "mean_s": round(mean, 4),
        "max_s": round(samples[-1], 4),
        "n": len(samples),
    }


def _py(*args, timeout=120):
    return subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )


def _code_size():
    exts = {".py", ".rs", ".lua", ".js", ".ts", ".toml", ".sh", ".ps1"}
    skip = {".git", "__pycache__", ".pytest_cache", "build", "node_modules", ".venv", "venv"}
    files = py = rs = lua = lines = size = 0
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in skip]
        for name in names:
            p = os.path.join(base, name)
            ext = os.path.splitext(name)[1].lower()
            if ext not in exts:
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            files += 1
            size += st.st_size
            if ext == ".py":
                py += 1
            elif ext == ".rs":
                rs += 1
            elif ext == ".lua":
                lua += 1
            try:
                with open(p, "rb") as f:
                    lines += sum(1 for _ in f)
            except OSError:
                pass
    return {
        "code_files": files,
        "python_files": py,
        "rust_files": rs,
        "lua_files": lua,
        "code_lines": lines,
        "code_size_mb": round(size / (1024 * 1024), 2),
    }


def _disk_footprint():
    def dir_size(path):
        total = 0
        for base, _, names in os.walk(path):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(base, n))
                except OSError:
                    pass
        return total

    pycache = 0
    pycache_dirs = 0
    for base, dirs, _ in os.walk(ROOT):
        if "__pycache__" in dirs:
            p = os.path.join(base, "__pycache__")
            pycache += dir_size(p)
            pycache_dirs += 1
    build = dir_size(os.path.join(ROOT, "build")) if os.path.isdir(os.path.join(ROOT, "build")) else 0
    native_target = os.path.join(ROOT, "native", "earthfast", "target")
    native = dir_size(native_target) if os.path.isdir(native_target) else 0
    return {
        "pycache_mb": round(pycache / (1024 * 1024), 2),
        "pycache_dirs": pycache_dirs,
        "build_mb": round(build / (1024 * 1024), 2),
        "native_target_mb": round(native / (1024 * 1024), 2),
    }


def bench_import(stmt, runs, timeout=120):
    script = (
        "import os, sys, time, json\n"
        "ROOT = os.getcwd()\n"
        "for p in [os.path.join(ROOT,'app'), os.path.join(ROOT,'server'), ROOT]:\n"
        "    if p not in sys.path:\n"
        "        sys.path.insert(0, p)\n"
        f"stmt = {stmt!r}\n"
        "t0 = time.perf_counter()\n"
        "try:\n"
        "    exec(stmt, {})\n"
        "    dt = time.perf_counter() - t0\n"
        "    print(json.dumps({'s': dt}))\n"
        "except Exception as e:\n"
        "    print(json.dumps({'err': str(e)[:200]}))\n"
    )
    out = []
    err = None
    for _ in range(max(1, runs)):
        r = _py("-c", script, timeout=timeout)
        if r.returncode != 0:
            err = (r.stderr.strip().splitlines() or ["failed"])[-1][:200]
            break
        try:
            payload = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            err = "bad output"
            break
        if "err" in payload:
            err = payload["err"]
            break
        out.append(payload["s"])
    if err:
        return {"skipped": err}
    return stats(out)


def bench_rss_imports():
    script = r"""
import json, os, sys
ROOT = os.getcwd()
for p in [os.path.join(ROOT, 'server'), os.path.join(ROOT, 'app'), ROOT]:
    if p not in sys.path:
        sys.path.insert(0, p)
def rss_mb():
    try:
        if sys.platform == 'win32':
            import ctypes
            from ctypes import wintypes
            class P(ctypes.Structure):
                _fields_=[('cb',wintypes.DWORD),('PageFaultCount',wintypes.DWORD),
                ('PeakWorkingSetSize',ctypes.c_size_t),('WorkingSetSize',ctypes.c_size_t),
                ('QuotaPeakPagedPoolUsage',ctypes.c_size_t),('QuotaPagedPoolUsage',ctypes.c_size_t),
                ('QuotaPeakNonPagedPoolUsage',ctypes.c_size_t),('QuotaNonPagedPoolUsage',ctypes.c_size_t),
                ('PagefileUsage',ctypes.c_size_t),('PeakPagefileUsage',ctypes.c_size_t)]
            p=P(); p.cb=ctypes.sizeof(p)
            ps=ctypes.WinDLL('psapi.dll', use_last_error=True)
            k=ctypes.WinDLL('kernel32.dll', use_last_error=True)
            get_process = k.GetCurrentProcess
            get_process.argtypes = []
            get_process.restype = wintypes.HANDLE
            get_info = ps.GetProcessMemoryInfo
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(P), wintypes.DWORD]
            get_info.restype = wintypes.BOOL
            if get_info(get_process(), ctypes.byref(p), p.cb):
                return p.WorkingSetSize/(1024*1024)
        with open('/proc/self/status') as f:
            for line in f:
                if line.startswith('VmRSS:'):
                    return float(line.split()[1])/1024
    except Exception:
        return None
res = {'before_mb': rss_mb()}
cpu_before = os.times()
try:
    import importlib
    for mod in ['server.earthd', 'server.mapdata', 'server.imagery', 'server.roads']:
        try:
            importlib.import_module(mod)
        except Exception as e:
            res.setdefault('errors', {})[mod] = str(e)[:120]
    res['after_mb'] = rss_mb()
except Exception as e:
    res['err'] = str(e)[:200]
cpu_after = os.times()
res['cpu_s'] = round((cpu_after.user + cpu_after.system) - (cpu_before.user + cpu_before.system), 4)
print(json.dumps(res))
"""
    r = _py("-c", script, timeout=180)
    if r.returncode != 0:
        return {"skipped": (r.stderr.strip().splitlines() or ["failed"])[-1][:200]}
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return {"skipped": "bad output"}


def bench_native():
    script = r"""
import json, os, sys
ROOT = os.getcwd()
for p in [os.path.join(ROOT, 'server'), ROOT]:
    if p not in sys.path:
        sys.path.insert(0, p)
res = {'available': False}
try:
    import earthfast
    res['available'] = True
    res['version'] = getattr(earthfast, '__version__', None)
    res['file'] = getattr(earthfast, '__file__', None)
except Exception as e:
    res['error'] = str(e)[:200]
print(json.dumps(res))
"""
    r = _py("-c", script, timeout=60)
    if r.returncode != 0:
        return {"skipped": (r.stderr.strip().splitlines() or ["failed"])[-1][:200]}
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return {"skipped": "bad output"}


def cmd_run(args):
    os.makedirs(BENCH, exist_ok=True)
    result = {
        "label": args.label,
        "when": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "runs": args.runs,
    }
    steps = [
        ("launcher_import", lambda: bench_import("import app.launcher", args.runs, timeout=180)),
        ("server_import", lambda: bench_import("import sys,os; sys.path.insert(0,os.path.join(os.getcwd(),'server')); import server.earthd", 1, timeout=180)),
        ("apppaths_import", lambda: bench_import("import app.apppaths", args.runs)),
        ("native", bench_native),
        ("rss_imports", bench_rss_imports),
        ("disk", _disk_footprint),
        ("code", _code_size),
    ]
    for name, fn in steps:
        print(f"[bench] {name}...", flush=True)
        try:
            result[name] = fn()
        except Exception as e:
            result[name] = {"skipped": str(e)[:200]}
    path = os.path.join(BENCH, f"{args.label}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, sort_keys=True)
    print(f"wrote {path}")
    show(result)


def _metric(run, key, field):
    v = run.get(key)
    if not isinstance(v, dict):
        return None
    val = v.get(field)
    return float(val) if isinstance(val, (int, float)) else None


def compare(a, b):
    rows = []

    def add(label, av, bv, unit="s", lower_better=True):
        if av is None or bv is None:
            return
        delta = bv - av
        pct = (delta / av * 100) if av else 0
        good = delta <= 0 if lower_better else delta >= 0
        rows.append((label, av, bv, delta, pct, unit, good))

    for key, label in [("launcher_import", "launcher import"), ("server_import", "server import"), ("apppaths_import", "apppaths import")]:
        add(label, _metric(a, key, "median_s"), _metric(b, key, "median_s"))
    add("rss before", _metric(a, "rss_imports", "before_mb"), _metric(b, "rss_imports", "before_mb"), unit="MB")
    add("rss after", _metric(a, "rss_imports", "after_mb"), _metric(b, "rss_imports", "after_mb"), unit="MB")
    add("import CPU", _metric(a, "rss_imports", "cpu_s"), _metric(b, "rss_imports", "cpu_s"), unit="s")
    for field, label in [("pycache_mb", "pycache"), ("build_mb", "build dir"), ("native_target_mb", "native target")]:
        add(label, _metric(a, "disk", field), _metric(b, "disk", field), unit="MB")
    for field, label in [("code_files", "code files"), ("python_files", "python files"), ("rust_files", "rust files"), ("code_lines", "code lines"), ("code_size_mb", "code size")]:
        unit = "MB" if field.endswith("_mb") else ""
        add(label, _metric(a, "code", field), _metric(b, "code", field), unit=unit)
    return rows


def show(run):
    print(f"== {run.get('label')} ({run.get('when')}) ==")
    for k in ["launcher_import", "server_import", "apppaths_import"]:
        v = run.get(k, {})
        if "median_s" in v:
            print(f"  {k:20s} {v['median_s']:.3f}s median (n={v.get('n')})")
        elif "skipped" in v:
            print(f"  {k:20s} skipped: {v['skipped']}")
    nat = run.get("native", {})
    if nat.get("available"):
        print(f"  native              earthfast {nat.get('version') or 'unknown'}")
    else:
        print(f"  native              {nat.get('error') or nat.get('skipped') or 'unavailable'}")
    rss = run.get("rss_imports", {})
    if isinstance(rss.get("before_mb"), (int, float)):
        print(f"  rss before/after    {rss['before_mb']:.1f} MB -> {rss.get('after_mb')} MB")
    if isinstance(rss.get("cpu_s"), (int, float)):
        print(f"  import CPU          {rss['cpu_s']:.3f} s")
    disk = run.get("disk", {})
    if disk:
        print(f"  pycache             {disk.get('pycache_mb')} MB ({disk.get('pycache_dirs')} dirs)")
        print(f"  build               {disk.get('build_mb')} MB")
        print(f"  native target       {disk.get('native_target_mb')} MB")
    code = run.get("code", {})
    if code:
        print(f"  code                {code.get('code_files')} files, {code.get('code_lines')} lines, {code.get('code_size_mb')} MB")
        print(f"  py/rs/lua           {code.get('python_files')}/{code.get('rust_files')}/{code.get('lua_files')}")


def cmd_compare(args):
    runs = []
    for label in args.labels:
        p = os.path.join(BENCH, f"{label}.json")
        with open(p, "r", encoding="utf-8") as f:
            runs.append(json.load(f))
    for i in range(len(runs) - 1):
        a, b = runs[i], runs[i + 1]
        print(f"\n== {a.get('label')} -> {b.get('label')} ==")
        rows = compare(a, b)
        if not rows:
            print("  no comparable metrics")
            continue
        for label, av, bv, delta, pct, unit, good in rows:
            mark = "OK" if good else "!!"
            u = f" {unit}" if unit else ""
            print(f"  [{mark}] {label:20s} {av:8.3f}{u} -> {bv:8.3f}{u}  ({delta:+.3f}{u}, {pct:+.1f}%)")


def cmd_show(args):
    p = os.path.join(BENCH, f"{args.label}.json")
    with open(p, "r", encoding="utf-8") as f:
        show(json.load(f))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="measure and write build/bench/<label>.json")
    r.add_argument("--label", required=True)
    r.add_argument("--runs", type=int, default=3)
    c = sub.add_parser("compare", help="compare two or more runs")
    c.add_argument("labels", nargs="+")
    s = sub.add_parser("show", help="show one run")
    s.add_argument("label")
    args = ap.parse_args()
    {"run": cmd_run, "compare": cmd_compare, "show": cmd_show}[args.cmd](args)


if __name__ == "__main__":
    main()
