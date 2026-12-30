"""Source layout identity, retained memory and lock boundaries."""
from concurrent.futures import ThreadPoolExecutor
import gc
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import weakref

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import roadlayoutcache  # noqa: E402
from _plainkernel import PlainKernel  # noqa: E402
from roadlayoutcache import LayoutCache, _size  # noqa: E402


class Cell:
    pass


class LayoutCacheTest(unittest.TestCase):
    def setUp(self):
        self.frame = SimpleNamespace(lat0=42., lon0=-85., h0=0.)
        self.cell = Cell()

    def test_a_layout_is_built_under_no_native_call(self):
        # build() can wait for a land cover download (roads.road_specs -> surface.urban)
        kernel = PlainKernel(road_layout_size=lambda value, seen: 5)
        c = LayoutCache()

        def build():
            kernel.idle('build')
            return ['layout']
        with mock.patch.object(roadlayoutcache, '_ef', return_value=kernel):
            got = c.get(self.frame, [self.cell], 'x', build)
            self.assertIs(c.get(self.frame, [self.cell], 'x', self.fail), got)
        self.assertEqual(kernel.log, ['build', 'road_layout_size'])
        self.assertEqual(c.bytes, 5)

    def test_order_frame_revision_and_variant(self):
        c = LayoutCache()
        a, b = self.cell, Cell()
        def get(cells, epoch=0):
            return c.get(self.frame, cells, (True, epoch), object)
        layout = get([a, None, b])
        a._road_revision = 0
        self.assertIs(get(iter([a, b])), layout)
        self.assertIsNot(get([b, a]), layout)
        self.assertIsNot(get([a, b], 1), layout)
        self.frame.h0 = 1.
        self.assertIsNot(get([a, b]), layout)
        self.frame.h0 = 0.
        a._road_revision = 1
        self.assertIsNot(get([a, b]), layout)

    def test_weak_source_cannot_hit_after_id_reuse(self):
        c = LayoutCache()
        a, b = Cell(), self.cell
        first = c.get(self.frame, [a], 'x', object)
        key, entry = c.entries.popitem()
        source = weakref.ref(a)
        del a
        gc.collect()
        self.assertIsNone(source())
        # Simulate reuse without relying on a particular Python allocator.
        c.entries[(*key[:3], ((id(b), 0),), 'x')] = entry
        self.assertIsNot(c.get(self.frame, [b], 'x', object), first)
        self.assertEqual(c.bytes, _size(first))
        self.assertEqual(len(c.entries), 1)

    def test_size_counts_shared_storage_and_cycles_once(self):
        base = np.arange(2048)
        a, b = base[:3], base[::-2]
        holder = Cell()
        holder.items = [holder, a, a, b]
        objects = (holder, vars(holder), 'items', holder.items, a, b, base)
        expected = sum(map(sys.getsizeof, objects))
        self.assertEqual(_size(holder), expected)
        seen = {id(base)}
        self.assertEqual(_size(holder, seen), expected - sys.getsizeof(base))
        self.assertEqual(_size(holder, seen), 0)
        self.assertEqual(seen, set(map(id, objects)))

    def test_hits_refresh_lru_and_oversized_misses_leave_peers(self):
        c = LayoutCache(max_entries=2, max_bytes=5)
        calls = []
        def get(key, size):
            def charge(value):
                calls.append(key)
                return size
            return c.get(self.frame, [], key, object, charge)
        a = get('a', 2)
        get('b', 1)
        self.assertIs(get('a', 5), a)
        get('c', 2)
        get('d', 6)
        self.assertEqual(calls, list('abcd'))
        self.assertEqual([k[-1] for k in c.entries], ['a', 'c'])
        self.assertEqual(c.bytes, 4)
        get('e', 5)
        self.assertEqual([k[-1] for k in c.entries], ['e'])
        self.assertEqual(c.bytes, 5)

    def test_callbacks_can_reenter_and_fail_without_publishing(self):
        c = LayoutCache()
        def build():
            self.assertFalse(c.lock.locked())
            return c.get(self.frame, [], 0, list)
        def fail(*args):
            self.assertFalse(c.lock.locked())
            raise ValueError('retry')
        with self.assertRaisesRegex(ValueError, 'retry'):
            c.get(self.frame, [], 1, fail)
        with self.assertRaisesRegex(ValueError, 'retry'):
            c.get(self.frame, [], 1, build, fail)
        self.assertEqual(len(c.entries), 1)
        self.assertIs(c.get(self.frame, [], 1, build), build())

    def test_racing_replacement_charged_only_once(self):
        c = LayoutCache()
        gate = threading.Barrier(2, timeout=10)
        def load(n):
            def build():
                gate.wait()
                return n
            return c.get(self.frame, [self.cell], 1, build, int)
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(load, [3, 7])), [3, 7])
        self.assertEqual(len(c.entries), 1)
        self.assertEqual(c.bytes, c.get(self.frame, [self.cell], 1, self.fail))

    def test_weakref_error_releases_lock_and_disabled_cache_skips_refs(self):
        c = LayoutCache()
        with self.assertRaises(TypeError):
            c.get(self.frame, [object()], 1, list)
        self.assertFalse(c.lock.locked())
        c.max_entries = 0
        self.assertEqual(c.get(self.frame, [object()], 1, list), [])
        self.assertFalse(c.entries)
        self.assertEqual(c.bytes, 0)
