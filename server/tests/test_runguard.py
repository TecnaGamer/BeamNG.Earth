"""runguard (#568): a test run's crash is a line of its output, never a dialog, and no process outlives its run; the
runner runs a heavy_run module alone; a site pool is no bigger than the free memory holds (#564)."""
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "tools"))
import runguard  # noqa: E402

WIN = os.name == "nt"
GUARDED = "import sys; sys.path.insert(0, %r); import runguard; runguard.guard(); " % HERE


def _alive(pid):
    if WIN:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class CrashNameTest(unittest.TestCase):
    def test_a_crash_is_named_and_an_exit_is_not(self):
        self.assertEqual(runguard.crash_name(0xC0000005), "access violation (0xc0000005)")
        self.assertEqual(runguard.crash_name(-1073740791), "fail fast (abort, stack buffer overrun) (0xc0000409)")
        self.assertEqual(runguard.crash_name(0xC0001234), "crash (0xc0001234)")
        self.assertEqual(runguard.crash_name(3), "abort (0x00000003)")
        for code in (None, 0, 1, 130, -9):
            self.assertIsNone(runguard.crash_name(code), code)


@unittest.skipUnless(WIN, "Windows: its error dialog and job objects")
class GuardTest(unittest.TestCase):
    def test_a_guarded_process_children_crash_without_a_dialog(self):
        # (the error mode is inherited: a child's crash has no dialog, its parent sees its NTSTATUS)
        code = GUARDED + ("import ctypes, subprocess; "
                          "print(ctypes.WinDLL('kernel32').GetErrorMode()); "
                          "p = subprocess.run([sys.executable, '-c', \"import ctypes; "
                          "print(ctypes.WinDLL('kernel32').GetErrorMode(), flush=True); import os; os.abort()\"], "
                          "capture_output=True, text=True); print(p.stdout.strip()); print(p.returncode & 0xFFFFFFFF)")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60).stdout.split()
        mine, child, rc = int(out[0]), int(out[1]), int(out[2])
        for mode in (mine, child):
            self.assertTrue(mode & runguard.SEM_NOGPFAULTERRORBOX, hex(mode))
        self.assertEqual(runguard.crash_name(rc), "fail fast (abort, stack buffer overrun) (0xc0000409)")

    def test_a_guarded_process_children_end_with_it(self):
        # (its child left running when it is killed: the job's last handle closes with it, and the child is killed)
        code = GUARDED + ("import subprocess, time; "
                          "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); "
                          "print(c.pid, flush=True); time.sleep(120)")
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        try:
            child = int(p.stdout.readline())
            self.assertTrue(_alive(child))
        finally:
            subprocess.run(["taskkill", "/F", "/PID", str(p.pid)], capture_output=True)     # (not /T: the parent only)
            p.wait(30)
        t = time.monotonic()
        while _alive(child) and time.monotonic() - t < 20:
            time.sleep(0.5)
        self.assertFalse(_alive(child), "the child outlived its killed parent")


class GateTest(unittest.TestCase):
    def test_a_heavy_module_runs_alone_and_is_not_starved(self):
        import run_tests
        gate, log, lock = run_tests._Gate(), [], threading.Lock()
        running = set()

        def mod(name, alone, secs):
            with gate.turn(alone):
                with lock:
                    running.add(name)
                    log.append(set(running))
                time.sleep(secs)
                with lock:
                    running.discard(name)
        ts = [threading.Thread(target=mod, args=("a", False, 0.3))]
        ts[0].start()
        time.sleep(0.05)
        ts += [threading.Thread(target=mod, args=("heavy", True, 0.2))]
        ts[1].start()
        time.sleep(0.05)
        ts += [threading.Thread(target=mod, args=(n, False, 0.1)) for n in ("b", "c")]
        for t in ts[2:]:
            t.start()
        for t in ts:
            t.join(10)
        self.assertTrue(all(s == {"heavy"} for s in log if "heavy" in s), log)
        # (b and c, come after the heavy one asked, wait for it: it is not starved by modules starting after it)
        self.assertLess(next(i for i, s in enumerate(log) if "heavy" in s),
                        min(i for i, s in enumerate(log) if s & {"b", "c"}), log)

    def test_the_heavy_modules_are_the_ones_marked_heavy_run(self):
        import run_tests
        self.assertTrue(run_tests.heavy("test_drivability"))
        self.assertTrue(run_tests.heavy("test_plan_order.PlanOrderTest"))
        self.assertFalse(run_tests.heavy("test_runguard"))


class SiteJobsTest(unittest.TestCase):
    def test_a_site_pool_is_no_bigger_than_the_free_memory_holds(self):
        import drivability as dv
        per = dv.SITE_COMMIT_GB
        for free, most, want in ((100 * per, 8, 8), (3.5 * per, 8, 3), (0.2 * per, 8, 1), (100 * per, 2, 2)):
            with mock.patch.object(dv.heavylock, "free_gb", return_value=free):
                self.assertEqual(dv.site_jobs(most), want, (free, most))

    def test_the_free_memory_is_read(self):
        import heavylock
        self.assertGreater(heavylock.free_gb(), 0.0)

    def test_a_worker_out_of_memory_is_named(self):
        import drivability as dv
        self.assertTrue(dv._out_of_memory(MemoryError()))
        self.assertTrue(dv._out_of_memory(ImportError("DLL load failed while importing _core: The paging file is too "
                                                      "small for this operation to complete.")))
        self.assertFalse(dv._out_of_memory(ValueError("a site raised")))


if __name__ == "__main__":
    unittest.main()
