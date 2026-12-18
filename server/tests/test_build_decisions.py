"""tools/build_decisions.py: the shared decision archives' builder. Only plans made with the final map data versions
(the weekly datasets' builds included) are packed and count as done, so a cold cache's first plans, keyed before the
weekly manifests came, are planned again instead of dropped for good; the workers wait for those manifests; each
item's ring digest is the one a player's server makes from its own shards (decisions.Store); a rebuilt block is a new
file name (its content hash) with the old one retired, its items replaced by base key and the others kept; the plan
cache's revisit keys follow the map data's versions once they come (plancache.PlanCache.persist)."""
import hashlib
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
            self.assertEqual(os.environ["BNE_REVISIT_SKIP"], "plans,cellfacts")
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

    def test_release_env_requires_xsec_off(self):
        import railtags
        import revisit
        with mock.patch.object(railtags, "XSEC_ON", True), mock.patch.object(revisit, "ON", True), \
                mock.patch.object(revisit, "SKIP", {"plans", "cellfacts"}), self.assertRaises(bd.Drift) as e:
            bd.check_env(tempfile.gettempdir())
        self.assertIn("XSEC", str(e.exception))

    def test_worker_refuses_without_revisit_skip(self):
        import revisit
        with mock.patch.object(revisit, "SKIP", {"plans"}), self.assertRaises(bd.Drift):
            bd.check_env(tempfile.gettempdir())
        with mock.patch.object(revisit, "SKIP", {"plans", "cellfacts"}), mock.patch.object(revisit, "ON", False), \
                self.assertRaises(bd.Drift):
            bd.check_env(tempfile.gettempdir())

    def test_decisions_on_or_bake_packs_refused(self):
        import bakepack
        import revisit
        with mock.patch.object(revisit, "SKIP", {"plans", "cellfacts"}), mock.patch.object(revisit, "ON", True):
            with mock.patch.dict(os.environ, {decisions.ENV: "on"}), self.assertRaises(bd.Drift):
                bd.check_env(tempfile.gettempdir())
            with mock.patch.object(bakepack, "packs", return_value=["x.pack"]), self.assertRaises(bd.Drift):
                bd.check_env(tempfile.gettempdir())
            with mock.patch.dict(os.environ, {decisions.ENV: "off"}):
                bd.check_env(tempfile.gettempdir())

    def test_job_loads_no_derived_kind(self):
        """Reduced (no planning fixture here; the dry run is the whole job): under the release env's skip, the
        revisit kinds a plan or a fact would be reused from are never looked up in the cache's stores."""
        import revisit
        with mock.patch.object(revisit, "SKIP", {"plans", "cellfacts"}), mock.patch.object(revisit, "ON", True), \
                mock.patch("revisitpack.store_for", side_effect=AssertionError("a derived kind read")):
            for kind in ("plans", "cellfacts"):
                self.assertIsNone(revisit._load(tempfile.gettempdir(), kind, "k"))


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
        self.pins = {"session": "S", "semantic": {"weekly_expect": bd.weekly_of(VERSIONS)}, "fingerprint": "f" * 64}
        Path(self.run, "pins.json").write_text(json.dumps(self.pins))
        Path(self.run, "inventory.json").write_text(json.dumps(
            {"run_id": "r", "expect_vkey": self.vk, "fingerprint": "f" * 64, "jobs": self.jobs}))
        self.key = os.path.join(self.dir, "k")
        Path(self.key).write_text(SEED.hex())
        self.npz = os.path.join(self.dir, "p.npz")
        Path(self.npz).write_bytes(b"npz")
        self.versions, self.vkey, self.wit, self.end = VERSIONS, self.vk, True, True

    def plan(self, cache, cells, procs, work, label, attempt=None, pool_map=None):
        recs = [{"plans": c[:3], "sig": "w1s1", "path": self.npz, "versions": self.versions} for c in cells]
        return recs, [{"pid": 1, "versions": self.versions, "vkey": self.vkey, "start": bd.weekly_of(VERSIONS),
                       "end": bd.weekly_of(VERSIONS)}], self.versions

    def ways(self, cache, cells, procs, att, pool_map=None):
        if self.wit:
            write_wit(att, 1, [], end=self.end)
            write_wit(att, 2, [oline("/".join(map(str, c)), wb=b"[]".hex(),
                                     s=hashlib.md5(str(c).encode()).hexdigest()) for c in cells],
                      end=self.end)
        return [{"pid": 2, "versions": self.versions, "start": bd.weekly_of(VERSIONS),
                 "end": bd.weekly_of(VERSIONS)}]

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

    def test_recovery_messages(self):
        for code in (2, 5, 6, 7):
            self.assertTrue(bd.RECOVERY[code])
        self.assertIn("build --run", bd.RECOVERY[5])
        self.assertIn("new run", bd.RECOVERY[6])
