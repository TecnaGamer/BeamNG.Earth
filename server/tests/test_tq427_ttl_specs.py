"""tq427 S5 (handoffs/tq510/s5-brief.md): the two spec sites that kept by the thread's fault count alone,
roads._cell_memo (bridge / tunnel specs, lane flow -> the layer and _FACTS_MEM) and roads.road_specs (-> the layer,
_FACTS_MEM and the cellfacts "specs" item on disk). A TTL answer (revisit.expires: a remembered miss, imagery's
"nothing there") read inside a build scope only sets the open scopes' until, never revisit.thread_faults, so a value
made on it was kept as clean and handed to every later reader (another copy of the layer, every later process) with
no expiry. The TTL read is put in the real producer (_bridge_specs / _road_specs: the "faulting(real)" pattern of
test_c1_plus); the keep decision and the stores are the real code. The *Ttl tests fail on b3c7f4df7; the Clean tests
are the guards (pass before and after: a clean making is kept and reused, the stored specs bytes unchanged)."""
import hashlib
import os
import sys
import threading
import time
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import revisit  # noqa: E402
import roads  # noqa: E402
from test_admit import Base, own_layer  # noqa: E402

# The clean own_layer's stored road specs (facts.json, sha256) as b3c7f4df7 makes them: the fix changes no clean byte.
# (3971cd80436a0b7a0475dd3740ecbe3b34e7a62e0cdfeec38125dc7e5ffc8dec until the motorway lanes of 3.7 m, GitHub #1785)
GOLDEN_SPECS = "36061b138a146e8eebca95b5a0493361b18b4f1cf7118c6829582a75379acb0b"


def ttl(real, until_s=600.0):
    """real, with a TTL answer read in the calling thread after it (an answer that holds until_s more)."""
    def fn(*a, **k):
        got = real(*a, **k)
        revisit.expires(time.time() + until_s)
        return got
    return fn


def counted(real, n):
    def fn(*a, **k):
        n[0] += 1
        return real(*a, **k)
    return fn


def spec_stores(calls):
    real = roads._facts_store

    def fn(feats, kind, extra, data):
        ok = real(feats, kind, extra, data)
        if kind == "specs":
            calls.append((roads._facts_key(feats, kind, extra), ok))
        return ok
    return fn


def mem_specs():
    return [k for k in list(roads._FACTS_MEM) if isinstance(k, tuple) and len(k) > 1 and k[1] == "specs"]


class CellMemo(Base):
    def make(self, producer):
        lay = own_layer()
        mk = roads._ranges_mem_key(lay.__dict__, "_tunnel_specs")
        self.assertIsNotNone(mk, "the fixture: the layer has a memory key")
        with mock.patch.object(roads, "_bridge_specs", producer):
            with revisit.scope() as b:
                got = roads.tunnel_specs(lay)
        self.assertTrue(any(s is not None for s in got), "the fixture: a tunnel spec made")
        return lay, mk, b, got

    def twin_read(self):
        """A later reader: another copy of the layer (the map data reloaded it), no TTL read of its own."""
        n = [0]
        with mock.patch.object(roads, "_bridge_specs", counted(roads._bridge_specs, n)):
            with revisit.scope() as b2:
                got = roads.tunnel_specs(own_layer())
        return n[0], b2, got

    def test_ttl(self):
        lay, mk, b, got = self.make(ttl(roads._bridge_specs))
        self.assertIsNotNone(b.until, "the fixture: the build read the TTL answer")
        problems = []
        if mk in roads._FACTS_MEM:
            problems.append("_FACTS_MEM: the value made on a TTL answer kept as clean")
        if lay.__dict__.get("_tunnel_specs") is not None:
            problems.append("layer memo: the value made on a TTL answer kept")
        n, b2, got2 = self.twin_read()
        if n == 0 and b2.complete:
            problems.append("twin: the TTL-made specs served complete, never made again")
        self.assertEqual(problems, [])

    def test_ttl_in_a_pool_task(self):
        """The TTL answer read in a pool task the making took (revisit.task / bind): its until reaches the taker."""
        from concurrent.futures import ThreadPoolExecutor
        real = roads._bridge_specs
        pool = ThreadPoolExecutor(1)
        self.addCleanup(pool.shutdown)

        def producer(*a, **k):
            fn, own = revisit.task(lambda: revisit.expires(time.time() + 600.0))
            revisit.bind(pool.submit(fn), own).result()
            return real(*a, **k)
        lay, mk, b, _ = self.make(producer)
        self.assertIsNotNone(b.until, "the fixture: the build took the task's TTL answer")
        self.assertNotIn(mk, roads._FACTS_MEM, "_FACTS_MEM: a value made on a pool task's TTL answer kept")

    def test_clean(self):
        lay, mk, b, got = self.make(roads._bridge_specs)
        self.assertTrue(b.complete)
        self.assertIn(mk, roads._FACTS_MEM, "a clean making is shared")
        self.assertEqual(lay.__dict__["_tunnel_specs"][1], False)
        n, b2, got2 = self.twin_read()
        self.assertEqual(n, 0, "the twin takes the shared value")
        self.assertTrue(b2.complete)
        self.assertEqual(got2, got)

    def test_ttl_uncovered_is_a_fault(self):
        """No build scope: the TTL answer is a fault (revisit.expires), not kept before or after."""
        lay = own_layer()
        mk = roads._ranges_mem_key(lay.__dict__, "_tunnel_specs")
        out = {}

        def run():
            with mock.patch.object(roads, "_bridge_specs", ttl(roads._bridge_specs)):
                out["got"] = roads.tunnel_specs(lay)
        t = threading.Thread(target=run)
        t.start()
        t.join()
        self.assertNotIn(mk, roads._FACTS_MEM)


class RoadSpecs(Base):
    def make(self, producer):
        lay = own_layer()
        stores = []
        with mock.patch.object(roads, "_road_specs", producer), \
                mock.patch.object(roads, "_facts_store", spec_stores(stores)):
            with revisit.scope() as b:
                got = roads.road_specs(lay)
        self.assertTrue(any(s is not None for s in got), "the fixture: specs made")
        return lay, b, got, stores

    def twin_read(self):
        n = [0]
        with mock.patch.object(roads, "_road_specs", counted(roads._road_specs, n)):
            with revisit.scope() as b2:
                got = roads.road_specs(own_layer())
        return n[0], b2, got

    def test_ttl(self):
        lay, b, got, stores = self.make(ttl(roads._road_specs))
        self.assertIsNotNone(b.until, "the fixture: the build read the TTL answer")
        problems = []
        if stores:
            problems.append(f"cellfacts on disk: the specs made on a TTL answer stored ({stores})")
        if mem_specs():
            problems.append("_FACTS_MEM: the specs made on a TTL answer kept as clean")
        if lay.__dict__.get("_road_specs"):
            problems.append("layer memo: the specs made on a TTL answer kept")
        roads._FACTS_MEM.clear()            # (another process: only the disk)
        n, b2, _ = self.twin_read()
        if n == 0 and b2.complete:
            problems.append("a later process: the TTL-made specs loaded complete from the cellfacts, never made again")
        self.assertEqual(problems, [])

    def test_ttl_urban(self):
        """With the land cover's urban_fn (kept in _FACTS_MEM only, "specs_urban")."""
        lay = own_layer()

        def urban(lat, lon):
            import numpy as np
            revisit.expires(time.time() + 600.0)
            return np.zeros(len(lat), bool)
        with revisit.scope() as b:
            roads.road_specs(lay, urban)
        self.assertIsNotNone(b.until, "the fixture: the build read the TTL answer")
        self.assertEqual([k for k in list(roads._FACTS_MEM) if isinstance(k, tuple) and len(k) > 1
                          and k[1] == "specs_urban"], [], "_FACTS_MEM: urban specs made on a TTL answer kept")

    def test_clean(self):
        lay, b, got, stores = self.make(roads._road_specs)
        self.assertTrue(b.complete)
        self.assertEqual(len(stores), 1, "a clean making is stored once")
        self.assertTrue(stores[0][1])
        self.assertEqual(len(mem_specs()), 1)
        data = revisit.load(revisit.CACHE_DIR, "cellfacts", stores[0][0])[0]["facts.json"]
        h = hashlib.sha256(data).hexdigest()
        print(f"\n[tq427] clean specs facts.json sha256 {h}")
        if GOLDEN_SPECS is not None:
            self.assertEqual(h, GOLDEN_SPECS, "the clean specs' stored bytes changed")
        roads._FACTS_MEM.clear()            # (another process: loads them from the disk)
        n, b2, got2 = self.twin_read()
        self.assertEqual(n, 0, "a later process loads the stored specs")
        self.assertTrue(b2.complete)
        self.assertEqual(got2, got)


class RuleLayerSpecs(Base):
    """A layer on its session's lidar rule (_lidar_rule) keeps its whole specs on itself, under the full memo key, and
    nowhere else (central Berlin, 2027-01-02: made anew at every ask)."""

    def ask(self, lay, producer=None, **kw):
        n = [0]
        with mock.patch.object(roads, "_road_specs", counted(producer or roads._road_specs, n)):
            got = roads.road_specs(lay, **kw)
        return got, n[0]

    def rule_layer(self):
        lay = own_layer()
        lay.__dict__["_lidar_rule"] = True
        return lay

    def test_made_once_for_each_key(self):
        lay, stored = self.rule_layer(), []
        with mock.patch.object(roads, "_facts_store", spec_stores(stored)):
            first, n1 = self.ask(lay)
            again, n2 = self.ask(lay)
            left, n3 = self.ask(lay, left_hand=True)
            town, n4 = self.ask(lay, urban_fn=lambda la, lo: [True] * len(la))
        self.assertEqual((n1, n2, n3, n4), (1, 0, 1, 1))
        self.assertEqual(repr(first), repr(again))
        self.assertEqual(repr(first), repr(self.ask(own_layer())[0]), "the rule layer's specs are a clean layer's")
        self.assertNotEqual(repr(first), repr(town), "the fixture: the town's specs differ")
        self.assertEqual(stored, [], "a rule layer's specs went to the stored facts")

    def test_not_shared_with_another_copy(self):
        self.ask(self.rule_layer())
        self.assertEqual(mem_specs(), [])
        self.assertEqual(self.ask(self.rule_layer())[1], 1)

    def test_short_makings_are_not_kept(self):
        def faulting(**kw):
            def fn(*a, **k):
                got = REAL(*a, **k)
                revisit.fault(**kw)
                return got
            return fn
        REAL = roads._road_specs
        for name, producer in (("fault", faulting()), ("lidar", faulting(lidar=True)), ("ttl", ttl(REAL))):
            with self.subTest(name):
                lay = self.rule_layer()
                self.ask(lay, producer)
                self.assertEqual(self.ask(lay)[1], 1)

    def test_towns_stay_unknown(self):
        lay, urban = self.rule_layer(), lambda la, lo: [True] * len(la)
        self.ask(lay, urban_fn=urban)
        self.assertIsNone(roads.road_towns(lay, urban))


if __name__ == "__main__":
    import unittest
    unittest.main()
