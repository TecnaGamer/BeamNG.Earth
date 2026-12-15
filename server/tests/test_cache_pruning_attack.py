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


if __name__ == "__main__":
    unittest.main()
