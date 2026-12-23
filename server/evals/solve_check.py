#!/usr/bin/env python3
"""The merge check (#544, #545): every 3D solve block of the eval's junction areas has an answer. Solve only, no meshes.

    python server/evals/solve_check.py --out check.json                       (the 24 junctions of server/evals/junctions.json)
    python server/evals/solve_check.py --out check.json --against main.json   (exit 1 on a block with no answer main had)
    python server/evals/solve_check.py --only a5_underpass,compiegne_roundabout --out check.json

Per junction, in its own process (Earth's state is per process; a time limit per junction, --timeout): every 3D block
the build asks for under the map cells of the square AREA_M each side of its point (each cell's blocks and CELL_PAD_M
round it, as region.cell_profiles and grading._planned_roads read them), each solved once (grade3d.region.block: its
laws, its least-cost answer, its rule's one answer, its room between roads beside each other). A block whose solve
raises is a failure, named by its message (grade3d.solve.NotSolved: the block and its region). The map data comes from
Earth's cache, what it lacks fetched, as the eval does.

Each HiGHS program's answer is kept (--answers, keep_answers, #548): a program an earlier run solved, unchanged and by
the same solver code, gets its answer back without solving, so a change that leaves a block's programs as they were
checks it in the time its programs take to build. A program changed in any entry is solved.

Blocks solve side by side (up to region.WORKERS), each once, from the set of blocks the junction's cells need. In
iteration mode (`--stop-first`, with the blocks that failed last time passed first from the caller's history else its
baseline): the remembered blocks in that set first, then the blocks under the site point, then the rest (cells nearest
first); at the first block with no answer no more start and the running ones end with the process. solve_check by
itself solves every block and reports every failure, as before. A Rust panic is a failed block with its message.
Each block's time is printed (`SOLVE_BLOCK`) and kept in the result ("blocks"), and a failed block's key in
"failed_blocks". The child writes its result JSON to its own `--result` file when given (`run` gives every child one,
one writer, never shared stdout).

The run takes the machine's heavy-run lock (server/tests/heavylock.py) for its whole length. --out writes
{junction: {"status": ok | failed | timeout | error, "failures": [message], "cells": n, "seconds": s,
"failed_blocks": [key], "blocks": [{"block", "seconds", "status"}]}}; --against
compares with a former run's file: a failure whose key (failure_key) the former run did not have is new, and a new one
exits 1. Without --against it exits 1 on any failure."""
import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
AREA_M = 3000.0             # m each side of the point: the map cells the eval's build loads reach this far (a5's
                            # failing room block, (3, 7) of region (536, 350), lies under cells 1.5-3 km off; earth_view's
                            # block and road tiles reach 640 m, the cells they read further)
TIMEOUT_S = 1800.0          # s a junction's solve may take


def specs(entries, only=None):
    """[(name, anchor (lat, lon), at (lat, lon), aid)] of junction entries (junctions.json's list), as earth_eval gives
    them to earth_view."""
    out = []
    for j in entries:
        if only and j["name"] not in only:
            continue
        if not j.get("at"):
            continue            # (a point by xy: not in the eval's set of points)
        at = (float(j["at"][0]), float(j["at"][1]))
        anchor = tuple(j["anchor"]) if "anchor" in j else (round(at[0], 2), round(at[1], 2))
        out.append((j["name"], anchor, at, int(j.get("aid", 9))))
    return out


def junctions(path, only=None):
    """[(name, anchor (lat, lon), at (lat, lon), aid)] of the eval's junction set, as earth_eval gives them to earth_view."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return specs(data if isinstance(data, list) else data["junctions"], only)


_BLOCK_RE = re.compile(r"block \(?(-?\d+),\s*(-?\d+)\)? of region \(?(-?\d+),\s*(-?\d+)\)?")


def parse_block_ids(text):
    """[(bx, by, rx, ry)] the block ids a text names, each once, in order."""
    out = []
    for m in _BLOCK_RE.finditer(text or ""):
        t = (int(m[1]), int(m[2]), int(m[3]), int(m[4]))
        if t not in out:
            out.append(t)
    return out


def parse_block_keys(text):
    """The block keys ('block bx,by of region rx,ry') a text names, each once, in order."""
    return ["block %d,%d of region %d,%d" % (bx, by, rx, ry) for bx, by, rx, ry in parse_block_ids(text)]


def block_key(bx, by, region):
    """The id of block (bx, by) of planner region (rx, ry), as a failure names it."""
    return "block %d,%d of region %d,%d" % (int(bx), int(by), int(region[0]), int(region[1]))


def failed_blocks(entry):
    """The block keys a junction's history entry or solve_check result says failed: its failed_blocks field first, then
    the blocks its failures (or label/error) name, each once in order."""
    if not isinstance(entry, dict):
        return []
    out = []
    for k in entry.get("failed_blocks") or []:
        keys = parse_block_keys(k) if isinstance(k, str) else []
        for key in keys or ([k] if isinstance(k, str) else []):
            if key not in out:
                out.append(key)
    for field in ("failures", "label", "error", "cut"):
        v = entry.get(field)
        texts = [v] if isinstance(v, str) else (v if isinstance(v, list) else [])
        for text in texts:
            for key in parse_block_keys(str(text)):
                if key not in out:
                    out.append(key)
    return out


def order_blocks(tasks, failed, site):
    """tasks [(key, payload)] in first-seen order, ordered: keys in failed first, then keys in site, then the rest,
    stable within each group. Only the order changes: the same blocks are solved."""
    def rank(item):
        k = item[0]
        return 0 if k in failed else 1 if k in site else 2
    return sorted(tasks, key=rank)


def failure_key(message):
    """A failure's place, the same across runs: the block and its region, else the message without its numbers' noise."""
    m = re.search(r"block \((-?\d+), (-?\d+)\) of region \((-?\d+), (-?\d+)\)", message)
    if m:
        return "block %s,%s of region %s,%s" % m.groups()
    m = re.search(r"cell (\S+)", message)
    head = re.sub(r"\(.*", "", message).strip()
    return head + (" " + m.group(1) if m else "")


def new_failures(now, before):
    """{junction: [key]} of the failures in now (a run's dict) that before did not have; a junction before did not run is
    compared with nothing (all its failures new), a timeout or an error is a failure of its own."""
    out = {}
    for name, r in now.items():
        keys = _keys(r)
        old = _keys(before.get(name, {}))
        fresh = sorted(k for k in keys if k not in old)
        if fresh:
            out[name] = fresh
    return out


def _keys(r):
    if r.get("status") in ("timeout", "error"):
        return {r["status"]}
    return {failure_key(m) for m in r.get("failures", [])}


def _arrays_digest(h, v):
    """Feed v (a program's part: a sparse or dense matrix, a vector, the bounds, None) into hash h, exactly."""
    import numpy as np
    import scipy.sparse as sp
    if v is None:
        h.update(b"N")
    elif sp.issparse(v):
        m = sp.csr_matrix(v)
        m.sort_indices()
        h.update(b"S%r" % (m.shape,))
        for part in (m.data, m.indices, m.indptr):
            h.update(np.ascontiguousarray(part).tobytes())
    elif isinstance(v, (list, tuple)) and v and isinstance(v[0], (list, tuple)):
        h.update(b"B")          # (bounds: (lo, hi) pairs, None unbounded)
        h.update(np.array([[np.nan if x is None else float(x) for x in p] for p in v], np.float64).tobytes())
    else:
        a = np.ascontiguousarray(np.asarray(v, np.float64))
        h.update(b"A%r" % (a.shape,))
        h.update(a.tobytes())


def program_key(args, kw, version):
    """The hash of one HiGHS program (its cost, rows, bounds and options) and of version (the solver's code): two calls
    with one key get one answer."""
    import hashlib
    h = hashlib.sha256(version.encode())
    lp = args[0] if args else kw.get("lp")
    for k in ("cost", "A", "lo", "hi", "col_lo", "col_hi"):
        h.update(k.encode())
        _arrays_digest(h, getattr(lp, k))
    options = (args[1] if len(args) > 1 else kw.get("options")) or {}
    h.update(repr(sorted(options.items())).encode())
    return h.hexdigest()


def keep_answers(solve, folder, stats):
    """Wrap solve.highs (grade3d.solve's one door to HiGHS) so each program's answer is kept in folder under
    program_key: a program solved by an earlier run, unchanged and by the same solver code (solve.highs's and _run's own
    source, highspy's version), gets that run's answer without solving. stats counts the calls, the answers kept and the
    seconds HiGHS took."""
    import inspect
    import pickle
    import highspy
    os.makedirs(folder, exist_ok=True)
    version = "%s\0%s\0%s" % (getattr(highspy, "__version__", ""), inspect.getsource(solve.highs),
                              inspect.getsource(solve._run))
    inner = solve.highs

    def highs(*args, **kw):
        key = program_key(args, kw, version)
        p = os.path.join(folder, key[:2], key + ".pkl")
        stats["programs"] += 1
        try:
            with open(p, "rb") as f:
                res = pickle.load(f)
            stats["kept"] += 1
            return res
        except (OSError, EOFError, pickle.UnpicklingError):
            pass
        t0 = time.perf_counter()
        res = inner(*args, **kw)
        stats["highs_s"] += time.perf_counter() - t0
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = "%s.%d.tmp" % (p, os.getpid())
        with open(tmp, "wb") as f:
            pickle.dump(res, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, p)
        return res
    solve.highs = highs


def error_line(ex):
    """A block or cell failure's one line: its type and first message line (a Rust panic included: it derives from
    BaseException, not Exception)."""
    text = str(ex).strip()
    return "%s: %s" % (type(ex).__name__, text.splitlines()[0] if text else repr(ex))


def one(name, anchor, at, aid, cache, answers=None, first="", stop=False, result_path=None):
    """The child: solve every unique block the junction's cells need. With stop (iteration mode): the remembered
    blocks in that set first, then the blocks under the site point, then the rest; blocks solve side by side (up to
    region.WORKERS), no more start after the first failure and the running ones end with this process (daemon threads).
    Without stop (solve_check on its own): every block is solved and every failure is reported. A remembered block
    outside the needed set is ignored. Each block's time is logged and kept in the result."""
    os.environ.update(BNE_SHAPES="1", BNGE_PLANCACHE="off", BNGE_BLOCKCACHE="off")
    sys.path.insert(0, SERVER)
    stats = dict(programs=0, kept=0, highs_s=0.0)
    if answers:
        from grade3d import solve
        keep_answers(solve, answers, stats)
    import blockworker
    import geodesy
    import mapcells
    import threading
    from grade3d import region
    t0 = time.perf_counter()
    state = blockworker._State(cache, False, True, True, True, True, airports=False, sea=False)
    blockworker._s = state
    state.anchor(aid, *anchor)
    ev = geodesy.EnuFrame(*anchor)
    e, n, _ = ev.geodetic_to_enu(at[0], at[1], 0.0)
    box = (float(e) - AREA_M, float(n) - AREA_M, float(e) + AREA_M, float(n) + AREA_M)

    def dist(cell):
        pl = state.plan_store.planner_of_cell(cell)
        lo, hi = region.cell_box(pl, cell)
        x, y, _ = pl.frame.geodetic_to_enu(at[0], at[1], 0.0)
        cx, cy = (lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0
        return float((cx - float(x)) ** 2 + (cy - float(y)) ** 2), str(cell)
    cells = sorted(mapcells.cells_for_frame_box(ev, box), key=dist)
    failures, task_map, order_all = [], {}, []
    prepared_idx = 0
    site_pl, site_pt, best = None, None, None
    for cell in cells:
        planner = state.plan_store.planner_of_cell(cell)
        pe, pn, _ = planner.frame.geodetic_to_enu(at[0], at[1], 0.0)
        lo, hi = region.cell_box(planner, cell)
        dx = max(float(lo[0]) - pe, 0.0, pe - float(hi[0]))
        dy = max(float(lo[1]) - pn, 0.0, pn - float(hi[1]))
        d = dx * dx + dy * dy
        if best is None or d < best:
            best, site_pl, site_pt = d, planner, (pe, pn)

    def prepare_cell(cell):
        try:
            planner = state.plan_store.planner_of_cell(cell)
            prep = region.cell_prepare(planner, cell)
        except BaseException as ex:     # noqa: BLE001 (a cell or a Rust panic: named)
            if isinstance(ex, (KeyboardInterrupt, SystemExit)):
                raise
            msg = error_line(ex)
            if msg not in failures:
                failures.append(msg)
            return
        if prep is None:
            return
        reg = tuple(int(v) for v in planner.region)
        for bx, by in prep[2]:
            key = block_key(bx, by, reg)
            if key not in task_map:
                task_map[key] = (key, planner, bx, by)
                order_all.append(key)

    def prepare_next():
        nonlocal prepared_idx
        if prepared_idx >= len(cells):
            return False
        cell = cells[prepared_idx]
        prepared_idx += 1
        prepare_cell(cell)
        return True

    def prepare_all():
        while prepare_next():
            pass

    def prepare_until(keys):
        missing = [k for k in keys if k not in task_map]
        while missing and prepare_next():
            missing = [k for k in missing if k not in task_map]

    blocks, failed_by_key = [], {}

    def solve_group(keys, stop_group):
        """Solve keys side by side (up to region.WORKERS). True when none failed; with stop_group no more start after
        the first failure and the running daemon threads end with the process."""
        tasks = [task_map[k] for k in keys if k in task_map]
        if not tasks:
            return True
        lock = threading.Lock()
        flags = {"next": 0, "active": 0, "stop": False}
        done = threading.Event()
        group_failed = set()

        def worker():
            while True:
                with lock:
                    if flags["stop"] or flags["next"] >= len(tasks):
                        return
                    i = flags["next"]
                    flags["next"] += 1
                    flags["active"] += 1
                key, planner, bx, by = tasks[i]
                t = time.perf_counter()
                try:
                    region.block(planner, bx, by)
                    status = "ok"
                    err = None
                except BaseException as ex:     # noqa: BLE001 (a block with no answer or a Rust panic)
                    if isinstance(ex, (KeyboardInterrupt, SystemExit)):
                        raise
                    status, err = "failed", error_line(ex)
                secs = time.perf_counter() - t
                with lock:
                    flags["active"] -= 1
                    blocks.append({"block": key, "seconds": round(secs, 2), "status": status})
                    if status == "failed":
                        failed_by_key[key] = err
                        group_failed.add(key)
                        if stop_group and not flags["stop"]:
                            flags["stop"] = True
                            done.set()
                    if flags["active"] == 0 and (flags["next"] >= len(tasks) or flags["stop"]):
                        done.set()
                    print("SOLVE_BLOCK %s %s %.2f s" % (key, status, secs), flush=True)

        n = min(region.WORKERS, len(tasks))
        threads = [threading.Thread(target=worker, name="solve-block-%d" % j, daemon=True) for j in range(n)]
        for th in threads:
            th.start()
        done.wait()
        if not (stop_group and flags["stop"]):
            for th in threads:
                th.join()
        return not group_failed

    attempted = set()
    if not stop:
        prepare_all()
        solve_group(order_all, False)
    else:
        remembered = parse_block_keys(first)
        prepare_until(remembered)
        keys = [k for k in remembered if k in task_map]
        if keys:
            attempted.update(keys)
            solve_group(keys, True)
        if not failed_by_key:
            site_keys = []
            if site_pl is not None:
                reg = tuple(int(v) for v in site_pl.region)
                site_keys = [block_key(bx, by, reg) for bx, by in region.blocks_over(site_pt, site_pt)]
            prepare_until(site_keys)
            keys = [k for k in site_keys if k in task_map and k not in attempted]
            if keys:
                attempted.update(keys)
                solve_group(keys, True)
        if not failed_by_key:
            prepare_all()
            keys = [k for k in order_all if k not in attempted]
            if keys:
                attempted.update(keys)
                solve_group(keys, True)
    failed_keys = [k for k in order_all if k in failed_by_key]
    for k in failed_keys:
        msg = failed_by_key[k]
        if msg not in failures:
            failures.append(msg)
    if not failed_keys:
        failed_keys = parse_block_keys("\n".join(failures))
    result = json.dumps(dict(status="failed" if failures else "ok", failures=failures, cells=len(cells),
                              seconds=round(time.perf_counter() - t0, 1), programs=stats["programs"],
                              kept=stats["kept"], highs_s=round(stats["highs_s"], 1), blocks=blocks,
                              failed_blocks=failed_keys))
    if result_path:
        with open(result_path, "w", encoding="utf-8") as f:
            f.write(result + "\n")
    else:
        print("SOLVE_CHECK " + result, flush=True)


def run(js, cache, timeout, answers=None, log=print):
    if os.path.join(SERVER, "tests") not in sys.path:
        sys.path.insert(0, os.path.join(SERVER, "tests"))
    import tempfile
    import runguard
    out = {}
    for item in js:
        name, anchor, at, aid = item[:4]
        first = item[4] if len(item) > 4 else ()
        stop = bool(item[5]) if len(item) > 5 else False
        t0 = time.time()
        fd, result_path = tempfile.mkstemp(prefix="solve_check-", suffix=".json")
        os.close(fd)
        cmd = [sys.executable, os.path.abspath(__file__), "--one", name, "--anchor=%r,%r" % anchor,
               "--at=%r,%r" % at, "--aid", str(aid), "--cache", cache, "--result", result_path,
               "--answers", answers or "off"]
        if first:
            cmd += ["--first", "|".join(first)]
        if stop:
            cmd += ["--stop-first"]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=SERVER)
            try:
                with open(result_path, encoding="utf-8") as f:
                    r = json.load(f)
            except (OSError, ValueError):
                crash = runguard.crash_name(p.returncode)
                r = dict(status="error", failures=["crashed: %s" % crash] if crash else
                         [(p.stderr.strip().splitlines() or ["exit %d" % p.returncode])[-1]])
        except subprocess.TimeoutExpired:
            r = dict(status="timeout", failures=["no result in %.0f s" % timeout])
        finally:
            try:
                os.remove(result_path)
            except OSError:
                pass
        r.setdefault("seconds", round(time.time() - t0, 1))
        out[name] = r
        log("%-28s %-8s %5.0f s  %s/%s programs kept, HiGHS %s s  %s" % (
            name, r["status"], r["seconds"], r.get("kept", "-"), r.get("programs", "-"), r.get("highs_s", "-"),
            "; ".join(r.get("failures", []))[:200]))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--junctions", default=os.path.join(HERE, "junctions.json"))
    ap.add_argument("--only", help="comma list of junction names")
    ap.add_argument("--out", help="write the results here (json)")
    ap.add_argument("--against", help="a former run's --out: only a failure it did not have fails the check")
    ap.add_argument("--timeout", type=float, default=TIMEOUT_S, help="s per junction")
    ap.add_argument("--cache", default=os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth"))
    ap.add_argument("--answers", default=os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth-solve-check"),
                    help="the folder each program's answer is kept in (keep_answers); 'off': every program solved")
    ap.add_argument("--one", help=argparse.SUPPRESS)
    ap.add_argument("--anchor", help=argparse.SUPPRESS)
    ap.add_argument("--at", help=argparse.SUPPRESS)
    ap.add_argument("--aid", type=int, default=9, help=argparse.SUPPRESS)
    ap.add_argument("--first", default="", help=argparse.SUPPRESS)
    ap.add_argument("--stop-first", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--result", default="", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.one:
        pair = lambda s: tuple(float(v) for v in s.split(","))
        one(a.one, pair(a.anchor), pair(a.at), a.aid, a.cache,
            None if a.answers == "off" else a.answers, a.first, a.stop_first, a.result or None)
        return 0
    js = junctions(a.junctions, set(a.only.split(",")) if a.only else None)
    sys.path.insert(0, os.path.join(SERVER, "tests"))
    import heavylock
    import runguard
    runguard.guard()            # (a junction's process crashes silently, named below, and ends with this one, #568)
    with heavylock.held("solve_check: %d eval areas" % len(js)):
        got = run(js, a.cache, a.timeout, a.answers)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(got, f, indent=1, sort_keys=True)
    bad = sum(r["status"] != "ok" for r in got.values())
    if a.against:
        with open(a.against, encoding="utf-8") as f:
            fresh = new_failures(got, json.load(f))
        for name, keys in sorted(fresh.items()):
            print("NEW %s: %s" % (name, "; ".join(keys)))
        print("solve_check: %d areas, %d with a failure, %d with a new one" % (len(got), bad, len(fresh)))
        return 1 if fresh else 0
    print("solve_check: %d areas, %d with a failure" % (len(got), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
