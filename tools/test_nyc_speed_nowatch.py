"""tq383 `--no-watch` on tools/nyc_speed.py: main() end to end with fakes (no game, no network, no real Lua)."""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("nyc_speed", os.path.join(HERE, "nyc_speed.py"))
nyc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nyc)

ROWS = [{"mph": 60, "guard": "warn", "holds": 1, "arrived": 300, "walkLead": 200, "treeLead": None},
        {"mph": 61, "guard": None, "holds": 3, "arrived": None, "walkLead": 100, "treeLead": 50},
        {"mph": 5, "guard": "hold", "holds": 3}]
LINES = ["terrain_ready (a) after 120 ms", "catch-up boost on"]
DRIVE = {"reason": "done", "km": 1.5, "fpsMean": 60.0}
WATCH_KEYS = ("guard_polls", "guard_share", "holds", "road_lead_m", "walk_lead_m", "tree_lead_m", "polls_moving")


class FakeWatch:
    made, started, stopped, joined = [], [], [], []

    def __init__(self, path):
        self.path, self.rows = path, list(ROWS)
        self.stop = mock.Mock(set=lambda: FakeWatch.stopped.append(self))
        FakeWatch.made.append(self)

    def start(self):
        FakeWatch.started.append(self)

    def join(self, t=None):
        FakeWatch.joined.append(self)


class Boom:
    def __init__(self, *a, **k):
        raise AssertionError("Watch was created with --no-watch")


def run_main(out, argv, watch_cls):
    for l in (FakeWatch.made, FakeWatch.started, FakeWatch.stopped, FakeWatch.joined):
        l.clear()

    def fake_run(cmd, **kw):
        d = cmd[cmd.index("--out") + 1]
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "summary.json"), "w") as f:
            json.dump(DRIVE, f)
        return mock.Mock(returncode=3, stdout="", stderr="")

    start, end = (40.7, -74.0), (40.8, -73.9)
    patches = [mock.patch.object(nyc, n, v) for n, v in (
        ("Watch", watch_cls), ("lua", lambda *a, **k: "1"), ("teleport", lambda *a, **k: None),
        ("gps_path", lambda s, e: [start, end]), ("profile", lambda *a, **k: {"km": 1.5}),
        ("use_vehicle", lambda m: None), ("log_size", lambda: 0), ("log_lines", lambda p: list(LINES)),
        ("heading_of", lambda p: 0.0), ("ROUTES", {"uptown": (start, end)}))]
    patches += [mock.patch.object(nyc.subprocess, "run", fake_run), mock.patch.object(nyc.time, "sleep", lambda s: None)]
    patches += [mock.patch.object(sys, "argv", ["nyc_speed.py", "--out", out] + argv)]
    for p in patches:
        p.start()
    try:
        nyc.main()
    finally:
        for p in patches:
            p.stop()
    d = os.path.join(out, "uptown_100mph")
    return json.load(open(os.path.join(d, "summary.json"))), d


class NoWatch(unittest.TestCase):
    def test_flag_starts_no_watcher(self):
        with tempfile.TemporaryDirectory() as out:
            s, d = run_main(out, ["--no-watch"], Boom)
            self.assertIs(s["watch"], False)
            for k in WATCH_KEYS:
                self.assertIsNone(s[k], k)
            self.assertEqual(s["drive_exit"], 3)
            self.assertEqual(s["blocks"]["n"], 1)              # the log-derived numbers are still there
            self.assertEqual(s["catchup_boosts"], 1)
            self.assertFalse(os.path.exists(os.path.join(d, "watch.jsonl")))

    def test_summarize_empty_rows_keeps_numbers(self):
        s = nyc.summarize([], LINES, DRIVE)                    # (what the flag passes: no crash)
        self.assertEqual(s["polls_moving"], 0)

    def test_without_flag_unchanged(self):
        with tempfile.TemporaryDirectory() as out:
            s, d = run_main(out, [], FakeWatch)
            self.assertEqual((len(FakeWatch.made), len(FakeWatch.started), len(FakeWatch.stopped),
                              len(FakeWatch.joined)), (1, 1, 1, 1))
            expect = nyc.summarize(ROWS, LINES, DRIVE)
            expect.update(label="uptown_100mph", mph=100.0, route="uptown", cold=False)
            self.assertIs(s.pop("watch"), True)                # the only additions: "watch" and "drive_exit"
            self.assertEqual(s.pop("drive_exit"), 3)
            s.pop("wall_s")
            self.assertEqual(s, expect)


if __name__ == "__main__":
    unittest.main()
