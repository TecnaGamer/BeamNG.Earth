"""Places the player is likely to go to, loaded ahead (preload.py; earthd preload_place; the user, 2026-11-11: "sub second
world gen, even with clear cashe"): hover / pick / start, all of the preloader's state on the event loop; the scenarios of
the reviews of bc332f34 driven step by step (a manual executor: each blocking part ends when the test says so)."""
import asyncio
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402
import preload  # noqa: E402


def dev_fake():
    calls = {"dem": [], "warm": []}

    class Dem:
        def keys_around(self, lat, lon, reach, zoom):
            return [(zoom, int(lat * 100), int(lon * 100))]

        def prefetch(self, keys):
            calls["dem"].append(keys)
            return len(keys), False

    def warm_place(spot, x, y, radius=None, kind="demand"):
        calls["warm"].append((round(spot.frame.lat0, 5), round(spot.frame.lon0, 5), x, y) +
                             ((radius, kind) if radius is not None else ()))
        return 7

    class Imagery:
        def render(self, frame, x0, y0, size, px, pending):
            calls.setdefault("photo", []).append(px)
    s = SimpleNamespace(dem=Dem(), mapdata=object(), warm_place=warm_place, imagery=Imagery(),
                        near_visual="detail", layout=SimpleNamespace(block=1024))
    return SimpleNamespace(s=s), calls


class DevPreloadTest(unittest.TestCase):
    """BNE_PRELOAD=off: a pick's preload as before the redesign, a hover nothing."""

    def setUp(self):
        self._was = earthd.PRELOAD
        earthd.PRELOAD = False
        self.addCleanup(setattr, earthd, "PRELOAD", self._was)

    def test_a_pick_as_before_a_hover_nothing(self):
        conn, calls = dev_fake()
        preload_place = earthd.Connection.preload_place
        preload_place(conn, {"type": "preload_place", "lat": 40.7116, "lon": -74.0127, "hover": True})
        self.assertFalse(hasattr(conn, "_preload"), "a hover: nothing")
        preload_place(conn, {"type": "preload_place", "lat": 40.7116, "lon": -74.0127})
        t0 = time.time()
        while conn._preload["busy"] and time.time() - t0 < 5:
            time.sleep(0.01)
        self.assertEqual(len(calls["dem"]), 1)
        self.assertEqual(calls["warm"], [(40.7116, -74.0127, 0.0, 0.0)])
        self.assertEqual(calls["photo"], [earthd.QUICK_BASE_PX, earthd.BASE_PX])
        preload_place(conn, {"lat": 40.71161, "lon": -74.01271})      # (the same spot again: nothing new)
        while conn._preload["busy"] and time.time() - t0 < 5:
            time.sleep(0.01)
        self.assertEqual(len(calls["warm"]), 1)

    def test_pick_during_worker_exit_is_drained_even_after_error(self):
        """A pick made during the worker's last work, or between its last look for one and its going idle, is that
        worker's too, also when the work before failed (GitHub #2007)."""
        pick = earthd.Connection.preload_place_dev

        class Gate:
            """The worker's lock: `before` runs once, just before the lock is taken."""
            def __init__(self):
                self.lock, self.before = threading.Lock(), None

            def __enter__(self):
                before, self.before = self.before, None
                if before is not None:
                    before()
                self.lock.acquire()

            def __exit__(self, *exc):
                self.lock.release()

        for when in ("at work", "going idle"):
            for fail in (False, True):
                with self.subTest(when=when, fail=fail), mock.patch.object(earthd.threading, "Thread") as thread:
                    conn, calls = dev_fake()
                    conn._preload_lock = gate = Gate()
                    fetch = conn.s.dem.prefetch

                    def second():
                        self.assertTrue(conn._preload["busy"], "the first worker still counts as at work")
                        pick(conn, {"lat": 3.0, "lon": 4.0})

                    def prefetch(keys):
                        done = fetch(keys)
                        if len(calls["dem"]) == 1:
                            if when == "at work":
                                second()
                            else:
                                gate.before = second
                            if fail:
                                raise OSError("first place failed")
                        return done
                    conn.s.dem.prefetch = prefetch
                    pick(conn, {"lat": 1.0, "lon": 2.0})
                    thread.call_args.kwargs["target"]()
                    self.assertEqual([keys[0][1:] for keys in calls["dem"]], [(100, 200), (300, 400)])
                    self.assertEqual(calls["warm"][-1], (3.0, 4.0, 0.0, 0.0))
                    self.assertFalse(conn._preload["busy"])
                    self.assertIsNone(conn._preload["next"])
                    thread.assert_called_once()
                    pick(conn, {"lat": 5.0, "lon": 6.0})
                    self.assertEqual(thread.call_count, 2, "idle again: the next pick starts a worker")


class ManualExecutor:
    """An executor whose jobs run only when the test says (step): the interleavings are the test's."""

    def __init__(self):
        self.jobs = []          # (fn name, fn, args, concurrent future)

    def submit(self, fn, *args):
        import concurrent.futures
        f = concurrent.futures.Future()
        self.jobs.append((getattr(fn, "__name__", str(fn)), fn, args, f))
        return f

    def step(self):
        """Runs the oldest waiting job; returns its name."""
        name, fn, args, f = self.jobs.pop(0)
        try:
            f.set_result(fn(*args))
        except Exception as e:
            f.set_exception(e)
        return name

    def shutdown(self, wait=True):
        pass


class FakeServer:
    def __init__(self):
        self.calls = []
        self.next_aid = 7
        self.abandoned = set()
        self.dem = SimpleNamespace(keys_around=lambda la, lo, r, z: [(z, la, lo)], prefetch=self._dem)
        self.mapdata = object()
        self.imagery = SimpleNamespace(render=self._render)
        self.near_visual = "detail"
        self.models = []

    def _dem(self, keys):
        self.calls.append(("dem", keys[0][1]))
        return len(keys), False

    def _render(self, frame, x0, y0, size, px, pending):
        self.calls.append(("photo", px))

    def decisions_prefetch(self, lat, lon):
        self.calls.append(("decisions", lat))

    def models_prefetch(self, lat, lon):
        self.models.append(lat)

    def warm_place(self, spot, x, y, radius=None, kind="demand"):
        self.calls.append(("cells", round(spot.frame.lat0, 4), radius, kind))
        return 5

    def alloc_anchor_id(self):
        self.next_aid += 1
        return self.next_aid - 1

    def plan_first(self, anchor, cx, cy):
        self.calls.append(("plan", anchor.id, anchor.lat))
        return 3

    def set_abandoned(self, add=(), remove=()):
        self.abandoned.update(add)
        self.abandoned.difference_update(remove)


FELLS = (39.2833, -76.5935)
NYC = (40.7116, -74.0127)


class PreloaderTest(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.close_loop)
        self.ex = ManualExecutor()
        self.s = FakeServer()
        self.pl = self.make(self.s)

    def close_loop(self):
        pending = [t for t in asyncio.all_tasks(self.loop) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        self.loop.close()

    def make(self, s, ex=None):
        return preload.Preloader(s, executor=ex or self.ex, sharing=lambda: True, render_px=(512, 2048),
                                 dem_zoom=lambda la: 15, dem_reach=600.0)

    def spin(self, n=6):
        """The loop runs its ready callbacks (a job's coroutine up to its next part)."""
        async def go():
            for _ in range(n):
                await asyncio.sleep(0)
        self.loop.run_until_complete(go())

    def on_loop(self, fn, *a):
        async def go():
            return fn(*a)
        return self.loop.run_until_complete(go())

    def run_all(self, ex=None):
        ex = ex or self.ex
        while True:
            self.spin()
            if not ex.jobs:
                break
            ex.step()
        self.spin()

    def test_hover_then_pick_then_the_same_again(self):
        self.on_loop(self.pl.request, *NYC, "hover")
        self.run_all()
        self.assertEqual([c[0] for c in self.s.calls], ["decisions", "dem", "cells"])
        self.assertEqual(self.s.calls[-1][2:], (preload.HOVER_M, "prefetch"), "a hover: the near cells, prefetch")
        self.assertEqual(self.s.models, [], "a hover: nobody asked for its 3dmr models")
        self.on_loop(self.pl.request, *NYC, "hover")
        self.run_all()
        self.assertEqual(len(self.s.calls), 3, "the same hover again: nothing")
        self.on_loop(self.pl.request, *NYC, "pick")
        self.run_all()
        self.assertEqual([c[0] for c in self.s.calls[3:]], ["decisions", "dem", "cells", "photo", "photo"])
        self.assertEqual(self.s.calls[5][2:], (None, "demand"))
        self.assertEqual(self.s.models, [NYC[0]])

    def test_the_cells_files_first_in_batches(self):
        self.s.prefetch_place = lambda spot, x, y, radius=None, rings=False, wanted=None: (
            self.s.calls.append(("files", radius, rings)) or 9)
        self.on_loop(self.pl.request, *NYC, "hover")
        self.run_all()
        self.assertEqual([c[0] for c in self.s.calls], ["decisions", "dem", "files", "cells"])
        self.assertEqual(self.s.calls[2], ("files", preload.HOVER_M, False))
        self.on_loop(self.pl.request, *NYC, "pick")
        self.run_all()
        self.assertEqual([c[0] for c in self.s.calls[4:]],
                         ["decisions", "dem", "files", "files", "cells", "photo", "photo"])
        self.assertEqual(self.s.calls[6:8], [("files", None, False), ("files", None, True)])

    def test_another_place_asked_for_does_not_wait_for_the_rings(self):
        self.s.prefetch_place = lambda spot, x, y, radius=None, rings=False, wanted=None: (
            self.s.calls.append(("files", rings)) or 1)
        self.on_loop(self.pl.request, *NYC, "pick")
        while ("files", False) not in self.s.calls:
            self.spin()
            self.ex.step()
        self.on_loop(self.pl.request, *FELLS, "pick")
        self.run_all()
        self.assertEqual([c for c in self.s.calls if c[0] == "files"],
                         [("files", False), ("files", False), ("files", True)])

    def test_back_to_a_place_whose_preload_was_stopped(self):
        """The pointer on A, on B, on A again before A's batch ends: A is done after all, not B."""
        got = []

        def files(spot, x, y, radius=None, rings=False, wanted=None):
            if not got:                     # (between two batches)
                self.on_loop(self.pl.request, *FELLS, "hover")
                self.on_loop(self.pl.request, *NYC, "hover")
            got.append((round(spot.frame.lat0, 3), wanted()))
            return 1
        self.s.prefetch_place = files
        self.on_loop(self.pl.request, *NYC, "hover")
        self.run_all()
        self.assertEqual(got, [(round(NYC[0], 3), False), (round(NYC[0], 3), True)])
        self.assertEqual([c[0] for c in self.s.calls].count("cells"), 1)

    def test_a_part_under_way_hears_that_its_place_is_no_longer_wanted(self):
        asked = []

        def files(spot, x, y, radius=None, rings=False, wanted=None):
            asked.append(wanted())
            self.on_loop(self.pl.teleport, *FELLS)      # (between two batches)
            asked.append(wanted())
            return 1
        self.s.prefetch_place = files
        self.on_loop(self.pl.request, *NYC, "pick")
        self.run_all()
        self.assertEqual(asked, [True, False], "asked once: the rings were not begun")
        self.assertNotIn("cells", [c[0] for c in self.s.calls])

    def test_start_plans_recorded_and_handed_out_on_the_loop(self):
        self.on_loop(self.pl.request, *FELLS, "start")
        self.spin()
        self.assertEqual(self.ex.step(), "decisions_prefetch")
        self.spin()
        self.assertIn(("plan", 7, FELLS[0]), self.s.calls, "handed out on the loop, after the decisions")
        self.assertEqual(self.pl.plans, [(7, FELLS)])
        self.run_all()
        self.on_loop(self.pl.teleport, FELLS[0] + 0.001, FELLS[1])      # (the teleport goes there: kept)
        self.assertEqual(self.s.abandoned, set())
        self.on_loop(self.pl.teleport, *NYC)                             # (elsewhere later: dropped)
        self.assertEqual(self.s.abandoned, {7})
        self.assertEqual(self.pl.plans, [])

    # --- the first scenario: a teleport between the job taking its place and recording what it does -----------
    def test_a_teleport_before_the_job_starts_or_between_its_parts(self):
        def both():                                     # (the teleport before the job's coroutine ran at all)
            self.pl.request(*FELLS, "start")
            self.pl.teleport(*NYC)
        self.on_loop(both)
        self.run_all()
        self.assertEqual(self.s.calls, [], "nothing done, nothing planned")
        self.on_loop(self.pl.request, *FELLS, "start")
        self.spin()
        self.assertEqual(self.ex.jobs[0][0], "decisions_prefetch")
        self.on_loop(self.pl.teleport, *NYC)            # (while its first part runs on the thread)
        self.run_all()
        self.assertEqual([c[0] for c in self.s.calls], ["decisions"], "the part that ran, then nothing")
        self.assertEqual(self.pl.plans, [], "no plans handed out after the teleport")
        self.assertEqual(self.s.abandoned, set())

    def test_a_teleport_after_the_hand_out_abandons_the_plans(self):
        self.on_loop(self.pl.request, *FELLS, "start")
        self.spin()
        self.ex.step()                                   # (decisions; then the plans, on the loop)
        self.spin()
        self.assertEqual(self.pl.plans, [(7, FELLS)])
        self.on_loop(self.pl.teleport, *NYC)            # (while the elevation part runs)
        self.run_all()
        self.assertEqual(self.s.abandoned, {7})
        self.assertNotIn("cells", [c[0] for c in self.s.calls], "stopped after the part that was running")

    def test_a_preload_of_another_place_supersedes_and_drops_the_plans(self):
        self.on_loop(self.pl.request, *FELLS, "start")
        self.spin()
        self.ex.step()
        self.spin()
        self.on_loop(self.pl.request, *NYC, "hover")
        self.assertEqual(self.s.abandoned, {7}, "the plans of a place 300 km away dropped at once")
        self.run_all()
        self.assertEqual(self.s.calls[-1][:2], ("cells", round(NYC[0], 4)), "then the new place's")
        # a preload of the same place (a pick of it) keeps them
        ex2, s2 = ManualExecutor(), FakeServer()
        pl2 = self.make(s2, ex2)
        self.on_loop(pl2.request, *FELLS, "start")
        self.spin()
        ex2.step()
        self.spin()
        self.on_loop(pl2.request, FELLS[0] + 0.0005, FELLS[1], "pick")
        self.run_all(ex2)
        self.assertEqual(s2.abandoned, set())
        self.assertEqual(pl2.plans, [(7, FELLS)])

    # --- the third: the start place read after a teleport or a shutdown ----------------------------------------
    def test_the_start_place_dropped_when_a_teleport_or_close_comes_first(self):
        def read(_d):
            return FELLS[0], FELLS[1], "test"
        for late in ("teleport", "close", None):
            ex, s = ManualExecutor(), FakeServer()
            pl = self.make(s, ex)
            task = self.loop.create_task(pl.start_place("/user", read))
            self.spin()
            self.assertEqual(ex.jobs[0][0], "read")
            if late == "teleport":
                self.on_loop(pl.teleport, *NYC)
            elif late == "close":
                pl.close()
            ex.step()                                    # (the files read, after it)
            got = self.loop.run_until_complete(task)
            self.spin()
            if late is None:
                self.assertEqual(got[:2], FELLS)
                self.assertEqual(ex.jobs[0][0], "decisions_prefetch", "the start place preloaded")
            else:
                self.assertIsNone(got, late)
                self.assertEqual(ex.jobs, [], late)
                self.assertEqual(s.calls, [], late)

    def test_a_first_start_preloads_the_mods_default_place(self):
        import startplace
        with tempfile.TemporaryDirectory() as d:        # (nothing saved: the default reader)
            task = self.loop.create_task(self.pl.start_place(d))
            self.spin()
            self.assertEqual(self.ex.step(), "preload_point")
            self.assertEqual(self.loop.run_until_complete(task)[:2], startplace.DEFAULT)
        self.run_all()
        self.assertIn(("decisions", startplace.DEFAULT[0]), self.s.calls)

    def test_closed_takes_nothing(self):
        self.pl.close()
        self.assertIsNone(self.on_loop(self.pl.request, *NYC, "pick"))

    def test_queued_upgrades_preserve_handles_and_drain_only_the_latest(self):
        def queue():
            hover = self.pl.request(*NYC, "hover")
            self.assertIsNone(self.pl.request(*NYC, "hover"))
            pick = self.pl.request(*NYC, "pick")
            self.assertTrue(hover.dead)
            self.assertIs(self.pl.queued, pick)
            self.assertIsNone(self.pl.request(*NYC, "hover"))
            return pick
        pick = self.on_loop(queue)
        self.assertIs(self.pl.job, pick)
        self.run_all()
        self.assertFalse(pick.dead)
        self.assertEqual(pick.done, {"dem": 1, "cells": 5, "photos": [512, 2048]})
        again = self.on_loop(self.pl.request, *NYC, "hover")
        self.run_all()
        self.assertEqual(again.done, {})
        self.assertEqual(self.pl.last, (*NYC, "pick"))
        self.assertEqual(len(self.s.calls), 5)

    def test_plan_batch_retries_in_order_keeping_near_anchors(self):
        plans = [(9, FELLS), (10, NYC), (7, FELLS), (4, NYC)]
        self.pl.plans = plans
        calls = []

        def publish(add):
            calls.append(add)
            return len(calls) > 1

        self.s.set_abandoned = publish
        self.pl.teleport(*NYC)
        self.assertIs(self.pl.plans, plans)
        self.pl.teleport(*NYC)
        self.assertEqual(self.pl.plans, [plans[1], plans[3]])
        self.pl.close()
        self.assertEqual(self.pl.plans, [])
        self.assertEqual(calls, [[9, 7], [9, 7], [10, 4]])

    def test_strict_distance_boundaries(self):
        import math
        self.assertFalse(preload.same((0., 0.), (preload.SAME_DEG, 0.)))
        self.assertTrue(preload.same((0., 0.), (math.nextafter(preload.SAME_DEG, 0.), 0.)))
        dy = preload.CANCEL_M / 111320.
        self.assertFalse(preload.far((dy, 0., "pick"), (0., 0.)))
        # The first representable step still rounds to exactly 3000 m.
        dy = math.nextafter(dy, math.inf)
        self.assertFalse(preload.far((dy, 0.), (0., 0.)))
        self.assertTrue(preload.far((math.nextafter(dy, math.inf), 0.), (0., 0.)))

    def test_stale_native_queue_is_rejected(self):
        from unittest.mock import patch
        import fast
        with patch.object(fast._ef, "PRELOAD_QUEUE_ABI", 0):
            for distance in (preload.same, preload.far):    # (the check is at the first native call)
                with self.assertRaisesRegex(fast.NativeMissing, "PRELOAD_QUEUE_ABI"):
                    distance(FELLS, NYC)


class AbandonedWriterTest(unittest.TestCase):
    """The second scenario: the teleports' and the preloads' abandonments at once through the one writer, a temporary
    file of each write's own: the file is always whole and ends with every anchor."""

    def test_concurrent_abandonments_keep_the_file_whole(self):
        with tempfile.TemporaryDirectory() as d:
            s = SimpleNamespace(out_dir=d, abandoned=set())
            s.write_abandoned = lambda: earthd.Server.write_abandoned(s)
            path = os.path.join(d, earthd.blockworker.ABANDONED_FILE)
            bad = []
            stop = threading.Event()

            def reader():
                while not stop.is_set():
                    try:
                        with open(path, encoding="utf-8") as f:
                            json.load(f)
                    except FileNotFoundError:
                        pass
                    except ValueError as e:
                        bad.append(e)

            def writer(base):
                for i in range(200):
                    earthd.Server.set_abandoned(s, add=[base + i])
            r = threading.Thread(target=reader)
            r.start()
            ws = [threading.Thread(target=writer, args=(k * 1000,)) for k in range(6)]
            for w in ws:
                w.start()
            for w in ws:
                w.join()
            stop.set()
            r.join()
            self.assertEqual(bad, [], "never a part of the file")
            with open(path, encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)), 1200, "every anchor in the end")
            self.assertEqual([n for n in os.listdir(d) if n.endswith(".tmp")], [], "no temporary file left")
            earthd.Server.set_abandoned(s, remove=[0, 1000])
            with open(path, encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)), 1198)


class AbandonedPublicationTest(unittest.TestCase):
    """Windows: a worker reading the file holds the server's rename off (a sharing violation). The list stays dirty
    and its latest version lands once the reader lets go, every anchor in it; the readers try again too."""

    def server(self, d):
        s = SimpleNamespace(out_dir=d, abandoned=set())
        s.write_abandoned = lambda: earthd.Server.write_abandoned(s)
        return s

    def test_a_held_reader_delays_the_list_never_loses_it(self):
        from unittest import mock
        real = os.replace
        left = {"n": 6}

        def held(src, dst):
            if left["n"] > 0:
                left["n"] -= 1
                raise PermissionError(13, "the file is in use by another process")
            return real(src, dst)
        with tempfile.TemporaryDirectory() as d, mock.patch("earthd.os.replace", side_effect=held):
            s = self.server(d)
            path = os.path.join(d, earthd.blockworker.ABANDONED_FILE)
            self.assertFalse(earthd.Server.set_abandoned(s, add=[1]), "not landed yet")
            self.assertFalse(earthd.Server.set_abandoned(s, add=[2]))     # (meanwhile: the latest list lands)
            t0 = time.time()
            while time.time() - t0 < 5:
                try:
                    with open(path, encoding="utf-8") as f:
                        if json.load(f) == [1, 2]:
                            break
                except (OSError, ValueError):
                    pass
                time.sleep(0.01)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), [1, 2], "every anchor, once the reader let go")
            self.assertEqual(left["n"], 0)
            while s.__dict__.get("_abandon_retrying") and time.time() - t0 < 5:
                time.sleep(0.01)
            self.assertFalse(s.__dict__.get("_abandon_dirty"))
            self.assertEqual([n for n in os.listdir(d) if n.endswith(".tmp")], [], "no temporary file left")
            self.assertTrue(earthd.Server.set_abandoned(s, add=[3]), "a free file: at once")

    def test_the_workers_read_again_and_keep_the_last_list(self):
        from unittest import mock
        bw = earthd.blockworker
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, bw.ABANDONED_FILE)
            with open(path, "w") as f:
                json.dump([5], f)
            real = open
            left = {"n": 2}

            def flaky(p, *a, **k):
                if p == path and left["n"] > 0:
                    left["n"] -= 1
                    raise PermissionError(13, "in use")
                return real(p, *a, **k)
            with mock.patch("builtins.open", side_effect=flaky):
                self.assertTrue(bw.abandoned(d, 5), "read again after two sharing violations")
            os.utime(path, ns=(time.time_ns(), time.time_ns() + 10 ** 9))   # (changed: read again ...)
            with mock.patch("builtins.open", side_effect=PermissionError(13, "in use")):
                self.assertTrue(bw.abandoned(d, 5), "... unreadable now: the list last read")


class PreloaderPublicationTest(unittest.TestCase):
    def test_plans_tracked_until_their_abandonment_landed(self):
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        s = FakeServer()
        landed = {"ok": False}

        def set_abandoned(add=(), remove=()):
            s.abandoned.update(add)
            return landed["ok"]
        s.set_abandoned = set_abandoned
        pl = preload.Preloader(s, executor=ManualExecutor())
        pl.plans = [(7, FELLS)]
        pl.teleport(*NYC)
        self.assertEqual(pl.plans, [(7, FELLS)], "not landed: still tracked")
        landed["ok"] = True
        pl.teleport(*NYC)
        self.assertEqual(pl.plans, [])


class ShutdownTest(unittest.TestCase):
    def test_shutdown_while_a_part_is_blocked(self):
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        s = FakeServer()
        gate = threading.Event()
        started = threading.Event()

        def stuck(keys):                    # (an elevation download that does not come back)
            started.set()
            gate.wait(10)
            return 1, False
        s.dem = SimpleNamespace(keys_around=lambda la, lo, r, z: [(z, la, lo)], prefetch=stuck)
        pl = preload.Preloader(s, sharing=lambda: True, dem_zoom=lambda la: 15)     # (its real daemon executor)

        async def go():
            pl.request(*FELLS, "start")
            for _ in range(200):
                if started.is_set():
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(started.is_set())
            t0 = time.monotonic()
            box["task"] = pl.task
            await pl.shutdown(timeout=0.3)
            return time.monotonic() - t0
        box = {}
        took = loop.run_until_complete(go())
        self.assertLess(took, 2.0, "bounded: the blocked part left to its thread")
        self.assertEqual(s.abandoned, {7}, "its plans abandoned")
        self.assertTrue(pl.ex.thread.daemon, "a daemon thread: never holds the exit")
        self.assertIsNone(pl.request(*NYC, "pick"), "closed")
        gate.set()
        loop.run_until_complete(asyncio.wait([box["task"]], timeout=2))     # (the job sees it is closed and ends)
        self.assertTrue(box["task"].done())
        pl.ex.thread.join(2)
        self.assertFalse(pl.ex.thread.is_alive(), "its thread ends once the part does")
        self.assertNotIn("cells", [c[0] for c in s.calls], "nothing after the blocked part")

    def test_shutdown_waits_for_a_short_part(self):
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        s = FakeServer()
        pl = preload.Preloader(s, dem_zoom=lambda la: 15)

        async def go():
            pl.request(*NYC, "hover")
            await asyncio.sleep(0)
            await pl.shutdown(timeout=5.0)
        loop.run_until_complete(go())
        self.assertIsNone(pl.task)
        self.assertLessEqual(len(s.calls), 1, "stopped after the part that was running")


class ConnectionTest(unittest.TestCase):
    def test_messages_reach_the_preloader(self):
        was = earthd.PRELOAD
        earthd.PRELOAD = True
        self.addCleanup(setattr, earthd, "PRELOAD", was)
        got = []
        pl = SimpleNamespace(request=lambda la, lo, mode: got.append((la, lo, mode)))
        conn = SimpleNamespace(s=SimpleNamespace(preloader=lambda: pl))
        earthd.Connection.preload_place(conn, {"lat": 40.7, "lon": 362.0, "hover": True})
        earthd.Connection.preload_place(conn, {"lat": 40.7, "lon": 2.0})
        earthd.Connection.preload_place(conn, {"lat": "x", "lon": 2.0})
        earthd.Connection.preload_place(conn, {"lat": 95.0, "lon": 2.0})
        self.assertEqual([(round(a, 3), round(b, 3), m) for a, b, m in got], [(40.7, 2.0, "hover"), (40.7, 2.0, "pick")])


class ModelsPrefetchTest(unittest.TestCase):
    """Server.models_prefetch: one early 3dmr fetch at a time, the newest place wins, nothing of it on the caller's thread."""

    def server(self, **kw):
        s = SimpleNamespace(buildings=True, net=SimpleNamespace(offline_flag=False), out_dir="/nowhere/temp/x", **kw)
        s._models_ahead = lambda: earthd.Server._models_ahead(s)
        return s, lambda lat, lon: earthd.Server.models_prefetch(s, lat, lon)

    def test_newest_wins_one_at_a_time(self):
        s, ask = self.server()
        began, go, seen, threads = threading.Semaphore(0), threading.Event(), [], set()
        running, most = [0], [0]

        def near(lat, lon, cache_dir, wanted):
            running[0] += 1
            most[0] = max(most[0], running[0])
            threads.add(threading.current_thread().name)
            self.assertTrue(wanted())
            began.release()
            go.wait(10)
            seen.append((lat, wanted()))
            running[0] -= 1
            return 1
        with mock.patch("threedmr.prefetch_near", side_effect=near), \
                mock.patch("threedmr.enabled", side_effect=lambda: threads.add(threading.current_thread().name) or True):
            ask(48.1, 2.1)
            self.assertTrue(began.acquire(timeout=30))
            for lat in (10.1, 20.1, 30.1):
                ask(lat, 2.1)
            go.set()
            end = time.monotonic() + 30
            while s._models_busy and time.monotonic() < end:
                time.sleep(0.01)
            self.assertEqual(seen, [(48.1, False), (30.1, True)])
            ask(40.1, 2.1)              # (idle again: a new thread)
            while s._models_busy and time.monotonic() < end:
                time.sleep(0.01)
        self.assertEqual(seen[2:], [(40.1, True)])
        self.assertEqual((most[0], threads), (1, {"3dmr-place"}))

    def test_off_offline_and_a_failure(self):
        s, ask = self.server()
        with mock.patch("threedmr.prefetch_near", side_effect=RuntimeError("x")) as near:
            s.net.offline_flag = True
            ask(1.0, 2.0)
            self.assertNotIn("_models_busy", s.__dict__)
            s.net.offline_flag = False
            for enabled in (False, True):
                with mock.patch("threedmr.enabled", return_value=enabled):
                    ask(1.0, 2.0)
                    end = time.monotonic() + 30
                    while s._models_busy and time.monotonic() < end:
                        time.sleep(0.01)
                self.assertFalse(s._models_busy)
                self.assertEqual(near.call_count, int(enabled))

    def test_the_look_ahead_asks_nothing_offline_or_without_buildings(self):
        import threedmr
        any_use = AssertionError("a request")
        for offline, buildings, asks in ((True, True, 0), (False, False, 0), (True, False, 0), (False, True, 1)):
            with self.subTest(offline=offline, buildings=buildings), tempfile.TemporaryDirectory() as d, \
                    mock.patch.object(threedmr, "_run_dirs", {}), mock.patch.object(threedmr, "_region_backoff", {}), \
                    mock.patch("threedmr.enabled", return_value=True), \
                    mock.patch("threedmr._curl_fetch", side_effect=any_use) as curl, \
                    mock.patch("threedmr._urllib_fetch", side_effect=OSError("x") if asks else any_use) as asked:
                s = SimpleNamespace(root=d, out_dir=d + "/x", buildings=buildings,
                                    net=SimpleNamespace(offline_flag=offline))
                a = earthd.make_models_ahead(s)
                a.look(48.1, 2.1)
                a.look(10.1, 2.1)
                if not asks:
                    earthd.Server.models_prefetch(s, 48.1, 2.1)
                    self.assertNotIn("_models_busy", s.__dict__)
                    self.assertFalse(a.running)
                    self.assertIsNone(a.at)
                for t in threading.enumerate():
                    if t.name == "3dmr-ahead":
                        t.join(30)
                (self.assertGreater if asks else self.assertEqual)(asked.call_count, 0)
                curl.assert_not_called()
                self.assertTrue(threedmr._live(d), "the road tiles do not ask OpenStreetMap themselves")

    def test_no_look_ahead_with_the_models_off(self):
        with mock.patch("threedmr.enabled", return_value=False), mock.patch("threedmr.Ahead") as made:
            self.assertIsNone(earthd.make_models_ahead(SimpleNamespace(root="/nowhere")))
            made.assert_not_called()


class AnchorIdTest(unittest.TestCase):
    def test_ids_are_never_shared(self):
        s = SimpleNamespace(_next_anchor=1)
        got = []

        def take():
            mine = [earthd.Server.alloc_anchor_id(s) for _ in range(2000)]
            got.extend(mine)
        ts = [threading.Thread(target=take) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(got), 16000)
        self.assertEqual(len(set(got)), 16000, "every id once")
        self.assertEqual(s._next_anchor, 16001)


class StartPlaceTest(unittest.TestCase):
    def test_the_level_starts_place(self):
        import startplace
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(startplace.start_point(d), "nothing saved yet")
            self.assertIsNone(startplace.start_point(None))
            os.makedirs(os.path.join(d, "settings", "cloud"))
            with open(os.path.join(d, "settings", "beamngearth_places.json"), "w") as f:     # (Linux: lower case)
                json.dump({"places": [{"id": 3, "lat": 39.28, "lon": -76.59, "name": "Fells"}],
                           "recent": [{"lat": 36.6, "lon": -118.17}]}, f)
            self.assertEqual(startplace.start_point(d)[:2], (36.6, -118.17), "the newest recent place")
            with open(os.path.join(d, "settings", "beamngEarth_lastpos.json"), "w") as f:
                json.dump({"lat": 40.7426, "lon": -73.993}, f)
            self.assertEqual(startplace.start_point(d)[:2], (40.7426, -73.993), "where the car was last")
            gs = os.path.join(d, "settings", "cloud", "game-state.json")
            with open(gs, "w") as f:
                json.dump({"levels": {"beamng_earth": {"defaultSpawnPointName": "bne_place_3"}}}, f)
            self.assertEqual(startplace.start_point(d)[:2], (39.28, -76.59), "the level select's place")
            with open(gs, "w") as f:
                json.dump({"levels": {"beamng_earth": {"defaultSpawnPointName": "bne_random"}}}, f)
            self.assertIsNone(startplace.start_point(d), "a random start: unknown here")
            with open(os.path.join(d, "settings", "beamngEarth_lastpos.json"), "w") as f:
                f.write("{broken")
            with open(gs, "w") as f:
                json.dump({"levels": {}}, f)
            self.assertEqual(startplace.start_point(d)[:2], (36.6, -118.17), "a broken file: the next one")
            with open(os.path.join(d, "settings", "beamngEarth_lastpos.json"), "w") as f:
                f.write('{"lat": 40.7426, "lon": -73.993, "pad": "' + "x" * startplace.MAX_BYTES + '"}')
            self.assertEqual(startplace.start_point(d)[:2], (36.6, -118.17), "an oversized file: not read")
            with open(os.path.join(d, "settings", "beamngEarth_lastpos.json"), "w") as f:
                f.write('{"lat": 4' + "0" * 400 + ', "lon": -73.993}')     # (past float's range: no OverflowError)
            self.assertEqual(startplace.start_point(d)[:2], (36.6, -118.17), "a lat past float: the next one")

    def test_the_mods_default_start_when_nothing_is_saved(self):
        import startplace
        want = startplace.DEFAULT + ("the mod's default start",)
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(startplace.preload_point(d), want)
            self.assertIsNone(startplace.preload_point(None))
            self.assertIsNone(startplace.preload_point(os.path.join(d, "no such folder")))
            os.makedirs(os.path.join(d, "settings", "cloud"))
            gs = os.path.join(d, "settings", "cloud", "game-state.json")
            with open(gs, "w") as f:
                json.dump({"levels": {"beamng_earth": {"defaultSpawnPointName": "bne_random"}}}, f)
            self.assertIsNone(startplace.preload_point(d), "a random start: unknown here")
            with open(gs, "w") as f:
                json.dump({"levels": {"beamng_earth": {"defaultSpawnPointName": "spawn_default"}}}, f)
            self.assertEqual(startplace.preload_point(d), want)
            self.assertIsNone(startplace.start_point(d), "the elevation session's choice: no place")
            with open(os.path.join(d, "settings", "beamngEarth_lastpos.json"), "w") as f:
                json.dump({"lat": 40.7426, "lon": -73.993}, f)
            self.assertEqual(startplace.preload_point(d), startplace.start_point(d))

    def test_the_default_start_is_the_mods(self):
        import startplace
        core = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "mod", "beamng_earth", "lua", "ge",
                            "extensions", "beamngEarth", "core.lua")
        with open(core, encoding="utf-8") as f:
            m = re.search(r"^local DEFAULT_LAT, DEFAULT_LON = (\S+), (\S+)", f.read(), re.M)
        self.assertEqual((float(m[1]), float(m[2])), startplace.DEFAULT)


if __name__ == "__main__":
    unittest.main()
