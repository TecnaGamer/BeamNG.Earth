"""The exit while a daemon thread waits for the network (the cloud switch's refresh, a dataset's download): no Rust
frame may be on that thread then. fast.py's exit hook waits up to EXIT_WAIT_S for threads running Python on top of a
kernel, and a request that ended just after that wait was unwound through the kernel's frames: with the requests made
from Rust, the packaged app's Python 3.12 left 3 s late, and crashed (SIGABRT, SIGSEGV) when the answer came at 3.31 s
(PRs 2160 and 2145, 2026-12-27). Each case is a child process whose request is still open when its main thread ends.
Python 3.14 registers no hook, so the child runs it itself there: the wait shows the frames on every version."""
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
import fast  # noqa: E402

CHILD = textwrap.dedent("""
    import sys, threading, time
    sys.path.insert(0, {server!r})
    import fast, cdn, netfetch, pagesdata
    case, wait, cache = {case!r}, {wait!r}, {cache!r}
    asked = threading.Event()

    class Net:
        offline = False

        def get(self, url, **kw):
            if case.startswith("pages") and "data.example" in url:
                raise OSError("the data host is down")
            asked.set()
            time.sleep(wait)
            raise OSError("too late")

    net = Net()

    def manifest():
        m = pagesdata.Manifest(cache, net, "a", base="https://pages.example/a")
        m.data, m.built, m.any_build = "https://data.example/a", "b1", case == "pages_any"
        return m

    def fetch_data():
        return pagesdata.fetch_data(net, "https://data.example/a", "https://pages.example/a", "x")

    run = {{
        "clouds": lambda: cdn._refresh_clouds(net, cache),
        "switch": lambda: cdn.switch(net, cache),
        "chain": lambda: cdn.chain(("usgs",), net, cache),
        "dem_release": lambda: cdn.dem_release(net, cache),
        "decisions_on": lambda: cdn.decisions_on(net, cache),
        "lidarz_on": lambda: cdn.lidarz_on(net, cache),
        "snowpack_version": lambda: cdn.snowpack_version(net, cache),
        "bnwt_base": lambda: cdn.bnwt_base(net, cache, "r"),
        "cip_build": lambda: cdn.cip_build(net, cache, "r"),
        "data": lambda: manifest().fetch("x"),
        "pages": lambda: manifest().fetch("x"),
        "pages_any": lambda: manifest().fetch("x"),
        "data_plain": fetch_data,
        "pages_plain": fetch_data,
    }}[case]
    threading.Thread(target=run, daemon=True).start()
    if not asked.wait(30):
        sys.exit("no request")
    time.sleep(0.3)
    print("exit", time.monotonic(), flush=True)
    if sys.version_info >= (3, 14):
        fast._exit_hook()
""")
CASES = ("clouds", "switch", "chain", "dem_release", "decisions_on", "lidarz_on", "snowpack_version", "bnwt_base",
         "cip_build", "data", "pages", "pages_any", "data_plain", "pages_plain")


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 622, "needs earthfast 622 (begin_exit)")
class ExitDuringARequestTest(unittest.TestCase):

    def run_child(self, case, wait):
        with tempfile.TemporaryDirectory() as cache:
            code = CHILD.format(server=str(SERVER), case=case, wait=wait, cache=cache)
            p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=90,
                               env=dict(os.environ, PYTHONFAULTHANDLER="1"))
            ended = time.monotonic()
        self.assertEqual(p.returncode, 0, (case, p.stderr[-2000:]))
        word, at = p.stdout.split()[:2]
        self.assertEqual(word, "exit")
        return ended - float(at)

    def test_the_exit_does_not_wait_for_a_request(self):
        for case in CASES:
            with self.subTest(case=case):
                self.assertLess(self.run_child(case, 30.0), fast.EXIT_WAIT_S - 0.5)

    def test_a_request_ending_just_after_the_exit_wait(self):
        """The two found crashing on 3.12: the answer 3.31 s after the question."""
        for case in ("clouds", "data"):
            with self.subTest(case=case):
                self.run_child(case, 3.31)


if __name__ == "__main__":
    unittest.main()
