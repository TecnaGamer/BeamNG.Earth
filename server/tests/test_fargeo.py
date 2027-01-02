"""Far geotiles (phase 2, .claude/work/geotiles_plan.md): far buildings (geotiles.FAR_Z: the road geotiles' grid), the
skyline and far bridges (geotiles.SKY_Z / BRIDGE_Z squares) built once per tile in its own frame, kept by the mod across
rebases.

- the slab kernel (earthfast.bridge_slabs): the box mode is buildings' old _bridge_slab (the anchor tiles'); the
  geotile mode splits a square's slabs into a piece per road geotile, each segment in exactly one;
- the trackers (vegetation.Tracker geo): far buildings come as whole skyline squares, the skyline only where none of
  theirs are; a scripted 15 km rebase builds and sends no far content again (0 jobs, 0 mod loads), the anchor trackers
  every tile again;
- the protocol constants agree with roads.lua (FAR_GEO, SKY_UNIT = 2 ** (FAR_Z - SKY_Z));
- with the map data cache (~/.cache/beamng-earth): the same far geotiles from two anchors 15 km apart are byte-identical
  (each built after the anchor's own tiles warmed its process); one ownership rule by geotile key: no building in two
  far tiles, none of a road geotile's in another key's far tile, and the mod's rule (a far tile hidden once its road
  geotile shows its own) shows each building of a square once, whichever road geotiles are in.
"""
import hashlib
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import buildings  # noqa: E402
import geodesy  # noqa: E402
import geotiles  # noqa: E402

LAT, LON = 39.2834, -76.5934
BRIDGE_LAT, BRIDGE_LON = 39.2617, -76.611        # (Baltimore's Hanover Street bridge: a square with far bridge pieces)
from geo_test_cache import SOURCE, work_cache

HAVE_DATA = os.path.isdir(os.path.join(SOURCE, "mapdata")) and os.environ.get("BNGE_FARGEO_REAL", "1") != "0"
ROADS_LUA = Path(__file__).resolve().parents[2] / "mod/beamng_earth/lua/ge/extensions/beamngEarth/roads.lua"


def east(lat, lon, km):
    return geodesy.EnuFrame(lat, lon + km * 1000.0 / (111320.0 * math.cos(math.radians(lat))))


class SlabKernelTest(unittest.TestCase):
    def parts(self, frame, n=12, seed=5):
        rng = np.random.default_rng(seed)
        out = []
        for _ in range(n):
            k = int(rng.integers(2, 40))
            xy = np.cumsum(rng.normal(0, 25, (k, 2)), 0) + rng.uniform(-500, 500, 2)
            out.append((xy, rng.uniform(5, 40, k), float(rng.uniform(6, 30))))
        return out

    def test_pieces_partition_the_square(self):
        gx, gy = geotiles.tile_of(LAT, LON, geotiles.BRIDGE_Z)
        tile = geotiles.geobox(gx, gy, geotiles.BRIDGE_Z)
        parts = self.parts(tile.frame)
        x0, y0 = tile.box[:2]
        pieces = buildings.bridge_slabs(parts, (x0, y0), owners=(tile.frame, geotiles.FAR_Z, tile.z, gx, gy))
        self.assertGreater(len(pieces), 3)
        # every segment whose midpoint lies in the square: in exactly one piece (4 quads, 16 vertices), its own
        mids = np.concatenate([(p[0][:-1] + p[0][1:]) / 2 for p in parts])
        own = tile.owns(mids[:, 0], mids[:, 1])
        self.assertEqual(sum(len(m[0]) for m in pieces.values()), 16 * int(own.sum()))
        children = set(geotiles.children(gx, gy, tile.z, geotiles.FAR_Z))
        for (kx, ky), m in pieces.items():
            self.assertIn((kx, ky), children)
            P = m[0] + [x0, y0, 0.0]
            # (a segment's top quad: its left and right ends; their mean is the centre line's midpoint)
            seg_mid = (P[0::16, :2] + P[1::16, :2] + P[2::16, :2] + P[3::16, :2]) / 4
            la, lo, _h = geotiles.world_to_geodetic(tile.frame, np.c_[seg_mid, np.zeros(len(seg_mid))])
            tx, ty = geotiles.tile_of(la, lo, geotiles.FAR_Z)
            self.assertTrue(((tx == kx) & (ty == ky)).all(), "each segment in its midpoint's road geotile")
            self.assertEqual(m[2].shape[1], 3)
            self.assertEqual(int(m[2].max()) + 1, len(m[0]))
            self.assertTrue((m[5][:, 3] == 255).all())

    def test_box_mode(self):
        f = geodesy.EnuFrame(LAT, LON)
        parts = self.parts(f, seed=9)
        one = buildings.bridge_slabs(parts, (0.0, 0.0), box=(0.0, 0.0, 256.0, 256.0))
        mids = np.concatenate([(p[0][:-1] + p[0][1:]) / 2 for p in parts])
        n = int(((mids[:, 0] >= 0) & (mids[:, 0] < 256) & (mids[:, 1] >= 0) & (mids[:, 1] < 256)).sum())
        got = one.get(None)
        self.assertGreater(n, 0)
        self.assertEqual(len(got[0]) if got else 0, 16 * n, "the box's segments: 4 quads each")


    # a closed loop of deck (no end on the ground: roads.deck_heights knows no height for it) beside normal bridges
    def test_part_without_heights_is_left_out(self):
        import roads
        a = np.linspace(0.0, 2 * np.pi, 25)
        ring = np.c_[np.cos(a), np.sin(a)] * 30.0
        ring[-1] = ring[0]
        halves = [ring[:13], ring[12:]]
        ends = lambda p: np.zeros(len(p))       # noqa: E731
        for loop in ([ring], halves):
            for z in roads.deck_heights(loop, ends):
                self.assertTrue(np.isnan(z).all(), "the loop's heights")
        loop = [(xy, z, 8.0) for xy, z in zip(halves, roads.deck_heights(halves, ends))]
        gx, gy = geotiles.tile_of(LAT, LON, geotiles.BRIDGE_Z)
        tile = geotiles.geobox(gx, gy, geotiles.BRIDGE_Z)
        good = self.parts(tile.frame)
        x0, y0, _, _ = tile.box
        for kw in (dict(owners=(tile.frame, geotiles.FAR_Z, geotiles.BRIDGE_Z, gx, gy)), dict(box=(-500, -500, 500, 500))):
            self.assertEqual(buildings.bridge_slabs(loop, (x0, y0), **kw), {})
            want = buildings.bridge_slabs(good, (x0, y0), **kw)
            got = buildings.bridge_slabs([loop[0], *good[:5], loop[1], *good[5:]], (x0, y0), **kw)
            self.assertTrue(want)
            self.assertEqual(sorted(got, key=str), sorted(want, key=str))
            with tempfile.TemporaryDirectory() as d:
                for k in want:
                    for i in (0, 1, 2, 3, 5):
                        self.assertEqual(np.asarray(got[k][i]).tobytes(), np.asarray(want[k][i]).tobytes())
                    files = []
                    for name, m in (("got", got[k]), ("want", want[k])):
                        buildings.write(os.path.join(d, name + ".cdae"), m)     # (NaN: ValueError here before)
                        files.append(Path(d, name + ".cdae").read_bytes())
                    self.assertEqual(files[0], files[1])


class Loop:
    def __init__(self):
        self.futs = []

    def run_in_executor(self, pool, fn, *args):
        f = pool.submit(fn, *args)
        self.futs.append(f)
        return f


class Conn:
    def __init__(self):
        self.msgs, self.lock = [], threading.Lock()

    def send(self, m):
        with self.lock:
            self.msgs.append(m)


class TrackerTest(unittest.TestCase):
    """The far geotiles' trackers as earthd.Connection.make_far_trackers makes them, driven like the mod's poses."""

    def trackers(self, geo):
        import types
        import earthd
        c = types.SimpleNamespace(bldfar=None, bldsky=None, brfar=None, building_scale=1.0)
        earthd.Connection.make_far_trackers(c, geo)
        return c

    def drive(self, trs, frames, builds):
        from concurrent.futures import wait
        loop, conn = Loop(), Conn()
        counts = []
        for aid, f in frames:
            n0 = len(builds)
            x, y, _ = f.geodetic_to_enu(LAT, LON, 0.0)
            for _ in range(400):
                for kind, tr, build in trs:
                    tr.on_pose(conn, aid, float(x), float(y), loop, build(aid), frame=f)
                wait(loop.futs)
                if all(not tr.building and all(k in tr.sent for k in tr.car) for _k, tr, _b in trs):
                    break
            counts.append(len(builds) - n0)
        for _k, tr, _b in trs:
            tr.close()
        return counts, conn.msgs

    def test_rebase_builds_and_sends_no_far_content(self):
        builds, lock = [], threading.Lock()

        def geo(kind):
            def mk(_aid):
                def build(gx, gy):
                    with lock:
                        builds.append((kind, gx, gy))
                    z = {"bldfar": geotiles.FAR_Z, "bldsky": geotiles.SKY_Z, "brfar": geotiles.BRIDGE_Z}[kind]
                    return f"/x/{kind}.json", 1, geotiles.centre(gx, gy, z), 0.0, {}
                return build
            return mk

        def anchor(kind):
            def mk(_aid):
                def build(aid, tx, ty):
                    with lock:
                        builds.append((kind, aid, tx, ty))
                    return f"/x/{kind}.json", 1
                return build
            return mk
        a, b = east(LAT, LON, -15.0), geodesy.EnuFrame(LAT, LON)
        t = self.trackers(True)
        trs = [(k, getattr(t, k), geo(k)) for k in ("bldfar", "bldsky", "brfar")]
        n, msgs = self.drive(trs, [(1, a), (2, b)], builds)
        first = [m for m in msgs if m["type"].endswith("_tile")]
        by = {k: [m for m in first if m["type"] == f"{k}_tile"] for k in ("bldfar", "bldsky", "brfar")}
        self.assertGreater(n[0], 150)
        self.assertEqual(n[1], 0, "after the rebase: no far content built again")
        m0 = len(first)
        self.assertEqual(len([m for m in msgs if m["type"].endswith("_tile")]), m0, "... nor sent (0 mod loads)")
        # far buildings in the road geotiles' grid, whole skyline squares; the skyline only where none of theirs are
        far = {tuple(map(int, m["key"][4:].split("_"))) for m in by["bldfar"]}
        self.assertTrue(all(m["key"].startswith("g17_") for m in by["bldfar"]))
        self.assertTrue(all(m["key"].startswith("g15_") for m in by["bldsky"] + by["brfar"]))
        squares = {geotiles.parent(x, y, geotiles.FAR_Z, geotiles.SKY_Z) for x, y in far}
        for sq in squares:
            self.assertLessEqual(set(geotiles.children(*sq, geotiles.SKY_Z, geotiles.FAR_Z)), far, "whole squares")
        sky = {tuple(map(int, m["key"][4:].split("_"))) for m in by["bldsky"]}
        self.assertFalse(sky & squares, "no skyline tile over a far buildings square")
        self.assertTrue(all("frame" in m and "pivot" in m for m in first))
        # the anchor trackers: every tile again
        builds.clear()
        t = self.trackers(False)
        trs = [(k, getattr(t, k), anchor(k)) for k in ("bldfar", "bldsky", "brfar")]
        old, _ = self.drive(trs, [(1, a), (2, b)], builds)
        self.assertGreater(old[1], 150)
        kinds = {k: sum(1 for j in builds if j[0] == k and j[1] == 2) for k in ("bldfar", "bldsky", "brfar")}
        print(f"\nscripted rebase (15 km): far jobs before {n[0]} / after {n[1]} (geotiles: "
              f"{len(by['bldfar'])} far buildings, {len(by['bldsky'])} skyline, {len(by['brfar'])} far bridge squares); "
              f"anchor tiles {old[0]} / after {old[1]} ({kinds})")


    def test_packs_past_the_inner_reach(self):
        """hello.farPack (buildings.PACK_*): the road geotiles' far tiles only in squares within PACK_INNER_M (whole),
        a pack per square past it out to the far reach, none of a square with far tiles; the inner reach past the road
        tiles' drop distance (a pack's square never holds a road geotile showing its own buildings)."""
        import types
        import earthd
        import roads as roadsmod
        self.assertGreater(buildings.PACK_INNER_M, roadsmod.DROP_M)
        builds, lock = [], threading.Lock()

        def geo(kind):
            def mk(_aid):
                def build(gx, gy):
                    with lock:
                        builds.append((kind, gx, gy))
                    z = {"bldfar": geotiles.FAR_Z, "bldpack": geotiles.SKY_Z, "bldsky": geotiles.SKY_Z}[kind]
                    return f"/x/{kind}.json", 1, geotiles.centre(gx, gy, z), 0.0, {}
                return build
            return mk
        c = types.SimpleNamespace(bldfar=None, bldsky=None, brfar=None, bldpack=None, building_scale=1.0, far_pack=True)
        earthd.Connection.make_far_trackers(c, True)
        self.assertIsNotNone(c.bldpack)
        self.assertEqual(c.bldfar.send_m, min(buildings.FAR_SEND_M, buildings.PACK_INNER_M))
        self.assertEqual(c.bldpack.send_m, buildings.FAR_SEND_M)
        trs = [(k, getattr(c, k), geo(k)) for k in ("bldfar", "bldpack")]
        _n, msgs = self.drive(trs, [(1, geodesy.EnuFrame(LAT, LON))], builds)
        far = {tuple(map(int, m["key"][4:].split("_"))) for m in msgs if m["type"] == "bldfar_tile"}
        packs = {tuple(map(int, m["key"][4:].split("_"))) for m in msgs if m["type"] == "bldpack_tile"}
        squares = {geotiles.parent(x, y, geotiles.FAR_Z, geotiles.SKY_Z) for x, y in far}
        self.assertTrue(packs and squares, "both far tiles and packs")
        self.assertFalse(packs & squares, "no pack over a square with far tiles")
        for sq in squares:
            self.assertLessEqual(set(geotiles.children(*sq, geotiles.SKY_Z, geotiles.FAR_Z)), far, "whole squares")
        print(f"\npacks: {len(far)} far tiles in {len(squares)} squares + {len(packs)} packs "
              f"(without packs: about {len(far) + 16 * len(packs)} far tiles)")
        # off (no hello.farPack): no pack tracker, the far tiles out to the far reach
        c2 = types.SimpleNamespace(bldfar=None, bldsky=None, brfar=None, bldpack=None, building_scale=1.0)
        earthd.Connection.make_far_trackers(c2, True)
        self.assertIsNone(c2.bldpack)
        self.assertEqual(c2.bldfar.send_m, buildings.FAR_SEND_M)
        c2.bldfar.close()


def _crash(_n):
    os._exit(11)


class LeftOutTest(unittest.TestCase):
    """vegetation.Tracker and tiles whose builds keep failing: left out for a while after FAIL_TRIES failures, the others
    go on, then tried again; the network's errors never count."""

    def setUp(self):
        import vegetation
        self.v, self.now = vegetation, [100.0]
        quiet = logging.NullHandler()       # (the tracebacks of the failures made here)
        vegetation.log.addHandler(quiet)
        self.addCleanup(vegetation.log.removeHandler, quiet)
        p = mock.patch.object(vegetation, "time", types.SimpleNamespace(
            monotonic=lambda: self.now[0], perf_counter=time.perf_counter, time=time.time))
        p.start()
        self.addCleanup(p.stop)
        self.frame = geodesy.EnuFrame(LAT, LON)
        self.asks, self.bad, self.error = [], set(), lambda: ValueError("cannot convert float NaN to integer")
        self.passed = threading.Event()

    def tracker(self, geo=True):
        """A far bridges' tracker (two at once, nearest first)."""
        t = self.v.Tracker(3000.0, 3500.0, 2, "brfar", geo=geo, **(dict(z=geotiles.BRIDGE_Z) if geo else {}))
        self.addCleanup(t.close)
        return t

    def build(self, *k):
        self.passed.wait(30.0)
        self.asks.append(k[-2:])
        if k[-2:] in self.bad:
            raise self.error()
        return ("/x/b.json", 1) if len(k) == 3 else ("/x/b.json", 1, geotiles.centre(*k, geotiles.BRIDGE_Z), 0.0, {})

    def drive(self, tr, conn, seconds, step=0.5, at=(0.0, 0.0), aid=1):
        """Poses every step s of the clock."""
        for _ in range(round(seconds / step)):
            # The real event loop finishes each tracker callback before the next
            # pose. A completed Future can still be running its callbacks, and
            # the tracker removes a key from building before recording failure.
            loop = Loop()
            self.passed.clear()
            tr.on_pose(conn, aid, *at, loop, self.build, frame=self.frame)
            finished = []
            for f in loop.futs:
                done = threading.Event()
                f.add_done_callback(lambda _, event=done: event.set())
                finished.append(done)
            self.passed.set()
            for done in finished:
                self.assertTrue(done.wait(30.0), "tracker completion callback timed out")
            self.assertFalse(tr.building)
            self.now[0] += step

    def nearest(self, n, geo=True):
        self.drive(self.tracker(geo), Conn(), 60.0)
        got, self.asks = self.asks[:n], []
        return got

    @staticmethod
    def tiles(conn):
        return [m["key"] for m in conn.msgs if m["type"] == "brfar_tile"]

    def test_the_others_go_on_and_it_is_tried_again(self):
        for geo in (True, False):
            with self.subTest(geo=geo):
                self.bad, self.asks = set(), []
                self.bad = set(self.nearest(2, geo))
                tr, conn = self.tracker(geo), Conn()
                with self.assertLogs("earthd.vegetation", "WARNING") as said:
                    self.drive(tr, conn, 50.0, step=0.1)
                want = len(tr.car)
                self.assertGreater(want, 20)
                self.assertEqual(len(self.tiles(conn)), want - 2, "every other tile sent, nothing for the two")
                self.assertEqual(tr.progress(), (want, want), "what waits for these goes on")
                self.assertEqual(len(said.records), 2)
                n = len(self.asks)
                self.drive(tr, conn, 100.0)             # (tried again once after 60 s, then not for 120)
                self.assertEqual(sorted(self.asks[n:]), sorted(self.bad))
                self.assertEqual(len(self.tiles(conn)), want - 2)
                self.bad = set()
                self.drive(tr, conn, 100.0)             # (it works now)
                self.assertEqual(len(set(self.tiles(conn))), want)
                self.assertFalse(tr.fails or tr.redo)

    def test_a_brief_error_leaves_nothing_out(self):
        self.bad = set(self.nearest(2))
        tr, conn = self.tracker(), Conn()
        self.drive(tr, conn, 5.0, step=0.05)
        self.assertFalse(self.bad & tr.sent)
        self.bad = set()
        self.drive(tr, conn, 20.0)
        self.assertEqual(len(self.tiles(conn)), len(tr.car))
        self.assertFalse(tr.fails)

    def test_the_network_and_jobs_that_never_ran_do_not_count(self):
        from concurrent.futures import CancelledError
        import netfetch
        import pools
        self.bad = set(self.nearest(1))
        for make in (lambda: netfetch.FetchFailed("503"), pools.Abandoned, netfetch.RequestCancelled, MemoryError,
                     lambda: pools.NeverRan("far job cancelled with its pool"), CancelledError):
            self.error, self.asks = make, []
            tr = self.tracker()
            self.drive(tr, Conn(), 60.0)
            self.assertEqual(self.asks.count(*self.bad), 120)
            self.assertFalse(tr.fails or self.bad & tr.sent)

    def test_a_tile_that_kills_its_worker_is_left_out(self):
        """A real pool: the nearest tile's job ends its process every time; the others come all the same."""
        import multiprocessing
        import pools
        self.bad = set(self.nearest(1))
        bad, = self.bad
        with mock.patch.object(pools, "RESPAWN_S", 0.0), mock.patch.object(pools.log, "warning"):
            pool = pools.RespawningPool("far test", 2, mp_context=multiprocessing.get_context("spawn"))
            self.addCleanup(pool.shutdown, wait=False, cancel_futures=True)

            def build(*k):
                self.passed.wait(30.0)
                self.asks.append(k)
                pool.submit(_crash if k == bad else abs, 1).result(60)
                return "/x/b.json", 1, geotiles.centre(*k, geotiles.BRIDGE_Z), 0.0, {}
            tr, conn = self.tracker(), Conn()
            with mock.patch.object(self, "build", build):
                self.drive(tr, conn, 50.0, step=1.0)        # (its companion of the time left out too, for a while)
                self.assertIn(bad, tr.sent)
                self.assertLessEqual(self.asks.count(bad), 2 * self.v.FAIL_TRIES)
                self.assertGreaterEqual(len(self.tiles(conn)), len(tr.car) - 2)
                self.drive(tr, conn, 60.0, step=1.0)
        self.assertEqual(len(set(self.tiles(conn))), len(tr.car) - 1, "every other one")

    def test_dropped_or_started_afresh(self):
        self.bad = set(self.nearest(1))
        k, = self.bad
        tr, conn = self.tracker(), Conn()

        def tries(**kw):
            self.asks = []
            self.drive(tr, conn, 25.0, **kw)
            return self.asks.count(k)
        first = tries()
        self.assertGreaterEqual(first, self.v.FAIL_TRIES)
        self.assertEqual(tries(aid=2), 0, "a rebase: a geotile's content has no anchor")
        self.assertEqual(tries(at=(20000.0, 0.0)), 0)
        self.assertNotIn(k, tr.sent)
        self.assertNotIn(k, tr.fails)
        self.assertEqual(tries(), first, "back there")
        tr.forget()
        self.assertEqual(tries(), first, "the mod's level started again")
        tr.drop_all(conn)
        self.assertFalse(tr.fails)
        self.assertEqual(tries(), first)

    def test_a_tile_the_mod_has_stays(self):
        """Asked for again (redo_all) and failing: the mod keeps the one it has, no drop, no message."""
        tr, conn = self.tracker(), Conn()
        self.drive(tr, conn, 40.0)
        self.bad = {next(iter(tr.sent))}
        n = len(conn.msgs)
        tr.redo_all()
        self.drive(tr, conn, 40.0)
        self.assertLessEqual(self.bad, tr.sent)
        self.assertFalse(tr.redo)
        self.assertNotIn(geotiles.key(*next(iter(self.bad)), geotiles.BRIDGE_Z), [m["key"] for m in conn.msgs[n:]])


class FarFirstTest(unittest.TestCase):
    def test_least_urgent_wait_for_the_first_far_field(self):
        """earthd.Connection.far_first_pending: after a teleport the packs, skyline and far bridges wait for the place's
        far field (far_done after the commit), at most FAR_FIRST_HOLD_S; none before any teleport."""
        import time
        import types
        import earthd
        c = types.SimpleNamespace()
        self.assertFalse(earthd.Connection.far_first_pending(c), "no teleport yet")
        c.anchor_at = time.monotonic()
        self.assertTrue(earthd.Connection.far_first_pending(c), "teleported, far field not done")
        c.far_done_at = c.anchor_at - 1.0
        self.assertTrue(earthd.Connection.far_first_pending(c), "a far_done of the place before")
        c.far_done_at = c.anchor_at + 0.5
        self.assertFalse(earthd.Connection.far_first_pending(c), "its far field done")
        c.far_done_at, c.anchor_at = 0.0, time.monotonic() - earthd.FAR_FIRST_HOLD_S - 1
        self.assertFalse(earthd.Connection.far_first_pending(c), "held at most FAR_FIRST_HOLD_S")


class AgreementTest(unittest.TestCase):
    def test_constants(self):
        src = ROADS_LUA.read_text()
        self.assertEqual(int(re.search(r"^M\.FAR_GEO = (\d+)", src, re.M).group(1)), buildings.FAR_GEO)
        self.assertEqual(int(re.search(r"^M\.FAR_PACK = (\d+)", src, re.M).group(1)), buildings.FAR_PACK)
        self.assertEqual(int(re.search(r"^M\.SKY_UNIT = (\d+)", src, re.M).group(1)), buildings.SKY_UNIT)
        self.assertEqual(2 ** (geotiles.FAR_Z - geotiles.SKY_Z), buildings.SKY_UNIT)
        self.assertEqual(geotiles.FAR_Z, geotiles.Z, "far buildings in the road geotiles' own grid")


@unittest.skipUnless(HAVE_DATA, "the map data cache (~/.cache/beamng-earth)")
class RealDataTest(unittest.TestCase):
    def test_content_identical_from_two_anchors(self):
        """The far geotiles at Fells Point (far buildings, skyline) and at the Hanover Street bridge (far bridges), each
        built after a session's anchor tiles warmed the process: for an anchor at the place and one 15 km east, every
        file byte for byte the same."""
        here = os.path.dirname(os.path.abspath(__file__))
        tmp = tempfile.mkdtemp(prefix="fargeo_")
        try:
            lon_b = LON + 15000.0 / (111320.0 * math.cos(math.radians(LAT)))
            outs = []
            for i, (alat, alon) in enumerate(((LAT, LON), (LAT, lon_b))):
                with work_cache() as cache:
                    r = subprocess.run([sys.executable, os.path.join(here, "fargeo_content.py"), os.path.join(tmp, str(i)),
                                        str(LAT), str(LON), str(BRIDGE_LAT), str(BRIDGE_LON), str(alat), str(alon)],
                                       env=dict(os.environ, BNGE_GEO_WORK_CACHE=cache), capture_output=True, text=True, timeout=1200)
                self.assertEqual(r.returncode, 0, r.stderr[-2000:])
                outs.append(r.stdout)
            self.assertTrue(outs[0].strip(), "content written")
            for pre in ("bf_", "bs_", "bb_"):
                self.assertIn(pre, outs[0])
            self.assertEqual(outs[0], outs[1])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_one_owner_per_building(self):
        import blockworker as bw
        import revisit
        # (both put back after: left off, every later test in the run had no revisit cache, and test_grading /
        # test_plancache / test_revisit failed in the full suite only)
        import railways
        import roadz
        self.addCleanup(setattr, revisit, "ON", revisit.ON)
        # (_State sets the measured road heights' provider: left set, test_grading's far-apart points read a cell more
        # in the full suite only, 31 of 30)
        self.addCleanup(setattr, roadz, "PROVIDER", roadz.PROVIDER)
        self.addCleanup(setattr, revisit, "CACHE_DIR", revisit.CACHE_DIR)      # (_State points it at CACHE)
        self.addCleanup(setattr, railways, "COARSE_AT", railways.COARSE_AT)
        self.addCleanup(setattr, bw, "_s", getattr(bw, "_s", None))
        revisit.ON = False
        copy = work_cache()
        cache = copy.__enter__()
        self.addCleanup(copy.__exit__, None, None, None)
        bw._s = bw._State(cache, True, True, True, True, True, bw.AIRPORTS_POINTER, True)
        raw = lambda la, lo: bw.ground(None, la, lo, bw._s.dem.sample(la, lo, 15))     # noqa: E731
        sx, sy = geotiles.tile_of(LAT, LON, geotiles.SKY_Z)
        keys = geotiles.children(sx, sy, geotiles.SKY_Z, geotiles.FAR_Z)
        far = {}
        for k in keys:
            t = geotiles.geobox(*k)
            items, _lamps, _box = buildings.far_items(t.frame, t, None, bw._s.md, raw)
            far[k] = {s.seed for s, _a, _b in items}
        seen = {}
        for k, ids in far.items():
            for i in ids:
                self.assertNotIn(i, seen, f"a building in two far tiles: {seen.get(i)} and {k}")
                seen[i] = k
        self.assertGreater(len(seen), 500, "Fells Point's square: its buildings")
        # the road geotiles' own (their content's selection): each of theirs in no other key's far tile
        near = {}
        for k in keys[5:7]:
            t = geotiles.geobox(*k)
            items, _custom = buildings.road_tile_items(t.frame, t, None, bw._s.md, raw)
            near[k] = {s.seed for s, _a, _b in items}
            for i in near[k]:
                self.assertIn(seen.get(i, k), (k,), "a road geotile's building in another key's far tile")
            both = len(near[k] & far[k]) / max(1, len(near[k]))
            self.assertGreater(both, 0.95, f"near and far {k}: the same buildings ({both:.3f})")
        # the mod's rule over the square with two road geotiles in: every building shown once (near K's where K is in,
        # else far K's)
        shown = {}
        for k in keys:
            for i in (near[k] if k in near else far[k]):
                shown[i] = shown.get(i, 0) + 1
        self.assertEqual(max(shown.values()), 1, "no building shown twice at the near / far seam")


if __name__ == "__main__":
    unittest.main()
