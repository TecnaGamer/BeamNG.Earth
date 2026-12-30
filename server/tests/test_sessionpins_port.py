"""The datasets' session pins and manifests after PR #2430 (publication, retries, waits and fetches in Python, the names
and rules in Rust) against the code it replaced, where Rust did the files and slept: the loser's wait for a record half
written, the publication on a disk without hard links, errors in a dataset's callbacks, and the refusal of a native
module with the other interface. The exit while such a wait is open: test_exit_network.

RECORDED holds the answers of the old code: pagesdata.py and the native module 739 of commit 97a4a5560 (MANIFEST_ABI 1,
SESSION_PINS_ABI 1). To make them again, unpack that commit's server folder somewhere and give it to this file:
    python3 -B server/tests/test_sessionpins_port.py --recorded OLD/server
It imports only that folder's modules and prints the table. The clock is a stand-in (a sleep only moves it), the answers
hold no path, pid or real time, and there is no network: they are the same on Linux and on Windows."""
import errno
import json
import os
import pprint
import re
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
OLD = sys.argv[2] if sys.argv[1:2] == ["--recorded"] else None      # (the old code's server folder)
sys.path.insert(0, OLD or str(HERE.parents[1]))
import fast  # noqa: E402
import pagesdata  # noqa: E402

ABIS = {"MANIFEST_ABI": 2, "SESSION_PINS_ABI": 2}
NEW = all(getattr(fast._ef, name, None) == want for name, want in ABIS.items())
IDENT = "lanes|https://pages.example/lanes"
T0 = 1_800_000_000.0
PUBLISH = "rename" if os.name == "nt" else "link"       # (what puts the whole record in place)


class Clock:
    """pagesdata's time module: a sleep moves the clock, is counted, and calls during[n] in another thread at the
    n-th one (what another process does meanwhile)."""

    def __init__(self, during=None):
        self.now, self.sleeps, self.during, self.held = T0, [], during or {}, False
        self.mod = types.SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now, sleep=self.sleep,
                                         time_ns=lambda: int(self.now) * 10 ** 9)

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s
        self.held = self.held or pagesdata._PROC_LOCK.locked()
        act = self.during.get(len(self.sleeps))
        if act is not None:
            t = threading.Thread(target=act, daemon=True)
            t.start()
            t.join(10)

    def told(self):
        return {"sleeps": len(self.sleeps), "each": sorted(set(self.sleeps)), "lock held": self.held}


class Log:
    """pagesdata's log: the lines at warning."""

    def __init__(self):
        self.lines = []

    def warning(self, text, *args):
        self.lines.append(text % args)

    def info(self, text, *args):
        pass

    debug = info


class Run:
    """One server run in a new cache folder: a session of its own, the clock and the log above."""

    def __init__(self, during=None):
        self.clock, self.log = Clock(during), Log()

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sessionpins-", ignore_cleanup_errors=True)
        self.cache = self.tmp.name
        self.patches = [mock.patch.dict(os.environ), mock.patch.object(pagesdata, "time", self.clock.mod),
                        mock.patch.object(pagesdata, "log", self.log)]
        for p in self.patches:
            p.start()
        pagesdata.session_reset()
        self.folder = pagesdata.start_session(self.cache)
        self.path = pagesdata._entry(self.folder, IDENT)
        return self

    def __exit__(self, *exc):
        pagesdata.session_reset()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def put(self, body):
        return list(pagesdata.session_put(self.cache, IDENT, body, "test"))

    def files(self):
        """What the session folder holds: the kinds of its files, and the record without its pid."""
        kinds = sorted(name.rsplit(".", 1)[1] for name in os.listdir(self.folder))
        try:
            with open(self.path, encoding="utf-8") as fh:
                rec = json.load(fh)
        except (OSError, ValueError):
            return [kinds, None]
        return [kinds, [[k, "pid" if k == "pid" else v] for k, v in rec.items()]]


def record(body, ident=IDENT):
    return json.dumps({"ident": ident, "body": body, "pid": 1, "by": "other", "at": T0})


def lost(first, later=None, at=3):
    """session_put with another process's file already there: first its text, later its text from the at-th sleep on."""
    run = Run({at: lambda: run.write(later)} if later is not None else None)
    with run:
        run.write(first)
        got = run.put("mine")
        again = list(pagesdata.session_get(run.cache, IDENT))
        return {"put": got, "then": again, **run.clock.told(), "kinds": run.files()[0], "log": run.log.lines}


def lost_to_a_thread():
    """Another thread of this process has decided by the time the wait ends: its decision is this one's too."""
    def decide():
        if pagesdata._PROC_LOCK.acquire(timeout=5):
            pagesdata._PROC[(run.folder, IDENT)] = "the thread's"
            pagesdata._PROC_LOCK.release()
        run.write(record("theirs"))
    run = Run({2: decide})
    with run:
        run.write(record("theirs")[:20])
        return {"put": run.put("mine"), **run.clock.told()}


def refused(*_args, **_kw):
    raise PermissionError(errno.EPERM, "refused")


def no_links(first="first", partial=None):
    """A disk without hard links (exFAT, some network drives): one process decides, then another one."""
    with Run() as run, mock.patch.object(os, PUBLISH, refused):
        if partial is not None:
            run.write(partial)
        a = run.put(first)
        files = run.files()
        pagesdata.session_reset()           # (the next process: nothing decided in its memory)
        b = run.put("second")
        return {"first": a, "second": b, "files": files, **run.clock.told(), "log": run.log.lines}


def no_files():
    """Nothing can be published at all: a warning, and each process keeps its own decision."""
    with Run() as run, mock.patch.object(os, PUBLISH, refused), mock.patch.object(os, "open", refused):
        a = run.put("first")
        pagesdata.session_reset()
        b = run.put("second")
        return {"first": a, "second": b, "files": run.files(), **run.clock.told(), "log": run.log.lines}


class Pages:
    """The fetcher: one manifest, and the thread and the pending event each request saw."""

    def __init__(self, built):
        self.body, self.seen, self.m = json.dumps({"built": built}).encode(), [], None

    def get(self, url, kind="demand"):
        self.seen.append((threading.current_thread(), self.m.fetching))
        return types.SimpleNamespace(body=self.body, headers={})


def state(m, event):
    return {"built": m.built, "decided": bool(m.decided), "fetching": m.fetching is not None, "woken": event.is_set(),
            "lock held": m.lock.locked()}


def key_fails_in_a_refresh():
    """The refresh's answer cannot be read by the dataset's key(): the next refresh must still be possible."""
    def key(doc):
        if doc["built"] == "new":
            raise RuntimeError("key")
        return doc["built"]
    pages, died = Pages("new"), []
    with Run() as run, mock.patch.object(threading, "excepthook", lambda a: died.append(repr(a.exc_value))):
        m = pages.m = pagesdata.Manifest(run.cache, pages, "lanes", ttl=60.0, key=key)
        os.makedirs(m.dir)
        path = os.path.join(m.dir, "manifest.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"built": "old"}, fh)
        os.utime(path, (T0 - 3600.0, T0 - 3600.0))
        got = m.current()
        # (the refresh is started inside current(); its request may come a moment later)
        for t in threading.enumerate():
            if t.name == "lanes-manifest":
                t.join(10)
        return {"current": got, "died": died, "requests": len(pages.seen), **state(m, pages.seen[0][1])}


def on_change_fails():
    """The dataset's on_change() raises when a first run takes the fetched manifest: whoever waits is woken."""
    def on_change():
        raise RuntimeError("on_change")
    pages = Pages("b1")
    with Run() as run:
        m = pages.m = pagesdata.Manifest(run.cache, pages, "lanes", on_change=on_change)
        try:
            raised = None
            m.current()
        except RuntimeError as error:
            raised = repr(error)
        return {"raised": raised, **state(m, pages.seen[0][1]), "then": m.current(), "requests": len(pages.seen)}


SCENES = {
    "whole": lambda: lost(record("theirs")),
    "completed": lambda: lost(record("theirs")[:20], record("theirs")),
    "completed, no data": lambda: lost(record(None)[:20], record(None)),
    "completed at the last look": lambda: lost("", record("theirs"), 99),
    "completed too late": lambda: lost("", record("theirs"), 100),
    "never completed": lambda: lost(record("theirs")[:20]),
    "another dataset's record": lambda: lost(record("theirs", "x|https://pages.example/x")),
    "a thread decided": lost_to_a_thread,
    "no links": no_links,
    "no links, no data": lambda: no_links(None),
    "no links, half a record": lambda: no_links(partial=record("theirs")[:20]),
    "no files": no_files,
    "key fails in a refresh": key_fails_in_a_refresh,
    "on_change fails": on_change_fails,
}

RECORDED = {'whole': {'put': ['theirs', False],
           'then': [True, 'theirs'],
           'sleeps': 0,
           'each': [],
           'lock held': False,
           'kinds': ['json'],
           'log': []},
 'completed': {'put': ['theirs', False],
               'then': [True, 'theirs'],
               'sleeps': 3,
               'each': [0.02],
               'lock held': False,
               'kinds': ['json'],
               'log': []},
 'completed, no data': {'put': [None, False],
                        'then': [True, None],
                        'sleeps': 3,
                        'each': [0.02],
                        'lock held': False,
                        'kinds': ['json'],
                        'log': []},
 'completed at the last look': {'put': ['theirs', False],
                                'then': [True, 'theirs'],
                                'sleeps': 99,
                                'each': [0.02],
                                'lock held': False,
                                'kinds': ['json'],
                                'log': []},
 'completed too late': {'put': ['mine', False],
                        'then': [True, 'mine'],
                        'sleeps': 100,
                        'each': [0.02],
                        'lock held': False,
                        'kinds': ['json'],
                        'log': []},
 'never completed': {'put': ['mine', False],
                     'then': [True, 'mine'],
                     'sleeps': 100,
                     'each': [0.02],
                     'lock held': False,
                     'kinds': ['json'],
                     'log': []},
 "another dataset's record": {'put': ['mine', False],
                              'then': [True, 'mine'],
                              'sleeps': 100,
                              'each': [0.02],
                              'lock held': False,
                              'kinds': ['json'],
                              'log': []},
 'a thread decided': {'put': ["the thread's", False], 'sleeps': 2, 'each': [0.02], 'lock held': False},
 'no links': {'first': ['first', True],
              'second': ['first', False],
              'files': [['json'],
                        [['ident', 'lanes|https://pages.example/lanes'], ['body', 'first'], ['pid', 'pid'],
                         ['by', 'test'], ['at', 1800000000.0]]],
              'sleeps': 0,
              'each': [],
              'lock held': False,
              'log': []},
 'no links, no data': {'first': [None, True],
                       'second': [None, False],
                       'files': [['json'],
                                 [['ident', 'lanes|https://pages.example/lanes'], ['body', None], ['pid', 'pid'],
                                  ['by', 'test'], ['at', 1800000000.0]]],
                       'sleeps': 0,
                       'each': [],
                       'lock held': False,
                       'log': []},
 'no links, half a record': {'first': ['first', False],
                             'second': ['second', False],
                             'files': [['json'], None],
                             'sleeps': 200,
                             'each': [0.02],
                             'lock held': False,
                             'log': []},
 'no files': {'first': ['first', True],
              'second': ['second', True],
              'files': [[], None],
              'sleeps': 0,
              'each': [],
              'lock held': False,
              'log': ['pagesdata session lanes|https://pages.example/lanes: PermissionError: [Errno 1] refused',
                      'pagesdata session lanes|https://pages.example/lanes: PermissionError: [Errno 1] refused']},
 'key fails in a refresh': {'current': {'built': 'old'},
                            'died': ["RuntimeError('key')"],
                            'requests': 1,
                            'built': 'old',
                            'decided': True,
                            'fetching': False,
                            'woken': True,
                            'lock held': False},
 'on_change fails': {'raised': "RuntimeError('on_change')",
                     'built': 'b1',
                     'decided': True,
                     'fetching': False,
                     'woken': True,
                     'lock held': False,
                     'then': {'built': 'b1'},
                     'requests': 1}}


class RefusalTest(unittest.TestCase):
    """The module and the Python of one interface only work together (no new module needed here)."""

    def module(self, **abis):
        return types.SimpleNamespace(VERSION=fast.MIN_VERSION, road_swap_snapshot=lambda: None,
                                     ROAD_SWAP_SNAPSHOT_VERSION=2, **abis)

    def loaded(self, module):
        """pagesdata as in a process that loaded this module."""
        pagesdata._pin_native.cache_clear()
        self.addCleanup(pagesdata._pin_native.cache_clear)
        for p in (mock.patch.object(fast, "_ef", module), mock.patch.object(pagesdata, "_mf_api", None),
                  mock.patch.object(pagesdata, "_mf_ctx", None)):
            p.start()
            self.addCleanup(p.stop)

    def test_the_other_interface_is_refused_before_anything_is_done(self):
        asks = {"MANIFEST_ABI": lambda cache: pagesdata.Manifest(cache, None, "lanes"),
                "SESSION_PINS_ABI": pagesdata.start_session}
        for name, ask in asks.items():
            for have in (None, 1, 3):
                with self.subTest(name=name, have=have), tempfile.TemporaryDirectory() as cache:
                    abis = dict(ABIS)
                    del abis[name]
                    if have is not None:
                        abis[name] = have
                    self.loaded(self.module(**abis))
                    with self.assertRaisesRegex(fast.NativeMissing, f"{name} 2"):
                        ask(cache)
                    self.assertEqual(os.listdir(cache), [])
                    self.doCleanups()

    def test_an_older_module_is_named_by_its_version(self):
        old = self.module(**ABIS)
        old.VERSION = 741
        self.loaded(old)
        for native in (pagesdata._pin_native, pagesdata._mf_native):
            with self.assertRaisesRegex(fast.NativeMissing, "version 742 or newer"):
                native()

    def test_the_right_module_is_taken(self):
        module = self.module(**ABIS)
        self.loaded(module)
        self.assertIs(pagesdata._pin_native(), module)
        self.assertIs(pagesdata._mf_native(), module)

    def test_the_rust_source_names_the_same_interfaces(self):
        src = HERE.parents[2] / "native" / "earthfast" / "src"
        if not src.is_dir():
            self.skipTest("no native sources here")
        for name, file in (("MANIFEST_ABI", "manifest.rs"), ("SESSION_PINS_ABI", "pins.rs")):
            text = (src / file).read_text(encoding="utf-8")
            self.assertEqual(re.findall(rf'm\.add\("{name}", (\d+)\)', text), [str(ABIS[name])])


@unittest.skipUnless(NEW, "needs an earthfast with MANIFEST_ABI 2 and SESSION_PINS_ABI 2 (742)")
class AgainstTheOldCodeTest(unittest.TestCase):
    maxDiff = None

    def same(self, *names):
        for name in names:
            with self.subTest(name):
                self.assertEqual(json.loads(json.dumps(SCENES[name]())), RECORDED[name])

    def test_every_scene_is_recorded(self):
        self.assertEqual(list(SCENES), list(RECORDED))

    def test_the_loser_waits_for_the_winners_record(self):
        self.same("whole", "completed", "completed, no data", "completed at the last look", "a thread decided")

    def test_a_record_never_completed_ends_the_wait(self):
        self.same("completed too late", "never completed", "another dataset's record")

    def test_a_disk_without_links_still_has_one_winner(self):
        self.same("no links", "no links, no data", "no links, half a record")

    def test_without_any_file_the_process_keeps_its_decision(self):
        self.same("no files")

    def test_a_failing_callback_leaves_no_request_pending(self):
        self.same("key fails in a refresh", "on_change fails")


if __name__ == "__main__":
    if OLD:
        table = {scene: json.loads(json.dumps(play())) for scene, play in SCENES.items()}
        print("RECORDED = " + pprint.pformat(table, width=119, sort_dicts=False, compact=True))
    else:
        unittest.main()
