"""The far field after PRs #2438, #2442 and #2447 against the code they replaced: the bulk restore's chunks and
callbacks (farrestore.py runs them, FarRestorePlan decides), the horizon's distance, extent and radius (sight.rs) and the
build pump (earthd._pump_far, the decisions in farstate/build.rs). The same calls in the same order, the same errors.
PR #2441's single precision deltas: test_port2125.

RECORDED holds the answers of the old code: the server and the native module 739 of commit 1967ddd51, where Rust called
back into Python for all of it. To make them again, unpack that commit somewhere and give its folder to this file:
    python3 -B server/tests/test_farwaits_port.py --recorded OLD
It imports only that folder's modules and prints the table. Nothing here reads a file, a clock or the network."""
import asyncio
import logging
import math
import pprint
import random
import sys
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve()
OLD = sys.argv[2] if sys.argv[1:2] == ["--recorded"] else None      # (the old code's folder)
ROOT = Path(OLD) if OLD else HERE.parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]
import numpy as np  # noqa: E402
import fast  # noqa: E402

ABIS = ("FAR_RESTORE_ABI", "FAR_SIGHT_ABI", "FAR_PUMP_ABI")
# (a module of 743 without them: the tests run, and fail)
needs_743 = unittest.skipIf(getattr(fast._ef, "VERSION", 0) < 743,
                            "needs an earthfast with " + ", ".join(f"{a} 1" for a in ABIS) + " (743)")
import dmath  # noqa: E402
import farfield as ff  # noqa: E402
import farrestore  # noqa: E402
import revisit  # noqa: E402


def said(call, *args):
    """What a call raises, as [type, words], or None. (A TypeError's words are the interpreter's: left out.)"""
    try:
        call(*args)
    except BaseException as error:
        return [type(error).__name__, "" if isinstance(error, TypeError) else str(error)]
    return None


# --- the bulk restore (PR #2438) ----------------------------------------------------------------------------------------
class Log:
    def __init__(self, events):
        self.events = events

    def info(self, text, *args):
        self.events.append(["info", args[0], args[1], str(args[-1])])       # (not the times)

    def warning(self, text, *args):
        self.events.append(["warning", text % args])


def batches(hits, tiles=11, first=3, chunk=4):
    """restore_batches over so many tiles, whose lookup finds something in the chunks of hits. What is found has no
    texture beside it: a hit, and nothing to write."""
    events = []
    todo = [ff.Tile(1, i, 0) for i in range(tiles)]
    server = SimpleNamespace(
        FAR_LEASE_ABI=1, cache_dir="cache", out_dir="out", layout=ff.Layout(64), tex_rev={}, road_masks=False, tone=None,
        colormatch=None, deshadow=None, credits=None, near_visual="terrain", degraded=set(),
        imagery=SimpleNamespace(chain=[], leaf_on=False, season_mode="off", _fin_sigs={}),
        matslots=SimpleNamespace(take=lambda ck: "x" * 20, file=lambda m: m), fin_name_len=lambda: 20,
        far_ck=lambda aid, key: (aid, key), tile_tex_px=lambda anchor, tile: 256, far_snow=lambda anchor, tile: None,
        texture_name=lambda aid, key, rev: f"{key}.dds", tile_name=lambda aid, key: f"{key}.cdae",
        anchor_q=lambda anchor: 0.5, gen_far_tex=dict, road_mask_px=lambda level: 0,
        restore_stats={"batches": 0, "asked": 0, "restored": 0, "seconds": 0.0})
    calls = []

    def submit(find, aid, lat, lon, specs):
        events.append(["look up", *(s[1].key for s in specs)])
        future = Future()
        found = [None] * len(specs)
        if len(calls) in hits:
            found[-1] = (("pack", 0, 0), {}, 256)
        calls.append(found)
        future.set_result(found)
        return future
    server.far_pool = SimpleNamespace(submit=submit)
    loop = SimpleNamespace(call_soon_threadsafe=lambda publish, keys, infos: publish(keys, infos))
    import cliffsettings
    names_of = {"farfield": ff, "farpvsmod": SimpleNamespace(UP_PX_MAX=1024), "blockworker":
                SimpleNamespace(far_restore_find=None), "BLOCK_DRAWN": (), "log": Log(events), "TileInfo": None,
                "staging": SimpleNamespace(tmp_for=lambda p: p + ".tmp", WARM_READ=False), "cliffsettings": cliffsettings,
                "revisitmod": revisit, "farrestoremod": farrestore}      # (the last three: the old code's)
    anchor = SimpleNamespace(id=7, lat=36.5, lon=-118.3, zooms=[13, 12, 11, 10])
    fast._ef.restore_batches(server, anchor, todo, loop, names_of, first, chunk,
                             lambda keys, infos: events.append(["publish", [k for _, k in keys], sorted(infos)]))
    stats = server.restore_stats
    return events, [stats["batches"], stats["asked"], stats["restored"]]


class Broken:
    """Connections that cannot be listed."""
    def __iter__(self):
        raise OSError("connections")


def connections(events, how):
    if how == "broken":
        return Broken()

    def one(name, fails):
        def wake():
            events.append(["wake", name])
            if fails:
                raise KeyError(name)
        return SimpleNamespace(wake=SimpleNamespace(set=wake))
    return [one("a", how == "first fails"), one("b", False)]


def finished(how, releases=(True, False), failure=None):
    """restore_finished with two leases (what each release answers, an exception raised)."""
    events = []

    def release(lease):
        events.append(["release", lease])
        got = releases[lease]
        if isinstance(got, Exception):
            raise got
        return got
    server = SimpleNamespace(FAR_LEASE_ABI=1, connections=connections(events, how), _far_release=release)
    future = Future()
    if failure is None:
        future.set_result(None)
    else:
        future.set_exception(failure)
    return said(fast._ef.restore_finished, server, {"x": 0, "y": 1}, future, Log(events)), events


def published(how="fine", bad=None, keys=("x", "y", "not leased", "z")):
    """restore_publish of x and z (y's tile was not put back): bad raises in _tile_done."""
    events = []

    def tile_done(key, future, lease):
        events.append(["done", key, future.result(), lease])
        if key == bad:
            raise ValueError(key)
    server = SimpleNamespace(FAR_LEASE_ABI=1, connections=connections(events, how), _tile_done=tile_done,
                             _far_release=lambda lease: events.append(["release", lease]))

    async def run():
        return said(fast._ef.restore_publish, server, list(keys), {"x": "tile x", "z": "tile z"},
                    {"x": 0, "y": 1, "z": 2})
    return asyncio.run(run()), events


# --- the build pump (PR #2447) ------------------------------------------------------------------------------------------
def done(result=None):
    future = Future()
    future.set_result(result)
    return future


def pump(queue, inflight=(), cached=(), fails=None, workers=4, cap=2, restoring=(), prefetch=False, photo_fails=None,
         anchor="anchor", teleport=False, passes=((0.0, 1),), ready=()):
    """FarState.pump over queue (tile keys, the nearest first): builds under way (key -> done), cached: built at once,
    passes: (the clock, passes at it). Graded: levels up to 1. What the server was asked, and the state after it."""
    import earthd
    events, clock = [], [0.0]
    cfg = earthd._far_cfg()
    cfg.update(monotonic=lambda: clock[0], imagery_prefetch=3, prefetch_spare=4, spare_per_pass=2, prefetch_again=5.0,
               spare_again=20.0)
    far = earthd.msgs.FarState(cfg)
    tiles = {k: ff.tile_of(k) for k in (*queue, *(k for k, _ in inflight))}
    far.set_desired(dict(tiles))
    far.set_queue([tiles[k] for k in queue])
    far.set_inflight({(2, k): (done() if ok else Future(), tiles[k]) for k, ok in inflight})

    def tile(where, t):
        events.append(["build", t.key])
        if t.key == fails:
            raise RuntimeError("no build " + t.key)
        return done() if t.key in cached else Future()

    def photo(where, t, soon):
        events.append(["photo", t.key, soon])
        if t.key == photo_fails:
            raise RuntimeError("no photo " + t.key)
    server = SimpleNamespace(tile=tile, prefetch_imagery=photo, tiles={(2, k): None for k in ready})
    conn = SimpleNamespace(send=lambda msg: events.append(["send", msg["type"]]),
                           credits=SimpleNamespace(poke=lambda conn: None))
    for now, times in passes:
        clock[0] = now
        for _ in range(times):
            events.append(["pass", now, said(far.pump, conn, server, anchor, 2, teleport, workers, cap, 1,
                                             {(2, k) for k in restoring}, prefetch)])
    left = []
    while (t := far.next_tile(2, True, 1, set())) is not None:
        left.append(t.key)
    return events, sorted(k for _, k in far.inflight), left


MIXED = ("0_0_0", "1_1_0", "0_2_0", "3_1_0", "1_3_0", "4_1_0", "3_2_0", "0_5_0")
GRADED = ("0_0_0", "1_1_0", "0_2_0", "1_3_0", "0_5_0")

SCENES = {
    "nothing kept: the rest is released": lambda: batches(()),
    "a later chunk finds nothing": lambda: batches((0, 2)),
    "every chunk finds something": lambda: batches((0, 1, 2)),
    "one chunk is all": lambda: batches((), tiles=3),
    "finished": lambda: finished("fine"),
    "finished, nothing held": lambda: finished("fine", (False, False)),
    "finished, a release fails": lambda: finished("fine", (ValueError("first"), True)),
    "finished, a wake fails": lambda: finished("first fails"),
    "finished, no connections, the restore failed": lambda: finished("broken", failure=RuntimeError("restore")),
    "finished, a release and the connections fail": lambda: finished("broken", (ValueError("first"), True),
                                                                     RuntimeError("restore")),
    "published": published,
    "published, a tile fails": lambda: published(bad="x"),
    "published, no connections": lambda: published("broken"),
    "published, a tile and the connections fail": lambda: published("broken", bad="x"),
    "published, a key that cannot be looked up": lambda: published(keys=("x", ["y"], "z")),
    "pump, the graded cap reached": lambda: pump(MIXED),
    "pump, a graded build under way": lambda: pump(MIXED, inflight=(("1_7_0", False), ("0_9_0", True))),
    "pump, finished builds are no work": lambda: pump(MIXED, inflight=(("1_7_0", True), ("3_7_0", True))),
    "pump, only graded tiles left": lambda: pump(GRADED),
    "pump, cached tiles are no work": lambda: pump(MIXED, cached=("0_0_0", "3_1_0")),
    "pump, a build that raises": lambda: pump(MIXED, fails="0_2_0", cap=4),
    "pump, tiles being put back": lambda: pump(MIXED, restoring=("0_0_0", "3_1_0")),
    "pump, no workers": lambda: pump(MIXED, workers=0),
    "pump, teleporting": lambda: pump(MIXED, teleport=True),
    "pump, no anchor": lambda: pump(MIXED, anchor=None, prefetch=True),
    "pump, photos ahead": lambda: pump(MIXED, workers=0, prefetch=True, ready=("1_1_0", "3_1_0"),
                                       passes=((100.0, 2), (105.0, 1), (120.0, 1))),
    "pump, a photo that raises": lambda: pump(MIXED, workers=1, prefetch=True, photo_fails="0_2_0",
                                              passes=((100.0, 2),)),
}


def play(name):
    # (as JSON would hold it: tuples and lists are one)
    def plain(v):
        return [plain(x) for x in v] if isinstance(v, (list, tuple)) else v
    return plain(SCENES[name]())


RECORDED = {'nothing kept: the rest is released': [[['look up', '1_0_0', '1_1_0', '1_2_0'],
                                         ['info', 0, 3, "{'L1 shape': 3}"],
                                         ['publish', ['1_0_0', '1_1_0', '1_2_0'], []],
                                         ['publish',
                                          ['1_3_0', '1_4_0', '1_5_0', '1_6_0', '1_7_0', '1_8_0', '1_9_0', '1_10_0'],
                                          []]],
                                        [1, 3, 0]],
 'a later chunk finds nothing': [[['look up', '1_0_0', '1_1_0', '1_2_0'],
                                  ['look up', '1_3_0', '1_4_0', '1_5_0', '1_6_0'],
                                  ['info', 0, 3, "{'L1 shape': 2}"],
                                  ['publish', ['1_0_0', '1_1_0', '1_2_0'], []],
                                  ['look up', '1_7_0', '1_8_0', '1_9_0', '1_10_0'],
                                  ['info', 0, 4, "{'L1 shape': 4}"],
                                  ['publish', ['1_3_0', '1_4_0', '1_5_0', '1_6_0'], []],
                                  ['info', 0, 4, "{'L1 shape': 3}"],
                                  ['publish', ['1_7_0', '1_8_0', '1_9_0', '1_10_0'], []]],
                                 [3, 11, 0]],
 'every chunk finds something': [[['look up', '1_0_0', '1_1_0', '1_2_0'],
                                  ['look up', '1_3_0', '1_4_0', '1_5_0', '1_6_0'],
                                  ['info', 0, 3, "{'L1 shape': 2}"],
                                  ['publish', ['1_0_0', '1_1_0', '1_2_0'], []],
                                  ['look up', '1_7_0', '1_8_0', '1_9_0', '1_10_0'],
                                  ['info', 0, 4, "{'L1 shape': 3}"],
                                  ['publish', ['1_3_0', '1_4_0', '1_5_0', '1_6_0'], []],
                                  ['info', 0, 4, "{'L1 shape': 3}"],
                                  ['publish', ['1_7_0', '1_8_0', '1_9_0', '1_10_0'], []]],
                                 [3, 11, 0]],
 'one chunk is all': [[['look up', '1_0_0', '1_1_0', '1_2_0'],
                       ['info', 0, 3, "{'L1 shape': 3}"],
                       ['publish', ['1_0_0', '1_1_0', '1_2_0'], []]],
                      [1, 3, 0]],
 'finished': [None, [['release', 0], ['release', 1], ['wake', 'a'], ['wake', 'b']]],
 'finished, nothing held': [None, [['release', 0], ['release', 1]]],
 'finished, a release fails': [['ValueError', 'first'],
                               [['release', 0], ['release', 1], ['wake', 'a'], ['wake', 'b']]],
 'finished, a wake fails': [['KeyError', "'a'"], [['release', 0], ['release', 1], ['wake', 'a'], ['wake', 'b']]],
 'finished, no connections, the restore failed': [['OSError', 'connections'],
                                                  [['release', 0],
                                                   ['release', 1],
                                                   ['warning', "far restore failed: RuntimeError('restore')"]]],
 'finished, a release and the connections fail': [['ValueError', 'first'],
                                                  [['release', 0],
                                                   ['release', 1],
                                                   ['warning', "far restore failed: RuntimeError('restore')"]]],
 'published': [None,
               [['done', 'x', 'tile x', 0],
                ['release', 1],
                ['done', 'z', 'tile z', 2],
                ['wake', 'a'],
                ['wake', 'b']]],
 'published, a tile fails': [['ValueError', 'x'],
                             [['done', 'x', 'tile x', 0],
                              ['release', 0],
                              ['release', 1],
                              ['done', 'z', 'tile z', 2],
                              ['wake', 'a'],
                              ['wake', 'b']]],
 'published, no connections': [['OSError', 'connections'],
                               [['done', 'x', 'tile x', 0], ['release', 1], ['done', 'z', 'tile z', 2]]],
 'published, a tile and the connections fail': [['ValueError', 'x'],
                                                [['done', 'x', 'tile x', 0],
                                                 ['release', 0],
                                                 ['release', 1],
                                                 ['done', 'z', 'tile z', 2]]],
 'published, a key that cannot be looked up': [['TypeError', ''],
                                               [['done', 'x', 'tile x', 0],
                                                ['done', 'z', 'tile z', 2],
                                                ['wake', 'a'],
                                                ['wake', 'b']]],
 'pump, the graded cap reached': [[['build', '0_0_0'],
                                   ['build', '1_1_0'],
                                   ['build', '3_1_0'],
                                   ['build', '4_1_0'],
                                   ['pass', 0.0, None]],
                                  ['0_0_0', '1_1_0', '3_1_0', '4_1_0'],
                                  ['0_2_0', '1_3_0', '3_2_0', '0_5_0']],
 'pump, a graded build under way': [[['build', '0_0_0'], ['build', '3_1_0'], ['build', '4_1_0'], ['pass', 0.0, None]],
                                    ['0_0_0', '0_9_0', '1_7_0', '3_1_0', '4_1_0'],
                                    ['1_1_0', '0_2_0', '1_3_0', '3_2_0', '0_5_0']],
 'pump, finished builds are no work': [[['build', '0_0_0'],
                                        ['build', '1_1_0'],
                                        ['build', '3_1_0'],
                                        ['build', '4_1_0'],
                                        ['pass', 0.0, None]],
                                       ['0_0_0', '1_1_0', '1_7_0', '3_1_0', '3_7_0', '4_1_0'],
                                       ['0_2_0', '1_3_0', '3_2_0', '0_5_0']],
 'pump, only graded tiles left': [[['build', '0_0_0'],
                                   ['build', '1_1_0'],
                                   ['build', '0_2_0'],
                                   ['build', '1_3_0'],
                                   ['pass', 0.0, None]],
                                  ['0_0_0', '0_2_0', '1_1_0', '1_3_0'],
                                  ['0_5_0']],
 'pump, cached tiles are no work': [[['build', '0_0_0'],
                                     ['build', '1_1_0'],
                                     ['build', '0_2_0'],
                                     ['build', '3_1_0'],
                                     ['build', '4_1_0'],
                                     ['build', '3_2_0'],
                                     ['pass', 0.0, None]],
                                    ['0_0_0', '0_2_0', '1_1_0', '3_1_0', '3_2_0', '4_1_0'],
                                    ['1_3_0', '0_5_0']],
 'pump, a build that raises': [[['build', '0_0_0'],
                                ['build', '1_1_0'],
                                ['build', '0_2_0'],
                                ['pass', 0.0, ['RuntimeError', 'no build 0_2_0']]],
                               ['0_0_0', '1_1_0'],
                               ['3_1_0', '1_3_0', '4_1_0', '3_2_0', '0_5_0']],
 'pump, tiles being put back': [[['build', '1_1_0'],
                                 ['build', '0_2_0'],
                                 ['build', '4_1_0'],
                                 ['build', '3_2_0'],
                                 ['pass', 0.0, None]],
                                ['0_2_0', '1_1_0', '3_2_0', '4_1_0'],
                                ['0_0_0', '3_1_0', '1_3_0', '0_5_0']],
 'pump, no workers': [[['pass', 0.0, None]],
                      [],
                      ['0_0_0', '1_1_0', '0_2_0', '3_1_0', '1_3_0', '4_1_0', '3_2_0', '0_5_0']],
 'pump, teleporting': [[['pass', 0.0, None]],
                       [],
                       ['0_0_0', '1_1_0', '0_2_0', '3_1_0', '1_3_0', '4_1_0', '3_2_0', '0_5_0']],
 'pump, no anchor': [[['pass', 0.0, None]],
                     [],
                     ['0_0_0', '1_1_0', '0_2_0', '3_1_0', '1_3_0', '4_1_0', '3_2_0', '0_5_0']],
 'pump, photos ahead': [[['photo', '0_0_0', True],
                         ['photo', '0_2_0', True],
                         ['photo', '1_3_0', False],
                         ['photo', '4_1_0', False],
                         ['pass', 100.0, None],
                         ['photo', '3_2_0', False],
                         ['pass', 100.0, None],
                         ['photo', '0_0_0', True],
                         ['photo', '0_2_0', True],
                         ['pass', 105.0, None],
                         ['photo', '0_0_0', True],
                         ['photo', '0_2_0', True],
                         ['photo', '1_3_0', False],
                         ['photo', '4_1_0', False],
                         ['pass', 120.0, None]],
                        [],
                        ['0_0_0', '1_1_0', '0_2_0', '3_1_0', '1_3_0', '4_1_0', '3_2_0', '0_5_0']],
 'pump, a photo that raises': [[['build', '0_0_0'],
                                ['photo', '1_1_0', True],
                                ['photo', '0_2_0', True],
                                ['pass', 100.0, ['RuntimeError', 'no photo 0_2_0']],
                                ['photo', '3_1_0', True],
                                ['photo', '1_3_0', False],
                                ['photo', '4_1_0', False],
                                ['pass', 100.0, None]],
                               ['0_0_0'],
                               ['1_1_0', '0_2_0', '3_1_0', '1_3_0', '4_1_0', '3_2_0', '0_5_0']]}


@needs_743
class AgainstTheOldCodeTest(unittest.TestCase):
    maxDiff = None

    def same(self, start):
        names = [name for name in SCENES if name.startswith(start)]
        self.assertGreater(len(names), 3)
        for name in names:
            with self.subTest(name):
                self.assertEqual(play(name), RECORDED[name])

    def test_every_scene_is_recorded(self):
        self.assertEqual(list(SCENES), list(RECORDED))

    def test_a_module_of_743_has_the_interfaces(self):
        """The number alone does not tell: another branch's 743 has none of these."""
        self.assertEqual({a: getattr(fast._ef, a, None) for a in ABIS}, dict.fromkeys(ABIS, 1))

    def test_the_restores_chunks(self):
        """A first chunk without a hit ends the search and the untried tiles' slots are let go; a later one does not."""
        for name in list(SCENES)[:4]:
            with self.subTest(name):
                self.assertEqual(play(name), RECORDED[name])

    def test_the_restores_end(self):
        """The first error is the one raised, and the restore's own failure is logged whatever else fails."""
        self.same("finished")

    def test_the_tiles_put_back(self):
        self.same("published")

    def test_the_pump(self):
        self.same("pump")

    def test_the_scenes_differ(self):
        """The table can tell a wrong answer: no two scenes of a kind have the same one (but the pump's three idle ones)."""
        for kind, alike in (("finished", 0), ("published", 0), ("pump", 2)):
            answers = [str(got) for name, got in RECORDED.items() if name.startswith(kind)]
            self.assertEqual(len(set(answers)), len(answers) - alike, kind)

    def test_a_wrong_chunk_is_seen(self):
        """The witness: a plan that goes on after a first chunk without a hit gives another table."""
        plan = farrestore._Plan

        class Eager:
            def __init__(self, *args):
                self.plan = plan(*args)

            def advance(self, hit):
                return self.plan.advance(True)

            def __getattr__(self, name):
                return getattr(self.plan, name)
        for name in ("sizes", "zoom_indices", "prepare", "write", "complete"):
            setattr(Eager, name, staticmethod(getattr(plan, name)))
        name = "nothing kept: the rest is released"
        with mock.patch.object(farrestore, "_Plan", Eager):
            self.assertNotEqual(play(name), RECORDED[name])
        self.assertEqual(play(name), RECORDED[name])


# --- the horizon (PR #2442) ---------------------------------------------------------------------------------------------
def old_scan(z, edges, cell, px, py, reach, r, r_min, r_max, rise=True):
    """far_horizon_radius as it was: every cell's distance, the highest visible cell. rise=False: a cell's own height
    does not lift it over the horizon (wrong, the witness)."""
    def most(a, b):
        return b if b > a else a
    gx = [most(most(e - px, 0.0), px - (e + cell)) for e in edges]
    gy = [most(most(e - py, 0.0), py - (e + cell)) for e in edges]
    peak = None
    for j, row in enumerate(z.tolist()):
        for i, height in enumerate(row):
            up = height if math.isnan(height) else height if height > 0.0 else 0.0
            if dmath.hypot(gx[i], gy[j]) <= reach + math.sqrt(2.0 * r * (up if rise else 0.0)):
                peak = height if peak is None else most(peak, height)
    peak = 0.0 if peak is None else peak
    d = most(reach + math.sqrt(2.0 * r * most(0.0, peak)), r_min)
    return r_max if r_max < d else d, peak


def bits(values):
    return [float(v).hex() for v in values]


def grids(seed=2442, count=300):
    """Random grids round an eye: heights with holes, ties, seas, signed zeros and infinities, cells of a metre to 40 km."""
    rng = np.random.default_rng(seed)
    for k in range(count):
        n = int(rng.integers(1, 14))
        cell = float(rng.choice([1.0, 90.0, 5000.0, 40000.0]))
        z = rng.uniform(-400.0, float(rng.choice([10.0, 900.0, 6000.0])), (n, n))
        if k % 3 == 0:
            z = np.round(z / 200.0) * 200.0         # (ties, and -0.0)
        z[rng.random((n, n)) < float(rng.choice([0.0, 0.1, 0.9]))] = np.nan
        if k % 7 == 0:
            z[rng.integers(n), rng.integers(n)] = rng.choice([np.inf, -np.inf, -0.0, 0.0])
        first = float(rng.uniform(-1.0, 0.2)) * n * cell
        edges = [first + i * cell for i in range(n)]
        px, py = (float(v) for v in rng.uniform(-0.8, 0.8, 2) * n * cell)
        reach = float(rng.choice([0.0, 0.3, 5000.0, 60000.0]))
        yield z, edges, cell, px, py, reach, float(ff.R_REFRACTED), 80000.0, 1500000.0


def old_distance(h, r):
    return math.sqrt(2.0 * r * max(0.0, h))


def old_extent(h_eye, margin):
    e = min(ff.HORIZON_GRID_MAX, old_distance(h_eye, ff.R_REFRACTED) + old_distance(ff.Z_TOP, ff.R_REFRACTED)) + margin
    s = ff.level_size(ff.HORIZON_MAX_LEVEL)
    return max(1, math.ceil(e / s)) * s


@needs_743
class HorizonTest(unittest.TestCase):
    def test_the_radius_bit_for_bit(self):
        holes = lifted = empty = wrong = 0
        for k, case in enumerate(grids()):
            with self.subTest(k):
                want = old_scan(*case)
                self.assertEqual(bits(fast._ef.far_horizon_radius(*case)), bits(want))
                holes += bool(np.isnan(case[0]).any())
                lifted += 80000.0 < want[0] < 1500000.0
                empty += want[1] == 0.0
                wrong += bits(old_scan(*case, rise=False)) != bits(want)
        # (the cases reach every branch, and a scan without the cells' own rise would not pass)
        self.assertGreater(min(holes, lifted, empty, wrong), 20, (holes, lifted, empty, wrong))

    def test_distance_and_extent_bit_for_bit(self):
        rng = random.Random(2442)
        heights = [0.0, -0.0, -5.0, 1e-300, 4417.0, math.inf, math.nan, *(rng.uniform(-100, 9000) for _ in range(300))]
        sizes = set()
        for h in heights:
            self.assertEqual(bits([ff.horizon_distance(h)]), bits([old_distance(h, ff.R_REFRACTED)]), h)
            for margin in (0.0, 12345.6, 3e6, -5e6):
                got = ff.horizon_extent(h, margin)
                self.assertEqual(bits([got]), bits([old_extent(h, margin)]), (h, margin))
                sizes.add(got)
        self.assertGreater(len(sizes), 3)
        self.assertNotEqual(bits([ff.horizon_distance(4417.0)]), bits([old_distance(math.nextafter(4417.0, 5e3), ff.R_REFRACTED)]))

    def test_the_same_refusals(self):
        for margin in (math.nan, math.inf, -math.inf):
            want = said(old_extent, 100.0, margin)
            self.assertIsNotNone(want)
            self.assertEqual(said(ff.horizon_extent, 100.0, margin), want)
        self.assertEqual(said(ff.horizon_distance, 5.0, -1.0)[0], said(old_distance, 5.0, -1.0)[0])


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    if OLD:
        print("RECORDED = " + pprint.pformat({name: play(name) for name in SCENES}, width=118, sort_dicts=False))
    else:
        unittest.main()
