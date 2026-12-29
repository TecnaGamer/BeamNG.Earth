"""tq523 / tq525 (S5-b backlog, the same class as tq533's _ALIGN_MEMO): mapdata._lane_sections keeps a neighbour cell's
raw roads layer, its OSM road tags and lane tags joined, in the _lane_context memo for the next cells' decodes. It kept
it whenever the join said ok, whatever else the join read: an answer that holds only for a while (revisit.expires, here
said by the OSM join or the lane-tags join), a fault (here or the process's), a lidar-rule fault, or a layer marked a
stand-in or short. The decode that made it is marked by its own scope as before, but every later decode of a cell
next to that neighbour took the entry from the memo with no expiry and no fault, so it could be stored as clean.

Now the neighbour's reads and joins run in the memo's own scope (revisit.scope(local=True)) and the entry is kept only
when that scope's own inputs are complete (Build.inputs_complete: no fault, lidar fault or until of its own reads; a
fault of the process's from another thread meanwhile does not count: ProcessFault, Codex r1 on 5073c5089) and the
layer whole; what ctx and stand_in say (what the decode's own bytes depend on) is unchanged.
ProcessFault.test_process_fault_meanwhile_does_not_block_a_whole_neighbour fails on 5073c5089 (and passed on
c48da644f). Fail before the fix (c48da644f): Short (both tests), Controls.test_short_reads_take_no_room and
Controls.test_orders_converge (the short-then-clean order kept the short layer). Pass before and after (guards):
test_clean_kept_and_served_from_memo, test_memory_bound_clean, test_concurrent_clean_asks.

The real _lane_sections and revisit are used; layer_arrays, Features.from_arrays, the OSM join, the lane-tags join,
mapcells.cell_of and lanesections.split are stubbed (as test_gen_seam.LaneContext)."""
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import lanesections  # noqa: E402
import mapcells  # noqa: E402
import mapdata  # noqa: E402
import mapgeom  # noqa: E402
import railtags  # noqa: E402
import revisit  # noqa: E402

KEY = mapcells.CellKey(14, 100, 200)
TTL_S = 600.0


def owner_of(i):
    """The i-th neighbour cell (the lane mouth at lat i reads it: cell_of below)."""
    return mapcells.CellKey(14, 101 + i, 200)


class Stub:
    """A neighbour's roads layer as Features.from_arrays gives it (len, __dict__, its subtypes)."""

    def __init__(self, n, src):
        self.n, self.src, self.attrs = n, src, {"subtype": np.array(["road"] * n)}

    def __len__(self):
        return self.n


class Script:
    """What each read of the neighbour join does in this thread (mode): '' clean, or a short way. Per thread, so two
    decodes side by side can read differently."""
    MODES = ("expires_osm", "expires_lanes", "fault_here_osm", "fault_arrays", "lidar_lanes", "short_mark",
             "fallback_mark")

    def __init__(self):
        self.tl = threading.local()
        self.reads, self.stamp = 0, "1 1"       # (stamp: the neighbour file's, MapData._dec_stamp)
        self.made = []
        self.lock = threading.Lock()
        self.hold = None            # (a callable run in layer_arrays after the memo's miss: the race tests' gate)

    @property
    def mode(self):
        return getattr(self.tl, "mode", "")

    @mode.setter
    def mode(self, m):
        self.tl.mode = m


class LaneTags:
    def __init__(self, script):
        self.script = script

    def version(self):
        return "lt1"

    def join(self, feats, key):
        m = self.script.mode
        if m == "expires_lanes":
            revisit.expires(time.time() + TTL_S)
        elif m == "lidar_lanes":
            revisit.fault(lidar=True)
        elif m == "orphan_lanes":
            # (an unrelated background shard fetch failed in another thread meanwhile: a fault of the process's,
            # not of this join's reads; that thread is covered by no scope: revisit._uncovered)
            t = threading.Thread(target=revisit.fault, name="shard-warm")
            t.start()
            t.join()
        return None


def make_md(script):
    md = mapdata.MapData.__new__(mapdata.MapData)
    md._lock = threading.Lock()
    md.lane_tags = LaneTags(script)
    md.osm_tags_build = lambda: "osm1"
    md._dec_stamp = lambda layer, cell: script.stamp

    def osm_join(owner, other, kind, osm):
        m = script.mode
        if m == "expires_osm":
            revisit.expires(time.time() + TTL_S)
        elif m == "fault_here_osm":
            revisit.fault(here=True)
        elif m == "osm_standin":
            # (the shard source in cooldown after that failure: the Layercake fallback, without the lane counts)
            return other, False, False
        return other, True, False       # (ok: the join says the run's build: only the scope knows it was short)
    md._osm_join = osm_join

    def arrays(owner, layer, kind):
        with script.lock:
            script.reads += 1
        if script.hold is not None:
            script.hold()
        if script.mode == "fault_arrays":
            revisit.fault()             # (a read that faulted yet gave arrays: the process's too)
        return {"x": 1}, True
    md.layer_arrays = arrays
    return md


def decode(md, script, mode="", read=None):
    """One cell's decode's lane sections, in its reader's build scope and the decode's own local scope (as a pool
    task of _decoded_layer carries its reader's scopes: revisit.task): (ctx, bad, the decode's scope)."""
    script.mode = mode
    f = SimpleNamespace(attrs={railtags.LANE_PARTS: None})
    ctx, bad = [], []
    with revisit.scope(), revisit.scope(local=True) as rd:
        md._lane_sections(KEY, "roads", "demand", None, f, ctx, bad, read)
    return ctx, bad, rd


class Patched(unittest.TestCase):
    """lanesections on; the split asks lane_context once, at lat = the thread's neighbour index (cell_of)."""

    def setUp(self):
        self.tl = threading.local()
        tl = self.tl

        def split(f, frame, fn):
            fn(float(getattr(tl, "i", 0)), 0.0)
            return f
        def from_arrays(layer, ar, name):
            # (patched once for the test, not per decode: two decodes side by side would restore each other's)
            script = self.script
            mode = script.mode
            s = Stub(3, (threading.get_ident(), mode, len(script.made)))
            if mode == "short_mark":
                s.__dict__["_bnge_short"] = [time.monotonic()]
            elif mode == "fallback_mark":
                s.__dict__["_bnge_fallback"] = time.monotonic()
            with script.lock:
                script.made.append(s)
            return s
        self.patches = [mock.patch.object(lanesections, "ON", True),
                        mock.patch.object(lanesections, "split", split),
                        mock.patch.object(mapcells, "cell_of", lambda lat, lon: owner_of(int(lat))),
                        mock.patch.object(mapgeom.Features, "from_arrays", staticmethod(from_arrays))]
        for p in self.patches:
            p.start()
        self.fresh()

    def fresh(self):
        """A new map data (an empty memo) and script."""
        self.script = Script()
        self.md = make_md(self.script)

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def run_decode(self, i=0, mode=""):
        self.tl.i = i
        return decode(self.md, self.script, mode)

    def kept(self):
        return self.md.__dict__.get("_lane_context") or {}

    def kept_srcs(self):
        return {ck[0]: v.src for ck, v in self.kept().items()}


class Short(Patched):
    def test_short_neighbour_read_not_kept_and_next_decode_reads_again(self):
        """A neighbour join read short (each way): the decode that read it is not complete (its own scope: as before)
        and says the same ctx / stand_in as before (its bytes); the memo keeps nothing; the next decode reads the
        neighbour again, clean, is complete, and that clean layer is the one kept."""
        own = str(owner_of(0))
        for mode in Script.MODES:
            with self.subTest(mode=mode):
                self.fresh()        # (one fresh memo a mode)
                ctx, bad, rd = self.run_decode(0, mode)
                if mode not in ("short_mark", "fallback_mark"):
                    self.assertFalse(rd.complete, "the fixture: the short read reached the decode's own scope")
                self.assertEqual((ctx, bad), ([(own, True)], []),
                                 "the decode's ctx / stand_in (its bytes) unchanged by the memo's rule")
                self.assertEqual(self.kept_srcs(), {}, "a neighbour read short kept in _lane_context")
                ctx2, bad2, rd2 = self.run_decode(0, "")
                self.assertEqual(self.script.reads, 2, "the next decode read the neighbour again")
                self.assertTrue(rd2.complete, "the next decode, clean, is complete")
                self.assertEqual((ctx2, bad2), ([(own, True)], []))
                self.assertEqual(list(self.kept_srcs().values())[0][1], "", "the clean layer is the one kept")

    def test_race_short_finishing_last_does_not_replace_clean(self):
        """Two decodes miss the memo together (both read the neighbour): one clean, one short. Whichever finishes
        last, the memo holds the clean one (before the fix: the short one when it finished last)."""
        for short_last in (True, False):
            with self.subTest(short_last=short_last):
                self.fresh()
                self.assertEqual(self.race(short_last), "", "the layer kept after the race")

    def race(self, short_last):
        both = threading.Barrier(2, timeout=10)
        first_done = threading.Event()
        roles = {}

        def hold():
            both.wait()                 # (both past the memo's miss)
            if roles[threading.get_ident()] == "last":
                first_done.wait(10)
        self.script.hold = hold
        errs, ctxs = [], {}

        def run(mode, role):
            roles[threading.get_ident()] = role
            try:
                ctxs[mode] = self.run_decode(0, mode)[:2]
            except Exception as e:      # pragma: no cover (reported below)
                errs.append(e)
            finally:
                if role == "first":
                    first_done.set()
        short, clean = ("last", "first") if short_last else ("first", "last")
        ts = [threading.Thread(target=run, args=("expires_osm", short)),
              threading.Thread(target=run, args=("", clean))]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        self.assertEqual(errs, [])
        self.assertEqual(self.script.reads, 2, "the fixture: both decodes read the neighbour")
        own = str(owner_of(0))
        self.assertEqual(ctxs, {m: ([(own, True)], []) for m in ("expires_osm", "")}, "the fixture: both joins made")
        srcs = list(self.kept_srcs().values())
        self.assertEqual(len(srcs), 1)
        return srcs[0][1]


class ProcessFault(Patched):
    def test_process_fault_meanwhile_does_not_block_a_whole_neighbour(self):
        """Codex r1 on 5073c5089 (P2): a fault of the process's (an unrelated background shard failure in another
        thread) while a whole neighbour is joined must not keep it out of the memo. 5073c5089 gated on
        revisit.saveable, which counts the process's faults: the neighbour was read again by the next decode, which
        (the shard source in cooldown meanwhile) got the stand-in join: the ramp mouth's geometry changed. Fails on
        5073c5089; on c48da644f (no gate) it passed."""
        own = str(owner_of(0))
        f0 = revisit.faults()
        ctx, bad, rd = self.run_decode(0, "orphan_lanes")
        self.assertGreater(revisit.faults(), f0, "the fixture: the other thread's fault was said")
        self.assertEqual((ctx, bad), ([(own, True)], []), "the decode's ctx / stand_in unchanged")
        self.assertEqual([v[1] for v in self.kept_srcs().values()], ["orphan_lanes"],
                         "the whole neighbour kept despite the process's fault meanwhile")
        ctx2, bad2, _rd2 = self.run_decode(0, "osm_standin")
        self.assertEqual(self.script.reads, 1, "the next decode served from the memo, not read again")
        self.assertEqual((ctx2, bad2), ([(own, True)], []), "the next decode: the whole neighbour, not a stand-in")

    def test_process_fault_and_a_short_read_still_not_kept(self):
        """(guard) a short read of this join's own is not kept, a process fault meanwhile or not."""
        self.script.mode = ""
        own = str(owner_of(0))

        def both(feats, key):
            t = threading.Thread(target=revisit.fault)
            t.start()
            t.join()
            revisit.expires(time.time() + TTL_S)
            return None
        self.md.lane_tags.join = both
        ctx, bad, rd = self.run_decode(0, "")
        self.assertEqual((ctx, bad), ([(own, True)], []))
        self.assertEqual(self.kept_srcs(), {})


class Controls(Patched):
    def test_clean_kept_and_served_from_memo(self):
        own = str(owner_of(0))
        ctx, bad, rd = self.run_decode(0, "")
        self.assertTrue(rd.complete)
        self.assertEqual((ctx, bad, self.script.reads), ([(own, True)], [], 1))
        self.assertEqual(list(self.kept()), [(own, "roads", "lt1", "osm1")], "the memo's key unchanged")
        ctx2, bad2, rd2 = self.run_decode(0, "")
        self.assertEqual(self.script.reads, 1, "the second ask served from the memo, no read")
        self.assertTrue(rd2.complete)
        self.assertEqual((ctx2, bad2), ([(own, True)], []))

    def test_a_neighbours_file_written_again_is_read_again(self):
        """Else a decode made from the old file was kept on disk under the new one's stamp, for every process."""
        self.run_decode(0, "")
        first = self.kept_srcs()
        self.script.stamp = "2 2"
        ctx, bad, _rd = self.run_decode(0, "")
        self.assertEqual((ctx, bad, self.script.reads), ([(str(owner_of(0)), True)], [], 2))
        self.assertNotEqual(self.kept_srcs(), first)
        self.assertEqual(len(self.kept()), 1, "the old one replaced, not kept beside it")
        self.run_decode(0, "")
        self.assertEqual(self.script.reads, 2)
        # (no file before the first read, which writes it: not read a second time)
        self.fresh()
        self.script.stamp = None
        self.md.layer_arrays, arrays = (lambda *a: (setattr(self.script, "stamp", "3 3"), arrays(*a))[1],
                                        self.md.layer_arrays)
        read = {}
        self.tl.i = 0
        decode(self.md, self.script, "", read)
        self.assertEqual(read, {str(owner_of(0)): "3 3"}, "the stamp of the file it read, for _dec_store")
        self.run_decode(0, "")
        self.assertEqual(self.script.reads, 1)

    def test_memory_bound_clean(self):
        """(a guard: passes before and after) the LRU cap and its order, clean reads only."""
        n = mapdata.LANE_CONTEXT_CELLS
        for i in range(n + 3):
            self.run_decode(i, "")
        self.run_decode(5, "")          # (a hit: moved to the end, not read again)
        self.run_decode(n + 3, "")      # (evicts the oldest: 3)
        self.assertEqual(self.script.reads, n + 4)
        got = [int(c.split("/")[1]) - 101 for c in self.kept_srcs()]
        self.assertEqual(got, [i for i in range(4, n + 3) if i != 5] + [5, n + 3])

    def test_short_reads_take_no_room(self):
        """Short reads between clean ones take no room in the memo (before the fix they did and evicted clean ones)."""
        n = mapdata.LANE_CONTEXT_CELLS
        for i in range(n + 3):
            self.run_decode(i, "")
            self.run_decode(1000 + i, "expires_osm")     # (short ones between: never kept, never evict)
        got = sorted(int(c.split("/")[1]) - 101 for c in self.kept_srcs())
        self.assertEqual(got, list(range(3, n + 3)), "the LRU cap and order unchanged")

    def test_orders_converge(self):
        """short-then-clean and clean-then-short end with the same memo (keys, the clean layer)."""
        out = []
        for order in (("expires_osm", ""), ("", "expires_osm")):
            self.fresh()
            for m in order:
                self.run_decode(0, m)
            out.append({ck: v.src[1] for ck, v in self.kept().items()})
        self.assertEqual(out[0], out[1])
        self.assertEqual(list(out[0].values()), [""])

    def test_concurrent_clean_asks(self):
        """Many decodes side by side over a few neighbours: no error, the cap held, every kept entry one the joins
        made and clean, every neighbour kept."""
        errs = []

        def run(j):
            try:
                for r in range(5):
                    self.run_decode((j + r) % 4, "")
            except Exception as e:      # pragma: no cover
                errs.append(e)
        ts = [threading.Thread(target=run, args=(j,)) for j in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        self.assertEqual(errs, [])
        kept = self.kept()
        self.assertEqual(sorted(ck[0] for ck in kept), sorted(str(owner_of(i)) for i in range(4)))
        made = {id(s) for s in self.script.made}
        self.assertTrue(all(id(v) in made and v.src[1] == "" for v in kept.values()))


if __name__ == "__main__":
    unittest.main()
