# The Python prototype of the session answer ledger (tq334, ~/bnge-aiops handoffs), kept as the wire reference:
# test_demledger.py checks that earthfast's demledger.rs and this interoperate byte for byte (W14). Test-only.
"""The elevation's session answer ledger (tq334): in an endpoint session with a start's token (revisit.ENDPOINT_ENV,
revisit.endpoint_token) one answer per Mapterhorn tile for the whole start, whoever reads it first. The answer is a
32-byte digest of the raw body (blake2b-256; ABSENT: no tile), held in the memory of the server process that minted the
token: set once, never changed, never removed, gone with that process (and its token). dem.Dem._bound reads through it.

earthd's start calls start(token) where it mints the token, before any worker process starts; the workers inherit ENV
(the listener's port and this start's random secret: an internal variable, no switch, keyed by nothing: the token keys).
The server's own process calls the dict directly (never a forked child: the pid is checked); every other process asks
over a loopback socket. Two operations, fixed-size binary frames (struct, no pickle, no JSON, no paths), each MACed
with HMAC-SHA256 under the secret over the token, the frame and (replies) the request: Q(key) -> the bound digest or
UNBOUND; B(key, digest) -> the bound digest (this one if first) or FULL. A frame of the wrong size, MAC, op, zoom or
range closes its connection and changes nothing. At most MAX_CONN connections, each on a daemon thread of its own with
socket timeouts; a connection that sends no valid frame within FIRST_S is closed. No token, no ledger: no thread, no
socket, no variable."""
import hashlib
import hmac
import os
import re
import secrets
import socket
import struct
import threading
import time

ENV = "BNGE_DEM_LEDGER_KEY"
LEDGER_MAX = 262144         # keys (a big first visit binds ~3100; at the cap B answers FULL: that read is faulted)
MAX_CONN = 128              # connections at once (one per process that reads: the server's workers are far fewer)
MAX_Z = 24                  # (Mapterhorn's deepest is 17)
FIRST_S = 5.0               # s for a new connection's first frame
IDLE_S = 600.0              # s an authenticated connection may wait between frames (the client then reconnects)
FRAME_S = 5.0               # s for the rest of a frame once its first byte came
ABSENT = bytes(32)          # the digest of "no tile" (404, a remembered miss, not in the file list)

BOUND, UNBOUND, FULL = 0, 1, 2
_REQ = struct.Struct(">cBII32s")    # op (b"Q" / b"B"), z, x, y, digest (Q: zeros)
_REP = struct.Struct(">B32s")       # status, digest (UNBOUND / FULL: zeros)
REQ_SIZE = _REQ.size + 32
REP_SIZE = _REP.size + 32
_ENV_VALUE = re.compile(r"([0-9]{1,5}):([0-9a-f]{64})")


class LedgerError(Exception):
    """The ledger could not answer (no variable, refused, timed out, a bad reply, the server gone)."""


class LedgerTimeout(LedgerError):
    """No answer within the read's deadline."""


def digest(data):
    """The ledger's digest of a raw tile body; ABSENT for None (no tile)."""
    return ABSENT if data is None else hashlib.blake2b(data, digest_size=32).digest()


def _mac(secret, token, tag, *parts):
    m = hmac.new(secret, tag + token.encode("ascii") + b"\0", hashlib.sha256)
    for p in parts:
        m.update(p)
    return m.digest()


def _key_ok(z, x, y):
    return 0 <= z <= MAX_Z and 0 <= x < (1 << z) and 0 <= y < (1 << z)


def _recv(conn, n, idle_s):
    """n bytes from conn: the first within idle_s, the rest within FRAME_S; None at a clean end before any byte."""
    buf = bytearray()
    conn.settimeout(idle_s)
    while len(buf) < n:
        b = conn.recv(n - len(buf))
        if not b:
            if buf:
                raise ConnectionError("frame cut short")
            return None
        if not buf:
            conn.settimeout(FRAME_S)
        buf += b
    return bytes(buf)


class Ledger:
    """The server process's ledger and its loopback listener."""

    def __init__(self, token, cap=LEDGER_MAX, max_conn=MAX_CONN):
        self.token = token
        self.pid = os.getpid()
        self.cap = cap
        self.max_conn = max_conn
        self.secret = secrets.token_bytes(32)
        self._d = {}
        self._lock = threading.Lock()
        self._conns = 0
        self._closed = False
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._sock.bind(("127.0.0.1", 0))
            self._sock.listen(64)
        except OSError:
            self._sock.close()
            raise
        self.port = self._sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True, name="dem-ledger").start()

    def env_value(self):
        return f"{self.port}:{self.secret.hex()}"

    def __len__(self):
        with self._lock:
            return len(self._d)

    def query(self, key):
        """The digest bound to key, or None."""
        with self._lock:
            return self._d.get(key)

    def bind(self, key, dg):
        """key bound to dg unless it is bound already: the bound digest; None (FULL) at the cap."""
        with self._lock:
            got = self._d.get(key)
            if got is None:
                if len(self._d) >= self.cap:
                    return None
                got = self._d[key] = dg
            return got

    def close(self):
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass

    def _accept(self):
        while not self._closed:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                if self._closed:
                    return
                time.sleep(0.05)            # (out of descriptors: not a spin)
                continue
            with self._lock:
                ok = self._conns < self.max_conn
                if ok:
                    self._conns += 1
            if not ok:
                conn.close()
                continue
            try:
                threading.Thread(target=self._serve, args=(conn,), daemon=True, name="dem-ledger-conn").start()
            except RuntimeError:
                conn.close()
                with self._lock:
                    self._conns -= 1

    def _serve(self, conn):
        idle = FIRST_S
        try:
            while True:
                frame = _recv(conn, REQ_SIZE, idle)
                if frame is None:
                    return
                body, mac = frame[:_REQ.size], frame[_REQ.size:]
                if not hmac.compare_digest(mac, _mac(self.secret, self.token, b"req", body)):
                    return
                op, z, x, y, dg = _REQ.unpack(body)
                if not _key_ok(z, x, y):
                    return
                if op == b"Q" and dg == ABSENT:
                    got = self.query((z, x, y))
                    status, out = (UNBOUND, ABSENT) if got is None else (BOUND, got)
                elif op == b"B":
                    got = self.bind((z, x, y), dg)
                    status, out = (FULL, ABSENT) if got is None else (BOUND, got)
                else:
                    return
                rep = _REP.pack(status, out)
                conn.sendall(rep + _mac(self.secret, self.token, b"rep", body, rep))
                idle = IDLE_S
        except (OSError, ValueError, struct.error):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass
            with self._lock:
                self._conns -= 1


class _Client:
    """A worker process's one connection to the ledger (requests in turn: a loopback round trip is ~0.1 ms)."""

    def __init__(self, port, secret):
        self.pid = os.getpid()
        self.port, self.secret = port, secret
        self.lock = threading.Lock()
        self.sock = None

    def _drop(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def call(self, token, op, key, dg, deadline):
        z, x, y = key
        body = _REQ.pack(op, z, x, y, dg)
        req = body + _mac(self.secret, token, b"req", body)
        left = deadline - time.monotonic()
        if left <= 0 or not self.lock.acquire(timeout=left):
            raise LedgerTimeout("ledger busy")
        try:
            for _ in range(2):
                reused = self.sock is not None
                left = deadline - time.monotonic()
                if left <= 0:
                    raise LedgerTimeout("ledger: no time left")
                try:
                    if self.sock is None:
                        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=left)
                    self.sock.settimeout(left)
                    self.sock.sendall(req)
                    rep = bytearray()
                    while len(rep) < REP_SIZE:
                        b = self.sock.recv(REP_SIZE - len(rep))
                        if not b:
                            raise ConnectionError("ledger closed the connection")
                        rep += b
                except socket.timeout as e:
                    self._drop()
                    raise LedgerTimeout(f"ledger: {e}") from None
                except OSError as e:
                    self._drop()
                    if reused:                  # (an idle connection the server closed: once more, new)
                        continue
                    raise LedgerError(f"ledger: {type(e).__name__}: {e}") from None
                rep = bytes(rep)
                rb, mac = rep[:_REP.size], rep[_REP.size:]
                if not hmac.compare_digest(mac, _mac(self.secret, token, b"rep", body, rb)):
                    self._drop()
                    raise LedgerError("ledger: a reply with a wrong MAC")
                status, out = _REP.unpack(rb)
                if status not in (BOUND, UNBOUND, FULL):
                    self._drop()
                    raise LedgerError("ledger: an unknown reply")
                return status, out
            raise LedgerError("ledger: the connection was closed twice")
        finally:
            self.lock.release()


_server = None              # this process's Ledger (start): the server's
_client = [None, None]      # [ENV value, _Client] of this process
_client_lock = threading.Lock()


def start(token, cap=LEDGER_MAX):
    """The server's ledger for token, its variable put in this environment (for the workers it starts). Raises OSError
    when no loopback listener can be made (earthd warns: every read of the session is faulted then)."""
    global _server
    stop()
    _server = Ledger(token, cap)
    os.environ[ENV] = _server.env_value()
    return _server


def stop():
    """The ledger closed and its variable removed (tests; a server start that has no token)."""
    global _server
    s, _server = _server, None
    if s is not None:
        s.close()
    os.environ.pop(ENV, None)


def _client_for():
    v = os.environ.get(ENV, "")
    with _client_lock:
        c = _client[1]
        if c is not None and _client[0] == v and c.pid == os.getpid():
            return c
        m = _ENV_VALUE.fullmatch(v)
        if m is None or not 0 < int(m.group(1)) < 65536:
            raise LedgerError(f"no ledger ({ENV} {'unset' if not v else 'invalid'})")
        c = _Client(int(m.group(1)), bytes.fromhex(m.group(2)))     # (a forked child: its own, never the parent's)
        _client[0], _client[1] = v, c
        return c


def ask(token, op, key, dg, deadline):
    """(status, digest) of op (b"Q" or b"B") for key = (z, x, y) under token, by monotonic deadline. Raises LedgerError
    (LedgerTimeout)."""
    z, x, y = key
    if not _key_ok(z, x, y):
        raise LedgerError(f"no ledger key {key}")
    s = _server
    if s is not None and s.pid == os.getpid() and s.token == token:
        if op == b"Q":
            got = s.query(key)
            return (UNBOUND, ABSENT) if got is None else (BOUND, got)
        got = s.bind(key, dg)
        return (FULL, ABSENT) if got is None else (BOUND, got)
    return _client_for().call(token, op, key, dg, deadline)
