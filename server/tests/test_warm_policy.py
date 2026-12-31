"""Background imagery shares the fetch budget with terrain around the car."""
from collections import OrderedDict
import math
import os
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import fast  # noqa: E402
import imagery  # noqa: E402


class Source:
    name = "test"
    lazy = True


class WarmPolicyTest(unittest.TestCase):
    def setUp(self):
        self.src = Source()
        self.im = im = object.__new__(imagery.Imagery)
        im.chain = [self.src]
        im._warm_thread = True  # drive one worker pass synchronously
        im._warm_cv = threading.Condition()
        im._warm_host_wait = {}
        im._warm_failed = OrderedDict()
        im._far_keys = {}
        im._far_warm = {}
        im._far_order = None
        im._count = lambda name: None
        im._warm_done = lambda key: False
        im.lazy_keys = lambda tag, *args: [self.key(tag)]
        enabled = patch.object(imagery, "FAR_LAZY", True)
        enabled.start()
        self.addCleanup(enabled.stop)

    def key(self, x):
        return self.src, 17, x, 0

    def add(self, tag, priority, done=None):
        self.im.far_warm(tag, priority, tag, 0, 0, 512, 256, done)

    def test_equal_priority_and_replacement(self):
        with patch.object(imagery, "FAR_WARM_MAX", 2):
            self.add(1, 4.0)
            self.add(2, 4.0)
            self.add(3, 4.0)
            self.assertEqual(list(self.im._far_warm), [1, 2])
            self.assertEqual(self.im._far_next(1.0), (1, self.key(1)))
            self.add(2, 2.0)
            self.assertEqual(self.im._far_next(1.0), (2, self.key(2)))

    def test_reprioritize_while_observing_cache(self):
        im = self.im
        self.add(1, 0.)
        self.add(2, 1.)
        self.add(3, 8.)
        im._warm_failed[self.key(1)] = (1, 3.)

        def observe(key):
            if key == self.key(1):
                self.add(3, 0.)
            return False

        im._warm_done = observe
        later = []
        self.assertEqual(im._far_next(2., later), (3, self.key(3)))
        self.assertEqual(later, [3.])
        self.assertEqual(im._far_next(3.), (1, self.key(1)))

    def test_callback_can_replace_completed_tag(self):
        im = self.im
        self.add(1, 0., lambda: self.add(1, 1.))
        im._far_keys[1] = (im._far_warm[1], [], [True])
        self.assertEqual(im._far_next(1.), (1, self.key(1)))

    def test_host_deferral_preserves_failure_count(self):
        im = self.im
        with patch.object(imagery.time, "monotonic", return_value=10.):
            im._warm_fail(self.key(1), imagery.ImageryError("deferred", deferred=True))
            self.assertFalse(im._warm_failed)
            self.assertEqual(im._warm_not_before(self.key(2), 10.), 10. + imagery.WARM_DEFERRED_S)
            for _ in imagery.WARM_RETRY_S:
                im._warm_fail(self.key(1), imagery.ImageryError("down", unavailable=True))
        self.assertEqual(im._warm_not_before(self.key(1), 10.), math.inf)
        self.assertIsNone(im._warm_not_before(self.key(1), 10. + imagery.WARM_RETRY_S[-1]))

    def test_drop_oldest_failure_after_refresh(self):
        with patch.object(imagery, "WARM_RETRY_MAX", 2):
            for x in (1, 2, 1, 3):
                self.im._warm_fail(self.key(x), imagery.ImageryError("missing"))
        self.assertEqual(list(self.im._warm_failed), [self.key(1), self.key(3)])

    def test_mixed_install(self):
        imagery.require_warm_policy()
        for name in ("WARM_POLICY_ABI", "warm_order", "warm_failure", "warm_evict", "warm_not_before"):
            with self.subTest(name=name), patch.object(fast._ef, name, 0):
                with self.assertRaises(fast.NativeMissing):
                    imagery.require_warm_policy()
