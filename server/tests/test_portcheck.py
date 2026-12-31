"""The port's byte-identity tools (tools/portcheck, the Rust port plan's phase 0b) on made-up outputs: identical
builds compare as identical, a moved float, a -0.0, a changed pixel or a file one side lacks do not; the fields that only
say in which order things were sent are left out; the session plays the launcher's options and the mod's hello."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "portcheck"))
sys.path.insert(0, str(ROOT))
import build  # noqa: E402
import depmap  # noqa: E402
import factcmp  # noqa: E402
import geocmp  # noqa: E402
import msgs  # noqa: E402
import pcommon  # noqa: E402
import plancmp  # noqa: E402
import session  # noqa: E402


def quiet(fn, *a):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = fn(*a)
    return code, buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.a, self.b = os.path.join(self.tmp, "A"), os.path.join(self.tmp, "B")


class PlansFactsTest(Base):
    def plans(self, root, z):
        d = os.path.join(root, "plans", "p")
        os.makedirs(d, exist_ok=True)
        roads = [{"fid": "w1", "half": 3.5}] if z else []
        meta = np.frombuffer(json.dumps({"plans": roads}).encode(), np.uint8)
        np.savez(os.path.join(d, "14_1_2.npz"), meta=meta, z=np.asarray(z, np.float64),
                 p_n=np.array([len(z)] if z else [], np.int64))
        pcommon.write_json(os.path.join(d, "index.json"), {"cells": ["14/1/2"], "plans": {"14_1_2": {"complete": True}}})

    def test_plans(self):
        self.plans(self.a, [1.0, 2.0])
        self.plans(self.b, [1.0, 2.0])
        self.assertEqual(quiet(plancmp.main, [self.a, self.b, "--places", "p"])[0], 0)
        self.plans(self.b, [1.0, 2.0 + 2 ** -40])
        code, out = quiet(plancmp.main, [self.a, self.b, "--places", "p"])
        self.assertEqual(code, 1)
        self.assertIn("z: 1 of 2 values differ", out)
        self.plans(self.b, [1.0, -0.0 + 2.0])
        self.plans(self.a, [1.0, 2.0])
        os.remove(os.path.join(self.b, "plans", "p", "14_1_2.npz"))
        code, out = quiet(plancmp.main, [self.a, self.b, "--places", "p"])
        self.assertEqual(code, 1)
        self.assertIn("one side only", out)

    def test_missing_or_aliased_outputs(self):
        for compare in (plancmp.main, factcmp.main):
            self.assertNotEqual(quiet(compare, [self.a, self.b, "--places", "p"])[0], 0)
            with self.assertRaises(SystemExit):
                compare([self.a, self.a])
        for root in (self.a, self.b):
            self.plans(root, [1.0])
            os.remove(os.path.join(root, "plans", "p", "14_1_2.npz"))
        self.assertNotEqual(quiet(plancmp.main, [self.a, self.b, "--places", "p"])[0], 0)

    def test_unfinished_build_and_changed_metadata_bytes(self):
        for root in (self.a, self.b):
            self.plans(root, [1.0])
        mark = Path(self.b) / "build-p.pending"
        mark.touch()
        for compare in (factcmp.main, plancmp.main):
            with self.assertRaisesRegex(SystemExit, "incomplete build"):
                compare([self.a, self.b, "--places", "p"])
        mark.unlink()
        for root, data in ((self.a, b'{"a": 1}'), (self.b, b'{"a":1 }')):
            np.savez(Path(root) / "plans/p/14_1_2.npz", meta=np.frombuffer(data, np.uint8))
        self.assertNotEqual(quiet(plancmp.main, [self.a, self.b, "--places", "p"])[0], 0)

    def test_short_missing_and_verified_empty_cells(self):
        for root in (self.a, self.b):
            self.plans(root, [])
            (Path(root) / "facts/p").mkdir(parents=True)
        cell = "14/1/2"
        plan = {"14_1_2": {"complete": True}}
        for plans, cells, counts, ok in (
                (plan, [cell], {cell: 0}, True),
                ({"14_1_2": {"complete": False}}, [cell], {cell: 0}, False),
                (plan, [cell, "14/2/3"], {cell: 0, "14/2/3": 0}, False),
                (plan, [cell], {}, False)):
            for root in (self.a, self.b):
                pcommon.write_json(os.path.join(root, "plans/p/index.json"),
                                   {"cells": cells, "plans": plans, "road_features": counts})
            for compare in (plancmp.main, factcmp.main):
                with self.subTest(plans=plans, cells=cells, compare=compare.__module__):
                    self.assertEqual(quiet(compare, [self.a, self.b, "--places", "p"])[0] == 0, ok)

    def test_writer_excludes_other_writers_and_readers(self):
        for root in (self.a, self.b):
            self.plans(root, [1.0])
        with pcommon.output_lock(self.a, writing=True):
            with self.assertRaisesRegex(SystemExit, "cannot lock"):
                with pcommon.output_lock(self.a, writing=True):
                    self.fail("second writer acquired lock")
            with self.assertRaisesRegex(SystemExit, "cannot lock"):
                plancmp.main([self.a, self.b, "--places", "p"])
        with pcommon.comparing(self.a, self.b):
            with self.assertRaisesRegex(SystemExit, "cannot lock"):
                with pcommon.output_lock(self.a, writing=True):
                    self.fail("writer acquired reader's lock")
        self.assertEqual(quiet(plancmp.main, [self.a, self.b, "--places", "p"])[0], 0)

    def test_matching_omissions_from_both_inventories(self):
        cell = "14/1/2"
        for root in (self.a, self.b):
            self.plans(root, [2.0])
            pcommon.write_json(Path(root) / "plans/p/index.json",
                               {"cells": [cell], "plans": {"14_1_2": {"complete": True}}, "road_features": {cell: 1}})
            pcommon.write_json(Path(root) / "facts/p/specs_14_9_9_a.json", {"data": [2]})
        rc, why = quiet(factcmp.main, [self.a, self.b, "--places", "p"])
        self.assertNotEqual(rc, 0)
        self.assertIn("no facts stored", why)
        with mock.patch.object(pcommon, "corpus", return_value={"places": {"p": {"plan_cells": [cell, "14/2/3"]}}}):
            for compare in (plancmp.main, factcmp.main):
                rc, why = quiet(compare, [self.a, self.b])
                self.assertNotEqual(rc, 0)
                self.assertIn("frozen corpus", why)

    def test_facts(self):
        for r, v in ((self.a, 0.0), (self.b, 0.0)):
            self.plans(r, [v])
            pcommon.write_json(os.path.join(r, "facts", "p", "ranges_14_1_2_x.json"), {"data": [[v, 1.5]]})
        self.assertEqual(quiet(factcmp.main, [self.a, self.b, "--places", "p"])[0], 0)
        pcommon.write_json(os.path.join(self.b, "facts", "p", "ranges_14_1_2_x.json"), {"data": [[-0.0, 1.5]]})
        code, out = quiet(factcmp.main, [self.a, self.b, "--places", "p"])
        self.assertEqual(code, 1, out)
        pcommon.write_json(os.path.join(self.b, "facts", "p", "specs_14_1_2_x.json"), {"data": []})
        self.assertIn("only in B: 1", quiet(factcmp.main, [self.a, self.b, "--places", "p"])[1])

    def test_optional_specs_race(self):
        # (tq514: a specs fact of a cell outside the planned area exists only when a second planner thread raced the first)
        for r in (self.a, self.b):
            self.plans(r, [0.0])
            pcommon.write_json(os.path.join(r, "facts", "p", "ranges_14_1_2_x.json"), {"data": [[0.0, 1.5]]})
        extra = os.path.join(self.b, "facts", "p", "specs_14_9_9_a.json")
        pcommon.write_json(extra, {"data": [1]})
        args = [self.a, self.b, "--places", "p"]
        for pair in (args, [self.b, self.a, "--places", "p"]):
            code, out = quiet(factcmp.main, pair)
            self.assertEqual(code, 0, out)
            self.assertIn("0 only in A, 0 only in B", out)
        pcommon.write_json(os.path.join(self.a, "facts", "p", "specs_14_9_9_a.json"), {"data": [2]})
        self.assertEqual(quiet(factcmp.main, args)[0], 1)     # (on both sides it is still compared)
        os.remove(os.path.join(self.a, "facts", "p", "specs_14_9_9_a.json"))
        pcommon.write_json(os.path.join(self.b, "facts", "p", "ranges_14_9_9_a.json"), {"data": []})
        self.assertIn("only in B: 1", quiet(factcmp.main, args)[1])     # (other kinds are not optional)


class SessionsTest(Base):
    def session(self, root, msgs_, blobs=()):
        d = os.path.join(root, "sessions", "p")
        os.makedirs(os.path.join(d, "blobs"), exist_ok=True)
        pcommon.write_json(os.path.join(d, "summary.json"), {"settled": True, "messages": len(msgs_)})
        for name, data in blobs:
            with open(os.path.join(d, "blobs", name), "wb") as f:
                f.write(data)
        with open(os.path.join(d, "messages.jsonl"), "w") as f:
            for i, m in enumerate(msgs_):
                f.write(json.dumps({"i": i, "t": 0.1 * i, "m": m}) + "\n")

    def png(self, v):
        buf = io.BytesIO()
        Image.fromarray(np.full((4, 4), v, np.uint16)).save(buf, "PNG")
        return buf.getvalue()

    def test_order_fields_ignored(self):
        far = {"type": "far_tile", "anchorId": 1, "key": "3_1_2", "level": 3, "slotSerial": 7}
        self.session(self.a, [{"type": "status", "text": "1 s"}, far, {"type": "far_swap", "id": 1, "add": ["x"]}])
        self.session(self.b, [dict(far, slotSerial=9), {"type": "status", "text": "2 s"},
                              {"type": "far_swap", "id": 7, "add": ["x"]}, {"type": "far_swap", "id": 8, "add": []}])
        self.assertEqual(quiet(msgs.compare, self.a, self.b, "far", ["p"])[0], 0)
        code, out = quiet(msgs.compare, self.a, self.b, None, ["p"])
        self.assertEqual(code, 0)
        self.assertIn("far field bookkeeping", out)

    def test_files_by_content(self):
        pa, pb = self.png(100), self.png(101)
        ha, hb = pcommon.sha(pa), pcommon.sha(pb)
        blk = {"type": "terrain_ready", "anchorId": 1, "requestId": 1, "cx": 0, "cy": 0}
        self.session(self.a, [dict(blk, heightmap=f"@{ha}.png")], [(ha + ".png", pa)])
        self.session(self.b, [dict(blk, heightmap=f"@{ha}.png")], [(ha + ".png", pa)])
        self.assertEqual(quiet(msgs.compare, self.a, self.b, "blocks", ["p"])[0], 0)
        self.session(self.b, [dict(blk, heightmap=f"@{hb}.png")], [(hb + ".png", pb)])
        code, out = quiet(msgs.compare, self.a, self.b, "blocks", ["p"])
        self.assertEqual(code, 1)
        self.assertIn("pixels: 16 of 16 differ, max 1", out)
        # the last copy of a block is what counts; a tile only one side sent is reported as such
        self.session(self.b, [dict(blk, heightmap=f"@{hb}.png"), dict(blk, heightmap=f"@{ha}.png"),
                              {"type": "roads_tile", "anchorId": 1, "key": "g17_1_2", "path": "@x.json"}],
                     [(ha + ".png", pa)])
        self.assertEqual(quiet(msgs.compare, self.a, self.b, "blocks", ["p"])[0], 0)
        self.assertEqual(quiet(msgs.compare, self.a, self.b, "tiles", ["p"])[0], 2)

    def test_incomplete_recordings(self):
        for root in (self.a, self.b):
            self.session(root, [{"type": "hello"}])
        self.assertNotEqual(quiet(msgs.compare, self.a, self.b, "tiles", ["p"])[0], 0)
        for root in (self.a, self.b):
            self.session(root, [{"type": "far_retex", "path": "@" + pcommon.sha(b"x") + ".dds"}])
        self.assertNotEqual(quiet(msgs.compare, self.a, self.b, "far", ["p"])[0], 0)
        for root in (self.a, self.b):
            self.session(root, [{"type": "far_tile", "key": "x"}])
        os.remove(os.path.join(self.b, "sessions", "p", "summary.json"))
        self.assertNotEqual(quiet(msgs.compare, self.a, self.b, "far", ["p"])[0], 0)
        self.assertFalse(session.loaded({"ground": [1, 1]}))

    def test_legacy_settlement_and_complete_message_count(self):
        progress = dict.fromkeys(("ground", "far", "trees", "roads"), [1, 1])
        events = [{"type": "far_tile", "key": "x"}, {"type": "far_done", "anchorId": 1},
                  dict(progress, type="load_progress", anchorId=1, net=[0])]
        summary = {"anchor": 1, "far_done": True, "seconds": 21., "messages": 3}
        for root in (self.a, self.b):
            self.session(root, events)
            pcommon.write_json(os.path.join(root, "sessions/p/summary.json"), summary)
        self.assertEqual(quiet(msgs.compare, self.a, self.b, "far", ["p"])[0], 0)
        for overrides in ({"seconds": 2}, {"messages": 4}, {"anchor": 2}):
            pcommon.write_json(os.path.join(self.b, "sessions/p/summary.json"), dict(summary, **overrides))
            self.assertNotEqual(quiet(msgs.compare, self.a, self.b, "far", ["p"])[0], 0)

    def test_far_field_end_state(self):
        """The far field's swaps compared by what they leave shown and take away, not by their order or counter."""
        t = lambda k: {"type": "far_tile", "anchorId": 1, "key": k, "level": 3}
        a = [t("3_1_1"), t("3_1_2"), {"type": "far_swap", "anchorId": 1, "id": 1, "add": ["3_1_1", "3_1_2"], "remove": []}]
        b = [t("3_1_2"), t("3_1_1"), {"type": "far_swap", "anchorId": 1, "id": 4, "add": ["3_1_2"], "remove": []},
             {"type": "far_swap", "anchorId": 1, "id": 5, "add": ["3_1_1"], "remove": []}]
        self.session(self.a, a)
        self.session(self.b, b)
        self.assertEqual(quiet(msgs.compare, self.a, self.b, "far", ["p"])[0], 0)
        self.session(self.b, b + [{"type": "far_remove", "anchorId": 1, "key": "3_1_1"}])
        code, out = quiet(msgs.compare, self.a, self.b, "far", ["p"])
        self.assertEqual(code, 1)
        self.assertIn("far_field", out)

    def test_slots_serials_ignored(self):
        shape = "@" + pcommon.sha(b"shape") + ".cdae"
        blob = [(shape[1:], b"shape")]
        t = {"type": "roads_tile", "anchorId": 1, "key": "g17_1_2", "slots": {"mesh": [shape, 4]}}
        self.session(self.a, [t], blob)
        self.session(self.b, [dict(t, slots={"mesh": [shape, 11]})], blob)
        self.assertEqual(quiet(msgs.compare, self.a, self.b, "tiles", ["p"])[0], 0)


class RecorderTest(Base):
    def test_session_names_masked(self):
        """Two sessions name the same far tile's pooled material and file after their own id and slot: recorded the same."""
        got = []
        for sid, slot in (("20261116-193231-f328", 12), ("20261116-193755-e70c", 19)):
            out, user = os.path.join(self.tmp, sid, "out"), os.path.join(self.tmp, sid, "user")
            os.makedirs(os.path.join(user, "temp", "beamngEarth", sid))
            with open(os.path.join(user, "temp", "beamngEarth", sid, f"slot_{slot:05d}.json"), "w") as f:
                json.dump({"sid": sid, "material": f"bngEarthFar_{sid[-4:]}_{slot:05d}"}, f)
            rec = session.Recorder(out, user)
            rec.add({"type": "far_tile", "key": "3_1_2", "material": f"bngEarthFar_{sid[-4:]}_{slot:05d}",
                     "shape": f"/temp/beamngEarth/{sid}/slot_{slot:05d}.json"})
            rec.close()
            with open(os.path.join(out, "messages.jsonl")) as f:
                got.append(json.loads(f.readline())["m"])
        self.assertEqual(got[0], got[1])
        self.assertEqual(got[0]["material"], "bngEarthFar_xxxx_xxxxx")


class SetupTest(unittest.TestCase):
    def test_session_deadline_requires_settlement(self):
        client = mock.Mock()
        client.recv.side_effect = [{"type": "hello"}, {"type": "anchor_ready", "anchorId": 1}]
        with self.assertRaisesRegex(TimeoutError, "did not settle"):
            session.play(mock.Mock(server_dir=pcommon.SERVER, timeout=0), client, mock.Mock(progress=None),
                         {"lat": 0, "lon": 0, "view_m": 2000})
        counts = dict.fromkeys(("ground", "roads", "trees", "far"), [2, 2])
        self.assertTrue(session.loaded(dict(counts, net=[0, 0])))
        self.assertFalse(session.loaded(dict(counts, ground=["2", "2"], net=[0, 0])))

    def test_launcher_options(self):
        import launcher
        self.assertEqual(session.RECOMMENDED, launcher.RECOMMENDED)

    def test_season_pinned(self):
        """The date-graded season (--season auto, earthd's default) is pinned: sessions an hour apart across
        midnight compare equal."""
        self.assertNotIn("--season", session.RECOMMENDED, "pinned apart from the launcher's options")
        i = session.PINNED_ARGS.index("--season")
        self.assertNotEqual(session.PINNED_ARGS[i + 1], "auto")

    def test_mod_hello(self):
        hello = session.mod_hello(str(ROOT / "server"))
        self.assertEqual(hello["protocol"], 4)
        for field, _name, _pat in session.CAPS:
            self.assertIsInstance(hello[field], int, field)
        sys.path.insert(0, str(ROOT / "server" / "tests"))
        import test_protocol_agreement as pa
        self.assertLessEqual(set(hello) - {"type"}, set(pa.MOD_TO_SERVER["hello"]))

    def test_refuses_the_real_cache(self):
        with self.assertRaises(SystemExit):
            pcommon.check_cache(os.path.expanduser("~/.cache/beamng-earth"))
        with tempfile.TemporaryDirectory() as d:
            os.symlink(d, os.path.join(d, "link"))
            with self.assertRaises(SystemExit):
                pcommon.check_cache(d)

    def test_refuses_overlapping_work_copies(self):
        """A work copy equal to, inside or holding the corpus cache: refused before anything is deleted."""
        with tempfile.TemporaryDirectory() as d:
            corpus = os.path.join(d, "cache")
            os.makedirs(os.path.join(corpus, "dem"))
            with open(os.path.join(corpus, "dem", "t"), "w") as f:
                f.write("x")
            for dst in (corpus, os.path.join(corpus, "work"), d):
                with self.assertRaises(SystemExit, msg=dst):
                    pcommon.work_copy(corpus, dst)
                self.assertTrue(os.path.exists(os.path.join(corpus, "dem", "t")), "the corpus untouched")
            with self.assertRaises(SystemExit):
                pcommon.check_apart(corpus, os.path.join(corpus, "out"))
            pcommon.work_copy(corpus, os.path.join(d, "work"))      # (apart: copied)
            self.assertTrue(os.path.exists(os.path.join(d, "work", "dem", "t")))

    def test_refuses_the_configured_cache_and_game_folders(self):
        with tempfile.TemporaryDirectory() as d:
            chosen = os.path.join(d, "chosen")
            os.makedirs(chosen)
            with mock.patch.dict(os.environ, {"BNGE_CACHE_DIR": chosen}):
                for p in (chosen, os.path.join(chosen, "sub"), d):
                    with self.assertRaises(SystemExit, msg=p):
                        pcommon.check_cache(p)
            with mock.patch("apppaths.saved_cache_dir", return_value=chosen):
                with self.assertRaises(SystemExit):
                    pcommon.check_cache(os.path.join(chosen, "x"))
        with self.assertRaises(SystemExit):
            pcommon.check_cache(os.path.expanduser("~/.local/share/BeamNG/BeamNG.drive/current"))

    def test_corpus(self):
        names = [n for n, _ in pcommon.places()]
        self.assertEqual(names, ["fells_point", "manhattan_penn", "vienna_s1_rautenweg", "stelvio", "phoenix_i10",
                                 "zermatt", "tromso", "laramie"])
        for _n, p in pcommon.places():
            self.assertTrue({"lat", "lon", "plan_half_m", "view_m", "why"} <= set(p))


# A stand-in for build.py's cell process (--fanout --cell): a "plan" of its cell into the shared run folder and its
# record as _fan_cell writes it; FAKE_ORDER_DEP=1: the plan (and a fact every process makes) counts the other cells'
# plans already there, an order dependence the fan-out guard must show
FAKE_CELL = r"""
import json, os, sys, time
sys.path.insert(0, sys.argv[5])
import build, pcommon
import numpy as np
cell, run, fan, n = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
t0 = time.time()
key = tuple(int(v) for v in cell.split("/"))
name = build._cell_name(key)
together = None
if n:           # (parallel: every cell's process is up before any plans)
    open(os.path.join(fan, name + ".up"), "w").close()
    while time.time() - t0 < 30 and len([f for f in os.listdir(fan) if f.endswith(".up")]) < n:
        time.sleep(0.01)
    together = len([f for f in os.listdir(fan) if f.endswith(".up")]) == n
seen = len([f for f in os.listdir(run) if f.endswith(".npz")]) if os.environ.get("FAKE_ORDER_DEP") == "1" else 0
retry = os.environ.get("FAKE_RETRY", "")          # (a late pool's retry: round n, a run folder of its own)
if retry:
    run += "_late"
    os.makedirs(run, exist_ok=True)
script, fired, complete = os.environ.get("FAKE_SCRIPT", ""), None, True
if script == cell and build._claim_once(os.path.join(fan, "script.once")):
    # (its first read of the cell's layer in the run answered a stand-in: other data; stored short as the server does,
    # FAKE_KEEP_SHORT=1: stored complete, the bug the guard must show)
    seen, fired = 0.5, {"cell": cell, "at": time.time()}
    complete = os.environ.get("FAKE_KEEP_SHORT") == "1"
path = os.path.join(run, name + ".npz")
meta = np.frombuffer(json.dumps({"plans": [{"fid": "w1", "half": 3.5}]}).encode(), np.uint8)
with open(path + ".tmp", "wb") as fh:
    np.savez(fh, meta=meta, z=np.array([1.0 + seen]), p_n=np.array([1], np.int64))
os.replace(path + ".tmp", path)
if not complete:
    open(path + ".short", "wb").close()
who, whodir = (f"retry{retry}:{cell}", f"retry{retry}-{name}") if retry else (cell, name)
if complete:
    pcommon.write_json(os.path.join(fan, whodir, "facts", "ranges_14_9_9_0.json"), {"data": seen})
rec = build._made_record({key: (path, True)}, who, {"v": 1}, script=fired or ({"cell": script} if script else None))
rec.update(cell=cell, skipped=False, start=t0, together=together, end=time.time())
pcommon.write_json(os.path.join(fan, whodir + ".json"), rec)
"""


class PresaltLidarTest(Base):
    """tq557 iso-I: a tree with revisit.ISO_TAG reads RoadZ's lidar answers under roadz/v*/<dem>/<ISO_TAG>/; the
    work copy (never the corpus) gets a pre-salt corpus's answers there, where the tree has none of its own."""

    def put(self, *parts, data=b"x"):
        p = os.path.join(self.a, *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_carried_under_the_tag(self):
        dem = ("roadz", "v3", "dem2-5-abc")
        self.put(*dem, "lidar", "14", "1", "2.npz", data=b"npz")
        self.put(*dem, "lidar", "14", "1", "2.npz.gaps.json", data=b"[]")
        self.put(*dem, "lidar-nogaps", "14", "1", "2.npz")
        self.put(*dem, "iso1", "dedecks-k", "14", "1", "2.npz", data=b"own")     # (the tree's own: kept)
        self.put(*dem, "dedecks-k", "14", "1", "2.npz", data=b"old")
        self.put(*dem, "iso0", "lidar", "14", "1", "3.npz")                     # (another epoch's: never carried)
        self.put(*dem, "stray.json")
        self.put("roadz", "v3", "ept", "NY", "ept-hierarchy", "0.json")           # (no DEM folder: untouched)
        self.put("roadz", "v3", "ign", "14", "1", "2.npz")
        got = build.carry_presalt_lidar(self.a, "iso1")
        self.assertEqual(got, ["roadz/v3/dem2-5-abc/iso1/lidar", "roadz/v3/dem2-5-abc/iso1/lidar-nogaps"])
        tagged = os.path.join(self.a, *dem, "iso1")
        with open(os.path.join(tagged, "lidar", "14", "1", "2.npz"), "rb") as f:
            self.assertEqual(f.read(), b"npz")
        self.assertTrue(os.path.isfile(os.path.join(tagged, "lidar", "14", "1", "2.npz.gaps.json")))
        with open(os.path.join(tagged, "dedecks-k", "14", "1", "2.npz"), "rb") as f:
            self.assertEqual(f.read(), b"own")
        self.assertFalse(os.path.exists(os.path.join(tagged, "iso0")))
        self.assertFalse(os.path.exists(os.path.join(tagged, "stray.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.a, *dem, "lidar", "14", "1", "2.npz")))   # (left in place)
        self.assertEqual(build.carry_presalt_lidar(self.a, "iso1"), [])         # (a second call: nothing more)

    def test_no_tag_or_no_roadz(self):
        self.put("roadz", "v3", "dem2-5-abc", "lidar", "14", "1", "2.npz")
        self.assertEqual(build.carry_presalt_lidar(self.a, None), [])
        self.assertEqual(os.listdir(os.path.join(self.a, "roadz", "v3", "dem2-5-abc")), ["lidar"])
        self.assertEqual(build.carry_presalt_lidar(self.b, "iso1"), [])

    def test_build_carries_offline_only(self):
        """build(): offline, into the work copy (with the tree's tag); online (the fill) never."""
        seen = []

        def carry(work, tag):
            seen.append((work, tag))
            return []
        for online in (False, True):
            seen.clear()
            out = os.path.join(self.tmp, f"out{online}")
            os.makedirs(out)
            a = mock.Mock(online=online, places=None, cache=self.a, out=out, server_dir="TREE")
            with tempfile.TemporaryDirectory(prefix=".portcheck-build-", dir=out) as stage, \
                    mock.patch.object(pcommon, "places", lambda n: []), \
                    mock.patch.object(pcommon, "work_copy", lambda c, d: os.makedirs(d) or d), \
                    mock.patch.object(build, "tree_iso_tag", lambda d: "iso1" if d == "TREE" else None), \
                    mock.patch.object(build, "carry_presalt_lidar", carry):
                self.assertEqual(build.build(a, stage), 0)
                self.assertEqual(seen, [] if online else [(os.path.join(stage, "work-cache"), "iso1")])

    def test_tree_iso_tag(self):
        sys.path.insert(0, str(ROOT / "server"))
        import revisit
        self.assertEqual(build.tree_iso_tag(str(ROOT / "server")), getattr(revisit, "ISO_TAG", None))
        for body, want in (("X = 1\n", None), ("ISO_TAG = 'iso7'\n", "iso7")):
            d = os.path.join(self.tmp, want or "none")
            os.makedirs(d)
            with open(os.path.join(d, "revisit.py"), "w") as f:
                f.write(body)
            self.assertEqual(build.tree_iso_tag(d), want)
        d = os.path.join(self.tmp, "bad")
        os.makedirs(d)
        with open(os.path.join(d, "revisit.py"), "w") as f:
            f.write("ISO_TAG = '../x'\n")
        with self.assertRaises(SystemExit):
            build.tree_iso_tag(d)
        with self.assertRaises(SystemExit):
            build.tree_iso_tag(os.path.join(self.tmp, "missing"))


class FanoutTest(Base):
    """build.py --fanout's schedules (run_schedule, merge_fanout) on a stand-in planner: one fresh process per cell, in
    the stated order, serial ones one after another and parallel ones all at once; an order-dependent planner differs
    between schedules (plancmp) and its processes' facts conflict, an order-independent one is identical."""
    CELLS = ["14/1/1", "14/2/1", "14/1/2", "14/2/2"]

    def schedule(self, out, schedule, dep, script_env=None):
        stage = os.path.join(self.tmp, "stage-" + os.path.basename(out))
        run, fan = os.path.join(stage, "run"), os.path.join(stage, "fanout", "p")
        os.makedirs(run)
        os.makedirs(fan)
        script = os.path.join(self.tmp, "fake_cell.py")
        with open(script, "w") as f:
            f.write(FAKE_CELL)
        n = len(self.CELLS) if schedule == "parallel" else 0
        cells = self.CELLS[::-1] if schedule == "reverse" else list(self.CELLS)
        env = dict(os.environ, FAKE_ORDER_DEP="1" if dep else "0", **(script_env or {}))

        def cmd(c):
            return [sys.executable, script, c, run, fan, str(n), str(ROOT / "tools" / "portcheck")]
        with open(os.path.join(self.tmp, "log"), "a") as log:
            done = build.run_schedule(cells, schedule, cmd, len(self.CELLS), log, env=env)
            self.assertEqual([d["rc"] for d in done], [0] * len(cells))
            recs = [pcommon.read_json(os.path.join(fan, build._cell_name(c) + ".json")) for c in cells]
            for rnd in range(1, build.RETRY_ROUNDS + 1 if script_env else 1):    # (as build._fan_pass)
                short = [c.replace("_", "/") for c in build.short_cells(recs)]
                if not short:
                    break
                got = build.run_schedule(short, schedule, cmd, len(self.CELLS), log, env=dict(env, FAKE_RETRY=str(rnd)))
                self.assertEqual([d["rc"] for d in got], [0] * len(short))
                done += got
                recs += [pcommon.read_json(os.path.join(fan, f"retry{rnd}-{build._cell_name(c)}.json")) for c in short]
        out_plans, out_facts = os.path.join(out, "plans", "p"), os.path.join(out, "facts", "p")
        os.makedirs(out_plans)
        os.makedirs(out_facts)
        sc = (script_env or {}).get("FAKE_SCRIPT")
        got = build.merge_fanout(recs, fan, out_plans, out_facts, retries=bool(sc), script=sc and build._cell_name(sc))
        pcommon.write_json(os.path.join(out_plans, "index.json"), {"cells": self.CELLS, "plans": got["index"],
                                                                         "road_features": dict.fromkeys(self.CELLS, 0)})
        return done, recs, got

    def test_schedules(self):
        for schedule in ("forward", "reverse", "parallel"):
            done, recs, got = self.schedule(os.path.join(self.tmp, schedule), schedule, False)
            order = self.CELLS[::-1] if schedule == "reverse" else self.CELLS
            self.assertEqual([d["cell"] for d in done], order, schedule)
            pids = [r["pid"] for r in recs]
            self.assertEqual(len(set(pids)), len(order), "a fresh process per cell")
            self.assertEqual(pids, [d["pid"] for d in done])
            self.assertNotIn(os.getpid(), pids)
            if schedule == "parallel":
                self.assertTrue(all(r["together"] for r in recs), "all cells' processes up at once")
            else:
                for r0, r1 in zip(recs, recs[1:]):
                    self.assertLessEqual(r0["end"], r1["start"], f"{schedule}: one after another")
            self.assertEqual(got["conflicts"], [])
            self.assertEqual(sorted(got["index"]), sorted(build._cell_name(c) for c in self.CELLS))
        for other in ("reverse", "parallel"):
            self.assertEqual(quiet(plancmp.main, [os.path.join(self.tmp, "forward"), os.path.join(self.tmp, other),
                                                  "--places", "p"])[0], 0, other)
            self.assertEqual(quiet(factcmp.main, [os.path.join(self.tmp, "forward"), os.path.join(self.tmp, other),
                                                  "--places", "p"])[0], 0, other)

    def test_order_dependence_shows(self):
        self.schedule(os.path.join(self.tmp, "fwd"), "forward", True)
        _d, _r, got = self.schedule(os.path.join(self.tmp, "rev"), "reverse", True)
        code, out = quiet(plancmp.main, [os.path.join(self.tmp, "fwd"), os.path.join(self.tmp, "rev"), "--places", "p"])
        self.assertEqual(code, 1, out)
        self.assertIn("z: 1 of 1 values differ", out)
        self.assertTrue(got["conflicts"] and all(c.startswith("fact ranges_14_9_9_0.json") for c in got["conflicts"]),
                        got["conflicts"])

    def test_script_short_retried(self):
        """--script's stand-in: the firer stores its plan short, the late pool's retry plans it again clean: the
        merged build is the clean one (no conflicts, plancmp / factcmp 0 against a clean forward build) in every
        schedule; a firer that keeps the stand-in's plan as complete is a "kept short" conflict and plancmp shows it."""
        self.schedule(os.path.join(self.tmp, "clean"), "forward", False)
        sc = self.CELLS[1]
        for schedule in ("forward", "reverse", "parallel"):
            out = os.path.join(self.tmp, "s-" + schedule)
            done, recs, got = self.schedule(out, schedule, False, {"FAKE_SCRIPT": sc})
            fired = [r for r in recs if (r.get("script") or {}).get("at")]
            self.assertEqual([r["who"] for r in fired], [sc], "the hook fires once, in the scripted cell's process")
            self.assertEqual([d["cell"] for d in done[len(self.CELLS):]], [sc], "one retry, of the short plan")
            self.assertEqual(got["conflicts"], [], schedule)
            self.assertEqual(got["published_from"][build._cell_name(sc)], f"retry1:{sc}")
            self.assertTrue(all(v["complete"] for v in got["index"].values()))
            for tool in (plancmp, factcmp):
                self.assertEqual(quiet(tool.main, [os.path.join(self.tmp, "clean"), out, "--places", "p"])[0], 0,
                                 (schedule, tool.__name__))
        out = os.path.join(self.tmp, "kept")
        done, recs, got = self.schedule(out, "forward", False, {"FAKE_SCRIPT": sc, "FAKE_KEEP_SHORT": "1"})
        self.assertEqual(len(done), len(self.CELLS), "nothing stored short: no retry")
        self.assertIn(f"kept short: {sc} stored {build._cell_name(sc)} complete after its read of it was scripted",
                      got["conflicts"])
        code, text = quiet(plancmp.main, [os.path.join(self.tmp, "clean"), out, "--places", "p"])
        self.assertEqual(code, 1, text)

    def test_script_unfired(self):
        """A script no process fired (roads:ttl whose cell's decode was served from roadlayercache: the hook's join never
        ran) is a conflict, first in the list ("script did not fire"): an unexercised guard is not a green one (r1)."""
        _d, recs, got = self.schedule(os.path.join(self.tmp, "u"), "forward", False, {"FAKE_SCRIPT": "14/9/9"})
        self.assertEqual([r["who"] for r in recs if (r.get("script") or {}).get("at")], [], "the fixture: none fired")
        self.assertEqual(got["script_fired"], [])
        self.assertTrue(got["conflicts"] and got["conflicts"][0].startswith("script did not fire: no process took the "
                                                                            "scripted read of 14_9_9"), got["conflicts"])

    def test_merge_retries(self):
        """merge_fanout(retries=True): the first complete version published, a short one never while a complete one
        is there; two complete versions that differ are a conflict, a cell with only short versions stays short."""
        fan, op, of = (os.path.join(self.tmp, d) for d in ("fan", "op", "of"))
        for d in (fan, op, of):
            os.makedirs(d)
        files = {}
        for n in ("a", "b", "c"):
            files[n] = os.path.join(self.tmp, n + ".npz")
            with open(files[n], "wb") as fh:
                fh.write(n.encode())
        recs = [{"who": "x", "made": {"1_1_1": [files["a"], False, "A"], "1_1_2": [files["a"], False, "A"]}},
                {"who": "y", "made": {"1_1_1": [files["b"], True, "B"]}, "kept": {"1_1_3": [files["b"], True, "B"]}},
                {"who": "z", "made": {"1_1_3": [files["c"], True, "C"]}, "twice": ["f.json"]}]
        got = build.merge_fanout(recs, fan, op, of, retries=True)
        self.assertEqual(got["published_from"], {"1_1_1": "y", "1_1_2": "x", "1_1_3": "y (kept)"})
        self.assertEqual({c: v["complete"] for c, v in got["index"].items()},
                         {"1_1_1": True, "1_1_2": False, "1_1_3": True})
        self.assertEqual(got["conflicts"], ["plan 1_1_3: y (kept) and z differ (complete both)",
                                            "fact f.json: z gave it two values"])
        self.assertEqual(build.short_cells(recs), ["1_1_2"])
        got = build.merge_fanout(recs[:2], fan, op, of)          # (no retries: other completeness is a conflict)
        self.assertEqual(got["conflicts"], ["plan 1_1_1: x and y differ"])


class ScriptHookTest(Base):
    """build.install_script: the first read of the layer of the scripted cell in the whole run (a marker file) answers a
    moved stand-in and says so in the reader's thread; other cells, later reads and other processes' hooks untouched."""

    @classmethod
    def setUpClass(cls):
        server = str(ROOT / "server")       # (the gate runs a test module alone from server/tests: revisit, mapgeom
        if server not in sys.path:          # are found only with the server folder on the path; last, so no
            sys.path.append(server)         # portcheck module is shadowed)

    def features(self):
        import mapgeom
        f = mapgeom.Features(layer="roads", ids=np.array(["w1"]), kind=np.array([2], np.uint8),
                             part_off=np.array([0, 1]), ring_off=np.array([0, 1]), coord_off=np.array([0, 2]),
                             lonlat=np.array([[1.0, 2.0], [1.001, 2.0]]), en=np.array([[0.0, 0.0], [100.0, 0.0]]))
        f.__dict__["_bnge_cell"] = ("14/1/1", "roads", "{}")
        f.__dict__["_memo"] = "the real layer's"
        return f

    def fake(self, f):
        import types

        class MD:
            def _cell_collect(self, state):
                return types.SimpleNamespace(layers={"roads": f})
        return types.SimpleNamespace(MapData=MD)

    def test_short_once(self):
        import revisit
        f = self.features()
        md = self.fake(f)
        once = os.path.join(self.tmp, "once")
        fired = {"cell": "14/1/1"}
        build.install_script(md, revisit, "14/1/1", build.parse_script("roads:short"), once, fired)
        m = md.MapData()
        n0 = revisit.thread_faults()
        with revisit.scope() as b:
            self.assertIs(m._cell_collect(("14/2/1",)).layers["roads"], f, "another cell untouched")
            g = m._cell_collect(("14/1/1",)).layers["roads"]
            self.assertFalse(b.complete)
        self.assertEqual(revisit.thread_faults(), n0 + 1)
        self.assertIsNot(g, f)
        np.testing.assert_array_equal(g.lonlat, f.lonlat + build.SHIFT_DEG)
        np.testing.assert_array_equal(g.en, f.en + build.SHIFT_M)
        self.assertIsNotNone(g.__dict__.get("_bnge_fallback"))
        self.assertEqual(g.__dict__["_bnge_cell"], f.__dict__["_bnge_cell"])
        self.assertNotIn("_memo", g.__dict__)
        self.assertNotIn("_bnge_fallback", f.__dict__)
        self.assertEqual((fired["cell"], fired["features"]), ("14/1/1", 1))
        with revisit.scope() as b:
            self.assertIs(m._cell_collect(("14/1/1",)).layers["roads"], f, "fires once")
            self.assertTrue(b.complete)
        md2 = self.fake(f)      # (another process of the run: the marker is there)
        fired2 = {}
        build.install_script(md2, revisit, "14/1/1", build.parse_script("roads:short"), once, fired2)
        self.assertIs(md2.MapData()._cell_collect(("14/1/1",)).layers["roads"], f)
        self.assertEqual(fired2, {})
        self.assertEqual(revisit.thread_faults(), n0 + 1)

    def test_ttl(self):
        """ttl (tq510 S5-b): inside the cell's first roads decode, its OSM join answers the moved features, says
        "moved" and revisit.expires in the decode's thread; other cells, other layers, joins outside a decode and later
        decodes untouched."""
        import time
        import types
        import revisit
        f = self.features()

        class MD:
            def _osm_join(self, key, g, kind, ident=None):
                return g, True, False

            def _decoded_layer(self, key, layer, kind="demand", *a, **k):
                return self._osm_join(key, f, kind)
        md = types.SimpleNamespace(MapData=MD)
        fired = {}
        once = os.path.join(self.tmp, "o")
        build.install_script(md, revisit, "14/1/1", build.parse_script("roads:ttl:60"), once, fired)
        m = MD()
        n0 = revisit.thread_faults()
        with revisit.scope() as b:
            self.assertEqual(m._osm_join("14/1/1", f, "demand"), (f, True, False), "a join outside a decode")
            self.assertEqual(m._decoded_layer("14/2/1", "roads"), (f, True, False), "another cell")
            self.assertEqual(m._decoded_layer("14/1/1", "water"), (f, True, False), "another layer")
            self.assertIsNone(b.until)
            lonlat = f.lonlat.copy()
            g, ok, moved = m._decoded_layer("14/1/1", "roads")
            self.assertTrue(b.kept_until()[0])
            self.assertAlmostEqual(b.until, time.time() + 60, delta=5)
        self.assertEqual(revisit.thread_faults(), n0)
        self.assertTrue(ok and moved)
        np.testing.assert_array_equal(g.lonlat, lonlat + build.SHIFT_DEG)
        self.assertNotIn("_bnge_fallback", g.__dict__, "the server's decode marks it, not the hook")
        self.assertEqual((fired["where"], fired["features"]), ("decode", 1))
        with revisit.scope() as b:
            g2, _, moved2 = m._decoded_layer("14/1/1", "roads")
            self.assertIsNone(b.until, "fires once")
        self.assertFalse(moved2)
        with self.assertRaises(ValueError):
            build.install_script(md, revisit, "14/1/1", build.parse_script("water:ttl"), once, {})

    def test_ttl_warm_unfired(self):
        """A roads decode served from roadlayercache never calls _osm_join: the ttl hook does not fire, says no expiry,
        and the merge reports the unfired script as a conflict (r1: it was zero conflicts with script_fired [])."""
        import types
        import revisit
        f = self.features()
        joins = []

        class MD:
            def _osm_join(self, key, g, kind, ident=None):
                joins.append(key)
                return g, True, False

            def _decoded_layer(self, key, layer, kind="demand", *a, **k):
                return f, True, False       # (a roadlayercache hit: the decode's join skipped)
        md = types.SimpleNamespace(MapData=MD)
        fired = {"cell": "14/1/1"}
        build.install_script(md, revisit, "14/1/1", build.parse_script("roads:ttl:60"), os.path.join(self.tmp, "o"),
                             fired)
        with revisit.scope() as b:
            MD()._decoded_layer("14/1/1", "roads")
            self.assertIsNone(b.until)
        self.assertEqual((joins, fired), ([], {"cell": "14/1/1"}))
        fan, op, of = (os.path.join(self.tmp, d) for d in ("fan", "op", "of"))
        for d in (fan, op, of):
            os.makedirs(d)
        got = build.merge_fanout([build._made_record({}, "14/1/1", {}, script=fired)], fan, op, of, retries=True,
                                 script="14_1_1")
        self.assertEqual(got["script_fired"], [])
        self.assertEqual(len(got["conflicts"]), 1)
        self.assertTrue(got["conflicts"][0].startswith("script did not fire: "), got["conflicts"])

    def test_drop_decoded_roads(self):
        """--script roads:ttl's work copy: roadlayercache's .dec folders removed, the mirrored layer arrays kept."""
        mirror = os.path.join(self.tmp, "w", "mapdata-mirror", "v2", "overture", "roads", "14", "1")
        for d in ("2.dec", "2", "3.dec"):
            os.makedirs(os.path.join(mirror, d))
            with open(os.path.join(mirror, d, "ok"), "w") as fh:
                fh.write("k")
        self.assertEqual(build.drop_decoded_roads(os.path.join(self.tmp, "w")), 2)
        self.assertEqual(sorted(os.listdir(mirror)), ["2"])
        self.assertEqual(build.drop_decoded_roads(os.path.join(self.tmp, "none")), 0)

    def test_parse(self):
        self.assertEqual(build.parse_script("roads:ttl:5"), {"layer": "roads", "mode": "ttl", "ttl": 5.0})
        self.assertEqual(build.parse_script("water:short")["mode"], "short")
        for bad in ("roads", "roads:long", ":short", "a:short:1:2", "water:ttl", "buildings:ttl:5"):
            with self.assertRaises(ValueError):
                build.parse_script(bad)

    def test_cli_refuses(self):
        """--warm all with roads:ttl is refused (pass 2's cell processes skip: the ttl fires in the place's last
        process, whose retry reads the marked layer again), as a ttl of another layer; the help names roads:ttl alone."""
        import contextlib
        base = ["build.py", "--cache", os.path.join(self.tmp, "c"), "--out", os.path.join(self.tmp, "o"), "--fanout",
                "forward"]
        for extra, says in ((["--warm", "all", "--script", "roads:ttl"], "--warm all with --script roads:ttl"),
                            (["--script", "water:ttl"], "ttl is roads only")):
            err = io.StringIO()
            with mock.patch.object(sys, "argv", base + extra), contextlib.redirect_stderr(err), \
                    self.assertRaises(SystemExit) as cm:
                build.main()
            self.assertEqual(cm.exception.code, 2)
            self.assertIn(says, err.getvalue())
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["build.py", "--help"]), redirect_stdout(out), self.assertRaises(SystemExit):
            build.main()
        self.assertIn("LAYER:short|roads:ttl[:SECONDS]", out.getvalue())
        self.assertNotIn("LAYER:short|ttl", out.getvalue())


class GeoTilesTest(Base):
    """build.py --tiles K's outputs (OUT/tiles/<place>: the served road geotiles' files and index.json) compared by
    geocmp.py: identical trees pass; a byte moved, a tile or file on one side only, a tile short on one side only, a
    network attempt or a temp path in the bytes fail; a tile short on both sides is compared and flagged; a build
    failure fails (even on both sides), the same DEM miss on both sides is allowed, zero tile bytes compared fails; tiles
    count only from the build that published the OUT's plans."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        server = str(ROOT / "server")       # (the gate runs a test module alone from server/tests: dem is found only
        if server not in sys.path:          # with the server folder on the path; last, so no portcheck module is
            sys.path.append(server)         # shadowed)

    KEY = "g17_10_20"
    MISS = {"kind": "DemUnavailable", "reason": "DEM tile 15/1/2: Mapterhorn: offline: https://tiles.example",
            "miss_key": build.sha1(b"DemUnavailable\nDEM tile 15/1/2: Mapterhorn: offline: "
                                   b"https://tiles.example/15/1/2.webp")}

    def tile(self, root, key=KEY, deck=b"<v>1.0 2.0</v>", complete=True, why_not="", place="p", network=(),
             error=None, miss=None, leaks=(), surface_until="unset", faults=0, token=None, drop=()):
        token = token or f"build-{os.path.basename(root)}"      # (each side a build of its own)
        d = os.path.join(root, "tiles", place)
        os.makedirs(d, exist_ok=True)
        files = {}
        if error is None and miss is None:
            for name, data in ((f"rg_{key}.json", json.dumps({"h": "x", "key": key}).encode()),
                               (f"rg_{key}_deck.cdae", b"<COLLADA>\n" + deck + b"\n</COLLADA>\n"),
                               (f"rg_{key}.skin.pkl", b"\x80\x04N.")):
                if name.endswith(tuple(drop)):
                    continue
                with open(os.path.join(d, name), "wb") as f:
                    f.write(data)
                files[name] = build.sha1(data)
        pcommon.write_json(os.path.join(root, "plans", place, "index.json"), {"place": place, "build": token})
        path = os.path.join(d, "index.json")
        index = pcommon.read_json(path) if os.path.exists(path) else {
            "v": 2, "place": place, "k": 0, "order": [], "tiles": {}, "network": []}
        if key not in index["order"]:
            index["order"].append(key)
        index["tiles"][key] = {"outcome": "failed" if error else "miss" if miss else "built", "miss": miss,
                               "complete": complete and not (error or miss), "why_not": why_not, "faults": faults,
                               "files": files, "n": 1, "error": error, "surface_until": surface_until,
                               "leaks": list(leaks), "offline": []}
        index["k"] = len(index["order"])
        index["network"] = list(network)
        index["build"] = token
        pcommon.write_json(path, index)

    def cmp(self, *extra):
        return quiet(geocmp.main, [self.a, self.b, "--places", "p", *extra])

    def test_identical(self):
        for r in (self.a, self.b):
            self.tile(r)
        code, out = self.cmp()
        self.assertEqual(code, 0, out)
        self.assertIn("tiles: 4 identical, 0 differ", out)      # (3 files and the tile's index entry)

    def test_byte_moved(self):
        self.tile(self.a)
        self.tile(self.b, deck=b"<v>1.0 2.0000001</v>")
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("rg_g17_10_20_deck.cdae", out)
        self.assertIn("line 2", out)        # (a COLLADA file's first differing line is shown)

    def test_tile_or_file_one_side(self):
        for r in (self.a, self.b):
            self.tile(r)
        self.tile(self.b, key="g17_10_21")
        code, out = self.cmp()
        self.assertEqual(code, 1, out)          # (1, not 2: a tile on one side only is a finding)
        self.assertIn("g17_10_21: tile on one side only", out)
        shutil.rmtree(os.path.join(self.b, "tiles"))
        self.tile(self.b)
        os.remove(os.path.join(self.b, "tiles", "p", f"rg_{self.KEY}_deck.cdae"))
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("index does not match its files", out)
        shutil.rmtree(os.path.join(self.b, "tiles"))
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("no tiles index", out)

    def test_short_both_sides_flagged(self):
        for r in (self.a, self.b):
            self.tile(r, complete=False, why_not="surface.classes x754", faults=7)
        code, out = self.cmp()
        self.assertEqual(code, 0, out)
        self.assertIn("FLAG p g17_10_20: short on both sides", out)
        self.tile(self.b, complete=False, why_not="surface.classes x750", faults=9, deck=b"<v>9</v>")
        code, out = self.cmp()
        self.assertEqual(code, 1, out)          # (still compared: the bytes moved)
        self.assertIn("deck.cdae", out)
        self.assertIn("why_not differs", out)

    def test_short_one_side(self):
        self.tile(self.a)
        self.tile(self.b, complete=False, why_not="pmtiles._get x3")
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("complete True vs False", out)

    def test_build_error(self):
        # (Codex r1 P1: the same failure on both sides compared zero bytes and passed: a failure is a finding)
        for r in (self.a, self.b):
            self.tile(r, error="TypeError: bad operand")
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("build failed on A", out)
        self.assertIn("build failed on B", out)
        self.tile(self.b)
        self.assertEqual(self.cmp()[0], 1)

    def test_dem_miss_vs_crash(self):
        # (Codex r1 P1 witness: a base-side DemUnavailable and a candidate-side TypeError, both no files: exit 0 before)
        for r in (self.a, self.b):
            self.tile(r)
        self.tile(self.a, key="g17_10_21", miss=self.MISS)
        self.tile(self.b, key="g17_10_21", error="TypeError: 'NoneType' object is not subscriptable")
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("build failed on B", out)

    def test_allowed_miss(self):
        for r in (self.a, self.b):
            self.tile(r)
            self.tile(r, key="g17_10_21", miss=self.MISS)
        code, out = self.cmp()
        self.assertEqual(code, 0, out)
        self.assertIn("FLAG p g17_10_21: allowed miss on both sides (DemUnavailable: DEM tile 15/1/2", out)
        self.tile(self.b, key="g17_10_21", miss=dict(self.MISS, miss_key=build.sha1(b"DEM tile 15/1/3: offline")))
        code, out = self.cmp()
        self.assertEqual(code, 1, out)          # (another miss: not the same allowed miss)
        self.assertIn("miss differs", out)
        for r in (self.a, self.b):              # (no miss_key on both sides: a pre-r3 index, not an allowed miss)
            self.tile(r, key="g17_10_21", miss={k: v for k, v in self.MISS.items() if k != "miss_key"})
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("miss without its miss_key", out)
        for r in (self.a, self.b):              # (the same miss of a kind not allowed: a failure)
            self.tile(r, key="g17_10_21", miss={"kind": "OSError", "reason": "disk"})
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("not an allowed miss", out)
        self.tile(self.a, key="g17_10_21", miss=self.MISS)
        self.tile(self.b, key="g17_10_21")
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("built on one side only", out)

    def test_zero_bytes_fails(self):
        for r in (self.a, self.b):
            self.tile(r, miss=self.MISS)
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("the comparison covered zero tile bytes", out)
        self.assertIn("compared 0 files / 0 bytes in 0 tiles (0 short, 1 allowed-DEM-miss)", out)

    def test_miss_reason_must_agree(self):
        # (tq516 check P3-f: the same miss_key with another reason was exit 0)
        for r in (self.a, self.b):
            self.tile(r)
            self.tile(r, key="g17_10_21", miss=self.MISS)
        self.tile(self.b, key="g17_10_21", miss=dict(self.MISS, reason="DEM tile 15/1/2: another text"))
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("miss differs", out)

    def test_miss_not_a_record(self):
        # (tq516 check P3-g: a hand-edited "miss": "DemUnavailable" was an AttributeError)
        for r in (self.a, self.b):
            self.tile(r)
            self.tile(r, key="g17_10_21", miss=self.MISS)
        self.tile(self.b, key="g17_10_21", miss="DemUnavailable")
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("miss is not a record", out)

    def test_zero_bytes_per_place(self):
        # (tq516 check P3-h: a place whose tiles are all allowed misses passed while another place had bytes)
        for r in (self.a, self.b):
            self.tile(r, place="p")
            self.tile(r, place="q", miss=self.MISS)
        code, out = quiet(geocmp.main, [self.a, self.b, "--places", "p,q", "--require-bytes-per-place"])
        self.assertEqual(code, 1, out)
        self.assertIn("q coverage", out)
        self.assertIn("this place compared zero tile bytes", out)
        self.assertNotIn("p coverage", out)
        # default: only a NOTE (the offline corpus has places without a DEM), no failure
        code, out = quiet(geocmp.main, [self.a, self.b, "--places", "p,q"])
        self.assertEqual(code, 0, out)
        self.assertIn("NOTE q coverage", out)

    def test_coverage_line(self):
        for r in (self.a, self.b):
            self.tile(r)
            self.tile(r, key="g17_10_21", complete=False, why_not="surface.classes x3")
            self.tile(r, key="g17_10_22", miss=self.MISS)
        code, out = self.cmp()
        self.assertEqual(code, 0, out)
        folder = os.path.join(self.a, "tiles", "p")
        size = sum(os.path.getsize(os.path.join(folder, n)) for n in os.listdir(folder) if n != "index.json")
        self.assertIn(f"compared 6 files / {size} bytes in 2 tiles (1 short, 1 allowed-DEM-miss)", out)

    def test_inventory_and_mandatory_files(self):
        for r in (self.a, self.b):
            self.tile(r, drop=(".skin.pkl",))
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("mandatory file missing: rg_g17_10_20.skin.pkl", out)
        shutil.rmtree(self.a)
        shutil.rmtree(self.b)
        for r in (self.a, self.b):
            self.tile(r)
            path = os.path.join(r, "tiles", "p", "index.json")
            index = pcommon.read_json(path)
            index["k"] = 4                      # (K tiles chosen, 1 recorded: on both sides alike)
            pcommon.write_json(path, index)
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("tile inventory", out)
        for r in (self.a, self.b):
            path = os.path.join(r, "tiles", "p", "index.json")
            index = pcommon.read_json(path)
            index["k"], index["order"] = 1, ["g17_10_99"]
            pcommon.write_json(path, index)
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("tile inventory", out)

    def test_extra_file_fails(self):
        # (Codex r1 P3: a file other than rg_ ones on one side was ignored)
        for r in (self.a, self.b):
            self.tile(r)
        Path(self.b, "tiles", "p", "notes.txt").write_bytes(b"x")
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("notes.txt", out)
        d = os.path.join(self.tmp, "u")
        os.makedirs(d)
        for n in ("index.json", f"rg_{self.KEY}.json", "notes.txt", "rg_g17_1_1.json"):
            Path(d, n).write_bytes(b"{}")
        self.assertEqual(build.unnamed_files(d, {self.KEY: {"files": {f"rg_{self.KEY}.json": "x"}}}),
                         ["notes.txt", "rg_g17_1_1.json"])

    def test_stale_tiles_fail(self):
        # (Codex r1 P2: tiles count only from the build that published the OUT's plans)
        for r in (self.a, self.b):
            self.tile(r)
        pcommon.write_json(os.path.join(self.b, "plans", "p", "index.json"), {"place": "p", "build": "build-2"})
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("tiles not from the build that published B's plans", out)
        os.remove(os.path.join(self.b, "plans", "p", "index.json"))
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("tiles not from the build that published B's plans", out)

    def test_old_index_refused(self):
        # (Codex r2 P2: --legacy let r0 tiles beside current plans, or a v2 index without its "v", pass: the option is
        # gone; any index without the modern format and build token is refused)
        for r in (self.a, self.b):
            self.tile(r)
            self.tile(r, key="g17_10_21", miss=self.MISS)
        path = os.path.join(self.b, "tiles", "p", "index.json")
        v2 = pcommon.read_json(path)
        index = json.loads(json.dumps(v2))  # (as tq516 r0 wrote it: no v, no build, no outcome / miss)
        for k in ("v", "build"):
            index.pop(k)
        for key, t in index["tiles"].items():
            o = t.pop("outcome")
            m = t.pop("miss")
            t["error"] = f"{m['kind']}: {m['reason']}" if o == "miss" else t["error"]
        pcommon.write_json(path, index)
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("tiles index format None, not 2", out)
        with self.assertRaises(SystemExit):     # (no --legacy option)
            quiet(geocmp.main, [self.a, self.b, "--places", "p", "--legacy", "B"])
        v2.pop("v")                             # (a current index, its build token kept, without "v")
        pcommon.write_json(path, v2)
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("tiles index format None, not 2", out)

    def test_copied_build_fails(self):
        # (Codex r2 P2: one build's plans and tiles copied under a second OUT passed as two builds)
        self.tile(self.a)
        shutil.copytree(self.a, self.b)
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("the same build token in A and B", out)

    def test_subdirectory_fails_cleanly(self):
        # (Codex r2 P3: a subdirectory in both tile folders raised IsADirectoryError before the summary)
        for r in (self.a, self.b):
            self.tile(r)
            os.makedirs(os.path.join(r, "tiles", "p", "sub"))
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("p sub: not a file", out)
        self.assertIn("compared 3 files", out)

    def test_rebuild_without_tiles_clears_them(self):
        # (Codex r1 P2 witness: B rebuilt into the same OUT without --tiles kept its old tiles, geocmp exit 0)
        import subprocess
        name = sorted(pcommon.corpus()["places"])[0]
        cache = os.path.join(self.tmp, "cache")
        os.makedirs(cache)

        def child(cmd, stdout=None, stderr=None):
            stage = cmd[cmd.index("--out") + 1]
            token = cmd[cmd.index("--build-token") + 1] if "--build-token" in cmd else None
            pcommon.write_json(os.path.join(stage, "plans", name, "index.json"), {"place": name, "build": token})
            os.makedirs(os.path.join(stage, "facts", name), exist_ok=True)
            if "--tiles" in cmd:
                d = os.path.join(stage, "tiles", name)
                os.makedirs(d)
                files = {}
                for n in (f"rg_{self.KEY}.json", f"rg_{self.KEY}.skin.pkl"):
                    Path(d, n).write_bytes(b"{}")
                    files[n] = build.sha1(b"{}")
                pcommon.write_json(os.path.join(d, "index.json"), {
                    "v": 2, "place": name, "build": token, "k": 1, "order": [self.KEY], "network": [], "tiles": {
                        self.KEY: {"outcome": "built", "miss": None, "error": None, "complete": True, "why_not": "",
                                   "faults": 0, "files": files, "surface_until": "unset", "leaks": []}}})
            stdout.write(f"{name}: made\n")
            return subprocess.CompletedProcess(cmd, 0)

        def run(out, tiles):
            os.makedirs(out, exist_ok=True)
            a = mock.Mock(online=False, places=name, cache=cache, out=out, server_dir=self.tmp, stage_share=None,
                          revisit="frozen", tiles=tiles, fanout=None, warm=None, script=None)
            with tempfile.TemporaryDirectory(prefix=".portcheck-build-", dir=out) as stage, \
                    mock.patch.object(build.subprocess, "run", child), \
                    mock.patch.object(build, "tree_iso_tag", lambda d: None), \
                    mock.patch.object(pcommon, "work_copy", lambda c, d: os.makedirs(d) or d), redirect_stdout(io.StringIO()):
                self.assertEqual(build.build(a, stage), 0)
        run(self.a, 1)
        run(self.b, 1)
        cmp = [self.a, self.b, "--places", name]
        code, out = quiet(geocmp.main, cmp)
        self.assertEqual(code, 0, out)
        run(self.b, None)
        self.assertFalse(os.path.exists(os.path.join(self.b, "tiles", name)))
        code, out = quiet(geocmp.main, cmp)
        self.assertEqual(code, 1, out)
        self.assertIn("no tiles index on B", out)

    def test_build_tiles_outcomes(self):
        # (Codex r1 P1: only the expected DEM miss is a no-files tile; a crash, no content or a missing mandatory file
        # is a failure recorded in the index. P2: no URL credentials in what is recorded)
        import contextlib
        import pickle
        import types
        import dem
        secret = "https://alice,bob:s3cret@tiles.example.org:8443/15/1/2.webp;token=PTOKEN?token=QTOKEN#frag"
        plan = ["dem", "type", "none", "noskin", "ok"]
        calls = []

        class BW:
            def roads_geo(self, aid, lat, lon, zoom, x, y, gz, out_dir, *a, **k):
                import geotiles
                key, what = geotiles.key(x, y), plan[len(calls)]
                calls.append(key)
                if what == "dem":
                    raise dem.DemUnavailable(f"DEM tile 15/1/2: Mapterhorn: offline: {secret}")
                if what == "type":
                    raise TypeError(f"bad at {secret}")
                if what == "none":
                    return {"content": None}
                Path(out_dir, f"rg_{key}.json").write_bytes(b"{}")
                if what != "noskin":
                    Path(out_dir, f"rg_{key}.skin.pkl").write_bytes(pickle.dumps({"h": 1}, protocol=4))
                return {"content": ("/x/j", 2, {"complete": True}, [])}

        class Faults:
            n = lidar = 0

            def why_not(self):
                return f"pmtiles._get x1 ({secret})"
        revisit = types.SimpleNamespace(scope=lambda: contextlib.nullcontext(Faults()))
        frame = types.SimpleNamespace(geodetic_to_enu=lambda la, lo, h: (la * 1e5, lo * 1e5, 0.0))
        out = os.path.join(self.tmp, "t")
        os.makedirs(out)
        place = {"lat": 48.2, "lon": 16.4}
        tiles = build.build_tiles(5, place, out, BW(), revisit, frame, set())
        got = [tiles[k] for k in calls]
        self.assertEqual([t["outcome"] for t in got], ["miss", "failed", "failed", "failed", "built"])
        self.assertEqual(got[0]["miss"]["kind"], "DemUnavailable")
        self.assertIn("DEM tile 15/1/2", got[0]["miss"]["reason"])
        self.assertIsNone(got[0]["error"])
        self.assertIn("TypeError", got[1]["error"])
        self.assertIn("no content", got[2]["error"])
        self.assertIn("mandatory file missing", got[3]["error"])
        self.assertIsNone(got[4]["error"])
        text = json.dumps(tiles)   # (errors, miss reasons, why_not: the URL as scheme://hostname only)
        for bad in ("alice", "bob", "s3cret", "PTOKEN", "QTOKEN", "frag", "8443", ".webp"):
            self.assertNotIn(bad, text)
        self.assertIn("offline: https://tiles.example.org", got[0]["miss"]["reason"])
        self.assertIn("bad at https://tiles.example.org", got[1]["error"])
        self.assertEqual(got[4]["why_not"], "pmtiles._get x1 (https://tiles.example.org")

    def test_miss_identity_before_redaction(self):
        # (Codex r3 P2 witness: the same logical tile 14/1/2 whose AWS fallback asked 15/2/4.png on A and 15/2/5.png on
        # B: both reasons redact to the same hostname-only text, so the same 'allowed miss' passed; the comparison key
        # is the raw reason's identity, the raw text never written)
        import contextlib
        import types
        import dem
        cred = "https://alice:s3cret@s3.example.org:8443/elevation-tiles-prod/terrarium"

        def built(root, png):
            class BW:
                def roads_geo(self, *a, **k):
                    raise dem.DemUnavailable(f"DEM tile 14/1/2: Mapterhorn: offline: https://tiles.example.org/14/1/2"
                                             f".webp AWS: offline: {cred}/{png}?token=QTOKEN")
            revisit = types.SimpleNamespace(scope=lambda: contextlib.nullcontext(None))
            frame = types.SimpleNamespace(geodetic_to_enu=lambda la, lo, h: (la * 1e5, lo * 1e5, 0.0))
            out = tempfile.mkdtemp(dir=self.tmp)
            (t,) = build.build_tiles(1, {"lat": 48.2, "lon": 16.4}, out, BW(), revisit, frame, set()).values()
            self.assertEqual(t["outcome"], "miss", t)
            self.tile(root)
            self.tile(root, key="g17_10_21", miss=t["miss"])
            return t["miss"]
        ma, mb = built(self.a, "15/2/4.png"), built(self.b, "15/2/5.png")
        self.assertEqual(ma["reason"], mb["reason"])        # (the display text collapses: hostname only)
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("miss differs", out)
        built(self.b, "15/2/4.png")                          # (the same request on both sides: the allowed miss)
        code, out = self.cmp()
        self.assertEqual(code, 0, out)
        self.assertIn("FLAG p g17_10_21: allowed miss on both sides (DemUnavailable: DEM tile 14/1/2", out)
        for r in (self.a, self.b):                           # (nothing of the raw URL in the written index)
            text = Path(r, "tiles", "p", "index.json").read_text()
            self.assertIn(ma["miss_key"], text)
            for bad in ("alice", "s3cret", "8443", "QTOKEN", "elevation-tiles-prod", "15/2/", ".png", ".webp"):
                self.assertNotIn(bad, text)

    def test_network_and_leaks_fail(self):
        for r in (self.a, self.b):
            self.tile(r)
        self.tile(self.b, network=["connect ('example.org', 443)"])
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("network attempt", out)
        self.tile(self.b, leaks=[f"rg_{self.KEY}.skin.pkl"])
        code, out = self.cmp()
        self.assertEqual(code, 1, out)
        self.assertIn("temp path in the bytes", out)

    def test_aliased_and_unfinished(self):
        self.tile(self.a)
        with self.assertRaises(SystemExit):
            geocmp.main([self.a, self.a])
        self.tile(self.b)
        open(os.path.join(self.b, "build-p.pending"), "w").close()
        with self.assertRaises(SystemExit):
            quiet(geocmp.main, [self.a, self.b, "--places", "p"])

    def test_surface_until_normalised(self):
        import pickle
        paths = []
        for i, until in enumerate((1765500000.25, 1765599999.0, None)):
            p = os.path.join(self.tmp, f"s{i}.skin.pkl")
            with open(p, "wb") as f:
                f.write(pickle.dumps({"chunks": [1, 2], "h": "abc", **({"surface_until": until} if until else {})},
                                     protocol=4))
            paths.append(p)
        raw = Path(paths[2]).read_bytes()
        self.assertEqual([build.normalise_skin(p) for p in paths], ["set", "set", "unset"])
        self.assertEqual(Path(paths[0]).read_bytes(), Path(paths[1]).read_bytes())     # (only set / unset is kept)
        self.assertEqual(Path(paths[2]).read_bytes(), raw)                             # (unset: the bytes as written)
        self.assertEqual(pickle.loads(Path(paths[0]).read_bytes())["surface_until"], "set")

    def test_tile_files_and_leaks(self):
        d = os.path.join(self.tmp, "t")
        os.makedirs(d)
        Path(d, f"rg_{self.KEY}.json").write_bytes(b'{"a":1}')
        Path(d, f"rg_{self.KEY}_deck.cdae").write_bytes(b"<x>/tmp/stage/.roadsg-abc/m.dae</x>")
        Path(d, "rg_g17_10_21.json").write_bytes(b"{}")         # (another tile's: not this one's)
        files, leaks = build.tile_files(d, self.KEY, [b".roadsg-", b".rg_g17_"])
        self.assertEqual(sorted(files), [f"rg_{self.KEY}.json", f"rg_{self.KEY}_deck.cdae"])
        self.assertEqual(files[f"rg_{self.KEY}.json"], build.sha1(b'{"a":1}'))
        self.assertEqual(leaks, [f"rg_{self.KEY}_deck.cdae"])

    def test_nearest_tiles(self):
        # (the point at (0.2, 0.3) of tile (5, 5), tile x east, y south: the 2x2 block round it, nearest first)
        def dist(x, y):
            return ((x + 0.5 - 5.2) ** 2 + (y + 0.5 - 5.3) ** 2) ** 0.5
        self.assertEqual(build.nearest_tiles(5, 5, 4, dist), [(5, 5), (4, 5), (5, 4), (4, 4)])
        self.assertEqual(build.nearest_tiles(5, 5, 1, dist), [(5, 5)])
        self.assertEqual(len(build.nearest_tiles(5, 5, 25, dist)), 25)
        tie = build.nearest_tiles(5, 5, 3, lambda x, y: 0.0)      # (ties: by key, whatever the candidates' order)
        self.assertEqual(tie, [(3, 3), (3, 4), (3, 5)])

    def test_parse_tiles(self):
        self.assertEqual(build.parse_tiles("K=4"), 4)
        self.assertEqual(build.parse_tiles("2"), 2)
        for bad in ("K=0", "K=26", "4x", "J=4", ""):
            with self.assertRaises(ValueError):
                build.parse_tiles(bad)

    def test_net_guard(self):
        import socket
        orig = socket.create_connection
        got = []
        restore = build.install_net_guard(got)
        try:
            with self.assertRaises(OSError):
                socket.create_connection(("example.org", 443), timeout=1)
            with self.assertRaises(OSError):
                socket.getaddrinfo("example.org", 443)
            s = socket.socket()
            try:
                with self.assertRaises(OSError):
                    s.connect(("127.0.0.1", 9))
            finally:
                s.close()
        finally:
            restore()
        self.assertEqual([g.split(" ")[0] for g in got], ["create_connection", "getaddrinfo", "connect"])
        self.assertEqual(got, ["create_connection example.org", "getaddrinfo example.org", "connect 127.0.0.1"])
        self.assertNotIn("443", " ".join(got))              # (tq516 check P3-c: host only, no port)
        got = []
        restore = build.install_net_guard(got)
        try:
            with self.assertRaises(OSError) as cm:
                socket.create_connection(("host;token=X", 8443))
        finally:
            restore()
        self.assertEqual(got, ["create_connection <redacted>"])
        self.assertNotIn("8443", str(cm.exception))
        self.assertNotIn("token", str(cm.exception))
        self.assertIs(socket.create_connection, orig)       # (restored)

    def test_cli_tiles_refused(self):
        import contextlib
        base = ["build.py", "--cache", os.path.join(self.tmp, "c"), "--out", os.path.join(self.tmp, "o"), "--tiles", "K=4"]
        for extra, says in ((["--fanout", "forward"], "--tiles is one-process"), (["--online"], "--tiles is offline"),
                            (["--tiles", "K=99"], "--tiles")):
            err = io.StringIO()
            with mock.patch.object(sys, "argv", base + extra), contextlib.redirect_stderr(err), \
                    self.assertRaises(SystemExit) as cm:
                build.main()
            self.assertEqual(cm.exception.code, 2)
            self.assertIn(says, err.getvalue())


    def test_offline_urls_sanitised(self):
        # (Codex r1 P2 witness: the offline recorder kept userinfo and a query token, written to the tile index)
        import types

        class Offline(Exception):
            def __init__(self, msg, url=None, host=None):
                super().__init__(msg)
                self.url = url
        fake = types.SimpleNamespace(Offline=Offline)
        seen = set()
        build._offline_recorder(fake, seen)
        # (Codex r2 P2 witnesses: valid URL punctuation (";token=", "," in userinfo) let secrets past the sanitizer;
        # now only scheme://hostname is kept, whatever follows the host)
        urls = ("https://alice:s3cret@tiles.example.org/a/b.png?token=QTOKEN&x=1#frag",
                "https://tiles.example.org/a.png?size=1;token=QTOKEN",
                "https://tiles.example.org/a.png;token=QTOKEN",
                "https://alice,bob:s3cret@tiles.example.org:8443/a.png",
                "https://tiles.example.org/p?q=QTOKEN",
                "https://tiles.example.org/p#QTOKEN",
                "https://tiles.example.org/u@QTOKEN/x.png")
        for url in urls:
            seen.clear()
            Offline(f"offline: {url}", url, "tiles.example.org")
            self.assertEqual(seen, {"offline: https://tiles.example.org"}, url)
            self.assertEqual(build.sanitize_text(f"DEM: {url}"), "DEM: https://tiles.example.org")
        self.assertEqual(build.sanitize_text(f"DEM: {urls[0]}; AWS: http://u@H.example:8080/p?q=1, done"),
                         "DEM: https://tiles.example.org AWS: http://h.example done")
        self.assertEqual(build.sanitize_text("no url here: x/y"), "no url here: x/y")

    def test_malformed_urls_leak_nothing(self):
        # (tq516 check P3-a witnesses: urlsplit's hostname kept ';token=', ',c=', a username before '#', '?' ...)
        for url in ("https://s3.example.org;token=SEMITOK/x", "https://s3.example.org,c=COMMATOK/x",
                    "https://alice:pa#HASHTOK@host/x", "https://QMTOK?x@host/", "https://HASHTOK#x@host/",
                    "https://host\\BSLASHTOK?x", "https://h%41TOK/x", "https://ho_stTOK/x"):
            out = build.sanitize_text(f"DEM: {url}")
            self.assertRegex(out, r"^DEM: https://(<redacted>|[a-z0-9.-]+)$", url)
            self.assertNotRegex(out.lower(), r"tok|alice|pa#", url)
        self.assertEqual(build.sanitize_url("https://[::1]:8443/x"), "https://[::1]")
        self.assertEqual(build.sanitize_url("HTTP://Tiles.Example.org:80/x"), "http://tiles.example.org")


class DepmapTest(Base):
    def _srv(self, helper="_roads_tile_here", call="_roads_tile_here"):
        srv = Path(self.tmp) / "server"
        srv.mkdir(exist_ok=True)
        roots = "".join(f"    def {n}(self):\n        pass\n" for n in
                        ("build_roads_geo", "build_signs_tile", "build_veg_geo", "build_veg_tile"))
        (srv / "earthd.py").write_text(
            "import roads\nimport towns\nclass Server:\n" + roots +
            f"    def build_roads_tile(self):\n        self.other_host_api()\n        return Server.{call}(self)\n"
            f"    def {helper}(self):\n        return roads.build_tile()\n"
            "    def other_host_api(self):\n        return towns.host_only()\n", encoding="utf-8")
        (srv / "roads.py").write_text("def build_tile():\n    return 1\n", encoding="utf-8")
        (srv / "towns.py").write_text("def host_only():\n    return 1\n", encoding="utf-8")
        return srv

    def test_extracted_entry_helper_keeps_edges(self):
        """build_roads_tile's in-process body lives in Server._roads_tile_here: its edges are the entry's."""
        text = depmap.report(self._srv())
        line = next((x for x in text.splitlines() if x.startswith("- `earthd.Server.build_roads_tile`")), "")
        self.assertIn("roads.build_tile", line)
        # the helper is an entry's body only: a called host method still stops at the host boundary
        self.assertNotIn("towns.host_only", text)

    def test_stale_allowlist_fails_loudly(self):
        for kw in ({"helper": "_renamed"}, {"helper": "_renamed", "call": "_renamed"}):
            with self.subTest(kw=kw), self.assertRaisesRegex(ValueError, "stale allowlist"):
                depmap.report(self._srv(**kw))


class FreezeAfterInitTest(Base):
    """tq572: a build's weekly datasets are decided before its first read (as earthd), else a cold cache's first reads
    find them undecided: stand-in ring cells (mapdata rule G), short plans. child() run with stand-in server modules
    up to its first anchor: the order of init, freeze, wait and anchor."""

    class Stop(Exception):
        pass

    def _run(self, retry=None, md=True):
        import types
        events = []

        def waiter():
            events.append("wait")

        def freeze():
            events.append("freeze")
            return waiter
        s = types.SimpleNamespace(md=None)       # (blockworker._s: its map data made by init)

        def init(*a, late=False):
            events.append("init_late" if late else "init")
            s.md = types.SimpleNamespace(freeze_manifests=freeze) if md else None

        def anchor(*a):
            events.append("anchor")
            raise self.Stop()
        s.anchor = anchor
        bw = types.SimpleNamespace(init=init, init_late=lambda *a: init(*a, late=True), AIRPORTS_POINTER=None, _s=s)

        class PlanCache:
            def store(self, *a, **k):
                return True

        class Frame:
            def __init__(self, lat, lon):
                pass

            def enu_to_geodetic(self, x, y, z):
                return np.asarray(x) * 1e-5, np.asarray(y) * 1e-5, z
        fakes = {
            "npyguard": types.SimpleNamespace(apply=lambda: None),
            "blockworker": bw,
            "earthd": types.SimpleNamespace(raise_open_files=lambda: None),
            "geodesy": types.SimpleNamespace(EnuFrame=Frame),
            "mapcells": types.SimpleNamespace(cells_for_bbox=lambda *a: []),
            "plancache": types.SimpleNamespace(PlanCache=PlanCache, STAGE_ON=False),
            "revisit": types.SimpleNamespace(fault=lambda *a, **k: None, __file__="revisit.py"),
            "roads": types.SimpleNamespace(),
            "mapdata": types.SimpleNamespace(),
            "netfetch": types.SimpleNamespace(FetchError=IOError, Offline=type("Offline", (IOError,), {})),
            "dem": types.SimpleNamespace(DemUnavailable=IOError),
            "rangeread": types.SimpleNamespace(RangeError=IOError),
            "overture": types.SimpleNamespace(OvertureError=IOError),
        }
        place = {"lat": 1.0, "lon": 2.0, "plan_half_m": 100}
        a = types.SimpleNamespace(server_dir=self.tmp, places="p", stage_share=None, tiles=None, run="r1",
                                  build_token=None, out=self.a, cell=None, retry=retry, retry_round=1, revisit="off",
                                  script=None, online=False, cache=self.b)
        path = list(sys.path)
        try:
            with mock.patch.dict(sys.modules, fakes), mock.patch.dict(os.environ), \
                    mock.patch.object(pcommon, "places", lambda n: [("p", place)]), self.assertRaises(self.Stop):
                build.child(a)
        finally:
            sys.path[:] = path
        return events

    def test_ordinary_child_freezes_and_waits_before_the_first_anchor(self):
        self.assertEqual(self._run(), ["init", "freeze", "wait", "anchor"])

    def test_retry_child_freezes_and_waits_before_the_first_anchor(self):
        self.assertEqual(self._run(retry="14/1/2"), ["init_late", "freeze", "wait", "anchor"])

    def test_no_map_data_skips_the_freeze(self):
        self.assertEqual(self._run(md=False), ["init", "anchor"])
        self.assertEqual(self._run(retry="14/1/2", md=False), ["init_late", "anchor"])


class ChildClassifies(Base):
    """An offline place that came out short: INCOMPLETE only for inputs the offline fetcher refused, an error in the
    tree's code is a failure (guard review 2026-12-29, P2). child() with this tree's netfetch, revisit, dem, overture and
    rangeread, the rest stand-ins; one map cell, whose read (cell) or plan (prepare) does what the test says."""

    def _run(self, cell=None, prepare=None):
        """(child's exit code or its RuntimeError's text, what it printed)."""
        import types

        class Layer(list):
            pass

        class Cell(str):
            def bounds(self):
                return 0.0, 0.0, 1.0, 1.0

        class PlanCache:
            def store(self, key, plans, keeps, covers, opens, decks=None, persist=False):
                return True

            def _path(self, key):
                return plan
        plan = os.path.join(self.tmp, "plan.npz")
        open(plan, "w").close()

        def do(what):
            """miss: an input refused offline; swallowed, bug: the code's own error, caught and faulted or not."""
            import netfetch
            import revisit
            for w in what or ():
                if w == "miss":
                    try:
                        try:
                            open(os.path.join(self.tmp, "not-cached"))
                        except FileNotFoundError:       # (as a cache's miss: the refusal inside its handler)
                            raise netfetch.Offline("offline: https://u:pw@example.org/x")
                    except netfetch.FetchError:
                        pass
                elif w == "swallowed":
                    try:
                        {}["planner"]
                    except KeyError:
                        revisit.fault()
                elif w == "bug":
                    {}["planner"]
                elif w == "raise miss":
                    raise netfetch.Offline("offline: https://example.org/x")

        def md_cell(k, **kw):
            do(cell)
            return types.SimpleNamespace(layers={"roads": Layer()})

        def g_prepare(la, lo):
            before = revisit_faults()
            do(prepare)
            PlanCache().store((14, 1, 2), None, None, None, None, persist=revisit_faults() == before)

        def revisit_faults():
            return sys.modules["revisit"].faults()
        md = types.SimpleNamespace(cell=md_cell, versions=lambda: {}, freeze_manifests=lambda: lambda: None)
        g = types.SimpleNamespace(prepare=g_prepare)
        bw = types.SimpleNamespace(init=lambda *a: None, AIRPORTS_POINTER=None,
                                   _s=types.SimpleNamespace(md=md, anchor=lambda *a: (g, None)))
        fakes = {
            "npyguard": types.SimpleNamespace(apply=lambda: None),
            "blockworker": bw,
            "earthd": types.SimpleNamespace(raise_open_files=lambda: None),
            "mapcells": types.SimpleNamespace(cells_for_bbox=lambda *a: [Cell("14/1/2")]),
            "plancache": types.SimpleNamespace(PlanCache=PlanCache, STAGE_ON=False, plans_format=lambda: 1),
            "roads": types.SimpleNamespace(FACTS_FORMAT=1),
            "mapdata": types.SimpleNamespace(),
        }
        a = types.SimpleNamespace(server_dir=str(ROOT / "server"), places="p", stage_share=None, tiles=None, run="r1",
                                  build_token=None, out=self.a, cell=None, retry=None, revisit="off", script=None,
                                  online=False, cache=self.b, fanout=None, hide=None, served_from=None)
        place = {"lat": 1.0, "lon": 2.0, "plan_half_m": 100, "plan_cells": ["14/1/2"]}
        path, buf = list(sys.path), io.StringIO()
        try:        # (patch.dict: the server's modules imported here are gone again after it, with what Misses put in)
            with mock.patch.dict(sys.modules, fakes), mock.patch.dict(os.environ), redirect_stdout(buf), \
                    mock.patch.object(pcommon, "places", lambda n: [("p", place)]):
                for m in ("netfetch", "revisit", "dem", "overture", "rangeread"):
                    sys.modules.pop(m, None)
                try:
                    return build.child(a), buf.getvalue()
                except RuntimeError as ex:
                    return str(ex), buf.getvalue()
        finally:
            sys.path[:] = path

    def test_whole(self):
        self.assertEqual(self._run()[0], 0)

    def test_refused_input_is_incomplete(self):
        for kw in ({"cell": ["miss"]}, {"prepare": ["miss"]}, {"cell": ["raise miss"]}):
            with self.subTest(kw=kw):
                got, said = self._run(**kw)
                self.assertEqual(got, build.INCOMPLETE)
                self.assertIn("p: corpus incomplete: ", said)
                self.assertIn("https://example.org", said)
                self.assertNotIn("_noted", said)        # (the sites named are the tree's)
                self.assertNotIn("pw", said)

    def test_error_in_the_code_is_a_failure(self):
        for kw in ({"cell": ["swallowed"]}, {"prepare": ["swallowed"]}, {"cell": ["bug"]}, {"prepare": ["bug"]},
                   {"cell": ["miss", "swallowed"]}, {"prepare": ["miss", "swallowed"]}, {"cell": ["miss", "bug"]}):
            with self.subTest(kw=kw):
                got, said = self._run(**kw)
                self.assertIsInstance(got, str, said)
                self.assertNotIn("corpus incomplete", said)
        self.assertIn("errors in the code: KeyError at test_portcheck.py:", self._run(cell=["miss", "swallowed"])[0])


class OneWeek(unittest.TestCase):
    """build.py: one week for every place of a fill (keep_pins), and a corpus short of an input told apart from a
    failure (INCOMPLETE; 2026-12-29)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cache = os.path.join(self.tmp, "cache")
        os.makedirs(self.cache)

    def _pin(self, name, week):
        d = os.path.join(self.cache, "pagesdata", name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "manifest.json"), "w") as f:
            json.dump({"built": week}, f)

    def _weeks(self):
        return {p.parent.name: json.loads(b)["built"] for p, (b, _m) in build.read_pins(self.cache).items()}

    def test_a_refreshed_pin_is_put_back_and_a_new_dataset_kept(self):
        self._pin("osmtags", "w1")
        pins = build.read_pins(self.cache)
        self._pin("osmtags", "w2")
        self._pin("lanes", "w2")
        pins, back = build.keep_pins(self.cache, pins)
        self.assertEqual((self._weeks(), back), ({"osmtags": "w1", "lanes": "w2"}, ["osmtags"]))
        self._pin("lanes", "w3")
        self.assertEqual(build.keep_pins(self.cache, pins)[1], ["lanes"])
        self.assertEqual(self._weeks(), {"osmtags": "w1", "lanes": "w2"})

    def _build(self, rcs, online=False, new_week=False):
        """build() with the place processes' exit codes rcs (an exception: raised there), each refreshing the pin: (exit
        code, weeks each read)."""
        import types
        read = []

        def run(cmd, **k):
            read.append(self._weeks().get("osmtags"))
            work = Path(cmd[cmd.index("--cache") + 1], "pagesdata", "osmtags", "manifest.json")
            self.work_week = json.loads(work.read_text())["built"] if work.exists() else None
            self._pin("osmtags", f"new{len(read)}")
            if isinstance(rcs[len(read) - 1], BaseException):
                raise rcs[len(read) - 1]
            return types.SimpleNamespace(returncode=rcs[len(read) - 1])
        a = types.SimpleNamespace(online=online, new_week=new_week, cache=self.cache, out=os.path.join(self.tmp, "o"),
                                  places="", server_dir=self.tmp, warm=None, fanout=None, stage_share=None,
                                  revisit="off", tiles=None, script=None)
        os.makedirs(a.out, exist_ok=True)
        with mock.patch.object(pcommon, "places", lambda n: [(f"p{i}", {}) for i in range(len(rcs))]), \
                mock.patch.object(pcommon, "work_copy", lambda s, d: self.cache if online else os.path.join(self.tmp, "w")), \
                mock.patch.object(pcommon, "publish_place", lambda *x: None), \
                mock.patch.object(build, "tree_iso_tag", lambda d: None), \
                mock.patch.object(build.subprocess, "run", run), mock.patch("builtins.print"):
            return build.build(a, self.tmp), read

    def test_every_place_of_a_fill_reads_one_week(self):
        self._pin("osmtags", "w1")
        self.assertEqual(self._build([0, 0, 0], online=True), (0, ["w1"] * 3))
        self.assertEqual(self._weeks(), {"osmtags": "w1"})

    def test_new_week_drops_the_pins_once(self):
        self._pin("osmtags", "w1")
        self.assertEqual(self._build([0, 0, 0], online=True, new_week=True), (0, [None, "new1", "new1"]))

    def test_a_stopped_fill_keeps_the_old_week(self):
        for new_week in (False, True):
            with self.subTest(new_week=new_week):
                self._pin("osmtags", "w1")
                with self.assertRaises(KeyboardInterrupt):
                    self._build([0, KeyboardInterrupt()], online=True, new_week=new_week)
                self.assertEqual(self._weeks(), {"osmtags": "w1"})
                self.assertEqual(os.listdir(self.cache), ["pagesdata"])

    def test_a_killed_fill_keeps_the_old_week(self):
        # (killed: no finally runs. The next fill starts from the noted week)
        for new_week in (False, True):
            with self.subTest(new_week=new_week):
                self._pin("osmtags", "w1")
                with mock.patch.object(build, "restore_pins", lambda c: []), \
                        mock.patch.object(pcommon, "prune_derived", lambda c: None), \
                        self.assertRaises(KeyboardInterrupt):
                    self._build([0, KeyboardInterrupt()], online=True, new_week=new_week)
                self.assertEqual(self._weeks(), {"osmtags": "new2"})
                self.assertEqual(self._build([0], online=True), (0, ["w1"]))
                self.assertEqual(self._weeks(), {"osmtags": "w1"})
                self.assertEqual(os.listdir(self.cache), ["pagesdata"])

    def test_an_offline_build_after_a_killed_fill_reads_the_old_week(self):
        self._pin("osmtags", "w1")
        build.note_pins(self.cache, build.read_pins(self.cache))
        self._pin("osmtags", "new1")
        work = os.path.join(self.tmp, "w")
        shutil.copytree(self.cache, work)
        self._build([0])
        self.assertEqual(self._weeks(), {"osmtags": "new1"})        # (the corpus itself is left alone)
        self.assertTrue(os.path.exists(os.path.join(self.cache, build.PINS_NOTE)))
        self.assertEqual(self.work_week, "w1")

    def test_exit_codes(self):
        self.assertEqual(self._build([0, build.INCOMPLETE])[0], build.INCOMPLETE)

    def test_a_failure_beside_a_short_place_is_a_failure(self):
        self.assertEqual(self._build([1, build.INCOMPLETE])[0], 1)


@unittest.skipIf(os.name == "nt", "a bash script")
class CodekeyGuard(Base):
    """tools/codekey_guard.sh's exit codes, its host a stand-in: an ssh on PATH that runs the command here, in a home
    with a space in its name, whose venv python answers build.py as the test says and runs the real comparisons."""

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.tmp, "a home")
        self.bin = os.path.join(self.tmp, "bin")
        venv = os.path.join(self.home, "bnge-gate", "venv", "bin")
        os.makedirs(self.bin)
        os.makedirs(venv)
        self.script(os.path.join(self.bin, "ssh"), f'export HOME="{self.home}"; exec bash -c "${{@: -1}}"')
        self.script(os.path.join(venv, "python"),
                    'if [[ $1 != */build.py ]]; then exec "$REAL_PY" -B "$@"; fi\n'
                    'while [ $# -gt 0 ]; do [ "$1" = --out ] && out=$2; [ "$1" = --cache ] && c=$2; shift; done\n'
                    '[ -d "$c" ] || exit 1\n'
                    'mkdir -p "$out"; cp -r "$MADE/." "$out"; echo "p1: corpus incomplete: said by the build"; exit $RC')
        self.repo = os.path.join(self.tmp, "repo")
        shutil.copytree(ROOT / "tools" / "portcheck", os.path.join(self.repo, "tools", "portcheck"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "tools" / "codekey_guard.sh", os.path.join(self.repo, "tools"))
        corpus = Path(self.repo, "tools", "portcheck", Path(pcommon.CORPUS).name)
        corpus.write_text(json.dumps({"places": {p: {"plan_cells": ["14/1/2"]} for p in ("p0", "p1")}}))
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-q", "-m", "t")
        self.sha = self.git("rev-parse", "HEAD").strip()
        self.corpus = os.path.join(self.tmp, "the corpus")
        os.makedirs(self.corpus)
        self.base = os.path.join(self.tmp, "the baseline")
        self.made = os.path.join(self.tmp, "made")
        for p in ("p0", "p1"):
            self.place(self.base, p)

    def git(self, *a):
        import subprocess
        return subprocess.run(["git", "-C", self.repo, *a], check=True, capture_output=True, text=True).stdout

    def script(self, path, body):
        with open(path, "w") as f:
            f.write("#!/usr/bin/env bash\n" + body + "\n")
        os.chmod(path, 0o755)

    def place(self, root, name, value=1.0):
        for kind in ("plans", "facts"):
            os.makedirs(os.path.join(root, kind, name))
        np.savez(os.path.join(root, "plans", name, "14_1_2.npz"), z=np.array([value]))
        pcommon.write_json(os.path.join(root, "plans", name, "index.json"),
                           {"cells": ["14/1/2"], "plans": {"14_1_2": {"complete": True}}, "road_features": {"14/1/2": 1}})
        pcommon.write_json(os.path.join(root, "facts", name, "level_14_1_2_ab.json"), {"data": 1})

    def guard(self, rc):
        import subprocess
        os.makedirs(self.made, exist_ok=True)
        env = {**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"], "MADE": self.made, "RC": str(rc),
               "REAL_PY": sys.executable}
        r = subprocess.run(["bash", os.path.join(self.repo, "tools", "codekey_guard.sh"), "--force", "--corpus",
                            self.corpus, "--baseline", self.base, "--expect", "2", "2", self.sha],
                           env=env, capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr

    def test_identical(self):
        self.place(self.made, "p0")
        self.place(self.made, "p1")
        code, said = self.guard(0)
        self.assertEqual(code, 0, said)
        self.assertIn("PASS: 2 plans / 2 facts", said)

    def test_a_difference(self):
        self.place(self.made, "p0")
        self.place(self.made, "p1", 2.0)
        code, said = self.guard(0)
        self.assertEqual(code, 1, said)
        self.assertIn("plans: 1 identical, 1 differ", said)

    def test_a_short_place_the_others_identical(self):
        self.place(self.made, "p0")
        code, said = self.guard(build.INCOMPLETE)
        self.assertEqual(code, 3, said)
        self.assertIn("plans: 1 identical, 0 differ", said)
        self.assertIn("p1: corpus incomplete: said by the build", said)

    def test_a_difference_beside_a_short_place(self):
        self.place(self.made, "p0", 2.0)
        code, said = self.guard(build.INCOMPLETE)
        self.assertEqual(code, 1, said)
        self.assertIn("plans: 0 identical, 1 differ", said)
        self.assertNotIn("CORPUS INCOMPLETE", said)

    def test_no_place_built(self):
        self.assertEqual(self.guard(build.INCOMPLETE)[0], 3)
        self.assertEqual(self.guard(1)[0], 1)

    def test_a_failed_build_the_others_identical(self):
        self.place(self.made, "p0")
        code, said = self.guard(1)
        self.assertEqual(code, 1, said)
        self.assertIn("plans: 1 identical, 0 differ", said)


if __name__ == "__main__":
    unittest.main()
