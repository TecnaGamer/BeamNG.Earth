#!/usr/bin/env python3
"""Read back tq384 stage 0's job trace (BNGE_JOBTRACE=<dir>, server/jobtrace.py) and reconcile it.

    python3 tools/jobtrace_report.py DIR [--run RUN] [--json OUT] [--top N]

Every jt-*.jsonl file under DIR (each one process's; never appended across runs) is grouped by its run id. Per run:

  - slot timelines: each slot pool's (pool, slot) dispatch -> finish intervals in the parent, and the worker "job" record
    that ran each one (same pool, kind and key, its interval inside the dispatch's; with the finish line's pids, in
    one of the slot's worker processes, and an ok finish's job ended before it; ok finishes placed first). A slot is one process at a time
    and a worker process serves one slot for life, so the match is by slot first: intervals with one candidate job
    fix their worker's slot, then every other interval takes a candidate of its own slot's workers or an unplaced one
    (never another slot's worker); "ambiguous" counts the matches that still had several to choose from.
    Reconciliation failures: a dispatch with no job, a slot pool's job with no dispatch (dispatches still open at the
    trace's end take part: a job of one is not a failure), a slot dispatched again before its finish, a finish with
    no dispatch, a worker in two slots, and a run with no slot dispatch at all. Dispatches still open at the end are
    counted apart (the run was cut, not a failure);
  - per slot: busy s (dispatch to finish), job s, the jobs' own CPU, and the slot-seconds parked: "parked" = the
    seconds of the job in which some thread of its worker process was in a wait (claims and plan waits: w_*,
    lidar_join; the union of those waits' intervals from every thread of the job's process, clipped to the job: an
    upper bound, as a sub-thread's wait may not hold the job up; marked INCOMPLETE when a job thread's own waits
    exceed it or a process lost records: wait records are then missing), "parked_thread" = the job thread's own frame waits
    (a lower bound: plans run on planner threads, so a job thread's frame rarely sees them; nested waits in one frame
    can overlap); "net" / "net_thread" the same for requests (net_*). Per run, "worker waits outside jobs": the
    union of the worker processes' waits outside their jobs (a background check: should be small);
  - claims: each wait on a lock by outcome (mine = took the claim: the holder; came = another process's result; local
    = built without it), the holder of each waited lock joined from its "mine" record and its "plan" record by cell;
  - per run totals: jobs by kind, plans (whole / short and why), road geotiles, invalidations by cause, requests per
    host, dropped / capped records;
  - lidar cells by outcome (kept, cip, disk, cdn, raw, came, ...) and why the CDN's product or a kept cell was or was
    not taken (cdn / kept / disk reasons), the cells still being read past a lidar join ("late"), the product blocks'
    downloads by outcome (lzblock: fetched, unavailable, refused_*);
  - the server process's memory census (mem): records, first / last / peak RSS and anonymous MB, peak plan-store
    cells, the last live-block count and the trace's own dropped records;
  - (tq457, a trace with its records only) short plans: the cells planned short, the reads of short plans
    (plan_read, by src), the stand-in layers by why (standin), the memory sheds and those during a plan (shed), and
    the first short plan's fault sites; (tq449) the plan threads' sampled sleep in no recorded wait by top frame and
    kernel wait (wchan), and by call site, and the pool threads' CPU by name prefix (helpers);
  - (tq449, a trace with its records only) roadz's IGN WFS requests (roadz_wfs): requests, attempts, retries, errors,
    failed requests and cells fallen back, the slowest attempt and request, the timeouts used, and the same per plan;
  - (tq449 fix 1, a trace with its records only) netfetch's errors (netfault): retried attempts, logical failures,
    errors made with no transport request since the last (fix 2: not attempted, a breaker's refusal of a retry), faults
    charged (and of them on retried attempts), by host; the plan threads' sampled sleep whose interval saw a
    recorded wait or plan window begin or end, as "transition" (charged to no frame).

Exit status: 0 when every slot pool's timeline reconciles, 1 when one does not, 2 when there is nothing to read.
"""
import argparse
import collections
import glob
import json
import os
import sys

TOL_US = 500_000            # us a worker's job may start before its dispatch's record / end after its finish's
PARKED_SLACK_S = 0.002      # s a job thread's frame waits may exceed the recorded waits' union by (rounding)
FACT_TOL_US = 5_000         # the same with the slot's worker pids known (one clock, one machine: rounding only)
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


def _union(segs):
    """Seconds covered by the (a, b) us segments."""
    tot, cur = 0, None
    for a, b in sorted(segs):
        if cur is None or a > cur[1]:
            if cur is not None:
                tot += cur[1] - cur[0]
            cur = [a, b]
        elif b > cur[1]:
            cur[1] = b
    if cur is not None:
        tot += cur[1] - cur[0]
    return tot / 1e6


def _merged(segs):
    out = []
    for a, b in sorted(segs):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _proc_waits(recs):
    """{pid: {"parked": [(a, b)], "net": [(a, b)]}}: every thread's wait intervals in us (a wait record's end is its t,
    less its "ago": the lidar join's record is made after its decisions)."""
    out = collections.defaultdict(lambda: {"parked": [], "net": []})
    for r in recs:
        ev = r.get("ev")
        if ev == "wait" and str(r.get("kind") or "").startswith(PARKED):
            what = "parked"
        elif ev == "net":
            what = "net"
        else:
            continue
        try:
            b = r["t"] - int(float(r.get("ago") or 0.0) * 1e6)
            out[r["pid"]][what].append((b - int(float(r.get("s") or 0.0) * 1e6), b))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _fits(iv, j):
    """Can job record j be dispatch interval iv's? With the slot's worker pids known (the finish line's pids): j ran in
    one of them, started after the dispatch and, when the dispatch finished ok, ended before its finish (the worker's
    record is made before its result goes back), within FACT_TOL_US; a failed or left dispatch's job may run on past
    its finish. Without them (an open dispatch, an older trace): the same pool, kind and key within TOL_US."""
    if iv["outcome"] == "ok" and j.get("outcome") not in (None, "ok", "none"):
        return False    # (an ok finish is the job's own return, pools.SlotPool._run: a job that raised is not its own)
    if iv["pids"]:
        if j.get("pid") not in iv["pids"] or _start(j) < iv["t0"] - FACT_TOL_US:
            return False
        return iv["outcome"] != "ok" or j["t"] <= iv["t1"] + FACT_TOL_US
    return _start(j) >= iv["t0"] - TOL_US and j["t"] <= iv["t1"] + TOL_US


def _nearest(iv, sk, slot_of):
    """The order of an interval's candidates: its own slot's workers first; then, for an ok finish, the job that ended
    nearest before it (the worker's record is made just before its result goes back: a same-worker earlier job of the
    same key, a failed dispatch's, ended sooner); else the one that started nearest its dispatch."""
    if iv["outcome"] == "ok":
        return lambda j: (slot_of.get(j["pid"]) != sk, abs(iv["t1"] - j["t"]))
    return lambda j: (slot_of.get(j["pid"]) != sk, abs(_start(j) - iv["t0"]))


def _within(segs, a, b):
    return _union([(max(x, a), min(y, b)) for x, y in segs if y > a and x < b])


def slots(recs, extra=None):
    """The slot pools' timelines: (per-slot rows, failures, open dispatches); extra (a dict) gets "ambiguous" and
    "outside_jobs_s"."""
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
                              "t0": d["t"], "t1": r["t"], "outcome": r.get("outcome"),
                              "pids": {int(p) for p in r.get("pids") or () if isinstance(p, int)}})
    if not intervals and not open_:
        fails.append(("no slot dispatches recorded", (None, None, None), recs[0]["t"] if recs else 0))
    opened = [{"parent": k[0], "pool": k[1], "slot": k[2], "kind": d.get("kind"), "key": d.get("key"), "t0": d["t"],
               "t1": float("inf"), "outcome": None, "open": True, "pids": set()} for k, d in open_.items()]
    slot_pools = {iv["pool"] for iv in intervals} | {k[1] for k in open_}
    jobs = [r for r in recs if r.get("ev") == "job" and r.get("pool") in slot_pools
            and r.get("kind") not in HOUSEKEEPING]
    by = collections.defaultdict(list)
    for j in jobs:
        by[(j.get("pool"), j.get("kind"), j.get("key"))].append(j)
    every = sorted(intervals + opened, key=lambda iv: iv["t0"])
    for iv in every:
        iv["cands"] = [j for j in by.get((iv["pool"], iv["kind"], iv["key"]), ()) if _fits(iv, j)]
    used, slot_of, ambiguous = set(), {}, 0

    def place(iv, j):
        sk = (iv["parent"], iv["pool"], iv["slot"])
        was = slot_of.setdefault(j["pid"], sk)
        if was != sk:
            fails.append(("worker in two slots", sk, j["t"]))
        used.add(id(j))
        iv["job"] = j
    # (first: the intervals with one candidate fix their worker's slot, the finished-ok ones before the others: a
    # failed dispatch that left no job record never takes the record of its ok retry; Codex r384 r2 P2)
    for iv in sorted(every, key=lambda iv: iv["outcome"] != "ok"):
        if len(iv["cands"]) == 1 and id(iv["cands"][0]) not in used:
            place(iv, iv["cands"][0])
    for iv in sorted(every, key=lambda iv: iv["outcome"] != "ok"):
        if "job" in iv:
            continue
        sk = (iv["parent"], iv["pool"], iv["slot"])
        cs = [j for j in iv["cands"] if id(j) not in used and slot_of.get(j["pid"], sk) == sk]
        if not cs:
            # (a job cancelled before it started in its process has no job record: only an ok finish is a failure)
            if iv["outcome"] == "ok":
                fails.append(("dispatch without a job", sk, iv["t0"]))
            continue
        if len(cs) > 1:
            ambiguous += 1
        cs.sort(key=_nearest(iv, sk, slot_of))
        place(iv, cs[0])
    # (a job that another interval, left without one, could also be: which of the two it was is a guess (a lost
    # record: a failed dispatch and its ok retry on one worker, the retry's own record gone), so counted ambiguous;
    # Codex r384 r3 P2)
    jobless = collections.Counter(id(c) for o in every if "job" not in o for c in o["cands"])
    ambiguous += sum(1 for iv in every if "job" in iv and jobless[id(iv["job"])])
    for j in jobs:
        if id(j) not in used:
            fails.append(("job without a dispatch", (j["pid"], j.get("pool"), None), j["t"]))
    pw = _proc_waits(recs)
    lossy = {r.get("pid") for r in recs if r.get("ev") in ("dropped", "cap")}     # (processes that lost records)
    rows = {}
    for iv in intervals:
        k = (iv["parent"], iv["pool"], iv["slot"])
        row = rows.setdefault(k, {"parent": k[0], "pool": k[1], "slot": k[2], "n": 0, "busy_s": 0.0, "job_s": 0.0,
                                  "parked_s": 0.0, "parked_thread_s": 0.0, "net_s": 0.0, "net_thread_s": 0.0,
                                  "other_wait_s": 0.0, "cpu_s": 0.0, "workers": set(), "waits_short": 0,
                                  "lossy": False})
        row["n"] += 1
        row["busy_s"] += (iv["t1"] - iv["t0"]) / 1e6
        j = iv.get("job")
        if j is not None:
            row["workers"].add(j["pid"])
            row["job_s"] += float(j.get("wall") or 0.0)
            row["cpu_s"] += float(j.get("cpu") or 0.0)
            p, n, o = _waits(j)
            row["parked_thread_s"] += p
            row["net_thread_s"] += n
            row["other_wait_s"] += o
            w = pw.get(j["pid"])
            u = _within(w["parked"], _start(j), j["t"]) if w is not None else 0.0
            if w is not None:
                row["parked_s"] += u
                row["net_s"] += _within(w["net"], _start(j), j["t"])
            # (the job thread's own waits are sequential, so the union of every recorded wait covers them: when it
            # does not, wait records are missing and the union is no upper bound; Codex r384 r2 P2)
            if p > u + PARKED_SLACK_S + 1e-4 * len(j.get("waits") or ()):
                row["waits_short"] += 1
        # (a process of the interval that lost records, matched or not: the cap may have taken its job record itself;
        # Codex r384 r3 P2)
        row["lossy"] = (row["lossy"] or iv["parent"] in lossy or bool(iv["pids"] & lossy)
                        or (j is not None and j["pid"] in lossy))
    if extra is not None:
        extra["ambiguous"] = ambiguous
        # (and no lossy process among the slot pools' parents and workers at all: an unmatched job's, an open
        # dispatch's; Codex r384 r3 P2)
        involved = ({iv["parent"] for iv in every} | {p for iv in every for p in iv["pids"]}
                    | {j["pid"] for j in jobs})
        extra["parked_complete"] = (all(r["waits_short"] == 0 and not r["lossy"] for r in rows.values())
                                    and not (involved & lossy))
        outside = 0.0
        for pid in {iv["job"]["pid"] for iv in every if "job" in iv}:
            cover = _merged([(_start(iv["job"]), iv["job"]["t"]) for iv in every
                             if "job" in iv and iv["job"]["pid"] == pid])
            segs = _merged(pw[pid]["parked"]) if pid in pw else []
            outside += _union(segs) - sum(_within(segs, a, b) for a, b in cover)
        extra["outside_jobs_s"] = round(outside, 3)
    out = []
    for k in sorted(rows, key=lambda k: (str(k[1]), k[2] if k[2] is not None else -1, k[0])):
        row = rows[k]
        row["workers"] = sorted(row["workers"])
        row["parked_complete"] = not row["waits_short"] and not row["lossy"]
        out.append({a: (round(b, 3) if isinstance(b, float) else b) for a, b in row.items()})
    return out, fails, [{"parent": iv["parent"], "pool": iv["pool"], "slot": iv["slot"], "kind": iv["kind"],
                         "key": iv["key"], "t": iv["t0"], "job": iv["job"]["pid"] if "job" in iv else None}
                        for iv in sorted(opened, key=lambda iv: iv["t0"])]


def claims(recs, top=20):
    """The waits on locks by outcome, and the longest ones with their holder (its "mine" record of the same lock
    before the wait ended; its "plan" record of that cell)."""
    waits = [r for r in recs if r.get("ev") == "wait" and r.get("lock")]
    mine = collections.defaultdict(list)
    for w in waits:     # (by the lock's folder id too, when recorded: two folders' same-named locks apart)
        if w.get("outcome") == "mine":
            mine[(w.get("ld"), w["lock"])].append(w)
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
        hold = [m for m in mine.get((w.get("ld"), w["lock"]), ()) if m["t"] <= end and m["pid"] != w["pid"]]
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
                    and not any(p["t"] >= m["t"] for p in plans.get((m["pid"], lk[1].split(".")[0]), ())))
    return ({f"{k[0]}/{k[1]}": {"n": v["n"], "s": round(v["s"], 3)} for k, v in sorted(by.items(), key=str)},
            longest, unplanned)


def totals(recs, slot_rows):
    procs = {}
    jobs = collections.defaultdict(lambda: {"n": 0, "wall": 0.0, "cpu": 0.0, "parked": 0.0, "fail": 0})
    plans = {"n": 0, "whole": 0, "short": collections.Counter(), "wall": 0.0, "cpu": 0.0}
    hosts = collections.defaultdict(lambda: {"n": 0, "s": 0.0, "bytes": 0, "fail": 0, "unsent": 0})
    geo = {"n": 0, "short": 0, "none": 0, "queue_s": 0.0, "wall_s": 0.0, "stale": 0, "swap": 0, "late": 0,
           "short_parts": collections.Counter()}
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
            # (tq511: Offline = a disk-only worker's refusal, Deferred = dropped, not queued: no request went out)
            unsent = not r.get("ok") and r.get("status") in ("Offline", "Deferred")
            h["unsent"] += unsent
            h["fail"] += not r.get("ok") and not unsent
        elif ev == "roadgeo":
            geo["n"] += 1
            geo["short"] += bool(r.get("short"))
            if r.get("short"):
                geo["short_parts"][str(r.get("short_parts") or "?")] += 1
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
    geo["short_parts"] = dict(geo["short_parts"].most_common())
    rnd = lambda d: {k: (round(v, 3) if isinstance(v, float) else v) for k, v in d.items()}     # noqa: E731
    return {
        "span_s": round((max(ts) - min(ts)) / 1e6, 3) if ts else 0.0,
        "processes": len(procs),
        "slot_busy_s": round(sum(r["busy_s"] for r in slot_rows), 3),
        "slot_parked_s": round(sum(r["parked_s"] for r in slot_rows), 3),
        "slot_parked_thread_s": round(sum(r["parked_thread_s"] for r in slot_rows), 3),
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


ADMIT_SENTENCE = "no positive seen; coverage not established"
ADMIT_POSITIVES = ("stored_short", "kept_spans", "reused_spans")


def _admit(recs):
    """tq411 narrow M (server/admit.py): the positives only (a name absent when none was seen: never a zero, never a
    coverage claim), and the admit_seq gaps per process (records missing; no coverage guarantee either way)."""
    pos, seqs = collections.Counter(), collections.defaultdict(list)
    for r in recs:
        if r.get("ev") in ADMIT_POSITIVES:
            pos[r["ev"]] += 1
        if isinstance(r.get("admit_seq"), int):     # (admit.py's events only carry it)
            seqs[r.get("pid")].append(r["admit_seq"])
    lost = 0
    for v in seqs.values():
        v.sort()
        lost += sum(b - a - 1 for a, b in zip(v, v[1:]) if b - a > 1)
    return {"positives": dict(pos), "lost": lost}


def analyse(recs, top=20):
    extra = {}
    rows, fails, open_ = slots(recs, extra)
    by_kind, longest, unplanned = claims(recs, top)
    return {"slots": rows, "failures": [{"what": f[0], "slot": list(f[1]), "t": f[2]} for f in fails],
            "open_at_end": open_, "reconciled": not fails, "ambiguous": extra.get("ambiguous", 0),
            "parked_complete": extra.get("parked_complete", True),
            "worker_waits_outside_jobs_s": extra.get("outside_jobs_s", 0.0), "waits": by_kind,
            "longest_waits": longest, "plan_claims_unplanned": unplanned, "totals": totals(recs, rows),
            "admit": _admit(recs), **_cpu(recs), **_short(recs), **_mapstats(recs), **_wfs(recs), **_netfaults(recs)}


def _short(recs):
    """tq457 (absent when the run has none of its records: plan_read, standin, shed, a plan record's sites): {"short":
    short plans (cells, records), reads (n, by src, cells), stand-ins (n, by why), sheds (n, during a plan), the first
    short plan's cell and sites}."""
    reads = [r for r in recs if r.get("ev") == "plan_read"]
    stand = [r for r in recs if r.get("ev") == "standin"]
    sheds = [r for r in recs if r.get("ev") == "shed"]
    plans = [r for r in recs if r.get("ev") == "plan"]
    picnic = [r for r in recs if r.get("ev") == "picnic_pending"]      # (tq532: road tiles not kept for them)
    if not (reads or stand or sheds or picnic or any("sites" in r for r in plans)):
        return {}
    short = [r for r in plans if not r.get("whole")]
    first = min(short, key=lambda r: (r.get("t", 0), r.get("pid", 0), r.get("seq", 0))) if short else None
    fs = None if first is None else {"cell": first.get("cell"), "pid": first.get("pid"), "short": first.get("short"),
                                     "sites": first.get("sites")}
    if fs is not None and first.get("sites_rest"):
        fs["sites_rest"] = first.get("sites_rest")     # (the faults at its sites past the record's top 8)
    return {"short": {
        "plans_short": len(short), "cells_short": len({str(r.get("cell")) for r in short}),
        "reads": len(reads), "reads_by_src": dict(collections.Counter(str(r.get("src")) for r in reads).most_common()),
        "reads_cells": len({str(r.get("cell")) for r in reads}),
        "reads_jobs": len({str(r.get("job")) for r in reads if r.get("job") is not None}),
        "standins": len(stand),
        "standins_by_why": dict(collections.Counter(str(r.get("why")) for r in stand).most_common()),
        "standins_by_layer": dict(collections.Counter(str(r.get("layer")) for r in stand).most_common()),
        "sheds": len(sheds), "sheds_during_plan": sum(1 for r in sheds if r.get("during_plan")),
        "sheds_plan_cells": sorted({str(c) for r in sheds for c in (r.get("during_plan") or ())})[:20],
        "picnic_pending": len(picnic), "picnic_pending_cells": sum(int(r.get("n") or 0) for r in picnic),
        "first_short": fs}}


def _mapstats(recs):
    """tq473 (absent when the trace has no "mapstats" record): {"mapstats": {pid: the process's last record's counts:
    layer loads, memory hits, coalesced, stand-in hits, load_s, decode_s, decodes and distinct cells by layer kind,
    the roads layer cache's loads, the sheds so far}}, from each process's last record (by time, then seq)."""
    last = {}
    for r in recs:
        if r.get("ev") == "mapstats":
            k = r.get("pid")
            if k not in last or (r.get("t", 0), r.get("seq", 0)) >= (last[k].get("t", 0), last[k].get("seq", 0)):
                last[k] = r
    if not last:
        return {}
    out = {}
    for pid, r in sorted(last.items(), key=lambda kv: str(kv[0])):
        md = r.get("md") or {}
        out[str(pid)] = {"why": r.get("why"), "loads": md.get("loads", 0), "memory_hits": md.get("memory_hits", 0),
                         "coalesced": md.get("coalesced", 0), "stand_in_hits": md.get("stand_in_hits", 0),
                         "load_s": md.get("load_s", 0.0), "decode_s": md.get("decode_s", 0.0),
                         "decodes": r.get("dec") or {}, "cells": r.get("cells") or {},
                         "capped": sorted(r.get("capped") or {}), "rlc": r.get("rlc") or {},
                         "cip": r.get("cip") or {}, "sheds": r.get("shed", 0)}
    return {"mapstats": out}


def _wfs(recs, top=10):
    """tq449 (absent when the run has no "roadz_wfs" record): roadz's IGN WFS requests (BD TOPO pages): {"roadz_wfs":
    requests, cells, attempts, retries, errors, failed requests, cells fallen back, seconds, the slowest attempt and
    request, timeouts used, and the same by plan (its plan window's cell, else "job <key>", "prefetch" or "-"), the
    most seconds first}."""
    rs = [r for r in recs if r.get("ev") == "roadz_wfs"]
    if not rs:
        return {}

    def num(v):
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0

    def who(r):
        if r.get("plan"):
            return str(r["plan"])
        if r.get("job") is not None:
            return f"job {r['job']}"
        return "prefetch" if r.get("pf") else "-"
    per = collections.defaultdict(lambda: {"requests": 0, "attempts": 0, "errors": 0, "failed": 0, "s": 0.0})
    slow_try = slow_req = None
    for r in rs:
        p = per[who(r)]
        p["requests"] += 1
        p["attempts"] += int(num(r.get("attempts")))
        p["errors"] += int(num(r.get("errors")))
        p["failed"] += r.get("status") == "failed"
        p["s"] += num(r.get("s"))
        if slow_req is None or num(r.get("s")) > slow_req["s"]:
            slow_req = {"s": round(num(r.get("s")), 3), "cell": r.get("cell"), "page": r.get("page"),
                        "attempts": r.get("attempts"), "status": r.get("status"), "err": r.get("err")}
        for t in r.get("tries") or ():
            try:
                if slow_try is None or float(t[0]) > slow_try["s"]:
                    slow_try = {"s": round(float(t[0]), 3), "status": t[1], "cell": r.get("cell"),
                                "page": r.get("page")}
            except (IndexError, TypeError, ValueError):
                continue
    plans = [{"plan": k, **v, "s": round(v["s"], 3)}
             for k, v in sorted(per.items(), key=lambda kv: (-kv[1]["s"], kv[0]))]
    return {"roadz_wfs": {
        "requests": len(rs), "cells": len({str(r.get("cell")) for r in rs}),
        "attempts": sum(int(num(r.get("attempts"))) for r in rs),
        "retries": sum(int(num(r.get("retries"))) for r in rs),
        "errors": sum(int(num(r.get("errors"))) for r in rs),
        "failed": sum(1 for r in rs if r.get("status") == "failed"),
        "fallback_cells": len({str(r.get("cell")) for r in rs if r.get("cell_status") == "fallback"}),
        "s": round(sum(num(r.get("s")) for r in rs), 3), "slowest_attempt": slow_try, "slowest_request": slow_req,
        "timeouts": sorted({json.dumps(r.get("timeout")) for r in rs if r.get("timeout") is not None}),
        "plans": plans[:top], "plans_n": len(plans)}}


def _netfaults(recs):
    """tq449 fix 1 (absent when the run has no "netfault" record): netfetch's errors (netfetch.FetchError made):
    {"netfaults": attempts (retried attempts' errors: stage attempt, a later transport request followed), logical
    (requests' final failures and errors made outside a request), not_attempted (fix 2: errors made with no transport
    request since the request's last error, as a breaker's refusal of the retry: never counted as retried), charged (a
    revisit.fault said for it: to this thread's build scopes or the process's), charged_attempts (of those, on retried
    attempts: per-attempt faults counted against builds), by host the same}."""
    rs = [r for r in recs if r.get("ev") == "netfault"]
    if not rs:
        return {}
    per = collections.defaultdict(lambda: {"attempts": 0, "logical": 0, "not_attempted": 0, "charged": 0,
                                           "charged_attempts": 0})
    for r in rs:
        for k in ("~all", str(r.get("host"))):
            p = per[k]
            stage = r.get("stage")
            att = stage == "attempt"
            p["attempts" if att else "not_attempted" if stage == "not_attempted" else "logical"] += 1
            if r.get("charged") is not None:
                p["charged"] += 1
                p["charged_attempts"] += att
    tot = per.pop("~all")
    return {"netfaults": {**tot, "by_host": dict(sorted(per.items(), key=lambda kv: (-kv[1]["charged"],
                                                                                    -kv[1]["logical"], kv[0])))}}


HELPER = ("f_", "e_", "l_")       # (tq441: a plan window's helper-future / in-flight event / key-lock waits)
SLEEP_FRAC = 0.5                  # a sampled plan thread with cpu + rq under this share of the interval was asleep


def _cpu(recs, top=10):
    """tq441 (absent from the analysis when the run has no "cpu" records and no plan record with rq / pcpu: an older
    trace reads as before): {"cpu": {"procs": {pid: the samples' summary}, "plans": the plan windows' wall split into
    cpu, rq (runnable, no CPU), recorded waits (net_, parked w_ + lidar_join, helper f_ / e_ / l_, other) and the rest
    (unattributed), the longest first, with asleep_s: the samples' seconds of that thread asleep in no recorded
    wait}}."""
    samples = [r for r in recs if r.get("ev") == "cpu"]
    plans = [r for r in recs if r.get("ev") == "plan" and ("rq" in r or "pcpu" in r)]
    if not samples and not plans:
        return {}
    procs = {}
    for r in samples:
        p = procs.setdefault(str(r.get("pid")), {"n": 0, "dt": 0.0, "pcpu": 0.0, "pcpu_peak": 0.0, "threads_peak": 0,
                                                 "waiting_peak": 0, "run_peak": None, "plans_more": 0})
        dt, pc = float(r.get("dt") or 0.0), float(r.get("pcpu") or 0.0)
        p["n"] += 1
        p["dt"] += dt
        p["pcpu"] += pc
        if dt > 0:
            p["pcpu_peak"] = max(p["pcpu_peak"], pc / dt)
        p["threads_peak"] = max(p["threads_peak"], int(r.get("threads") or 0))
        p["waiting_peak"] = max(p["waiting_peak"], sum((r.get("waiting") or {}).values()))
        if isinstance(r.get("run"), int):
            p["run_peak"] = max(p["run_peak"] or 0, r["run"])
        p["plans_more"] = max(p["plans_more"], int(r.get("plans_more") or 0))
    for p in procs.values():
        p["cores_mean"] = round(p["pcpu"] / p["dt"], 3) if p["dt"] > 0 else None
        p["pcpu_peak"] = round(p["pcpu_peak"], 3)
        del p["pcpu"], p["dt"]
    by_thread = collections.defaultdict(list)       # (pid, ntid) -> [(t, dt, cpu, rq, wait)]
    where = collections.defaultdict(lambda: [0.0, 0])   # (tq449) (top, wchan) -> [asleep s, samples]
    at = collections.defaultdict(lambda: [0.0, 0])      # (tq449) call site -> [asleep s, samples]
    helpers = collections.Counter()                     # (tq449) pool prefix -> CPU s
    pool = collections.defaultdict(lambda: [0.0, 0])    # (tq469) (prefix, frame, wchan) -> [s, thread samples]
    pool_other = 0
    trans = [0.0, 0]        # (tq449 fix 1) asleep samples whose interval saw a recorded wait or plan window begin / end
    for r in samples:
        dt = float(r.get("dt") or 0.0)
        for e in r.get("plans") or ():
            # (tq449 fix 1: a 10th field, steady: 1 when the thread was in the same state, no recorded wait and the
            # same plan window, at the last sample and this one; an older entry has none: read as steady)
            steady = not (len(e) > 9 and not e[9])
            try:
                by_thread[(r.get("pid"), e[0])].append((r["t"], dt, e[2], e[3], e[4], steady))
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            # (tq449: a sample in no recorded wait with where it was: top, at, wchan; an older entry has 6 fields)
            if len(e) > 8 and e[4] is None and e[2] is not None and e[3] is not None and e[2] + e[3] < SLEEP_FRAC * dt:
                s = max(0.0, dt - e[2] - e[3])
                if not steady:      # (its rest not charged to the frame seen at its end: a transition)
                    trans[0] += s
                    trans[1] += 1
                    continue
                for d, k in ((where, (str(e[6]), str(e[8]))), (at, str(e[7]))):
                    d[k][0] += s
                    d[k][1] += 1
        for k, v in (r.get("helpers") or {}).items():
            try:
                helpers[str(k)] += float(v)
            except (TypeError, ValueError):
                continue
        for e in r.get("pool") or ():       # (tq469: [prefix, file.py:func, wchan, n]: n threads there, dt s each)
            try:
                k, n = (str(e[0]), str(e[1]), str(e[2])), int(e[3])
            except (IndexError, TypeError, ValueError):
                continue
            pool[k][0] += n * dt
            pool[k][1] += n
        try:
            pool_other += int(r.get("pool_other") or 0)
        except (TypeError, ValueError):
            pass
    rows, tot = [], collections.Counter()
    hk = collections.defaultdict(lambda: [0.0, 0])     # (tq449) helper wait kind -> [s, n] over the plan windows
    for r in plans:
        wall, cpu = float(r.get("wall") or 0.0), float(r.get("cpu") or 0.0)
        rq = float(r.get("rq") or 0.0)
        g = collections.Counter()
        for k, v in (r.get("waits") or {}).items():
            try:
                s = float(v[0])
            except (TypeError, ValueError, IndexError):
                continue
            g["parked" if k.startswith(PARKED) else "net" if k.startswith("net_") else
              "helper" if k.startswith(HELPER) else "other"] += s
            if k.startswith(HELPER):
                hk[k][0] += s
                try:
                    hk[k][1] += int(v[1])
                except (TypeError, ValueError, IndexError):
                    pass
        a0, a1 = _start(r), r["t"]
        asleep = 0.0                # (each such sample's interval clipped to the window: s)
        for t, dt, c, q, wk, steady in by_thread.get((r.get("pid"), r.get("ntid")), ()):
            if wk is None and steady and c is not None and q is not None and c + q < SLEEP_FRAC * dt:
                asleep += max(0.0, min(t, a1) - max(t - dt * 1e6, a0)) / 1e6
        row = {"cell": r.get("cell"), "pid": r.get("pid"), "thread": r.get("thread"), "wall": wall, "cpu": cpu,
               "rq": rq if "rq" in r else None, "net": g["net"], "parked": g["parked"], "helper": g["helper"],
               "other": g["other"], "unattributed": wall - cpu - rq - sum(g.values()), "asleep_s": asleep,
               "cores": float(r["pcpu"]) / wall if "pcpu" in r and wall > 0 else None}
        for k in ("wall", "cpu", "rq", "net", "parked", "helper", "other", "unattributed", "asleep_s"):
            tot[k] += row[k] or 0.0
        rows.append({k: (round(v, 3) if isinstance(v, float) else v) for k, v in row.items()})
    rows.sort(key=lambda x: -x["wall"])
    out = {"procs": dict(sorted(procs.items())), "plans_n": len(rows),
           "plans_sum": {k: round(v, 3) for k, v in sorted(tot.items())}, "plans": rows[:top]}
    # (the helper seconds by kind, the most first; only in a trace with f_mtarchive waits, tq449's: an older trace's
    # analysis and printout stay as they were, its f_dem / l_cell waits included)
    if "f_mtarchive" in hk:
        out["helper_kinds"] = {k: {"s": round(v[0], 3), "n": v[1]}
                               for k, v in sorted(hk.items(), key=lambda kv: (-kv[1][0], kv[0]))}
    # (tq449: only in a trace whose samples have them: an older trace's analysis and printout stay as they were)
    if where or trans[1]:
        out["unrecorded_sleep_transition"] = {"s": round(trans[0], 3), "n": trans[1]}
    if where:
        out["unrecorded_sleep"] = [{"top": k[0], "wchan": k[1], "s": round(v[0], 3), "n": v[1]}
                                   for k, v in sorted(where.items(), key=lambda kv: (-kv[1][0], kv[0]))[:top * 2]]
        out["unrecorded_sleep_at"] = [{"at": k, "s": round(v[0], 3), "n": v[1]}
                                      for k, v in sorted(at.items(), key=lambda kv: (-kv[1][0], kv[0]))[:top * 2]]
    if pool or pool_other:                  # (tq469: only in a trace whose samples have them)
        out["pool_threads"] = [{"prefix": k[0], "frame": k[1], "wchan": k[2], "s": round(v[0], 3), "n": v[1]}
                               for k, v in sorted(pool.items(), key=lambda kv: (-kv[1][0], kv[0]))[:top * 4]]
        out["pool_threads_n"] = len(pool)
        out["pool_threads_other"] = pool_other
    if helpers:
        out["helper_cpu"] = {k: round(v, 3) for k, v in sorted(helpers.items(), key=lambda kv: (-kv[1], kv[0]))}
    return {"cpu": out}


def _print_cpu(c, w):
    for pid, p in c["procs"].items():
        w(f"  cpu samples pid {pid}: {p['n']}, cores mean {p['cores_mean']} peak {p['pcpu_peak']}, threads peak "
          f"{p['threads_peak']}, in a recorded wait peak {p['waiting_peak']}, machine runnable peak {p['run_peak']}"
          f"{', plan threads past the cap %d' % p['plans_more'] if p['plans_more'] else ''}\n")
    if c["plans_n"]:
        s = c["plans_sum"]
        w(f"  plan windows with cpu attribution: {c['plans_n']}, wall {s.get('wall', 0):.1f} s = cpu "
          f"{s.get('cpu', 0):.1f} + run queue {s.get('rq', 0):.1f} + net {s.get('net', 0):.1f} + parked "
          f"{s.get('parked', 0):.1f} + helper {s.get('helper', 0):.1f} + other {s.get('other', 0):.1f} + unattributed "
          f"{s.get('unattributed', 0):.1f} (sampled asleep in no recorded wait {s.get('asleep_s', 0):.1f})\n")
        if "f_mtarchive" in (c.get("helper_kinds") or {}):     # (a pre-tq449 trace: no line, as before)
            w("  helper waits in plan windows by kind: "
              + ", ".join(f"{k} {v['s']:.1f} s ({v['n']})" for k, v in c["helper_kinds"].items()) + "\n")
        for r in c["plans"]:
            w(f"    {r['cell']} pid {r['pid']} {r['thread']}: wall {r['wall']} cpu {r['cpu']} rq {r['rq']} net "
              f"{r['net']} parked {r['parked']} helper {r['helper']} other {r['other']} unattributed "
              f"{r['unattributed']} asleep {r['asleep_s']} cores {r['cores']}\n")
    if c.get("unrecorded_sleep"):
        w("  plan threads asleep in no recorded wait (sampled), by top frame and kernel wait:\n")
        for r in c["unrecorded_sleep"]:
            w(f"    {r['s']:.1f} s ({r['n']}) {r['top']} wchan {r['wchan']}\n")
        w("  the same by call site (innermost server frame): "
          + ", ".join(f"{r['at']} {r['s']:.1f} s ({r['n']})" for r in c["unrecorded_sleep_at"]) + "\n")
    tr = c.get("unrecorded_sleep_transition")
    if tr and tr["n"]:
        w(f"  transition (a recorded wait or plan window began or ended in the sample's interval: no frame charged): "
          f"{tr['s']:.1f} s ({tr['n']})\n")
    if c.get("pool_threads") or c.get("pool_threads_other"):
        w("  pool threads: seconds by (prefix, frame, wchan) (sampled):\n")
        for r in c.get("pool_threads") or ():
            w(f"    {r['s']:.1f} s ({r['n']}) {r['prefix']} {r['frame']} wchan {r['wchan']}\n")
        more = c.get("pool_threads_n", 0) - len(c.get("pool_threads") or ())
        if more > 0 or c.get("pool_threads_other"):
            w(f"    (+{max(0, more)} more rows; {c.get('pool_threads_other', 0)} thread samples past the record cap)\n")
    if c.get("helper_cpu"):
        w("  pool threads' cpu by name prefix: " + ", ".join(f"{k} {v:.1f} s" for k, v in c["helper_cpu"].items())
          + "\n")


def _print(run, a, out=sys.stdout):
    t = a["totals"]
    w = out.write
    w(f"run {run}: {t['processes']} processes, {t['span_s']:.1f} s; slot timelines "
      f"{'reconcile' if a['reconciled'] else 'DO NOT reconcile'} ({len(a['failures'])} failures, "
      f"{len(a['open_at_end'])} open at the end, {a['ambiguous']} ambiguous matches)\n")
    inc = "" if a["parked_complete"] else (" INCOMPLETE: wait records missing (a job thread's own waits exceed the "
                                           "union, or its process lost records), not an upper bound")
    w(f"  slots: busy {t['slot_busy_s']:.1f} slot-s; parked in plan / claim waits (any thread of the job's process, "
      f"union) {t['slot_parked_s']:.1f}{inc}, (job thread) {t['slot_parked_thread_s']:.1f}; in requests (union) "
      f"{t['slot_net_s']:.1f}; worker waits outside any job {a['worker_waits_outside_jobs_s']:.1f}\n")
    for r in a["slots"]:
        w(f"    {r['pool']}[{r['slot']}] parent {r['parent']} workers {r['workers']}: {r['n']} jobs, busy "
          f"{r['busy_s']:.1f} s, job {r['job_s']:.1f} s, cpu {r['cpu_s']:.1f} s, parked {r['parked_s']:.1f} s"
          f"{'' if r['parked_complete'] else ' INCOMPLETE'} "
          f"(job thread {r['parked_thread_s']:.1f}), net {r['net_s']:.1f} s (job thread {r['net_thread_s']:.1f})\n")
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
        r3 = lambda v: round(float(v), 3) if isinstance(v, (int, float)) else v     # noqa: E731
        w(f"    {lw['s']} s pid {lw['waiter']} on {lw['lock']} ({lw['outcome']}); holder {lw['holder']}"
          f"{'' if not hp else ' plan wall %s cpu %s waits %s' % (r3(hp.get('wall')), r3(hp.get('cpu')), hp.get('waits'))}\n")
    g = t["roadgeo"]
    w(f"  road geotiles: {g['n']} ({g['short']} short, {g['none']} none, {g['stale']} stale, {g['swap']} in a swap, "
      f"{g['late']} late), queue {g['queue_s']:.1f} s, wall {g['wall_s']:.1f} s; invalidated {t['invalidate']}\n")
    if g["n"]:
        w("    (digests dc / ds / de and their files' h compare builds within one session only)\n")
    if g["short_parts"]:
        w(f"    short geotiles by part (e exact, c content, s skin): {g['short_parts']}\n")
    for h, v in list(t["hosts"].items())[:15]:
        w(f"  host {h}: {v['n']} requests, {v['s']:.1f} s, {v['bytes'] / 1e6:.1f} MB, {v['fail']} failed"
          + (f", {v['unsent']} not sent (Offline/Deferred)" if v["unsent"] else "") + "\n")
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
    ad = a.get("admit") or {}
    pos = ad.get("positives") or {}
    if pos.get("stored_short"):
        w(f"  admission (tq411): stored_short {pos['stored_short']} (confirmed: spans made with a stand-in's "
          f"rows selected, published in a cell's facts)\n")
    else:
        w(f"  admission (tq411): {ADMIT_SENTENCE}\n")
    seen = [f"{k} {pos[k]}" for k in ADMIT_POSITIVES[1:] if pos.get(k)]
    if seen:
        w(f"    seen: {', '.join(seen)}\n")
    if ad.get("lost"):
        w(f"    admission events lost: {ad['lost']} (admit_seq gaps)\n")
    if a.get("cpu"):
        _print_cpu(a["cpu"], w)
    sh = a.get("short")
    if sh:
        w(f"  short plans: {sh['plans_short']} ({sh['cells_short']} cells); reads of short plans {sh['reads']} "
          f"({sh['reads_cells']} cells, {sh['reads_jobs']} jobs) by src {sh['reads_by_src']}; stand-ins "
          f"{sh['standins']} by why {sh['standins_by_why']} by layer {sh['standins_by_layer']}; sheds {sh['sheds']}, "
          f"during a plan {sh['sheds_during_plan']} {sh['sheds_plan_cells']}; picnic pending tiles "
          f"{sh['picnic_pending']} ({sh['picnic_pending_cells']} cells)\n")
        fs = sh["first_short"]
        if fs is not None:
            w(f"    first short plan: {fs['cell']} pid {fs['pid']} ({fs['short']}), sites {fs['sites']}"
              + (f" and {fs['sites_rest']} more faults at other sites" if fs.get("sites_rest") else "") + "\n")
    for pid, m in (a.get("mapstats") or {}).items():
        w(f"  map layers pid {pid}: loads {m['loads']} / memory hits {m['memory_hits']} / coalesced {m['coalesced']} / "
          f"stand-ins {m['stand_in_hits']}, load {m['load_s']:.1f} s decode {m['decode_s']:.1f} s, decodes "
          f"{sum(m['decodes'].values())} (roads {m['decodes'].get('roads', 0)}), distinct cells (per layer kind, summed) "
          f"{sum(m['cells'].values())} (roads {m['cells'].get('roads', 0)}"
          f"{', capped ' + ','.join(m['capped']) if m['capped'] else ''}), roads cache loads "
          f"{(m['rlc'] or {}).get('loads', 0)}, sheds {m['sheds']}\n")
    wf = a.get("roadz_wfs")
    if wf:
        st, sr = wf["slowest_attempt"], wf["slowest_request"]
        w(f"  roadz WFS: {wf['requests']} requests ({wf['cells']} cells), {wf['attempts']} attempts, "
          f"{wf['retries']} retries, {wf['errors']} errors, {wf['failed']} failed ({wf['fallback_cells']} cells "
          f"fell back), {wf['s']:.1f} s; timeouts {', '.join(wf['timeouts']) or '-'}; slowest attempt "
          + (f"{st['s']:.1f} s ({st['status']}, {st['cell']} page {st['page']})" if st else "-")
          + (f", slowest request {sr['s']:.1f} s ({sr['cell']} page {sr['page']}, {sr['attempts']} attempts, "
             f"{sr['status']})" if sr else "") + "\n")
        w("    per plan: " + ", ".join(f"{p['plan']} {p['requests']} req {p['attempts']} att {p['errors']} err "
                                       f"{p['failed']} failed {p['s']:.1f} s" for p in wf["plans"])
          + (f" (+{wf['plans_n'] - len(wf['plans'])} more)" if wf["plans_n"] > len(wf["plans"]) else "") + "\n")
    if a.get("netfaults"):
        _print_netfaults(a["netfaults"], w)


def _print_netfaults(nf, w):
    w(f"  netfetch faults: attempts retried {nf['attempts']}, logical failures {nf['logical']}, not attempted "
      f"{nf.get('not_attempted', 0)}, faults charged {nf['charged']} ({nf['charged_attempts']} on retried attempts), "
      "by host: "
      + ", ".join(f"{h} {v['attempts']}/{v['logical']}/{v.get('not_attempted', 0)}/{v['charged']}"
                  for h, v in nf["by_host"].items())
      + " (retried / logical / not attempted / charged)\n")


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
