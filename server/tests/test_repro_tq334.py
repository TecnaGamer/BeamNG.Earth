"""tq334 (Codex r331b P1-3, review at 268e58007): in an endpoint session (revisit.ENDPOINT_ENV, tq187) one start's token
keys everything it keeps, but the endpoint's answer under that token is not stable.

dem.Dem._endpoint_standin() sets `partial` without faulting the revisit scope, so a build read on the live endpoint is
complete and kept. A profile square kept on disk (blockworker._square_disk, kind "rssq": its name is the region, square,
cells' road revisions and ground function's tag; nothing of the elevation answer) is shared by every worker process of
the start. If the endpoint's data changes during the session, a later read can get a different answer, still under the
same token and so in the same cache namespace (revisit.code_key holds the token, not the answer). A neighbouring square
solved on the new answer then sits beside the kept square on other ground (a seam), and the kept square is still served.
Reachable across worker processes (each has its own Dem, LRU and stand-in memory; the disk is shared); within one worker
the decoded LRU keeps the first answer until it lets the tile go (residual, Codex r334c P2: no deterministic test).

The fix (tq334-redesign.md, amendment 1): the session answer LEDGER. Under one token a read of Mapterhorn tile K is
unfaulted only if its answer's digest is the one the server process (demledger, earthfast's demledger.rs) bound for K
first; any other answer, and every ledger failure, faults the read (revisit.fault: short, nothing made from it kept).
So the assertions here are "the second answer is faulted / never two keepable answers", not "the same answer" (a
player can still see a step until the endpoint agrees again or the server restarts: decision D1).

Witnesses (tq334-redesign.md section 9): W1 test_second_worker_reads_the_changed_answer, W2 test_same_key_two_answers
(both red on dev by assertion), W3 two real processes, W4 ledger failures through the Dem, W5 bad bodies, W6 every
origin, W7 parity, W8 determinism; MirrorBypassTest (W6, the decoded mirror). The ledger's own rules: test_demledger.py."""
import contextlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fast  # noqa: E402
import revisit  # noqa: E402

TOKEN = "s" + "5a" * 12     # (a start's own token, as new_endpoint_session_value makes)
ZOOM = 12                   # (the zoom the test's ground samples)
STEP = 3.0                  # (m: the endpoint's ground after its data changed, over before)
K = (12, 1194, 1550)        # (the z12 tile of 40 N 75 W: no file list asked, no pack: the stand-in's)
LEDGER_ENV = "BNGE_DEM_LEDGER_KEY"


def _tile(h):
    """A valid Terrarium PNG (512 px) of one height h."""
    from PIL import Image
    v = int(round((h + 32768.0) * 256.0))
    a = np.zeros((512, 512, 3), np.uint8)
    a[..., 0], a[..., 1], a[..., 2] = v >> 16, (v >> 8) & 255, v & 255
    buf = io.BytesIO()
    Image.fromarray(a).save(buf, "PNG")
    return buf.getvalue()


def _webp(tag):
    """A body whose RIFF/WebP container is whole (one VP8L chunk holding tag) but that does not decode."""
    chunk = b"VP8L" + struct.pack("<I", len(tag)) + tag + b"\x00" * (len(tag) % 2)
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


@contextlib.contextmanager
def _ledger(tok=TOKEN):
    """The session's ledger started in this process for tok, as earthd's start does after minting the token, when the
    ledger exists (the fix); else nothing (dev: the witnesses then fail by their assertions, not by an import). ENV is
    put back after."""
    with mock.patch.dict(os.environ):
        try:
            import demledger
            demledger._native()
        except Exception:
            demledger = None
        if demledger is None:
            yield None
            return
        demledger.start(tok)
        try:
            yield demledger
        finally:
            demledger.stop()


def _token(tok=TOKEN):
    """revisit's frozen state: an endpoint session with start token tok (None: a plain on value), the key caches made
    again; tok False: a pinned session."""
    state = (False, None) if tok is False else (True, tok)
    return mock.patch.multiple(revisit, _endpoint=[state], _switches=[], _code=[])


class ChangingEndpoint:
    """netfetch.Fetcher stand-in for the live Mapterhorn endpoint: every tile a valid Terrarium PNG of one height,
    10 m + STEP * gen (gen: bumped by the test when the endpoint's data changes)."""

    def __init__(self):
        self.gen, self.calls = 0, []
        self.lock = threading.Lock()

    def get(self, url, *, kind="demand", headers=None, max_bytes=None):
        import netfetch
        if url.endswith("/download_urls.json"):
            raise netfetch.HostUnavailable("no coverage list in this test")
        with self.lock:
            self.calls.append(url)
            h = 10.0 + STEP * self.gen
        return SimpleNamespace(body=_tile(h))

    def miss_alive(self, path, url):
        return False

    def register_chain(self, name, urls):
        pass


class Scripted:
    """netfetch.Fetcher stand-in for the live endpoint: answer(url) gives the body, or None for a 404. calls: the tile
    URLs asked, in order. miss: whether a remembered 404 is alive (fetcher.miss_alive)."""

    def __init__(self, answer):
        self.answer, self.calls, self.miss = answer, [], False

    def get(self, url, *, kind="demand", headers=None, max_bytes=None):
        import netfetch
        if url.endswith("/download_urls.json"):
            raise netfetch.HostUnavailable("no coverage list in this test")
        self.calls.append(url)
        body = self.answer(url)
        if body is None:
            raise netfetch.NotFound("404", url)
        return SimpleNamespace(body=body)

    def miss_alive(self, path, url):
        return self.miss

    def register_chain(self, name, urls):
        pass


def _close_store(cache_dir):
    """The pack store revisit opened for cache_dir let go (its writer's and packs' handles closed): revisitpack keeps
    one per folder for the process."""
    import revisitpack
    with revisitpack._stores_lock:
        s = revisitpack._stores.pop(os.path.abspath(cache_dir), None)
    if s is None:
        return
    try:
        s._close_writer()
    except Exception:
        pass
    for p in list(getattr(s, "packs", {}).values()):
        try:
            p.close()
        except Exception:
            pass


def _expire_raw(r):
    with r._lock:
        for mk, (_, data) in list(r._standins.items()):
            r._standins[mk] = (0.0, data)       # (its STANDIN_TTL_S over)


def _reader(root, fetcher):
    import dem as demmod
    r = demmod.Dem(os.path.join(root, "dem"), fetcher=fetcher)
    r.cdn_release = None        # (no pinned packs: this start has no archive binding)
    return r


@unittest.skipUnless(fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= 697, "earthfast with roadsys_square required")
class EndpointAnswerChangeTest(unittest.TestCase):
    def setUp(self):
        import hklidar
        import roadsys
        # (the squares must really be kept: BNE_REVISIT_SKIP=rssq or BNE_REVISIT=off in the environment would keep
        # nothing and make every later lookup a miss; revisit reads both once, at import). The road system's counters
        # and square locks are put back as they were.
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("BNE_REVISIT_SKIP", None)
        for p in (mock.patch.object(revisit, "SKIP", set()), mock.patch.object(revisit, "ON", True),
                  mock.patch.dict(roadsys.STATS), mock.patch.dict(roadsys._sq_locks),
                  mock.patch.dict(hklidar._AT)):
            p.start()
            self.addCleanup(p.stop)
        roadsys.clear_memory()
        self.addCleanup(roadsys.clear_memory)

    def _run(self, change):
        """Square A (-1, 0) solved and kept on disk by worker 1 on the endpoint's first answer; change(ctx) changes the
        endpoint's data (ctx.endpoint.gen) and returns the reader (worker) that solves the neighbouring square B
        (0, 0); then square A asked again through roadsys.square by that worker with its process memo empty.
        Returns SimpleNamespace(served, sq_a, sq_b, job_b, from_disk, saved, heights)."""
        import blockworker
        import mapcells
        import roadsys
        from test_roadsys import bridge_network

        lat0, lon0 = 40.0, -75.0
        fid, frame = roadsys.region(lat0, lon0)
        rows = bridge_network(200.0)        # (the bridge 100 m west of the line between squares (-1, 0) and (0, 0))
        ids, texts, nums, ints, lls, cons, rng = [], [], [], [], [], [], []
        for _fid, _cell, t, n, i, p, c, r in rows:
            la, lo, _ = frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
            ids.append(_fid); texts.append(t); nums.append(n); ints.append(i)
            lls.append(np.column_stack((np.asarray(lo), np.asarray(la)))); cons.append(list(c)); rng.append(list(r))
        tab = dict(ids=ids, texts=texts, nums=nums, ints=ints, ll=lls, cons=cons, rng=rng,
                   cell=str(mapcells.cell_of(lat0, lon0)))

        def fake_table(key):
            return dict(tab, cell=str(key))
        cc = roadsys._Cells(cell_fn=lambda k: None)
        cc.table = fake_table
        # (dev: roadsys.square reads (stamp, table) pairs through _Cells.entry, no longer .table + .rows; a fixed
        # complete stamp per cell, as a clean decode of an unchanged map cell gives)
        cc.entry = lambda key, snapshot=None: ((str(key), 1, None), fake_table(key))
        roadsys._cells_of[roadsys._reads_of(fake_table)[0]] = (roadsys._reads_of(fake_table)[1], cc)

        with tempfile.TemporaryDirectory() as root, \
                mock.patch.dict(os.environ, {revisit.ENDPOINT_ENV: TOKEN}), \
                mock.patch.multiple(revisit, _endpoint=[], _switches=[], _code=[]), _ledger():
            self.assertTrue(revisit.endpoint_session())
            self.assertEqual(revisit.endpoint_token(), TOKEN)
            endpoint = ChangingEndpoint()

            def worker():           # (a worker process's own DEM reader on the start's shared caches)
                return _reader(root, endpoint)
            ctx = SimpleNamespace(endpoint=endpoint, reader=worker(), worker=worker)
            heights = []

            def g_ll(la, lo):           # (the plans' ground: the DEM's heights, sloping by the road's ground)
                la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
                h = np.asarray(ctx.reader.sample(la, lo, ZOOM), np.float64)
                heights.extend(np.unique(h).tolist())
                e, n, _ = frame.geodetic_to_enu(la, lo, 0.0)
                return h + 0.01 * np.asarray(e) + 0.02 * np.asarray(n)

            state = SimpleNamespace(cache_dir=root, md=SimpleNamespace(versions=lambda: ("mapdata-v1",)))
            saved = []
            try:
                with mock.patch.object(blockworker, "_s", state):
                    load, save = blockworker._square_disk()

                    def keep(name, data):
                        save(name, data)
                        saved.append(name)
                    with mock.patch.object(roadsys, "DISK", (load, keep)):
                        with revisit.scope() as job_a:
                            sq_a = roadsys.square(fid, frame, (-1, 0), fake_table, g_ll)
                        self.assertIsNotNone(sq_a)
                        self.assertTrue(job_a.complete, "precondition: the endpoint read faults nothing: "
                                        + str(job_a.why_not()))
                        self.assertEqual(set(heights), {10.0}, "precondition: A on the endpoint's first answer")
                        self.assertEqual(len(saved), 1, "precondition: square A sent to the disk")
                        back = load(saved[0])
                        self.assertIsNotNone(back, "precondition: square A can be read back from the disk")
                        self.assertEqual(bytes(back), bytes(sq_a.to_bytes()), "precondition: square A kept whole")

                        ctx.reader = change(ctx)
                        roadsys._squares.clear()        # (B's worker: its process memo; only the disk is shared)
                        roadsys._short_sq.clear()
                        with revisit.scope() as job_b:
                            sq_b = roadsys.square(fid, frame, (0, 0), fake_table, g_ll)
                        self.assertIsNotNone(sq_b)
                        roadsys._squares.clear()
                        roadsys._short_sq.clear()
                        before = roadsys.STATS["square_disk"]
                        with revisit.scope():
                            served = roadsys.square(fid, frame, (-1, 0), fake_table, g_ll)
                        from_disk = roadsys.STATS["square_disk"] > before
            finally:
                _close_store(root)
        return SimpleNamespace(served=served, sq_a=sq_a, sq_b=sq_b, job_b=job_b, from_disk=from_disk,
                               saved=list(saved), heights=heights)

    def _za_zb(self, served, sq_b):
        self.assertIsNotNone(served, "square A's lookup answered nothing")
        pts, tans = np.array([[-100.0, 0.0]]), np.array([[0.0, 1.0]])   # (on the deck, in both squares' band)
        za = float(fast._ef.roadsys_blend([served], pts, tans, ["m"], True)[0])
        zb = float(fast._ef.roadsys_blend([sq_b], pts, tans, ["m"], True)[0])
        self.assertTrue(np.isfinite(za) and np.isfinite(zb), "precondition: the deck in both squares' band")
        return za, zb

    def _check_agree(self, r):
        """A as a lookup serves it and its neighbour B agree in their shared band (one answer)."""
        za, zb = self._za_zb(r.served, r.sq_b)
        self.assertLess(abs(za - zb), 0.01, f"A ({'kept on disk' if r.from_disk else 'solved'}) and B disagree by "
                        f"{abs(za - zb):.2f} m under token {TOKEN} (heights read: {sorted(set(r.heights))} m)")

    def test_second_worker_reads_the_changed_answer(self):
        """W1 (tq334, Codex r331b P1-3), across workers: the endpoint's data changes after worker 1 kept square A;
        worker 2 (its own Dem, LRU and stand-in memory; the same token and disk) first reads the tile then and solves
        the neighbour B. Never two keepable answers: B's build is short (its read is not the session's answer), B is
        not sent to the disk, and A as kept is still what a lookup serves. Dev: both complete, 3.00 m apart."""
        def second_worker(ctx):
            ctx.endpoint.gen = 1
            return ctx.worker()
        r = self._run(second_worker)
        za, zb = self._za_zb(r.served, r.sq_b)
        self.assertFalse(r.job_b.complete, f"B solved on a second answer ({sorted(set(r.heights))} m) is keepable: "
                         f"A and B {abs(za - zb):.2f} m apart in their shared band under one token")
        self.assertEqual(len(r.saved), 1, "B's square, made from the changed answer, went to the disk")
        self.assertEqual(bytes(r.served.to_bytes()), bytes(r.sq_a.to_bytes()), "A as kept is no longer served")

    def test_one_worker_keeps_its_decoded_answer(self):
        """Reachability control: within ONE worker, with the raw stand-in expired but the decoded tile still in the
        LRU, the neighbour B is solved on the first answer: no seam (passes on dev, and must keep passing)."""
        def raw_expiry_only(ctx):
            ctx.endpoint.gen = 1
            _expire_raw(ctx.reader)
            return ctx.reader
        self._check_agree(self._run(raw_expiry_only))

    def test_control_second_worker_equal_answer(self):
        """Control: the two-worker route with the endpoint's answer unchanged: B's read is the session's answer (its
        build complete: the ledger faults no equal answer), A comes from the disk and agrees with B."""
        def second_worker_same(ctx):
            return ctx.worker()
        r = self._run(second_worker_same)
        self.assertTrue(r.from_disk, "precondition: A served from the disk to the second worker")
        self.assertTrue(r.job_b.complete, r.job_b.why_not())
        self._check_agree(r)


class EndpointKeyDefaultPathTest(unittest.TestCase):
    """W2, the root gap without the road system (BNE_ROADSYS off, the default): in an endpoint session a Dem.sample
    read on the stand-in leaves its build scope complete (keepable), and every revisit key (code_key holds the token,
    not the answer) is the same before and after the endpoint's answer changes. Dev: h 10.0 then 13.0, both complete,
    one key. The fix: the second read is faulted."""

    def test_same_key_two_answers(self):
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.dict(os.environ, {revisit.ENDPOINT_ENV: TOKEN}), \
                mock.patch.multiple(revisit, _endpoint=[], _switches=[], _code=[]), _ledger():
            endpoint = ChangingEndpoint()
            la, lo = np.array([40.0]), np.array([-75.0])
            w1 = _reader(root, endpoint)
            with revisit.scope() as b1:
                h1 = float(np.asarray(w1.sample(la, lo, ZOOM))[0])
            k1 = revisit.key("plan", "x")
            endpoint.gen = 1
            w2 = _reader(root, endpoint)
            with revisit.scope() as b2:
                h2 = float(np.asarray(w2.sample(la, lo, ZOOM))[0])
            k2 = revisit.key("plan", "x")
            self.assertEqual(h1, 10.0, "precondition: worker 1 read the first answer")
            self.assertTrue(b1.complete, b1.why_not())
            self.assertFalse(b1.complete and b2.complete and k1 == k2 and h1 != h2,
                             f"one key ({k1 == k2}), both reads keepable ({b1.complete}, {b2.complete}), two ground "
                             f"answers {h1} m and {h2} m under token {TOKEN}")


_CHILD = r"""
import os, sys
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, os.path.join(sys.argv[1], "tests"))
import dem, revisit
from test_repro_tq334 import Scripted, _reader, _tile, K
body = None if sys.argv[3] == "404" else _tile(float(sys.argv[3]))
r = _reader(sys.argv[2], Scripted(lambda url: body))
print("ready", flush=True)
sys.stdin.readline()
with revisit.scope() as b:
    r._download(dem.MAPTERHORN, *K)
print("complete" if b.complete else "short", flush=True)
"""


@unittest.skipUnless(fast.AVAILABLE and fast._ef is not None, "earthfast required")
class LedgerWitnessTest(unittest.TestCase):
    """W3-W8 through dem.Dem in a tokened endpoint session with the ledger running in this process (the server's)."""

    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(LEDGER_ENV, None)

    def _read(self, w, k=K):
        """A Mapterhorn read as dem_source makes it (_download, then _decode of those bytes) in a scope: (bytes or
        None or "bad", complete)."""
        import dem as demmod
        import netfetch
        with revisit.scope() as b:
            try:
                data = w._download(demmod.MAPTERHORN, *k)
                if data is not None:
                    w._decode(demmod.MAPTERHORN, *k, data)
            except netfetch.BadResponse:
                data = "bad"
        return data, b.complete

    # --- W3 -----------------------------------------------------------------------------------------------------------
    def _children(self, root, a, b, together):
        server = str(Path(__file__).resolve().parents[1])
        env = dict(os.environ, **{revisit.ENDPOINT_ENV: TOKEN})
        procs = []
        try:
            for i, body in enumerate((a, b)):
                procs.append(subprocess.Popen([sys.executable, "-c", _CHILD, server, os.path.join(root, str(i)), body],
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env))
            for p in procs:
                self.assertEqual(p.stdout.readline().strip(), "ready")
            out = []
            if together:
                for p in procs:
                    p.stdin.write("go\n")
                    p.stdin.flush()
                out = [p.stdout.readline().strip() for p in procs]
            else:
                for p in procs:
                    p.stdin.write("go\n")
                    p.stdin.flush()
                    out.append(p.stdout.readline().strip())
            return out
        finally:
            for p in procs:
                p.kill()
                p.wait()
                p.stdin.close()
                p.stdout.close()

    def test_w3_two_processes_one_keepable_answer(self):
        """W3: two real worker processes read one tile with different answers (200 vs 200, 200 vs 404), in both orders
        and at once: exactly one read is complete. Dev: both."""
        for a, b, together in (("10", "13", False), ("13", "10", False), ("10", "404", False), ("404", "10", False),
                               ("10", "13", True)):
            with self.subTest(a=a, b=b, together=together), tempfile.TemporaryDirectory() as root, _token(), \
                    _ledger():
                out = self._children(root, a, b, together)
                self.assertEqual(sorted(out), ["complete", "short"], out)
                if not together:
                    self.assertEqual(out[0], "complete", "the first answer is the session's")

    # --- W4 -----------------------------------------------------------------------------------------------------------
    def _faulted_then_heals(self, break_it, heal, counter):
        """A read with the ledger broken by break_it is faulted, keeps nothing in the memo and counts counter; after
        heal() the next read of the same tile asks again and is complete."""
        with tempfile.TemporaryDirectory() as root, _token(), _ledger() as dl:
            self.assertIsNotNone(dl, "no ledger (demledger and earthfast's dem_ledger_*)")
            w = _reader(root, Scripted(lambda url: _tile(10.0)))
            with break_it(dl):
                t0 = time.monotonic()
                got, complete = self._read(w)
                elapsed = time.monotonic() - t0
            self.assertEqual(got, _tile(10.0))
            self.assertFalse(complete, "a read the ledger could not check is keepable")
            self.assertIsNone(dl.known(TOKEN, K))
            snap = w.stats_snapshot()
            counters = (counter,) if isinstance(counter, str) else counter
            self.assertEqual(sum(snap.get(c, 0) for c in counters), 1, snap)
            heal(dl)
            self.assertEqual(self._read(w), (_tile(10.0), True))
            return elapsed

    def test_w4_variable_missing(self):
        @contextlib.contextmanager
        def gone(dl):
            env = os.environ.pop(dl.ENV)
            with mock.patch.object(dl, "DIRECT", False):
                yield
            os.environ[dl.ENV] = env
        self._faulted_then_heals(gone, lambda dl: None, "dem:ledger_error")

    def test_w4_server_stopped(self):
        @contextlib.contextmanager
        def stopped(dl):
            env = os.environ[dl.ENV]
            fast._ef.dem_ledger_stop()
            with mock.patch.object(dl, "DIRECT", False):
                yield
            os.environ[dl.ENV] = env
        # (a loopback connect to a closed port is refused at once on Linux but takes ~2 s on Windows, past the read's wait:
        # there the stopped ledger counts dem:bind_timeout; test_demledger.STOPPED_LISTENER_STATUSES says the same)
        self._faulted_then_heals(stopped, lambda dl: dl.start(TOKEN),
                                 ("dem:ledger_error", "dem:bind_timeout") if sys.platform == "win32" else "dem:ledger_error")

    def test_w4_wrong_mac(self):
        @contextlib.contextmanager
        def wrong(dl):
            env = os.environ[dl.ENV]
            os.environ[dl.ENV] = env.split(":")[0] + ":" + "ee" * 32
            with mock.patch.object(dl, "DIRECT", False):
                yield
            os.environ[dl.ENV] = env
        self._faulted_then_heals(wrong, lambda dl: None, "dem:ledger_error")

    def test_w4_stalled_one_wait(self):
        """A ledger that never answers: the read waits once, BIND_WAIT_S, then is faulted (dem:bind_timeout)."""
        import socket
        srv = socket.create_server(("127.0.0.1", 0))
        held = []
        threading.Thread(target=lambda: held.append(srv.accept()), daemon=True).start()

        @contextlib.contextmanager
        def stalled(dl):
            env = os.environ[dl.ENV]
            os.environ[dl.ENV] = f"{srv.getsockname()[1]}:" + "ee" * 32
            with mock.patch.object(dl, "DIRECT", False), mock.patch.object(dl, "BIND_WAIT_S", 0.4):
                yield
            os.environ[dl.ENV] = env
        try:
            elapsed = self._faulted_then_heals(stalled, lambda dl: None, "dem:bind_timeout")
        finally:
            srv.close()
        self.assertGreaterEqual(elapsed, 0.35)
        self.assertLess(elapsed, 0.4 + 0.5, "waited more than one BIND_WAIT_S")

    def test_w4_full_at_a_cap_of_two(self):
        with tempfile.TemporaryDirectory() as root, _token(), mock.patch.dict(os.environ), \
                contextlib.ExitStack() as st:
            try:
                import demledger
            except ImportError:
                self.fail("no demledger")
            st.enter_context(mock.patch.object(demledger, "LEDGER_MAX", 2))
            st.enter_context(_ledger())
            w = _reader(root, Scripted(lambda url: _tile(10.0)))
            keys = [(12, 1194, 1550 + i) for i in range(3)]
            self.assertEqual([self._read(w, k)[1] for k in keys], [True, True, False])
            self.assertEqual(w.stats_snapshot().get("dem:ledger_full"), 1)
            self.assertIsNone(demledger.known(TOKEN, keys[2]))
            self.assertFalse(self._read(w, keys[2])[1], "past the cap a read is never keepable")
            self.assertEqual(w.stats_snapshot().get("dem:ledger_full"), 2, "the next read did not ask again")

    # --- W5 -----------------------------------------------------------------------------------------------------------
    def test_w5_bad_bodies_are_never_bound_and_asked_again(self):
        """W5: a truncated tile, a 12-byte RIFF header, a whole RIFF with an invalid VP8L, an empty body, and a
        zero-byte pinned file are no answer: nothing is bound, the endpoint is asked again and that read is complete;
        as many endpoint requests as on dev."""
        import dem as demmod
        good = _tile(10.0)
        cases = [(b, None) for b in (good[:-40], b"RIFF" + struct.pack("<I", 4) + b"WEBP", _webp(b"x" * 9), b"")]
        cases.append((None, b""))
        for bad_body, pinned in cases:
            with self.subTest(body=(bad_body or b"")[:12], pinned=pinned), tempfile.TemporaryDirectory() as root, \
                    _token(), _ledger() as dl:
                bad = [True]
                endpoint = Scripted(lambda url: bad_body if bad[0] and bad_body is not None else good)
                w = _reader(root, endpoint)
                if pinned is not None:
                    path = w._path(demmod.MAPTERHORN, *K)
                    os.makedirs(os.path.dirname(path))
                    with open(path, "wb") as fh:
                        fh.write(pinned)
                got, complete = self._read(w)
                self.assertFalse(complete)
                if dl is not None:
                    self.assertEqual(dl.ask(TOKEN, b"Q", K, dl.ABSENT, 1.0)[0], dl.UNBOUND, "a bad body was bound")
                bad[0] = False
                self.assertEqual(self._read(w), (good, True))
                self.assertEqual(len(endpoint.calls), 1 + (pinned is None), endpoint.calls)
                self.assertEqual(self._read(_reader(root, endpoint))[1], True, "another worker's equal answer")

    # --- W6 -----------------------------------------------------------------------------------------------------------
    def test_w6_pinned_file_removed_mid_session(self):
        import dem as demmod
        with tempfile.TemporaryDirectory() as root, _token(), _ledger():
            endpoint = Scripted(lambda url: _tile(13.0))
            w = _reader(root, endpoint)
            path = w._path(demmod.MAPTERHORN, *K)
            os.makedirs(os.path.dirname(path))
            with open(path, "wb") as fh:
                fh.write(_tile(10.0))
            self.assertEqual(self._read(w), (_tile(10.0), True))
            os.remove(path)                 # (evicted by the cache cap)
            got, complete = self._read(_reader(root, endpoint))
            self.assertFalse(complete and got != _tile(10.0), "the live endpoint's other answer is keepable")

    def test_w6_remembered_miss_expiring(self):
        with tempfile.TemporaryDirectory() as root, _token(), _ledger():
            endpoint = Scripted(lambda url: _tile(13.0))
            endpoint.miss = True
            self.assertEqual(self._read(_reader(root, endpoint)), (None, True))
            endpoint.miss = False           # (its TTL over: the endpoint would answer bytes now)
            got, complete = self._read(_reader(root, endpoint))
            self.assertFalse(complete and got is not None, "bytes after the session's 404 are keepable")

    def test_w6_file_list_change_both_ways(self):
        k = (13, 2389, 3101)
        for first_listed in (True, False):
            with self.subTest(first_listed=first_listed), tempfile.TemporaryDirectory() as root, _token(), _ledger():
                endpoint = Scripted(lambda url: _tile(10.0))
                w1, w2 = _reader(root, endpoint), _reader(root, endpoint)
                with mock.patch.object(w1, "_listed", return_value=first_listed):
                    a, ca = self._read(w1, k)
                with mock.patch.object(w2, "_listed", return_value=not first_listed):
                    b, cb = self._read(w2, k)
                self.assertTrue(ca)
                self.assertNotEqual(a, b)
                self.assertFalse(cb, "the second list's answer is keepable")

    # --- W7 -----------------------------------------------------------------------------------------------------------
    def test_w7_pinned_and_plain_on_as_dev(self):
        """W7: a pinned session and a plain on value read as on dev (the stand-in's bytes, faulted when pinned,
        complete when plain on; a second worker asks again), and the ledger is never touched: no variable, no start,
        no ask, no Python socket."""
        import socket
        import dem as demmod
        guards = [mock.patch.object(socket, "socket", side_effect=AssertionError("a socket"))]
        for name in ("dem_ledger_start", "dem_ledger_ask"):
            if hasattr(fast._ef, name):
                guards.append(mock.patch.object(fast._ef, name, side_effect=AssertionError(name)))
        for tok, complete in ((False, False), (None, True)):
            with self.subTest(token=tok), tempfile.TemporaryDirectory() as root, _token(tok), \
                    contextlib.ExitStack() as st:
                for g in guards:
                    st.enter_context(g)
                answer = [b"answer-1"]
                endpoint = Scripted(lambda url: answer[0])
                with revisit.scope() as b:
                    self.assertEqual(_reader(root, endpoint)._download(demmod.MAPTERHORN, *K), b"answer-1")
                self.assertEqual(b.complete, complete, b.why_not())
                answer[0] = b"answer-2"
                self.assertEqual(_reader(root, endpoint)._download(demmod.MAPTERHORN, *K), b"answer-2")
                self.assertEqual(len(endpoint.calls), 2)
                self.assertNotIn(LEDGER_ENV, os.environ)

    # --- W8 -----------------------------------------------------------------------------------------------------------
    def _sample_scenario(self, first):
        """Worker `first` reads at answer 0; the other worker reads (answer 0), then again after every TTL ran out, its
        decoded tiles dropped and the stand-in clock moved on (answer 0), then at a changed answer 1. Returns the
        outputs (bytes) of the complete reads, and whether the changed one was complete."""
        import dem as demmod
        la, lo = np.array([40.0, 40.001]), np.array([-75.0, -75.002])
        with tempfile.TemporaryDirectory() as root, _token(), _ledger():
            endpoint = ChangingEndpoint()
            ws = {"a": _reader(root, endpoint), "b": _reader(root, endpoint)}
            other = ws["b" if first == "a" else "a"]
            outs = []

            def read(w):
                with revisit.scope() as b:
                    out = np.asarray(w.sample(la, lo, ZOOM), np.float32).tobytes()
                if b.complete:
                    outs.append(out)
                return b.complete
            self.assertTrue(read(ws[first]))
            self.assertTrue(read(other))
            other.clear_memory()
            _expire_raw(other)
            with mock.patch.object(demmod.time, "monotonic", return_value=time.monotonic() + 1e6):
                self.assertTrue(read(other))
            other.clear_memory()
            _expire_raw(other)
            endpoint.gen = 1
            changed = read(other)
            return outs, changed

    def test_w8_same_bound_bytes_same_output_whoever_bound(self):
        a, ca = self._sample_scenario("a")
        b, cb = self._sample_scenario("b")
        self.assertEqual(len(set(a + b)), 1)
        self.assertFalse(ca or cb, "the changed answer is keepable")

    # --- the probes (Codex r1 P2-1, P2-2) -----------------------------------------------------------------------------
    def _make(self, tok, key, answer, files=(), times=1):
        """dem_source's tile key made `times` times by one reader (ground filter on, no class map: the legacy lidar
        probe) in tok's session (a token: with the ledger; None: a plain on value, no ledger, as dev reads), with
        files (key -> body) in the raw cache first: [(tile bytes, complete)] and the reader's counters."""
        import dem as demmod
        with tempfile.TemporaryDirectory() as root, _token(tok), contextlib.ExitStack() as st:
            if tok:
                st.enter_context(_ledger(tok))
            st.enter_context(mock.patch.object(demmod.Dem, "_class12", new=property(lambda s: None)))
            w = _reader(root, Scripted(answer))
            for k, body in dict(files).items():
                path = w._path(demmod.MAPTERHORN, *k)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(body)
            w._coverage()           # (the file list asked, and refused, before the builds: no fault of theirs)
            out = []
            for _ in range(times):
                with revisit.scope() as b:
                    a = np.asarray(w._make_tile0(key), np.float32)
                out.append((a.tobytes(), b.complete))
            return out, w.stats_snapshot()

    def test_p2_1_corrupt_cached_lidar_child_does_not_abort_the_parent(self):
        """A valid z12 tile whose legacy lidar probe finds its first z13 child cached but corrupt and its second
        cached and valid: the parent is the lidar one (holes filled, no ground12), as without the ledger; the corrupt
        child's BadResponse never escapes the probe (it is no answer: the build is faulted, not aborted)."""
        good = _tile(10.0)
        files = {(13, 2 * K[1], 2 * K[2]): good[:-40], (13, 2 * K[1] + 1, 2 * K[2] + 1): good}
        (dev, dev_complete), = self._make(None, K, lambda url: good, files)[0]
        self.assertTrue(dev_complete)
        try:
            ((got, complete),), stats = self._make(TOKEN, K, lambda url: good, files)
        except Exception as e:      # (netfetch.BadResponse out of the cached-child shortcut)
            self.fail(f"the parent load raised {type(e).__name__}: {e}")
        self.assertEqual(got, dev, "not the lidar parent the ledger-bypassed read makes")
        self.assertFalse(complete, "a body that is no answer (unbindable) let the parent be kept")
        self.assertNotIn("dem:ground12", stats, stats)

    def test_p2_2_unused_ancestor_is_raw_warming(self):
        """z15 absent, its z14 ancestor valid, the z13 one a malformed HTTP 200 the selection loop never reads (it
        stops at z14): the build is complete with the ledger as without it, on every retry, and the same tile."""
        good = _tile(10.0)

        def answer(url):
            z = url.rsplit("/", 3)[-3]
            return None if z == "15" else good[:-40] if z == "13" else good
        key = (15, K[1] * 8, K[2] * 8)
        dev = self._make(None, key, answer, times=2)[0]
        self.assertEqual([c for _, c in dev], [True, True])
        got = self._make(TOKEN, key, answer, times=2)[0]
        self.assertEqual([c for _, c in got], [True, True], "an unused ancestor faulted the build")
        self.assertEqual({a for a, _ in got}, {dev[0][0]})

    def _neighbour(self, tok):
        """A valid z12 tile's ground filter and sample_raw12 (the raw z12 surface at a point of the neighbour east of
        it) while that neighbour answers a truncated image, in tok's session: [(outcome, complete)], an outcome the
        exception's name or the result's bytes."""
        good = _tile(10.0)
        nb = f"/12/{K[1] + 1}/{K[2]}."
        x1 = (K[1] + 1.5) / 2 ** 12 * 360.0 - 180.0         # (the neighbour's middle)
        with tempfile.TemporaryDirectory() as root, _token(tok), contextlib.ExitStack() as st:
            if tok:
                st.enter_context(_ledger(tok))
            w = _reader(root, Scripted(lambda url: good[:-40] if nb in url else good))
            w._coverage()
            out = []
            for fn in (lambda: w._ground12(K[1], K[2], np.full((512, 512), 10.0, np.float32)),
                       lambda: w.sample_raw12(np.array([40.0]), np.array([x1]))):
                with revisit.scope() as b:
                    try:
                        got = np.asarray(fn(), np.float32).tobytes()
                    except Exception as e:
                        got = type(e).__name__
                out.append((got, b.complete))
            return out

    def test_r2_p2_1_malformed_neighbour_as_dev(self):
        """Codex r2 P2-1: a z12 neighbour that answers a truncated image does in a tokened session what it does
        without the ledger (dev's _raw12 decodes outside its FetchError handler: the BadResponse reaches the ground
        filter and sample_raw12 alike); never a keepable build."""
        dev = self._neighbour(None)
        got = self._neighbour(TOKEN)
        self.assertEqual([g for g, _ in got], [g for g, _ in dev])
        self.assertEqual([c for _, c in got], [False, False])

    def test_r2_p2_2_one_tile_keeps_one_failed_body(self):
        """Codex r2 P2-2: 20 distinct malformed replies for one tile, read for presence only (never decoded by a
        consumer): _bound's memo of the failed decode keeps at most the last body, not a chain of the earlier ones."""
        import gc
        import tracemalloc
        mb = 1 << 20
        with tempfile.TemporaryDirectory() as root, _token(), _ledger():
            w = _reader(root, Scripted(lambda url: None))
            tracemalloc.start()
            try:
                base = tracemalloc.get_traced_memory()[0]
                for i in range(20):
                    body = _webp(bytes([i + 1]) * mb)
                    with revisit.scope():
                        self.assertIs(w._bound(TOKEN, K, body), body)
                    del body
                gc.collect()
                kept = tracemalloc.get_traced_memory()[0] - base
            finally:
                tracemalloc.stop()
        self.assertLess(kept, 3 * mb, f"{kept / mb:.1f} MB kept for one tile")


class MirrorBypassTest(unittest.TestCase):
    """W6, the decoded mirror (design check P2-1): a tile an earlier PINNED session mirrored must not be a second
    source in a tokened endpoint session: evicted mid-session, the next read is the live endpoint's."""

    def test_evicted_mirror_tile_does_not_change_the_answer(self):
        import dem as demmod
        la, lo = np.array([40.0]), np.array([-75.0])
        with tempfile.TemporaryDirectory() as root, mock.patch.object(demmod, "MIRROR_MB", 100), \
                mock.patch.dict(os.environ):
            os.environ.pop(LEDGER_ENV, None)
            key = (ZOOM, 1194, 1550)
            with _token(False):
                w0 = _reader(root, ChangingEndpoint())
                self.assertIsNotNone(w0._mirror_put(key, np.full((demmod.TILE, demmod.TILE), 10.0, np.float32)))
                mpath = w0._mirror_path(key)
            with _token(), _ledger():
                ep = ChangingEndpoint()
                ep.gen = 1                                  # (the live endpoint answers 13 m)
                w1 = _reader(root, ep)
                with revisit.scope() as b1:
                    h1 = float(np.asarray(w1.sample(la, lo, ZOOM))[0])
                os.remove(mpath)                            # (cap eviction / 30-day age / Clear cache)
                w2 = _reader(root, ep)
                with revisit.scope() as b2:
                    h2 = float(np.asarray(w2.sample(la, lo, ZOOM))[0])
                self.assertFalse(b1.complete and b2.complete and h1 != h2, f"{h1} vs {h2} under one token")


if __name__ == "__main__":
    unittest.main()
