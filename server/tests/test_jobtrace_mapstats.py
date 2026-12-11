"""tq473 C1(i), instrumentation only (BNGE_JOBTRACE): the "mapstats" record (map-data layer counts per process). Off:
nothing built or written. On: the counts round-trip through the real native writer; the distinct-cell set is capped
and says so; a shed writes it before clear_memory drops anything."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import fast  # noqa: E402
import jobtrace  # noqa: E402

NATIVE = fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= jobtrace.NATIVE \
    and getattr(fast._ef, "JOBTRACE_ABI", None) == jobtrace.ABI


class Rec:
    def __init__(self):
        self.lines = []

    def jobtrace_emit(self, ev, fields=None):
        self.lines.append(dict(fields or {}, ev=ev))
        return True


class Fresh(unittest.TestCase):
    def setUp(self):
        fresh = {"dec": {}, "cells": {}, "capped": set(), "rlc": [0, 0.0, 0]}
        for p in (mock.patch.object(jobtrace, "_ms", fresh), mock.patch.object(jobtrace, "_ms_mapdata", [])):
            p.start()
            self.addCleanup(p.stop)


class OffTest(Fresh):
    def test_off_nothing_built_or_emitted(self):
        rec = Rec()
        with mock.patch.object(jobtrace, "ON", False), mock.patch.object(jobtrace, "_ef", rec), \
                mock.patch.object(jobtrace, "_ms_round", side_effect=AssertionError("stats dict built")) as spy:
            jobtrace.mapstats("shed")
        self.assertEqual(rec.lines, [])
        spy.assert_not_called()

    def test_mapdata_hooks_sit_behind_on(self):
        import mapdata
        src = Path(mapdata.__file__).read_text(encoding="utf-8")
        for call in ("jobtrace.ms_add(self)", "jobtrace.ms_decoded(layer, key)", 'jobtrace.mapstats("shed")'):
            i = src.index(call)
            self.assertIn("if jobtrace.ON", src[max(0, i - 200):i], call)


class OnTest(Fresh):
    def test_counts_distinct_and_kinds(self):
        for c in ("14_1_1", "14_1_2", "14_1_1"):
            jobtrace.ms_decoded("roads", c)
        jobtrace.ms_decoded("weird layer /etc/passwd", "14_9_9")
        self.assertEqual(jobtrace._ms["dec"], {"roads": 3, "other": 1})
        self.assertEqual({k: len(v) for k, v in jobtrace._ms["cells"].items()}, {"roads": 2, "other": 1})

    def test_distinct_set_cap_flag(self):
        with mock.patch.object(jobtrace, "MS_CELLS_CAP", 3):
            for i in range(5):
                jobtrace.ms_decoded("roads", f"c{i}")
            self.assertEqual(len(jobtrace._ms["cells"]["roads"]), 3)
            self.assertEqual(jobtrace._ms["capped"], {"roads"})
            jobtrace.ms_decoded("water", "c0")
            self.assertEqual(jobtrace._ms["capped"], {"roads"})
            rec = Rec()
            with mock.patch.object(jobtrace, "ON", True), mock.patch.object(jobtrace, "_ef", rec):
                jobtrace.mapstats("sample")
        self.assertEqual(rec.lines[0]["capped"], {"roads": 1})
        self.assertEqual(rec.lines[0]["cells"]["roads"], 3)

    def test_shed_emits_before_clear(self):
        import mapdata
        order = []
        md = mock.MagicMock()
        md._mem = mock.MagicMock()
        md._mem.clear.side_effect = lambda: order.append("clear")
        md.__dict__["rail_tags"] = md.__dict__["lane_tags"] = None
        with mock.patch.object(jobtrace, "ON", True), \
                mock.patch.object(jobtrace, "mapstats", lambda why: order.append(why)):
            mapdata.MapData.clear_memory(md)
        self.assertEqual(order[:2], ["shed", "clear"])

    def test_roads_cache_counter(self):
        jobtrace.ms_rlc(0.25, 1000)
        jobtrace.ms_rlc(0.25, 500)
        rec = Rec()
        with mock.patch.object(jobtrace, "ON", True), mock.patch.object(jobtrace, "_ef", rec):
            jobtrace.mapstats("exit")
        self.assertEqual(rec.lines[0]["rlc"], {"loads": 2, "load_s": 0.5, "bytes": 1500})


class SamplerTest(Fresh):
    def test_first_mapstats_after_a_few_seconds_then_every_30(self):
        """tq473 fix 3 (Codex P2): a short run (SIGTERM skips atexit) still has a record: the first sample's after
        MS_FIRST_S, the next ones every MS_EVERY_S."""
        clock, seen, n = [1000.0], [], [0]

        class S:
            def sample(self):
                pass

        def sleep(_):
            clock[0] += 1.0

        def writer():
            n[0] += 1
            return n[0] < 80

        with mock.patch.object(jobtrace, "_Sampler", S), mock.patch.object(jobtrace, "_writer_on", writer), \
                mock.patch.object(jobtrace.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(jobtrace.time, "sleep", sleep), \
                mock.patch.object(jobtrace, "mapstats", lambda why: seen.append(clock[0] - 1000.0)), \
                mock.patch.dict(jobtrace._tick, census=None):
            jobtrace._tick_loop()
        self.assertEqual(jobtrace.MS_FIRST_S, 5.0)
        self.assertEqual(seen[:3], [5.0, 35.0, 65.0])


@unittest.skipUnless(NATIVE, f"earthfast {jobtrace.NATIVE} with JOBTRACE_ABI {jobtrace.ABI}")
class NativeTest(unittest.TestCase):
    def test_round_trip_through_the_real_writer(self):
        with tempfile.TemporaryDirectory(prefix="bnge-jt-") as tmp:
            d = os.path.join(tmp, "trace")
            code = (
                "import jobtrace\n"
                "assert jobtrace.ON\n"
                "class M:\n"
                "    def cell_stats(self):\n"
                "        return dict(memory_hits=7, loads=3, coalesced=2, wait_s=0.5, load_s=1.25, decode_s=2.5,"
                " stand_in_hits=1)\n"
                "m = M(); jobtrace.ms_add(m)\n"
                "for c in ('14_1_1', '14_1_2', '14_1_1'):\n"
                "    jobtrace.ms_decoded('roads', c)\n"
                "jobtrace.ms_decoded('water', '14_1_1')\n"
                "jobtrace.ms_rlc(0.5, 2048)\n"
                "jobtrace.mapstats('shed')\n"
                "jobtrace.flush(3000)\n")
            env = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_JOBTRACE")}
            env.update(BNGE_JOBTRACE=d, PYTHONPATH=str(HERE) + os.pathsep + env.get("PYTHONPATH", ""))
            r = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(HERE), capture_output=True, text=True,
                               timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            recs = [json.loads(ln) for f in sorted(Path(d).glob("jt-*.jsonl"))
                    for ln in f.read_text(encoding="utf-8").splitlines()]
        ms = [x for x in recs if x.get("ev") == "mapstats"]
        self.assertGreaterEqual(len(ms), 1, recs)      # (the shed's, and the exit's after it)
        self.assertEqual(ms[0]["why"], "shed")
        self.assertEqual(ms[0]["md"]["loads"], 3)
        self.assertEqual(ms[0]["md"]["memory_hits"], 7)
        self.assertEqual(ms[0]["md"]["decode_s"], 2.5)
        self.assertEqual(ms[0]["dec"], {"roads": 3, "water": 1})
        self.assertEqual(ms[0]["cells"], {"roads": 2, "water": 1})
        self.assertEqual(ms[0]["rlc"], {"loads": 1, "load_s": 0.5, "bytes": 2048})
        self.assertEqual(ms[-1]["why"], "exit")


if __name__ == "__main__":
    unittest.main()
