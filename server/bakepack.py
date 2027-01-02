"""Baked world packs (2026-11-02, the user: "drive through NYC at 500 mph on all devices"; first visits too).

A first visit's heavy, map-only work is baked offline (tools/bake_area.py; a GitHub Actions job of the data repo) and
shipped as one file per region: each map cell's road plans (grading: 10-30 CPU-s a dense cell) and road facts
(roads._cell_ranges / road_specs: ~2 CPU-s). At 500 mph a run down Manhattan needs a cell every ~8 s, more than a
server's four threads could plan.

A pack is valid only for the inputs it was made from (its "meta"): the map data's versions (Overture release, lanes,
rails ...), the plans' signature and frames, and the formats (plancache.PLANS_FORMAT, roads.FACTS_FORMAT: bumped when
their output changes, tests/test_bake_formats.py checks it) instead of the revisit cache's code hash. A pack whose meta
differs is not read.

The file: MAGIC, the index's length (8 bytes, little endian), the index (JSON: {"meta": {...}, "items": {key:
[offset, length]}}, offsets from the end of the index), then the items. Keys: "plans/<sig>/<z>_<x>_<y>" (plancache's
npz bytes) and "facts/<kind>/<extra>/<cell>" (roads' facts JSON). Packs live in <cache>/bake/*.bnge.
"""
import json
import logging
import os
import struct
import sys
import threading
import dmath

log = logging.getLogger("earthd.bakepack")

MAGIC = b"BNGEBAKE1\n"
SUBDIR = "bake"
SUFFIX = ".bnge"
BAKE_FORMAT = 1

_lock = threading.Lock()
_packs = {}             # cache dir -> [Pack]
_seen = {}              # cache dir -> the pack files' (name, size, mtime) when last listed


_bp_api = None
_bp_ctx = None


def _bp_native():
    global _bp_api, _bp_ctx
    import fast
    fast.require(742, "baked road packs")
    fast.require_abi("BAKE_PACK_ABI", 3, "baked road packs")
    _bp_ctx = sys.modules[__name__]
    _bp_api = fast._ef
    return _bp_api


class Writer:
    """Items into a pack file (bake_area.py): add(key, bytes), then close(meta)."""

    def __init__(self, path):
        _bp_api or _bp_native()
        self.path = path
        self.tmp = path + ".tmp"
        self.body = open(self.tmp + ".body", "wb")
        self.items = {}
        self.off = 0

    def add(self, key, data):
        native = _bp_api or _bp_native()
        if key in self.items:
            return
        self.body.write(data)
        self.off = native.bp_record_item(self.items, key, self.off, len(data))

    def close(self, meta):
        native = _bp_api or _bp_native()
        self.body.close()
        index = json.dumps({"meta": meta, "items": self.items}, sort_keys=True).encode("utf-8")
        with open(self.tmp, "wb") as out, open(self.tmp + ".body", "rb") as body:
            out.write(native.bp_prefix(MAGIC, len(index)) + index)
            while chunk := body.read(native.BP_COPY_CHUNK):
                out.write(chunk)
        os.remove(self.tmp + ".body")
        os.replace(self.tmp, self.path)
        return len(self.items)


class Pack:
    """One pack file, read in place (its index in memory)."""

    def __init__(self, path, *, max_index=None, regional=False):
        native = _bp_api or _bp_native()
        self.path = path
        self.overlay = None
        with open(path, "rb") as stream:
            file = stream
            magic = file.read(len(MAGIC))
            if regional and magic != MAGIC:
                import cipoverlay
                import io
                if magic == cipoverlay.MAGIC:
                    limit = cipoverlay.MAX_INDEX if max_index is None else max_index + len(MAGIC) + 8
                    self.overlay = cipoverlay.Overlay(stream, path, limit)
                    if len(self.overlay.index) < len(MAGIC) + native.BP_LENGTH_BYTES:
                        raise ValueError("short regional index")
                    file = io.BytesIO(self.overlay.index)
                    magic = file.read(len(MAGIC))
            native.bp_check_magic(magic, MAGIC, path)
            n = struct.unpack("<Q", file.read(native.BP_LENGTH_BYTES))[0]
            if self.overlay and n + len(MAGIC) + 8 != len(self.overlay.index):
                raise ValueError("incorrect regional index size")
            if max_index is not None and n > max_index:
                raise ValueError("oversize bake pack index")
            index = json.loads(file.read(n).decode("utf-8"))
        self.base = native.bp_payload_start(len(MAGIC), n)
        self.meta, self.items = native.bp_fields(index)

    def contains(self, off, length, file_size, *, probe=False):
        """Bounds for an already type-checked regional entry, relative to the payload."""
        if self.overlay:
            if probe:
                return self.overlay.available(self.path, self.base + off, length)
            file_size = self.overlay.size
        return self.base + off + length <= file_size

    def get(self, key):
        native = _bp_api or _bp_native()
        at = self.items.get(key)
        if at is None:
            return None
        if self.overlay:
            return self.overlay.get(self.path, native.bp_position(self.base, at), at[1])
        with open(self.path, "rb") as file:
            file.seek(native.bp_position(self.base, at))
            data = file.read(at[1])
        return data if native.bp_complete(len(data), at) else None


def packs(cache_dir):
    """Stat outside the lock. Publish only a complete list and its matching directory stamp."""
    native = _bp_api or _bp_native()
    folder = os.path.join(cache_dir, SUBDIR)
    try:
        names = native.bp_names(os.listdir(folder), SUFFIX)
        stamp = tuple((name, os.path.getsize(os.path.join(folder, name)),
                       os.path.getmtime(os.path.join(folder, name))) for name in names)
    except OSError:
        return []
    with _lock:
        if _seen.get(cache_dir) == stamp:
            return _packs.get(cache_dir, [])
        out = []
        for name in names:
            try:
                out.append(Pack(os.path.join(folder, name)))
            except (OSError, ValueError) as error:
                log.warning("bake pack %s: %s", name, error)
        _packs[cache_dir] = out
        _seen[cache_dir] = stamp
        if out:
            labels = [f"{os.path.basename(p.path)} ({len(p.items)} items)" for p in out]
            log.info("bake packs: %s", ", ".join(labels))
        return out


def _matches(pack, expect):
    return (_bp_api or _bp_native()).bp_matches(_bp_ctx, pack, expect)


def find(cache_dir, key, expect):
    """The bytes of item key from a pack whose meta has every (key, value) of expect, or None (always in an endpoint
    session: the packs are made on the pinned heights, round 2 #16)."""
    native = _bp_api or _bp_native()
    import revisit
    cached = bool(cache_dir)
    if not native.bp_eligible(cached, cached and bool(revisit.endpoint_session())):
        return None
    for pack in packs(cache_dir):
        if key in pack.items and _matches(pack, expect):
            data = pack.get(key)
            if data is not None:
                return data
    return None


def plans_key(signature, cell):
    return (_bp_api or _bp_native()).bp_plans_key(_bp_ctx, signature, cell)


def facts_key(kind, extra, cell):
    return (_bp_api or _bp_native()).bp_facts_key(_bp_ctx, kind, extra, cell)


# --- the data repo's packs (its "bake" release: index.json and one .bnge per region) ------------------------------
RELEASE_URL = "https://github.com/TecnaGamer/BeamNG.Earth-data/releases/download/bake/"
INDEX_TTL_S = 24 * 3600     # index.json read again after this long
CHECK_S = 600.0             # a place's packs looked for at most this often ...
CHECK_RETRY_S = 30.0        # ... sooner while the map data's versions are not all known yet
NEAR_M = 5000.0             # a pack within this of the player is fetched
_sync = {"at": -1e9, "busy": False, "backoff": None}


# Switches whose output is confined to cells that are never baked or shared (roadz.hk_cell: Hong Kong's measured heights
# and terrain stay on the computer that read them): the packs and the BeamMP helper are made with both off
# (sharehelper.py, bake_area), the players' servers with both on; the cells they change are left out by cell instead;
# and Switzerland's (roadz.tlm_tags, from BNE_ROADZ_TLM_DIR too: no pack or archive is made with its cells)
CELL_SCOPED = frozenset({"BNE_ROADZ_HK", "BNE_HKDTM", "BNE_ROADZ_TLM", "BNE_ROADZ_TLM_DIR", "BNGE_ROADZ_TLM_URL"})
_switches = []


def switches():
    """The build switches a pack's (or a BeamMP share's, mpshare.expect_code) items were made with: revisit.switches_key's
    BNE_* that change output, the settings page's Experimental ones among them, without CELL_SCOPED and the switches no
    plan or fact depends on (revisit.PLAN_NEUTRAL: the same key as revisit.plans_switches_key's); in its meta and in
    every expect: a pack made with other switches (the defaults, for a player with an experimental switch on) holds
    other plans and facts. The bridge profile as the roads read it (earthd writes its CLI default into the
    environment, the helper and bake_area do not: the same rule as the decision archives). Once a process."""
    return (_bp_api or _bp_native()).bp_switches(_bp_ctx)


def _expect_for(md, signature):
    import plancache
    import roads
    return {"bake_format": BAKE_FORMAT, "plans_format": plancache.PLANS_FORMAT, "facts_format": roads.FACTS_FORMAT,
            "frames": plancache.FRAMES, "signature": signature, "switches": switches(),
            "versions": json.loads(json.dumps(md.versions(), sort_keys=True))}


# (sync, _get and _expect_for wait for downloads: plain Python, never under a native call)
def _get(net, url, path, cap):
    import urllib.request
    import netfetch
    tmp = path + ".part"
    with net.session(url, kind="demand") as s:
        req = urllib.request.Request(url, headers=s.headers)
        n = 0
        # (Windows: the system's certificate check, as netfetch's own requests, GitHub #567)
        with urllib.request.urlopen(req, timeout=60, context=netfetch.windows_ssl_context()) as resp, \
                open(tmp, "wb") as out:
            s.status = resp.status
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                n += len(chunk)
                if n > cap:
                    raise IOError(f"{url}: over {cap} bytes")
                out.write(chunk)
            s.nbytes = n
    os.replace(tmp, path)


def sync(cache_dir, net, md, lat, lon, signature, now=None):
    """The data repo's packs near (lat, lon) that fit this server (_expect_for) into <cache>/bake, once (a background
    thread's job: earthd calls it as the player moves). Returns the names fetched now."""
    import math
    import time as _t
    now = _t.monotonic() if now is None else now
    import revisit
    if _sync["busy"] or now - _sync["at"] < CHECK_S or net is None or md is None or revisit.endpoint_session():
        return []                   # (an endpoint session: no pack fits its heights, none fetched; round 2 #16)
    expect = _expect_for(md, signature)
    if any(v is None for v in (expect["versions"] or {}).values() if not isinstance(v, (list, dict))):
        _sync["at"] = now - CHECK_S + CHECK_RETRY_S     # (the weekly tags' versions not known yet: soon again)
        return []
    _sync["at"], _sync["busy"] = now, True
    got = []
    import netfetch
    backoff = _sync["backoff"]
    if backoff is None:
        backoff = _sync["backoff"] = netfetch.Backoff(CHECK_S, INDEX_TTL_S / 4)
    try:
        d = os.path.join(cache_dir, SUBDIR)
        os.makedirs(d, exist_ok=True)
        ip = os.path.join(d, "index.json")
        # (nothing waits on these downloads, in a background thread no build's scope covers: their failures fault no
        # build, netfetch.stale_ok; the server plans for itself meanwhile. A stale index stays in use when its refresh
        # fails, asked again after the backoff)
        with netfetch.stale_ok():
            old = _read_index(ip)
            if old is None or _t.time() - os.path.getmtime(ip) > INDEX_TTL_S:
                if old is None or backoff.due(now):
                    try:        # (checked before it replaces the copy: a portal's page is no index)
                        _get(net, RELEASE_URL + "index.json", ip + ".new", 4 << 20)
                        if _read_index(ip + ".new") is None:
                            raise ValueError("index.json: not an index")
                        os.replace(ip + ".new", ip)
                        backoff.ok()
                    except Exception as ex:
                        if old is None:
                            raise
                        netfetch.refresh_failed(log, backoff, now, "bake packs: index.json", ex)
        index = _read_index(ip)
        if index is None:
            raise ValueError("index.json unreadable")
        for e in index.get("packs", []):
            s, w, n, east = e["bbox"]
            k = 111320.0 * dmath.cos(math.radians(lat))
            dy = max(s - lat, 0.0, lat - n) * 110540.0
            dx = max(w - lon, 0.0, lon - east) * k
            if math.hypot(dx, dy) > NEAR_M or not _matches(_Meta(e.get("meta") or {}), expect):
                continue
            path = os.path.join(d, e["name"])
            if os.path.exists(path) and os.path.getsize(path) == e.get("size"):
                continue
            with netfetch.stale_ok():
                _get(net, RELEASE_URL + e["name"], path, int(e.get("size", 0)) + (1 << 20))
            log.info("bake pack %s fetched (%.1f MB)", e["name"], os.path.getsize(path) / 1e6)
            got.append(e["name"])
    except Exception as ex:          # (none there, offline, a rate limit: the server plans for itself, as before)
        log.info("bake packs: %s: %s", type(ex).__name__, ex)
    finally:
        _sync["busy"] = False
    return got


def _read_index(ip):
    """The release's index.json on disk (a dict), or None (none, unreadable)."""
    native = _bp_api or _bp_native()
    try:
        with open(ip, encoding="utf-8") as file:
            got = json.load(file)
    except (OSError, ValueError):
        return None
    return got if native.bp_index_document(got) else None


class _Meta:
    def __init__(self, meta):
        return (_bp_api or _bp_native()).bp_meta_init(_bp_ctx, self, meta)


def index_of(folder):
    """{"packs": [{name, size, bbox, meta}]} of the packs in folder (tools/bake_area.py --index: the release's
    index.json)."""
    native = _bp_api or _bp_native()
    rows = []
    for name in native.bp_names(os.listdir(folder), SUFFIX):
        pack = Pack(os.path.join(folder, name))
        size = os.path.getsize(os.path.join(folder, name))
        rows.append(native.bp_index_row(name, size, pack.meta, pack.items))
    return {"packs": rows}
