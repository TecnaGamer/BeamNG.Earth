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
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import fast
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
# The start's copies of the binding and of the file list are read again when they are within this of the age at which
# the workers' readers (Archives.bindings, dem.Dem._coverage) read theirs again: the start and the workers' first
# reads then use the same file (Codex r205g #1)
START_FRESH_MARGIN_S = 3600.0
_NAME = re.compile(r"^6-(\d+)-(\d+)\.pmtiles$")
_MD5 = re.compile(r"^[0-9a-f]{32}$")


def bindings_of(body):
    """{archive name: {"md5", "size", "mirrors": {host: ETag}}} of a binding file (tools/build_mt_bindings.py's JSON:
    {"format": 1, "archives": {name: {"md5", "size", "mirrors": {host: ETag}}}}); malformed entries left out, only the
    hosts of MIRRORS. Raises ValueError for a file that is not one. Pure."""
    doc = json.loads(body)
    if not isinstance(doc, dict) or doc.get("format") != 1 or not isinstance(doc.get("archives"), dict):
        raise ValueError("not a binding file (format 1)")
    out = {}
    for name, e in doc["archives"].items():
        try:
            md5, size, mirrors = str(e["md5"]).lower(), int(e["size"]), e["mirrors"]
        except (KeyError, TypeError, ValueError):
            continue
        if not _NAME.match(str(name)) or not _MD5.match(md5) or size <= 0 or not isinstance(mirrors, dict):
            continue
        m = {h: str(t) for h, t in mirrors.items() if h in HOSTS and isinstance(t, str) and 0 < len(t) <= 128}
        if m:
            out[str(name)] = {"md5": md5, "size": size, "mirrors": m}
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
            m = _NAME.match(name)
            md5 = str(it["md5sum"]).lower()
            size, minz, maxz = int(it["size"]), int(it.get("min_zoom", MIN_ZOOM)), int(it["max_zoom"])
        except (KeyError, TypeError, ValueError):
            continue
        if m is None or not _MD5.match(md5) or size <= 0 or minz != MIN_ZOOM or maxz < MIN_ZOOM:
            continue
        out[(int(m.group(1)), int(m.group(2)))] = {"name": name, "md5": md5, "size": size, "max_zoom": maxz}
    return out


def _write(path, data):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except OSError as e:
        log.debug("mtarchive: %s: %s", path, e)
        try:
            os.remove(tmp)
        except OSError:
            pass


def _bindings_body(fetcher):
    url = BINDINGS_URL
    if url is None:
        import imagery as imagerymod
        url = f"{imagerymod.CDN_BASE}/dem/mapterhorn/archives.json"
    if not url.startswith(("https://", "http://")):
        with open(url, "rb") as f:
            return f.read()
    with netfetch.html_missing():    # (the CDN's page for a file it does not have: no host failure, as a 404)
        return fetcher.get(url, kind="demand").body


def endpoint_session(dem_dir, fetcher, offline=False):
    """Is this start an endpoint session (revisit.ENDPOINT_ENV, tq187): the project's binding of the archives
    definitively absent, so the live tile endpoint is the only source of the deeper tiles for the whole start? Asked once
    by earthd's start, before any worker. A binding on disk (any age: Archives.bindings keeps it stale-if-error), or one
    read now (written to disk for Archives): no. Its file answered 404 or is no binding, or the archives are switched
    off: yes. Offline, or a failure that may pass (a host down, a timeout): no, the stand-ins fault as before, so a
    blip at the start never moves a whole session's keys. Dem.Dem's archives folder is <dem_dir>/mtarchive/<NAMESPACE>."""
    if offline:
        return False
    if not ON:
        return True
    path = os.path.join(dem_dir, "mtarchive", NAMESPACE, "bindings.json")
    disk = _read(path)
    if disk is not None:
        try:
            if bindings_of(disk):
                return False
        except ValueError:
            pass
    try:
        body = _bindings_body(fetcher)
        doc = bindings_of(body)
    except netfetch.NotFound:
        return True
    except netfetch.HtmlPage:
        # (the production CDN answers a file it does not have with HTTP 200 and an HTML page, which the CDN host's
        # binary policy raises before any parse: no binding there, as a 404; tq187 review. A captive portal's page
        # reads the same: that start is an endpoint session too, its keys apart, nothing pinned mixed in)
        return True
    except ValueError:
        return True
    except (netfetch.FetchError, OSError):
        return False
    if not doc:
        return True
    _write(path, body)
    return False


def _read(path):
    try:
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


def start_bindings(dem_dir, fetcher, offline=False):
    """The binding for the start's choice (bindings_of's dict: {} for an empty one, which binds nothing), or None (none
    to be had now). One snapshot with the workers (Codex r205g #1): Archives.bindings reads this same file and keeps it
    while younger than BIND_MAX_AGE_S, so the start keeps its copy only while younger than BIND_MAX_AGE_S -
    START_FRESH_MARGIN_S (a worker's first read, within the margin of the start, finds the same file fresh) and
    otherwise reads it again and writes whatever it read, an empty binding ({"format": 1, "archives": {}}) included, as
    Archives.bindings does: the fresh answer wins, never the older copy, and the workers then read that very file. An
    endpoint session makes no Archives, so nothing else would refresh it: an archive bound since would keep its players
    on the endpoint for good. A failed read keeps the older copy (stale-if-error, as Archives.bindings)."""
    path = os.path.join(dem_dir, "mtarchive", NAMESPACE, "bindings.json")
    disk = _read(path)
    old = None
    if disk is not None:
        try:
            old = bindings_of(disk)
        except ValueError:
            old = None
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        age = None
    if offline or (old is not None and age is not None and 0.0 <= age < BIND_MAX_AGE_S - START_FRESH_MARGIN_S):
        return old
    try:
        with netfetch.stale_ok(old is not None):
            body = _bindings_body(fetcher)
        doc = bindings_of(body)
    except (netfetch.FetchError, OSError, ValueError) as e:
        log.info("mtarchive: the archives' binding not read again at the start (%s: %s)", type(e).__name__, e)
        return old
    _write(path, body)
    return doc


def _meta_file(folder, name, size):
    """A Region's meta.json in folder (one read): its record of the mirrors' copies, or an empty one for another size or
    another shape ("bad" not a list of strings, "etag" not a dict of strings: Codex r205g #4, a record of the right
    size missing "bad" passed readable() and then raised KeyError in Region.__init__; one rule for both now)."""
    try:
        with open(os.path.join(folder, "meta.json"), encoding="utf-8") as f:
            m = json.load(f)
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
        self._bind = {"at": -1e18, "failed_at": -1e18, "doc": None,
                      "backoff": netfetch.Backoff(BIND_RETRY_S, BIND_MAX_AGE_S / 4)}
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
        if st["doc"] is not None and now - st["at"] < BIND_MAX_AGE_S:
            return st["doc"]
        with self._lock:
            if st["doc"] is not None and now - st["at"] < BIND_MAX_AGE_S:
                return st["doc"]
            path = os.path.join(self.root, "bindings.json")
            disk = _read(path)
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
            for f in futs:
                results.append(self._safe(f.result))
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
