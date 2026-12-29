#!/usr/bin/env python3
"""build.py: the corpus's road plans and cell facts, made again from the inputs alone (plancmp.py, factcmp.py).

    python3 tools/portcheck/build.py --cache CORPUS_CACHE --out OUT [--places a,b] [--server-dir TREE/server] [--online]

For every corpus place (corpus.json) its map cells within plan_half_m of the point are planned in a process set up
as the server's road processes are (blockworker.init: grading, measured widths, surfaces, sea, airports, gas
stations: the players' signature), and each cell's roads get their facts (level ranges, specs both hands, with and
without measured widths), as tools/bake_area.py makes them. Nothing kept is read: the revisit cache's items, decision
archives and baked packs are bypassed, so a tree's own code makes every plan and fact.

Written: OUT/plans/<place>/<z>_<x>_<y>.npz (the plan cache's own file, as the server's processes share it) and
index.json ({cell: {"complete": ...}}: a plan made short of an input is marked so); OUT/facts/<place>/<kind>_<z>_<x>_<y>
_<extra hash>.json ({kind, cell, extra, versions, data}). OUT/build-<place>.log: the run's warnings.

--online fills the corpus cache once. Offline builds use a temporary work copy in the output's staging directory.
See pcommon.py. One week: the weekly datasets' builds (OSM road tags, rails, lanes ...) are the pins in the corpus
(pagesdata/<dataset>/manifest.json), read by every offline build. A server refreshes a pin older than a day in the
background for its next start, which gave the places of one fill different weeks (2026-12-29: fells_point's tags of
11-27, every later place's of 12-27: offline fells_point had none of its week); a fill now puts the pins back after each
place (keep_pins), also when it is stopped. They are noted in the corpus while it runs (PINS_NOTE): the next build of a
corpus whose fill was killed puts them back first. --new-week: the pins removed first, so the whole fill takes the
builds published now (stopped or killed before its end: the old week's again). A fill waits FILL_LIDAR_WAIT_S for a
cell's lidar (live: 8 s, then the rule: phoenix_i10 stayed short of it).

Exit: 0 made; 1 something failed (or conflicts); 4 (INCOMPLETE) offline, and every failed place failed only for want of
an input the corpus lacks (or the tree now reads, e.g. a wider ring of cells): fill the corpus again (--online). The
place's line says "corpus incomplete". Only when the offline fetcher refused an input a build waited on and no short
result came of another exception (Misses): a plan short for any other reason is a failure. The other places are made as
always, to be compared. (--fanout: the last process's misses only; a cell's process's miss is a failure.)

A tree with an isolation epoch (revisit.ISO_TAG, tq557 iso-F) reads RoadZ's lidar answer files under
roadz/v<N>/<dem>/<ISO_TAG>/; a corpus filled before it holds them at roadz/v<N>/<dem>/ (corpus2: the US cities'
cells), and offline nothing can measure them again. The work copy (never the corpus) gets those answers under the
tree's folder too, where the tree has none of its own (carry_presalt_lidar), so both trees read the same inputs.

--stage-share off: the road stages each process's own, as players have them (earthd's startup gate turns them off
unless BNE_STAGE_SHARE / BNE_FIRST_FANOUT say "on"); default: as the environment says (plancache: on).

--fanout forward|reverse|parallel (offline, stage sharing off; tq510 sec. 4): the first block's fan-out
(earthd.Server.plan_first): each of the place's plan_cells planned as blockworker.plan_first plans it, in a FRESH
process of its own, all of them sharing one run plan folder (BNGE_PLAN_RUN); forward / reverse: one after another in
the corpus's order or reversed; parallel: all at once (at most --jobs). Then a fresh process plans the rest of the
place (Grader.prepare, the block's process: the fan-out's cells read from disk) and makes the facts, in the
schedule's order. The same OUT layout (plancmp / factcmp against a one-process --stage-share off build); index.json's
"fanout" holds each process's pid and times, the cells each stored and every plan or fact two processes made
differently ("conflicts": a nonzero exit).

--revisit live (with --fanout): the revisit cache is read and written as players have it (the work copy's, emptied
before each place), not bypassed; the plans each process read from it are outputs too (index "kept"). Baked packs and
decision archives stay off.

--warm all|replan (with --fanout; revisit live; tq420 FINAL "again with warm revisit"): each place's schedule runs twice
on the same work copy: a first pass fills the revisit cache (published as OUT/warm1: a cold build with the cache live),
then a second pass in a fresh run plan folder reads it (published as OUT). all: everything the first pass kept is
read (the fan-out's cells are skipped as plan_first skips a kept cell; the plans and facts are the ones served); replan:
the first pass's plans of the place's plan_cells are hidden from the second (the fan-out plans them again with every
other kept item warm: kept facts, the neighbours' plans from the cache).

--script LAYER:short|roads:ttl[:SECONDS] (with --fanout; revisit live; the C1 / slice C path): the first read of LAYER
of one cell (--script-cell: an index into the place's plan_cells) in the whole run, by any process, answers a stand-in: the
layer's coordinates moved ~1 m (other data, as a parquet cell standing in for the tiles' differs), with short: the
server's stand-in mark (_bnge_fallback) and revisit.fault(here=True) in the reader's thread, as mapdata._cell_collect
says a stand-in; ttl (roads only; tq510 S5-b): inside the cell's first roads decode of the run, its OSM tag read
(_osm_join) answers the moved features and says revisit.expires(now + SECONDS) in the decode's thread (an answer that
holds for a while, where a future expiring source would say it: no roads source says one today), so the server's own
decode decides what is kept of it. Plans stored short are then planned again as the late pool does
(blockworker.late_plan in a fresh process of the late run, at most RETRY_ROUNDS rounds), before the place's last
process. The outputs must be the clean ones: any plan or fact that
differs from a clean build, a short plan left, two complete versions of a plan that differ, the scripted cell's plan
stored complete by the process whose read was scripted ("kept short"), or a script that fired in no process of the
place ("script did not fire": an unexercised guard, never a green one) is a finding. ttl fires only in a decode the run
makes, never on the decoded roads kept on disk (roadlayercache: <cache>/mapdata-mirror/.../*.dec): before each place
they are removed from the work copy (made again from the layer files, the store still live). --warm all with ttl is
refused: pass 2's plan-cell processes skip their kept plans, so the hook fires in the place's last process, whose own
second read still gets the marked layer (served STAND_IN_S) with no late retry after it: the place fails on "missing
or provisional road input", no guard result (seen on fells_point, 2026-12-11). (A layer kept clean although made on
a TTL answer is kept by every process alike: such a difference shows in plancmp / factcmp only, not as a conflict.
Before S5-b the ttl hook swapped the layer after _cell_collect and said expires in the reader's thread, outside any
decode: no layer-level fix could see it, the stand-in object carried no mark.)

--tiles K=N (opt-in, one-process, offline; tq516 slice 1; geocmp.py): after a place's facts, in the same process, the
N z17 road geotiles nearest the place's point (tile centres, from the 5x5 round its own tile; ties by key) get their
served content built as the road-tile pool builds it (blockworker.roads_geo, content only: skin off, the place's
point the anchor, left_hand / mph off, buildings and gas stations on, the probe's and tests/roadgeo_content.py's
call) into OUT/tiles/<place>/ (rg_<key>.json, rg_<key>_<what>.cdae, rg_<key>.skin.pkl) with index.json:
{v: 2, place, build, k, order, tiles: {key: {outcome, miss, error, complete, why_not, faults, files: {name: sha1}, n,
surface_until, leaks, offline, seconds}}, unnamed, network, beside, env}. outcome: "built" (content and the mandatory
files MANDATORY_FILES), "miss" (the one expected no-files tile: a DEM tile the corpus lacks, dem.DemUnavailable;
miss = {kind, reason, miss_key}: reason redacted for display, miss_key the sha1 of kind and the raw reason, the
miss's identity: misses of one logical tile that asked different URLs differ; the raw text is never kept) or
"failed" (any other exception, no content, a mandatory file missing, files left by a miss: error says which;
geocmp: a finding even on both sides). build: the build's token (build() makes one per place build), also in
OUT/plans/<place>/index.json: geocmp counts tiles only from the build that published the OUT's plans, and a rebuild
without --tiles removes OUT/tiles/<place>. unnamed: files in the folder no tile names. The child runs with TILE_ENV
(3dmr and the NYC shards off: they download whatever --offline says; revisit sites on, so why_not names them) and a
socket guard over Python sockets / resolver only (socket connect / connect_ex, getaddrinfo, gethostbyname,
create_connection; AF_UNIX passes): such an attempt raises and is recorded in "network" (geocmp: a finding); UDP sends,
native (Rust) networking and other processes are not seen. URLs recorded (offline refusals, errors, misses, why_not)
keep scheme://hostname only (sanitize_text: a URL runs to the next white space; no userinfo, port, path, query or
fragment). Normalised: the skin inputs'
surface_until (a wall-clock expiry) is kept as "set" / "unset" only; any temp folder name in a file's bytes
(TEMP_MARKS) is listed in "leaks" (geocmp: a finding). A tile that fails is recorded and the next built.
Short tiles (an input the corpus lacks: e.g. ESA WorldCover, so the surface classes are the offline stand-in's) are
expected offline: their bytes are still stable and compared between two trees (a regression guard, not a truth check).
"""
import argparse
import collections
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcommon  # noqa: E402

INCOMPLETE = 4              # exit code: offline, inputs missing in the corpus and nothing else wrong
FILL_LIDAR_WAIT_S = 900     # --online: s a cell's lidar is waited for (roadz.LIDAR_GAPS_WAIT_S)
PASSES = 2                  # (online: cells short of a download planned again in a second pass)
RETRY_ROUNDS = 2            # (--script: rounds of late-pool retries of the plans stored short)
SHIFT_DEG = 1e-5            # (--script: the stand-in's coordinates moved, ~1 m)
SHIFT_M = 1.0
# (the stand-in keeps the layer's identity and hooks, never the real layer's memos)
STAND_IN_KEYS = ("_bnge_cell", "_bnge_gradesep", "_bnge_joins", "_bnge_neighbours")
TILES_MAX = 25              # (--tiles K: from the 5x5 tiles round the place's own)
# (--tiles: switches whose downloads ignore --offline (threedmr urllib, nycshards' online Fetcher) off; fault sites named)
TILE_ENV = {"BNE_3DMR": "off", "BNE_NYC_TANKS": "off", "BNE_NYC_MASSING": "off", "BNGE_REVISIT_SITES": "1"}
# (--tiles: temp folder names that must never reach a served file's bytes: _geo_content's private folder,
# _write_geo_content's aside folder, the build's staging folder)
TEMP_MARKS = (b".roadsg-", b".rg_g", b".portcheck-build-", b"bnge-rskin-")
# (--tiles: a built geotile's files that must exist: its content json and its skin inputs, blockworker.geo_names)
MANDATORY_FILES = ("rg_{key}.json", "rg_{key}.skin.pkl")
ERROR_CHARS = 300
URL_RE = None


REDACTED_URL = "<redacted>"
HOST_RE = r"(?:[a-z0-9.-]+|\[[0-9a-f:.]+\])"


def sanitize_url(url):
    """scheme://hostname of url only (no userinfo, port, path, params, query or fragment). The text between "://" and
    the first "/" (the authority as written) must be a plain [userinfo@]host[:port]: a ';', '#', '?' or backslash in
    it (a malformed URL no client would read as intended), a host outside [a-z0-9.-] (or a bracketed IP) or a bad
    port gives scheme://<redacted>, so nothing of the original text leaks."""
    import re
    scheme, sep, rest = str(url).partition("://")
    scheme = scheme.lower()
    if not sep or not re.fullmatch(r"[a-z][a-z0-9+.-]*", scheme):
        return REDACTED_URL
    head = rest.split("/", 1)[0]
    hostport = head.rpartition("@")[2]
    if re.search(r"[;#?\\\s]", head):
        return f"{scheme}://{REDACTED_URL}"
    m = re.fullmatch(rf"({HOST_RE})(?::[0-9]*)?", hostport.lower())
    return f"{scheme}://{m.group(1)}" if m and m.group(1) else f"{scheme}://{REDACTED_URL}"


def sanitize_text(text):
    """text with every URL in it, from its scheme to the next white space (whatever punctuation it holds: the
    punctuation that follows it is dropped too), reduced to sanitize_url's scheme://hostname."""
    import re
    global URL_RE
    URL_RE = URL_RE or re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S*")
    return URL_RE.sub(lambda m: sanitize_url(m.group(0)), str(text))


def sha1(data):
    return hashlib.sha1(data).hexdigest()


def miss_record(ex):
    """A miss's index entry {kind, reason, miss_key}: reason the display text (sanitize_text: URLs as
    scheme://hostname), miss_key the sha1 of kind and the raw reason, so two misses that asked different URLs differ
    (geocmp compares kind and miss_key); the raw text itself is never kept."""
    kind = type(ex).__name__
    return {"kind": kind, "reason": sanitize_text(ex)[:ERROR_CHARS - len(kind) - 2],
            "miss_key": sha1(f"{kind}\n{ex}".encode("utf-8", "surrogatepass"))}


def parse_tiles(spec):
    """--tiles K=N (or N): N, 1 to TILES_MAX."""
    s = str(spec)
    s = s[2:] if s.startswith("K=") else s
    if not s.isdigit() or not 1 <= int(s) <= TILES_MAX:
        raise ValueError(f"--tiles {spec!r}: K=N, N from 1 to {TILES_MAX}")
    return int(s)


def nearest_tiles(gx, gy, k, dist):
    """The k tiles of the 5x5 round (gx, gy) nearest by dist(x, y) (ties: by (x, y)), nearest first."""
    cands = [(gx + dx, gy + dy) for dx in range(-2, 3) for dy in range(-2, 3)]
    return sorted(cands, key=lambda t: (dist(*t), t))[:k]


def normalise_skin(path):
    """A geotile's skin inputs (rg_<key>.skin.pkl, written by this process): a surface_until (a wall-clock expiry) kept
    as "set" only, the file written again; "set" or "unset" (then the bytes as written)."""
    import pickle
    with open(path, "rb") as f:
        obj = pickle.loads(f.read())
    if not isinstance(obj, dict) or obj.get("surface_until") is None:
        return "unset"
    obj["surface_until"] = "set"
    with open(path, "wb") as f:
        f.write(pickle.dumps(obj, protocol=4))
    return "set"


def unnamed_files(folder, tiles):
    """The files in folder (index.json aside) that no tile's record names, sorted."""
    named = {n for t in tiles.values() for n in (t.get("files") or {})}
    return sorted(n for n in os.listdir(folder) if n != "index.json" and n not in named)


def tile_files(folder, key, marks=TEMP_MARKS):
    """({name: sha1} of geotile key's files in folder, [names whose bytes hold any of marks])."""
    files, leaks = {}, []
    for n in sorted(os.listdir(folder)):
        if not (n.startswith(f"rg_{key}.") or n.startswith(f"rg_{key}_")) or not os.path.isfile(os.path.join(folder, n)):
            continue
        with open(os.path.join(folder, n), "rb") as f:
            data = f.read()
        files[n] = sha1(data)
        if any(m in data for m in marks):
            leaks.append(n)
    return files, leaks


def net_host(addr):
    """The host of a socket address (a (host, port ...) tuple or a host), as scheme://host's rules allow it
    (sanitize_url): a plain host name or IP, else "<redacted>"; never the port."""
    import re
    host = addr[0] if isinstance(addr, (tuple, list)) and addr else addr
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = str(host).lower() if isinstance(host, (str, int)) else ""
    return host if re.fullmatch(HOST_RE, host) else REDACTED_URL


def install_net_guard(got):
    """Python sockets / resolver only: socket connect / connect_ex, getaddrinfo, gethostbyname, create_connection in
    this process (AF_UNIX passes) raise OSError and are noted in got ("<call> <address>"). The restore function."""
    import socket
    saved = {(socket.socket, "connect"): socket.socket.connect, (socket.socket, "connect_ex"): socket.socket.connect_ex,
             (socket, "getaddrinfo"): socket.getaddrinfo, (socket, "gethostbyname"): socket.gethostbyname,
             (socket, "create_connection"): socket.create_connection}
    unix = getattr(socket, "AF_UNIX", None)

    def blocked(kind, addr):
        where = net_host(addr)      # (the host only: no port, no userinfo, no raw text)
        got.append(f"{kind} {where}"[:200])
        raise OSError(f"network blocked (portcheck --tiles): {kind} {where}")

    def connect(self, addr):
        if unix is not None and self.family == unix:
            return saved[(socket.socket, "connect")](self, addr)
        blocked("connect", addr)

    def connect_ex(self, addr):
        if unix is not None and self.family == unix:
            return saved[(socket.socket, "connect_ex")](self, addr)
        blocked("connect_ex", addr)
    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    socket.getaddrinfo = lambda host, port, *a, **k: blocked("getaddrinfo", (host, port))
    socket.gethostbyname = lambda host: blocked("gethostbyname", host)
    socket.create_connection = lambda addr, *a, **k: blocked("create_connection", addr)

    def restore():
        for (obj, name), fn in saved.items():
            setattr(obj, name, fn)
    return restore


def _offline_recorder(netfetch, seen):
    """The URLs the offline fetcher refused (netfetch.Offline), sanitized (sanitize_text: no credentials), tile numbers
    and hashes masked, noted in seen."""
    import re
    orig = netfetch.Offline.__init__

    def offline_noted(self, *a, **k):
        seen.add(re.sub(r"[0-9]+/[0-9]+/[0-9]+|[0-9a-f]{8,}", "N", sanitize_text(a[0]) if a else "")[:160])
        orig(self, *a, **k)
    netfetch.Offline.__init__ = offline_noted


def build_tiles(k, place, out_tiles, bw, revisit, frame, seen):
    """--tiles: the k geotiles nearest place's point, built into out_tiles (the module docstring): {key: record}, the
    keys in build order."""
    import dem
    import geotiles
    gx, gy = geotiles.tile_of(place["lat"], place["lon"])

    def dist(x, y):
        la, lo = geotiles.centre(x, y)
        e, n, _ = frame.geodetic_to_enu(la, lo, 0.0)
        return round(math.hypot(float(e), float(n)), 3)
    tiles = {}
    for x, y in nearest_tiles(gx, gy, k, dist):
        key = geotiles.key(x, y)
        seen.clear()
        t0 = time.time()
        rec = {"outcome": "failed", "miss": None, "error": None, "complete": False, "why_not": "", "faults": 0,
               "files": {}, "n": None, "surface_until": "unset", "leaks": [], "offline": []}
        f = None
        try:
            with revisit.scope() as f:
                got = bw.roads_geo(1, place["lat"], place["lon"], 15, x, y, 15, out_tiles, "/x", True, 0.0, True, False,
                                   False, 1 / 32, True, skin=False)
            c = got["content"]
            if c is None:
                rec["error"] = "no content (roads_geo returned None)"
            else:
                rec["outcome"], rec["n"] = "built", int(c[1])
                rec["complete"] = (c[2] or {}).get("complete", True) is not False and not (f.n or f.lidar)
        except dem.DemUnavailable as ex:    # (the expected miss: a DEM tile the corpus lacks; no files)
            rec["outcome"], rec["miss"] = "miss", miss_record(ex)
        except Exception as ex:     # (recorded, a finding; the next tile built)
            rec["error"] = sanitize_text(f"{type(ex).__name__}: {ex}")[:ERROR_CHARS]
        if f is not None:
            rec["why_not"], rec["faults"] = sanitize_text(f.why_not()), int(f.n + f.lidar)
        skin = os.path.join(out_tiles, f"rg_{key}.skin.pkl")
        if os.path.isfile(skin):
            try:
                rec["surface_until"] = normalise_skin(skin)
            except Exception as ex:
                rec["error"] = rec["error"] or sanitize_text(f"skin inputs unreadable: {type(ex).__name__}: {ex}")[:ERROR_CHARS]
        rec["files"], rec["leaks"] = tile_files(out_tiles, key)
        missing = [m.format(key=key) for m in MANDATORY_FILES if m.format(key=key) not in rec["files"]]
        if rec["outcome"] == "built" and (missing or rec["error"]):
            rec["error"] = rec["error"] or f"mandatory file missing: {', '.join(missing)}"
        elif rec["outcome"] == "miss" and rec["files"]:
            rec["error"] = f"files left by a {rec['miss']['kind']} miss: {sorted(rec['files'])[:3]}"
        if rec["error"]:
            rec["outcome"], rec["complete"] = "failed", False
        rec["offline"] = sorted(seen)[:20]
        rec["seconds"] = round(time.time() - t0, 1)
        tiles[key] = rec
    return tiles


def parse_script(spec):
    """--script LAYER:short|roads:ttl[:SECONDS] as {"layer", "mode", "ttl"}."""
    parts = spec.split(":")
    if len(parts) not in (2, 3) or parts[1] not in ("short", "ttl") or not parts[0]:
        raise ValueError(f"--script {spec!r}: LAYER:short|roads:ttl[:SECONDS]")
    if parts[1] == "ttl" and parts[0] != "roads":
        raise ValueError(f"--script {spec!r}: ttl is roads only (the OSM tag read of its decode)")
    return {"layer": parts[0], "mode": parts[1], "ttl": float(parts[2]) if len(parts) == 3 else 3600.0}


def _claim_once(path):
    """True for the one process (and thread) that makes the file at path first."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as f:
        f.write(str(os.getpid()))
    return True


def stand_in(f, mode):
    """A stand-in of decoded vector layer f: its features moved SHIFT_DEG / SHIFT_M (other data), its identity and
    hooks kept (STAND_IN_KEYS), none of f's memos; short: marked as the server marks a stand-in (_bnge_fallback)."""
    g = type(f)(f.layer, f.ids, f.kind, f.part_off, f.ring_off, f.coord_off, f.lonlat + SHIFT_DEG,
                None if f.en is None else f.en + SHIFT_M, f.own, f.clipped, dict(f.attrs), dict(f.rules))
    for k in STAND_IN_KEYS:
        if k in f.__dict__:
            g.__dict__[k] = f.__dict__[k]
    if mode == "short":
        g.__dict__["_bnge_fallback"] = time.monotonic()
    return g


def install_script(mapdata, revisit, cell, script, once, fired):
    """--script in this process. short: MapData._cell_collect (cell() and cells()) hands the first reader in the run
    (once: the run's marker file) of script["layer"] of cell a stand-in, with revisit.fault(here=True) in the reader's
    thread (as _cell_collect for a stand-in). ttl: _install_ttl. fired: filled with who and when."""
    if script["mode"] == "ttl":
        return _install_ttl(mapdata, revisit, cell, script, once, fired)
    orig = mapdata.MapData._cell_collect
    layer, mode = script["layer"], script["mode"]

    def collect(self, state):
        cd = orig(self, state)
        f = cd.layers.get(layer)
        if f is not None and "at" not in fired and str(state[0]) == cell and hasattr(f, "lonlat") and _claim_once(once):
            import threading
            cd.layers[layer] = stand_in(f, mode)
            revisit.fault(here=True)
            fired.update(at=time.time(), thread=threading.current_thread().name, features=len(f))
        return cd
    mapdata.MapData._cell_collect = collect
    return orig


def _install_ttl(mapdata, revisit, cell, script, once, fired):
    """--script roads:ttl: the first roads decode of cell in the run (once) gets its OSM road tags (MapData._osm_join,
    called by _decoded_layer only for a decode it makes) with the features moved SHIFT_DEG (other data; "moved", so the
    decode localizes them again) and revisit.expires(now + ttl) said in the decode's own thread, where a future expiring
    source would say it (no roads source says one today: revisit.expires is said only after the layer decode,
    buildings.py and blockworker.py). What is kept of the layer is then the server's decode's decision (tq510 S5-b);
    the old hook said it in the reader's thread after _cell_collect, where no layer-level fix could see it."""
    import threading
    if script["layer"] != "roads":
        raise ValueError(f"--script {script['layer']}:ttl: roads only (the OSM tag read of its decode)")
    tl = threading.local()
    orig_dec, orig_join = mapdata.MapData._decoded_layer, mapdata.MapData._osm_join

    def decoded(self, key, layer, *a, **k):
        prev = getattr(tl, "cell", None)
        tl.cell = str(key) if layer == "roads" else None
        try:
            return orig_dec(self, key, layer, *a, **k)
        finally:
            tl.cell = prev

    def join(self, key, f, *a, **k):
        f, ok, moved = orig_join(self, key, f, *a, **k)
        if (getattr(tl, "cell", None) == cell and str(key) == cell and "at" not in fired
                and getattr(f, "lonlat", None) is not None and _claim_once(once)):
            f.lonlat = f.lonlat + SHIFT_DEG     # (a new array: the decode's may be a mirror's read-only view)
            revisit.expires(time.time() + script["ttl"])
            fired.update(at=time.time(), thread=threading.current_thread().name, features=len(f), where="decode")
            moved = True
        return f, ok, moved
    mapdata.MapData._decoded_layer, mapdata.MapData._osm_join = decoded, join
    return orig_dec, orig_join


def _recording_store(orig_store, made):
    """PlanCache.store, each cell's file also noted in made (what it takes past persist is passed through)."""
    def store(self, key, plans, keeps, covers, opens, decks=None, persist=False, **kwargs):
        ok = orig_store(self, key, plans, keeps, covers, opens, decks, persist=persist, **kwargs)
        made[tuple(int(v) for v in key)] = (self._path(key), bool(persist))
        return ok
    return store


def _cell_name(key):
    return "_".join(str(int(v)) for v in key) if isinstance(key, (list, tuple)) else str(key).replace("/", "_")


class CorpusShort(RuntimeError):
    """A cell's roads are missing or provisional (offline, with an input refused: exit code INCOMPLETE; Misses)."""


class Misses:
    """Why an offline place came out short. asked: the inputs the offline fetcher refused and a build waited on
    (netfetch.Offline with its fault; a whole place has none). broken: the faults said while an exception that is no
    unreadable input was handled: an error in the tree's code is caught and answered with a short result too (roads.py:
    "except Exception: ... revisit.fault()")."""

    def __init__(self, revisit):
        import dem
        import netfetch
        import overture
        import rangeread
        self.asked, self.broken = collections.Counter(), collections.Counter()
        self.kinds = (netfetch.FetchError, dem.DemUnavailable, rangeread.RangeError, overture.OvertureError)
        lock, here = threading.Lock(), threading.local()
        orig, fault = netfetch.Offline.__init__, revisit.fault

        def offline_noted(ex, *a, **k):
            here.on = True      # (its own fault, whatever is being handled: a cache's FileNotFoundError)
            try:
                orig(ex, *a, **k)
            finally:
                here.on = False
            if ex.faulted:
                with lock:
                    self.asked[sanitize_text(str(ex))] += 1

        def fault_noted(*a, **k):
            ex = sys.exc_info()[1]
            if ex is not None and not getattr(here, "on", False) and not self.is_miss(ex):
                at = traceback.extract_tb(ex.__traceback__)[-1]
                with lock:
                    self.broken[f"{type(ex).__name__} at {os.path.basename(at.filename)}:{at.lineno}"] += 1
            return fault(*a, **k)
        for f in (offline_noted, fault_noted):      # (left out of the faults' sites, as revisit's own frames: _site)
            f.__code__ = f.__code__.replace(co_filename=revisit.__file__)
        netfetch.Offline.__init__, revisit.fault = offline_noted, fault_noted

    def is_miss(self, ex):
        while ex is not None and not isinstance(ex, self.kinds):
            ex = ex.__cause__       # (never __context__: an error made while a miss was handled is an error)
        return ex is not None

    def only(self, ex=None):
        """Is a short place (ex: what a cell raised, if it did) short for want of inputs, and of nothing else?"""
        return bool(self.asked) and not self.broken and (ex is None or isinstance(ex, CorpusShort) or self.is_miss(ex))

    def note(self):
        if self.broken:
            return "errors in the code: " + ", ".join(f"{k} x{n}" for k, n in self.broken.most_common(3))
        if self.asked:
            return f"{len(self.asked)} inputs not in the corpus, e.g. {self.asked.most_common(1)[0][0]}"
        return "no input was refused offline"


PINS_NOTE = "fill-pins.json"    # (in the corpus while a fill runs: the pins to go back to should it not end)


def note_pins(cache, pins):
    pcommon.write_json(os.path.join(cache, PINS_NOTE),
                       {p.parent.name: [body.decode("latin-1"), mtime] for p, (body, mtime) in pins.items()})


def restore_pins(cache):
    """The pins a fill that did not end had noted, put back in cache (the corpus, or an offline build's copy of it) and
    the note removed; the datasets put back. Nothing without a note."""
    note = os.path.join(cache, PINS_NOTE)
    if not os.path.exists(note):
        return []
    pins = {Path(cache, "pagesdata", name, "manifest.json"): (body.encode("latin-1"), mtime)
            for name, (body, mtime) in pcommon.read_json(note).items()}
    back = keep_pins(cache, pins)[1]
    os.remove(note)
    return back


def read_pins(cache):
    """{path: (bytes, mtime ns)} of the weekly datasets' pins in cache (pagesdata/<dataset>/manifest.json)."""
    out = {}
    for p in sorted(Path(cache, "pagesdata").glob("*/manifest.json")):
        out[p] = (p.read_bytes(), p.stat().st_mtime_ns)
    return out


def keep_pins(cache, pins):
    """After a place's fill: every pin of pins as it was (a refresh for "the next start" would give the next place
    another week), the ones made since kept from here on. (the pins now, the datasets put back)."""
    back = []
    for p, (body, mtime) in pins.items():
        if not p.exists() or p.read_bytes() != body:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".keep")
            tmp.write_bytes(body)
            os.utime(tmp, ns=(mtime, mtime))
            os.replace(tmp, p)
            back.append(p.parent.name)
    return {**read_pins(cache), **pins}, back


def _freeze_weekly(bw):
    """The weekly builds decided before the first read, as earthd does (tq572): a cold cache's first reads otherwise
    find them undecided at the seams: stand-ins, short plans. Called right after bw.init/init_late."""
    if bw._s.md is not None:
        bw._s.md.freeze_manifests()()


def child(a):
    """One place, in a process of its own (the tree's modules, fresh in-memory caches). --fanout: one cell of it
    (--cell), or the place's last process (the rest of its plans, its facts, the merged outputs)."""
    sys.path.insert(0, a.server_dir)
    name, place = pcommon.places(a.places)[0]
    os.environ.update(pcommon.PINNED_ENV)
    if a.stage_share:
        os.environ["BNE_STAGE_SHARE"] = a.stage_share
    if a.online:            # (before any server import: roadz reads it once)
        os.environ.setdefault("BNE_LIDAR_GAPS_WAIT", str(FILL_LIDAR_WAIT_S))
    network = []
    if a.tiles:             # (before any server import: module constants; the guard over the whole process)
        os.environ.update(TILE_ENV)
        install_net_guard(network)
    import npyguard         # (as earthd: numpy's AVX-512 kernels held back, before numpy is imported)
    npyguard.apply()
    os.environ["BNGE_PLAN_RUN"] = a.run or f"portcheck_{os.getpid()}_{int(time.time())}"
    token = a.build_token or os.environ["BNGE_PLAN_RUN"]    # (this place build's: plans and tiles indexes)
    import logging
    import numpy as np
    import blockworker as bw
    import earthd
    import geodesy
    import mapcells
    import plancache
    import revisit
    import roads
    earthd.raise_open_files()
    if a.stage_share == "off" and plancache.STAGE_ON:
        raise RuntimeError("BNE_STAGE_SHARE=off asked, the plan cache still shares road stages")
    out_plans = os.path.join(a.out, "plans", name)
    out_facts = os.path.join(a.out, "facts", name)
    fan = os.path.join(a.out, "fanout", name)
    who = a.cell or (f"retry{a.retry_round}:{a.retry}" if a.retry else "last")
    whodir = _cell_name(a.cell) if a.cell else (f"retry{a.retry_round}-{_cell_name(a.retry)}" if a.retry else "last")
    if a.cell or a.retry:   # (a fan-out cell's or a retry's facts: merged by the place's last process)
        out_facts = os.path.join(fan, whodir, "facts")
    import shutil
    out_tiles = os.path.join(a.out, "tiles", name)
    for d in (out_plans, out_facts) + ((out_tiles,) if a.tiles else ()):     # (an earlier build's: never mixed in)
        if (a.cell or a.retry) and d == out_plans:
            continue
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)

    revisit.SITES = True    # (a short cell's message names where its faults came from: Build.why_not)
    live = a.revisit == "live"
    if not live:        # (nothing kept is read: every plan and fact made by this tree's code)
        revisit.load = lambda *x, **k: None
        revisit.has = lambda *x, **k: False
        revisit.locate = lambda *x, **k: None
        revisit.store = lambda *x, **k: None
        roads._facts_load = lambda feats, kind, extra: None
    else:               # (the revisit cache as players have it; no baked pack nor decision archive)
        roads._facts_baked = lambda feats, kind, extra: None
    plancache.PlanCache._baked = lambda self, key: None
    made, kept, written, twice = {}, {}, {}, []

    orig_store = plancache.PlanCache.store

    def facts(feats, kind, extra, data):
        cid = feats.__dict__.get("_bnge_cell")
        if cid is None:
            return
        cell = _cell_name(cid[0])
        h = pcommon.sha(repr(extra).encode())[:10]
        item = {"kind": kind, "cell": str(cid[0]), "extra": repr(extra), "versions": cid[2], "data": data}
        fname = f"{kind}_{cell}_{h}.json"
        digest = pcommon.sha(json.dumps(item, sort_keys=True).encode())
        if written.setdefault(fname, digest) != digest:     # (this process gave one fact two values)
            twice.append(fname)
        pcommon.write_json(os.path.join(out_facts, fname), item)
    plancache.PlanCache.store = _recording_store(orig_store, made)
    if not live:
        roads._facts_store = facts
    else:               # (kept as players keep them, and noted; the facts read back from the cache are outputs too)
        orig_fstore, orig_fload = roads._facts_store, roads._facts_load

        def fstore(feats, kind, extra, data):
            facts(feats, kind, extra, data)
            return orig_fstore(feats, kind, extra, data)

        def fload(feats, kind, extra):
            got = orig_fload(feats, kind, extra)
            if got is not None:
                facts(feats, kind, extra, got)
            return got
        roads._facts_store, roads._facts_load = fstore, fload
        orig_kept = plancache.PlanCache._kept

        def kept_rec(self, key):
            got = orig_kept(self, key)
            if got is not None:
                cell = "_".join(str(int(v)) for v in key)
                data = got.getvalue()
                path = os.path.join(fan, whodir, "kept", cell + ".npz")
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(data)
                kept[cell] = [path, True, pcommon.sha(data)]
            return got
        plancache.PlanCache._kept = kept_rec
    fired = {"cell": a.script_at} if a.script else {}
    if a.script:
        import mapdata
        install_script(mapdata, revisit, a.script_at, parse_script(a.script), a.script_once, fired)

    import mapdata
    # (this process prunes the map-data mirror its workers write: tq1660 design 2; the workers only signal)
    start_pruner = getattr(mapdata, "start_pruner", None)   # (a --tree/--server-dir checkout may predate it)
    if start_pruner is not None:
        start_pruner(a.cache)
    misses = None if a.online else Misses(revisit)
    if a.online:            # (the server's main process downloads the airports table; the workers read the copy)
        import airports as airportsmod
        import netfetch
        try:
            airportsmod.Store(a.cache, netfetch.Fetcher(offline=False)).load()
        except Exception as ex:
            print(f"{name}: airports: {type(ex).__name__}: {ex}", flush=True)
    initargs = (a.cache, not a.online, True, True, True, True, None, logging.WARNING, bw.AIRPORTS_POINTER, True, 0, None,
                True)
    (bw.init_late if a.retry else bw.init)(*initargs)      # (a retry: a process of the late pool, its own run)
    _freeze_weekly(bw)
    frame = geodesy.EnuFrame(place["lat"], place["lon"])
    h = float(place["plan_half_m"])
    la, lo, _ = frame.enu_to_geodetic(np.array([-h, h]), np.array([-h, h]), 0.0)
    keys = mapcells.cells_for_bbox(float(min(la)), float(min(lo)), float(max(la)), float(max(lo)))
    g, _ = bw._s.anchor(1, place["lat"], place["lon"])
    md = bw._s.md
    if a.hide:          # (--warm replan: the first pass's plans of these cells not read from the cache)
        _hide_plans(revisit, {g.shared._revisit_key(mapcells.CellKey(*(int(v) for v in c.split("/"))))
                              for c in a.hide.split(",")})
    t0 = time.time()
    extra = {"kept": kept, "twice": twice, "script": fired if a.script else None}
    if a.cell:
        return _fan_cell(a, g, mapcells, made, fan, md, t0, extra)
    if a.retry:
        k = mapcells.CellKey(*(int(v) for v in a.retry.split("/")))
        got = bw.late_plan(*k)
        rec = _made_record(made, who, json.loads(json.dumps(md.versions(), sort_keys=True)), **extra)
        rec.update(cell=a.retry, late_plan=got, start=t0, end=time.time())
        pcommon.write_json(os.path.join(fan, whodir + ".json"), rec)
        print(f"{a.places}: {who}: late_plan {got}, stored {sorted(rec['made'])}, {time.time() - t0:.1f} s", flush=True)
        return 0

    def make_facts(f):
        for i in range(len(f)):
            roads.level_ranges(f, i)
        for lh in (False, True):
            roads.road_specs(f, None, bw._s.widths, lh)
            roads.road_specs(f, None, None, lh)
    road_features = {}
    for pass_ in range(PASSES if a.online else 1):
        for k in (keys[::-1] if a.fanout == "reverse" else keys):     # (the schedule's order: the block's process)
            w, s, e, n = k.bounds()
            LA, LO = np.meshgrid(np.linspace(s, n, 3), np.linspace(w, e, 3))
            try:
                g.prepare(LA.ravel(), LO.ravel())
                for attempt in range(2 if a.script else 1):
                    with revisit.scope() as inputs:
                        f = md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
                        short = (f is None or not inputs.complete
                                 or getattr(f, "_bnge_fallback", None) is not None)
                        if short and f is not None and a.script and not attempt:
                            make_facts(f)       # (on the scripted answer, in its read's scope: kept by nothing)
                    if not short:
                        break
                if short:
                    raise CorpusShort(f"missing or provisional road input for {k} ("
                                      + ("no roads layer" if f is None else inputs.why_not() or "a stand-in") + ")")
                road_features[str(k)] = len(f)
                if len(f):
                    make_facts(f)
            except Exception as ex:      # (a cell short of something: reported, the comparison shows it)
                if not a.online or pass_ == PASSES - 1:
                    if misses is not None and not a.script and misses.only(ex):
                        print(f"{name}: corpus incomplete: {ex} ({misses.note()})", flush=True)
                        return INCOMPLETE
                    raise RuntimeError(f"{name}: failed to build cell {k}"
                                       + (f" ({misses.note()})" if misses is not None else "")) from ex
                print(f"{name}: cell {k}: {type(ex).__name__}: {ex}", flush=True)
    if a.served_from:   # (--warm: every plan the first pass made, as the cache serves it now)
        have = set(made) | {tuple(int(v) for v in c.split("_")) for c in kept}
        for c in sorted(pcommon.read_json(a.served_from)["plans"]):
            key = tuple(int(v) for v in c.split("_"))
            if key not in have:
                g.shared._kept(key)
    versions = json.loads(json.dumps(md.versions(), sort_keys=True))
    fanout = None
    if a.fanout:        # (each cell's process's stores and facts with this one's)
        records = [_made_record(made, "last", versions, **extra)] + [
            pcommon.read_json(os.path.join(fan, f)) for f in sorted(os.listdir(fan)) if f.endswith(".json")]
        fanout = merge_fanout(records, fan, out_plans, out_facts, retries=bool(a.script),
                              script=_cell_name(a.script_at) if a.script else None)
        fanout["schedule"] = a.fanout
        fanout["run"] = pcommon.read_json(os.path.join(os.path.dirname(fan), name + ".schedule.json"))
        fanout["versions_differ"] = sorted(r["who"] for r in records if r["versions"] != versions)
        fanout["conflicts"] += [f"versions: {w}" for w in fanout["versions_differ"]]
        fanout["revisit"] = a.revisit
        index = fanout.pop("index")
    else:
        index = {}
        for key, (path, complete) in sorted(made.items()):
            cell = "_".join(map(str, key))
            shutil.copyfile(path, os.path.join(out_plans, cell + ".npz"))
            index[cell] = {"complete": complete and not os.path.exists(path + ".short")}
    manifest = {"place": name, "build": token, "cells": [str(k) for k in keys], "plans": index,
                "road_features": road_features,
                "plans_format": plancache.plans_format(), "facts_format": roads.FACTS_FORMAT,
                "versions": versions, "seconds": round(time.time() - t0, 1),
                "stage_share": bool(plancache.STAGE_ON), **({"fanout": fanout} if fanout else {})}
    errors = pcommon.coverage_errors(manifest, place["plan_cells"])
    errors.extend(pcommon.missing_fact_cells(manifest["cells"], road_features, out_facts))
    if a.script:        # (a short plan left after the retries: a finding, the build still published to compare)
        left = [e for e in errors if e.endswith(": short plan")]
        errors = [e for e in errors if e not in left]
        fanout["conflicts"] += left
    if errors and misses is not None and misses.only() and all(e.endswith(": short plan") for e in errors):
        print(f"{name}: corpus incomplete: {errors[:5]} ({misses.note()})", flush=True)
        return INCOMPLETE
    if errors:
        raise RuntimeError(f"{name}: {errors[:5]}" + (f" ({misses.note()})" if misses is not None else ""))
    pcommon.write_json(os.path.join(out_plans, "index.json"), manifest)
    tiles_note = ""
    if a.tiles:         # (after the facts, in this process: the served road geotiles round the point)
        import netfetch
        roads._facts_store = lambda *x, **k: None      # (the tiles' own range / spec reads: not facts of the build)
        seen = set()
        _offline_recorder(netfetch, seen)
        t1 = time.time()
        tiles = build_tiles(a.tiles, place, out_tiles, bw, revisit, frame, seen)
        beside = sorted(n for n in os.listdir(os.path.dirname(out_tiles)) if n not in pcommon.corpus()["places"])
        pcommon.write_json(os.path.join(out_tiles, "index.json"), {
            "v": 2, "place": name, "build": token, "k": a.tiles, "order": list(tiles), "tiles": tiles,
            "unnamed": unnamed_files(out_tiles, tiles), "network": list(network), "beside": beside,
            "env": dict(TILE_ENV), "seconds": round(time.time() - t1, 1)})
        tiles_note = (f", tiles {sum(t['complete'] for t in tiles.values())}/{len(tiles)} complete "
                      f"({sum(t['outcome'] == 'failed' for t in tiles.values())} failed, "
                      f"{sum(t['outcome'] == 'miss' for t in tiles.values())} DEM misses, "
                      f"{sum(bool(t['leaks']) for t in tiles.values())} with temp paths), "
                      f"{len(network)} network attempts, {time.time() - t1:.0f} s")
    print(f"{name}: {len(keys)} cells asked, {len(index)} cells planned "
          f"({sum(v['complete'] for v in index.values())} complete), {len(os.listdir(out_facts))} facts, "
          f"{time.time() - t0:.0f} s" + (f", fanout {a.fanout}: {len(fanout['conflicts'])} conflicts "
                                          f"{fanout['conflicts'][:5]}" if fanout else "") + tiles_note, flush=True)
    return 3 if fanout and fanout["conflicts"] else 0


def _made_record(made, who, versions, kept=None, twice=None, script=None):
    """What one process stored in the run's plan folder: {cell: [path, complete, sha256 of the file then]}; with the
    revisit cache live also the plans it read from it (kept, same form), the facts it gave two values (twice) and
    --script's firing in it (script: {cell, at, thread, features} once fired)."""
    got = {}
    for key, (path, complete) in sorted(made.items()):
        with open(path, "rb") as f:
            got["_".join(map(str, key))] = [path, bool(complete and not os.path.exists(path + ".short")),
                                            pcommon.sha(f.read())]
    return {"who": who, "pid": os.getpid(), "versions": versions, "made": got, "kept": dict(sorted((kept or {}).items())),
            "twice": sorted(set(twice or ())), "script": script}


def _hide_plans(revisit, keys):
    """--warm replan: the revisit cache's plans under keys (revisit keys) are not there for this process (has / load /
    locate answer a miss); every other item as kept."""
    keys = set(keys)
    for name in ("has", "load", "locate"):
        orig = getattr(revisit, name)

        def hidden(cache_dir, kind, k, *x, _orig=orig, _miss=(False if name == "has" else None), **kw):
            if kind == "plans" and k in keys:
                return _miss
            return _orig(cache_dir, kind, k, *x, **kw)
        setattr(revisit, name, hidden)


def _fan_cell(a, g, mapcells, made, fan, md, t0, extra):
    """A fan-out cell planned as blockworker.plan_first plans it (none: planned or being planned already)."""
    import contextlib
    import xproc
    k = mapcells.CellKey(*(int(v) for v in a.cell.split("/")))
    skipped = bool(g.planned(k) or g.shared.has(k) or g.shared.busy(k))
    if not skipped:
        urgent = getattr(getattr(g, "dem", None), "urgent", None)
        with xproc.favoured(), (urgent() if urgent is not None else contextlib.nullcontext()):
            g.store.planner_of_cell(k)._cell_plans(k)
    rec = _made_record(made, a.cell, json.loads(json.dumps(md.versions(), sort_keys=True)), **extra)
    rec.update(cell=a.cell, skipped=skipped, start=t0, end=time.time())
    pcommon.write_json(os.path.join(fan, _cell_name(a.cell) + ".json"), rec)
    print(f"{a.places}: cell {a.cell}: {'skipped' if skipped else 'planned'}, stored {sorted(rec['made'])}, "
          f"{time.time() - t0:.1f} s", flush=True)


def merge_fanout(records, fan, out_plans, out_facts, retries=False, script=None):
    """The fan-out's processes' plans (records: _made_record's; the plans each stored, and the ones each read from the
    revisit cache) and facts (fan/<who>/facts, beside the last process's in out_facts) as one build's outputs.
    Conflicts: retries False, a cell or fact made by two processes with other bytes or other completeness; retries True
    (--script: plans stored short, then planned again), two complete versions of a cell that differ (a short version
    is not published while a complete one is there), the scripted cell's plan stored complete by the process whose read
    was scripted (script: its cell name, "kept short"), a fact one process gave two values ("twice"), and with script a
    run in which no process fired it ("script did not fire": the guard was not exercised, e.g. roads:ttl on a decode
    served from roadlayercache)."""
    import shutil
    index, by, conflicts, versions = {}, {}, [], {}
    for r in records:
        for src in ("made", "kept"):
            for cell, (path, complete, digest) in sorted((r.get(src) or {}).items()):
                versions.setdefault(cell, []).append((r["who"] + (" (kept)" if src == "kept" else ""), path,
                                                      bool(complete), digest))
    for cell, vs in sorted(versions.items()):
        if retries:
            done = [v for v in vs if v[2]]
            pick = (done or vs)[0]
            for v in done[1:]:
                if v[3] != pick[3]:
                    conflicts.append(f"plan {cell}: {pick[0]} and {v[0]} differ (complete both)")
        else:
            pick = vs[0]
            for v in vs[1:]:
                if v[3] != pick[3] or v[2] != pick[2]:
                    conflicts.append(f"plan {cell}: {pick[0]} and {v[0]} differ")
        by[cell] = pick[0]
        shutil.copyfile(pick[1], os.path.join(out_plans, cell + ".npz"))
        index[cell] = {"complete": all(v[2] for v in vs) if not retries else pick[2]}
        if retries:
            index[cell]["versions"] = [[v[0], v[2], v[3][:12]] for v in vs]
    for r in records:
        sc = r.get("script") or {}
        if script and sc.get("at") and (r.get("made") or {}).get(script, [None, False])[1]:
            conflicts.append(f"kept short: {r['who']} stored {script} complete after its read of it was scripted")
        conflicts += [f"fact {f}: {r['who']} gave it two values" for f in r.get("twice") or ()]
    with_facts = sorted(d for d in os.listdir(fan) if os.path.isdir(os.path.join(fan, d, "facts")))
    for d in with_facts:
        for f in sorted(os.listdir(os.path.join(fan, d, "facts"))):
            src, dst = os.path.join(fan, d, "facts", f), os.path.join(out_facts, f)
            if not os.path.exists(dst):
                shutil.copyfile(src, dst)
            elif pcommon.file_diff(src, dst):
                conflicts.append(f"fact {f}: {d} and another process differ")
    fired = [dict(r["script"], who=r["who"]) for r in records if (r.get("script") or {}).get("at")]
    if script and not fired:        # (first: the place's result line shows it)
        conflicts.insert(0, f"script did not fire: no process took the scripted read of {script} (an unexercised "
                            "guard; roads:ttl fires only in a decode the run makes, not on a roadlayercache hit)")
    return {"index": index, "conflicts": conflicts, "published_from": by,
            "stored_by": {r["who"]: sorted(r["made"]) for r in records},
            "kept_by": {r["who"]: sorted(r.get("kept") or ()) for r in records if r.get("kept")},
            **({"script_fired": fired} if script else {}),
            "processes": [{k: r.get(k) for k in ("who", "pid", "skipped", "late_plan", "start", "end")}
                          for r in records]}


def drop_decoded_roads(work):
    """--script roads:ttl: the decoded roads kept in the work copy (roadlayercache's <y>.dec folders under
    mapdata-mirror) removed, so the run's roads decodes are made, not read (a kept one skips the decode, so the hook):
    the number removed. The work copy only, never the corpus."""
    n = 0
    import shutil
    for dirpath, dirnames, _files in os.walk(os.path.join(work, "mapdata-mirror")):
        for d in [d for d in dirnames if d.endswith(".dec")]:
            shutil.rmtree(os.path.join(dirpath, d))
            dirnames.remove(d)
            n += 1
    return n


def short_cells(records):
    """Cells the records hold only short versions of (stored short, none complete nor kept)."""
    got = {}
    for r in records:
        for src in ("made", "kept"):
            for cell, (_p, complete, _d) in (r.get(src) or {}).items():
                got[cell] = got.get(cell, False) or bool(complete)
    return sorted(c for c, ok in got.items() if not ok)


def run_schedule(cells, schedule, cmd_of, jobs, log, env=None):
    """Each of cells in a fresh process (cmd_of(cell)): forward and reverse one after another (cells as given: reverse
    is the caller's reversed list), parallel all at once (at most jobs). [{cell, pid, start, end, rc}] in start
    order."""
    out, running, todo = [], [], list(cells)
    width = max(1, int(jobs)) if schedule == "parallel" else 1
    while todo or running:
        while todo and len(running) < width:
            cell = todo.pop(0)
            p = subprocess.Popen(cmd_of(cell), stdout=log, stderr=subprocess.STDOUT, env=env)
            rec = {"cell": cell, "pid": p.pid, "start": time.time()}
            out.append(rec)
            running.append((p, rec))
        for p, rec in list(running):
            if p.poll() is not None:
                rec.update(end=time.time(), rc=p.returncode)
                running.remove((p, rec))
        if running:
            time.sleep(0.05)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", required=True, help="the corpus cache (a folder of its own)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--places", default="", help="comma-separated corpus places (default: all)")
    ap.add_argument("--server-dir", default=pcommon.SERVER, help="the tree whose server builds (default: this one)")
    ap.add_argument("--online", action="store_true", help="fill the corpus cache (downloads) instead of a work copy")
    ap.add_argument("--new-week", action="store_true",
                    help="--online: the weekly datasets' builds published now instead of the corpus's pinned ones")
    ap.add_argument("--stage-share", choices=("on", "off"), help="BNE_STAGE_SHARE for the build (default: inherited)")
    ap.add_argument("--fanout", choices=("forward", "reverse", "parallel"),
                    help="each plan cell in a fresh process of its own, one run plan folder (offline; stages off)")
    ap.add_argument("--jobs", type=int, default=4, help="--fanout parallel: processes at once at most")
    ap.add_argument("--revisit", choices=("off", "live"), default="off",
                    help="--fanout: the revisit cache bypassed (default) or read and written as players have it")
    ap.add_argument("--warm", choices=("all", "replan"),
                    help="--fanout: a second pass reading what the first kept (replan: the plan cells planned again)")
    ap.add_argument("--script", help="--fanout: LAYER:short|roads:ttl[:SECONDS], the first read of LAYER of one cell a "
                    "stand-in (ttl: in its first roads decode); a script that fires in no process fails the build")
    ap.add_argument("--script-cell", type=int, default=0, help="--script: the index of the cell in plan_cells")
    ap.add_argument("--tiles", help="K=N: also the N served road geotiles nearest each place's point (OUT/tiles, "
                    "geocmp.py; offline, one-process, network guarded; opt-in)")
    ap.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--cell", help=argparse.SUPPRESS)
    ap.add_argument("--run", help=argparse.SUPPRESS)
    ap.add_argument("--build-token", help=argparse.SUPPRESS)
    ap.add_argument("--retry", help=argparse.SUPPRESS)
    ap.add_argument("--retry-round", type=int, default=0, help=argparse.SUPPRESS)
    ap.add_argument("--script-at", help=argparse.SUPPRESS)
    ap.add_argument("--script-once", help=argparse.SUPPRESS)
    ap.add_argument("--hide", help=argparse.SUPPRESS)
    ap.add_argument("--served-from", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.tiles is not None:
        try:
            a.tiles = parse_tiles(a.tiles)
        except ValueError as ex:
            ap.error(str(ex))
        if a.fanout:
            ap.error("--tiles is one-process (tq516 slice 1): not with --fanout")
        if a.online:
            ap.error("--tiles is offline: never with --online (no downloads)")
    if a.new_week and not a.online:
        ap.error("--new-week needs --online")
    if a.fanout:
        if a.online or a.stage_share == "on":
            ap.error("--fanout is offline, with the road stages each process's own (players' default)")
        a.stage_share = "off"
    if (a.warm or a.script) and not a.fanout:
        ap.error("--warm and --script need --fanout")
    if a.warm == "replan" and a.script:
        ap.error("--warm replan with --script: the hidden plans would hide the retries' too")
    if a.script:
        try:
            script = parse_script(a.script)
        except ValueError as ex:
            ap.error(str(ex))
        if a.warm == "all" and script["mode"] == "ttl":
            ap.error("--warm all with --script roads:ttl: pass 2's cell processes skip their kept plans, so the ttl "
                     "fires in the place's last process, whose retry still reads the marked layer: no guard result")
    if (a.warm or a.script) and not a.one:
        a.revisit = "live"
    a.cache, a.out = os.path.abspath(os.path.expanduser(a.cache)), os.path.abspath(os.path.expanduser(a.out))
    a.server_dir = os.path.abspath(a.server_dir)
    if a.one:
        if not Path(a.out).name.startswith(".portcheck-build-"):
            ap.error("internal child requires its private staging directory")
        # The profile reader now imports earthfast. Keep it out of this
        # worker so --server-dir selects the kernel before any native import.
        subprocess.run([sys.executable, "-I", pcommon.__file__, a.cache, a.out], check=True)
        if a.online:
            pcommon.check_apart(a.cache, a.out)
        elif os.path.realpath(a.cache) != os.path.realpath(os.path.join(a.out, "work-cache")):
            ap.error("offline child needs the private work-cache under --out")
        return child(a)
    pcommon.check_cache(a.cache)
    pcommon.check_apart(a.cache, a.out)
    pcommon.check_cache(a.out)
    pcommon.nice_self()
    os.makedirs(a.out, exist_ok=True)
    with pcommon.output_lock(a.out, writing=True), tempfile.TemporaryDirectory(prefix=".portcheck-build-", dir=a.out) as stage:
        return build(a, stage)


def _fan_pass(a, stage, name, place, cmd, log, t0, extra=()):
    """One fan-out pass of place: the plan cells' processes in the schedule, with --script the late pool's retries of
    the plans they stored short (at most RETRY_ROUNDS rounds), then the place's last process. Its CompletedProcess."""
    cmd = cmd + ["--fanout", a.fanout, "--run", f"portcheck_fanout_{os.getpid()}_{int(time.time())}_{name}"] + list(extra)
    fan = os.path.join(stage, "fanout", name)
    cells = place["plan_cells"][::-1] if a.fanout == "reverse" else list(place["plan_cells"])
    log.write(f"schedule {a.fanout}: {cells}{' ' + ' '.join(extra) if extra else ''}\n")
    log.flush()
    os.makedirs(fan)
    done = run_schedule(cells, a.fanout, lambda c: cmd + ["--cell", c], a.jobs, log)
    bad = [d["cell"] for d in done if d["rc"]]
    times = [(d["cell"], d["pid"], round(d["end"] - d["start"], 1)) for d in done]
    log.write(f"schedule {a.fanout}: {times}, {time.time() - t0:.1f} s\n")
    log.flush()
    for n in range(1, RETRY_ROUNDS + 1 if a.script else 1):
        if bad:
            break
        records = [pcommon.read_json(os.path.join(fan, f)) for f in sorted(os.listdir(fan)) if f.endswith(".json")]
        short = [c.replace("_", "/") for c in short_cells(records)]
        if not short:
            break
        log.write(f"retry round {n}: {short}\n")
        log.flush()
        got = run_schedule(short, a.fanout, lambda c: cmd + ["--retry", c, "--retry-round", str(n)], a.jobs, log)
        done += [dict(d, retry=n) for d in got]
        bad = [d["cell"] for d in got if d["rc"]]
    pcommon.write_json(os.path.join(stage, "fanout", name + ".schedule.json"), done)
    if bad:
        log.write(f"failed: {bad}\n")
        return subprocess.CompletedProcess(cmd, 1)
    return subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT)


ISO_DIR_RE = r"iso[0-9]+"   # (an isolation epoch's folder: never carried into another one)


def tree_iso_tag(server_dir):
    """The isolation epoch's folder name (revisit.ISO_TAG, tq557 iso-F) of the tree under test, asked of the tree's own
    modules in a process of their own with the pinned switches; None for a tree before it. A tree whose revisit
    cannot be imported fails the build here (never taken for a tree without the tag)."""
    import re
    code = ("import json, sys; sys.path[0] = sys.argv[1]; import revisit; "     # (not the working folder's)
            "print(json.dumps(getattr(revisit, 'ISO_TAG', None)))")
    r = subprocess.run([sys.executable, "-c", code, server_dir], env=dict(os.environ, **pcommon.PINNED_ENV),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if r.returncode:
        raise SystemExit(f"cannot ask {server_dir} for revisit.ISO_TAG (exit {r.returncode}): {r.stderr[-ERROR_CHARS:]}")
    lines = r.stdout.strip().splitlines()
    tag = json.loads(lines[-1]) if lines else None
    if tag is not None and not (isinstance(tag, str) and re.fullmatch(ISO_DIR_RE, tag)):
        raise SystemExit(f"unexpected revisit.ISO_TAG {tag!r} in {server_dir}")
    return tag


def carry_presalt_lidar(work, tag):
    """Give a tree with isolation epoch tag the work copy's pre-salt lidar answers: every folder beside the epochs'
    under roadz/v*/dem*/ (RoadZ.lidar_root: "lidar", "lidar-nogaps", "dedecks-*", a namespace's "ns-*") copied to
    roadz/v*/dem*/<tag>/ where that has none of the same name (what the tree made or holds of its own is never
    replaced). work must be a work copy (pcommon.work_copy), never the frozen corpus. The copied folders (relative to
    work, sorted); none for tag None (a tree before the salt reads the folders where they are)."""
    import re
    import shutil
    if not tag:
        return []
    done = []
    roadz = os.path.join(work, "roadz")
    for v in sorted(os.listdir(roadz)) if os.path.isdir(roadz) else ():
        vd = os.path.join(roadz, v)
        if not (re.fullmatch(r"v[0-9]+", v) and os.path.isdir(vd)):
            continue
        for dem in sorted(os.listdir(vd)):
            dd = os.path.join(vd, dem)
            if not (dem.startswith("dem") and os.path.isdir(dd)):
                continue
            for src in sorted(os.listdir(dd)):
                sp, dp = os.path.join(dd, src), os.path.join(dd, tag, src)
                if re.fullmatch(ISO_DIR_RE, src) or not os.path.isdir(sp) or os.path.lexists(dp):
                    continue
                shutil.copytree(sp, dp)
                done.append(os.path.relpath(dp, work).replace(os.sep, "/"))
    return done


def build(a, stage):
    if a.online:
        os.makedirs(a.cache, exist_ok=True)
    selected = pcommon.places(a.places)
    for name, _ in selected:
        open(os.path.join(a.out, f"build-{name}.pending"), "w").close()
    work = a.cache if a.online else pcommon.work_copy(a.cache, os.path.join(stage, "work-cache"))
    failed, short = [], []      # (short: of failed, those only the corpus is short for)
    pins = None
    back = restore_pins(work)   # (offline: in the work copy, the corpus stays as it is)
    if back:
        print(f"a fill of this corpus was killed: its week put back: {', '.join(back)}", flush=True)
    if a.online:
        pins = read_pins(a.cache)
        note_pins(a.cache, pins)
        if a.new_week:
            for p in pins:
                p.unlink()
            pins = {}
    warm1 = os.path.join(a.out, "warm1")
    try:
        if not a.online:    # (the work copy only: the corpus stays as filled)
            tag = tree_iso_tag(a.server_dir)
            carried = carry_presalt_lidar(work, tag)
            if carried:
                print(f"work copy: the corpus's pre-salt lidar answers carried under {tag}: {', '.join(carried)}",
                      flush=True)
        for name, place in selected:
            import uuid
            cmd = [sys.executable, os.path.abspath(__file__), "--one", "--places", name, "--cache", work, "--out",
                   stage, "--server-dir", a.server_dir, "--build-token", f"{name}-{uuid.uuid4().hex}"] \
                + (["--online"] if a.online else []) \
                + (["--stage-share", a.stage_share] if a.stage_share else []) + ["--revisit", a.revisit] \
                + (["--tiles", str(a.tiles)] if a.tiles else [])
            t0 = time.time()
            with open(os.path.join(a.out, f"build-{name}.log"), "w") as log:
                if not a.fanout:
                    r = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT)
                else:
                    if a.revisit == "live":     # (each place from an empty revisit cache: what it keeps its own)
                        import shutil
                        shutil.rmtree(os.path.join(work, "revisit"), ignore_errors=True)
                    if a.script and parse_script(a.script)["mode"] == "ttl":    # (as cold: the decodes made)
                        log.write(f"--script {a.script}: {drop_decoded_roads(work)} decoded roads layers removed "
                                  "from the work copy\n")
                        log.flush()
                    script = []
                    if a.script:
                        script = ["--script", a.script, "--script-at", place["plan_cells"][a.script_cell],
                                  "--script-once", os.path.join(stage, "fanout", name + ".script.once")]
                    if a.warm:      # (pass 1: fills the revisit cache, published as OUT/warm1)
                        log.write("warm pass 1\n")
                        r = _fan_pass(a, stage, name, place, cmd, log, t0)
                        if r.returncode not in (0, 3):
                            failed.append(name)
                            continue
                        if r.returncode:
                            failed.append(name + " (warm1)")
                        pcommon.publish_place(stage, warm1, name, ("plans", "facts"))
                        import shutil
                        shutil.rmtree(os.path.join(stage, "fanout", name))
                        os.remove(os.path.join(stage, "fanout", name + ".schedule.json"))
                        log.write(f"warm pass 2 ({a.warm}), {time.time() - t0:.1f} s\n")
                        log.flush()
                        extra = ["--served-from", os.path.join(warm1, "plans", name, "index.json")] + script
                        if a.warm == "replan":
                            extra += ["--hide", ",".join(place["plan_cells"])]
                        r = _fan_pass(a, stage, name, place, cmd, log, t0, extra)
                    else:
                        r = _fan_pass(a, stage, name, place, cmd, log, t0, script)
            with open(os.path.join(a.out, f"build-{name}.log")) as log:
                last = [ln for ln in log.read().splitlines() if ln.startswith(name + ":")]
            print((last[-1] if last else f"{name}: no result (exit {r.returncode}, see build-{name}.log)")
                  + (f" [{a.fanout}: {time.time() - t0:.0f} s wall]" if a.fanout else ""), flush=True)
            if pins is not None:
                pins, back = keep_pins(a.cache, pins)
                if back:
                    print(f"{name}: a newer week published meanwhile, the corpus's kept: {', '.join(back)}", flush=True)
                if not a.new_week:      # (--new-week: the old week noted until the whole fill has the new one)
                    note_pins(a.cache, pins)
            if r.returncode not in ((0, 3) if a.fanout else (0,)):
                failed.append(name)
                if r.returncode == INCOMPLETE:
                    short.append(name)
            else:
                if r.returncode:        # (made, with conflicts between the processes: published to compare)
                    failed.append(name)
                pcommon.publish_place(stage, a.out, name, ("plans", "facts") + (("tiles",) if a.tiles else ()))
                if not a.tiles:     # (an earlier build's tiles: not this build's, never compared)
                    import shutil
                    shutil.rmtree(os.path.join(a.out, "tiles", name), ignore_errors=True)
                os.remove(os.path.join(a.out, f"build-{name}.pending"))
        if a.online:        # (the fill ended: its week stays)
            os.remove(os.path.join(a.cache, PINS_NOTE))
    finally:
        if not a.online:
            import shutil
            shutil.rmtree(work, ignore_errors=True)
        else:       # (the fill's own plans run: derived, not part of the frozen inputs)
            restore_pins(a.cache)       # (stopped inside a place: what it refreshed never stays)
            pcommon.prune_derived(a.cache)
    if failed:
        print(f"failed or with conflicts: {failed}", flush=True)
    if short:
        print(f"corpus incomplete: {short}", flush=True)
    return 0 if not failed else INCOMPLETE if failed == short else 1


if __name__ == "__main__":
    sys.exit(main() or 0)
