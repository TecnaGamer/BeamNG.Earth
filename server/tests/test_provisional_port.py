"""The provisional blocks after PR #2436 (earthd.py submits, waits and writes, provisional.rs decides) against the code
it replaced, where Rust did all of it: a teleport's first block, a follow block and one built again with its roads give
the worker the same arguments, start the same photos in the same order, log the same words and return the same info.
The exit while such a wait is open: test_exit_network; the shared stand-in photo: test_quick_once.

RECORDED holds the answers of the old code: earthd.py and the native module 739 of commit 1967ddd51 (no
PROVISIONAL_ABI). To make them again, unpack that commit's server folder somewhere and give it to this file:
    python3 -B server/tests/test_provisional_port.py --recorded OLD/server
It imports only that folder's modules and prints the table. The server, its pools and the clock are stand-ins (only a
worker's result moves the clock), so no answer holds a path or a real time: the same on Linux and on Windows."""
import contextlib
import hashlib
import pprint
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
OLD = sys.argv[2] if sys.argv[1:2] == ["--recorded"] else None      # (the old code's server folder)
sys.path.insert(0, OLD or str(HERE.parents[1]))
import earthd  # noqa: E402
import fast  # noqa: E402

NEW = getattr(fast._ef, "PROVISIONAL_ABI", None) == 1
ANCHOR = types.SimpleNamespace(id=7, lat=40.5, lon=-75.25, hm_zoom=14)


class Host:
    """An earthd.Server whose pools answer at once: log says what was asked of it, in order."""

    def __init__(self, pool="photo", visual="detail", imagery=True, speed=0.0, photo="p.png", fails=False,
                 timed=True):
        self.now, self.log, self.photo, self.fails, self.timed = 1000.0, [], photo, fails, timed
        self.anchor = types.SimpleNamespace(**vars(ANCHOR))
        lanes = {earthd.LANE_PREFETCH: [self.pool("block lane")]}
        self.s = types.SimpleNamespace(
            photo_pool=self.pool("photo process") if pool == "photo" else None,
            block_pools=lanes if pool == "block" else None,
            quick_early=self.pool("quick_early"), quick_pool=self.pool("quick_pool"),
            urgent_base_pool=self.pool("urgent_base_pool"), quick_futs={}, near_visual=visual,
            imagery=object() if imagery else None, speed=speed, out_dir="OUT",
            layout=types.SimpleNamespace(block=1024),
            dem=types.SimpleNamespace(urgent=lambda: self.within("urgent")),
            writing_block=lambda key: self.within(f"writing {key!r}", ("a.ter", "a.png")))
        for name, answer in (("anchor_q", lambda *a: 0.125), ("_make_heightmap_here", self.info),
                             ("_finish_heightmap", lambda anchor, cx, cy, info, *a, **kw: dict(info, finished="yes")),
                             ("_base_photo", None), ("_stand_in", None), ("_quick_later", None),
                             ("_quick_once", None), ("write_quick_base", lambda *a: "q.png")):
            setattr(self.s, name, self.method(name, answer))
        self.s.make_provisional = lambda *a: earthd.Server.make_provisional(self.s, *a)

    def show(self, value):
        if value is self.anchor:
            return "anchor"
        if isinstance(value, dict):
            return "{" + ", ".join(f"{k}: {self.show(value[k])}" for k in sorted(value)) + "}"
        return getattr(value, "__name__", None) or repr(value)

    def note(self, name, args=(), kw=None):
        words = [self.show(a) for a in args] + [f"{k}={self.show(v)}" for k, v in sorted((kw or {}).items())]
        self.log.append(f"{name}({', '.join(words)})")

    @contextlib.contextmanager
    def within(self, name, value=None):
        self.log.append(name + ": in")
        try:
            yield value
        finally:
            self.log.append(name + ": out")

    def method(self, name, answer):
        def call(*args, **kw):
            self.note(name, args, kw)
            return answer(*args, **kw)
        call.__name__ = name
        return call

    def info(self, *_args, **_kw):
        info = {"ter": "a.ter", "base": "worker.png", "stages": {"dem": 0.25, "paint": 1.5}}
        if self.timed:
            info.update(started=self.now - 3.0, finished=self.now - 0.5)
        return info

    def pool(self, name):
        def submit(fn, *args, **kw):
            self.note(f"{name}.submit", (fn, *args), kw)
            if fn is getattr(self.s, "_quick_once"):
                args[-1]()                          # (the photo it would make)

            def result(timeout=None):
                self.log.append(f"{name}.result({timeout!r})")
                if "quick" in name:
                    if isinstance(self.photo, BaseException):
                        raise self.photo
                    return self.photo
                self.now += 5.0
                if self.fails:
                    raise ValueError("the worker failed")
                return self.info()
            return types.SimpleNamespace(__name__=f"{name}'s future", result=result, done=lambda: False)
        return types.SimpleNamespace(submit=submit)

    def play(self, name, *more, elsewhere=True):
        said = types.SimpleNamespace(info=lambda text, *args: self.log.append("log: " + text % args))
        with mock.patch.object(time, "time", lambda: self.now), \
                mock.patch.object(time, "perf_counter", lambda: self.now), \
                mock.patch.object(earthd, "log", said), \
                mock.patch.object(earthd, "PROVISIONAL_ELSEWHERE", elsewhere):
            try:
                got = getattr(earthd.Server, name)(self.s, self.anchor, 1024, -2048, *more)
            except ValueError as error:
                got = {"raised": str(error)}
        first = getattr(self.anchor, "first_base", None)
        return {"info": self.show(got), "log": self.log,
                "kept": [self.show(self.s.quick_futs), first and [repr(first[0]), self.show(first[1])]]}


def first(elsewhere=True, **how):
    return Host(**how).play("make_provisional", None, (3, 4.5), elsewhere=elsewhere)


def follow(**how):
    return Host(**how).play("make_provisional_follow")


def again(**how):
    return Host(**how).play("remake_provisional")


SCENES = {
    "first": first,
    "first, in the block lane": lambda: first(pool="block"),
    "first, too fast for a stand-in": lambda: first(speed=earthd.QUICK_SYNC_MAX_V),
    "first, no photos": lambda: first(imagery=False),
    "first, no detail": lambda: first(visual="fast", timed=False),
    "first, no processes": lambda: first(pool=None),
    "first, processes not used": lambda: first(elsewhere=False),
    "first, the worker fails": lambda: first(fails=True),
    "follow": follow,
    "follow, in the block lane": lambda: follow(pool="block", visual="fast"),
    "follow, no photo made": lambda: follow(photo=None),
    "follow, its photo late": lambda: follow(photo=TimeoutError()),
    "follow, no photos": lambda: follow(imagery=False),
    "follow, no processes": lambda: follow(pool=None),
    "follow, the worker fails": lambda: follow(fails=True),
    "again": again,
    "again, in the block lane": lambda: again(pool="block"),
    "again, no processes": lambda: again(pool=None),
    "again, the worker fails": lambda: again(fails=True),
}


def answer(name):
    """A scene's answer; of the variants the log's length and digest only."""
    got = SCENES[name]()
    if name not in ("first", "follow", "again"):
        text = "\n".join(got["log"])
        got["log"] = [len(got["log"]), hashlib.sha256(text.encode()).hexdigest()[:16]]
    return got


RECORDED = {'first': {'info': "{base: 'worker.png', finished: 'yes', stages: {back: 0.5, dem: 0.25, paint: 1.5, "
                   "queue: 2.0, work: 2.5}, ter: 'a.ter'}",
           'log': ['urgent: in', 'anchor_q(anchor)', 'urgent: out',
                   'urgent_base_pool.submit(_base_photo, anchor, 1024.0, -2048.0, None, True, True)',
                   'quick_early.submit(_quick_once, anchor, 1024.0, -2048.0, <lambda>)',
                   'write_quick_base(anchor, 1024, -2048)', 'writing (7, 1024.0, -2048.0): in',
                   "photo process.submit(build, 7, 40.5, -75.25, 14, 0.125, 1024.0, -2048.0, 1024, 'OUT', 'a.ter', "
                   "'a.png', ground_at=(3, 4.5), provisional=True)",
                   'photo process.result(None)',
                   "_finish_heightmap(anchor, 1024.0, -2048.0, {base: 'worker.png', stages: {back: 0.5, dem: 0.25, "
                   "paint: 1.5, queue: 2.0, work: 2.5}, ter: 'a.ter'}, 1000.0, urgent_base_pool's future, "
                   'base_wait=0.3, ground=True, urgent=True)',
                   'log: provisional block (7, 1024.0, -2048.0) in 5.00 s in a worker (dem 0.25 paint 1.50 queue 2.00 '
                   'work 2.50 back 0.50)',
                   'writing (7, 1024.0, -2048.0): out'],
           'kept': ["{(7, 1024.0, -2048.0): quick_early's future}",
                    ['(1024.0, -2048.0)', "urgent_base_pool's future"]]},
 'first, in the block lane': {'info': "{base: 'worker.png', finished: 'yes', stages: {back: 0.5, dem: 0.25, paint: "
                                      "1.5, queue: 2.0, work: 2.5}, ter: 'a.ter'}",
                              'log': [12, '11ff6c49a51958dc'],
                              'kept': ["{(7, 1024.0, -2048.0): quick_early's future}",
                                       ['(1024.0, -2048.0)', "urgent_base_pool's future"]]},
 'first, too fast for a stand-in': {'info': "{base: 'worker.png', finished: 'yes', stages: {back: 0.5, dem: 0.25, "
                                            "paint: 1.5, queue: 2.0, work: 2.5}, ter: 'a.ter'}",
                                    'log': [10, '53019e9209af645c'],
                                    'kept': ['{}', ['(1024.0, -2048.0)', "urgent_base_pool's future"]]},
 'first, no photos': {'info': "{base: 'worker.png', finished: 'yes', stages: {back: 0.5, dem: 0.25, paint: 1.5, "
                              "queue: 2.0, work: 2.5}, ter: 'a.ter'}",
                      'log': [9, '88869233a3ac5a90'],
                      'kept': ['{}', None]},
 'first, no detail': {'info': "{base: 'worker.png', finished: 'yes', stages: {dem: 0.25, paint: 1.5}, ter: 'a.ter'}",
                      'log': [9, '6dc6b45ab08c3acf'],
                      'kept': ['{}', None]},
 'first, no processes': {'info': "{base: 'worker.png', finished: 999.5, stages: {dem: 0.25, paint: 1.5}, started: "
                                 "997.0, ter: 'a.ter'}",
                         'log': [8, '798afc203fce01ba'],
                         'kept': ['{}', ['(1024.0, -2048.0)', "urgent_base_pool's future"]]},
 'first, processes not used': {'info': "{base: 'worker.png', finished: 999.5, stages: {dem: 0.25, paint: 1.5}, "
                                       "started: 997.0, ter: 'a.ter'}",
                               'log': [8, '798afc203fce01ba'],
                               'kept': ['{}', ['(1024.0, -2048.0)', "urgent_base_pool's future"]]},
 'first, the worker fails': {'info': "{raised: 'the worker failed'}",
                             'log': [10, '3afdf6c434555421'],
                             'kept': ["{(7, 1024.0, -2048.0): quick_early's future}",
                                      ['(1024.0, -2048.0)', "urgent_base_pool's future"]]},
 'follow': {'info': "{base: 'p.png', seconds: 5.0, stages: {dem: 0.25, paint: 1.5}, ter: 'a.ter', zoom: 14}",
            'log': ['quick_early.submit(_stand_in, anchor, 1024.0, -2048.0)', 'writing (7, 1024.0, -2048.0): in',
                    'anchor_q(anchor)',
                    "photo process.submit(build, 7, 40.5, -75.25, 14, 0.125, 1024.0, -2048.0, 1024, 'OUT', 'a.ter', "
                    "'a.png', provisional=True)",
                    'photo process.result(None)', 'quick_early.result(1.0)',
                    'log: provisional block (7, 1024.0, -2048.0) in 5.00 s in a worker (dem 0.25 paint 1.50)',
                    'writing (7, 1024.0, -2048.0): out'],
            'kept': ['{}', None]},
 'follow, in the block lane': {'info': "{base: 'worker.png', seconds: 5.0, stages: {dem: 0.25, paint: 1.5}, ter: "
                                       "'a.ter', zoom: 14}",
                               'log': [6, '4d73d095cfe4262a'],
                               'kept': ['{}', None]},
 'follow, no photo made': {'info': "{base: None, seconds: 5.0, stages: {dem: 0.25, paint: 1.5}, ter: 'a.ter', zoom: "
                                   '14}',
                           'log': [9, '9c339c3edab34459'],
                           'kept': ['{}', None]},
 'follow, its photo late': {'info': "{base: None, seconds: 5.0, stages: {dem: 0.25, paint: 1.5}, ter: 'a.ter', zoom: "
                                    '14}',
                            'log': [9, '9c339c3edab34459'],
                            'kept': ['{}', None]},
 'follow, no photos': {'info': "{base: 'worker.png', seconds: 5.0, stages: {dem: 0.25, paint: 1.5}, ter: 'a.ter', "
                               'zoom: 14}',
                       'log': [6, 'b1c0f7cf126cb040'],
                       'kept': ['{}', None]},
 'follow, no processes': {'info': "{base: 'worker.png', finished: 999.5, stages: {dem: 0.25, paint: 1.5}, started: "
                                  "997.0, ter: 'a.ter'}",
                          'log': [8, '0d76c24e8ed6b42f'],
                          'kept': ['{}', ['(1024.0, -2048.0)', "urgent_base_pool's future"]]},
 'follow, the worker fails': {'info': "{raised: 'the worker failed'}",
                              'log': [6, '1769619d7b9ae9fc'],
                              'kept': ['{}', None]},
 'again': {'info': "{seconds: 5.0, stages: {dem: 0.25, paint: 1.5}, ter: 'a.ter', zoom: 14}",
           'log': ['writing (7, 1024.0, -2048.0): in', 'anchor_q(anchor)',
                   "photo process.submit(build, 7, 40.5, -75.25, 14, 0.125, 1024.0, -2048.0, 1024, 'OUT', 'a.ter', "
                   "'a.png', provisional=True)",
                   'photo process.result(None)', 'writing (7, 1024.0, -2048.0): out',
                   'log: provisional block (7, 1024.0, -2048.0) built again with its roads in 5.00 s (dem 0.25 paint '
                   '1.50)'],
           'kept': ['{}', None]},
 'again, in the block lane': {'info': "{seconds: 5.0, stages: {dem: 0.25, paint: 1.5}, ter: 'a.ter', zoom: 14}",
                              'log': [6, 'b5054d43550275d3'],
                              'kept': ['{}', None]},
 'again, no processes': {'info': '{finished: 999.5, seconds: 0.0, stages: {dem: 0.25, paint: 1.5}, started: 997.0, '
                                 "ter: 'a.ter', zoom: 14}",
                         'log': [3, '1bf9a27eff274732'],
                         'kept': ['{}', None]},
 'again, the worker fails': {'info': "{raised: 'the worker failed'}",
                             'log': [5, '5f62da1e874d0e80'],
                             'kept': ['{}', None]}}


@unittest.skipUnless(NEW, "needs an earthfast with PROVISIONAL_ABI 1 (743)")
class AgainstTheOldCodeTest(unittest.TestCase):
    maxDiff = None

    def same(self, start):
        for name in SCENES:
            if name.startswith(start):
                with self.subTest(name):
                    self.assertEqual(answer(name), RECORDED[name], "\n".join(SCENES[name]()["log"]))

    def test_every_scene_is_recorded(self):
        self.assertEqual(list(SCENES), list(RECORDED))

    def test_a_teleports_first_block(self):
        self.same("first")

    @mock.patch.object(earthd.staging, "GROUND", True)
    @mock.patch.object(earthd.genground, "ON", True)
    def test_only_cold_cip_defers_the_full_render(self):
        for enabled, warm, adaptive in ((True, False, False), (True, True, False), (False, False, False),
                                        (False, False, True), (True, False, True)):
            defer = enabled and not warm
            with self.subTest(warm=warm, enabled=enabled, adaptive=adaptive), mock.patch.object(
                    earthd.staging, "ADAPTIVE", adaptive), mock.patch.object(
                    earthd.staging, "DEFER_PHOTO", enabled), mock.patch.object(
                    earthd.Server, "base_kept", return_value=warm):
                host = Host()
                host.s.mapdata = types.SimpleNamespace(cip=object())
                host.s.write_quick_base = mock.Mock(return_value="q.png")
                result = host.play("make_provisional", None)
                calls = result["log"]
                start = next(i for i, v in enumerate(calls) if v.startswith("urgent_base_pool.submit"))
                preview = next(i for i, v in enumerate(calls) if v.startswith("quick_early.submit"))
                built = calls.index("photo process.result(None)")
                self.assertEqual(start < built, not defer)
                self.assertLess(preview, built)
                self.assertIn("urgent_base_pool's future", result["kept"][1])
                self.assertEqual("photoAfterHeights" in result["info"], defer)

    @mock.patch.object(earthd.staging, "ADAPTIVE", True)
    @mock.patch.object(earthd.terraincache, "COMPACT_OUTPUT", True)
    @mock.patch.object(earthd.Server, "base_kept", return_value=True)
    def test_cached_first_photo_only_needs_a_preview_if_still_pending(self, kept):
        for ready in (True, False):
            with self.subTest(ready=ready):
                host = Host()
                host.s.mapdata = types.SimpleNamespace(cip=object())
                photo = types.SimpleNamespace(done=lambda: ready, __name__="cached")
                host.s.urgent_base_pool.submit = mock.Mock(return_value=photo)
                calls = host.play("make_provisional", None)["log"]
                kept.assert_called_with(host.s, host.anchor, 1024., -2048.)
                self.assertIs(host.anchor.first_base[1], photo)
                self.assertTrue(any("defer_ter=True" in v for v in calls))
                previews = [i for i, v in enumerate(calls) if v.startswith("quick_early.submit")]
                self.assertEqual(len(previews), int(not ready))
                if not ready:
                    self.assertGreater(previews[0], calls.index("photo process.result(None)"))

    def test_a_follow_block(self):
        self.same("follow")

    def test_a_block_built_again_with_its_roads(self):
        self.same("again")

    def test_every_worker_is_told_that_the_block_is_provisional(self):
        """Without the word a worker builds, and keeps in the caches, a graded block without its roads' plans."""
        for name, scene in SCENES.items():
            for line in scene()["log"]:
                if ".submit(build" in line or line.startswith("_make_heightmap_here("):
                    with self.subTest(name):
                        self.assertIn("provisional=True", line)


class InterfaceTest(unittest.TestCase):
    def test_a_module_without_the_interface_is_refused(self):
        for abi in (0, 2):
            for name, more in (("make_provisional", (None,)), ("make_provisional_follow", ()),
                               ("remake_provisional", ())):
                with self.subTest(name, abi=abi), mock.patch.object(fast._ef, "PROVISIONAL_ABI", abi, create=True):
                    host = Host()
                    with self.assertRaisesRegex(fast.NativeMissing, "needs PROVISIONAL_ABI 1"):
                        getattr(earthd.Server, name)(host.s, host.anchor, 0.0, 0.0, *more)
                    self.assertEqual(host.log, [])

    @unittest.skipIf(getattr(fast._ef, "VERSION", 0) < 743, "needs a native module of 743 or newer")
    def test_module_743_has_the_interface(self):
        """A 743 built without PR #2436 passes the version check: it must not turn the tests above into skips."""
        self.assertTrue(NEW)
        self.assertFalse(hasattr(fast._ef, "standin_once"))


if __name__ == "__main__":
    if OLD:
        table = {name: answer(name) for name in SCENES}
        print("RECORDED = " + pprint.pformat(table, width=119, sort_dicts=False, compact=True))
    else:
        unittest.main()
