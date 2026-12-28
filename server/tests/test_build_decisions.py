"""tools/build_decisions.py: the shared decision archives' builder. Only plans made with the final map data versions
(the weekly datasets' builds included) are packed and count as done, so a cold cache's first plans, keyed before the
weekly manifests came, are planned again instead of dropped for good; the workers wait for those manifests; each
item's ring digest is the one a player's server makes from its own shards (decisions.Store); a rebuilt block is a new
file name (its content hash) with the old one retired, its items replaced by base key and the others kept; the plan
cache's revisit keys follow the map data's versions once they come (plancache.PlanCache.persist)."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parents[2] / "tools"))

import build_decisions as bd  # noqa: E402
import decisions  # noqa: E402
import fast  # noqa: E402
import netfetch  # noqa: E402
import plancache  # noqa: E402
from test_decisions import CELL, FAR, HAVE, SEED, VERSIONS, FakeShards, lane_shard  # noqa: E402

COLD = dict(VERSIONS, lanes=None)       # (a cold cache's first minutes: the lane manifest not read yet)


class FilesFetcher:
    """netfetch's get() over a folder (the CDN as the builder's output folder lays it out)."""

    def __init__(self, root, base):
        self.root, self.base = root, base

    def get(self, url, kind=None, lane=None):
        p = os.path.join(self.root, url[len(self.base) + 1:])
        if not os.path.isfile(p):
            raise netfetch.NotFound(url)

        class R:
            body = Path(p).read_bytes()
        return R()


class CompleteTest(unittest.TestCase):
    def test_cold_records_are_not_done(self):
        recs = [{"plans": [14, 1, 1], "versions": COLD}, {"plans": [14, 1, 2], "versions": VERSIONS},
                {"facts": "specs", "cell": "14/1/3", "versions": json.dumps(VERSIONS)}]
        final = bd.final_versions([{"versions": VERSIONS}, {"versions": dict(VERSIONS)}])
        self.assertEqual(final, VERSIONS)
        self.assertEqual(bd.complete_cells(recs, final), {(14, 1, 2)},
                         "the cell planned before the lane manifest came is planned again")
        self.assertIsNone(bd.final_versions([{"versions": VERSIONS}, {"versions": COLD}]), "workers disagree")
        self.assertIsNone(bd.final_versions([{"versions": VERSIONS, "error": "x"}]))
        self.assertEqual(bd.complete_cells(recs, None), set())

    def test_workers_wait_for_the_weekly_manifests(self):
        class MD:
            def __init__(self, known_after):
                self.calls, self.after = 0, known_after
                self.rail_tags = self.lane_tags = self.station_tags = None

            def versions(self):
                self.calls += 1
                return dict(VERSIONS) if self.calls > self.after else dict(COLD)
        slept = []
        md = MD(3)
        self.assertEqual(bd.wait_weekly(md, wait_s=60, sleep=slept.append), bd.weekly_of(VERSIONS))
        self.assertEqual(len(slept), 3)
        with mock.patch.object(bd.time, "monotonic", side_effect=[0.0, 0.0, 100.0]):
            self.assertIsNone(bd.wait_weekly(MD(99), wait_s=60, sleep=lambda s: None), "never known: not planned")


@unittest.skipUnless(HAVE, f"earthfast {decisions.NATIVE} not built")
class PackTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.out = os.path.join(self.dir, "out")
        self.vk, self.vkb = decisions.vkey(VERSIONS)
        self.doc = decisions.vkey_doc(VERSIONS)

    def build(self, shard, data=b"[1]", plans=b"npz-bytes", cells=(CELL, FAR)):
        """The builder's run over cells: records, every ring cell's way ids and slice from shard, packed."""
        src = {"rails": None, "lanes": FakeShards(shard)}
        ids = {CELL: ["101", "102"], FAR: ["555"]}
        ways = {}
        for c in cells:
            for rc in decisions.ring(c, decisions.RING_PLANS):
                # (the observer's w/ record: a cell without ways and rows is the join-free marker)
                i = ids.get(rc, [])
                wb = fast._ef.dec_ways_record(True, i, 0, len(i))
                ways[rc] = (wb, decisions.slice_digest(src, rc, i, joinfree=not i))
        pf = os.path.join(self.dir, "p.npz")
        Path(pf).write_bytes(plans)
        recs = []
        for c in cells:
            cs = f"{c[0]}/{c[1]}/{c[2]}"
            recs.append({"plans": list(c), "sig": "w1s1", "path": pf, "versions": VERSIONS})
            recs.append({"plans": list(c), "sig": "w0s0", "path": pf, "versions": COLD})       # (dropped)
            recs.append({"facts": "specs", "layer": "roads", "extra": [True], "cell": cs,
                         "versions": json.dumps(VERSIONS), "data": data.decode()})
        by, _missing = bd.block_items(recs, ways, VERSIONS, set(cells))
        return bd.pack(by, self.out, self.vk, self.vkb, self.doc, SEED, {"tool": "test"})

    def store(self, name, shard):
        base = "http://cdn.test/dec"
        return decisions.Store(os.path.join(self.dir, name), fetcher=FilesFetcher(self.out, base), base=base,
                               sources={"rails": None, "lanes": FakeShards(shard)})

    def test_the_players_digest_is_the_builders(self):
        self.build(lane_shard())
        pub = fast._ef.dec_public_key(SEED).hex()
        with mock.patch.dict(os.environ, {"BNGE_DECISIONS_PUBKEY": pub}):
            st = self.store("player", lane_shard())
            fk = decisions.facts_key("roads", "specs", [True], "14/4706/6245")
            self.assertEqual(st.item(VERSIONS, CELL, fk, decisions.RING_FACTS), b"[1]")
            self.assertEqual(st.item(VERSIONS, CELL, decisions.plans_key("w1s1", CELL), decisions.RING_PLANS),
                             b"npz-bytes")
            self.assertIsNone(st.item(VERSIONS, CELL, decisions.plans_key("w0s0", CELL), decisions.RING_PLANS),
                              "a cold record never packed")
            self.assertTrue(st.has_item(VERSIONS, CELL, decisions.plans_key("w1s1", CELL), decisions.RING_PLANS))

    def test_a_rebuild_is_a_new_name(self):
        first = self.build(lane_shard())
        root = Path(self.out, f"d{decisions.FORMAT}", self.vk)
        cur1 = json.loads((root / "current.json").read_text())
        bx, by = decisions.block_of(CELL)
        # (next week: way 101 retagged, CELL rebuilt alone; FAR's block untouched, CELL's merged)
        second = self.build(lane_shard(lanes_101="3"), data=b"[2]", cells=(CELL,))
        cur2 = json.loads((root / "current.json").read_text())
        self.assertNotEqual(cur1[f"{bx}/{by}"], cur2[f"{bx}/{by}"])
        fx, fy = decisions.block_of(FAR)
        self.assertEqual(cur1[f"{fx}/{fy}"], cur2[f"{fx}/{fy}"])
        old = f"12/{bx}/{by}.{cur1[f'{bx}/{by}']}.bngd"
        self.assertIn(old, json.loads((root / "retired.json").read_text()), "kept for its grace period")
        self.assertTrue((root / old).exists())
        man = json.loads(fast._ef.dec_open_manifest((root / "manifest.bngm").read_bytes(),
                                                    [fast._ef.dec_public_key(SEED)]))
        self.assertEqual(sorted(tuple(b) for b in man["blocks"]),
                         sorted((int(k.split("/")[0]), int(k.split("/")[1]), h) for k, h in cur2.items()))
        for (x, y), n in second.items():
            p = root / "12" / str(x) / f"{y}.{cur2[f'{x}/{y}']}.bngd"
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest()[:decisions.HASH_HEX], cur2[f"{x}/{y}"])
            self.assertEqual(p.stat().st_size, n)
        body = (root / "12" / str(bx) / f"{by}.{cur2[f'{bx}/{by}']}.bngd").read_bytes()
        keys = fast._ef.dec_block_info(body)[4]
        fk = decisions.facts_key("roads", "specs", [True], "14/4706/6245")
        self.assertEqual(len([k for k in keys if decisions.base_key(k) == fk]), 1, "replaced, not added")
        self.assertIsNotNone(first)


class PersistTest(unittest.TestCase):
    def test_revisit_keys_follow_the_versions(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        now = [dict(COLD)]

        class MD:
            def versions(self):
                return dict(now[0])

        class G:
            md = MD()
        with mock.patch.dict(os.environ, {plancache.RUN_ENV: "t"}), \
                mock.patch.object(plancache, "VERSIONS_RECHECK_S", 0.0):
            pc = plancache.for_grader(d, G(), None, None)
            self.assertIsNone(pc.persist[1][2]["lanes"])
            now[0] = dict(VERSIONS)
            self.assertEqual(pc.persist[1][2]["lanes"], VERSIONS["lanes"], "the lane manifest came")
            now[0] = dict(VERSIONS, lanes="l2")
            self.assertEqual(pc.persist[1][2]["lanes"], "l2", "a pinned week-old build refreshed")
            pc.persist = (d, ("f", "s", {"x": 1}))
            now[0] = dict(VERSIONS)
            self.assertEqual(pc.persist[1][2], {"x": 1}, "set by hand: as set")


if __name__ == "__main__":
    unittest.main()


class PlanRunTest(unittest.TestCase):
    """tq557 PLAN-v6 1.4: the plan run id (BNGE_PLAN_RUN) is the attempt's and pass's, never pid_seconds, which two
    attempts in one process second (pid reused, the clock equal) shared; earthd's default unchanged. (plan_area's
    f"{attempt}_p{pass_}" is commit 3's; here plancache.start_run's run_id.)"""

    def test_plan_run_unique_per_attempt_and_pass(self):
        cache = tempfile.mkdtemp(prefix="planrun-")
        self.addCleanup(shutil.rmtree, cache, True)
        seen = []
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(os, "getpid", return_value=4242), \
                mock.patch.object(plancache.time, "time", return_value=1_800_000_000.0):
            os.environ.pop("BNGE_PLANCACHE", None)
            plancache.start_run(cache)
            seen.append(os.environ[plancache.RUN_ENV])
            for attempt, pass_ in (("a1", 1), ("a2", 1), ("a2", 2)):
                plancache.start_run(cache, run_id=f"{attempt}_p{pass_}")
                seen.append(os.environ[plancache.RUN_ENV])
            plancache.start_run(cache)
            seen.append(os.environ[plancache.RUN_ENV])
            for bad in ("", "a/b", "..", "a\\b"):
                with self.assertRaises(ValueError):
                    plancache.start_run(cache, run_id=bad)
        self.assertEqual(seen[0], "4242_1800000000", "the default as before")
        self.assertEqual(seen[-1], seen[0])
        self.assertEqual(seen[1:4], ["a1_p1", "a2_p1", "a2_p2"])
        self.assertEqual(len(set(seen[1:4])), 3)


# --- tq557 PLAN-v6 commit 3: the observer, agree(), the witness files, the job, its environment and exit codes ------
import types  # noqa: E402

import numpy as np  # noqa: E402

HAVE_RULE2 = getattr(fast._ef, "VERSION", 0) >= decisions.SLICE_NATIVE and hasattr(fast._ef, "DEC_SLICE_RULE")
A, B = "14/4706/6245", "14/4707/6245"


def dline(cell, role="decode", good=True, parts=None, poison=None, qids=None):
    """A decode / lane_context witness line as joinwit.end writes it."""
    return {"cell": cell, "full": role == "decode", "role": role, "good": good, "parts": parts or {},
            "qids": qids or {}, "poison": poison}


def oline(cell, wb="5b22313031225d", s="s1", reason=None):
    return {"cell": cell, "role": "observer", "wb": wb, "s": s, "reason": reason}


def write_wit(att, pid, lines, end=True, count=None):
    d = os.path.join(att, "wit")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{pid}.jsonl"), "a", encoding="utf-8") as fh:
        for ln in lines:
            fh.write(json.dumps(ln, sort_keys=True) + "\n")
        if end:
            fh.write(json.dumps({"end": len(lines) if count is None else count}) + "\n")


class AgreeTest(unittest.TestCase):
    PARTS = {"osmtags": ["o1", "W1"], "lanes": ["l1", "cip"]}

    def test_one_observer_and_agreeing_parts_is_a_record(self):
        recs, why = bd.agree([dline(A, parts=self.PARTS), dline(A, "lane_context", parts={"lanes": ["l1", "cip"]}),
                              oline(A), oline(A)])
        self.assertEqual(recs[A], {"wb": "5b22313031225d", "s": "s1", "parts": self.PARTS})
        self.assertEqual(why, {})

    def test_no_observer_is_unread(self):
        recs, why = bd.agree([dline(A, parts=self.PARTS)])
        self.assertEqual((recs, why), ({}, {A: "unread"}))

    def test_geometry_poison_no_record(self):
        recs, why = bd.agree([dline(A, parts=self.PARTS), dline(A, "lane_context", poison="geometry"), oline(A)])
        self.assertEqual((recs, why), ({}, {A: "geometry"}))

    def test_cached_empty_weekly_vs_cip_no_record(self):
        """r4 P1-A: one process joined a cached empty weekly shard ({}), another the CIP slice: two lanes values."""
        recs, why = bd.agree([dline(A, parts={"lanes": ["d-empty", "weekly"]}),
                              dline(A, parts={"lanes": ["d-cip", "cip"]}), oline(A)])
        self.assertEqual((recs, why), ({}, {A: "disagree"}))

    def test_via_difference_disagrees(self):
        recs, why = bd.agree([dline(A, parts={"lanes": ["l1", "weekly"]}), dline(A, parts={"lanes": ["l1", "cip"]}),
                              oline(A)])
        self.assertEqual((recs, why), ({}, {A: "disagree"}))

    def test_good_false_lines_ignored(self):
        recs, why = bd.agree([dline(A, parts=self.PARTS), dline(A, good=False, parts={"lanes": [None, "cip"]}),
                              oline(A)])
        self.assertIn(A, recs)
        self.assertEqual(recs[A]["parts"], self.PARTS)

    def test_observer_reason_or_two_observers_no_record(self):
        self.assertEqual(bd.agree([oline(A, None, None, "ids"), oline(A)])[1], {A: "ids"})
        self.assertEqual(bd.agree([oline(A, s="s1"), oline(A, s="s2")])[1], {A: "disagree"})
        self.assertEqual(bd.agree([oline(A, wb="5b5d"), oline(A)])[1], {A: "disagree"})

    def test_disagree_is_ring_missing(self):
        """A ring cell without a record leaves out every item whose ring holds it, the cell and why listed."""
        cell = (14, 4706, 6245)
        lines = []
        for c in decisions.ring(cell, decisions.RING_PLANS):
            cs = "/".join(str(v) for v in c)
            lines += [oline(cs, wb=b"[]".hex(), s="s-" + cs)]
        lines.append(oline(B, wb=b"[]".hex(), s="other"))           # (B in both rings: two observers differ)
        recs, why = bd.agree(lines)
        self.assertEqual(why, {B: "disagree"})
        recs_in = [{"facts": "specs", "layer": "roads", "extra": [True], "cell": A,
                    "versions": json.dumps(VERSIONS), "data": "[1]"}]
        with mock.patch.object(decisions, "dep_digest", return_value="d" * 16):
            by, missing = bd.block_items(recs_in, bd.ways_of(recs), VERSIONS, {cell}, why)
        self.assertEqual(by, {})
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["category"], "ring_missing")
        self.assertEqual(missing[0]["cells"], [[B, "disagree"]])


class WitFileTest(unittest.TestCase):
    def setUp(self):
        self.att = tempfile.mkdtemp(prefix="wit-")
        self.addCleanup(shutil.rmtree, self.att, True)

    def test_whole_files_read_segments_too(self):
        write_wit(self.att, 11, [dline(A), oline(A)])
        write_wit(self.att, 11, [oline(B)])                     # (a second task of one pool process)
        write_wit(self.att, 12, [])
        got = bd.read_wit(self.att, [11, 12])
        self.assertEqual(sorted(g["cell"] for g in got), [A, A, B])

    def test_truncated_witness_file_fails_attempt(self):
        write_wit(self.att, 11, [dline(A), oline(A)], count=3)
        with self.assertRaises(bd.WitnessError):
            bd.read_wit(self.att, [11])
        shutil.rmtree(os.path.join(self.att, "wit"))
        write_wit(self.att, 11, [dline(A)], end=False)          # (killed: no end line)
        with self.assertRaises(bd.WitnessError):
            bd.read_wit(self.att, [11])
        with open(os.path.join(self.att, "wit", "11.jsonl"), "a") as fh:
            fh.write('{"end": 1}\n{"cell": "14/1')             # (a line cut short after the end)
        with self.assertRaises(bd.WitnessError):
            bd.read_wit(self.att, [11])

    def test_missing_witness_file_fails_attempt(self):
        write_wit(self.att, 11, [oline(A)])
        with self.assertRaises(bd.WitnessError):
            bd.read_wit(self.att, [11, 12])
        with self.assertRaises(bd.WitnessError):
            bd.read_wit(self.att, [])                           # (no worker: empty evidence is never agreement)

    def test_unparsable_line_fails_attempt(self):
        d = os.path.join(self.att, "wit")
        os.makedirs(d)
        Path(d, "11.jsonl").write_text('{"cell": "14/1/1"}\nnot json\n{"end": 2}\n')
        with self.assertRaises(bd.WitnessError):
            bd.read_wit(self.att, [11])


class DuplicateTest(unittest.TestCase):
    def test_intra_job_duplicate_key_unequal_bytes_fails(self):
        cell = (14, 4706, 6245)
        ways = {c: (b"[]", "s") for c in decisions.ring(cell, decisions.RING_PLANS)}
        rec = {"facts": "specs", "layer": "roads", "extra": [True], "cell": A, "versions": json.dumps(VERSIONS),
               "data": "[1]"}
        with mock.patch.object(decisions, "dep_digest", return_value="d" * 16):
            by, _ = bd.block_items([rec, dict(rec)], ways, VERSIONS, {cell})
            self.assertEqual(sum(len(v) for v in by.values()), 1 + len(decisions.ring(cell, decisions.RING_FACTS)))
            with self.assertRaises(bd.ItemsDisagree):
                bd.block_items([rec, dict(rec, data="[2]")], ways, VERSIONS, {cell})


class FakeF:
    """A decoded roads layer as the observer reads it: way records, subtypes, its witness."""

    def __init__(self, recs, subtype, wit, fallback=None):
        self.attrs = {"src_record": np.array(recs, dtype=object), "subtype": np.array(subtype, dtype=object)}
        self.rules = None
        self.__dict__["_bnge_wit"] = wit
        if fallback is not None:
            self.__dict__["_bnge_fallback"] = fallback

    def __len__(self):
        return len(self.attrs["subtype"])


class OsmSrc:
    def __init__(self):
        self.calls = []

    def cell_slice(self, key, fetch=True):
        self.calls.append(str(key))
        return "osm-" + str(key)


class ObsMD:
    def __init__(self, f, rails=None, lanes=None, osm=None):
        self.f, self.rail_tags, self.lane_tags, self.osm = f, rails, lanes, osm

    def cell(self, key, layers=("roads",), kind="demand"):
        return types.SimpleNamespace(layers={"roads": self.f})

    def osm_tags_source(self):
        return self.osm


@unittest.skipUnless(HAVE_RULE2, "earthfast 703 (dec slice rule 2) not built")
class ObserveTest(unittest.TestCase):
    CELL = (14, 4706, 6245)

    def wit(self, parts, refs=None, qids=None, good=True, poison=None):
        import joinwit
        return joinwit.Wit(A, True, good, parts, refs or {}, qids or {}, poison)

    def setup(self, recs, subtype, lanes_noted=True, rails_noted=False, qids=None, **kw):
        import mapcells
        osm = OsmSrc()
        lanes, rails = FakeShards(lane_shard()), FakeShards({"ways": {}, "nodes": []})
        key = mapcells.CellKey(*self.CELL)
        parts, refs = {"osmtags": ["osm-" + str(key), "W1"]}, {}
        if lanes_noted:
            sh, via = lanes.of_cell_route(key)
            parts["lanes"], refs["lanes"] = ["l-digest", via], sh
        if rails_noted:
            sh, via = rails.of_cell_route(key)
            parts["rails"], refs["rails"] = ["r-digest", via], sh
        lanes.calls, rails.calls = 0, 0
        lanes.of_cell_route = self.counting(lanes)
        rails.of_cell_route = self.counting(rails)
        f = FakeF(recs, subtype, self.wit(parts, refs, qids, **kw))
        return ObsMD(f, rails, lanes, osm), osm, lanes, rails

    @staticmethod
    def counting(t):
        real = type(t).of_cell_route

        def route(key, route=None):
            t.calls += 1
            return real(t, key, route)
        return route

    def test_observer_digest_equals_client_dep(self):
        """The observer's slice digest is the one a player's server makes (decisions.slice_digest) of the final ids,
        list cell and marker cell; the dep over a ring of them is decisions.dep_digest's."""
        md, osm, lanes, rails = self.setup(["w101@1", "w102@1"], ["road", "road"], rails_noted=True)
        line = bd.observe(md, self.CELL)
        self.assertIsNone(line["reason"])
        self.assertEqual(bytes.fromhex(line["wb"]), b'["101","102"]')
        self.assertEqual(line["s"], decisions.slice_digest(decisions.weekly_of(md), self.CELL, ["101", "102"]))
        md, osm, lanes, rails = self.setup([], [], lanes_noted=False)
        line = bd.observe(md, self.CELL)
        self.assertEqual(bytes.fromhex(line["wb"]), b'{"noways":true}')
        self.assertEqual(line["s"], decisions.slice_digest(decisions.weekly_of(md), self.CELL, [], joinfree=True))

    def test_marker_needs_zero_rows(self):
        md, *_ = self.setup([], ["road"], lanes_noted=False)       # (a row without a way id: a list record)
        line = bd.observe(md, self.CELL)
        self.assertEqual(bytes.fromhex(line["wb"]), b"[]")
        self.assertEqual(line["s"], decisions.slice_digest(decisions.weekly_of(md), self.CELL, []))

    def test_rail_only_list_record(self):
        md, *_ = self.setup([], ["rail"], lanes_noted=False)
        self.assertEqual(bytes.fromhex(bd.observe(md, self.CELL)["wb"]), b"[]")

    def test_split_highway_list_record(self):
        md, *_ = self.setup(["w101@1", "w101@2"], ["road", "road"])
        self.assertEqual(bytes.fromhex(bd.observe(md, self.CELL)["wb"]), b'["101"]')

    def test_observer_skipped_source_one_lookup(self):
        """A source on whose join was skipped (no rows to join): one of_cell_route for a list cell, none for the
        marker (its part True); a noted part is read from the shard the join read (refs), no lookup."""
        md, osm, lanes, rails = self.setup(["w101@1"], ["road"])
        self.assertIsNone(bd.observe(md, self.CELL)["reason"])
        self.assertEqual((lanes.calls, rails.calls, osm.calls), (0, 1, []))
        md, osm, lanes, rails = self.setup([], [], lanes_noted=False)
        self.assertIsNone(bd.observe(md, self.CELL)["reason"])
        self.assertEqual((lanes.calls, rails.calls), (0, 0))
        md, osm, lanes, rails = self.setup(["w101@1"], ["road"])
        md.rail_tags.of_cell_route = lambda key, route=None: (None, None)
        line = bd.observe(md, self.CELL)
        self.assertEqual((line["wb"], line["s"], line["reason"]), (None, None, "slice"))

    def test_join_ids_not_in_final_record_no_record(self):
        md, *_ = self.setup(["w101@1"], ["road"], qids={"lanes": ["101", "999"]})
        line = bd.observe(md, self.CELL)
        self.assertEqual((line["wb"], line["s"], line["reason"]), (None, None, "ids"))

    def test_untrusted_and_poisoned(self):
        md, *_ = self.setup(["w101@1"], ["road"], good=False)
        self.assertEqual(bd.observe(md, self.CELL)["reason"], "untrusted")
        md, *_ = self.setup(["w101@1"], ["road"], poison="geometry")
        self.assertEqual(bd.observe(md, self.CELL)["reason"], "geometry")
        md, *_ = self.setup(["w101@1"], ["road"])
        md.f.__dict__["_bnge_fallback"] = "stand-in"
        self.assertEqual(bd.observe(md, self.CELL)["reason"], "untrusted")

    def test_no_witness_no_line(self):
        md, *_ = self.setup(["w101@1"], ["road"])
        del md.f.__dict__["_bnge_wit"]
        self.assertIsNone(bd.observe(md, self.CELL))


class WaysAreaTest(unittest.TestCase):
    def test_unread_cells_retried_fresh_pool(self):
        """A cell without an observer line is observed again in a new pool (up to PASSES); one with a line is not."""
        att = tempfile.mkdtemp(prefix="ways-")
        self.addCleanup(shutil.rmtree, att, True)
        cells = [(14, 4706, 6245), (14, 4707, 6245)]
        calls = []

        def pool_map(fn, jobs):
            out = []
            for cache, cs, wid in jobs:
                pid = 100 * (len(calls) + 1) + wid
                calls.append(sorted(cs))
                lines = [oline("/".join(map(str, c)), s="s") for c in cs if len(calls) > 1 or c != cells[1]]
                write_wit(att, pid, lines)
                out.append({"pid": pid, "start": {}, "end": {}, "versions": VERSIONS})
            return out
        results = bd.ways_area("cache", cells, 1, att, pool_map=pool_map)
        self.assertEqual(calls, [cells, [cells[1]]])
        recs, why = bd.agree(bd.read_wit(att, [r["pid"] for r in results]))
        self.assertEqual(sorted(recs), [A, B])


class PlanAreaRunIdTest(unittest.TestCase):
    def test_plan_area_passes_attempt_and_pass(self):
        seen = []

        def pool_map(fn, jobs):
            return [{"pid": 1, "versions": VERSIONS, "vkey": "v", "start": {}, "end": {}} for _ in jobs]
        work = tempfile.mkdtemp(prefix="plan-")
        self.addCleanup(shutil.rmtree, work, True)
        with mock.patch.object(plancache, "start_run", side_effect=lambda c, run_id=None: seen.append(run_id)), \
                mock.patch("pagesdata.ensure_session"):
            bd.plan_area("cache", [(14, 1, 1, 0.0, 0.0)], 1, work, "j", attempt="0001-abc.u1", pool_map=pool_map)
        self.assertEqual(seen, [f"0001-abc.u1_p{i}" for i in range(bd.PASSES)])


class EnvTest(unittest.TestCase):
    CFG = {"places_file": "places.txt", "km": 6.0, "procs": 2, "overture": "2026-12-16.0", "dem_release": "d7",
           "cip": {"mode": "on", "release": "2026-12-16.0", "build": "b9"}, "expect_vkey": "ab" * 8, "accept": None}

    def test_release_env_before_imports(self):
        with mock.patch.dict(os.environ, {}), self.assertRaises(bd.Drift) as e:
            bd.release_env(self.CFG, modules={"mapdata": object()})
        self.assertIn("mapdata", str(e.exception))

    def test_release_env_sets_the_release(self):
        with mock.patch.dict(os.environ, {"BNE_FOO": "1", "BNGE_DEM_CDN": "x"}):
            bd.release_env(self.CFG, modules={})
            self.assertEqual((os.environ["BNE_V2_CIP"], os.environ["BNE_V2_CIP_BUILD"]), ("on", "b9"))
            self.assertEqual(os.environ["BNGE_DEM_CDN"], "d7")
            self.assertEqual(os.environ["BNGE_OVERTURE_RELEASE"], "2026-12-16.0")
            self.assertNotIn("BNE_FOO", os.environ)
            self.assertEqual(os.environ["BNE_REVISIT_SKIP"], "plans,cellfacts,portaldecks")
        off = dict(self.CFG, cip={"mode": "off"}, dem_release="off")
        with mock.patch.dict(os.environ, {"BNE_V2_CIP_BUILD": "old"}):
            bd.release_env(off, modules={})
            self.assertEqual(os.environ["BNE_V2_CIP"], "off")
            self.assertNotIn("BNE_V2_CIP_BUILD", os.environ)
            self.assertEqual(os.environ["BNGE_DEM_CDN"], "off")

    def test_dem_explicit_no_cdn_call(self):
        with mock.patch.dict(os.environ, {}), mock.patch.dict(sys.modules):
            sys.modules.pop("cdn", None)
            bd.release_env(self.CFG, modules={})
            self.assertNotIn("cdn", sys.modules)

    def test_config_refused_without_dem_or_vkey(self):
        for k in ("dem_release", "expect_vkey", "overture", "cip"):
            with self.assertRaises(bd.Usage):
                bd.check_config({kk: v for kk, v in self.CFG.items() if kk != k})
        with self.assertRaises(bd.Usage):
            bd.check_config(dict(self.CFG, cip={"mode": "maybe"}))
        bd.check_config(self.CFG)

    def test_probe_config_needs_no_vkey(self):
        # (Codex tq557 r1 P3: the probe discovers the vkey; it may not need the vkey it prints)
        cfg = {k: v for k, v in self.CFG.items() if k != "expect_vkey"}
        bd.check_config(cfg, need_vkey=False)
        with mock.patch.dict(os.environ, {}):
            bd.release_env(cfg, modules={}, need_vkey=False)
        with self.assertRaises(bd.Usage):
            bd.release_env(cfg, modules={})

    def test_release_env_requires_xsec_off(self):
        import railtags
        import revisit
        with mock.patch.object(railtags, "XSEC_ON", True), mock.patch.object(revisit, "ON", True), \
                mock.patch.object(revisit, "SKIP", {"plans", "cellfacts", "portaldecks"}), self.assertRaises(bd.Drift) as e:
            bd.check_env(tempfile.gettempdir())
        self.assertIn("XSEC", str(e.exception))

    def test_worker_refuses_without_revisit_skip(self):
        import revisit
        with mock.patch.object(revisit, "SKIP", {"plans"}), self.assertRaises(bd.Drift):
            bd.check_env(tempfile.gettempdir())
        with mock.patch.object(revisit, "SKIP", {"plans", "cellfacts", "portaldecks"}), mock.patch.object(revisit, "ON", False), \
                self.assertRaises(bd.Drift):
            bd.check_env(tempfile.gettempdir())

    def test_decisions_on_or_bake_packs_refused(self):
        import bakepack
        import revisit
        with mock.patch.object(revisit, "SKIP", {"plans", "cellfacts", "portaldecks"}), mock.patch.object(revisit, "ON", True):
            with mock.patch.dict(os.environ, {decisions.ENV: "on"}), self.assertRaises(bd.Drift):
                bd.check_env(tempfile.gettempdir())
            with mock.patch.object(bakepack, "packs", return_value=["x.pack"]), self.assertRaises(bd.Drift):
                bd.check_env(tempfile.gettempdir())
            with mock.patch.dict(os.environ, {decisions.ENV: "off"}):
                bd.check_env(tempfile.gettempdir())

    # (a fixture job's planning in a fresh interpreter: <phase> <cache> <tools> <tests>. phase "release": the job's
    # own environment (BNGE_JOIN_WITNESS, the real release_env, check_env) before anything else is imported; else a
    # player's server run (BNE_REVISIT_SKIP as given). Every revisit store lookup (revisitpack.Store get / has /
    # locate) is noted with its kind, and every revisit._load with its kind and whether it gave an item (the loose
    # files of before too). Still FakeMD and grading, not the real release worker (that needs a block worker set
    # up over real map data: not cheap). The plans of a cell are made by grading over FakeMD features keyed like
    # mapdata's (so the cell facts are keyed and kept too) in the plan run plan_area would start.)
    FIXTURE_JOB = """
import json, os, sys
phase, cache, tools, tests = sys.argv[1:5]
sys.path[:0] = [tools, os.path.dirname(tests), tests]
if phase == "release":
    import build_decisions as bd
    os.environ["BNGE_JOIN_WITNESS"] = os.path.join(cache, "att")
    bd.release_env(json.loads(sys.argv[5]))
import numpy as np
import revisit, revisitpack
seen = []
for name in ("get", "has", "locate"):
    def wrap(self, kind, key, _o=getattr(revisitpack.Store, name), _n=name):
        seen.append([_n, kind])
        return _o(self, kind, key)
    setattr(revisitpack.Store, name, wrap)
loaded = []                     # (revisit._load itself: the pack store and the loose files of before, each answer)
def _load(cache_dir, kind, k, _o=revisit._load):
    got = _o(cache_dir, kind, k)
    loaded.append([kind, got is not None])
    return got
revisit._load = _load
if phase == "release":
    bd.check_env(cache)
import grading, plancache
from test_grading import FakeMD
from test_roads import features, FRAME
revisit.CACHE_DIR = cache
os.environ[plancache.RUN_ENV] = {"seed": "prev", "release": "a1_p0"}.get(phase, "next")
f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
f.__dict__["_bnge_cell"] = ("14/4000/6000", "roads", json.dumps({"osm": "o1"}))
la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
planned, read = [], set()       # (each cell's planning steps made here: each once a cell; the map cells read)
for name in ("_make_cell", "_make_cell_roads"):
    def make(self, key, _o=getattr(grading._Planner, name), _n=name):
        planned.append([_n, str(key)])
        return _o(self, key)
    setattr(grading._Planner, name, make)
class MD(FakeMD):
    def cell(self, key, layers=None, kind=None):
        read.add(str(key))
        return super().cell(key, layers, kind)
md = MD(f)
g = grading.Grader(FRAME, md, lambda a, b: 10.0 + 0.0 * np.asarray(a))
g.shared = plancache.for_grader(cache, g, None, None)
z = np.asarray(g.apply(la, lo, np.zeros(50)))
calls, made, cells = md.calls, sorted(planned), sorted(read)
# (and what a tunnel portal there reads: the cell's corrected decks)
grading.DECK_GROUND_ON = True
pl = g.store.planners_of(la, lo)[0][0]
pl._portal_cell_decks(pl._keys(la, lo)[0])
print(json.dumps({"calls": calls, "seen": seen, "loaded": loaded, "skip": sorted(revisit.SKIP), "z": z.tolist(),
                  "planned": made, "read": cells}))
"""
    RAW_KINDS = frozenset()     # (revisit kinds of raw inputs a job may read: none on the planning path)

    def _fixture_job(self, phase, cache, skip=None):
        import subprocess
        script = os.path.join(cache, "..", "fixture_job.py")
        Path(script).write_text(self.FIXTURE_JOB)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BNE_", "BNGE_"))}
        if skip is not None:
            env["BNE_REVISIT_SKIP"] = skip
        p = subprocess.run([sys.executable, "-I", script, phase, cache, str(HERE.parents[2] / "tools"),
                            str(HERE.parent), json.dumps(self.CFG)], env=env, capture_output=True, text=True,
                           timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr[-3000:])
        return json.loads(p.stdout.strip().splitlines()[-1])

    def test_job_loads_no_derived_kind(self):
        """PLAN-v6 1.4 / R4: a fixture job's planning under the job's real environment (release_env, the witness
        on, check_env) over a cache that holds the cell's plans and cell facts from an earlier player run: no revisit
        kind outside RAW_KINDS is looked up (get / has / locate) and the plans are made again, not read. The same
        cache read as a player's server (the control) does read them: the instrumentation sees a derived read."""
        d = tempfile.mkdtemp(prefix="derived-")
        self.addCleanup(shutil.rmtree, d, True)
        cache = os.path.join(d, "cache")
        os.makedirs(cache)
        seed = self._fixture_job("seed", cache)         # (an earlier player run: plans and cell facts kept)
        self.assertGreater(seed["calls"], 0)
        self.assertEqual({n for n, _k in seed["planned"]}, {"_make_cell", "_make_cell_roads"})
        player = self._fixture_job("player", cache)
        self.assertEqual(player["calls"], 0, "control: a player's run reads the kept plans")
        self.assertIn(["get", "plans"], player["seen"])
        self.assertIn(["plans", True], player["loaded"], "control: revisit._load answers the kept plans")
        self.assertIn(["portaldecks", True], player["loaded"], "control: and the tunnel portals' decks")
        facts = self._fixture_job("player", cache, skip="plans")
        self.assertIn(["get", "cellfacts"], facts["seen"], "control: with the plans skipped, the facts are read")
        self.assertIn(["cellfacts", True], facts["loaded"])
        job = self._fixture_job("release", cache)
        self.assertEqual([s for s in job["seen"] if s[1] not in self.RAW_KINDS], [],
                         "the job looked up a derived kind in the revisit cache")
        self.assertEqual([k for k, hit in job["loaded"] if hit and k not in self.RAW_KINDS], [],
                         "revisit._load gave the job a derived item (pack store or a loose file)")
        # (not the number of reads: two cells planned side by side read each other's roads once more or less, as one
        # has kept its own chain candidates before the other looks for them or not, grading._chain_cands)
        self.assertEqual(job["planned"], seed["planned"], "the job planned every cell again (nothing reused)")
        self.assertEqual(job["read"], seed["read"], "the job read every map cell again")
        self.assertEqual(job["z"], seed["z"])
        self.assertEqual(job["skip"], ["cellfacts", "plans", "portaldecks"])


class ExpandTest(unittest.TestCase):
    def test_block_line_integer_cells(self):
        jobs = bd.expand(["block 1177,1562"], 6.0)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["cells"], [[14, x, y] for x in range(4708, 4712) for y in range(6248, 6252)])
        self.assertEqual(jobs[0]["name"], "block 1177,1562")

    def test_duplicate_cell_lists_one_job(self):
        jobs = bd.expand(["fells", "block 1177,1562", "fells", "", "block 1177,1562"], 1.0)
        self.assertEqual(len(jobs), 2)
        self.assertEqual([j["job_id"][:4] for j in jobs], ["0000", "0001"])

    def test_job_ids_from_cells_not_floats(self):
        j = bd.expand(["block 1177,1562"], 6.0)[0]
        cells = json.dumps(sorted(j["cells"]), separators=(",", ":"))
        self.assertEqual(j["job_id"], "0000-" + hashlib.sha256(cells.encode()).hexdigest()[:12])
        self.assertTrue(all(isinstance(v, int) for c in j["cells"] for v in c))

    def test_expand_records_the_given_commit(self):
        # (Codex tq557 r1 P3: src/ is a git archive, git rev-parse gives nothing; run.py passes ./COMMIT)
        d = tempfile.mkdtemp(prefix="exp-")
        self.addCleanup(shutil.rmtree, d, True)
        Path(d, "config.json").write_text(json.dumps(EnvTest.CFG))
        Path(d, "pins.json").write_text(json.dumps({"fingerprint": "f" * 64}))
        Path(d, "places.txt").write_text("block 1177,1562\n")
        with mock.patch("sys.stdout"):
            self.assertEqual(bd.main(["expand", "--run", d, "--commit", "a" * 40]), 0)
        self.assertEqual(json.loads(Path(d, "inventory.json").read_text())["commit"], "a" * 40)


class PoolMapTest(unittest.TestCase):
    def test_dead_worker_fails_not_hangs(self):
        # (Codex tq557 r1 P2-E: a worker killed before its result (OOM, a native abort) must end the map with
        # JobFailed (exit 5), never a wait for ever)
        code = ("import os, sys; sys.path.insert(0, %r); import build_decisions as bd\n"
                "try:\n    bd._pool_map(os._exit, [3, 3])\nexcept bd.JobFailed as e:\n    print('JobFailed', e)\n"
                % str(Path(__file__).resolve().parents[2] / "tools"))
        import subprocess
        try:
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                               cwd=str(Path(__file__).resolve().parents[1]))
        except subprocess.TimeoutExpired:
            self.fail("_pool_map waited for a dead worker")
        self.assertIn("JobFailed", r.stdout, r.stderr[-2000:])

    HELPER = '''
import multiprocessing.util, os, signal, time
def job(arg):
    kind, d = arg
    if kind == "die":                   # (killed before its result, once the stubborn worker ignores SIGTERM)
        end = time.monotonic() + 10
        while not os.path.exists(os.path.join(d, "stubborn.pid")) and time.monotonic() < end:
            time.sleep(0.02)
        os._exit(3)
    if kind == "stubborn":              # (SIGTERM ignored, as a worker stuck in native code or a draining handler)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        open(os.path.join(d, "stubborn.pid"), "w").write(str(os.getpid()))
        time.sleep(25)
        return kind
    if kind == "linger":                # (its result sent, then a slow normal exit: its finalizers)
        def done():
            time.sleep(1.5)
            open(os.path.join(d, "linger.done"), "w").write("1")
        multiprocessing.util.Finalize(None, done, exitpriority=1)
    if kind == "badexit":               # (its result sent, then a failed exit)
        multiprocessing.util.Finalize(None, os._exit, args=(7,), exitpriority=1)
    return kind
'''

    def run_pool(self, kinds, timeout=20):
        """_pool_map over helper jobs kinds in a fresh interpreter (bounded: a hang is a TimeoutExpired); its output
        and the jobs' folder."""
        import subprocess
        d = tempfile.mkdtemp(prefix="pool-")
        self.addCleanup(shutil.rmtree, d, True)
        Path(d, "poolhelp.py").write_text(self.HELPER)
        code = ("import os, sys; sys.path[:0] = [%r, %r]; import build_decisions as bd, poolhelp\n"
                "bd._TERM_GRACE_S = bd._KILL_GRACE_S = 1.0\n"
                "try:\n    print('OK', bd._pool_map(poolhelp.job, [(k, %r) for k in %r]))\n"
                "except bd.JobFailed as e:\n    print('JobFailed', e)\n"
                % (str(Path(__file__).resolve().parents[2] / "tools"), d, d, list(kinds)))
        try:
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=timeout,
                               cwd=str(Path(__file__).resolve().parents[1]))
        finally:
            pid = Path(d, "stubborn.pid")
            self.stubborn_alive = False
            if pid.exists():                # (never left behind, whatever the outcome)
                try:
                    os.kill(int(pid.read_text()), 0)
                    self.stubborn_alive = True
                    os.kill(int(pid.read_text()), 9)
                except (OSError, ValueError):
                    pass
        return r, d

    def test_dead_worker_with_sigterm_ignoring_worker_bounded(self):
        # (Codex tq557 impl r3 P2: one worker dead, another ignoring SIGTERM: terminate, bounded joins, kill())
        import subprocess
        import time
        t0 = time.monotonic()
        try:
            r, d = self.run_pool(["die", "stubborn"])
        except subprocess.TimeoutExpired:
            self.fail("_pool_map waited for a worker ignoring SIGTERM")
        self.assertIn("JobFailed", r.stdout, r.stderr[-2000:])
        self.assertLess(time.monotonic() - t0, 15)
        self.assertTrue(Path(d, "stubborn.pid").exists(), "the stubborn worker ran")
        self.assertFalse(self.stubborn_alive, "the stubborn worker killed by _pool_map, not left running")

    def test_successful_workers_exit_normally(self):
        # (Codex tq557 impl r3 P2: a worker that sent its result is given its normal exit, not terminated)
        r, d = self.run_pool(["linger", "ok"])
        self.assertIn("OK ['linger', 'ok']", r.stdout, r.stderr[-2000:])
        self.assertTrue(Path(d, "linger.done").exists(), "the lingering worker's exit ran to its end")

    def test_successful_result_failed_exit_fails(self):
        # (its exit status verified: a result followed by a failed exit is no clean worker)
        r, _d = self.run_pool(["ok", "badexit"])
        self.assertIn("JobFailed", r.stdout, r.stderr[-2000:])

    def test_python_310_executor_signature(self):
        # (Codex tq557 r2: max_tasks_per_child is a Python 3.11 argument; the repo declares 3.10. With a 3.10
        # ProcessPoolExecutor signature the map still runs: results in jobs' order, a worker's exception raised)
        import concurrent.futures
        import concurrent.futures.process as cfp

        class PPE310(cfp.ProcessPoolExecutor):
            def __init__(self, max_workers=None, mp_context=None, initializer=None, initargs=()):
                super().__init__(max_workers, mp_context, initializer, initargs)
        with mock.patch.object(concurrent.futures, "ProcessPoolExecutor", PPE310), \
                mock.patch.object(cfp, "ProcessPoolExecutor", PPE310):
            self.assertEqual(bd._pool_map(abs, [-3, 1, -2]), [3, 1, 2])
            with self.assertRaises(ValueError):
                bd._pool_map(int, ["1", "x"])


class LidarzZeroRecordsTest(unittest.TestCase):
    """Codex tq557 r2 P2-F: a place whose every cell failed packs nothing (pack() would sign the old blocks again
    under a fresh manifest) and reports no block; a place with a usable record packs it."""

    def place(self, cells):
        import build_lidarz as bl
        import lidarz

        class Pool:
            def __init__(self, n):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def map(self, fn, jobs):
                return [{"lkey": "LK", "cells": cells}]
        d = tempfile.mkdtemp(prefix="lzz-")
        self.addCleanup(shutil.rmtree, d, True)
        Path(d, "r").write_bytes(b"rec")
        for c in cells:
            if c.get("path"):
                c["path"] = str(Path(d, "r"))
        pack = mock.Mock(return_value={(1, 2): 10})
        a = mock.Mock(procs=1, cache=d, out=d)
        with mock.patch.object(bl, "us_cells", lambda *b: [(14, 4, 8)]), \
                mock.patch.object(bl.multiprocessing, "get_context", lambda k: mock.Mock(Pool=Pool)), \
                mock.patch.object(lidarz, "lkey", lambda: ("LK", b"k")), \
                mock.patch.object(lidarz, "lkey_doc", lambda: {}), mock.patch.object(bl.bd, "pack", pack), \
                mock.patch.object(decisions, "block_of", lambda c: (1, 2)), mock.patch("sys.stdout"):
            st = bl.build_place(a, "p", (0, 0, 1, 1), b"s" * 32)
        return st, pack

    def test_zero_usable_records_packs_nothing(self):
        st, pack = self.place([{"cell": (14, 4, 8), "error": "measure faulted"},
                               {"cell": (14, 4, 9), "key": "k", "path": "x", "error": "inputs read short"}])
        pack.assert_not_called()
        self.assertEqual((st["records"], st["blocks"]), (0, {}))

    def test_usable_record_is_packed(self):
        st, pack = self.place([{"cell": (14, 4, 8), "key": "k", "path": "x"}])
        pack.assert_called_once()
        self.assertEqual(st["blocks"], {"1/2": 10})


class _PinManifest:
    """A weekly dataset's pagesdata.Manifest stand-in: build() decides it in the session (the entries)."""

    def __init__(self, name, entries, body):
        self.name, self.entries, self.body, self.asked = name, entries, body, 0

    def ident(self):
        return f"{self.name}|https://x/{self.name}"

    def build(self):
        self.asked += 1
        self.entries[self.ident()] = self.body
        return None if self.body is None else json.loads(self.body)["built"]


class _PinTags:
    """A tag dataset under a CIP pin: version() answers the pin without deciding its own manifest (railtags)."""

    def __init__(self, manifest):
        self.manifest = manifest

    def version(self):
        return "cip-pin"


class _PinReader:
    def __init__(self, build="c1", meta=True, data=None, release="2026-test"):
        self.build, self.meta, self.release = build, meta, release
        self.data = {"lanes": "cip-pin"} if data is None else data

    def manifest(self):
        return {"inputs": {"data": self.data}} if self.meta else None

    def data_builds(self):
        return dict(self.data) if self.meta else {}


class PinStepTest(unittest.TestCase):
    """Codex impl r1 P2-A: the pin step decides every weekly tag dataset's own manifest (under a CIP pin version()
    answers without it), requires its body, and checks the CIP reader against the configured mode, recording the
    data builds it really pinned."""

    def setUp(self):
        import decisions
        import pagesdata
        self.dir = tempfile.mkdtemp(prefix="pinstep-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.run = os.path.join(self.dir, "run")
        os.makedirs(self.run)
        self.cfg = {"overture": "2026-test", "dem_release": "off", "expect_vkey": "vk",
                    "cip": {"mode": "on", "release": "2026-test", "build": "c1"}}
        self.entries = {}
        self.lanes = _PinManifest("lanes", self.entries, '{"built":"cip-pin"}')
        self.osm = _PinManifest("osmtags", self.entries, '{"built":"o1"}')
        self.dedecks = None                         # (roadz's German decks off; a test turns them on)
        self.md = mock.Mock(rail_tags=None, station_tags=None, lane_tags=_PinTags(self.lanes), cip=_PinReader())
        self.md.osm_tags_build.return_value = "o1"
        self.md._osm_shards.return_value = mock.Mock(pages=mock.Mock(manifest=self.osm))
        self.md.versions.return_value = {"overture": "2026-test", "rails": None, "lanes": "cip-pin",
                                         "stations": None, "osmtags": "o1"}
        sess = os.path.join(self.dir, "sess")
        os.makedirs(sess)
        Path(sess, pagesdata.PINS_NAME).write_text("{}")
        import mtrelease
        for p in (mock.patch.object(bd, "release_env"), mock.patch.object(bd, "check_env"),
                  mock.patch.object(bd, "_dedecks_manifest", lambda: self.dedecks, create=True),
                  mock.patch.object(mtrelease, "MT_CDN_RELEASE", None),
                  mock.patch.object(bd, "_md", return_value=self.md),
                  mock.patch.object(bd, "wait_weekly", return_value={"lanes": "cip-pin"}),
                  mock.patch.object(bd, "verify_pins"),
                  mock.patch.object(decisions, "vkey", return_value=("vk", b"")),
                  mock.patch.object(pagesdata, "start_session", return_value=sess),
                  mock.patch.object(pagesdata, "session_entries", side_effect=lambda cache: dict(self.entries)),
                  mock.patch.object(pagesdata, "seed_session", return_value=sess),
                  mock.patch.object(pagesdata, "session_dir", return_value=sess)):
            p.start()
            self.addCleanup(p.stop)

    def pins(self):
        Path(self.run, "config.json").write_text(json.dumps(self.cfg))
        with contextlib.redirect_stdout(io.StringIO()):
            code = bd.cmd_pins(mock.Mock(run=self.run, cache=self.dir))
        self.assertEqual(code, bd.EXIT_OK)
        return json.loads(Path(self.run, "pins.json").read_text())

    def test_weekly_manifest_decided_under_a_cip_pin(self):
        pins = self.pins()
        self.assertGreater(self.lanes.asked, 0, "the lanes' own manifest decided, not only the CIP pin read")
        self.assertIn(self.lanes.ident(), pins["semantic"]["idents"], "the fallback manifest is in the pin set")

    def test_required_manifest_without_body_drifts(self):
        self.lanes.body = None
        with self.assertRaises(bd.Drift):
            self.pins()

    def test_required_manifest_not_in_the_session_drifts(self):
        self.lanes.build = lambda: "cip-pin"        # (answers, decides nothing in the session)
        with self.assertRaises(bd.Drift):
            self.pins()

    def test_osm_and_dedecks_manifests_required(self):
        # (Codex impl r2 P2-A: the OSM road tag shards' and (while on) the German decks' manifests are required pins
        # like the tag datasets': pagesdata.session_entries skips an unreadable entry, so a build answered without
        # its body captured must drift, never a pin set without it)
        pins = self.pins()
        self.assertGreater(self.osm.asked, 0)
        self.assertIn(self.osm.ident(), pins["semantic"]["idents"])
        self.entries.clear()
        self.osm.build = lambda: "o1"               # (answers, its body not in the session)
        with self.assertRaises(bd.Drift):
            self.pins()
        del self.osm.build
        self.dedecks = _PinManifest("dedecks", self.entries, '{"built":"d1"}')
        self.assertIn(self.dedecks.ident(), self.pins()["semantic"]["idents"])
        self.entries.clear()
        self.dedecks.build = lambda: "d1"
        with self.assertRaises(bd.Drift):
            self.pins()

    def test_no_osm_shard_manifest_drifts(self):
        self.md._osm_shards.return_value = None
        with self.assertRaises(bd.Drift):
            self.pins()

    def test_effective_overture_and_dem_checked(self):
        # (Codex impl r2 P2-A: the Overture release the map data reads and the DEM release mtrelease took (an
        # invalid one falls back to the app pin) are the config's)
        import mtrelease
        self.md.versions.return_value = dict(self.md.versions.return_value, overture="2025-other")
        with self.assertRaises(bd.Drift):
            self.pins()
        self.md.versions.return_value = dict(self.md.versions.return_value, overture="2026-test")
        with mock.patch.object(mtrelease, "MT_CDN_RELEASE", "0.0.13"), self.assertRaises(bd.Drift):
            self.pins()
        self.cfg["dem_release"] = "0.0.13"
        with mock.patch.object(mtrelease, "MT_CDN_RELEASE", None), self.assertRaises(bd.Drift):
            self.pins()
        with mock.patch.object(mtrelease, "MT_CDN_RELEASE", "0.0.13"):
            self.pins()

    def test_cip_on_records_the_readers_data_builds(self):
        cip = self.pins()["semantic"]["cip"]
        self.assertEqual(cip, {"mode": "on", "release": "2026-test", "build": "c1",
                               "data_builds": {"lanes": "cip-pin"}})

    def test_cip_on_without_a_reader_drifts(self):
        self.md.cip = None
        with self.assertRaises(bd.Drift):
            self.pins()

    def test_cip_on_other_build_or_unreadable_index_drifts(self):
        for r in (_PinReader(build="c2"), _PinReader(meta=False), _PinReader(release="2025-other")):
            self.md.cip = r
            with self.assertRaises(bd.Drift):
                self.pins()

    def test_cip_off_with_a_reader_drifts(self):
        self.cfg["cip"] = {"mode": "off"}
        with self.assertRaises(bd.Drift):
            self.pins()
        self.md.cip = None
        self.assertEqual(self.pins()["semantic"]["cip"], {"mode": "off"})

    def test_workers_cip_identity_rechecked(self):
        want = {"mode": "on", "release": "2026-test", "build": "c1", "data_builds": {"lanes": "cip-pin"}}
        wk = {"lanes": "cip-pin"}
        ok = {"start": wk, "end": wk, "vkey": "vk", "cip": bd.cip_seen(self.md)}
        bd._check_workers([ok], "vk", wk, want)
        for bad in (dict(ok, cip={"mode": "off"}), dict(ok, cip=dict(ok["cip"], data_builds={"lanes": "other"})),
                    {k: v for k, v in ok.items() if k != "cip"}):
            with self.assertRaises(bd.Drift):
                bd._check_workers([bad], "vk", wk, want)


class PinsTest(unittest.TestCase):
    def setUp(self):
        import pagesdata
        self.pd = pagesdata
        self.cache = tempfile.mkdtemp(prefix="pins-")
        self.addCleanup(shutil.rmtree, self.cache, True)
        self.sess = os.path.join(self.cache, "sess")
        os.makedirs(self.sess)
        self.bodies = {"rails|https://x/rails": '{"built":"r1"}', "lanes|https://x/lanes": '{"built":"l1"}'}
        for ident, body in self.bodies.items():
            Path(pagesdata._entry(self.sess, ident)).write_text(json.dumps({"ident": ident, "body": body}))
        Path(self.sess, pagesdata.PINS_NAME).write_text(json.dumps({"idents": sorted(self.bodies)}))
        self.pins = bd.make_pins(self.sess, self.bodies, {"cip": {"mode": "off"}, "expect_vkey": "v"})

    def check(self):
        with mock.patch.object(self.pd, "session_dir", return_value=self.sess):
            bd.verify_pins(self.pins, self.cache)

    def test_pins_fingerprint_and_verify(self):
        self.check()
        self.assertEqual(self.pins["fingerprint"],
                         hashlib.sha256(bd.canonical(self.pins["semantic"])).hexdigest())
        other = bd.make_pins(self.sess, self.bodies, {"cip": {"mode": "off"}, "expect_vkey": "w"})
        self.assertNotEqual(other["fingerprint"], self.pins["fingerprint"])

    def test_changed_body_or_idents_drift(self):
        ident = sorted(self.bodies)[0]
        Path(self.pd._entry(self.sess, ident)).write_text(json.dumps({"ident": ident, "body": '{"built":"r2"}'}))
        with self.assertRaises(bd.Drift):
            self.check()

    def test_real_session_writer_verifies(self):
        # (P1-A: the entries pagesdata.session_put really writes ({ident, body, pid, by, at}) verify; a key no writer
        # writes is still not a pinned entry)
        with mock.patch.dict(os.environ):
            os.environ.pop(self.pd.SESSION_ENV, None)
            sess = self.pd.seed_session(self.cache, self.bodies)
            pins = bd.make_pins(sess, self.pd.session_entries(self.cache), {"cip": {"mode": "off"}})
            bd.verify_pins(pins, self.cache)
            ident = sorted(self.bodies)[0]
            path = self.pd._entry(sess, ident)
            rec = json.loads(Path(path).read_text())
            self.assertEqual(set(rec), {"ident", "body", "pid", "by", "at"})
            Path(path).write_text(json.dumps(dict(rec, extra=1)))
            with self.assertRaises(bd.Drift):
                bd.verify_pins(pins, self.cache)
            Path(path).write_text(json.dumps({"body": rec["body"]}))
            with self.assertRaises(bd.Drift):
                bd.verify_pins(pins, self.cache)

    def test_extra_ident_or_bad_schema_drift(self):
        Path(self.sess, self.pd.PINS_NAME).write_text(json.dumps({"idents": sorted(self.bodies) + ["x|y"]}))
        with self.assertRaises(bd.Drift):
            self.check()
        Path(self.sess, self.pd.PINS_NAME).write_text(json.dumps({"idents": sorted(self.bodies)}))
        ident = sorted(self.bodies)[1]
        Path(self.pd._entry(self.sess, ident)).write_text(json.dumps({"ident": ident, "body": 5}))
        with self.assertRaises(bd.Drift):
            self.check()

    def test_session_gone_or_other_drift(self):
        with mock.patch.object(self.pd, "session_dir", return_value=os.path.join(self.cache, "other")), \
                self.assertRaises(bd.Drift):
            bd.verify_pins(self.pins, self.cache)
        shutil.rmtree(self.sess)
        with self.assertRaises(bd.Drift):
            self.check()

    def test_missing_body_refused(self):
        with self.assertRaises(bd.Drift):
            bd.make_pins(self.sess, dict(self.bodies, **{"stations|https://x/st": None}), {})


@unittest.skipUnless(HAVE_RULE2, "earthfast 703 (dec slice rule 2) not built")
class ExitTest(unittest.TestCase):
    """build_decisions.py job: 0 done; 2 usage (nothing touched); 5 the job failed; 6 drift / environment."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="job-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.run = os.path.join(self.dir, "run")
        os.makedirs(self.run)
        self.vk = decisions.vkey(VERSIONS)[0]
        cfg = dict(EnvTest.CFG, expect_vkey=self.vk, procs=1)
        self.jobs = bd.expand(["block 1177,1562"], 6.0)
        Path(self.run, "config.json").write_text(json.dumps(cfg))
        self.cip = bd.cip_seen(mock.Mock(cip=None)) if cfg["cip"]["mode"] == "off" else dict(
            cfg["cip"], data_builds={})
        self.pins = {"session": "S", "semantic": {"weekly_expect": bd.weekly_of(VERSIONS), "cip": self.cip},
                     "fingerprint": "f" * 64}
        Path(self.run, "pins.json").write_text(json.dumps(self.pins))
        Path(self.run, "inventory.json").write_text(json.dumps(
            {"run_id": "r", "expect_vkey": self.vk, "fingerprint": "f" * 64, "jobs": self.jobs}))
        self.worker_cip = self.cip
        self.key = os.path.join(self.dir, "k")
        Path(self.key).write_text(SEED.hex())
        self.npz = os.path.join(self.dir, "p.npz")
        Path(self.npz).write_bytes(b"npz")
        self.versions, self.vkey, self.wit, self.end = VERSIONS, self.vk, True, True

    def plan(self, cache, cells, procs, work, label, attempt=None, pool_map=None):
        recs = [{"plans": c[:3], "sig": "w1s1", "path": self.npz, "versions": self.versions} for c in cells]
        return recs, [{"pid": 1, "versions": self.versions, "vkey": self.vkey, "start": bd.weekly_of(VERSIONS),
                       "end": bd.weekly_of(VERSIONS), "cip": self.worker_cip}], self.versions

    def ways(self, cache, cells, procs, att, pool_map=None):
        if self.wit:
            write_wit(att, 1, [], end=self.end)
            write_wit(att, 2, [oline("/".join(map(str, c)), wb=b"[]".hex(),
                                     s=hashlib.md5(str(c).encode()).hexdigest()) for c in cells],
                      end=self.end)
        return [{"pid": 2, "versions": self.versions, "start": bd.weekly_of(VERSIONS),
                 "end": bd.weekly_of(VERSIONS), "cip": self.cip}]

    def job(self, *extra, job_id=None):
        att = os.path.join(self.run, "tmp", "a1")
        with mock.patch.object(bd, "plan_area", self.plan), mock.patch.object(bd, "ways_area", self.ways), \
                mock.patch.object(bd, "release_env"), mock.patch.object(bd, "verify_pins"), \
                mock.patch.object(bd, "check_env"), mock.patch.dict(os.environ):
            os.environ.pop("BNGE_JOIN_WITNESS", None)
            return bd.main(["job", "--run", self.run, "--job-id", job_id or self.jobs[0]["job_id"], "--out", att,
                            "--key", self.key, "--cache", self.dir, *extra]), att

    def test_ok_0_job_json(self):
        code, att = self.job()
        self.assertEqual(code, 0)
        j = json.loads(Path(att, "job.json").read_text())
        self.assertEqual((j["job_id"], j["vkey"], j["fingerprint"], j["attempt"]),
                         (self.jobs[0]["job_id"], self.vk, "f" * 64, "a1"))
        self.assertEqual(j["made"], 16)
        self.assertEqual(hashlib.sha256(decisions.canonical(j["vkey_doc"])).hexdigest()[:32], self.vk,
                         "job.json carries the doc its vkey hashes (run.py hashes it, never its own switches)")
        self.assertEqual(j["records"]["14/4708/6248"]["wb"], hashlib.sha256(b"[]").hexdigest())
        keys = [k for ks in j["keys"].values() for k in ks]
        self.assertEqual(len([k for k in keys if k.startswith("p/")]), 16)
        for bkey, ks in j["keys"].items():
            bx, by = (int(v) for v in bkey.split("/"))
            got = list(Path(att, "12", str(bx)).glob(f"{by}.*.bngd"))
            self.assertEqual(len(got), 1)
            fast._ef.dec_verify_block(got[0].read_bytes(), 12, bx, by, decisions.vkey(VERSIONS)[1],
                                      [fast._ef.dec_public_key(SEED)])

    def test_usage_2(self):
        self.assertEqual(self.job(job_id="9999-nothere")[0], 2)
        os.remove(os.path.join(self.run, "inventory.json"))
        self.assertEqual(self.job()[0], 2)

    def test_missing_or_truncated_witness_5(self):
        self.wit = False
        self.assertEqual(self.job()[0], 5)
        shutil.rmtree(os.path.join(self.run, "tmp"), True)
        self.wit, self.end = True, False
        self.assertEqual(self.job()[0], 5)

    def test_vkey_drift_6(self):
        self.vkey = "0" * 16
        self.assertEqual(self.job()[0], 6)
        self.vkey, self.versions = self.vk, dict(VERSIONS, pipeline=10)
        self.assertEqual(self.job()[0], 6)

    def test_weekly_drift_6(self):
        self.versions = dict(VERSIONS, lanes="l2")
        with mock.patch.object(decisions, "vkey", return_value=(self.vk, decisions.vkey(VERSIONS)[1])):
            self.assertEqual(self.job()[0], 6)

    def test_env_drift_6(self):
        self.plan = mock.Mock(side_effect=bd.Drift("revisit skip"))
        self.assertEqual(self.job()[0], 6)

    def test_worker_cip_drift_6(self):
        # (P2-A: a worker that read another CIP identity than the pins' (here: its build's data builds) is drift)
        self.worker_cip = {"mode": "on", "release": "r", "build": "b", "data_builds": {"lanes": "other"}}
        self.assertEqual(self.job()[0], 6)

    def test_real_job_reaches_pins_6(self):
        # (P1-B: a real `job` process, nothing patched: the release's environment is set before any FROZEN_FIRST
        # module is imported, so it gets as far as the pins (a session that is gone: 6), never "imported before")
        import subprocess
        self.pins["session"] = os.path.join(self.dir, "no-such-session")
        Path(self.run, "pins.json").write_text(json.dumps(self.pins))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BNE_", "BNGE_"))}
        p = subprocess.run([sys.executable, str(HERE.parents[2] / "tools" / "build_decisions.py"), "job",
                            "--run", self.run, "--job-id", self.jobs[0]["job_id"],
                            "--out", os.path.join(self.run, "tmp", "a1"), "--key", self.key, "--cache", self.dir],
                           env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 6, p.stderr[-2000:])
        self.assertIn("pinned session", p.stderr)
        self.assertNotIn("imported before", p.stderr)

    def test_recovery_messages(self):
        for code in (2, 5, 6, 7):
            self.assertTrue(bd.RECOVERY[code])
        self.assertIn("build --run", bd.RECOVERY[5])
        self.assertIn("new run", bd.RECOVERY[6])


# --- assemble (PLAN-v6 5, 6.4, 1.5, 1.8) and client-check (6.5) ------------------------------------------------------
SRC = {"rails": None, "lanes": FakeShards(lane_shard())}
BX, BY = decisions.block_of(CELL)
BLOCK = [tuple(c) for c in bd._block_cells(BX, BY)]
_S = {}


def marker_s(c):
    """A join-free cell's slice digest as a player's Store finds it over SRC (client-check matches it)."""
    if c not in _S:
        _S[c] = decisions.slice_digest(SRC, c, [], joinfree=True)
    return _S[c]


def cs(c):
    return "/".join(str(v) for v in c)


class AssembleBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="asm-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.gens = os.path.join(self.dir, "gen")
        self.vk, self.vkb = decisions.vkey(VERSIONS)
        self.vdoc = decisions.vkey_doc(VERSIONS)    # (now: a test may patch the switches later)
        self.n = 0
        self.fp = self.pins_doc(dict(EnvTest.CFG, expect_vkey=self.vk))["fingerprint"]

    @staticmethod
    def pins_doc(cfg, session="S"):
        """pins.json as cmd_pins writes it for a run of cfg (no weekly manifest pinned): its fingerprint the semantic
        pins' sha256, as check_frozen recomputes it."""
        cip = cfg["cip"]
        sem = {"cip": dict(cip, data_builds={}) if cip["mode"] == "on" else {"mode": "off"},
               "overture": cfg["overture"], "dem": {"release": cfg["dem_release"], "source_id": None},
               "weekly_expect": bd.weekly_of(VERSIONS), "expect_vkey": cfg.get("expect_vkey")}
        return bd.make_pins(session, {}, sem)

    def make_run(self, jobs, base=None):
        """A run folder with committed jobs: jobs [(cells, {cell: plan bytes or None (not made)}, opts)]."""
        self.n += 1
        run = os.path.join(self.dir, f"run{self.n}")
        os.makedirs(run)
        Path(run, "config.json").write_text(json.dumps(dict(EnvTest.CFG, expect_vkey=self.vk)))
        inv_jobs = []
        for i, (cells, plans, opts) in enumerate(jobs):
            cells = sorted(list(c) for c in cells)
            h = hashlib.sha256(bd.canonical(cells)).hexdigest()
            jid = f"{i:04d}-{h[:12]}"
            inv_jobs.append({"job_id": jid, "name": f"j{i}", "cells": cells})
            self.make_job(os.path.join(run, "jobs", jid), jid, h, plans, **opts)
        inv = {"run_id": f"run{self.n}", "created": "2026-12-17T00:00:00Z", "commit": "c" * 40, "native": 703,
               "expect_vkey": self.vk, "base_manifest_sha256": base, "fingerprint": self.fp, "jobs": inv_jobs}
        Path(run, "inventory.json").write_bytes(bd.canonical(inv))
        Path(run, "pins.json").write_bytes(bd.canonical(self.pins_doc(dict(EnvTest.CFG, expect_vkey=self.vk))))
        return run

    def make_job(self, out, jid, cells_sha, plans, via=None, facts=(), drops=(), wb=None, fp=None):
        """A committed job folder as cmd_job writes it: its blocks (bd.block_items / bd.pack_job) and job.json."""
        os.makedirs(out)
        recs, ways, records = [], {}, {}
        for i, (c, data) in enumerate(sorted(plans.items())):
            if data is None:
                continue
            pf = os.path.join(out, f"p{i}.npz")
            Path(pf).write_bytes(data)
            recs.append({"plans": list(c), "sig": "w1s1", "path": pf, "versions": VERSIONS})
        for c in facts:
            recs.append({"facts": "specs", "layer": "roads", "extra": [True], "cell": cs(c),
                         "versions": json.dumps(VERSIONS), "data": "[1]"})
        for c in plans:
            for rc in decisions.ring(c, decisions.RING_PLANS):
                rc = tuple(rc)
                w = (wb or {}).get(rc, fast._ef.dec_ways_record(True, [], 0, 0))
                s = marker_s(rc) if rc not in (wb or {}) else hashlib.md5(w).hexdigest()
                ways[rc] = (w, s)
                records[cs(rc)] = {"wb": hashlib.sha256(w).hexdigest(), "s": s,
                                   "parts": {"lanes": ["l1", (via or {}).get(rc, "weekly")]}}
        meta = {}
        by_block, dr = bd.block_items(recs, ways, VERSIONS, set(plans), {}, meta)
        keys = bd.pack_job(by_block, out, self.vkb, SEED)
        for f in Path(out).glob("p*.npz"):
            f.unlink()
        doc = {"job_id": jid, "attempt": "a1", "cells_sha256": cells_sha, "vkey": self.vk, "fingerprint": fp or self.fp,
               "versions": VERSIONS, "vkey_doc": self.vdoc, "keys": keys, "records": records, "made": len(meta),
               "drops": dr + list(drops), "stats": {}}
        Path(out, "job.json").write_bytes(bd.canonical(doc))

    def assemble(self, run, parent=None, accept=None):
        return bd.assemble(run, parent, self.gens, accept, SEED)

    def main(self, run, parent=None, accept=None):
        with mock.patch.object(bd, "release_env"), mock.patch.object(bd, "verify_pins"):
            key = os.path.join(self.dir, "k")
            Path(key).write_text(SEED.hex())
            return bd.main(["assemble", "--run", run, "--parent", parent or "none", "--gens", self.gens,
                            "--accept", accept or "none", "--key", key, "--cache", self.dir])

    def items(self, gen):
        """{full key: bytes} of a generation's blocks (signatures checked)."""
        out = {}
        for p in Path(gen, "12").glob("*/*.bngd"):
            body = p.read_bytes()
            bx, by = int(p.parent.name), int(p.name.split(".")[0])
            fast._ef.dec_verify_block(body, 12, bx, by, self.vkb, [fast._ef.dec_public_key(SEED)])
            for k in fast._ef.dec_block_info(body)[4]:
                out[k] = fast._ef.dec_block_item(body, k)
        return out

    def gen_json(self, gen):
        return json.loads(Path(gen, "gen.json").read_text())

    def all16(self, data=b"npz"):
        return {c: data for c in BLOCK}

    def accept_file(self, entries, name="accept.json"):
        p = os.path.join(self.dir, name)
        Path(p).write_text(json.dumps(entries))
        return p


def plan_keys(items):
    return sorted(k for k in items if k.startswith("p/"))


@unittest.skipUnless(HAVE_RULE2, "earthfast slice rule 2 not built")
class AssembleTest(AssembleBase):
    def test_same_block_disjoint_jobs_both_kept(self):
        a, b = BLOCK[:8], BLOCK[8:]
        run = self.make_run([(a, {c: b"A" for c in a}, {}), (b, {c: b"B" for c in b}, {})])
        gen = self.assemble(run)
        self.assertEqual(os.path.dirname(gen), os.path.join(self.gens, self.vk))
        items = self.items(gen)
        self.assertEqual(len(plan_keys(items)), 16)
        got = {decisions.base_key(k): v for k, v in items.items() if k.startswith("p/")}
        for c in a:
            self.assertEqual(got[decisions.plans_key("w1s1", c)], b"A")
        for c in b:
            self.assertEqual(got[decisions.plans_key("w1s1", c)], b"B")
        g = self.gen_json(gen)
        self.assertEqual(g["vkey"], self.vk)
        self.assertEqual(sorted(g["counts"]["jobs"]), sorted(j for j in os.listdir(os.path.join(run, "jobs"))))
        for c in g["counts"]["jobs"].values():
            self.assertEqual((c["made"], c["taken"], c["superseded"]), (8, 8, 0))
        self.assertEqual(g["findings"], [])
        self.assertEqual(g["manifest_sha256"], hashlib.sha256(Path(gen, "manifest.bngm").read_bytes()).hexdigest())
        self.assertFalse([n for n in os.listdir(os.path.join(self.gens, self.vk)) if n.startswith(".tmp")])

    def test_job_vkey_doc_not_its_versions_drift(self):
        # (P1-C: job.json's vkey_doc (what run.py hashed) must be the doc of its versions under the release's env)
        run = self.make_run([(BLOCK, self.all16(), {})])
        (jd,) = Path(run, "jobs").iterdir()
        d = json.loads(Path(jd, "job.json").read_text())
        Path(jd, "job.json").write_bytes(bd.canonical(dict(d, vkey_doc=dict(d["vkey_doc"], switches="0" * 40))))
        with self.assertRaises(bd.Drift):
            self.assemble(run)

    def test_items_disagree_fails(self):
        a, b = BLOCK[:9], BLOCK[8:]              # (cell 8 made by both, other bytes, the same dep)
        run = self.make_run([(a, {c: b"A" for c in a}, {}), (b, {c: b"B" for c in b}, {})])
        with self.assertRaises(bd.ItemsDisagree):
            self.assemble(run)
        self.assertEqual(self.main(run), 5)
        self.assertFalse(os.path.isdir(os.path.join(self.gens, self.vk)) and
                         [n for n in os.listdir(os.path.join(self.gens, self.vk)) if not n.startswith(".tmp")])

    def test_reassemble_onto_newer_parent_keeps_parent_item(self):
        g0 = self.assemble(self.make_run([(BLOCK, self.all16(b"v0"), {})]))
        m0 = self.gen_json(g0)["manifest_sha256"]
        x = BLOCK[5]
        g1 = self.assemble(self.make_run([([x], {x: b"P1"}, {})], base=m0), parent=g0)   # (P: X refreshed)
        run = self.make_run([(BLOCK, self.all16(b"J"), {})], base=m0)                   # (made on B = g0)
        g2 = self.assemble(run, parent=g1)
        got = {decisions.base_key(k): v for k, v in self.items(g2).items() if k.startswith("p/")}
        self.assertEqual(got[decisions.plans_key("w1s1", x)], b"P1", "P's newer item stays")
        self.assertEqual(sum(1 for v in got.values() if v == b"J"), 15)
        g = self.gen_json(g2)
        (c,) = g["counts"]["jobs"].values()
        self.assertEqual((c["made"], c["taken"], c["superseded"]), (16, 15, 1))
        self.assertEqual(g["parent_manifest_sha256"], self.gen_json(g1)["manifest_sha256"])
        self.assertEqual(g["base_manifest_sha256"], m0)

    def test_gen_id_differs_by_parent_and_accept(self):
        g0 = self.assemble(self.make_run([(BLOCK, self.all16(b"v0"), {})]))
        run = self.make_run([(BLOCK, self.all16(b"v1"), {})])
        ids = {os.path.basename(self.assemble(run)), os.path.basename(self.assemble(run, parent=g0)),
               os.path.basename(self.assemble(run, accept=self.accept_file([])))}
        self.assertEqual(len(ids), 3)
        g = self.gen_json(os.path.join(self.gens, self.vk, sorted(ids)[0]))
        want = hashlib.sha256(bd.canonical({k: g[k] for k in ("manifest_sha256", "run_id", "parent_manifest_sha256",
                                                              "accept_sha256")})).hexdigest()[:16]
        self.assertEqual(g["gen_id"], want)

    def test_existing_gen_must_be_equal(self):
        run = self.make_run([(BLOCK, self.all16(), {})])
        g = self.assemble(run)
        self.assertEqual(self.assemble(run), g, "equal inputs: the equal folder reused")
        self.assertEqual(self.main(run), 0)
        Path(g, "gen.json").write_bytes(Path(g, "gen.json").read_bytes() + b" ")
        with self.assertRaises(bd.JobFailed):
            self.assemble(run)
        self.assertEqual(self.main(run), 5)

    def test_zero_jobs_refused(self):
        run = self.make_run([])
        with self.assertRaises(bd.Usage):
            self.assemble(run)
        self.assertEqual(self.main(run), 2)

    def test_first_generation_hole_is_plan_missing(self):
        hole = BLOCK[3]
        run = self.make_run([(BLOCK, {**self.all16(), hole: None}, {})])
        with self.assertRaises(bd.Verdict) as e:
            self.assemble(run)
        self.assertEqual([(f["category"], f["key"]) for f in e.exception.findings], [("plan_missing", cs(hole))])
        self.assertEqual(self.main(run), 5)
        acc = self.accept_file([{"vkey": self.vk, "category": "plan_missing", "key": cs(hole), "deps": [],
                                 "note": "open water"}])
        g = self.assemble(run, accept=acc)
        self.assertEqual(len(plan_keys(self.items(g))), 15)
        gj = self.gen_json(g)
        self.assertEqual(gj["accept_sha256"], hashlib.sha256(Path(acc).read_bytes()).hexdigest())
        self.assertEqual(gj["accept"], Path(acc).read_text())
        self.assertEqual([f["key"] for f in gj["findings"]], [cs(hole)])

    def test_accept_plan_does_not_excuse_fact(self):
        fk = decisions.facts_key("roads", "specs", [True], cs(CELL))
        drop = {"category": "ring_missing", "key": fk, "cells": [[cs(FAR), "unread"]]}
        run = self.make_run([(BLOCK, self.all16(), {"drops": [drop]})])
        with self.assertRaises(bd.Verdict) as e:
            self.assemble(run)
        (f,) = e.exception.findings
        self.assertEqual((f["category"], f["key"], f["deps"]), ("ring_missing", fk, [cs(FAR)]))
        pk = decisions.plans_key("w1s1", CELL)
        for wrong in ({"category": "ring_missing", "key": pk, "deps": [cs(FAR)]},
                      {"category": "plan_missing", "key": cs(CELL), "deps": []},
                      {"category": "ring_missing", "key": fk, "deps": []}):
            with self.assertRaises(bd.Verdict):
                self.assemble(run, accept=self.accept_file([dict(wrong, vkey=self.vk, note="")]))
        ok = {"vkey": self.vk, "category": "ring_missing", "key": fk, "deps": [cs(FAR)], "note": "reviewed"}
        self.assertTrue(os.path.isdir(self.assemble(run, accept=self.accept_file([ok]))))
        with self.assertRaises(bd.Verdict):         # (another vkey's entry excuses nothing)
            self.assemble(run, accept=self.accept_file([dict(ok, vkey="0" * 32)]))

    def test_job_without_plans_is_plan_missing_even_if_parent_has_them(self):
        g0 = self.assemble(self.make_run([(BLOCK, self.all16(b"v0"), {})]))
        m0 = self.gen_json(g0)["manifest_sha256"]
        other = [(14, FAR[1] + 8, FAR[2] + c) for c in range(2)]
        run = self.make_run([(BLOCK, {c: None for c in BLOCK}, {}), (other, {c: b"o" for c in other}, {})], base=m0)
        with self.assertRaises(bd.Verdict) as e:
            self.assemble(run, parent=g0)
        got = [(f["category"], f["key"]) for f in e.exception.findings]
        self.assertEqual(got, [("plan_missing", cs(c)) for c in sorted(BLOCK)])
        self.assertEqual(self.main(run, parent=g0), 5)
        self.assertEqual(sorted(os.listdir(os.path.join(self.gens, self.vk))), [os.path.basename(g0)])

    def test_lost_plan_cell_is_a_finding(self):
        g0 = self.assemble(self.make_run([(BLOCK, self.all16(b"v0"), {})]))
        m0 = self.gen_json(g0)["manifest_sha256"]
        c0 = BLOCK[0]
        run = self.make_run([([c0], {c0: b"same"}, {})], base=m0)
        g = self.assemble(run, parent=g0)       # (equal ways: nothing retired, nothing lost)
        self.assertEqual(len(plan_keys(self.items(g))), 16)
        self.assertEqual(self.gen_json(g)["counts"]["blocks"][f"{BX}/{BY}"]["retired"], 0)
        # (the run changes c0's ways: P's items whose ring holds it are retired, the unreplaced ones' cells lost)
        run = self.make_run([([c0], {c0: b"n"}, {"wb": {c0: fast._ef.dec_ways_record(True, ["101"], 0, 1)}})],
                            base=m0)
        hit = sorted(c for c in BLOCK if c0 in {tuple(r) for r in decisions.ring(c, decisions.RING_PLANS)})
        with self.assertRaises(bd.Verdict) as e:
            self.assemble(run, parent=g0)
        self.assertEqual([(f["category"], f["key"]) for f in e.exception.findings],
                         [("lost", cs(c)) for c in hit if c != c0])
        acc = self.accept_file([{"vkey": self.vk, "category": "lost", "key": cs(c), "deps": [], "note": ""}
                                for c in hit if c != c0])
        g = self.assemble(run, parent=g0, accept=acc)
        b = self.gen_json(g)["counts"]["blocks"][f"{BX}/{BY}"]
        self.assertEqual((b["retired"], b["retired_unreplaced"]), (len(hit), len(hit) - 1))
        self.assertEqual(len(plan_keys(self.items(g))), 16 - (len(hit) - 1))

    def test_zero_plan_items_refused(self):
        other = [(14, FAR[1] + 8, FAR[2])]
        acc = self.accept_file([{"vkey": self.vk, "category": "plan_missing", "key": cs(other[0]), "deps": [],
                                 "note": ""}])
        run = self.make_run([(other, {other[0]: None}, {})])
        with self.assertRaises(bd.JobFailed):
            self.assemble(run, accept=acc)

    def test_assemble_without_job_folder_fails(self):
        run = self.make_run([(BLOCK, self.all16(), {})])
        shutil.rmtree(os.path.join(run, "jobs"))
        self.assertEqual(self.main(run), 5)


@unittest.skipUnless(HAVE_RULE2, "earthfast slice rule 2 not built")
class CrossJobTest(AssembleBase):
    def test_cross_job_via_disagreement_no_record(self):
        """Two jobs with equal w/ bytes and s for a shared ring cell, one reading it via cip, one via weekly: the cell
        has no record, every item whose ring holds it is ring_missing (PLAN-v6 1.5)."""
        a, b = BLOCK[:4], BLOCK[12:]
        shared = (14, BX * 4 + 1, BY * 4 - 1)       # (in a ring of half of both jobs' plans)
        ra = {tuple(c) for x in a for c in decisions.ring(x, 2)}
        rb = {tuple(c) for x in b for c in decisions.ring(x, 2)}
        self.assertIn(shared, ra & rb)
        run = self.make_run([(a, {c: b"A" for c in a}, {"via": {shared: "cip"}}),
                             (b, {c: b"B" for c in b}, {"via": {shared: "weekly"}})])
        with self.assertRaises(bd.Verdict) as e:
            self.assemble(run)
        fs = e.exception.findings
        want = sorted(decisions.plans_key("w1s1", c) for c in a + b if shared in {tuple(r) for r in
                                                                              decisions.ring(c, 2)})
        self.assertEqual(len(want), 4)
        self.assertEqual(sorted(f["key"] for f in fs), want)
        for f in fs:
            self.assertEqual((f["category"], f["deps"], f["why"]), ("ring_missing", [cs(shared)], "disagree"))
        acc = self.accept_file([{"vkey": self.vk, "category": f["category"], "key": f["key"], "deps": f["deps"],
                                 "note": ""} for f in fs])
        items = self.items(self.assemble(run, accept=acc))
        self.assertEqual(len(plan_keys(items)), 8 - len(want))
        self.assertNotIn(decisions.ways_key(shared), items, "no record: its w/ is not taken")

    def test_equal_parts_one_record(self):
        a, b = BLOCK[:4], BLOCK[12:]
        run = self.make_run([(a, {c: b"A" for c in a}, {}), (b, {c: b"B" for c in b}, {})])
        self.assertEqual(len(plan_keys(self.items(self.assemble(run)))), 8)

    def test_agree_record_role(self):
        r = {"cell": "14/1/2", "role": "record", "wb": "aa", "s": "s1", "parts": {"lanes": ["l1", "weekly"]}}
        recs, why = bd.agree([r, dict(r)])
        self.assertEqual(recs["14/1/2"], {"wb": "aa", "s": "s1", "parts": {"lanes": ["l1", "weekly"]}})
        recs, why = bd.agree([r, dict(r, parts={"lanes": ["l1", "cip"]})])
        self.assertEqual((recs, why), ({}, {"14/1/2": "disagree"}))
        recs, why = bd.agree([r, dict(r, wb="bb")])
        self.assertEqual(why, {"14/1/2": "disagree"})


class FrozenIdentityTest(AssembleBase):
    """Codex impl r2 P2-A: assemble and client-check hold the run to its frozen identities: the pins' fingerprint
    recomputed, their Overture and DEM releases the config's, the seeded session verified before assembly, and the
    CIP reader, weekly builds and effective releases client-check reads the pinned ones."""

    def test_check_frozen_recomputes_the_fingerprint(self):
        run = self.make_run([])
        cfg = json.loads(Path(run, "config.json").read_text())
        self.assertEqual(bd.check_frozen(run, cfg)["fingerprint"], self.fp)
        pins = json.loads(Path(run, "pins.json").read_text())
        forged = dict(pins, semantic=dict(pins["semantic"], weekly_expect={"lanes": "other"}))   # (fingerprint kept)
        Path(run, "pins.json").write_bytes(bd.canonical(forged))
        with self.assertRaises(bd.Drift):
            bd.check_frozen(run, cfg)
        for k, v in (("overture", "2025-other"), ("dem_release", "d8")):
            other = self.pins_doc(dict(cfg, **{k: v}))      # (self-consistent, the inventory made under it)
            Path(run, "pins.json").write_bytes(bd.canonical(other))
            inv = json.loads(Path(run, "inventory.json").read_text())
            Path(run, "inventory.json").write_bytes(bd.canonical(dict(inv, fingerprint=other["fingerprint"])))
            with self.assertRaises(bd.Drift, msg=k):
                bd.check_frozen(run, cfg)

    def test_assemble_verifies_the_session_first(self):
        run = self.make_run([])
        seen = []

        def gone(pins, cache):
            seen.append((pins["fingerprint"], cache))
            raise bd.Drift("the pinned session is gone")
        with mock.patch.object(bd, "release_env"), mock.patch.object(bd, "verify_pins", gone), \
                mock.patch.object(bd, "assemble") as asm:
            key = os.path.join(self.dir, "k")
            Path(key).write_text(SEED.hex())
            rc = bd.main(["assemble", "--run", run, "--parent", "none", "--gens", self.gens, "--accept", "none",
                          "--key", key, "--cache", self.dir])
        self.assertEqual((rc, seen), (bd.EXIT_DRIFT, [(self.fp, self.dir)]))
        asm.assert_not_called()

    def test_client_check_rechecks_cip_weekly_and_releases(self):
        import mtrelease
        run = self.make_run([])
        cfg = EnvTest.CFG
        good = dict(VERSIONS, overture=cfg["overture"])

        def check(reader=None, vers=None, dem="d7"):
            md = mock.Mock(cip=reader or _PinReader(build="b9", release=cfg["cip"]["release"], data={}))
            md.versions.return_value = vers or good
            with mock.patch.object(bd, "release_env"), mock.patch.object(bd, "verify_pins"), \
                    mock.patch.object(bd, "_md", return_value=md), mock.patch.object(bd, "wait_weekly"), \
                    mock.patch.object(mtrelease, "MT_CDN_RELEASE", dem), \
                    mock.patch.object(bd, "client_check", return_value={}) as cc, \
                    mock.patch.object(bd, "record_check"):
                rc = bd.main(["client-check", "--run", run, "--gen", self.gens, "--cache", self.dir])
            return rc, cc.called
        self.assertEqual(check(), (bd.EXIT_OK, True))
        for why, kw in (("index unreadable", {"reader": _PinReader(build="b9", release=cfg["cip"]["release"],
                                                                    meta=False)}),
                        ("other data builds", {"reader": _PinReader(build="b9", release=cfg["cip"]["release"],
                                                                     data={"lanes": "x"})}),
                        ("other weekly", {"vers": dict(good, lanes="l2")}),
                        ("other overture", {"vers": dict(good, overture="2025-other")}),
                        ("other dem", {"dem": None})):
            self.assertEqual(check(**kw), (bd.EXIT_DRIFT, False), why)


@unittest.skipUnless(HAVE_RULE2, "earthfast slice rule 2 not built")
class ClientCheckTest(AssembleBase):
    def test_client_check_per_job(self):
        a, b = BLOCK[:8], BLOCK[8:]
        run = self.make_run([(a, {c: b"A" for c in a}, {}), (b, {c: b"B" for c in b}, {})])
        gen = self.assemble(run)
        pub = fast._ef.dec_public_key(SEED).hex()
        with mock.patch.dict(os.environ, {"BNGE_DECISIONS_PUBKEY": pub}):
            got = bd.client_check(run, gen, os.path.join(self.dir, "cc1"), sources=SRC)
            self.assertEqual(sorted(got.values()), [8, 8])
            with self.assertRaises(bd.Usage):           # (a fresh cache folder only)
                bd.client_check(run, gen, os.path.join(self.dir, "cc1"), sources=SRC)
            other = {"rails": None, "lanes": FakeShards(lane_shard(lanes_101="7"), built="b2")}
            with mock.patch.object(decisions, "slice_digest", return_value="0" * 32):
                with self.assertRaises(bd.JobFailed):    # (a player's dep differs: the check fails)
                    bd.client_check(run, gen, os.path.join(self.dir, "cc2"), sources=other)
            Path(gen, "manifest.bngm").write_bytes(Path(gen, "manifest.bngm").read_bytes() + b"x")
            with self.assertRaises(bd.JobFailed):
                bd.client_check(run, gen, os.path.join(self.dir, "cc3"), sources=SRC)

    def test_client_check_verify_identity_and_island_count(self):
        """tq557 D3 S9 (T21 builder side, T22): client-check's Store keeps the identity map (verify=True), an answer
        replaced fails the check as verify_identity; the generation's facts items counted by island eligibility
        (summary["island"] (n, m), island_line)."""
        a = BLOCK[:8]
        run = self.make_run([(a, {c: b"A" for c in a}, {"facts": a[:3]})])
        gen = self.assemble(run)
        pub = fast._ef.dec_public_key(SEED).hex()
        seen = []
        real = decisions.Store

        class S(real):
            def __init__(self, *args, **kw):
                seen.append(kw.get("verify"))
                super().__init__(*args, **kw)
        with mock.patch.dict(os.environ, {"BNGE_DECISIONS_PUBKEY": pub}):
            summary = {}
            with mock.patch.object(decisions, "Store", S):
                bd.client_check(run, gen, os.path.join(self.dir, "cc1"), sources=SRC, summary=summary)
            self.assertEqual(seen, [True])
            n, m = summary["island"]
            self.assertEqual(m, 3, "the generation's three facts items")
            self.assertLessEqual(n, m)
            self.assertEqual(bd.island_line(summary), f"island: {n} of 3 facts items")
            with mock.patch.object(decisions.Store, "island", lambda *a, **k: True):
                summary = {}
                bd.client_check(run, gen, os.path.join(self.dir, "cc2"), sources=SRC, summary=summary)
                self.assertEqual(summary["island"], (3, 3))
            with mock.patch.object(decisions.Store, "dep", side_effect=decisions.IdentityChanged("lanes of 14/1/2")):
                with self.assertRaises(bd.JobFailed) as cm:
                    bd.client_check(run, gen, os.path.join(self.dir, "cc3"), sources=SRC)
            self.assertIn("verify_identity", str(cm.exception))
            for why in ("unavailable", "unidentified"):     # (Codex r4 P2-5: an answer not verified fails it too)
                err = decisions.AnswerUnverified(f"lanes of 14/1/2: {why}")
                with mock.patch.object(decisions.Store, "dep", side_effect=err):
                    with self.assertRaises(bd.JobFailed) as cm:
                        bd.client_check(run, gen, os.path.join(self.dir, f"cc4{why}"), sources=SRC)
                self.assertIn(why, str(cm.exception))

    def test_client_check_checks_the_taken_keys_assemble_wrote(self):
        # (Codex tq557 r1 P2-B: the keys each job got into the generation are written by assemble (taken.json, its
        # sha256 in gen.json); client-check checks exactly those: one missing from the generation fails it)
        a, b = BLOCK[:8], BLOCK[8:]
        run = self.make_run([(a, {c: b"A" for c in a}, {}), (b, {c: b"B" for c in b}, {})])
        gen = self.assemble(run)
        tb = Path(gen, "taken.json").read_bytes()
        taken = json.loads(tb)
        gj = self.gen_json(gen)
        self.assertEqual(gj["taken_sha256"], hashlib.sha256(tb).hexdigest())
        self.assertEqual(sorted(taken), sorted(gj["counts"]["jobs"]))
        self.assertEqual({j: len(v) for j, v in taken.items()}, {j: c["taken"] for j, c in gj["counts"]["jobs"].items()})
        self.assertEqual(tb, bd.canonical(taken))
        pub = fast._ef.dec_public_key(SEED).hex()

        def check(name):
            return bd.client_check(run, gen, os.path.join(self.dir, name), sources=SRC)
        with mock.patch.dict(os.environ, {"BNGE_DECISIONS_PUBKEY": pub}):
            self.assertEqual(check("cc0"), {j: len(v) for j, v in taken.items()})
            jid = sorted(taken)[0]
            k = taken[jid][0]
            bad = dict(taken, **{jid: sorted(taken[jid] + [k.split("@")[0] + "@" + "0" * 16])})
            # (Codex impl r2 P3: a shortened list, or one key twice, fails even with its sha256 in gen.json: each
            # list is distinct and as long as gen.json's counts.jobs[jid].taken)
            short = dict(taken, **{jid: taken[jid][1:]})
            dup = dict(taken, **{jid: sorted(taken[jid][1:] + [k, k])})
            for n, body, sha in (("cc1", bd.canonical(bad), None), ("cc2", tb + b" ", None),
                                 ("cc3", bd.canonical(bad), hashlib.sha256(bd.canonical(bad)).hexdigest()),
                                 ("cc5", bd.canonical(short), hashlib.sha256(bd.canonical(short)).hexdigest()),
                                 ("cc6", bd.canonical(dup), hashlib.sha256(bd.canonical(dup)).hexdigest())):
                Path(gen, "taken.json").write_bytes(body)
                if sha:
                    Path(gen, "gen.json").write_bytes(bd.canonical(dict(gj, taken_sha256=sha)))
                with self.assertRaises(bd.JobFailed, msg=n):
                    check(n)
            os.remove(Path(gen, "taken.json"))
            with self.assertRaises(bd.JobFailed):
                check("cc4")
