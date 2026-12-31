"""The elevation's session answer ledger (tq334): in an endpoint session with a start's token (revisit.ENDPOINT_ENV,
revisit.endpoint_token) one answer per Mapterhorn tile for the whole start, whoever reads it first. The answer is a
32-byte digest of the raw body (blake2b-256; ABSENT: no tile), held in the memory of the server process that minted the
token (earthfast's demledger.rs, on Rust threads that never take the GIL): set once, never changed, never removed, gone
with that process and its token. dem.Dem._bound reads through it; a read whose answer is not the session's is faulted.

earthd's start calls start_for_env right after it mints the token, before any worker process starts; the workers inherit
ENV ("port:secret hex": the listener's loopback port and this start's random secret; internal, no switch, keyed by
nothing: the token keys, blockcache._ENV_IGNORED). No token, no ledger: no thread, no socket, ENV removed. The secret is
never logged, and a player report shows only that ENV is set (its name matches reportsend.SECRET_RE)."""
import hashlib
import logging
import os
import re
import secrets
import threading
import time

import fast

log = logging.getLogger("earthd.demledger")

ENV = "BNGE_DEM_LEDGER_KEY"       # (KEY: reportsend.SECRET_RE masks it; blockcache._ENV_IGNORED; childenv.WORKER_ONLY)
NATIVE = 702                # earthfast: dem_ledger_*
ABI = 1                     # earthfast DEM_LEDGER_ABI
LEDGER_MAX = 262144         # keys (a big first visit binds ~3100; past it B answers FULL: that read is faulted)
MAX_CONN = 128              # connections at once (one per reading process)
BIND_WAIT_S = 2.0           # s: one deadline for a read's Q and B together
CHECK_S = 30.0              # s between check()'s looks at the listener
ABSENT = bytes(32)          # the digest of "no tile" (404, a remembered miss, not in the file list)
BOUND, UNBOUND, FULL, ERROR, TIMEOUT = 0, 1, 2, 3, 4
DIRECT = True               # (tests: False sends the server's own asks over its socket too)
_ENV_VALUE = re.compile(r"([0-9]{1,5}):([0-9a-f]{64})")

_memo = {}                  # (token, (z, x, y)) -> digest, only ever from a ledger reply (set once there: never stale)
_lock = threading.Lock()
_started = [False]          # this process started the ledger (check() looks only then)
_warned = set()             # warnings given once per process ("error", "dead")
_checked = [0.0]


def _native():
    fast.require(NATIVE, "the elevation's session answer ledger (tq334)")
    ef = fast._ef
    if getattr(ef, "DEM_LEDGER_ABI", None) != ABI:
        raise RuntimeError(f"earthfast's ledger interface is {getattr(ef, 'DEM_LEDGER_ABI', None)}, not {ABI}")
    return ef


def digest(data):
    """The ledger's digest of a raw tile body; ABSENT for None (no tile)."""
    return ABSENT if data is None else hashlib.blake2b(data, digest_size=32).digest()


def _reset():
    with _lock:
        _memo.clear()
        _warned.clear()


def start(token):
    """This process's ledger for token (a running one replaced), ENV set for the workers it starts: the port. Raises
    (NativeMissing, RuntimeError, OSError, ValueError) when it cannot."""
    ef = _native()
    secret = secrets.token_bytes(32)
    port = ef.dem_ledger_start(token, secret, LEDGER_MAX, MAX_CONN)
    os.environ[ENV] = f"{port}:{secret.hex()}"
    _reset()
    _started[0] = True
    return port


def stop():
    """The ledger closed (if this process runs one) and ENV removed (tests)."""
    _started[0] = False
    os.environ.pop(ENV, None)
    _reset()
    ef = fast._ef if fast.AVAILABLE else None
    if ef is not None and callable(getattr(ef, "dem_ledger_stop", None)):
        ef.dem_ledger_stop()


def start_for_env(logger=log):
    """earthd's start, after the token is minted: a token in revisit.ENDPOINT_ENV starts the ledger; anything else
    removes ENV (a stale one inherited from elsewhere is never used). The port, or None. A ledger that cannot start
    leaves ENV unset: every tokened read of the session is faulted (nothing kept), and the log says so."""
    import revisit
    v = os.environ.get(revisit.ENDPOINT_ENV, "").strip().lower()
    if not revisit._ENDPOINT_TOKEN.fullmatch(v):
        os.environ.pop(ENV, None)
        return None
    try:
        port = start(v)
    except Exception as e:
        os.environ.pop(ENV, None)
        logger.warning("elevation: the session answer ledger did not start (%s: %s): nothing read from the live "
                       "endpoint is kept this session", type(e).__name__, e)
        return None
    logger.info("elevation: the session answer ledger listens on 127.0.0.1:%d", port)
    return port


def known(token, key):
    """The digest a ledger reply bound to key under token in this process, or None."""
    with _lock:
        return _memo.get((token, key))


def remember(token, key, dg):
    with _lock:
        _memo[(token, key)] = dg


def _warn_once(what, msg, *args):
    with _lock:
        if what in _warned:
            return
        _warned.add(what)
    log.warning(msg, *args)


def ask(token, op, key, dg, wait_s):
    """(status, digest, detail) of op (b"Q" or b"B") for key = (z, x, y) under token within wait_s seconds. Never
    raises: every failure is ERROR or TIMEOUT (the read is faulted)."""
    try:
        m = _ENV_VALUE.fullmatch(os.environ.get(ENV, ""))
        port, secret = (int(m.group(1)), bytes.fromhex(m.group(2))) if m else (0, ABSENT)
        if m is None and not DIRECT:
            raise LookupError(f"no ledger ({ENV} unset or invalid)")
        st, got, why = _native().dem_ledger_ask(port if port < 65536 else 0, secret, token, op, *key, dg,
                                                float(wait_s), DIRECT)
    except Exception as e:
        st, got, why = ERROR, ABSENT, f"{type(e).__name__}: {e}"
    if st == ERROR:
        _warn_once("error", "elevation: the session answer ledger did not answer (%s): reads it cannot check are "
                   "not kept", why)
    return st, got, why


def check(logger=log):
    """earthd's periodic look (about every CHECK_S): a ledger this process started whose listener died warns once.
    Returns at once when none runs here."""
    if not _started[0] or time.monotonic() - _checked[0] < CHECK_S:
        return
    _checked[0] = time.monotonic()
    try:
        s = _native().dem_ledger_stats()
    except Exception:
        return
    if not (s.get("running") and s.get("accept_alive")):
        with _lock:
            if "dead" in _warned:
                return
            _warned.add("dead")
        logger.warning("elevation: the session answer ledger stopped listening: nothing more read from the live "
                       "endpoint is kept this session; restart the server")
