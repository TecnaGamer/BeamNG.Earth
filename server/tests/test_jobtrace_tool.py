"""tools/jobtrace_report.py (tq384 stage 0's trace analysis) on synthetic records: both road slots' timelines
reconcile with their dispatches, jobs and finishes, the slot-seconds parked in plan waits are summed, a waited plan lock is joined
with its holder's claim and plan, and a dispatch with no job fails the reconciliation."""
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "jobtrace_tool", str(Path(__file__).resolve().parents[2] / "tools" / "jobtrace_report.py"))
jt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jt)

S = 1_000_000       # us
T0 = 1_800_000_000 * S
RUN = "100-1800000000"


def rec(ev, pid, t, seq, **f):
    return dict({"t": T0 + int(t * S), "pid": pid, "tid": 1, "run": RUN, "seq": seq, "ev": ev}, **f)


def scenario(with_job=True):
    """Parent 100 dispatches two road jobs to slots 0 and 1 (workers 200, 201); 201's job waits 5 s for the plan of
    cell 14_1_2, whose claim worker 300 (the block worker) holds and plans; a getpid probe on slot 0 has no dispatch."""
    lock = "14_1_2.npz.lock"
    out = [
        rec("open", 100, 0.0, 0, root=True, argv0="earthd.py"),
        rec("proc", 200, 0.1, 0, pool="road tile"),
        rec("proc", 201, 0.1, 0, pool="road tile"),
        rec("wait", 300, 0.5, 0, kind="w_plans", lock=lock, cls="plan", outcome="mine", s=0.0),
        rec("dispatch", 100, 1.0, 1, pool="road tile", slot=0, kind="roads_geo", key="1,0,0"),
        rec("dispatch", 100, 1.0, 2, pool="road tile", slot=1, kind="roads_geo", key="2,0,0"),
        rec("wait", 201, 6.2, 1, kind="w_plans", lock=lock, cls="plan", outcome="came", s=5.0),
        rec("plan", 300, 6.1, 1, cell="14_1_2", mine=True, ok=True, whole=True, short="", cpu=4.0, wall=5.5,
            waits={"lidar_join": [2.0, 1]}),
        rec("job", 201, 8.0, 2, pool="road tile", kind="roads_geo", key="2,0,0", outcome="ok", cpu=1.5, wall=6.9,
            waits={"w_plans": [5.0, 1], "net_tiles_example_org": [0.5, 2]}),
        rec("finish", 100, 8.1, 3, pool="road tile", slot=1, kind="roads_geo", key="2,0,0", outcome="ok", wall=7.1),
        rec("finish", 100, 3.1, 4, pool="road tile", slot=0, kind="roads_geo", key="1,0,0", outcome="ok", wall=2.1),
        rec("job", 200, 9.0, 1, pool="road tile", kind="getpid", key="", outcome="ok", cpu=0.0, wall=0.01, waits={}),
        rec("net", 201, 7.0, 3, host="tiles.example.org", kind="demand", s=0.5, ok=True, status=200, bytes=1000),
        rec("roadgeo", 100, 8.2, 5, aid=1, gx=2, gy=0, short=False, got=True, queue=0.0, wall=7.2),
    ]
    if with_job:
        out.append(rec("job", 200, 3.0, 2, pool="road tile", kind="roads_geo", key="1,0,0", outcome="ok", cpu=1.8,
                       wall=1.9, waits={}))
    return out


class JobTraceToolTest(unittest.TestCase):
    def test_slots_reconcile_and_parked_seconds(self):
        a = jt.analyse(sorted(scenario(), key=lambda r: r["t"]))
        self.assertTrue(a["reconciled"], a["failures"])
        self.assertEqual(a["open_at_end"], [])
        rows = {r["slot"]: r for r in a["slots"]}
        self.assertEqual(sorted(rows), [0, 1])
        self.assertEqual(rows[0]["workers"], [200])
        self.assertEqual(rows[1]["workers"], [201])
        self.assertAlmostEqual(rows[1]["busy_s"], 7.1, places=3)
        self.assertAlmostEqual(rows[1]["parked_s"], 5.0, places=3)
        self.assertAlmostEqual(rows[1]["net_s"], 0.5, places=3)
        self.assertAlmostEqual(a["totals"]["slot_parked_s"], 5.0, places=3)
        lw = a["longest_waits"][0]
        self.assertEqual((lw["waiter"], lw["holder"], lw["s"]), (201, 300, 5.0))
        self.assertEqual(lw["holder_plan"]["waits"], {"lidar_join": [2.0, 1]})
        self.assertEqual(a["plan_claims_unplanned"], 0)
        self.assertEqual(a["totals"]["hosts"]["tiles.example.org"]["bytes"], 1000)

    def test_unsent_requests_are_not_failures(self):
        """tq511: a request refused before it was sent (Offline: a disk-only worker; Deferred: dropped, not queued) is
        counted apart; only a request that went out and failed is a failure (a 404 NotFound included)."""
        recs = scenario()
        h = dict(host="tiles.example.org", kind="demand", s=0.0002, ok=False, bytes=None)
        recs += [rec("net", 201, 7.1, 10, status="Offline", **h), rec("net", 201, 7.2, 11, status="Offline", **h),
                 rec("net", 201, 7.3, 12, status="Deferred", **h), rec("net", 201, 7.4, 13, status="NotFound", **h),
                 rec("net", 201, 7.5, 14, status="Timeout", **h)]
        v = jt.analyse(sorted(recs, key=lambda r: r["t"]))["totals"]["hosts"]["tiles.example.org"]
        self.assertEqual((v["n"], v["fail"], v["unsent"]), (6, 2, 3))
        buf = io.StringIO()
        jt._print("r", jt.analyse(sorted(recs, key=lambda r: r["t"])), buf)
        self.assertIn("host tiles.example.org: 6 requests", buf.getvalue())
        self.assertIn("2 failed, 3 not sent (Offline/Deferred)", buf.getvalue())

    def test_missing_job_fails(self):
        a = jt.analyse(sorted(scenario(with_job=False), key=lambda r: r["t"]))
        self.assertFalse(a["reconciled"])
        self.assertEqual([f["what"] for f in a["failures"]], ["dispatch without a job"])

    def test_double_dispatch_and_open_at_end(self):
        recs = scenario()
        recs.append(rec("dispatch", 100, 2.0, 9, pool="road tile", slot=0, kind="roads_geo", key="3,0,0"))
        recs.append(rec("dispatch", 100, 9.5, 10, pool="road tile", slot=1, kind="roads_geo", key="4,0,0"))
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertIn("dispatched again before its finish", [f["what"] for f in a["failures"]])
        self.assertEqual([o["key"] for o in a["open_at_end"]], ["4,0,0"])

    def test_cli_reads_files_by_run(self):
        with tempfile.TemporaryDirectory() as d:
            recs = scenario()
            for pid in sorted({r["pid"] for r in recs}):
                with open(os.path.join(d, f"jt-{RUN}-{pid}-1.jsonl"), "w", encoding="utf-8") as f:
                    for r in recs:
                        if r["pid"] == pid:
                            f.write(json.dumps(r) + "\n")
                    if pid == 100:
                        f.write("{not json\n")
            out = os.path.join(d, "a.json")
            self.assertEqual(jt.main([d, "--json", out]), 0)
            with open(out, encoding="utf-8") as f:
                got = json.load(f)
            self.assertEqual(list(got["runs"]), [RUN])
            self.assertEqual(got["unreadable"], 1)
            self.assertEqual(jt.main([d, "--run", "nope"]), 2)

    def test_lidar_outcomes_blocks_and_memory(self):
        """(slice 2) lidar cells by outcome and reason, late cells, product blocks, the memory census; the slot
        timelines still reconcile with these records among them."""
        recs = scenario() + [
            rec("lidar", 300, 2.0, 10, cell="14_1_2", outcome="cdn", cdn="accepted", s=0.2),
            rec("lidar", 300, 2.1, 11, cell="14_1_3", outcome="raw", cdn="block_refused_signature", s=3.0),
            rec("lidar", 300, 2.2, 12, cell="14_1_4", outcome="disk", kept="refused_dem", disk="kept_refused"),
            rec("lidar", 300, 2.3, 13, cell="14_1_5", outcome="disk", disk="gaps_absent"),
            rec("wait", 300, 2.4, 14, kind="lidar_join", s=2.0, late=1, late_cells=["14_1_3"]),
            rec("lzblock", 300, 1.5, 15, what="lidarz", bx=1, by=2, outcome="refused_signature"),
            rec("mem", 100, 0.5, 20, rss_mb=900.0, anon_mb=700.0, plan_cells=0, py_blocks=10, trace_dropped=0),
            rec("mem", 100, 30.5, 21, rss_mb=1500.0, anon_mb=1200.0, plan_cells=40, py_blocks=20, trace_dropped=0),
            rec("mem", 100, 60.5, 22, rss_mb=1400.0, anon_mb=1100.0, plan_cells=35, py_blocks=18, trace_dropped=2),
        ]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertTrue(a["reconciled"], a["failures"])
        li = a["totals"]["lidar"]
        self.assertEqual(li["outcome"], {"disk": 2, "cdn": 1, "raw": 1})
        self.assertEqual(li["cdn"], {"accepted": 1, "block_refused_signature": 1})
        self.assertEqual(li["kept"], {"refused_dem": 1})
        self.assertEqual(li["disk"], {"kept_refused": 1, "gaps_absent": 1})
        self.assertEqual(a["totals"]["lidar_late"]["top"], {"14_1_3": 1})
        self.assertEqual(a["totals"]["lzblock"], {"lidarz:refused_signature": 1})
        m = a["totals"]["mem"]
        self.assertEqual((m["n"], m["rss_first"], m["rss_last"], m["rss_peak"]), (3, 900.0, 1400.0, 1500.0))
        self.assertEqual((m["plan_cells_peak"], m["py_blocks_last"], m["trace_dropped"]), (40.0, 18, 2))
        import io
        buf = io.StringIO()
        jt._print(RUN, a, buf)
        self.assertIn("lidar cells:", buf.getvalue())
        self.assertIn("memory census: 3 records", buf.getvalue())

    def test_plan_cpu_attribution(self):
        """(tq441) a plan window's wall split into its thread's cpu, run-queue wait, recorded waits by group and the
        rest; the samples' seconds of that thread asleep in no recorded wait; the process's samples summarised. A run
        without "cpu" records or plan rq / pcpu has no "cpu" entry (older traces read as before)."""
        self.assertNotIn("cpu", jt.analyse(sorted(scenario(), key=lambda r: r["t"])))
        recs = scenario() + [
            rec("plan", 300, 50.0, 30, cell="14_2_2", mine=True, ok=True, whole=True, short="", cpu=8.0, wall=40.0,
                rq=2.0, pcpu=60.0, ntid=77, thread="plans_0",
                waits={"net_a": [3.0, 2], "w_plans": [4.0, 1], "lidar_join": [1.0, 1], "f_dem": [5.0, 3],
                       "l_cell": [2.0, 1], "x": [0.5, 1]}),
            rec("cpu", 300, 20.0, 31, dt=1.0, pcpu=2.0, threads=28, waiting={"net_a": 3, "f_dem": 1}, run=9,
                plans=[[77, "14_2_2", 0.01, 0.0, None, "plans_0"]]),
            rec("cpu", 300, 21.0, 32, dt=1.0, pcpu=1.0, threads=30, run=4,
                plans=[[77, "14_2_2", 0.02, 0.01, "f_dem", "plans_0"]]),
            rec("cpu", 300, 22.0, 33, dt=1.0, pcpu=0.5, threads=29,
                plans=[[77, "14_2_2", 0.9, 0.05, None, "plans_0"]]),
            rec("cpu", 300, 9.5, 34, dt=1.0, pcpu=0.5, threads=29,      # (before the window: not its)
                plans=[[77, "14_1_9", 0.0, 0.0, None, "plans_0"]]),
        ]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertTrue(a["reconciled"], a["failures"])
        c = a["cpu"]
        p = c["procs"]["300"]
        self.assertEqual((p["n"], p["threads_peak"], p["waiting_peak"], p["run_peak"]), (4, 30, 4, 9))
        self.assertEqual((p["cores_mean"], p["pcpu_peak"]), (1.0, 2.0))
        self.assertEqual(c["plans_n"], 1)
        r = c["plans"][0]
        self.assertEqual((r["cell"], r["wall"], r["cpu"], r["rq"]), ("14_2_2", 40.0, 8.0, 2.0))
        self.assertEqual((r["net"], r["parked"], r["helper"], r["other"]), (3.0, 5.0, 7.0, 0.5))
        self.assertEqual(r["unattributed"], 14.5)
        self.assertEqual(r["asleep_s"], 1.0, "only the sample asleep in no recorded wait, inside the window")
        self.assertEqual(r["cores"], 1.5)
        import io
        buf = io.StringIO()
        jt._print(RUN, a, buf)
        self.assertIn("plan windows with cpu attribution: 1, wall 40.0 s = cpu 8.0 + run queue 2.0", buf.getvalue())
        self.assertIn("cpu samples pid 300: 4", buf.getvalue())

    def test_helper_waits_by_kind(self):
        """(tq449) the plan windows' helper seconds by kind (f_mtarchive apart from f_dem), the most first; a trace
        without f_mtarchive waits (every trace before tq449, its f_dem / l_cell helper waits included: the
        test_plan_cpu_attribution fixture) has no "helper_kinds" and prints as before."""
        import io
        old = scenario() + [
            rec("plan", 300, 50.0, 30, cell="14_2_2", mine=True, ok=True, whole=True, short="", cpu=8.0, wall=40.0,
                rq=2.0, pcpu=60.0, ntid=77, thread="plans_0",
                waits={"net_a": [3.0, 2], "w_plans": [4.0, 1], "lidar_join": [1.0, 1], "f_dem": [5.0, 3],
                       "l_cell": [2.0, 1], "x": [0.5, 1]}),
            rec("cpu", 300, 21.0, 32, dt=1.0, pcpu=1.0, threads=30, run=4,
                plans=[[77, "14_2_2", 0.02, 0.01, "f_dem", "plans_0"]]),
        ]
        a = jt.analyse(sorted(old, key=lambda r: r["t"]))
        self.assertNotIn("helper_kinds", a["cpu"])
        self.assertEqual(a["cpu"]["plans_sum"]["helper"], 7.0)
        buf = io.StringIO()
        jt._print(RUN, a, buf)
        self.assertNotIn("by kind", buf.getvalue())
        # (the printout as the pre-tq449 printer gives it: the same lines, none added)
        lines = buf.getvalue().splitlines()
        i = next(n for n, x in enumerate(lines) if x.startswith("  plan windows with cpu attribution:"))
        self.assertTrue(lines[i + 1].startswith("    14_2_2 pid 300 plans_0: wall 40.0"), lines[i:i + 2])
        recs = scenario() + [
            rec("plan", 300, 50.0, 30, cell="14_2_2", mine=True, ok=True, whole=True, short="", cpu=8.0, wall=40.0,
                rq=2.0, pcpu=60.0, ntid=77, thread="plans_0",
                waits={"net_a": [3.0, 2], "f_dem": [5.0, 3], "f_mtarchive": [6.5, 4], "l_cell": [2.0, 1]}),
            rec("plan", 300, 60.0, 31, cell="14_2_3", mine=True, ok=True, whole=True, short="", cpu=4.0, wall=10.0,
                rq=0.5, pcpu=12.0, ntid=78, thread="plans_1", waits={"f_mtarchive": [1.0, 1]}),
        ]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        hk = a["cpu"]["helper_kinds"]
        self.assertEqual(list(hk), ["f_mtarchive", "f_dem", "l_cell"])
        self.assertEqual(hk["f_mtarchive"], {"s": 7.5, "n": 5})
        self.assertEqual(hk["f_dem"], {"s": 5.0, "n": 3})
        self.assertEqual(a["cpu"]["plans_sum"]["helper"], 14.5)
        buf = io.StringIO()
        jt._print(RUN, a, buf)
        self.assertIn("helper waits in plan windows by kind: f_mtarchive 7.5 s (5), f_dem 5.0 s (3), l_cell 2.0 s (1)",
                      buf.getvalue())


class ShortPlanTraceTest(unittest.TestCase):
    """tq449 slice 2 / tq457: short plans, their reads, stand-ins, sheds and fault sites; the unrecorded-sleep table
    and the pool threads' CPU. An older trace reads as before (none of these keys or lines)."""

    def test_old_trace_unchanged(self):
        recs = sorted(scenario(), key=lambda r: r["t"])
        recs.append(rec("cpu", 300, 6.0, 9, dt=1.0, pcpu=0.5, threads=10,
                        plans=[[11, "14_1_2", 0.01, 0.0, None, "plans_0"]]))
        a = jt.analyse(recs)
        self.assertNotIn("short", a)
        self.assertNotIn("unrecorded_sleep", a["cpu"])
        self.assertNotIn("helper_cpu", a["cpu"])
        out = io.StringIO()
        jt._print(RUN, a, out)
        self.assertNotIn("short plans:", out.getvalue())
        self.assertNotIn("no recorded wait (sampled)", out.getvalue())
        self.assertNotIn("roadz_wfs", a)
        self.assertNotIn("roadz WFS", out.getvalue())
        self.assertNotIn("netfaults", a)
        self.assertNotIn("unrecorded_sleep_transition", a["cpu"])
        self.assertNotIn("netfetch faults", out.getvalue())
        self.assertNotIn("transition", out.getvalue())

    def test_transition_not_charged_to_a_frame(self):
        """fix 1: an asleep sample whose interval saw a recorded wait or plan window begin or end (steady 0) counts as
        transition, in no frame's or call site's row and not in the plan's asleep_s; a steady one (1) and an older
        entry (9 fields) as before."""
        recs = sorted(scenario(), key=lambda r: r["t"]) + [
            rec("plan", 300, 10.0, 20, cell="14_8_9", mine=True, ok=True, whole=True, short="", wall=5.0, cpu=0.1,
                rq=0.0, pcpu=1.0, ntid=11),
            rec("cpu", 300, 7.0, 29, dt=1.0, pcpu=0.5, threads=40,
                plans=[[11, "14_8_9", 0.0, 0.0, None, "plans_0", "threading.py:1:wait", "a.py:1:f", "futex", 0]]),
            rec("cpu", 300, 8.0, 30, dt=1.0, pcpu=0.5, threads=40,
                plans=[[11, "14_8_9", 0.0, 0.0, None, "plans_0", "threading.py:1:wait", "a.py:1:f", "futex", 1]]),
            rec("cpu", 300, 9.0, 31, dt=1.0, pcpu=0.5, threads=40,
                plans=[[11, "14_8_9", 0.0, 0.0, None, "plans_0", "threading.py:1:wait", "a.py:1:f", "futex"]])]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        c = a["cpu"]
        self.assertEqual(c["unrecorded_sleep"], [{"top": "threading.py:1:wait", "wchan": "futex", "s": 2.0, "n": 2}])
        self.assertEqual(c["unrecorded_sleep_transition"], {"s": 1.0, "n": 1})
        self.assertEqual(c["plans"][0]["asleep_s"], 2.0)
        out = io.StringIO()
        jt._print(RUN, a, out)
        self.assertIn("transition (a recorded wait or plan window began or ended in the sample's interval: no frame "
                      "charged): 1.0 s (1)", out.getvalue())

    def test_netfaults_summed_and_printed(self):
        """fix 1: netfetch's errors: retried attempts, logical failures, faults charged (and on retried attempts), by
        host."""
        def nf(seq, host, stage, charged):
            return rec("netfault", 300, 2.0 + seq / 100, 50 + seq, host=host, err="FetchFailed", status=503,
                       stage=stage, attempt=1, s=0.1, fault=charged is not None, charged=charged, job=None, plan=None)
        recs = sorted(scenario(), key=lambda r: r["t"]) + [
            nf(0, "a.example", "attempt", "scope"), nf(1, "a.example", "attempt", "scope"),
            nf(2, "a.example", "logical", "scope"), nf(3, "b.example", "logical", None),
            nf(4, "b.example", "attempt", None), nf(5, "b.example", "not_attempted", "scope")]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        n = a["netfaults"]
        self.assertEqual({k: n[k] for k in ("attempts", "logical", "not_attempted", "charged", "charged_attempts")},
                         {"attempts": 3, "logical": 2, "not_attempted": 1, "charged": 4, "charged_attempts": 2})
        self.assertEqual(n["by_host"], {"a.example": {"attempts": 2, "logical": 1, "not_attempted": 0, "charged": 3,
                                                      "charged_attempts": 2},
                                        "b.example": {"attempts": 1, "logical": 1, "not_attempted": 1, "charged": 1,
                                                      "charged_attempts": 0}})
        out = io.StringIO()
        jt._print(RUN, a, out)
        self.assertIn("netfetch faults: attempts retried 3, logical failures 2, not attempted 1, faults charged 4 (2 "
                      "on retried attempts), by host: a.example 2/1/0/3, b.example 1/1/1/1 (retried / logical / not "
                      "attempted / charged)", out.getvalue())

    def test_roadz_wfs_summed_per_plan_and_printed(self):
        """tq449: roadz's WFS pages: requests, attempts, retries, errors, failures and cells fallen back, the slowest
        attempt and request, the timeouts, per plan (its cell, else its job, the prefetch or "-")."""
        recs = sorted(scenario(), key=lambda r: r["t"]) + [
            rec("roadz_wfs", 300, 2.0, 40, cell="14_8250_5630", page=0, attempts=2, retries=1, errors=1,
                tries=[[0.5, 503], [1.25, 200]], s=3.5, timeout=30.0, status="ok", err=None, feats=1000,
                cell_status=None, pf=False, job="2,0,0", plan="14_1_2"),
            rec("roadz_wfs", 300, 3.0, 41, cell="14_8250_5630", page=1, attempts=1, retries=0, errors=0,
                tries=[[0.4, 200]], s=0.4, timeout=30.0, status="ok", err=None, feats=12, cell_status="ok", pf=False,
                job="2,0,0", plan="14_1_2"),
            rec("roadz_wfs", 201, 4.0, 42, cell="14_8251_5630", page=0, attempts=3, retries=2, errors=3,
                tries=[[2.0, "OSError"], [2.0, "OSError"], [2.5, "OSError"]], s=9.0, timeout=[4.0, 30.0],
                status="failed", err="FetchFailed", feats=None, cell_status="fallback", pf=False, job="1,0,0",
                plan=None),
            rec("roadz_wfs", 100, 5.0, 43, cell="14_8252_5630", page=0, attempts=1, retries=0, errors=0,
                tries=[[0.2, 200]], s=0.2, timeout=30.0, status="ok", err=None, feats=0, cell_status="ok", pf=True,
                job=None, plan=None),
            rec("plan", 300, 10.0, 44, cell="14_8_9", mine=True, ok=True, whole=False, short="12 faults", wall=1.0,
                sites=[["a.py:1", 5], ["b.py:2", 3]], sites_rest=4)]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        wf = a["roadz_wfs"]
        self.assertEqual({k: wf[k] for k in ("requests", "cells", "attempts", "retries", "errors", "failed",
                                             "fallback_cells", "s")},
                         {"requests": 4, "cells": 3, "attempts": 7, "retries": 3, "errors": 4, "failed": 1,
                          "fallback_cells": 1, "s": 13.1})
        self.assertEqual(wf["slowest_attempt"], {"s": 2.5, "status": "OSError", "cell": "14_8251_5630", "page": 0})
        self.assertEqual(wf["slowest_request"]["s"], 9.0)
        self.assertEqual(wf["timeouts"], ["30.0", "[4.0, 30.0]"])
        self.assertEqual([(p["plan"], p["requests"], p["attempts"], p["errors"], p["failed"], p["s"])
                          for p in wf["plans"]],
                         [("job 1,0,0", 1, 3, 3, 1, 9.0), ("14_1_2", 2, 3, 1, 0, 3.9), ("prefetch", 1, 1, 0, 0, 0.2)])
        self.assertEqual(a["short"]["first_short"]["sites_rest"], 4)
        out = io.StringIO()
        jt._print(RUN, a, out)
        text = out.getvalue()
        self.assertIn("roadz WFS: 4 requests (3 cells), 7 attempts, 3 retries, 4 errors, 1 failed (1 cells fell back), "
                      "13.1 s; timeouts 30.0, [4.0, 30.0]; slowest attempt 2.5 s (OSError, 14_8251_5630 page 0), "
                      "slowest request 9.0 s (14_8251_5630 page 0, 3 attempts, failed)", text)
        self.assertIn("    per plan: job 1,0,0 1 req 3 att 3 err 1 failed 9.0 s, 14_1_2 2 req 3 att 1 err 0 failed "
                      "3.9 s, prefetch 1 req 1 att 0 err 0 failed 0.2 s", text)
        self.assertIn("sites [['a.py:1', 5], ['b.py:2', 3]] and 4 more faults at other sites", text)

    def test_new_records_summed_and_printed(self):
        recs = sorted(scenario(), key=lambda r: r["t"]) + [
            rec("plan", 300, 10.0, 20, cell="14_8_9", mine=True, ok=True, whole=False, short="3 faults", wall=60.0,
                cpu=5.0, rq=0.1, pcpu=9.0, ntid=11, sites=[["mapdata.py:2057", 9], ["grading.py:2611", 1]]),
            rec("plan", 300, 12.0, 21, cell="14_8_10", mine=True, ok=True, whole=False, short="1 faults", wall=1.0),
            rec("plan_read", 201, 11.0, 22, cell="14_8_9", src="memo", job="2,0,0"),
            rec("plan_read", 201, 11.1, 23, cell="14_8_9", src="shared", job="2,0,0"),
            rec("plan_read", 202, 11.2, 24, cell="14_8_10", src="stage", job=None),
            rec("standin", 300, 5.0, 25, cell="14_8_9", layer="roads", why="fallback"),
            rec("standin", 300, 5.1, 26, cell="14_8_9", layer="roads", why="osm_tags"),
            rec("shed", 300, 6.0, 27, what="over 1200", mb=1300.0, during_plan=["14_8_9"]),
            rec("shed", 300, 13.0, 28, what="idle 30 s", mb=900.0, during_plan=[]),
            rec("cpu", 300, 7.0, 29, dt=1.0, pcpu=0.5, threads=40, helpers={"gradesep-cells": 0.4, "veg-geo": 0.2},
                plans=[[11, "14_8_9", 0.05, 0.0, None, "plans_0", "roadlanes.py:170:generated_counts",
                        "roadlanes.py:170:generated_counts", "futex_wait_queue"]]),
            rec("cpu", 300, 8.0, 30, dt=1.0, pcpu=0.5, threads=40, helpers={"gradesep-cells": 0.6},
                plans=[[11, "14_8_9", 0.0, 0.0, None, "plans_0", "threading.py:369:wait", "gradesep.py:213:_neighbours",
                        "futex_wait_queue"]]),
            rec("cpu", 300, 9.0, 31, dt=1.0, pcpu=0.5, threads=40,
                plans=[[11, "14_8_9", 0.9, 0.0, None, "plans_0", "x.py:1:f", "x.py:1:f", "0"],
                       [11, "14_8_9", 0.0, 0.0, "f_dem", "plans_0"]])]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        sh = a["short"]
        self.assertEqual((sh["plans_short"], sh["cells_short"], sh["reads"], sh["reads_cells"], sh["reads_jobs"]),
                         (2, 2, 3, 2, 1))
        self.assertEqual(sh["reads_by_src"], {"memo": 1, "shared": 1, "stage": 1})
        self.assertEqual(sh["standins_by_why"], {"fallback": 1, "osm_tags": 1})
        self.assertEqual((sh["sheds"], sh["sheds_during_plan"], sh["sheds_plan_cells"]), (2, 1, ["14_8_9"]))
        self.assertEqual(sh["first_short"]["cell"], "14_8_9")
        self.assertEqual(sh["first_short"]["sites"][0], ["mapdata.py:2057", 9])
        c = a["cpu"]
        self.assertEqual([(r["top"], r["wchan"], r["s"]) for r in c["unrecorded_sleep"]],
                         [("threading.py:369:wait", "futex_wait_queue", 1.0),
                          ("roadlanes.py:170:generated_counts", "futex_wait_queue", 0.95)])
        self.assertEqual(c["unrecorded_sleep_at"][0], {"at": "gradesep.py:213:_neighbours", "s": 1.0, "n": 1})
        self.assertEqual(c["helper_cpu"], {"gradesep-cells": 1.0, "veg-geo": 0.2})
        out = io.StringIO()
        jt._print(RUN, a, out)
        text = out.getvalue()
        self.assertIn("short plans: 2 (2 cells); reads of short plans 3", text)
        self.assertIn("first short plan: 14_8_9", text)
        self.assertIn("1.0 s (1) threading.py:369:wait wchan futex_wait_queue", text)
        self.assertIn("pool threads' cpu by name prefix: gradesep-cells 1.0 s, veg-geo 0.2 s", text)


class PoolThreadsTest(unittest.TestCase):
    def test_pool_threads_by_prefix_frame_wchan(self):
        """tq469: the samples' "pool" entries summed as seconds (threads x dt) by (prefix, frame, wchan), the most
        first, in the analysis and the printout; a trace without them has neither."""
        recs = sorted(scenario(), key=lambda r: r["t"]) + [
            rec("cpu", 300, 7.0, 29, dt=1.0, pcpu=0.5, threads=40,
                pool=[["mapdata_layer", "mapdata.py:_decoded_layer", "0", 3],
                      ["gradesep_cells", "threading.py:wait", "futex_wait_queue", 2]]),
            rec("cpu", 300, 8.0, 30, dt=0.5, pcpu=0.5, threads=40, pool_other=4,
                pool=[["gradesep_cells", "threading.py:wait", "futex_wait_queue", 8]])]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        c = a["cpu"]
        self.assertEqual([(r["prefix"], r["frame"], r["wchan"], r["s"], r["n"]) for r in c["pool_threads"]],
                         [("gradesep_cells", "threading.py:wait", "futex_wait_queue", 6.0, 10),
                          ("mapdata_layer", "mapdata.py:_decoded_layer", "0", 3.0, 3)])
        self.assertEqual(c["pool_threads_other"], 4)
        out = io.StringIO()
        jt._print(RUN, a, out)
        text = out.getvalue()
        self.assertIn("pool threads: seconds by (prefix, frame, wchan)", text)
        self.assertIn("6.0 s (10) gradesep_cells threading.py:wait wchan futex_wait_queue", text)
        json.dumps(a)
        self.assertNotIn("pool_threads", jt.analyse(sorted(scenario(), key=lambda r: r["t"])).get("cpu", {}))


class MapStatsTest(unittest.TestCase):
    def test_last_mapstats_of_each_pid_in_a_line(self):
        """tq473: one "map layers" line per process from its last "mapstats" record; a trace without them has none."""
        recs = sorted(scenario(), key=lambda r: r["t"]) + [
            rec("mapstats", 200, 5.0, 40, why="sample", md={"loads": 1, "memory_hits": 1}, dec={"roads": 1}),
            rec("mapstats", 200, 9.5, 41, why="exit", md={"loads": 30, "memory_hits": 900, "coalesced": 4,
                                                         "stand_in_hits": 2, "load_s": 1.5, "decode_s": 6.25},
                dec={"roads": 25, "water": 5}, cells={"roads": 9, "water": 5}, capped={"roads": 1},
                rlc={"loads": 20, "load_s": 1.0, "bytes": 5}, shed=3)]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        m = a["mapstats"]["200"]
        self.assertEqual((m["why"], m["loads"], m["memory_hits"], m["coalesced"], m["stand_in_hits"]),
                         ("exit", 30, 900, 4, 2))
        self.assertEqual((m["decodes"], m["cells"], m["capped"], m["sheds"]),
                         ({"roads": 25, "water": 5}, {"roads": 9, "water": 5}, ["roads"], 3))
        out = io.StringIO()
        jt._print(RUN, a, out)
        text = out.getvalue()
        self.assertIn("map layers pid 200: loads 30 / memory hits 900 / coalesced 4 / stand-ins 2, load 1.5 s decode "
                      "6.2 s, decodes 30 (roads 25), distinct cells (per layer kind, summed) 14 (roads 9, capped roads), roads cache loads 20, "
                      "sheds 3", text)
        json.dumps(a)
        self.assertNotIn("mapstats", jt.analyse(sorted(scenario(), key=lambda r: r["t"])))


class ReconcileFixesTest(unittest.TestCase):
    """Codex r384 P2 (tools): slot-first matching, open dispatches in the matching, a run with no dispatch, the parked
    union over the job's process, the holder join by lock folder, short geotiles by part."""

    def test_same_key_on_two_slots_keeps_each_worker_on_its_slot(self):
        recs = scenario()
        # (both slots run roads_geo 5,0,0 at once; 201's job starts first, nearer slot 0's dispatch: a greedy
        # nearest-start match would swap them; the earlier unique jobs placed 200 on slot 0 and 201 on slot 1)
        recs += [rec("dispatch", 100, 10.0, 30, pool="road tile", slot=0, kind="roads_geo", key="5,0,0"),
                 rec("dispatch", 100, 10.2, 31, pool="road tile", slot=1, kind="roads_geo", key="5,0,0"),
                 rec("job", 201, 12.0, 32, pool="road tile", kind="roads_geo", key="5,0,0", outcome="ok", cpu=1.0,
                     wall=1.95, waits={}),
                 rec("job", 200, 14.0, 33, pool="road tile", kind="roads_geo", key="5,0,0", outcome="ok", cpu=1.0,
                     wall=3.8, waits={}),
                 rec("finish", 100, 14.1, 34, pool="road tile", slot=0, kind="roads_geo", key="5,0,0", outcome="ok"),
                 rec("finish", 100, 12.1, 35, pool="road tile", slot=1, kind="roads_geo", key="5,0,0", outcome="ok")]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertTrue(a["reconciled"], a["failures"])
        rows = {r["slot"]: r for r in a["slots"]}
        self.assertEqual((rows[0]["workers"], rows[1]["workers"]), ([200], [201]))
        self.assertAlmostEqual(rows[0]["job_s"], 1.9 + 3.8, places=3)

    def test_worker_in_two_slots_fails(self):
        recs = scenario()
        recs += [rec("dispatch", 100, 10.0, 30, pool="road tile", slot=0, kind="roads_geo", key="6,0,0"),
                 rec("job", 201, 11.0, 31, pool="road tile", kind="roads_geo", key="6,0,0", outcome="ok", wall=0.5),
                 rec("finish", 100, 11.1, 32, pool="road tile", slot=0, kind="roads_geo", key="6,0,0", outcome="ok")]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertIn("worker in two slots", [f["what"] for f in a["failures"]])

    def test_job_of_an_open_dispatch_is_no_failure(self):
        recs = scenario()
        recs += [rec("dispatch", 100, 9.5, 10, pool="road tile", slot=1, kind="roads_geo", key="4,0,0"),
                 rec("job", 201, 10.5, 11, pool="road tile", kind="roads_geo", key="4,0,0", outcome="ok", wall=0.8)]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertTrue(a["reconciled"], a["failures"])
        self.assertEqual([(o["key"], o["job"]) for o in a["open_at_end"]], [("4,0,0", 201)])

    def test_run_without_dispatches_fails(self):
        a = jt.analyse([rec("open", 100, 0.0, 0, root=True, argv0="earthd.py")])
        self.assertFalse(a["reconciled"])
        self.assertEqual([f["what"] for f in a["failures"]], ["no slot dispatches recorded"])
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, f"jt-{RUN}-100-1.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps(rec("open", 100, 0.0, 0, root=True)) + "\n")
            self.assertEqual(jt.main([d]), 1)

    def test_parked_is_the_union_over_the_jobs_process(self):
        recs = scenario()
        # (201's job runs 1.1-8.0; its own thread waited 1.2-6.2 (5 s); a planner thread of the same process waited
        # 5.5-7.5 and 7.6-9.0 (the latter clipped at the job's end): union 1.2-7.5 + 7.6-8.0 = 6.7 s; worker 200
        # waited 4.0-5.0 outside its job (1.1-3.0); the lidar join's record made 0.5 s after its wait ended (ago))
        recs += [dict(rec("wait", 201, 7.5, 40, kind="w_plans", lock="x.npz.lock", outcome="came", s=2.0), tid=38),
                 dict(rec("wait", 201, 9.5, 41, kind="lidar_join", s=1.4, ago=0.5), tid=39),
                 rec("wait", 200, 5.0, 42, kind="w_dem", lock="y.tif.lock", outcome="came", s=1.0)]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertTrue(a["reconciled"], a["failures"])
        rows = {r["slot"]: r for r in a["slots"]}
        self.assertAlmostEqual(rows[1]["parked_s"], 6.7, places=3)
        self.assertAlmostEqual(rows[1]["parked_thread_s"], 5.0, places=3)
        self.assertAlmostEqual(rows[1]["net_s"], 0.5, places=3)
        self.assertAlmostEqual(a["worker_waits_outside_jobs_s"], 1.0 + 1.0, places=3)   # (201's 8.0-9.0 too)
        import io
        buf = io.StringIO()
        jt._print(RUN, a, buf)
        self.assertIn("any thread of the job's process, union", buf.getvalue())

    def test_holder_joined_by_lock_folder(self):
        lock = "14_1_9.npz.lock"
        recs = scenario() + [
            rec("wait", 300, 0.5, 50, kind="w_plans", lock=lock, ld="aaaaaaaaaaaa", cls="plan", outcome="mine", s=0.0),
            rec("wait", 301, 0.6, 50, kind="w_plans", lock=lock, ld="bbbbbbbbbbbb", cls="plan", outcome="mine", s=0.0),
            rec("wait", 201, 6.5, 51, kind="w_plans", lock=lock, ld="aaaaaaaaaaaa", cls="plan", outcome="came", s=9.0)]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        lw = a["longest_waits"][0]
        self.assertEqual((lw["lock"], lw["holder"]), (lock, 300), "the holder of the same folder's lock, not 301")

    def test_short_geotiles_by_part(self):
        recs = scenario() + [rec("roadgeo", 100, 8.3, 60, short=True, short_parts="cs", got=True),
                             rec("roadgeo", 100, 8.4, 61, short=True, short_parts="cs", got=True),
                             rec("roadgeo", 100, 8.5, 62, short=True, short_parts="e", got=True)]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertEqual(a["totals"]["roadgeo"]["short_parts"], {"cs": 2, "e": 1})


if __name__ == "__main__":
    unittest.main()


class FactMatchTest(unittest.TestCase):
    """Codex r384 r2 P2: dispatches matched by the slot's worker pids (the finish line's pids), and the parked union
    marked incomplete when wait records are missing."""

    def test_failed_dispatch_never_takes_its_ok_retrys_job(self):
        recs = scenario()
        recs += [rec("dispatch", 100, 10.0, 30, pool="road tile", slot=0, kind="roads_geo", key="7,0,0"),
                 rec("finish", 100, 10.1, 31, pool="road tile", slot=0, kind="roads_geo", key="7,0,0",
                     outcome="BrokenProcessPool", pids=[200]),
                 rec("dispatch", 100, 10.2, 32, pool="road tile", slot=0, kind="roads_geo", key="7,0,0"),
                 rec("job", 200, 10.4, 33, pool="road tile", kind="roads_geo", key="7,0,0", outcome="ok", wall=0.15),
                 rec("finish", 100, 10.5, 34, pool="road tile", slot=0, kind="roads_geo", key="7,0,0", outcome="ok",
                     pids=[200])]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertTrue(a["reconciled"], a["failures"])

    def test_two_fresh_slots_same_key_matched_by_pid(self):
        recs = [rec("open", 100, 0.0, 0, root=True),
                # (201's job, slot 1's, starts nearer slot 0's dispatch: only the pids tell them apart)
                rec("dispatch", 100, 1.1, 1, pool="road tile", slot=0, kind="roads_geo", key="5,0,0"),
                rec("dispatch", 100, 1.0, 2, pool="road tile", slot=1, kind="roads_geo", key="5,0,0"),
                rec("job", 201, 2.0, 3, pool="road tile", kind="roads_geo", key="5,0,0", outcome="ok", wall=0.85),
                rec("job", 200, 3.0, 4, pool="road tile", kind="roads_geo", key="5,0,0", outcome="ok", wall=1.8),
                rec("finish", 100, 3.1, 5, pool="road tile", slot=0, kind="roads_geo", key="5,0,0", outcome="ok",
                    pids=[200]),
                rec("finish", 100, 2.1, 6, pool="road tile", slot=1, kind="roads_geo", key="5,0,0", outcome="ok",
                    pids=[201])]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertTrue(a["reconciled"], a["failures"])
        rows = {r["slot"]: r for r in a["slots"]}
        self.assertEqual((rows[0]["workers"], rows[1]["workers"]), ([200], [201]))
        self.assertEqual(a["ambiguous"], 0)

    def test_job_outside_its_pids_is_no_match(self):
        recs = scenario()
        recs += [rec("dispatch", 100, 10.0, 30, pool="road tile", slot=0, kind="roads_geo", key="8,0,0"),
                 rec("job", 201, 10.5, 31, pool="road tile", kind="roads_geo", key="8,0,0", outcome="ok", wall=0.4),
                 rec("finish", 100, 10.6, 32, pool="road tile", slot=0, kind="roads_geo", key="8,0,0", outcome="ok",
                     pids=[200])]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertIn("dispatch without a job", [f["what"] for f in a["failures"]])

    def test_missing_wait_record_marks_parked_incomplete(self):
        recs = [r for r in scenario() if not (r["ev"] == "wait" and r["pid"] == 201)]     # (its wait record dropped)
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertTrue(a["reconciled"], a["failures"])
        self.assertFalse(a["parked_complete"])
        rows = {r["slot"]: r for r in a["slots"]}
        self.assertFalse(rows[1]["parked_complete"])
        self.assertTrue(rows[0]["parked_complete"])
        import io
        buf = io.StringIO()
        jt._print(RUN, a, buf)
        self.assertIn("INCOMPLETE", buf.getvalue())
        self.assertTrue(jt.analyse(sorted(scenario(), key=lambda r: r["t"]))["parked_complete"])

    def test_lost_records_mark_parked_incomplete(self):
        recs = scenario() + [rec("dropped", 201, 9.0, 50, n=3)]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertFalse(a["parked_complete"])


class RetryAndLossTest(unittest.TestCase):
    """Codex r384 r3 P2: a failed dispatch and its ok retry on one worker; loss in a process with no matched job."""

    def _retry(self, jf_outcome, with_ok_job):
        recs = scenario()
        recs += [rec("dispatch", 100, 10.0, 30, pool="road tile", slot=0, kind="roads_geo", key="7,0,0"),
                 rec("finish", 100, 10.1, 31, pool="road tile", slot=0, kind="roads_geo", key="7,0,0",
                     outcome="Abandoned", pids=[200]),
                 rec("dispatch", 100, 10.2, 32, pool="road tile", slot=0, kind="roads_geo", key="7,0,0"),
                 # (the failed dispatch's job, queued in the worker, ran after the retry's dispatch)
                 rec("job", 200, 10.3, 33, pool="road tile", kind="roads_geo", key="7,0,0", outcome=jf_outcome,
                     wall=0.09),
                 rec("finish", 100, 10.5, 35, pool="road tile", slot=0, kind="roads_geo", key="7,0,0", outcome="ok",
                     pids=[200])]
        if with_ok_job:
            recs.append(rec("job", 200, 10.45, 34, pool="road tile", kind="roads_geo", key="7,0,0", outcome="ok",
                            wall=0.14))
        return jt.analyse(sorted(recs, key=lambda r: r["t"]))

    def test_failed_job_never_stands_in_for_the_ok_retry(self):
        a = self._retry("RuntimeError", with_ok_job=False)
        self.assertFalse(a["reconciled"])
        self.assertEqual([f["what"] for f in a["failures"]], ["dispatch without a job"])
        self.assertTrue(self._retry("RuntimeError", with_ok_job=True)["reconciled"])

    def test_lost_retry_record_counted_ambiguous(self):
        """Both ok: the retry's own record gone, the failed dispatch's job fits it, but which it was is a guess."""
        a = self._retry("ok", with_ok_job=False)
        self.assertTrue(a["reconciled"], a["failures"])
        self.assertEqual(a["ambiguous"], 1)

    def test_ok_retry_prefers_the_job_ending_nearest_its_finish(self):
        iv = {"outcome": "ok", "t0": T0 + int(10.2 * S), "t1": T0 + int(10.5 * S)}
        jf = rec("job", 200, 10.3, 33, wall=0.09)
        jr = rec("job", 200, 10.45, 34, wall=0.14)
        sk = (100, "road tile", 0)
        self.assertEqual(sorted([jf, jr], key=jt._nearest(iv, sk, {}))[0], jr)
        failed = dict(iv, outcome="Abandoned", t0=T0 + int(10.25 * S))
        self.assertEqual(sorted([jr, jf], key=jt._nearest(failed, sk, {}))[0], jf)

    def test_capped_worker_without_its_job_record_is_incomplete(self):
        recs = [r for r in scenario(with_job=False)]
        recs = [dict(r, pids=[200]) if r["ev"] == "finish" and r.get("slot") == 0 else r for r in recs]
        recs.append(rec("cap", 200, 2.5, 60, bytes=1))
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertFalse(a["reconciled"])
        self.assertFalse(a["parked_complete"])
        rows = {r["slot"]: r for r in a["slots"]}
        self.assertFalse(rows[0]["parked_complete"])
        self.assertTrue(rows[1]["parked_complete"])

    def test_loss_in_an_unmatched_jobs_process_is_incomplete(self):
        recs = scenario() + [
            rec("job", 202, 9.5, 1, pool="road tile", kind="roads_geo", key="9,0,0", outcome="ok", wall=0.2),
            rec("dropped", 202, 9.6, 2, n=1)]
        a = jt.analyse(sorted(recs, key=lambda r: r["t"]))
        self.assertIn("job without a dispatch", [f["what"] for f in a["failures"]])
        self.assertFalse(a["parked_complete"])
        self.assertTrue(jt.analyse(sorted(scenario(), key=lambda r: r["t"]))["parked_complete"])
