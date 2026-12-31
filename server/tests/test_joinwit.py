"""tq557 (PLAN-v6 1.1, 1.2, 4.2): the builder's join witness (joinwit.py, BNGE_JOIN_WITNESS; off for players).

A roads layer's decode opens a context round its joins (_decoded_layer) and the Wit it ends with travels on the layer
object (f.__dict__["_bnge_wit"]): the only thing that crosses the map data's pool future to a caller on another thread.
A lane_context neighbour read keeps its own context (its notes never enter the decode's Wit). The join sites note
what they read (osmtags: the ordered OSM digest taken before osmtags.join; rails / lanes: the slice of the shard the
join read, its route, the shard object and the join-time way ids); a geometry read that raised poisons the innermost
context. Off: nothing is written, no context opened, no witness on any layer.

test_cold_observer_gets_witness_through_executor and test_geometry_failure_poisons_cell also run the builder's halves
(tools/build_decisions.py): the observer reads the layer's witness and agree() gives the cell one record, or none for
a poisoned cell.

The real MapData.cell (its own pool) on test_osmtagsjoin's fixture (two weekly OSM tag shard builds, no network); the
rail and lane tags are railtags' real joins over a fixed in-memory shard (of_cell_route counted)."""
import copy
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parents[2] / "tools"), str(HERE.parent)]
import joinwit  # noqa: E402
import build_decisions as bd  # noqa: E402
import lanesections  # noqa: E402
import mapcells  # noqa: E402
import mapdata  # noqa: E402
import mapgeom as mg  # noqa: E402
import osmtags  # noqa: E402
import osmtagshards  # noqa: E402
import pagesdata  # noqa: E402
import railtags  # noqa: E402
import roadlayercache  # noqa: E402
import test_osm_tag_shards as ts  # noqa: E402
import test_osmtagsjoin as oj  # noqa: E402

CELL_A, CELL_B = oj.CELL_A, oj.CELL_B


class Witnessing:
    """joinwit ON for the test, its attempt folder a fresh temp dir; the lines read back."""

    def witness_on(self):
        d = tempfile.mkdtemp(prefix="joinwit-test-")
        self.addCleanup(shutil.rmtree, d, True)
        self.enterContext(mock.patch.object(joinwit, "DIR", d))
        self.enterContext(mock.patch.object(joinwit, "ON", True))
        joinwit._reset()
        self.addCleanup(joinwit._reset)
        self.wdir = d
        return d

    def lines(self):
        p = os.path.join(self.wdir, "wit", f"{os.getpid()}.jsonl")
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf-8") as fh:
            return [json.loads(s) for s in fh.read().splitlines()]


class ApiTest(Witnessing, unittest.TestCase):
    def test_nested_contexts_keep_their_own_notes(self):
        self.witness_on()
        a = joinwit.begin(CELL_A, full=True)
        joinwit.note(CELL_A, "osmtags", "d1", "W1")
        b = joinwit.begin(CELL_B, full=False)
        joinwit.note(CELL_B, "lanes", "s2", "cip", ref={"x": 1}, qids=["7"])
        joinwit.note(CELL_A, "lanes", "s1", "weekly", ref={"y": 2}, qids=["5", "6"])   # (A's, under B's context)
        wb = joinwit.end(b, True)
        wa = joinwit.end(a, True)
        self.assertEqual(wa.parts, {"osmtags": ["d1", "W1"], "lanes": ["s1", "weekly"]})
        self.assertEqual(wb.parts, {"lanes": ["s2", "cip"]})
        self.assertEqual(wa.refs, {"lanes": {"y": 2}})
        self.assertEqual(wa.qids, {"lanes": ["5", "6"]})
        self.assertTrue(wa.good and wb.good)
        self.assertIsNone(wa.poison)
        got = self.lines()
        self.assertEqual([(g["cell"], g["role"], g["full"]) for g in got],
                         [(str(CELL_B), "lane_context", False), (str(CELL_A), "decode", True)])
        self.assertEqual(got[1]["parts"], {"osmtags": ["d1", "W1"], "lanes": ["s1", "weekly"]})
        self.assertEqual(got[1]["qids"], {"lanes": ["5", "6"]})

    def test_note_without_its_cells_context_is_dropped(self):
        self.witness_on()
        a = joinwit.begin(CELL_A, full=True)
        joinwit.note(CELL_B, "lanes", "s", "weekly")
        self.assertEqual(joinwit.end(a, True).parts, {})

    def test_bad_part_makes_the_line_bad(self):
        """A part not to be had (value None: no shard, a deferred or foreign OSM read) is never a good line."""
        self.witness_on()
        a = joinwit.begin(CELL_A, full=True)
        joinwit.note(CELL_A, "rails", None, "weekly")
        w = joinwit.end(a, True)
        self.assertFalse(w.good)
        self.assertFalse(self.lines()[0]["good"])

    def test_poison_innermost_and_renote_conflict(self):
        self.witness_on()
        a = joinwit.begin(CELL_A, full=True)
        b = joinwit.begin(CELL_B, full=False)
        joinwit.poison("geometry")
        self.assertEqual(joinwit.end(b, True).poison, "geometry")
        joinwit.note(CELL_A, "lanes", "s1", "weekly")
        joinwit.note(CELL_A, "lanes", "s1", "weekly")      # (the same read twice: one part)
        self.assertIsNone(joinwit.end(a, True).poison)
        c = joinwit.begin(CELL_A, full=True)
        joinwit.note(CELL_A, "lanes", "s1", "weekly")
        joinwit.note(CELL_A, "lanes", "s2", "cip")         # (two reads that differ in one context: no record)
        self.assertEqual(joinwit.end(c, True).poison, "renote")

    def test_close_file_writes_the_end_line(self):
        self.witness_on()
        for _ in range(2):
            joinwit.end(joinwit.begin(CELL_A, full=True), True)
        joinwit.close_file()
        got = self.lines()
        self.assertEqual(got[-1], {"end": 2})
        self.assertEqual(len(got), 3)

    def test_off_writes_nothing(self):
        d = tempfile.mkdtemp(prefix="joinwit-off-")
        self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.object(joinwit, "DIR", d), mock.patch.object(joinwit, "ON", False):
            joinwit._reset()
            joinwit.note(CELL_A, "lanes", "s", "weekly")
            joinwit.poison("geometry")
            joinwit.close_file()
        self.assertFalse(os.path.exists(os.path.join(d, "wit")))


class TagsShard(railtags.LaneTags):
    """LaneTags' real join over one in-memory shard; of_cell_route counted (no manifest, no CIP)."""

    def __init__(self, shard, via="weekly", built="LT1"):
        self.sh, self.via, self.vers = shard, via, built
        self.lock = threading.Lock()
        self.shards = {}
        self.calls = []

    def version(self):
        return self.vers

    def known(self):
        return self.vers

    def of_cell_route(self, key, route=None):
        self.calls.append(str(key))
        return self.sh, self.via


class RailShard(TagsShard, railtags.RailTags):
    join = railtags.RailTags.join


def lane_shard():
    return {"ways": {}, "rules": None, "nodes": []}


def rail_shard():
    return {"ways": {}, "nodes": [(1, 0.0, 0.0, {"railway": "level_crossing"})]}


@unittest.skipIf(ts.duckdb is None, "DuckDB not installed")
class DecodeTest(Witnessing, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="joinwit-shards-")
        cls.w1 = oj.Week(cls.tmp, "W1", oj.week_rows("3"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix="joinwit-cache-")
        self.addCleanup(shutil.rmtree, self.cache, True)
        self.enterContext(mock.patch.object(osmtagshards, "BASE", oj.BASE))
        self.enterContext(mock.patch.object(osmtagshards, "ON", True))
        self.enterContext(mock.patch.object(mapdata, "MIRROR_MB", 0))
        self.addCleanup(self.end_run)
        self.files_by_cell = {}
        for k in (CELL_A, CELL_B):
            ar = oj.roads_file(k, oj.week_rows("3"))
            n = len(ar["attr.cx"])
            ar["attr.subtype"] = mg.text_column(["road"] * (n - 1) + ["rail"])     # (one rail row: rails joined)
            self.files_by_cell[k] = ar

    def end_run(self):
        os.environ.pop(pagesdata.SESSION_ENV, None)
        pagesdata.session_reset()

    def run_on(self, week, down=False):
        self.end_run()
        d = os.path.join(self.cache, "pagesdata", "osmtags")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "manifest.json"), "wb") as fh:
            fh.write(week.manifest)
        pagesdata.start_session(self.cache)
        t = oj.mf.Transport(dict(week.files))
        if down:
            t.fail["shards.test"] = 503
        md = mapdata.MapData(self.cache, oj.mf.fetcher(t), oj.mf.RELEASE)
        self.addCleanup(md.close)
        md.station_tags = None
        md.rail_tags = RailShard(rail_shard(), via="weekly", built="RT1")
        md.lane_tags = TagsShard(lane_shard(), via="cip")
        md.layer_arrays = lambda key, layer, kind="demand": (copy.copy(self.files_by_cell[mapdata._key(key)]), True)
        md.osmtags = mock.Mock(cell=mock.Mock(side_effect=OSError("no Layercake here")),
                               highway_geometry=lambda *a, **k: {})
        return md

    def roads(self, md, key=CELL_A):
        return md.cell(key, ("roads",)).layers["roads"]

    def test_off_no_lines_no_cost(self):
        d = tempfile.mkdtemp(prefix="joinwit-off-")
        self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.object(joinwit, "DIR", d), mock.patch.object(joinwit, "ON", False), \
                mock.patch.object(joinwit, "begin", side_effect=AssertionError("a context opened while off")), \
                mock.patch.object(joinwit, "note", side_effect=AssertionError("a note while off")):
            f = self.roads(self.run_on(self.w1))
        self.assertNotIn("_bnge_wit", f.__dict__)
        self.assertIsNone(f.__dict__.get("_bnge_fallback"))
        self.assertFalse(os.path.exists(os.path.join(d, "wit")))

    def test_cold_observer_gets_witness_through_executor(self):
        """A cold md.cell decodes on the map data's pool thread: the caller's thread sees no context of it, the
        witness reaches it on the layer, good, with the three parts and the shards the joins read (refs)."""
        self.witness_on()
        md = self.run_on(self.w1)
        caller = threading.get_ident()
        threads = []
        real = joinwit.begin

        def begin(cell, full):
            threads.append(threading.get_ident())
            return real(cell, full)
        with mock.patch.object(joinwit, "begin", side_effect=begin):
            f = self.roads(md)
        self.assertTrue(threads and all(t != caller for t in threads), "the decode ran on the pool")
        self.assertEqual(joinwit._stack(), [], "nothing on the caller's thread")
        w = f.__dict__.get("_bnge_wit")
        self.assertIsInstance(w, joinwit.Wit)
        self.assertTrue(w.good)
        self.assertIsNone(w.poison)
        self.assertEqual(w.cell, str(CELL_A))
        self.assertEqual(set(w.parts), {"osmtags", "rails", "lanes"})
        self.assertEqual(w.parts["osmtags"], [md.osm_tags_slice(CELL_A), "W1"])
        self.assertEqual(w.parts["lanes"][1], "cip")
        self.assertEqual(w.parts["rails"][1], "weekly")
        self.assertIs(w.refs["lanes"], md.lane_tags.sh)
        self.assertIs(w.refs["rails"], md.rail_tags.sh)
        self.assertEqual((md.lane_tags.calls, md.rail_tags.calls), ([str(CELL_A)], [str(CELL_A)]),
                         "one lookup per consumed part")
        import decisions
        self.assertEqual(w.qids["lanes"], decisions.ids_of(f))
        self.assertEqual(w.parts["lanes"][0], joinwit.part_digest(
            "lanes", decisions._shard_slice(md.lane_tags.sh, tuple(CELL_A), w.qids["lanes"], True)))
        got = [g for g in self.lines() if g.get("role") == "decode"]
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["parts"], w.parts)
        self.assertTrue(got[0]["good"])
        # (the observer half: it reads the layer's witness, one record agreed)
        import fast
        line = bd.observe(md, tuple(CELL_A))
        self.assertIsNone(line["reason"])
        self.assertEqual(bytes.fromhex(line["wb"]), fast._ef.dec_ways_record(True, decisions.ids_of(f), 1, len(f) - 1))
        recs, why = bd.agree(self.lines() + [line])
        self.assertEqual((sorted(recs), why), ([str(CELL_A)], {}))
        self.assertEqual(recs[str(CELL_A)]["parts"], w.parts)

    def test_memo_hit_carries_same_witness(self):
        self.witness_on()
        md = self.run_on(self.w1)
        w1 = self.roads(md).__dict__["_bnge_wit"]
        n = len(self.lines())
        w2 = self.roads(md).__dict__["_bnge_wit"]
        self.assertIs(w1, w2)
        self.assertEqual(len(self.lines()), n, "no new decode line")

    def test_standin_read_is_bad_line(self):
        """The run's OSM tiles unreachable: a stand-in layer, its witness and line not good."""
        self.witness_on()
        f = self.roads(self.run_on(self.w1, down=True))
        self.assertIsNotNone(f.__dict__.get("_bnge_fallback"))
        w = f.__dict__["_bnge_wit"]
        self.assertFalse(w.good)
        self.assertEqual(w.parts["osmtags"][0], None)
        self.assertEqual([g["good"] for g in self.lines() if g.get("role") == "decode"], [False])
        self.assertIsNone(w.poison, "a stand-in's line is only not good (ignored): nothing made from it is kept")

    def test_witness_only_failure_poisons(self):
        """Codex impl r1 P2-C: the witness's own digest of the read fails while the ordinary join is made: a usable
        decode whose inputs are not recorded. Poisoned (the cell is not kept), not an ignorable bad line that
        another observer's evidence could stand for."""
        self.witness_on()
        md = self.run_on(self.w1)
        with mock.patch.object(mapdata, "osm_join_digest", side_effect=OSError("geometry column unreadable")):
            f = self.roads(md)
        self.assertIsNone(f.__dict__.get("_bnge_fallback"), "the ordinary join was made: no stand-in")
        w = f.__dict__["_bnge_wit"]
        self.assertFalse(w.good)
        self.assertEqual(w.poison, "osmtags_witness")
        self.assertEqual([g["poison"] for g in self.lines() if g.get("role") == "decode"], ["osmtags_witness"])
        agreed, why = bd.agree(self.lines())
        self.assertNotIn(w.cell, agreed)
        self.assertEqual(why.get(w.cell), "osmtags_witness", "no other observer's evidence stands for it")

    def test_decode_cache_not_used(self):
        """Witness mode: roadlayercache's key is None (no decode kept or read without a witness)."""
        with mock.patch.object(mapdata, "MIRROR_MB", 64), mock.patch.object(roadlayercache, "ON", True):
            md = self.run_on(self.w1)
            p = md.path(CELL_A, "roads")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            md._store(p, self.files_by_cell[CELL_A])
            k, _vers = md._dec_key(CELL_A, "roads", self.files_by_cell[CELL_A])
            self.assertIsNotNone(k, "off: the key as before")
            self.witness_on()
            self.assertEqual(md._dec_key(CELL_A, "roads", self.files_by_cell[CELL_A]), (None, {}))

    def test_exception_in_decode_writes_bad_line(self):
        self.witness_on()
        md = self.run_on(self.w1)
        with mock.patch.object(md, "_lane_sections", side_effect=RuntimeError("boom")):
            with self.assertRaises(Exception):
                self.roads(md)
        got = [g for g in self.lines() if g.get("role") == "decode"]
        self.assertEqual([(g["cell"], g["good"]) for g in got], [(str(CELL_A), False)])

    def test_osm_digest_taken_before_join(self):
        """The witness's osmtags equals the client's osm_tags_slice of the tile though osmtags.join changes the tag
        dicts afterwards (here: a field added to each); a site after the join would hash the changed dicts."""
        self.witness_on()
        md = self.run_on(self.w1)
        real = osmtags.join

        def join(f, tags, geometry=None, **_kw):
            out = real(f, tags, geometry)
            for t in tags.values():
                t["_coords"] = np.zeros((1, 2))
            return out
        with mock.patch.object(osmtags, "join", side_effect=join) as j:
            w = self.roads(md).__dict__["_bnge_wit"]
        self.assertTrue(j.called)
        self.assertEqual(w.parts["osmtags"][0], md.osm_tags_slice(CELL_A))

    def test_lane_context_notes_stay_in_own_context(self):
        """A neighbour read for a lane mouth (lane_context) logs its own line; its parts never enter the decode's."""
        self.witness_on()
        md = self.run_on(self.w1)
        lon0, lat0, lon1, lat1 = CELL_B.bounds()
        f = mg.Features.from_arrays("roads", {k: v for k, v in self.files_by_cell[CELL_A].items()
                                              if k not in ("provenance", "en.local")}, "")
        f.attrs[railtags.LANE_PARTS] = np.empty(len(f), object)

        def split(feats, frame, lane_context):
            lane_context((lat0 + lat1) / 2, (lon0 + lon1) / 2)
            return feats
        with mock.patch.object(lanesections, "ON", True), mock.patch.object(lanesections, "split", split):
            a = joinwit.begin(CELL_A, full=True)
            md._lane_sections(CELL_A, "roads", "demand", None, f, [], [])
            wa = joinwit.end(a, True)
        self.assertEqual(wa.parts, {})
        got = self.lines()
        self.assertEqual([(g["cell"], g["role"]) for g in got],
                         [(str(CELL_B), "lane_context"), (str(CELL_A), "decode")])
        self.assertEqual(set(got[0]["parts"]), {"osmtags", "lanes"})
        self.assertTrue(got[0]["good"])


class GeometryPoisonTest(Witnessing, unittest.TestCase):
    def test_geometry_failure_poisons_cell(self):
        """roadlanes.join's geometry read raising (the counts from the ways' own ids only, as before) poisons the
        innermost context: its line says why (agree() then gives the cell no record: commit 3)."""
        from test_roadlanes import highway
        self.witness_on()

        def geometry(need):
            raise OSError("geometry column unreadable")
        f = highway([[(20, 0), (80, 0)]])
        a = joinwit.begin(CELL_A, full=True)
        osmtags.join(f, {99: {"lanes": 4, "lane_hw": "motorway", "osm_oneway": "yes"}}, geometry)
        w = joinwit.end(a, True)
        self.assertEqual(w.poison, "geometry")
        self.assertEqual(self.lines()[0]["poison"], "geometry")
        recs, why = bd.agree(self.lines() + [{"cell": w.cell, "role": "observer", "wb": "5b5d", "s": "s",
                                               "reason": None}])
        self.assertEqual((recs, why), ({}, {w.cell: "geometry"}), "agree(): no record of a poisoned cell")
        # off: the same read, no line, the join as before
        with mock.patch.object(joinwit, "ON", False):
            g = highway([[(20, 0), (80, 0)]])
            osmtags.join(g, {99: {"lanes": 4, "lane_hw": "motorway", "osm_oneway": "yes"}}, geometry)
        self.assertEqual(len(self.lines()), 1)
        np.testing.assert_array_equal(g.attrs["lane_count"], f.attrs["lane_count"])


if __name__ == "__main__":
    unittest.main()
