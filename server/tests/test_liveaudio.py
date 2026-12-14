"""server/liveaudio.py: the live weather sounds' process plumbing (the mod's 'weather_audio' to a `weathersynth
live-serve` child, its state lines back as 'audio_state'), against a stand-in child (a Python script that speaks the
same lines), and the 'audio_state' messages against server/protocol_table.json. Includes a child that does not read
its stdin for a while (the event loop must never block on it), the retries after a failed start, and the binary
lookup."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveaudio  # noqa: E402

TABLE = json.loads((Path(__file__).resolve().parents[1] / "protocol_table.json").read_text(encoding="utf-8"))

# the stand-in: echoes each input line to a file, says live once per line; {"mode": "die"} exits with a stderr line;
# {"mode": "end"} ends by itself (exit 0: serve.rs after LINGER_S without a Live line); argv[2] seconds of not reading
# stdin at the start (weathersynth opening a slow audio device)
FAKE = r'''
import json, sys, time
log = open(sys.argv[1], "a")
time.sleep(float(sys.argv[2]))
for line in sys.stdin:
    log.write(line); log.flush()
    d = json.loads(line)
    if d.get("mode") == "die":
        sys.stderr.write("no audio device: ALSA said no\n"); sys.stderr.flush()
        sys.exit(3)
    if d.get("mode") == "end":
        log.write("ENDED\n"); log.flush()
        sys.exit(0)
    sys.stdout.write(json.dumps({"state": "live", "latencyMs": 21.5, "underruns": 0}) + "\n"); sys.stdout.flush()
log.write("EOF\n")
'''


class Conn:
    def __init__(self):
        self.sent = []
        self.sent_at = []                   # (monotonic time of each send, taken in the sending thread)
        self.closing = False
        self.cv = threading.Condition()

    def send(self, m):
        with self.cv:
            self.sent_at.append(time.monotonic())
            self.sent.append(m)
            self.cv.notify_all()

    def wait(self, n, timeout=5.0):
        end = time.monotonic() + timeout
        with self.cv:
            while len(self.sent) < n and time.monotonic() < end:
                self.cv.wait(0.05)
        return len(self.sent) >= n

    def states(self, s):
        return [m for m in self.sent if m.get("state") == s]


def check_state(test, m):
    spec = TABLE["server_to_mod"]["audio_state"]["fields"]
    test.assertEqual(m["type"], "audio_state")
    test.assertLessEqual(set(m) - {"type"}, set(spec))
    test.assertIsInstance(m["state"], str)
    if "reason" in m:
        test.assertIsInstance(m["reason"], str)
    if "latencyMs" in m:
        test.assertIsInstance(m["latencyMs"], float)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class LiveAudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = os.path.join(self.tmp.name, "fake_synth.py")
        self.log = os.path.join(self.tmp.name, "lines.log")
        Path(self.fake).write_text(FAKE, encoding="utf-8")
        self.started = []
        self.delay = 0.0
        self.clock = Clock()

        def popen(args, **kw):
            self.started.append(args)
            self.assertEqual(args[1:], ["live-serve"])
            kw.pop("creationflags", None)
            return subprocess.Popen([sys.executable, "-I", self.fake, self.log, str(self.delay)], **kw)

        self.la = liveaudio.LiveAudio(call=lambda fn, *a: fn(*a), binary="weathersynth", popen=popen, clock=self.clock)

    def tearDown(self):
        self.la.stop()
        time.sleep(0.3)
        self.tmp.cleanup()

    def lines(self, n, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if os.path.exists(self.log):
                got = Path(self.log).read_text(encoding="utf-8").splitlines()
                if len(got) >= n:
                    return got
            time.sleep(0.05)
        return Path(self.log).read_text(encoding="utf-8").splitlines() if os.path.exists(self.log) else []

    def test_live_round_trip(self):
        c = Conn()
        msg = {"type": "weather_audio", "mode": "live", "rainMmH": 4.0, "windMs": 3, "shelter": 1, "tunnel": False,
               "cabin": True, "volume": 0.5, "thunderVolume": 0.4, "muted": False, "duck": 1, "t": 1.7e9,
               "synthRain": False, "junk": "dropped",
               "thunders": [{"id": "7@1.000", "at": 6.0, "d": 1715, "kind": "close", "gain": 0.6, "seed": 7,
                             "final": True, "play": False, "x": 1}]}
        self.la.on_message(c, msg)
        self.assertTrue(c.wait(1), "a state line comes back")
        check_state(self, c.sent[0])
        self.assertEqual(c.sent[0], {"type": "audio_state", "state": "live", "latencyMs": 21.5})
        got = json.loads(self.lines(1)[0])
        self.assertNotIn("junk", got)
        self.assertNotIn("type", got)
        self.assertEqual(got["thunders"], [{"id": "7@1.000", "at": 6.0, "d": 1715, "kind": "close", "gain": 0.6,
                                            "seed": 7, "final": True, "play": False}],
                         "play reaches the synth (a final the game plays from its file: the synth must not play it too)")
        self.assertIs(got["synthRain"], False, "synthRain reaches the synth (the game's rain in Live)")
        self.la.on_message(c, dict(msg, rainMmH=5.0, thunders=None))
        self.assertEqual(json.loads(self.lines(2)[1])["rainMmH"], 5.0)
        self.assertEqual(len(self.started), 1, "one child for the session")
        # pre-recorded: the line goes to the child (it falls quiet and lingers), the mod hears 'off'
        self.la.on_message(c, {"type": "weather_audio", "mode": "prerecorded"})
        self.assertEqual(json.loads(self.lines(3)[2])["mode"], "prerecorded")
        self.assertIn({"type": "audio_state", "state": "off"}, c.sent, "the mod told at once (the lingering child's live lines do not matter in Pre-recorded: liveNow needs the setting)")
        self.assertIsNotNone(self.la.proc, "kept for a switch back")
        # and Live again within its linger: the same child (the playtest's restarts were these switches)
        self.la.on_message(c, dict(msg, thunders=None))
        self.assertEqual(json.loads(self.lines(4)[3])["mode"], "live")
        self.assertEqual(len(self.started), 1, "Live / Pre-recorded / Live: one process")

    def test_a_child_that_ends_by_itself(self):
        # (serve.rs: no Live line for LINGER_S, exit 0): no 'failed', no retry wait; the next Live starts another
        c = Conn()
        self.la.on_message(c, {"mode": "live"})
        self.assertTrue(c.wait(1))
        self.la.on_message(c, {"mode": "prerecorded"})
        self.lines(2)
        self.la.queue.put({"mode": "end"})
        self.assertEqual(self.lines(4)[-1], "ENDED")
        end = time.monotonic() + 5
        while self.la.proc is not None and time.monotonic() < end:
            time.sleep(0.02)
        self.assertIsNone(self.la.proc)
        self.assertEqual(c.states("failed"), [], "its own end is not a failure")
        messages = len(c.sent)
        self.la.on_message(c, {"mode": "live"})
        self.assertTrue(c.wait(messages + 1))
        self.assertEqual(len(self.started), 2, "Live later: a new child at once")

    def test_a_child_not_reading_never_blocks(self):
        # (the weather agent's la_block.py: a child that did not read for a while blocked on_message for 6 s)
        self.delay = 3.0
        c = Conn()
        big = {"mode": "live", "rainMmH": 1.0, "pad": "x"}
        thunder = {"id": "keep", "at": 9.0, "d": 900, "kind": "close", "gain": 0.5, "seed": 1, "final": True}
        t0 = time.monotonic()
        for i in range(400):        # (~400 lines of ~100 bytes and more: well over a Windows pipe's 4 KB)
            m = dict(big, t=float(i), volume=0.5, thunders=[thunder] if i == 3 else None)
            self.la.on_message(c, m)
        self.assertLess(time.monotonic() - t0, 0.5, "the event loop never waits on the child")
        self.assertLessEqual(len(self.la.queue.items), liveaudio.QUEUE_MAX)
        got = [json.loads(x) for x in self.lines(liveaudio.QUEUE_MAX, timeout=8.0)]
        ths = [t for g in got for t in (g.get("thunders") or [])]
        self.assertIn("keep", [t["id"] for t in ths], "the dropped line's thunder rode on")
        self.assertEqual(got[-1]["t"], 399.0, "the newest line arrives")

    def test_owner_close_stops(self):
        c = Conn()
        self.la.on_message(c, {"mode": "live"})
        self.assertTrue(c.wait(1))
        self.la.on_close(c)
        self.assertEqual(self.lines(2)[-1], "EOF")
        self.assertIsNone(self.la.proc)

    def test_child_dies_retries_then_files(self):
        c = Conn()
        self.la.on_message(c, {"mode": "die"})          # (not live: nothing starts)
        self.assertEqual(self.started, [])

        def die_once():
            n = len(c.states("failed"))
            self.la.on_message(c, {"mode": "live"})
            self.la.queue.put({"mode": "die"})
            end = time.monotonic() + 5
            while len(c.states("failed")) <= n and time.monotonic() < end:
                time.sleep(0.02)
            return c.states("failed")[-1]

        first = die_once()
        check_state(self, first)
        self.assertEqual(first["state"], "failed")
        self.assertIn("no audio device", first["reason"])
        self.assertIn("5 s", first["reason"])
        n = len(self.started)
        self.la.on_message(c, {"mode": "live"})
        self.assertEqual(len(self.started), n, "not before the retry time")
        self.clock.t += 5.1
        self.assertIn("30 s", die_once()["reason"], "the first retry, then 30 s")
        self.clock.t += 30.1
        last = die_once()
        self.assertNotIn("trying again", last["reason"], "retries used up")
        n = len(self.started)
        self.clock.t += 1000
        self.la.on_message(c, {"mode": "live"})
        self.assertEqual(len(self.started), n, "then the files until the setting changes")
        self.la.on_message(c, {"mode": "prerecorded"})
        messages = len(c.sent)
        self.la.on_message(c, {"mode": "live"})
        self.assertTrue(c.wait(messages + 1))
        self.assertEqual(len(self.started), n + 1, "pre-recorded and back: tried again")
        # live for a minute, then a failure: its retries again
        time.sleep(0.2)
        self.clock.t += liveaudio.LIVE_RESET_S + 1
        self.assertIn("5 s", die_once()["reason"])

    def exited_with_late_stderr(self, stderr_gate):
        """(Proc, joined): a child that has exited (3, stdout at EOF) whose one stderr line comes once
        stderr_gate(joined) returns. joined is set, joined.at its monotonic time, when the stdout reader starts its
        wait for the stderr reader (liveaudio's threading watched here: a thread is known by its target, so a join
        of any other thread, or by any other thread, does not count)."""
        joined = threading.Event()
        joined.at = None

        class Watched(threading.Thread):
            def __init__(s, *a, target=None, **k):
                s.role = getattr(target, "__name__", None)
                super().__init__(*a, target=target, **k)

            def join(s, timeout=None):
                if s.role == "_stderr" and getattr(threading.current_thread(), "role", None) == "_stdout":
                    if joined.at is None:
                        joined.at = time.monotonic()
                    joined.set()
                return super().join(timeout)
        watched = types.ModuleType("threading")
        watched.__dict__.update(threading.__dict__)
        watched.Thread = Watched
        p = mock.patch.object(liveaudio, "threading", watched)
        p.start()
        self.addCleanup(p.stop)

        class Pipe:
            def __init__(s, lines, gate=None):
                s.lines, s.gate = list(lines), gate

            def readline(s):
                if s.lines:
                    if s.gate:
                        s.gate()
                    return s.lines.pop(0)
                return b""

            def close(s):
                pass

        class Proc:
            stdin = mock.Mock(write=lambda data: len(data))     # (a write returns the byte count: _writer slices by it)
            stdout = Pipe([])
            stderr = Pipe([b"no audio device: ALSA said no\n"], lambda: stderr_gate(joined))

            def wait(s, timeout=None):
                return 3
        return Proc, joined

    def start_failing(self, Proc):
        la = liveaudio.LiveAudio(call=lambda fn, *a: fn(*a), binary="weathersynth", clock=self.clock,
                                 popen=lambda *a, **k: Proc())
        self.addCleanup(la.stop)
        c = Conn()
        la.on_message(c, {"mode": "live"})
        return c

    def test_reason_waits_for_late_stderr(self):
        # The child has exited but its last stderr line arrives later (a loaded box): the reason is still the stderr
        # text, not "weathersynth exited (3)". The line comes only once the stdout reader waits for the stderr reader
        # (an event, not a sleep from the start that the scheduling can stretch past the wait: gate 2 of train-1112,
        # 2026-12-05, got "weathersynth exited (3)" from a 0.5 s sleep against the 2 s wait). A reader that does not
        # wait never gets it in time, however its threads are scheduled. The wait is raised here so that no
        # scheduling delay can end it first; its real length (and that it ends) is test_reason_does_not_wait_forever's.
        done = threading.Event()
        self.addCleanup(done.set)

        def gate(joined):
            while not (joined.wait(0.05) or done.is_set()):
                pass
        Proc, joined = self.exited_with_late_stderr(gate)
        with mock.patch.object(liveaudio, "STDERR_JOIN_S", 60.0):
            c = self.start_failing(Proc)
            self.assertTrue(c.wait(1, timeout=60))
        self.assertIn("no audio device", c.states("failed")[-1]["reason"])

    def test_reason_does_not_wait_forever(self):
        # stderr never ends (a grandchild holding the pipe): the reason is the exit code after the stderr wait, not
        # never. The wait's length is a literal here (not STDERR_JOIN_S, which the other test raises), measured from
        # the moment the stdout reader starts it to the moment the reason is sent (both in the product's threads).
        self.assertGreaterEqual(liveaudio.STDERR_JOIN_S, 1.5, "time for a loaded box's last stderr line")
        release = threading.Event()
        self.addCleanup(release.set)
        Proc, joined = self.exited_with_late_stderr(lambda joined: release.wait(120))
        c = self.start_failing(Proc)
        self.assertTrue(c.wait(1, timeout=liveaudio.STDERR_JOIN_S + 30), "the reason never came")
        sent = c.sent_at[0]                 # (when the stdout reader sent it, not when this thread woke)
        self.assertTrue(joined.is_set(), "no wait for the stderr reader")
        self.assertGreaterEqual(sent - joined.at, 1.5, "the stderr wait was cut short")
        self.assertIn("weathersynth exited (3)", c.states("failed")[-1]["reason"])

    def test_oserror_retries(self):
        calls = []

        def popen(args, **kw):
            calls.append(args)
            raise PermissionError(13, "Access is denied")   # (Defender holding a freshly unpacked exe)

        la = liveaudio.LiveAudio(call=lambda fn, *a: fn(*a), binary="weathersynth", popen=popen, clock=self.clock)
        c = Conn()
        la.on_message(c, {"mode": "live"})
        self.assertTrue(c.wait(1))
        self.assertEqual(len(calls), 1)
        self.assertIn("trying again in 5 s", c.sent[-1]["reason"])
        la.on_message(c, {"mode": "live"})
        self.assertEqual(len(calls), 1)
        self.clock.t += 5.1
        la.on_message(c, {"mode": "live"})
        self.assertTrue(c.wait(2))
        self.assertEqual(len(calls), 2)

    def test_no_binary_off_once(self):
        la = liveaudio.LiveAudio(call=lambda fn, *a: fn(*a), binary=lambda: None)
        c = Conn()
        la.on_message(c, {"mode": "live"})
        la.on_message(c, {"mode": "live"})
        self.assertTrue(c.wait(1))
        self.assertEqual(len(c.sent), 1)
        check_state(self, c.sent[0])
        self.assertEqual(c.sent[0]["state"], "off")
        self.assertIn("weathersynth", c.sent[0]["reason"])

    def test_pure(self):
        self.assertIsNone(liveaudio.state_message("not json"))
        self.assertIsNone(liveaudio.state_message('{"x": 1}'))
        self.assertEqual(liveaudio.state_message('{"state": "failed", "reason": "r", "latencyMs": true}'),
                         {"type": "audio_state", "state": "failed", "reason": "r"})
        self.assertEqual(liveaudio.state_message('{"state": "live", "thunderSets": ["recorded", "junk", 3]}'),
                         {"type": "audio_state", "state": "live", "thunderSets": ["recorded"]})
        self.assertEqual(liveaudio.state_message('{"state": "live", "rainSets": ["generated", "generated_b", "recorded", "junk"]}'),
                         {"type": "audio_state", "state": "live", "rainSets": ["generated", "generated_b", "recorded"]})
        self.assertEqual(liveaudio.state_message('{"state": "live", "readyThunders": [["7@1.000", 915.2], ["x"], [3, 1], ["y", true]]}'),
                         {"type": "audio_state", "state": "live", "readyThunders": [["7@1.000", 915.2]]})
        many = {"mode": "live", "thunders": [{"id": str(i)} for i in range(100)] + ["junk"]}
        self.assertEqual(len(liveaudio.clean(many)["thunders"]), liveaudio.MAX_THUNDERS)
        self.assertEqual(set(liveaudio.FIELDS), set(TABLE["mod_to_server"]["weather_audio"]["fields"]))

    def test_line_queue(self):
        q = liveaudio.LineQueue()
        q.put({"t": 1, "thunders": [{"id": "a"}]})
        q.put({"t": 2})
        q.put({"t": 3})
        self.assertEqual(q.dropped, 2)
        self.assertEqual(q.get(), {"t": 3, "thunders": [{"id": "a"}]})
        q.close()
        self.assertIsNone(q.get())

    def test_find_binary_and_exec_bit(self):
        self.assertIsNone(liveaudio.find_binary({"BNE_WEATHERSYNTH": "/nonexistent/weathersynth"}))
        with mock.patch.object(liveaudio, "candidates", return_value=[]):
            self.assertIsNone(liveaudio.find_binary({}), "never PATH")
        if os.name == "nt":
            return
        p = os.path.join(self.tmp.name, liveaudio.EXE)
        Path(p).write_bytes(b"#!/bin/sh\n")
        os.chmod(p, 0o644)
        liveaudio.ensure_exec(p)
        self.assertFalse(os.stat(p).st_mode & stat.S_IXUSR, "not ours: left as it is")
        with mock.patch.object(liveaudio, "candidates", return_value=[p]):
            self.assertEqual(liveaudio.find_binary({}), p)
            liveaudio.ensure_exec(p)
        self.assertTrue(os.stat(p).st_mode & stat.S_IXUSR, "ours (a zip lost the bit): executable again")

    def test_rate_log(self):
        clock = Clock()
        rl = liveaudio.RateLog(n=3, clock=clock)
        with self.assertLogs("liveaudio", "WARNING") as cm:
            for i in range(10):
                rl.line(f"x{i}")
            clock.t += 61
            rl.line("y")
        self.assertEqual([r.getMessage() for r in cm.records],
                         ["weathersynth: x0", "weathersynth: x1", "weathersynth: x2",
                          "weathersynth: 7 more lines left out of the log", "weathersynth: y"])

    def test_child_env(self):
        env = {"LD_LIBRARY_PATH": "/tmp/_MEI/x", "LD_LIBRARY_PATH_ORIG": "/opt/lib", "HOME": "/h"}
        self.assertEqual(liveaudio.child_env(env, frozen=False), env, "a source run: as it is")
        if os.name != "nt":
            self.assertEqual(liveaudio.child_env(env, frozen=True), {"LD_LIBRARY_PATH": "/opt/lib", "HOME": "/h"})
            self.assertEqual(liveaudio.child_env({"LD_LIBRARY_PATH": "/tmp/_MEI/x"}, frozen=True), {},
                             "frozen without an original: none")

    def test_synth_rain_cap_matches_the_game(self):
        # native/weathersynth live.rs caps its rain at the level the game plays its own loops: its copies of
        # ambience.lua RAIN_GAIN / RAIN_LAYERS, weather.lua RAIN_CURVE / PRECIP_OFF and SOURCES.md's loop loudness
        import re
        root = Path(__file__).resolve().parents[2]
        ext = root / "mod/beamng_earth/lua/ge/extensions/beamngEarth"
        amb = (ext / "ambience.lua").read_text(encoding="utf-8")
        wea = (ext / "weather.lua").read_text(encoding="utf-8")
        src = (root / "mod/beamng_earth/levels/beamng_earth/art/sound/weather/SOURCES.md").read_text(encoding="utf-8")
        rs = (root / "native/weathersynth/src/live.rs").read_text(encoding="utf-8")
        num = r"(-?[\d.]+)"

        def pairs(text):
            return [(float(a), float(b)) for a, b in re.findall(r"\(\s*" + num + r"\s*,\s*" + num + r"\s*\)", text)]
        self.assertEqual(float(re.search(r"pub const RAIN_BED_GAIN: f64 = " + num, rs).group(1)),
                         float(re.search(r"\b" + re.search(r"M\.MIX = '(\w+)'", amb).group(1) + r" = \{ rainGain = " + num, amb).group(1)),
                         "live.rs RAIN_BED_GAIN = the rainGain of ambience.lua's M.MIX option")
        layers = re.findall(r"\{ '(\w+)', '(bne_rain_\w+\.ogg)', " + num + r" \}", amb.split("M.RAIN_LAYERS =")[1][:300])
        lufs = {f: float(v) for f, v in re.findall(r"\| (bne_rain_\w+\.ogg) \|[^\n]*\| " + num + r" LUFS \|", src)}
        loops = pairs(re.search(r"pub const RAIN_LOOPS[^=]*= \[(.*?)\];", rs).group(1))
        self.assertEqual(loops, [(float(r), lufs[f]) for _, f, r in layers])
        curve = [(float(a), float(b)) for a, b in re.findall(r"\{ " + num + ", " + num + r" \}",
                                                             re.search(r"M\.RAIN_CURVE = \{(.*)\}", wea).group(1))]
        self.assertEqual(pairs(re.search(r"pub const RAIN_SHARE[^=]*= \[(.*?)\];", rs).group(1)), curve)
        self.assertEqual(float(re.search(r"pub const PRECIP_OFF: f64 = " + num, rs).group(1)),
                         float(re.search(r"M\.PRECIP_OFF = " + num, wea).group(1)))


if __name__ == "__main__":
    unittest.main()
