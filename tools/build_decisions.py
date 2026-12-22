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


class Verdict(JobFailed):
    """assemble's findings not excused by --accept: no generation."""

    def __init__(self, findings):
        self.findings = findings
        super().__init__(f"{len(findings)} findings not excused (no generation):\n" + "\n".join(
            "    " + json.dumps(f, sort_keys=True) for f in findings))


class Drift(Exception):
    """Exit 6: environment, pin or version drift."""


def canonical(v):
    """Canonical JSON bytes (sorted keys, no spaces)."""
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def check_config(cfg, need_dem=True, need_vkey=True):
    """A run's config ({places_file, km, procs, overture, dem_release, cip: {"mode": "on", "release", "build"} |
    {"mode": "off"}, expect_vkey, accept}), or Usage. The probe needs neither dem_release (step a) nor expect_vkey
    (what it discovers)."""
    if not isinstance(cfg, dict):
        raise Usage("config: not a JSON object")
    for k in ("overture",) + (("expect_vkey",) if need_vkey else ()) + (("dem_release",) if need_dem else ()):
        if not isinstance(cfg.get(k), str) or not cfg[k]:
            raise Usage(f"config: {k} missing (a string)")
    cip = cfg.get("cip")
    if not isinstance(cip, dict) or cip.get("mode") not in ("on", "off"):
        raise Usage('config: cip must be {"mode": "on", "release", "build"} or {"mode": "off"}')
    if cip["mode"] == "on" and not all(isinstance(cip.get(k), str) and cip[k] for k in ("release", "build")):
        raise Usage("config: cip on needs its release and build")
    return cfg


FROZEN_FIRST = ("cip", "mtrelease", "dem", "cdn", "decisions", "mapdata")   # (read the release's env at import)


def release_env(cfg, modules=None, need_vkey=True):
    """The release's frozen environment (PLAN-v4 5.5, v6 4.2), before any server module that reads it is imported:
    the player's switches (player_env), the CIP mode and build, the explicit DEM release, the Overture release, the
    decision archives off. Drift when one of FROZEN_FIRST was imported already. Workers inherit it."""
    check_config(cfg, need_vkey=need_vkey)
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
    os.environ["BNGE_DEC_NS"] = "off"           # (revisit.NS_ENV: its keys are the plain ones, tq557 D3 S7 / S9)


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


# --- the frozen identities (PLAN-v4 5.5, 5.6; Codex impl r1 P2-A) -----------------------------------------------------------
TAG_SOURCES = ("rail_tags", "lane_tags", "station_tags")    # (the map data's weekly tag datasets with a Manifest)


def _dedecks_manifest():
    """Germany's measured decks' manifest while roadz uses them (roadz.ON and DE_ON), else None. Drift with
    dedom.LOCAL_ENV set: a local folder is no published build a player reads."""
    import roadz
    if not (roadz.ON and roadz.DE_ON):
        return None
    import dedom
    if os.environ.get(dedom.LOCAL_ENV):
        raise Drift(f"{dedom.LOCAL_ENV} is set: the German decks would be a local folder's, not a published build")
    return dedom.manifest()


def decide_weekly(md):
    """{ident: build or None} of every weekly manifest the run reads, each one's own manifest decided for the run
    and required in the pins (Codex impl r1/r2 P2-A): the tag datasets' (Manifest.build(): under a CIP pin version()
    answers the pin and leaves the manifest undecided), the OSM road tag shards' (required: Drift without them) and
    the German decks' while on. pagesdata.session_entries skips an entry it cannot read, so a build answered is no
    proof its body was captured: make_pins drifts on a required ident without one."""
    mans = [getattr(getattr(md, name, None), "manifest", None) for name in TAG_SOURCES]
    shards = md._osm_shards()
    osm = getattr(getattr(shards, "pages", None), "manifest", None)
    if osm is None:
        raise Drift("the OSM road tag shards have no manifest (off or no fetcher): the release joins their build")
    mans += [osm, _dedecks_manifest()]
    out = {}
    for m in mans:
        if m is not None:
            out[m.ident()] = m.build()
    return out


def check_effective(cfg, vers):
    """The Overture release the map data reads (versions()' "overture") and the DEM release mtrelease took (an
    invalid one falls back to the app's pin: MT_CDN_RELEASE None) are the config's. Drift otherwise."""
    import mtrelease
    got = vers.get("overture") if isinstance(vers, dict) else None
    if got != cfg["overture"]:
        raise Drift(f"the map data reads Overture {got!r}, the config says {cfg['overture']!r}")
    rel = cfg["dem_release"].strip()
    want = None if rel.lower() in ("", "off", "0", "none") else rel
    if mtrelease.MT_CDN_RELEASE != want:
        raise Drift(f"the DEM release in use is {mtrelease.MT_CDN_RELEASE!r}, the config says {cfg['dem_release']!r}")


def cip_seen(md):
    """The CIP identity the map data really reads: {"mode": "off"} without a reader, else {"mode": "on", "release",
    "build", "data_builds": the weekly builds its build pinned (None: its index cannot be read)}."""
    r = getattr(md, "cip", None)
    if r is None:
        return {"mode": "off"}
    return {"mode": "on", "release": getattr(r, "release", None), "build": r.build,
            "data_builds": dict(r.data_builds()) if r.manifest() is not None else None}


def check_cip(cfg_cip, md):
    """cip_seen(md) checked against the configured mode: on: a reader of the config's release and build whose index
    reads; off: no reader. Drift otherwise (a CIP-on run going on with the weekly data alone, or the other way)."""
    got = cip_seen(md)
    want = {k: cfg_cip.get(k) for k in (("mode", "release", "build") if cfg_cip["mode"] == "on" else ("mode",))}
    if {k: got.get(k) for k in want} != want:
        raise Drift(f"CIP is {({k: got.get(k) for k in ('mode', 'release', 'build')})}, the config says {want}")
    if got["mode"] == "on" and not isinstance(got["data_builds"], dict):
        raise Drift("the CIP build's index cannot be read")
    return got


# --- pins (PLAN-v4 5.6) ------------------------------------------------------------------------------------------------
def make_pins(session, bodies, semantic, required=()):
    """pins.json of a seeded session: {session, semantic: {idents: {ident: sha256(body)}, ...semantic}, fingerprint}.
    Every decided dataset must have a body, and every required ident (decide_weekly's) must be decided (Drift)."""
    for ident in sorted(required):
        if ident not in bodies:
            raise Drift(f"pin {ident}: its manifest is not decided in the session (a weekly dataset missing)")
    idents = {}
    for ident, body in sorted(bodies.items()):
        if not isinstance(body, str):
            raise Drift(f"pin {ident}: no manifest (a weekly dataset missing)")
        idents[ident] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    sem = dict(semantic, idents=idents)
    return {"session": session, "semantic": sem, "fingerprint": hashlib.sha256(canonical(sem)).hexdigest()}


PIN_ENTRY_KEYS = {"ident", "body", "pid", "by", "at"}    # (what pagesdata.session_put writes in a decision file)


def verify_pins(pins, cache):
    """The run's pinned session as pins.json says (read fresh): the process's session, its _pins.json listing exactly
    the pinned idents, each entry file strict (ident and body (str) and no key pagesdata.session_put does not write:
    PIN_ENTRY_KEYS, at its own name) with the pinned sha256. Drift otherwise."""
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
        if not (isinstance(got, dict) and {"ident", "body"} <= set(got) <= PIN_ENTRY_KEYS and got["ident"] == ident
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
                roads.road_specs(f, None, bw._s.widths)     # (on the cell's own driving side, #341)
                roads.road_specs(f, None, None)
        except Exception as ex:          # (a cell short of something: left out, players plan it themselves)
            print(f"worker {wid}: cell {k}: {type(ex).__name__}: {ex}", flush=True)
        if done % 5 == 0:
            print(f"worker {wid}: {done}/{len(cells)} cells, {time.time() - t0:.0f} s", flush=True)
    rec.close()
    v = md.versions()
    vv = decisions.vkey(v)
    out = {"versions": json.loads(json.dumps(v, sort_keys=True)), "vkey": vv[0] if vv else None,
           "doc": decisions.vkey_doc(v), "cpu_s": time.process_time(), "pid": os.getpid(), "start": start,
           "end": weekly_of(v), "cip": cip_seen(md)}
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
                "end": None, "versions": None, "cip": cip_seen(md)}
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
    return {"pid": os.getpid(), "start": start, "end": weekly_of(v), "versions": json.loads(json.dumps(v)),
            "cip": cip_seen(md)}


def _pool_child(conn, fn, job):
    """One _pool_map job in its own spawned process: ("ok", result) or ("err", exception) sent back."""
    try:
        out = ("ok", fn(job))
    except BaseException as e:      # (raised in the parent, as Pool.map would)
        out = ("err", e)
    try:
        conn.send(out)
    except Exception as e:          # (a result or exception that does not pickle)
        conn.send(("err", JobFailed(f"a worker's result could not be sent back ({type(e).__name__}: {e})")))
    conn.close()


def _pool_map(fn, jobs):
    """fn over jobs, each in a fresh spawned process of its own (one task each: a worker's witness file is its own),
    results in jobs' order; a worker's exception is raised once every worker is done. A worker that dies before its
    result (killed, a native abort) is JobFailed (exit 5), the other workers ended, the attempt's folder left as it is
    (Codex tq557 r1 P2-E: Pool.map waited for ever). One Process and Pipe per job, not ProcessPoolExecutor's
    max_tasks_per_child (Python 3.11; the repo declares 3.10: Codex tq557 r2). Every result in: each worker is given
    its normal exit (_EXIT_GRACE_S) and must exit 0 (else JobFailed: a result followed by a failed exit); a worker
    lost: the others terminated. Either way every wait is bounded: SIGTERM, then kill() (Codex tq557 impl r3 P2: a
    worker ignoring SIGTERM, or draining logs in its handler, kept the parent waiting for ever)."""
    from multiprocessing.connection import wait
    ctx = multiprocessing.get_context("spawn")
    procs, conns = [], []
    done = False
    try:
        for job in jobs:
            r, w = ctx.Pipe(duplex=False)
            p = ctx.Process(target=_pool_child, args=(w, fn, job))
            p.start()
            w.close()                   # (the child's end: its death is EOF on r)
            procs.append(p)
            conns.append(r)
        got, pending = [None] * len(jobs), dict(zip(conns, range(len(jobs))))
        while pending:
            for c in wait(list(pending)):
                i = pending.pop(c)
                try:
                    got[i] = c.recv()
                except (EOFError, OSError):
                    procs[i].join(5)
                    raise JobFailed(f"worker {i} died before its result (exit {procs[i].exitcode})")
        done = True
    finally:
        bad = _reap(procs, done)
        for c in conns:
            c.close()
    for kind, val in got:
        if kind == "err":
            raise val
    if bad:
        raise JobFailed("workers sent their results but did not exit cleanly: "
                        + ", ".join(f"worker {i} exit {code}" for i, code in bad))
    return [val for _kind, val in got]


_EXIT_GRACE_S = 120.0       # (results in: the time the workers have, together, for their normal exit)
_TERM_GRACE_S = 10.0        # (after SIGTERM, together)
_KILL_GRACE_S = 10.0        # (after kill(), together)


def _reap(procs, graceful):
    """End procs with bounded waits: graceful (every result in), _EXIT_GRACE_S for their own exit first; then SIGTERM
    to those alive, _TERM_GRACE_S; then kill(), _KILL_GRACE_S. [(index, exitcode)] of those not ended with 0 (None:
    still not ended)."""
    import time

    def join_all(grace):
        end = time.monotonic() + grace
        for p in procs:
            p.join(max(0.0, end - time.monotonic()))
    if graceful:
        join_all(_EXIT_GRACE_S)
    if any(p.is_alive() for p in procs):
        for p in procs:
            if p.is_alive():
                p.terminate()
        join_all(_TERM_GRACE_S)
    if any(p.is_alive() for p in procs):
        for p in procs:
            if p.is_alive():
                p.kill()
        join_all(_KILL_GRACE_S)
    return [(i, p.exitcode) for i, p in enumerate(procs) if p.exitcode != 0]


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
    poison, the observer's reason, "unread" (no observer line) or "disagree". A "record" line (assemble: a committed
    job's record {wb: sha256, s, parts}) counts as one observer line and one good line of its parts, so jobs that
    read a cell's w/ bytes, slice or a part's via differently give it no record (PLAN-v6 1.5)."""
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
        obs = [ln for ln in ls if ln.get("role") in ("observer", "record")]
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
            if ln.get("role") != "record" and (ln.get("role") not in ("decode", "lane_context")
                                               or ln.get("good") is not True):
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
    if os.name == "posix":         # (Windows refuses to open a folder for fsync)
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
           "commit": a.commit or _commit(), "native": int(getattr(fast._ef, "VERSION", 0)),
           "expect_vkey": cfg["expect_vkey"],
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
    cip_now = check_cip(cfg["cip"], md)                 # (the reader by the configured mode; its real data builds)
    required = decide_weekly(md)                        # (each weekly manifest itself, not the CIP pin's answer)
    entries = pagesdata.session_entries(a.cache)
    vers = md.versions()
    check_effective(cfg, vers)
    vk = decisions.vkey(vers)
    if not vk or vk[0] != cfg["expect_vkey"]:
        raise Drift(f"the vkey is {vk[0] if vk else None}, the config expects {cfg['expect_vkey']}")
    dem = {"release": cfg["dem_release"]}
    try:
        import dem as demmod
        dem["source_id"] = demmod.source_cache_id()
    except (ImportError, AttributeError):
        dem["source_id"] = None
    semantic = {"cip": cip_now, "overture": cfg["overture"], "dem": dem, "weekly_expect": weekly_of(vers),
                "expect_vkey": cfg["expect_vkey"]}
    # (Drift before any session is seeded: a dataset missing)
    pins = make_pins(None, entries, semantic, required)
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
    cfg = check_config(_load_json(a.config, "config"), need_dem=False, need_vkey=False)
    if not cfg.get("dem_release"):
        import cdn
        import netfetch
        print(json.dumps({"dem_release": cdn.dem_release(netfetch.Fetcher(), a.cache) or "off"}), flush=True)
        return EXIT_OK
    release_env(cfg, need_vkey=False)
    import decisions
    check_env(a.cache)
    md = _md(a.cache)
    if wait_weekly(md) is None:
        raise Drift("the weekly datasets' manifests could not be had")
    vk = decisions.vkey(md.versions())
    want = cfg.get("expect_vkey")
    print(json.dumps({"vkey": vk[0] if vk else None, "expect_vkey": want}), flush=True)
    if not vk:
        return EXIT_DRIFT
    return EXIT_OK if want in (None, vk[0]) else EXIT_DRIFT       # (equality enforced only when it is given)


def _check_workers(results, expect_vkey, weekly_expect, cip_expect):
    for r in results:
        if r.get("cip") != cip_expect:
            raise Drift(f"a worker's CIP identity {r.get('cip')} is not the pinned {cip_expect}")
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
    import decisions        # (FROZEN_FIRST: only after the release's environment is set)
    import fast
    import mapcells
    fast.require(decisions.SLICE_NATIVE, "decision archives (slice rule 2)")
    check_env(a.cache)
    verify_pins(pins, a.cache)
    expect = cfg["expect_vkey"]
    if inv.get("expect_vkey") != expect or inv.get("fingerprint") != pins.get("fingerprint"):
        raise Drift("the inventory's vkey or fingerprint is not the config's / pins'")
    weekly_expect = pins["semantic"]["weekly_expect"]
    cip_expect = pins["semantic"]["cip"]
    if {k: cip_expect.get(k) for k in ("mode", "release", "build")} != \
            {k: cfg["cip"].get(k) for k in ("mode", "release", "build")}:
        raise Drift(f"the pins' CIP {cip_expect} is not the config's {cfg['cip']}")
    seed = read_seed(a.key)
    cells = [tuple(int(v) for v in c) for c in job["cells"]]
    procs = max(1, min(int(cfg.get("procs", 4)), len(cells)))
    attempt = os.path.basename(out)
    cc = [(z, x, y, *mapcells.CellKey(z, x, y).center()) for z, x, y in cells]
    recs, results, final = plan_area(a.cache, cc, procs, out, "plan", attempt=attempt)
    _check_workers(results, expect, weekly_expect, cip_expect)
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
    _check_workers(wres, expect, weekly_expect, cip_expect)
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
        "versions": final, "vkey_doc": decisions.vkey_doc(final), "keys": keys, "records": records,
        "made": len(meta), "drops": drops,
        "stats": {"cells": len(cells), "ring_cells": len(need), "records": len(records),
                  "why": {k: sum(1 for v in why.values() if v == k) for k in sorted(set(why.values()))},
                  "wall_s": round(time.time() - t0, 1),
                  "cpu_s": round(sum(r.get("cpu_s", 0.0) for r in results), 1)}}
    write_atomic(os.path.join(out, "job.json"), canonical(doc))
    print(json.dumps({"job": job["job_id"], "made": len(meta), "drops": len(drops)}), flush=True)
    return EXIT_OK


# --- assemble (PLAN-v6 5, 6.4) -----------------------------------------------------------------------------------------
def key_cell(k):
    """((z, x, y), ring) of an item key (p/<sig>/<z>_<x>_<y>[@dep] or f/<layer>/<kind>/<extra>/<z>/<x>/<y>[@dep])."""
    import decisions
    b = decisions.base_key(k)
    if b.startswith("p/"):
        return tuple(int(v) for v in b.rsplit("/", 1)[1].split("_")), decisions.RING_PLANS
    if b.startswith("f/"):
        return tuple(int(v) for v in b.rsplit("/", 3)[1:]), decisions.RING_FACTS
    raise ValueError(f"not an item key: {k!r}")


def _cs(c):
    return "/".join(str(int(v)) for v in c)


def _fsync_dir(d):
    if os.name == "nt":         # (Windows refuses to open a folder for fsync)
        return
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _makedirs_synced(path):
    """path's missing folders made top-down, each new one's parent fsynced after it (a new folder is an entry of its
    parent: the first generation's gen/ and gen/<vkey>/, .checked/; Codex tq557 r1 P3)."""
    path = os.path.abspath(path)
    missing, p = [], path
    while not os.path.isdir(p):
        missing.append(p)
        if os.path.dirname(p) == p:
            break
        p = os.path.dirname(p)
    for d in reversed(missing):
        try:
            os.mkdir(d)
        except FileExistsError:
            pass
        _fsync_dir(os.path.dirname(d))


def _write_synced(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _block_file(root, bx, by, h=None):
    """The one block file of (bx, by) under root (with name hash h when given), JobFailed otherwise."""
    import decisions
    d = os.path.join(root, str(decisions.BLOCK_Z), str(bx))
    names = [n for n in (os.listdir(d) if os.path.isdir(d) else ()) if n.startswith(f"{by}.")
             and n.endswith(f".{decisions.Store.EXT}") and (h is None or n == f"{by}.{h}.{decisions.Store.EXT}")]
    if len(names) != 1:
        raise JobFailed(f"{root}: block {bx}/{by}: {len(names)} files")
    with open(os.path.join(d, names[0]), "rb") as fh:
        body = fh.read()
    if _sha(body)[:decisions.HASH_HEX] != names[0].split(".")[1]:
        raise JobFailed(f"{root}: block {bx}/{by}: not the file its name holds")
    return os.path.join(d, names[0]), body


def _items(body):
    ef = fast_ef()
    return {k: ef.dec_block_item(body, k) for k in ef.dec_block_info(body)[4]}


def read_gen(gen, vk, pubs):
    """(gen.json, manifest sha256, {(bx, by): (path, {full key: bytes})}) of a generation folder, every block's name
    hash and signature and the manifest's sha256 (gen.json's) and vkey checked; JobFailed otherwise."""
    import decisions
    try:
        with open(os.path.join(gen, "gen.json"), "rb") as fh:
            gj = json.loads(fh.read())
        with open(os.path.join(gen, decisions.Store.MANIFEST), "rb") as fh:
            mb = fh.read()
    except (OSError, ValueError) as e:
        raise JobFailed(f"generation {gen}: {e}")
    if _sha(mb) != gj.get("manifest_sha256"):
        raise JobFailed(f"generation {gen}: its manifest is not gen.json's")
    try:
        man = json.loads(fast_ef().dec_open_manifest(mb, pubs))
    except ValueError as e:
        raise JobFailed(f"generation {gen}: manifest: {e}")
    if man.get("vkey") != vk or gj.get("vkey") != vk or man.get("format") != decisions.Store.LAYOUT:
        raise Drift(f"generation {gen} is of vkey {man.get('vkey')}, not {vk}")
    vkb = hashlib.sha256(decisions.canonical(man["doc"])).digest()
    blocks = {}
    for bx, by, h in man["blocks"]:
        path, body = _block_file(gen, bx, by, h)
        try:
            fast_ef().dec_verify_block(body, decisions.BLOCK_Z, bx, by, vkb, pubs)
        except ValueError as e:
            raise JobFailed(f"generation {gen}: block {bx}/{by}: {e}")
        blocks[(bx, by)] = (path, _items(body))
    return gj, _sha(mb), blocks


def _find_gen(gens, vk, sha):
    """A local generation of vkey vk whose manifest's sha256 is sha (any: the manifest names every block's bytes)."""
    d = os.path.join(gens, vk)
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else ():
        if n.startswith("."):
            continue
        try:
            with open(os.path.join(d, n, "gen.json"), "rb") as fh:
                if json.loads(fh.read()).get("manifest_sha256") == sha:
                    return os.path.join(d, n)
        except (OSError, ValueError):
            continue
    return None


def read_accept(path):
    """(bytes, [entries]) of an --accept file: [{"vkey", "category", "key", "deps": [str], "note"}]; Usage."""
    try:
        with open(path, "rb") as fh:
            body = fh.read()
        doc = json.loads(body.decode("utf-8"))
    except (OSError, ValueError) as e:
        raise Usage(f"accept ({path}): {e}")
    if not isinstance(doc, list) or not all(
            isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("vkey", "category", "key"))
            and isinstance(e.get("deps"), list) and all(isinstance(d, str) for d in e["deps"]) for e in doc):
        raise Usage(f'accept ({path}): not [{{"vkey", "category", "key", "deps": [str], "note"}}]')
    return body, doc


def _excuse(f):
    return f["category"], f["key"], tuple(f["deps"])


def _read_job(run, j, inv, pubs):
    """(job.json, {(bx, by): {full key: bytes}}) of a committed job, checked against the inventory; JobFailed / Drift."""
    import decisions
    jid = j["job_id"]
    jd = os.path.join(run, "jobs", jid)
    try:
        with open(os.path.join(jd, "job.json"), "rb") as fh:
            d = json.loads(fh.read())
    except (OSError, ValueError) as e:
        raise JobFailed(f"job {jid} not committed ({e}): build --run RUN runs it")
    if d.get("job_id") != jid or d.get("cells_sha256") != _sha(canonical(sorted(list(c) for c in j["cells"]))):
        raise JobFailed(f"job {jid}: job.json is another job's")
    vv = decisions.vkey(d.get("versions"))
    if d.get("vkey") != inv["expect_vkey"] or not vv or vv[0] != inv["expect_vkey"] \
            or d.get("fingerprint") != inv.get("fingerprint"):
        raise Drift(f"job {jid}: vkey / fingerprint not the inventory's")
    if decisions.canonical(d.get("vkey_doc")) != decisions.canonical(decisions.vkey_doc(d["versions"])):
        raise Drift(f"job {jid}: its vkey_doc is not its versions' (under the release's switches)")
    blocks = {}
    for bkey, keys in sorted(d.get("keys", {}).items()):
        bx, by = (int(v) for v in bkey.split("/"))
        _, body = _block_file(jd, bx, by)
        try:
            fast_ef().dec_verify_block(body, decisions.BLOCK_Z, bx, by, vv[1], pubs)
        except ValueError as e:
            raise JobFailed(f"job {jid}: block {bkey}: {e}")
        items = _items(body)
        if sorted(items) != sorted(keys):
            raise JobFailed(f"job {jid}: block {bkey}: its keys are not job.json's")
        blocks[(bx, by)] = items
    for (bx, by), items in blocks.items():      # (every w/ record is the one job.json keeps for its cell)
        for k, v in items.items():
            if k.startswith("w/"):
                rec = d.get("records", {}).get(k[2:].replace("_", "/"))
                if rec is None or rec.get("wb") != _sha(v):
                    raise JobFailed(f"job {jid}: {k} is not its record's")
    return d, blocks


def assemble(run, parent, gens, accept, seed):
    """The run's committed jobs merged onto the parent generation (PLAN-v6 5, 6.4): the jobs' records agreed across
    jobs (agree, "record" lines), equal bytes per full key across jobs (ItemsDisagree), every job item's ring checked
    against the agreed records (ring_missing), per job plan_missing on its own items, the three-way merge per block
    (dec_merge: base = the run's base generation, found locally by the inventory's base_manifest_sha256; parent =
    `parent`, a generation folder or None), lost plan cells, the verdict (--accept), then a generation written under
    <gens>/<vkey>/.tmp-<uuid> (every file and folder fsynced), checked and renamed to <gens>/<vkey>/<gen_id> (fsynced).
    An existing folder of that gen_id must hold a byte-equal gen.json (reused). Returns the generation's folder.
    Usage (zero jobs, inputs) / JobFailed (a job, ItemsDisagree, Verdict, zero plan items) / Drift."""
    import uuid
    import decisions
    ef = fast_ef()
    inv = _load_json(os.path.join(run, "inventory.json"), "inventory")
    cfg = check_config(_load_json(os.path.join(run, "config.json"), "config"))
    jobs = inv.get("jobs") or []
    if not jobs:
        raise Usage("zero jobs: nothing to assemble")
    vk = inv.get("expect_vkey")
    if cfg["expect_vkey"] != vk:
        raise Drift(f"the inventory's vkey {vk} is not the config's {cfg['expect_vkey']}")
    pub = ef.dec_public_key(seed)
    pubs = [pub]
    acc_body, acc = read_accept(accept) if accept else (None, [])
    excused = {_excuse(e) for e in acc if e["vkey"] == vk}

    # --- the jobs, their bytes across jobs, their records agreed
    jd = [(j, *_read_job(run, j, inv, pubs)) for j in jobs]
    docs = {canonical(decisions.vkey_doc(d["versions"])) for _, d, _ in jd}
    if len(docs) != 1:
        raise Drift("the jobs' version docs differ")
    doc = json.loads(docs.pop())
    vkb = hashlib.sha256(decisions.canonical(doc)).digest()
    seen = {}
    for j, _, blocks in jd:
        for items in blocks.values():
            for k, v in items.items():
                if k.startswith("w/"):
                    continue            # (w/ bytes that differ: no record, agree's)
                had = seen.setdefault(k, (v, j["job_id"]))
                if had[0] != v:
                    raise ItemsDisagree(f"items_disagree: {k} made by {had[1]} and {j['job_id']} with other bytes")
    recs, why = agree([dict(r, cell=c, role="record") for _, d, _ in jd for c, r in sorted(d["records"].items())])

    findings, counts_jobs, jkeys, jbytes, mine = [], {}, {}, {}, {}
    for j, d, blocks in jd:
        jid = j["job_id"]
        for dr in d.get("drops", ()):
            deps = sorted(c[0] for c in dr.get("cells", ())) if dr.get("category") == "ring_missing" else []
            findings.append({"category": dr["category"], "key": dr["key"], "deps": deps, "job": jid})
        made_cells = set()
        own = []
        for b, items in sorted(blocks.items()):
            for k in sorted(items):
                if k.startswith("w/"):
                    continue
                cell, r = key_cell(k)
                if k.startswith("p/"):
                    made_cells.add(cell)
                own.append(k)
                ring = [tuple(c) for c in decisions.ring(cell, r)]
                gone = [_cs(c) for c in ring if _cs(c) not in recs]
                if gone:
                    findings.append({"category": "ring_missing", "key": decisions.base_key(k), "deps": sorted(gone),
                                     "why": ",".join(sorted({why.get(c, "unread") for c in gone})), "job": jid})
                    continue
                if f"{decisions.base_key(k)}@{decisions.dep_digest([(c, recs[_cs(c)]['s']) for c in ring])}" != k:
                    raise JobFailed(f"job {jid}: {k}: its dep is not the agreed records'")
                jk = jkeys.setdefault(b, {})
                jk[k] = _sha(items[k])
                jbytes[k] = items[k]
                for c in ring:
                    wk = decisions.ways_key(c)
                    jk[wk] = _sha(items[wk])
                    jbytes[wk] = items[wk]
        mine[jid] = set(own)
        counts_jobs[jid] = {"made": len(own)}
        for c in sorted(tuple(c) for c in j["cells"]):       # (P2-E: before the merge, on the job's own items)
            if c not in made_cells:
                findings.append({"category": "plan_missing", "key": _cs(c), "deps": [], "job": jid})

    # --- base and parent, the merge per block
    if parent:
        pgj, psha, pblocks = read_gen(parent, vk, pubs)
    else:
        psha, pblocks = None, {}
    bsha = inv.get("base_manifest_sha256")
    if bsha is None:
        bblocks = {}
    elif bsha == psha:
        bblocks = pblocks
    else:
        bdir = _find_gen(gens, vk, bsha)
        if bdir is None:
            raise Usage(f"the run's base manifest {bsha} is no local generation (foreign): investigate by hand")
        bblocks = read_gen(bdir, vk, pubs)[2]
    out_blocks, counts_blocks, taken_all = {}, {}, set()
    taken_by = {jid: set() for jid in mine}
    for b in sorted(set(pblocks) | set(jkeys)):
        pitems = pblocks.get(b, (None, {}))[1]
        if b not in jkeys:
            out_blocks[b] = (pblocks[b][0], None)
            counts_blocks[f"{b[0]}/{b[1]}"] = {"kept_parent": sum(1 for k in pitems if not k.startswith("w/")),
                                               "retired": 0, "retired_unreplaced": 0, "linked": True,
                                               "plans": sum(1 for k in pitems if k.startswith("p/"))}
            continue
        bk = {k: _sha(v) for k, v in bblocks.get(b, (None, {}))[1].items()}
        pk = {k: _sha(v) for k, v in pitems.items()}
        take, keep, sup, ret = ef.dec_merge(bk, pk, jkeys[b], decisions.RING_PLANS, decisions.RING_FACTS)
        taken_all.update(k for k in take if not k.startswith("w/"))
        tb = {decisions.base_key(k) for k in take if not k.startswith("w/")}
        new = {k: jbytes[k] for k in take}
        new.update({k: pitems[k] for k in keep})
        counts_blocks[f"{b[0]}/{b[1]}"] = {
            "kept_parent": sum(1 for k in keep if not k.startswith("w/")), "retired": len(ret),
            "retired_unreplaced": sum(1 for k in ret if decisions.base_key(k) not in tb), "linked": False,
            "plans": sum(1 for k in new if k.startswith("p/"))}
        for jid in mine:
            c = counts_jobs[jid]
            taken_by[jid].update(k for k in take if k in mine[jid])
            c["taken"] = c.get("taken", 0) + sum(1 for k in take if k in mine[jid])
            c["superseded"] = c.get("superseded", 0) + sum(1 for k in sup if k in mine[jid])
        if any(not k.startswith("w/") for k in new):
            out_blocks[b] = (None, ef.dec_pack_block(decisions.BLOCK_Z, b[0], b[1], vkb,
                                                     [(k, new[k], k.startswith("p/")) for k in sorted(new)], seed))
    for c in counts_jobs.values():
        c.setdefault("taken", 0)
        c.setdefault("superseded", 0)

    def plan_cells(blocks):
        return {key_cell(k)[0] for items in blocks for k in items if k.startswith("p/")}
    new_cells = plan_cells([pblocks[b][1] for b, (_, body) in out_blocks.items() if body is None]) | \
        plan_cells([_items(body) for _, body in out_blocks.values() if body is not None])
    for c in sorted(plan_cells([v[1] for v in pblocks.values()]) - new_cells):
        findings.append({"category": "lost", "key": _cs(c), "deps": []})

    # --- the verdict
    findings.sort(key=lambda f: (f["category"], f["key"], f["deps"], f.get("job", "")))
    left = [f for f in findings if _excuse(f) not in excused]
    if left:
        raise Verdict(left)
    if not new_cells:
        raise JobFailed("a generation with zero plan items")

    # --- the generation
    names = {}
    for b, (path, body) in out_blocks.items():
        if body is None:
            with open(path, "rb") as fh:
                names[b] = _sha(fh.read())[:decisions.HASH_HEX]
        else:
            names[b] = _sha(body)[:decisions.HASH_HEX]
    man = {"format": decisions.Store.LAYOUT, "vkey": vk, "doc": doc,
           "blocks": sorted([b[0], b[1], h] for b, h in names.items()), "built": inv.get("created"),
           "builder": {"native": inv.get("native"), "tool": "build_decisions assemble", "run_id": inv.get("run_id")},
           "key": pub.hex()[:16]}
    mbody = ef.dec_make_manifest(json.dumps(man, sort_keys=True).encode("utf-8"), seed)
    acc_sha = _sha(acc_body) if acc_body is not None else None
    # (every job's own keys this generation took: client-check checks exactly these (P2-B))
    tbody = canonical({jid: sorted(ks) for jid, ks in sorted(taken_by.items())})
    ident = {"manifest_sha256": _sha(mbody), "run_id": inv.get("run_id"), "parent_manifest_sha256": psha,
             "accept_sha256": acc_sha}
    gen_id = _sha(canonical(ident))[:16]
    gj = dict(ident, gen_id=gen_id, vkey=vk, base_manifest_sha256=bsha, fingerprint=inv.get("fingerprint"),
              taken_sha256=_sha(tbody),
              commit=inv.get("commit"), native=inv.get("native"), config=cfg,
              accept=acc_body.decode("utf-8") if acc_body is not None else None, findings=findings,
              counts={"jobs": counts_jobs, "blocks": counts_blocks, "plans": len(new_cells), "blocks_n": len(names)})
    gbody = canonical(gj)
    vdir = os.path.join(gens, vk)
    final = os.path.join(vdir, gen_id)
    if os.path.exists(final):
        try:
            with open(os.path.join(final, "gen.json"), "rb") as fh:
                same = fh.read() == gbody
        except OSError:
            same = False
        if not same:
            raise JobFailed(f"{final} exists with another gen.json")
        return final
    _makedirs_synced(vdir)
    tmp = os.path.join(vdir, f".tmp-{uuid.uuid4().hex}")
    os.makedirs(tmp)
    dirs = {tmp}
    for b, (path, body) in sorted(out_blocks.items()):
        dst = os.path.join(tmp, str(decisions.BLOCK_Z), str(b[0]), f"{b[1]}.{names[b]}.{decisions.Store.EXT}")
        if body is None:                # (a block no job touches: the parent's file, linked unchanged)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                os.link(path, dst)
            except OSError:
                with open(path, "rb") as fh:
                    _write_synced(dst, fh.read())
        else:
            _write_synced(dst, body)
        dirs.update({os.path.dirname(dst), os.path.dirname(os.path.dirname(dst))})
    _write_synced(os.path.join(tmp, decisions.Store.MANIFEST), mbody)
    _write_synced(os.path.join(tmp, TAKEN), tbody)
    _write_synced(os.path.join(tmp, "gen.json"), gbody)
    for d in sorted(dirs, key=len, reverse=True):
        _fsync_dir(d)
    got = read_gen(tmp, vk, pubs)[2]            # (check(): the temp generation as a reader finds it)
    have = {k for _, items in got.values() for k in items}
    if not taken_all <= have:
        raise JobFailed(f"taken keys missing from the generation: {sorted(taken_all - have)[:5]}")
    os.rename(tmp, final)
    _fsync_dir(vdir)
    return final


TAKEN = "taken.json"       # (in a generation: {job_id: [its keys the generation took]}, canonical)


def checked_path(gen):
    """The record of a successful client-check of the generation gen/<vkey>/<gen_id>: gen/<vkey>/.checked/<gen_id>.json
    (outside the generation, which never changes; a dot name, skipped by every lister)."""
    gen = os.path.abspath(gen)
    return os.path.join(os.path.dirname(gen), ".checked", os.path.basename(gen) + ".json")


def record_check(gen, checked):
    """client-check passed: {gen_id, manifest_sha256, taken_sha256, checked} at checked_path (tmp, fsync, rename;
    a new .checked/ fsynced in its parent). publish refuses a generation without the matching record (P2-B)."""
    gj = _load_json(os.path.join(gen, "gen.json"), "the generation's gen.json")
    if gj.get("gen_id") != os.path.basename(os.path.abspath(gen)):
        raise JobFailed(f"{gen}: its gen.json is of generation {gj.get('gen_id')}")
    path = checked_path(gen)
    _makedirs_synced(os.path.dirname(path))
    write_atomic(path, canonical({"gen_id": gj["gen_id"], "manifest_sha256": gj.get("manifest_sha256"),
                                  "taken_sha256": gj.get("taken_sha256"), "checked": checked}))
    return path


class GenFetcher:
    """netfetch's get() over a generation folder (client-check: the CDN's d<FORMAT>/<vkey>/ is the folder)."""

    def __init__(self, gen, base):
        self.gen, self.base = gen, base

    def get(self, url, kind=None, lane=None):
        import netfetch
        rest = url[len(self.base) + 1:].split("/", 2)[2]          # (d<FORMAT>/<vkey>/<rest>)
        p = os.path.join(self.gen, rest)
        if not os.path.isfile(p):
            raise netfetch.NotFound(url)

        class R:
            pass
        r = R()
        with open(p, "rb") as fh:
            r.body = fh.read()
        return r


def client_check(run, gen, store_dir, sources=None, summary=None):
    """A player's Store on a new empty cache folder reads the generation (PLAN-v6 6.5): the manifest and every block
    the generation's; exactly the keys the generation's taken.json lists per job (assemble's; its sha256 = gen.json's
    taken_sha256), each a job key in the generation: Store.dep == its @dep and Store.item returns bytes. The Store
    keeps every list cell's answer identity over the whole walk (tq557 D3 S9: verify=True; the CIP slices identified
    with the archive off, railtags.TOKENS_ALWAYS): a cell's answer replaced between two lookups fails it,
    verify_identity. Returns {job_id: checked}; JobFailed (a check, a taken key missing, a count short). summary (a
    dict): "island" (n, m): n of the generation's m facts items have an island ring (the archive's ceiling, S2),
    "verified": (dataset, cell) answers held."""
    import decisions
    import railtags
    old = railtags.TOKENS_ALWAYS
    railtags.TOKENS_ALWAYS = True
    try:
        return _client_check(run, gen, store_dir, sources, summary if summary is not None else {})
    except decisions.IdentityChanged as e:
        raise JobFailed(f"verify_identity: {e}")
    finally:
        railtags.TOKENS_ALWAYS = old


def island_line(summary):
    """client-check's island count as printed: "island: n of m facts items"."""
    n, m = summary["island"]
    return f"island: {n} of {m} facts items"


def _client_check(run, gen, store_dir, sources, summary):
    import decisions
    if os.path.exists(store_dir) and os.listdir(store_dir):
        raise Usage(f"{store_dir}: client-check needs a new empty cache folder")
    os.makedirs(store_dir, exist_ok=True)
    inv = _load_json(os.path.join(run, "inventory.json"), "inventory")
    try:
        with open(os.path.join(gen, "gen.json"), "rb") as fh:
            gj = json.loads(fh.read())
        with open(os.path.join(gen, decisions.Store.MANIFEST), "rb") as fh:
            mb = fh.read()
    except (OSError, ValueError) as e:
        raise JobFailed(f"generation {gen}: {e}")
    if _sha(mb) != gj.get("manifest_sha256"):
        raise JobFailed("the generation's manifest is not gen.json's")
    vk = gj["vkey"]
    base = "http://client-check.invalid/dec"
    st = decisions.Store(store_dir, fetcher=GenFetcher(gen, base), base=base, sources=sources, verify=True)
    try:
        man = json.loads(fast_ef().dec_open_manifest(mb, decisions.pubkeys()))
        blocks = st.manifest(vk)
    except ValueError as e:
        raise JobFailed(f"manifest: {e}")
    want = {(int(b[0]), int(b[1])): str(b[2]) for b in man["blocks"]}
    if blocks != want:
        raise JobFailed("the Store's manifest is not the generation's")
    vkb = hashlib.sha256(decisions.canonical(man["doc"])).digest()
    got, gen_keys = {}, set()
    for (bx, by), h in sorted(want.items()):
        g = st.block(vk, vkb, bx, by)
        if g is None or g[0] != h or _sha(g[1])[:decisions.HASH_HEX] != h:
            raise JobFailed(f"block {bx}/{by}: the Store's is not the generation's")
        got[(bx, by)] = g
        gen_keys |= st.keys(vk, bx, by, g)
    facts = sorted(k for k in gen_keys if k.startswith("f/"))      # (S9: the archive's ceiling, island rings only)
    n_island = 0
    for k in facts:
        cell, _ = key_cell(k)
        if st.island(vk, *decisions.block_of(cell), got[decisions.block_of(cell)], cell):
            n_island += 1
    summary["island"] = (n_island, len(facts))
    try:
        with open(os.path.join(gen, TAKEN), "rb") as fh:
            tb = fh.read()
        taken_all = json.loads(tb)
    except (OSError, ValueError) as e:
        raise JobFailed(f"generation {gen}: {TAKEN}: {e}")
    if _sha(tb) != gj.get("taken_sha256"):
        raise JobFailed(f"the generation's {TAKEN} is not gen.json's")
    jobs = inv.get("jobs") or []
    if not isinstance(taken_all, dict) or set(taken_all) != {j["job_id"] for j in jobs}:
        raise JobFailed(f"the generation's {TAKEN} is not of the run's jobs")
    out = {}
    for j in jobs:
        with open(os.path.join(run, "jobs", j["job_id"], "job.json"), "rb") as fh:
            d = json.loads(fh.read())
        own = {k for ks in d.get("keys", {}).values() for k in ks if not k.startswith("w/")}
        taken = taken_all[j["job_id"]]
        # (Codex impl r2 P3: distinct keys, as many as assemble counted for the job in gen.json: a shortened list
        # (its sha256 rewritten in gen.json too) cannot pass with fewer keys checked)
        cj = ((gj.get("counts") or {}).get("jobs") or {}).get(j["job_id"])
        if not isinstance(taken, list) or not all(isinstance(k, str) for k in taken) or len(set(taken)) != len(taken):
            raise JobFailed(f"job {j['job_id']}: its taken keys are not a list of distinct keys")
        if not isinstance(cj, dict) or cj.get("taken") != len(taken):
            raise JobFailed(f"job {j['job_id']}: {len(taken)} taken keys listed, gen.json counts "
                            f"{cj.get('taken') if isinstance(cj, dict) else None}")
        n = 0
        for k in taken:                 # (exactly the keys assemble says this job got in: each one there, checked)
            if k not in own:
                raise JobFailed(f"job {j['job_id']}: {k}: taken but not a key of the job")
            if k not in gen_keys:
                raise JobFailed(f"job {j['job_id']}: {k}: taken but not in the generation")
            cell, r = key_cell(k)
            bx, by = decisions.block_of(cell)
            dep = st.dep(vk, bx, by, got[(bx, by)], cell, r)
            if dep is None or f"{decisions.base_key(k)}@{dep}" != k:
                raise JobFailed(f"job {j['job_id']}: {k}: a player's dep is {dep}")
            if not isinstance(st.item(d["versions"], cell, decisions.base_key(k), r), (bytes, bytearray)):
                raise JobFailed(f"job {j['job_id']}: {k}: a player's Store.item gave no bytes")
            n += 1
        if n != len(taken):
            raise JobFailed(f"job {j['job_id']}: {n} of its {len(taken)} taken keys checked")
        out[j["job_id"]] = n
    summary["verified"] = len(st.verified() or {})
    return out


def check_frozen(run, cfg):
    """Before assembly (Codex impl r1 P2-A): the inventory was made under the run's pins, and the CIP they recorded
    is the config's; every job is then held to the
    inventory's fingerprint (load_job) and its workers were held to the pins' CIP identity (_check_workers). Drift
    otherwise. The fingerprint is recomputed from the semantic pins (Codex impl r2 P2-A), whose Overture and DEM
    releases are the config's. Returns pins.json."""
    pins = _load_json(os.path.join(run, "pins.json"), "pins")
    inv = _load_json(os.path.join(run, "inventory.json"), "inventory")
    sem = pins.get("semantic") if isinstance(pins, dict) else None
    if not isinstance(sem, dict) or not pins.get("fingerprint"):
        raise Drift("pins.json: no semantic pins or no fingerprint")
    if hashlib.sha256(canonical(sem)).hexdigest() != pins["fingerprint"]:
        raise Drift("pins.json: its fingerprint is not its semantic pins' sha256")
    if inv.get("fingerprint") != pins["fingerprint"]:
        raise Drift("the inventory's fingerprint is not the pins'")
    cip, want = sem.get("cip") or {}, cfg["cip"]
    if {k: cip.get(k) for k in ("mode", "release", "build")} != {k: want.get(k) for k in ("mode", "release", "build")}:
        raise Drift(f"the pins' CIP {cip} is not the config's {want}")
    if want["mode"] == "on" and not isinstance(cip.get("data_builds"), dict):
        raise Drift("the pins hold no CIP data builds")
    dem = sem.get("dem")
    if sem.get("overture") != cfg["overture"] or not isinstance(dem, dict) or dem.get("release") != cfg["dem_release"]:
        raise Drift(f"the pins' Overture {sem.get('overture')!r} / DEM {dem!r} are not the config's")
    return pins


def cmd_assemble(a):
    """The run's generation (PLAN-v6 5, 6.4): 0 (its folder printed) / 2 / 5 (a job, items_disagree, the verdict) /
    6. run.py picks the parent and takes the lock."""
    cfg = check_config(_load_json(os.path.join(a.run, "config.json"), "config"))
    release_env(cfg)
    verify_pins(check_frozen(a.run, cfg), a.cache)     # (the seeded session still there before a generation is made)
    parent = None if a.parent == "none" else a.parent
    accept = None if a.accept == "none" else a.accept
    gen = assemble(a.run, parent, a.gens, accept, read_seed(a.key))
    print(json.dumps({"gen": gen}), flush=True)
    return EXIT_OK


def cmd_client_check(a):
    """client-check (PLAN-v6 6.5): the release env, the run's pinned session, bw.init, then client_check on a new
    cache folder under the run's tmp/. 0 / 5 / 6."""
    import uuid
    run = a.run
    cfg = check_config(_load_json(os.path.join(run, "config.json"), "config"))
    release_env(cfg)
    pins = check_frozen(run, cfg)
    verify_pins(pins, a.cache)
    import decisions
    md = _md(a.cache)                   # (held: decisions keeps only a weak reference to the map data)
    if wait_weekly(md) is None:
        raise Drift("the weekly datasets' manifests could not be had")
    # (Codex impl r2 P2-A: the reader, weekly builds and releases this check reads are the frozen ones, so a CIP-on
    # check never goes on through the weekly data alone)
    sem = pins["semantic"]
    cip_now = check_cip(cfg["cip"], md)
    if cip_now != sem["cip"]:
        raise Drift(f"the CIP identity {cip_now} is not the pinned {sem['cip']}")
    vers = md.versions()
    if not _same(weekly_of(vers), sem.get("weekly_expect")):
        raise Drift(f"the weekly builds {weekly_of(vers)} are not the pinned {sem.get('weekly_expect')}")
    check_effective(cfg, vers)
    summary = {}
    got = client_check(run, a.gen, os.path.join(run, "tmp", f"client-check.{uuid.uuid4().hex}"),
                       sources=decisions.weekly_of(md), summary=summary)
    record_check(a.gen, got)
    if "island" in summary:         # (S9: the ceiling of the archive's hit rate, for the D4 decision)
        print(island_line(summary), file=sys.stderr, flush=True)
    print(json.dumps({"checked": got, "island": summary.get("island"), "verified": summary.get("verified")}),
          flush=True)
    return EXIT_OK


COMMANDS = {"expand": cmd_expand, "pins": cmd_pins, "probe": cmd_probe, "job": cmd_job,
            "assemble": cmd_assemble, "client-check": cmd_client_check}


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
            c.add_argument("--commit", default=None, help="the pinned checkout's commit (run.py: ./COMMIT; else git)")
        if name == "job":
            c.add_argument("--job-id", required=True)
            c.add_argument("--out", required=True, help="this attempt's folder (BNGE_JOIN_WITNESS; never reused)")
            c.add_argument("--key", required=True, help="the signing key's 32-byte seed (hex) file")
    c = sub.add_parser("assemble")
    c.add_argument("--run", required=True)
    c.add_argument("--parent", required=True, help="the parent generation's folder, or none")
    c.add_argument("--gens", required=True, help="the generations' root (<gens>/<vkey>/<gen_id>)")
    c.add_argument("--accept", required=True, help="the reviewed findings' JSON, or none")
    c.add_argument("--key", required=True, help="the signing key's 32-byte seed (hex) file")
    c.add_argument("--cache", required=True, help="the builder's own cache folder (the pinned session checked)")
    c = sub.add_parser("client-check")
    c.add_argument("--run", required=True)
    c.add_argument("--gen", required=True, help="the generation's folder")
    c.add_argument("--cache", required=True, help="the builder's own cache folder (map data, the pinned session)")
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
