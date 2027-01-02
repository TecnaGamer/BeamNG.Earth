"""A cell's plans waited for by several processes at once (plancache.claim, xproc._Long): a planner at work is waited
for, one that died, hangs or takes too long is replaced by exactly one of its waiters, and no wait is endless. With real
processes and short limits."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import plancache  # noqa: E402
import xproc  # noqa: E402

A, B = (14, 4000, 6000), (14, 4001, 6000)
# (WAIT_S and the rest in the real ones' order; the fresh limit and the CPU window well over a loaded machine's hiccups)
LIMITS = {"plancache": {"WAIT_S": 0.5, "LIVE_WAIT_S": 4.0, "LIVE_BUSY_S": 60.0, "LIVE_MAX_S": 90.0},
          "xproc": {"HEARTBEAT_S": 0.1, "LIVE_FRESH_S": 30.0, "BUSY_WINDOW_S": 3.0, "BUSY_SAMPLE_S": 0.2,
                    "ALIVE_RECHECK_S": 0.2}}

# One server process: claims its cells (each on its own thread when there are two: the second while the first is held),
# notes what came of it, and plans as told: "spin" (uses CPU) or "hang" (none) until the file finish-NAME
# is there. Notes too each holder it waits for ("holder", its pid) and when it waits on past LIVE_WAIT_S ("past").
CHILD = r"""
import json, os, sys, threading, time
a = json.loads(sys.argv[1])
sys.path.insert(0, a["server"])
import plancache, xproc
for mod, vals in a["limits"].items():
    for k, v in vals.items():
        setattr(sys.modules[mod], k, v)
at = lambda name: os.path.join(a["dir"], name)
def note(*what):
    with open(at("log"), "a", encoding="utf-8") as f:
        f.write(json.dumps([os.getpid(), time.time(), *what]) + "\n")
def until(name, spin=False):
    end = time.monotonic() + 100
    while not os.path.exists(at(name)) and time.monotonic() < end:
        if not spin:
            time.sleep(0.02)
c = plancache.PlanCache(a["dir"], "s")
class Long(xproc._Long):
    past = False
    def holder(self, token, h):
        was = self.token
        super().holder(token, h)
        if self.token != was:
            note("holder", h[2])
    def step(self, lock, pid):
        got = super().step(lock, pid)
        if got == "wait" and not self.past and time.monotonic() - self.since > self.live_s:
            self.past = True
            note("past")
        return got
xproc._Long = Long
def cell(key, how, inner=None):
    got, mine = c.claim(key)
    note("read" if got is not None else "mine" if mine else "beside", key)
    if got is not None:
        return
    if inner is not None:                   # (its other thread waits for the other process's cell)
        until("both")
        t = threading.Thread(target=cell, args=(inner, "quick"))
        t.start(); t.join()
    if how != "quick":
        until("finish-" + a["name"], how == "spin")
    c.store(key, [], [], [], [])
    if mine:
        c.release(key)
    note("stored", key)
if a.get("burn"):
    threading.Thread(target=until, args=("never", True), daemon=True).start()
print(os.getpid(), flush=True)
until("go-" + a["name"])
cell(tuple(a["key"]), a["how"], tuple(a["inner"]) if a.get("inner") else None)
note("end", a["key"])
"""


class TakeOverTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        run = mock.patch.dict(os.environ, {plancache.RUN_ENV: "t"})     # (the children's run folder, here too)
        run.start()
        self.addCleanup(run.stop)
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ps = []
        self.addCleanup(self._end)

    def _end(self):
        for p in self.ps:
            if p.poll() is None:
                p.kill()
            p.wait(30)
            p.stdout.close()

    def start(self, name, how="quick", key=A, limits=None, **kw):
        lim = {m: dict(v, **(limits or {}).get(m, {})) for m, v in LIMITS.items()}
        env = dict(os.environ, **{plancache.RUN_ENV: "t", xproc.WAIT_ENV: os.path.join(self.dir, "waits")})
        arg = json.dumps(dict(kw, server=os.path.dirname(xproc.__file__), dir=self.dir, name=name, how=how, key=key,
                              limits=lim))
        p = subprocess.Popen([sys.executable, "-B", "-c", CHILD, arg], stdout=subprocess.PIPE, text=True, env=env)
        self.ps.append(p)
        p.told = int(p.stdout.readline())       # (ready; its own pid: a venv's python.exe on Windows is a launcher)
        return p

    def touch(self, name):
        open(os.path.join(self.dir, name), "w").close()

    def log(self, *what):
        try:
            with open(os.path.join(self.dir, "log"), encoding="utf-8") as f:
                rows = [json.loads(ln) for ln in f.read().split("\n")[:-1]]
        except FileNotFoundError:
            return []
        return [r for r in rows if not what or r[2] in what]

    def until(self, ok, s=60.0):
        end = time.monotonic() + s
        while not ok():
            self.assertLess(time.monotonic(), end, self.log())
            time.sleep(0.02)

    def crowd(self, how, n=4, limits=None, waiter="quick"):
        """A maker of cell A (how) that has its claim, and n waiters started behind it."""
        m = self.start("maker", how, limits=limits)
        ws = [self.start(f"w{i}", waiter, limits=limits) for i in range(n)]
        self.touch("go-maker")
        self.until(lambda: self.log("mine"))
        for i in range(n):
            self.touch(f"go-w{i}")
        return m, ws

    def ended(self, ps, s=60.0):
        for p in ps:
            p.wait(s)
        pids = {p.told for p in ps}
        return [r for r in self.log("read", "mine", "beside") if r[0] in pids]

    def lock(self):
        return plancache.PlanCache(self.dir, "s")._path(A) + ".lock"

    def test_a_slow_planner_at_work_is_waited_for(self):
        m, ws = self.crowd("spin")
        self.until(lambda: len(self.log("past", "mine", "beside")) >= 5)
        self.assertEqual([r[0] for r in self.log("mine", "beside")], [m.told], "one maker, past LIVE_WAIT_S")
        self.touch("finish-maker")
        self.assertEqual([r[2] for r in self.ended(ws)], ["read"] * 4)

    def test_a_killed_planner_is_replaced_by_one(self):
        m, ws = self.crowd("spin")
        time.sleep(1.0)
        os.kill(m.told, signal.SIGTERM)         # (Windows: TerminateProcess)
        m.wait(30)
        self.assertEqual(sorted(r[2] for r in self.ended(ws)), ["mine"] + ["read"] * 3)

    def test_a_hung_planner_is_replaced_by_one(self):
        """Its heartbeat goes on (its own thread's), its process uses no CPU. The new planner is at work when the old
        one comes back after all: the release of that one leaves the new one's claim."""
        m, ws = self.crowd("hang", waiter="spin")
        self.until(lambda: len(self.log("mine", "beside")) > 1)
        new = self.log("mine", "beside")[1][0]
        self.until(lambda: len([r for r in self.log("holder") if r[3] == new]) == 3)
        self.assertEqual([r[2] for r in self.log("mine", "beside")], ["mine"] * 2, "one waiter alone")
        self.assertEqual(xproc._holder(self.lock())[2], new)
        self.touch("finish-maker")
        m.wait(60)
        self.assertEqual(xproc._holder(self.lock())[2], new, "not removed by the old one's release")
        for i in range(4):
            self.touch(f"finish-w{i}")
        self.assertEqual(sorted(r[2] for r in self.ended(ws)), ["mine"] + ["read"] * 3)
        self.assertFalse(os.path.exists(self.lock()))

    @unittest.skipIf(os.name == "nt", "no SIGSTOP")
    def test_a_stopped_planner_is_replaced_by_one(self):
        """Its process alive, its lock no longer kept fresh: each waiter planned beside it."""
        m, ws = self.crowd("spin", limits={"xproc": {"LIVE_FRESH_S": 3.0}})
        os.kill(m.told, signal.SIGSTOP)
        try:
            self.assertEqual(sorted(r[2] for r in self.ended(ws)), ["mine"] + ["read"] * 3)
        finally:
            os.kill(m.told, signal.SIGKILL)

    def test_a_planner_too_long_at_it_is_replaced_by_one(self):
        """Busy without end (or hung in a process busy with other things): LIVE_BUSY_S."""
        m, ws = self.crowd("spin", limits={"plancache": {"LIVE_BUSY_S": 7.0}})
        self.assertEqual(sorted(r[2] for r in self.ended(ws)), ["mine"] + ["read"] * 3)

    def test_no_wait_goes_past_the_last_limit(self):
        """LIVE_MAX_S ends every wait, here before any taking over (its new holders: StepTest)."""
        self.crowd("hang", n=3, limits={"plancache": {"LIVE_MAX_S": 3.0}}, waiter="hang")
        self.until(lambda: len(self.log("mine", "beside")) == 4)
        self.assertEqual(sorted(r[2] for r in self.log("mine", "beside")), ["beside"] * 3 + ["mine"])

    def test_a_less_urgent_new_planner_is_replaced_by_one(self):
        """The holder waited for is followed by a less urgent one (a far worker took over): every more urgent waiter
        planned beside that one at once."""
        lock = xproc.where(self.lock())
        os.makedirs(os.path.dirname(lock), exist_ok=True)

        def held(niceness, token):
            with open(lock + ".new", "w") as f:
                f.write("1 %d %d %s" % (niceness, os.getpid(), token))

            def put():
                try:
                    os.replace(lock + ".new", lock)
                    return True
                except PermissionError:         # (Windows: a waiter reads it now)
                    return False
            self.until(put)
        held(0, "a")
        ws = [self.start(f"w{i}", "spin") for i in range(3)]
        for i in range(3):
            self.touch(f"go-w{i}")
        self.until(lambda: len(self.log("holder")) == 3)
        held(10, "b")
        self.until(lambda: self.log("mine", "beside"))
        new = self.log("mine", "beside")[0][0]
        self.until(lambda: len([r for r in self.log("holder") if r[3] == new]) == 2)
        for i in range(3):
            self.touch(f"finish-w{i}")
        self.assertEqual(sorted(r[2] for r in self.ended(ws)), ["mine", "read", "read"])

    def test_two_cells_waited_for_crosswise(self):
        """Each process plans one cell while a thread of it waits for the other's: both busy with other work, so CPU
        says nothing. Ended at LIVE_WAIT_S, long before LIVE_BUSY_S."""
        ps = [self.start("p", key=A, inner=B, burn=True), self.start("q", key=B, inner=A, burn=True)]
        self.touch("go-p")
        self.touch("go-q")
        self.until(lambda: len(self.log("mine")) == 2)
        t0 = time.monotonic()
        self.touch("both")
        self.until(lambda: len(self.log("end")) == 2, 40.0)
        self.assertLess(time.monotonic() - t0, 30.0)
        self.assertNotIn("beside", [r[2] for r in self.log()])
        self.assertEqual(len(ps), 2)


class StepTest(unittest.TestCase):
    """xproc._Long's decisions, without waiting."""

    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.lock = os.path.join(d, "x.lock")
        open(self.lock, "w").close()
        getattr(xproc._MINE, "held", set()).clear()
        self.long = xproc._Long(0.0, 240.0, 360.0, 480.0)
        self.long.holder("t", (1, 0, 77))
        self.cpu = 0.0
        import pools
        for p in (mock.patch.object(pools, "process_cpu_s", lambda pid: self.cpu),
                  mock.patch.object(xproc, "_waits_for", lambda a, b: False)):
            p.start()
            self.addCleanup(p.stop)

    def run_to(self, end, use=0.0, start=91.0):
        """The first step that is not "wait" as (s, step), looked at every second; use: CPU s a second."""
        t = start
        while t <= end:
            self.cpu += use
            with mock.patch.object(xproc.time, "monotonic", lambda: t):
                got = self.long.step(self.lock, 77)
            if got != "wait":
                return t, got
            t += 1.0
        return None

    def test_rank_and_token_are_of_one_reading(self):
        """Read apart, a takeover in between gave the old holder's rank with the new one's token: an urgent waiter
        then robbed one as urgent as itself."""
        with open(self.lock, "w") as fh:
            fh.write("1 10 77 far")
        real, n = open, []

        def once_then_robbed(path, *a, **k):
            if os.fspath(path) != self.lock:
                return real(path, *a, **k)
            n.append(path)
            if len(n) == 2:
                with real(self.lock, "w") as fh:
                    fh.write("1 0 78 near")
            return real(path, *a, **k)
        with mock.patch("builtins.open", once_then_robbed):
            self.assertEqual(xproc._look_at(self.lock), ((1, 10, 77), "far"))
        self.assertEqual(len(n), 1)
        for text, want in (("", (None, None)), ("1 0", ((1, 0, None), None)), ("x y z t", (None, "t"))):
            with open(self.lock, "w") as fh:
                fh.write(text)
            self.assertEqual(xproc._look_at(self.lock), want)
            self.assertEqual((xproc._holder_at(self.lock), xproc._token_at(self.lock)), want)

    def test_limits(self):
        self.assertEqual(self.run_to(900, 0.0), (241.0, "over"))

    def test_busy(self):
        self.assertEqual(self.run_to(900, 0.2), (361.0, "over"))

    def test_hangs_later(self):
        self.assertIsNone(self.run_to(300, 0.2))
        t, got = self.run_to(900, 0.0, 301.0)
        self.assertEqual(got, "over")
        self.assertLess(t, 360.0)

    def test_cpu_not_known(self):
        import pools
        with mock.patch.object(pools, "process_cpu_s", lambda pid: None):
            self.assertEqual(self.run_to(900), (241.0, "over"))

    def test_clock_set_back_or_forward(self):
        """Back: the lock's time lies in the future, always fresh; a hung holder is seen by its CPU. Forward: every
        lock looks old until its next touch: one waiter takes over (take does at once past STALE_S)."""
        t = time.time() + 86400
        os.utime(self.lock, (t, t))
        self.assertEqual(self.run_to(900, 0.0), (241.0, "over"))
        t = time.time() - 86400
        os.utime(self.lock, (t, t))
        self.assertEqual(self.run_to(900, 0.0), (91.0, "over"))

    def test_a_new_holder_has_its_own_time_within_the_last_limit(self):
        with mock.patch.object(xproc.time, "monotonic", lambda: 241.0):
            self.long.holder("new", (1, 0, 77))
        self.assertEqual(self.run_to(900, 0.2, 242.0), (481.0, "own"))

    def test_a_less_urgent_waiter_takes_over_later(self):
        with mock.patch.object(xproc, "PRIORITY", 10):
            self.assertEqual(self.run_to(900, 0.0), (251.0, "over"))

    def test_the_lock_taken_over_says_its_takers_own_rank(self):
        """The old holder's, a nice-10 process's work looked as urgent as a terrain block's, whose process waited."""
        with open(self.lock, "w") as f:
            f.write("1 0 77 t")
        self.addCleanup(xproc.release, self.lock)
        with mock.patch.object(xproc, "PRIORITY", 10):
            self.assertFalse(xproc._take(self.lock, "demand", over="another"))
            self.assertTrue(xproc._take(self.lock, "demand", over="t"))
        self.assertEqual(xproc._holder_at(self.lock), (1, 10, os.getpid()))

    def test_a_suspended_pc(self):
        """Windows' monotonic clock goes on meanwhile: that time is not the holder's."""
        self.assertIsNone(self.run_to(100, 0.2))
        self.long.slept(3600.0)
        self.assertEqual(self.run_to(9999, 0.2, 3701.0), (3961.0, "over"))

    def test_a_thread_with_a_claim_of_its_own_waits_no_longer(self):
        with mock.patch.object(xproc, "holds_none", lambda: False):
            self.assertEqual(self.run_to(900, 0.2), (91.0, "own"))

    def test_the_last_limit_is_before_the_road_pools(self):
        import earthd
        import pools
        self.assertLess(plancache.LIVE_WAIT_S, plancache.LIVE_BUSY_S)
        self.assertLess(plancache.LIVE_BUSY_S, plancache.LIVE_MAX_S)
        # (a job that plans the cell itself after the longest wait has as long for it as a planner at work is given)
        self.assertLessEqual(plancache.LIVE_MAX_S + plancache.LIVE_BUSY_S,
                             pools.HUNG_CEILING_X * earthd.ROAD_TILE_TIMEOUT_S)

    def test_the_road_pools_jobs_are_waited_for_while_it_is_at_work(self):
        """Older tiles' rebuilds and the saved areas' roads were given up on at 300 s, their workers waiting on. Signs
        keep the 300 s: their job does not notice that the player has left."""
        import earthd
        s = mock.MagicMock(fast_pool=None)
        s.geo_rules.return_value = (False, False, 0.0, None, None, 15)
        s.root = "x"
        with mock.patch.object(earthd.poolsmod, "result_running", return_value=None) as run, \
                mock.patch.object(earthd.Server, "wear_arg", lambda *a, **k: None):
            for call in (lambda: earthd.Server._signs_in_pool(s, 1, s.anchor, 0, 0),
                         lambda: earthd.Server.stale_prebuild(s, s.anchor, 0, 0),
                         lambda: earthd.Server.prebuild_geo(s, 0, 0)):
                call()
        self.assertEqual([c.kwargs.get("pool") for c in run.call_args_list], [None, s.road_pool, s.road_pool])


if __name__ == "__main__":
    unittest.main()
