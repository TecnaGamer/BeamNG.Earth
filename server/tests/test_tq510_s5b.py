"""tq510 S5-b (handoffs/tq510/s5b-brief.md, ttl-layer-adjudication.md item 5): the roads decode's keep and mark tests
(mapdata._decoded_layer: _dec_store, the _bnge_fallback mark) read the thread's fault counts only. An answer read in
the decode that holds only for a while (revisit.expires: here the OSM tag read of the join says so) sets the open
scopes' until (the reader's carried scope and the pool task's own), never revisit.thread_faults, so the layer made on
it was kept as clean: written to roadlayercache, kept in memory unmarked and served with no expiry to every later
reader, whose road specs (made in their own local scope, tq427 S5) were stored in the cellfacts as clean.
The decode, its keep tests, the memory cache, road_specs and the cellfacts store are the real code; the tag read
(_osm_read) and roadlayercache's key, load and store are stubbed (the store records the call). The *Ttl tests fail on
df7950ce3; the Clean tests are the guards (pass before and after: a clean decode is stored and kept, its bytes and its
stored specs' bytes unchanged)."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import mapdata  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
from test_gen_seam import KEY, ROADS  # noqa: E402
from test_gen_seam import Base as _SeamBase  # noqa: E402
from test_tq427_ttl_specs import mem_specs, spec_stores  # noqa: E402

OSM = "osmB"
# The clean decode's content digest (content_digest) and its stored road specs (facts.json, sha256) as df7950ce3
# makes them: the fix changes no clean byte. (#1605 added the roads' joined attr.osm_bridge column, '' in this fixture;
# every other array byte-identical: without it the digest is df7950ce3's 8b5ce3c4... gradesep.VERSION 4 is in the cell's versions: with 3 the digest is
# 2f91c07d..., every array byte-identical)
GOLDEN_CD = "9cc5f30b41133e230ac37081f3750b5b763c9af0cdb74d7eedabc14512df3d14"
# (#1767: with a module that follows long roads past the read's cap (pmt_unplaced) the versions name it, "follow": 1;
# every array is byte-identical, and without that entry the digest is GOLDEN_CD)
# gradesep.VERSION 7 is in the versions too: with 4 the digest is 33f84dbe3eb0..., every array byte-identical (2026-12-28)
# (PR #1595: the versions name the roads' sidewalk sides, "sidewalk_sides": 3; without that entry the digest is
# 70d5088f6abe..., every array byte-identical, 2026-12-30)
GOLDEN_CD_FOLLOW = "cfcd273b75ef421bce85964906e5efc266448de3c1239b19dd336a8ff9433db1"
GOLDEN_SPECS = "dcf209a73411393e260e04f6839b14c7dcff6b5765fd82ad480abf73348de3e8"


def content_digest(cd):
    """sha256 of cd's content as CellData.digest() takes it (the versions, every layer's arrays: names, dtypes,
    shapes), each object column by its values (repr of its list), not by its bytes: an object array's bytes are its
    elements' addresses (the tag joins' columns are object arrays), other in another process or Python build (r1)."""
    arrays = {"versions": np.array(json.dumps(cd.versions, sort_keys=True))}
    for name in sorted(cd.layers):
        arrays.update({f"{name}/{k}": v for k, v in mapdata._layer_arrays(cd.layers[name]).items()})
    h = hashlib.sha256()
    for k in sorted(arrays):
        a = np.ascontiguousarray(arrays[k])
        h.update(k.encode())
        h.update(a.dtype.str.encode())
        h.update(repr(a.shape).encode())
        h.update(repr(a.tolist()).encode() if a.dtype.hasobject else a.tobytes())
    return h.hexdigest()


class Base(_SeamBase):
    def setUp(self):
        super().setUp()
        self.old = (revisit.CACHE_DIR, roads.LIDAR_GAPS_ON)
        roads.LIDAR_GAPS_ON = False
        self.tmp = tempfile.mkdtemp(dir=os.environ.get("BNGE_TEST_TMP"))
        revisit.CACHE_DIR = self.tmp
        roads._FACTS_MEM.clear()

    def tearDown(self):
        revisit.CACHE_DIR, roads.LIDAR_GAPS_ON = self.old
        roads._FACTS_MEM.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    def mdx(self):
        """The map data of test_gen_seam with the real OSM join (_osm_join): its tag read (_osm_read) of cell KEY
        (self.reads: KEY's decodes) says expires while self.ttl is set (an answer that holds 600 s more), in the decode's thread; roadlayercache keyed, never
        a hit, its stores recorded (self.dec_stores)."""
        md = self.md()
        del md._osm_join                        # (the class's: the real join)
        self.ttl, self.dec_stores, self.reads = True, [], 0
        md.osm_tags_build = lambda network=True: OSM

        def osm_read(key, kind):
            if str(mapdata._key(key)) == str(KEY):     # (the cell's own: its neighbours, read by road_specs, hold)
                self.reads += 1
                if self.ttl:
                    revisit.expires(time.time() + 600.0)
            return {}, [], (lambda need: {}), OSM
        md._osm_read = osm_read
        md._dec_key = lambda key, layer, arrays: ("dec-key", {"osm_tags": OSM})
        md._dec_load = lambda key, layer, dec: None
        md._dec_store = lambda key, layer, dec, f, ctx, vers, read=None: self.dec_stores.append((str(key), dec))
        return md

    @staticmethod
    def read(md):
        """A reader: (its CellData, its build scope) of the cell's roads."""
        with revisit.scope() as b:
            cd = md.cell(KEY, ROADS)
        return cd, b

    @staticmethod
    def specs(lay):
        """road_specs of lay in a build scope of its own: (stored specs keys, the scope)."""
        stores = []
        with mock.patch.object(roads, "_facts_store", spec_stores(stores)):
            with revisit.scope() as b:
                roads.road_specs(lay)
        return stores, b


class Ttl(Base):
    def test_ttl_decode(self):
        md = self.mdx()
        cd, b1 = self.read(md)
        lay = cd.layers["roads"]
        self.assertEqual(self.reads, 1, "the fixture: one decode, one tag read")
        self.assertIsNotNone(b1.until, "the fixture: the first reader's build read the TTL answer")
        problems = []
        if self.dec_stores:
            problems.append(f"roadlayercache: the decode made on a TTL answer stored ({self.dec_stores})")
        if "_bnge_fallback" not in lay.__dict__:
            problems.append("memory: the decoded layer made on a TTL answer kept unmarked")
        stores, _ = self.specs(lay)
        if stores:
            problems.append(f"the first reader's road specs, made on the TTL layer, stored as clean ({stores})")
        roads._FACTS_MEM.clear()
        cd2, b2 = self.read(md)
        self.assertEqual(self.reads, 1, "the fixture: the second reader a memory hit")
        if b2.complete:
            problems.append("a memory-hit reader of the TTL layer: its build complete")
        stores2, _ = self.specs(cd2.layers["roads"])
        if stores2 or mem_specs():
            problems.append(f"a memory-hit reader: its road specs stored or kept as clean ({stores2})")
        self.assertEqual(problems, [])

    def test_ttl_decoded_again(self):
        """Once the tag read holds for good, the next reader past STAND_IN_S decodes the layer again (as a stand-in
        is), stores it and is complete: the TTL-made layer is not served from memory for good."""
        md = self.mdx()
        self.read(md)
        self.ttl = False
        with mock.patch.object(mapdata, "STAND_IN_S", 0.0):
            cd, b = self.read(md)
        problems = []
        if self.reads != 2:
            problems.append(f"the TTL-made layer served from memory with no expiry ({self.reads} decodes)")
        if not b.complete or "_bnge_fallback" in cd.layers["roads"].__dict__:
            problems.append("the clean decode after it not complete")
        if self.dec_stores != [(str(KEY), "dec-key")]:
            problems.append(f"roadlayercache: {self.dec_stores}, not the clean decode's alone")
        self.assertEqual(problems, [])

    def test_ttl_joiner(self):
        """A reader that joins the decode under way (the same Future): short, and its specs not kept."""
        md = self.mdx()
        entered, release = threading.Event(), threading.Event()
        md.lane_tags.gate = (entered, release)  # (the decode held inside its lane join, after the tag read)
        out = {}

        def reader(name):
            out[name] = self.read(md)
        ta = threading.Thread(target=reader, args=("a",))
        ta.start()
        self.assertTrue(entered.wait(5), "the fixture: the decode reached the lane join")
        tb = threading.Thread(target=reader, args=("b",))
        tb.start()
        t_end = time.monotonic() + 5
        while md.cell_stats().get("coalesced", 0) < 1 and time.monotonic() < t_end:
            time.sleep(0.005)
        self.assertEqual(md.cell_stats().get("coalesced", 0), 1, "the fixture: b joined the decode")
        release.set()
        ta.join(10)
        tb.join(10)
        self.assertEqual(self.reads, 1)
        lay = out["a"][0].layers["roads"]
        self.assertIs(out["b"][0].layers["roads"], lay, "the fixture: one decode for both")
        problems = [f"{name}: its build complete" for name in ("a", "b") if out[name][1].complete]
        stores, _ = self.specs(lay)
        if stores:
            problems.append(f"road specs made on the joined TTL layer stored ({stores})")
        self.assertEqual(problems, [])


class Clean(Base):
    def test_clean(self):
        md = self.mdx()
        self.ttl = False
        cd, b1 = self.read(md)
        lay = cd.layers["roads"]
        self.assertTrue(b1.complete)
        self.assertEqual(self.dec_stores, [(str(KEY), "dec-key")], "a clean decode is stored once")
        self.assertNotIn("_bnge_fallback", lay.__dict__)
        stores, b = self.specs(lay)
        self.assertTrue(b.complete)
        self.assertEqual(len(stores), 1, "a clean layer's specs are stored")
        self.assertTrue(stores[0][1])
        data = revisit.load(revisit.CACHE_DIR, "cellfacts", stores[0][0])[0]["facts.json"]
        h = hashlib.sha256(data).hexdigest()
        got = content_digest(cd)
        print(f"\n[tq510 s5b] clean content digest {got} specs facts.json sha256 {h}")
        if GOLDEN_CD is not None:
            self.assertEqual(got, GOLDEN_CD_FOLLOW if "follow" in cd.versions else GOLDEN_CD, "the clean decode changed")
        if GOLDEN_SPECS is not None:
            self.assertEqual(h, GOLDEN_SPECS, "the clean specs' stored bytes changed")
        cd2, b2 = self.read(md)
        self.assertIs(cd2.layers["roads"], lay, "a memory hit")
        self.assertTrue(b2.complete)
        self.assertEqual(self.reads, 1)

    def test_fault_still_marks(self):
        """A fault in the decode (a lane join that failed) still marks it and keeps it from roadlayercache."""
        md = self.mdx()
        self.ttl = False
        md.lane_tags.ret = False
        cd, b = self.read(md)
        self.assertIn("_bnge_fallback", cd.layers["roads"].__dict__)
        self.assertEqual(self.dec_stores, [])
        self.assertFalse(b.complete)


if __name__ == "__main__":
    unittest.main()
