"""Road plans shared between the server's processes (2026-10-23).

A cell's road plans (grading._Planner._plan_cell: the profiles, the kept carriageways, the tunnels' covers and open
sections) are a pure function of the cell, the map data and elevation, and the grading settings (in the frame of the
cell's planning region, geotiles.PLAN_Z: no anchor in them since 2026-10-29, so every anchor reads them), and
every process that grades needs them: both terrain-block processes (each warmed the cells ahead of the player for
itself) and the road-tile processes. On a Steam Deck a fresh place's teleport spent ~300 CPU-s planning the same
cells up to four times over, of ~1000 CPU-s for its whole world on four cores. Now the first process to plan a cell
writes it here; the others read it, or wait while one is planning it (a lock file) instead of planning it again.

The files: <cache>/plans/<run>/<signature>/<z>_<x>_<y>.npz, the arrays as npz (no pickle) and the
rest as JSON (Spec as its fields). One server run's own (RUN_ENV, set by earthd before its workers start): a plan made
while some elevation was missing stays out of the next run. A stale lock (xproc.STALE_S: a process that died planning)
is taken over; a wait longer than WAIT_S plans the cell here as before; a process waits only for a planner at least as
favoured as itself (xproc.once). Old runs' folders go at server start (prune).
"""
import logging
import json
import hashlib
import io
import os
import shutil
import threading
import time
import zipfile

import numpy as np

import xproc

log = logging.getLogger("earthd.plancache")

WAIT_S = 90.0
LIVE_WAIT_S = 240.0         # s: past WAIT_S a holder still at work is waited for this long by a thread holding no claim
                            # (xproc.once live_s): central London's cells took 2-4 minutes on a busy PC's four server
                            # threads, and each process that stopped waiting at WAIT_S planned them again beside their
                            # planner, slower still for all (a road tile past 300 s, its road processes restarted, 2026-11-13)
LONG_WAIT_S = 20.0          # s: a wait for another process's plans this long is logged (claim)
KEEP_S = 6 * 3600.0         # run folders untouched this long are removed (prune)
VERSIONS_RECHECK_S = 2.0    # s between reads of the map data's versions for the revisit keys (PlanCache.persist)
READS_KEPT = 4096           # cells whose load a thread remembers for is_short / known_complete (PlanCache._note_read)
_UNREAD = object()          # (PlanCache._read: this thread's load did not read the cell)
RUN_ENV = "BNGE_PLAN_RUN"


STAGE_ON = os.environ.get("BNE_STAGE_SHARE", "on") != "off"   # (road stages shared by the run's processes; off: each its own)
STAGE_WAIT_S = 45.0         # s a process waits for another making a cell's road stage before it makes it too
STAGE_SLICE_MS = 200        # ms of that wait between two looks at the waiting job's cancel check


def _stage_ef():
    """The native module's stage functions (earthfast 296), or None when the sharing is off."""
    if not STAGE_ON:
        return None
    import fast
    return fast.native(296, "shared road stages")


def _pack(arrays, g, items):
    """items (arrays of one dtype, shape (n_i, ...)) as one array g (concatenated along the first axis) and g_n
    (the n_i); a dtype per group, as the plans make them (exact round trip)."""
    items = [np.asarray(x) for x in items]
    arrays[g + "_n"] = np.array([len(x) for x in items], np.int64)
    if items:
        if len({(x.dtype.str, x.shape[1:]) for x in items}) != 1:
            raise ValueError(f"plancache: mixed arrays in {g}")
        arrays[g] = np.concatenate(items)


def _split(f, g):
    n = f[g + "_n"]
    if not len(n):
        return []
    return np.split(f[g], np.cumsum(n)[:-1])


def _plans_meta(plans):
    """The JSON fields of plans [(fid, Plan)] (store; _plans_from reads them back)."""
    return [{"fid": fid, "half": p.half, "abut": list(p.abut), "road_half": p.road_half,
             "rid": int(p.rid), "rank": int(getattr(p, "rank", -1)),
             "max_wall": float(p.max_wall), "cut": p.cut is not None,
             "bank": getattr(p, "bank", None) is not None, "steep": bool(getattr(p, "steep", False)),
             "open_tunnel": bool(getattr(p, "open_tunnel", False)),
             **({"tunnel_ramp": True} if getattr(p, "tunnel_ramp", False) else {}),
             **({"tunnel_mouth": True} if getattr(p, "tunnel_mouth", False) else {}),
             **({"surface_width": True} if getattr(p, "surface_width", False) else {}),
             "widen": getattr(p, "widen", None) is not None}
            for fid, p in plans]


def _pack_plans(arrays, plans, pre=""):
    """plans' arrays into arrays (groups p, z, c, b, w; pre before each name: a second list of plans in one file)."""
    _pack(arrays, pre + "p", [p.xy for _f, p in plans])
    _pack(arrays, pre + "z", [p.z for _f, p in plans])
    _pack(arrays, pre + "c", [p.cut for _f, p in plans if p.cut is not None])
    _pack(arrays, pre + "b", [p.bank for _f, p in plans if getattr(p, "bank", None) is not None])
    _pack(arrays, pre + "w", [p.widen for _f, p in plans if getattr(p, "widen", None) is not None])


def _plans_from(meta, f, pre=""):
    """[(fid, Plan)] of the JSON fields meta and the groups of f, an npz or a dict (pre before each name):
    _pack_plans' inverse."""
    from grading import Plan, set_widen
    xys, zs = _split(f, pre + "p"), _split(f, pre + "z")
    cuts, banks = iter(_split(f, pre + "c")), iter(_split(f, pre + "b") if pre + "b_n" in f else [])
    widens = iter(_split(f, pre + "w") if pre + "w_n" in f else [])
    plans = []
    for m, xy, z in zip(meta, xys, zs):
        pl = Plan(xy, z, m["half"], tuple(m["abut"]), next(cuts) if m["cut"] else None, m["road_half"])
        pl.rid, pl.max_wall = m["rid"], m["max_wall"]
        pl.rank = int(m.get("rank", -1))
        pl.steep = bool(m.get("steep", False))
        pl.surface_width = bool(m.get("surface_width", False))
        pl.open_tunnel = bool(m.get("open_tunnel", False))
        pl.tunnel_ramp = bool(m.get("tunnel_ramp", False))
        pl.tunnel_mouth = bool(m.get("tunnel_mouth", False))
        pl.bank = next(banks) if m.get("bank") else None
        if m.get("widen"):
            set_widen(pl, next(widens))
        plans.append((m["fid"], pl))
    return plans


def read_file(src):
    """A plan file's (path or file-like) content as PlanCache.load gives it; raises when it is damaged."""
    from roads import spec_from_json
    with np.load(src, allow_pickle=False) as f:
        meta = json.loads(bytes(f["meta"]).decode("utf-8"))
        lists = {g: _split(f, g) for g in ("k", "v", "o")}
        plans = _plans_from(meta["plans"], f)
        # (the road stage, where the plans replaced some of its plans: a tunnel's portals are graded by it)
        stage = _plans_from(meta["stage"], f, "s") if "stage" in meta else None
        # (grading.DECK_GROUND_*: the decks over a bridge the elevation holds, their lines and stations)
        lists["g"] = _split(f, "g") if "g_n" in f.files else None
        lists["r"] = _split(f, "r") if "r_n" in f.files else None
    keeps = list(zip(lists["k"], meta["keeps"]))
    covers = list(zip(lists["v"], meta["covers"]))
    opens = [(xy, spec_from_json(sp)) for xy, sp in zip(lists["o"], meta["opens"])]
    decks = None
    if lists["g"] is not None and lists["r"] is not None and "decks" in meta:
        from grading import deck_key
        decks = [(deck_key(line, half), line, float(half), rows)
                 for line, rows, half in zip(lists["g"], lists["r"], meta["decks"])]
    return plans, keeps, covers, opens, decks, stage


def start_run(cache_dir, run_id=None):
    """earthd, before its worker processes start: this run's id in the environment they inherit; old runs pruned.
    run_id: the caller's own (the decisions builder's "<attempt>_p<pass>", tq557: two attempts in one process second
    never share a run), one folder name; None: "<pid>_<seconds>" as before."""
    if run_id is not None and (not isinstance(run_id, str) or not run_id or run_id in (".", "..")
                               or "/" in run_id or "\\" in run_id or os.sep in run_id):
        raise ValueError(f"plan run id {run_id!r} is not one folder name")
    root = os.path.join(cache_dir, "plans")
    prune(root)
    if os.environ.get("BNGE_PLANCACHE") == "off":       # (debugging: each process plans its own, as before)
        os.environ.pop(RUN_ENV, None)
        return
    os.environ[RUN_ENV] = run_id if run_id is not None else f"{os.getpid()}_{int(time.time())}"


# The plans' output format: their key in the revisit cache (kept across updates) and in baked packs (bakepack.py), in
# place of the code hash. Bump it whenever a change makes other plans (grading, its inputs' rules), or players keep the
# old ones; tests/test_bake_formats.py fails until it is bumped (its fixture's digest is stored with the number).
PLANS_FORMAT = 190    # 190: the ninth bridge batch, 2026-12-30: a motorway's short overpass that forks rises where the road under it cannot dip (grading._freeway_ramp_calc, planends.rs bridge_forks); 188 and 189 are other branches'
                      # 187: a road going on through a junction with a road lowered under a bridge takes its drop there (underpass.rs through), a side road between two higher ones turns from the ground of the one to the other's (gradebins.rs, GitHub #1681), a ramp's mapped width far over its lanes is not taken (roads.width_rejected), an approach whose raised end is capped climbs to that end, no hump before it (approach.rs), a road that follows a lowered one keeps its height at its own bridge's end and tunnel's mouth (_lower_underpasses' pins), 2026-12-29; 186: the eighth bridge batch, 2026-12-29: at a bridge's end a road keeps its own approach's height (#511), leaves an approach its lanes (#1371) and a trench ends with its tunnel (#1753, gradebins.rs); a climb is not carried on past a street's crest (grading.ABUT_CLIMB, Brisbane), a street under a motorway's bridge end is not held down (RAMP_OVER_M, Perth), a tram bridge begins at its embankment's top and a track stays under a street's bridge (Prague), a branch leaves a raised railway bridge at its height (Jersey City); 184 is another branch's; 183: a motorway's lanes 3.7 m wide (roads.LANE_W, GitHub #1785): its core and the ground beside it, 2026-12-29; 180: a one-way's end beside a two-way's of its class at that road's height, also where that one is lowered for an underpass (junctionsnap.rs, GitHub #1681); the ground over a tunnel far below graded as elsewhere (grading._shallow_runs, GitHub #1648); a long merged road's lanes (FACTS_FORMAT 60); an adopted road stage with its tunnels' marks (stage_store), 2026-12-29; 174 to 179, 181 and 182 are other branches'; 173: 172's branches together, and a motorway raised where its long viaduct starts close to its slip roads (grading.FREEWAY_LONG_LIFT, #1502), 2026-12-27; 172 (each part's branch alone used this number): one-way street bridges at least ONEWAY_DECK_M wide (roads.py: their abutments and the ground under them), and a tunnel's lid goes on under the edge of a lane that crosses it askew with 0.5 m over the lowest tube, not 0.7 (roads.ASKEW_FIT_M; the service lane over the Harbor Tunnel's mouth in Baltimore), and the third tunnel batch: every arm of a road that forks at a tunnel's portal is cut with it, a portal under a lid lies low enough for the streets over the tunnel's first metres to have a roof under them (grading._portal_room), a buried floor lies the last bit deeper under a street in a dip (tunnelchain.rs deeper_sag), GitHub #2202; and the seventh bridge batch: a survey that has a new bridge lying on the road it crosses is older than the bridge, also where ditches beside that road hide it (earthfast surveyage.rs, #2156), and a street that rises onto new bridges together with the ramp beside it no longer caps that ramp (_end_lift_calc, #2156), 2026-12-27; 171: a street over the lid no longer holds up one end of an open cut between two tunnels (tunnelmouth.rs in_width, earthfast 710; both kinds of roads), and with Revamped roads a mapped bridge does not go on past a road joined just inside its end (roads.END_NODE_M), 2026-12-27; 170: the road train, 2026-12-26: the bridge, tunnel, lane, kerb line and bridge slope branches together (each branch's own number, 115 to 123, names its plans alone, two of them 121, and other open branches use 124 to 169; none is reused), and one rule for a road that meets a street right behind its bridge (_strong_abut with the bridge ends of other cells). Its parts: 122: a short road between two bridges keeps its own level, and a road held at its end meets it there (abutfill.rs, grading._ext_abut, _strong_abut), 2026-12-26; 123: the second tunnel batch, 2026-12-25, 26: the crossings of every map cell at a tunnel's ends, tracks bridged over a portal (gradesep.VERSION 4), a tunnel's cover carries its floor and the lanes beside it are cleared by that (openclear.rs), the short gap between two tunnels cut to the road; 121 on the kerb line branch: a deck going on from a ramp held at the road beside it starts at the ramp's height (roads._follow_held, GitHub #514); 121 on the bridge branch: a road that meets a street right behind its bridge meets it at the height the street has with the bridge known (_strong_abut, #1785), 2026-12-26; 120: a bridge between two abutments keeps the slope its road has, up to 5 % (SEAM_DECK_GRADE, #1374), and a road dug out under a bridge keeps out of the higher-ranked road it runs along (dug_rank, gradebins.rs pair1, #1707), and a mapped bridge goes on past a road it ends over (roads.mapped_ranges, #1782), 2026-12-23; 119: a viaduct mapped a level higher over an overpass's ramp no longer caps the ramp (_decks_above), #1371, 2026-12-22; 118: a bridge measured by the lidar under an elevated railway no longer takes the tracks' height (roadz._rail_topped, raildeck.rs, #1785; 116 is the tunnel batch, 117 the other road batch), 2026-12-22; 115: the bridge batch, 2026-12-22: past its bridge end a road's ground gives way to the shoulder of a lower road too, and a tunnel's open section to a motorway or trunk over it (gradebins.rs pair1, GitHub #1753, #1722); a road's line read whole past the archive's cap (pmtiles, #1767); a railway's deck clear of the roads under it (railways.clear_roads, railprof.rs, #1789); no road dug to ground older than its interchange (grading.older_than_ground, #1731); a freeway's own bridge end not taken for ground under a ramp's bridge (underdeck.rs, #1599); a bridge end down a cutting's side level with its top (grading.fill_abutment, #1670); 117: no road dips under an abandoned railway's bridge, which has no track (railways.hidden, GitHub #837, #1652, #498); 116: the tunnel batch, 2026-12-22: tunnels under flat ground dug only where roofed (GitHub #1656), a branch off a tunnel's middle joined at its floor (#1461), tunnels cut at the map cells' edge read whole (#1649), subsea.RELAX on, roads cut into the hill before a dry portal (grading.MOUTH_CUT, #1751), an underwater tunnel roofed on land from where a box fits (roads.UNDERWATER_LAND), ramps clear under small streets (grading.TUNNEL_RAMP_CLEAR), low arches at a full tube's shallow mouths (roads.LOW_MOUTHS); 114: a tunnel portal's ground reads its cells' own corrected decks, made for it, never the ones kept with the cells planned here, and skips the raceway step (a portal's height followed which cells were planned first, from disk or in another region, tq425), 2026-12-09; 113: a bus station's drive lanes graded at the map's width (road_specs no longer widens the lanes this process had found: plans followed which station tile was built first, tq410), 2026-12-09; 112: a deck's free-end step measured over END_STEP_RUN_M (PR #1450; 77 to 111 were used by
                      # 186: the eighth bridge batch, 2026-12-29: at a bridge's end a road keeps its own approach's height (#511), leaves an approach its lanes (#1371) and a trench ends with its tunnel (#1753, gradebins.rs); a climb is not carried on past a street's crest (grading.ABUT_CLIMB, Brisbane), a street under a motorway's bridge end is not held down (RAMP_OVER_M, Perth), a tram bridge begins at its embankment's top and a track stays under a street's bridge (Prague), a branch leaves a raised railway bridge at its height (Jersey City); 174-185 are other branches'; 173: 172's branches together, and a motorway raised where its long viaduct starts close to its slip roads (grading.FREEWAY_LONG_LIFT, #1502), 2026-12-27; 172 (each part's branch alone used this number): one-way street bridges at least ONEWAY_DECK_M wide (roads.py: their abutments and the ground under them), and a tunnel's lid goes on under the edge of a lane that crosses it askew with 0.5 m over the lowest tube, not 0.7 (roads.ASKEW_FIT_M; the service lane over the Harbor Tunnel's mouth in Baltimore), and the third tunnel batch: every arm of a road that forks at a tunnel's portal is cut with it, a portal under a lid lies low enough for the streets over the tunnel's first metres to have a roof under them (grading._portal_room), a buried floor lies the last bit deeper under a street in a dip (tunnelchain.rs deeper_sag), GitHub #2202; and the seventh bridge batch: a survey that has a new bridge lying on the road it crosses is older than the bridge, also where ditches beside that road hide it (earthfast surveyage.rs, #2156), and a street that rises onto new bridges together with the ramp beside it no longer caps that ramp (_end_lift_calc, #2156), 2026-12-27; 171: a street over the lid no longer holds up one end of an open cut between two tunnels (tunnelmouth.rs in_width, earthfast 710; both kinds of roads), and with Revamped roads a mapped bridge does not go on past a road joined just inside its end (roads.END_NODE_M), 2026-12-27; 170: the road train, 2026-12-26: the bridge, tunnel, lane, kerb line and bridge slope branches together (each branch's own number, 115 to 123, names its plans alone, two of them 121, and other open branches use 124 to 169; none is reused), and one rule for a road that meets a street right behind its bridge (_strong_abut with the bridge ends of other cells). Its parts: 122: a short road between two bridges keeps its own level, and a road held at its end meets it there (abutfill.rs, grading._ext_abut, _strong_abut), 2026-12-26; 123: the second tunnel batch, 2026-12-25, 26: the crossings of every map cell at a tunnel's ends, tracks bridged over a portal (gradesep.VERSION 4), a tunnel's cover carries its floor and the lanes beside it are cleared by that (openclear.rs), the short gap between two tunnels cut to the road; 121 on the kerb line branch: a deck going on from a ramp held at the road beside it starts at the ramp's height (roads._follow_held, GitHub #514); 121 on the bridge branch: a road that meets a street right behind its bridge meets it at the height the street has with the bridge known (_strong_abut, #1785), 2026-12-26; 120: a bridge between two abutments keeps the slope its road has, up to 5 % (SEAM_DECK_GRADE, #1374), and a road dug out under a bridge keeps out of the higher-ranked road it runs along (dug_rank, gradebins.rs pair1, #1707), and a mapped bridge goes on past a road it ends over (roads.mapped_ranges, #1782), 2026-12-23; 119: a viaduct mapped a level higher over an overpass's ramp no longer caps the ramp (_decks_above), #1371, 2026-12-22; 118: a bridge measured by the lidar under an elevated railway no longer takes the tracks' height (roadz._rail_topped, raildeck.rs, #1785; 116 is the tunnel batch, 117 the other road batch), 2026-12-22; 115: the bridge batch, 2026-12-22: past its bridge end a road's ground gives way to the shoulder of a lower road too, and a tunnel's open section to a motorway or trunk over it (gradebins.rs pair1, GitHub #1753, #1722); a road's line read whole past the archive's cap (pmtiles, #1767); a railway's deck clear of the roads under it (railways.clear_roads, railprof.rs, #1789); no road dug to ground older than its interchange (grading.older_than_ground, #1731); a freeway's own bridge end not taken for ground under a ramp's bridge (underdeck.rs, #1599); a bridge end down a cutting's side level with its top (grading.fill_abutment, #1670); 117: no road dips under an abandoned railway's bridge, which has no track (railways.hidden, GitHub #837, #1652, #498); 116: the tunnel batch, 2026-12-22: tunnels under flat ground dug only where roofed (GitHub #1656), a branch off a tunnel's middle joined at its floor (#1461), tunnels cut at the map cells' edge read whole (#1649), subsea.RELAX on, roads cut into the hill before a dry portal (grading.MOUTH_CUT, #1751), an underwater tunnel roofed on land from where a box fits (roads.UNDERWATER_LAND), ramps clear under small streets (grading.TUNNEL_RAMP_CLEAR), low arches at a full tube's shallow mouths (roads.LOW_MOUTHS); 114: a tunnel portal's ground reads its cells' own corrected decks, made for it, never the ones kept with the cells planned here, and skips the raceway step (a portal's height followed which cells were planned first, from disk or in another region, tq425), 2026-12-09; 113: a bus station's drive lanes graded at the map's width (road_specs no longer widens the lanes this process had found: plans followed which station tile was built first, tq410), 2026-12-09; 112: a deck's free-end step measured over END_STEP_RUN_M (PR #1450; 77 to 111 were used by
                      # 185: the fourth tunnel batch, 2026-12-29: a tunnel with a short stretch in the open is laid under the streets over it (tunnelchain.rs buried_floor_short, #1059), an underwater tunnel passes below a dry one it crosses (subsea._under_dry), and tunnels side by side at one height with both kinds of roads (tunnellevel.rs, #1535); 183: a motorway's lanes 3.7 m wide (roads.LANE_W, GitHub #1785): its core and the ground beside it, 2026-12-29; 180: a one-way's end beside a two-way's of its class at that road's height, also where that one is lowered for an underpass (junctionsnap.rs, GitHub #1681); the ground over a tunnel far below graded as elsewhere (grading._shallow_runs, GitHub #1648); a long merged road's lanes (FACTS_FORMAT 60); an adopted road stage with its tunnels' marks (stage_store), 2026-12-29; 174 to 179, 181 and 182 are other branches'; 173: 172's branches together, and a motorway raised where its long viaduct starts close to its slip roads (grading.FREEWAY_LONG_LIFT, #1502), 2026-12-27; 172 (each part's branch alone used this number): one-way street bridges at least ONEWAY_DECK_M wide (roads.py: their abutments and the ground under them), and a tunnel's lid goes on under the edge of a lane that crosses it askew with 0.5 m over the lowest tube, not 0.7 (roads.ASKEW_FIT_M; the service lane over the Harbor Tunnel's mouth in Baltimore), and the third tunnel batch: every arm of a road that forks at a tunnel's portal is cut with it, a portal under a lid lies low enough for the streets over the tunnel's first metres to have a roof under them (grading._portal_room), a buried floor lies the last bit deeper under a street in a dip (tunnelchain.rs deeper_sag), GitHub #2202; and the seventh bridge batch: a survey that has a new bridge lying on the road it crosses is older than the bridge, also where ditches beside that road hide it (earthfast surveyage.rs, #2156), and a street that rises onto new bridges together with the ramp beside it no longer caps that ramp (_end_lift_calc, #2156), 2026-12-27; 171: a street over the lid no longer holds up one end of an open cut between two tunnels (tunnelmouth.rs in_width, earthfast 710; both kinds of roads), and with Revamped roads a mapped bridge does not go on past a road joined just inside its end (roads.END_NODE_M), 2026-12-27; 170: the road train, 2026-12-26: the bridge, tunnel, lane, kerb line and bridge slope branches together (each branch's own number, 115 to 123, names its plans alone, two of them 121, and other open branches use 124 to 169; none is reused), and one rule for a road that meets a street right behind its bridge (_strong_abut with the bridge ends of other cells). Its parts: 122: a short road between two bridges keeps its own level, and a road held at its end meets it there (abutfill.rs, grading._ext_abut, _strong_abut), 2026-12-26; 123: the second tunnel batch, 2026-12-25, 26: the crossings of every map cell at a tunnel's ends, tracks bridged over a portal (gradesep.VERSION 4), a tunnel's cover carries its floor and the lanes beside it are cleared by that (openclear.rs), the short gap between two tunnels cut to the road; 121 on the kerb line branch: a deck going on from a ramp held at the road beside it starts at the ramp's height (roads._follow_held, GitHub #514); 121 on the bridge branch: a road that meets a street right behind its bridge meets it at the height the street has with the bridge known (_strong_abut, #1785), 2026-12-26; 120: a bridge between two abutments keeps the slope its road has, up to 5 % (SEAM_DECK_GRADE, #1374), and a road dug out under a bridge keeps out of the higher-ranked road it runs along (dug_rank, gradebins.rs pair1, #1707), and a mapped bridge goes on past a road it ends over (roads.mapped_ranges, #1782), 2026-12-23; 119: a viaduct mapped a level higher over an overpass's ramp no longer caps the ramp (_decks_above), #1371, 2026-12-22; 118: a bridge measured by the lidar under an elevated railway no longer takes the tracks' height (roadz._rail_topped, raildeck.rs, #1785; 116 is the tunnel batch, 117 the other road batch), 2026-12-22; 115: the bridge batch, 2026-12-22: past its bridge end a road's ground gives way to the shoulder of a lower road too, and a tunnel's open section to a motorway or trunk over it (gradebins.rs pair1, GitHub #1753, #1722); a road's line read whole past the archive's cap (pmtiles, #1767); a railway's deck clear of the roads under it (railways.clear_roads, railprof.rs, #1789); no road dug to ground older than its interchange (grading.older_than_ground, #1731); a freeway's own bridge end not taken for ground under a ramp's bridge (underdeck.rs, #1599); a bridge end down a cutting's side level with its top (grading.fill_abutment, #1670); 117: no road dips under an abandoned railway's bridge, which has no track (railways.hidden, GitHub #837, #1652, #498); 116: the tunnel batch, 2026-12-22: tunnels under flat ground dug only where roofed (GitHub #1656), a branch off a tunnel's middle joined at its floor (#1461), tunnels cut at the map cells' edge read whole (#1649), subsea.RELAX on, roads cut into the hill before a dry portal (grading.MOUTH_CUT, #1751), an underwater tunnel roofed on land from where a box fits (roads.UNDERWATER_LAND), ramps clear under small streets (grading.TUNNEL_RAMP_CLEAR), low arches at a full tube's shallow mouths (roads.LOW_MOUTHS); 114: a tunnel portal's ground reads its cells' own corrected decks, made for it, never the ones kept with the cells planned here, and skips the raceway step (a portal's height followed which cells were planned first, from disk or in another region, tq425), 2026-12-09; 113: a bus station's drive lanes graded at the map's width (road_specs no longer widens the lanes this process had found: plans followed which station tile was built first, tq410), 2026-12-09; 112: a deck's free-end step measured over END_STEP_RUN_M (PR #1450; 77 to 111 were used by
                      # other branches' plans in git history, so not reused); 76: deterministic constrained carriageway and subsea profiles (tq 141)
                      # 75: FACTS_FORMAT 32 (a segment Overture merged from several OSM ways takes the surface most of it has, roads.merged_surface; GitHub #1506), 2026-11-24; 74: FACTS_FORMAT 31 (small ML outlines kept behind OSM houses, osmml.py), 2026-11-19; 73: FACTS_FORMAT 30 (street walls without the machine-learned outlines OSM makes stale, osmml.py), 2026-11-18; 72: a road holds its carriageway whole only where no approach of its rank leading onto a bridge lies (earthfast gradebins Pt.arank: the Stonehouse Bridge's deck end in Plymouth stepped 1.6 m into the gyratory it runs into since PR #1107 made the gyratory's pieces one road in the blend, GitHub #1374), 2026-11-17; 71: the ramp envelope's second pass (after the dips under decks and the snaps) takes its floor no higher than the plans then (grading._floor_now): a slip road dipped with its trunk under a deck was stood back up to its undipped height, 6.9 m over the trunk at its gore (Sao Paulo's 23 de Maio, GitHub #1329), 2026-11-17; 70: a deck's lift run out along a ground track never stands it over the deck's own height run out at GRADE (railways.profile: a rail bridge's mapped end down a stream's bank lifted the line 8-11 m over the floodplain for 500 m, Findlay OH, GitHub #1384), 2026-11-17; 69: FACTS_FORMAT 29 (a mapped width wider than the road's lanes can be is a right-of-way, taken out: roads.width_repair, MA Route 2 30.5 m on a two-lane trunk, GitHub #901), 2026-11-17; 68: FACTS_FORMAT 28 (level ranges from the home copy laid on each copy's own extent, roads.home_ranges; PR #1399), 2026-11-16; 67: a single span's ends as their approaches are laid (grading._grade_match reads a bank-side end on its fill, fill_abutment: a stream bridge by Alsfeld was tilted 2.6 m across its 16 m deck by an end mapped down the bank), 2026-11-16; 66: a road with a height limit (max_height_m, a maxheight sign) under a road bridge gets that limit under the girders, not the 6 m guess: its dip (grading), the deck's profile and its abutments' lifts (roads.road_sign_at, BNE_ROAD_SIGNED_UNDER; after PR #922); a road under a deck is not raised to the road beside it (grading.share_corridors, CORRIDOR_UNDER_RAISE_M), 2026-11-13; 65: a rail bed coupled to the roads beside it keeps each vertex within its own roads' band after the run-out along the track (earthfast railseam: a move down to a bus lane the track lies in no longer carries 2 m onto a street it crosses 30 m on), and a lower road crossing a tunnel part the elevation shows open all along eases onto its carriageway whatever the class gap (gradebins OPEN_TUNNEL, Plan.open_tunnel): Kennedybruecke in Vienna stepped 2.65 m and 1.2 m (GitHub #1169), 2026-11-13; 64: a street closed to cars (a cycleway with its sidewalks mapped on it) is a road of the plans (roads.STYLE "cycleway": London's filtered Warren Street, the user's report 2026-11-12), FACTS_FORMAT 26; 63: a track running down a street inside its carriageway (railways.street_along, STREET_ALONG_M) cuts the 3D track there and is flush with the street, like a crossing road (Fells Point's Thames Street trolley tracks, the user's report 16), and roads.FACTS_FORMAT 25 (the widths of laned town streets between buildings), 2026-11-12; 61: deterministic maths (GitHub #1169: the kernels' and the server's sin / atan2 / hypot / exp / pow / dot / norm from the libm crate and exact formulations, dm.rs / dnp.py / dmath.py: Windows, Linux and every glibc / CPU plan the same roads), FACTS_FORMAT 23, 2026-11-12; 60: a short rail bridge over a road (10-12 m) dips the road under it (grading RAIL_MIN_CROSS_M), to the height limit the road signs (max_height_m, RAIL_SIGNED_ON) at most 2.5 m, and the rail bridges of a long segment are kept (railways MIN_PART_M, were dropped under 0.1 % of it) and on their place (pmtiles anchors, pmtiles.FORMAT 2; Robitnik's PR #1193), FACTS_FORMAT 22; 59: a motorway's or trunk road's built-up test 90 m out (roads.URBAN_HIGHWAY_BESIDE_M, wyo-backroads' PR #1117: its urban flag and widths); 58: plans independent of the order cells are planned in (a road width per copy of the road, roadwidth._memo_key; railway ground per centimetre at its own point; pin heights per candidate copy and context, _stronger_zs; the decks round a point past the cell being planned, _near_pack, each deck its home cell's copy, _decks_in), FACTS_FORMAT 20, 2026-11-12; 57 (56 not used): one source per tunnel network (the grading takes a tunnel's floor and sections from the tunnel networks' solve, their portals graded by the roads' plans alone), tunnels under flat ground buried by default (not in a trench the ground shows, not beside a slip road joining), only a street lower than the bare ground kept off a tube's cover, 2026-11-12; 55: tunnels as networks: a tunnel's joints at the floor of the whole tunnel (earthfast tunnel_chain_nodes, GitHub #1160 #1161 #490, Tromsø), the tube fitted under a road over a short section, opt-in burial under flat ground (BNE_TUNNEL_BURY), 2026-11-12; 54: FACTS_FORMAT 18 (town streets narrowed to the walls along them, roads._wall_capped: the graded corridors with them); 53: two carriageways overlapping in plan at other levels: the point is the road's it lies deeper in (earthfast gradebins, the S1's east lanes under Rautenweg's bank ramp, GitHub #1083), 2026-11-12; 52: lid junctions (GitHub #1083: Vienna's S1 under Rautenweg and Suedtiroler Platz, Porte Maillot) and slip roads at raised junctions (#960): a ground road that ends at a deck joint is no road under the deck (grading.JOINT_ROADS: the junction's own arms asked 8 m of clearance over themselves); an abutment's lift from the bridge whose end is nearest (NEAREST_END); an approach fill is a surface, the road's own climb taken off it and smoothed (APPROACH_FILL, approach.rs FILL_SMOOTH_M: no sag where a ramp meets a road climbing away, the A6 at Heilbronn #1176); a dipped road no longer holds its whole length beside other roads (DIP_HOLDS off: an M1 slip road stepped 1.4 m off the raised road it forks from); FACTS_FORMAT 17 (a junction over a tunnel in the open is an underpass, gradesep JOINED_ENDS); and each joint of a deck chain at one height (roads.DECK_WELD); 51: a raised junction is a height, not an offset (grading JR_FILL: an arm end above the junction rises only to its height, an arm filled to the ramp's surface, the ramp's remainder less what the stub climbs out of its abutment's cut; Wesley Chapel's SR 56 decks 13 m over I-75 for the real 7 m, GitHub #1043), and the dips under a deck see it climb from its ends and the junction raise carry its abutments (UNDER_CLIMB, JR_CARRY: I-75 dipped 1.6 m under them, now 0.4 m); 50: roads side by side agree in height (grading.share_corridors: a fork's branches, a slip road beside the road it joins, a road dipped under a deck and the ramp beside it; 0.4-0.8 m ramps across the lanes at Wesley Chapel #1043 and Findlay #1045; dirt roads without synthetic damage, smoothed as their class, and not eased flat onto a paved shoulder they leave; tunnel mouth plans without grade rank; a rail line from its longest copy); 49: FACTS_FORMAT 16 (lane sections of merged highways with one-sided auxiliary-lane tapers graded, PR #880; measured default widths, narrow winding rural roads); 48: both 47s merged; 47 (bumps): a rail bed's plan cut out of the carriageway of a road it crosses at grade (grading.rail_yield_pieces: a 0.3-0.7 m dip across the road at level crossings, Fells Point's streets with their tracks), and the deck-ground correction faded in from a deck end on the ground (grading.deck_ground_abut_taper: I-405's overpass ends read 5 m low off their fill); 47 (curves): the road centrelines rounded and curvature continuous by default (roadsmooth.py ON, G2 spirals, raceways included, interior connectors pinned: the user 2026-11-12, banked ovals ridden over their chords); 46: a side road trimmed at its mouth has its bank and widen cut with its line (they were left as long as the untrimmed line, and every later plan in the set read shifted bank values: 289 of 905 banked plans in 87 captured sets); 45: both of the 2026-11-11 night's 44s at once (the small and big PR batches each bumped to 44): one road planned in pieces meets itself at one height (grading.weld_continuations), a side road's mouth ends at the painted edge with a 20 m Hermite ramp (grading.trim_side_mouths), a rural minor road's flat verge is 1 m, and unclassified side roads get the gentle rank side ease (RANK_SIDE_MAX_DIFF 6) (PR #1107); and railway beds from one lattice of node profiles (railprofile.py: the same bed in every tile and grading cell), long smoothing of ground beds and rounded bends, switches brought to the lines they join, a road crossing a track at grade flush with it, a short rail bridge over a road on level ground a level crossing, a road under a rail bridge on lidar lowered at most 1 m (BNE_RAIL_UNDER_LIDAR_DROP) (PR #1106); 43: the plans' elevation has the bridges it holds under mapped decks taken out (grading.DECK_GROUND_*: the Pont de Normandie's 60-150 m ridge under its deck, GitHub #1098); 42: an overpass's abutment lift reads the road under beside the deck, as that road's own plan reads it (grading.ground_under_deck, LIFT_UNDER_BESIDE: an elevation holding the deck over a motorway cut asked 6.7-8.5 m at Albox, GitHub #1086, PR #1090); 41: a short road tunnel grade separation made ground still holds the railway over it at underpass clearance (railways.road_underpasses reads the map's tunnel ranges too: Nashville, PR #1094); 40: no junction raise at a freeway's own deck, nor for a lift only an elevation model holding the deck over the road under asks (grading JR_OWN_CLASS / JR_TRUSTED: Andalusia's roundabouts and slip roads stood 5-8 m over the ground, GitHub #1077); 39: road grading ranks: a built (paved / cobble) road keeps its own ground where a dirt road runs beside it, the dirt road adapting; a side road eases onto the higher road's ground (RANK_SIDE_FADE_M, RANK_HEIGHT_FADE_M) and the blend starts at the painted asphalt edge; a road with no equal-ranked road at a point holds its own carriageway, and a junction pad takes only the highest-ranked branch (GitHub #771, PR #1050); 38: a road under a measured deck needs only real headroom under it, the deck as measured over it (grading UNDER_MEASURED_ON: I-75 dipped 1.5 m under an overpass at Findlay); 37: the ramp envelope only where the geometry breaks (a step of 0.3 m or more where roads meet, a raised road steeper than 12 % and than before), else nothing changes; 36: the roads round a raised junction and a freeway overpass's approaches on ramps no steeper than 6 % (grading.ramp_envelope: steps of 45-58 % at Findlay's diverging diamond), freeway links rise with their junction; 35: an approach's junction rises with it (grading JUNCTION_RAISE_ON: the junction's roads no longer cap its ramp; GitHub #1043, #1045); 34: a ground track takes a distant deck's rise over its own bed, not its height (railways.profile: a mountain line's deck carried down at 2 % stood Andermatt's station 14 m up, GitHub #1051); 33: a small roundabout's ring wider by its fitted radius (roads.ring_width, PR #1048); 32: a measured deck on the ground where clearance needs a lift is stale (grading OBS_STALE_LIFT_M, roads OBS_STALE_M: GitHub #1045), and 31's tunnel end rule taken back (it pushed portals out of approach cuts at Caldecott, Tom Lantos, the Gotthard); 31: a tunnel's short open end run over a drop is tube (roads.portal_cover: Fort Pitt's east portal onto its bridge); 30: FACTS_FORMAT 13 (skew crossings' grade-separation bridges long enough for the road under them, GitHub #1020); 29: FACTS_FORMAT 12 (a long road's copies far from its home agree on its bridges over underpasses, GitHub #1020); 28: a rail bed beside a road that crosses under it (a bridge, SEAM_CROSS_M of height at a
                      # crossing angle) keeps its own level: the approach fill is not taken down to the road under
                      # the deck and the two sides meet the deck; 27: FACTS_FORMAT 11 (an underpass in a cutting bridged by the roads over it, GitHub #1009); PR #1014's one-way carriageways drawn and graded where OpenStreetMap's placement puts their lanes (PR #1014); 26: CA-1's Tom Lantos tunnels: a bridge starts at a tunnel's portal over a short ground gap (roads._portal_decks, FACTS_FORMAT 10), no portal low arch shorter than SECTION_MIN_M before a full tube (roads.portal_cover), and a tunnel's own sections (a low arch at its portal, the full tube) and a part going on from another's end never twin tunnels (roads.twin_tunnels: grading._twin_trimmed cut them, CA-1's Tom Lantos bore lost its tube); 25: underpasses: no open-road trench through the roads over them, a tunnel's portal kept where its own approach road joins it (roads._tunnel_reach) and a road's bridge over one found in any cell it crosses (roads._gradesep_elsewhere; FACTS_FORMAT 9); 24: a segment's tunnel ranges joined only where one source way spans the gap (PR #927); a rail bed's band past its ballast gives way to an approach's carriageway, no claim past an abutment end (PR #920, #909); bridge pieces keep their mapped local levels across merged interchange roads (PR #873, #866); 23: bridge seams without steps: a deck end meets its road, a street off an abutment held level, a single span shared between its approaches, a stream crossed at the road's level, a track beside a road with room for the ground between (grading._pin_cw_ends, _hold_mouth, _grade_match, railroadseam.py, roads.water_clear); 22: overpasses mapped in parts are one span and road ends within 2 m one dip node (#973, #983; still the same release as 21); 21: one bump for the 2026-11-08 PR batch: abandoned railways not graded (#953, #706), dirt roads on the coarse global elevation smoothed over DIRT_SIGMA_COARSE_M (#951, #835), rail viaduct decks' heights capped (#949), worn railway lines cut at motorways (#946, #918); 18: cutting probes located through grading.enu_to_ll_dense (heights moved < 0.1 mm); 17: PR #843 (restored highway and ramp shoulder widths); 16: walkway bridge spans cap the road under them (PR #842) and OSM busways graded (PR #836); 15: continuous subsea tunnel profiles and their approaches (PR #822, #792); 14: past an abutment end the ground falls away under a still-climbing deck (ABUT_UNDER_GRADE)
                      # 13: centimetre-scale dirt wear and bounded edge displacement from random banking
                      # 12: dirt roads toned down (#783, #784; dev); PR #811's own 12: bounded, local dirt damage, independent of real
                      #     grades and DEM extensions
                      # 11: pass roads with two lanes graded as mountain roads again (the Stelvio); 10: worn dirt roads (PR #677: damage, lean, 2 m vertices, 2.5 m smoothing of minor dirt); 9: roundabout rings level across (RING_LEVEL_ON); 8: PR #753 (a deck end's approaches rise with it, slip roads tied to their overpass road); 7: PR #471 and #686 lanes (wider / narrower roads graded); 6: the dip under a deck takes its ends on their embankments (#684's fill); 5: one half width a bridge (each was appended twice: under-deck ground and carriageways read the wrong bridge's); 4: junction pads, steep side-road ramps, rail bridges the DEM predates (PR #482/#671); 3:
                      # bridge ends on embankments (#694), the ground under decks (#698), junction corridors (#682)


def plans_format():
    """The plans' revisit key format: PLANS_FORMAT and the road facts' (roads.FACTS_FORMAT: the plans are made from
    them), "<plans>.<facts>"."""
    import roads
    import grading
    # (the grade guard, off by default, makes other plans: its own key, so that the two never mix and nobody else's
    # plans are thrown away)
    import revisit
    import structures
    # (the vanilla slopes, off by default, grade other ground from the same plans: their own key too, BATTER_ON; bv2:
    # their corridors loosened behind a plan's open ends, earthfast 522; bv3: an end's continuation from PlanPack's nb,
    # not the pack's next segment, earthfast 531;
    # BNE_DECK_STRUCT=abut, RS S2b part 2a: the plans give a structure's twins one abutment height per end, keyed by
    # the switch's version, so its plans never mix with anyone else's)
    ds = f".ds{revisit.SWITCH_VERSIONS['BNE_DECK_STRUCT']}" if structures.ABUT else ""
    import roadshape
    profile = ".s4v3" if roadshape.SURFACE_PROFILE else ""
    # (BNE_ROADSYS=heights, the road rewrite's M2: the plans' second stage from its terrain targets, the decks from its
    # profiles: keyed by the switch too, its own suffix as the other plan-changing modes have;
    # so PR #2137, no road dug under the sea, 2026-12-28, moves BNE_ROADSYS 27 -> 28 and not PLANS_FORMAT: with the switch
    # off nothing reads roadsys' profiles, with it on this suffix and every pack's switches are other ones)
    import roadsys
    rs = f".rsh{revisit.SWITCH_VERSIONS['BNE_ROADSYS']}" if roadsys.HEIGHTS else ""
    if roadsys.SURFACE:         # (the mapped ranges, roads.MAPPED_RANGES: other plans than heights' and structures')
        rs += ".rsm"
    return f"{PLANS_FORMAT}.{roads.FACTS_FORMAT}" + profile + (".gg1" if grading.GUARD_ON else "") + ds \
        + (".bv3" if grading.BATTER_ON else "") + rs


FRAMES = "r10"          # the plans' frames: their planning regions' (geotiles.PLAN_Z), not an anchor's


def frames_dir(root):
    """A run folder's plans of FRAMES: under the revisit salt's folder (tq557 iso-F), so a fixed run name ("helper",
    "share") never reads the files a release before kept there (possibly made from the decision archive's facts)."""
    import revisit
    return os.path.join(root, FRAMES, revisit.ISO_TAG)


def run_id():
    """This server run's id (its folder under plans/), or "" outside a run."""
    return os.environ.get(RUN_ENV) or ""


def for_grader(cache_dir, grader, widths, wet):
    """The PlanCache of a grading.Grader (any anchor's: the plans are its store's, in the planning regions' frames;
    settings that change plans in the signature), or None outside a server run. Complete plans are kept in the revisit
    cache too (persist): a place's next visit (a game started where it was left, or anchored anywhere near) reads them
    instead of planning again."""
    md = getattr(grader, "md", None)
    signature = f"w{int(widths is not None)}s{int(wet is not None)}"
    run = os.environ.get(RUN_ENV)
    if not run:
        return None
    versions = md.versions() if md is not None and hasattr(md, "versions") else None
    # (the run's folder of the map data's versions: plans of one build are never read for another's tiles and blocks,
    # whatever a process holds; R1 of ~/bnge-tests/manifestaudit: the weekly builds were switched mid-run and the old
    # build's plans fed the new build's keys, kept across restarts)
    pc = PlanCache(os.path.join(cache_dir, "plans", run), signature, versions=versions)
    pc.persist = (cache_dir, (FRAMES, pc.signature, versions))
    if md is not None and hasattr(md, "versions"):
        # (the versions followed, not taken once: they are the run's (pagesdata's session decides the weekly builds
        # before the workers start), and a plan is kept only under the versions it was planned with (claim / store))
        pc._versions_of = md.versions
    return pc


def versions_tag(versions):
    """A short digest of the map data's versions (a run folder's name part: PlanCache)."""
    return hashlib.sha256(json.dumps(versions, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:12]


LATE_CELLS = "late_cells"   # in the run's folder: the cells planned again complete that its processes may read so
_LATE_SEEN = {}             # such a file -> (the size read, its cells "z_x_y"): this process's snapshot (published)


def late_append(path, cells):
    """The server alone: cells (z, x, y) published in the late file path, one line for all of them: a reader takes
    whole lines only, so the area comes at once or not yet."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = (" ".join("%d_%d_%d" % tuple(c) for c in sorted(cells)) + "\n").encode("ascii")
    with open(path, "ab", buffering=0) as f:
        n = f.seek(0, os.SEEK_END)
        if f.write(data) != len(data):          # (a full disk: no half line left for the next one to finish)
            f.truncate(n)
            raise OSError(f"{path}: not written whole")


def published_look(path):
    """The late file read again when its size changed (one stat; between two jobs: one job sees one state). Did it
    name more cells since this process's last look?"""
    was = _LATE_SEEN.get(path)
    try:
        if was is not None and os.stat(path).st_size == was[0]:
            return False
        with open(path, "rb") as f:
            data = f.read()
    except OSError:                             # (nothing was late, or not to be read now: looked at again)
        if was is None:
            _LATE_SEEN[path] = (0, frozenset())
        return False
    data = data[:data.rfind(b"\n") + 1]         # (the whole lines; the rest at a later look)
    if was is not None and len(data) == was[0]:
        return False
    _LATE_SEEN[path] = (len(data), frozenset(data.decode("ascii", "replace").split()))
    return bool(data)


def published(path):
    """The cells named in the late file as this process last looked (published_look; its first look here)."""
    if path not in _LATE_SEEN:
        published_look(path)
    return _LATE_SEEN[path][1]


class PlanCache:
    def __init__(self, root, signature, versions=None):
        """root: the run's folder; versions: the map data's versions the run's plans are of (None: a folder of the
        signature alone), a digest of them in the folder's name (versions_tag)."""
        self.dir = os.path.join(frames_dir(root), signature if versions is None else
                                f"{signature}.v{versions_tag(versions)}")
        self.signature = signature
        self.late_path = os.path.join(root, LATE_CELLS)
        self._planned_with = {}     # cell key -> the versions when this process began planning it (claim; store)
        self._refused = set()       # cell keys whose complete plans store kept as short (refused)
        self._persist = None    # (cache dir, key parts) of the revisit cache's copy (for_grader), or None: persist
        self._versions_of = None    # (for_grader: the map data's versions(), read again at most every VERSIONS_RECHECK_S)
        self._persist_at = time.monotonic()
        self.stats = {"read": 0, "written": 0, "waited": 0, "wait_s": 0.0}
        self._stage_tokens = {}     # cell key -> the owner token of its road stage's claim held here (stage_claim)
        # fresh: a late retry's own cache (blockworker.late_plan): this run's plans and road stages made short of
        # something are not read (they are what is being made again); complete ones are
        self.fresh = False
        self._lock = threading.Lock()

    def _path(self, key):
        return os.path.join(self.dir, f"{int(key[0])}_{int(key[1])}_{int(key[2])}.npz")

    def load(self, key):
        """(plans, keeps, covers, opens, corrected decks or None, road stage or None) of cell key from the cache, or
        None. The road stage: its roads' plans as the road stage made them, kept where the cell's plans replaced some
        (grading._Planner._make_cell)."""
        try:
            src = self._path(key)
            short = None            # (_note_read: the marker as it was BEFORE the file is opened)
            if not os.path.exists(src):
                src = self._kept(key)
                if src is None:
                    src = self._baked(key)
                if src is None:
                    return None
            elif os.path.exists(src + ".short"):
                # (made short in this run, and complete since in the revisit cache (latework.py: planned again once
                # its lidar was in, in a process of the late pool): that copy, read as complete, is_short; but only
                # once the server published the cell, for all its processes, blocks and road tiles together;
                # lateground.ON off: nothing is published, it is read as soon as it is there)
                import lateground
                late = self.fresh or not lateground.ON or (
                    "%d_%d_%d" % (int(key[0]), int(key[1]), int(key[2])) in published(self.late_path))
                got = self._kept(key) if late else None
                if got is not None:
                    src = got
                elif self.fresh:
                    return None
                else:
                    short = True
            else:
                short = False
            self._note_read(key, short)
            out = read_file(src)
            if short is False and os.path.exists(src + ".short"):
                # (the marker after the read too, one more stat per load: a short store between the check above and
                # the open put its marker before its plans; tq431)
                self._note_read(key, True)
        except (OSError, ValueError, KeyError, TypeError, EOFError, StopIteration, zipfile.BadZipFile):
            return None         # (damaged: planned again)
        with self._lock:
            self.stats["read"] += 1
        return out

    def known_complete(self, key):
        """Were cell key's plans as load() reads them made complete? This run's file only with its ".complete" marker
        (store: written after the file, and only for complete plans); the revisit cache's and the baked packs' copies
        always (only complete plans are kept there). Unsure: False (grading._PLANS_COMPLETE, the disk block cache)."""
        p = self._path(key)
        got = self._read(key)
        if got is None or got is True:      # (a complete copy read; this run's file read with its marker)
            return got is None
        if got is False or os.path.exists(p):
            return os.path.exists(p + ".complete")
        return True

    def _note_read(self, key, short):
        """load read cell key's run file with (short True) or without (False) its ".short" marker, as it was before the
        file was opened, or a complete copy (None: the revisit cache's, also in place of the run's short file, or a baked
        pack's): what is_short / known_complete answer for it in this thread (the one that read it: a store after the
        marker's check, a later stat, another thread's read change nothing; tq431)."""
        tl = self.__dict__.get("_tl")
        if tl is None:
            with self._lock:
                tl = self.__dict__.setdefault("_tl", threading.local())
        got = getattr(tl, "reads", None)
        if got is None:
            got = tl.reads = {}
        k = (int(key[0]), int(key[1]), int(key[2]))
        got.pop(k, None)
        got[k] = short
        if len(got) > READS_KEPT:
            del got[next(iter(got))]

    def _read(self, key):
        """This thread's _note_read of cell key (True, False, None), or _UNREAD."""
        tl = self.__dict__.get("_tl")
        got = getattr(tl, "reads", None) if tl is not None else None
        return _UNREAD if got is None else got.get((int(key[0]), int(key[1]), int(key[2])), _UNREAD)

    def _revisit_key(self, key):
        import revisit
        import roadz
        # (by PLANS_FORMAT, not the code: kept across updates, the user, 2026-11-02; a cell with Hong Kong's measured
        # heights or terrain its own: the plans made there before, or with BNE_ROADZ_HK / BNE_HKDTM off, are not those)
        import roadsurf
        return revisit.format_key("plans", plans_format(), *self.persist[1],
                                  (int(key[0]), int(key[1]), int(key[2])), *roadz.hk_tags(key), *roadz.tlm_tags(key),
                                  *roadsurf.cell_tags(key))     # (the photo's road surfaces round it: other kinds)

    def _where(self, key):
        """revisit.where of cell key's plans (the map's cache view), or None."""
        import mapcells
        import revisit
        try:
            w, s, e, n = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2])).bounds()
            _frames, sig, versions = self.persist[1]
            # (the sidecar's place: the cell's own centre, no anchor)
            return revisit.where((s + n) / 2, (w + e) / 2, s, w, n, e, revisit.sig(plans=sig, md=versions))
        except Exception:
            return None

    @property
    def persist(self):
        """(cache dir, (frames, signature, the map data's versions now)) or None: the revisit cache's key parts."""
        p = self._persist
        if p is None or self._versions_of is None:
            return p
        now = time.monotonic()
        if now - self._persist_at >= VERSIONS_RECHECK_S:
            self._persist_at = now
            try:
                v = self._versions_of()
            except Exception:
                v = None
            if v is not None and v != p[1][2]:
                p = self._persist = (p[0], (p[1][0], p[1][1], v))
        return p

    @persist.setter
    def persist(self, value):
        self._persist = value
        self._versions_of = None

    def _versions_now(self):
        """The map data's versions now (read now, not VERSIONS_RECHECK_S old), taken into persist; None without."""
        p = self._persist
        if p is None:
            return None
        if self._versions_of is None:
            return p[1][2]
        try:
            v = self._versions_of()
        except Exception:
            v = None
        if v is None:
            return p[1][2]
        if v != p[1][2]:
            self._persist = (p[0], (p[1][0], p[1][1], v))
        self._persist_at = time.monotonic()
        return v

    def _note_planning(self, key):
        """This process begins planning cell key: the versions it is planned with (store keeps it under them only)."""
        k = (int(key[0]), int(key[1]), int(key[2]))
        v = self._versions_now()
        with self._lock:
            self._planned_with[k] = v

    def has(self, key):
        """Are cell key's plans on disk (this run's, or the revisit cache's copy)? A stat or two, nothing read."""
        if os.path.exists(self._path(key)):
            return True
        if self.persist is None:
            return False
        import revisit
        if revisit.has(self.persist[0], "plans", self._revisit_key(key)):
            return True
        import bakepack
        import roadsurf
        if roadsurf.cell_tags(key):
            return False
        import roadz
        if roadz.hk_cell(key) or roadz.tlm_tags(key):     # (Switzerland's heights: no pack or archive has them)
            return False
        k = bakepack.plans_key(self.signature, key)
        # (tq557 D3 S1: no decision archive asked: it never gives plans, they are planned here)
        return any(k in p.items and bakepack._matches(p, self._bake_expect()) for p in bakepack.packs(self.persist[0]))

    def _bake_expect(self):
        import bakepack
        import roads            # (plans are made from the road facts: a pack of other facts is other plans)
        return {"bake_format": bakepack.BAKE_FORMAT, "plans_format": PLANS_FORMAT, "facts_format": roads.FACTS_FORMAT,
                "frames": FRAMES,
                "signature": self.signature, "switches": bakepack.switches(),
                "versions": json.loads(json.dumps(self.persist[1][2], sort_keys=True))}

    def _baked(self, key):
        """A baked pack's plans of cell key (bakepack.py: made offline for this map data and signature), or None. With
        the decision archive on, a None is counted (decisions' ineligible.plans_local, tq557 D3 S10): planned here, as
        no archive gives plans."""
        got = self._pack(key)
        if got is None and self.persist is not None:
            import decisions
            if decisions.enabled():
                decisions.note_ineligible("plans_local")
        return got

    def _pack(self, key):
        import roadsurf
        import roadz
        if self.persist is None or roadz.hk_cell(key) or roadsurf.cell_tags(key) or roadz.tlm_tags(key):
            return None             # (packs are made without Hong Kong's data, the photo's road surfaces and the Swiss
                                    # measured heights)
        import io
        import bakepack
        got = bakepack.find(self.persist[0], bakepack.plans_key(self.signature, key), self._bake_expect())
        if got is None:
            return None
        with self._lock:
            self.stats["baked"] = self.stats.get("baked", 0) + 1
        return io.BytesIO(got)

    def _kept(self, key):
        """The revisit cache's copy of cell key's plans (a file-like npz), or None."""
        if self.persist is None:
            return None
        import io
        import revisit
        got = revisit.load(self.persist[0], "plans", self._revisit_key(key))
        if got is None or "plans.npz" not in got[0]:
            return None
        return io.BytesIO(got[0]["plans.npz"])

    # A cell's corrected decks for the tunnel portals' ground (grading._Planner._portal_cell_decks): an item of their own,
    # never the plans' (tq425: those can be another planner's or a pack's), by all the plans' key holds, the planner's
    # region (they are in its frame) and the code
    def _portal_key(self, key, region):
        import revisit
        if self.persist is None or region is None:
            return None
        self._versions_now()
        return revisit.key("portaldecks", tuple(int(v) for v in region), self._revisit_key(key))

    def portal_load(self, key, region):
        """(the item's key for portal_store, cell key's corrected decks [(deck key, line, half width, rows)] kept
        before or None); (None, None) where nothing is kept."""
        import revisit
        item = self._portal_key(key, region)
        got = None if item is None else revisit.load(self.persist[0], "portaldecks", item)
        if got is None:
            return item, None
        try:
            with np.load(io.BytesIO(got[0]["decks.npz"]), allow_pickle=False) as f:
                keys = json.loads(bytes(f["meta"]).decode("utf-8"))
                lines, rows = _split(f, "g"), _split(f, "r")
            if not len(keys) == len(lines) == len(rows):
                raise ValueError("a deck without its line or rows")
            return item, [(tuple(k), ln, float(h), r) for (k, h), ln, r in zip(keys, lines, rows)]
        except Exception as e:          # (made again)
            log.debug("cell %s's portal decks: %s: %s", key, type(e).__name__, e)
            return item, None

    def portal_store(self, item, key, region, decks):
        """Keep cell key's corrected decks (made complete) under item (portal_load's), unless the map data's versions
        changed while they were made."""
        import revisit
        if item is None or self._portal_key(key, region) != item:
            return False
        meta = json.dumps([[list(k), float(half)] for k, _line, half, _rows in decks])
        arrays = {"meta": np.frombuffer(meta.encode("utf-8"), np.uint8)}
        try:
            _pack(arrays, "g", [np.asarray(line, np.float64) for _k, line, _h, _r in decks])
            _pack(arrays, "r", [np.asarray(rows, np.float64) for _k, _l, _h, rows in decks])
        except ValueError as e:         # (not kept: made again)
            log.debug("cell %s's portal decks: %s", key, e)
            return False
        buf = io.BytesIO()
        np.savez(buf, **arrays)
        return revisit.store(self.persist[0], "portaldecks", item, {"decks.npz": buf.getvalue()})

    def store(self, key, plans, keeps, covers, opens, decks=None, persist=False, stage=None):
        """Write cell key's plans for the run's other processes; persist: also into the revisit cache (complete plans:
        nothing they read failed or was missing, Grader._plan_cell). stage: the cell's road stage's plans where its
        plans replaced some of them (grading._Planner._make_cell), kept beside them in the same file (its groups
        s*): never one without the other."""
        from roads import _spec_json

        meta = {"plans": _plans_meta(plans),
                "keeps": [float(hw) for _xy, hw in keeps], "covers": [float(w) for _xy, w in covers],
                "opens": [_spec_json(sp) for _xy, sp in opens],
                "decks": [float(half) for _k, _line, half, _rows in (decks or ())]}
        if stage is not None:
            meta["stage"] = _plans_meta(stage)
        arrays = {"meta": np.frombuffer(json.dumps(meta).encode("utf-8"), np.uint8)}
        try:
            _pack_plans(arrays, plans)
            if stage is not None:
                _pack_plans(arrays, stage, "s")
            _pack(arrays, "k", [xy for xy, _hw in keeps])
            _pack(arrays, "v", [xy for xy, _w in covers])
            _pack(arrays, "o", [xy for xy, _sp in opens])
            _pack(arrays, "g", [np.asarray(line, np.float64) for _k, line, _h, _r in (decks or ())])
            _pack(arrays, "r", [np.asarray(rows, np.float64) for _k, _l, _h, rows in (decks or ())])
            p = self._path(key)
            os.makedirs(self.dir, exist_ok=True)
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            buf = io.BytesIO()          # (the bytes kept in hand: hashed and put in the revisit cache, not read back)
            np.savez(buf, **arrays)
            data = buf.getvalue()
            with open(tmp, "wb") as fh:
                fh.write(data)
            provenance = None
            import roadz
            # (Hong Kong's heights and Switzerland's cut cells stay on this computer: mpshare.local_only)
            shared = not (roadz.hk_cell(key) or roadz.tlm_tags(key))
            if persist:
                with self._lock:
                    v0 = self._planned_with.pop((int(key[0]), int(key[1]), int(key[2])), None)
                v1 = self._versions_now()
                if v0 is not None and v1 is not None and v0 != v1:
                    # (planned with other map data versions than the ones now: kept under neither, short for the run's
                    # other processes; R2: a plan begun on one weekly build was filed under the next one's key)
                    what = (", ".join(sorted(str(k) for k in set(v0) | set(v1) if v0.get(k) != v1.get(k)))
                            if isinstance(v0, dict) and isinstance(v1, dict) else "?")
                    log.warning("cell %s's plans: the map data's versions changed while they were made (%s); not kept",
                                key, what)
                    persist = False
                    with self._lock:
                        self._refused.add((int(key[0]), int(key[1]), int(key[2])))
            if persist and shared:      # (the marker of complete plans: the plans' own digest, cell and signature)
                provenance = json.dumps({"schema": 3, "sha256": hashlib.sha256(data).hexdigest(),
                                         "key": [int(key[0]), int(key[1]), int(key[2])], "frames": FRAMES,
                                         "signature": self.signature}, sort_keys=True,
                                        separators=(",", ":")).encode("ascii")
            # (made short of something, this run's other processes read it so: is_short. Short plans' marker comes
            # before them, complete plans remove it only after their replace: a reader between the two, or a replace
            # that failed, reads the old short plans short, never complete; tq431)
            if not persist:
                with open(p + ".short", "wb"):
                    pass
            os.replace(tmp, p)
            if persist:
                try:
                    os.remove(p + ".short")
                except FileNotFoundError:
                    pass
            # (known_complete: only plans whose complete inputs the grader saw; the digest binds the marker to this
            # file, and an interrupted replacement leaves none)
            marker = p + ".complete"
            if provenance is not None:
                with open(tmp, "wb") as fh:
                    fh.write(provenance)
                os.replace(tmp, marker)
            else:
                try:
                    os.remove(marker)
                except FileNotFoundError:
                    pass
            if persist and self.persist is not None:
                import revisit
                revisit.store(self.persist[0], "plans", self._revisit_key(key), {"plans.npz": data},
                              where=self._where(key), code=revisit.format_marker("plans", plans_format()))
                ns = revisit.namespace()
                if shared and ns[:1] != ("dec",):
                    import mpshare      # (a BeamMP session shares them: the hub sends them to the server; a () run's
                    # and a decseen run's each in its namespace's queue, tq557 iso-D, Codex r6 P2-2; never an
                    # archive-on run's, tq557 D3 S7: nor has it a queue, mpshare.out_dir)
                    mpshare.note_built(self.persist[0], self.signature, key, ns)
        except (OSError, ValueError, TypeError):
            return False
        with self._lock:
            self.stats["written"] += 1
        return True

    def refused(self, key):
        """Did store keep cell key's complete plans as short (the map data's versions changed while they were made)?
        Asked once: the grader's own copy is short then too."""
        k = (int(key[0]), int(key[1]), int(key[2]))
        with self._lock:
            if k in self._refused:
                self._refused.discard(k)
                return True
        return False

    def is_short(self, key):
        """Were cell key's plans in this run's folder made short of something (store's persist false)? Read so, the
        reader's builds are not kept either (grading.Grader._plan_cell). The revisit cache's and baked packs' never are:
        nor the run's short plans once load read their complete copy instead (latework.py). Read by this thread's
        load: its marker as load saw it (_note_read); else the marker now."""
        got = self._read(key)
        if got is not _UNREAD:
            return bool(got)
        return os.path.exists(self._path(key) + ".short")

    def claim(self, key):
        """Before planning cell key: (state, False) when it is in the cache (or another process planned it while we
        waited); (None, True) when this process plans it (call release after store); (None, False) when it plans it
        without the lock (xproc.once)."""
        t0 = time.monotonic()
        if self.persist is not None:
            import mpshare      # (a BeamMP session: the server is sending this cell's plans; waited for a little)
            if mpshare.coming(self.persist[0], self.signature, key):
                while time.monotonic() - t0 < mpshare.COMING_WAIT_S:
                    if self.has(key):
                        got = self.load(key)
                        if got is not None:
                            with self._lock:
                                self.stats["shared"] = self.stats.get("shared", 0) + 1
                            return got, False
                    if not mpshare.coming(self.persist[0], self.signature, key):
                        break   # (missed: planned here)
                    time.sleep(0.1)

        holder = []

        def waiting():
            with self._lock:
                self.stats["waited"] += 1
            h = xproc._holder(self._path(key) + ".lock")
            holder.append(h[2] if h else None)
        got, mine = xproc.once(self._path(key) + ".lock", lambda: self.load(key), WAIT_S, on_wait=waiting,
                               live_s=LIVE_WAIT_S, live_note=f"cell {key}'s plans", trace="plan")
        if got is None:                     # (planned here: with the versions now, store's check)
            self._note_planning(key)
        waited = time.monotonic() - t0
        if got is not None and waited > xproc.POLL_S:
            with self._lock:
                self.stats["wait_s"] += waited
        if waited > LONG_WAIT_S:            # (a road tile "may be stuck": whose plan it waited for)
            log.warning("cell %s's plans: waited %.0f s for process %s making them (%s)", key, waited,
                        holder[0] if holder else "?", "they came" if got is not None else "made here after all")
        return got, mine

    def release(self, key):
        xproc.release(self._path(key) + ".lock")

    def busy(self, key):
        """Is a process planning cell key now (its claim's lock is there)? A stat, nothing opened (a lock open for
        reading cannot be released on Windows: xproc.once)."""
        return os.path.exists(xproc.where(self._path(key) + ".lock"))


    # ---- road stages (grading._Planner._road_stage): made by one process of the run, read by the others ----
    # A cell's road stage (its roads' plans and kept strips, before its tunnels) is what the tunnels of the cells round
    # it are graded by, so every process that planned a cell made its neighbours' stages too: four processes planning a
    # first block's four cells each made all four stages (13.5 CPU-s a cell where 6.5 were its own, Fells Point,
    # 2026-11-13). The files, the claims and the wait are earthfast's (stageshare.rs): this is the plans' form of them.

    def _stage_path(self, key):
        return os.path.join(self.dir, "stage", f"{int(key[0])}_{int(key[1])}_{int(key[2])}.stage")

    def stage_claim(self, key, wait_s=None, hold=True):
        """Before making cell key's road stage: ((plans, keeps, short), False) when a process of this run made it (now,
        or while we waited for it); (None, True) when this process makes it (stage_store, then stage_release);
        (None, False) when it makes it without the claim (a less urgent holder, a wait past wait_s, a damaged file).
        hold false: the claim is never taken (the caller makes several stages at once on one interpreter lock: a
        process waiting for one of them would wait several times as long as making it itself); another process's
        stage is still read, and waited for while it is being made."""
        ef = _stage_ef()
        if ef is None:
            return None, False
        if self.fresh:  # (a late retry: a short stage of the run is not read, nor one kept over it here; a complete
            got = self.stage_load(key)      # one is read)
            return (got if got is not None and not got[2] else None), False
        path = self._stage_path(key)
        if not hold:
            got = self.stage_load(key)
            if got is not None or not ef.stage_busy(path):
                return got, False
        rank, prio = xproc._rank("demand")
        pid = os.getpid()
        t0 = time.monotonic()
        waited = False
        # (a result that does not read, damaged or cut short, is asked for once more with repair: checked under the
        # folder's lock it counts as none, so one process takes the claim and writes it again, the others wait for
        # that; before, it stayed "ready" for the run and every process made the stage without keeping it)
        for repair in (False, True):
            st, token = ef.stage_claim(path, rank, prio, pid, repair)
            while st == ef.STAGE_HELD:
                if time.monotonic() - t0 > (STAGE_WAIT_S if wait_s is None else wait_s):
                    return None, False
                if not waited:
                    waited = True
                    with self._lock:
                        self.stats["stage_waited"] = self.stats.get("stage_waited", 0) + 1
                xproc.check_cancel()        # (a block / road tile of a place a teleport left)
                st, token = ef.stage_wait(path, rank, prio, pid, STAGE_SLICE_MS, repair)
            if st != ef.STAGE_READY:
                break
            got = self.stage_load(key)
            if got is not None:
                break
            with self._lock:
                self.stats["stage_damaged"] = self.stats.get("stage_damaged", 0) + 1
        if waited:
            with self._lock:
                self.stats["stage_wait_s"] = self.stats.get("stage_wait_s", 0.0) + time.monotonic() - t0
        if st == ef.STAGE_READY:
            return got, False
        if st == ef.STAGE_MINE and not hold:
            ef.stage_release(path, token)
            return None, False
        if st == ef.STAGE_MINE:
            with self._lock:            # (the claim's owner token: stage_store and stage_release act only as its owner)
                self._stage_tokens[tuple(int(v) for v in key)] = token
        return None, st == ef.STAGE_MINE

    def stage_release(self, key):
        ef = _stage_ef()
        with self._lock:
            token = self._stage_tokens.pop(tuple(int(v) for v in key), 0)
        if ef is not None and token:
            ef.stage_release(self._stage_path(key), token)

    def stage_store(self, key, plans, keeps, short, decks=None):
        """Cell key's road stage for the run's other processes (short: made short of something, read so; decks: the
        identity of the corrected decks it was made under, grading.deck_patches_id). False when it could not be
        written, or the claim is no longer this process's (they make it themselves)."""
        ef = _stage_ef()
        if ef is None:
            return False
        with self._lock:
            token = self._stage_tokens.get(tuple(int(v) for v in key), 0)
        if not token:
            return False
        meta = {"plans": _plans_meta(plans),
                "keeps": [float(hw) for _xy, hw in keeps], "short": bool(short), "decks": decks}
        arrays = {}
        try:
            _pack_plans(arrays, plans)
            _pack(arrays, "k", [xy for xy, _hw in keeps])
            rows = [(n, a.dtype.str, [int(d) for d in a.shape], np.ascontiguousarray(a).tobytes())
                    for n, a in arrays.items()]
            ok = bool(ef.stage_put(self._stage_path(key), json.dumps(meta).encode("utf-8"), rows, os.getpid(),
                                   token))
        except (OSError, ValueError, TypeError):    # (plans of mixed arrays, a full disk: each process makes its own)
            return False
        if ok:
            with self._lock:
                self.stats["stage_written"] = self.stats.get("stage_written", 0) + 1
        return ok

    def stage_load(self, key):
        """(plans, keeps, short, the identity of the corrected decks it was made under) of cell key's road stage as
        a process of this run made it, or None."""
        ef = _stage_ef()
        if ef is None:
            return None
        try:
            got = ef.stage_get(self._stage_path(key))
            if got is None:
                return None
            meta = json.loads(bytes(got[0]).decode("utf-8"))
            f = {n: np.frombuffer(data, np.dtype(dt)).reshape([int(d) for d in shape])
                 for n, dt, shape, data in got[1]}
            plans = _plans_from(meta["plans"], f)
            kept = _split(f, "k") if "k_n" in f else []
            if len(plans) != len(meta["plans"]) or len(kept) != len(meta["keeps"]):
                return None
            keeps = list(zip(kept, meta["keeps"]))
        except (OSError, ValueError, LookupError, OverflowError, TypeError, StopIteration):  # (damaged: made here)
            return None
        with self._lock:
            self.stats["stage_read"] = self.stats.get("stage_read", 0) + 1
        return plans, keeps, bool(meta.get("short")), meta.get("decks")


    # ---- carriageway regions (grading._Planner._cw_region): solved once a run, read by every process ----

    def _region_path(self, tag, home):
        return os.path.join(self.dir, "cw", tag, f"{int(home[0])}_{int(home[1])}_{int(home[2])}.npz")

    def region_load(self, tag, home):
        """Return the region's parts and profiles, its failed marker, or None on a cache miss."""
        try:
            with np.load(self._region_path(tag, home), allow_pickle=False) as f:
                meta = json.loads(bytes(f["meta"]).decode("utf-8"))
                if meta.get("failed"):
                    return {"parts": [], "prof": {}, "failed": True}
                lines, cx, cz = _split(f, "l"), _split(f, "x"), _split(f, "q")
        except (OSError, ValueError, KeyError, TypeError, EOFError, zipfile.BadZipFile):   # (damaged: planned again)
            return None
        parts, prof = [], {}
        for m, ln in zip(meta["parts"], lines):
            key = tuple([m["key"][0]] + [float(v) for v in m["key"][1:]])
            parts.append((key, ln, bool(m["br"]), m["cls"], m["fid"], float(m.get("lv", 1.0 if m["br"] else 0.0)),
                          float(m.get("half", 5.0))))
            if m["chain"] >= 0:
                prof[key] = (cx[m["chain"]], cz[m["chain"]])
        return {"parts": parts, "prof": prof}

    def region_store(self, tag, home, got):
        chains, idx = [], {}
        for key, (xy, z) in got["prof"].items():
            if id(xy) not in idx:
                idx[id(xy)] = len(chains)
                chains.append((xy, z))
        meta = {"parts": [{"key": list(q[0]), "br": bool(q[2]), "cls": q[3],
                           "fid": q[4] if isinstance(q[4], (str, int, type(None))) else str(q[4]),
                           "lv": float(q[5]) if len(q) > 5 else (1.0 if q[2] else 0.0),
                           "half": float(q[6]) if len(q) > 6 else 5.0,
                           "chain": idx[id(got["prof"][q[0]][0])] if q[0] in got["prof"] else -1}
                          for q in got["parts"]]}
        if got.get("failed"):
            meta["failed"] = True
        arrays = {"meta": np.frombuffer(json.dumps(meta).encode("utf-8"), np.uint8)}
        try:
            _pack(arrays, "l", [np.asarray(q[1], np.float64) for q in got["parts"]])
            _pack(arrays, "x", [np.asarray(xy, np.float64) for xy, _z in chains])
            _pack(arrays, "q", [np.asarray(z, np.float64) for _xy, z in chains])
            p = self._region_path(tag, home)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as fh:
                np.savez(fh, **arrays)
            os.replace(tmp, p)
        except (OSError, ValueError, TypeError):
            return False
        return True

    def region_claim(self, tag, home):
        """As claim, for a carriageway region."""
        return xproc.once(self._region_path(tag, home) + ".lock", lambda: self.region_load(tag, home), WAIT_S)

    def region_release(self, tag, home):
        xproc.release(self._region_path(tag, home) + ".lock")


def _newest(d, depth=3):
    """The newest mtime of folder d and the folders up to depth levels below it (a run's frames, salt (frames_dir)
    and signature folders: new cells change only their own folder's time)."""
    t = os.path.getmtime(d)
    if depth:
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        t = max(t, _newest(e.path, depth - 1))
        except OSError:
            pass
    return t


def prune(root, keep_s=KEEP_S, now=None):
    """Remove the run folders under root not written to for keep_s (server start)."""
    now = time.time() if now is None else now
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    n = 0
    for name in names:
        d = os.path.join(root, name)
        try:
            if now - _newest(d) > keep_s:
                shutil.rmtree(d, ignore_errors=True)
                n += 1
        except OSError:
            continue
    return n
