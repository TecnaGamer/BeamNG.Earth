"""An independent attack on the mapdata-mirror pruner's deletion boundary (tq1660, design 3: the path grammar). One
test per hypothesis: a passing test refutes it (kept as a regression); a failing one is a witness, marked
expectedFailure with a 'WITNESS:' line (the builder fixes it and removes the mark). Hypotheses table:
~/bnge-aiops/handoffs/tq1660-attack.md. Nothing here edits product code; the fixtures are test_cache_pruning's."""
import contextlib
import errno
import os
import random
import shutil
import stat
import sys
import tempfile
import threading
import time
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
    @unittest.expectedFailure
    def test_h1_dec_marker_over_64k_is_evicted(self):
        self._run("DEC", "5.dec", 70000)

    # WITNESS: a LANES unit whose 'ok' (the whole lane graph) is over 64 KiB is never evicted or swept
    @unittest.expectedFailure
    def test_h1_lanes_marker_over_64k_is_evicted(self):
        self._run("LANES", "5.lanes", 70000)

    # WITNESS: unevictable units stay in the total: over the cap, every pass evicts every other entry, the newest too
    @unittest.expectedFailure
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

    # WITNESS: anything but a one-link regular file at .grew (a folder, a link, a FIFO, a hard-linked file) silences every worker: no credit, no pass until the next start
    @unittest.expectedFailure
    def test_h21_a_non_file_at_grew_does_not_silence_the_workers(self):
        top = self._fresh()
        p = B._pruner(self.td)
        try:
            (top / ".grew").mkdir()
            p.step()
            c = p.credit
            for _ in range(3):
                mapdata._signal_reset()
                mapdata._signal(str(top), 400 * mapdata.SIGNAL_UNIT)   # (three workers, 400 MiB each)
                p.clock.t += 1000
                p.step()
            self.assertGreater(p.credit + 1e6 * p.passes, c, "the workers' growth reaches the pruner")
        finally:
            p.root.close()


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


if __name__ == "__main__":
    unittest.main()
