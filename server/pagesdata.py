"""BeamNG.Earth-data's GitHub Pages: a dataset's manifest (the build in use) pinned on disk, the primitives that read,
pin and fetch it, and the server run's one decision of each dataset's build (the session).

A dataset (rail, lanes, signs, regional...) publishes <PAGES>/<name>/manifest.json beside its shards; its "built"
names the build the shards on disk belong to, and its "data" (data_url) the https folder the build's files are served
from instead (the tile host, R2 behind Cloudflare's cache, data/<dataset>/<key>/, never overwritten), or none: beside the
manifest on Pages.

One build per server run (2026-11-24, ~/bnge-tests/manifestaudit/REPORT.md R1-R6): every manifest is decided once per
run and never replaced while the run uses it. Before, a pin older than MANIFEST_TTL_S was used at once and refreshed in
the background, and the refresh's build taken mid-run, in each process at its own time: the first minutes of almost
every session planned cells on two builds side by side (their plans in one run folder, tiles keyed on the newer),
filed Pages' newer shards under the older build, and re-joined shared layers column by column. Now:
- the server's main process decides each weekly dataset before its worker processes start (MapData.freeze_manifests):
  the manifest pinned on disk, whatever its age; without one (a first run) one fetched then, FETCH_WAIT_S at most, else
  "none" (no data) for the whole run. A decision is a file in the run's session folder (SESSION_ENV, handed to every
  worker process, respawned and elastic ones too, by the environment they inherit); the first decision of a dataset
  wins, so a dataset first asked in a worker (lazily, e.g. a roof folder) is still one build in every process;
- a pin older than MANIFEST_TTL_S is fetched again in the background by the process that decided it, and pinned for
  the NEXT start only (stale-if-error: a failure faults no build, netfetch.stale_ok; asked again after RETRY_S,
  doubling per failure in a row up to MANIFEST_TTL_S: netfetch.Backoff);
- a build's files come from its "data" host (build-addressed); Pages (no "data", or the data host failing) only while
  Pages' own manifest names the session's build and the file comes from the same Pages deploy as that manifest
  (Manifest.fetch: else OtherBuild, the file not had in this run);
- a process without a session folder (tools, tests, a server's helper started on its own) decides once per process;
- a pinned session (seed_session: tools/build_cip.py --pins, the CIP planet build's shards, 2026-11-24) holds exactly
  the decisions it was seeded with, made days before in another job: a dataset not in it is "none" for the run in
  every process (never decided from the disk or the network), and no pin is fetched again.

(2026-11-09, the night of 1.9.0: GitHub answered 504s for hours; every road worker process asked each dataset's
manifest for itself, 2 tries x 20 s, two at a time, and dropped the data it had on disk once a day's manifest was due:
world gen hung at 15 % for players. Now only the deciding process asks, once.)

rail tags, lane tags, sign tags (railtags.Shards), the OSM tag / year / colour / area / tall-building archives
(osmtagshards, osmyears ...), New York's shards (nycshards: session_take) and the regional scenery (regionaldata) read
their manifests and fetch their files through the one state machine here.
"""
import functools
import email.utils
from functools import cache
import json
import logging
import os
import sys
import threading
import time

import netfetch

log = logging.getLogger("earthd.pagesdata")

PAGES = os.environ.get("BNE_DATA_PAGES", "https://tecnagamer.github.io/BeamNG.Earth-data")

MANIFEST_TTL_S = 24 * 3600      # a pin older than this is fetched again in the background (for the next start)
RETRY_S = 3600                  # that fetch failing: asked again after this long (doubling)
FETCH_WAIT_S = 90.0             # s a first run waits for a manifest none is pinned of (then "none" for the run)
SESSION_ENV = "BNGE_PAGES_SESSION"  # the server run's folder of decided manifests (earthd, before its workers start)
SESSION_KEEP_S = 7 * 86400      # other runs' session folders untouched this long are removed (start_session)
PAGES_CHECK_S = 60.0            # s a look at Pages' manifest (Manifest.fetch's Pages fallback) is trusted
SAME_DEPLOY_S = 1800.0          # s between two files' Last-Modified on Pages within which they are one deploy


@cache
def _native():
    import fast
    fast.require(711,"dataset hosts")
    if getattr(fast._ef, "PAGES_ABI", None) != 2:
        raise fast.NativeMissing("dataset hosts need PAGES_ABI 2. Rebuild the native module.")
    return fast._ef


def read_pin(d):
    """(the manifest pinned in folder d, its age s), or (None, None)."""
    try:
        path = os.path.join(d, "manifest.json")
        age = time.time() - os.path.getmtime(path)
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), age
    except (OSError, TypeError, ValueError):
        return None, None


def data_url(m):
    """A dataset manifest's "data": the https folder its build's files are served from (the data repo's workflow puts
    them on the project's tile host, R2 behind Cloudflare's cache, data/<dataset>/<build>/, the same paths as on
    Pages), or None: the files beside the manifest on Pages. (2026-11-11: ~1.15 TB a month of players' reads against
    Pages' 100 GB soft limit.)"""
    return _native().pages_data_url(m)


def _host_first(get, data, rel, pages):
    """rel from the data host (get(url)), else pages(). Every request waits here, none under a native call: a daemon
    thread that has Rust frames then holds up the interpreter's exit, and could crash it (3.12)."""
    if not data:
        return pages()
    try:
        return get(f"{data}/{rel}")
    except Exception as e:
        if not _native().pages_may_retry(netfetch, e):
            raise
        first = e
    try:
        return pages()
    except Exception:
        raise first from None


def fetch_data(fetcher, data, pages, rel, kind="demand", **fetch_options):
    """rel's bytes from a dataset's data host (data: data_url's, or None) else its Pages folder (pages). The data
    host failing (not a 404: that answers for the build) is asked of Pages as well, while Pages still has the files
    (old clients read them there); that failing too raises the data host's error, never a NotFound (no "none
    there" from a copy that may be gone). Not bound to a build: only for files checked against their manifest's entry
    (nycshards: each shard's sha256); a dataset's Manifest.fetch reads Pages only while Pages serves the run's build.
    fetch_options go to both hosts' requests."""
    def get(url):
        return fetcher.get(url, kind=kind, **fetch_options).body
    return _host_first(get, data, rel, lambda: get(f"{pages}/{rel}"))


def write_atomic(path, body):
    """body to path whole: a temporary file of this process and thread's own, renamed over it. Several fetching the
    same file at once (the road processes' first tiles in Germany on a cold cache) each write a whole one; a shared
    temporary name had one's rename fail and another read a part of it. A rename refused with path there (Windows:
    another process holds it open) keeps that copy, another fetch's of the same bytes; a write that fails (a full disk)
    leaves no temporary file behind."""
    tmp = _part_path(path)
    try:
        _mf_write(tmp, body)
    except BaseException:
        _discard_part(tmp)
        raise
    try:
        os.replace(tmp, path)
    except OSError:
        _discard_part(tmp)
        if not os.path.exists(path):
            raise


def _part_path(path):
    return "{}.{}-{}.part".format(path, os.getpid(), threading.get_ident())


def _discard_part(tmp):
    try:
        os.remove(tmp)
    except OSError:
        pass


def fetch_pin(fetcher, base, d, raw=False):
    """The manifest of base (a dict; raw: (dict, its text, its Last-Modified or None)), fetched and pinned in folder d
    (None: not kept); raises when it cannot be had."""
    native = _mf_native()
    ctx = sys.modules[__name__]
    url, kind = native.mf_fetch_pin(ctx, base)
    response = fetcher.get(url, kind=kind)
    got, text, body = native.mf_parse_pin(ctx, response)
    if d:
        os.makedirs(d, exist_ok=True)
        write_atomic(os.path.join(d, "manifest.json"), body)
    return (got, text, _last_modified(response)) if raw else got


def read_pin_text(d):
    """(the text of the manifest pinned in folder d, its age s), or (None, None) (none, or not a JSON object)."""
    native = _mf_native()
    try:
        path = os.path.join(d, "manifest.json")
        age = time.time() - os.path.getmtime(path)
        text = _mf_read_text(path)
        if native.mf_document(_mf_ctx, text) is not None:
            return text, age
    except (OSError, TypeError, ValueError):
        pass
    return None, None


def _last_modified(resp):
    return _mf_native().mf_last_modified(sys.modules[__name__], resp)


def build_of(manifest):
    """The build ("built") a manifest names, or None."""
    return _native().pages_build_of(manifest)


class OtherBuild(netfetch.FetchFailed):
    """Pages serves another build than the session's (or cannot say which): its file is not had in this run (a fault,
    as any file not had: what is built without it is not kept)."""


# --- the session: one decision per dataset per server run ------------------------------------------------------------
_PROC = {}                      # (session folder or cache folder, ident) -> manifest body (str) or None: decided
_PROC_LOCK = threading.Lock()
_UNSET = object()  # None is a complete decision.


@functools.cache
def _pin_native():
    import fast
    fast.require(742, "dataset sessions")
    if getattr(fast._ef, "SESSION_PINS_ABI", None) != 2:
        raise fast.NativeMissing("dataset sessions need SESSION_PINS_ABI 2. Rebuild the native module.")
    return fast._ef


# Keep the existing text codec and file context managers at the Python boundary.
def _pin_load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _pin_dump(path, record):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(record, fh)


def _pin_fd_dump(fd, record):
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(record, fh)


def start_session(cache_dir):
    """earthd's main process, before its worker processes start: a session folder of this run's own in the environment
    they inherit (SESSION_ENV); other runs' folders untouched for SESSION_KEEP_S removed. The folder."""
    native = _pin_native()
    import shutil
    root = os.path.join(cache_dir, "pagesdata", "session")
    now = time.time()
    try:
        for name in os.listdir(root):
            entry = os.path.join(root, name)
            try:
                if native.pin_expired(now - os.path.getmtime(entry), SESSION_KEEP_S):
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                pass
    except OSError:
        pass

    pid, stamp = str(os.getpid()), str(time.time_ns())
    os.makedirs(root, exist_ok=True)
    attempt = 0
    while True:
        folder = os.path.join(root, native.pin_folder(pid, stamp, attempt))
        try:
            os.mkdir(folder)
            break
        except FileExistsError:
            attempt += 1
    os.environ[SESSION_ENV] = folder
    _OWNER[:] = [folder, os.getpid()]
    return folder


_OWNER = []                     # [session folder, pid] of the process that started the session (start_session)


def session_owner(cache_dir):
    """Is this process the one that started cache_dir's session (the server's main process: it fetches the stale pins
    again for the next start, whoever decided them)?"""
    folder = session_dir(cache_dir)
    return folder is not None and _OWNER == [folder, os.getpid()]


def ensure_session(cache_dir):
    """A tool or helper that starts worker processes (build_decisions, bake_area, the BeamMP share helper): the session
    it inherited when it is cache_dir's (a server's helper: the server's builds), else one of its own. The folder."""
    return session_dir(cache_dir) or start_session(cache_dir)


def session_dir(cache_dir):
    """The run's session folder when it is cache_dir's (SESSION_ENV), else None (decided per process)."""
    folder = _pin_native().pin_session_dir(sys.modules[__name__])
    if not folder or not cache_dir:
        return None
    # Use host path rules, including Windows case folding. Never resolve links.
    try:
        inherited = os.path.normcase(os.path.abspath(os.path.dirname(os.path.dirname(folder))))
        local = os.path.normcase(os.path.abspath(os.path.join(cache_dir, "pagesdata")))
    except (TypeError, ValueError):
        return None
    return folder if inherited == local else None


def _entry(sdir, ident):
    return os.path.join(sdir, _pin_native().pin_entry(ident))


def _pin_record(path):
    try:
        return _pin_load(path)
    except (OSError, ValueError):
        return None


def _read_entry(path, ident):
    """(True, body) of a decision file for ident, (False, None) none (or not whole yet)."""
    return _pin_native().pin_record(_pin_record(path), ident)


def session_get(cache_dir, ident):
    """(True, body) when dataset ident's manifest is decided for this run (body: its text, None: no data this run), else
    (False, None). ident: the dataset's name and base URL ("<name>|<base>")."""
    native = _pin_native()
    folder = session_dir(cache_dir)
    key = (folder or cache_dir, ident)
    with _PROC_LOCK:
        body = _PROC.get(key, _UNSET)
    action = native.pin_lookup(body is not _UNSET, folder is not None)
    if action == "cached":
        return True, body
    if action == "missing":
        return False, None
    entry = _read_entry(_entry(folder, ident), ident)
    if entry[0]:
        with _PROC_LOCK:
            return entry[0], _PROC.setdefault(key, entry[1])
    if session_pinned(cache_dir) is not None:
        log.warning("pagesdata %s: not in the run's pin set: no data this run", ident)
        return True, session_put(cache_dir, ident, None, "unpinned")[0]
    return entry


PINS_NAME = "_pins.json"        # in a session folder: the run is pinned (seed_session); its idents
_PINNED = {}                    # session folder -> frozenset of the pinned idents, or None (not pinned)


def session_pinned(cache_dir):
    """The idents a pinned session (seed_session) was seeded with (a frozenset), or None: not a pinned session (or
    no session)."""
    folder = session_dir(cache_dir)
    if folder is None:
        return None
    with _PROC_LOCK:
        if folder in _PINNED:
            return _PINNED[folder]
    try:
        ids = frozenset(map(str, _pin_load(os.path.join(folder, PINS_NAME))["idents"]))
    except (OSError, ValueError, KeyError, TypeError):
        ids = None
    with _PROC_LOCK:
        return _PINNED.setdefault(folder, ids)


def seed_session(cache_dir, datasets):
    """A pinned run (tools/build_cip.py --pins): a session folder of its own (start_session, in the environment its
    worker processes inherit) holding exactly the decisions datasets gives ({ident: manifest text, or None: no data}),
    marked pinned: every process of the run reads those builds, a dataset not named is none for the run (session_get),
    and no pin is fetched again (Manifest._adopt). Raises when a decision could not be recorded as given. The folder."""
    native = _pin_native()
    folder = start_session(cache_dir)
    for ident in sorted(datasets):
        body = datasets[ident]
        native.pin_seed_value(ident, body)
        chosen, _ = session_put(cache_dir, ident, body, "pins")
        # Workers must be able to read the same bytes before the marker appears.
        matches = chosen == body and _read_entry(_entry(folder, ident), ident) == (True, body)
        native.pin_seed_verified(ident, matches)
    path = os.path.join(folder, PINS_NAME)
    write_atomic(path, json.dumps({"idents": sorted(datasets)}).encode("utf-8"))
    with _PROC_LOCK:
        _PINNED.pop(folder, None)
    return folder


def session_entries(cache_dir):
    """{ident: manifest text or None} of every decision in the run's session folder (the pin set a plan records:
    tools/build_cip.py), {} without a session."""
    native = _pin_native()
    folder = session_dir(cache_dir)
    if folder is None:
        return {}
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return {}
    out = {}
    for name in names:
        if not native.pin_candidate(name, PINS_NAME):
            continue
        path = os.path.join(folder, name)
        row = _pin_record(path)
        ident = row.get("ident") if isinstance(row, dict) else None
        if isinstance(ident, str) and _entry(folder, ident) == path:
            out[ident] = native.pin_record(row, ident)[1]
    return out


def _publish_pin(native, folder, path, tmp, record):
    os.makedirs(folder, exist_ok=True)
    _pin_dump(tmp, record)
    try:
        getattr(os, native.pin_publish_method(os.name == "nt"))(tmp, path)
        return True
    except FileExistsError:
        return False
    except OSError:
        pass
    # Without links a reader may see a partial file until the winner closes it.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        _pin_fd_dump(fd, record)
        return True
    except FileExistsError:
        return False


def session_put(cache_dir, ident, body, who=""):
    """Decide dataset ident's manifest for this run (body: its text, or None: no data this run) unless another thread
    or process decided it first. (the decision in use, whether it is this call's): the first one wins, in every process
    of the run."""
    native = _pin_native()
    folder = session_dir(cache_dir)
    key = (folder or cache_dir, ident)
    won = True
    if folder is not None:
        path = _entry(folder, ident)
        record = {"ident": ident, "body": body, "pid": os.getpid(), "by": who, "at": time.time()}
        tmp = _part_path(path)
        try:
            won = _publish_pin(native, folder, path, tmp, record)
        except OSError as error:
            log.warning("pagesdata session %s: %s: %s", ident, type(error).__name__, error)
        finally:
            _discard_part(tmp)
        if not won:
            attempts, delay = native.PIN_RETRY
            for _ in range(attempts):
                found, winner = _read_entry(path, ident)
                if found:
                    body = winner
                    break
                time.sleep(delay)
    # Do not hold the process lock over any file operation or sleep.
    with _PROC_LOCK:
        if key in _PROC:
            return _PROC[key], False
        _PROC[key] = body
        return body, won


def session_reset():
    """Forget this process's decisions (tests)."""
    with _PROC_LOCK:
        _PROC.clear()
        _PINNED.clear()


def session_take(cache_dir, ident, decide, who=""):
    """Dataset ident's manifest text for this run (None: no data this run): the run's decision, else decide() -> text or
    None, recorded (session_put: the first decision in any process of the run wins). (body, mine): mine when this call
    decided it."""
    have, body = session_get(cache_dir, ident)
    if have:
        return body, False
    return session_put(cache_dir, ident, decide(), who)     # (decide() may wait for the network: not under a native call)


# Resolve the extension and its callback module lazily. Only these module
# references are stable across calls. Build and decision values can change.
_mf_api = _mf_ctx = None


def _mf_native():
    global _mf_api, _mf_ctx
    if _mf_api is not None:
        return _mf_api
    import fast
    fast.require(742, "dataset manifests")
    if getattr(fast._ef, "MANIFEST_ABI", None) != 2:
        raise fast.NativeMissing("dataset manifests need MANIFEST_ABI 2. Rebuild the native module.")
    _mf_ctx = sys.modules[__name__]
    _mf_api = fast._ef
    return _mf_api


def _mf_load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _mf_read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _mf_write(path, body):
    with open(path, "wb") as fh:
        fh.write(body)


def _mf_first_request(m, out):
    # Daemon threads may outlive their caller. Never wait for remote I/O with
    # a Rust frame on the thread that Python will stop at interpreter exit.
    def fetch():
        try:
            with netfetch.stale_ok(True):
                reply = fetch_pin(m.fetcher, m.base, m.dir, raw=True)
                # A timed-out join may observe the text before the key is available.
                doc, out["text"], out["lm"] = reply
                out["at"], out["built"] = time.monotonic(), m.key(doc)
        except Exception as error:
            out["error"] = error
    return fetch


def _manifest_thread(m, target):
    return threading.Thread(daemon=True, target=target, name=f"{m.name}-manifest")


def _finish_manifest(m):
    # Clear ownership before waking any waiter, even if publication failed.
    with m.lock:
        event, m.fetching = m.fetching, None
    if event is not None:
        event.set()


def _mf_refresh_io(m):
    now = time.time()
    try:
        try:
            with netfetch.stale_ok(True):
                got = fetch_pin(m.fetcher, m.base, m.dir)
        except Exception as error:
            with m.lock:
                netfetch.refresh_failed(log, m.backoff, now, f"{m.name} manifest", error)
                m.refresh_at = m.backoff.until
            return
        with m.lock:
            m.backoff.ok()
            m.refresh_at = now + m.ttl
            built = m.key(got)
        if built != m.built:
            log.info("%s: build %s pinned for the next start (this run keeps %s)", m.name, built, m.built)
    finally:
        _finish_manifest(m)


class Manifest:
    """The manifest in use of one BeamNG.Earth-data Pages dataset (name: its folder under PAGES), pinned in
    <cache_dir>/pagesdata/<name>, decided once for the server run (the session: see the module docstring) and never
    replaced while the run uses it.

    current() is the manifest in use (deciding it at the first ask); known()/build() its build (the tiles' cache keys;
    known() decides from the session or the pin without asking the network, None while neither has one). fetch(rel)
    reads a file of the build from the manifest's "data" host (data/None in self.data, data_url), else Pages while Pages
    serves the same build (OtherBuild otherwise). key (build_of) is what "another build" means for a dataset; on_change
    runs (under self.lock) when the build is taken, so nothing decoded before it is used. local (() -> folder) reads
    that folder's manifest.json instead of Pages, once. recheck is kept for its callers: every manifest is frozen for
    the run now (regionaldata asked for it with recheck=False; the background refresh replaced it anyway, R6)."""

    def __init__(self, cache_dir, fetcher, name, *, base=None, ttl=MANIFEST_TTL_S, retry_s=RETRY_S,
                 wait_s=FETCH_WAIT_S, key=build_of, on_change=None, local=None, recheck=True):
        _mf_native().mf_init(sys.modules[__name__], self, cache_dir, fetcher, name,
                              base, ttl, retry_s, wait_s, key, on_change, local, recheck)

    def ident(self):
        """The dataset's name in the session: its name and folder URL."""
        return _mf_native().mf_ident(sys.modules[__name__], self)

    def known(self, recheck_s=None):
        """The build in use as far as known without asking the network: the run's decision, else the one pinned on
        disk (decided then), else None (none pinned yet). (The tiles built in a run's first minutes had other keys
        than the same tiles built later, in the revisit cache: a warm drive rebuilt and stored again ~1.5 GB of far
        tiles, 2026-11-04.) recheck_s: with none pinned yet, the folder is looked at again at most this often (None:
        once; another process pins it a few seconds into a first run, 2026-11-13)."""
        check, value = (_mf_api or _mf_native()).mf_known(_mf_ctx, self, recheck_s)
        if check:
            self._decide(network=False)
            return self.built
        return value

    def current(self):
        """The manifest in use (a dict), or None (no data this run).

        Decided at the first ask (_decide): the run's decision when one is made (by the main process before the
        workers start, or another process), else the manifest pinned on disk whatever its age, else (a first run) one
        fetched now by one thread while the others wait, wait_s at most, else none for the run. A pin older than ttl
        is fetched again in the background by the process that decided it, for the next start (stale-if-error).
        A local folder's manifest is read once, before Pages, and kept."""
        native = _mf_native()
        folder = self.local() if self.local is not None else None
        if folder is not None:
            with self.lock:
                if self.manifest is not None:
                    return self.manifest
            try:
                got = _mf_load(os.path.join(folder, "manifest.json"))
            except (OSError, ValueError) as error:
                log.warning("%s: %s: %s", self.name, folder, error)
                got = None
            return self._take(got)
        action = native.mf_current(bool(self.decided), self.fetcher is None)
        if action == "missing":
            return None
        if action == "decide":
            self._decide(network=True)
        if self.refresh_at is not None:
            self._maybe_refresh()
        return self.manifest

    def _install(self, got):
        # Caller holds the lock. Resolve both values before publishing either.
        key = None if got is None else self.key(got)
        changed = key != self.built
        data = data_url(got)
        self.manifest, self.built, self.data = got, key, data
        return changed

    def _adopt(self, text, mine, age=None):
        """Take the run's decision (text: the manifest's, None: no data this run) unless one is taken already; mine:
        this process decided it, from a pin age s old (None: fetched now or no pin): it fetches the pin again once
        it is older than ttl."""
        native = _mf_native()
        got = native.mf_document(_mf_ctx, text)
        pinned = session_pinned(self.cache_dir) is not None
        role = native.mf_owner(pinned, bool(mine), got is not None, bool(self.dir))
        owner = role == "mine"
        if role == "check" and session_owner(self.cache_dir):
            owner = True
            try:
                age = time.time() - os.path.getmtime(os.path.join(self.dir, "manifest.json"))
            except OSError:
                age = None
        with self.lock:
            if self.decided:
                return self.manifest
            changed = self._install(got)
            self.decided, self.mine = True, owner
            if owner and got is not None and self.dir and self.fetcher is not None:
                self.refresh_at = native.mf_deadline(_mf_ctx, self, age)
            if changed:
                self._changed()
            return self.manifest

    def _decide(self, network):
        """The run's manifest taken (and decided, when no process has): the session's, the pin's, else (network) a
        fetched one. network false: nothing taken when neither the session nor the disk has one."""
        native = _mf_native()
        ident = self.ident()
        have, text = session_get(self.cache_dir, ident)
        if have:
            return self._adopt(text, False)
        if self.dir:
            text, age = read_pin_text(self.dir)
            if text is not None:
                chosen, mine = session_put(self.cache_dir, ident, text, self.name)
                return self._adopt(chosen, mine, age)
        if not network:
            return None
        with self.lock:
            action = native.mf_first_request(bool(self.decided), self.fetching is not None)
            if action == "selected":
                return self.manifest
            if action == "wait":
                event = self.fetching
            else:
                self.fetching = threading.Event()
        if action == "wait":
            event.wait(self.wait_s)
            with self.lock:
                if self.decided:
                    return self.manifest
            chosen, _ = session_put(self.cache_dir, ident, None, self.name)
            return self._adopt(chosen, False)
        try:
            out = {}
            thread = _manifest_thread(self, _mf_first_request(self, out))
            thread.start()
            thread.join(self.wait_s)
            return self._accept_reply(ident, out)
        finally:
            _finish_manifest(self)

    def _accept_reply(self, ident, out):
        native = _mf_native()
        text, error = out.get("text"), out.get("error")
        if text is None:
            with self.lock:
                self.down_at = time.time()
                self.missing = isinstance(error, netfetch.NotFound)
            if not self.missing and self.fault_none:
                import revisit
                revisit.fault()
            reason = native.mf_failure(error, self.wait_s)
            log.info("%s manifest: none for this run (%s)", self.name, reason)
        chosen, won = session_put(self.cache_dir, ident, text, self.name)
        if text is not None:
            with self.lock:
                self._pages_seen = (out["at"], out["built"], out["lm"])
        return self._adopt(chosen, native.mf_mine(bool(won), text, chosen), 0.0)

    def _take(self, got):
        """Take a manifest read without the network (None: not available): the one in use."""
        with self.lock:
            if got is None:
                self.down_at = time.time()
            elif self._install(got):
                self._changed()
            return self.manifest

    def fetch(self, rel, kind="demand"):
        """The bytes of the build's file rel (path in the dataset's folder): from the manifest's "data" host, else (or
        that failing, not a 404: that answers for the build) Pages, while Pages serves this run's build (_from_pages);
        both failing raises the data host's error, never a NotFound (no "none there" from a copy that may be
        another). Ask current()/build() first: self.data is what the manifest in use names, None before one is read."""
        return _host_first(lambda url: self.fetcher.get(url, kind=kind).body, self.data, rel,
                           lambda: self._from_pages(rel, kind))

    def _read_pages_seen(self):
        with self.lock:
            return self._pages_seen

    def _save_pages_seen(self, seen):
        with self.lock:
            self._pages_seen = seen

    def _pages_look(self, kind, force=False):
        """(Pages' build of the dataset now, its manifest's Last-Modified), each None when not known; looked at again
        after PAGES_CHECK_S (force: now). Not pinned: only compared."""
        now = time.monotonic()
        at, b, lm = self._read_pages_seen()
        if not _native().pages_due(now, at, PAGES_CHECK_S, force):
            return b, lm
        try:
            r = self.fetcher.get(f"{self.base}/manifest.json", kind=kind)
            b, lm = _native().pages_seen(self, r, json, _last_modified)
        except Exception as e:
            log.debug("%s: Pages' manifest: %s: %s", self.name, type(e).__name__, e)
            b, lm = None, None
        self._save_pages_seen((now, b, lm))
        return b, lm

    def _from_pages(self, rel, kind):
        """rel's bytes from the dataset's Pages folder, when Pages' manifest names this run's build and the file is of
        the same Pages deploy as that manifest (their Last-Modified within SAME_DEPLOY_S, when both say). Else
        OtherBuild: Pages' files are of whatever build it serves now, and kept under this run's they mixed two builds
        under one key (R3: a stale pin in use while Pages served the next week's)."""
        url = f"{self.base}/{rel}"
        if self.any_build:
            return self.fetcher.get(url, kind=kind).body
        b, lm = self._pages_look(kind)
        no = _native().pages_refusal(self, netfetch, OtherBuild, rel, url, b, None)
        if no is not None:
            raise no
        r = self.fetcher.get(url, kind=kind)
        ls = _last_modified(r)
        if _native().pages_skewed(lm, ls, SAME_DEPLOY_S):
            b, lm = self._pages_look(kind, force=True)
            no = _native().pages_refusal(self, netfetch, OtherBuild, rel, url, b, (lm, ls, SAME_DEPLOY_S))
            if no is not None:
                raise no
        return r.body

    def build(self):
        """The build in use ("built" of its manifest), or None (no data this run)."""
        self.current()
        return self.built

    def _changed(self):
        """The build in use was taken (called under self.lock): drop what was decoded before it."""
        if self.on_change is not None:
            self.on_change()

    def _maybe_refresh(self):
        """This process decided the run's manifest from a pin older than ttl: fetch it again in the background, one
        fetch at a time, after the backoff when one failed. The answer is pinned for the next start; this run keeps
        its manifest."""
        native = _mf_native()
        now = time.time()
        with self.lock:
            if not native.mf_refresh_due(now, self.refresh_at, self.fetching is not None) or not self.backoff.due(now):
                return
            self.fetching = threading.Event()
            self.refresh_at = None
        _manifest_thread(self, self._refresh).start()

    def _refresh(self):
        """Fetch the manifest and pin it for the next start (this thread holds self.fetching). A failure is
        stale-if-error: it faults no build (netfetch.stale_ok), is logged once, and is asked again after
        self.backoff."""
        return _mf_refresh_io(self)
