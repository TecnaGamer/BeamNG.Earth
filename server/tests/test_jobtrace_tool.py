"""tools/jobtrace_report.py (tq384 stage 0's trace analysis) on synthetic records: both road slots' timelines
reconcile with their dispatches, jobs and finishes, the slot-seconds parked in plan waits are summed, a waited plan lock is joined
with its holder's claim and plan, and a dispatch with no job fails the reconciliation."""
import importlib.util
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


if __name__ == "__main__":
    unittest.main()
