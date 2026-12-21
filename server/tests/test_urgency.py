"""urgency/core.rs: background jobs wait to start while urgent work runs (MAX_HOLD_S at most each), not otherwise."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from earthd import urgencymod as urgency  # noqa: E402


class UrgencyTest(unittest.TestCase):
    def test_no_wait_when_idle(self):
        self.assertEqual(urgency.wait_turn(), 0.0)

    def test_nested_exception_leaves_outer_scope_busy(self):
        with urgency.urgent():
            with self.assertRaisesRegex(ValueError, "nested"):
                with urgency.urgent():
                    raise ValueError("nested")
            self.assertTrue(urgency.busy())
        self.assertFalse(urgency.busy())

    def test_waits_until_urgent_done(self):
        started = threading.Event()

        def work():
            with urgency.urgent():
                started.set()
                time.sleep(0.3)
        t = threading.Thread(target=work)
        t.start()
        self.assertTrue(started.wait(2.0))
        w = urgency.wait_turn(2.0)
        self.assertFalse(urgency.busy(), "started only after the urgent work")
        self.assertGreater(w, 0.15)
        t.join()

    def test_wait_capped(self):
        with urgency.urgent():
            t0 = time.perf_counter()
            urgency.wait_turn(0.2)
            self.assertLess(time.perf_counter() - t0, 0.5, "a background job never waits past its cap")


if __name__ == "__main__":
    unittest.main()
