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

The run takes the machine's heavy-run lock (server/tests/heavylock.py) for its whole length. --out writes
{junction: {"status": ok | failed | timeout | error, "failures": [message], "cells": n, "seconds": s}}; --against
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


def junctions(path, only=None):
    """[(name, anchor (lat, lon), at (lat, lon), aid)] of the eval's junction set, as earth_eval gives them to earth_view."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for j in (data if isinstance(data, list) else data["junctions"]):
        if only and j["name"] not in only:
            continue
        if not j.get("at"):
            continue            # (a point by xy: not in the eval's set of points)
        at = (float(j["at"][0]), float(j["at"][1]))
        anchor = tuple(j["anchor"]) if "anchor" in j else (round(at[0], 2), round(at[1], 2))
        out.append((j["name"], anchor, at, int(j.get("aid", 9))))
    return out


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


def one(name, anchor, at, aid, cache):
    """The child: solve every planning cell of the junction's area, print one JSON line of the result."""
    os.environ.update(BNE_SHAPES="1", BNGE_PLANCACHE="off", BNGE_BLOCKCACHE="off")
    sys.path.insert(0, SERVER)
    import blockworker
    import geodesy
    import mapcells
    from grade3d import region
    t0 = time.perf_counter()
    state = blockworker._State(cache, False, True, True, True, True, airports=False, sea=False)
    blockworker._s = state
    state.anchor(aid, *anchor)
    ev = geodesy.EnuFrame(*anchor)
    e, n, _ = ev.geodetic_to_enu(at[0], at[1], 0.0)
    box = (float(e) - AREA_M, float(n) - AREA_M, float(e) + AREA_M, float(n) + AREA_M)
    # (each cell as the build asks for it, nearest the point first as the build reaches out: its profiles
    # (region.cell_profiles), whose blocks are the ones its planned roads read too (grading._planned_roads: the blocks over
    # the cell and CELL_PAD_M round it). A block's answer depends on the order its neighbours were solved in: solved in
    # another order than the build's, Compiegne's block (2, -6) of region (519, 349) had an answer the eval's had not)
    def dist(cell):
        pl = state.plan_store.planner_of_cell(cell)
        lo, hi = region.cell_box(pl, cell)
        x, y, _ = pl.frame.geodetic_to_enu(at[0], at[1], 0.0)
        cx, cy = (lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0
        return float((cx - float(x)) ** 2 + (cy - float(y)) ** 2), str(cell)
    cells = sorted(mapcells.cells_for_frame_box(ev, box), key=dist)
    failures, seen = [], set()
    for cell in cells:
        try:
            planner = state.plan_store.planner_of_cell(cell)
            region.cell_profiles(planner, cell)
        except Exception as ex:     # noqa: BLE001 (each cell's failure is the check's result, named)
            msg = str(ex).splitlines()[0] if str(ex) else ""
            if msg not in seen:
                seen.add(msg)
                failures.append("%s: %s" % (type(ex).__name__, msg))
    print("SOLVE_CHECK " + json.dumps(dict(status="failed" if failures else "ok", failures=failures, cells=len(cells),
                                           seconds=round(time.perf_counter() - t0, 1))), flush=True)


def run(js, cache, timeout, log=print):
    out = {}
    for name, anchor, at, aid in js:
        t0 = time.time()
        cmd = [sys.executable, os.path.abspath(__file__), "--one", name, "--anchor", "%r,%r" % anchor,
               "--at", "%r,%r" % at, "--aid", str(aid), "--cache", cache]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=SERVER)
            line = [ln for ln in p.stdout.splitlines() if ln.startswith("SOLVE_CHECK ")]
            r = json.loads(line[-1][len("SOLVE_CHECK "):]) if line else dict(
                status="error", failures=[(p.stderr.strip().splitlines() or ["exit %d" % p.returncode])[-1]])
        except subprocess.TimeoutExpired:
            r = dict(status="timeout", failures=["no result in %.0f s" % timeout])
        r.setdefault("seconds", round(time.time() - t0, 1))
        out[name] = r
        log("%-28s %-8s %5.0f s  %s" % (name, r["status"], r["seconds"], "; ".join(r.get("failures", []))[:200]))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--junctions", default=os.path.join(HERE, "junctions.json"))
    ap.add_argument("--only", help="comma list of junction names")
    ap.add_argument("--out", help="write the results here (json)")
    ap.add_argument("--against", help="a former run's --out: only a failure it did not have fails the check")
    ap.add_argument("--timeout", type=float, default=TIMEOUT_S, help="s per junction")
    ap.add_argument("--cache", default=os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth"))
    ap.add_argument("--one", help=argparse.SUPPRESS)
    ap.add_argument("--anchor", help=argparse.SUPPRESS)
    ap.add_argument("--at", help=argparse.SUPPRESS)
    ap.add_argument("--aid", type=int, default=9, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.one:
        pair = lambda s: tuple(float(v) for v in s.split(","))
        one(a.one, pair(a.anchor), pair(a.at), a.aid, a.cache)
        return 0
    js = junctions(a.junctions, set(a.only.split(",")) if a.only else None)
    sys.path.insert(0, os.path.join(SERVER, "tests"))
    import heavylock
    with heavylock.held("solve_check: %d eval areas" % len(js)):
        got = run(js, a.cache, a.timeout)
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
