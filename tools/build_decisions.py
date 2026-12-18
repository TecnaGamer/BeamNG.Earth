#!/usr/bin/env python3
"""Build the shared decision archives (server/decisions.py): popular places' road plans and cell facts, made by the
server's own planning code for exactly this server version, packed per z12 block and signed. Run by the project's own
machine (the mini PC) after each release; never from anything a player uploaded.

  python3 tools/build_decisions.py build --places "fells;manhattan" --cache ~/scratch/dec-cache --out ~/scratch/dec \\
      --key ~/scratch/test.key --procs 4
  python3 tools/build_decisions.py places --top 200          # the place list it would build (no work)
  python3 tools/build_decisions.py make-test-key PATH        # a throw-away signing key (tests, local A/Bs only)

Places (no player location data needed): --places takes names of the built-in list (TEST_PLACES), "lat,lon[,km]",
"@docs" (docs/PLACES.md's table) or "@top:N" (the N most prominent cities of Natural Earth's populated places,
server/data/world_labels.json.gz, by its label zoom and rank: a stand-in for population), and "@asked:FILE" (blocks
consenting players asked for: one "x,y" z12 block a line, from the collector service). Each place is planned over a
square of --km (default: 6 km; a metro's core) of z14 cells.

Output: <out>/d<FORMAT>/<vkey>/manifest.bngm and 12/<x>/<y>.<h>.bngd (h: the file's hash: a rebuilt block is a new
file, the old one listed in retired.json): upload the new files first, the manifest last. A block built before is
merged (its items kept unless made again) and signed again; the manifest lists each block's current file
(current.json). The weekly datasets' builds are not in the vkey: each item's key holds its ring's digest of them
(decisions.slice_digest; the ring's way ids are in the block), so a weekly build only misses the cells it changed;
after a weekly build, building the places again replaces exactly the items whose digests changed.

Its environment is a player's: the build switches (BNE_*) are reset to what earthd gives every player
(PLAYER_SWITCHES), so the version key (decisions.vkey) is the one players compute. Cells with Hong Kong's measured
heights are left out (roadz.hk_cell), and the photo's road-surface verdicts are not made here (no photos).
"""
import argparse
import gzip
import hashlib
import json
import math
import multiprocessing
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SERVER = os.path.join(ROOT, "server")
sys.path.insert(0, SERVER)
import npyguard  # noqa: E402,F401  (first: numpy's AVX-512 kernels held back before anything imports numpy)

PASSES = 3
WEEKLY_KEYS = ("rails", "lanes", "stations", "osmtags",   # (decisions.WEEKLY: kept in each record's versions, not the vkey)
               "dedecks")      # (Germany's measured decks: "none" while nothing is published; absent with the source off)
# what earthd puts in every player's environment (its --bridge-profile default; BNE_NETSTATS_PROC is not a switch)
PLAYER_SWITCHES = {"BNE_BRIDGE_PROFILE": "curve"}
TEST_PLACES = {"fells": (39.28, -76.60), "manhattan": (40.76, -73.98), "stelvio": (46.53, 10.45),
               "i10": (33.45, -112.72)}
DEFAULT_KM = 6.0

# --- exit codes (tq557 PLAN-v6 6.1) --------------------------------------------------------------------------------
EXIT_OK, EXIT_USAGE, EXIT_FAILED, EXIT_DRIFT, EXIT_PUBLISH = 0, 2, 5, 6, 7
RECOVERY = {
    EXIT_USAGE: "usage, config or preflight: nothing was touched; fix the command or the config",
    EXIT_FAILED: "the job (or the verdict, or the disk guard) failed and was not committed: build --run RUN runs a new "
                 "attempt of that job only (after the disk guard: free space first); items_disagree: a new run",
    EXIT_DRIFT: "environment, pin or version drift: start a new run",
    EXIT_PUBLISH: "publish not completed: stale -> build --run RUN (re-assemble onto the new parent), then publish; "
                  "foreign or ambiguous parent -> stop and investigate by hand",
}


class Usage(Exception):
    """Exit 2: usage, config or preflight (nothing touched)."""


class JobFailed(Exception):
    """Exit 5: the job failed (not committed)."""


class WitnessError(JobFailed):
    """A worker's witness file missing, unparsable or not whole: the attempt fails."""


class ItemsDisagree(JobFailed):
    """One full key made twice with other bytes."""


class Drift(Exception):
    """Exit 6: environment, pin or version drift."""


def canonical(v):
    """Canonical JSON bytes (sorted keys, no spaces)."""
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def check_config(cfg, need_dem=True):
    """A run's config ({places_file, km, procs, overture, dem_release, cip: {"mode": "on", "release", "build"} |
    {"mode": "off"}, expect_vkey, accept}), or Usage."""
    if not isinstance(cfg, dict):
        raise Usage("config: not a JSON object")
    for k in ("overture", "expect_vkey") + (("dem_release",) if need_dem else ()):
        if not isinstance(cfg.get(k), str) or not cfg[k]:
            raise Usage(f"config: {k} missing (a string)")
    cip = cfg.get("cip")
    if not isinstance(cip, dict) or cip.get("mode") not in ("on", "off"):
        raise Usage('config: cip must be {"mode": "on", "release", "build"} or {"mode": "off"}')
    if cip["mode"] == "on" and not all(isinstance(cip.get(k), str) and cip[k] for k in ("release", "build")):
        raise Usage("config: cip on needs its release and build")
    return cfg


FROZEN_FIRST = ("cip", "mtrelease", "dem", "cdn", "decisions", "mapdata")   # (read the release's env at import)


def release_env(cfg, modules=None):
    """The release's frozen environment (PLAN-v4 5.5, v6 4.2), before any server module that reads it is imported:
    the player's switches (player_env), the CIP mode and build, the explicit DEM release, the Overture release, the
    decision archives off. Drift when one of FROZEN_FIRST was imported already. Workers inherit it."""
    check_config(cfg)
    mods = sys.modules if modules is None else modules
    early = sorted(m for m in FROZEN_FIRST if m in mods)
    if early:
        raise Drift(f"release_env: {', '.join(early)} imported before the release's environment was set")
    player_env()
    cip = cfg["cip"]
    os.environ["BNE_V2_CIP"] = cip["mode"]
    if cip["mode"] == "on":
        os.environ["BNE_V2_CIP_BUILD"] = cip["build"]
    else:
        os.environ.pop("BNE_V2_CIP_BUILD", None)
    os.environ["BNGE_DEM_CDN"] = cfg["dem_release"]
    os.environ["BNGE_OVERTURE_RELEASE"] = cfg["overture"]
    os.environ["BNGE_DECISIONS"] = "off"        # (decisions.ENV: the builder never reads an archive)


def check_env(cache):
    """The isolation the job rests on (PLAN-v6 1.4, 4.2), in the job and every worker: revisit on with plans and
    cell facts skipped (nothing derived reused), the cross-section switch off (not hashed), the decision archives off,
    no bake packs in the cache. Drift otherwise."""
    import bakepack
    import decisions
    import railtags
    import revisit
    if not revisit.ON or not {"plans", "cellfacts"} <= set(revisit.SKIP):
        raise Drift(f"revisit must be on with plans and cellfacts skipped (ON {revisit.ON}, SKIP "
                    f"{sorted(revisit.SKIP)})")
    if railtags.XSEC_ON:
        raise Drift("railtags.XSEC_ON: the cross sections are not in the slice digest; the release runs without them")
    if decisions.enabled():
        raise Drift("the decision archives are on in the builder")
    if bakepack.packs(cache):
        raise Drift(f"bake packs in {cache}: their plans would be read")


# --- pins (PLAN-v4 5.6) ------------------------------------------------------------------------------------------------
def make_pins(session, bodies, semantic):
    """pins.json of a seeded session: {session, semantic: {idents: {ident: sha256(body)}, ...semantic}, fingerprint}.
    Every decided dataset must have a body (Drift)."""
    idents = {}
    for ident, body in sorted(bodies.items()):
        if not isinstance(body, str):
            raise Drift(f"pin {ident}: no manifest (a weekly dataset missing)")
        idents[ident] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    sem = dict(semantic, idents=idents)
    return {"session": session, "semantic": sem, "fingerprint": hashlib.sha256(canonical(sem)).hexdigest()}


def verify_pins(pins, cache):
    """The run's pinned session as pins.json says (read fresh): the process's session, its _pins.json listing exactly
    the pinned idents, each entry file strict ({"ident": str, "body": str}, at its own name) with the pinned sha256.
    Drift otherwise."""
    import pagesdata
    sess = pins.get("session")
    if not isinstance(sess, str) or not os.path.isdir(sess):
        raise Drift(f"the pinned session {sess!r} is gone")
    if os.path.abspath(pagesdata.session_dir(cache) or "") != os.path.abspath(sess):
        raise Drift(f"the process's session is not the pinned one ({sess})")
    want = pins["semantic"]["idents"]
    try:
        with open(os.path.join(sess, pagesdata.PINS_NAME), encoding="utf-8") as fh:
            listed = json.load(fh)
    except (OSError, ValueError) as e:
        raise Drift(f"{pagesdata.PINS_NAME}: {e}")
    if not isinstance(listed, dict) or listed.get("idents") != sorted(want):
        raise Drift(f"{pagesdata.PINS_NAME} lists other datasets than the pins")
    for ident, sha in want.items():
        try:
            with open(pagesdata._entry(sess, ident), encoding="utf-8") as fh:
                got = json.load(fh)
        except (OSError, ValueError) as e:
            raise Drift(f"pin {ident}: {e}")
        if not (isinstance(got, dict) and set(got) == {"ident", "body"} and got["ident"] == ident
                and isinstance(got["body"], str)):
            raise Drift(f"pin {ident}: not a pinned entry")
        if hashlib.sha256(got["body"].encode("utf-8")).hexdigest() != sha:
            raise Drift(f"pin {ident}: its manifest changed")


# --- expand (PLAN-v4 5.2.3) --------------------------------------------------------------------------------------------
def _block_cells(bx, by):
    sh = 14 - 12
    return [[14, x, y] for x in range(bx << sh, (bx + 1) << sh) for y in range(by << sh, (by + 1) << sh)]


def expand(lines, km):
    """The run's jobs from its places lines: [{job_id, name, cells}], cells integer [z, x, y] sorted. "block X,Y"
    and "@asked:FILE" ("x,y" lines) give a z12 block's 16 z14 cells by integers; every other spec goes through
    resolve once, here (a job never computes a cell from floats). job_id = "<ordinal:04d>-<sha256(cells)[:12]>"; a
    second job with an equal cell list is dropped (logged)."""
    named = []
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        m = re.match(r"^block\s+(-?\d+)\s*,\s*(-?\d+)$", ln)
        if m:
            named.append((ln, _block_cells(int(m[1]), int(m[2]))))
        elif ln.startswith("@asked:"):
            with open(ln[7:]) as fh:
                for a in fh:
                    if a.strip():
                        x, y = (int(v) for v in a.split(","))
                        named.append((f"asked {x},{y}", _block_cells(x, y)))
        else:
            import mapcells
            for name, s, w, n, e in resolve(ln, km):
                named.append((name, [[c.z, c.x, c.y] for c in mapcells.cells_for_bbox(s, w, n, e, max_cells=200000)]))
    jobs, seen = [], set()
    for name, cells in named:
        cells = sorted(cells)
        h = hashlib.sha256(canonical(cells)).hexdigest()
        if h in seen:
            print(f"expand: {name}: the same cells as an earlier job: dropped", file=sys.stderr)
            continue
        seen.add(h)
        jobs.append({"job_id": f"{len(jobs):04d}-{h[:12]}", "name": name, "cells": cells})
    return jobs


def player_env():
    """os.environ as a default player's launcher gives its server (the build switches), the lidar given time."""
    for k in [k for k in os.environ if k.startswith("BNE_")]:
        if k not in PLAYER_SWITCHES:
            print(f"(build switch {k} dropped: players do not have it)", file=sys.stderr)
            del os.environ[k]
    os.environ.update(PLAYER_SWITCHES)
    # (the Experimental switches on by default, as a default player's launcher gives them: experimental.DEFAULT_ON;
    # before any planning module is imported, they read the switches at import)
    import experimental
    os.environ.update(experimental.default_env())
    os.environ["BNE_LIDAR_GAPS_WAIT"] = "120"   # (not a switch: revisit.NOT_SWITCHES)
    # (every product made again, none read from the builder's own revisit cache: all of them pass the recording
    # hooks; not a switch either)
    os.environ["BNE_REVISIT_SKIP"] = "plans,cellfacts"


# --- places --------------------------------------------------------------------------------------------------------
def top_cities(n):
    with gzip.open(os.path.join(SERVER, "data", "world_labels.json.gz")) as f:
        rows = json.load(f)["rows"]
    cities = [r for r in rows if r[0] == "city"]
    cities.sort(key=lambda r: (r[4], r[6]))     # (label zoom: the most prominent first; then Natural Earth's rank)
    return [(r[1], r[2], r[3]) for r in cities[:n]]


def docs_places():
    out = []
    with open(os.path.join(ROOT, "docs", "PLACES.md"), encoding="utf-8") as f:
        for ln in f:
            m = re.match(r"\|\s*([^|]+?)\s*\|\s*(-?\d+\.\d+),\s*(-?\d+\.\d+)\s*\|", ln)
            if m:
                out.append((m[1], float(m[2]), float(m[3])))
    return out


def _square(name, lat, lon, km):
    half = km * 500.0
    dlat, dlon = half / 110540.0, half / (111320.0 * math.cos(math.radians(lat)))
    return name, lat - dlat, lon - dlon, lat + dlat, lon + dlon


def resolve(spec, km):
    """[(name, s, w, n, e)] of a --places value: items separated by ";" (a name, "lat,lon[,km]", @docs, @top:N,
    @asked:FILE)."""
    out = []
    for item in [s.strip() for s in spec.replace(";", "|").split("|") if s.strip()]:
        if item in TEST_PLACES:
            out.append(_square(item, *TEST_PLACES[item], km))
        elif item == "@docs":
            out += [_square(name, lat, lon, km) for name, lat, lon in docs_places()]
        elif item.startswith("@top:"):
            out += [_square(name, lat, lon, km) for name, lat, lon in top_cities(int(item[5:]))]
        elif item.startswith("@asked:"):
            import mapcells
            with open(item[7:]) as f:
                for ln in f:
                    if ln.strip():
                        x, y = (int(v) for v in ln.split(","))
                        w, s, e, n = mapcells.CellKey(12, x, y).bounds()
                        out.append((f"asked {x},{y}", s, w, n, e))
        elif re.match(r"^-?\d", item):
            v = [float(t) for t in item.split(",")]
            out.append(_square(f"{v[0]},{v[1]}", v[0], v[1], v[2] if len(v) > 2 else km))
        else:
            raise SystemExit(f"unknown place {item!r} (names: {', '.join(TEST_PLACES)}; lat,lon[,km]; @docs, @top:N, "
                             "@asked:FILE; separated by ';')")
    return out


# --- planning (worker processes) -----------------------------------------------------------------------------------
def _recording_store(orig_store, rec, roadz):
    """PlanCache.store, each plan it persisted that may be shared also noted in rec (what it takes past persist is
    passed through)."""
    def store(self, key, plans, keeps, covers, opens, decks=None, persist=False, **kwargs):
        ok = orig_store(self, key, plans, keeps, covers, opens, decks, persist=persist, **kwargs)
        if ok and persist and not roadz.hk_cell(key) and not roadz.tlm_tags(key):
            rec.write(json.dumps({"plans": [int(k) for k in key], "sig": self.signature, "path": self._path(key),
                                  "versions": self.persist[1][2] if self.persist else None}, sort_keys=True) + "\n")
            rec.flush()
        return ok
    return store


def _worker(args):
    cache, cells, out_jsonl, wid = args
    import logging
    import numpy as np
    import blockworker as bw
    import decisions
    import earthd
    import mapcells
    import plancache
    import roads
    import roadz
    check_env(cache)                # (Drift raised through the pool: the job exits 6)
    earthd.raise_open_files()
    # (a terrain block process's settings: roads, grading, measured widths, surface, airports, sea, gas stations)
    bw.init(cache, False, True, True, True, True, None, logging.WARNING, bw.AIRPORTS_POINTER, True, 0, None, True)
    rec = open(out_jsonl, "a")
    orig_store = plancache.PlanCache.store
    orig_facts = roads._facts_store

    def facts(feats, kind, extra, data):
        orig_facts(feats, kind, extra, data)
        cid = feats.__dict__.get("_bnge_cell")
        if cid is None or roads._facts_key(feats, kind, extra) is None:
            return
        cell = tuple(int(v) for v in cid[0].split("/"))
        if cell[0] != decisions.CELL_Z or roadz.hk_cell(cell) or roadz.tlm_tags(cell):
            return
        rec.write(json.dumps({"facts": kind, "layer": cid[1], "extra": extra, "cell": cid[0], "versions": cid[2],
                              "data": json.dumps(data)}) + "\n")
        rec.flush()
    plancache.PlanCache.store = _recording_store(orig_store, rec, roadz)
    roads._facts_store = facts
    lat0, lon0 = cells[0][3], cells[0][4]
    md = bw._s.md
    # (the weekly datasets' builds known before anything is planned or keyed: a cold cache's first workers planned
    # without the lane / rail tags, their plans keyed without them, 2026-11-13)
    start = wait_weekly(md)
    if start is None:
        rec.close()
        _close_wit()
        return {"error": "the weekly datasets' manifests could not be had", "versions": None, "vkey": None,
                "doc": None, "cpu_s": time.process_time(), "pid": os.getpid(), "start": None, "end": None}
    g, _ = bw._s.anchor(1, lat0, lon0)
    t0 = time.time()
    for done, (z, x, y, _la, _lo) in enumerate(cells, 1):
        k = mapcells.CellKey(z, x, y)
        try:
            w, s, e, n = k.bounds()
            lat = np.linspace(s, n, 3)
            lon = np.linspace(w, e, 3)
            LA, LO = np.meshgrid(lat, lon)
            g.prepare(LA.ravel(), LO.ravel())       # (the cell's plans and every neighbour's facts they read)
            f = md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
            if f is not None and len(f):
                for i in range(len(f)):
                    roads.level_ranges(f, i)
                for lh in (False, True):
                    roads.road_specs(f, None, bw._s.widths, lh)
                    roads.road_specs(f, None, None, lh)
        except Exception as ex:          # (a cell short of something: left out, players plan it themselves)
            print(f"worker {wid}: cell {k}: {type(ex).__name__}: {ex}", flush=True)
        if done % 5 == 0:
            print(f"worker {wid}: {done}/{len(cells)} cells, {time.time() - t0:.0f} s", flush=True)
    rec.close()
    v = md.versions()
    vv = decisions.vkey(v)
    out = {"versions": json.loads(json.dumps(v, sort_keys=True)), "vkey": vv[0] if vv else None,
           "doc": decisions.vkey_doc(v), "cpu_s": time.process_time(), "pid": os.getpid(), "start": start,
           "end": weekly_of(v)}
    if weekly_of(v) != start:
        out["error"] = f"a weekly dataset's build changed during the run ({start} -> {weekly_of(v)})"
    _close_wit()
    return out


def _close_wit():
    """The worker's witness file ended ({"end": n}) at its clean exit (joinwit.close_file; off: nothing)."""
    import joinwit
    joinwit.close_file()


WEEKLY_WAIT_S = 180.0


def weekly_of(versions):
    if not isinstance(versions, dict):
        return None
    # (dedecks only where versions() has it: absent with the source off)
    return {k: versions.get(k) for k in WEEKLY_KEYS if k != "dedecks" or k in versions}


def wait_weekly(md, wait_s=None, sleep=time.sleep):
    """The weekly datasets' builds ({rails, lanes, stations, osmtags}) once every one is known (each manifest asked,
    again every 10 s for up to wait_s), or None. Planning without them would make plans without their tags."""
    srcs = [getattr(md, a, None) for a in ("rail_tags", "lane_tags", "station_tags")]
    t0 = time.monotonic()
    wait_s = WEEKLY_WAIT_S if wait_s is None else wait_s
    while True:
        for src in srcs:
            if src is not None:
                src.version()
        if hasattr(md, "osm_tags_build"):
            md.osm_tags_build()             # (the OSM road tags' build of the run, decided)
        import roadz
        if roadz.ON and roadz.DE_ON:
            import dedom
            dedom.identity()                # (Germany's measured decks' build of the run, decided)
        got = weekly_of(md.versions())
        if all(got.get(k, 0) is not None for k in WEEKLY_KEYS):
            return got
        if time.monotonic() - t0 >= wait_s:
            return None
        sleep(10.0)


def _rows(f):
    """(rail rows, road rows) of a roads layer (its subtype column)."""
    if f is None or not len(f):
        return 0, 0
    sub = f.attrs.get("subtype")
    rail = sum(1 for v in sub if str(v) == "rail") if sub is not None else 0
    return rail, len(f) - rail


def observe(md, cell):
    """The observer line of cell (PLAN-v6 4.3): its roads layer read as a demand read, the witness the decode left
    on it (f.__dict__["_bnge_wit"]; None: no line, the cell stays unread), the final way ids, the w/ record
    (dec_ways_record: None when not trusted) and the slice digest of the parts the joins read, with the final ids
    ({cell, role: "observer", wb: hex or None, s, reason}). A source on whose join was skipped (no rows to join):
    True for a marker, else one of_cell_route lookup (None: reason "slice")."""
    import decisions
    import fast
    import mapcells
    import mapdata
    import roadz
    z, x, y = (int(v) for v in cell)
    key = mapcells.CellKey(z, x, y)
    f = md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
    w = f.__dict__.get("_bnge_wit") if f is not None else None
    if w is None:
        return None
    line = {"cell": f"{z}/{x}/{y}", "role": "observer", "wb": None, "s": None, "reason": None}
    ids = decisions.ids_of(f)
    if w.poison:
        line["reason"] = str(w.poison)
        return line
    if not (w.good and mapdata._lane_context_whole(f)):
        line["reason"] = "untrusted"
        return line
    have = set(ids)
    if any(not set(q) <= have for q in w.qids.values()):
        line["reason"] = "ids"              # (a join read ways the final layer does not hold)
        return line
    rail, road = _rows(f)
    wb = fast._ef.dec_ways_record(True, ids, rail, road)
    marker = fast._ef.dec_ways_parse(wb)[1]
    sources = decisions.weekly_of(md)
    parts = []                              # (slice_digest's order: dedecks, osmtags, rails, lanes)
    if roadz.de_cell((z, x, y)):
        import dedom
        ident = dedom.identity()
        if ident is None:
            line["reason"] = "slice"
            return line
        parts.append(("dedecks", ident))
    if "osmtags" in sources:
        t = sources["osmtags"]
        if t is None:
            parts.append(("osmtags", None))
        else:
            got = w.parts.get("osmtags")
            v = got[0] if got is not None else t.cell_slice(key, True)
            if v is None:
                line["reason"] = "slice"
                return line
            parts.append(("osmtags", v))
    for name in ("rails", "lanes"):
        t = sources.get(name)
        if t is None:
            parts.append((name, None))
            continue
        if marker:
            parts.append((name, True))
            continue
        sh = w.refs.get(name)
        if sh is None:                      # (on, its join skipped: the shard of_cell's order gives)
            sh, _via = t.of_cell_route(key)
            if sh is None:
                line["reason"] = "slice"
                return line
        parts.append((name, decisions._shard_slice(sh, (z, x, y), ids, name == "lanes")))
    line["wb"] = wb.hex()
    line["s"] = fast._ef.dec_slice_digest(parts, joinfree=marker)
    return line


def _ways_worker(args):
    """The observer (PLAN-v6 4.3) over cells in this fresh process: one line per cell into the witness file
    (joinwit, BNGE_JOIN_WITNESS = the attempt), the file ended at a clean exit. Returns {pid, start, end, versions}."""
    cache, cells, wid = args
    import logging
    import blockworker as bw
    import earthd
    import joinwit
    check_env(cache)
    earthd.raise_open_files()
    bw.init(cache, False, True, True, True, True, None, logging.WARNING, bw.AIRPORTS_POINTER, True, 0, None, True)
    md = bw._s.md
    start = wait_weekly(md)
    if start is None:
        _close_wit()
        return {"error": "the weekly datasets' manifests could not be had", "pid": os.getpid(), "start": None,
                "end": None, "versions": None}
    for c in cells:
        try:
            line = observe(md, c)
        except Exception as ex:          # (no line: the cell is observed again, or its items are left out)
            print(f"ways worker {wid}: cell {c}: {type(ex).__name__}: {ex}", flush=True)
            continue
        if line is not None:
            joinwit._write(line)
    v = md.versions()
    _close_wit()
    return {"pid": os.getpid(), "start": start, "end": weekly_of(v), "versions": json.loads(json.dumps(v))}


def _pool_map(fn, jobs):
    """fn over jobs in fresh spawned processes (one task each: a worker's witness file is its own)."""
    with multiprocessing.get_context("spawn").Pool(len(jobs), maxtasksperchild=1) as pool:
        return pool.map(fn, jobs, chunksize=1)


def plan_area(cache, cells, procs, work, label, attempt=None, pool_map=None):
    """Plan cells in procs processes (PASSES passes: what was short of something is planned again), each pass a plan
    run of its own (BNGE_PLAN_RUN = <attempt>_p<pass>). Returns ([records], [worker results], final versions)."""
    import plancache
    pool_map = pool_map or _pool_map
    os.makedirs(work, exist_ok=True)
    todo, results, jobs = cells, [], []
    t0 = time.time()
    final = None
    import pagesdata                        # (one build of each weekly dataset in every worker of the build)
    pagesdata.ensure_session(cache)
    for pass_ in range(PASSES):
        # (a new run: the last run's short plans are not read again; never shared between attempts)
        plancache.start_run(cache, run_id=f"{attempt}_p{pass_}" if attempt else None)
        pj = [(cache, todo[i::procs], os.path.join(work, f"{label}_p{pass_}w{i}.jsonl"), i) for i in range(procs)]
        pj = [j for j in pj if j[1]]
        for j in pj:
            if os.path.exists(j[2]):
                os.remove(j[2])
        got = pool_map(_worker, pj)
        results += got
        jobs += pj
        final = final_versions(got)
        have = complete_cells(_records(jobs), final)
        todo = [c for c in cells if (c[0], c[1], c[2]) not in have]
        print(f"{label} pass {pass_ + 1}: {len(cells) - len(todo)}/{len(cells)} cells' plans complete, "
              f"{time.time() - t0:.0f} s", flush=True)
        if not todo:
            break
    return list(_records(jobs)), results, final


def ways_area(cache, cells, procs, att, pool_map=None):
    """The observer over cells (sorted) in procs fresh processes; a cell without an observer line is observed again
    in a new pool, up to PASSES. The lines are in the attempt's witness files; returns the workers' results."""
    pool_map = pool_map or _pool_map
    todo, results = sorted(tuple(c) for c in cells), []
    for _ in range(PASSES):
        jobs = [(cache, todo[i::procs], i) for i in range(procs)]
        jobs = [j for j in jobs if j[1]]
        results += pool_map(_ways_worker, jobs)
        seen = {ln["cell"] for ln in read_wit(att, [r["pid"] for r in results]) if ln.get("role") == "observer"}
        todo = [c for c in todo if "/".join(str(v) for v in c) not in seen]
        if not todo:
            break
    return results


# --- the witness files and agreement (PLAN-v6 4.4, 1.5) ------------------------------------------------------------
def read_wit(att, pids):
    """Every line of every witness file of the attempt (<att>/wit/<pid>.jsonl), the end lines left out. WitnessError
    (the attempt fails) when a started worker's file is missing, a line does not parse, or a file (each of its
    segments: one per task of a process) does not end with {"end": <its lines>}. No worker: an error too."""
    if not pids:
        raise WitnessError("no worker's witness: empty evidence is never agreement")
    d = os.path.join(att, "wit")
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".jsonl"))
    except OSError:
        names = []
    missing = sorted({str(p) for p in pids} - {n[:-6] for n in names})
    if missing:
        raise WitnessError(f"witness files missing: workers {', '.join(missing)}")
    out = []
    for n in names:
        try:
            with open(os.path.join(d, n), "rb") as fh:
                text = fh.read().decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise WitnessError(f"{n}: {e}")
        if not text.endswith("\n"):
            raise WitnessError(f"{n}: not whole (its last line cut)")
        count, closed = 0, False
        for ln in text.splitlines():
            try:
                doc = json.loads(ln)
            except ValueError:
                raise WitnessError(f"{n}: a line that does not parse")
            if not isinstance(doc, dict):
                raise WitnessError(f"{n}: a line that is not an object")
            if set(doc) == {"end"}:
                if doc["end"] != count:
                    raise WitnessError(f"{n}: {count} lines, its end line says {doc['end']}")
                count, closed = 0, True
                continue
            if not isinstance(doc.get("cell"), str):
                raise WitnessError(f"{n}: a line without its cell")
            out.append(doc)
            count, closed = count + 1, False
        if not closed:
            raise WitnessError(f"{n}: no end line (the worker did not exit cleanly)")
    return out


def agree(lines):
    """({cell: {"wb", "s", "parts"}}, {cell: why not}) of witness lines (PLAN-v6 4.4): a cell has a record iff no
    line of it is poisoned, exactly one distinct observer (wb, s) with no reason, and every good decode /
    lane_context line gives each part name one [value, via]. Lines not good are otherwise ignored. Why not: the
    poison, the observer's reason, "unread" (no observer line) or "disagree"."""
    by = {}
    for ln in lines:
        by.setdefault(ln["cell"], []).append(ln)
    recs, why = {}, {}
    for cell in sorted(by):
        ls = by[cell]
        poison = sorted({str(ln["poison"]) for ln in ls if ln.get("poison")})
        if poison:
            why[cell] = poison[0]
            continue
        obs = [ln for ln in ls if ln.get("role") == "observer"]
        if not obs:
            why[cell] = "unread"
            continue
        reasons = sorted({str(ln["reason"]) for ln in obs if ln.get("reason")})
        if reasons:
            why[cell] = reasons[0]
            continue
        got = {(ln.get("wb"), ln.get("s")) for ln in obs}
        if len(got) != 1 or None in next(iter(got)):
            why[cell] = "disagree"
            continue
        parts, ok = {}, True
        for ln in ls:
            if ln.get("role") not in ("decode", "lane_context") or ln.get("good") is not True:
                continue
            for name, v in (ln.get("parts") or {}).items():
                if name in parts and parts[name] != v:
                    ok = False
                parts.setdefault(name, v)
        if not ok:
            why[cell] = "disagree"
            continue
        wb, s = next(iter(got))
        recs[cell] = {"wb": wb, "s": s, "parts": dict(sorted(parts.items()))}
    return recs, why


def ways_of(records):
    """{(z, x, y): (w/ bytes, slice digest)} of agree()'s records."""
    return {tuple(int(v) for v in c.split("/")): (bytes.fromhex(r["wb"]), r["s"]) for c, r in records.items()}


def final_versions(results):
    """The map data's versions every worker of a pass ended with (weekly builds included), or None (they differ, or
    a worker failed)."""
    vs = {json.dumps(r.get("versions"), sort_keys=True) for r in results}
    if len(vs) != 1 or any(r.get("error") for r in results):
        return None
    return json.loads(vs.pop())


def _same(versions, final):
    if versions is None or final is None:
        return False
    if isinstance(versions, str):
        versions = json.loads(versions)
    return json.dumps(versions, sort_keys=True) == json.dumps(final, sort_keys=True)


def complete_cells(records, final):
    """The cells whose plans records were made with the final versions: only those are packed (pack), so only those
    count as done; a record keyed with other versions (a cold cache's first plans, before the weekly manifests came)
    leaves its cell to be planned again."""
    return {tuple(r["plans"]) for r in records if "plans" in r and _same(r.get("versions"), final)}


def _records(jobs):
    for j in jobs:
        if os.path.exists(j[2]):
            with open(j[2]) as f:
                for ln in f:
                    yield json.loads(ln)


# --- packing -------------------------------------------------------------------------------------------------------
def block_items(records, ways, final, place, why=None, meta=None):
    """({(bx, by): {item key: (bytes, npz)}}, [findings]) of the records made with the final versions for cells of
    place (a set of (z, x, y)), each key with its ring's digest (decisions.dep_digest of the ways' slice digests,
    ways {(z, x, y): (w/ bytes, slice digest)}), and each block's ring cells' w/ records. An item whose ring has a
    cell without a record is left out (players plan it): a ring_missing finding with the cells and why (why: agree's).
    The same full key made again with other bytes: ItemsDisagree. meta: {full key: (cell, ring)} filled."""
    import decisions
    by_block, missing = {}, []
    why = why or {}

    def dep(cell, r):
        sl, gone = [], []
        for c in decisions.ring(cell, r):
            w = ways.get(tuple(c))
            if w is None or w[1] is None:
                cs = "/".join(str(v) for v in c)
                gone.append([cs, why.get(cs, "unread")])
                continue
            sl.append((c, w[1]))
        if gone:
            return None, gone
        return decisions.dep_digest(sl), [c for c, _ in sl]

    def add(cell, key, data, is_npz, r):
        d, ring_cells = dep(cell, r)
        if d is None:
            missing.append({"category": "ring_missing", "key": key, "cells": ring_cells})
            return
        items = by_block.setdefault(decisions.block_of(cell), {})
        full = f"{key}@{d}"
        had = items.get(full)
        if had is not None and had[0] != data:
            raise ItemsDisagree(f"items_disagree: {full} made twice with other bytes")
        items[full] = (data, is_npz)
        if meta is not None:
            meta[full] = (tuple(cell), r)
        for c in ring_cells:
            items[decisions.ways_key(c)] = (ways[tuple(c)][0], False)
    for r in records:
        if "plans" in r:
            cell = tuple(r["plans"])
            if cell not in place or not _same(r.get("versions"), final):
                continue
            try:
                with open(r["path"], "rb") as f:
                    data = f.read()
            except OSError:
                missing.append({"category": "plan_unreadable", "key": decisions.plans_key(r["sig"], cell),
                                "cells": []})
                continue
            add(cell, decisions.plans_key(r["sig"], cell), data, True, decisions.RING_PLANS)
        elif "facts" in r:
            cell = tuple(int(v) for v in r["cell"].split("/"))
            if cell not in place or not _same(r["versions"], final):
                continue
            add(cell, decisions.facts_key(r["layer"], r["facts"], r["extra"], r["cell"]), r["data"].encode("utf-8"),
                False, decisions.RING_FACTS)
    return by_block, missing


def pack_job(by_block, out, vkey_bytes, seed):
    """A job's blocks (only its own items; the merge is assemble's) as <out>/12/<bx>/<by>.<h>.bngd, signed.
    Returns {"bx/by": [full keys]}."""
    import decisions
    keys = {}
    for (bx, by), items in sorted(by_block.items()):
        body = fast_ef().dec_pack_block(decisions.BLOCK_Z, bx, by, vkey_bytes,
                                        [(k, v[0], v[1]) for k, v in sorted(items.items())], seed)
        h = hashlib.sha256(body).hexdigest()[:decisions.HASH_HEX]
        decisions._write(os.path.join(out, str(decisions.BLOCK_Z), str(bx), f"{by}.{h}.{decisions.Store.EXT}"), body)
        keys[f"{bx}/{by}"] = sorted(items)
    return keys


def fast_ef():
    import fast
    return fast._ef


def _index(root):
    try:
        with open(os.path.join(root, "current.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def pack(by_block, out, vkey_hex, vkey_bytes, doc, seed, built_by, store=None, npz=None):
    """by_block's items into their blocks under <out>/d<FORMAT>/<vkey>/12/<x>/<y>.<h>.bngd (h: the file's own sha256,
    16 hex; merged with the block's current file: its items kept unless made again, by base key), signed; the
    current names in current.json, the replaced ones in retired.json (with when: run.py prune-out removes them after
    a grace period, so a client holding the old manifest still finds them); the manifest rewritten. Returns
    {(bx, by): bytes}. store: the product's layout (a decisions.Store class: decisions.Store, lidarz.Store), npz(key):
    is a kept item numpy's npz (the decision plans)."""
    import decisions
    import fast
    store = store or decisions.Store
    npz = npz or (lambda k: k.startswith("p/"))
    kw = {} if store.DOMAIN == "dec" else {"domain": store.DOMAIN}
    ext = store.EXT
    root = os.path.join(out, f"{store.PREFIX}{store.LAYOUT}", vkey_hex)
    os.makedirs(root, exist_ok=True)
    cur = _index(root)
    try:
        with open(os.path.join(root, "retired.json")) as f:
            retired = json.load(f)
    except (OSError, ValueError):
        retired = {}
    pub = fast._ef.dec_public_key(seed)
    sizes = {}
    for (bx, by), items in sorted(by_block.items()):
        name = f"{bx}/{by}"
        old_h = cur.get(name)
        if old_h:                       # (a block built before: its items kept unless made again now)
            with open(os.path.join(root, str(decisions.BLOCK_Z), str(bx), f"{by}.{old_h}.{ext}"), "rb") as f:
                old = f.read()
            fast._ef.dec_verify_block(old, decisions.BLOCK_Z, bx, by, vkey_bytes, [pub], **kw)
            made = {decisions.base_key(k) for k in items}
            for k in fast._ef.dec_block_info(old, **kw)[4]:
                if decisions.base_key(k) not in made:
                    items[k] = (fast._ef.dec_block_item(old, k, **kw), npz(k))
        body = fast._ef.dec_pack_block(decisions.BLOCK_Z, bx, by, vkey_bytes,
                                       [(k, v[0], v[1]) for k, v in sorted(items.items())], seed, **kw)
        h = hashlib.sha256(body).hexdigest()[:decisions.HASH_HEX]
        decisions._write(os.path.join(root, str(decisions.BLOCK_Z), str(bx), f"{by}.{h}.{ext}"), body)
        if old_h and old_h != h:
            retired[f"{decisions.BLOCK_Z}/{bx}/{by}.{old_h}.{ext}"] = time.time()
        cur[name] = h
        sizes[(bx, by)] = len(body)
    decisions._write(os.path.join(root, "retired.json"), json.dumps(retired, sort_keys=True).encode())
    decisions._write(os.path.join(root, "current.json"), json.dumps(cur, sort_keys=True).encode())
    blocks = sorted([int(k.split("/")[0]), int(k.split("/")[1]), h] for k, h in cur.items())
    man = {"format": store.LAYOUT, "vkey": vkey_hex, "doc": doc, "blocks": blocks,
           "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "builder": built_by,
           "key": pub.hex()[:16]}
    decisions._write(os.path.join(root, store.MANIFEST),
                     fast._ef.dec_make_manifest(json.dumps(man, sort_keys=True).encode("utf-8"), seed, **kw))
    return sizes


def read_seed(path):
    with open(path) as f:
        s = bytes.fromhex(f.read().strip())
    if len(s) != 32:
        raise SystemExit(f"{path}: not a 32-byte hex seed")
    return s


def _load_json(path, what):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as e:
        raise Usage(f"{what} ({path}): {e}")


def write_atomic(path, body):
    """body (bytes) at path by tmp + fsync + rename + fsync of the folder."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "wb") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _commit():
    import subprocess
    try:
        return subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=30).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def cmd_expand(a):
    """inventory.json of the run (PLAN-v6 6.2.3): its jobs from places.txt, by integers."""
    run = a.run
    cfg = check_config(_load_json(os.path.join(run, "config.json"), "config"))
    pins = _load_json(os.path.join(run, "pins.json"), "pins")
    if os.path.exists(os.path.join(run, "inventory.json")):
        raise Usage("the run has an inventory already (written once)")
    try:
        with open(os.path.join(run, "places.txt"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError as e:
        raise Usage(f"places.txt: {e}")
    jobs = expand(lines, float(cfg.get("km", DEFAULT_KM)))
    if not jobs:
        raise Usage("no job: places.txt names no cells")
    import fast
    inv = {"run_id": os.path.basename(os.path.abspath(run)), "created": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                                      time.gmtime()),
           "commit": _commit(), "native": int(getattr(fast._ef, "VERSION", 0)), "expect_vkey": cfg["expect_vkey"],
           "base_manifest_sha256": a.base, "fingerprint": pins["fingerprint"], "jobs": jobs}
    write_atomic(os.path.join(run, "inventory.json"), canonical(inv))
    print(f"{len(jobs)} jobs, {sum(len(j['cells']) for j in jobs)} cells", flush=True)
    return EXIT_OK


def _md(cache):
    import logging
    import blockworker as bw
    import earthd
    earthd.raise_open_files()
    bw.init(cache, False, True, True, True, True, None, logging.WARNING, bw.AIRPORTS_POINTER, True, 0, None, True)
    return bw._s.md


def cmd_pins(a):
    """pins.json of the run (PLAN-v4 5.6): a discovery session decides every weekly dataset, a pinned session holds
    exactly those builds (its folder in pins.json; run.py passes it to every job), the semantic pins fingerprinted."""
    import shutil
    run = a.run
    cfg = _load_json(os.path.join(run, "config.json"), "config")
    release_env(cfg)
    import decisions
    import pagesdata
    check_env(a.cache)
    first = pagesdata.start_session(a.cache)
    md = _md(a.cache)
    if wait_weekly(md) is None:
        raise Drift("the weekly datasets' manifests could not be had")
    osm = md.osm_tags_build() if hasattr(md, "osm_tags_build") else None
    if osm in (None, "layercake", "none"):
        raise Drift(f"the OSM road tags' build is {osm!r}, not a shard build")
    entries = pagesdata.session_entries(a.cache)
    vers = md.versions()
    vk = decisions.vkey(vers)
    if not vk or vk[0] != cfg["expect_vkey"]:
        raise Drift(f"the vkey is {vk[0] if vk else None}, the config expects {cfg['expect_vkey']}")
    dem = {"release": cfg["dem_release"]}
    try:
        import dem as demmod
        dem["source_id"] = demmod.source_cache_id()
    except (ImportError, AttributeError):
        dem["source_id"] = None
    semantic = {"cip": cfg["cip"], "overture": cfg["overture"], "dem": dem, "weekly_expect": weekly_of(vers),
                "expect_vkey": cfg["expect_vkey"]}
    pins = make_pins(None, entries, semantic)          # (Drift before any session is seeded: a dataset missing)
    sess = pagesdata.seed_session(a.cache, entries)
    if os.path.abspath(first) != os.path.abspath(sess):
        shutil.rmtree(first, ignore_errors=True)
    if pagesdata.session_dir(a.cache) != sess or not os.path.exists(os.path.join(sess, pagesdata.PINS_NAME)):
        raise Drift("the pinned session is not the process's")
    pins["session"] = sess
    verify_pins(pins, a.cache)
    write_atomic(os.path.join(run, "pins.json"), canonical(pins))
    print(json.dumps({"session": sess, "fingerprint": pins["fingerprint"]}), flush=True)
    return EXIT_OK


def cmd_probe(a):
    """The DEM bootstrap (PLAN-v4 5.5), one step per process: a config without dem_release: the release cdn picks
    now is printed (step a); with it: the release env, the map data's versions and the vkey printed (step b)."""
    cfg = check_config(_load_json(a.config, "config"), need_dem=False)
    if not cfg.get("dem_release"):
        import cdn
        import netfetch
        print(json.dumps({"dem_release": cdn.dem_release(netfetch.Fetcher(), a.cache) or "off"}), flush=True)
        return EXIT_OK
    release_env(cfg)
    import decisions
    check_env(a.cache)
    md = _md(a.cache)
    if wait_weekly(md) is None:
        raise Drift("the weekly datasets' manifests could not be had")
    vk = decisions.vkey(md.versions())
    print(json.dumps({"vkey": vk[0] if vk else None, "expect_vkey": cfg["expect_vkey"]}), flush=True)
    return EXIT_OK if vk and vk[0] == cfg["expect_vkey"] else EXIT_DRIFT


def _check_workers(results, expect_vkey, weekly_expect):
    for r in results:
        for k in ("start", "end"):
            if not _same(r.get(k), weekly_expect):
                raise Drift(f"a worker's weekly builds ({k}) {r.get(k)} are not the pinned {weekly_expect}")
        if r.get("vkey") not in (None, expect_vkey):
            raise Drift(f"a worker's vkey {r.get('vkey')} is not {expect_vkey}")
    errs = sorted({r["error"] for r in results if r.get("error")})
    if errs:
        raise JobFailed(f"workers failed: {errs}")


def cmd_job(a):
    """One job of a run (PLAN-v6 6.2.4): plan its cells, observe every ring cell, agree, pack its own blocks, check
    every item's dep against its records, write job.json last. 0 / 5 (failed) / 6 (drift); run.py commits it."""
    import decisions
    run, out = a.run, os.path.abspath(a.out)
    t0 = time.time()
    cfg = check_config(_load_json(os.path.join(run, "config.json"), "config"))
    inv = _load_json(os.path.join(run, "inventory.json"), "inventory")
    pins = _load_json(os.path.join(run, "pins.json"), "pins")
    job = next((j for j in inv.get("jobs", ()) if j.get("job_id") == a.job_id), None)
    if job is None:
        raise Usage(f"job {a.job_id} is not in the run's inventory")
    if os.path.exists(os.path.join(out, "job.json")):
        raise Usage(f"{out}: an attempt folder is never reused")
    env = os.environ.get("BNGE_JOIN_WITNESS")
    if env and os.path.abspath(env) != out:
        raise Usage(f"BNGE_JOIN_WITNESS is {env}, not the attempt {out}")
    os.environ["BNGE_JOIN_WITNESS"] = out
    release_env(cfg)
    import fast
    import mapcells
    fast.require(decisions.SLICE_NATIVE, "decision archives (slice rule 2)")
    check_env(a.cache)
    verify_pins(pins, a.cache)
    expect = cfg["expect_vkey"]
    if inv.get("expect_vkey") != expect or inv.get("fingerprint") != pins.get("fingerprint"):
        raise Drift("the inventory's vkey or fingerprint is not the config's / pins'")
    weekly_expect = pins["semantic"]["weekly_expect"]
    seed = read_seed(a.key)
    cells = [tuple(int(v) for v in c) for c in job["cells"]]
    procs = max(1, min(int(cfg.get("procs", 4)), len(cells)))
    attempt = os.path.basename(out)
    cc = [(z, x, y, *mapcells.CellKey(z, x, y).center()) for z, x, y in cells]
    recs, results, final = plan_area(a.cache, cc, procs, out, "plan", attempt=attempt)
    _check_workers(results, expect, weekly_expect)
    if final is None:
        raise JobFailed("the last pass's workers did not agree on the map data's versions")
    vv = decisions.vkey(final)
    if not vv or vv[0] != expect:
        raise Drift(f"the job's vkey {vv[0] if vv else None} is not {expect}")
    if not _same(weekly_of(final), weekly_expect):
        raise Drift(f"the final weekly builds {weekly_of(final)} are not the pinned {weekly_expect}")
    place = set(cells)
    need = set()
    for c in place:
        need.update(tuple(r) for r in decisions.ring(c, decisions.RING_PLANS))
    wres = ways_area(a.cache, sorted(need), max(1, min(procs, len(need))), out)
    _check_workers(wres, expect, weekly_expect)
    agreed, why = agree(read_wit(out, [r["pid"] for r in results + wres]))
    meta = {}
    by_block, drops = block_items(recs, ways_of(agreed), final, place, why, meta)
    keys = pack_job(by_block, out, vv[1], seed)
    records = {c: {"wb": hashlib.sha256(bytes.fromhex(r["wb"])).hexdigest(), "s": r["s"], "parts": r["parts"]}
               for c, r in sorted(agreed.items())}
    for full, (cell, r) in sorted(meta.items()):      # (every item's dep again, from the records job.json keeps)
        sl = [(c, records["/".join(str(v) for v in c)]["s"]) for c in decisions.ring(cell, r)]
        if f"{decisions.base_key(full)}@{decisions.dep_digest(sl)}" != full:
            raise JobFailed(f"{full}: its dep is not its records'")
    doc = {"job_id": job["job_id"], "attempt": attempt, "cells_sha256": hashlib.sha256(canonical(
        sorted([list(c) for c in cells]))).hexdigest(), "vkey": expect, "fingerprint": pins["fingerprint"],
        "versions": final, "keys": keys, "records": records, "made": len(meta), "drops": drops,
        "stats": {"cells": len(cells), "ring_cells": len(need), "records": len(records),
                  "why": {k: sum(1 for v in why.values() if v == k) for k in sorted(set(why.values()))},
                  "wall_s": round(time.time() - t0, 1),
                  "cpu_s": round(sum(r.get("cpu_s", 0.0) for r in results), 1)}}
    write_atomic(os.path.join(out, "job.json"), canonical(doc))
    print(json.dumps({"job": job["job_id"], "made": len(meta), "drops": len(drops)}), flush=True)
    return EXIT_OK


COMMANDS = {"expand": cmd_expand, "pins": cmd_pins, "probe": cmd_probe, "job": cmd_job}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("expand", "pins", "probe", "job"):
        c = sub.add_parser(name)
        if name == "probe":
            c.add_argument("--config", required=True)
        else:
            c.add_argument("--run", required=True, help="the run folder (config.json, places.txt, pins.json, ...)")
        if name != "expand":
            c.add_argument("--cache", required=True, help="the builder's own cache folder")
        if name == "expand":
            c.add_argument("--base", default=None, help="the remote manifest's sha256 when the run was made")
        if name == "job":
            c.add_argument("--job-id", required=True)
            c.add_argument("--out", required=True, help="this attempt's folder (BNGE_JOIN_WITNESS; never reused)")
            c.add_argument("--key", required=True, help="the signing key's 32-byte seed (hex) file")
    b = sub.add_parser("build")
    b.add_argument("--places", required=True)
    b.add_argument("--km", type=float, default=DEFAULT_KM, help="side of each place's square (km)")
    b.add_argument("--cache", required=True, help="the builder's own cache folder")
    b.add_argument("--out", required=True)
    b.add_argument("--key", required=True, help="the signing key's 32-byte seed (hex) file")
    b.add_argument("--procs", type=int, default=4)
    b.add_argument("--stats", help="write per-place timings / sizes (JSON) here")
    p = sub.add_parser("places")
    p.add_argument("--places", default="@top:200")
    p.add_argument("--km", type=float, default=DEFAULT_KM)
    k = sub.add_parser("make-test-key")
    k.add_argument("path")
    a = ap.parse_args(argv)
    if a.cmd in COMMANDS:
        try:
            return int(COMMANDS[a.cmd](a) or 0)
        except Usage as e:
            code, msg = EXIT_USAGE, e
        except JobFailed as e:
            code, msg = EXIT_FAILED, e
        except Drift as e:
            code, msg = EXIT_DRIFT, e
        print(f"{a.cmd}: {msg}\n  next: {RECOVERY[code]}", file=sys.stderr, flush=True)
        return code
    if a.cmd == "make-test-key":
        seed = os.urandom(32)
        fd = os.open(a.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(seed.hex() + "\n")
        import fast
        print(fast._ef.dec_public_key(seed).hex())
        return 0
    import mapcells
    places = resolve(a.places, a.km)
    if a.cmd == "places":
        cells = set()
        for name, s, w, n, e in places:
            cells |= set(mapcells.cells_for_bbox(s, w, n, e, max_cells=200000))
        km2 = len(places) * a.km * a.km
        print(json.dumps({"places": len(places), "km2": km2, "z14_cells": len(cells),
                          "z12_blocks": len({(c.x >> 2, c.y >> 2) for c in cells}),
                          "first": [p[0] for p in places[:10]]}))
        return 0
    player_env()
    # (every run its own witness folder, set before the map data's modules are imported; the workers inherit it)
    run_tag = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}_{os.getpid()}"
    os.environ["BNGE_JOIN_WITNESS"] = os.path.join(os.path.abspath(a.cache), "dec_work", f"wit.{run_tag}")
    import fast
    import decisions
    fast.require(decisions.SLICE_NATIVE, "decision archives")
    seed = read_seed(a.key)
    os.makedirs(a.cache, exist_ok=True)
    # (this process prunes the map-data mirror its workers write: tq1660 design 2; the workers only signal)
    import mapdata
    start_pruner = getattr(mapdata, "start_pruner", None)   # (a --tree/--server-dir checkout may predate it)
    if start_pruner is not None:
        start_pruner(a.cache)
    # (what earthd's main process does before its workers start, where it changes plans: the airports' runways
    # graded from its copy of OurAirports; the DEM packs' release from the switch file)
    import airports
    import cdn
    import netfetch
    airports.Store(a.cache, netfetch.Fetcher()).load()
    if "BNGE_DEM_CDN" not in os.environ:
        os.environ["BNGE_DEM_CDN"] = cdn.dem_release(netfetch.Fetcher(), a.cache) or "off"
    # (the Overture release players' apps pick, or BNGE_OVERTURE_RELEASE for a candidate: in the vkey)
    import overturepick
    print("Overture release", overturepick.choose_for_process(a.cache), flush=True)
    work = os.path.join(a.cache, "dec_work")
    stats = []
    for name, s, w, n, e in places:
        keys = mapcells.cells_for_bbox(s, w, n, e, max_cells=200000)
        cells = [(c.z, c.x, c.y, *c.center()) for c in keys]
        label = re.sub(r"[^A-Za-z0-9]+", "_", name)[:40]
        t0, c0 = time.time(), os.times()
        att = os.path.join(work, f"{label}.{run_tag}")
        os.environ["BNGE_JOIN_WITNESS"] = att       # (this place's workers' witness files: spawned after this)
        recs, results, final = plan_area(a.cache, cells, min(a.procs, len(cells)), att, label,
                                         attempt=f"{label}.{run_tag}")
        errs = sorted({r["error"] for r in results if r.get("error")})
        if final is None or errs:
            print(f"{name}: the last pass's workers did not agree on the map data's versions or failed ({errs}): "
                  "not packed", flush=True)
            continue
        vv = decisions.vkey(final)
        vk, doc = vv[0], decisions.vkey_doc(final)
        vkb = vv[1]
        place = {(c[0], c[1], c[2]) for c in cells}
        need = set()
        for c in place:
            need.update(decisions.ring(c, decisions.RING_PLANS))
        wres = ways_area(a.cache, need, min(a.procs, len(need)), att)
        weekly = {json.dumps(r.get(k), sort_keys=True) for r in wres for k in ("start", "end")}
        weekly = json.loads(weekly.pop()) if len(weekly) == 1 else None
        if weekly != weekly_of(final):
            print(f"{name}: the weekly slices were made with other builds ({weekly}) than the plans "
                  f"({weekly_of(final)}): not packed", flush=True)
            continue
        try:
            agreed, why = agree(read_wit(att, [r["pid"] for r in results + wres]))
            by_block, missing = block_items(recs, ways_of(agreed), final, place, why)
        except JobFailed as e:
            print(f"{name}: {e}: not packed", flush=True)
            continue
        sizes = pack(by_block, a.out, vk, vkb, doc, seed, {"native": int(fast._ef.VERSION),
                                                            "tool": "build_decisions 2"})
        c1 = os.times()
        st = {"place": name, "bbox": [s, w, n, e], "cells": len(cells), "vkey": vk,
              "plans": sum(1 for r in recs if "plans" in r), "facts": sum(1 for r in recs if "facts" in r),
              "items": sum(len(v) for v in by_block.values()), "weekly": weekly,
              "wall_s": round(time.time() - t0, 1),
              "cpu_s": round(sum(r["cpu_s"] for r in results) + (c1.user - c0.user) + (c1.system - c0.system), 1),
              "blocks": {f"{bx}/{by}": sz for (bx, by), sz in sizes.items()}}
        stats.append(st)
        print(json.dumps(st), flush=True)
    if a.stats:
        with open(a.stats, "w") as f:
            json.dump(stats, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
