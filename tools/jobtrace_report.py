#!/usr/bin/env python3
"""Read back tq384 stage 0's job trace (BNGE_JOBTRACE=<dir>, server/jobtrace.py) and reconcile it.

    python3 tools/jobtrace_report.py DIR [--run RUN] [--json OUT] [--top N]

Every jt-*.jsonl file under DIR (each one process's; never appended across runs) is grouped by its run id. Per run:

  - slot timelines: each slot pool's (pool, slot) dispatch -> finish intervals in the parent, and the worker "job" record
    that ran each one (same pool, kind and key, its interval inside the dispatch's). Reconciliation failures: a
    dispatch with no job, a slot pool's job with no dispatch, a slot dispatched again before its finish, a finish with
    no dispatch. Dispatches still open at the trace's end are counted apart (the run was cut, not a failure);
  - per slot: busy s (dispatch to finish), job s, and the slot-seconds parked in waits inside its jobs: "parked"
    (claims and plan waits: w_*, lidar_join), "net" (net_*), and the jobs' own CPU;
  - claims: each wait on a lock by outcome (mine = took the claim: the holder; came = another process's result; local
    = built without it), the holder of each waited lock joined from its "mine" record and its "plan" record by cell;
  - per run totals: jobs by kind, plans (whole / short and why), road geotiles, invalidations by cause, requests per
    host, dropped / capped records;
  - lidar cells by outcome (kept, cip, disk, cdn, raw, came, ...) and why the CDN's product or a kept cell was or was
    not taken (cdn / kept / disk reasons), the cells still being read past a lidar join ("late"), the product blocks'
    downloads by outcome (lzblock: fetched, unavailable, refused_*);
  - the server process's memory census (mem): records, first / last / peak RSS and anonymous MB, peak plan-store
    cells, the last live-block count and the trace's own dropped records.

Exit status: 0 when every slot pool's timeline reconciles, 1 when one does not, 2 when there is nothing to read.
"""
import argparse
import collections
import glob
import json
import os
import sys

TOL_US = 500_000            # us a worker's job may start before its dispatch's record / end after its finish's
PARKED = ("w_", "lidar_join")
HOUSEKEEPING = frozenset({"getpid"})    # (a slot's own jobs, no dispatch: SlotPool._run's restart probe os.getpid)


def load(d):
    """{run: [records]} of the jt-*.jsonl files under d, each run's in time order, and the count of unreadable lines."""
    runs, bad = collections.defaultdict(list), 0
    for p in sorted(glob.glob(os.path.join(d, "jt-*.jsonl"))):
        if not os.path.isfile(p) or os.path.islink(p):
            continue
        with open(p, encoding="utf-8", errors="replace") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                    runs[str(r["run"])].append(r)
                except (ValueError, KeyError, TypeError):
                    bad += 1
    for recs in runs.values():
        recs.sort(key=lambda r: (r.get("t", 0), r.get("pid", 0), r.get("seq", 0)))
    return dict(runs), bad


def _start(r):
    """A frame record's start (us): its end less its wall."""
    return r["t"] - int(float(r.get("wall") or 0.0) * 1e6)


def _waits(r):
    """(parked, net, other) seconds of a frame record's waits."""
    parked = net = other = 0.0
    for k, v in (r.get("waits") or {}).items():
        try:
            s = float(v[0])
        except (TypeError, ValueError, IndexError):
            continue
        if k.startswith(PARKED):
            parked += s
        elif k.startswith("net_"):
            net += s
        else:
            other += s
    return parked, net, other


def slots(recs):
    """The slot pools' timelines: (per-slot rows, failures, open dispatches)."""
    open_, intervals, fails = {}, [], []
    for r in recs:
        ev = r.get("ev")
        if ev not in ("dispatch", "finish"):
            continue
        k = (r["pid"], r.get("pool"), r.get("slot"))
        if ev == "dispatch":
            if k in open_:
                fails.append(("dispatched again before its finish", k, open_[k]["t"]))
            open_[k] = r
        else:
            d = open_.pop(k, None)
            if d is None:
                fails.append(("finish without a dispatch", k, r["t"]))
                continue
            intervals.append({"parent": k[0], "pool": k[1], "slot": k[2], "kind": d.get("kind"), "key": d.get("key"),
                              "t0": d["t"], "t1": r["t"], "outcome": r.get("outcome")})
    slot_pools = {iv["pool"] for iv in intervals} | {k[1] for k in open_}
    jobs = [r for r in recs if r.get("ev") == "job" and r.get("pool") in slot_pools
            and r.get("kind") not in HOUSEKEEPING]
    by = collections.defaultdict(list)
    for j in jobs:
        by[(j.get("pool"), j.get("kind"), j.get("key"))].append(j)
    used = set()
    for iv in sorted(intervals, key=lambda iv: iv["t0"]):
        best = None
        for j in by.get((iv["pool"], iv["kind"], iv["key"]), ()):
            if id(j) in used:
                continue
            s = _start(j)
            if s >= iv["t0"] - TOL_US and j["t"] <= iv["t1"] + TOL_US:
                if best is None or abs(s - iv["t0"]) < abs(_start(best) - iv["t0"]):
                    best = j
        if best is None:
            # (a job cancelled before it started in its process has no job record: only an ok finish is a failure)
            if iv["outcome"] == "ok":
                fails.append(("dispatch without a job", (iv["parent"], iv["pool"], iv["slot"]), iv["t0"]))
            continue
        used.add(id(best))
        iv["job"] = best
    for j in jobs:
        if id(j) not in used:
            fails.append(("job without a dispatch", (j["pid"], j.get("pool"), None), j["t"]))
    rows = {}
    for iv in intervals:
        k = (iv["parent"], iv["pool"], iv["slot"])
        row = rows.setdefault(k, {"parent": k[0], "pool": k[1], "slot": k[2], "n": 0, "busy_s": 0.0, "job_s": 0.0,
                                  "parked_s": 0.0, "net_s": 0.0, "other_wait_s": 0.0, "cpu_s": 0.0, "workers": set()})
        row["n"] += 1
        row["busy_s"] += (iv["t1"] - iv["t0"]) / 1e6
        j = iv.get("job")
        if j is not None:
            row["workers"].add(j["pid"])
            row["job_s"] += float(j.get("wall") or 0.0)
            row["cpu_s"] += float(j.get("cpu") or 0.0)
            p, n, o = _waits(j)
            row["parked_s"] += p
            row["net_s"] += n
            row["other_wait_s"] += o
    out = []
    for k in sorted(rows, key=lambda k: (str(k[1]), k[2] if k[2] is not None else -1, k[0])):
        row = rows[k]
        row["workers"] = sorted(row["workers"])
        out.append({a: (round(b, 3) if isinstance(b, float) else b) for a, b in row.items()})
    return out, fails, [{"parent": k[0], "pool": k[1], "slot": k[2], "kind": d.get("kind"), "key": d.get("key"),
                         "t": d["t"]} for k, d in sorted(open_.items(), key=lambda kv: kv[1]["t"])]


def claims(recs, top=20):
    """The waits on locks by outcome, and the longest ones with their holder (its "mine" record of the same lock
    before the wait ended; its "plan" record of that cell)."""
    waits = [r for r in recs if r.get("ev") == "wait" and r.get("lock")]
    mine = collections.defaultdict(list)
    for w in waits:
        if w.get("outcome") == "mine":
            mine[w["lock"]].append(w)
    plans = collections.defaultdict(list)
    for p in recs:
        if p.get("ev") == "plan":
            plans[(p["pid"], p.get("cell"))].append(p)
    by = collections.defaultdict(lambda: {"n": 0, "s": 0.0})
    for w in waits:
        b = by[(w.get("kind"), w.get("outcome"))]
        b["n"] += 1
        b["s"] += float(w.get("s") or 0.0)
    longest = []
    for w in sorted((w for w in waits if w.get("outcome") != "mine"), key=lambda w: -float(w.get("s") or 0.0))[:top]:
        end = w["t"]
        hold = [m for m in mine.get(w["lock"], ()) if m["t"] <= end and m["pid"] != w["pid"]]
        h = hold[-1] if hold else None
        cell = w["lock"].split(".")[0]
        plan = None
        if h is not None:
            ps = [p for p in plans.get((h["pid"], cell), ()) if p["t"] >= h["t"]]
            plan = ps[0] if ps else None
        longest.append({"waiter": w["pid"], "lock": w["lock"], "kind": w.get("kind"), "outcome": w.get("outcome"),
                        "s": w.get("s"), "holder": h["pid"] if h else None,
                        "holder_plan": None if plan is None else {
                            "wall": plan.get("wall"), "cpu": plan.get("cpu"), "whole": plan.get("whole"),
                            "short": plan.get("short"), "thread": plan.get("thread"), "waits": plan.get("waits")}})
    # (each plan claim taken should be planned by its holder: a claim with no plan record was answered otherwise)
    unplanned = sum(1 for lk, ms in mine.items() for m in ms if m.get("cls") == "plan"
                    and not any(p["t"] >= m["t"] for p in plans.get((m["pid"], lk.split(".")[0]), ())))
    return ({f"{k[0]}/{k[1]}": {"n": v["n"], "s": round(v["s"], 3)} for k, v in sorted(by.items(), key=str)},
            longest, unplanned)


def totals(recs, slot_rows):
    procs = {}
    jobs = collections.defaultdict(lambda: {"n": 0, "wall": 0.0, "cpu": 0.0, "parked": 0.0, "fail": 0})
    plans = {"n": 0, "whole": 0, "short": collections.Counter(), "wall": 0.0, "cpu": 0.0}
    hosts = collections.defaultdict(lambda: {"n": 0, "s": 0.0, "bytes": 0, "fail": 0})
    geo = {"n": 0, "short": 0, "none": 0, "queue_s": 0.0, "wall_s": 0.0, "stale": 0, "swap": 0, "late": 0}
    inval = collections.Counter()
    lost = collections.Counter()
    lidar = {k: collections.Counter() for k in ("outcome", "cdn", "kept", "disk")}
    late = collections.Counter()
    blocks = collections.Counter()
    mem = []
    for r in recs:
        ev, pid = r.get("ev"), r.get("pid")
        p = procs.setdefault(pid, {"pool": None, "argv0": None, "root": None})
        if ev == "open":
            p["argv0"], p["root"] = r.get("argv0"), r.get("root")
        elif ev == "proc":
            p["pool"] = r.get("pool")
        elif ev == "job":
            j = jobs[f"{r.get('pool')}/{r.get('kind')}"]
            j["n"] += 1
            j["wall"] += float(r.get("wall") or 0.0)
            j["cpu"] += float(r.get("cpu") or 0.0)
            j["parked"] += _waits(r)[0]
            j["fail"] += r.get("outcome") not in ("ok", "none")
        elif ev == "plan":
            plans["n"] += 1
            plans["whole"] += bool(r.get("whole"))
            plans["wall"] += float(r.get("wall") or 0.0)
            plans["cpu"] += float(r.get("cpu") or 0.0)
            if not r.get("whole"):
                plans["short"][str(r.get("short") or "?")[:60]] += 1
        elif ev == "net":
            h = hosts[r.get("host") or "?"]
            h["n"] += 1
            h["s"] += float(r.get("s") or 0.0)
            h["bytes"] += int(r.get("bytes") or 0)
            h["fail"] += not r.get("ok")
        elif ev == "roadgeo":
            geo["n"] += 1
            geo["short"] += bool(r.get("short"))
            geo["none"] += not r.get("got")
            geo["queue_s"] += float(r.get("queue") or 0.0)
            geo["wall_s"] += float(r.get("wall") or 0.0)
            for k in ("stale", "swap", "late"):
                geo[k] += bool(r.get(k))
        elif ev == "invalidate":
            inval[str(r.get("cause"))] += int(r.get("n") or 0)
        elif ev in ("dropped", "cap"):
            lost[f"{ev}:{pid}"] += int(r.get("n") or 1)
        elif ev == "lidar":
            for k, c in lidar.items():
                if r.get(k) is not None:
                    c[str(r.get(k))] += 1
        elif ev == "wait" and r.get("kind") == "lidar_join":
            for c in r.get("late_cells") or ():
                late[str(c)] += 1
        elif ev == "lzblock":
            blocks[f"{r.get('what')}:{r.get('outcome')}"] += 1
        elif ev == "mem":
            mem.append(r)
    ts = [r["t"] for r in recs if "t" in r]
    plans["short"] = dict(plans["short"].most_common(10))
    rnd = lambda d: {k: (round(v, 3) if isinstance(v, float) else v) for k, v in d.items()}     # noqa: E731
    return {
        "span_s": round((max(ts) - min(ts)) / 1e6, 3) if ts else 0.0,
        "processes": len(procs),
        "slot_busy_s": round(sum(r["busy_s"] for r in slot_rows), 3),
        "slot_parked_s": round(sum(r["parked_s"] for r in slot_rows), 3),
        "slot_net_s": round(sum(r["net_s"] for r in slot_rows), 3),
        "jobs": {k: rnd(v) for k, v in sorted(jobs.items())},
        "plans": rnd(plans),
        "roadgeo": rnd(geo),
        "invalidate": dict(inval),
        "hosts": {k: rnd(v) for k, v in sorted(hosts.items(), key=lambda kv: -kv[1]["s"])},
        "lost": dict(lost),
        "lidar": {k: dict(c.most_common()) for k, c in lidar.items()},
        "lidar_late": {"joins_cells": sum(late.values()), "cells": len(late), "top": dict(late.most_common(10))},
        "lzblock": dict(sorted(blocks.items())),
        "mem": _mem(mem),
    }


def _mem(recs):
    """The memory census's summary (the server process's "mem" records, in time order)."""
    recs = sorted(recs, key=lambda r: r.get("t", 0))
    if not recs:
        return {"n": 0}
    peak = lambda k: max((float(r[k]) for r in recs if isinstance(r.get(k), (int, float))), default=None)  # noqa: E731
    return {"n": len(recs), "rss_first": recs[0].get("rss_mb"), "rss_last": recs[-1].get("rss_mb"),
            "rss_peak": peak("rss_mb"), "anon_peak": peak("anon_mb"), "plan_cells_peak": peak("plan_cells"),
            "py_blocks_last": recs[-1].get("py_blocks"), "server_mb_peak": peak("server_mb"),
            "trace_dropped": recs[-1].get("trace_dropped")}


def analyse(recs, top=20):
    rows, fails, open_ = slots(recs)
    by_kind, longest, unplanned = claims(recs, top)
    return {"slots": rows, "failures": [{"what": f[0], "slot": list(f[1]), "t": f[2]} for f in fails],
            "open_at_end": open_, "reconciled": not fails, "waits": by_kind, "longest_waits": longest,
            "plan_claims_unplanned": unplanned, "totals": totals(recs, rows)}


def _print(run, a, out=sys.stdout):
    t = a["totals"]
    w = out.write
    w(f"run {run}: {t['processes']} processes, {t['span_s']:.1f} s; slot timelines "
      f"{'reconcile' if a['reconciled'] else 'DO NOT reconcile'} ({len(a['failures'])} failures, "
      f"{len(a['open_at_end'])} open at the end)\n")
    w(f"  slots: busy {t['slot_busy_s']:.1f} slot-s, parked in plan / claim waits {t['slot_parked_s']:.1f}, "
      f"in requests {t['slot_net_s']:.1f}\n")
    for r in a["slots"]:
        w(f"    {r['pool']}[{r['slot']}] parent {r['parent']} workers {r['workers']}: {r['n']} jobs, busy "
          f"{r['busy_s']:.1f} s, job {r['job_s']:.1f} s, cpu {r['cpu_s']:.1f} s, parked {r['parked_s']:.1f} s, "
          f"net {r['net_s']:.1f} s\n")
    for f in a["failures"][:20]:
        w(f"    FAIL {f['what']}: {f['slot']} at {f['t']}\n")
    for k, v in t["jobs"].items():
        w(f"  job {k}: {v['n']}, wall {v['wall']:.1f} s, cpu {v['cpu']:.1f} s, parked {v['parked']:.1f} s, "
          f"failed {v['fail']}\n")
    p = t["plans"]
    w(f"  plans: {p['n']} ({p['whole']} whole), wall {p['wall']:.1f} s, cpu {p['cpu']:.1f} s; short: {p['short']}\n")
    w(f"  plan claims taken but not planned by their holder: {a['plan_claims_unplanned']}\n")
    for k, v in a["waits"].items():
        w(f"  wait {k}: {v['n']}, {v['s']:.1f} s\n")
    for lw in a["longest_waits"][:10]:
        hp = lw["holder_plan"] or {}
        w(f"    {lw['s']} s pid {lw['waiter']} on {lw['lock']} ({lw['outcome']}); holder {lw['holder']}"
          f"{'' if not hp else ' plan wall %s cpu %s waits %s' % (hp.get('wall'), hp.get('cpu'), hp.get('waits'))}\n")
    g = t["roadgeo"]
    w(f"  road geotiles: {g['n']} ({g['short']} short, {g['none']} none, {g['stale']} stale, {g['swap']} in a swap, "
      f"{g['late']} late), queue {g['queue_s']:.1f} s, wall {g['wall_s']:.1f} s; invalidated {t['invalidate']}\n")
    for h, v in list(t["hosts"].items())[:15]:
        w(f"  host {h}: {v['n']} requests, {v['s']:.1f} s, {v['bytes'] / 1e6:.1f} MB, {v['fail']} failed\n")
    li = t["lidar"]
    if li["outcome"]:
        w(f"  lidar cells: {li['outcome']}; cdn {li['cdn']}; kept {li['kept']}; disk {li['disk']}\n")
    if t["lidar_late"]["cells"]:
        w(f"  lidar late: {t['lidar_late']['cells']} cells ({t['lidar_late']['joins_cells']} join-cells), "
          f"most: {t['lidar_late']['top']}\n")
    if t["lzblock"]:
        w(f"  product blocks: {t['lzblock']}\n")
    m = t["mem"]
    if m["n"]:
        w(f"  memory census: {m['n']} records, RSS {m['rss_first']} -> {m['rss_last']} MB (peak {m['rss_peak']}, anon "
          f"peak {m['anon_peak']}), plan cells peak {m['plan_cells_peak']}, live blocks {m['py_blocks_last']}, server "
          f"peak {m['server_mb_peak']} MB, trace dropped {m['trace_dropped']}\n")
    if t["lost"]:
        w(f"  records lost: {t['lost']}\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("dir")
    ap.add_argument("--run", help="only this run id")
    ap.add_argument("--json", help="write the analysis here (JSON)")
    ap.add_argument("--top", type=int, default=20, help="longest waits listed")
    a = ap.parse_args(argv)
    runs, bad = load(a.dir)
    if a.run:
        runs = {k: v for k, v in runs.items() if k == a.run}
    if not runs:
        print(f"no trace records under {a.dir}", file=sys.stderr)
        return 2
    res = {run: analyse(recs, a.top) for run, recs in sorted(runs.items())}
    for run, an in res.items():
        _print(run, an)
    if bad:
        print(f"{bad} unreadable lines skipped")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"runs": res, "unreadable": bad}, f, indent=1, default=str)
    return 0 if all(an["reconciled"] for an in res.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
