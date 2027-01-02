"""earthd.Server._quick_once: a block's stand-in photo is made once, whoever asks (2026-11-02: up to 5 of one block)."""
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402


class QuickOnceTest(unittest.TestCase):
    def server(self):
        d = tempfile.mkdtemp()
        return types.SimpleNamespace(out_dir=d, quick_lock=threading.Lock(), quick_made={}, quick_running={})

    def test_made_once(self):
        s, anchor, made = self.server(), types.SimpleNamespace(id=3), []

        def make():
            made.append(1)
            time.sleep(0.3)
            open(os.path.join(s.out_dir, "q.png"), "w").close()
            return "q.png"
        got = []
        ts = [threading.Thread(target=lambda: got.append(earthd.Server._quick_once(s, anchor, 1.0, 2.0, make)))
              for _ in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(got, ["q.png"] * 3)
        self.assertEqual(earthd.Server._quick_once(s, anchor, 1.0, 2.0, make), "q.png")
        self.assertEqual(len(made), 1)
        os.remove(os.path.join(s.out_dir, "q.png"))     # (its file gone: made again)
        self.assertEqual(earthd.Server._quick_once(s, anchor, 1.0, 2.0, make), "q.png")
        self.assertEqual(len(made), 2)

    def test_its_snow_is_noted_before_it_is_handed_out(self):
        """The generation from before it is made (the snow changes meanwhile), there when a waiter gets the name; what ice it
        shows is not known."""
        s, anchor, seen = self.server(), types.SimpleNamespace(id=3), []
        s.snow_gen = 4

        def make():
            s.quick_running[3, 1.0, 2.0].add_done_callback(lambda _f: seen.append(dict(s.base_snow_gens)))
            s.snow_gen = 5
            return "q.png"
        self.assertEqual(earthd.Server._quick_once(s, anchor, 1.0, 2.0, make), "q.png")
        self.assertEqual(seen, [{"q.png": (4, None)}])

    def test_none_and_errors_not_kept(self):
        s, anchor = self.server(), types.SimpleNamespace(id=3)
        self.assertIsNone(earthd.Server._quick_once(s, anchor, 0.0, 0.0, lambda: None))
        with self.assertRaises(ValueError):
            earthd.Server._quick_once(s, anchor, 0.0, 0.0, lambda: (_ for _ in ()).throw(ValueError("x")))
        self.assertEqual(s.quick_made, {})
        self.assertEqual(s.quick_running, {})
        self.assertFalse(hasattr(s, "base_snow_gens"))

    def test_a_failure_reaches_those_waiting_as_none(self):
        """The first caller gets its own error, the two waiting for it nothing; the next call makes the photo."""
        s, anchor = self.server(), types.SimpleNamespace(id=3)
        begun, fail, waiting, got = threading.Event(), threading.Event(), threading.Semaphore(0), {}

        class Running(dict):                # (says when a caller has found the photo being made)
            def get(self, key, default=None):
                found = super().get(key, default)
                if found is not None:
                    waiting.release()
                return found
        s.quick_running = Running()

        def make():
            begun.set()
            fail.wait(10)
            raise ValueError("no photo")

        def ask(name, make):
            try:
                got[name] = earthd.Server._quick_once(s, anchor, 1.0, 2.0, make)
            except ValueError as error:
                got[name] = str(error)
        first = threading.Thread(target=ask, args=("first", make))
        first.start()
        self.assertTrue(begun.wait(10))
        others = [threading.Thread(target=ask, args=(n, lambda: self.fail("made twice"))) for n in (1, 2)]
        for t in others:
            t.start()
        for _ in others:
            self.assertTrue(waiting.acquire(timeout=10))
        self.assertEqual(got, {}, "all three are still waiting")
        fail.set()
        for t in (first, *others):
            t.join(10)
        self.assertEqual(got, {"first": "no photo", 1: None, 2: None})
        self.assertEqual((s.quick_made, dict(s.quick_running)), ({}, {}))
        self.assertEqual(earthd.Server._quick_once(s, anchor, 1.0, 2.0, lambda: "q.png"), "q.png")
        self.assertEqual(s.quick_made, {(3, 1.0, 2.0): "q.png"})

    def test_a_caller_waits_only_so_long(self):
        """Past QUICK_SHARE_WAIT_S a waiting caller goes without; the photo being made is still kept for the next."""
        s, anchor = self.server(), types.SimpleNamespace(id=3)
        begun, go, got = threading.Event(), threading.Event(), []

        def make():
            begun.set()
            go.wait(10)
            open(os.path.join(s.out_dir, "q.png"), "w").close()
            return "q.png"
        first = threading.Thread(target=lambda: got.append(earthd.Server._quick_once(s, anchor, 1.0, 2.0, make)))
        first.start()
        self.assertTrue(begun.wait(10))
        try:
            with mock.patch.object(earthd, "QUICK_SHARE_WAIT_S", 0.05):
                self.assertIsNone(earthd.Server._quick_once(s, anchor, 1.0, 2.0, lambda: self.fail("made twice")))
            self.assertEqual((got, len(s.quick_running)), ([], 1), "the first caller is still at it")
        finally:
            go.set()
            first.join(10)
        self.assertEqual(got, ["q.png"])
        self.assertEqual(earthd.Server._quick_once(s, anchor, 1.0, 2.0, lambda: self.fail("made twice")), "q.png")

    def test_the_names_kept_are_limited(self):
        s, anchor = self.server(), types.SimpleNamespace(id=3)
        with mock.patch.object(earthd, "QUICK_MADE_KEPT", 2):
            for n in range(3):
                earthd.Server._quick_once(s, anchor, float(n), 0.0, lambda: f"{n}.png")
        self.assertEqual(s.quick_made, {(3, 2.0, 0.0): "2.png"}, "emptied at the limit, then the new one")


if __name__ == "__main__":
    unittest.main()
