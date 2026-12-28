"""Shared decision archives (architecture item 7, 2026-11-13): the generator's decisions (a map cell's road plans and
its cell facts, the format-keyed products that dominate planning) built once by the project's own machine for exactly
this server's version and downloaded instead of computed, after an update and on first visits to popular places.

Only the project's builder makes them (tools/build_decisions.py: the server's own planning code, run on the mini PC
after each release); nothing a player's machine made is ever served. Each block file is signed (ed25519; the public
key compiled into earthfast, decisions.rs TRUSTED) and checked whole before anything in it is used; any miss, another
version, a bad signature, a network error: the server plans the cell itself, as before.

What is shared, and its key. A version key (vkey: sha256 of vkey_doc) names everything a product's own cache key
holds besides the cell: PLANS_FORMAT / FACTS_FORMAT (plancache.plans_format: with the grade guard's tag), the plans'
frames, the build switches (revisit.plans_switches_key: the BNE_* that change plans or facts), the map data's versions
(MapData.versions(): Overture release, map source, the optional layers' versions) WITHOUT the weekly datasets' builds
(WEEKLY: rails, lanes, stations, osmtags; a weekly build made every archive unreachable). What a cell's items read of the
weekly rail, lane and OSM road tags is keyed per item instead (FORMAT 2): each item's key ends in "@<dep>", the digest
of the slices of the cells round it (ring: RING_PLANS cells for plans, whose facts read their neighbours' facts;
RING_FACTS for facts), a cell's slice (slice_digest) being the rail and lane shards' tags of the OSM ways of that
cell's roads layer, their road rules, and the shards' nodes in it (what railtags' joins read), and the digest of the
OSM road tags the cell's roads are joined with at their decode (mapdata.MapData.osm_tags_slice: the cell's tags,
raceways, busways and lane geometry of the run's tag shard build; SLICES, in the vkey). The way ids of each of those cells are in the
block (w/<z>_<x>_<y>: they follow the Overture release, which the vkey holds), so a player's server makes the same
digest from its own weekly shards without the map data: a weekly build misses only the items whose cells' tags
changed. The station shards are no part of it: no plan or fact reads them (gasstations' road tiles do).
Inside a block, items are keyed as the local caches key them, plus their digest:
    p/<signature>/<z>_<x>_<y>@<dep>                  a cell's plans (plancache's npz bytes; signature: the grading settings)
    f/<layer>/<kind>/<extra JSON>/<z>/<x>/<y>@<dep>  a cell's facts (roads._facts_store's JSON: "ranges", "specs")
    w/<z>_<x>_<y>                                    a cell's way ids (JSON), for every cell of the block's rings
A cell whose local key carries more (Hong Kong's measured heights, roadz.hk_tags; the photo's road-surface verdicts,
roadsurf.cell_tags / layer_tags) never matches an item: the builder makes none there, and the client does not ask.
Germany's measured decks (MapData.versions' "dedecks": their build, left out of the vkey as WEEKLY) are in the slice
of each German cell (slice_digest, roadz.de_cell), so an item made with one build is read only by a server that
measures with the same one, and a new build misses only the German items.
A hit is copied into the local revisit cache under the client's own key (plancache._revisit_key, roads._facts_key):
read once from the archive, from the local cache after.

Layout under BASE (the project's CDN, R2 bnge-tiles behind tiles.tgforever.net; BNGE_DECISIONS_URL another base):
    d<FORMAT>/<vkey>/manifest.bngm          signed: {"format", "vkey", "doc" (vkey_doc), "blocks": [[x, y, h], ...], ...}
                                            (served no-cache: the only file that changes)
    d<FORMAT>/<vkey>/12/<x>/<y>.<h>.bngd    one z12 block (4 x 4 cells): its items, signed (decisions.rs); h: the
                                            first 16 hex of the file's sha256, so a rebuilt block is a new name (no
                                            cache purge; served immutable) and the old name stays for a grace period
Kept under <cache>/decisions/d<FORMAT>/<vkey>/ (manifest.bngm, 12/x/y.h.bngd: verified when downloaded). Region downloads
(a saved area's "dec" steps: region_block) fetch a box's blocks and pin them (pins.json: never pruned); other
versions' folders go at the server's start (prune).

Off unless the switch file says {"decisions": {"enabled": true}} (cdn.decisions_on, read at the server's start:
earthd sets BNGE_DECISIONS for its processes) or BNGE_DECISIONS=on (tests). BNGE_DECISIONS_PUBKEY (hex, comma
separated): the keys accepted instead of the compiled ones (tests and a local builder only).
"""
import hashlib
import json
import logging
import os
import shutil
import threading
import time
from collections import OrderedDict

import fast
import jobtrace
import netfetch

log = logging.getLogger("earthd.decisions")

NATIVE = 282
SLICE_NATIVE = 703              # earthfast's dec_canonical / dec_ring / dec_dep_digest / dec_slice_digest / dec_node_index
                                # (decslice.rs, tq567: the digests below in Rust; the number lib.rs VERSION gets at the merge)
FORMAT = 2                      # the archives' layout and vkey_doc's (2: weekly datasets per item, hashed block
                                # names; the block and manifest files themselves are still decisions.rs FORMAT 1)
RING_PLANS = 2                  # cells round a cell whose weekly slices its plans' digest holds (its facts' ring + 1)
RING_FACTS = 1                  # ... its facts' (gradesep / lane sections read the neighbours' roads)
HASH_HEX = 16                   # a block file name's content hash
BLOCK_Z = 12
CELL_Z = 14
ENV = "BNGE_DECISIONS"
LANE = "dec"
SUBDIR = "decisions"
MANIFEST_TTL_S = 600.0          # a version's manifest read again after this (blocks built on demand show up)
RETRY_S = 600.0                 # a version without a manifest (404) / a block that failed: not asked again sooner
NET_RETRY_S = 60.0              # ... after a network error
FETCH_WAIT_S = 20.0             # s a process waits for another downloading the same block
MAX_BLOCK_BYTES = 96 << 20
MEM_BLOCKS = 6                  # blocks kept in memory per process
WEEKLY = ("rails", "lanes", "stations", "osmyears", "osmcolours", "osmtags",     # versions() keys left out of the vkey (per item instead: slice_digest)
          "dedecks")                # (Germany's measured decks: in the slices of the German cells, roadz.de_cell)
# what a cell's slice holds (slice_digest), in the vkey: an archive whose items were keyed by other slices is not read
# (osmtags: the OSM road tags joined at the roads' decode since mapdata roads 10, R7 of ~/bnge-tests/manifestaudit)
SLICES = ("rails", "lanes", "osmtags")
PINS = "pins.json"
# tq557 D3 S10: the archive's counters (stats(), roads.facts_made(), mapdata.decode_stats(), railtags.token_stats()) as
# one JSON line in the log at the process's exit, and at 1, 2, 4, ... counted questions (a worker killed before its
# exit). A log line only: no key, path or output reads it.
STATS_ON = os.environ.get("BNGE_DEC_STATS", "").strip() == "1"


def _base():
    import imagery
    return (os.environ.get("BNGE_DECISIONS_URL") or f"{imagery.CDN_BASE}/dec").strip().rstrip("/")


def enabled():
    return os.environ.get(ENV, "").strip().lower() == "on"


def pubkeys():
    """The builder keys to accept: BNGE_DECISIONS_PUBKEY's (tests, a local builder), else None (earthfast's own)."""
    v = os.environ.get("BNGE_DECISIONS_PUBKEY", "").strip()
    return [bytes.fromhex(k.strip()) for k in v.split(",") if k.strip()] if v else None


def canonical(v):
    """json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False) as ASCII bytes
    (decslice.rs; a dict key that is not a str raises TypeError: every input is JSON data)."""
    fast.require(SLICE_NATIVE, "decision digests (dec_canonical)")
    return fast._ef.dec_canonical(v)


def vkey_doc(versions):
    """What every shared item's key holds besides the cell and its weekly slices, or None (no versions). The weekly
    datasets' builds are left out (each item's key holds the digest of what it read of them: slice_digest), so a
    server whose weekly manifests are not known yet, or are a week old, has the builder's vkey all the same.
    "slice_rule" (tq557): the native digests' rule (2: w/ records may be the join-free marker), required first, so
    an older module never makes a doc (a rule-1 vkey) for archives it would misread."""
    fast.require(SLICE_NATIVE, "decision version keys (DEC_SLICE_RULE)")
    if not isinstance(versions, dict):
        return None
    import plancache
    import revisit
    import roads
    return {"dec": FORMAT, "slice_rule": fast._ef.DEC_SLICE_RULE,
            "plans": plancache.plans_format(), "facts": roads.FACTS_FORMAT,
            "frames": plancache.FRAMES, "switches": revisit.plans_switches_key(),
            "rings": [RING_PLANS, RING_FACTS], "slices": list(SLICES),
            "versions": json.loads(json.dumps({k: v for k, v in versions.items() if k not in WEEKLY},
                                              sort_keys=True))}


_VK = {}


def vkey(versions):
    """(hex, 32 bytes) of the version key of versions (a dict, or its JSON as the cell ids hold it), or None."""
    if isinstance(versions, str):
        memo = _VK.get(versions)
        if memo is not None:
            return memo
        try:
            v = json.loads(versions)
        except ValueError:
            return None
        got = vkey(v)
        _VK[versions] = got
        return got
    doc = vkey_doc(versions)
    if doc is None:
        return None
    d = hashlib.sha256(canonical(doc)).digest()
    return d.hex()[:32], d


def plans_key(signature, cell, dep=None):
    k = f"p/{signature}/{int(cell[0])}_{int(cell[1])}_{int(cell[2])}"
    return k if dep is None else f"{k}@{dep}"


def facts_key(layer, kind, extra, cell, dep=None):
    """cell: "z/x/y" (a cell id's own form)."""
    k = f"f/{layer}/{kind}/{json.dumps(extra)}/{cell}"
    return k if dep is None else f"{k}@{dep}"


def ways_key(cell):
    return f"w/{int(cell[0])}_{int(cell[1])}_{int(cell[2])}"


def base_key(key):
    """An item key without its digest (one item per base key and block: a rebuild replaces it)."""
    return key.split("@", 1)[0]


def ring(cell, r):
    """The z14 cells within r cells of cell (z, x, y) (itself included; x wraps, rows past the poles left out)."""
    fast.require(SLICE_NATIVE, "decision digests (dec_ring)")
    return fast._ef.dec_ring(tuple(int(v) for v in cell), int(r))


# --- the weekly datasets' slices (FORMAT 2) ------------------------------------------------------------------------
_WAY = None


def ids_of(feats):
    """The sorted OSM way ids (strings) of a roads layer: every feature's source record and its source ways (the ids
    railtags' joins look up), or [] (no layer)."""
    global _WAY
    if feats is None or not len(feats):
        return []
    if _WAY is None:
        import railtags
        _WAY = railtags.way_id
    out = set()
    rec = feats.attrs.get("src_record")
    if rec is not None:
        out.update(_WAY(str(r)) for r in rec)
    rules = getattr(feats, "rules", None)
    table = rules.get("src_ways") if rules is not None and hasattr(rules, "get") else None
    if table is not None and len(table):
        out.update(_WAY(str(v)) for v in table.value)
    out.discard(None)
    return sorted(out, key=lambda v: (len(v), v))


def _shard_slice(sh, cell, ids, rules):
    """What a join of cell's ways (ids) reads of shard sh (railtags.RailTags.join / LaneTags.join): the tags of the
    ways in it, the road rules of those (lanes), the nodes within the joins' pad of the cell (dec_shard_slice, from
    the lookups made here; made before the next shard is fetched, as before)."""
    import railtags
    ways = sh.get("ways") or {}
    found = railtags._tags_of(ways, ids) if ids else []
    got = None
    if rules:
        rs = sh.get("rules")
        if isinstance(rs, dict):
            rs = railtags.Rules(rs)
        if isinstance(rs, railtags.Rules) and ids:
            got = [(c, rs.get_many(c, ids)) for c in railtags.RULE_COLUMNS]
    nodes = sh.get("nodes") or ()
    index = _node_index(sh, cell, nodes)
    return fast._ef.dec_shard_slice(tuple(int(v) for v in cell), ids, found, got, nodes, index,
                                    bool(railtags.LIFECYCLE_ON), list(railtags.LIFECYCLE_TAGS))


_NODE_INDEX = OrderedDict()         # id(shard) -> (shard, DecNodeIndex): a shard's nodes by cell, made once
_NODE_LOCK = threading.Lock()


def _node_index(sh, cell, nodes):
    """The shard's node index (dec_node_index, at cell's zoom; kept for the last 8 shards indexed: FIFO, a hit does
    not refresh it, as before), or None under 64 nodes (every node a candidate)."""
    if len(nodes) < 64:
        return None
    with _NODE_LOCK:
        got = _NODE_INDEX.get(id(sh))
    if got is None or got[0] is not sh:
        got = (sh, fast._ef.dec_node_index(nodes, int(cell[0])))
        with _NODE_LOCK:
            _NODE_INDEX[id(sh)] = got
            while len(_NODE_INDEX) > 8:
                _NODE_INDEX.popitem(last=False)
    return got[1]


def slice_digest(sources, cell, ids, fetch=True, joinfree=False, pick=None):
    """The digest (32 hex) of what cell's roads (their way ids) read of the weekly rail and lane tags and of the OSM
    road tags, from sources ({"rails": railtags.RailTags or None (off), "lanes": LaneTags or None, "osmtags": the map
    data's osm_tags_source() or None}: the OSM road tags' slice is the cell's whole answer, every tagged highway in it,
    as the join reads them); None when a shard cannot be had (fetch False: when it is not in memory). pick ({name:
    shard}, tq557 D3 S5): the answers the asking layer's joins read (its evidence's routes), used for those datasets
    instead of the default (_default_shard: of_cell's answer; the builder's and client-check's)."""
    import mapcells
    import roadz
    fast.require(SLICE_NATIVE, "decision digests (dec_slice_digest)")
    doc = []                        # ((name, part) in this order: the parts' fetches and their None as before)
    if roadz.de_cell(cell):         # (Germany's measured decks: the build its plans read, versions' "dedecks")
        import dedom
        ident = dedom.identity(network=fetch)
        if ident is None:
            return None
        doc.append(("dedecks", ident))
    if "osmtags" in sources:
        t = sources["osmtags"]
        if t is None:
            doc.append(("osmtags", None))
        else:
            d = t.cell_slice(mapcells.CellKey(*(int(v) for v in cell)), fetch)
            if d is None:
                return None
            doc.append(("osmtags", d))
    for name in ("rails", "lanes"):
        t = sources.get(name)
        if t is None:
            doc.append((name, None))
            continue
        if joinfree:
            doc.append((name, True))
            continue
        key = mapcells.CellKey(*(int(v) for v in cell))
        sh = pick[name] if pick is not None and name in pick else _default_shard(t, key, fetch)
        if sh is None:
            return None
        doc.append((name, _shard_slice(sh, cell, ids, name == "lanes")))
    return fast._ef.dec_slice_digest(doc, joinfree=joinfree)


def _default_shard(t, key, fetch):
    """What of weekly dataset t (railtags.Shards) cell key's slice is made from when no layer's evidence picks it:
    of_cell's answer (CIP's slice under a pin, else the shard); fetch False: memory only (the pin as far as known
    without a read: unknown -> None; nothing in memory -> None), nothing fetched, no build asked."""
    if fetch:
        return t.of_cell_route(key)[0]
    r, pin = t.cip_pin(network=False)
    if r is not None and not pin:
        return None                     # (CIP on, its pin not known without a read)
    shift = key.z - 7
    wk = (key.x >> shift, key.y >> shift)
    with t.lock:
        if pin and ("cipcell", key.z, key.x, key.y) in t.shards:
            sh, via = t.shards.get(("cip", str(key))), "cip"
        else:
            sh, via = t.shards.get(wk), "weekly"
    if sh is None or (via == "weekly" and pin and t.manifest.built != pin):
        return None
    return sh


def dep_digest(slices):
    """An item's digest (HASH_HEX hex) of its ring's slices ([(cell, slice digest)])."""
    fast.require(SLICE_NATIVE, "decision digests (dec_dep_digest)")
    return fast._ef.dec_dep_digest([(tuple(int(v) for v in c), d) for c, d in slices], HASH_HEX)


_SOURCES = []


def register_weekly(md):
    """The process's map data, whose weekly shards the digests are made from (MapData.__init__)."""
    import weakref
    _SOURCES[:] = [weakref.ref(md)]


def immutable_osm(build):
    """Is the OSM road tags' build (MapData.osm_tags_build) one of the weekly shards? Not None (not known yet), "none",
    nor Layercake's file ("layercake", with standalone paths on "layercake:<etag>")."""
    return build not in (None, "none") and str(build).partition(":")[0] != "layercake"


def weekly_sources():
    """{"rails", "lanes", "osmtags"} of the registered map data (None: that dataset off), or None (no map data)."""
    md = _SOURCES[0]() if _SOURCES else None
    if md is None:
        return None
    return weekly_of(md)


def weekly_of(md):
    """{"rails", "lanes", "osmtags"} of map data md (slice_digest's sources; tools/build_decisions.py's too)."""
    osm = md.osm_tags_source() if hasattr(md, "osm_tags_source") else None
    return {"rails": getattr(md, "rail_tags", None), "lanes": getattr(md, "lane_tags", None), "osmtags": osm}


def block_of(cell):
    """(x, y) of the z12 block holding z14 cell (z, x, y)."""
    sh = int(cell[0]) - BLOCK_Z
    return int(cell[1]) >> sh, int(cell[2]) >> sh


def _cell_tuple(cell):
    if isinstance(cell, str):
        return tuple(int(v) for v in cell.split("/"))
    return tuple(int(v) for v in cell)


class Store:
    """One cache folder's archives in this process: manifests, blocks on disk and in memory, downloads, the weekly
    slices' digests. Another signed product of the builder in the same layout (lidarz.Store: the lidar road heights)
    subclasses it with its own names below (DOMAIN: its files' magics, decisions.rs Domain)."""
    DOMAIN = "dec"                  # (earthfast's dec_* functions: the product whose magics a file must carry)
    LAYOUT = FORMAT                 # the product's layout number: the d<LAYOUT> folder here and on the CDN
    PREFIX = "d"
    SUBDIR = SUBDIR
    EXT = "bngd"
    MANIFEST = "manifest.bngm"
    LANE = LANE
    NATIVE = NATIVE
    WHAT = "decisions"              # (its log lines)

    def __init__(self, cache_dir, fetcher=None, base=None, sources=None, verify=False):
        fast.require(self.NATIVE, f"shared {self.WHAT} archives")
        self.cache_dir = cache_dir
        self.root = os.path.join(cache_dir, self.SUBDIR, f"{self.PREFIX}{self.LAYOUT}")
        self.base = (base or self.default_base()).rstrip("/")
        # (the decision archives' calls as before: a module older than the domains (303) still reads them)
        self._dkw = {} if self.DOMAIN == "dec" else {"domain": self.DOMAIN}
        self._fetcher = fetcher
        self._sources = sources         # (tests: {"rails", "lanes"}; else the registered map data's: weekly_sources)
        self._lock = threading.Lock()
        self._man = {}              # vkey hex -> ({(bx, by): name hash} or None (no manifest), read again after)
        self._mem = OrderedDict()   # (vkey, bx, by) -> (name hash, bytes)
        self._keys = {}             # (vkey, bx, by, hash) -> frozenset of item keys
        self._slices = {}           # (vkey, block hash, marker cell, OSM build, sources on) -> slice digest
        self._failed = {}           # (vkey, bx, by) -> monotonic time a download failed
        self._man_backoff = {}      # vkey hex -> netfetch.Backoff of its manifest's failed refreshes (monotonic s)
        self._inflight = {}         # (vkey, bx, by) -> Event
        self.stats = {"hits": 0, "misses": 0, "fetched": 0, "bytes": 0, "bad": 0, "fetch_s": 0.0, "stale": 0}
        # (client-check's, tq557 D3 S9: {(dataset, cell): answer id} over the whole walk; None: a player's Store)
        self._verify = {} if verify else None

    def verified(self):
        """verify=True: {(dataset, cell): answer id (None: not identified)} of every list cell's slice read; else
        None."""
        if self._verify is None:
            return None
        with self._lock:
            return dict(self._verify)

    def _verify_pick(self, sources, cell, fetch):
        """client-check (verify=True, fetch): each weekly dataset's answer for list cell cell, as slice_digest's pick,
        its answer id held to the one seen first for (dataset, cell) in this Store's walk: another one (the cell's
        answer replaced between two overlapping lookups) raises IdentityChanged. Every on dataset's answer is in the
        pick, so slice_digest digests exactly the answers verified here (no second probe); one that cannot be
        verified (unavailable, unidentified: no token; an identity dropped past railtags.GENS_MAX takes its answer
        out of memory, so it is read and identified again, Codex r5 P2-2; or a memory-only
        fetch=False question) raises AnswerUnverified (Codex r4 P2-5). None: not verifying."""
        if self._verify is None:
            return None
        c = tuple(int(v) for v in cell)
        if not fetch:
            raise AnswerUnverified(f"cell {c}: a memory-only (fetch=False) question is not verified")
        import mapcells
        key = mapcells.CellKey(*c)
        pick = {}
        for name in ("rails", "lanes"):
            t = sources.get(name)
            if t is None:
                continue
            sh, via = t.of_cell_route(key)
            if sh is None:
                raise AnswerUnverified(f"{name} of cell {c}: answer unavailable")
            aid = t.answer_id(key, sh, via) if hasattr(t, "answer_id") else None
            if aid is None:
                raise AnswerUnverified(f"{name} of cell {c}: answer unidentified ({via})")
            with self._lock:
                prev = self._verify.setdefault((name, c), aid)
            if aid != prev:
                raise IdentityChanged(f"{name} of cell {c}: answer {prev!r} then {aid!r}")
            pick[name] = sh
        return pick
    @staticmethod
    def default_base():
        return _base()

    @property
    def fetcher(self):
        if self._fetcher is None:
            self._fetcher = netfetch.default_fetcher()
        return self._fetcher

    def sources(self):
        return self._sources if self._sources is not None else weekly_sources()

    def _count(self, k, n=1):
        with self._lock:
            self.stats[k] = self.stats.get(k, 0) + n

    def _dir(self, vk):
        return os.path.join(self.root, vk)

    def block_path(self, vk, bx, by, h):
        return os.path.join(self._dir(vk), str(BLOCK_Z), str(bx), f"{by}.{h}.{self.EXT}")

    def url(self, vk, rest):
        return f"{self.base}/{self.PREFIX}{self.LAYOUT}/{vk}/{rest}"

    def _local(self, vk, bx, by):
        """(hash, path) of the newest copy of a block on disk (any name), or None."""
        d = os.path.join(self._dir(vk), str(BLOCK_Z), str(bx))
        best = None
        try:
            names = os.listdir(d)
        except OSError:
            return None
        for n in names:
            bits = n.split(".")
            if len(bits) == 3 and bits[0] == str(by) and bits[2] == self.EXT:
                p = os.path.join(d, n)
                try:
                    t = os.path.getmtime(p)
                except OSError:
                    continue
                if best is None or t > best[0]:
                    best = (t, bits[1], p)
        return (best[1], best[2]) if best else None

    # --- manifests ---------------------------------------------------------------------------------------------
    def manifest(self, vk):
        """{(bx, by): name hash} of the blocks built for version vk, or None (none built: no manifest)."""
        now = time.monotonic()
        with self._lock:
            got = self._man.get(vk)
            if got is not None and now < got[1]:
                return got[0]
        blocks, ttl = self._load_manifest(vk)
        with self._lock:
            self._man[vk] = (blocks, time.monotonic() + ttl)
        return blocks

    def known_manifest(self, vk):
        """The manifest as last read (memory, else the disk's copy, whatever its age), nothing fetched; or None."""
        with self._lock:
            got = self._man.get(vk)
        if got is not None:
            return got[0]
        try:
            with open(os.path.join(self._dir(vk), self.MANIFEST), "rb") as f:
                blocks = self._parse_manifest(vk, f.read())
        except (OSError, ValueError):
            return None
        with self._lock:                # (kept, due at once: manifest() reads it again before a download)
            self._man.setdefault(vk, (blocks, time.monotonic()))
        return blocks

    def _parse_manifest(self, vk, body):
        doc = json.loads(fast._ef.dec_open_manifest(body, pubkeys(), **self._dkw))
        if doc.get("format") != self.LAYOUT or doc.get("vkey") != vk:
            raise ValueError(f"manifest of {doc.get('vkey')} (format {doc.get('format')}) for {vk}")
        out = {}
        for b in doc.get("blocks", ()):
            h = str(b[2])
            if len(h) != HASH_HEX or any(c not in "0123456789abcdef" for c in h):
                raise ValueError(f"block name {h!r}")
            out[(int(b[0]), int(b[1]))] = h
        return out

    def _load_manifest(self, vk):
        path = os.path.join(self._dir(vk), self.MANIFEST)
        absent = path + ".absent"
        try:                            # (another process of this server read it a moment ago)
            for p, is_absent in ((path, False), (absent, True)):
                age = time.time() - os.path.getmtime(p) if os.path.exists(p) else None
                if age is not None and age < (RETRY_S if is_absent else MANIFEST_TTL_S):
                    if is_absent:
                        return None, RETRY_S - age
                    with open(p, "rb") as f:
                        return self._parse_manifest(vk, f.read()), MANIFEST_TTL_S - age
        except (OSError, ValueError) as e:
            log.info("%s: manifest of %s on disk unusable (%s: %s)", self.WHAT, vk, type(e).__name__, e)
        # (an older answer on disk, a manifest or "none built", is used when the refresh fails: stale-if-error, the
        # failure faults no build, netfetch.stale_ok; asked again after NET_RETRY_S, doubling to MANIFEST_TTL_S)
        try:
            with open(path, "rb") as f:
                old = self._parse_manifest(vk, f.read())
        except (OSError, ValueError):
            old = None
        stale = old is not None or os.path.exists(absent)
        with self._lock:
            backoff = self._man_backoff.get(vk)
            if backoff is None:
                backoff = self._man_backoff[vk] = netfetch.Backoff(NET_RETRY_S, max(NET_RETRY_S, MANIFEST_TTL_S))
        try:
            with netfetch.stale_ok(stale):
                body = self.fetcher.get(self.url(vk, self.MANIFEST), kind="demand", lane=self.LANE).body
            blocks = self._parse_manifest(vk, body)
            _write(path, body)
            try:
                os.remove(absent)
            except OSError:
                pass
            with self._lock:
                backoff.ok()
            log.info("%s: version %s: %d blocks built", self.WHAT, vk, len(blocks))
            return blocks, MANIFEST_TTL_S
        except netfetch.NotFound:
            _write(absent, b"")
            with self._lock:
                backoff.ok()
            log.info("%s: none built for version %s", self.WHAT, vk)
            return None, RETRY_S
        except (netfetch.FetchError, ValueError, OSError) as e:
            if not stale:
                log.info("%s: manifest of %s unavailable (%s: %s)", self.WHAT, vk, type(e).__name__, e)
                return None, NET_RETRY_S
            now = time.monotonic()
            with self._lock:
                netfetch.refresh_failed(log, backoff, now, f"{self.WHAT}: manifest of {vk}", e)
                wait = backoff.until - now
            return old, wait            # (the copy on disk, however old: blocks only ever get added; or "none built")

    # --- blocks ------------------------------------------------------------------------------------------------
    def block(self, vk, vkb, bx, by, fetch=True):
        """(name hash, file bytes) of block (bx, by) for version vk (verified when it was downloaded), or None: the
        manifest's name from memory or disk, else (fetch, and the manifest lists it) one download, checked whole
        before it is kept. fetch False: nothing fetched, the manifest as last read (else the newest copy on disk)."""
        k = (vk, bx, by)
        if fetch:
            blocks = self.manifest(vk)
            want = blocks.get((bx, by)) if blocks else None
            if want is None:
                if blocks:              # (this version is served, this block not built: the builder may be asked)
                    self._unbuilt(vk, bx, by)
                return None
        else:
            blocks = self.known_manifest(vk)
            want = blocks.get((bx, by)) if blocks else None
        with self._lock:
            got = self._mem.get(k)
            if got is not None and (want is None or got[0] == want):
                self._mem.move_to_end(k)
                return got
        if want is None:
            loc = self._local(vk, bx, by)
            if loc is None:
                return None
            want, path = loc
        else:
            path = self.block_path(vk, bx, by, want)
        b = _read(path)
        if b is None and fetch:
            b = self._download(vk, vkb, bx, by, want, path)
        if b is None:
            return None
        got = (want, b)
        with self._lock:
            self._mem[k] = got
            while len(self._mem) > MEM_BLOCKS:
                self._mem.popitem(last=False)
        return got

    def _unbuilt(self, vk, bx, by):
        ask_build(self.cache_dir, vk, bx, by)

    def _download(self, vk, vkb, bx, by, h, path):
        k = (vk, bx, by)
        with self._lock:
            t = self._failed.get(k)
            if t is not None and time.monotonic() - t < RETRY_S:
                return None
            ev = self._inflight.get(k)
            mine = ev is None
            if mine:
                ev = self._inflight[k] = threading.Event()
        if not mine:
            ev.wait(FETCH_WAIT_S)
            return _read(path)
        try:
            import xproc
            os.makedirs(os.path.dirname(path), exist_ok=True)
            got, own = xproc.once(path + ".lock", lambda: _read(path), FETCH_WAIT_S)
            if got is not None:
                return got
            try:
                return self._fetch(vk, vkb, bx, by, h, path)
            finally:
                if own:
                    xproc.release(path + ".lock")
        finally:
            with self._lock:
                self._inflight.pop(k, None)
            ev.set()

    def _fetch(self, vk, vkb, bx, by, h, path, kind="demand"):
        t0 = time.perf_counter()
        try:
            body = self.fetcher.get(self.url(vk, f"{BLOCK_Z}/{bx}/{by}.{h}.{self.EXT}"), kind=kind,
                                    lane=self.LANE).body
            if len(body) > MAX_BLOCK_BYTES:
                raise ValueError(f"{len(body)} bytes")
            if hashlib.sha256(body).hexdigest()[:HASH_HEX] != h:
                raise ValueError("not the file its name holds")
            fast._ef.dec_verify_block(body, BLOCK_Z, bx, by, vkb, pubkeys(), **self._dkw)
        except (netfetch.FetchError, ValueError) as e:
            bad = isinstance(e, ValueError)
            if bad:
                self._count("bad")
            log.info("%s: block %s/%s of %s %s (%s: %s): made here", self.WHAT, bx, by, vk,
                     "rejected" if bad else "unavailable", type(e).__name__, e)
            with self._lock:
                self._failed[(vk, bx, by)] = time.monotonic() - (0 if bad else RETRY_S - NET_RETRY_S)
            if jobtrace.ON:     # (BNGE_JOBTRACE: refused (signature, hash, size) or unavailable; its cells' reason)
                jobtrace.lz_block(self.WHAT, vk, bx, by, e)
            return None
        _write(path, body)
        old = os.path.dirname(path)     # (the block's older copies: a rebuild's new name replaces them)
        for n in os.listdir(old):
            if n.startswith(f"{by}.") and n.endswith(f".{self.EXT}") and n != os.path.basename(path):
                try:
                    os.remove(os.path.join(old, n))
                except OSError:
                    pass
        dt = time.perf_counter() - t0
        with self._lock:
            self.stats["fetched"] += 1
            self.stats["bytes"] += len(body)
            self.stats["fetch_s"] += dt
        if jobtrace.ON:
            jobtrace.lz_block(self.WHAT, vk, bx, by, None, len(body), dt)
        log.info("%s: block %s/%s of %s: %.0f KB in %.2f s", self.WHAT, bx, by, vk, len(body) / 1e3, dt)
        return body

    def keys(self, vk, bx, by, got):
        k = (vk, bx, by, got[0])
        with self._lock:
            ks = self._keys.get(k)
        if ks is None:
            ks = frozenset(fast._ef.dec_block_info(got[1], **self._dkw)[4])
            with self._lock:
                self._keys[k] = ks
        return ks

    # --- the weekly slices -------------------------------------------------------------------------------------
    def dep(self, vk, bx, by, got, cell, r, fetch=True, pick=None):
        """The digest of cell's ring r of weekly slices as this server's shards have them (its items' "@" part), or
        None (a ring cell's way ids not in the block, a shard not to be had: no item matches then). pick: the asking
        layer's answers ({name: shard}, slice_digest's), for cell's own slice only."""
        sources = self.sources()
        if sources is None:
            return None
        osm = None
        if sources.get("osmtags") is not None:
            # (tq557: the OSM road tags of a mutable source, Layercake's file or none, or of a build not known yet,
            # never match an item: refused before any memo)
            t = sources["osmtags"]
            osm = t.build(network=fetch) if hasattr(t, "build") else t.known()
            if not immutable_osm(osm):
                return None
        on = tuple(sources.get(n) is not None for n in ("rails", "lanes", "osmtags"))
        ks = self.keys(vk, bx, by, got)
        out = []
        for c in ring(cell, r):
            wk = ways_key(c)
            if wk not in ks:
                return None
            try:
                ids, marker = fast._ef.dec_ways_parse(fast._ef.dec_block_item(got[1], wk))
            except (ValueError, TypeError):
                return None
            if not marker:
                # (a list cell: its slice read every time, through its join's route; never memoized)
                own = tuple(int(v) for v in c) == tuple(int(v) for v in cell)
                vp = self._verify_pick(sources, c, fetch) if self._verify is not None else None
                d = slice_digest(sources, c, ids, fetch, pick=vp if vp is not None else pick if own else None)
                if d is None:
                    return None
                out.append((c, d))
                continue
            mk = (vk, got[0], c, osm, on)       # (a join-free cell: of the immutable OSM build only)
            with self._lock:
                d = self._slices.get(mk)
            if d is None:
                d = slice_digest(sources, c, [], fetch, joinfree=True)
                if d is None:
                    return None
                if fetch:                       # (fetch False seeds nothing)
                    with self._lock:
                        if len(self._slices) > 4096:
                            self._slices.clear()
                        self._slices[mk] = d
            out.append((c, d))
        return dep_digest(out)

    def item(self, versions, cell, key, r, fetch=True):
        """The raw bytes of item key (its base: no digest) of cell for these versions and this server's weekly
        slices, or None."""
        vv = vkey(versions)
        if vv is None:
            return None
        bx, by = block_of(cell)
        got = self.block(vv[0], vv[1], bx, by, fetch)
        if got is None:
            self._count("misses")
            return None
        d = self.dep(vv[0], bx, by, got, cell, r, fetch)
        ks = self.keys(vv[0], bx, by, got)
        if d is None or f"{key}@{d}" not in ks:
            if d is not None and any(base_key(k) == key for k in ks):
                self._count("stale")        # (built with other weekly tags in its ring: planned here)
            self._count("misses")
            return None
        try:
            data = fast._ef.dec_block_item(got[1], f"{key}@{d}")
        except ValueError as e:         # (a damaged file on disk: dropped, planned here)
            log.warning("decisions: block %s/%s of %s: %s", bx, by, vv[0], e)
            self._drop(vv[0], bx, by, got[0])
            return None
        self._count("hits" if data is not None else "misses")
        return data

    def island(self, vk, bx, by, got, cell):
        """Is cell's ring (RING_FACTS) an island (tq557 D3 S2): every cell of it but cell has its way ids in the block
        and they parse to the join-free marker? Missing record, parse error: False. Memoized by (vk, block, cell)."""
        cell = tuple(int(v) for v in cell)
        mk = (vk, got[0], cell)
        memo = self.__dict__.setdefault("_island", {})
        with self._lock:
            hit = memo.get(mk)
        if hit is not None:
            return hit
        ks = self.keys(vk, bx, by, got)
        ok = True
        for c in ring(cell, RING_FACTS):
            if tuple(int(v) for v in c) == cell:
                continue
            wk = ways_key(c)
            if wk not in ks:
                ok = False
                break
            try:
                if not fast._ef.dec_ways_parse(fast._ef.dec_block_item(got[1], wk))[1]:
                    ok = False
                    break
            except (ValueError, TypeError):
                ok = False
                break
        with self._lock:
            if len(memo) > 4096:
                memo.clear()
            memo[mk] = ok
        return ok

    def _evidence(self, versions, cell, feats, own_list, fetch):
        """(miss reason, None) or (None, pick): what layer feats' evidence vouches for (tq557 D3 S3-S5), the answers
        its joins read as slice_digest's pick. Asks each dataset on one route question; reads no layer."""
        import mapcells
        fd = getattr(feats, "__dict__", None) if feats is not None else None
        if fd is None or "_bnge_fallback" in fd:
            return "noev", None
        ev = fd.get("_bnge_joinev")
        if not isinstance(ev, dict):
            return "noev", None
        sources = self.sources()
        if sources is None:
            return "unavailable", None
        if sources.get("osmtags") is not None:
            t = sources["osmtags"]
            osm = t.build(network=fetch) if hasattr(t, "build") else t.known()
            if not immutable_osm(osm) or ev.get("osm") != [("joined", osm)]:
                return "osm", None
            if "_osm_built" in fd and fd["_osm_built"] != osm:
                return "osm", None
        ctx = fd.get("_bnge_ctx")
        if not isinstance(ctx, tuple):
            return "ctx", None
        near = {tuple(int(v) for v in c) for c in ring(cell, 1)}
        for owner, ok in ctx:
            if ok is not True or _cell_tuple(owner) not in near:
                return "ctx", None
        key = mapcells.CellKey(*(int(v) for v in cell))
        vers = json.loads(versions) if isinstance(versions, str) else dict(versions)
        pick = {}
        for name in ("rails", "lanes"):
            t = sources.get(name)
            if t is None:
                continue
            entries = ev.get(name)
            if not entries:
                return "noev", None
            if len(entries) > 1 or any(e[0] == "skipped" for e in entries):
                return "skipped", None
            e = entries[0]
            if e[0] == "joined" and len(e) == 3:
                _, route, aid = e
                if aid is None:
                    return "changed", None
                sh, via = t.of_cell_route(key, route)
                if sh is None or via != route:
                    return "route", None
                if t.answer_id(key, sh, via) != aid:
                    return "changed", None
                if aid[1] != vers.get(name):
                    return "build", None
                pick[name] = sh
            elif tuple(e) == ("none",):
                if own_list:            # (the layer read nothing of it; the answer only feeds C's slice)
                    sh = t.of_cell_route(key)[0]
                    if sh is None:
                        return "unavailable", None
                    pick[name] = sh
            else:
                return "noev", None
        return None, pick

    def facts_item(self, versions, cell, key, feats, fetch=True):
        """The raw bytes of facts item key (its base) of cell for layer feats (tq557 D3 S5): cell's ring an island
        (S2), the layer's evidence vouching for what its joins read (S3, S4), the item of the slices made from exactly
        those answers; else None (each miss counted: stats()). Reads no layer, decodes nothing. SCOPE "none" (shipped,
        tq557 iso-A): None always, counted ineligible.none, no block asked for."""
        if SCOPE != "island":
            _count("ineligible", "none")
            return None
        vv = vkey(versions)
        if vv is None:
            return None
        cell = tuple(int(v) for v in cell)
        bx, by = block_of(cell)
        got = self.block(vv[0], vv[1], bx, by, fetch)
        if got is None:
            self._count("misses")
            return None
        if not self.island(vv[0], bx, by, got, cell):
            _count("ineligible", "not_island")
            self._count("misses")
            return None
        _count("eligible")
        ks = self.keys(vv[0], bx, by, got)

        def miss(why):
            _count("miss", why)
            self._count("misses")
            return None
        wk = ways_key(cell)
        if wk not in ks:
            return miss("absent")
        try:
            own_list = not fast._ef.dec_ways_parse(fast._ef.dec_block_item(got[1], wk))[1]
        except (ValueError, TypeError):
            return miss("absent")
        why, pick = self._evidence(versions, cell, feats, own_list, fetch)
        if why is not None:
            return miss(why)
        d = self.dep(vv[0], bx, by, got, cell, RING_FACTS, fetch, pick=pick)
        if d is None:
            return miss("unavailable")
        if f"{key}@{d}" not in ks:
            return miss("stale" if any(base_key(k) == key for k in ks) else "absent")
        try:
            data = fast._ef.dec_block_item(got[1], f"{key}@{d}")
        except ValueError as e:         # (a damaged item: forgotten in memory, the file never deleted, planned here)
            log.warning("decisions: block %s/%s of %s: %s", bx, by, vv[0], e)
            self._forget(vv[0], bx, by, got[0])
            return miss("damaged")
        if data is None:
            return miss("absent")
        _count("hits")
        self._count("hits")
        return data

    def has_item(self, versions, cell, key, r):
        """Is item key of cell in a block on this computer, for this server's weekly slices (shards in memory)?"""
        vv = vkey(versions)
        if vv is None:
            return False
        bx, by = block_of(cell)
        got = self.block(vv[0], vv[1], bx, by, fetch=False)
        if got is None:
            return False
        d = self.dep(vv[0], bx, by, got, cell, r, fetch=False)
        return d is not None and f"{key}@{d}" in self.keys(vv[0], bx, by, got)

    def _forget(self, vk, bx, by, h):
        """The block out of memory only (its file kept: a lookup never deletes, tq557 iso-A / Codex r4 P2-7)."""
        with self._lock:
            self._mem.pop((vk, bx, by), None)
            self._keys.pop((vk, bx, by, h), None)

    def _drop(self, vk, bx, by, h):
        self._forget(vk, bx, by, h)
        try:
            os.remove(self.block_path(vk, bx, by, h))
        except OSError:
            pass

    def prefetch(self, versions, cells):
        """The blocks of cells (z14 keys) downloaded now when built (a teleport's ring: before planning asks)."""
        vv = vkey(versions)
        if vv is None:
            return 0
        n = 0
        for bx, by in sorted({block_of(c) for c in cells}):
            if self.block(vv[0], vv[1], bx, by) is not None:
                n += 1
        return n


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


# --- on-demand builds ----------------------------------------------------------------------------------------------
# A block of a served version that is not built yet: the project's collector service is told (POST {"v": 1, "vkey",
# "block": [x, y]}: a ~60 km2 square, nothing about the player) so the builder adds it after the popular places, at
# most once per block per REQUEST_GAP_S per machine and MAX_REQUESTS_PER_HOUR per process; only with the player's
# anonymous statistics on (aerialpacks.consent: the welcome page's choice) and the switch's "request": true
# (BNGE_DECISIONS_REQUEST=on; earthd sets it). The collector's endpoint is not deployed yet.
REQUEST_URL = os.environ.get("BNGE_DECISIONS_REQUEST_URL", "https://earth.tgforever.net/decisions/request")
REQUEST_GAP_S = 6 * 3600.0
MAX_REQUESTS_PER_HOUR = 6
_asked = []
_ask_lock = threading.Lock()


def ask_build(cache_dir, vk, bx, by):
    """Ask for block (bx, by) of version vk to be built (in the background); True when a request was sent off."""
    if os.environ.get("BNGE_DECISIONS_REQUEST", "").lower() != "on" or not REQUEST_URL or REQUEST_URL == "off":
        return False
    import aerialpacks
    if not aerialpacks.consent():
        return False
    marker = os.path.join(cache_dir, SUBDIR, "asked", f"{vk}_{bx}_{by}")
    now = time.time()
    with _ask_lock:
        try:
            if now - os.path.getmtime(marker) < REQUEST_GAP_S:
                return False
        except OSError:
            pass
        _asked[:] = [t for t in _asked if now - t < 3600.0]
        if len(_asked) >= MAX_REQUESTS_PER_HOUR:
            return False
        _asked.append(now)
        try:
            _write(marker, b"")
        except OSError:
            return False

    def post():
        import urllib.request
        body = json.dumps({"v": 1, "vkey": vk, "block": [int(bx), int(by)]}, separators=(",", ":")).encode()
        req = urllib.request.Request(REQUEST_URL, body, {"Content-Type": "application/json",
                                                         "User-Agent": "BeamNG.Earth"})
        try:
            with urllib.request.urlopen(req, timeout=8.0, context=netfetch.windows_ssl_context()) as r:
                r.read(4096)
            log.info("decisions: build of block %s/%s asked", bx, by)
        except Exception as e:
            log.info("decisions: build request for block %s/%s failed (%s: %s)", bx, by, type(e).__name__, e)
    threading.Thread(target=post, name="decisions-ask", daemon=True).start()
    return True


_STORES = {}
_STORES_LOCK = threading.Lock()


def store_for(cache_dir):
    with _STORES_LOCK:
        s = _STORES.get(cache_dir)
        if s is None:
            s = _STORES[cache_dir] = Store(cache_dir)
        return s


# --- the hooks (roads._facts_baked) ---------------------------------------------------------------------------------
# tq557 D3 S1: what the archive may serve. "none": nothing (plans never, facts not); "island" (commit 3): the facts of
# a cell whose ring is an island, for a layer whose joins are evidenced. Shipped "none" (tq557 iso-A, the user's
# decision: the archive influences no player product; the island code kept, reached by tests' override only).
SCOPE = "none"

_STATS_LOCK = threading.Lock()


def _zero_stats():
    return {"eligible": 0, "hits": 0, "miss": {},
            "ineligible": {"none": 0, "not_island": 0, "plans_local": 0, "hk": 0}}


_STATS = _zero_stats()


_N = [0]                    # (questions counted: the BNGE_DEC_STATS line at 1, 2, 4, ...)


class IdentityChanged(ValueError):
    """client-check (Store(verify=True)): a cell's weekly answer not the one an earlier lookup of the walk read."""


class AnswerUnverified(IdentityChanged):
    """client-check (Store(verify=True)): a cell's weekly answer that cannot be verified (unavailable, unidentified,
    a memory-only question): a failure, never a pass (Codex r4 P2-5)."""


def _count(group, why=None):
    with _STATS_LOCK:
        if why is None:
            _STATS[group] += 1
        else:
            _STATS[group][why] = _STATS[group].get(why, 0) + 1
        _N[0] += 1
        n = _N[0]
    if STATS_ON and not n & (n - 1):
        log.info("decstats-at %d %s", n, json.dumps(stats_doc(), sort_keys=True))


def note_ineligible(why):
    """A question the archive is not asked (counted, S10): "plans_local" (PlanCache._baked: plans are made here),
    "hk" (roads._facts_baked: Hong Kong's cells)."""
    _count("ineligible", why)


def stats():
    """This process's archive counters (S10): {"eligible": island lookups, "hits", "miss": {reason: n} (noev, osm,
    ctx, skipped, changed, route, build, unavailable, stale, absent, damaged), "ineligible": {none: SCOPE "none",
    not_island, plans_local, hk},
    "blocks", "bytes": the blocks fetched (its Stores')}."""
    with _STATS_LOCK:
        out = {g: dict(v) if isinstance(v, dict) else v for g, v in _STATS.items()}
    with _STORES_LOCK:
        stores = list(_STORES.values())
    out["blocks"] = sum(s.stats.get("fetched", 0) for s in stores)
    out["bytes"] = sum(s.stats.get("bytes", 0) for s in stores)
    return out


def stats_doc():
    """S10's counters in one JSON document: decisions (stats()), facts_made (roads), decode (mapdata), tokens
    (railtags: the CIP slices' tokens made, their s), each None where its module is not loaded; the process's CPU-s."""
    import sys
    doc = {"pid": os.getpid(), "decisions": stats()}
    for name, mod, fn in (("facts_made", "roads", "facts_made"), ("decode", "mapdata", "decode_stats"),
                          ("tokens", "railtags", "token_stats")):
        f = getattr(sys.modules.get(mod), fn, None)
        doc[name] = f() if f is not None else None
    t = os.times()
    doc["cpu_s"] = round(t.user + t.system, 3)
    return doc


def _stats_log():
    """BNGE_DEC_STATS=1: the line at the process's exit (as BNGE_FACTS_LOG's ranges counts)."""
    log.warning("decstats %s", json.dumps(stats_doc(), sort_keys=True))


if STATS_ON:
    import atexit
    atexit.register(_stats_log)


def reset_stats():
    """The counters back to zero (tests: a new process)."""
    global _STATS
    with _STATS_LOCK:
        _STATS = _zero_stats()
        _N[0] = 0


def plans(cache_dir, signature, cell, versions, fetch=True):
    """None: plans are never taken from an archive (tq557 D3 S1; the builder still keeps them in its blocks). The
    plan cache asks no archive: its questions are counted there (PlanCache._baked: ineligible.plans_local)."""
    return None


def has_plans(cache_dir, signature, cell, versions):
    """False: no plans are ever taken from an archive (plans())."""
    return False


def facts(cache_dir, feats, cid, kind, extra, fetch=True):
    """A shared archive's facts (JSON bytes) for layer feats of cell id cid (cell, layer, versions JSON), or None:
    always None in SCOPE "none"; in "island", Store.facts_item's (tq557 D3 S2-S5)."""
    if not enabled() or not cache_dir or cid is None:
        return None
    if SCOPE != "island":
        _count("ineligible", "none")
        return None
    try:
        cell = _cell_tuple(cid[0])
        if len(cell) != 3 or cell[0] != CELL_Z:
            return None
        return store_for(cache_dir).facts_item(cid[2], cell, facts_key(cid[1], kind, extra, cid[0]), feats, fetch)
    except Exception as e:
        log.info("decisions: facts of %s: %s: %s", cid[0] if cid else None, type(e).__name__, e)
        return None


def region_block(cache_dir, versions, bx, by, kind="predownload"):
    """One z12 block of a saved area (areas.py's "dec" steps) on disk and pinned; nothing to do when none is built
    for this version. RuntimeError when it is built but could not be had (the area's next pass tries again)."""
    s = store_for(cache_dir)
    vv = vkey(versions)
    if vv is None:
        raise RuntimeError("the map data's versions are not known yet")
    pin(cache_dir, vv[0], (bx, by, bx, by))
    blocks = s.manifest(vv[0])
    if not blocks or (bx, by) not in blocks:
        return False
    path = s.block_path(vv[0], bx, by, blocks[(bx, by)])
    if os.path.exists(path):
        return True
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if s._fetch(vv[0], vv[1], bx, by, blocks[(bx, by)], path, kind=kind) is None:
        raise RuntimeError(f"decision block {bx}/{by} not had")
    return True


def region_block_present(cache_dir, versions, bx, by):
    """Is a saved area's block on disk, or known not to be built for this version (nothing to download)?"""
    s = store_for(cache_dir)
    vv = vkey(versions)
    if vv is None:
        return False
    blocks = s.manifest(vv[0])
    if blocks is None or (bx, by) not in blocks:
        return blocks is not None
    return os.path.exists(s.block_path(vv[0], bx, by, blocks[(bx, by)]))


def prefetch_near(cache_dir, versions, lat, lon, radius_m=2500.0):
    """The built blocks within radius_m of (lat, lon) downloaded (earthd: a teleport's first cells), count of blocks."""
    if not enabled() or not cache_dir:
        return 0
    import math
    import mapcells
    dlat = radius_m / 110540.0
    dlon = radius_m / (111320.0 * max(0.05, math.cos(math.radians(lat))))  # det-ok: which blocks to fetch early, no output
    try:
        cells = mapcells.cells_for_bbox(lat - dlat, lon - dlon, lat + dlat, lon + dlon, z=CELL_Z)
        return store_for(cache_dir).prefetch(versions, [(c.z, c.x, c.y) for c in cells])
    except Exception as e:
        log.info("decisions: prefetch near %.4f,%.4f: %s: %s", lat, lon, type(e).__name__, e)
        return 0


# --- pins and pruning ----------------------------------------------------------------------------------------------
def pin(cache_dir, vk, rect):
    path = os.path.join(cache_dir, SUBDIR, PINS)
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        doc = {}
    rects = doc.setdefault(vk, [])
    if list(rect) not in rects:
        rects.append([int(v) for v in rect])
        _write(path, json.dumps(doc).encode())


_PIN_MEMO = {}


def _pins(cache_root):
    """{vkey: [(x0, y0, x1, y1)]} of the downloaded regions (memoised on the file's stamp), or None."""
    path = os.path.join(cache_root, SUBDIR, PINS)
    try:
        st = os.stat(path)
    except OSError:
        return None
    memo = _PIN_MEMO.get(path)
    if memo is None or memo[0] != (st.st_mtime_ns, st.st_size):
        try:
            with open(path, encoding="utf-8") as f:
                doc = {k: [tuple(int(v) for v in r) for r in rs] for k, rs in json.load(f).items()}
        except (OSError, ValueError, TypeError, AttributeError):
            doc = {}
        memo = _PIN_MEMO[path] = ((st.st_mtime_ns, st.st_size), doc)
    return memo[1] or None


def pinned_keys(cache_root, keys):
    """[bool] per cache key ("decisions/d2/<vkey>/12/<x>/<y>.<h>.bngd"): a block of a downloaded region, or a pinned
    version's manifest. None when nothing is pinned (cache.Cache._unpinned)."""
    pins = _pins(cache_root)
    if not pins:
        return None
    out = []
    for k in keys:
        bits = k.split("/")
        if k == f"{SUBDIR}/{PINS}":
            out.append(True)
        elif len(bits) < 3 or bits[0] != SUBDIR or bits[2] not in pins:
            out.append(False)
        elif len(bits) == 6 and bits[3] == str(BLOCK_Z):
            try:
                x, y = int(bits[4]), int(bits[5].split(".", 1)[0])
            except ValueError:
                out.append(False)
                continue
            out.append(any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in pins[bits[2]]))
        else:
            out.append(True)
    return out


def prune(cache_dir, current=None, keep_s=86400.0):
    """Other versions' folders untouched for keep_s removed (pinned versions kept: a downloaded region stays until the
    player removes it). current: this server's vkey, never removed."""
    root = os.path.join(cache_dir, SUBDIR, f"d{FORMAT}")
    for f in range(1, FORMAT):          # (an older layout's folders: never read again)
        shutil.rmtree(os.path.join(cache_dir, SUBDIR, f"d{f}"), ignore_errors=True)
    try:
        with open(os.path.join(cache_dir, SUBDIR, PINS), encoding="utf-8") as f:
            pinned = set(json.load(f))
    except (OSError, ValueError):
        pinned = set()
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    n = 0
    for vk in names:
        p = os.path.join(root, vk)
        if vk == current or vk in pinned:
            continue
        try:
            if time.time() - os.path.getmtime(p) < keep_s:
                continue
            shutil.rmtree(p)
            n += 1
        except OSError:
            pass
    return n
