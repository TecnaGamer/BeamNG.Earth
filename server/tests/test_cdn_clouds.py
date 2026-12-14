"""cdn.json's {"radar": {"clouds": true}} read by the companion connection's pose check (cdn.clouds_on) for as long as a
session lasts: the copy on disk at any age (stale-if-error, as switch() for every other switch), refreshed through
switch() in a background thread once past SWITCH_TTL_S, never waiting for the net; missing or malformed is off."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cdn  # noqa: E402
import netfetch  # noqa: E402


class Resp:
    def __init__(self, body):
        self.body = body


class Net:
    """The switch's host: serves `doc`, or fails while down; can hold a request until released."""
    def __init__(self, doc=None, down=False, hold=False):
        self.doc, self.down, self.asked = doc, down, 0
        self.gate = threading.Event()
        if not hold:
            self.gate.set()

    def get(self, url, kind="demand", **kw):
        self.asked += 1
        self.gate.wait(5)
        if self.down:
            raise OSError("down")
        return Resp(json.dumps(self.doc).encode())


class CloudsOn(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = temp.name
        os.makedirs(os.path.join(self.cache, "cdn"))
        self.path = os.path.join(self.cache, "cdn", "cdn.json")
        for name, value in (("_clouds", {"lock": threading.Lock(), "thread": None, "next": 0.0}),
                            ("_refresh", {"lock": threading.Lock(),
                                          "backoff": netfetch.Backoff(cdn.SWITCH_TTL_S / 6, cdn.SWITCH_TTL_S)})):
            p = mock.patch.object(cdn, name, value)
            p.start()
            self.addCleanup(p.stop)

    def keep(self, doc, age):
        Path(self.path).write_text(json.dumps(doc) if not isinstance(doc, str) else doc)
        t = time.time() - age
        os.utime(self.path, (t, t))

    def settle(self):
        t = cdn._clouds["thread"]
        if t is not None:
            t.join(5)
            self.assertFalse(t.is_alive())

    def test_values(self):
        for doc, want in (({"radar": {"clouds": True}}, True), ({"radar": {"clouds": False}}, False),
                          ({"radar": {"clouds": 1}}, False), ({"radar": {"clouds": "true"}}, False),
                          ({"radar": []}, False), ({}, False), ("{bad json", False), ("[1, 2]", False)):
            with self.subTest(doc=doc):
                self.keep(doc, 0)
                self.assertEqual(cdn.clouds_on(self.cache), want)
        os.remove(self.path)
        self.assertFalse(cdn.clouds_on(self.cache))
        self.assertFalse(cdn.clouds_on(None))

    def test_stale_copy_still_counts(self):
        """An hour into a session (the copy past SWITCH_TTL_S, nothing refreshed it): still on, not stock clouds."""
        self.keep({"radar": {"clouds": True}}, cdn.SWITCH_TTL_S + 60)
        self.assertTrue(cdn.clouds_on(self.cache))
        self.keep({"radar": {"clouds": True}}, 30 * 86400)
        self.assertTrue(cdn.clouds_on(self.cache))

    def test_fresh_copy_asks_nothing(self):
        net = Net({"radar": {"clouds": False}})
        self.keep({"radar": {"clouds": True}}, 60)
        self.assertTrue(cdn.clouds_on(self.cache, net))
        self.settle()
        self.assertEqual(net.asked, 0)
        self.assertIsNone(cdn._clouds["thread"])

    def test_stale_copy_refreshed_in_the_background(self):
        """Past the TTL: switch() refreshes it in a thread (the caller does not wait), the next check reads it."""
        net = Net({"radar": {"clouds": False}}, hold=True)
        self.keep({"radar": {"clouds": True}}, cdn.SWITCH_TTL_S + 60)
        t0 = time.monotonic()
        self.assertTrue(cdn.clouds_on(self.cache, net))        # (the old copy, at once)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(cdn.clouds_on(self.cache, net))        # (one refresh at a time)
        net.gate.set()
        self.settle()
        self.assertEqual(net.asked, 1)
        self.assertFalse(cdn.clouds_on(self.cache, net))       # (the kill switch reached the session)
        self.settle()
        self.assertEqual(net.asked, 1)                          # (fresh again: not asked)

    def test_stale_if_error_with_backoff(self):
        """The host down: the old copy keeps counting, and the net is not asked again before the backoff."""
        net = Net(down=True)
        self.keep({"radar": {"clouds": True}}, cdn.SWITCH_TTL_S + 60)
        for _ in range(5):
            self.assertTrue(cdn.clouds_on(self.cache, net))
            self.settle()
        self.assertEqual(net.asked, 1)
        with mock.patch.object(time, "monotonic", return_value=time.monotonic() + cdn.CLOUDS_RETRY_S + 1):
            self.assertTrue(cdn.clouds_on(self.cache, net))
            self.settle()
        # (past the retry interval, switch()'s backoff base: asked once more, still down, the old copy still counts)
        self.assertEqual(net.asked, 2)
        self.assertTrue(cdn.clouds_on(self.cache))

    def test_missing_copy_retries_rarely(self):
        """No copy and no host: off, and the host asked at most every CLOUDS_RETRY_S (switch() has no backoff then)."""
        net = Net(down=True)
        for _ in range(5):
            self.assertFalse(cdn.clouds_on(self.cache, net))
            self.settle()
        self.assertEqual(net.asked, 1)
        net.down, net.doc = False, {"radar": {"clouds": True}}
        with mock.patch.object(time, "monotonic", return_value=time.monotonic() + cdn.CLOUDS_RETRY_S + 1):
            cdn.clouds_on(self.cache, net)
            self.settle()
        self.assertEqual(net.asked, 2)
        self.assertTrue(cdn.clouds_on(self.cache, net))


if __name__ == "__main__":
    unittest.main(verbosity=2)
