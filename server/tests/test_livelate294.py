"""tq294: a live road geotile's rebuild never waits in the late pool (earthd.LIVE_LATE, BNGE_LIVE_LATE=1: as 1.11.0).

The invariant enumerated here: which pool runs a live road geotile job enters no key and no kept byte (the road job
reads LateWork's kept copy first, blockworker._geo_content; a complete build is the same bytes either way; a short one
is never kept), so with the switch off no live job waits in the late pool, no tracker build slot is held by such a
wait, and every tile the mod lacks is built while the late pool never answers. The switch on brings back the 1.11.0
route (and its stall, reproduced). Scheduling only."""
import functools
import inspect
import itertools
import os
import subprocess
import sys
import threading
import time
import types
import unittest
from collections import OrderedDict
from concurrent.futures import Future
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, ".."), HERE]

import blockworker  # noqa: E402
import earthd  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import geotiles  # noqa: E402
import roads  # noqa: E402

LAT, LON = 40.7128, -74.0060
KEY = (100, 200)


class _Pool:
    """A pool that records its submits (no Mock: an unrestricted Mock fabricates any method the code probes)."""

    def __init__(self, name, answer=None):
        self.name, self.answer, self.calls = name, answer, []

    def submit(self, fn, *args, **kw):
        self.calls.append((fn, args, kw))
        f = Future()
        if self.answer is not None:
            f.set_result(self.answer(fn, args))
        return f


class _Late:
    def __init__(self):
        self.noted = []

    def note(self, gx, gy):
        self.noted.append((gx, gy))


def _server(late_pool=None, stale=(), short=(), road_answer=None, late=None, swap=False):
    anchor = types.SimpleNamespace(lat=40., lon=10., zooms=[15], frame=geodesy.EnuFrame(40., 10.), stale=stale,
                                   stale_missing=set(), short_geo=OrderedDict((k, True) for k in short),
                                   swap_gate=object() if swap else None)
    return types.SimpleNamespace(connections=[], anchors={1: anchor}, mapdata=object(),
                                 road_pool=_Pool("road", road_answer), late_pool=late_pool, late=late,
                                 geo_rules=lambda *_: (False, False, 0, None, None, 15), out_dir="o", vfs_dir="/s",
                                 sidewalks=False, near_visual="off", buildings=False, gas_stations=False,
                                 dej_on=False, towns_on=False, anchor_q=lambda a: 1 / 32,
                                 keep_fuel_pads=lambda *_: None)


def _run(server, key=KEY, res=None):
    """Server.build_roads_geo with result_running answering res at once; -> the pool it waited on."""
    seen = []

    def fake(fut, timeout, waited=None, *, abandon=None, pool=None, what=None):
        seen.append(pool)
        return res
    with mock.patch.object(earthd.poolsmod, "result_running", fake):
        earthd.Server.build_roads_geo(server, 1, *key)
    return seen[0]


class RoutingTableTest(unittest.TestCase):
    """All 32 rows of (tile in short_geo, anchor stale, LIVE_LATE, late pool present, a swap under way): the late pool
    iff short, not stale, a late pool, and LIVE_LATE or a swap (a swap's rebuilds keep 1.11.0's route: a road process
    replays its short plans for the skin and exact deck a swap withholds, Codex r294-livelate P2 #1); the arguments are
    those of a first build either way."""

    def test_all_rows(self):
        ref = _server()
        _run(ref)
        ref_args = ref.road_pool.calls[0][1]
        for short, stale, live_late, has_late, swap in itertools.product((False, True), repeat=5):
            with self.subTest(short=short, stale=stale, live_late=live_late, has_late=has_late, swap=swap), \
                    mock.patch.object(earthd, "LIVE_LATE", live_late):
                late = _Pool("late") if has_late else None
                s = _server(late_pool=late, stale=("old",) if stale else (), short=[KEY] if short else (), swap=swap)
                waited = _run(s)
                to_late = short and not stale and has_late and (live_late or swap)
                used = late if to_late else s.road_pool
                self.assertIs(waited, used)                 # (result_running and recycle use the pool that ran it)
                self.assertEqual(len(used.calls), 1)
                if late is not None and not to_late:
                    self.assertEqual(late.calls, [])
                if to_late:
                    self.assertEqual(s.road_pool.calls, [])
                fn, args, kw = used.calls[0]
                self.assertEqual(kw, {})
                self.assertEqual(args, ref_args)            # (same tuple in both branches, roads_geo's order)
                if to_late:
                    self.assertIsInstance(fn, functools.partial)
                    self.assertIs(fn.func, blockworker.retry_live)
                    self.assertEqual(fn.args, (blockworker.roads_geo,))
                elif stale:
                    self.assertIsInstance(fn, earthd.revisitmod.StaleJob)
                else:
                    self.assertIs(fn, blockworker.roads_geo)    # (exactly a first build's job)

    def test_default_is_off(self):
        self.assertFalse(earthd.LIVE_LATE)      # (the suite runs without BNGE_LIVE_LATE)

    def test_bookkeeping_and_latework_note_unchanged(self):
        """short_geo and LateWork's note behave the same whichever pool ran the job (=1 stays 1.11.0's)."""
        for live_late in (False, True):
            with self.subTest(live_late=live_late), mock.patch.object(earthd, "LIVE_LATE", live_late):
                late = _Late()
                s = _server(late_pool=_Pool("late"), short=[KEY], late=late)
                short = {"content": ("/v", 1, {"complete": False}, []), "skin": ("/x", {"complete": False})}
                _run(s, res=short)
                self.assertIn(KEY, s.anchors[1].short_geo)
                self.assertEqual(late.noted, [KEY])                 # (LateWork still told: it refines the content)
                _run(s, res={"content": ("/v", 1, {"complete": True}, []), "skin": ("/x", {"complete": True})})
                self.assertNotIn(KEY, s.anchors[1].short_geo)

    def test_the_test_pools_line_is_kept(self):
        src = inspect.getsource(earthd.Server.build_roads_geo)
        self.assertIn('pool = getattr(self, "late_pool", None) if (gx, gy) in pending and not st else None', src)
        self.assertIn('if not LIVE_LATE and getattr(anchor, "swap_gate", None) is None:', src)

    def test_swap_gate_spans_the_withholding(self):
        """The swap rule leans on stale_swap's order: swap_gate is set before the barrier clears anchor.stale and
        tr.swap_begin starts withholding short output, and it is cleared only in the finally after the mod's answer
        or the abort (so every rebuild a swap waits for sees it)."""
        src = inspect.getsource(earthd.Connection.stale_swap)
        gate = src.index("gate = anchor.swap_gate = asyncio.Event()")
        self.assertLess(gate, src.index("anchor.stale = ()"))
        self.assertLess(gate, src.index("tr.swap_begin(token"))
        fin = src.index("finally:\n            self.swap_token = None\n            anchor.swap_gate = None")
        self.assertLess(src.index("ok = await asyncio.wait_for(self.swap_done"), fin)
        self.assertLess(src.index("tr.swap_end(False)"), fin)
        self.assertEqual(src.count("anchor.swap_gate = None"), 1)


class EnvSwitchTest(unittest.TestCase):
    def test_env(self):
        code = "import earthd; print(earthd.LIVE_LATE)"
        for val, want in ((None, "False"), ("1", "True"), ("0", "False"), ("", "False")):
            env = {k: v for k, v in os.environ.items() if k != "BNGE_LIVE_LATE"}
            if val is not None:
                env["BNGE_LIVE_LATE"] = val
            r = subprocess.run([sys.executable, "-c", code], cwd=os.path.join(HERE, ".."), env=env,
                               capture_output=True, text=True, timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr[-1500:])
            self.assertEqual(r.stdout.strip().splitlines()[-1], want, val)


class _FakeTime:
    """roads' time module with monotonic on the harness clock (_built's retry deadlines)."""

    def __init__(self, h):
        self.h = h

    def monotonic(self):
        return self.h.t

    def __getattr__(self, name):
        return getattr(time, name)


class _Loop:
    def __init__(self, h):
        self.h = h

    def now(self):
        return self.h.t

    def run_in_executor(self, pool, job, aid, gx, gy, content, skin, make):
        return self.h.submit(aid, gx, gy, content, skin, make)


class _Never(Exception):
    pass


class Harness:
    """Real GeoTracker + the native scheduler (fast._ef.road_geo) + the real Server.build_roads_geo routing; the late
    pool never answers (a 1200 s late job ahead in its queue), road jobs answer at the next pose. Short tiles stay short
    (nothing ever kept by LateWork); every other tile builds complete."""

    STEP = 0.5          # s between poses (the mod's pose interval)

    def __init__(self, n_short=roads.BUILD_PER_POSE + 1, unsent_short=1):
        gx, gy = geotiles.tile_of(LAT, LON)
        self.frame = geodesy.EnuFrame(*geotiles.centre(gx, gy))
        nearby = sorted({(x, y) for x, y, _ in geotiles.tiles_near(self.frame, 0., 0., roads.SEND_M)},
                        key=lambda k: (abs(k[0] - gx) + abs(k[1] - gy), k))
        self.short = set(nearby[:n_short])                     # (sent short earlier: the nearest, ranked first)
        self.lacking = set(nearby[-3:])                        # (never sent)
        self.revisit = set(sorted(self.lacking)[:unsent_short])  # (unsent but in short_geo: dropped and revisited)
        self.always_short = self.short | self.revisit
        tr = self.tr = roads.GeoTracker()
        tr.aid, tr.frame = 1, self.frame
        tr.sent = set(nearby) - self.lacking
        tr.skins = set(tr.sent)
        tr.redo = set(self.short)
        tr.need = {(k, 1): {} for k in tr.sent}
        self.t = 1.0
        self.late_pool = _Pool("late")                         # (never answers)
        self.server = _server(late_pool=self.late_pool, short=sorted(self.always_short),
                              road_answer=self.road_result, late=_Late())
        self.server.anchors[1].lat, self.server.anchors[1].lon = LAT, LON
        self.conn = types.SimpleNamespace(s=types.SimpleNamespace(out_dir=None, roadstate=None), road_patch=False,
                                          sent_msgs=[], send=lambda m: None)
        self.due, self.never, self.road_builds = [], [], {}

    def road_result(self, fn, args):
        b = inspect.signature(blockworker.roads_geo).bind(*args).arguments
        k = (b["gx"], b["gy"])
        self.road_builds[k] = self.road_builds.get(k, 0) + 1
        ok = k not in self.always_short
        return {"content": ("/v/%d_%d" % k, 1, {"complete": ok, "h": int(ok)}, []) if b["content"] else None,
                "skin": ("/s/%d_%d" % k, {"complete": ok, "h": int(ok)}) if b["skin"] else None, "exact": {}}

    def submit(self, aid, gx, gy, content, skin, make):
        outer = Future()

        def fake(fut, timeout, waited=None, *, abandon=None, pool=None, what=None):
            if pool is self.late_pool:
                raise _Never()
            return fut.result()
        with mock.patch.object(earthd.poolsmod, "result_running", fake):
            try:
                res = earthd.Server.build_roads_geo(self.server, aid, gx, gy, content, skin, make)
            except _Never:
                self.never.append((gx, gy))
                return outer                    # (waits in the late queue for good)
        self.due.append((outer, res))
        return outer

    def run(self, poses):
        with mock.patch.object(roads, "time", _FakeTime(self)), mock.patch.object(roads, "_stuck_dump", lambda *_: None):
            for _ in range(poses):
                due, self.due = self.due, []
                for outer, res in due:          # (the road process answered since the last pose)
                    outer.set_result(res)
                self.tr.on_pose(self.conn, 1, 0., 0., _Loop(self), None, frame=self.frame)
                self.t += self.STEP
        return self


class NeverAnsweringLatePoolTest(unittest.TestCase):
    """600 poses (300 s) with a late pool that never answers."""

    POSES = 600

    def setUp(self):
        fast.require(588, "road_geo")

    def test_off_every_tile_the_mod_lacks_is_built(self):
        with mock.patch.object(earthd, "LIVE_LATE", False):
            h = Harness().run(self.POSES)
        self.assertEqual(h.late_pool.calls, [])                 # (no live job ever went there)
        self.assertEqual(h.never, [])
        self.assertTrue(h.lacking <= h.tr.sent)                 # (the revisited short one too: sent short)
        done, wanted = h.tr.progress()
        self.assertEqual(done, wanted)                          # (the loading line reaches its end)
        self.assertLessEqual(len(h.tr.building), roads.BUILD_PER_POSE)

    def test_off_lacking_tiles_start_within_the_first_poses(self):
        with mock.patch.object(earthd, "LIVE_LATE", False):
            h = Harness().run(4)
        self.assertTrue(h.lacking <= h.tr.sent, (h.lacking - h.tr.sent, h.road_builds))

    def test_on_reproduces_the_1_11_0_stall(self):
        with mock.patch.object(earthd, "LIVE_LATE", True):
            h = Harness().run(self.POSES)
        self.assertEqual(len(h.tr.building), roads.BUILD_PER_POSE)
        self.assertTrue(h.tr.building <= h.always_short)        # (every slot held by a late wait)
        self.assertFalse((h.lacking - h.revisit) <= h.tr.sent)  # (tiles the mod lacks never started)
        done, wanted = h.tr.progress()
        self.assertLess(done, wanted)

    def test_cpu_cost_short_rebuilds_bounded_by_the_backoff(self):
        """The price on a weak PC: tiles that stay short are rebuilt on the road pool under the unchanged back-off
        (short_retry_s 3, 6, .. 120 s): at most 7 builds of each in 300 s (1 first + 6 retries), then one per 120 s;
        complete tiles once."""
        with mock.patch.object(earthd, "LIVE_LATE", False):
            h = Harness(n_short=12).run(self.POSES)
        per_short = [h.road_builds.get(k, 0) for k in sorted(h.always_short)]
        acc, n = 0, 0       # (n: the retries whose waits add up to 300 s at most)
        while True:
            acc += roads.short_retry_s(n + 1)
            if acc > 300:
                break
            n += 1
        self.assertTrue(all(c <= n + 1 for c in per_short), (per_short, n))
        self.assertTrue(all(h.road_builds.get(k, 0) == 1 for k in h.lacking - h.always_short), h.road_builds)
        print(f"\n[tq294 cost] {len(per_short)} short tiles, 300 s: road builds per short tile {per_short} "
              f"(cap {n + 1}); total {sum(h.road_builds.values())} road builds", file=sys.stderr)


class ByteIdentityTest(unittest.TestCase):
    """The same geotile content, byte for byte, whichever route made it: a road process's first build, the late
    route's job (retry_live), and a road process reading the copy LateWork kept (prebuild_geo in a late process).
    One process: the code ids are the same (the 'forced equal id')."""

    def setUp(self):
        import test_regional_geotiles as rg
        self.rg = rg.RegionalGeoTest
        self.rg.setUp(self)
        self.addCleanup(blockworker._LATE.__setitem__, 0, blockworker._LATE[0])
        blockworker._s.late_reset = lambda: None

    def files(self, folder):
        return {p.name: p.read_bytes() for p in sorted(Path(folder).iterdir()) if p.is_file()}

    def build(self, folder, cache, late_route=False, kept_only=False):
        blockworker._s.cache_dir = str(self.root / cache)
        folder = self.root / folder
        folder.mkdir()
        args = (self.gx, self.gy, 15, str(folder), '/test', True, False, False, False, 0., None, 'FR', self.profile)
        if kept_only:
            with mock.patch.object(blockworker, '_tile_parts', side_effect=AssertionError('must read the kept copy')):
                blockworker._geo_content(*args)
        elif late_route:
            blockworker.retry_live(blockworker._geo_content, *args)
        else:
            blockworker._geo_content(*args)
        return self.files(folder)

    def test_identical_bytes(self):
        road = self.build("road", "cacheA")
        late = self.build("late", "cacheB", late_route=True)
        kept = self.build("kept", "cacheB", kept_only=True)
        blockworker._s.cache_dir = str(self.root / "cacheC")
        blockworker._LATE[0] = True                 # (LateWork's build in a late process)
        scratch = self.root / "scratch"
        k = blockworker.prebuild_geo(self.gx, self.gy, 15, str(scratch), True, False, False, False, 0., None, 'FR',
                                     pole_profile=self.profile)
        blockworker._LATE[0] = False
        self.assertIsNotNone(k)
        from_latework = self.build("lw", "cacheC", kept_only=True)
        self.assertTrue(road)
        self.assertEqual(sorted(road), sorted(late))
        for name in road:
            self.assertEqual(road[name], late[name], name)
            self.assertEqual(road[name], kept[name], name)
            self.assertEqual(road[name], from_latework[name], name)


if __name__ == "__main__":
    unittest.main()
