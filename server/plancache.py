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
import math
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
             "tunnel_section": bool(getattr(p, "tunnel_section", False)),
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
    """[(fid, Plan)] of the JSON fields meta and the npz f's groups (pre before each name): _pack_plans' inverse."""
    from grading import Plan, set_widen
    xys, zs = _split(f, pre + "p"), _split(f, pre + "z")
    cuts, banks = iter(_split(f, pre + "c")), iter(_split(f, pre + "b") if pre + "b_n" in f.files else [])
    widens = iter(_split(f, pre + "w") if pre + "w_n" in f.files else [])
    plans = []
    for m, xy, z in zip(meta, xys, zs):
        pl = Plan(xy, z, m["half"], tuple(m["abut"]), next(cuts) if m["cut"] else None, m["road_half"])
        pl.rid, pl.max_wall = m["rid"], m["max_wall"]
        pl.rank = int(m.get("rank", -1))
        pl.steep = bool(m.get("steep", False))
        pl.surface_width = bool(m.get("surface_width", False))
        pl.open_tunnel = bool(m.get("open_tunnel", False))
        pl.tunnel_section = bool(m.get("tunnel_section", False))
        pl.bank = next(banks) if m.get("bank") else None
        if m.get("widen"):
            set_widen(pl, next(widens))
        plans.append((m["fid"], pl))
    return plans


def start_run(cache_dir):
    """earthd, before its worker processes start: this run's id in the environment they inherit; old runs pruned."""
    root = os.path.join(cache_dir, "plans")
    prune(root)
    if os.environ.get("BNGE_PLANCACHE") == "off":       # (debugging: each process plans its own, as before)
        os.environ.pop(RUN_ENV, None)
        return
    os.environ[RUN_ENV] = f"{os.getpid()}_{int(time.time())}"


# The plans' output format: their key in the revisit cache (kept across updates) and in baked packs (bakepack.py), in
# place of the code hash. Bump it whenever a change makes other plans (grading, its inputs' rules), or players keep the
# old ones; tests/test_bake_formats.py fails until it is bumped (its fixture's digest is stored with the number).
PLANS_FORMAT = 147    # 147: a road on the ground under or over a deck keeps its ground, the deck's approaches yield (grade3d.laws.yields, #487); HiGHS without presolve; 146: two tracks on the ground the map joins one bed into their switch (grade3d.samples.shared_ground, #512); 145: two carriageways overlapping one surface, within 5 cm (grade3d.problem.SHARED_EPS_M, #502); 144: a deck's approach down its embankment stands on the fill up to its top (grade3d.laws.fill_up, #510); 143: a road on the ground crossed by a railway keeps its ground, the railway takes the clearance within its grade and curve (grade3d.laws.rail_yields, #487); 142: main's 140 under it; 141: lane_surface sorts the beside-a-road flags with each point's roads, a road's end at its portal its own (#321, Porte Maillot); 140: main's 136 under it; 138: two roads on the ground whose carriageways overlap one pavement, joined or not (grade3d.samples.shared_ground, #321); main's 133 (a road on the ground pushed aside in plan, grade3d.plan) with #321's: the least-cost program solved to a tenth of HiGHS's tolerance (grade3d.solve.FACE_FEAS); a side road trimmed at a higher road's edge keeps its own solved heights (planset trim_core, no 20 m ease from the main road's height); on a road's carriageway the ground is the roads' whose carriageway it is on (grading._lane_pick, #317); and the junctions' ground a law, two roads' overlapping carriageways one pavement leaning JUNCTION_GRADE at most (grade3d.problem.shared, "lean"): fork #321, with the drive law of #379 (128), 2026-12-03; 127: a road or a track on the ground within seatiles.LOW_ROAD_SHORE_M of the sea never under it in the 3D solve (grade3d.laws.lay's lo, a bound of the program: the sea's surface + grading.UNDER_SEA_M or its terrain, the lower; none on a polder's; fork #355); 126: a road adding lanes widens on their side alone, its edge on the side adding none where it was and the new lane opening at its edge, a road with no fewer-lane road before it in the middle of its line (roads.road_layout, tapers::joint_sides: fork #331), 2026-12-03; 125: a block's solved height is read for a road whichever copy of it the block solved, its lane section or the road itself (grade3d.region.z_at: the A25 west of its viaduct at Popoli had none, SolveMissing); 124: the ground stays under every deck the 3D solve lays, its decks of a road on the ground over a tube too (grading._deck_unders: the slope beside the Peripherique's trunk at Porte Maillot stood 0.6 m over the deck the solve made of it, #339), 2026-12-03; 123: where a road adds lanes its width change as long as its added lanes ask at its speed (tapers::lanes_added), its lane lines and the AI's lanes going on from the other road's (roads.lane_moves: fork #282), 2026-12-03; 122: every road's width change as long as its design speed asks, its graded core widened with it (roads.road_tapers' one rule, BNE_SPEED_TAPERS retired: fork #274), 2026-12-03; 121: the junctions' ground (#230): two roads on the ground side by side into their node cost earthwork where they differ by more than the junction's grade across their overlapping lanes (grade3d.samples.shared_ground, problem.shared, "near"), and in the build each road's own line keeps its solved height where carriageways overlap (grading._lane_pick); a covered tunnel's section in the open holds its floor under its carriageway (lane_surface, #229: Porte Maillot's portal); a road crossing over itself held over its other pass where they stand over each other, not over a stretch of itself (grade3d.problem.over, #226: Casagranda's car park helix, its blocks kept on disk with no answer, block_none), 2026-12-02; 120:the 3D solve's earthwork and grade changes as two parts of one equality row each (grade3d.solve.program, #216): the same program, but where it has answers of one cost HiGHS lands on another (Yokohama's block (8, 10): 265 of 43,806 samples more than 1 cm), 2026-12-02; 119: upstream dev merged into the fork main again, 2026-12-01 (dev's 76: its tq 141 subsea profiles, on the fork's carriageway solve; its 112: a deck's free-end step measured over END_STEP_RUN_M, PR #1450; a cell's road stage kept beside its plans, grading._Planner._make_cell); 118: the ground under a track is laid to its solved bed (#207): the bed read as the elevation it is, not as "up" in the planning region's frame (d^2 / 2R lower: 17.3 m at Compiegne, 14.8 km from its region's centre, a trench 11 to 18 m under the track), and no longer moved toward the roads beside it after the solve (railroadseam.couple, gone); 117: two tracks are joined where the map joins them (a node of both), not wherever their ends lie within 2.5 m: every track was read as the one road "rail", any two "two parts of one way end to end" (gradeshapes._road_of, #201: Saint-Denis, a stub of the line under the yard's bridges joined to a bridge track over it, its block with no answer); 116: a road is not held under or over the carriageway it merges into (grade3d.samples "merge": on the overlap that runs into their join a clearance holds only where the structure's own road climbs it from the join), and a road passing its own tunnel at one point is not cut there (grade3d.network._cut), #199: Issy's car park ramps on Rue Aristide Briand and Yokohama's link deck left their blocks with no answer; 115: the decks the 3D solve laid kept with each cell's plans, the ground nowhere over their road (grading.under_decks, #195: Popoli's A25 viaduct ran its last 80 m 0.2 to 1.4 m under a ground nothing lowered); 114: a deck the 3D solve makes over a tube longer at a skewed crossing, as far as its road runs alone (grade3d.decks, #187; merged at 113 in PR #190, so the plans, tiles and blocks made before it were kept and the game showed the deck as before: #193), that deck its slab and the roof the solve held, not a road on the ground, where the shoulders are fitted (grade3d.shoulders' lids: the street in the open beside its tube keeps its band under it, #193), 2026-12-01; 113: a bridge range lengthened over the roads crossing under it on the skew (roads.FACTS_FORMAT 36, #182): the ground pieces and decks it plans from, 2026-11-30; 112: a road's shoulders where they fit after the 3D solve, a wall's band the lower road's where two on the ground at other levels meet; their level line the lower one's edge as built, the higher one's ground from the band's back (#161, #169), 2026-11-30; 111: a road a volume as wide as its travel lanes (no shoulders, at most its mapped lanes) and as tall as its headroom, clearances where two at two levels intersect, one order per overlap (#155), 2026-11-30; 110: under a road's carriageway the ground its solved surface (#154), 2026-11-29; 109: a part at another level of its road no copy of it, a helix's turns three parts (#148), 2026-11-29; 108: joins read from the node graph alone, a contact by a join that join, an end only lying on a line a touch (#142); 107: an end a map node of both marks is a joint (the node within NODE_M of it, its nearest end); a car park aisle's height limit a car's where no sign gives one; no clearance within 20 m of a path's end the map joins to nothing driven (#135), 2026-11-28; 106: a crossing is joined where no route through the map's joins can part the two by its clearance, not by fixed distances (#135), 2026-11-28; 105: a link's ground part a link; each sample its member's law, not its path's fastest; a piece of a road its own stretch's map nodes; two parts of one road at two levels meeting end to end only (#133), 2026-11-28; 104: two roads joined where the map joins them, whatever their layers; a way's decks at two levels two decks; a tunnel's height limit; a path's joins with itself (#129), 2026-11-28; 103: a track's map nodes, as a road's: a track meets a road only at a node of both (#117), 2026-11-28; 102: the decks over tubes, the terrain's single-sample spikes taken out, the 3D blocks shared by the processes (#119), 2026-11-27; 101: the 3D solve the least earthwork under hard joins, clearances and laws, a join a map node of both at its place (#119); 100: the map's own bridge / tunnel ranges, and each tunnel's cover with its feature (#118),2026-11-27; 99: upstream dev merged into the fork main again, 2026-11-25 (350 commits: FACTS_FORMAT 34, dev's 32 a merged segment's surface (merged_surface) on the fork's 33; the tunnel record's key suffix .rst1 beside the fork's shapes suffix; the road system's decks, skew and snow; the fork's grading, interchange (ix), walls and drivability work kept, kernel 630); 98: a ramp lands on a line of at most the road's max grade (gradeshapes.ramp: a ground rising off a deck's end faster carried the embankment's floor 40 m over level ground), 2026-11-25; 97: the pieces of a road that several interchanges give are put together in the interchanges' rank (their roads and place), not in their keys' order, which followed the plans' format (ix/pipeline.region, ix/owner.rank_of), 2026-11-25; 96: cuttings' walls by the plan's weight, fill walls at any height (grading.fill_walls: the side wall weights of every road's plan, -1 a cutting's, +1 a fill's, 0 none, kernel 583: the flat strip the lattice's teeth reach behind a weighted wall), 2026-11-25; 95: fill walls (grading.fill_walls: the plans' cut rows gain the fill walls' weights, columns 6 and 7, the kernel's flat strip and step beside a road on a fill, BNE_FILL_WALLS), 2026-11-25; 94: the interchange owner (PR #72: one extent, one key, one solver per interchange) and the order and heights relaxation of the interchange solver (ix/s3_order.py, ix/relax.py: an infeasible interchange eases the least it can) merged onto 93, 2026-11-22; 93: upstream dev merged into the fork main, 2026-11-21 (the plans' flags: the fork's TUNNEL bit 4, dev's SURFACE_WIDTH moved to 8; its width taper and the fork's tunnel wall faces in one grading kernel); 92: the fork main's 70-76 merged onto 91, 2026-11-21: a road beside a tunnel's section in the open keeps its own ground (70, grading BESIDE_TRENCH_KEEPS), a higher road ending on a lower road's middle is met by it (71, JUNCTION_MAJOR_END_ON), a piece of a long road is dropped under 1 m of it, not a share (72, roads.MIN_PART_M, part_floor), a stacked deck's ramp is tied to its own level, a way's level change welds at its joint and a branch's end on a deck follows the parent's final height (73, TIE_LEVELS_ON, MERGE_WELD_ON, END_ON_ITER_ON), the rail bed's nodes on a lattice on the globe (74, railprofile.lattice_rows), a road crossing under a long deck near its end dips under it (75, UNDER_LONG_ON), a deck between abutments far apart in height is a ramp (76, RAMP_ON); 91: upstream dev's 74 (its own numbering 63-74, kept at the end) and the fork's 90 merged, 2026-11-19; 90: a station's walkable underpass has the floor of its ground at both ends (railunderpass.profile: its floor ramps down to an end whose ground lies under the floor taken from the rails' bed, 8 % at most, no flight down into the street; Vienna's Erzherzog-Karl-Strasse: a box 2.8 m over the primary road in its cutting, two trucks hit its flight), 2026-11-19; 89: a deck's end is not over the road it meets (grading._under_decks: within gradeshapes.JOIN_M of the deck's first or last point there is no headroom to keep, the road at the deck's end is at the deck's height there: a street through the node of a Paris bridge's end could only go down from its own plan, 9 mm under the secondary road the deck puts at its ground, a road laws' network of 66 chains without an answer), 2026-11-19; 88: a tunnel's floor with dips under the roads over its tube is held to its road's grade and vertical curve at its class's speed, its portals' end grade kept (roads.bore_smooth, the carriageways' solve: the hull's corner at a dip and at a portal was 1.3 % of change of grade in one sample, the A23's tunnel under its ramp), 2026-11-18; 87: a tunnel's floor goes down under the roads over its tube (roads.bore_dips, bore_round: the hull of the ground knew nothing of them, Porte Maillot's Peripherique tubes stood 4.5-5 m under the slip roads over them for a 5 m tube; no dip within SECTION_MIN_M of a portal, none steeper from a portal than the road's grade), a road at the tube's own level has no arch cover asked of it (roads.arch_cover_over), the shapes' deck end at a tunnel's end is where the structure leaves the ground (gradeshapes._Verdicts.links: La Defense's 67-piece system), a road laid past another's end is not on it and the laws' bounds follow a road between vertices (roadlaws), 2026-11-18; 86: one road is one member of the shapes' systems (gradeshapes.one_road): a road cut in lane sections in one cell and whole in its neighbour was both, its deck and the tunnel it goes into twice (21 ends for 6), and Vienna's A23 viaduct rose 2.3 m over its ground in the world's solve, 1.7 m over its carriageway beside it (trucks 19 -> 6 hits with the walls and platform of 84), 2026-11-18; 85: (BNE_SHAPES) the interchange shapes' grade and curve bounds are each segment's own spacing's (native VERSION 309, carriageways ds: the kernel held a whole piece to the grade of its closest two samples, a dip piece 232 m long to 0.3 m of it; 23 such pieces in one Shanghai region), plans of a place with a piece of uneven spacing move by centimetres (Zurich's decks 0.01-0.07 m), 2026-11-18; 84: the road tiles' retaining walls stand under the rail decks as under a road's deck (roads.retaining_walls: railways.tile_decks, DECK_D under their line) and a railway station's platform stands by the track's own bed, its kerb the deck's depth on a bridge (railstationmesh.reference, railways.bed_at): Vienna's A23 over Erzherzog-Karl-Strasse, trucks 19 -> 11 hits, the busway's cutting walls through the rail bridges, the platform slab 1.4 m over the primary under the viaduct, 2026-11-18; 83: (BNE_SHAPES) a road's lane sections meeting end to end are one road going on, not two decks one over the other (gradeshapes._road_of, _end_meets: Shanghai's Yan'an elevated road, a 35-piece system infeasible by a 12.7 m clearance round its own joint, left as it was, now solved), 2026-11-18; 82: which of two crossing ways leaves the ground is findground's one cost law (the way that costs less earth by its own grade, the deck's run first), for roads and rails, asked by the shapes, the railways' profile and the underpass pass; 81: a tunnel's portal where a bridge goes on from it is the structure's own height, the line between the ground at the tunnel's other end and the deck's far end, at least clearing the ground under the deck, never over the ground at the node (roads.mouth_over_deck), not the ground read outward under the deck: Galleria Casagranda's tunnels and bridge, dropped 15 m by the gorge's floor (a 31 % grade), now level at the lip (drivability 55.3 -> 30.9 and 51.1 -> 26.7), Brunau's far portal as before, 2026-11-18; 80: a ground stub between a junction and its bridge's end is the abutment (grading._abut_ends: the road's own chain behind the node, not the road beyond it), and a side road is landed (rank promotion) only where it meets the road's own height at its mouth (roadlaws.land: stands()): Riva's Via Gardesana primary bridge step 0.298 -> 0.016 m, 2026-11-18; 79: a side road lands on the one part of a held road its mouth is on, with that part's grade (roadlaws.land: part_at), and a point past a deck's end is not under it (grading._under_decks: the High Five's secondary pinned 160 % at a joint, 9 road networks the laws left as they are -> 4), 2026-11-18; 78: a track's one grade law, railways.GRADE 5 % (was 2 % for the decks' ramps, the approaches and the lifts, 2.5 % in gradeshapes, 2 % in railroadseam): the rail beds and the ground graded to them, 2026-11-18; 77: a road's cover over a low arch is asked over the tube's own footprint, not the soil beside it (roads.arch_parts side=0: Brunau's motorway beside the tube was lifted 5.8 m), 2026-11-18; 76: two roads side by side at other levels meet at one line, a retaining wall's (grading.level_walls: Plan.cut on both, the lower's face, the higher's fall; each keeps its own lanes: a link road on the ground beside an exit ramp in its cutting was dug 7.3 m); 75: a road's end at a tunnel's mouth is the road's own level, not the face the node stands on (roads.fill_mouth: plan_roads mouth, the pins' plans, a tunnel's portal where no road joins it: the road into the Gotthard tunnel filled 8.3 m, now 1.8 m; Brunau's far portal 5 m high), 2026-11-18; 74: a structure part's end on another structure part's line (a crossover or switch on a viaduct the map has in one part) is a node of the rail chain graph, the branch at the through track's height there (railways._switch_split: Zurich's Duttweilerbruecke viaduct, a 118 m crossover 6 m under it at both ends), 2026-11-18; 73: findground: a railway's bridge rises over a road or a track on the ground under it by its headroom (the road is no longer dug; not over a road's own mapped tunnel, which goes down), a viaduct's joints lie on the line between its ends, a short rail bridge on level ground stays a bridge; 72: a road under a bridge gets its signed height limit, else 4 m (roads.MIN_BRIDGE_HEADROOM_M, was 6 m for every road), a track under one 6 m (roads.RAIL_HEADROOM_M, the approach lifts over a track too: bridge_lifts gave them a road's); 71: which of two crossing structures is over the other is the map's kinds, then its levels, a track's as a road's (gradeshapes._over; a rail deck's level the map's, railways.bridge_levels, every track was level 1: Zurich's Duttweilerbruecke on level 2 rose over the railway viaduct on level 3 that crosses 7 m over it), 2026-11-17; 70 (also): the interchange shapes as one source (a deck's floor, stacked turns cleared all along, a long tunnel never an underpass, a tunnel's floor the shape's, a rail deck the railways' bed, a road over a low arch over its cover, road laws held only where a shape set a height), 2026-11-17; 70: a road running beside a covered tunnel's section in the open (a trench) keeps its own ground past the section's painted edge whatever the rank gap (grading BESIDE_TRENCH_KEEPS, Plan.tunnel_section, gradebins TUNNEL: a primary along a trunk's trench in Barcelona was eased 1-3.5 m down toward its floor, the trucks on it in the ground at the kerb), a tunnel network reads its cover on the plans' own ground, the bridges the elevation holds under mapped decks taken out (grading tunnel_ground: a low arch and its portal faces stood in the deck of the street bridge over that trench), and two structures at different levels meet end to end only on a map node of both (gradeshapes._end_meets: 13 false joints in one 14-deck system), 2026-11-17; 69: a road under a railway at grade over its own mapped short tunnel keeps its dip on its own street, on lidar too, with the measured 4.5 m clearance, and a dead end does not hold it at the ground (grading UNDER_MAPPED_RUN_ON: Popoli's SR17 dipped 2.5 m and its service road 0.2 m under the track, the trucks hit the decks), and a rail bed point the asking window split differently takes the node's nearest points of its line (railprofile FIND_NEAR_ON: track 2 graded to decks 7.5 m up, mounds and cut walls through the track), 2026-11-16; 68: a railway over a road the map has in a short tunnel (not a motorway's or trunk's) stays at its bed and the road dips under it (railways.TUNNEL_AT_GRADE_ON, grading's rail span over a mapped underpass: no level-crossing exemption, no lidar cap), and the track's decks and ground meet at every node with no step (railways.STEPLESS_ON): Popoli's railway over the SR17 stepped 4.5-5.2 m, 2026-11-16; 67: a road bridge over a road the map has in a short tunnel (an underpass) is never raised, the road under dips to clear it (grading UNDER_TUNNEL_FIXED_ON: the SR17 over Via Aldo Moro at Popoli), 2026-11-16; 66: a road with a height limit (max_height_m, a maxheight sign) under a road bridge gets that limit under the girders, not the 6 m guess: its dip (grading), the deck's profile and its abutments' lifts (roads.road_sign_at, BNE_ROAD_SIGNED_UNDER; after PR #922); a road under a deck is not raised to the road beside it (grading.share_corridors, CORRIDOR_UNDER_RAISE_M), 2026-11-13; 65: a rail bed coupled to the roads beside it keeps each vertex within its own roads' band after the run-out along the track (earthfast railseam: a move down to a bus lane the track lies in no longer carries 2 m onto a street it crosses 30 m on), and a lower road crossing a tunnel part the elevation shows open all along eases onto its carriageway whatever the class gap (gradebins OPEN_TUNNEL, Plan.open_tunnel): Kennedybruecke in Vienna stepped 2.65 m and 1.2 m (GitHub #1169), 2026-11-13; 64: a street closed to cars (a cycleway with its sidewalks mapped on it) is a road of the plans (roads.STYLE "cycleway": London's filtered Warren Street, the user's report 2026-11-12), FACTS_FORMAT 26; 63: a track running down a street inside its carriageway (railways.street_along, STREET_ALONG_M) cuts the 3D track there and is flush with the street, like a crossing road (Fells Point's Thames Street trolley tracks, the user's report 16), and roads.FACTS_FORMAT 25 (the widths of laned town streets between buildings), 2026-11-12; 61: deterministic maths (GitHub #1169: the kernels' and the server's sin / atan2 / hypot / exp / pow / dot / norm from the libm crate and exact formulations, dm.rs / dnp.py / dmath.py: Windows, Linux and every glibc / CPU plan the same roads), FACTS_FORMAT 23, 2026-11-12; 60: a short rail bridge over a road (10-12 m) dips the road under it (grading RAIL_MIN_CROSS_M), to the height limit the road signs (max_height_m, RAIL_SIGNED_ON) at most 2.5 m, and the rail bridges of a long segment are kept (railways MIN_PART_M, were dropped under 0.1 % of it) and on their place (pmtiles anchors, pmtiles.FORMAT 2; Robitnik's PR #1193), FACTS_FORMAT 22; 59: a motorway's or trunk road's built-up test 90 m out (roads.URBAN_HIGHWAY_BESIDE_M, wyo-backroads' PR #1117: its urban flag and widths); 58: plans independent of the order cells are planned in (a road width per copy of the road, roadwidth._memo_key; railway ground per centimetre at its own point; pin heights per candidate copy and context, _stronger_zs; the decks round a point past the cell being planned, _near_pack, each deck its home cell's copy, _decks_in), FACTS_FORMAT 20, 2026-11-12; 57 (56 not used): one source per tunnel network (the grading takes a tunnel's floor and sections from the tunnel networks' solve, their portals graded by the roads' plans alone), tunnels under flat ground buried by default (not in a trench the ground shows, not beside a slip road joining), only a street lower than the bare ground kept off a tube's cover, 2026-11-12; 55: tunnels as networks: a tunnel's joints at the floor of the whole tunnel (earthfast tunnel_chain_nodes, GitHub #1160 #1161 #490, Tromsø), the tube fitted under a road over a short section, opt-in burial under flat ground (BNE_TUNNEL_BURY), 2026-11-12; 54: FACTS_FORMAT 18 (town streets narrowed to the walls along them, roads._wall_capped: the graded corridors with them); 53: two carriageways overlapping in plan at other levels: the point is the road's it lies deeper in (earthfast gradebins, the S1's east lanes under Rautenweg's bank ramp, GitHub #1083), 2026-11-12; 52: lid junctions (GitHub #1083: Vienna's S1 under Rautenweg and Suedtiroler Platz, Porte Maillot) and slip roads at raised junctions (#960): a ground road that ends at a deck joint is no road under the deck (grading.JOINT_ROADS: the junction's own arms asked 8 m of clearance over themselves); an abutment's lift from the bridge whose end is nearest (NEAREST_END); an approach fill is a surface, the road's own climb taken off it and smoothed (APPROACH_FILL, approach.rs FILL_SMOOTH_M: no sag where a ramp meets a road climbing away, the A6 at Heilbronn #1176); a dipped road no longer holds its whole length beside other roads (DIP_HOLDS off: an M1 slip road stepped 1.4 m off the raised road it forks from); FACTS_FORMAT 17 (a junction over a tunnel in the open is an underpass, gradesep JOINED_ENDS); and each joint of a deck chain at one height (roads.DECK_WELD); 51: a raised junction is a height, not an offset (grading JR_FILL: an arm end above the junction rises only to its height, an arm filled to the ramp's surface, the ramp's remainder less what the stub climbs out of its abutment's cut; Wesley Chapel's SR 56 decks 13 m over I-75 for the real 7 m, GitHub #1043), and the dips under a deck see it climb from its ends and the junction raise carry its abutments (UNDER_CLIMB, JR_CARRY: I-75 dipped 1.6 m under them, now 0.4 m); 50: roads side by side agree in height (grading.share_corridors: a fork's branches, a slip road beside the road it joins, a road dipped under a deck and the ramp beside it; 0.4-0.8 m ramps across the lanes at Wesley Chapel #1043 and Findlay #1045; dirt roads without synthetic damage, smoothed as their class, and not eased flat onto a paved shoulder they leave; tunnel mouth plans without grade rank; a rail line from its longest copy); 49: FACTS_FORMAT 16 (lane sections of merged highways with one-sided auxiliary-lane tapers graded, PR #880; measured default widths, narrow winding rural roads); 48: both 47s merged; 47 (bumps): a rail bed's plan cut out of the carriageway of a road it crosses at grade (grading.rail_yield_pieces: a 0.3-0.7 m dip across the road at level crossings, Fells Point's streets with their tracks), and the deck-ground correction faded in from a deck end on the ground (grading.deck_ground_abut_taper: I-405's overpass ends read 5 m low off their fill); 47 (curves): the road centrelines rounded and curvature continuous by default (roadsmooth.py ON, G2 spirals, raceways included, interior connectors pinned: the user 2026-11-12, banked ovals ridden over their chords); 46: a side road trimmed at its mouth has its bank and widen cut with its line (they were left as long as the untrimmed line, and every later plan in the set read shifted bank values: 289 of 905 banked plans in 87 captured sets); 45: both of the 2026-11-11 night's 44s at once (the small and big PR batches each bumped to 44): one road planned in pieces meets itself at one height (grading.weld_continuations), a side road's mouth ends at the painted edge with a 20 m Hermite ramp (grading.trim_side_mouths), a rural minor road's flat verge is 1 m, and unclassified side roads get the gentle rank side ease (RANK_SIDE_MAX_DIFF 6) (PR #1107); and railway beds from one lattice of node profiles (railprofile.py: the same bed in every tile and grading cell), long smoothing of ground beds and rounded bends, switches brought to the lines they join, a road crossing a track at grade flush with it, a short rail bridge over a road on level ground a level crossing, a road under a rail bridge on lidar lowered at most 1 m (BNE_RAIL_UNDER_LIDAR_DROP) (PR #1106); 43: the plans' elevation has the bridges it holds under mapped decks taken out (grading.DECK_GROUND_*: the Pont de Normandie's 60-150 m ridge under its deck, GitHub #1098); 42: an overpass's abutment lift reads the road under beside the deck, as that road's own plan reads it (grading.ground_under_deck, LIFT_UNDER_BESIDE: an elevation holding the deck over a motorway cut asked 6.7-8.5 m at Albox, GitHub #1086, PR #1090); 41: a short road tunnel grade separation made ground still holds the railway over it at underpass clearance (railways.road_underpasses reads the map's tunnel ranges too: Nashville, PR #1094); 40: no junction raise at a freeway's own deck, nor for a lift only an elevation model holding the deck over the road under asks (grading JR_OWN_CLASS / JR_TRUSTED: Andalusia's roundabouts and slip roads stood 5-8 m over the ground, GitHub #1077); 39: road grading ranks: a built (paved / cobble) road keeps its own ground where a dirt road runs beside it, the dirt road adapting; a side road eases onto the higher road's ground (RANK_SIDE_FADE_M, RANK_HEIGHT_FADE_M) and the blend starts at the painted asphalt edge; a road with no equal-ranked road at a point holds its own carriageway, and a junction pad takes only the highest-ranked branch (GitHub #771, PR #1050); 38: a road under a measured deck needs only real headroom under it, the deck as measured over it (grading UNDER_MEASURED_ON: I-75 dipped 1.5 m under an overpass at Findlay); 37: the ramp envelope only where the geometry breaks (a step of 0.3 m or more where roads meet, a raised road steeper than 12 % and than before), else nothing changes; 36: the roads round a raised junction and a freeway overpass's approaches on ramps no steeper than 6 % (grading.ramp_envelope: steps of 45-58 % at Findlay's diverging diamond), freeway links rise with their junction; 35: an approach's junction rises with it (grading JUNCTION_RAISE_ON: the junction's roads no longer cap its ramp; GitHub #1043, #1045); 34: a ground track takes a distant deck's rise over its own bed, not its height (railways.profile: a mountain line's deck carried down at 2 % stood Andermatt's station 14 m up, GitHub #1051); 33: a small roundabout's ring wider by its fitted radius (roads.ring_width, PR #1048); 32: a measured deck on the ground where clearance needs a lift is stale (grading OBS_STALE_LIFT_M, roads OBS_STALE_M: GitHub #1045), and 31's tunnel end rule taken back (it pushed portals out of approach cuts at Caldecott, Tom Lantos, the Gotthard); 31: a tunnel's short open end run over a drop is tube (roads.portal_cover: Fort Pitt's east portal onto its bridge); 30: FACTS_FORMAT 13 (skew crossings' grade-separation bridges long enough for the road under them, GitHub #1020); 29: FACTS_FORMAT 12 (a long road's copies far from its home agree on its bridges over underpasses, GitHub #1020); 28: a rail bed beside a road that crosses under it (a bridge, SEAM_CROSS_M of height at a || upstream dev's numbering: 74: FACTS_FORMAT 31 (small ML outlines kept behind OSM houses, osmml.py), 2026-11-19; 73: FACTS_FORMAT 30 (street walls without the machine-learned outlines OSM makes stale, osmml.py), 2026-11-18; 72: a road holds its carriageway whole only where no approach of its rank leading onto a bridge lies (earthfast gradebins Pt.arank: the Stonehouse Bridge's deck end in Plymouth stepped 1.6 m into the gyratory it runs into since PR #1107 made the gyratory's pieces one road in the blend, GitHub #1374), 2026-11-17; 71: the ramp envelope's second pass (after the dips under decks and the snaps) takes its floor no higher than the plans then (grading._floor_now): a slip road dipped with its trunk under a deck was stood back up to its undipped height, 6.9 m over the trunk at its gore (Sao Paulo's 23 de Maio, GitHub #1329), 2026-11-17; 70: a deck's lift run out along a ground track never stands it over the deck's own height run out at GRADE (railways.profile: a rail bridge's mapped end down a stream's bank lifted the line 8-11 m over the floodplain for 500 m, Findlay OH, GitHub #1384), 2026-11-17; 69: FACTS_FORMAT 29 (a mapped width wider than the road's lanes can be is a right-of-way, taken out: roads.width_repair, MA Route 2 30.5 m on a two-lane trunk, GitHub #901), 2026-11-17; 68: FACTS_FORMAT 28 (level ranges from the home copy laid on each copy's own extent, roads.home_ranges; PR #1399), 2026-11-16; 67: a single span's ends as their approaches are laid (grading._grade_match reads a bank-side end on its fill, fill_abutment: a stream bridge by Alsfeld was tilted 2.6 m across its 16 m deck by an end mapped down the bank), 2026-11-16; 66: a road with a height limit (max_height_m, a maxheight sign) under a road bridge gets that limit under the girders, not the 6 m guess: its dip (grading), the deck's profile and its abutments' lifts (roads.road_sign_at, BNE_ROAD_SIGNED_UNDER; after PR #922); a road under a deck is not raised to the road beside it (grading.share_corridors, CORRIDOR_UNDER_RAISE_M), 2026-11-13; 65: a rail bed coupled to the roads beside it keeps each vertex within its own roads' band after the run-out along the track (earthfast railseam: a move down to a bus lane the track lies in no longer carries 2 m onto a street it crosses 30 m on), and a lower road crossing a tunnel part the elevation shows open all along eases onto its carriageway whatever the class gap (gradebins OPEN_TUNNEL, Plan.open_tunnel): Kennedybruecke in Vienna stepped 2.65 m and 1.2 m (GitHub #1169), 2026-11-13; 64: a street closed to cars (a cycleway with its sidewalks mapped on it) is a road of the plans (roads.STYLE "cycleway": London's filtered Warren Street, the user's report 2026-11-12), FACTS_FORMAT 26; 63: a track running down a street inside its carriageway (railways.street_along, STREET_ALONG_M) cuts the 3D track there and is flush with the street, like a crossing road (Fells Point's Thames Street trolley tracks, the user's report 16), and roads.FACTS_FORMAT 25 (the widths of laned town streets between buildings), 2026-11-12; 61: deterministic maths (GitHub #1169: the kernels' and the server's sin / atan2 / hypot / exp / pow / dot / norm from the libm crate and exact formulations, dm.rs / dnp.py / dmath.py: Windows, Linux and every glibc / CPU plan the same roads), FACTS_FORMAT 23, 2026-11-12; 60: a short rail bridge over a road (10-12 m) dips the road under it (grading RAIL_MIN_CROSS_M), to the height limit the road signs (max_height_m, RAIL_SIGNED_ON) at most 2.5 m, and the rail bridges of a long segment are kept (railways MIN_PART_M, were dropped under 0.1 % of it) and on their place (pmtiles anchors, pmtiles.FORMAT 2; Robitnik's PR #1193), FACTS_FORMAT 22; 59: a motorway's or trunk road's built-up test 90 m out (roads.URBAN_HIGHWAY_BESIDE_M, wyo-backroads' PR #1117: its urban flag and widths); 58: plans independent of the order cells are planned in (a road width per copy of the road, roadwidth._memo_key; railway ground per centimetre at its own point; pin heights per candidate copy and context, _stronger_zs; the decks round a point past the cell being planned, _near_pack, each deck its home cell's copy, _decks_in), FACTS_FORMAT 20, 2026-11-12; 57 (56 not used): one source per tunnel network (the grading takes a tunnel's floor and sections from the tunnel networks' solve, their portals graded by the roads' plans alone), tunnels under flat ground buried by default (not in a trench the ground shows, not beside a slip road joining), only a street lower than the bare ground kept off a tube's cover, 2026-11-12; 55: tunnels as networks: a tunnel's joints at the floor of the whole tunnel (earthfast tunnel_chain_nodes, GitHub #1160 #1161 #490, Tromsø), the tube fitted under a road over a short section, opt-in burial under flat ground (BNE_TUNNEL_BURY), 2026-11-12; 54: FACTS_FORMAT 18 (town streets narrowed to the walls along them, roads._wall_capped: the graded corridors with them); 53: two carriageways overlapping in plan at other levels: the point is the road's it lies deeper in (earthfast gradebins, the S1's east lanes under Rautenweg's bank ramp, GitHub #1083), 2026-11-12; 52: lid junctions (GitHub #1083: Vienna's S1 under Rautenweg and Suedtiroler Platz, Porte Maillot) and slip roads at raised junctions (#960): a ground road that ends at a deck joint is no road under the deck (grading.JOINT_ROADS: the junction's own arms asked 8 m of clearance over themselves); an abutment's lift from the bridge whose end is nearest (NEAREST_END); an approach fill is a surface, the road's own climb taken off it and smoothed (APPROACH_FILL, approach.rs FILL_SMOOTH_M: no sag where a ramp meets a road climbing away, the A6 at Heilbronn #1176); a dipped road no longer holds its whole length beside other roads (DIP_HOLDS off: an M1 slip road stepped 1.4 m off the raised road it forks from); FACTS_FORMAT 17 (a junction over a tunnel in the open is an underpass, gradesep JOINED_ENDS); and each joint of a deck chain at one height (roads.DECK_WELD); 51: a raised junction is a height, not an offset (grading JR_FILL: an arm end above the junction rises only to its height, an arm filled to the ramp's surface, the ramp's remainder less what the stub climbs out of its abutment's cut; Wesley Chapel's SR 56 decks 13 m over I-75 for the real 7 m, GitHub #1043), and the dips under a deck see it climb from its ends and the junction raise carry its abutments (UNDER_CLIMB, JR_CARRY: I-75 dipped 1.6 m under them, now 0.4 m); 50: roads side by side agree in height (grading.share_corridors: a fork's branches, a slip road beside the road it joins, a road dipped under a deck and the ramp beside it; 0.4-0.8 m ramps across the lanes at Wesley Chapel #1043 and Findlay #1045; dirt roads without synthetic damage, smoothed as their class, and not eased flat onto a paved shoulder they leave; tunnel mouth plans without grade rank; a rail line from its longest copy); 49: FACTS_FORMAT 16 (lane sections of merged highways with one-sided auxiliary-lane tapers graded, PR #880; measured default widths, narrow winding rural roads); 48: both 47s merged; 47 (bumps): a rail bed's plan cut out of the carriageway of a road it crosses at grade (grading.rail_yield_pieces: a 0.3-0.7 m dip across the road at level crossings, Fells Point's streets with their tracks), and the deck-ground correction faded in from a deck end on the ground (grading.deck_ground_abut_taper: I-405's overpass ends read 5 m low off their fill); 47 (curves): the road centrelines rounded and curvature continuous by default (roadsmooth.py ON, G2 spirals, raceways included, interior connectors pinned: the user 2026-11-12, banked ovals ridden over their chords); 46: a side road trimmed at its mouth has its bank and widen cut with its line (they were left as long as the untrimmed line, and every later plan in the set read shifted bank values: 289 of 905 banked plans in 87 captured sets); 45: both of the 2026-11-11 night's 44s at once (the small and big PR batches each bumped to 44): one road planned in pieces meets itself at one height (grading.weld_continuations), a side road's mouth ends at the painted edge with a 20 m Hermite ramp (grading.trim_side_mouths), a rural minor road's flat verge is 1 m, and unclassified side roads get the gentle rank side ease (RANK_SIDE_MAX_DIFF 6) (PR #1107); and railway beds from one lattice of node profiles (railprofile.py: the same bed in every tile and grading cell), long smoothing of ground beds and rounded bends, switches brought to the lines they join, a road crossing a track at grade flush with it, a short rail bridge over a road on level ground a level crossing, a road under a rail bridge on lidar lowered at most 1 m (BNE_RAIL_UNDER_LIDAR_DROP) (PR #1106); 43: the plans' elevation has the bridges it holds under mapped decks taken out (grading.DECK_GROUND_*: the Pont de Normandie's 60-150 m ridge under its deck, GitHub #1098); 42: an overpass's abutment lift reads the road under beside the deck, as that road's own plan reads it (grading.ground_under_deck, LIFT_UNDER_BESIDE: an elevation holding the deck over a motorway cut asked 6.7-8.5 m at Albox, GitHub #1086, PR #1090); 41: a short road tunnel grade separation made ground still holds the railway over it at underpass clearance (railways.road_underpasses reads the map's tunnel ranges too: Nashville, PR #1094); 40: no junction raise at a freeway's own deck, nor for a lift only an elevation model holding the deck over the road under asks (grading JR_OWN_CLASS / JR_TRUSTED: Andalusia's roundabouts and slip roads stood 5-8 m over the ground, GitHub #1077); 39: road grading ranks: a built (paved / cobble) road keeps its own ground where a dirt road runs beside it, the dirt road adapting; a side road eases onto the higher road's ground (RANK_SIDE_FADE_M, RANK_HEIGHT_FADE_M) and the blend starts at the painted asphalt edge; a road with no equal-ranked road at a point holds its own carriageway, and a junction pad takes only the highest-ranked branch (GitHub #771, PR #1050); 38: a road under a measured deck needs only real headroom under it, the deck as measured over it (grading UNDER_MEASURED_ON: I-75 dipped 1.5 m under an overpass at Findlay); 37: the ramp envelope only where the geometry breaks (a step of 0.3 m or more where roads meet, a raised road steeper than 12 % and than before), else nothing changes; 36: the roads round a raised junction and a freeway overpass's approaches on ramps no steeper than 6 % (grading.ramp_envelope: steps of 45-58 % at Findlay's diverging diamond), freeway links rise with their junction; 35: an approach's junction rises with it (grading JUNCTION_RAISE_ON: the junction's roads no longer cap its ramp; GitHub #1043, #1045); 34: a ground track takes a distant deck's rise over its own bed, not its height (railways.profile: a mountain line's deck carried down at 2 % stood Andermatt's station 14 m up, GitHub #1051); 33: a small roundabout's ring wider by its fitted radius (roads.ring_width, PR #1048); 32: a measured deck on the ground where clearance needs a lift is stale (grading OBS_STALE_LIFT_M, roads OBS_STALE_M: GitHub #1045), and 31's tunnel end rule taken back (it pushed portals out of approach cuts at Caldecott, Tom Lantos, the Gotthard); 31: a tunnel's short open end run over a drop is tube (roads.portal_cover: Fort Pitt's east portal onto its bridge); 30: FACTS_FORMAT 13 (skew crossings' grade-separation bridges long enough for the road under them, GitHub #1020); 29: FACTS_FORMAT 12 (a long road's copies far from its home agree on its bridges over underpasses, GitHub #1020); 28: a rail bed beside a road that crosses under it (a bridge, SEAM_CROSS_M of height at a; the user's terrain rule (a road on the ground follows its own terrain's grade and curve over the 5 m chord, its curve read over the path's longest chord near an end, grade3d.laws.lay); 132: one drive law, the solve's and the drivability measure's (grade3d.solve.chords: its speeds, its 5 m chord, every point of the line straight between the samples, on through a node where the road goes on: solve.through; and plan_merge's trim keeping a side road's own heights, earthfast 689; was the change of grade at each sample, up to 1.12 times the limit between them: fork #379, of #321), 2026-12-03; 131: one answer per 3D block by rule among its least-cost answers, the least drive-law load then the least change from the ground (grade3d.solve._rule over _face: a block's heights no longer HiGHS's vertex, fork #373), 2026-12-04; 130: a car park's storey of headroom (roads.CAR_PARK_HEADROOM_M) under a deck for its aisles on decks too and for the service roads inside a car park with storeys (roads.car_park_rings; the user, 2026-12-04, #318: Barcelona's stacked ramps held a truck's 4 m), 2026-12-04; 129: a road planned at the width its tile paints, the road specs read with the build's land cover (grading.PlanStore's urban: a town's residential street at Popoli was 5.5 m in the 3D solve and 7.7 m in its tile, #413), 2026-12-04; 128: lane sections laid as every road, on the map's line with their own placement=*: an unplaced one beside the section it goes on from, widened toward its added lanes, its median edge where it was (roads.road_layout, lanesections VERSION 4: fork #331), 2026-12-03; 127: a road or a track on the ground within seatiles.LOW_ROAD_SHORE_M of the sea never under it in the 3D solve (grade3d.laws.lay's lo, a bound of the program: the sea's surface + grading.UNDER_SEA_M or its terrain, the lower; none on a polder's; fork #355); 126: a road adding lanes widens on their side alone, its edge on the side adding none where it was and the new lane opening at its edge, a road with no fewer-lane road before it in the middle of its line (roads.road_layout, tapers::joint_sides: fork #331), 2026-12-03; 125: a block's solved height is read for a road whichever copy of it the block solved, its lane section or the road itself (grade3d.region.z_at: the A25 west of its viaduct at Popoli had none, SolveMissing); 124: the ground stays under every deck the 3D solve lays, its decks of a road on the ground over a tube too (grading._deck_unders: the slope beside the Peripherique's trunk at Porte Maillot stood 0.6 m over the deck the solve made of it, #339), 2026-12-03; 123: where a road adds lanes its width change as long as its added lanes ask at its speed (tapers::lanes_added), its lane lines and the AI's lanes going on from the other road's (roads.lane_moves: fork #282), 2026-12-03; 122: every road's width change as long as its design speed asks, its graded core widened with it (roads.road_tapers' one rule, BNE_SPEED_TAPERS retired: fork #274), 2026-12-03; 121: the junctions' ground (#230): two roads on the ground side by side into their node cost earthwork where they differ by more than the junction's grade across their overlapping lanes (grade3d.samples.shared_ground, problem.shared, "near"), and in the build each road's own line keeps its solved height where carriageways overlap (grading._lane_pick); a covered tunnel's section in the open holds its floor under its carriageway (lane_surface, #229: Porte Maillot's portal); a road crossing over itself held over its other pass where they stand over each other, not over a stretch of itself (grade3d.problem.over, #226: Casagranda's car park helix, its blocks kept on disk with no answer, block_none), 2026-12-02; 120:the 3D solve's earthwork and grade changes as two parts of one equality row each (grade3d.solve.program, #216): the same program, but where it has answers of one cost HiGHS lands on another (Yokohama's block (8, 10): 265 of 43,806 samples more than 1 cm), 2026-12-02; 119: upstream dev merged into the fork main again, 2026-12-01 (dev's 76: its tq 141 subsea profiles, on the fork's carriageway solve; its 112: a deck's free-end step measured over END_STEP_RUN_M, PR #1450; a cell's road stage kept beside its plans, grading._Planner._make_cell); 118: the ground under a track is laid to its solved bed (#207): the bed read as the elevation it is, not as "up" in the planning region's frame (d^2 / 2R lower: 17.3 m at Compiegne, 14.8 km from its region's centre, a trench 11 to 18 m under the track), and no longer moved toward the roads beside it after the solve (railroadseam.couple, gone); 117: two tracks are joined where the map joins them (a node of both), not wherever their ends lie within 2.5 m: every track was read as the one road "rail", any two "two parts of one way end to end" (gradeshapes._road_of, #201: Saint-Denis, a stub of the line under the yard's bridges joined to a bridge track over it, its block with no answer); 116: a road is not held under or over the carriageway it merges into (grade3d.samples "merge": on the overlap that runs into their join a clearance holds only where the structure's own road climbs it from the join), and a road passing its own tunnel at one point is not cut there (grade3d.network._cut), #199: Issy's car park ramps on Rue Aristide Briand and Yokohama's link deck left their blocks with no answer; 115: the decks the 3D solve laid kept with each cell's plans, the ground nowhere over their road (grading.under_decks, #195: Popoli's A25 viaduct ran its last 80 m 0.2 to 1.4 m under a ground nothing lowered); 114: a deck the 3D solve makes over a tube longer at a skewed crossing, as far as its road runs alone (grade3d.decks, #187; merged at 113 in PR #190, so the plans, tiles and blocks made before it were kept and the game showed the deck as before: #193), that deck its slab and the roof the solve held, not a road on the ground, where the shoulders are fitted (grade3d.shoulders' lids: the street in the open beside its tube keeps its band under it, #193), 2026-12-01; 113: a bridge range lengthened over the roads crossing under it on the skew (roads.FACTS_FORMAT 36, #182): the ground pieces and decks it plans from, 2026-11-30; 112: a road's shoulders where they fit after the 3D solve, a wall's band the lower road's where two on the ground at other levels meet; their level line the lower one's edge as built, the higher one's ground from the band's back (#161, #169), 2026-11-30; 111: a road a volume as wide as its travel lanes (no shoulders, at most its mapped lanes) and as tall as its headroom, clearances where two at two levels intersect, one order per overlap (#155), 2026-11-30; 110: under a road's carriageway the ground its solved surface (#154), 2026-11-29; 109: a part at another level of its road no copy of it, a helix's turns three parts (#148), 2026-11-29; 108: joins read from the node graph alone, a contact by a join that join, an end only lying on a line a touch (#142); 107: an end a map node of both marks is a joint (the node within NODE_M of it, its nearest end); a car park aisle's height limit a car's where no sign gives one; no clearance within 20 m of a path's end the map joins to nothing driven (#135), 2026-11-28; 106: a crossing is joined where no route through the map's joins can part the two by its clearance, not by fixed distances (#135), 2026-11-28; 105: a link's ground part a link; each sample its member's law, not its path's fastest; a piece of a road its own stretch's map nodes; two parts of one road at two levels meeting end to end only (#133), 2026-11-28; 104: two roads joined where the map joins them, whatever their layers; a way's decks at two levels two decks; a tunnel's height limit; a path's joins with itself (#129), 2026-11-28; 103: a track's map nodes, as a road's: a track meets a road only at a node of both (#117), 2026-11-28; 102: the decks over tubes, the terrain's single-sample spikes taken out, the 3D blocks shared by the processes (#119), 2026-11-27; 101: the 3D solve the least earthwork under hard joins, clearances and laws, a join a map node of both at its place (#119); 100: the map's own bridge / tunnel ranges, and each tunnel's cover with its feature (#118),2026-11-27; 99: upstream dev merged into the fork main again, 2026-11-25 (350 commits: FACTS_FORMAT 34, dev's 32 a merged segment's surface (merged_surface) on the fork's 33; the tunnel record's key suffix .rst1 beside the fork's shapes suffix; the road system's decks, skew and snow; the fork's grading, interchange (ix), walls and drivability work kept, kernel 630); 98: a ramp lands on a line of at most the road's max grade (gradeshapes.ramp: a ground rising off a deck's end faster carried the embankment's floor 40 m over level ground), 2026-11-25; 97: the pieces of a road that several interchanges give are put together in the interchanges' rank (their roads and place), not in their keys' order, which followed the plans' format (ix/pipeline.region, ix/owner.rank_of), 2026-11-25; 96: cuttings' walls by the plan's weight, fill walls at any height (grading.fill_walls: the side wall weights of every road's plan, -1 a cutting's, +1 a fill's, 0 none, kernel 583: the flat strip the lattice's teeth reach behind a weighted wall), 2026-11-25; 95: fill walls (grading.fill_walls: the plans' cut rows gain the fill walls' weights, columns 6 and 7, the kernel's flat strip and step beside a road on a fill, BNE_FILL_WALLS), 2026-11-25; 94: the interchange owner (PR #72: one extent, one key, one solver per interchange) and the order and heights relaxation of the interchange solver (ix/s3_order.py, ix/relax.py: an infeasible interchange eases the least it can) merged onto 93, 2026-11-22; 93: upstream dev merged into the fork main, 2026-11-21 (the plans' flags: the fork's TUNNEL bit 4, dev's SURFACE_WIDTH moved to 8; its width taper and the fork's tunnel wall faces in one grading kernel); 92: the fork main's 70-76 merged onto 91, 2026-11-21: a road beside a tunnel's section in the open keeps its own ground (70, grading BESIDE_TRENCH_KEEPS), a higher road ending on a lower road's middle is met by it (71, JUNCTION_MAJOR_END_ON), a piece of a long road is dropped under 1 m of it, not a share (72, roads.MIN_PART_M, part_floor), a stacked deck's ramp is tied to its own level, a way's level change welds at its joint and a branch's end on a deck follows the parent's final height (73, TIE_LEVELS_ON, MERGE_WELD_ON, END_ON_ITER_ON), the rail bed's nodes on a lattice on the globe (74, railprofile.lattice_rows), a road crossing under a long deck near its end dips under it (75, UNDER_LONG_ON), a deck between abutments far apart in height is a ramp (76, RAMP_ON); 91: upstream dev's 74 (its own numbering 63-74, kept at the end) and the fork's 90 merged, 2026-11-19; 90: a station's walkable underpass has the floor of its ground at both ends (railunderpass.profile: its floor ramps down to an end whose ground lies under the floor taken from the rails' bed, 8 % at most, no flight down into the street; Vienna's Erzherzog-Karl-Strasse: a box 2.8 m over the primary road in its cutting, two trucks hit its flight), 2026-11-19; 89: a deck's end is not over the road it meets (grading._under_decks: within gradeshapes.JOIN_M of the deck's first or last point there is no headroom to keep, the road at the deck's end is at the deck's height there: a street through the node of a Paris bridge's end could only go down from its own plan, 9 mm under the secondary road the deck puts at its ground, a road laws' network of 66 chains without an answer), 2026-11-19; 88: a tunnel's floor with dips under the roads over its tube is held to its road's grade and vertical curve at its class's speed, its portals' end grade kept (roads.bore_smooth, the carriageways' solve: the hull's corner at a dip and at a portal was 1.3 % of change of grade in one sample, the A23's tunnel under its ramp), 2026-11-18; 87: a tunnel's floor goes down under the roads over its tube (roads.bore_dips, bore_round: the hull of the ground knew nothing of them, Porte Maillot's Peripherique tubes stood 4.5-5 m under the slip roads over them for a 5 m tube; no dip within SECTION_MIN_M of a portal, none steeper from a portal than the road's grade), a road at the tube's own level has no arch cover asked of it (roads.arch_cover_over), the shapes' deck end at a tunnel's end is where the structure leaves the ground (gradeshapes._Verdicts.links: La Defense's 67-piece system), a road laid past another's end is not on it and the laws' bounds follow a road between vertices (roadlaws), 2026-11-18; 86: one road is one member of the shapes' systems (gradeshapes.one_road): a road cut in lane sections in one cell and whole in its neighbour was both, its deck and the tunnel it goes into twice (21 ends for 6), and Vienna's A23 viaduct rose 2.3 m over its ground in the world's solve, 1.7 m over its carriageway beside it (trucks 19 -> 6 hits with the walls and platform of 84), 2026-11-18; 85: (BNE_SHAPES) the interchange shapes' grade and curve bounds are each segment's own spacing's (native VERSION 309, carriageways ds: the kernel held a whole piece to the grade of its closest two samples, a dip piece 232 m long to 0.3 m of it; 23 such pieces in one Shanghai region), plans of a place with a piece of uneven spacing move by centimetres (Zurich's decks 0.01-0.07 m), 2026-11-18; 84: the road tiles' retaining walls stand under the rail decks as under a road's deck (roads.retaining_walls: railways.tile_decks, DECK_D under their line) and a railway station's platform stands by the track's own bed, its kerb the deck's depth on a bridge (railstationmesh.reference, railways.bed_at): Vienna's A23 over Erzherzog-Karl-Strasse, trucks 19 -> 11 hits, the busway's cutting walls through the rail bridges, the platform slab 1.4 m over the primary under the viaduct, 2026-11-18; 83: (BNE_SHAPES) a road's lane sections meeting end to end are one road going on, not two decks one over the other (gradeshapes._road_of, _end_meets: Shanghai's Yan'an elevated road, a 35-piece system infeasible by a 12.7 m clearance round its own joint, left as it was, now solved), 2026-11-18; 82: which of two crossing ways leaves the ground is findground's one cost law (the way that costs less earth by its own grade, the deck's run first), for roads and rails, asked by the shapes, the railways' profile and the underpass pass; 81: a tunnel's portal where a bridge goes on from it is the structure's own height, the line between the ground at the tunnel's other end and the deck's far end, at least clearing the ground under the deck, never over the ground at the node (roads.mouth_over_deck), not the ground read outward under the deck: Galleria Casagranda's tunnels and bridge, dropped 15 m by the gorge's floor (a 31 % grade), now level at the lip (drivability 55.3 -> 30.9 and 51.1 -> 26.7), Brunau's far portal as before, 2026-11-18; 80: a ground stub between a junction and its bridge's end is the abutment (grading._abut_ends: the road's own chain behind the node, not the road beyond it), and a side road is landed (rank promotion) only where it meets the road's own height at its mouth (roadlaws.land: stands()): Riva's Via Gardesana primary bridge step 0.298 -> 0.016 m, 2026-11-18; 79: a side road lands on the one part of a held road its mouth is on, with that part's grade (roadlaws.land: part_at), and a point past a deck's end is not under it (grading._under_decks: the High Five's secondary pinned 160 % at a joint, 9 road networks the laws left as they are -> 4), 2026-11-18; 78: a track's one grade law, railways.GRADE 5 % (was 2 % for the decks' ramps, the approaches and the lifts, 2.5 % in gradeshapes, 2 % in railroadseam): the rail beds and the ground graded to them, 2026-11-18; 77: a road's cover over a low arch is asked over the tube's own footprint, not the soil beside it (roads.arch_parts side=0: Brunau's motorway beside the tube was lifted 5.8 m), 2026-11-18; 76: two roads side by side at other levels meet at one line, a retaining wall's (grading.level_walls: Plan.cut on both, the lower's face, the higher's fall; each keeps its own lanes: a link road on the ground beside an exit ramp in its cutting was dug 7.3 m); 75: a road's end at a tunnel's mouth is the road's own level, not the face the node stands on (roads.fill_mouth: plan_roads mouth, the pins' plans, a tunnel's portal where no road joins it: the road into the Gotthard tunnel filled 8.3 m, now 1.8 m; Brunau's far portal 5 m high), 2026-11-18; 74: a structure part's end on another structure part's line (a crossover or switch on a viaduct the map has in one part) is a node of the rail chain graph, the branch at the through track's height there (railways._switch_split: Zurich's Duttweilerbruecke viaduct, a 118 m crossover 6 m under it at both ends), 2026-11-18; 73: findground: a railway's bridge rises over a road or a track on the ground under it by its headroom (the road is no longer dug; not over a road's own mapped tunnel, which goes down), a viaduct's joints lie on the line between its ends, a short rail bridge on level ground stays a bridge; 72: a road under a bridge gets its signed height limit, else 4 m (roads.MIN_BRIDGE_HEADROOM_M, was 6 m for every road), a track under one 6 m (roads.RAIL_HEADROOM_M, the approach lifts over a track too: bridge_lifts gave them a road's); 71: which of two crossing structures is over the other is the map's kinds, then its levels, a track's as a road's (gradeshapes._over; a rail deck's level the map's, railways.bridge_levels, every track was level 1: Zurich's Duttweilerbruecke on level 2 rose over the railway viaduct on level 3 that crosses 7 m over it), 2026-11-17; 70 (also): the interchange shapes as one source (a deck's floor, stacked turns cleared all along, a long tunnel never an underpass, a tunnel's floor the shape's, a rail deck the railways' bed, a road over a low arch over its cover, road laws held only where a shape set a height), 2026-11-17; 70: a road running beside a covered tunnel's section in the open (a trench) keeps its own ground past the section's painted edge whatever the rank gap (grading BESIDE_TRENCH_KEEPS, Plan.tunnel_section, gradebins TUNNEL: a primary along a trunk's trench in Barcelona was eased 1-3.5 m down toward its floor, the trucks on it in the ground at the kerb), a tunnel network reads its cover on the plans' own ground, the bridges the elevation holds under mapped decks taken out (grading tunnel_ground: a low arch and its portal faces stood in the deck of the street bridge over that trench), and two structures at different levels meet end to end only on a map node of both (gradeshapes._end_meets: 13 false joints in one 14-deck system), 2026-11-17; 69: a road under a railway at grade over its own mapped short tunnel keeps its dip on its own street, on lidar too, with the measured 4.5 m clearance, and a dead end does not hold it at the ground (grading UNDER_MAPPED_RUN_ON: Popoli's SR17 dipped 2.5 m and its service road 0.2 m under the track, the trucks hit the decks), and a rail bed point the asking window split differently takes the node's nearest points of its line (railprofile FIND_NEAR_ON: track 2 graded to decks 7.5 m up, mounds and cut walls through the track), 2026-11-16; 68: a railway over a road the map has in a short tunnel (not a motorway's or trunk's) stays at its bed and the road dips under it (railways.TUNNEL_AT_GRADE_ON, grading's rail span over a mapped underpass: no level-crossing exemption, no lidar cap), and the track's decks and ground meet at every node with no step (railways.STEPLESS_ON): Popoli's railway over the SR17 stepped 4.5-5.2 m, 2026-11-16; 67: a road bridge over a road the map has in a short tunnel (an underpass) is never raised, the road under dips to clear it (grading UNDER_TUNNEL_FIXED_ON: the SR17 over Via Aldo Moro at Popoli), 2026-11-16; 66: a road with a height limit (max_height_m, a maxheight sign) under a road bridge gets that limit under the girders, not the 6 m guess: its dip (grading), the deck's profile and its abutments' lifts (roads.road_sign_at, BNE_ROAD_SIGNED_UNDER; after PR #922); a road under a deck is not raised to the road beside it (grading.share_corridors, CORRIDOR_UNDER_RAISE_M), 2026-11-13; 65: a rail bed coupled to the roads beside it keeps each vertex within its own roads' band after the run-out along the track (earthfast railseam: a move down to a bus lane the track lies in no longer carries 2 m onto a street it crosses 30 m on), and a lower road crossing a tunnel part the elevation shows open all along eases onto its carriageway whatever the class gap (gradebins OPEN_TUNNEL, Plan.open_tunnel): Kennedybruecke in Vienna stepped 2.65 m and 1.2 m (GitHub #1169), 2026-11-13; 64: a street closed to cars (a cycleway with its sidewalks mapped on it) is a road of the plans (roads.STYLE "cycleway": London's filtered Warren Street, the user's report 2026-11-12), FACTS_FORMAT 26; 63: a track running down a street inside its carriageway (railways.street_along, STREET_ALONG_M) cuts the 3D track there and is flush with the street, like a crossing road (Fells Point's Thames Street trolley tracks, the user's report 16), and roads.FACTS_FORMAT 25 (the widths of laned town streets between buildings), 2026-11-12; 61: deterministic maths (GitHub #1169: the kernels' and the server's sin / atan2 / hypot / exp / pow / dot / norm from the libm crate and exact formulations, dm.rs / dnp.py / dmath.py: Windows, Linux and every glibc / CPU plan the same roads), FACTS_FORMAT 23, 2026-11-12; 60: a short rail bridge over a road (10-12 m) dips the road under it (grading RAIL_MIN_CROSS_M), to the height limit the road signs (max_height_m, RAIL_SIGNED_ON) at most 2.5 m, and the rail bridges of a long segment are kept (railways MIN_PART_M, were dropped under 0.1 % of it) and on their place (pmtiles anchors, pmtiles.FORMAT 2; Robitnik's PR #1193), FACTS_FORMAT 22; 59: a motorway's or trunk road's built-up test 90 m out (roads.URBAN_HIGHWAY_BESIDE_M, wyo-backroads' PR #1117: its urban flag and widths); 58: plans independent of the order cells are planned in (a road width per copy of the road, roadwidth._memo_key; railway ground per centimetre at its own point; pin heights per candidate copy and context, _stronger_zs; the decks round a point past the cell being planned, _near_pack, each deck its home cell's copy, _decks_in), FACTS_FORMAT 20, 2026-11-12; 57 (56 not used): one source per tunnel network (the grading takes a tunnel's floor and sections from the tunnel networks' solve, their portals graded by the roads' plans alone), tunnels under flat ground buried by default (not in a trench the ground shows, not beside a slip road joining), only a street lower than the bare ground kept off a tube's cover, 2026-11-12; 55: tunnels as networks: a tunnel's joints at the floor of the whole tunnel (earthfast tunnel_chain_nodes, GitHub #1160 #1161 #490, Tromsø), the tube fitted under a road over a short section, opt-in burial under flat ground (BNE_TUNNEL_BURY), 2026-11-12; 54: FACTS_FORMAT 18 (town streets narrowed to the walls along them, roads._wall_capped: the graded corridors with them); 53: two carriageways overlapping in plan at other levels: the point is the road's it lies deeper in (earthfast gradebins, the S1's east lanes under Rautenweg's bank ramp, GitHub #1083), 2026-11-12; 52: lid junctions (GitHub #1083: Vienna's S1 under Rautenweg and Suedtiroler Platz, Porte Maillot) and slip roads at raised junctions (#960): a ground road that ends at a deck joint is no road under the deck (grading.JOINT_ROADS: the junction's own arms asked 8 m of clearance over themselves); an abutment's lift from the bridge whose end is nearest (NEAREST_END); an approach fill is a surface, the road's own climb taken off it and smoothed (APPROACH_FILL, approach.rs FILL_SMOOTH_M: no sag where a ramp meets a road climbing away, the A6 at Heilbronn #1176); a dipped road no longer holds its whole length beside other roads (DIP_HOLDS off: an M1 slip road stepped 1.4 m off the raised road it forks from); FACTS_FORMAT 17 (a junction over a tunnel in the open is an underpass, gradesep JOINED_ENDS); and each joint of a deck chain at one height (roads.DECK_WELD); 51: a raised junction is a height, not an offset (grading JR_FILL: an arm end above the junction rises only to its height, an arm filled to the ramp's surface, the ramp's remainder less what the stub climbs out of its abutment's cut; Wesley Chapel's SR 56 decks 13 m over I-75 for the real 7 m, GitHub #1043), and the dips under a deck see it climb from its ends and the junction raise carry its abutments (UNDER_CLIMB, JR_CARRY: I-75 dipped 1.6 m under them, now 0.4 m); 50: roads side by side agree in height (grading.share_corridors: a fork's branches, a slip road beside the road it joins, a road dipped under a deck and the ramp beside it; 0.4-0.8 m ramps across the lanes at Wesley Chapel #1043 and Findlay #1045; dirt roads without synthetic damage, smoothed as their class, and not eased flat onto a paved shoulder they leave; tunnel mouth plans without grade rank; a rail line from its longest copy); 49: FACTS_FORMAT 16 (lane sections of merged highways with one-sided auxiliary-lane tapers graded, PR #880; measured default widths, narrow winding rural roads); 48: both 47s merged; 47 (bumps): a rail bed's plan cut out of the carriageway of a road it crosses at grade (grading.rail_yield_pieces: a 0.3-0.7 m dip across the road at level crossings, Fells Point's streets with their tracks), and the deck-ground correction faded in from a deck end on the ground (grading.deck_ground_abut_taper: I-405's overpass ends read 5 m low off their fill); 47 (curves): the road centrelines rounded and curvature continuous by default (roadsmooth.py ON, G2 spirals, raceways included, interior connectors pinned: the user 2026-11-12, banked ovals ridden over their chords); 46: a side road trimmed at its mouth has its bank and widen cut with its line (they were left as long as the untrimmed line, and every later plan in the set read shifted bank values: 289 of 905 banked plans in 87 captured sets); 45: both of the 2026-11-11 night's 44s at once (the small and big PR batches each bumped to 44): one road planned in pieces meets itself at one height (grading.weld_continuations), a side road's mouth ends at the painted edge with a 20 m Hermite ramp (grading.trim_side_mouths), a rural minor road's flat verge is 1 m, and unclassified side roads get the gentle rank side ease (RANK_SIDE_MAX_DIFF 6) (PR #1107); and railway beds from one lattice of node profiles (railprofile.py: the same bed in every tile and grading cell), long smoothing of ground beds and rounded bends, switches brought to the lines they join, a road crossing a track at grade flush with it, a short rail bridge over a road on level ground a level crossing, a road under a rail bridge on lidar lowered at most 1 m (BNE_RAIL_UNDER_LIDAR_DROP) (PR #1106); 43: the plans' elevation has the bridges it holds under mapped decks taken out (grading.DECK_GROUND_*: the Pont de Normandie's 60-150 m ridge under its deck, GitHub #1098); 42: an overpass's abutment lift reads the road under beside the deck, as that road's own plan reads it (grading.ground_under_deck, LIFT_UNDER_BESIDE: an elevation holding the deck over a motorway cut asked 6.7-8.5 m at Albox, GitHub #1086, PR #1090); 41: a short road tunnel grade separation made ground still holds the railway over it at underpass clearance (railways.road_underpasses reads the map's tunnel ranges too: Nashville, PR #1094); 40: no junction raise at a freeway's own deck, nor for a lift only an elevation model holding the deck over the road under asks (grading JR_OWN_CLASS / JR_TRUSTED: Andalusia's roundabouts and slip roads stood 5-8 m over the ground, GitHub #1077); 39: road grading ranks: a built (paved / cobble) road keeps its own ground where a dirt road runs beside it, the dirt road adapting; a side road eases onto the higher road's ground (RANK_SIDE_FADE_M, RANK_HEIGHT_FADE_M) and the blend starts at the painted asphalt edge; a road with no equal-ranked road at a point holds its own carriageway, and a junction pad takes only the highest-ranked branch (GitHub #771, PR #1050); 38: a road under a measured deck needs only real headroom under it, the deck as measured over it (grading UNDER_MEASURED_ON: I-75 dipped 1.5 m under an overpass at Findlay); 37: the ramp envelope only where the geometry breaks (a step of 0.3 m or more where roads meet, a raised road steeper than 12 % and than before), else nothing changes; 36: the roads round a raised junction and a freeway overpass's approaches on ramps no steeper than 6 % (grading.ramp_envelope: steps of 45-58 % at Findlay's diverging diamond), freeway links rise with their junction; 35: an approach's junction rises with it (grading JUNCTION_RAISE_ON: the junction's roads no longer cap its ramp; GitHub #1043, #1045); 34: a ground track takes a distant deck's rise over its own bed, not its height (railways.profile: a mountain line's deck carried down at 2 % stood Andermatt's station 14 m up, GitHub #1051); 33: a small roundabout's ring wider by its fitted radius (roads.ring_width, PR #1048); 32: a measured deck on the ground where clearance needs a lift is stale (grading OBS_STALE_LIFT_M, roads OBS_STALE_M: GitHub #1045), and 31's tunnel end rule taken back (it pushed portals out of approach cuts at Caldecott, Tom Lantos, the Gotthard); 31: a tunnel's short open end run over a drop is tube (roads.portal_cover: Fort Pitt's east portal onto its bridge); 30: FACTS_FORMAT 13 (skew crossings' grade-separation bridges long enough for the road under them, GitHub #1020); 29: FACTS_FORMAT 12 (a long road's copies far from its home agree on its bridges over underpasses, GitHub #1020); 28: a rail bed beside a road that crosses under it (a bridge, SEAM_CROSS_M of height at a || upstream dev's numbering: 74: FACTS_FORMAT 31 (small ML outlines kept behind OSM houses, osmml.py), 2026-11-19; 73: FACTS_FORMAT 30 (street walls without the machine-learned outlines OSM makes stale, osmml.py), 2026-11-18; 72: a road holds its carriageway whole only where no approach of its rank leading onto a bridge lies (earthfast gradebins Pt.arank: the Stonehouse Bridge's deck end in Plymouth stepped 1.6 m into the gyratory it runs into since PR #1107 made the gyratory's pieces one road in the blend, GitHub #1374), 2026-11-17; 71: the ramp envelope's second pass (after the dips under decks and the snaps) takes its floor no higher than the plans then (grading._floor_now): a slip road dipped with its trunk under a deck was stood back up to its undipped height, 6.9 m over the trunk at its gore (Sao Paulo's 23 de Maio, GitHub #1329), 2026-11-17; 70: a deck's lift run out along a ground track never stands it over the deck's own height run out at GRADE (railways.profile: a rail bridge's mapped end down a stream's bank lifted the line 8-11 m over the floodplain for 500 m, Findlay OH, GitHub #1384), 2026-11-17; 69: FACTS_FORMAT 29 (a mapped width wider than the road's lanes can be is a right-of-way, taken out: roads.width_repair, MA Route 2 30.5 m on a two-lane trunk, GitHub #901), 2026-11-17; 68: FACTS_FORMAT 28 (level ranges from the home copy laid on each copy's own extent, roads.home_ranges; PR #1399), 2026-11-16; 67: a single span's ends as their approaches are laid (grading._grade_match reads a bank-side end on its fill, fill_abutment: a stream bridge by Alsfeld was tilted 2.6 m across its 16 m deck by an end mapped down the bank), 2026-11-16; 66: a road with a height limit (max_height_m, a maxheight sign) under a road bridge gets that limit under the girders, not the 6 m guess: its dip (grading), the deck's profile and its abutments' lifts (roads.road_sign_at, BNE_ROAD_SIGNED_UNDER; after PR #922); a road under a deck is not raised to the road beside it (grading.share_corridors, CORRIDOR_UNDER_RAISE_M), 2026-11-13; 65: a rail bed coupled to the roads beside it keeps each vertex within its own roads' band after the run-out along the track (earthfast railseam: a move down to a bus lane the track lies in no longer carries 2 m onto a street it crosses 30 m on), and a lower road crossing a tunnel part the elevation shows open all along eases onto its carriageway whatever the class gap (gradebins OPEN_TUNNEL, Plan.open_tunnel): Kennedybruecke in Vienna stepped 2.65 m and 1.2 m (GitHub #1169), 2026-11-13; 64: a street closed to cars (a cycleway with its sidewalks mapped on it) is a road of the plans (roads.STYLE "cycleway": London's filtered Warren Street, the user's report 2026-11-12), FACTS_FORMAT 26; 63: a track running down a street inside its carriageway (railways.street_along, STREET_ALONG_M) cuts the 3D track there and is flush with the street, like a crossing road (Fells Point's Thames Street trolley tracks, the user's report 16), and roads.FACTS_FORMAT 25 (the widths of laned town streets between buildings), 2026-11-12; 61: deterministic maths (GitHub #1169: the kernels' and the server's sin / atan2 / hypot / exp / pow / dot / norm from the libm crate and exact formulations, dm.rs / dnp.py / dmath.py: Windows, Linux and every glibc / CPU plan the same roads), FACTS_FORMAT 23, 2026-11-12; 60: a short rail bridge over a road (10-12 m) dips the road under it (grading RAIL_MIN_CROSS_M), to the height limit the road signs (max_height_m, RAIL_SIGNED_ON) at most 2.5 m, and the rail bridges of a long segment are kept (railways MIN_PART_M, were dropped under 0.1 % of it) and on their place (pmtiles anchors, pmtiles.FORMAT 2; Robitnik's PR #1193), FACTS_FORMAT 22; 59: a motorway's or trunk road's built-up test 90 m out (roads.URBAN_HIGHWAY_BESIDE_M, wyo-backroads' PR #1117: its urban flag and widths); 58: plans independent of the order cells are planned in (a road width per copy of the road, roadwidth._memo_key; railway ground per centimetre at its own point; pin heights per candidate copy and context, _stronger_zs; the decks round a point past the cell being planned, _near_pack, each deck its home cell's copy, _decks_in), FACTS_FORMAT 20, 2026-11-12; 57 (56 not used): one source per tunnel network (the grading takes a tunnel's floor and sections from the tunnel networks' solve, their portals graded by the roads' plans alone), tunnels under flat ground buried by default (not in a trench the ground shows, not beside a slip road joining), only a street lower than the bare ground kept off a tube's cover, 2026-11-12; 55: tunnels as networks: a tunnel's joints at the floor of the whole tunnel (earthfast tunnel_chain_nodes, GitHub #1160 #1161 #490, Tromsø), the tube fitted under a road over a short section, opt-in burial under flat ground (BNE_TUNNEL_BURY), 2026-11-12; 54: FACTS_FORMAT 18 (town streets narrowed to the walls along them, roads._wall_capped: the graded corridors with them); 53: two carriageways overlapping in plan at other levels: the point is the road's it lies deeper in (earthfast gradebins, the S1's east lanes under Rautenweg's bank ramp, GitHub #1083), 2026-11-12; 52: lid junctions (GitHub #1083: Vienna's S1 under Rautenweg and Suedtiroler Platz, Porte Maillot) and slip roads at raised junctions (#960): a ground road that ends at a deck joint is no road under the deck (grading.JOINT_ROADS: the junction's own arms asked 8 m of clearance over themselves); an abutment's lift from the bridge whose end is nearest (NEAREST_END); an approach fill is a surface, the road's own climb taken off it and smoothed (APPROACH_FILL, approach.rs FILL_SMOOTH_M: no sag where a ramp meets a road climbing away, the A6 at Heilbronn #1176); a dipped road no longer holds its whole length beside other roads (DIP_HOLDS off: an M1 slip road stepped 1.4 m off the raised road it forks from); FACTS_FORMAT 17 (a junction over a tunnel in the open is an underpass, gradesep JOINED_ENDS); and each joint of a deck chain at one height (roads.DECK_WELD); 51: a raised junction is a height, not an offset (grading JR_FILL: an arm end above the junction rises only to its height, an arm filled to the ramp's surface, the ramp's remainder less what the stub climbs out of its abutment's cut; Wesley Chapel's SR 56 decks 13 m over I-75 for the real 7 m, GitHub #1043), and the dips under a deck see it climb from its ends and the junction raise carry its abutments (UNDER_CLIMB, JR_CARRY: I-75 dipped 1.6 m under them, now 0.4 m); 50: roads side by side agree in height (grading.share_corridors: a fork's branches, a slip road beside the road it joins, a road dipped under a deck and the ramp beside it; 0.4-0.8 m ramps across the lanes at Wesley Chapel #1043 and Findlay #1045; dirt roads without synthetic damage, smoothed as their class, and not eased flat onto a paved shoulder they leave; tunnel mouth plans without grade rank; a rail line from its longest copy); 49: FACTS_FORMAT 16 (lane sections of merged highways with one-sided auxiliary-lane tapers graded, PR #880; measured default widths, narrow winding rural roads); 48: both 47s merged; 47 (bumps): a rail bed's plan cut out of the carriageway of a road it crosses at grade (grading.rail_yield_pieces: a 0.3-0.7 m dip across the road at level crossings, Fells Point's streets with their tracks), and the deck-ground correction faded in from a deck end on the ground (grading.deck_ground_abut_taper: I-405's overpass ends read 5 m low off their fill); 47 (curves): the road centrelines rounded and curvature continuous by default (roadsmooth.py ON, G2 spirals, raceways included, interior connectors pinned: the user 2026-11-12, banked ovals ridden over their chords); 46: a side road trimmed at its mouth has its bank and widen cut with its line (they were left as long as the untrimmed line, and every later plan in the set read shifted bank values: 289 of 905 banked plans in 87 captured sets); 45: both of the 2026-11-11 night's 44s at once (the small and big PR batches each bumped to 44): one road planned in pieces meets itself at one height (grading.weld_continuations), a side road's mouth ends at the painted edge with a 20 m Hermite ramp (grading.trim_side_mouths), a rural minor road's flat verge is 1 m, and unclassified side roads get the gentle rank side ease (RANK_SIDE_MAX_DIFF 6) (PR #1107); and railway beds from one lattice of node profiles (railprofile.py: the same bed in every tile and grading cell), long smoothing of ground beds and rounded bends, switches brought to the lines they join, a road crossing a track at grade flush with it, a short rail bridge over a road on level ground a level crossing, a road under a rail bridge on lidar lowered at most 1 m (BNE_RAIL_UNDER_LIDAR_DROP) (PR #1106); 43: the plans' elevation has the bridges it holds under mapped decks taken out (grading.DECK_GROUND_*: the Pont de Normandie's 60-150 m ridge under its deck, GitHub #1098); 42: an overpass's abutment lift reads the road under beside the deck, as that road's own plan reads it (grading.ground_under_deck, LIFT_UNDER_BESIDE: an elevation holding the deck over a motorway cut asked 6.7-8.5 m at Albox, GitHub #1086, PR #1090); 41: a short road tunnel grade separation made ground still holds the railway over it at underpass clearance (railways.road_underpasses reads the map's tunnel ranges too: Nashville, PR #1094); 40: no junction raise at a freeway's own deck, nor for a lift only an elevation model holding the deck over the road under asks (grading JR_OWN_CLASS / JR_TRUSTED: Andalusia's roundabouts and slip roads stood 5-8 m over the ground, GitHub #1077); 39: road grading ranks: a built (paved / cobble) road keeps its own ground where a dirt road runs beside it, the dirt road adapting; a side road eases onto the higher road's ground (RANK_SIDE_FADE_M, RANK_HEIGHT_FADE_M) and the blend starts at the painted asphalt edge; a road with no equal-ranked road at a point holds its own carriageway, and a junction pad takes only the highest-ranked branch (GitHub #771, PR #1050); 38: a road under a measured deck needs only real headroom under it, the deck as measured over it (grading UNDER_MEASURED_ON: I-75 dipped 1.5 m under an overpass at Findlay); 37: the ramp envelope only where the geometry breaks (a step of 0.3 m or more where roads meet, a raised road steeper than 12 % and than before), else nothing changes; 36: the roads round a raised junction and a freeway overpass's approaches on ramps no steeper than 6 % (grading.ramp_envelope: steps of 45-58 % at Findlay's diverging diamond), freeway links rise with their junction; 35: an approach's junction rises with it (grading JUNCTION_RAISE_ON: the junction's roads no longer cap its ramp; GitHub #1043, #1045); 34: a ground track takes a distant deck's rise over its own bed, not its height (railways.profile: a mountain line's deck carried down at 2 % stood Andermatt's station 14 m up, GitHub #1051); 33: a small roundabout's ring wider by its fitted radius (roads.ring_width, PR #1048); 32: a measured deck on the ground where clearance needs a lift is stale (grading OBS_STALE_LIFT_M, roads OBS_STALE_M: GitHub #1045), and 31's tunnel end rule taken back (it pushed portals out of approach cuts at Caldecott, Tom Lantos, the Gotthard); 31: a tunnel's short open end run over a drop is tube (roads.portal_cover: Fort Pitt's east portal onto its bridge); 30: FACTS_FORMAT 13 (skew crossings' grade-separation bridges long enough for the road under them, GitHub #1020); 29: FACTS_FORMAT 12 (a long road's copies far from its home agree on its bridges over underpasses, GitHub #1020); 28: a rail bed beside a road that crosses under it (a bridge, SEAM_CROSS_M of height at a
                      # 133: a road on the ground the 3D solve pushes aside in plan where the wall between it and a road in a cutting beside it has no room (grade3d.plan, Block.moves; the build's roads layer where the solve put each road: grading.planned_roads, #319), 2026-12-04
                      # 140: the 3D solve's ground under a mapped deck, over a road or track on the ground, read from that road's own ground on either side along its line, not the deck's surface the elevation holds there (grade3d.ground.under_decks: I-90's cut under the BU Bridge's decks, fork #318), 2026-12-04
                      # 139: a crossing ordered by the kinds where each of the two comes off its structure onto the other's level within grade3d.layers.NEAR_END_M is a merge at one level, as one ordered by the levels near an end is (the Green Line's B branch off Commonwealth Ave's bridge at grade with Route 2 landing off the BU Bridge, fork #318), 2026-12-04
                      # 137: the 3D solve reads each road on its own driving side, its cell country's (roads.left_hand_of: it read every road right-hand, the tiles of a left-hand country drew them left, fork #341), 2026-12-04; 136: under a deck or track the 3D solve holds over a tube, the tube goes on, its vault fitted under it (roads.under_ceiling, vault_cap), and the ground stays under a track's span over a road tunnel (grading._span_unders, railways.span_undersides: the Rome-Pescara line at Popoli, #269), 2026-12-03; 135: a tunnel's open sections and mouths graded over their road's carriageway and shoulders as it is on the ground (grading.plan_halves, not the tube's width: the blend of two carriageways side by side jumped at Vienna A23's portal, fork #231), 2026-12-04
                      # 136: under a deck or track the 3D solve holds over a tube, the tube goes on, its vault fitted under it (roads.under_ceiling, vault_cap), and the ground stays under a track's span over a road tunnel (grading._span_unders, railways.span_undersides: the Rome-Pescara line at Popoli, #269), 2026-12-03; 135: a tunnel's open sections and mouths graded over their road's carriageway and shoulders as it is on the ground (grading.plan_halves, not the tube's width: the blend of two carriageways side by side jumped at Vienna A23's portal, fork #231), 2026-12-04
                      # 135: a tunnel's open sections and mouths graded over their road's carriageway and shoulders as it is on the ground (grading.plan_halves, not the tube's width: the blend of two carriageways side by side jumped at Vienna A23's portal, fork #231), 2026-12-04
                      # 134: a tunnel's samples in the 3D block's rule nearest its own profile, the curve between its junctions meeting their grades, level past its last, not the hill over it (grade3d.solve._tube_line: a 600 m tube went up to the clearance of the road over it, #451), 2026-12-04; 133: a road on the ground the 3D solve pushes aside in plan where the wall between it and a road in a cutting beside it has no room (grade3d.plan, Block.moves; the build's roads layer where the solve put each road: grading.planned_roads, #319), 2026-12-04
                      # 132: a car park's roads held to a car park's laws, a 15 m vertical curve and a 0.35 m slab under its storey (roads.CAR_PARK_CURVE_M, CAR_PARK_SLAB_M, car_park_road; the user, 2026-12-04, #318: Barcelona's ramps at Carrer de Santander 67-69), 2026-12-04; 131: one answer per 3D block by rule among its least-cost answers, the least drive-law load then the least change from the ground (grade3d.solve._rule over _face: a block's heights no longer HiGHS's vertex, fork #373), 2026-12-04; 130: a car park's storey of headroom (roads.CAR_PARK_HEADROOM_M) under a deck for its aisles on decks too and for the service roads inside a car park with storeys (roads.car_park_rings; the user, 2026-12-04, #318: Barcelona's stacked ramps held a truck's 4 m), 2026-12-04; 129: a road planned at the width its tile paints, the road specs read with the build's land cover (grading.PlanStore's urban: a town's residential street at Popoli was 5.5 m in the 3D solve and 7.7 m in its tile, #413), 2026-12-04; 128: lane sections laid as every road, on the map's line with their own placement=*: an unplaced one beside the section it goes on from, widened toward its added lanes, its median edge where it was (roads.road_layout, lanesections VERSION 4: fork #331), 2026-12-03; 127: a road or a track on the ground within seatiles.LOW_ROAD_SHORE_M of the sea never under it in the 3D solve (grade3d.laws.lay's lo, a bound of the program: the sea's surface + grading.UNDER_SEA_M or its terrain, the lower; none on a polder's; fork #355); 126: a road adding lanes widens on their side alone, its edge on the side adding none where it was and the new lane opening at its edge, a road with no fewer-lane road before it in the middle of its line (roads.road_layout, tapers::joint_sides: fork #331), 2026-12-03; 125: a block's solved height is read for a road whichever copy of it the block solved, its lane section or the road itself (grade3d.region.z_at: the A25 west of its viaduct at Popoli had none, SolveMissing); 124: the ground stays under every deck the 3D solve lays, its decks of a road on the ground over a tube too (grading._deck_unders: the slope beside the Peripherique's trunk at Porte Maillot stood 0.6 m over the deck the solve made of it, #339), 2026-12-03; 123: where a road adds lanes its width change as long as its added lanes ask at its speed (tapers::lanes_added), its lane lines and the AI's lanes going on from the other road's (roads.lane_moves: fork #282), 2026-12-03; 122: every road's width change as long as its design speed asks, its graded core widened with it (roads.road_tapers' one rule, BNE_SPEED_TAPERS retired: fork #274), 2026-12-03; 121: the junctions' ground (#230): two roads on the ground side by side into their node cost earthwork where they differ by more than the junction's grade across their overlapping lanes (grade3d.samples.shared_ground, problem.shared, "near"), and in the build each road's own line keeps its solved height where carriageways overlap (grading._lane_pick); a covered tunnel's section in the open holds its floor under its carriageway (lane_surface, #229: Porte Maillot's portal); a road crossing over itself held over its other pass where they stand over each other, not over a stretch of itself (grade3d.problem.over, #226: Casagranda's car park helix, its blocks kept on disk with no answer, block_none), 2026-12-02; 120:the 3D solve's earthwork and grade changes as two parts of one equality row each (grade3d.solve.program, #216): the same program, but where it has answers of one cost HiGHS lands on another (Yokohama's block (8, 10): 265 of 43,806 samples more than 1 cm), 2026-12-02; 119: upstream dev merged into the fork main again, 2026-12-01 (dev's 76: its tq 141 subsea profiles, on the fork's carriageway solve; its 112: a deck's free-end step measured over END_STEP_RUN_M, PR #1450; a cell's road stage kept beside its plans, grading._Planner._make_cell); 118: the ground under a track is laid to its solved bed (#207): the bed read as the elevation it is, not as "up" in the planning region's frame (d^2 / 2R lower: 17.3 m at Compiegne, 14.8 km from its region's centre, a trench 11 to 18 m under the track), and no longer moved toward the roads beside it after the solve (railroadseam.couple, gone); 117: two tracks are joined where the map joins them (a node of both), not wherever their ends lie within 2.5 m: every track was read as the one road "rail", any two "two parts of one way end to end" (gradeshapes._road_of, #201: Saint-Denis, a stub of the line under the yard's bridges joined to a bridge track over it, its block with no answer); 116: a road is not held under or over the carriageway it merges into (grade3d.samples "merge": on the overlap that runs into their join a clearance holds only where the structure's own road climbs it from the join), and a road passing its own tunnel at one point is not cut there (grade3d.network._cut), #199: Issy's car park ramps on Rue Aristide Briand and Yokohama's link deck left their blocks with no answer; 115: the decks the 3D solve laid kept with each cell's plans, the ground nowhere over their road (grading.under_decks, #195: Popoli's A25 viaduct ran its last 80 m 0.2 to 1.4 m under a ground nothing lowered); 114: a deck the 3D solve makes over a tube longer at a skewed crossing, as far as its road runs alone (grade3d.decks, #187; merged at 113 in PR #190, so the plans, tiles and blocks made before it were kept and the game showed the deck as before: #193), that deck its slab and the roof the solve held, not a road on the ground, where the shoulders are fitted (grade3d.shoulders' lids: the street in the open beside its tube keeps its band under it, #193), 2026-12-01; 113: a bridge range lengthened over the roads crossing under it on the skew (roads.FACTS_FORMAT 36, #182): the ground pieces and decks it plans from, 2026-11-30; 112: a road's shoulders where they fit after the 3D solve, a wall's band the lower road's where two on the ground at other levels meet; their level line the lower one's edge as built, the higher one's ground from the band's back (#161, #169), 2026-11-30; 111: a road a volume as wide as its travel lanes (no shoulders, at most its mapped lanes) and as tall as its headroom, clearances where two at two levels intersect, one order per overlap (#155), 2026-11-30; 110: under a road's carriageway the ground its solved surface (#154), 2026-11-29; 109: a part at another level of its road no copy of it, a helix's turns three parts (#148), 2026-11-29; 108: joins read from the node graph alone, a contact by a join that join, an end only lying on a line a touch (#142); 107: an end a map node of both marks is a joint (the node within NODE_M of it, its nearest end); a car park aisle's height limit a car's where no sign gives one; no clearance within 20 m of a path's end the map joins to nothing driven (#135), 2026-11-28; 106: a crossing is joined where no route through the map's joins can part the two by its clearance, not by fixed distances (#135), 2026-11-28; 105: a link's ground part a link; each sample its member's law, not its path's fastest; a piece of a road its own stretch's map nodes; two parts of one road at two levels meeting end to end only (#133), 2026-11-28; 104: two roads joined where the map joins them, whatever their layers; a way's decks at two levels two decks; a tunnel's height limit; a path's joins with itself (#129), 2026-11-28; 103: a track's map nodes, as a road's: a track meets a road only at a node of both (#117), 2026-11-28; 102: the decks over tubes, the terrain's single-sample spikes taken out, the 3D blocks shared by the processes (#119), 2026-11-27; 101: the 3D solve the least earthwork under hard joins, clearances and laws, a join a map node of both at its place (#119); 100: the map's own bridge / tunnel ranges, and each tunnel's cover with its feature (#118),2026-11-27; 99: upstream dev merged into the fork main again, 2026-11-25 (350 commits: FACTS_FORMAT 34, dev's 32 a merged segment's surface (merged_surface) on the fork's 33; the tunnel record's key suffix .rst1 beside the fork's shapes suffix; the road system's decks, skew and snow; the fork's grading, interchange (ix), walls and drivability work kept, kernel 630); 98: a ramp lands on a line of at most the road's max grade (gradeshapes.ramp: a ground rising off a deck's end faster carried the embankment's floor 40 m over level ground), 2026-11-25; 97: the pieces of a road that several interchanges give are put together in the interchanges' rank (their roads and place), not in their keys' order, which followed the plans' format (ix/pipeline.region, ix/owner.rank_of), 2026-11-25; 96: cuttings' walls by the plan's weight, fill walls at any height (grading.fill_walls: the side wall weights of every road's plan, -1 a cutting's, +1 a fill's, 0 none, kernel 583: the flat strip the lattice's teeth reach behind a weighted wall), 2026-11-25; 95: fill walls (grading.fill_walls: the plans' cut rows gain the fill walls' weights, columns 6 and 7, the kernel's flat strip and step beside a road on a fill, BNE_FILL_WALLS), 2026-11-25; 94: the interchange owner (PR #72: one extent, one key, one solver per interchange) and the order and heights relaxation of the interchange solver (ix/s3_order.py, ix/relax.py: an infeasible interchange eases the least it can) merged onto 93, 2026-11-22; 93: upstream dev merged into the fork main, 2026-11-21 (the plans' flags: the fork's TUNNEL bit 4, dev's SURFACE_WIDTH moved to 8; its width taper and the fork's tunnel wall faces in one grading kernel); 92: the fork main's 70-76 merged onto 91, 2026-11-21: a road beside a tunnel's section in the open keeps its own ground (70, grading BESIDE_TRENCH_KEEPS), a higher road ending on a lower road's middle is met by it (71, JUNCTION_MAJOR_END_ON), a piece of a long road is dropped under 1 m of it, not a share (72, roads.MIN_PART_M, part_floor), a stacked deck's ramp is tied to its own level, a way's level change welds at its joint and a branch's end on a deck follows the parent's final height (73, TIE_LEVELS_ON, MERGE_WELD_ON, END_ON_ITER_ON), the rail bed's nodes on a lattice on the globe (74, railprofile.lattice_rows), a road crossing under a long deck near its end dips under it (75, UNDER_LONG_ON), a deck between abutments far apart in height is a ramp (76, RAMP_ON); 91: upstream dev's 74 (its own numbering 63-74, kept at the end) and the fork's 90 merged, 2026-11-19; 90: a station's walkable underpass has the floor of its ground at both ends (railunderpass.profile: its floor ramps down to an end whose ground lies under the floor taken from the rails' bed, 8 % at most, no flight down into the street; Vienna's Erzherzog-Karl-Strasse: a box 2.8 m over the primary road in its cutting, two trucks hit its flight), 2026-11-19; 89: a deck's end is not over the road it meets (grading._under_decks: within gradeshapes.JOIN_M of the deck's first or last point there is no headroom to keep, the road at the deck's end is at the deck's height there: a street through the node of a Paris bridge's end could only go down from its own plan, 9 mm under the secondary road the deck puts at its ground, a road laws' network of 66 chains without an answer), 2026-11-19; 88: a tunnel's floor with dips under the roads over its tube is held to its road's grade and vertical curve at its class's speed, its portals' end grade kept (roads.bore_smooth, the carriageways' solve: the hull's corner at a dip and at a portal was 1.3 % of change of grade in one sample, the A23's tunnel under its ramp), 2026-11-18; 87: a tunnel's floor goes down under the roads over its tube (roads.bore_dips, bore_round: the hull of the ground knew nothing of them, Porte Maillot's Peripherique tubes stood 4.5-5 m under the slip roads over them for a 5 m tube; no dip within SECTION_MIN_M of a portal, none steeper from a portal than the road's grade), a road at the tube's own level has no arch cover asked of it (roads.arch_cover_over), the shapes' deck end at a tunnel's end is where the structure leaves the ground (gradeshapes._Verdicts.links: La Defense's 67-piece system), a road laid past another's end is not on it and the laws' bounds follow a road between vertices (roadlaws), 2026-11-18; 86: one road is one member of the shapes' systems (gradeshapes.one_road): a road cut in lane sections in one cell and whole in its neighbour was both, its deck and the tunnel it goes into twice (21 ends for 6), and Vienna's A23 viaduct rose 2.3 m over its ground in the world's solve, 1.7 m over its carriageway beside it (trucks 19 -> 6 hits with the walls and platform of 84), 2026-11-18; 85: (BNE_SHAPES) the interchange shapes' grade and curve bounds are each segment's own spacing's (native VERSION 309, carriageways ds: the kernel held a whole piece to the grade of its closest two samples, a dip piece 232 m long to 0.3 m of it; 23 such pieces in one Shanghai region), plans of a place with a piece of uneven spacing move by centimetres (Zurich's decks 0.01-0.07 m), 2026-11-18; 84: the road tiles' retaining walls stand under the rail decks as under a road's deck (roads.retaining_walls: railways.tile_decks, DECK_D under their line) and a railway station's platform stands by the track's own bed, its kerb the deck's depth on a bridge (railstationmesh.reference, railways.bed_at): Vienna's A23 over Erzherzog-Karl-Strasse, trucks 19 -> 11 hits, the busway's cutting walls through the rail bridges, the platform slab 1.4 m over the primary under the viaduct, 2026-11-18; 83: (BNE_SHAPES) a road's lane sections meeting end to end are one road going on, not two decks one over the other (gradeshapes._road_of, _end_meets: Shanghai's Yan'an elevated road, a 35-piece system infeasible by a 12.7 m clearance round its own joint, left as it was, now solved), 2026-11-18; 82: which of two crossing ways leaves the ground is findground's one cost law (the way that costs less earth by its own grade, the deck's run first), for roads and rails, asked by the shapes, the railways' profile and the underpass pass; 81: a tunnel's portal where a bridge goes on from it is the structure's own height, the line between the ground at the tunnel's other end and the deck's far end, at least clearing the ground under the deck, never over the ground at the node (roads.mouth_over_deck), not the ground read outward under the deck: Galleria Casagranda's tunnels and bridge, dropped 15 m by the gorge's floor (a 31 % grade), now level at the lip (drivability 55.3 -> 30.9 and 51.1 -> 26.7), Brunau's far portal as before, 2026-11-18; 80: a ground stub between a junction and its bridge's end is the abutment (grading._abut_ends: the road's own chain behind the node, not the road beyond it), and a side road is landed (rank promotion) only where it meets the road's own height at its mouth (roadlaws.land: stands()): Riva's Via Gardesana primary bridge step 0.298 -> 0.016 m, 2026-11-18; 79: a side road lands on the one part of a held road its mouth is on, with that part's grade (roadlaws.land: part_at), and a point past a deck's end is not under it (grading._under_decks: the High Five's secondary pinned 160 % at a joint, 9 road networks the laws left as they are -> 4), 2026-11-18; 78: a track's one grade law, railways.GRADE 5 % (was 2 % for the decks' ramps, the approaches and the lifts, 2.5 % in gradeshapes, 2 % in railroadseam): the rail beds and the ground graded to them, 2026-11-18; 77: a road's cover over a low arch is asked over the tube's own footprint, not the soil beside it (roads.arch_parts side=0: Brunau's motorway beside the tube was lifted 5.8 m), 2026-11-18; 76: two roads side by side at other levels meet at one line, a retaining wall's (grading.level_walls: Plan.cut on both, the lower's face, the higher's fall; each keeps its own lanes: a link road on the ground beside an exit ramp in its cutting was dug 7.3 m); 75: a road's end at a tunnel's mouth is the road's own level, not the face the node stands on (roads.fill_mouth: plan_roads mouth, the pins' plans, a tunnel's portal where no road joins it: the road into the Gotthard tunnel filled 8.3 m, now 1.8 m; Brunau's far portal 5 m high), 2026-11-18; 74: a structure part's end on another structure part's line (a crossover or switch on a viaduct the map has in one part) is a node of the rail chain graph, the branch at the through track's height there (railways._switch_split: Zurich's Duttweilerbruecke viaduct, a 118 m crossover 6 m under it at both ends), 2026-11-18; 73: findground: a railway's bridge rises over a road or a track on the ground under it by its headroom (the road is no longer dug; not over a road's own mapped tunnel, which goes down), a viaduct's joints lie on the line between its ends, a short rail bridge on level ground stays a bridge; 72: a road under a bridge gets its signed height limit, else 4 m (roads.MIN_BRIDGE_HEADROOM_M, was 6 m for every road), a track under one 6 m (roads.RAIL_HEADROOM_M, the approach lifts over a track too: bridge_lifts gave them a road's); 71: which of two crossing structures is over the other is the map's kinds, then its levels, a track's as a road's (gradeshapes._over; a rail deck's level the map's, railways.bridge_levels, every track was level 1: Zurich's Duttweilerbruecke on level 2 rose over the railway viaduct on level 3 that crosses 7 m over it), 2026-11-17; 70 (also): the interchange shapes as one source (a deck's floor, stacked turns cleared all along, a long tunnel never an underpass, a tunnel's floor the shape's, a rail deck the railways' bed, a road over a low arch over its cover, road laws held only where a shape set a height), 2026-11-17; 70: a road running beside a covered tunnel's section in the open (a trench) keeps its own ground past the section's painted edge whatever the rank gap (grading BESIDE_TRENCH_KEEPS, Plan.tunnel_section, gradebins TUNNEL: a primary along a trunk's trench in Barcelona was eased 1-3.5 m down toward its floor, the trucks on it in the ground at the kerb), a tunnel network reads its cover on the plans' own ground, the bridges the elevation holds under mapped decks taken out (grading tunnel_ground: a low arch and its portal faces stood in the deck of the street bridge over that trench), and two structures at different levels meet end to end only on a map node of both (gradeshapes._end_meets: 13 false joints in one 14-deck system), 2026-11-17; 69: a road under a railway at grade over its own mapped short tunnel keeps its dip on its own street, on lidar too, with the measured 4.5 m clearance, and a dead end does not hold it at the ground (grading UNDER_MAPPED_RUN_ON: Popoli's SR17 dipped 2.5 m and its service road 0.2 m under the track, the trucks hit the decks), and a rail bed point the asking window split differently takes the node's nearest points of its line (railprofile FIND_NEAR_ON: track 2 graded to decks 7.5 m up, mounds and cut walls through the track), 2026-11-16; 68: a railway over a road the map has in a short tunnel (not a motorway's or trunk's) stays at its bed and the road dips under it (railways.TUNNEL_AT_GRADE_ON, grading's rail span over a mapped underpass: no level-crossing exemption, no lidar cap), and the track's decks and ground meet at every node with no step (railways.STEPLESS_ON): Popoli's railway over the SR17 stepped 4.5-5.2 m, 2026-11-16; 67: a road bridge over a road the map has in a short tunnel (an underpass) is never raised, the road under dips to clear it (grading UNDER_TUNNEL_FIXED_ON: the SR17 over Via Aldo Moro at Popoli), 2026-11-16; 66: a road with a height limit (max_height_m, a maxheight sign) under a road bridge gets that limit under the girders, not the 6 m guess: its dip (grading), the deck's profile and its abutments' lifts (roads.road_sign_at, BNE_ROAD_SIGNED_UNDER; after PR #922); a road under a deck is not raised to the road beside it (grading.share_corridors, CORRIDOR_UNDER_RAISE_M), 2026-11-13; 65: a rail bed coupled to the roads beside it keeps each vertex within its own roads' band after the run-out along the track (earthfast railseam: a move down to a bus lane the track lies in no longer carries 2 m onto a street it crosses 30 m on), and a lower road crossing a tunnel part the elevation shows open all along eases onto its carriageway whatever the class gap (gradebins OPEN_TUNNEL, Plan.open_tunnel): Kennedybruecke in Vienna stepped 2.65 m and 1.2 m (GitHub #1169), 2026-11-13; 64: a street closed to cars (a cycleway with its sidewalks mapped on it) is a road of the plans (roads.STYLE "cycleway": London's filtered Warren Street, the user's report 2026-11-12), FACTS_FORMAT 26; 63: a track running down a street inside its carriageway (railways.street_along, STREET_ALONG_M) cuts the 3D track there and is flush with the street, like a crossing road (Fells Point's Thames Street trolley tracks, the user's report 16), and roads.FACTS_FORMAT 25 (the widths of laned town streets between buildings), 2026-11-12; 61: deterministic maths (GitHub #1169: the kernels' and the server's sin / atan2 / hypot / exp / pow / dot / norm from the libm crate and exact formulations, dm.rs / dnp.py / dmath.py: Windows, Linux and every glibc / CPU plan the same roads), FACTS_FORMAT 23, 2026-11-12; 60: a short rail bridge over a road (10-12 m) dips the road under it (grading RAIL_MIN_CROSS_M), to the height limit the road signs (max_height_m, RAIL_SIGNED_ON) at most 2.5 m, and the rail bridges of a long segment are kept (railways MIN_PART_M, were dropped under 0.1 % of it) and on their place (pmtiles anchors, pmtiles.FORMAT 2; Robitnik's PR #1193), FACTS_FORMAT 22; 59: a motorway's or trunk road's built-up test 90 m out (roads.URBAN_HIGHWAY_BESIDE_M, wyo-backroads' PR #1117: its urban flag and widths); 58: plans independent of the order cells are planned in (a road width per copy of the road, roadwidth._memo_key; railway ground per centimetre at its own point; pin heights per candidate copy and context, _stronger_zs; the decks round a point past the cell being planned, _near_pack, each deck its home cell's copy, _decks_in), FACTS_FORMAT 20, 2026-11-12; 57 (56 not used): one source per tunnel network (the grading takes a tunnel's floor and sections from the tunnel networks' solve, their portals graded by the roads' plans alone), tunnels under flat ground buried by default (not in a trench the ground shows, not beside a slip road joining), only a street lower than the bare ground kept off a tube's cover, 2026-11-12; 55: tunnels as networks: a tunnel's joints at the floor of the whole tunnel (earthfast tunnel_chain_nodes, GitHub #1160 #1161 #490, Tromsø), the tube fitted under a road over a short section, opt-in burial under flat ground (BNE_TUNNEL_BURY), 2026-11-12; 54: FACTS_FORMAT 18 (town streets narrowed to the walls along them, roads._wall_capped: the graded corridors with them); 53: two carriageways overlapping in plan at other levels: the point is the road's it lies deeper in (earthfast gradebins, the S1's east lanes under Rautenweg's bank ramp, GitHub #1083), 2026-11-12; 52: lid junctions (GitHub #1083: Vienna's S1 under Rautenweg and Suedtiroler Platz, Porte Maillot) and slip roads at raised junctions (#960): a ground road that ends at a deck joint is no road under the deck (grading.JOINT_ROADS: the junction's own arms asked 8 m of clearance over themselves); an abutment's lift from the bridge whose end is nearest (NEAREST_END); an approach fill is a surface, the road's own climb taken off it and smoothed (APPROACH_FILL, approach.rs FILL_SMOOTH_M: no sag where a ramp meets a road climbing away, the A6 at Heilbronn #1176); a dipped road no longer holds its whole length beside other roads (DIP_HOLDS off: an M1 slip road stepped 1.4 m off the raised road it forks from); FACTS_FORMAT 17 (a junction over a tunnel in the open is an underpass, gradesep JOINED_ENDS); and each joint of a deck chain at one height (roads.DECK_WELD); 51: a raised junction is a height, not an offset (grading JR_FILL: an arm end above the junction rises only to its height, an arm filled to the ramp's surface, the ramp's remainder less what the stub climbs out of its abutment's cut; Wesley Chapel's SR 56 decks 13 m over I-75 for the real 7 m, GitHub #1043), and the dips under a deck see it climb from its ends and the junction raise carry its abutments (UNDER_CLIMB, JR_CARRY: I-75 dipped 1.6 m under them, now 0.4 m); 50: roads side by side agree in height (grading.share_corridors: a fork's branches, a slip road beside the road it joins, a road dipped under a deck and the ramp beside it; 0.4-0.8 m ramps across the lanes at Wesley Chapel #1043 and Findlay #1045; dirt roads without synthetic damage, smoothed as their class, and not eased flat onto a paved shoulder they leave; tunnel mouth plans without grade rank; a rail line from its longest copy); 49: FACTS_FORMAT 16 (lane sections of merged highways with one-sided auxiliary-lane tapers graded, PR #880; measured default widths, narrow winding rural roads); 48: both 47s merged; 47 (bumps): a rail bed's plan cut out of the carriageway of a road it crosses at grade (grading.rail_yield_pieces: a 0.3-0.7 m dip across the road at level crossings, Fells Point's streets with their tracks), and the deck-ground correction faded in from a deck end on the ground (grading.deck_ground_abut_taper: I-405's overpass ends read 5 m low off their fill); 47 (curves): the road centrelines rounded and curvature continuous by default (roadsmooth.py ON, G2 spirals, raceways included, interior connectors pinned: the user 2026-11-12, banked ovals ridden over their chords); 46: a side road trimmed at its mouth has its bank and widen cut with its line (they were left as long as the untrimmed line, and every later plan in the set read shifted bank values: 289 of 905 banked plans in 87 captured sets); 45: both of the 2026-11-11 night's 44s at once (the small and big PR batches each bumped to 44): one road planned in pieces meets itself at one height (grading.weld_continuations), a side road's mouth ends at the painted edge with a 20 m Hermite ramp (grading.trim_side_mouths), a rural minor road's flat verge is 1 m, and unclassified side roads get the gentle rank side ease (RANK_SIDE_MAX_DIFF 6) (PR #1107); and railway beds from one lattice of node profiles (railprofile.py: the same bed in every tile and grading cell), long smoothing of ground beds and rounded bends, switches brought to the lines they join, a road crossing a track at grade flush with it, a short rail bridge over a road on level ground a level crossing, a road under a rail bridge on lidar lowered at most 1 m (BNE_RAIL_UNDER_LIDAR_DROP) (PR #1106); 43: the plans' elevation has the bridges it holds under mapped decks taken out (grading.DECK_GROUND_*: the Pont de Normandie's 60-150 m ridge under its deck, GitHub #1098); 42: an overpass's abutment lift reads the road under beside the deck, as that road's own plan reads it (grading.ground_under_deck, LIFT_UNDER_BESIDE: an elevation holding the deck over a motorway cut asked 6.7-8.5 m at Albox, GitHub #1086, PR #1090); 41: a short road tunnel grade separation made ground still holds the railway over it at underpass clearance (railways.road_underpasses reads the map's tunnel ranges too: Nashville, PR #1094); 40: no junction raise at a freeway's own deck, nor for a lift only an elevation model holding the deck over the road under asks (grading JR_OWN_CLASS / JR_TRUSTED: Andalusia's roundabouts and slip roads stood 5-8 m over the ground, GitHub #1077); 39: road grading ranks: a built (paved / cobble) road keeps its own ground where a dirt road runs beside it, the dirt road adapting; a side road eases onto the higher road's ground (RANK_SIDE_FADE_M, RANK_HEIGHT_FADE_M) and the blend starts at the painted asphalt edge; a road with no equal-ranked road at a point holds its own carriageway, and a junction pad takes only the highest-ranked branch (GitHub #771, PR #1050); 38: a road under a measured deck needs only real headroom under it, the deck as measured over it (grading UNDER_MEASURED_ON: I-75 dipped 1.5 m under an overpass at Findlay); 37: the ramp envelope only where the geometry breaks (a step of 0.3 m or more where roads meet, a raised road steeper than 12 % and than before), else nothing changes; 36: the roads round a raised junction and a freeway overpass's approaches on ramps no steeper than 6 % (grading.ramp_envelope: steps of 45-58 % at Findlay's diverging diamond), freeway links rise with their junction; 35: an approach's junction rises with it (grading JUNCTION_RAISE_ON: the junction's roads no longer cap its ramp; GitHub #1043, #1045); 34: a ground track takes a distant deck's rise over its own bed, not its height (railways.profile: a mountain line's deck carried down at 2 % stood Andermatt's station 14 m up, GitHub #1051); 33: a small roundabout's ring wider by its fitted radius (roads.ring_width, PR #1048); 32: a measured deck on the ground where clearance needs a lift is stale (grading OBS_STALE_LIFT_M, roads OBS_STALE_M: GitHub #1045), and 31's tunnel end rule taken back (it pushed portals out of approach cuts at Caldecott, Tom Lantos, the Gotthard); 31: a tunnel's short open end run over a drop is tube (roads.portal_cover: Fort Pitt's east portal onto its bridge); 30: FACTS_FORMAT 13 (skew crossings' grade-separation bridges long enough for the road under them, GitHub #1020); 29: FACTS_FORMAT 12 (a long road's copies far from its home agree on its bridges over underpasses, GitHub #1020); 28: a rail bed beside a road that crosses under it (a bridge, SEAM_CROSS_M of height at a || upstream dev's numbering: 74: FACTS_FORMAT 31 (small ML outlines kept behind OSM houses, osmml.py), 2026-11-19; 73: FACTS_FORMAT 30 (street walls without the machine-learned outlines OSM makes stale, osmml.py), 2026-11-18; 72: a road holds its carriageway whole only where no approach of its rank leading onto a bridge lies (earthfast gradebins Pt.arank: the Stonehouse Bridge's deck end in Plymouth stepped 1.6 m into the gyratory it runs into since PR #1107 made the gyratory's pieces one road in the blend, GitHub #1374), 2026-11-17; 71: the ramp envelope's second pass (after the dips under decks and the snaps) takes its floor no higher than the plans then (grading._floor_now): a slip road dipped with its trunk under a deck was stood back up to its undipped height, 6.9 m over the trunk at its gore (Sao Paulo's 23 de Maio, GitHub #1329), 2026-11-17; 70: a deck's lift run out along a ground track never stands it over the deck's own height run out at GRADE (railways.profile: a rail bridge's mapped end down a stream's bank lifted the line 8-11 m over the floodplain for 500 m, Findlay OH, GitHub #1384), 2026-11-17; 69: FACTS_FORMAT 29 (a mapped width wider than the road's lanes can be is a right-of-way, taken out: roads.width_repair, MA Route 2 30.5 m on a two-lane trunk, GitHub #901), 2026-11-17; 68: FACTS_FORMAT 28 (level ranges from the home copy laid on each copy's own extent, roads.home_ranges; PR #1399), 2026-11-16; 67: a single span's ends as their approaches are laid (grading._grade_match reads a bank-side end on its fill, fill_abutment: a stream bridge by Alsfeld was tilted 2.6 m across its 16 m deck by an end mapped down the bank), 2026-11-16; 66: a road with a height limit (max_height_m, a maxheight sign) under a road bridge gets that limit under the girders, not the 6 m guess: its dip (grading), the deck's profile and its abutments' lifts (roads.road_sign_at, BNE_ROAD_SIGNED_UNDER; after PR #922); a road under a deck is not raised to the road beside it (grading.share_corridors, CORRIDOR_UNDER_RAISE_M), 2026-11-13; 65: a rail bed coupled to the roads beside it keeps each vertex within its own roads' band after the run-out along the track (earthfast railseam: a move down to a bus lane the track lies in no longer carries 2 m onto a street it crosses 30 m on), and a lower road crossing a tunnel part the elevation shows open all along eases onto its carriageway whatever the class gap (gradebins OPEN_TUNNEL, Plan.open_tunnel): Kennedybruecke in Vienna stepped 2.65 m and 1.2 m (GitHub #1169), 2026-11-13; 64: a street closed to cars (a cycleway with its sidewalks mapped on it) is a road of the plans (roads.STYLE "cycleway": London's filtered Warren Street, the user's report 2026-11-12), FACTS_FORMAT 26; 63: a track running down a street inside its carriageway (railways.street_along, STREET_ALONG_M) cuts the 3D track there and is flush with the street, like a crossing road (Fells Point's Thames Street trolley tracks, the user's report 16), and roads.FACTS_FORMAT 25 (the widths of laned town streets between buildings), 2026-11-12; 61: deterministic maths (GitHub #1169: the kernels' and the server's sin / atan2 / hypot / exp / pow / dot / norm from the libm crate and exact formulations, dm.rs / dnp.py / dmath.py: Windows, Linux and every glibc / CPU plan the same roads), FACTS_FORMAT 23, 2026-11-12; 60: a short rail bridge over a road (10-12 m) dips the road under it (grading RAIL_MIN_CROSS_M), to the height limit the road signs (max_height_m, RAIL_SIGNED_ON) at most 2.5 m, and the rail bridges of a long segment are kept (railways MIN_PART_M, were dropped under 0.1 % of it) and on their place (pmtiles anchors, pmtiles.FORMAT 2; Robitnik's PR #1193), FACTS_FORMAT 22; 59: a motorway's or trunk road's built-up test 90 m out (roads.URBAN_HIGHWAY_BESIDE_M, wyo-backroads' PR #1117: its urban flag and widths); 58: plans independent of the order cells are planned in (a road width per copy of the road, roadwidth._memo_key; railway ground per centimetre at its own point; pin heights per candidate copy and context, _stronger_zs; the decks round a point past the cell being planned, _near_pack, each deck its home cell's copy, _decks_in), FACTS_FORMAT 20, 2026-11-12; 57 (56 not used): one source per tunnel network (the grading takes a tunnel's floor and sections from the tunnel networks' solve, their portals graded by the roads' plans alone), tunnels under flat ground buried by default (not in a trench the ground shows, not beside a slip road joining), only a street lower than the bare ground kept off a tube's cover, 2026-11-12; 55: tunnels as networks: a tunnel's joints at the floor of the whole tunnel (earthfast tunnel_chain_nodes, GitHub #1160 #1161 #490, Tromsø), the tube fitted under a road over a short section, opt-in burial under flat ground (BNE_TUNNEL_BURY), 2026-11-12; 54: FACTS_FORMAT 18 (town streets narrowed to the walls along them, roads._wall_capped: the graded corridors with them); 53: two carriageways overlapping in plan at other levels: the point is the road's it lies deeper in (earthfast gradebins, the S1's east lanes under Rautenweg's bank ramp, GitHub #1083), 2026-11-12; 52: lid junctions (GitHub #1083: Vienna's S1 under Rautenweg and Suedtiroler Platz, Porte Maillot) and slip roads at raised junctions (#960): a ground road that ends at a deck joint is no road under the deck (grading.JOINT_ROADS: the junction's own arms asked 8 m of clearance over themselves); an abutment's lift from the bridge whose end is nearest (NEAREST_END); an approach fill is a surface, the road's own climb taken off it and smoothed (APPROACH_FILL, approach.rs FILL_SMOOTH_M: no sag where a ramp meets a road climbing away, the A6 at Heilbronn #1176); a dipped road no longer holds its whole length beside other roads (DIP_HOLDS off: an M1 slip road stepped 1.4 m off the raised road it forks from); FACTS_FORMAT 17 (a junction over a tunnel in the open is an underpass, gradesep JOINED_ENDS); and each joint of a deck chain at one height (roads.DECK_WELD); 51: a raised junction is a height, not an offset (grading JR_FILL: an arm end above the junction rises only to its height, an arm filled to the ramp's surface, the ramp's remainder less what the stub climbs out of its abutment's cut; Wesley Chapel's SR 56 decks 13 m over I-75 for the real 7 m, GitHub #1043), and the dips under a deck see it climb from its ends and the junction raise carry its abutments (UNDER_CLIMB, JR_CARRY: I-75 dipped 1.6 m under them, now 0.4 m); 50: roads side by side agree in height (grading.share_corridors: a fork's branches, a slip road beside the road it joins, a road dipped under a deck and the ramp beside it; 0.4-0.8 m ramps across the lanes at Wesley Chapel #1043 and Findlay #1045; dirt roads without synthetic damage, smoothed as their class, and not eased flat onto a paved shoulder they leave; tunnel mouth plans without grade rank; a rail line from its longest copy); 49: FACTS_FORMAT 16 (lane sections of merged highways with one-sided auxiliary-lane tapers graded, PR #880; measured default widths, narrow winding rural roads); 48: both 47s merged; 47 (bumps): a rail bed's plan cut out of the carriageway of a road it crosses at grade (grading.rail_yield_pieces: a 0.3-0.7 m dip across the road at level crossings, Fells Point's streets with their tracks), and the deck-ground correction faded in from a deck end on the ground (grading.deck_ground_abut_taper: I-405's overpass ends read 5 m low off their fill); 47 (curves): the road centrelines rounded and curvature continuous by default (roadsmooth.py ON, G2 spirals, raceways included, interior connectors pinned: the user 2026-11-12, banked ovals ridden over their chords); 46: a side road trimmed at its mouth has its bank and widen cut with its line (they were left as long as the untrimmed line, and every later plan in the set read shifted bank values: 289 of 905 banked plans in 87 captured sets); 45: both of the 2026-11-11 night's 44s at once (the small and big PR batches each bumped to 44): one road planned in pieces meets itself at one height (grading.weld_continuations), a side road's mouth ends at the painted edge with a 20 m Hermite ramp (grading.trim_side_mouths), a rural minor road's flat verge is 1 m, and unclassified side roads get the gentle rank side ease (RANK_SIDE_MAX_DIFF 6) (PR #1107); and railway beds from one lattice of node profiles (railprofile.py: the same bed in every tile and grading cell), long smoothing of ground beds and rounded bends, switches brought to the lines they join, a road crossing a track at grade flush with it, a short rail bridge over a road on level ground a level crossing, a road under a rail bridge on lidar lowered at most 1 m (BNE_RAIL_UNDER_LIDAR_DROP) (PR #1106); 43: the plans' elevation has the bridges it holds under mapped decks taken out (grading.DECK_GROUND_*: the Pont de Normandie's 60-150 m ridge under its deck, GitHub #1098); 42: an overpass's abutment lift reads the road under beside the deck, as that road's own plan reads it (grading.ground_under_deck, LIFT_UNDER_BESIDE: an elevation holding the deck over a motorway cut asked 6.7-8.5 m at Albox, GitHub #1086, PR #1090); 41: a short road tunnel grade separation made ground still holds the railway over it at underpass clearance (railways.road_underpasses reads the map's tunnel ranges too: Nashville, PR #1094); 40: no junction raise at a freeway's own deck, nor for a lift only an elevation model holding the deck over the road under asks (grading JR_OWN_CLASS / JR_TRUSTED: Andalusia's roundabouts and slip roads stood 5-8 m over the ground, GitHub #1077); 39: road grading ranks: a built (paved / cobble) road keeps its own ground where a dirt road runs beside it, the dirt road adapting; a side road eases onto the higher road's ground (RANK_SIDE_FADE_M, RANK_HEIGHT_FADE_M) and the blend starts at the painted asphalt edge; a road with no equal-ranked road at a point holds its own carriageway, and a junction pad takes only the highest-ranked branch (GitHub #771, PR #1050); 38: a road under a measured deck needs only real headroom under it, the deck as measured over it (grading UNDER_MEASURED_ON: I-75 dipped 1.5 m under an overpass at Findlay); 37: the ramp envelope only where the geometry breaks (a step of 0.3 m or more where roads meet, a raised road steeper than 12 % and than before), else nothing changes; 36: the roads round a raised junction and a freeway overpass's approaches on ramps no steeper than 6 % (grading.ramp_envelope: steps of 45-58 % at Findlay's diverging diamond), freeway links rise with their junction; 35: an approach's junction rises with it (grading JUNCTION_RAISE_ON: the junction's roads no longer cap its ramp; GitHub #1043, #1045); 34: a ground track takes a distant deck's rise over its own bed, not its height (railways.profile: a mountain line's deck carried down at 2 % stood Andermatt's station 14 m up, GitHub #1051); 33: a small roundabout's ring wider by its fitted radius (roads.ring_width, PR #1048); 32: a measured deck on the ground where clearance needs a lift is stale (grading OBS_STALE_LIFT_M, roads OBS_STALE_M: GitHub #1045), and 31's tunnel end rule taken back (it pushed portals out of approach cuts at Caldecott, Tom Lantos, the Gotthard); 31: a tunnel's short open end run over a drop is tube (roads.portal_cover: Fort Pitt's east portal onto its bridge); 30: FACTS_FORMAT 13 (skew crossings' grade-separation bridges long enough for the road under them, GitHub #1020); 29: FACTS_FORMAT 12 (a long road's copies far from its home agree on its bridges over underpasses, GitHub #1020); 28: a rail bed beside a road that crosses under it (a bridge, SEAM_CROSS_M of height at a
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
    # (so do the shapes, off by default too, and with them the road laws and the flanks, each on unless switched off:
    # a place planned with BNE_SHAPES=1 was read back without it, and the other way round, the decks of one solver on
    # the approaches of the other). The shapes' own version: sh2, the decks keep their natural line and rise as a whole
    # by what they lack (gradeshapes), their floor only past their abutments (sh1: a bump over each crossing, ends
    # falling away at their grade)
    shapes = ""
    if grading.SHAPES_ON:
        shapes = ".sh2" + ("" if grading.ROAD_LAWS_ON else "l0") + ("" if grading.FLANKS_ON else "f0")
    import roadshape
    profile = ".s4v3" if roadshape.SURFACE_PROFILE else ""
    # (BNE_ROADSYS=heights, the road rewrite's M2: the plans' second stage from its terrain targets, the decks from its
    # profiles: keyed by the switch too, its own suffix as the other plan-changing modes have)
    import roadsys
    rs = f".rsh{revisit.SWITCH_VERSIONS['BNE_ROADSYS']}" if roadsys.HEIGHTS else ""
    if roadsys.TUNNELS:         # (T1: the tunnels' floors and mouths from the road system's record, tunnelrec.py)
        rs += f".rst{revisit.SWITCH_VERSIONS['BNE_ROADSYS_TUNNELS']}"
    return f"{PLANS_FORMAT}.{roads.FACTS_FORMAT}" + profile + (".gg1" if grading.GUARD_ON else "") + ds \
        + (".bv3" if grading.BATTER_ON else "") + shapes + rs


FRAMES = "r10"          # the plans' frames: their planning regions' (geotiles.PLAN_Z), not an anchor's


def for_grader(cache_dir, grader, widths, wet):
    """The PlanCache of a grading.Grader (any anchor's: the plans are its store's, in the planning regions' frames;
    settings that change plans in the signature), or None outside a server run. Complete plans are kept in the revisit
    cache too (persist): a place's next visit (a game started where it was left, or anchored anywhere near) reads them
    instead of planning again."""
    md = getattr(grader, "md", None)
    # (u1: planned at the land cover's widths, the store's urban, #413: a run without it paints other widths)
    signature = f"w{int(widths is not None)}s{int(wet is not None)}" + \
        ("u1" if getattr(getattr(grader, "store", None), "urban", None) is not None else "")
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


# The marks of plans or a road stage made short of something that says no more of it (a run file's ".short" marker
# without them, plancache.store refusing complete plans): a fault other than a stand-in (revisit.marks_of's order:
# short, lidar, stand-in).
SHORT = (True, False, False)


def _as_marks(short):
    """revisit.marks_of's marks from short: None or False (made complete), True (short: SHORT), or the marks."""
    if not short:
        return None
    if short is True:
        return SHORT
    return tuple(bool(v) for v in short)


def _marks(data):
    """The marks a ".short" marker holds (store), SHORT for one that says no more (empty, damaged)."""
    try:
        got = json.loads(data) if data else None
    except ValueError:
        got = None
    if isinstance(got, list) and len(got) == 3 and any(got):
        return tuple(bool(v) for v in got)
    return SHORT


class PlanCache:
    def __init__(self, root, signature, versions=None):
        """root: the run's folder; versions: the map data's versions the run's plans are of (None: a folder of the
        signature alone), a digest of them in the folder's name (versions_tag)."""
        self.dir = os.path.join(root, FRAMES, signature if versions is None else
                                f"{signature}.v{versions_tag(versions)}")
        self.signature = signature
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
        """(plans, keeps, covers, opens, corrected decks or None, the solve's decks or None, road stage or None) of cell
        key from the cache, or None. The road stage: its roads' plans as the road stage made them, kept where the
        cell's plans replaced some (grading._Planner._make_cell)."""
        from roads import spec_from_json
        try:
            src = self._path(key)
            final = False
            if not os.path.exists(src):
                src = self._kept(key)
                if src is None:
                    src = self._baked(key)
                if src is None:
                    return None
            elif os.path.exists(src + ".short"):
                # (made short in this run, and complete since in the revisit cache (latework.py: planned again once
                # its lidar was in, in a process of the late pool): that copy, read as complete, is_short)
                got = self._kept(key)
                if got is not None:
                    src, final = got, True
                elif self.fresh:
                    return None
            self._note_final(key, final)
            with np.load(src, allow_pickle=False) as f:
                meta = json.loads(bytes(f["meta"]).decode("utf-8"))
                lists = {g: _split(f, g) for g in ("k", "v", "o")}
                plans = _plans_from(meta["plans"], f)
                # (the road stage, where the plans replaced some of its plans: a tunnel's portals are graded by it)
                stage = _plans_from(meta["stage"], f, "s") if "stage" in meta else None
                # (grading.DECK_GROUND_*: the decks over a bridge the elevation holds, their lines and stations)
                lists["g"] = _split(f, "g") if "g_n" in f.files else None
                lists["r"] = _split(f, "r") if "r_n" in f.files else None
                lists["u"] = _split(f, "u") if "u_n" in f.files else None
        except (OSError, ValueError, KeyError, TypeError, EOFError, StopIteration, zipfile.BadZipFile):
            return None         # (damaged: planned again)
        keeps = list(zip(lists["k"], meta["keeps"]))
        covers = [(xy, w, t) for xy, w, t in zip(lists["v"], meta["covers"],
                                                   meta.get("cover_fids") or [None] * len(meta["covers"]))]
        try:
            opens = [(xy, spec_from_json(sp)) for xy, sp in zip(lists["o"], meta["opens"])]
        except (TypeError, ValueError, KeyError):
            return None
        decks = None
        if lists["g"] is not None and lists["r"] is not None and "decks" in meta:
            from grading import deck_key
            decks = [(deck_key(line, half), line, float(half), rows)
                     for line, rows, half in zip(lists["g"], lists["r"], meta["decks"])]
        unders = None       # (grading._deck_unders; plans kept without them: made by their reader)
        if lists["u"] is not None and "unders" in meta:
            unders = [(line, float(half)) for line, half in zip(lists["u"], meta["unders"])]
        with self._lock:
            self.stats["read"] += 1
        return plans, keeps, covers, opens, decks, unders, stage

    def known_complete(self, key):
        """Were cell key's plans as load() reads them made complete? This run's file only with its ".complete" marker
        (store: written after the file, and only for complete plans); the revisit cache's and the baked packs' copies
        always (only complete plans are kept there). Unsure: False (grading._PLANS_COMPLETE, the disk block cache)."""
        p = self._path(key)
        if self._final(key):
            return True
        if os.path.exists(p):
            return os.path.exists(p + ".complete")
        return True

    def _note_final(self, key, final):
        """load read cell key's run file (final False) or the revisit cache's complete copy in place of the run's short
        one (True): what is_short / known_complete answer for it in this thread (the one that read it: another
        thread's read of the short file before the copy came stays short)."""
        tl = self.__dict__.get("_tl")
        if tl is None:
            with self._lock:
                tl = self.__dict__.setdefault("_tl", threading.local())
        got = getattr(tl, "finals", None)
        if got is None:
            got = tl.finals = set()
        k = (int(key[0]), int(key[1]), int(key[2]))
        if final:
            got.add(k)
        else:
            got.discard(k)

    def _final(self, key):
        tl = self.__dict__.get("_tl")
        got = getattr(tl, "finals", None) if tl is not None else None
        return bool(got) and (int(key[0]), int(key[1]), int(key[2])) in got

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
        if any(k in p.items and bakepack._matches(p, self._bake_expect()) for p in bakepack.packs(self.persist[0])):
            return True
        import decisions        # (a shared archive's block already downloaded: nothing fetched or unpacked here)
        return decisions.enabled() and decisions.has_plans(self.persist[0], self.signature, key, self.persist[1][2])

    def _bake_expect(self):
        import bakepack
        import roads            # (plans are made from the road facts: a pack of other facts is other plans)
        return {"bake_format": bakepack.BAKE_FORMAT, "plans_format": PLANS_FORMAT, "facts_format": roads.FACTS_FORMAT,
                "frames": FRAMES,
                "signature": self.signature, "switches": bakepack.switches(),
                "versions": json.loads(json.dumps(self.persist[1][2], sort_keys=True))}

    def _baked(self, key):
        """A baked pack's plans of cell key (bakepack.py: made offline for this map data and signature), or None."""
        import roadsurf
        import roadz
        if self.persist is None or roadz.hk_cell(key) or roadsurf.cell_tags(key) or roadz.tlm_tags(key):
            return None             # (packs are made without Hong Kong's data, the photo's road surfaces and the Swiss
                                    # measured heights)
        import io
        import bakepack
        got = bakepack.find(self.persist[0], bakepack.plans_key(self.signature, key), self._bake_expect())
        if got is None:
            got = self._decided(key)
            if got is None:
                return None
        with self._lock:
            self.stats["baked"] = self.stats.get("baked", 0) + 1
        return io.BytesIO(got)

    def _decided(self, key):
        """The shared decision archives' plans of cell key for this version (decisions.py: built by the project's
        builder, signed, checked when downloaded), kept in the revisit cache under this server's own key; or None."""
        import decisions
        if not decisions.enabled():
            return None
        got = decisions.plans(self.persist[0], self.signature, key, self.persist[1][2])
        if got is not None:
            import revisit
            revisit.store(self.persist[0], "plans", self._revisit_key(key), {"plans.npz": got},
                          where=self._where(key), code=revisit.format_marker("plans", plans_format()))
            with self._lock:
                self.stats["decided"] = self.stats.get("decided", 0) + 1
        return got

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

    def store(self, key, plans, keeps, covers, opens, decks=None, unders=None, persist=False, stage=None, marks=None):
        """Write cell key's plans for the run's other processes; persist: also into the revisit cache (complete plans:
        nothing they read failed or was missing, Grader._plan_cell); else marks (revisit.marks_of's: short, lidar,
        stand-in) are what the run's other processes read them as (is_short). unders: the decks the 3D solve laid
        (grading._deck_unders, #195). stage: the cell's road stage's plans where its plans replaced some of them
        (grading._Planner._make_cell), kept beside them in the same file (its groups s*): never one without the
        other."""
        from roads import _spec_json

        meta = {"plans": _plans_meta(plans),
                "keeps": [float(hw) for _xy, hw in keeps], "covers": [float(c[1]) for c in covers],
                "cover_fids": [c[2] if len(c) > 2 else None for c in covers],
                "opens": [_spec_json(sp) for _xy, sp in opens],
                "decks": [float(half) for _k, _line, half, _rows in (decks or ())]}
        if unders is not None:      # (grading._deck_unders: the decks the 3D solve laid, the ground under them, #195)
            meta["unders"] = [float(half) for _line, half in unders]
        if stage is not None:
            meta["stage"] = _plans_meta(stage)
        arrays = {"meta": np.frombuffer(json.dumps(meta).encode("utf-8"), np.uint8)}
        try:
            _pack_plans(arrays, plans)
            if stage is not None:
                _pack_plans(arrays, stage, "s")
            _pack(arrays, "k", [xy for xy, _hw in keeps])
            _pack(arrays, "v", [c[0] for c in covers])
            _pack(arrays, "o", [xy for xy, _sp in opens])
            _pack(arrays, "g", [np.asarray(line, np.float64) for _k, line, _h, _r in (decks or ())])
            _pack(arrays, "r", [np.asarray(rows, np.float64) for _k, _l, _h, rows in (decks or ())])
            if unders is not None:
                _pack(arrays, "u", [np.asarray(line, np.float64) for line, _h in unders])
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
            # (made short of something, this run's other processes read it so: is_short; before the plans)
            if persist:
                try:
                    os.remove(p + ".short")
                except FileNotFoundError:
                    pass
            else:
                with open(p + ".short", "wb") as fh:
                    fh.write(json.dumps(list(_as_marks(marks) or SHORT)).encode("ascii"))
            os.replace(tmp, p)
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
                if shared:
                    import mpshare      # (a BeamMP session shares them: the hub sends them to the server)
                    mpshare.note_built(self.persist[0], self.signature, key)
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
        """Were cell key's plans in this run's folder made short of something (store's persist false)? Their marks
        (revisit.marks_of's: short, lidar, stand-in; revisit.replay says them to the reader: its builds are not kept
        either, grading.Grader._plan_cell), else False. The revisit cache's and baked packs' never are: nor the run's
        short plans once load read their complete copy instead (latework.py)."""
        if self._final(key):
            return False
        try:
            with open(self._path(key) + ".short", "rb") as fh:
                data = fh.read()
        except FileNotFoundError:
            return False
        except OSError:
            return SHORT
        return _marks(data)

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
                               live_s=LIVE_WAIT_S, live_note=f"cell {key}'s plans")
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
        return os.path.exists(self._path(key) + ".lock")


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
        """Cell key's road stage for the run's other processes (short: its marks, revisit.marks_of's, None or False when
        it was made complete: read so; decks: the identity of the corrected decks it was made under,
        grading.deck_patches_id). False when it could not be
        written, or the claim is no longer this process's (they make it themselves)."""
        ef = _stage_ef()
        if ef is None:
            return False
        with self._lock:
            token = self._stage_tokens.get(tuple(int(v) for v in key), 0)
        if not token:
            return False
        meta = {"plans": [{"fid": fid, "half": p.half, "abut": list(p.abut), "road_half": p.road_half,
                           "rid": int(p.rid), "rank": int(getattr(p, "rank", -1)),
                           "max_wall": float(p.max_wall), "cut": p.cut is not None,
                           "bank": getattr(p, "bank", None) is not None, "steep": bool(getattr(p, "steep", False)),
                           **({"surface_width": True} if getattr(p, "surface_width", False) else {}),
                           "widen": getattr(p, "widen", None) is not None}
                          for fid, p in plans],
                "keeps": [float(hw) for _xy, hw in keeps], "short": bool(short),
                "marks": list(_as_marks(short) or ()) or None, "decks": decks}
        arrays = {}
        try:
            _pack(arrays, "p", [p.xy for _f, p in plans])
            _pack(arrays, "z", [p.z for _f, p in plans])
            _pack(arrays, "c", [p.cut for _f, p in plans if p.cut is not None])
            _pack(arrays, "b", [p.bank for _f, p in plans if getattr(p, "bank", None) is not None])
            _pack(arrays, "w", [p.widen for _f, p in plans if getattr(p, "widen", None) is not None])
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
        """(plans, keeps, its marks (stage_store's short) or False, the identity of the corrected decks it was made
        under) of cell key's road stage as a process of this run made it, or None."""
        from grading import Plan, set_widen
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
            lists = {g: (_split(f, g) if g + "_n" in f else []) for g in ("p", "z", "c", "b", "w", "k")}
            plans, cuts, banks, widens = [], iter(lists["c"]), iter(lists["b"]), iter(lists["w"])
            for m, xy, z in zip(meta["plans"], lists["p"], lists["z"]):
                pl = Plan(xy, z, m["half"], tuple(m["abut"]), next(cuts) if m["cut"] else None, m["road_half"])
                pl.rid, pl.max_wall = m["rid"], m["max_wall"]
                pl.rank = int(m.get("rank", -1))
                pl.steep = bool(m.get("steep", False))
                pl.surface_width = bool(m.get("surface_width", False))
                pl.bank = next(banks) if m.get("bank") else None
                if m.get("widen"):
                    set_widen(pl, next(widens))
                plans.append((m["fid"], pl))
            if len(plans) != len(meta["plans"]) or len(lists["k"]) != len(meta["keeps"]):
                return None
            keeps = list(zip(lists["k"], meta["keeps"]))
        except (OSError, ValueError, KeyError, TypeError, StopIteration):   # (damaged: made here)
            return None
        with self._lock:
            self.stats["stage_read"] = self.stats.get("stage_read", 0) + 1
        marks = meta.get("marks")
        return plans, keeps, (tuple(bool(v) for v in marks) if marks else bool(meta.get("short"))), meta.get("decks")


    # ---- the 3D solve's blocks (grade3d.region.block): solved once a run, read by every process ----
    # A block is a pure function of its planning frame's grid square, the map data and the elevation: every process
    # that plans a cell, builds a road tile's meshes or reads a road's ranges (its solved decks) needs the same blocks,
    # and each solved them itself: Popoli's blocks 20 times each, a road tile 12 min in one block's solve and no road
    # in the game (2026-11-27).

    def _block_path(self, tag, bx, by):
        return os.path.join(self.dir, "g3d", tag, f"{int(bx)}_{int(by)}.npz")

    def _block_none_path(self, tag, bx, by):
        return self._block_path(tag, bx, by)[:-4] + ".none.json"

    def block_load(self, tag, bx, by):
        """The grade3d.region.Block (bx, by) of planning frame tag; the grade3d.solve.NotSolved it has (block_none);
        or None."""
        from grade3d.region import Block
        p = self._block_path(tag, bx, by)
        if not os.path.exists(p):
            q = self._block_none_path(tag, bx, by)
            if not os.path.exists(q):
                return None
            try:
                with open(q, encoding="utf-8") as fh:
                    msg = json.load(fh)["message"]
            except (OSError, ValueError, KeyError, TypeError) as e:
                log.warning("3D block (%s, %s) of %s: its shared file %s is damaged (%s: %s): solved again", bx, by,
                            tag, q, type(e).__name__, e)
                return None
            from grade3d.solve import NotSolved
            return NotSolved(msg)
        try:
            with np.load(p, allow_pickle=False) as f:
                meta = json.loads(bytes(f["meta"]).decode("utf-8"))
                cols = [_split(f, g) for g in ("a", "b", "za", "zb")]
                core = (np.asarray(f["core"][0], np.float64), np.asarray(f["core"][1], np.float64))
        except (OSError, ValueError, KeyError, TypeError, EOFError, zipfile.BadZipFile) as e:
            log.warning("3D block (%s, %s) of %s: its shared file %s is damaged (%s: %s): solved again", bx, by, tag,
                        p, type(e).__name__, e)
            return None
        prof = {(k[0], k[1]): tuple(c[j] for c in cols) for j, k in enumerate(meta["prof"])}
        dk = [(d[0], np.array(d[1:3], np.float64), np.array(d[3:5], np.float64)) for d in meta["decks"]]
        return Block(core, prof, float(meta["seconds"]), meta["diagnostics"], dk)

    def block_store(self, tag, bx, by, blk):
        keys = sorted(blk.prof, key=str)
        meta = {"prof": [list(k) for k in keys], "seconds": float(blk.seconds), "diagnostics": dict(blk.diagnostics),
                "decks": [[f] + [float(v) for v in a] + [float(v) for v in b] for f, a, b in blk.decks]}
        arrays = {"meta": np.frombuffer(json.dumps(meta).encode("utf-8"), np.uint8),
                  "core": np.stack([np.asarray(blk.core[0], np.float64), np.asarray(blk.core[1], np.float64)])}
        try:
            for j, g in enumerate(("a", "b", "za", "zb")):
                _pack(arrays, g, [np.asarray(blk.prof[k][j], np.float64) for k in keys])
            p = self._block_path(tag, bx, by)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as fh:
                np.savez(fh, **arrays)
            os.replace(tmp, p)
        except (OSError, ValueError, TypeError) as e:
            log.warning("3D block (%s, %s) of %s: not written (%s: %s)", bx, by, tag, type(e).__name__, e)
            return False
        return True

    def block_none(self, tag, bx, by, e):
        """Keeps block (bx, by)'s grade3d.solve.NotSolved e: its answer, that it has none, read as a solved block is
        (block_load) and never solved again in the run. Pregerson's block, 6-10 min a solve, was solved again by each
        cell asking for it: 6 times in one eval's junction, 1.5 h of its 3 h (#135)."""
        try:
            p = self._block_none_path(tag, bx, by)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"message": str(e)}, fh)
            os.replace(tmp, p)
        except (OSError, ValueError, TypeError) as ex:
            log.warning("3D block (%s, %s) of %s: its having no answer not written (%s: %s)", bx, by, tag,
                        type(ex).__name__, ex)
            return False
        return True

    def block_claim(self, tag, bx, by):
        """As claim, for a 3D block, which has one owner: the first process to claim it solves it, every other waits
        for its answer as long as the owner lives (xproc.once: never a budget, whatever the owner's urgency, as an
        interchange's solution). A dead owner's lock is taken over (break_dead), a hung one's when it goes stale
        (STALE_S). The owner waits for nothing a block's waiter holds (a block's solve reads map cells and elevation),
        so no circle of waits closes. A waiter that gave up after WAIT_S, or would not wait for a less urgent holder,
        solved the block again beside it: 14 of 233 solves at Compiègne, 17 % of the solving (#206, #210)."""
        return xproc.once(self._block_path(tag, bx, by) + ".lock", lambda: self.block_load(tag, bx, by), math.inf,
                          patient=True, live_note=f"3D block ({bx}, {by}) of {tag}")

    def block_release(self, tag, bx, by):
        xproc.release(self._block_path(tag, bx, by) + ".lock")

    # ---- interchanges (grading._Planner._interchange): solved once a run by the process that takes the interchange's
    # lock, read by every other process, which waits for it ----
    # Two kinds of file, by the interchange key (gradeshapes.interchange_key): "sol", the solution (the heights the
    # interchange's roads take, as lat / lon / z: no planner's frame in them) and "ext", an index from a member's
    # canonical id to the key of the interchange it is part of (what a region that found only a piece of the interchange
    # reads to know the whole one). A lock is taken for a solution and for the growth of an extent; a waiter waits for
    # the holder as long as it lives (xproc.once: never a budget), and takes the lock over when the holder is gone.

    def _shape_path(self, kind, name):
        return os.path.join(self.dir, "shapes", kind, name[:2], name + (".npz" if kind == "sol" else ".ik"))

    @staticmethod
    def shape_member_name(cid):
        """The index's file name of a member's canonical id."""
        return hashlib.sha1(cid.encode("utf-8")).hexdigest()

    def shape_claim(self, kind, name, ready):
        """Before making what ready() reads ("sol" the interchange name's solution, "ext" the index of the member name):
        (answer, False) when ready() gave it, at once or after waiting for the process making it; (None, True) when this
        process makes it now (call shape_release after it is stored: the holder's death or release lets the next waiter
        make it). Waits as long as the holder lives."""
        return xproc.once(self._shape_path(kind, name) + ".lock", ready, math.inf, patient=True)

    def shape_release(self, kind, name):
        xproc.release(self._shape_path(kind, name) + ".lock")

    def shape_busy(self, kind, name):
        return os.path.exists(self._shape_path(kind, name) + ".lock")

    def shape_load(self, ik):
        """(meta, lat, lon, z) of interchange ik's stored solution, or None (not there, or damaged: made again)."""
        p = self._shape_path("sol", ik)
        if not os.path.exists(p):
            return None
        try:
            with np.load(p, allow_pickle=False) as f:
                meta = json.loads(bytes(f["meta"]).decode("utf-8"))
                return meta, np.array(f["lat"]), np.array(f["lon"]), np.array(f["z"])
        except (OSError, ValueError, KeyError, TypeError, EOFError, zipfile.BadZipFile):
            return None

    def shape_store(self, ik, meta, lat, lon, z):
        """Interchange ik's solution kept for the run's other processes (one file, replaced whole: a reader never sees
        half of it). False when it could not be written."""
        arrays = {"meta": np.frombuffer(json.dumps(meta).encode("utf-8"), np.uint8),
                  "lat": np.asarray(lat, np.float64), "lon": np.asarray(lon, np.float64),
                  "z": np.asarray(z, np.float64)}
        try:
            p = self._shape_path("sol", ik)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as fh:
                np.savez(fh, **arrays)
            os.replace(tmp, p)
        except (OSError, ValueError, TypeError):
            return False
        return True

    def shape_extent_store(self, ik, rec):
        """Interchange ik's extent record (its box and the keys of its seeds: ix/owner.py), for the run's other processes."""
        p = os.path.join(os.path.dirname(self._shape_path("ext", ik)), ik + ".extent.json")
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(rec, fh)
            os.replace(tmp, p)
        except (OSError, ValueError, TypeError):
            return False
        return True

    def shape_extent_load(self, ik):
        """The extent record of interchange ik, or None."""
        p = os.path.join(os.path.dirname(self._shape_path("ext", ik)), ik + ".extent.json")
        try:
            with open(p, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def shape_index(self, cid):
        """[(interchange key, (lat0, lon0, lat1, lon1))] of the interchanges the road cid (a canonical id) is a member
        of: the box of its parts in each (a road's parts of one kind are in more than one interchange where it passes
        over several). Empty: none known yet."""
        name = self.shape_member_name(cid)
        d = os.path.dirname(self._shape_path("ext", name))
        out = []
        try:
            names = [n for n in os.listdir(d) if n.startswith(name + "_") and n.endswith(".ik")]
        except OSError:
            return out
        for n in sorted(names):
            try:
                with open(os.path.join(d, n), encoding="utf-8") as fh:
                    t = fh.read().split()
                out.append((t[0], tuple(float(v) for v in t[1:5])))
            except (OSError, ValueError, IndexError):
                continue
        return out

    def shape_index_store(self, ik, boxes):
        """The index of interchange ik's members: boxes {canonical id: (lat0, lon0, lat1, lon1)}, one file each (named by
        the id and the key: the interchanges of one road never write the same file)."""
        for cid, box in sorted(boxes.items()):
            name = self.shape_member_name(cid)
            p = self._shape_path("ext", name)[:-len(".ik")] + "_" + ik[:24] + ".ik"
            try:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write("%s %.7f %.7f %.7f %.7f" % ((ik,) + tuple(box)))
                os.replace(tmp, p)
            except OSError:
                return False
        return True


def _newest(d, depth=2):
    """The newest mtime of folder d and the folders up to depth levels below it (a run's anchor and signature
    folders: new cells change only their own folder's time)."""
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
