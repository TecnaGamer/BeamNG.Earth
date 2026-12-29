"""Mapterhorn's elevation tiles of zoom 13 and deeper from its regional PMTiles archives, by HTTP range reads, instead
of its tile endpoint (the user, 2026-11-15: the maintainer asked apps to use the archives; players' servers asked
tiles.mapterhorn.com ~60 M times a day).

Mapterhorn's file list (download_urls.json, dem.Dem._coverage) names one archive per zoom-6 tile with lidar under it
("6-<x>-<y>.pmtiles", zooms 13 to its max_zoom, its size and MD5). The same files are on Source Cooperative's mirror
(data.source.coop, asked first) and on download.mapterhorn.com; the tile endpoint is only the last fallback (dem.py).
A tile in an archive is the same bytes the endpoint serves (6-18-24, 2026-11-15: two z16 and a z13 tile from the
endpoint's cache equal, byte for byte, to the archive's), and a tile the archive's directories do not hold is the
endpoint's 404.

Thin glue: the network (netfetch, the hosts' shared rate limits), the disk cache and the mirrors are here; the PMTiles
header, directories, lookups and the plan of the range reads are native (earthfast pmtiles.rs: pmt_header,
pmt_find_many, pmt_ranges).

    <dem>/mtarchive/v2/<md5>/head.bin        the archive's first 16 KB (header + root directory)
                         /meta.json       its name and size, each mirror's ETag (its copy checked), mirrors whose
                                          copy differs
                         /leaf/<off>_<len> leaf directories as stored (gzip; ~10 KB, ~4,100 tiles each)

Releases never mix: everything an archive caches sits under the MD5 the file list gives for it (a new release is a new
folder; folders of releases the list no longer names go after a day), and a mirror's copy is read only once it is
proven to be that release: its ETag tied to the list's MD5, by the project's binding (bindings_of: the whole copy
hashed by tools/build_mt_bindings.py, its ETag recorded) or, for a copy stored in one part, by the ETag being the MD5
itself. Every read of it, the first one too, carries If-Match with that ETag, so no byte of another version is ever
read (a 412: not used for this release again); its size must be the list's and its first 16 KB the cached head's. Size,
head and ETag alone prove nothing (Codex review 2026-11-15: two copies with the same head and directories and other
tile bytes of the same lengths). No proven copy: the archive is not used, the endpoint as before. A mirror that fails
is skipped for DEMOTE_S.

Tiles and remembered misses go under dem/mapterhorn/<release>/<z>/<x>/ after the file list matches the pin.
Tiles next to each other in an archive (its tiles are stored in Hilbert order:
neighbours on the ground are mostly neighbours in the file) are one range read (MAX_RUN at most).
"""
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import fast
import jobtrace
import netfetch
import xproc

log = logging.getLogger("earthd.dem")

NATIVE = 305
MIRRORS = ("https://data.source.coop/mapterhorn/mapterhorn/{name}", "https://download.mapterhorn.com/{name}")
HOSTS = tuple(netfetch.host_of(m) for m in MIRRORS)
ON = os.environ.get("BNGE_DEM_ARCHIVES", "1") != "0"
MIN_ZOOM = 13                   # the regional archives' first zoom (the planet's z0-12: the tile host's packs)
COVERAGE_ZOOM = 6
HEAD_BYTES = 16384
NAMESPACE = "v2"                # <dem>/mtarchive/<NAMESPACE>/<md5>: copies proven the listed release (bound); the
                                # unreleased builds' folders before it (<dem>/mtarchive/<md5>) are never read
MERGE_GAP = 0                   # bytes between two tiles still read in one range (0: only back-to-back tiles)
MAX_RUN = 4 * 1024 * 1024       # bytes one range read takes at most (a single larger tile: a read of its own)
MAX_DEPTH = 4                   # directory levels (PMTiles: root + leaves)
DEMOTE_S = 300.0                # s a failing mirror is skipped
LEAF_MEM = 256                  # leaf directories kept in memory per process (~10 KB each)
LOCK_WAIT_S = 30.0              # another process reading the same head / leaf: waited for this long
PRUNE_AGE_S = 86400.0           # an older release's folder untouched this long goes (main process)
READ_THREADS = 4
# The project's binding of the mirrors' copies to Mapterhorn's releases (tools/build_mt_bindings.py hashes each copy
# whole: its MD5 the file list's, its ETag recorded): a copy is used only through it, If-Match its bound ETag
# (BNGE_MT_BINDINGS: a URL or a file; default <CDN>/dem/mapterhorn/archives.json). Read again after BIND_MAX_AGE_S; a
# failed read asked again after BIND_RETRY_S.
BINDINGS_URL = os.environ.get("BNGE_MT_BINDINGS") or None
BIND_MAX_AGE_S = 86400.0
BIND_RETRY_S = 600.0
# The start's choice of an endpoint session by its place (tq205b, dem.start_endpoint_session): the archives under the
# start point and this far around it must be readable (readable), else the whole start reads the tile endpoint.
# The reach of a start's own loading (the block, the road tiles, the route ahead: earthd ROUTE_AHEAD_MAX_M 20 km), not
# the next archives over: a zoom-6 tile is hundreds of km, and a bound start beside an unbound archive stays pinned.
START_REACH_M = 25000.0
# The run's snapshot of the metadata the start's choice read (Codex r205h P1-1): earthd's start writes the exact bytes
# of the binding and of the file list it decided on (write_snapshot: its own files under <root>/start/) and puts
# their paths in these variables before any worker starts; every process of the run (they inherit them) then reads
# those files (run_snapshot) and never refreshes either for the rest of the run, so no worker can find newer metadata
# than the choice used. A file the start did not read (no start place: the list) has no variable and is refreshed as
# before. Where, not what: the same bytes the files on disk hold, keyed as those are (in no key).
START_BINDINGS_ENV = "BNGE_MT_START_BINDINGS"
START_LIST_ENV = "BNGE_MT_START_LIST"
# A start/ snapshot untouched this long is removed (write_snapshot, at any start sharing the cache). A live run's are
# never that old: its main process touches them every SNAPSHOT_TOUCH_S and writes one again if it is gone
# (keep_snapshots; Codex r205i P1-1: a second launch must not prune a running one's), and the cache never evicts nor
# clears them (cache.RUN_KEEP)
SNAPSHOT_KEEP_S = 30 * 86400.0
SNAPSHOT_TOUCH_S = 600.0
# Byte caps of the two metadata documents (Codex r205k P2-1): a larger answer, local file or cached copy is refused
# before it is buffered, parsed, saved or copied into a run snapshot: a failed read (stale-if-error: the older copy
# kept), never a withdrawal, never written. The binding: 3,429 bytes for 18 archives (~190 each), so 1 MiB holds
# thousands, far past the file list's 458 archives. The file list: 0.0.13's download_urls.json is 161,912 bytes
# (458 archives); 4 MiB is ~26x that, room for a future release's longer list while still bounded (Codex r205l
# P2-1: a list past it disables the regional archives for that whole release, so a release whose list is larger is
# never activated: docs/HOSTING.md, tools/mirror_mt_release.py refuses to stage it).
BINDINGS_MAX_BYTES = 1 << 20
LIST_MAX_BYTES = 4 << 20
_NAME = re.compile(r"^6-([0-9]+)-([0-9]+)\.pmtiles\Z")     # (\Z, not $: no trailing line break; ASCII digits)
TILE_DIGITS_MAX = 8             # a zoom-6 tile coordinate's digits at most (z6_coord)
DEPTH_MAX = 30                  # a listed max_zoom past this (or under 0) is no zoom (dem.check_coverage_items)


def z6_coord(v):
    """Is v (a str) a zoom-6 tile coordinate the client takes: ASCII digits, 1 to TILE_DIGITS_MAX of them, under
    2 ** COVERAGE_ZOOM. The one rule of the file list's check (dem.check_coverage_items: a list naming another is
    refused whole) and of the archive names bindings_of and archives_of take (Codex r205o P2-1: a binding naming
    6-64-0, which no list the client accepts can hold, was a valid entry). Pure."""
    return (isinstance(v, str) and 0 < len(v) <= TILE_DIGITS_MAX and v.isascii() and v.isdigit()
            and int(v) < (1 << COVERAGE_ZOOM))


def z6_tile(name):
    """(x, y) of a regional archive's name "6-<x>-<y>.pmtiles" (_NAME) whose coordinates are z6_coord, else None.
    Pure."""
    m = _NAME.match(name) if isinstance(name, str) else None
    if m is None or not (z6_coord(m.group(1)) and z6_coord(m.group(2))):
        return None
    return int(m.group(1)), int(m.group(2))
_MD5 = re.compile(r"^[0-9a-f]{32}\Z")
# An ETag a copy can be bound by (Codex r205l P2-2, r205m P2-1): exactly one strong entity-tag, RFC 9110's
# DQUOTE *etagc DQUOTE (etagc: %x21 / %x23-7E, visible ASCII but the double quote; obs-text left out), 128 characters
# at most: no line break, no control character, no space, nothing the HTTP client refuses. Not a weak tag (W/"x":
# If-Match compares strongly, so it never matches, every read a 412), not a bare token, not "*" (it passes any copy's
# If-Match, then the answer's ETag never equals it), not a list ("a", "b"). A binding entry none of whose mirrors has
# one is left out (all of them: NoValidEntry, the older copy kept)
_ETAG = re.compile(r'^"[!#-~]{0,126}"\Z')


def strong_etag(t):
    """Is t one strong ETag a copy can be bound by (_ETAG)? Pure."""
    return isinstance(t, str) and _ETAG.match(t) is not None


def _count(v):
    """v, a JSON integer greater than 0 (a size); ValueError for anything else: a bool, a float (1e999, 7.5), a
    string, 0 or less (Codex r205l P2-2: no OverflowError out of int(), no truncated float)."""
    if type(v) is not int or v <= 0:
        raise ValueError(f"not a positive integer: {v!r}")
    return v


def _loads(body):
    """json.loads, raising ValueError for any document it cannot read (a nesting too deep: RecursionError)."""
    try:
        return json.loads(body)
    except RecursionError:
        raise ValueError("JSON nested too deeply") from None


class TooBig(OSError):
    """A local metadata file past its cap (BINDINGS_MAX_BYTES, LIST_MAX_BYTES): a failed read, not a document."""


class NoValidEntry(ValueError):
    """A binding whose nonempty "archives" leaves no valid entry (bindings_of; Codex r205k P2-2): a bad document, kept
    out as a failed refresh (the older copy kept), never the withdrawal an empty "archives" is."""


def bindings_of(body):
    """{archive name: {"md5", "size", "mirrors": {host: ETag}}} of a binding file (tools/build_mt_bindings.py's JSON:
    {"format": 1, "archives": {name: {"md5", "size", "mirrors": {host: ETag}}}}); malformed entries left out, only the
    hosts of MIRRORS. Raises ValueError for a file that is not one, NoValidEntry (a ValueError) for a nonempty
    "archives" none of whose entries is valid ({} only for an empty one: the withdrawal). Pure."""
    doc = _loads(body)
    if not isinstance(doc, dict) or doc.get("format") != 1 or not isinstance(doc.get("archives"), dict):
        raise ValueError("not a binding file (format 1)")
    out = {}
    for name, e in doc["archives"].items():
        try:
            md5, size, mirrors = e["md5"].lower(), _count(e["size"]), e["mirrors"]
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if z6_tile(str(name)) is None or not _MD5.match(md5) or not isinstance(mirrors, dict):
            continue
        m = {h: t for h, t in mirrors.items() if h in HOSTS and strong_etag(t)}
        if m:
            out[str(name)] = {"md5": md5, "size": size, "mirrors": m}
    if doc["archives"] and not out:
        raise NoValidEntry(f"none of the binding's {len(doc['archives'])} archives is a valid entry")
    return out


class Unavailable(IOError):
    """No mirror can serve the archive now (the caller asks the tile endpoint)."""


class Mismatch(IOError):
    """A mirror's copy of an archive is not the release the file list names."""


def archives_of(doc):
    """{(x, y) of a zoom-6 tile: {"name", "md5", "size", "max_zoom"}} of the regional archives in Mapterhorn's
    download_urls.json (malformed entries left out). Pure."""
    out = {}
    for it in doc.get("items", ()) if isinstance(doc, dict) else ():
        try:
            name = str(it["name"])
            xy = z6_tile(name)
            md5 = it["md5sum"].lower()
            size, minz, maxz = _count(it["size"]), it.get("min_zoom", MIN_ZOOM), it["max_zoom"]
            if type(minz) is not int or type(maxz) is not int:
                raise ValueError("zoom not an integer")
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if xy is None or not _MD5.match(md5) or minz != MIN_ZOOM or not MIN_ZOOM <= maxz <= DEPTH_MAX:
            continue
        out[xy] = {"name": name, "md5": md5, "size": size, "max_zoom": maxz}
    return out


def _write(path, data):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        return True
    except OSError as e:
        log.debug("mtarchive: %s: %s", path, e)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def _bindings_body(fetcher):
    url = BINDINGS_URL
    if url is None:
        import imagery as imagerymod
        url = f"{imagerymod.CDN_BASE}/dem/mapterhorn/archives.json"
    if not url.startswith(("https://", "http://")):
        return _read_capped(url, BINDINGS_MAX_BYTES)
    with netfetch.html_missing():    # (the CDN's page for a file it does not have: no host failure, as a 404)
        return fetcher.get(url, kind="demand", max_bytes=BINDINGS_MAX_BYTES).body


def endpoint_session(dem_dir, fetcher, offline=False):
    """Is this start an endpoint session (revisit.ENDPOINT_ENV, tq187) whatever its place: the project's binding of
    the archives absent or empty (start_read_bindings' {}), or the archives switched off? An empty binding binds no
    archive anywhere, so it is an endpoint session on every launch, whatever copy was on disk before (Codex r205h
    P1-2: a stale binding on disk then a fresh {} had stayed pinned by the place's check, the next launch then chose
    endpoint by this one). Offline, or no binding to be had now (a host down, none on disk): no, a pinned session as
    before, so a blip at the start never moves a whole session's keys. Dem.Dem's archives folder is
    <dem_dir>/mtarchive/<NAMESPACE>."""
    if offline:
        return False
    if not ON:
        return True
    return start_read_bindings(dem_dir, fetcher)[0] == {}


def _read_capped(path, cap):
    """The bytes of the file at path, reading no more than one byte past cap; TooBig (an OSError) past it."""
    with open(path, "rb") as f:
        data = f.read(cap + 1)
    if len(data) > cap:
        raise TooBig(f"{path}: larger than {cap} bytes")
    return data


def _read(path, cap=None):
    """The bytes of the file at path, or None (unreadable, or past cap bytes: _read_capped)."""
    try:
        if cap is not None:
            return _read_capped(path, cap)
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def bound_of(it, bindings):
    """({mirror index: the ETag its copy of the file list's archive it must answer with}, tied by the binding?): the
    project's binding's ETags when it has this release of the archive (its MD5 and size the list's); without one, an
    ETag that is the listed MD5 itself (a file stored in one part: S3's and R2's ETag is then its MD5), asked for with
    If-Match, so another copy answers 412 and is never read. Pure."""
    b = (bindings or {}).get(it["name"])
    if b is not None and b["md5"] == it["md5"] and b["size"] == it["size"]:
        return {i: b["mirrors"][h] for i, h in enumerate(HOSTS) if b["mirrors"].get(h)}, True
    return {i: f'"{it["md5"]}"' for i in range(len(HOSTS))}, False


class _Root:
    """An Archives' folder alone (Region's disk records, no network)."""

    def __init__(self, dem_dir):
        self.root = os.path.join(dem_dir, "mtarchive", NAMESPACE)


def readable(dem_dir, it, bindings):
    """Can the file list's archive it be read from a mirror, as far as the disk tells (no network; the start's choice
    of its session, tq205b)? Tied by the binding: yes, unless every bound copy was found not to be the release
    (Region.dead: a 412 an earlier run met, kept in its meta.json). Not tied: only when an earlier run proved a copy
    stored in one part (its ETag the list's MD5, Region._checked's record); otherwise no: such a copy is multipart on
    the mirrors, every read of it a 412 and the tile endpoint's stand-in."""
    bound, tied = bound_of(it, bindings)
    if not bound:
        return False
    try:
        # (one read of meta.json: its "bad" marks and its "etag" proofs from the same snapshot, Codex tq205b r1)
        m = _meta_file(os.path.join(_Root(dem_dir).root, it["md5"]), it["name"], it["size"])
        bad = set(m["bad"])
        if tied:
            return not all(f"{i}:{t}" in bad for i, t in bound.items())     # (Region.dead)
        etags = m.get("etag") or {}
        return any(etags.get(str(i)) == t and f"{i}:{t}" not in bad for i, t in bound.items())
    except (KeyError, TypeError, AttributeError, ValueError):   # (a meta.json of another shape: nothing proven)
        return tied


def unreadable(dem_dir, items, bindings, tiles):
    """The names (sorted) of the file list's archives (items: archives_of) under the zoom-6 tiles `tiles` that
    readable() says cannot be read; a tile no archive lists is nobody's (its deeper zooms are not Mapterhorn's)."""
    return sorted(it["name"] for it in (items.get(t) for t in set(tiles)) if it is not None
                  and not readable(dem_dir, it, bindings))


def _read_aged(path, cap):
    """(bytes, age in s) of a file from one open file (its bytes and its fstat together: a replacement between a read
    and a stat never pairs old bytes with a fresh mtime, Codex r205h P1-1), or (None, None), also for a file past cap
    bytes (no more than one byte past it read: as no copy, Codex r205k P2-1)."""
    try:
        with open(path, "rb") as f:
            mtime = os.fstat(f.fileno()).st_mtime
            data = f.read(cap + 1)
    except OSError:
        return None, None
    if len(data) > cap:
        log.warning("mtarchive: %s is larger than %d bytes: not read", path, cap)
        return None, None
    return data, time.time() - mtime


_snap_warned = set()


def run_snapshot(env):
    """The bytes of this run's snapshot that variable env names (START_BINDINGS_ENV, START_LIST_ENV), or None: none
    this run, or its file gone or past its cap (logged once: the reader then reads as it did before the snapshot)."""
    # (each read by its literal name: test_plan_neutral's guard allows no environment read by a computed name)
    if env == START_BINDINGS_ENV:
        path, cap = os.environ.get("BNGE_MT_START_BINDINGS"), BINDINGS_MAX_BYTES
    else:
        path, cap = os.environ.get("BNGE_MT_START_LIST"), LIST_MAX_BYTES
    if not path:
        return None
    data = _read(path, cap)
    if data is None and env not in _snap_warned:
        # (the cache never evicts it, cache.RUN_KEEP, and the main process writes it again within SNAPSHOT_TOUCH_S:
        # only a hand deleting it meanwhile, or the disk refusing the read)
        _snap_warned.add(env)
        log.warning("mtarchive: the run's metadata snapshot %s (%s) is gone or unreadable: read as before", env, path)
    return data


def launch_token():
    """A token of this launch for its snapshots' names (write_snapshot): the process, the clock and 8 random bytes."""
    return f"{os.getpid()}-{time.time_ns()}-{os.urandom(8).hex()}"


def write_snapshot(dem_dir, kind, data, token):
    """The path of a run snapshot holding the bytes data (<root>/start/<kind>-<token>.json: token, launch_token, is the
    launch's own, so no launch ever adopts another's file, whatever its bytes; Codex r205j P1), or None when it cannot
    be written (the run then has none: its workers read as before and the start's choice is the one it makes without
    data, a pinned session). Other snapshots untouched for SNAPSHOT_KEEP_S go: no live launch's is ever that old (its
    keeper touches them, keep_snapshots), and the age is the one of the stat made just before the unlink."""
    if len(data) > (BINDINGS_MAX_BYTES if kind == "binding" else LIST_MAX_BYTES):     # (never: the reads are capped)
        return None
    folder = os.path.join(dem_dir, "mtarchive", NAMESPACE, "start")
    path = os.path.join(folder, f"{kind}-{token}.json")
    if not _write(path, data) or _read(path, len(data)) != data:
        return None
    try:
        names = os.listdir(folder)
    except OSError:
        names = ()
    with _KEPT_LOCK:
        mine = set(_KEPT)
    for n in names:
        p = os.path.join(folder, n)
        if p == path or p in mine:
            continue
        try:
            if time.time() - os.stat(p).st_mtime >= SNAPSHOT_KEEP_S:
                os.remove(p)
        except OSError:
            continue
    return path


_KEPT = {}                      # this run's snapshots (keep_snapshots): {path: bytes}
_KEPT_LOCK = threading.Lock()
_keeper = []                    # [(thread, stop event)] while the keeper runs
_kept_warned = set()


def keep_snapshots(snaps, thread=True):
    """earthd's main process, the run's snapshots published ({path: bytes}, replacing any earlier run's in this
    process): kept alive for the whole run by a daemon thread (keep_snapshots_once every SNAPSHOT_TOUCH_S; thread
    False, tests: registered only, the test calls keep_snapshots_once itself)."""
    with _KEPT_LOCK:
        _KEPT.clear()
        _KEPT.update(snaps)
        if not snaps or _keeper or not thread:
            return
        stop = threading.Event()
        t = threading.Thread(target=_keep_loop, args=(stop,), name="mtarchive-snapshots", daemon=True)
        try:
            t.start()
        except RuntimeError as e:   # (no thread to be had: the next call tries again)
            log.warning("mtarchive: the run's metadata snapshots not kept alive (%s)", e)
            return
        _keeper.append((t, stop))


def stop_keeper():
    """Stop the keeper thread and forget the run's snapshots (tests; a server that returns in-process)."""
    with _KEPT_LOCK:
        _KEPT.clear()
        keeper = list(_keeper)
        _keeper.clear()
    for t, stop in keeper:
        stop.set()
        t.join()


def _keep_loop(stop):
    while not stop.wait(SNAPSHOT_TOUCH_S):
        try:
            keep_snapshots_once()
        except Exception as e:      # (never ends the thread)
            log.warning("mtarchive: snapshot keeper: %s", e)


def keep_snapshots_once():
    """Touch each of this run's snapshots (so no start's prune, SNAPSHOT_KEEP_S, removes it while the run lives) and
    write one that is gone or not its bytes again from the bytes the start read (logged once per file; a write that
    fails is tried again at once, then logged and left to the next pass). -> the paths written again."""
    with _KEPT_LOCK:
        snaps = dict(_KEPT)
    again = []
    for path, data in snaps.items():
        try:
            os.utime(path)
            ok = _read(path, len(data)) == data     # (after the touch: a file gone between the two is written below)
        except OSError:
            ok = False
        if ok:
            continue
        if path not in _kept_warned:
            _kept_warned.add(path)
            log.warning("mtarchive: the run's metadata snapshot %s was gone: written again", path)
        if _write(path, data) or _write(path, data):
            again.append(path)
        else:
            log.warning("mtarchive: the run's metadata snapshot %s could not be written again: tried at the next "
                        "pass", path)
    return again


def start_read_bindings(dem_dir, fetcher, offline=False):
    """(doc, data, kept) of the project's binding for the start's choice: doc bindings_of's dict ({} binds nothing:
    absent or empty) or None (none to be had now), data its exact bytes (None when absent), kept: an older copy kept
    because its refresh failed. The copy on disk (bytes and age from one open file) while younger than BIND_MAX_AGE_S,
    as Archives.bindings keeps it; otherwise read again and written there, the fresh answer winning, {} included. A
    404, the production CDN's HTML page for a missing file (netfetch.html_missing) or a file that is no binding:
    absent, {} (tq187), unless an older copy is on disk, which is kept as Archives.bindings keeps one on any failed
    refresh; a failure that may pass: the older copy, else None. Offline (the unbound-place warning's question): the
    run's snapshot (run_snapshot), else the copy on disk at any age; no network."""
    if offline:
        snap = run_snapshot(START_BINDINGS_ENV)
        if snap is not None:
            try:
                return bindings_of(snap), snap, False
            except ValueError:
                pass
    path = os.path.join(dem_dir, "mtarchive", NAMESPACE, "bindings.json")
    disk, age = _read_aged(path, BINDINGS_MAX_BYTES)
    old = None
    if disk is not None:
        try:
            old = bindings_of(disk)
        except ValueError:
            old = None
    if old is not None and (offline or 0.0 <= age < BIND_MAX_AGE_S):
        return old, disk, False
    if offline:
        return None, None, False
    try:
        with netfetch.stale_ok(old is not None):
            body = _bindings_body(fetcher)
        doc = bindings_of(body)
    except NoValidEntry as e:
        # (a nonempty binding none of whose entries holds: unsupported mirrors, bad MD5s; Codex r205k P2-2. A bad
        # document, not the withdrawal an empty one is: a failed refresh, the older copy kept, never written)
        log.warning("mtarchive: the archives' binding read at the start is unusable (%s)%s", e,
                    ": the older copy kept" if old is not None else "")
        return (old, disk, True) if old is not None else (None, None, False)
    except (netfetch.NotFound, netfetch.HtmlPage, ValueError) as e:
        # (the production CDN answers a file it does not have with HTTP 200 and an HTML page, which the CDN host's
        # binary policy raises before any parse: no binding there, as a 404; tq187 review. A captive portal's page
        # reads the same: that start is an endpoint session too, its keys apart, nothing pinned mixed in)
        if old is None:
            return {}, None, False
        log.info("mtarchive: the archives' binding not read again at the start (%s: %s): the older copy kept",
                 type(e).__name__, e)
        return old, disk, True
    except (netfetch.FetchError, OSError, netfetch.RequestCancelled) as e:
        # (the start's deadline past: one more failure, the older copy kept; without one unknown, the start's own
        # handler, dem.start_endpoint_session: Codex r205i P1-2)
        if old is None and isinstance(e, netfetch.RequestCancelled):
            raise
        log.info("mtarchive: the archives' binding not read at the start (%s: %s)%s", type(e).__name__, e,
                 ": the older copy kept" if old is not None else "")
        return (old, disk, True) if old is not None else (None, None, False)
    _write(path, body)
    return doc, body, False


def start_bindings(dem_dir, fetcher, offline=False):
    """start_read_bindings' doc alone."""
    return start_read_bindings(dem_dir, fetcher, offline)[0]


def _meta_file(folder, name, size):
    """A Region's meta.json in folder (one read): its record of the mirrors' copies, or an empty one for another size or
    another shape ("bad" not a list of strings, "etag" not a dict of strings: Codex r205g #4, a record of the right
    size missing "bad" passed readable() and then raised KeyError in Region.__init__; one rule for both now)."""
    try:
        with open(os.path.join(folder, "meta.json"), "rb") as f:
            m = _loads(f.read())    # (a nesting too deep a ValueError too: no RecursionError past readable's handler)
        if (isinstance(m, dict) and m.get("size") == size
                and isinstance(m.get("bad"), list) and all(isinstance(b, str) for b in m["bad"])
                and isinstance(m.get("etag"), dict)
                and all(isinstance(k, str) and isinstance(v, str) for k, v in m["etag"].items())):
            return m
    except (OSError, ValueError):
        pass
    return {"name": name, "size": size, "etag": {}, "bad": []}


class Region:
    """One regional archive (one release: its MD5)."""

    def __init__(self, arcs, name, md5, size, bound):
        self.a, self.name, self.md5, self.size = arcs, name, md5, size
        self.bound = bound              # {mirror index: the ETag the project's binding ties to this release}
        self.dir = os.path.join(arcs.root, md5)
        self._bad = set(self._meta()["bad"])    # "<mirror>:<ETag>" copies found not to be it
        self._lock = threading.Lock()
        self._head = None               # (header dict, root directory bytes)
        self._leaves = OrderedDict()

    # --- the mirrors' copies -------------------------------------------------------------------------------------
    def _meta(self):
        return _meta_file(self.dir, self.name, self.size)

    def dead(self):
        """Has every bound copy been found not to be this release (or failed its If-Match)?"""
        return all(f"{i}:{t}" in self._bad for i, t in self.bound.items())

    def _meta_update(self, fn):
        with self._lock:
            m = self._meta()
            fn(m)
            self._bad.update(m["bad"])
            _write(os.path.join(self.dir, "meta.json"), json.dumps(m, sort_keys=True).encode())
            return m

    def _range(self, i, start, end, kind, etag=None):
        """Bytes [start, end) of mirror i's copy (the file's end may come sooner); (body, its ETag). Raises
        Mismatch (another size, another ETag, a 412), netfetch.FetchError."""
        url = MIRRORS[i].format(name=self.name)
        hd = {"Range": f"bytes={start}-{end - 1}"}
        if etag:
            hd["If-Match"] = etag
        try:
            res = self.a.fetcher.get(url, kind=kind, headers=hd)
        except netfetch.FetchFailed as e:
            if getattr(e, "status", None) == 412:
                raise Mismatch(f"{url}: changed (If-Match {etag})") from None
            raise
        total = None
        cr = res.headers.get("content-range") or ""
        if res.status == 206 and "/" in cr:
            try:
                total = int(cr.rsplit("/", 1)[1])
            except ValueError:
                total = None
        if total is not None and total != self.size:
            raise Mismatch(f"{url}: {total} bytes, the file list's release has {self.size}")
        want = min(end, self.size) - start
        if res.status != 206 or total is None or len(res.body) != want:
            raise netfetch.BadResponse(f"{url}: HTTP {res.status}, {len(res.body)} bytes for {start}-{end - 1}", url,
                                       netfetch.host_of(url), status=res.status)
        tag = (res.headers.get("etag") or "").strip()
        if etag and tag != etag:
            raise Mismatch(f"{url}: ETag {tag or 'none'}, bound as {etag}")
        return res.body, tag

    def _checked(self, i, kind):
        """Mirror i's ETag when its copy is the release the file list names: the project's binding (bindings_of,
        tools/build_mt_bindings.py: the whole file hashed to the list's MD5) ties that ETag to it, and the copy answers
        with it (its first read already If-Match: no byte of another version is read), its first HEAD_BYTES the cached
        head's (the head written from it when there is none). None: not bound, or it differs (marked)."""
        tag = self.bound.get(i)
        if not tag:
            return None
        mark = f"{i}:{tag}"
        m = self._meta()
        if mark in m["bad"]:
            return None
        if m["etag"].get(str(i)) == tag:
            return tag
        try:
            head, _ = self._range(i, 0, HEAD_BYTES, kind, tag)
            have = _read(os.path.join(self.dir, "head.bin"))
            if have is not None and have != head:
                raise Mismatch(f"{MIRRORS[i].format(name=self.name)}: another head than the cached one")
        except Mismatch as e:
            log.info("mtarchive: %s: not used for %s (%s)", HOSTS[i], self.name, e)
            self._meta_update(lambda mm: mm["bad"].append(mark) if mark not in mm["bad"] else None)
            return None
        if have is None:
            _write(os.path.join(self.dir, "head.bin"), head)
        self._meta_update(lambda mm: mm["etag"].__setitem__(str(i), tag))
        return tag

    def get(self, start, end, kind):
        """Bytes [start, end) of the archive from the first mirror that can give them (checked, If-Match). Raises
        Unavailable (none can), netfetch.Deferred (a prefetch refused)."""
        err = None
        for i in self.a.order():
            try:
                tag = self._checked(i, kind)
                if tag is None:
                    continue
                return self._range(i, start, end, kind, tag)[0]
            except netfetch.Deferred:
                raise
            except Mismatch as e:
                log.info("mtarchive: %s: not used for %s any more (%s)", HOSTS[i], self.name, e)
                mark = f"{i}:{self.bound.get(i)}"
                self._meta_update(lambda mm: (mm["bad"].append(mark) if mark not in mm["bad"] else None,
                                              mm["etag"].pop(str(i), None)))
                err = e
            except netfetch.FetchError as e:
                self.a.demote(i)
                err = e
        raise Unavailable(f"{self.name}: no mirror ({type(err).__name__ if err else 'none left'}: {err})")

    # --- directories ---------------------------------------------------------------------------------------------
    def head(self, kind):
        """(header, root directory bytes), from disk or read (one process reads it: xproc)."""
        with self._lock:
            if self._head is not None:
                return self._head
        path = os.path.join(self.dir, "head.bin")
        b = _read(path)
        if b is None:
            b, mine = xproc.once(path + ".lock", lambda: _read(path), LOCK_WAIT_S, kind=_kind(kind), patient=True)
            if b is None:
                try:
                    for i in self.a.order():    # (the first mirror's check reads and writes it)
                        try:
                            if self._checked(i, kind) is not None:
                                break
                        except netfetch.Deferred:
                            raise
                        except netfetch.FetchError:
                            self.a.demote(i)
                    b = _read(path)
                    if b is None:
                        b = self.get(0, min(HEAD_BYTES, self.size), kind)
                        _write(path, b)
                finally:
                    if mine:
                        xproc.release(path + ".lock")
        try:
            h = fast._ef.pmt_header(b)
        except ValueError as e:
            _remove(path)
            raise Unavailable(f"{self.name}: {e}") from None
        if h["internal_compression"] not in (1, 2) or h["tile_compression"] != 1 or h["tile_type"] != 4:
            raise Unavailable(f"{self.name}: unsupported archive (compression {h['internal_compression']}/"
                              f"{h['tile_compression']}, type {h['tile_type']})")
        ro, rl = h["root_offset"], h["root_length"]
        root = b[ro:ro + rl] if ro + rl <= len(b) else self.get(ro, ro + rl, kind)
        with self._lock:
            self._head = (h, root)
        return self._head

    def leaf(self, off, ln, kind):
        k = (off, ln)
        with self._lock:
            b = self._leaves.get(k)
            if b is not None:
                self._leaves.move_to_end(k)
                return b
        path = os.path.join(self.dir, "leaf", f"{off}_{ln}")

        def ready():
            got = _read(path)
            return got if got is not None and len(got) == ln else None
        b, mine = xproc.once(path + ".lock", ready, LOCK_WAIT_S, kind=_kind(kind), patient=True)
        if b is None:
            try:
                b = ready()
                if b is None:
                    h = self.head(kind)[0]
                    b = self.get(h["leaf_offset"] + off, h["leaf_offset"] + off + ln, kind)
                    _write(path, b)
            finally:
                if mine:
                    xproc.release(path + ".lock")
        with self._lock:
            self._leaves[k] = b
            while len(self._leaves) > LEAF_MEM:
                self._leaves.popitem(last=False)
        return b

    def locate(self, keys, kind):
        """{(z, x, y): (absolute offset, length) of its bytes, or None: the archive has no such tile}."""
        h, root = self.head(kind)
        ids = {k: fast._ef.pmt_tile_id(*k) for k in keys}
        out = {}
        todo = [(None, sorted(set(ids.values())))]
        where = {}
        for _ in range(MAX_DEPTH):
            nxt = {}
            for dk, tids in todo:
                d = root if dk is None else self.leaf(dk[0], dk[1], kind)
                for t, e in zip(tids, fast._ef.pmt_find_many(d, tids)):
                    if e is None or e[1] == 0:
                        where[t] = None
                    elif e[2]:
                        nxt.setdefault((e[0], e[1]), []).append(t)
                    else:
                        where[t] = (h["data_offset"] + e[0], e[1])
            todo = sorted(nxt.items())
            if not todo:
                break
        else:
            raise Unavailable(f"{self.name}: directories deeper than {MAX_DEPTH} levels")
        for k, t in ids.items():
            out[k] = where.get(t)
        return out


def _kind(kind):
    return kind if kind in xproc.KIND_RANK else "demand"


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


class Archives:
    """The regional archives of the file list items() gives ({(x6, y6): archives_of's entry}, or None: not known)."""

    def __init__(self, dem_dir, fetcher, items):
        fast.require(NATIVE, "Mapterhorn's regional archives (pmt_find_many, pmt_ranges)")
        self.root = os.path.join(dem_dir, "mtarchive", NAMESPACE)
        self.fetcher, self._items = fetcher, items
        self._regions = {}
        self._lock = threading.Lock()
        self._demoted = {}
        self._pruned = False
        self._bind = {"at": -1e18, "failed_at": -1e18, "doc": None, "backoff": None}
        self.pool = ThreadPoolExecutor(READ_THREADS, thread_name_prefix="dem-archive")
        self.stats = {"reads": 0, "tiles": 0, "missing": 0}

    def order(self):
        now = time.monotonic()
        return [i for i in range(len(MIRRORS)) if self._demoted.get(i, 0.0) <= now]

    def demote(self, i):
        self._demoted[i] = time.monotonic() + DEMOTE_S

    def region(self, z, x, y):
        """The Region holding Mapterhorn tile (z, x, y), or None (no archive lists it: not this module's)."""
        if z < MIN_ZOOM:
            return None
        items = self._items()
        if not items:
            return None
        d = z - COVERAGE_ZOOM
        it = items.get((x >> d, y >> d))
        if it is None or z > it["max_zoom"]:
            return None
        # (only copies tied to the listed release: the project's binding's ETags; without one, an ETag that is the
        # listed MD5 itself (a file stored in one part: S3's and R2's ETag is then its MD5), asked for with If-Match,
        # so another copy answers 412 and is never read. No copy left: the archive is not this module's)
        bound, _tied = bound_of(it, self.bindings())
        if not bound:
            return None
        with self._lock:
            r = self._regions.get(it["md5"])
            if r is None:
                r = self._regions[it["md5"]] = Region(self, it["name"], it["md5"], it["size"], bound)
            r.bound = bound
            prune = not self._pruned
            self._pruned = True
        if prune:
            self._prune({v["md5"] for v in items.values()})
        if r.dead():
            return None
        return r

    def bindings(self):
        """{archive name: {"md5", "size", "mirrors": {host: ETag}}}: the project's binding of the mirrors' copies to
        Mapterhorn's releases (BINDINGS_URL, bindings_of), from disk (read again after BIND_MAX_AGE_S) or the net; the
        older copy on disk while the net cannot give one (its entries stand only where their MD5 is the list's); {}
        when there is none (the archives are not used: the endpoint as before)."""
        st = self._bind
        now = time.monotonic()
        if st["doc"] is not None and (st.get("frozen") or now - st["at"] < BIND_MAX_AGE_S):
            return st["doc"]
        with self._lock:
            if st["doc"] is not None and (st.get("frozen") or now - st["at"] < BIND_MAX_AGE_S):
                return st["doc"]
            # (the run's snapshot, START_BINDINGS_ENV: the bytes the start's choice read, for the whole run, never
            # read again; Codex r205h P1-1)
            snap = run_snapshot(START_BINDINGS_ENV)
            if snap is not None:
                try:
                    st["doc"], st["at"], st["frozen"] = bindings_of(snap), now, True
                    return st["doc"]
                except ValueError:
                    pass
            path = os.path.join(self.root, "bindings.json")
            disk = _read(path, BINDINGS_MAX_BYTES)
            try:
                age = time.time() - os.path.getmtime(path)
            except OSError:
                age = None
            old = None
            if disk is not None:
                try:
                    old = bindings_of(disk)
                except ValueError:
                    old = None
            if old is not None and age is not None and age < BIND_MAX_AGE_S:
                st["doc"], st["at"] = old, now - age
                return old
            # (an older copy in hand: its refresh failing is no build's, stale-if-error, netfetch.stale_ok; asked again
            # after BIND_RETRY_S, doubling to BIND_MAX_AGE_S / 4. Without one: the endpoint, a fault, as before)
            # Local-only DEM readers never need a refresh timer.
            if st["backoff"] is None:
                st["backoff"] = netfetch.Backoff(BIND_RETRY_S, BIND_MAX_AGE_S / 4)
            backoff = st["backoff"]
            wait = BIND_RETRY_S
            if now - st["failed_at"] >= BIND_RETRY_S and (old is None or backoff.due(now)):
                try:
                    with netfetch.stale_ok(old is not None):
                        body = self._bindings_body()
                    doc = bindings_of(body)
                    _write(path, body)
                    st["doc"], st["at"] = doc, now
                    backoff.ok()
                    return doc
                except (netfetch.FetchError, OSError, ValueError) as e:
                    if old is not None:
                        netfetch.refresh_failed(log, backoff, now, "mtarchive: the archives' binding", e)
                        wait = backoff.until - now
                    else:
                        log.info("mtarchive: no binding of the archives (%s: %s): the tile endpoint meanwhile",
                                 type(e).__name__, e)
                        st["failed_at"] = now
            elif old is not None and backoff.until is not None:
                wait = max(1.0, backoff.until - now)
            st["doc"], st["at"] = (old or {}), now - BIND_MAX_AGE_S + wait
            return st["doc"]

    def _bindings_body(self):
        return _bindings_body(self.fetcher)

    def _group(self, keys):
        by = {}
        for k in dict.fromkeys(keys):
            r = self.region(*k)
            if r is not None:
                by.setdefault(r, []).append(k)
        return by

    def exists(self, keys, kind="demand"):
        """{key: True / False} for the keys an archive can answer from its directories alone (no tile read); the
        others left out (no archive, or none to be read now: Unavailable / errors are not raised, but
        netfetch.Deferred is)."""
        out = {}
        for r, ks in self._group(keys).items():
            try:
                out.update({k: w is not None for k, w in r.locate(ks, kind).items()})
            except netfetch.Deferred:
                raise
            except (Unavailable, netfetch.FetchError, OSError, ValueError) as e:
                log.debug("mtarchive: %s: %s: %s", r.name, type(e).__name__, e)
        return out

    def fetch(self, keys, kind="demand"):
        """{key: tile bytes, or None (not in its archive: the endpoint's 404)} for the keys an archive could give;
        the others left out (the caller asks the endpoint). Tiles next to each other in an archive in one range read.
        Raises netfetch.Deferred (a prefetch refused) only."""
        out = {}
        for r, ks in self._group(keys).items():
            try:
                where = r.locate(ks, kind)
            except netfetch.Deferred:
                raise
            except (Unavailable, netfetch.FetchError, OSError, ValueError) as e:
                log.debug("mtarchive: %s: %s: %s", r.name, type(e).__name__, e)
                continue
            have = [(k, w) for k, w in where.items() if w is not None]
            out.update({k: None for k, w in where.items() if w is None})
            self.stats["missing"] += len(where) - len(have)
            if not have:
                continue
            runs = fast._ef.pmt_ranges([w[0] for _, w in have], [w[1] for _, w in have], MERGE_GAP, MAX_RUN)

            def one(run, r=r):
                a, b, idx = run
                body = r.get(a, b, kind)
                return {have[i][0]: bytes(body[have[i][1][0] - a:have[i][1][0] - a + have[i][1][1]]) for i in idx}
            futs = [self.pool.submit(one, run) for run in runs[1:]]
            results = []
            for run in runs[:1]:
                results.append(self._safe(one, run))
            # (the trace on, tq449: a plan window's thread blocked on a read is an f_mtarchive wait; the same value
            # or exception either way)
            for f in futs:
                results.append(self._safe(jobtrace.fut_result, "f_mtarchive", f) if jobtrace.ON else
                               self._safe(f.result))
            deferred = None
            for got in results:
                if isinstance(got, netfetch.Deferred):
                    deferred = got
                elif isinstance(got, dict):
                    out.update(got)
                    self.stats["tiles"] += len(got)
            self.stats["reads"] += len(runs)
            if deferred is not None and not any(k in out for k, _ in have):
                raise deferred
        return out

    @staticmethod
    def _safe(fn, *a):
        try:
            return fn(*a)
        except netfetch.Deferred as e:
            return e
        except (Unavailable, netfetch.FetchError, OSError, ValueError) as e:
            log.debug("mtarchive: read: %s: %s", type(e).__name__, e)
            return None

    def _prune(self, keep):
        """Folders of releases the file list no longer names, untouched for PRUNE_AGE_S: removed (main process)."""
        import multiprocessing
        if multiprocessing.current_process().name != "MainProcess":
            return
        import shutil
        try:
            names = os.listdir(self.root)
        except OSError:
            return
        now = time.time()
        for n in names:
            p = os.path.join(self.root, n)
            try:
                if n not in keep and _MD5.match(n) and now - os.path.getmtime(p) > PRUNE_AGE_S:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                continue
