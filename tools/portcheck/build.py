#!/usr/bin/env python3
"""build.py: the corpus's road plans and cell facts, made again from the inputs alone (plancmp.py, factcmp.py).

    python3 tools/portcheck/build.py --cache CORPUS_CACHE --out OUT [--places a,b] [--server-dir TREE/server] [--online]

For every corpus place (corpus.json) its map cells within plan_half_m of the point are planned in a process set up
as the server's road processes are (blockworker.init: grading, measured widths, surfaces, sea, airports, gas
stations: the players' signature), and each cell's roads get their facts (level ranges, specs both hands, with and
without measured widths), as tools/bake_area.py makes them. Nothing kept is read: the revisit cache's items, decision
archives and baked packs are bypassed, so a tree's own code makes every plan and fact.

Written: OUT/plans/<place>/<z>_<x>_<y>.npz (the plan cache's own file, as the server's processes share it) and
index.json ({cell: {"complete": ...}}: a plan made short of an input is marked so); OUT/facts/<place>/<kind>_<z>_<x>_<y>
_<extra hash>.json ({kind, cell, extra, versions, data}). OUT/build-<place>.log: the run's warnings.

--online fills the corpus cache once. Offline builds use a temporary work copy in the output's staging directory.
See pcommon.py.

--stage-share off: the road stages each process's own, as players have them (earthd's startup gate turns them off
unless BNE_STAGE_SHARE / BNE_FIRST_FANOUT say "on"); default: as the environment says (plancache: on).

--fanout forward|reverse|parallel (offline, stage sharing off; tq510 sec. 4): the first block's fan-out
(earthd.Server.plan_first): each of the place's plan_cells planned as blockworker.plan_first plans it, in a FRESH
process of its own, all of them sharing one run plan folder (BNGE_PLAN_RUN); forward / reverse: one after another in
the corpus's order or reversed; parallel: all at once (at most --jobs). Then a fresh process plans the rest of the
place (Grader.prepare, the block's process: the fan-out's cells read from disk) and makes the facts, in the
schedule's order. The same OUT layout (plancmp / factcmp against a one-process --stage-share off build); index.json's
"fanout" holds each process's pid and times, the cells each stored and every plan or fact two processes made
differently ("conflicts": a nonzero exit).
"""
import argparse
import json
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcommon  # noqa: E402

PASSES = 2                  # (online: cells short of a download planned again in a second pass)


def _recording_store(orig_store, made):
    """PlanCache.store, each cell's file also noted in made (what it takes past persist is passed through)."""
    def store(self, key, plans, keeps, covers, opens, decks=None, persist=False, **kwargs):
        ok = orig_store(self, key, plans, keeps, covers, opens, decks, persist=persist, **kwargs)
        made[tuple(int(v) for v in key)] = (self._path(key), bool(persist))
        return ok
    return store


def _cell_name(key):
    return "_".join(str(int(v)) for v in key) if isinstance(key, (list, tuple)) else str(key).replace("/", "_")


def child(a):
    """One place, in a process of its own (the tree's modules, fresh in-memory caches). --fanout: one cell of it
    (--cell), or the place's last process (the rest of its plans, its facts, the merged outputs)."""
    sys.path.insert(0, a.server_dir)
    name, place = pcommon.places(a.places)[0]
    os.environ.update(pcommon.PINNED_ENV)
    if a.stage_share:
        os.environ["BNE_STAGE_SHARE"] = a.stage_share
    import npyguard         # (as earthd: numpy's AVX-512 kernels held back, before numpy is imported)
    npyguard.apply()
    os.environ["BNGE_PLAN_RUN"] = a.run or f"portcheck_{os.getpid()}_{int(time.time())}"
    import logging
    import numpy as np
    import blockworker as bw
    import earthd
    import geodesy
    import mapcells
    import plancache
    import revisit
    import roads
    earthd.raise_open_files()
    if a.stage_share == "off" and plancache.STAGE_ON:
        raise RuntimeError("BNE_STAGE_SHARE=off asked, the plan cache still shares road stages")
    out_plans = os.path.join(a.out, "plans", name)
    out_facts = os.path.join(a.out, "facts", name)
    fan = os.path.join(a.out, "fanout", name)
    if a.cell:          # (a fan-out cell's facts: merged by the place's last process)
        out_facts = os.path.join(fan, _cell_name(a.cell), "facts")
    import shutil
    for d in (out_plans, out_facts):         # (an earlier build's items into this folder: never mixed in)
        if a.cell and d == out_plans:
            continue
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)

    # (nothing kept is read: every plan and fact made by this tree's code)
    revisit.load = lambda *x, **k: None
    revisit.has = lambda *x, **k: False
    revisit.locate = lambda *x, **k: None
    revisit.store = lambda *x, **k: None
    roads._facts_load = lambda feats, kind, extra: None
    plancache.PlanCache._baked = lambda self, key: None
    plancache.PlanCache._decided = lambda self, key: None
    made = {}

    orig_store = plancache.PlanCache.store

    def facts(feats, kind, extra, data):
        cid = feats.__dict__.get("_bnge_cell")
        if cid is None:
            return
        cell = _cell_name(cid[0])
        h = pcommon.sha(repr(extra).encode())[:10]
        pcommon.write_json(os.path.join(out_facts, f"{kind}_{cell}_{h}.json"),
                           {"kind": kind, "cell": str(cid[0]), "extra": repr(extra), "versions": cid[2],
                            "data": data})
    plancache.PlanCache.store = _recording_store(orig_store, made)
    roads._facts_store = facts

    if a.online:            # (the server's main process downloads the airports table; the workers read the copy)
        import airports as airportsmod
        import netfetch
        try:
            airportsmod.Store(a.cache, netfetch.Fetcher(offline=False)).load()
        except Exception as ex:
            print(f"{name}: airports: {type(ex).__name__}: {ex}", flush=True)
    bw.init(a.cache, not a.online, True, True, True, True, None, logging.WARNING, True, True, 0, None, True)
    frame = geodesy.EnuFrame(place["lat"], place["lon"])
    h = float(place["plan_half_m"])
    la, lo, _ = frame.enu_to_geodetic(np.array([-h, h]), np.array([-h, h]), 0.0)
    keys = mapcells.cells_for_bbox(float(min(la)), float(min(lo)), float(max(la)), float(max(lo)))
    g, _ = bw._s.anchor(1, place["lat"], place["lon"])
    md = bw._s.md
    t0 = time.time()
    if a.cell:
        return _fan_cell(a, g, mapcells, made, fan, md, t0)
    road_features = {}
    for pass_ in range(PASSES if a.online else 1):
        for k in (keys[::-1] if a.fanout == "reverse" else keys):     # (the schedule's order: the block's process)
            w, s, e, n = k.bounds()
            LA, LO = np.meshgrid(np.linspace(s, n, 3), np.linspace(w, e, 3))
            try:
                g.prepare(LA.ravel(), LO.ravel())
                with revisit.scope() as inputs:
                    f = md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
                if f is None or not inputs.complete or getattr(f, "_bnge_fallback", None) is not None:
                    raise RuntimeError(f"missing or provisional road input for {k}")
                road_features[str(k)] = len(f)
                if len(f):
                    for i in range(len(f)):
                        roads.level_ranges(f, i)
                    for lh in (False, True):
                        roads.road_specs(f, None, bw._s.widths, lh)
                        roads.road_specs(f, None, None, lh)
            except Exception as ex:      # (a cell short of something: reported, the comparison shows it)
                if not a.online or pass_ == PASSES - 1:
                    raise RuntimeError(f"{name}: failed to build cell {k}") from ex
                print(f"{name}: cell {k}: {type(ex).__name__}: {ex}", flush=True)
    versions = json.loads(json.dumps(md.versions(), sort_keys=True))
    fanout = None
    if a.fanout:        # (each cell's process's stores and facts with this one's)
        records = [_made_record(made, "last", versions)] + [pcommon.read_json(os.path.join(fan, f))
                                                            for f in sorted(os.listdir(fan)) if f.endswith(".json")]
        fanout = merge_fanout(records, fan, out_plans, out_facts)
        fanout["schedule"] = a.fanout
        fanout["run"] = pcommon.read_json(os.path.join(os.path.dirname(fan), name + ".schedule.json"))
        fanout["versions_differ"] = sorted(r["who"] for r in records if r["versions"] != versions)
        fanout["conflicts"] += [f"versions: {w}" for w in fanout["versions_differ"]]
        index = fanout.pop("index")
    else:
        index = {}
        for key, (path, complete) in sorted(made.items()):
            cell = "_".join(map(str, key))
            shutil.copyfile(path, os.path.join(out_plans, cell + ".npz"))
            index[cell] = {"complete": complete and not os.path.exists(path + ".short")}
    manifest = {"place": name, "cells": [str(k) for k in keys], "plans": index, "road_features": road_features,
                "plans_format": plancache.plans_format(), "facts_format": roads.FACTS_FORMAT,
                "versions": versions, "seconds": round(time.time() - t0, 1),
                "stage_share": bool(plancache.STAGE_ON), **({"fanout": fanout} if fanout else {})}
    errors = pcommon.coverage_errors(manifest, place["plan_cells"])
    errors.extend(pcommon.missing_fact_cells(manifest["cells"], road_features, out_facts))
    if errors:
        raise RuntimeError(f"{name}: {errors[:5]}")
    pcommon.write_json(os.path.join(out_plans, "index.json"), manifest)
    print(f"{name}: {len(keys)} cells asked, {len(index)} cells planned "
          f"({sum(v['complete'] for v in index.values())} complete), {len(os.listdir(out_facts))} facts, "
          f"{time.time() - t0:.0f} s" + (f", fanout {a.fanout}: {len(fanout['conflicts'])} conflicts "
                                          f"{fanout['conflicts'][:5]}" if fanout else ""), flush=True)
    return 3 if fanout and fanout["conflicts"] else 0


def _made_record(made, who, versions):
    """What one process stored in the run's plan folder: {cell: [path, complete, sha256 of the file then]}."""
    got = {}
    for key, (path, complete) in sorted(made.items()):
        with open(path, "rb") as f:
            got["_".join(map(str, key))] = [path, bool(complete and not os.path.exists(path + ".short")),
                                            pcommon.sha(f.read())]
    return {"who": who, "pid": os.getpid(), "versions": versions, "made": got}


def _fan_cell(a, g, mapcells, made, fan, md, t0):
    """A fan-out cell planned as blockworker.plan_first plans it (none: planned or being planned already)."""
    import contextlib
    import xproc
    k = mapcells.CellKey(*(int(v) for v in a.cell.split("/")))
    skipped = bool(g.planned(k) or g.shared.has(k) or g.shared.busy(k))
    if not skipped:
        urgent = getattr(getattr(g, "dem", None), "urgent", None)
        with xproc.favoured(), (urgent() if urgent is not None else contextlib.nullcontext()):
            g.store.planner_of_cell(k)._cell_plans(k)
    rec = _made_record(made, a.cell, json.loads(json.dumps(md.versions(), sort_keys=True)))
    rec.update(cell=a.cell, skipped=skipped, start=t0, end=time.time())
    pcommon.write_json(os.path.join(fan, _cell_name(a.cell) + ".json"), rec)
    print(f"{a.places}: cell {a.cell}: {'skipped' if skipped else 'planned'}, stored {sorted(rec['made'])}, "
          f"{time.time() - t0:.1f} s", flush=True)


def merge_fanout(records, fan, out_plans, out_facts):
    """The fan-out's processes' plans (records: _made_record's) and facts (fan/<cell>/facts, beside the last process's
    in out_facts) as one build's outputs; a cell or fact made by two processes with other bytes is a conflict."""
    import shutil
    index, by, conflicts = {}, {}, []
    for r in records:
        for cell, (path, complete, digest) in sorted(r["made"].items()):
            if cell in by:
                if by[cell][1] != digest or index[cell]["complete"] != complete:
                    conflicts.append(f"plan {cell}: {by[cell][0]} and {r['who']} differ")
                index[cell]["complete"] &= complete
                continue
            by[cell] = (r["who"], digest)
            shutil.copyfile(path, os.path.join(out_plans, cell + ".npz"))
            index[cell] = {"complete": complete}
    with_facts = sorted(d for d in os.listdir(fan) if os.path.isdir(os.path.join(fan, d, "facts")))
    for d in with_facts:
        for f in sorted(os.listdir(os.path.join(fan, d, "facts"))):
            src, dst = os.path.join(fan, d, "facts", f), os.path.join(out_facts, f)
            if not os.path.exists(dst):
                shutil.copyfile(src, dst)
            elif pcommon.file_diff(src, dst):
                conflicts.append(f"fact {f}: {d} and another process differ")
    return {"index": index, "conflicts": conflicts,
            "stored_by": {r["who"]: sorted(r["made"]) for r in records},
            "processes": [{k: r.get(k) for k in ("who", "pid", "skipped", "start", "end")} for r in records]}


def run_schedule(cells, schedule, cmd_of, jobs, log, env=None):
    """Each of cells in a fresh process (cmd_of(cell)): forward and reverse one after another (cells as given: reverse
    is the caller's reversed list), parallel all at once (at most jobs). [{cell, pid, start, end, rc}] in start
    order."""
    out, running, todo = [], [], list(cells)
    width = max(1, int(jobs)) if schedule == "parallel" else 1
    while todo or running:
        while todo and len(running) < width:
            cell = todo.pop(0)
            p = subprocess.Popen(cmd_of(cell), stdout=log, stderr=subprocess.STDOUT, env=env)
            rec = {"cell": cell, "pid": p.pid, "start": time.time()}
            out.append(rec)
            running.append((p, rec))
        for p, rec in list(running):
            if p.poll() is not None:
                rec.update(end=time.time(), rc=p.returncode)
                running.remove((p, rec))
        if running:
            time.sleep(0.05)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", required=True, help="the corpus cache (a folder of its own)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--places", default="", help="comma-separated corpus places (default: all)")
    ap.add_argument("--server-dir", default=pcommon.SERVER, help="the tree whose server builds (default: this one)")
    ap.add_argument("--online", action="store_true", help="fill the corpus cache (downloads) instead of a work copy")
    ap.add_argument("--stage-share", choices=("on", "off"), help="BNE_STAGE_SHARE for the build (default: inherited)")
    ap.add_argument("--fanout", choices=("forward", "reverse", "parallel"),
                    help="each plan cell in a fresh process of its own, one run plan folder (offline; stages off)")
    ap.add_argument("--jobs", type=int, default=4, help="--fanout parallel: processes at once at most")
    ap.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--cell", help=argparse.SUPPRESS)
    ap.add_argument("--run", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.fanout:
        if a.online or a.stage_share == "on":
            ap.error("--fanout is offline, with the road stages each process's own (players' default)")
        a.stage_share = "off"
    a.cache, a.out = os.path.abspath(os.path.expanduser(a.cache)), os.path.abspath(os.path.expanduser(a.out))
    a.server_dir = os.path.abspath(a.server_dir)
    pcommon.check_cache(a.cache)
    if a.one:
        if not Path(a.out).name.startswith(".portcheck-build-"):
            ap.error("internal child requires its private staging directory")
        pcommon.check_cache(a.out)
        if a.online:
            pcommon.check_apart(a.cache, a.out)
        elif os.path.realpath(a.cache) != os.path.realpath(os.path.join(a.out, "work-cache")):
            ap.error("offline child needs the private work-cache under --out")
        return child(a)
    pcommon.check_apart(a.cache, a.out)
    pcommon.check_cache(a.out)
    pcommon.nice_self()
    os.makedirs(a.out, exist_ok=True)
    with pcommon.output_lock(a.out, writing=True), tempfile.TemporaryDirectory(prefix=".portcheck-build-", dir=a.out) as stage:
        return build(a, stage)


def build(a, stage):
    if a.online:
        os.makedirs(a.cache, exist_ok=True)
    selected = pcommon.places(a.places)
    for name, _ in selected:
        open(os.path.join(a.out, f"build-{name}.pending"), "w").close()
    work = a.cache if a.online else pcommon.work_copy(a.cache, os.path.join(stage, "work-cache"))
    failed = []
    try:
        for name, place in selected:
            cmd = [sys.executable, os.path.abspath(__file__), "--one", "--places", name, "--cache", work, "--out",
                   stage, "--server-dir", a.server_dir] + (["--online"] if a.online else []) \
                + (["--stage-share", a.stage_share] if a.stage_share else [])
            t0 = time.time()
            with open(os.path.join(a.out, f"build-{name}.log"), "w") as log:
                if a.fanout:        # (one run plan folder for the place's processes: the server's own run's)
                    cmd += ["--fanout", a.fanout, "--run", f"portcheck_fanout_{os.getpid()}_{int(time.time())}_{name}"]
                    cells = place["plan_cells"][::-1] if a.fanout == "reverse" else list(place["plan_cells"])
                    log.write(f"schedule {a.fanout}: {cells}\n")
                    log.flush()
                    os.makedirs(os.path.join(stage, "fanout", name))
                    done = run_schedule(cells, a.fanout, lambda c: cmd + ["--cell", c], a.jobs, log)
                    pcommon.write_json(os.path.join(stage, "fanout", name + ".schedule.json"), done)
                    bad = [d["cell"] for d in done if d["rc"]]
                    times = [(d["cell"], d["pid"], round(d["end"] - d["start"], 1)) for d in done]
                    log.write(f"schedule {a.fanout}: {times}, {time.time() - t0:.1f} s\n")
                    log.flush()
                r = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT) if not a.fanout or not bad else \
                    subprocess.CompletedProcess(cmd, 1)
            with open(os.path.join(a.out, f"build-{name}.log")) as log:
                last = [ln for ln in log.read().splitlines() if ln.startswith(name + ":")]
            print((last[-1] if last else f"{name}: no result (exit {r.returncode}, see build-{name}.log)")
                  + (f" [{a.fanout}: {time.time() - t0:.0f} s wall]" if a.fanout else ""), flush=True)
            if r.returncode not in ((0, 3) if a.fanout else (0,)):
                failed.append(name)
            else:
                if r.returncode:        # (made, with conflicts between the processes: published to compare)
                    failed.append(name)
                pcommon.publish_place(stage, a.out, name, ("plans", "facts"))
                os.remove(os.path.join(a.out, f"build-{name}.pending"))
    finally:
        if not a.online:
            import shutil
            shutil.rmtree(work, ignore_errors=True)
        else:       # (the fill's own plans run: derived, not part of the frozen inputs)
            pcommon.prune_derived(a.cache)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main() or 0)
