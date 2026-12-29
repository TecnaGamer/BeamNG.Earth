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
    return _mf_native().mf_write_atomic(sys.modules[__name__], path, body)


def fetch_pin(fetcher, base, d, raw=False):
    """The manifest of base (a dict; raw: (dict, its text, its Last-Modified or None)), fetched and pinned in folder d
    (None: not kept); raises when it cannot be had."""
    native = _mf_native()
    ctx = sys.modules[__name__]
    url, kind = native.mf_fetch_pin(ctx, base)
    response = fetcher.get(url, kind=kind)
    return native.mf_parse_pin(ctx, response, d, raw)


def read_pin_text(d):
    """(the text of the manifest pinned in folder d, its age s), or (None, None) (none, or not a JSON object)."""
    return _mf_native().mf_read_pin_text(sys.modules[__name__], d)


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


@functools.cache
def _pin_native():
    import fast
    fast.require(711,"dataset sessions")
    if getattr(fast._ef, "SESSION_PINS_ABI", None) != 1:
        raise fast.NativeMissing("dataset sessions need SESSION_PINS_ABI 1. Rebuild the native module.")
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
    return _pin_native().pin_start_session(sys.modules[__name__], cache_dir)


_OWNER = []                     # [session folder, pid] of the process that started the session (start_session)


def session_owner(cache_dir):
    """Is this process the one that started cache_dir's session (the server's main process: it fetches the stale pins
    again for the next start, whoever decided them)?"""
    return _pin_native().pin_session_owner(sys.modules[__name__], cache_dir)


def ensure_session(cache_dir):
    """A tool or helper that starts worker processes (build_decisions, bake_area, the BeamMP share helper): the session
    it inherited when it is cache_dir's (a server's helper: the server's builds), else one of its own. The folder."""
    return _pin_native().pin_ensure_session(sys.modules[__name__], cache_dir)


def session_dir(cache_dir):
    """The run's session folder when it is cache_dir's (SESSION_ENV), else None (decided per process)."""
    return _pin_native().pin_session_dir(sys.modules[__name__], cache_dir)


def _entry(sdir, ident):
    return _pin_native().pin_entry(sys.modules[__name__], sdir, ident)


def _read_entry(path, ident):
    """(True, body) of a decision file for ident, (False, None) none (or not whole yet)."""
    return _pin_native().pin_read_entry(sys.modules[__name__], path, ident)


def session_get(cache_dir, ident):
    """(True, body) when dataset ident's manifest is decided for this run (body: its text, None: no data this run), else
    (False, None). ident: the dataset's name and base URL ("<name>|<base>")."""
    return _pin_native().pin_session_get(sys.modules[__name__], cache_dir, ident)


PINS_NAME = "_pins.json"        # in a session folder: the run is pinned (seed_session); its idents
_PINNED = {}                    # session folder -> frozenset of the pinned idents, or None (not pinned)


def session_pinned(cache_dir):
    """The idents a pinned session (seed_session) was seeded with (a frozenset), or None: not a pinned session (or
    no session)."""
    return _pin_native().pin_session_pinned(sys.modules[__name__], cache_dir)


def seed_session(cache_dir, datasets):
    """A pinned run (tools/build_cip.py --pins): a session folder of its own (start_session, in the environment its
    worker processes inherit) holding exactly the decisions datasets gives ({ident: manifest text, or None: no data}),
    marked pinned: every process of the run reads those builds, a dataset not named is none for the run (session_get),
    and no pin is fetched again (Manifest._adopt). Raises when a decision could not be recorded as given. The folder."""
    return _pin_native().pin_seed_session(sys.modules[__name__], cache_dir, datasets)


def session_entries(cache_dir):
    """{ident: manifest text or None} of every decision in the run's session folder (the pin set a plan records:
    tools/build_cip.py), {} without a session."""
    return _pin_native().pin_session_entries(sys.modules[__name__], cache_dir)


def session_put(cache_dir, ident, body, who=""):
    """Decide dataset ident's manifest for this run (body: its text, or None: no data this run) unless another thread
    or process decided it first. (the decision in use, whether it is this call's): the first one wins, in every process
    of the run."""
    return _pin_native().pin_session_put(sys.modules[__name__], cache_dir, ident, body, who)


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
    fast.require(711,"dataset manifests")
    if getattr(fast._ef, "MANIFEST_ABI", None) != 1:
        raise fast.NativeMissing("dataset manifests need MANIFEST_ABI 1. Rebuild the native module.")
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
                _mf_native().mf_first_reply(sys.modules[__name__], m, out, reply)
        except Exception as error:
            out["error"] = error
    return fetch


def _mf_refresh_io(m):
    now = time.time()
    try:
        with netfetch.stale_ok(True):
            got = fetch_pin(m.fetcher, m.base, m.dir)
    except BaseException as error:
        return _mf_native().mf_refresh(sys.modules[__name__], m, now, None, error)
    return _mf_native().mf_refresh(sys.modules[__name__], m, now, got, None)


def _mf_execute(m, plan):
    # Let every native caller unwind before joining or waiting on a daemon.
    request, state = plan
    if request is None:
        return state
    fn, args, kwargs = request
    native, ctx = _mf_native(), sys.modules[__name__]
    try:
        fn(*args, **(kwargs or {}))
    except BaseException as error:
        return native.mf_resume(ctx, m, state, error)
    return native.mf_resume(ctx, m, state, None)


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
        return (_mf_api or _mf_native()).mf_known(_mf_ctx, self, recheck_s)

    def current(self):
        """The manifest in use (a dict), or None (no data this run).

        Decided at the first ask (_decide): the run's decision when one is made (by the main process before the
        workers start, or another process), else the manifest pinned on disk whatever its age, else (a first run) one
        fetched now by one thread while the others wait, wait_s at most, else none for the run. A pin older than ttl
        is fetched again in the background by the process that decided it, for the next start (stale-if-error).
        A local folder's manifest is read once, before Pages, and kept."""
        return _mf_execute(self, _mf_native().mf_current(sys.modules[__name__], self))

    def _adopt(self, text, mine, age=None):
        """Take the run's decision (text: the manifest's, None: no data this run) unless one is taken already; mine:
        this process decided it, from a pin age s old (None: fetched now or no pin): it fetches the pin again once
        it is older than ttl."""
        return _mf_native().mf_adopt(sys.modules[__name__], self, text, mine, age)

    def _decide(self, network):
        """The run's manifest taken (and decided, when no process has): the session's, the pin's, else (network) a
        fetched one. network false: nothing taken when neither the session nor the disk has one."""
        return _mf_execute(self, _mf_native().mf_decide(sys.modules[__name__], self, network))

    def _take(self, got):
        """Take a manifest read without the network (None: not available): the one in use."""
        return _mf_native().mf_take(sys.modules[__name__], self, got)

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
        return _mf_execute(self, _mf_native().mf_build(sys.modules[__name__], self))

    def _changed(self):
        """The build in use was taken (called under self.lock): drop what was decoded before it."""
        return _mf_native().mf_changed(sys.modules[__name__], self)

    def _maybe_refresh(self):
        """This process decided the run's manifest from a pin older than ttl: fetch it again in the background, one
        fetch at a time, after the backoff when one failed. The answer is pinned for the next start; this run keeps
        its manifest."""
        return _mf_native().mf_maybe_refresh(sys.modules[__name__], self)

    def _refresh(self):
        """Fetch the manifest and pin it for the next start (this thread holds self.fetching). A failure is
        stale-if-error: it faults no build (netfetch.stale_ok), is logged once, and is asked again after
        self.backoff."""
        return _mf_refresh_io(self)
