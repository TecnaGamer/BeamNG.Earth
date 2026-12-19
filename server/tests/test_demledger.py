"""tq334: the session answer ledger's client side (server/demledger.py over earthfast's demledger.rs). Witnesses of the
redesign (tq334-redesign.md section 9, amendment 1 section 3.5): W4 failure modes as statuses, W7 parity (no token: no
start, no variable), W10 hostile frames over the socket, W11 D2, W12 a forked child, W14 byte interop with the Python
prototype (tests/demledger_ref.py), W15 HMAC, W16 the accept side stopped under a live map."""
import contextlib
import hashlib
import hmac
import io
import logging
import os
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import demledger  # noqa: E402
import demledger_ref as ref  # noqa: E402
import fast  # noqa: E402
import revisit  # noqa: E402

TOKEN = "s" + "5a" * 12
K = (12, 1194, 1550)
# A loopback connect to a closed port is refused at once on Linux, but takes about 2 s on Windows before
# ConnectionRefused, so ask() on a STOPPED listener with a wait <= 2 s reports TIMEOUT there. Linux stays exact.
STOPPED_LISTENER_STATUSES = {demledger.ERROR, demledger.TIMEOUT} if sys.platform == "win32" else {demledger.ERROR}


def _native_ok():
    try:
        demledger._native()
        return True
    except Exception:
        return False


@contextlib.contextmanager
def _ledger(tok=TOKEN):
    """The ledger started in this process for tok; ENV and the module state put back after."""
    with mock.patch.dict(os.environ):
        demledger.start(tok)
        try:
            yield
        finally:
            demledger.stop()


def _env():
    m = demledger._ENV_VALUE.fullmatch(os.environ[demledger.ENV])
    return int(m.group(1)), bytes.fromhex(m.group(2))


def _sock_ask(op, key, dg=demledger.ABSENT, wait_s=2.0, tok=TOKEN, secret=None, port=None):
    p, s = _env()
    return fast._ef.dem_ledger_ask(port or p, secret or s, tok, op, *key, dg, wait_s, False)


class _Silent:
    """A loopback listener that accepts and never answers (a stalled ledger); frames: what it received."""

    def __init__(self, answer_q_after=None, secret=None):
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.frames, self.conns, self.answer_q_after, self.secret = [], [], answer_q_after, secret
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.conns.append(c)
            threading.Thread(target=self._conn, args=(c,), daemon=True).start()

    def _conn(self, c):
        try:
            while True:
                f = ref._recv(c, ref.REQ_SIZE, 30.0)
                if f is None:
                    return
                self.frames.append(f)
                body = f[:ref._REQ.size]
                if self.answer_q_after is not None and body[:1] == b"Q":
                    time.sleep(self.answer_q_after)         # (Q answered UNBOUND late; B never)
                    rep = ref._REP.pack(ref.UNBOUND, ref.ABSENT)
                    c.sendall(rep + ref._mac(self.secret, TOKEN, b"rep", body, rep))
        except OSError:
            pass

    def close(self):
        self.sock.close()
        for c in self.conns:
            with contextlib.suppress(OSError):
                c.close()


@unittest.skipUnless(fast.AVAILABLE and fast._ef is not None, "earthfast required")
class DemLedgerTest(unittest.TestCase):
    def setUp(self):
        if not _native_ok():
            self.fail("earthfast has no dem_ledger_* (DEM_LEDGER_ABI) at demledger.NATIVE: rebuild the native module")
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(demledger.ENV, None)
        self.addCleanup(demledger.stop)

    def test_constants(self):
        self.assertLessEqual(demledger.NATIVE, fast.MIN_VERSION)
        self.assertEqual(fast._ef.DEM_LEDGER_ABI, demledger.ABI)
        self.assertEqual((demledger.LEDGER_MAX, demledger.MAX_CONN, demledger.BIND_WAIT_S), (262144, 128, 2.0))
        self.assertEqual(demledger.digest(None), demledger.ABSENT)
        self.assertEqual(demledger.digest(b"x"), hashlib.blake2b(b"x", digest_size=32).digest())

    def test_direct_and_socket_first_writer_wins(self):
        a, b = demledger.digest(b"a"), demledger.digest(b"b")
        with _ledger():
            self.assertEqual(demledger.ask(TOKEN, b"Q", K, demledger.ABSENT, 2.0)[:2], (demledger.UNBOUND, demledger.ABSENT))
            self.assertEqual(_sock_ask(b"B", K, a)[:2], (demledger.BOUND, a))
            self.assertEqual(demledger.ask(TOKEN, b"B", K, b, 2.0)[:2], (demledger.BOUND, a))
            self.assertEqual(_sock_ask(b"Q", K)[:2], (demledger.BOUND, a))

    # --- W4: every failure is a status, the read faulted (dem's side: test_repro_tq334) -----------------------------
    def test_w4_no_variable_is_an_error(self):
        st, dg, why = demledger.ask(TOKEN, b"Q", K, demledger.ABSENT, 2.0)
        self.assertEqual((st, dg), (demledger.ERROR, demledger.ABSENT), why)

    def test_w4_server_stopped_is_an_error(self):
        with _ledger():
            env = os.environ[demledger.ENV]
            fast._ef.dem_ledger_stop()
            os.environ[demledger.ENV] = env
            with mock.patch.object(demledger, "DIRECT", False):
                self.assertIn(demledger.ask(TOKEN, b"Q", K, demledger.ABSENT, 2.0)[0], STOPPED_LISTENER_STATUSES)

    def test_w4_wrong_secret_is_an_error(self):
        with _ledger():
            st, _, why = _sock_ask(b"Q", K, secret=b"\x01" * 32)
            self.assertEqual(st, demledger.ERROR, why)
            self.assertNotIn(os.environ[demledger.ENV].split(":")[1], why)
            self.assertGreaterEqual(fast._ef.dem_ledger_stats()["bad_frames"], 1)

    def test_w4_stalled_server_times_out_within_one_wait(self):
        for q_after in (None, 0.3):         # (silent; Q answered late, then B stalls: one deadline for both)
            with self.subTest(q_after=q_after):
                secret = os.urandom(32)
                srv = _Silent(q_after, secret)
                try:
                    os.environ[demledger.ENV] = f"{srv.port}:{secret.hex()}"
                    t0 = time.monotonic()
                    st, _, why = demledger.ask(TOKEN, b"Q", K, demledger.ABSENT, 0.5)
                    if q_after is not None:
                        self.assertEqual(st, demledger.UNBOUND, why)
                        st, _, why = demledger.ask(TOKEN, b"B", K, demledger.digest(b"a"),
                                                   0.5 - (time.monotonic() - t0))
                    self.assertEqual(st, demledger.TIMEOUT, why)
                    self.assertLess(time.monotonic() - t0, 0.5 + 0.4)
                finally:
                    srv.close()

    def test_w4_full_at_the_cap(self):
        with mock.patch.object(demledger, "LEDGER_MAX", 2), _ledger():
            for i in range(2):
                self.assertEqual(demledger.ask(TOKEN, b"B", (12, i, 0), demledger.digest(b"%d" % i), 2.0)[0],
                                 demledger.BOUND)
            self.assertEqual(demledger.ask(TOKEN, b"B", (12, 5, 0), demledger.digest(b"5"), 2.0)[0], demledger.FULL)
            self.assertEqual(_sock_ask(b"B", (12, 5, 0), demledger.digest(b"5"))[0], demledger.FULL)
            self.assertEqual(demledger.ask(TOKEN, b"B", (12, 0, 0), demledger.digest(b"x"), 2.0)[:2],
                             (demledger.BOUND, demledger.digest(b"0")))

    def test_w4_bad_arguments_never_raise(self):
        with _ledger():
            for args in ((TOKEN, b"X", K, demledger.ABSENT, 1.0), (TOKEN, b"Q", K, b"short", 1.0),
                         (TOKEN, b"Q", K, demledger.digest(b"a"), 1.0), (TOKEN, b"Q", (25, 0, 0), demledger.ABSENT, 1.0),
                         (TOKEN, b"Q", (2, 4, 0), demledger.ABSENT, 1.0), (TOKEN, "Q", K, demledger.ABSENT, 1.0),
                         (TOKEN, b"Q", K, demledger.ABSENT, float("nan")), (TOKEN, b"Q", (12, -1, 0), demledger.ABSENT, 1.0)):
                with self.subTest(args=args[1:]):
                    st, _, _ = demledger.ask(*args)
                    self.assertIn(st, (demledger.ERROR, demledger.TIMEOUT))

    def test_w4_first_error_warns_once_without_the_secret(self):
        with _ledger():
            secret = _env()[1]
            os.environ[demledger.ENV] = f"{_env()[0]}:{bytes([1] * 32).hex()}"     # live port, wrong secret: instant ERROR
            with mock.patch.object(demledger, "DIRECT", False), self.assertLogs("earthd.demledger", "WARNING") as cm:
                for _ in range(3):
                    self.assertEqual(demledger.ask(TOKEN, b"Q", K, demledger.ABSENT, 1.0)[0], demledger.ERROR)
            self.assertEqual(len(cm.output), 1, cm.output)
            self.assertNotIn(secret.hex(), "".join(cm.output))

    # --- W7 / W11 ----------------------------------------------------------------------------------------------------
    def test_w7_no_token_no_start_and_no_variable(self):
        for value in (None, "on", "off", "1"):
            with self.subTest(value=value), mock.patch.object(fast._ef, "dem_ledger_start",
                                                               side_effect=AssertionError("started")):
                os.environ[demledger.ENV] = "1234:" + "ab" * 32       # (a stale inherited one: removed)
                os.environ.pop(revisit.ENDPOINT_ENV, None)
                if value is not None:
                    os.environ[revisit.ENDPOINT_ENV] = value
                self.assertIsNone(demledger.start_for_env(logging.getLogger("t")))
                self.assertNotIn(demledger.ENV, os.environ)
                self.assertFalse(fast._ef.dem_ledger_stats()["running"])

    def test_w7_token_starts_and_logs_no_secret(self):
        os.environ[revisit.ENDPOINT_ENV] = TOKEN
        with self.assertLogs("t", "INFO") as cm:
            port = demledger.start_for_env(logging.getLogger("t"))
        self.assertEqual(_env()[0], port)
        self.assertNotIn(os.environ[demledger.ENV].split(":")[1], "".join(cm.output))
        self.assertTrue(fast._ef.dem_ledger_stats()["running"])
        with mock.patch.object(fast._ef, "dem_ledger_start", side_effect=OSError("no loopback")), \
                self.assertLogs("t", "WARNING"):
            self.assertIsNone(demledger.start_for_env(logging.getLogger("t")))
        self.assertNotIn(demledger.ENV, os.environ)

    def test_w11_d2_a_given_token_is_replaced(self):
        firsts = []
        for v in (TOKEN, TOKEN, "on"):
            with mock.patch.dict(os.environ, {revisit.ENDPOINT_ENV: v}):
                self.assertTrue(revisit.mint_endpoint_token())
                firsts.append(os.environ[revisit.ENDPOINT_ENV])
                self.assertRegex(firsts[-1], revisit._ENDPOINT_TOKEN)
        self.assertEqual(len({TOKEN, *firsts}), 4, firsts)

    def test_memo_cleared_by_start_and_stop(self):
        with _ledger():
            demledger.remember(TOKEN, K, b"x" * 32)
            self.assertEqual(demledger.known(TOKEN, K), b"x" * 32)
            demledger.start(TOKEN)
            self.assertIsNone(demledger.known(TOKEN, K))
            demledger.remember(TOKEN, K, b"x" * 32)
        self.assertIsNone(demledger.known(TOKEN, K))

    # --- W10: hostile frames ------------------------------------------------------------------------------------------
    def test_w10_hostile_frames_change_nothing(self):
        a = demledger.digest(b"a")
        with _ledger():
            port, secret = _env()
            body = ref._REQ.pack(b"B", *K, a)
            unauth = body + ref._mac(b"\x02" * 32, TOKEN, b"req", body)
            far = ref._REQ.pack(b"B", 2, 9, 0, a)           # (x out of range, a valid MAC)
            frames = (os.urandom(ref.REQ_SIZE), b"\x00" * 10, os.urandom(200), unauth,
                      far + ref._mac(secret, TOKEN, b"req", far),
                      ref._REQ.pack(b"Q", *K, a) + ref._mac(secret, TOKEN, b"req", ref._REQ.pack(b"Q", *K, a)))
            silent = socket.create_connection(("127.0.0.1", port))      # (never sends: blocks only its own thread)
            try:
                for f in frames:
                    with self.subTest(frame=f[:12]), socket.create_connection(("127.0.0.1", port), timeout=10) as c:
                        c.sendall(f)
                        if len(f) < ref.REQ_SIZE:
                            c.shutdown(socket.SHUT_WR)
                        try:
                            got = c.recv(100)
                        except ConnectionResetError:    # (closed with the rest of the frame unread)
                            got = b""
                        self.assertEqual(got, b"", "answered a bad frame")
                stats = fast._ef.dem_ledger_stats()
                self.assertEqual(stats["keys"], 0)
                self.assertGreaterEqual(stats["bad_frames"], 4)
                t0 = time.monotonic()
                self.assertEqual(_sock_ask(b"B", K, a, wait_s=1.0)[:2], (demledger.BOUND, a))
                self.assertLess(time.monotonic() - t0, 1.0)
            finally:
                silent.close()

    def test_w10_no_deserializer(self):
        src = Path(demledger.__file__).read_text()
        for name in ("pickle", "json", "marshal", "eval(", "exec("):
            self.assertNotIn(name, src)

    # --- W12: a forked child uses the socket, never a copied map ----------------------------------------------------
    @unittest.skipUnless(hasattr(os, "fork"), "POSIX")
    def test_w12_forked_child_asks_the_parent(self):
        a = demledger.digest(b"from the child")
        with _ledger():
            pid = os.fork()
            if pid == 0:            # (child: only its exit status speaks)
                code = 1
                try:
                    st, dg, _ = demledger.ask(TOKEN, b"B", K, a, 5.0)
                    s = fast._ef.dem_ledger_stats()
                    code = 0 if (st, dg) == (demledger.BOUND, a) and not s["starter"] and s["client_connects"] else 2
                finally:
                    os._exit(code)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)
            self.assertEqual(demledger.ask(TOKEN, b"Q", K, demledger.ABSENT, 2.0)[:2], (demledger.BOUND, a),
                             "the child bound into a copied map, not the parent's")

    # --- W14: byte interop with the prototype ----------------------------------------------------------------------
    def test_w14_python_client_on_the_rust_server(self):
        a, b = demledger.digest(b"a"), demledger.digest(b"b")
        with _ledger():
            port, secret = _env()
            c = ref._Client(port, secret)
            dl = lambda: time.monotonic() + 2.0     # noqa: E731
            self.assertEqual(c.call(TOKEN, b"Q", K, ref.ABSENT, dl()), (ref.UNBOUND, ref.ABSENT))
            self.assertEqual(c.call(TOKEN, b"B", K, a, dl()), (ref.BOUND, a))
            self.assertEqual(c.call(TOKEN, b"B", K, b, dl()), (ref.BOUND, a))
            self.assertEqual(demledger.ask(TOKEN, b"Q", K, demledger.ABSENT, 2.0)[:2], (demledger.BOUND, a))
            body = ref._REQ.pack(b"Q", *K, ref.ABSENT)
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(body + ref._mac(secret, TOKEN, b"req", body))
                got = ref._recv(s, ref.REP_SIZE, 5)
            rep = ref._REP.pack(ref.BOUND, a)
            self.assertEqual(got, rep + ref._mac(secret, TOKEN, b"rep", body, rep), "the reply bytes differ")

    def test_w14_rust_client_on_the_python_server(self):
        a, b = demledger.digest(b"a"), demledger.digest(b"b")
        srv = ref.Ledger(TOKEN)
        try:
            ask = lambda op, dg: fast._ef.dem_ledger_ask(srv.port, srv.secret, TOKEN, op, *K, dg, 2.0, False)[:2]  # noqa: E731
            self.assertEqual(ask(b"Q", ref.ABSENT), (ref.UNBOUND, ref.ABSENT))
            self.assertEqual(ask(b"B", a), (ref.BOUND, a))
            self.assertEqual(ask(b"B", b), (ref.BOUND, a))
            self.assertEqual(srv.query(K), a)
        finally:
            srv.close()
        secret = os.urandom(32)
        cap = _Silent()
        try:
            st = fast._ef.dem_ledger_ask(cap.port, secret, TOKEN, b"B", *K, a, 0.5, False)[0]
            self.assertEqual(st, demledger.TIMEOUT)
            body = ref._REQ.pack(b"B", *K, a)
            self.assertEqual(cap.frames[:1], [body + ref._mac(secret, TOKEN, b"req", body)], "the request bytes differ")
        finally:
            cap.close()

    # --- W15: HMAC-SHA256 --------------------------------------------------------------------------------------------
    def test_w15_hmac(self):
        h = fast._ef.dem_ledger_hmac
        self.assertEqual(h(b"\x0b" * 20, b"Hi There").hex(),
                         "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7")     # (RFC 4231 case 1)
        self.assertEqual(h(b"Jefe", b"what do ya want for nothing?").hex(),
                         "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843")     # (case 2)
        self.assertEqual(h(b"\xaa" * 131, b"Test Using Larger Than Block-Size Key - Hash Key First").hex(),
                         "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54")     # (case 6)
        import random
        rnd = random.Random(334)
        for _ in range(200):
            k, d = rnd.randbytes(rnd.randrange(0, 200)), rnd.randbytes(rnd.randrange(0, 300))
            self.assertEqual(h(k, d), hmac.new(k, d, hashlib.sha256).digest())

    # --- W16: the accept side stopped under a live map --------------------------------------------------------------
    def test_w16_accept_stopped_direct_still_binds(self):
        a, b = demledger.digest(b"a"), demledger.digest(b"b")
        with _ledger():
            self.assertEqual(_sock_ask(b"B", K, a)[0], demledger.BOUND)
            fast._ef.dem_ledger_stop(keep_map=True)
            self.assertIn(_sock_ask(b"Q", K)[0], STOPPED_LISTENER_STATUSES)
            self.assertEqual(demledger.ask(TOKEN, b"B", (12, 1, 1), b, 2.0)[:2], (demledger.BOUND, b))
            self.assertEqual(demledger.ask(TOKEN, b"Q", K, demledger.ABSENT, 2.0)[:2], (demledger.BOUND, a))
            s = fast._ef.dem_ledger_stats()
            self.assertTrue(s["running"])
            self.assertFalse(s["accept_alive"])
            demledger._checked[0] = -1e18
            with self.assertLogs("t", "WARNING") as cm:
                demledger.check(logging.getLogger("t"))
                demledger._checked[0] = -1e18
                demledger.check(logging.getLogger("t"))
            self.assertEqual(len(cm.output), 1, cm.output)
            self.assertIn("restart the server", cm.output[0])

    def test_check_is_quiet_with_no_ledger_or_a_live_one(self):
        demledger._checked[0] = -1e18
        with mock.patch.object(fast._ef, "dem_ledger_stats", side_effect=AssertionError("looked")):
            demledger.check(logging.getLogger("t"))
        with _ledger():
            demledger._checked[0] = -1e18
            with mock.patch.object(logging.getLogger("t"), "warning", side_effect=AssertionError("warned")):
                demledger.check(logging.getLogger("t"))


if __name__ == "__main__":
    unittest.main()
