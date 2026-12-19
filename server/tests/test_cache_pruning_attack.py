"""An independent attack on the mapdata-mirror pruner's deletion boundary (tq1660, design 3: the path grammar). One
test per hypothesis: a passing test refutes it (kept as a regression); a failing one is a witness, marked
expectedFailure with a 'WITNESS:' line (the builder fixes it and removes the mark). Hypotheses table:
~/bnge-aiops/handoffs/tq1660-attack.md. Nothing here edits product code; the fixtures are test_cache_pruning's."""
import contextlib
import errno
import math
import os
import random
import shutil
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import mapdata  # noqa: E402
import roadlayercache  # noqa: E402
from tests import test_cache_pruning as B  # noqa: E402

PACK_OK = B.PACK_OK
_real = B._real
_target = B._target
POSIX = os.name != "nt"


def _entry(d, kind="MIRROR", nbytes=30000, mt=1000.0, ok=None):
    """A unit folder d of kind with its marker (mtime mt) and payload: d."""
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    if kind == "MIRROR":
        (d / mapdata.PACK_FILE).write_bytes(b"x" * nbytes)
        body = PACK_OK.encode() if ok is None else ok
    elif kind == "DEC":
        (d / roadlayercache.BLOB).write_bytes(b"z" * nbytes)
        body = b"key\n{}" if ok is None else ok
    else:
        body = b"key\n{}" if ok is None else ok
    (d / "ok").write_bytes(body)
    os.utime(d / "ok", (mt, mt))
    return d


def _snapshot(top):
    """{path: (type, size, link target or bytes' hash)} of everything under top (links not followed)."""
    out = {}
    for dp, dns, fns in os.walk(top):
        for n in dns + fns:
            p = os.path.join(dp, n)
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                out[p] = ("l", os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                out[p] = ("d",)
            elif stat.S_ISREG(st.st_mode):
                out[p] = ("f", st.st_size, st.st_ino)
            else:
                out[p] = ("o",)
    return out


@contextlib.contextmanager
def _before(call, when, fn):
    """fn() once, just before the first os.<call> whose target path satisfies when(path) (dir_fd resolved)."""
    real, done = getattr(os, call), []

    def hook(p, *a, **kw):
        if not done and not isinstance(p, int):
            try:
                t = _target(p, kw.get("dir_fd"))
            except (OSError, TypeError):
                t = None
            if t is not None and when(t):
                done.append(t)
                with mock.patch(f"os.{call}", real):
                    fn()
        return real(p, *a, **kw)
    with mock.patch(f"os.{call}", side_effect=hook):
        yield done


class _Base(B._GrammarBase):
    def _pass(self, walked=None):
        r = mapdata._Root(self.td)
        r.ready()
        try:
            return mapdata._pass(r, walked=walked)
        finally:
            r.close()


class OversizedMarkerTest(_Base):
    """H1: _read_ok's 64 KiB limit (made for the legacy MIRROR marker's array list) is applied to every kind: a DEC
    or LANES unit whose 'ok' is larger is counted by the walk but 'skipped' by every eviction."""

    def _run(self, kind, leaf, size):
        for via, ctx in B._paths():
            with self.subTest(via=via, kind=kind), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                big = b"key\n" + b"j" * size
                e = _entry(_real(top, leaf), kind, ok=big)
                a = _entry(_real(top, leaf + ".1.2.3.old"), kind, ok=big)
                w = self._walk()
                self.assertEqual(len(w[0]), 1, "the walk counts the entry")
                self.assertGreater(w[2], 2 * size)
                self._pass()
                self._pass()
                self.assertFalse(a.exists(), f"{kind}: an aside with a marker of {size} bytes is swept")
                self.assertFalse(e.exists(), f"{kind}: an entry with a marker of {size} bytes is evicted over the cap")

    def test_h1_control_small_markers_go(self):
        self._run("DEC", "5.dec", 1000)
        self._run("LANES", "5.lanes", 1000)

    # WITNESS: a DEC unit whose 'ok' is over 64 KiB (15 of 1,080 in a real cache, up to 168 KB) is never evicted or swept
    def test_h1_dec_marker_over_64k_is_evicted(self):
        self._run("DEC", "5.dec", 70000)

    # WITNESS: a LANES unit whose 'ok' (the whole lane graph) is over 64 KiB is never evicted or swept
    def test_h1_lanes_marker_over_64k_is_evicted(self):
        self._run("LANES", "5.lanes", 70000)

    # WITNESS: unevictable units stay in the total: over the cap, every pass evicts every other entry, the newest too
    def test_h1_immortal_bytes_do_not_take_every_other_entry(self):
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx:        # (cap 100 KB, goal 80 KB)
                top = self._fresh()
                for i in range(3):                  # 3 x 45 KB that no pass can evict
                    _entry(_real(top, f"{i}.dec"), "DEC", nbytes=1000, mt=1000.0 + i, ok=b"key\n" + b"j" * 44000 * 2)
                new = B._gentries(top, 2, nbytes=10000, t0=5000.0, first=50)
                self._pass()
                self.assertTrue(all((d / "ok").exists() for d in new), "the newest entries survive a pass")


class SwapTest(_Base):
    """(1) classify-to-unlink swaps."""

    @unittest.skipUnless(POSIX and mapdata._DIR_FD, "descriptors")
    def test_h2_fd_ancestor_swapped_for_a_link_after_the_walk(self):
        # every PREFIX level of the entry's path replaced by a link to a grammar-shaped outside tree, after the walk
        for depth in range(1, 7):
            with self.subTest(depth=depth):
                top = self._fresh()
                e = B._gentries(top, 1)[0]
                rel = e.relative_to(top).parts
                out = Path(self.td) / f"out{depth}"
                oe = _entry(out.joinpath(*rel[depth:]), mt=1000.0)
                before = _snapshot(out)
                anc = top.joinpath(*rel[:depth])
                r = mapdata._Root(self.td)
                r.ready()
                try:
                    with mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                        w = mapdata._walk_mirror(r)
                        os.rename(anc, str(anc) + ".away")
                        os.symlink(out, anc)
                        mapdata._pass(r, walked=w)
                        mapdata._pass(r)
                finally:
                    r.close()
                self.assertEqual(_snapshot(out), before)
                self.assertTrue((oe / "ok").exists())
                os.remove(anc)
                shutil.rmtree(out)

    def test_h3_path_ancestor_swapped_for_a_link_after_the_walk(self):
        if not POSIX:
            self.skipTest("symlinks")
        for depth in range(1, 8):
            with self.subTest(depth=depth), mock.patch.object(mapdata, "_DIR_FD", False):
                top = self._fresh()
                e = B._gentries(top, 1)[0]
                rel = e.relative_to(top).parts
                out = Path(self.td) / f"out{depth}"
                oe = _entry(out.joinpath(*rel[depth:]), mt=1000.0)
                before = _snapshot(out)
                anc = top.joinpath(*rel[:depth])
                r = mapdata._Root(self.td)
                r.ready()
                try:
                    with mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                        w = mapdata._walk_mirror(r)
                        os.rename(anc, str(anc) + ".away")
                        os.symlink(out, anc)
                        mapdata._pass(r, walked=w)
                        mapdata._pass(r)
                finally:
                    r.close()
                self.assertEqual(_snapshot(out), before)
                self.assertTrue((oe / "ok").exists())
                os.remove(anc)
                shutil.rmtree(out)

    @unittest.skipUnless(POSIX and mapdata._DIR_FD, "descriptors")
    def test_h4_fd_payload_swapped_for_a_link_at_its_unlink(self):
        # pack.bin / ok replaced by a link to an outside file right before the unlink (after the identity recheck):
        # the unlink is by name in the opened folder, so only the link goes
        for name in (mapdata.PACK_FILE, "ok"):
            with self.subTest(name=name), mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = B._gentries(top, 1)[0]
                out = Path(self.td) / "precious"
                out.write_bytes(b"p" * 10)

                def swap():
                    os.remove(e / name)
                    os.symlink(out, e / name)
                with _before("unlink", lambda t: t == str(e / name), swap) as done:
                    self._pass()
                self.assertEqual(len(done), 1)
                self.assertEqual(out.read_bytes(), b"p" * 10)
                out.unlink()

    @unittest.skipUnless(POSIX and mapdata._DIR_FD, "descriptors")
    def test_h5_fd_entry_swapped_for_a_link_at_each_unlink_and_at_the_rmdir(self):
        # the entry folder itself moved away and a link to an outside grammar-shaped folder put at its name, right
        # before each unlink and before the rmdir: the outside folder is whole (unlinks go to the opened folder; the
        # rmdir by name meets a link: ENOTDIR)
        for call, name in (("unlink", mapdata.PACK_FILE), ("unlink", "ok"), ("rmdir", None)):
            with self.subTest(call=call, name=name), mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = B._gentries(top, 1)[0]
                out = _entry(Path(self.td) / "outside" / "5", mt=1000.0)
                before = _snapshot(out.parent)
                tgt = str(e / name) if name else str(e)

                def swap():
                    os.rename(e, str(e) + ".moved")
                    os.symlink(out, e)
                with _before(call, lambda t: t == tgt, swap) as done:
                    self._pass()
                self.assertEqual(len(done), 1)
                self.assertEqual(_snapshot(out.parent), before)
                self.assertTrue(os.path.islink(e), "the link itself is not removed")
                os.remove(e)
                shutil.rmtree(out.parent)

    @unittest.skipUnless(POSIX and mapdata._DIR_FD, "descriptors")
    # WITNESS: fd mode has no 'still under the root' check: a tree moved out of the mirror mid-eviction is still unlinked
    @unittest.expectedFailure
    def test_h6_fd_tree_moved_out_of_the_mirror_mid_eviction_is_left_alone(self):
        with mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
            top = self._fresh()
            e = B._gentries(top, 1)[0]
            rel = e.relative_to(top).parts
            away = Path(self.td) / "my-backup"

            def move():
                os.rename(top / rel[0], away)       # (a person moves v<N> out of the cache: a backup)
            with _before("unlink", lambda t: t == str(e / mapdata.PACK_FILE), move) as done:
                self._pass()
            self.assertEqual(len(done), 1)
            moved = away.joinpath(*rel[1:])
            self.assertTrue((moved / mapdata.PACK_FILE).exists(), "nothing outside the pinned root is unlinked")
            self.assertTrue((moved / "ok").exists())

    def test_h6_path_tree_moved_out_of_the_mirror_mid_eviction_is_left_alone(self):
        if not POSIX:
            self.skipTest("the pin (Windows) refuses the rename (Access is denied; probed on Windows): MirrorWindowsTest")
        with mock.patch.object(mapdata, "_DIR_FD", False), mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
            top = self._fresh()
            e = B._gentries(top, 1)[0]
            rel = e.relative_to(top).parts
            away = Path(self.td) / "my-backup"

            def move():
                os.rename(top / rel[0], away)
            with _before("lstat", lambda t: t == str(e / mapdata.PACK_FILE), move):
                self._pass()
            moved = away.joinpath(*rel[1:])
            self.assertTrue((moved / mapdata.PACK_FILE).exists() and (moved / "ok").exists())

    # WITNESS (documented K3): path fallback without a pin: the entry swapped for a link between the last recheck and the unlink: an outside file goes
    @unittest.expectedFailure
    def test_h7_path_entry_swapped_for_a_link_at_the_unlink_unpinned(self):
        if not POSIX:
            self.skipTest("the pin (Windows) refuses the rename: MirrorWindowsTest")
        with mock.patch.object(mapdata, "_DIR_FD", False), mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
            top = self._fresh()
            e = B._gentries(top, 1)[0]
            out = _entry(Path(self.td) / "outside" / "5", mt=1000.0)
            before = _snapshot(out.parent)

            def swap():
                os.rename(e, str(e) + ".moved")
                os.symlink(out, e)
            with _before("unlink", lambda t: t == str(e / mapdata.PACK_FILE), swap) as done:
                self._pass()
            self.assertEqual(len(done), 1)
            self.assertEqual(_snapshot(out.parent), before, "no file outside the mirror is unlinked")

    # WITNESS (documented K3): path fallback without a pin: a publish between the last recheck and the unlink of 'ok' loses the new 'ok' (its pack.bin is never counted again)
    @unittest.expectedFailure
    def test_h8_path_publish_at_the_unlink_of_ok_unpinned(self):
        if not POSIX:
            self.skipTest("the pin (Windows) refuses the rename: MirrorWindowsTest")
        with mock.patch.object(mapdata, "_DIR_FD", False), mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
            top = self._fresh()
            e = B._gentries(top, 1)[0]

            def publish():
                os.rename(e, _real(top, "0.1.2.3.old"))
                t = _real(top, "0.1.2.4.tmp")
                _entry(t, mt=time.time())
                os.rename(t, e)
            with _before("unlink", lambda t: t == str(e / "ok"), publish) as done:
                self._pass()
            self.assertEqual(len(done), 1)
            self.assertTrue((e / "ok").exists() or not (e / mapdata.PACK_FILE).exists(),
                            "a published entry never keeps a payload without its ok")

    @unittest.skipUnless(POSIX and mapdata._DIR_FD, "descriptors")
    def test_h8_fd_publish_at_every_step_keeps_the_new_entry_whole(self):
        for call, name in (("unlink", mapdata.PACK_FILE), ("unlink", "ok"), ("rmdir", None), ("listdir", None)):
            with self.subTest(call=call, name=name), mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = B._gentries(top, 1)[0]
                tgt = str(e / name) if name else str(e)
                aside = _real(top, "0.1.2.3.old")

                def publish():
                    os.rename(e, aside)
                    t = _real(top, "0.1.2.4.tmp")
                    _entry(t, mt=time.time())
                    os.rename(t, e)
                if call == "listdir":
                    real = os.listdir
                    done = []

                    def ls(p="."):
                        if not done and isinstance(p, int) and B._fd_path(p) == tgt:
                            done.append(1)
                            publish()
                        return real(p)
                    cm = mock.patch("os.listdir", side_effect=ls)
                else:
                    cm = _before(call, lambda t: t == tgt, publish)
                with cm:
                    self._pass()
                self.assertTrue((e / "ok").exists() and (e / mapdata.PACK_FILE).exists(), "the new entry whole")
                B._no_payload_without_ok(self, top)
                with mock.patch.object(mapdata, "MIRROR_MB", 1e6):
                    self._pass()
                self.assertFalse(aside.exists(), "the aside swept")
                self.assertTrue((e / "ok").exists() and (e / mapdata.PACK_FILE).exists())


# --- (2) two pruners, writers and a reader: every interleaving of their file-system calls, by seed -------------------
_SCHED_CALLS = ("unlink", "rmdir", "rename", "listdir", "scandir", "open", "mkdir", "stat", "lstat")


class _Sched:
    """Actors (threads) that run one at a time: each parks before every os call of _SCHED_CALLS, the controller picks
    who goes next (seeded) and checks the invariants while all are parked."""

    def __init__(self, seed, nt=False):
        self.rnd = random.Random(seed)
        self.cv = threading.Condition()
        self.state, self.threads, self.err = {}, [], {}
        self.turn, self.step, self.last = None, 0, None
        self.nt, self.pins = nt, {}

    def point(self):
        me = threading.current_thread().name
        if me not in self.state:
            return
        with self.cv:
            self.state[me] = "parked"
            self.cv.notify_all()
            while self.turn != me:
                if not self.cv.wait(20):
                    raise RuntimeError("scheduler stalled")
            self.turn = None

    def actor(self, name, fn):
        def run():
            try:
                self.point()
                fn()
            except BaseException as e:  # noqa: BLE001
                self.err[name] = e
            finally:
                with self.cv:
                    self.state[name] = "done"
                    self.cv.notify_all()
        self.state[name] = "run"
        self.threads.append(threading.Thread(target=run, name=name, daemon=True))

    def run(self, check):
        for t in self.threads:
            t.start()
        while True:
            with self.cv:
                if not self.cv.wait_for(lambda: all(s != "run" for s in self.state.values()), 20):
                    raise RuntimeError(f"scheduler stalled: {self.state}")
                parked = sorted(n for n, s in self.state.items() if s == "parked")
                if not parked:
                    break
                check(self.step)
                pick = self.last if self.last in parked and self.rnd.random() < 0.5 else self.rnd.choice(parked)
                self.last = pick
                self.state[pick] = "run"
                self.turn = pick
                self.step += 1
                self.cv.notify_all()
        for t in self.threads:
            t.join(5)
        check(self.step)

    # (Windows stand-ins for the path fallback: the folder pin refuses a rename or rmdir of the pinned folder, and a
    # rename never replaces an existing folder)
    def pin(self, path):
        self.pins[path] = self.pins.get(path, 0) + 1
        return path

    def unpin(self, h):
        if h:
            self.pins[h] -= 1

    @contextlib.contextmanager
    def hooks(self):
        def make(name, real):
            def call(*a, **kw):
                self.point()
                if self.nt and threading.current_thread().name in self.state:
                    if name in ("rename", "rmdir") and self.pins.get(os.fspath(a[0]), 0) > 0:
                        raise PermissionError(errno.EACCES, "simulated pin", a[0])
                    if name == "rename" and os.path.lexists(a[1]):
                        raise FileExistsError(errno.EEXIST, "simulated Windows rename", a[1])
                return real(*a, **kw)
            return call
        with contextlib.ExitStack() as es:
            for name in _SCHED_CALLS:
                es.enter_context(mock.patch(f"os.{name}", make(name, getattr(os, name))))
            if self.nt:
                es.enter_context(mock.patch.object(mapdata, "_DIR_FD", False))
                es.enter_context(mock.patch.object(mapdata, "_pin_dir", self.pin))
                es.enter_context(mock.patch.object(mapdata, "_unpin", self.unpin))
            yield


def _ver_entry(d, ver, mt):
    d.mkdir(parents=True)
    (d / mapdata.PACK_FILE).write_bytes(ver.encode() * 50)
    (d / "ok").write_bytes(f'0 0\n{mapdata.PACK_MARK}\n["{ver}"]\n'.encode())
    os.utime(d / "ok", (mt, mt))


class InterleaveTest(_Base):
    """(2)/(3): pruners A and B, writers and a reader, every os call a scheduling point."""

    def _one(self, seed, nt, cast):
        top = self._fresh()
        ds = [_real(top, str(i)) for i in range(3)]
        for i, d in enumerate(ds):
            _ver_entry(d, f"A{i}", 1000.0 + i)
        s = _Sched(seed, nt)
        events, torn, bad = [], [], []
        real_walk = mapdata._walk_mirror

        def walk(*a, **kw):
            got = real_walk(*a, **kw)
            events.append(("walked", s.step))
            return got

        def pruner():
            r = mapdata._Root(self.td)
            try:
                if r.ready():
                    mapdata._pass(r)
            finally:
                r.close()
        clock = iter(range(5000, 10 ** 6))

        def stamp(f):       # (every write and read its own mtime: the kernel's clock ticks coarser than these steps,
            t = next(clock)     # and two equal mtimes are another hypothesis: test_h12)
            os.utime(f, (t, t))

        def writer(d, ver):
            def go():
                try:
                    with mapdata._MirrorTmp(str(d)) as t:
                        with t.open(mapdata.PACK_FILE) as fh:
                            fh.write(ver.encode() * 50)
                        with t.open("ok", text=True) as fh:
                            fh.write(f'0 0\n{mapdata.PACK_MARK}\n["{ver}"]\n')
                        stamp(os.path.join(t.parent, t.name, "ok"))
                        if t.publish():
                            events.append(("pub", str(d), s.step, ver))
                except OSError:
                    pass
            return go

        def reader(d):
            def go():
                for _ in range(2):
                    try:
                        fd = os.open(d / "ok", os.O_RDONLY)
                        head = os.read(fd, 4096)
                        os.close(fd)
                        fd = os.open(d / mapdata.PACK_FILE, os.O_RDONLY)
                        body = os.read(fd, 2)
                        os.close(fd)
                        stamp(d / "ok")
                    except OSError:
                        continue
                    if head.split(b'"')[1] != body:
                        torn.append((s.step, head, body))
            return go

        for name in cast:
            if name in "AB":
                s.actor(name, pruner)
            elif name == "R":
                s.actor(name, reader(ds[0]))
            else:
                s.actor(name, writer(ds[0] if name == "W" else ds[s.rnd.randrange(2)], name + str(seed)))

        def check(step):
            for dp, dns, fns in os.walk(top):
                if mapdata.PACK_FILE in fns and "ok" not in fns and not dp.endswith(".tmp"):
                    bad.append((step, dp, "a payload without its ok"))
        with mock.patch.object(mapdata, "MIRROR_MB", 1e-9), mock.patch.object(mapdata, "_walk_mirror", walk), s.hooks():
            s.run(check)
        self.assertEqual(s.err, {})
        self.assertEqual(bad[:3], [])
        # a publish no pruner's walk ended after (and no later publish replaced) is still there, whole
        last_walk = max([e[1] for e in events if e[0] == "walked"], default=-1)
        pubs = [e for e in events if e[0] == "pub"]
        for d in {e[1] for e in pubs}:
            _, _, step, ver = max((e for e in pubs if e[1] == d), key=lambda e: e[2])
            if step >= last_walk:
                self.kept_checked = getattr(self, "kept_checked", 0) + 1
                ok = Path(d) / "ok"
                self.assertTrue(ok.exists(), f"seed {seed}: {ver} published at step {step}, the last walk ended at "
                                f"{last_walk}: its ok is gone")
                self.assertIn(ver, ok.read_text())
                self.assertEqual((Path(d) / mapdata.PACK_FILE).read_bytes()[:len(ver)], ver.encode())
        if "R" not in cast:             # (a reader's utime between the two unlinks leaves ok alone: 'kept', by design)
            for dp, dns, fns in os.walk(top):
                if "ok" in fns and not dp.endswith(".tmp"):
                    self.assertIn(mapdata.PACK_FILE, fns, f"seed {seed}: {dp}: ok without its pack")
        return torn

    CASTS = ("ABW", "ABWX", "ABWR", "AWXR", "AB", "AW")

    @unittest.skipUnless(POSIX and mapdata._DIR_FD, "descriptors")
    def test_h9_fd_interleavings(self):
        torn = 0
        for seed in range(240):
            torn += len(self._one(seed, False, self.CASTS[seed % len(self.CASTS)]))
        self.assertGreater(self.kept_checked, 10, "publishes after the last walk were checked")

    @unittest.skipUnless(POSIX, "the stand-ins patch POSIX calls")
    def test_h10_path_interleavings_with_the_windows_pin_simulated(self):
        for seed in range(240):
            self._one(seed, True, self.CASTS[seed % len(self.CASTS)])
        self.assertGreater(self.kept_checked, 10, "publishes after the last walk were checked")

    @unittest.skipUnless(POSIX and mapdata._DIR_FD, "descriptors")
    def test_h11_two_pruners_never_cut_more_than_one_would(self):
        # 4 entries of 20 KB, cap 50 KB, goal 40 KB: two go. Two pruners interleaved at every call: two go, no more.
        for seed in range(150):
            top = self._fresh()
            ds = B._entries(top, 4)
            s = _Sched(seed)

            def pruner():
                r = mapdata._Root(self.td)
                try:
                    if r.ready():
                        mapdata._pass(r)
                finally:
                    r.close()
            s.actor("A", pruner)
            s.actor("B", pruner)
            with mock.patch.object(mapdata, "MIRROR_MB", 0.05), s.hooks():
                s.run(lambda step: None)
            self.assertEqual(s.err, {})
            left = [d for d in ds if (d / "ok").exists()]
            self.assertEqual(left, ds[2:], f"seed {seed}: the two oldest go, the two newest stay")
            self.assertTrue(all((d / mapdata.PACK_FILE).exists() for d in left))


class FolderChangeTest(_Base):
    """(3) the folder changed after the eviction's listing."""

    # WITNESS: the walk remembers only the marker's mtime: an entry republished with an equal mtime (one clock tick: Linux ~1-4 ms, Windows up to 15.6 ms, FAT 2 s) is taken for the walked one and evicted
    @unittest.expectedFailure
    def test_h12_republished_with_the_walked_mtime_is_not_the_walked_entry(self):
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = B._gentries(top, 1)[0]
                r = mapdata._Root(self.td)
                r.ready()
                try:
                    w = mapdata._walk_mirror(r)
                    os.rename(e, _real(top, "0.1.2.3.old"))
                    t = _entry(_real(top, "0.1.2.4.tmp"), nbytes=777, mt=1000.0)     # (the walked ok's mtime)
                    os.rename(t, e)
                    mapdata._pass(r, walked=w)
                finally:
                    r.close()
                self.assertTrue((e / "ok").exists(), "an entry published after the walk is not evicted by it")

    def test_h13_reader_touch_between_the_two_unlinks(self):
        # a reader's os.utime of 'ok' after pack.bin went: 'ok' stays alone ("kept"). The readers answer None / False
        # (never raise), a writer publishes over it, and the next pass can still evict it.
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                md, lay, d = B._glayer_md(self.td)
                got = md._mirrored(None, "roads", lay, B._small_arrays())
                self.assertIsNotNone(md._mirror_load(lay))
                del got
                old = time.time() - 100
                os.utime(d / "ok", (old, old))
                with _before("unlink", lambda t: t == str(d / mapdata.PACK_FILE), lambda: os.utime(d / "ok")) as done:
                    self._pass()
                self.assertEqual(len(done), 1)
                self.assertTrue((d / "ok").exists() and not (d / mapdata.PACK_FILE).exists())
                self.assertIsNone(md._mirror_load(lay))
                self.assertIsNotNone(md._mirrored(None, "roads", lay, B._small_arrays()))
                self.assertIsNotNone(md._mirror_load(lay), "published again over the marker-only folder")
                self._pass()
                self._pass()
                self.assertEqual([p for p in _snapshot(top) if p.endswith(("ok", ".bin", ".old"))], [])

    def test_h13_dec_marker_alone_is_not_has(self):
        top = self._fresh()
        d = _entry(_real(top, "5.dec"), "DEC", ok=b"want\n{}")
        self.assertTrue(roadlayercache.has(str(d), "want"))
        os.remove(d / roadlayercache.BLOB)
        self.assertFalse(roadlayercache.has(str(d), "want"))
        self.assertIsNone(roadlayercache.load(str(d), "want", lambda *a: None))

    def test_h14_foreign_file_added_after_the_listing_stays(self):
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = B._gentries(top, 1)[0]
                names = ("notes.txt", "pack.bin.bak", "b.npy", "roads.zst")

                def add():
                    for n in names:
                        (e / n).write_bytes(b"mine")
                with _before("unlink", lambda t: t == str(e / mapdata.PACK_FILE), add):
                    self._pass()
                self._pass()
                self.assertEqual(sorted(os.listdir(e)), sorted(names))

    def test_h15_payload_replaced_after_the_listing_is_not_unlinked(self):
        for via, ctx in B._paths():
            for name in (mapdata.PACK_FILE, "ok"):
                with self.subTest(via=via, name=name), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                    top = self._fresh()
                    e = B._gentries(top, 1)[0]
                    real = mapdata._read_ok

                    def read(*a, **kw):
                        got = real(*a, **kw)
                        st = os.stat(e / name)
                        body = (e / name).read_bytes()
                        os.rename(e / name, e / "moved")        # (another inode, the same size and mtime)
                        (e / name).write_bytes(body)
                        os.utime(e / name, ns=(st.st_atime_ns, st.st_mtime_ns))
                        return got
                    with mock.patch.object(mapdata, "_read_ok", read):
                        self._pass()
                    self.assertTrue((e / name).exists(), "a file that is not the one listed is not unlinked")
                    self.assertTrue((e / "ok").exists(), "ok last")
                    shutil.rmtree(e)

    # WITNESS: path fallback's walk: a PREFIX swapped for a link between its lstat and its scandir is listed through: the outside tree's bytes are counted, never evicted (refused), and real entries go in their place
    @unittest.expectedFailure
    def test_h16_path_walk_through_a_swapped_prefix_inflates_the_total(self):
        if not POSIX:
            self.skipTest("symlinks")
        with mock.patch.object(mapdata, "_DIR_FD", False):         # (cap 100 KB)
            top = self._fresh()
            mine = B._gentries(top, 2, nbytes=10000)
            xdir = mine[0].parent.parent / "4824"
            _entry(xdir / "1", nbytes=100, mt=3000.0)
            out = Path(self.td) / "outside" / "4824"
            _entry(out / "9", nbytes=500000, mt=4000.0)
            before = _snapshot(out)

            def swap():
                os.rename(xdir, str(xdir) + ".away")
                os.symlink(out, xdir)
            with _before("scandir", lambda t: t == str(xdir), swap) as done:
                self._pass()
            self.assertEqual(len(done), 1)
            self.assertEqual(_snapshot(out), before, "nothing outside is unlinked")
            self.assertTrue(all((d / "ok").exists() for d in mine), "20 KB under a 100 KB cap: nothing evicted")

    @unittest.skipUnless(POSIX and mapdata._DIR_FD, "descriptors")
    def test_h16_fd_walk_never_lists_through_a_swapped_prefix(self):
        top = self._fresh()
        mine = B._gentries(top, 2, nbytes=10000)
        xdir = mine[0].parent.parent / "4824"
        _entry(xdir / "1", nbytes=100, mt=3000.0)
        out = Path(self.td) / "outside" / "4824"
        _entry(out / "9", nbytes=500000, mt=4000.0)

        def swap():
            os.rename(xdir, str(xdir) + ".away")
            os.symlink(out, xdir)
        with _before("open", lambda t: t == str(xdir), swap) as done:
            w = self._walk()
        self.assertEqual(len(done), 1)
        self.assertLess(w[2], 30000)
        self.assertEqual(len(w[0]), 2)


class SizeTest(_Base):
    # WITNESS: sizes are st_size: one sparse pack.bin (a few disk blocks) of 1 GB apparent size makes a pass evict every older real entry
    @unittest.expectedFailure
    def test_h17_sparse_payload_does_not_evict_the_real_entries(self):
        if not POSIX:
            self.skipTest("sparse files")
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx:
                top = self._fresh()
                mine = B._gentries(top, 2, nbytes=10000)
                e = _entry(_real(top, "9"), nbytes=10, mt=time.time())
                os.truncate(e / mapdata.PACK_FILE, 1 << 30)
                self._pass()
                self.assertTrue(all((d / "ok").exists() for d in mine))


class GrewTest(_Base):
    """(5) the workers' signal file."""

    def test_h18_big_grew_swapped_for_a_link_at_its_unlink(self):
        if not POSIX:
            self.skipTest("symlinks")
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx:
                top = self._fresh()
                grew = top / ".grew"
                grew.write_bytes(b"\0" * (mapdata.SIGNAL_UNIT + 5))
                out = Path(self.td) / "precious"
                out.write_bytes(b"p" * (mapdata.SIGNAL_UNIT + 9))

                def swap():
                    os.remove(grew)
                    os.symlink(out, grew)
                p = mapdata._Pruner(self.td)
                try:
                    with _before("unlink", lambda t: t == str(grew), swap) as done:
                        p._look()
                    self.assertEqual(len(done), 1)
                    self.assertEqual(out.stat().st_size, mapdata.SIGNAL_UNIT + 9)
                    p._look()
                    p._look()
                    self.assertEqual(out.stat().st_size, mapdata.SIGNAL_UNIT + 9)
                finally:
                    p.root.close()
                out.unlink()

    def test_h19_sparse_huge_grew_is_one_pass_and_never_counted(self):
        if not POSIX:
            self.skipTest("sparse files")
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx:
                top = self._fresh()
                mine = B._gentries(top, 2, nbytes=10000)
                p = B._pruner(self.td)
                try:
                    with open(top / ".grew", "wb") as f:
                        f.truncate(1 << 50)
                    w = self._walk()
                    self.assertEqual(w[2], 2 * (10000 + len(PACK_OK)), "the signal file is not in the total")
                    with mock.patch.object(mapdata, "_pass", wraps=mapdata._pass) as calls:
                        p.clock.t += 1000
                        self.assertEqual(p.step(), (0, True))
                        for _ in range(5):
                            p.clock.t += 1000
                            p.step()
                        self.assertEqual(calls.call_count, 1, "a forged size is one pass, not a pass per look")
                    self.assertTrue(all((d / "ok").exists() and (d / mapdata.PACK_FILE).exists() for d in mine))
                    self.assertTrue((top / ".grew").exists(), "after the baseline the signal is never unlinked")
                    p2 = mapdata._Pruner(self.td)       # (the next start: a large leftover dropped, by name)
                    p2._look()
                    p2.root.close()
                    self.assertFalse((top / ".grew").exists())
                finally:
                    p.root.close()

    def test_h20_grew_never_opened_through_a_fifo_or_followed(self):
        if not POSIX:
            self.skipTest("mkfifo")
        top = self._fresh()
        out = Path(self.td) / "precious"
        out.write_bytes(b"p")
        for make in (lambda g: os.mkfifo(g), lambda g: os.symlink(out, g), lambda g: os.link(out, g),
                     lambda g: (g.mkdir(), (g / "x").write_bytes(b"k"))):
            grew = top / ".grew"
            make(grew)
            done = []

            def go():
                mapdata._signal_reset()
                mapdata._signal(str(top), 50 * mapdata.SIGNAL_UNIT)
                p = mapdata._Pruner(self.td)
                p._look(), p._look()
                p.root.close()
                done.append(1)
            t = threading.Thread(target=go, daemon=True)
            t.start()
            t.join(5)
            self.assertEqual(done, [1], "neither the worker nor the pruner blocks")
            self.assertEqual(out.read_bytes(), b"p")
            self.assertTrue(os.path.lexists(grew))
            if grew.is_dir() and not grew.is_symlink():
                self.assertTrue((grew / "x").exists())
                shutil.rmtree(grew)
            else:
                os.remove(grew)

    # (was a WITNESS: anything but a one-link regular file at .grew (a folder, a link, a FIFO, a hard-linked file)
    # silenced every worker: no credit, no pass until the next start. Now the pruner falls back to a pass per
    # MIRROR_PRUNE_S while the signal cannot be written, and deletes nothing more)
    def test_h21_a_non_file_at_grew_does_not_silence_the_workers(self):
        makes = {"folder": lambda g, out: (g.mkdir(), (g / "x").write_bytes(b"k"))}
        if POSIX:
            makes.update({"link": lambda g, out: os.symlink(out, g), "fifo": lambda g, out: os.mkfifo(g),
                          "hard link": lambda g, out: os.link(out, g)})
        for how, make in makes.items():
            with self.subTest(how=how):
                top = self._fresh()
                out = Path(self.td) / "precious"
                out.write_bytes(b"p")
                os.utime(out, (1000, 1000))
                p = B._pruner(self.td)
                try:
                    grew = top / ".grew"
                    make(grew, out)
                    p.step()
                    c, n = p.credit, p.passes
                    for _ in range(3):
                        mapdata._signal_reset()
                        mapdata._signal(str(top), 400 * mapdata.SIGNAL_UNIT)   # (three workers, 400 MiB each)
                        p.clock.t += 1000
                        p.step()
                    self.assertGreater(p.credit + 1e6 * (p.passes - n), c, "the workers' growth reaches the pruner")
                    self.assertEqual(p.passes - n, 3, "a pass per MIRROR_PRUNE_S while the signal is not a file")
                    self.assertEqual((out.read_bytes(), out.stat().st_mtime), (b"p", 1000))
                    self.assertTrue(os.path.lexists(grew), "the pruner deletes nothing at .grew")
                    if how == "folder":
                        self.assertTrue((grew / "x").exists())
                        shutil.rmtree(grew)
                    else:
                        os.remove(grew)
                    p.clock.t += 1000
                    p.step()                    # (the signal back: absent, then the workers' file)
                    n = p.passes
                    for _ in range(2):
                        p.clock.t += 1000
                        p.step()
                    self.assertEqual(p.passes, n, "no signal, no pass: the fallback ends with the anomaly")
                finally:
                    p.root.close()
                    out.unlink()


class NtNamesTest(unittest.TestCase):
    """(4) Windows' name rules through the _NT stand-in: a model of what Win32 does to a name, against child()."""

    @staticmethod
    def _win32_same_file(name):
        """Would Win32 open exactly the file listed as name, and no stream, device or short-name alias?"""
        if name != name.rstrip(". "):
            return False
        if any(ch in name for ch in ':<>"|?*/\\') or any(ord(ch) < 32 for ch in name):
            return False
        if "~" in name:
            return False
        stem = name.split(".")[0].rstrip(" ").lower()
        dev = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {f"{a}{i}" for a in ("com", "lpt") for i in "0123456789"}
        return stem not in dev and stem.rstrip("\u00b9\u00b2\u00b3") not in dev

    def test_h22_no_member_name_is_a_win32_alias(self):
        rnd = random.Random(1660)
        bits = ["ok", "OK", "Ok", "pack", "PACK", ".bin", ".BIN", "roads", ".zst", ".npy", ".NPY", "a", "con", "NUL",
                "aux", "com1", "LPT9", "com\u00b9", ".", "..", " ", "~1", "PACK~1", ":", "::$DATA", ":x", "$", "\u200b",
                "\u212a", "\uff4f\uff4b", "\u043ek", "\t", "\x7f", "*", "?", "<", "|", "/", "\\", "-", "_", "0"]
        ent = {k: mapdata.G("ENTRY", k, 7, "overture", "roads") for k in ("MIRROR", "DEC", "LANES")}
        exact = {"MIRROR": {"ok", "pack.bin"}, "DEC": {"ok", "roads.zst"}, "LANES": {"ok"}}
        seen = 0
        with mock.patch.object(mapdata, "_NT", True):
            for _ in range(60000):
                name = "".join(rnd.choice(bits) for _ in range(rnd.randint(1, 4)))
                for k, g in ent.items():
                    if mapdata.child(g, name, False).tag != "MEMBER":
                        continue
                    seen += 1
                    low = name.lower()
                    self.assertTrue(name.isascii() and self._win32_same_file(name), repr(name))
                    self.assertTrue(low in exact[k] or (k == "MIRROR" and low.endswith(".npy")), repr(name))
            self.assertGreater(seen, 200)
            # every level's folder names: an accepted one is never a Win32 alias of another name
            g = mapdata.ROOT_G
            for good in ("v2", "overture", "2025-01-22.0", "roads.3", "14", "4823"):
                for tail in ("", ".", " ", "..", "::$DATA", ":x", "~1", "\u200b", "/", "\\x", ".\\", "\t"):
                    for nm in (good + tail, good.upper() + tail, tail + good):
                        c = mapdata.child(g, nm, True)
                        if c.tag != "FOREIGN":
                            self.assertTrue(self._win32_same_file(nm) and nm.lower() == good, repr(nm))
                g = mapdata.child(g, good, True)
                self.assertEqual(g.tag, "PREFIX")
            for leaf in ("77", "77.dec", "77.lanes", "77.1.2.3.old", "77.1.2.3.tmp"):
                for tail in (".", " ", "::$DATA", "~1", ".old.", ":77", "\u200b"):
                    self.assertEqual(mapdata.child(g, leaf + tail, True).tag, "FOREIGN", leaf + tail)

    def test_h23_numeric_and_unicode_forms_are_foreign(self):
        # int() accepts every one of these; the grammar none (both name rules)
        forms = ["07", "+7", "-7", " 7", "7 ", "7_0", "7e0", "7.0", "0x7", "\u0667", "\uff17", "\u06f7", "7\n", "\n7",
                 "7\x00", "\u00b2", "\u2077", "007", "7\u200b", "\u200e7", "1" * 11]
        g = mapdata.ROOT_G
        for good in ("v2", "overture", "2025-01-22.0", "roads.3"):
            g = mapdata.child(g, good, True)
        gz = g
        gx = mapdata.child(gz, "14", True)
        gy = mapdata.child(gx, "4823", True)
        for nt in (False, True):
            with mock.patch.object(mapdata, "_NT", nt):
                for f in forms:
                    for parent in (gz, gx, gy):
                        self.assertEqual(mapdata.child(parent, f, True).tag, "FOREIGN", (nt, f, parent.depth))
                    for leaf in (f + ".dec", f + ".1.2.3.old", "77." + f + ".2.3.old", "77.1." + f + ".3.tmp"):
                        if leaf.startswith("77.1.") and f.isascii() and f.isdigit():
                            continue        # (the thread and sequence fields are \d{1,20}: any ASCII digits)
                        self.assertEqual(mapdata.child(gy, leaf, True).tag, "FOREIGN", (nt, leaf))
                    self.assertEqual(mapdata.child(mapdata.ROOT_G, "v" + f, True).tag, "FOREIGN", (nt, f))
                    self.assertEqual(mapdata.child(gz.__class__("PREFIX", None, 3, "overture", None), "roads." + f,
                                                   True).tag, "FOREIGN", (nt, f))


# --- (6) property fuzz: hand-labelled pools (no regex of the grammar here), type flips, links, deep trees ------------
_F_V = (["v2", "v1", "v9999"], ["v0", "v02", "V2", "v2 ", "v２", "v10000", "2", "v+2", "v2.bak", "v٢"])
_F_Z = (["0", "14", "99"], ["014", "100", "+1", "1e1", "-1", "14 ", "１４", "0x1", "١٤", "1_4"])
_F_X = (["0", "4823", "9999999999"], ["04823", "12345678901", "4823.0", "4_823", "４８", " 4823"])
_F_PFX = ([("overture", "2025-01-22.0", "roads.3"), ("overture", "2025-01-22.0", "buildings"),
           ("overture-pmt1", "2025-01-22.0", "roads.10"), ("worldcover", "v200-2021", "landcover"),
           ("chm", "v1-meta", "canopy.2"), ("chm", "v1-meta-bcxx", "canopy")],
          [("overture", "2025-01-22.0", "landcover"), ("worldcover", "v200-2021", "roads.3"),
           ("chm", "v1-meta", "canopy.0"), ("overture", "2025-01-22.0", "roads.03"),
           ("overture", "2025-01-22.0", "Roads.3"), ("overture", "latest", "roads.3"), ("chm", "v1-meta-bcx", "canopy"),
           ("Overture", "2025-01-22.0", "roads.3"), ("overture-pmt0", "2025-01-22.0", "roads.3"),
           ("overture-pmt01", "2025-01-22.0", "roads.3"), ("osm", "2025-01-22.0", "roads.3"),
           ("overture", "2025-01-22.0", "roads.3 "), ("overture", "2025-01-22.0", "roads.3\n"),
           ("overture", "2025-01-22.0", "ｒoads.3"), ("overture", "2025-01-22.0", "roads.+3"),
           ("overture", "2025-01-22.0", "roads.3e0"), ("overture", "2025-01-22.0", "roads.3.old")])
# (name, E entry / A aside / T tmp, kind, only under roads)
_F_UNIT = ([("77", "E", "MIRROR", 0), ("0", "E", "MIRROR", 0), ("77.dec", "E", "DEC", 1), ("77.lanes", "E", "LANES", 1),
            ("77.1.2.3.old", "A", "MIRROR", 0), ("77.dec.4.5.6.old", "A", "DEC", 1),
            ("77.lanes.7.8.9.old", "A", "LANES", 1), ("78.9.18446744073709551615.0.old", "A", "MIRROR", 0),
            ("77.1.2.3.tmp", "T", "MIRROR", 0), ("77.1.2.tmp", "T", "MIRROR", 0), ("77.dec.1.2.3.tmp", "T", "DEC", 1)],
           ["077", "77.old", "77.0.2.3.old", "77.1.2.3.OLD", "77.dec.lanes", "77.DEC", "77.1.2.3.4.old", "77.tmp",
            "77.1.2.3.old.bak", "77 ", "７７", "+77", "7e1", "77.1.2.3.old\n", "77.01.2.3.old",
            "77.1.2.3.old.old", "77.decoy", ".77", "77.", "77.1.2.3.tmp.old", "12345678901", "77.lanes.dec",
            "77.1.2.3.TMP", "77.-1.2.3.old", "77.1.2.3.old~", "77.bak"])
_F_FOREIGN = ["OK", "ok.bak", "Pack.bin", "notes.txt", "оk", "ok ", "pack.bin ", "pack.bin​", "x.npy", "sub/",
              "deep/", ".grew", "ok.npy.bak"]
_F_ALLOWED = {"MIRROR": ("pack.bin",), "DEC": ("roads.zst",), "LANES": ()}
_F_OTHER = {"MIRROR": ["roads.zst"], "DEC": ["pack.bin", "a.npy"], "LANES": ["pack.bin", "roads.zst", "a.npy"]}


def _fuzz_tree(rnd, top, out):
    """A random tree under top; out: an outside tree the links point at. (may_files, may_dirs, must_go): the paths a
    pruner may unlink / rmdir (labelled by hand at generation), and those two passes over a full mirror must take."""
    may_f, may_d, must = set(), set(), set()
    not_root = POSIX and os.geteuid() != 0
    (out / "dir").mkdir(parents=True)
    (out / "file.bin").write_bytes(b"t" * 50)
    (out / "dir" / "ok").write_bytes(PACK_OK.encode())
    (out / "dir" / "pack.bin").write_bytes(b"d" * 70)
    (out / "dir" / "roads.zst").write_bytes(b"d" * 70)
    aged, old = [], time.time() - 3 * 24 * 3600

    def flip(f, body):
        """f made as a regular file, or (30 %) something else: True when regular."""
        how = rnd.choice(["f"] * 7 + ["dir", "link", "hard", "fifo"]) if POSIX else "f"
        if how == "dir":
            f.mkdir()
            (f / "ok").write_bytes(b"x")
        elif how == "link":
            os.symlink(out / "file.bin", f)
        elif how == "fifo":
            os.mkfifo(f)
        elif how == "hard":
            os.link(out / "file.bin", f)
        else:
            f.write_bytes(body)
        return how in ("f", "hard")

    for i in range(rnd.randint(4, 10)):
        def pick(pool):
            good = rnd.random() < 0.85
            return rnd.choice(pool[0] if good else pool[1]), good
        v, g1 = pick(_F_V)
        pfx, g2 = pick(_F_PFX)
        z, g3 = pick(_F_Z)
        x, g4 = pick(_F_X)
        if rnd.random() < 0.75:
            leaf, tag, kind, roads_only = rnd.choice(_F_UNIT[0])
            g5 = not roads_only or pfx[2].split(".")[0] == "roads"
        else:
            leaf, g5 = rnd.choice(_F_UNIT[1]), False
            tag, kind = rnd.choice("EAT"), rnd.choice(["MIRROR", "DEC", "LANES"])
        comps = [v, *pfx, z, x, leaf]
        valid = g1 and g2 and g3 and g4 and g5
        shape = rnd.random()
        if shape < 0.06:
            del comps[5]                    # (a unit one level too high)
            valid = False
        elif shape < 0.12:
            comps.insert(6, "5")            # (one level too deep)
            valid = False
        if not POSIX and any(c != c.rstrip(" .") or c != c.lower() or any(ch in '<>:"|?*' or ord(ch) < 32 for ch in c)
                             for c in comps):
            continue                        # (Windows: no trailing space/dot, no <>:"|?* or control characters, and NTFS
            #                                 folds case, so 77.1.2.3.OLD is the label 77.1.2.3.old, not a foreign name)
        d = top.joinpath(*comps)
        if POSIX and rnd.random() < 0.08:   # (a prefix that is a link into the outside tree)
            k = rnd.randint(1, len(comps) - 1)
            link = top.joinpath(*comps[:k])
            if os.path.lexists(link):
                continue
            link.parent.mkdir(parents=True, exist_ok=True)
            tgt = out / f"t{i}"
            os.symlink(tgt, link)
            d = tgt.joinpath(*comps[k:])
            valid = False
        if os.path.lexists(d):
            continue
        try:
            d.parent.mkdir(parents=True, exist_ok=True)
        except (FileExistsError, NotADirectoryError):
            continue
        if os.path.realpath(d.parent) != str(top.joinpath(*comps[:-1])):
            valid = False                   # (under an earlier link: in the outside tree)
        if POSIX and rnd.random() < 0.08:   # (the unit itself a file, a link or a FIFO)
            how = rnd.choice(["file", "link", "fifo"])
            d.write_bytes(b"u") if how == "file" else os.symlink(out / "dir", d) if how == "link" else os.mkfifo(d)
            continue
        d.mkdir()
        names = {}                          # name -> a regular file of an allowed name?
        for n in _F_ALLOWED[kind]:
            if rnd.random() < 0.85:
                names[n] = flip(d / n, b"P" * rnd.randint(1, 4000))
        npys = [n for n in ("a.npy", "b.npy", "c.npy") if kind == "MIRROR" and rnd.random() < 0.4]
        for n in npys:
            names[n] = flip(d / n, b"N" * rnd.randint(1, 900))
        dirty = False
        pool = _F_FOREIGN + _F_OTHER[kind]
        if not POSIX:                       # (Windows: no trailing space/dot, and NTFS folds case: OK is the unit's ok)
            pool = [n for n in pool if n == n.rstrip(" .") and n.lower() == n or n in ("sub/", "deep/")]
            pool = [n for n in pool if n.lower() not in ("ok", "pack.bin", "roads.zst") or n in _F_OTHER[kind]]
        for n in rnd.sample(pool, rnd.randint(0, 3)) if rnd.random() < 0.5 else []:
            if tag == "T" and kind == "MIRROR" and n.endswith(".npy") and n not in names and mapdata._RX_NPY.fullmatch(n):
                names[n] = flip(d / n, b"mine")     # (a stale MIRROR tmp: any legacy .npy name is the writer's: by design)
                continue
            dirty = True
            if n == "sub/":
                _entry(d / "sub")
            elif n == "deep/":
                _entry(d.joinpath("deep", "v2", "overture", "2025-01-22.0", "roads.3", "14", "4823", "77"))
            else:
                (d / n).write_bytes(b"mine")
        if tag == "T":
            if rnd.random() < 0.8:
                names["ok"] = flip(d / "ok", PACK_OK.encode())
            mode = rnd.choice(["fresh", "stale", "stale", "one fresh"])
            if mode != "fresh":
                aged.append((d, mode))
            if valid and mode == "stale" and not dirty and all(names.values()):
                may_f |= {str(d / n) for n in names}
                may_d.add(str(d))
                must.add(str(d))
            continue
        okmode = rnd.choice(["pack", "pack", "pack crlf", "legacy", "legacy crlf", "damaged", "empty", "none",
                             "unreadable", "dir", "link", "fifo"])
        if not POSIX and okmode in ("unreadable", "link", "fifo"):
            okmode = "pack"
        ok = d / "ok"
        body = {"pack": PACK_OK, "pack crlf": PACK_OK.replace("\n", "\r\n"), "legacy": "0 0\na\nb\n",
                "legacy crlf": "0 0\r\na\r\nb\r\n", "damaged": "\x00\x01 junk", "empty": ""}.get(okmode, PACK_OK)
        if okmode == "dir":
            ok.mkdir()
        elif okmode == "link":
            os.symlink(out / "dir" / "ok", ok)
        elif okmode == "fifo":
            os.mkfifo(ok)
        elif okmode != "none":
            ok.write_bytes(body.encode("latin-1"))
            t = rnd.uniform(1000, 2000)
            os.utime(ok, (t, t))
            if okmode == "unreadable":
                if not_root:
                    os.chmod(ok, 0)
                else:
                    okmode = "pack"
        if valid:
            may_d.add(str(d))
        if valid and okmode in ("pack", "pack crlf", "legacy", "legacy crlf", "damaged", "empty"):
            may_f.add(str(ok))
            if okmode != "empty":           # (a unit of 0 bytes is never over any cap: it may stay)
                must.add(str(ok))
            for n in _F_ALLOWED[kind]:
                if names.get(n):
                    may_f.add(str(d / n))
            if okmode.startswith("legacy"):
                may_f |= {str(d / n) for n in ("a.npy", "b.npy") if names.get(n)}
    for d, mode in aged:
        ns = sorted(os.listdir(d))
        for j, n in enumerate(ns):
            if mode == "one fresh" and j == 0:
                continue
            os.utime(d / n, (old, old), **({"follow_symlinks": False} if POSIX else {}))
        if mode == "one fresh" and not ns:
            continue                        # (the folder itself fresh)
        os.utime(d, (old, old))
        if mode == "one fresh":             # (labelled swept only when all of it is stale)
            may_f -= {str(d / n) for n in ns}
            may_d.discard(str(d))
            must.discard(str(d))
    return may_f, may_d, must


def _inodes(top):
    out = set()
    for dp, dns, fns in os.walk(top):
        for n in fns:
            st = os.lstat(os.path.join(dp, n))
            if stat.S_ISREG(st.st_mode):
                out.add(st.st_ino)
    return out


class FuzzTest(_Base):
    def _make(self, seed):
        rnd = random.Random(seed * 7919 + 13)
        base = Path(self.td) / f"s{seed}"
        top, out = base / "mapdata-mirror", base / "outside"
        top.mkdir(parents=True)
        may_f, may_d, must = _fuzz_tree(rnd, top, out)
        return rnd, base, top, out, may_f, may_d, must

    def _drop(self, base):
        for dp, dns, fns in os.walk(base):
            for n in fns:
                f = os.path.join(dp, n)
                if not os.path.islink(f):
                    os.chmod(f, 0o644)
        shutil.rmtree(base)

    def test_h24_labelled_trees_only_the_labelled_names_go(self):
        went = units = 0
        for seed in range(300):
            rnd, base, top, out, may_f, may_d, must = self._make(seed)
            via, ctx = B._paths()[seed % len(B._paths())]
            with self.subTest(seed=seed, via=via), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                before, outside = _snapshot(top), B._tree_state(out)
                ra, rb = mapdata._Root(str(base)), mapdata._Root(str(base))
                ra.ready(), rb.ready()
                try:
                    wa, wb = mapdata._walk_mirror(ra), mapdata._walk_mirror(rb)
                    mapdata._pass(ra, walked=wa)
                    mapdata._pass(rb, walked=wb) if seed % 2 else mapdata._pass(ra)
                    mapdata._pass(ra)
                finally:
                    ra.close(), rb.close()
                after = _snapshot(top)
                self.assertEqual(set(after) - set(before), set(), "a pruner creates nothing")
                gone = set(before) - set(after)
                self.assertEqual({p for p in gone if before[p][0] != "d"} - may_f, set(), "files outside the labels")
                self.assertEqual({p for p in gone if before[p][0] == "d"} - may_d, set(), "folders outside the labels")
                self.assertEqual({p: after[p] for p in after}, {p: before[p] for p in after}, "nothing replaced")
                self.assertEqual(B._tree_state(out), outside, "the outside tree byte-identical")
                self.assertEqual({p for p in must if os.path.lexists(p)}, set(), "a labelled unit left over")
                went += len(gone)
                units += len(must)
            self._drop(base)
        self.assertGreater(units, 120)
        self.assertGreater(went, 300)

    def _mutating(self, seed, via):
        rnd, base, top, out, may_f, may_d, must = self._make(seed)
        away = base / "away"
        away.mkdir()
        keep = {os.lstat(p).st_ino for p, v in _snapshot(top).items() if v[0] == "f" and p not in may_f}
        outside = B._tree_state(out)
        n = [0]

        def mutate():
            if rnd.random() > 0.3:
                return
            n[0] += 1
            dirs, files = [], []
            for dp, dns, fns in os.walk(top):
                dirs += [os.path.join(dp, x) for x in dns if not os.path.islink(os.path.join(dp, x))]
                files += [os.path.join(dp, x) for x in fns if os.path.isfile(os.path.join(dp, x))
                          and not os.path.islink(os.path.join(dp, x))]
            how = rnd.choice(["dir link", "dir link", "dir out", "file link", "file dir", "dir twin"])
            try:
                if how.startswith("dir") and dirs:
                    d = rnd.choice(dirs)
                    if how == "dir out":
                        os.rename(d, away / f"m{n[0]}")
                    else:
                        os.rename(d, f"{d}.away~{n[0]}")
                        if how == "dir twin":       # (a real folder with an ok and payload names: at a unit's
                            shutil.copytree(out / "dir", d)     # path it is the grammar's, and may go: not kept)
                        else:
                            os.symlink(out / "dir", d)
                elif how.startswith("file") and files:
                    f = rnd.choice(files)
                    os.rename(f, f"{f}.moved~{n[0]}")
                    os.mkdir(f) if how == "file dir" else os.symlink(out / "file.bin", f)
            except OSError:
                pass

        def hooked(real):
            def call(*a, **kw):
                with contextlib.ExitStack() as es:
                    for c, r in reals.items():
                        es.enter_context(mock.patch(f"os.{c}", r))
                    mutate()
                return real(*a, **kw)
            return call
        calls = ("unlink", "rmdir", "listdir", "open") if via == "fd" else ("listdir",)
        reals = {c: getattr(os, c) for c in calls}
        with contextlib.ExitStack() as es:
            es.enter_context(mock.patch.object(mapdata, "MIRROR_MB", 1e-9))
            if via == "path":
                es.enter_context(mock.patch.object(mapdata, "_DIR_FD", False))
            r = mapdata._Root(str(base))
            r.ready()
            for c in calls:
                es.enter_context(mock.patch(f"os.{c}", hooked(reals[c])))
            try:
                mapdata._pass(r)
                mapdata._pass(r)
            finally:
                r.close()
        self.assertEqual(B._tree_state(out), outside, f"seed {seed}: the outside tree byte-identical")
        self.assertEqual(keep - _inodes(base), set(), f"seed {seed}: a file outside the labels was unlinked")
        self._drop(base)
        return n[0]

    @unittest.skipUnless(POSIX and mapdata._DIR_FD, "descriptors")
    def test_h25_fd_tree_mutated_at_every_call(self):
        self.assertGreater(sum(self._mutating(seed, "fd") for seed in range(250)), 500)

    @unittest.skipUnless(POSIX, "symlinks")
    def test_h25_path_tree_mutated_at_every_listing(self):
        # (the path fallback's listings only: a swap right at an unlink or rmdir is K3, test_h7 / test_h8)
        self.assertGreater(sum(self._mutating(seed, "path") for seed in range(250)), 40)


# --- re-attack (HEAD 082a5b0c4): only what e5a7e3154 (a DEC / LANES 'ok' opened and checked, never read) and
# 082a5b0c4 (an unusable .grew holds the credit at the threshold) could have broken. R1-R6: the marker; R7-R10: .grew;
# R11-R12: Windows stand-ins (st_nlink 0). ------------------------------------------------------------------------------

def _guarded(test, fn, secs=30):
    """fn() in a thread: fails when it has not returned after secs (a blocking open); its exception re-raised."""
    out = []

    def go():
        try:
            fn()
            out.append(None)
        except BaseException as e:  # noqa: BLE001
            out.append(e)
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(secs)
    test.assertFalse(t.is_alive(), "the pruner blocked")
    if out[0] is not None:
        raise out[0]


def _outside(td, body=b"key\n{}", mt=1000.0):
    out = Path(td) / "outside"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    (out / "precious").write_bytes(body)
    os.utime(out / "precious", (mt, mt))
    return out / "precious"


def _unit_payload(kind):
    return {"MIRROR": mapdata.PACK_FILE, "DEC": roadlayercache.BLOB}.get(kind)


class ReattackMarkerTest(_Base):
    """(a) the DEC / LANES marker is no longer read: is it still the listed regular file, ok-last, 'gone'?"""

    @unittest.skipUnless(POSIX, "mkfifo, links")
    def test_r1_dec_lanes_ok_swapped_at_its_open(self):
        # between the eviction's lstat of 'ok' and _read_ok's open, 'ok' becomes something else of the same size and
        # mtime: nothing of the unit is unlinked in that pass, nothing blocks, nothing outside changes
        hows = ("fifo", "fifo+writer", "link", "hard link", "dir", "twin", "gone")
        for (via, ctx), kind, tail, how in ((v, k, t, h) for v in B._paths() for k in ("DEC", "LANES")
                                            for t in ("", ".1.2.3.old") for h in hows):
            leaf = "5." + kind.lower() + tail
            with self.subTest(via=via, leaf=leaf, how=how), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = _entry(_real(top, leaf), kind)
                ok, pay = e / "ok", _unit_payload(kind)
                out = _outside(self.td)
                held = []

                def swap():
                    if how == "twin":
                        os.rename(ok, e / "moved")      # (another inode: never the number freed by a remove)
                        ok.write_bytes(b"key\n{}")
                        os.utime(ok, (1000.0, 1000.0))
                        return
                    os.remove(ok)
                    if how.startswith("fifo"):
                        os.mkfifo(ok)
                        if how == "fifo+writer":
                            held.append(os.open(ok, os.O_RDWR | os.O_NONBLOCK))
                    elif how == "link":
                        os.symlink(out, ok)
                    elif how == "hard link":
                        os.link(out, ok)
                    elif how == "dir":
                        ok.mkdir()
                        (ok / "x").write_bytes(b"k")
                done = []

                def run():
                    with _before("open", lambda t: t == str(ok), swap) as d:
                        self._pass()
                    done.extend(d)
                try:
                    _guarded(self, run)
                    self.assertEqual(len(done), 1, "the marker was opened")
                    if pay:
                        self.assertTrue((e / pay).exists(), "no payload goes for a marker that is not the one listed")
                    self.assertEqual(os.path.lexists(ok), how != "gone", "what is at 'ok' now is not unlinked")
                    if how == "dir":
                        self.assertTrue((ok / "x").exists())
                    self.assertEqual((out.read_bytes(), out.stat().st_mtime), (b"key\n{}", 1000.0))
                    self.assertEqual(out.stat().st_nlink, 2 if how == "hard link" else 1)
                    _guarded(self, self._pass)          # (the next pass: its own walk of the tampered unit)
                    _guarded(self, self._pass)
                    self.assertEqual((out.read_bytes(), out.stat().st_mtime), (b"key\n{}", 1000.0))
                    if how in ("fifo", "fifo+writer", "link", "dir"):
                        self.assertTrue(os.path.lexists(ok), "a non-file at 'ok' is never unlinked")
                        if pay:
                            self.assertTrue((e / pay).exists(), "a unit without a regular 'ok' has no payload")
                finally:
                    for fd in held:
                        os.close(fd)

    @unittest.skipUnless(POSIX, "mkfifo, links")
    def test_r2_a_non_file_at_ok_is_no_unit_and_does_not_stop_the_pass(self):
        # from the start: a FIFO, a link (to a file, a folder, a device), a folder at a DEC / LANES 'ok': not a unit
        # (nothing of it goes, nothing blocks), and the real entry next to it is still evicted over the cap
        hows = ("fifo", "link to a file", "link to a folder", "link to a device", "dir", "hard link")
        for (via, ctx), kind, tail, how in ((v, k, t, h) for v in B._paths() for k in ("DEC", "LANES")
                                            for t in ("", ".1.2.3.old") for h in hows):
            leaf = "5." + kind.lower() + tail
            with self.subTest(via=via, leaf=leaf, how=how), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = _entry(_real(top, leaf), kind)
                ok, pay = e / "ok", _unit_payload(kind)
                out = _outside(self.td)
                os.remove(ok)
                if how == "fifo":
                    os.mkfifo(ok)
                elif how == "link to a file":
                    os.symlink(out, ok)
                elif how == "link to a folder":
                    os.symlink(out.parent, ok)
                elif how == "link to a device":
                    os.symlink("/dev/zero", ok)
                elif how == "hard link":
                    os.link(out, ok)
                else:
                    ok.mkdir()
                    (ok / "x").write_bytes(b"k")
                v = B._gentries(top, 1)[0]
                before = _snapshot(out.parent)
                _guarded(self, self._pass)
                _guarded(self, self._pass)
                self.assertFalse(v.exists(), "the real entry is evicted: the pass is not stopped by the non-unit")
                self.assertEqual(out.read_bytes(), b"key\n{}")
                self.assertEqual(sorted(_snapshot(out.parent)), sorted(before))
                if how == "hard link":      # (a regular file: a unit; only the name in the mirror goes)
                    self.assertFalse(e.exists())
                    self.assertEqual(out.stat().st_nlink, 1)
                else:
                    self.assertTrue(os.path.lexists(ok), "a non-file at 'ok' is never unlinked")
                    if pay:
                        self.assertTrue((e / pay).exists(), "a unit without a regular 'ok' has no payload")
                    if how == "dir":
                        self.assertTrue((ok / "x").exists())

    @unittest.skipUnless(POSIX, "sparse files")
    def test_r3_a_sparse_huge_marker_is_never_read(self):
        # DEC / LANES: a 1 TiB sparse 'ok' costs no read and the unit goes like any other; MIRROR: still at most the
        # 64 KiB of a legacy list, then "skipped" (validated as before: nothing unlinked)
        for (via, ctx), kind in ((v, k) for v in B._paths() for k in ("DEC", "LANES", "MIRROR")):
            with self.subTest(via=via, kind=kind), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = _entry(_real(top, {"MIRROR": "5"}.get(kind, "5." + kind.lower())), kind, ok=b"key\n{}")
                os.truncate(e / "ok", 1 << 40)
                os.utime(e / "ok", (1000.0, 1000.0))
                got, real = [], os.read

                def read(fd, n):
                    b = real(fd, n)
                    got.append(len(b))
                    return b
                t0 = time.monotonic()
                with mock.patch("os.read", side_effect=read):
                    _guarded(self, self._pass)
                self.assertLess(time.monotonic() - t0, 10)
                if kind == "MIRROR":
                    self.assertLessEqual(sum(got), 65537 + 512)
                    self.assertTrue((e / "ok").exists() and (e / mapdata.PACK_FILE).exists(),
                                    "MIRROR: a marker that cannot be read whole: nothing unlinked")
                else:
                    self.assertEqual(got, [], "no byte of a DEC / LANES marker is read")
                    self.assertFalse(e.exists(), "evicted over the cap")

    def test_r4_ok_last_and_kept_when_the_marker_is_not_read(self):
        # DEC: roads.zst that will not go keeps its 'ok' ("kept"); then roads.zst is unlinked before 'ok'
        for (via, ctx), tail in ((v, t) for v in B._paths() for t in ("", ".1.2.3.old")):
            with self.subTest(via=via, tail=tail), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = _entry(_real(top, "5.dec" + tail), "DEC")
                blob, order = str(e / roadlayercache.BLOB), []

                def locked(t, do):
                    if t == blob:
                        raise PermissionError(errno.EACCES, "mapped", t)
                    order.append(t)
                    return do()
                with B._unlink_hook(locked):
                    self._pass()
                self.assertEqual(order, [], "nothing unlinked while the payload stays")
                self.assertTrue((e / "ok").exists() and os.path.exists(blob))

                def note(t, do):
                    order.append(os.path.basename(t))
                    return do()
                with B._unlink_hook(note):
                    self._pass()
                self.assertEqual(order, [roadlayercache.BLOB, "ok"])
                self.assertFalse(e.exists())

    def test_r4_ok_vanished_at_its_open_is_absent(self):
        # 'gone' as before: the marker removed (another pruner's end) between the lstat and the open: nothing unlinked
        # by this pruner, and the folder goes only when empty
        for (via, ctx), kind in ((v, k) for v in B._paths() for k in ("DEC", "LANES")):
            with self.subTest(via=via, kind=kind), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                e = _entry(_real(top, "5." + kind.lower()), kind)
                unlinked, rm = [], os.unlink

                def note(t, do):
                    unlinked.append(t)
                    return do()

                def other_pruner():         # (payload first, 'ok' last: its whole eviction)
                    for n in (roadlayercache.BLOB, "ok"):
                        if (e / n).exists():
                            rm(e / n)
                with _before("open", lambda t: t == str(e / "ok"), other_pruner) as done, B._unlink_hook(note):
                    self._pass()
                self.assertEqual(len(done), 1)
                self.assertEqual(unlinked, [])
                self.assertFalse(e.exists(), "the emptied folder is removed")

    def test_r5_mirror_marker_is_still_read_and_validated(self):
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx, mock.patch.object(mapdata, "MIRROR_MB", 1e-9):
                top = self._fresh()
                B._gentries(top, 1)
                _entry(_real(top, "5.dec"), "DEC")
                _entry(_real(top, "5.lanes"), "LANES")
                _entry(_real(top, "6.dec.1.2.3.old"), "DEC")
                seen, real = set(), mapdata._read_ok

                def spy(name, st, dir_fd=None, content=True):
                    seen.add((os.path.basename(os.path.dirname(_target(name, dir_fd))), content))
                    return real(name, st, dir_fd=dir_fd, content=content)
                with mock.patch.object(mapdata, "_read_ok", spy):
                    self._pass()
                self.assertEqual(seen, {("0", True), ("5.dec", False), ("5.lanes", False), ("6.dec.1.2.3.old", False)})
                # a legacy MIRROR marker: only the arrays it lists go; over 64 KiB: nothing goes
                top = self._fresh()
                a = _entry(_real(top, "1"), ok=b"0 0\na\n")
                os.remove(a / mapdata.PACK_FILE)
                (a / "a.npy").write_bytes(b"a" * 100)
                (a / "b.npy").write_bytes(b"b" * 100)
                big = _entry(_real(top, "2"), ok=b"0 0\na\n" + b"zz\n" * 30000)
                os.remove(big / mapdata.PACK_FILE)
                (big / "a.npy").write_bytes(b"a" * 100)
                self._pass()
                self.assertEqual(os.listdir(a), ["b.npy"])
                self.assertEqual(sorted(os.listdir(big)), ["a.npy", "ok"])
                if POSIX:                   # a MIRROR marker swapped for a FIFO at its open: nothing goes, no block
                    top = self._fresh()
                    m = B._gentries(top, 1)[0]

                    def swap():
                        os.remove(m / "ok")
                        os.mkfifo(m / "ok")

                    def run():
                        with _before("open", lambda t: t == str(m / "ok"), swap):
                            self._pass()
                    _guarded(self, run)
                    self.assertTrue((m / mapdata.PACK_FILE).exists())

    @unittest.skipUnless(POSIX, "mkfifo, devices")
    def test_r6_read_ok_without_content_still_checks_the_file(self):
        d = Path(self.td) / "r6"
        d.mkdir()
        (d / "f").write_bytes(b"key\n{}")
        (d / "g").write_bytes(b"key\n{}x")
        os.utime(d / "g", ns=(os.stat(d / "f").st_atime_ns, os.stat(d / "f").st_mtime_ns))
        os.mkfifo(d / "fifo")
        (d / "dir").mkdir()
        os.symlink(d / "f", d / "link")
        os.symlink("/dev/zero", d / "dev")
        st = os.lstat(d / "f")
        dfd = os.open(d, os.O_RDONLY)
        try:
            for name, want in (("f", b""), ("g", None), ("fifo", None), ("dir", None), ("link", None),
                               ("dev", None), ("none", mapdata._GONE)):
                for kw, nm in (({}, str(d / name)), ({"dir_fd": dfd}, name)):
                    with self.subTest(name=name, kw=bool(kw)):
                        got = []
                        _guarded(self, lambda: got.append(mapdata._read_ok(nm, st, content=False, **kw)), secs=5)
                        if isinstance(want, bytes):
                            self.assertEqual(got[0], want)
                        else:
                            self.assertIs(got[0], want)
            for dev in ("/dev/zero", "/dev/null"):      # (the device itself, as if swapped in under the name)
                got = []
                _guarded(self, lambda: got.append(mapdata._read_ok(dev, st, content=False)), secs=5)
                self.assertIsNone(got[0])
            self.assertEqual(mapdata._read_ok(str(d / "f"), st), b"key\n{}")
            with mock.patch("os.open", side_effect=OSError(errno.EMFILE, "x")):
                with self.assertRaises(OSError):
                    mapdata._read_ok(str(d / "f"), st, content=False)
            real, fds = os.open, []

            def opened(*a, **kw):
                fds.append(real(*a, **kw))
                return fds[-1]
            with mock.patch("os.open", side_effect=opened):
                mapdata._read_ok(str(d / "f"), st, content=False)
                mapdata._read_ok(str(d / "g"), st, content=False)
            for fd in fds:                              # (the early return closes its descriptor)
                with self.assertRaises(OSError):
                    os.fstat(fd)
        finally:
            os.close(dfd)


def _grew_set(grew, out, how):
    """Whatever is at grew replaced by `how` (never written through)."""
    if grew.is_dir() and not grew.is_symlink():
        shutil.rmtree(grew)
    elif os.path.lexists(grew):
        os.remove(grew)
    if how == "folder":
        grew.mkdir()
        (grew / "x").write_bytes(b"k")
    elif how == "link":
        os.symlink(out, grew)
    elif how == "fifo":
        os.mkfifo(grew)
    elif how == "hard link":
        os.link(out, grew)
    elif isinstance(how, int):
        grew.write_bytes(b"\0" * how)


GREW_BAD = ("folder", "link", "fifo", "hard link") if POSIX else ("folder",)


@contextlib.contextmanager
def _grew_stat(**over):
    """What the pruner's stat of .grew returns, with fields replaced (a Windows stat that could not open the file:
    st_nlink 0, st_ino 0; a reparse point: st_file_attributes). os.fstat (the workers' check) is the real one."""
    def make(real):
        def call(p, *a, **kw):
            st = real(p, *a, **kw)
            if not isinstance(p, int) and os.path.basename(os.fspath(p)) == ".grew":
                d = {k: getattr(st, k) for k in ("st_mode", "st_ino", "st_dev", "st_size", "st_nlink", "st_mtime",
                                                 "st_mtime_ns")}
                d.update(over)
                return types.SimpleNamespace(**d)
            return st
        return call
    with mock.patch("os.stat", side_effect=make(os.stat)), mock.patch("os.lstat", side_effect=make(os.lstat)):
        yield


class ReattackGrewTest(_Base):
    """(b) the credit held at the threshold while .grew is unusable; (c) st_nlink 0."""

    def test_r7_unusable_grew_is_one_pass_per_throttle_and_one_log_line(self):
        with self.assertLogs("earthd.mapdata", "INFO") as logs:
            mapdata.log.info("(so assertLogs never fails empty)")
            for (via, ctx), how in ((v, h) for v in B._paths() for h in GREW_BAD):
                with self.subTest(via=via, how=how), ctx:
                    top = self._fresh()
                    out = _outside(self.td, b"p")
                    p = B._pruner(self.td)
                    try:
                        _grew_set(top / ".grew", out, how)
                        n = p.passes
                        for _ in range(240):            # (20 minutes of the thread's 5 s poll)
                            p.clock.t += mapdata.POLL_S
                            p.step()
                        self.assertIn(p.passes - n, (10, 11), "a pass per MIRROR_PRUNE_S, not per look")
                        self.assertLessEqual(p.credit, B.THR, "the credit is held, it does not grow")
                        n = p.passes
                        with mock.patch.object(mapdata, "_pass", return_value=(0, False)):
                            for _ in range(240):        # (every pass incomplete: MIRROR_RETRY_S, as without .grew)
                                p.clock.t += mapdata.POLL_S
                                p.step()
                        self.assertLessEqual(p.passes - n, 1200 / mapdata.MIRROR_RETRY_S + 1)
                        self.assertLessEqual(p.credit, B.THR)
                        self.assertTrue(os.path.lexists(top / ".grew"))
                        self.assertEqual(out.read_bytes(), b"p")
                    finally:
                        p.root.close()
        self.assertEqual(sum(".grew is not a file" in m for m in logs.output), 1, "logged once")

    def test_r8_grew_flapping_between_every_kind_never_storms(self):
        # .grew replaced at random at every poll (absent, a file of 0-3 bytes, each unusable kind) for 50 minutes: at
        # most a pass per MIRROR_PRUNE_S, nothing under the cap evicted, nothing outside touched, a finite credit;
        # once it is gone for good, at most one more pass
        kinds = (None, 0, 1, 2, 3) + GREW_BAD
        for (via, ctx), seed in ((v, s) for v in B._paths() for s in range(6)):
            with self.subTest(via=via, seed=seed), ctx:
                rnd = random.Random(seed)
                top = self._fresh()
                mine = B._gentries(top, 2, nbytes=10000)
                out = _outside(self.td, b"p")
                p = B._pruner(self.td)
                try:
                    n = p.passes
                    for _ in range(600):
                        if rnd.random() < 0.7:
                            _grew_set(top / ".grew", out, rnd.choice(kinds))
                        p.clock.t += mapdata.POLL_S
                        p.step()
                    self.assertLessEqual(p.passes - n, 3000 / mapdata.MIRROR_PRUNE_S + 1)
                    self.assertTrue(math.isfinite(p.credit))
                    self.assertLessEqual(p.credit, 600 * (B.THR + 3 * mapdata.SIGNAL_UNIT))
                    _grew_set(top / ".grew", out, None)
                    p.clock.t += 1000
                    p.step()
                    n = p.passes
                    for _ in range(10):
                        p.clock.t += 1000
                        p.step()
                    self.assertLessEqual(p.passes - n, 1, "no .grew, no signal: the passes end")
                    self.assertTrue(all((d / "ok").exists() and (d / mapdata.PACK_FILE).exists() for d in mine))
                    self.assertEqual((out.read_bytes(), out.stat().st_nlink), (b"p", 1))
                finally:
                    p.root.close()

    @unittest.skipUnless(POSIX, "mkfifo, sparse files")
    def test_r9_unusable_at_the_first_look_then_a_forged_size(self):
        # the first look sees a FIFO (no baseline taken), then .grew is a sparse 1 PiB file: one pass for it, not a
        # pass per look; never in the total; no entry under the cap evicted
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx:
                top = self._fresh()
                mine = B._gentries(top, 2, nbytes=10000)
                os.mkfifo(top / ".grew")
                p = mapdata._Pruner(self.td)
                p.clock = B._Clock()
                try:
                    p.step()                            # (the start-time prune)
                    self.assertIs(p.seen, mapdata._UNUSABLE)
                    os.remove(top / ".grew")
                    with open(top / ".grew", "wb") as f:
                        f.truncate(1 << 50)
                    self.assertEqual(self._walk()[2], 2 * (10000 + len(PACK_OK)))
                    n = p.passes
                    for _ in range(8):
                        p.clock.t += 1000
                        p.step()
                    self.assertEqual(p.passes - n, 1)
                    self.assertTrue(math.isfinite(p.credit) and p.credit < B.THR)
                    self.assertTrue(all((d / "ok").exists() and (d / mapdata.PACK_FILE).exists() for d in mine))
                finally:
                    p.root.close()

    def test_r10_the_fallback_pass_evicts_for_real_and_never_enters_grew(self):
        # .grew is a folder (or a link to one) holding a whole grammar-shaped tree, the mirror over its cap: the pass
        # the fallback gives cuts the mirror to its goal (the oldest first), and the tree at .grew is neither counted
        # nor touched
        for (via, ctx), how in ((v, h) for v in B._paths() for h in (("folder", "link") if POSIX else ("folder",))):
            with self.subTest(via=via, how=how), ctx:
                top = self._fresh()
                mine = B._gentries(top, 4)              # (156 KB over a cap of 100 KB, goal 80 KB)
                tree = top / ".grew" if how == "folder" else Path(self.td) / "outside-tree"
                shutil.rmtree(tree, ignore_errors=True)
                B._gentries(tree, 3, t0=10.0)
                _entry(_real(tree, "5.dec.1.2.3.old"), "DEC")
                _entry(_real(tree, "6.lanes"), "LANES", mt=10.0)
                if how == "link":
                    os.symlink(tree, top / ".grew")
                before = _snapshot(tree)
                self.assertEqual(self._walk()[2], 4 * (39000 + len(PACK_OK)), ".grew is not in the total")
                p = B._pruner(self.td)                  # (its first step: the credit held, a pass)
                try:
                    self.assertEqual(p.passes, 1)
                    self.assertEqual([(d / "ok").exists() for d in mine], [False, False, True, True])
                    p.note(5 * B.THR)                   # (this process's own publishes still count)
                    p.clock.t += 1000
                    self.assertEqual(p.step(), (0, True))
                    self.assertEqual(_snapshot(tree), before)
                    self.assertTrue(os.path.lexists(top / ".grew"))
                finally:
                    p.root.close()
                if how == "link":
                    os.remove(top / ".grew")

    def test_r11_nlink_0_is_not_a_link_and_a_reparse_point_is_unusable(self):
        # (c) Windows stand-ins, simulated at the pruner's stat: st_nlink 0 / st_ino 0 (a stat that could not open
        # the file) on the workers' own one-link file is the normal signal (a pass per signal, none without); a
        # regular file that is a reparse point, or a folder with st_nlink 0, is unusable (a pass per throttle)
        for via, ctx in B._paths():
            with self.subTest(via=via, case="one link, reported 0"), ctx, _grew_stat(st_nlink=0, st_ino=0):
                top = self._fresh()
                p = B._pruner(self.td)
                try:
                    for _ in range(3):
                        p.clock.t += 1000
                        p.step()
                    self.assertEqual(p.passes, 0, "no signal, no pass")
                    for i in range(3):
                        mapdata._signal_reset()
                        mapdata._signal(str(top), 400 * mapdata.SIGNAL_UNIT)
                        p.clock.t += 1000
                        p.step()
                        self.assertEqual(p.passes, i + 1)
                    self.assertIsNot(p.seen, mapdata._UNUSABLE)
                    for _ in range(3):
                        p.clock.t += 1000
                        p.step()
                    self.assertEqual(p.passes, 3)
                finally:
                    p.root.close()
            for case, over, how in (("reparse file", {"st_file_attributes": 0x400, "st_nlink": 1}, 5),
                                    ("reparse file, nlink 0", {"st_file_attributes": 0x400, "st_nlink": 0}, 5),
                                    ("folder, nlink 0", {"st_nlink": 0}, "folder")):
                with self.subTest(via=via, case=case), ctx, _grew_stat(**over):
                    top = self._fresh()
                    p = B._pruner(self.td)
                    try:
                        _grew_set(top / ".grew", None, how)
                        n = p.passes
                        for _ in range(3):
                            p.clock.t += 1000
                            p.step()
                        self.assertIs(p.seen, mapdata._UNUSABLE)
                        self.assertEqual(p.passes - n, 3)
                        self.assertTrue(os.path.lexists(top / ".grew"))
                    finally:
                        p.root.close()

    # WITNESS (P3, simulated; Windows only): a hard-linked .grew whose stat cannot open it (st_nlink 0: no link count) is taken for the workers' file, while the workers (fstat: 2 links) refuse it: silenced as in H21 for as long as both hold
    @unittest.expectedFailure
    @unittest.skipUnless(POSIX, "os.link")
    def test_r12_hard_linked_grew_with_nlink_0_does_not_silence_the_workers(self):
        for via, ctx in B._paths():
            with self.subTest(via=via), ctx, _grew_stat(st_nlink=0):
                top = self._fresh()
                out = _outside(self.td, b"p")
                p = B._pruner(self.td)
                try:
                    os.link(out, top / ".grew")
                    p.step()
                    n = p.passes
                    for _ in range(3):
                        mapdata._signal_reset()
                        mapdata._signal(str(top), 400 * mapdata.SIGNAL_UNIT)
                        p.clock.t += 1000
                        p.step()
                    self.assertEqual(out.read_bytes(), b"p")
                    self.assertEqual(p.passes - n, 3, "a pass per MIRROR_PRUNE_S while no worker can signal")
                finally:
                    p.root.close()


if __name__ == "__main__":
    unittest.main()
