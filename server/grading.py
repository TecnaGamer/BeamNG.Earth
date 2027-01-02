"""Ground graded under roads (docs/ROADMAP.md v1.6; docs/research/2026-10-11-official-road-study.md §3, §5.3):
the physics block and the near mesh tiles sample one graded elevation, so tyres, DecalRoads and the
visible ground agree.

Per road (roads.road_specs; bridges, tunnels and off-ground segments are left out by it):
- along: the centreline height is the DEM sampled every PROFILE_STEP m and smoothed (Gaussian,
  SIGMA_M m; dirt roads DIRT_SIGMA_M), so grades stay real and small bumps go (the official maps:
  |2nd difference| per 10 m 0.02-0.1 m);
- across: flat over the core (the carriageway as a city street would have it, parking included, plus
  SHOULDER_M, or the sidewalk plus SIDEWALK_MARGIN_M on the classes that get sidewalks in towns, so a
  raised sidewalk slab sits on flat ground), then back to the natural ground over a transition of 2x the height difference (a
  1:2 cut or fill slope), clamped to [T_MIN, T_MAX] m;
- several roads at one point (junctions, divided carriageways) blend their targets by inverse distance
  from each centreline (BLEND_R), so they meet in a gradual slope.
The core width never depends on the land cover (it is taken as urban for every built road), and
each map cell's plan is made once and cached, so the block and the tiles built later always agree.

Plans do not depend on the anchor (geotiles, 2026-10-29): a cell is planned in the frame of its planning region
(geotiles.PLAN_Z: the ENU plane at the region's centre; heights geodetic, as ever) by that region's _Planner, one per
region per process (PlanStore, shared by every anchor's Grader). A Grader is an anchor's view of them: apply() grades
points in their region's frame (the same heights whatever the anchor: the anchor never enters the sums), plans() and
_cell_plans() give the plans' vertices mapped exactly into the anchor's world (geotiles.world_xy_map). A region's
planner reads a neighbouring region's cells mapped into its own frame (_Planner._import).

GradedDem(dem, grader) is a drop-in for dem.Dem where only sample() is graded; use it for the block
and the levels <= 0 tiles only (coarser tiles sink under the block and cover far more ground).
"""
from runtimeprofiler import step as profile_step
import itertools
import jobtrace
import logging
import math
import os
import threading
from collections import OrderedDict
import time
from runtimeprofiler import ThreadPoolExecutor

import numpy as np
import dmath
import dnp

import bumps
import drivefeat
import mapcells
import racedig
import railways as railwaysmod
import roads as roadsmod
import roadshape
import seatiles

log = logging.getLogger("earthd.grading")


def _has_kernels(*names):
    """Does the native module hold these (new kernels, asked for by name: its version is raised at a release)?"""
    import fast
    return all(hasattr(fast._ef, n) for n in names)


VERSION = 2
PROFILE_STEP = 2.0          # m between profile samples
SIGMA_M = 12.0              # m, profile smoothing of built roads
# ... and of motorways and trunks: real ones keep long, gentle grades, and 12 m kept every bump of the elevation data in
# them where it is a 30 m surface model (BR-381 in Brazil: a junction's pad, forest edges; 20 % grades between them, a
# flat bench halfway down a long descent; GitHub #266). Lidar areas change little: their roads are smooth already.
SIGMA_MAJOR_M = float(os.environ.get("BNE_GRADE_MAJOR", "40"))
# (and primary roads: one through Russian forest kept every 1-3 m bump of GLO-30 over 50-100 m at 12 m, a road of hills
# and walls on flat land, GitHub #335. Not secondary yet: Otto Road's junction with I-80's ramps came out 0.29 m apart
# once its dip under I-80 (underpass_offsets) was laid on the longer smoothing; the ramps' pins need a look first)
MAJOR_CLASSES = ("motorway", "trunk", "primary")      # (not their slip roads: Overture's subclass "link", Spec.link)
DIRT_SIGMA_M = 8.0          # m, profile smoothing of gravel / dirt roads (the main ones: they stay smooth)
# Toned down 2026-11-06 after 1.8.2 (GitHub #783, #784: "like a motocross track", "easier to drive beside the road
# than on it"): as merged, a forest track had dips to 1.5 m and 66 % grades between samples, a minor dirt road 65 cm
# dips, and every dirt road leaned up to 20 % sideways. Now a worn country road everyday cars drive: potholes of 5-12
# cm, a step of at most 15 cm per 2 m, a camber of a few percent, the elevation data's own noise smoothed over 6 m.
# a minor dirt road follows the elevation data closely instead, so it is bumpy and cannot be taken flat out
DIRT_SIGMA_MINOR_M = float(os.environ.get("BNE_DIRT_SIGMA", "6.0"))   # (5 followed the DEM's bumps: GitHub #414)
# ... where the elevation is only the coarse global model (dem.coarse_at: 30 m cells, 1-3 m of noise per cell), 6 m
# follows that noise, not the ground: a dirt road there is smoothed like an unclassified road (its potholes and
# patches, dirt_bumps, are added after and stay). GitHub #835: Fermanagh's gravel roads "undriveable at speed"
DIRT_SIGMA_COARSE_M = float(os.environ.get("BNE_DIRT_SIGMA_COARSE", "16.0"))
# longer smoothing for the mid classes too (mpsteppe's PR #289: real roads have long vertical curves, the larger the
# longer; 12 m left bumps the roads do not have); MAJOR_CLASSES keep SIGMA_MAJOR_M
CLASS_SIGMA_M = {"secondary": 25.0, "tertiary": 20.0, "unclassified": 16.0, "residential": 14.0}
# A running median before the smoothing (median_profile): a bridge deck left in the elevation data where it crosses
# over a road is a spike a few samples wide, and the Gaussian spread it into a hump in the road under (GitHub #271, an
# 8.5 m spike near Thetford: a 3.2 m hump). Slopes, crests and steps longer than the window stay.
MEDIAN_M = float(os.environ.get("BNE_GRADE_MEDIAN", "24"))
# Roads that follow the land (the user, 2026-11-21: "hills and dips are too flattened"): the smoothing above was sized
# for the coarse and noisy elevation models; on lidar (USGS 3DEP and the national lidar models: a bare-earth surface
# already smooth along a road) it took the road's real crests and dips out with the noise. A Gaussian of sigma s keeps
# exp(-2 pi^2 s^2 / L^2) of a crest-to-crest wave L long: at 20 m (a tertiary road) a 100 m dip kept 45 % of its depth,
# at 40 m (a primary road) a 200 m one 45 %; at FOLLOW_CLASS_SIGMA_M's 9 and 14 m, 85 % and 90 %. Motorways and trunks
# keep SIGMA_MAJOR_M (built to long, gentle grades). Below them the median shrinks to FOLLOW_MEDIAN_M so a crest or dip
# at least half that long stays (profile_median; motorways, trunks and the major corridor keep MEDIAN_M, which takes the
# tree and bridge spikes out of coarse elevation, #271). One switch for every caller (the chains', the pins', l0roads' profile_sigma): pieces of one
# road planned in other calls still smooth alike. On the coarse global model the roads ride more of its noise: a
# switch for lidar places. BNE_ROAD_FOLLOW=on (the settings page's "Roads follow the land").
# BNE_ROAD_LIDAR=on (in the Revamped roads setting): roads as the lidar shows them, only where the elevation is finer than
# the global model (dem.coarse_at): they follow the land as far as a road of their class bends (FOLLOW_LIDAR,
# road_profile), stand at the real carriageway's height (ROAD_BENCH_ON) and lean as it does (RURAL_BANK_ON, ROAD_LEAN).
# Off with a native module built before these kernels.
ROAD_LIDAR_ON = os.environ.get("BNE_ROAD_LIDAR", "off") == "on"
ROAD_LIDAR_ON = ROAD_LIDAR_ON and _has_kernels("follow_profile", "road_lean_mix")
FOLLOW_ON = os.environ.get("BNE_ROAD_FOLLOW", "off") == "on"
FOLLOW_LIDAR = ROAD_LIDAR_ON and not FOLLOW_ON
FOLLOW_ON = FOLLOW_ON or FOLLOW_LIDAR
# (first cut 14 / 11 / 9 / 8 / 7 / 6 m and a 12 m median; the user on Bakers Ridge Road, Morgantown, a rough residential
# street: "roads still feel a little flattened", 2026-11-21. The plan's 4 m vertices and the physics block's 2 m lattice
# take nothing much shorter than ~8 m to the tyres either way.)
# (motorways and trunks: with FOLLOW_LIDAR alone, their long median kept. At SIGMA_MAJOR_M's 40 m the A 61's crest and
# its slip roads at Bad Neuenahr, GitHub #1792, were 0.3-0.5 m off the real ones)
FOLLOW_CLASS_SIGMA_M = {"motorway": 15.0, "trunk": 14.0, "primary": 12.0, "secondary": 9.0, "tertiary": 6.0, "unclassified": 5.0,
                        "residential": 4.0, "service": 4.0, "living_street": 4.0}
FOLLOW_LINK_SIGMA_M = 8.0   # a slip road's (SIGMA_M otherwise)
FOLLOW_MEDIAN_M = 8.0
# With FOLLOW_LIDAR a road follows the land only as far as a road of its class bends (road_profile, earthfast
# follow_profile): its tightest crest or dip, FOLLOW_G of vertical push at the class's speed. Where the elevation bends
# more (an abutment's face, the edge of a road below, a kerb), the longer smoothing of the other roads stands in. The
# short smoothing alone doubled the bumps over 0.5 g at Columbus' I-70 / I-71 split (GitHub #1753, 67 to 138).
FOLLOW_G = 0.10
FOLLOW_KMH = {"motorway": 110.0, "trunk": 95.0, "primary": 80.0, "secondary": 70.0, "tertiary": 60.0,
              "unclassified": 50.0, "residential": 35.0}
FOLLOW_LINK_KMH = 60.0
DIRT_MEDIAN_M = 10.0        # (tracks keep their small real bumps)
RAIL_GRADE_ON = os.environ.get("BNE_RAIL_GRADE", "1") != "0"    # the ground laid to the railways' bed (railways.py)
RAIL_TAG = "rail:"
SHOULDER_M = 1.0            # m of flat shoulder beyond the carriageway, each side
RURAL_MINOR_SHOULDER_M = 1.0   # a rural residential / service / unclassified lane's flat verge: not a town sidewalk
RURAL_MINOR_CLASSES = {"residential", "service", "unclassified", "living_street"}
MOUNTAIN_SHOULDER_M = 0.5   # ... beside a mountain pass road (roads._mountain_roads)
# A mountain pass road's sides (Plan.steep): back to the natural ground at 1:STEEP_RUN over STEEP_T_MIN m at the least,
# not SLOPE_RUN / T_MIN's long fill and cut slopes (on the Stelvio they made a 20 m bench of a 6 m road between its wall
# and its parapet, the parapet's drop never within its reach: roads.PARAPET_*)
LINK_TURN_DEG = 20.0        # (PlanPack: two plans' ends at one point within this of straight on: one road going on)
CONT_TURN_DEG = 35.0        # ... and the same for one road planned in pieces, a bend allowed; CONT_JOIN_M with it
CONT_JOIN_M = 0.5           # m: the heights two pieces of one road meet at, if they are to count as that one road
WELD_ON = os.environ.get("BNE_WELD_CONTINUATIONS", "on") != "off"
WELD_TAPER_M = 20.0         # m over which two same-road pieces meet at one height (weld_continuations)
WELD_MAX_STEP_M = 1.0       # m: a bigger step is a real junction / bad data, not a split piece
# Roads side by side agree in height (share_corridors): a fork's branches, a slip road along its motorway or the road it
# joins, a dual carriageway's halves, a road dipped under a deck and the ramp beside it (GitHub #1043, #1045)
CORRIDOR_ON = os.environ.get("BNE_SHARE_CORRIDORS", "on") != "off"
CORRIDOR_ANG_DEG = 45.0     # deg: another road this near the plan's own direction runs beside it (more: it crosses)
CORRIDOR_BANK = 0.4         # m per m of gap between the two carriageways a height difference may take (a bank)
CORRIDOR_GAP_M = 6.0        # m between the carriageways' edges beyond which a road is not beside
CORRIDOR_MAX_DIFF_M = 3.0   # m: a bigger difference is two levels (or bad data), left alone
CORRIDOR_ABUT_HOLD_M = 25.0  # m from the plan's own bridge end that holds (the deck's seam)
CORRIDOR_MIN_RH = 2.4       # m: a carriageway at least this wide (half): no paths, no tracks
CORRIDOR_WREQ = 10.0        # the spline's weight where a correction is asked ...
CORRIDOR_W0 = 0.01          # ... and elsewhere (pulling back to the plan as made) ...
CORRIDOR_LAM = 50000.0      # ... against its curvature: eased over ~(LAM / W0) ** 0.25 ~ 47 m
# A road where it passes under a deck is on another level than a road beside it there (the ramp up to that deck, a
# road on its embankment): one corridors would raise more than this under a deck keeps its own heights (the Bowker
# Overpass, Boston: a Storrow Drive ramp under it was raised 3.1 m to the ramp beside it once the deck's abutments rose
# less for its maxheight signs, its 3.35 m sign left with no headroom, 2026-11-13). BNE_CORRIDOR_UNDER=off: as before.
CORRIDOR_UNDER_ON = os.environ.get("BNE_CORRIDOR_UNDER", "on") != "off"
CORRIDOR_UNDER_RAISE_M = 1.0
CORRIDOR_THROUGH = 1000     # added to a through road's key (not a slip road): two through roads side by side
                            # (a dual carriageway's halves on a hillside, BR-381's) each keep their own height
DIP_HOLDS = os.environ.get("BNE_DIP_HOLDS", "off") == "on"   # (a dipped road held over every other: _corridor_key)
EXTRAP_M = float(os.environ.get("BNE_GRADE_EXTRAP", "4"))             # m a segment's line is carried on past an end where its plan goes on (grade_points: no
                            # washboard of the vertex step on a grade)
STEEP_RUN = 0.5
STEEP_T_MIN = 1.5
SIDEWALK_MARGIN_M = 0.5     # m of flat ground beyond a sidewalk (roads.SIDEWALK_CLASSES)
LONG_PART_M = 3000.0        # a road part longer than this is planned per cell, only within CLIP_MARGIN_M of the cell
CLIP_MARGIN_M = 400.0
PLAN_THREADS = 4            # cells planned at once (_plan_missing)
PLAN_SETS_MAX = 48          # cell sets whose merged plans are kept, the last read ones (_Planner._plan_set; the ones not
                            # read lately in a short form, plansetmem). With 16, the first made dropped first, one
                            # Yokohama tile's viaduct reads 39 sets in turn and merged them 108 times (2026-12-23)
# BNE_ROADSHAPE=profile (road revamp v2 P3b): the graded ground's pinned second stage (_Planner._pin_field).
# PROFILE_PINS(planner, lat0, lon0, lat1, lon1, pad_m) -> the joint profile's approach pins [(lat (n,), lon (n,),
# dz (n,), height today (n,), half width, fade (n,), share (n,))] coming within pad_m of that box, sorted by content (blockworker
# sets it: the process's bridge chains, solved on the first stage); None: no second stage (every mode but profile).
# Grader.apply grades by the second stage unless pinned=False.
PROFILE_PINS = None
PIN_TAPER_M = 12.0          # m (T_MAX) past an approach's road edge its change fades out over (the plans' own)
PIN_GATE_M = (1.0, 3.0)     # m: a point this far from the approach's height today keeps its change in full / none
PIN_STATS = {"calls": 0, "pinned": 0, "pins_s": 0.0, "field_s": 0.0}      # (measurements: _pin_field's calls, seconds)
_PIN_FAILED = set()         # exception type names of the PROFILE_PINS failures logged (_pin_field: once each)
_PIN_FAILED_LOCK = threading.Lock()
SPREAD_CELLS = 16           # plans(): more map cells in the points' bbox: only the cells around the points
T_MIN, T_MAX = 5.0, 12.0    # m, transition back to the natural ground (5: roads close together meet gently)
SLOPE_RUN = 2.0             # transition = SLOPE_RUN x the height difference (1:2 slope)
RANK_SIDE_FADE_M = 8.0      # m past a higher road's core a lower road's ground still yields to it (grade_rank: a
                            # dirt road beside a pavement eases onto it over this far, not a step at its shoulder).
                            # At most T_MAX (a plan's box pad): grade_points' pass 0 pairs a built road with every
                            # point this far past its core. PR #1050's 20 m reached past what pass 0 took in, so the
                            # points a batch's bucket grid happened to cover got the rank and others not: the result
                            # depended on the batch (test_smooth_road_collision). 8 m: the shortest its tests pass
                            # with (a block's grading +16-19 % in cities over dev, 12 m +27 %)
RANK_HEIGHT_FADE_M = 8.0    # m of height difference over which that ease fades out (a side road far above or below
                            # is not pulled onto the higher one; a short 1 m fade cut a climbing side road to a step)
UNDER_RANK_DIP_M = 0.5      # m a road lowered under a deck (_lower_underpasses) loses its grade rank: it crosses
                            # the roads there, it does not join them
VERTEX_STEP = 4.0           # m between the plan's vertices (segments for the grading pass; linear between: at 16 m a
                            # crest or a sag was a kink every 16 m, 'bumpy roads, worst uphill and at speed' on r/BeamNG,
                            # 2026-10-17: a San Francisco street's slope changed 4.4 % rms per 2 m, 1.2 % at 4 m;
                            # grading a 1 km block 0.06 -> 0.14 s)
BUCKET = 32.0               # m, query-point buckets (grade_points' pairs: a point meets a segment where its bucket does)
# grade_points by fine bins (earthfast grade_points_binned, gradebins.rs: each bin's points against the few segments
# reaching it, without the GIL, no copies of the plan set's arrays per call): bit for bit the bucket walk's heights,
# 2.2-2.8x less CPU (a 2048² block at Roswell NM 2.6 -> 1.1 s, 2026-11-11). BNE_GRADE_BINNED=off: the bucket walk
GRADE_BINNED_ON = os.environ.get("BNE_GRADE_BINNED", "on") != "off"
GRADE_BIN_M = float(os.environ.get("BNE_GRADE_BIN_M", "8"))    # m, the fine bins (grown where the points are sparse)
# Vanilla-style cut and fill slopes (road revamp v2 P1a, the user 2026-11-19: "wide vanilla slopes, 1:2 rural and 1:3.5
# urban, up to 40 m out, with walls where a slope would hit buildings"; native/earthfast batter.rs): outside the cores
# the ground is the natural one clamped to each road side's corridor (a near-level strip, a rounded crest, then a
# constant batter out to the daylight line), a pure function of position. Off by default (BNE_BATTER=vanilla, a switch
# of its own: not in Revamped roads before the user has looked at it in game); on, it is a plans format tag
# (plancache.plans_format: ".bv3"), so no cache mixes the two.
BATTER_ON = os.environ.get("BNE_BATTER", "off") == "vanilla" or roadshape.SURFACE_PROFILE
BATTER_L0_M = 1.0           # m of near-level strip past a core's edge (the core: carriageway + shoulder, 1 m+) ...
BATTER_STRIP_LO = 0.04      # ... the ground there at most this much per m under the road's height ...
BATTER_STRIP_UP = 0.02      # ... and this much over it
BATTER_CREST_M = 6.0        # m over which the slope rounds from 0 to the batter's (the stock maps' 4-6 m crest)
BATTER_RURAL = 2.0          # the batter, 1 : this: rural (the stock rural maps: 1:1.9-1:2.2) ...
BATTER_URBAN = 3.5          # ... a building within BATTER_URBAN_M of the core (west_coast_usa / east_coast_usa: 1:3.3-1:4)
BATTER_STEEP = 1.5          # ... a mountain pass road (Plan.steep)
BATTER_M_MAX = 1.0          # the steepest a batter is made to reach the natural ground; steeper: today's grading there
BATTER_FIT_K = 1.15         # where the class batter cannot reach the natural ground: this times the slope that just does,
BATTER_FIT_ADD = 0.02       # plus this (a clean crossing, not a batter along a slope as steep as itself: its daylight wanders)
BATTER_R_MAX = 40.0         # m past the core a corridor reaches at most (terraform.lua's DOI)
BATTER_R_PAD = 4.0          # m past the sample its batter daylights by that it still reaches
BATTER_URBAN_M = 30.0       # m from the core's edge: a building this near (either side) makes the urban batter
BATTER_BLD_GAP_M = 1.0      # m a corridor stops short of a building's wall (beyond: the building's ground is natural)
BATTER_DM = 0.01            # a side's slope along its plan: the most of its neighbours' less this per segment ...
BATTER_DR = 3.0             # ... its reach: less this (m) per segment (no step between neighbours: no teeth) ...
BATTER_DIL_N = 3            # ... over this many segments either side at most (a plan's end welded or trimmed in one plan
                            # set and not another moves no params farther than this: _keys' margin holds it)
BATTER_GAP_N = 2            # a sharp cutting's or too steep side keeps today's grading in runs along its plan only: gaps
BATTER_RUN_N = 5            # of this many segments closed, then runs shorter than this many left out (no flicker)
BATTER_OFFS = (3.0, 6.0, 11.0, 20.0, 40.0)   # m past the core the natural ground is sampled at
BATTER_CLOSE_T = 3.0        # m before its reach a corridor closes (steepening to the natural ground) ...
BATTER_CLOSE_K = 1.0        # ... at k u^2 / (1 - u)
BATTER_SMOOTH_K = 1.0       # m: the smooth max / min at the daylight line (a rounded toe and top)
BATTER_CORE_BLEND_M = 1.0   # m past a core today's heights fade into the corridor's
BATTER_OLD_FADE_M = 10.0    # m past today's reach (T_MAX) a side that keeps today's grading fades into the corridor
BATTER_BIN_M = 8.0          # m, the apply's bins
BATTER_CHUNK = 256          # natural ground samples read at a time where a read of them all failed (_batter_of)
BATTER_WALL_PAD_M = 2.0     # m round a ray's box a cell's walls are tested against it (_batter_rays)
ROAD_LIFT = 0.04            # m the physics ground is raised under roads (see Grader.apply)
BLEND_R = 4.0               # m: roads near each other blend their targets by 1 / (1 + (d / BLEND_R)^2)
PROFILE_ZOOM = int(os.environ.get("BNE_DEM_ZOOM", "16"))   # DEM zoom of the profiles (one zoom for every caller)
WALL_CUT_M = 2.0            # a road cut deeper than this into the ground: a retaining wall at the core's edge
WALL_T_M = 0.8              # (roadmesh.retaining_walls) and the ground at its natural height right behind it, over
                            # this; on a 1:2 slope Central Park's sunken transverse was a grassy ditch between its
                            # stone walls (the user, 2026-10-17)
WALL_FLAT_M = roadsmod.roadmesh.GRID_M  # ... after one terrain grid step (heightmap.SQUARE) at the road's level behind the wall: rising at the
                            # wall itself, the grid's triangles stood as dark wedges in front of its face; the wall's
                            # top (roadmesh.WALL_THICK_M) covers the strip
OPEN_TUNNEL_EASE = os.environ.get("BNE_OPEN_TUNNEL_EASE", "on") != "off"    # (_make_cell: Plan.open_tunnel)
TUNNEL_RAMP_CLEAR = os.environ.get("BNE_TUNNEL_RAMP_CLEAR", "on") != "off"  # (_make_cell: Plan.tunnel_ramp)
MOUTH_NO_EASE = os.environ.get("BNE_MOUTH_NO_EASE", "on") != "off"          # (_mouth_plans: Plan.tunnel_mouth)
TUNNEL_TAG = ":tun"          # in the fid of the tunnels' own plans (open sections, mouths): apply(roads_only) skips them
TUNNEL_EDGE_M = 0.1         # m past a tunnel road's lanes to the edge of its carriageway (Plan.road_half), as an ordinary road's: with
                            # its shoulder in it, it took half the lanes of the streets beside a slip road that comes up
                            # between them (GitHub #201). (Not of a tunnel open all along: the streets crossing it are on decks the
                            # map leaves out, and their ground kept its distance from the lanes under them)
MOUTH_PLAN_M = 4.0          # m into a tunnel from a portal its floor is a grading plan too (Grader._mouth_plans)
# (t1j, subsea.ONE_PROFILE) a free underwater portal's approach is solved with its floor as one profile and handed to
# the road plans along it (_Planner._approach_profiles / _approach_plans, earthfast tunnel_approach_apply): a plan's
# vertex within APPROACH_JOIN_M of the approach's line (wholly within half of it), running within APPROACH_COS of it,
# takes the solved height, eased back to its own over the approach's outermost APPROACH_BLEND_M (one shorter than that:
# over its last quarter or the whole of it, subsea._approach_blends). The approaches of the networks with a part within
# APPROACH_REACH_M of the cell's box (subsea.APPROACH_M and the tunnel margin), read from the cells that box touches:
# an approach runs on across a map cell's edge, and the cell it runs into may hold none of its tunnel. (t1h's portal ramp is gone: a portal with no approach keeps its road as it was.)
APPROACH_JOIN_M = 3.5
APPROACH_BLEND_M = 48.0
APPROACH_WIDEN_M = 1.5      # m a plan's core is wider each side at the mouth of its approach (earthfast MOUTH_*_M)
APPROACH_WIDE_M = 20.0      # m from the approach's line a road that lies on it somewhere and draws away is still lowered
                            # by its cut (less and less: a slip road, a fork's other branch)
APPROACH_REACH_M = 150.0
APPROACH_COS = 0.866        # ... the plan within this of the approach's direction there
# A road cut into the hill before a dry tunnel's portal (_Planner._mouth_ramps, earthfast tunnel_mouth_ramps): the
# elevation has the hillside at the portal or smears it over the last metres before it, and the road climbed 3 to 18 m
# at 10 to 60 % up to the mouth to come down again behind it (GitHub #1751; at 89 of 259 portals of 76 places). A road
# whose ground climbs to the portal MOUTH_STEEPER or more over its class's grade (MOUTH_GRADES; a class not in it may
# really be that steep) takes the highest line under that ground that is no steeper than that grade, read MOUTH_STEP_M
# apart as far as the approaches above; where the ground itself is right and only the road's smoothed profile stands
# on the hill (Cincinnati's Lytle Tunnel: 5.7 m over its north portal), that ground. The hill over the lower portal is the tunnel's cover.
MOUTH_CUT = os.environ.get("BNE_MOUTH_CUT", "on") != "off"
MOUTH_GRADES = {"motorway": 0.06, "trunk": 0.06, "primary": 0.08, "secondary": 0.09, "tertiary": 0.10}
MOUTH_LINK_GRADE = 0.08     # ... of a slip road, whatever its road
MOUTH_STEEPER = 0.03
MOUTH_STEP_M = 5.0
MOUTH_PAST_M = 90.0         # m past the last of the cut the line goes on: the road's own profile smears the hill's face
MOUTH_EASE_M = 48.0         # ... over that far, and the last of them over which the road is back at its own height
MOUTH_RADIUS_M = 600.0      # ... which that line curves up on, from the cut's end to the class's grade
# [m a climb is read over at least, m from the portal it lies within, m of cut at the portal at least, at most (a deeper
# one is no smeared hillside), MOUTH_PAST_M, MOUTH_RADIUS_M, m of cut under which another road may cross it, m from it
# another road lies on it and m beside the tunnel that road may not go on past the portal]
MOUTH_RULES = [20.0, 45.0, 0.8, 20.0, MOUTH_PAST_M, MOUTH_RADIUS_M, 1.5, APPROACH_JOIN_M / 2.0, APPROACH_WIDE_M]
MOUTH_IN_M = 5.0            # m behind an underwater tunnel's portal (standard roads) where the wall it stands on is read ...
MOUTH_WALL_M = 2.0          # ... if the ground there stands this far over the portal's own (a point halfway up the wall)
MOUTH_WET_HIGH_M = 0.1      # as MOUTH_HIGH_M before such a portal: its floor is held to that line (subsea._road_portals)
MOUTH_BESIDE_M = 12.0       # m beside a dry tunnel's portal in which a road that goes on past it holds its approach up
MOUTH_SIDE_M = 20.0         # ... over which, from 10 m in on, that road's lowest ground tells whether it lies in the cut too
MOUTH_FOOT = {"footway", "path", "steps", "cycleway", "pedestrian", "bridleway"}    # ways that hold no approach up
MOUTH_ROOM = 0.75           # of two carriageways' half widths: their middles this far apart, one may climb beside the other's cut
                            # (the map's lines and widths are not that exact), which keeps its full width (Plan.tunnel_ramp)
MOUTH_HIGH_M = 0.8          # m a road's plan stands over that line at the portal, at least, for it to be lowered to it
MOUTH_ARM_COS = 0.5         # a road that leaves a dry portal beside the approach followed there (a fork right at the mouth), within ...
MOUTH_ARM_M = 10.0          # ... 60 degrees of the way out and off that line this far along, is cut into the hill with it ...
MOUTH_ARM_OFF_M = 1.5       # ... if it stands this far off it there
MOUTH_ROOM_M = 2.6          # m a dry portal is lowered by at most to have streets over its tunnel on its roof (_portal_room)
MOUTH_MATE_M = 6.0          # m from one portal to the outer end of the other's line (steps of MOUTH_STEP_M): one road between
MOUTH_ROUND_M = 15.0        # m either side over which what a road is lowered by is meaned (no crest where it ends)
PORTAL_YIELD_M = 80.0       # (t1i) m round such a portal a railway's bed yields to the ramped approach (the ramp's reach)
TUNNEL_KEEP_IN_M = 3.0      # (roads.LOW_HOLE_M: a low arch's mouths, flat at its floor)
OPEN_CLEAR_M = 0.5          # m past the carriageway of a road in a cut where no neighbour's cover stands (_clear_opens) ...
OPEN_DROP_M = 2.0           # ... a road this far under the ground there; one higher is a street over the tunnel
TUBE_SIDE_M = 2.0           # m a tube's wall reaches past its road's edge at most (roadmesh.TUNNEL_SHOULDER and the wall)
TUNNEL_KEEP_M = 5.0         # m beside a covered tunnel's road where the ground over it is left ungraded ...
OWN_CELLS_IN_M = 1.0        # m a point's own cells reach less far than its call's (_own_cells; of the 40 m to spare past T_MAX)
PORTAL_REACH_M = 30.0       # m: the cells this near a tunnel's portal grade it (apply roads_only)
TUNNEL_DEEP_M = 25.0        # m of ground over a tunnel's floor past which no road's cutting reaches its tube (6.8 m high)
TUNNEL_MOUTH_KEEP_M = 30.0  # m into a tunnel from its ends its ground is kept however deep (_shallow_runs)
TUNNEL_OWN_MARGIN_M = 30.0  # m round a cell's box: the tunnel parts reaching into it are its plans' (_tunnel_sections)
OVER_TUNNEL_SMALL_M = 0.5   # ... but for a change smaller than this (a road crossing over it, graded flush)
WALL_AHEAD_M = 2.5          # ... only beside a segment or this little past its end (a joint between two: VERTEX_STEP)
YIELD_RAMP_M = 0.5          # m over which a road gives way to another's carriageway at another level (grade_points): in
                            # height difference up to WALL_CUT_M and in distance past its own carriageway's edge
# Roads at other heights beside a road's core (GitHub #92: a street in a cutting had its half under a service road on
# the bank 7.5 m above it pulled 2-4 m up its slope; hairpins blended into each other; an upper road's edge dragged into
# a pit by the road under it). Beside a point in a core, another road's segments outside their own core count less the
# further their height is from that core's: not at all from SEP_FULL_M, as before up to SEP_FROM_M, and their weight
# comes back over CORE_FADE_M past the core (no step at its edge).
SEP_ON = os.environ.get("BNE_GRADE_SEP", "on") != "off"
# Sharp cuttings (the user, 2026-10-21: the elevation data is smoothed, "sharper terrain features get lost": a street in
# a walled cutting read as a 4 m slope its asphalt climbed, McGraw-Graben, Munich). Beside a built road whose ground
# rises SHARP_MIN_M or more within SHARP_REACH_M of its core at SHARP_GRADE or steeper on average (a wall the data
# smoothed into a ramp), the ground is raised to that top from the core's edge out: the road's wall rule (WALL_CUT_M)
# then flattens a strip, steps up and roads.retaining_walls stands a wall there.
SHARP_ON = os.environ.get("BNE_SHARP", "on") != "off"
SHARP_REACH_M = 10.0
SHARP_STEP_M = 1.0
SHARP_MIN_M = 2.0
SHARP_GRADE = 0.6
SHARP_RUN_N = 3             # consecutive plan vertices (VERTEX_STEP apart) a cutting holds for at least
# A cutting under this deep is a wall only in a trench (a cutting on both sides: Munich's McGraw-Graben, Central Park's
# transverses); a lone bank of a metre or two beside a road is a graded slope, as real ones are (a 1.5 m concrete wall
# stood in the flat desert beside US-163 in Utah, where there is a low eroded rock bank: Mapillary, 2026-10-29).
# Hillside roads' deeper cuttings keep their walls (WALL_MAX_H_M high at most)
SHARP_LONE_MIN_M = 4.0
SEP_FROM_M = 2.0
SEP_FULL_M = 4.0
CORE_FADE_M = 2.0
SIDE_FADE_M = 2.0           # m of (side - ahead) over which a segment counts as beside the point (ahead: its own road)
RETRY_S = 60.0              # s before a cell whose road data failed is asked for again

# Whether the plans this process holds for a cell were made complete (nothing they read failed or was missing:
# Grader._plan_cell's persist rule), by cell key (z, x, y): True once known complete, False when made short, failed, or
# read from another process's run file without its ".complete" marker. The disk block cache (blockcache.py) keeps a
# block only when every cell whose plans can reach it is known complete: plans made short and kept in memory for the
# session raise no fault when a later block reads them.
_PLANS_COMPLETE = {}


def _note_plans(key, complete):
    _PLANS_COMPLETE[(int(key[0]), int(key[1]), int(key[2]))] = bool(complete)


def plans_complete(keys):
    """Are the plans of every cell of keys held by this process and known complete (_PLANS_COMPLETE)?"""
    return all(_PLANS_COMPLETE.get((int(k[0]), int(k[1]), int(k[2]))) is True for k in keys)


PLAN_SLOW_S = 60.0          # s: a cell's plans still being made this long: its process's stacks to the log (stackdump)

# Junctions: a side road's end takes the height of the road it joins (snap_junctions; mpsteppe's PR #290)
JUNCTION_SNAP_ON = os.environ.get("BNE_JUNCTION_SNAP", "1") != "0"
JUNCTION_RANK = {"motorway": 9, "trunk": 8, "primary": 7, "secondary": 6, "tertiary": 5, "unclassified": 4,
                 "residential": 3, "living_street": 2, "service": 1}
JUNCTION_REACH_M = 3.0      # m beyond the joined road's carriageway edge a side road's end still counts as joining it
JUNCTION_END_M = 10.0       # m: a same-class road ending this close to the other's end continues it (no snap)
JUNCTION_TAPER_M = 40.0     # m along the side road the height change is eased in over (half the road when shorter)
JUNCTION_MAX_M = 6.0        # m: a bigger difference is left as it was (bad data; Perm, GitHub #414: 4-5 m steps where a
                            # 30 m DEM smeared an embankment into the junctions)
# The grade guard (grade_guard; docs/new/003_grade-guard): the last pass over a cell's plans. Per class: the steepest
# grade a road of it may have unless the ground itself is steeper there (GUARD_GRADE, over the ground's own + 2 %), and
# the window rule (GUARD_WINDOW: the points WIN_N m before and after standing within WIN_H of each other, the point
# between may not stand more than WIN_H outside them). The ceilings stand over the norms (ДБН В.2.3-4: 3-6 % on a
# motorway, up to 8 % in a town) because the old roads are steeper than the new ones.
GUARD_ON = os.environ.get("BNE_GRADE_GUARD", "off") == "on"     # off by default: it changes every road (play.env.d)
GUARD_GRADE = {"motorway": 0.06, "trunk": 0.06, "primary": 0.09, "secondary": 0.09, "tertiary": 0.12,
               "unclassified": 0.12, "residential": 0.12, "living_street": 0.18, "service": 0.18}
GUARD_GRADE_OTHER = 0.30    # tracks, paths, anything else
GUARD_LINK_BONUS = 0.02     # a slip road may be this much steeper than its class
GUARD_MOUNTAIN_BONUS = 0.04  # a pass road
GUARD_WINDOW = {"motorway": (50.0, 0.5), "trunk": (50.0, 0.5), "primary": (40.0, 0.75), "secondary": (40.0, 0.75),
                "tertiary": (25.0, 1.0), "unclassified": (25.0, 1.0), "residential": (25.0, 1.0),
                "living_street": (15.0, 1.5), "service": (15.0, 1.5)}
GUARD_WINDOW_OTHER = (10.0, 2.0)
GUARD_REACH_M = 3.0         # m past a road's edge an end still joins it (as JUNCTION_REACH_M)
GUARD_DESIGNED_M = 0.3      # m from the natural height from which a point counts as a solved shape (a fill, a dip)
JUNCTION_HOLD_PAD_M = 2.0   # m beyond the joined road's carriageway a side road keeps its height (_hold_junction_corridors)
JUNCTION_HOLD_GRADE = 0.12  # ... and goes back to its own profile at most this steep
# A road's change at a junction eased back to its own profile no longer than it must be (junction_pads): the cosine adds
# at most JUNCTION_EASE_GRADE to the road's own grade (over 40 m whatever the step, a track leaving up a 30 % bank ran
# in a trench 1-2.4 m deep for 30 m, the user 2026-10-29 at -32.0951, 116.03866: "a closer and a bit more aggressive"
# curve), JUNCTION_EASE_MIN_M at least (a small step over a short ease: a kink). (The side road's landing on the joined
# road's surface, and equal-ranked T junctions, are the pads': snap_junctions, in Rust since 1.7.3, is left as it was.)
JUNCTION_EASE_GRADE = float(os.environ.get("BNE_JUNCTION_EASE_GRADE", "0.04"))
JUNCTION_EASE_MINOR_GRADE = 0.15    # ... on a track, a driveway, a service road (pad_class_w under PAD_LANDING_MIN_W)
JUNCTION_EASE_MIN_M = 30.0
JUNCTION_EASE_MINOR_MIN_M = 8.0


def ease_length(step, minor=False):
    """m a height step (m) is eased out over (cosine) along a road: its added grade at most JUNCTION_EASE_GRADE
    (JUNCTION_EASE_MINOR_GRADE on a minor road), from JUNCTION_EASE_MIN_M (_MINOR_) to JUNCTION_TAPER_M. Pure."""
    g = JUNCTION_EASE_MINOR_GRADE if minor else JUNCTION_EASE_GRADE
    lo = JUNCTION_EASE_MINOR_MIN_M if minor else JUNCTION_EASE_MIN_M
    return float(np.clip(abs(step) * math.pi / (2.0 * max(g, 1e-6)), lo, JUNCTION_TAPER_M))


# Roads side by side where the elevation is only the coarse global model (dem.coarse_at: no lidar; GitHub #414, Perm on
# Copernicus' 30 m: service roads 7 m beside the primary stood 4-5 m over it, where Mapillary shows them at grade): a
# lower-ranked road within COARSE_REACH_M of a higher-ranked one's edge eased to its height (equal ranks halfway), less a
# COARSE_MAX_SLOPE cross slope between their edges (a real hillside keeps its fall); over COARSE_MAX_STEP_M apart they
# are taken as truly separated. Rust: earthfast.ease_coarse.
# (off by default: at Perm the trench turned out to be the underpass dip, which this does not touch; an A/B across
# coarse-elevation places comes first, BNE_COARSE_EASE=1 turns it on)
COARSE_EASE_ON = os.environ.get("BNE_COARSE_EASE", "0") == "1"
COARSE_REACH_M = 20.0
COARSE_MAX_STEP_M = 6.0
COARSE_MAX_SLOPE = 0.25
COARSE_SIGMA_M = 8.0
COARSE_SIDE_M = 12.0        # m: plan_roads' side samples on coarse elevation (the median of three)
# Neighbouring roads coupled (the user, 2026-10-29: "the current model sinks or lifts roads too much, where perhaps the
# roads need to be on a similar level"): two at-grade roads side by side are each sampled and smoothed on their own, and
# the coarse model's error does not cancel between them: a frontage road 18 m beside a primary ended up 2-3x as far above
# or below it as the ground truly is, with steep connectors between. On coarse elevation (dem.coarse_at), where a road
# runs alongside a higher- (or equal-, half way) ranked one, within NEIGHBOUR_GAP_M of its edge (fully within
# NEIGHBOUR_FULL_M) and within NEIGHBOUR_PARALLEL_DEG of its direction, it takes that road's height plus the ground's own
# fall between them: the difference of a far smoother surface (NEIGHBOUR_TREND_SIGMA_M: a hillside's grade, not the
# data's noise). A difference over NEIGHBOUR_MAX_M is left: a real separation. Roads meeting at a node are left to
# snap_junctions. Before the junctions are snapped (connectors meet the coupled heights) and the approaches lifted and
# the underpasses dipped (bridges and their roads keep their separation). BNE_NEIGHBOURS=1: on. (Off by default, as the
# pads and the rail check: the three were ~20 % of a Midtown road tile set's build in Python, 2026-11-03, PR #482/#671.)
NEIGHBOUR_ON = os.environ.get("BNE_NEIGHBOURS", "0") == "1"
NEIGHBOUR_GAP_M = 20.0
NEIGHBOUR_FULL_M = 12.0
NEIGHBOUR_PARALLEL_DEG = 30.0
NEIGHBOUR_MAX_M = 4.0
NEIGHBOUR_TREND_SIGMA_M = 45.0
NEIGHBOUR_SMOOTH_M = 10.0       # m: the change smoothed along the road: no step where the neighbour ends


# Overpass approach ramps (from KyzoFox's 1.5.4, PR #64). A short bridge over a road had its ends on the ground on both
# sides (the DEM is too coarse for the real approach embankments), and roads.deck_profile_once caps how steeply a deck
# climbs from its ends: the deck over I-20 near Temple, GA reached ~2.5 m over the lanes (trucks hit it, 2026-10-19).
# The roads leading onto such a bridge are now graded up to the height the deck needs, over a smooth ramp, as real
# approach fills are: the bridge's ends (sampled from this graded ground) then sit high enough.
APPROACH_ON = os.environ.get("BNE_APPROACH_RAMPS", "on") != "off"
APPROACH_GRADE = float(os.environ.get("BNE_APPROACH_GRADE", "0.05"))   # steepest grade of a ramp (its middle)
APPROACH_MAX_LIFT = 10.0    # m an abutment is raised at most
APPROACH_MIN_LIFT = 0.5     # m: less is left as it is
APPROACH_MIN_RUN = 30.0     # m: the shortest ramp
APPROACH_MAX_RUN = 320.0    # m: the longest ramp
APPROACH_TOUCH_M = 2.5      # m: a road whose end is this close to an abutment leads onto the bridge
APPROACH_MIN_CROSS_M = 6.0  # m: a road crossing a deck closer than this to its end is a junction at grade (not
                            # under it)
RAIL_MIN_CROSS_M = 2.0      # m: ... and under a rail deck over a road with a height limit (a track's bridge over a
                            # road is 10-12 m, a road's 6 m rule left it out; without a limit the 6 m rule stands: the
                            # drivability ratchet's Compiegne roundabout dipped under a 7 m rail deck, 89 -> 113)
APPROACH_FLAT_M = 20.0      # m from an abutment the deck needs its full clearance (beyond: it may fall at DECK_GRADE)
APPROACH_MARGIN_M = 0.3     # m over the clearance (the deck profile's smoothing takes a little off near its ends)
JUNCTION_RAISE_ON = os.environ.get("BNE_JUNCTION_RAISE", "on") != "off"   # an approach's junction rises with it
JUNCTION_ZONE_M = 40.0      # m from an approach's junction a road's end makes it one of the junction's arms
JR_CAPS = os.environ.get("BNE_JR_CAPS", "on") != "off"      # (its parts apart, for A/B: the junction's arms out of the caps,
JR_TWIN = os.environ.get("BNE_JR_TWIN", "on") != "off"      # a twin standing as high, the junction's roads raised)
JR_RAISE = os.environ.get("BNE_JR_RAISE", "on") != "off"
JR_BESIDE = os.environ.get("BNE_JR_BESIDE", "on") != "off"
# (GitHub #1077: no junction raise at a freeway's own deck, nor for a lift only an elevation model holding the deck over
# the road under asks: _end_lift_raw)
JR_OWN_CLASS = os.environ.get("BNE_JR_OWN_CLASS", "on") != "off"
JR_TRUSTED = os.environ.get("BNE_JR_TRUSTED", "on") != "off"
JR_TRUSTED_HALF_M = 4.0     # m: a deck's half width where its cell has none (the road under is read past it)
# a raised junction is a height, not an offset (GitHub #1043, Wesley Chapel's diverging diamond: its arms climbing 8.6 m
# from a pond to the next junction stood 18 m over the ground there, the decks 13 m over I-75 for its real 7 m): an arm
# end higher than the junction rises only to the junction's height, and an arm is filled to the ramp's surface, less
# where it climbs above its raised end (approach.rs junction_arm_raise, approach_add's fill_z)
JR_FILL = os.environ.get("BNE_JR_FILL", "on") != "off"
# an abutment's approach ramp is a surface too (approach_add's fill_z, smoothed: approach.rs FILL_SMOOTH_M): the road's
# own climb above its end is taken off the ramp; as an offset on top, the bank roads beside Vienna's S1 trench, whose
# ends lie down in the cut, rose 7 m over the bank (GitHub #1083)
APPROACH_FILL = os.environ.get("BNE_APPROACH_FILL", "on") != "off"
# a ground road ending at a deck's joint goes on from it, it does not pass under it (bridge_lifts): a lid junction's arms,
# met by its decks at their joints, asked 8 m of clearance over themselves (S1 Rautenweg, Suedtiroler Platz, #1083)
JOINT_ROADS_ON = os.environ.get("BNE_JOINT_ROADS", "on") != "off"
JOINT_TOL_M = 0.75          # m: a crossing this near a part's end and a ground road's end is that road joining there
# an abutment's lift from the bridge whose end is nearest the road end, not the first within APPROACH_TOUCH_M: a 1.4 m
# deck piece's end took its neighbour's joint 1.4 m off (no lift: its approach stayed down in the cut, #1083)
NEAREST_END = os.environ.get("BNE_NEAREST_END", "on") != "off"
# an abutment whose short approach ends at a junction another deck raises is as high as that junction carries it, for
# the dips under its deck (_end_raised: I-75 dipped 1.6 m under SR 56's decks 11-13 m over it, stub_carried_raise)
JR_CARRY = os.environ.get("BNE_JR_CARRY", "on") != "off"
JR_UNDER_ON_M = 1.5         # m: a crossing point this near a ground road's line is that road's (_Planner._under_trusted)
JUNCTION_UNDER_CLASSES = {"motorway", "trunk"}     # ... over a road of these classes (a freeway overpass)
JUNCTION_MIN_LIFT = 3.0     # m: an inferred abutment lift this big (or more) raises its junction with it ...
JUNCTION_STUB_M = 60.0      # an approach this short (abutment to junction) carries its ramp on through the junction
APPROACH_SKIP = ("motorway", "trunk")   # never raised (their links are: _never_raised); the roads over them rise
# ... except where a viaduct starts (GitHub #1496): the roads under a span or chain longer than UNDER_CHAIN_MAX_M are
# never dipped (_lower_underpasses), so where such a motorway's or trunk's deck crosses a road near its abutment, a lift
# the clearance asks there is the only room under it. The A1's viaduct at Pitesti (4.6 km) starts on the ground 29 m
# before two of its own slip roads pass under it: 1.3 m between the road and the deck, a wall the cars drove into. Its
# approach is raised along the whole road behind the abutment (_freeway_ramps), its links brought up to it
# (ramp_envelope's lifted). A freeway's overpass is left as before (the road under dips). BNE_FREEWAY_LONG_LIFT=off:
# never raised.
# ... and where a freeway's short overpass forks (a slip road's deck leaves it): its parts are no single span, so the road
# under it does not dip either (_lower_underpasses). A motorway over a trunk road, on flat
# elevation data with no laser survey: 1.5 to 2.9 m of room; digging the trunk road down instead took 7 to 8 m and
# made a wall of its slip road
FREEWAY_LONG_LIFT = os.environ.get("BNE_FREEWAY_LONG_LIFT", "on") != "off"
FREEWAY_LONG_DECK_M = 400.0  # m of deck (its part and the parts joined to it) over which a freeway's abutment may rise:
                             # a viaduct. Not a single long span: Storrow Drive's 155-165 m decks at the Bowker Overpass
                             # in Boston clear the slip roads under them where the ground falls away under the span, and
                             # a 4.2 m lift their abutments asked stood a deck end 2.5 m over the road it joins
                             # (test_drivability boston_bowker: 0.91 -> 3.46 m)
FREEWAY_RAMP_ON_M = 4.0     # m off a landing's approach line a freeway plan's vertex takes its ramp at most
FREEWAY_RAMP_HALF_M = 8.0   # m: the road's half width for the ramp's fill when the map gives none
WATER_LIFT_ON = os.environ.get("BNE_WATER_FILL", "on") != "off"
WATER_CURVE_M = 16.0        # m from an abutment a deck over water spends on its vertical curve before climbing ...
WATER_MAX_LIFT = 2.0        # ... and its approach fill is raised at most this (any class: a motorway's too)
OBS_HALF_M = 4.0            # m: the half width a bridge line is matched with when its abutment's lift is measured
OBS_STALE_LIFT_M = 3.0      # m: a measured deck on the ground (OBS_NO_DECK_M) where the clearance rules need this
OBS_NO_DECK_M = 2.0         # lift is stale: nowhere this far over the ground under it
OBS_END_M = 12.0            # m from the end the measured deck's height is taken at most (its first measured station)
APPROACH_GAP_M = 1.0        # m of flat ground kept between a ramp's fill slope and the road beside it
ENU_CACHE_MAX = 512         # cells' road parts in the anchor frame kept (Grader._cell_enu; ~0.02-0.5 MB each)
# the deck cells' tables made side by side (_enu_ahead). Off by default: cold A/B on the PC 2026-11-11 (one pair each, side
# by side, load 8-22): prep wall 51.6 -> 46.0 s Grand Island, 75.3 -> 72.7 Lower Manhattan, 72.0 -> 41.9 Plano, 36.4 ->
# 36.0 Boulder, but process CPU 19.1 -> 28.5, 102 -> 127, 44.5 -> 50.6, 26.8 -> 32.0 (lidar reads finished rather than
# dropped at the wait's end); BNGE_ENU_AHEAD=on for an A/B (the Steam Deck's CPU first)
ENU_AHEAD_ON = os.environ.get("BNGE_ENU_AHEAD", "off") == "on"
ENU_AHEAD_THREADS = 6       # ... this many at once (each mostly waiting: its map data, its lidar's answer)
APPROACH_CELL_M = 450.0     # m: a plan's end this far from a cell cannot raise what that cell's queries see
# A ramp the lidar measured (its deck end's height, roadz) rises that high beside a road at grade on a steep side (the
# lower road then cut into the raised ground, its retaining wall: WALL_CUT_M), as a real approach's walls stand: with
# the 1:2 fill slope it was capped to 0.7 m of a measured 3.3 m 27 m off the road beside it (Springfield's Old Keene
# Mill Road, approachlidar.py, 2026-10-31)
MEASURED_SIDE_RUN = 0.5
APPROACH_LIDAR_ON = os.environ.get("BNE_APPROACH_LIDAR", "on") != "off"   # (roadz APPROACH_*: Grader._obs)
OBS_OLD_UNDER_M = 2.0       # m: a measured approach lying this far under our elevation (the middle of its stations) was
#                             surveyed before its embankment was built (older_than_ground)
TWIN_ON = os.environ.get("BNE_APPROACH_TWINS", "on") != "off"
# Nothing lifts the ground under a fast road's deck (ski ramps, 2026-11-17): a motorway's or trunk's abutment is never
# raised (APPROACH_SKIP) though its clearance asks a lift, so a ramp beside its road is no twin of it: its fill keeps
# clear of that road. Counted as rising with it, the 417's exit ramp at Carling Avenue in Ottawa (45.3852 N 75.7383 W)
# stood 4.7 m over the motorway 11 m beside it and its fill lifted the ground under the 417's deck start 1.7 m: a 1.4 m
# crest in 8 m, 3.0 g at 130 km/h. BNE_FAST_DECK_GROUND=on.
FAST_DECK_GROUND = os.environ.get("BNE_FAST_DECK_GROUND", "off") == "on"
TWIN_M = 60.0               # m: another abutment this near whose approach runs beside a ramp ...
TWIN_TOP_TOL_M = 1.0        # m: ... or stands within this of its top already (its fill at the same level)
OVERHEAD_END_M = 60.0       # m: a bridge mapped a level higher over an overpass's ramp, its ends this far off, caps no ramp
TWIN_SHARE = 0.5            # ... and is raised at least this share as much rises with it (no cap between them)
RISING_BESIDE_M = 20.0      # m: a road this near an abutment caps it, also where it caps no twin (_end_lift_calc)
APPROACH_CAP_GRADE = 0.10   # steepest grade a ramp falls at where a road beside it caps it (a cap alone dropped 3 m
                            # in 8 m by a side road north of the I-20 bridge near Temple, GA, 2026-10-20)

# Embankments at abutments (GitHub #38: a GPS drive near Presov, Slovakia flipped on the D1). A bridge's map line can end
# down its embankment, short of the abutment: the road's last metres followed the valley's side in the elevation data and
# the deck end, taken from that ground, sat 1.4 m under the road 2 m on (a 12 % deck and a step at 55 mph). A road ending
# at a bridge whose last ABUT_NEAR_M fall much more steeply toward it than its own grade further on keeps that grade to
# its end instead, as the fill under a real approach does (every class, motorways too).
ABUT_FILL_ON = os.environ.get("BNE_ABUT_FILL", "on") != "off"
# A road split at a junction (the map's segments end at every one) is smoothed as one: each part's profile also samples
# the ground along the straightest part that goes on from its end, so the parts meet at one height. Each was smoothed
# alone, and on a slope each end took the average of its own side: on BR-381's 20 % grades the next part began 2 m
# over where the last ended, a ramp at every junction (GitHub #266).
CHAIN_ON = os.environ.get("BNE_GRADE_CHAIN", "on") != "off"
CHAIN_JOIN_M = 1.0          # m: two parts' ends this close are one node
CHAIN_TURN_DEG = 35.0       # the part that goes on turns at most this at the node
CHAIN_LOOK_M = 10.0         # m along each part its direction at the node is taken over
# Underpasses (GitHub #138, #142, #126's rule: "the road under gives way"): a ground road crossing under a short
# overpass that is never raised (APPROACH_SKIP classes and links: a motorway's bridge over a local road) dips to the
# deck's height (its abutments' ground, interpolated) minus UNDER_CLEAR_M, falling back at UNDER_GRADE. Lidar terrain
# removes bridges and interpolates across the gap, at about the deck's height: the road under ran 0.7-2.5 m under the
# girders (A28 near Zwolle, I-84 over NE 181st Ave in Portland, I-395 in Springfield VA, 2026-10-22). Never raises.
UNDER_ON = os.environ.get("BNE_UNDERPASS", "on") != "off"
# Rounded junction corners (roadcorners.py, from PR #363): the fan of asphalt between a curbless corner's arc and its
# roads' old square corner graded at the roads' heights (Grader._make_cell)
CORNERS_ON = os.environ.get("BNE_GRADE_CORNERS", "on") != "off"
UNGRADED = {"raceway"}      # classes planned by nobody: the terrain is their surface (an oval's banking, GitHub #143) ...
UNGRADED_MARGIN_M = 2.0     # ... and nothing else grades their carriageway (+ this: kerbs, apron): a road crossing a
                            # track, or a tunnel's open approach under one, cut a flat trench through Daytona's banking
# A raceway's surface (GitHub #833: a GT3 flat out through a Nordschleife kink was launched by the elevation data's
# bumps): the terrain still, so the banking stays (Daytona's 31 degrees), but smoothed along the track: the ground's
# along-track Gaussian at each offset across, on a grid of RACEWAY_STEP_M along by RACEWAY_ACROSS_M across (the surface
# itself, not a correction to the point's ground: one of 2 m steps under-shot 6 m bumps by half); each map segment's own, the line continued RACEWAY_EXTEND sigmas past its ends (straight on,
# or round a closed loop) so its ends are smoothed too and every segment's is a pure function of its line and the DEM.
# It fades out over UNGRADED_MARGIN_M (kerbs, apron) to the plain ground. BNE_RACEWAY_SMOOTH=off: the ground as it is.
RACEWAY_SMOOTH_ON = os.environ.get("BNE_RACEWAY_SMOOTH", "on") != "off"
RACEWAY_SIGMA_M = float(os.environ.get("BNE_RACEWAY_SIGMA", "10.0"))
RACEWAY_STEP_M = 2.0
RACEWAY_ACROSS_M = 1.0
RACEWAY_EXTEND = 3.0
# BNE_RACEWAY_DIG (Grader._raceway_lines): the raceways within this of a point can shape its ground (on its band, or
# the band it joins within racedig.JOIN_BLEND_M: two half widths of up to 25 m and the blend) ...
RACEWAY_REACH_M = 70.0
RACEWAY_NODE_REACH_M = 30.0     # ... and those within this of their ends (every raceway ending at a join's node)
# The same structural headroom as the deck solver, including the lower road's
# physical surface lift. A stale 6.7 m target forced short motorway decks into
# clearance humps even after their underpass had been graded (Otto, Wyoming).
UNDER_CLEAR_M = roadsmod.DECK_ROAD_CLEAR + ROAD_LIFT
# FREEWAY_LONG_LIFT only where a road crosses under the deck so near its abutment that the deck's own climb from it
# gives the road less than half its clearance (UNDER_CLEAR_M / 2 at DECK_MAX_GRADE, ~70 m): a wall (the A1's slip roads
# 29-36 m in, 1.3 m under the deck). Farther in the deck climbs to most of it, and the freeway stays down as before
# (Charlesgate's trunk viaduct in Boston, the street at its abutment aside (_crossed_near_end), its first road 98 m in:
# raised, its chain's far seam onto Storrow Drive stepped 0.26 m more)
FREEWAY_CROSS_NEAR_M = UNDER_CLEAR_M / (2.0 * roadsmod.DECK_MAX_GRADE)
UNDER_GRADE = 0.06          # the dip's ramps
UNDER_MAX_BRIDGE_M = 120.0  # only single short spans (both ends on the ground): a chain's inner ends are no abutments
UNDER_MAX_DROP_M = 8.0      # never lowered more than this (bad data: rather a low bridge than a pit)
# Speed-based vertical curves for a fast road's dip under a deck (ski ramps, 2026-11-17): a cosine ramp at UNDER_GRADE
# bends at 2 grade^2 / depth, 0.95 / depth g at 130 km/h (a 1 m dip throws a car 0.95 g at its crests), and a shallower
# dip is sharper still. A motorway's or trunk's own dip (not a link's) ramps no steeper than keeps that bend under
# 1 / UNDER_SPEED_R of its class (half the sag radius of its design speed, the road revamp plan's relaxed K: 120 / 100
# km/h), never so gentle that it outruns UNDER_MAX_DROP_M's ramp (underpass_offsets' 4th column). Not a primary: a city
# street's long dip ran on through its junctions (downtown Los Angeles by the Four Level, a 0.8 g crest at a corner).
# BNE_UNDER_SPEED=on.
UNDER_SPEED = os.environ.get("BNE_UNDER_SPEED", "off") == "on"
UNDER_SPEED_R = {"motorway": 3100.0, "trunk": 2200.0}
# On lidar a road under a rail bridge is where the survey has it (a town's underpass is lower than a road bridge's 6 m:
# Nachod's road 14 under the Kladska line, 3.5 m under the track's ground, was dug 3.8 m down and its junctions with it,
# a ravine the user saw, 2026-11-09): lowered at most this much (plan 035). BNE_RAIL_UNDER_LIDAR_DROP=off: as before.
_rud = os.environ.get("BNE_RAIL_UNDER_LIDAR_DROP", "1.0")
RAIL_UNDER_LIDAR_DROP_M = None if _rud == "off" else float(_rud)
# A road with a height limit under the rail bridge (a maxheight sign: Overture's vehicle-height access restriction, the
# "max_height_m" rule) is lowered for the limit itself, its height and RAIL_SIGN_MARGIN_M over it under the deck, by at
# most RAIL_UNDER_SIGNED_DROP_M (a bus, 3.3 m under the line over II/301 by Zdar nad Metuji, was 2 m short, 2026-11-12).
# BNE_RAIL_SIGNED_UNDER=off: the limit is not read.
RAIL_SIGNED_ON = os.environ.get("BNE_RAIL_SIGNED_UNDER", "on") != "off"
RAIL_SIGN_MARGIN_M = 0.25
RAIL_UNDER_SIGNED_DROP_M = 2.5
LIMIT_NEAR_M = 4.0          # m: a limit's range holds where the road crosses under the bridge when it passes this near
UNDER_FLAT_M = 12.0         # m either side of the crossing kept at the dip's full depth (under_dip)
UNDER_MAX_GRADE = 0.10      # a dip's ramp made steeper, up to this, to end inside its road part (under_dip)
UNDER_JOINT_FLAT_M = 12.0   # at a junction, every road takes the deepest dip within this of it ...
UNDER_JOINT_FADE_M = 20.0   # ... blended back to its own over this
# m: road ends this close are one node of the dip's network (underpass_offsets). At 0.5 m a trunk road whose end the map
# left 1.7 m short of its junction (Tonkin Highway at Morley Drive, Perth, GitHub #915) was not lowered with the
# junction's other roads, 6.1 m down for the underpass: more than snap_junctions takes (JUNCTION_MAX_M), so it stood
# as a 5 m step in 8 m (a 91 % grade) where it met them. Within a lane's width, as the junctions' own reach.
UNDER_NODE_M = float(os.environ.get("BNE_UNDER_NODE", "2.0"))
# A road going on through a junction with a lowered one (its middle there, not its end: the dip's network joins ends)
# takes its drop there and climbs back at this grade at most: a driveway kept its height across the road lowered under
# Hospental's bridge, a bank 1.8 m high over all its lanes (46.62053, 8.57108: a car flipped on it, 2026-12-29)
UNDER_THROUGH_GRADE = 0.08
# A dip never takes a road under the sea's surface (+ UNDER_SEA_M): the sea's WaterBlock tiles flood their whole square
# (seatiles.py), so on low ground by the sea or a tidal river the dug road lay under water (Perth's Mitchell and Kwinana
# Freeways by the Swan River, GitHub #515, #518: ground 1-3 m up, dug up to UNDER_MAX_DROP_M; rebuilt offline
# 2026-10-30, 363 and 703 points of road on dry ground dug to -6.0 m and -5.4 m, none after). Held at every point of the road, not only at the crossing: a crossing on a bank under UNDER_SEA_M
# dug its flat and ramps 2-4 m under the sea on the dry ground beside (#515's interchange, rebuilt offline 2026-10-30).
# The deck keeps less headroom there instead (as UNDER_MAX_DROP_M: rather a low bridge than a flooded road); a road
# already under that is not lowered. A polder's (under UNDER_POLDER_M) dips as before: the tiles split away from it.
UNDER_SEA_ON = os.environ.get("BNE_UNDER_SEA", "on") != "off"
UNDER_SEA_M = 0.5           # m over the sea surface (seatiles.SEA_E) a dip's floor stays (the tiles' curve: <= 0.17 m)
UNDER_POLDER_M = -1.0       # m: a road this far under the sea is behind dikes (the Netherlands' polders: 2-6 m under)
# Where the elevation is lidar, a deck (its ends' ground, as raised) standing less than this over the road crossing
# under it is not at deck height in the data: the lidar has the road's own ground there, and the road keeps it (the deck
# rises instead). Sassafras Way runs on level ground under Pittsburgh's 28th Street Bridge (Street View), the bridge's
# mapped end 0.4 m under it in the lidar; dug 8 m to clear that, its dip ran on through 28th Street and lowered Liberty
# Avenue 3 m into a walled trench (the user's report, 2026-10-29). (Not on the coarse models: no cutting there, BR-381.)
UNDER_LIDAR_ON = os.environ.get("BNE_UNDER_LIDAR", "on") != "off"
# A deck a source measured (roadz) is as high as measured over the road under it, not its ends' straight line, and the
# road under it needs only real headroom under it (UNDER_MEASURED_HEADROOM_M, not MIN_BRIDGE_HEADROOM_M's guess for an
# unmeasured deck): I-75 dipped 1.5 m under a measured overpass at Findlay, Ohio, flat in the photos, its deck 6.7 m
# over the road (about 5 m under its girders, the US interstate's 16 ft). Measured within UNDER_MEASURED_TOL_M of the
# ends' line or over it (lower is the ground under a removed deck, not a deck).
UNDER_MEASURED_ON = os.environ.get("BNE_UNDER_MEASURED", "on") != "off"
UNDER_CLIMB = os.environ.get("BNE_UNDER_CLIMB", "on") != "off"  # the deck as the dips see it climbs from its ends (under_deck_reach)
UNDER_MEASURED_HEADROOM_M = 4.5     # m: Europe's least on main roads; the game's tallest trucks are about 4 m
UNDER_MEASURED_TOL_M = 0.5
UNDER_LIDAR_DECK_M = roadsmod.AT_GRADE_M
# A road's ground where a deck crosses over it is read from beside the deck (deck_capped): the elevation under a deck is
# the deck, not the road. Lidar keeps some short decks as ground (Tartu mnt's two 18-21 m decks over Järve tee at Assaku,
# Estonia, 59.3788 N 24.8441 E: a 6 m hump 40 m long in the road under them) and fills a removed bridge's gap at about
# the deck's height (the A28 / I-84 cases above). Järve tee's plan climbed the hump, and the underpass dip, measured from
# it, lowered the road and the streets joined to it 5.5 m under their ground for 560 m (GitHub #685). Under a deck the
# road's samples are capped at the straight line between its ground UNDER_DECK_SIDE_M past the deck's sides, in its plan
# (plan_roads) and its underpass depth (_under_ground) alike: never raised (a real dip under a bridge stays). Not on the
# coarse models (their smeared embankments are wider than that: UNDER_RUN_*).
UNDER_DECK_ON = os.environ.get("BNE_UNDER_DECK_GROUND", "on") != "off"
UNDER_DECK_SIDE_M = 15.0    # m past a deck's side the road's ground is read (Assaku's hump: 6-13 m past its decks)
# ... and an overpass's abutment lift reads the road under the same way (bridge_lifts' half, _end_lift_raw): an
# elevation holding the deck over a cut read the motorway at the deck's height and asked 6.7-8.5 m (GitHub #1077, #1086)
LIFT_UNDER_BESIDE = os.environ.get("BNE_LIFT_UNDER_BESIDE", "on") != "off"
# A walkway bridge is not a road, so it never becomes a deck. The elevation still has it: a footbridge across a
# motorway cut is a ridge of ground in the carriageway (a catwalk over I-87 at Lake George, GitHub #802). Its span
# caps the road under it the same way a road deck does, and nothing else (no ramp, no abutment).
WALK_SPAN_CLASSES = {"footway", "path", "pedestrian", "cycleway", "bridleway", "steps"}
WALK_SPAN_HALF_M = 4.0      # m: the walkway, wide enough that the side read covers the ridge the elevation leaves
# Bridges in the elevation itself (GitHub #1098): a surface model (Copernicus GLO-30, outside the lidar areas) holds
# decks, pylons and cables as ground, and some lidar models fill a removed deck's gap at about its height. Under the Pont
# de Normandie's south approach (49.427 N 0.2747 E) the tiles hold a 60-150 m ridge exactly under the deck over ~8 m of
# marsh, and the terrain block copied it: a sheer 100 m wall under the deck. A deck spans OVER low ground, so the real
# ground under one is never a ridge along it reaching toward it. Under every mapped deck (road, rail, walkway span),
# stations every DECK_GROUND_STEP_M: where the elevation on its centre line stands over the higher of the two sides
# (DECK_GROUND_FIX_M past its edges, along the normal and along lines turned DECK_GROUND_DIRS_DEG from it: an embankment
# crossing under the deck lies along one of them, both its samples on it), by DECK_GROUND_T0_M (none) to _T1_M (all),
# the ground between the two sides' feet (each side's profile out to DECK_GROUND_OFFS_M past the edge, to where it
# falls no more steeply than DECK_GROUND_SLOPE: a smeared ridge's flanks are the ridge) is lowered to the line between
# them, never raised. Samples inside another deck (a twin carriageway's, DECK_GROUND_MASK_M round it) are left out. The
# planner's own elevation (self.elev: the roads' profiles) and the ground it grades (apply: terrain blocks, the near far
# tiles, road tiles, the physics ground the decks' piers stand on) both read it. Rust: earthfast deckground.rs.
DECK_GROUND_ON = os.environ.get("BNE_DECK_GROUND", "on") != "off"
DECK_GROUND_STEP_M = 6.0
DECK_GROUND_OFFS_M = (3.0, 6.0, 9.0, 12.0, 15.0, 19.0, 23.0, 28.0, 34.0, 41.0, 49.0, 58.0, 68.0, 80.0, 94.0, 110.0,
                      128.0, 148.0)     # m past a deck's edge each side's profile is read (a pylon's cone: ~140 m)
DECK_GROUND_FIX_M = (15.0, 25.0, 36.0)  # m past the edge of the trigger's samples (each side the first not in a deck)
DECK_GROUND_DIRS_DEG = (0.0, 35.0, -35.0, 60.0, -60.0)
DECK_GROUND_SLOPE = 0.15                # m/m: a side's profile has reached its foot where it falls no more than this
DECK_GROUND_T0_M = 2.0                  # m of rise over the sides (median of 3 stations): no correction ...
DECK_GROUND_T1_M = 4.0                  # ... the whole correction (Copernicus' noise is ~1-2 m)
DECK_GROUND_MASK_M = 1.5                # m round another deck's footprint its side samples are left out
DECK_GROUND_BLEND_M = 4.0               # m past the feet the lowering fades out
DECK_GROUND_END_M = 3.0                 # m past a deck's ends (onto its approaches) the lowering fades out
DECK_GROUND_REACH_M = 160.0             # m from a deck's centre line no sample goes (the cells read round a point)
# ... but never at a deck's end on the ground (an abutment: no other deck goes on from it): there the ridge along the deck
# is the approach's own fill, which a short overpass stands on. Lowered to the line between the sides, I-405's
# northbound decks over a street at 34.0492 N 118.4486 W (27 m, lidar: level at 88 m) had their abutment ends read 5 m
# low: a 21 % climb on the deck and a 5 m drop off the end of the fill into it ("ledges at the end of overpasses on the
# 405", Discord 2026-11-06; bumpscan / deckprobe3d 2026-11-12). The lowering fades in over DECK_GROUND_ABUT_M from such
# an end (deck_ground_abut_taper); joints between decks (a viaduct in parts) are lowered as before.
DECK_GROUND_ABUT_M = float(os.environ.get("BNE_DECK_GROUND_ABUT", "10"))
DECK_GROUND_JOINT_M = 3.0               # m from a deck's end to another deck's line: a joint, not an abutment
DECK_GROUND_RETRY_S = 20.0             # s a correction made while something it read failed is used before it is made again
DECK_GROUND_KEPT = 8192                # decks' corrections a planner keeps (_deck_patches; most are None)
DECK_GROUND_PACKS_KEPT = 256            # cell sets' corrected decks kept (_deck_pack_cells)
PORTAL_DECKS_KEPT = 256                 # cells' corrected decks a planner keeps for tunnel portals (_portal_cell_decks)
UNDER_DECK_MAX_M = 30.0     # m along the road a deck covers at most either side of the crossing (an oblique one)
UNDER_DECK_PAD_M = 3.0 * SIGMA_MAJOR_M + PROFILE_STEP + UNDER_DECK_SIDE_M + UNDER_DECK_MAX_M    # m round a cell: the
                            # farthest its plans' samples reach past its box (their extensions), and a deck's window
# m around a cell's plans whose roads and spans its dips are solved on: the farthest a dip or a loose end reaches
# (underpass_offsets: flat + the longest ramp, a junction's share) and a span's length; every cell sees the same
UNDER_NEAR_M = 4 * VERTEX_STEP  # m past a cell's box its plans' dips are made (to their pieces' cut ends there)
UNDER_REACH_M = UNDER_FLAT_M + UNDER_MAX_DROP_M * math.pi / UNDER_GRADE + 2 * UNDER_JOINT_FLAT_M \
    + UNDER_JOINT_FADE_M + 10.0
# ... and under any other short overpass, by what its ramps could not raise it (BR-381 near Pouso Alegre: a local
# road's bridge whose ramps the frontage roads at both ends held down sat ~1 m over the motorway; the 30 m elevation
# data has no cutting under it, and the AI car drove into its abutment wall, 2026-10-25)
UNDER_ANY_ON = os.environ.get("BNE_UNDERPASS_ANY", "on") != "off"
# A single-span bridge and the roads under it solved as one height problem (crossings.py; BNE_INTERCHANGE=1, off by
# default): its ends raised, or the roads under it lowered, whichever costs less, from the ground they can be trusted
# for (not lidar's fill under the deck, not an abutment on its slope). Replaces the dip, its lidar exception and the
# ramps for those bridges (a motorway's too); the rules above decide for every other.
import crossings as _xs
import structures as _st
import carriageways as _cw
CW_ON = _xs.ON and os.environ.get("BNE_CARRIAGEWAYS", "on") != "off"          # carriageways.py: a motorway's roads and decks as one profile (with BNE_INTERCHANGE)
CW_MAX_M = 8000.0       # m: a carriageway chain is cut here (a branch point or a loose end comes long before)
CW_HEADROOM_M = roadsmod.MIN_BRIDGE_HEADROOM_M + roadsmod.BRIDGE_HEADROOM_MARGIN_M   # m of headroom the carriageways
                        # keep over one another, the roads and the tracks under them (+ the deck's depth): the decks' own
                        # (roads.deck_road_clear), so their girders clear what they span
CW_NONFAM_HI = False    # other roads' decks over a carriageway bound it: off (their decks rise over it as before; from their
                        # ends' ground a deck read low and dipped the Mitchell Freeway ~1 m under each street bridge)
CW_MIN_SIN = 0.3        # two carriageways crossing at a flatter angle are not a grade separation (lines along each other)
CW_STACK_SIN = 0.03      # decks at different levels crossing more steeply than this (2 degrees) are separated
CW_OVERLAP_MAX_M = 120.0  # m either side of a crossing two decks' clearance is held along at most
CW_OVERLAP_STEP_M = 12.0  # m between the points two overlapping decks' clearance is held at


def _merge_span_chains(parts):
    """parts [(line (k, 2+), fixed, rail)] with every simple chain of them joined into one line: parts of the same
    (fixed, rail) whose ends meet within UNDER_CHAIN_JOIN_M at a node no other part's end reaches. Pure."""
    f64 = np.float64
    n = len(parts)
    if n < 2:
        return list(parts)
    ends = np.array([[np.asarray(b, f64)[0, :2], np.asarray(b, f64)[-1, :2]] for b, _f, _r in parts]).reshape(-1, 2)
    d = dnp.hypot(ends[:, None, 0] - ends[None, :, 0], ends[:, None, 1] - ends[None, :, 1])
    near = d < UNDER_CHAIN_JOIN_M
    np.fill_diagonal(near, False)
    link = {}                               # end index (2 * part + 0 / 1) -> the other part's end joined there
    for e in range(2 * n):
        others = np.flatnonzero(near[e])
        if len(others) == 1 and others[0] // 2 != e // 2:
            o = int(others[0])
            if parts[e // 2][1:] == parts[o // 2][1:] and np.flatnonzero(near[o]).tolist() == [e]:
                link[e] = o
    out, used = [], set()
    for start in range(n):
        if start in used:
            continue
        # walk back to the chain's first part (or round a ring once)
        p, e_in = start, 0
        seen = {start}
        while 2 * p + e_in in link:
            o = link[2 * p + e_in]
            q = o // 2
            if q in seen:
                break
            seen.add(q)
            p, e_in = q, 1 - (o % 2)
        # and forward from it, joining
        line = np.asarray(parts[p][0], f64)
        if e_in == 1:
            line = line[::-1]
        used.add(p)
        e_out = 2 * p + (1 - e_in)
        while e_out in link:
            o = link[e_out]
            q = o // 2
            if q in used:
                break
            nxt = np.asarray(parts[q][0], f64)
            nxt = nxt if o % 2 == 0 else nxt[::-1]
            w = min(line.shape[1], nxt.shape[1])
            line = np.concatenate([line[:, :w], nxt[1:, :w]])
            used.add(q)
            e_out = 2 * q + (1 - o % 2)
        out.append((line, parts[p][1], parts[p][2]))
    return out


def _cw_level(q):
    """A carriageway part's level (its OSM layer; 1 for a bridge without one, 0 on the ground)."""
    return float(q[5]) if len(q) > 5 else (1.0 if q[2] else 0.0)


def _cw_half(q):
    return float(q[6]) if len(q) > 6 else 5.0
CW_MAX_DIG_M = 2.5      # m a carriageway is lowered at most under another road's deck (the deck is low for the rest)
CW_UNDER_M = 10.0       # m from a deck's line the ground under it is not trusted, rising to trusted at twice that
CW_MARGIN_M = 1200.0    # m past its home cell a cluster's chains reach (the farthest barely move the cell's)
CW_CLUSTER_M = 30000.0  # m of carriageways solved together at most (the far ones barely move the near)
XS_ON = _xs.ON

XS_FIXED_GRADE = 0.03   # a solved motorway's or trunk's ramps rise at this (_lift_approaches)
XS_FLOOR_M = 150.0      # m round a solved crossing no road is dug under its target (_lower_underpasses)
# ... but on coarse elevation (dem.coarse_at: the 30 m global model) a street's dip stays on the street: an overpass's
# embankments are smeared away there and its ramps, held down by the streets beside them, leave the whole clearance to
# the road under; spread along every street joined to it (underpass_offsets: by distance, at half grade), the 7.2 m dip
# under Ташкентская улица's bridge sank Демократическая улица and the streets round it 4-6 m for ~200 m while the ground
# between them stayed: walled trenches, humps of untouched ground between the streets and side roads standing as walls
# (Samara, 2026-11-02; the same trench Perm's rail bridge dug, GitHub #414, where railways.py now raises the track).
# There the dip runs along the street's own pieces (street_runs: carried on through every node where only its next
# piece joins it) and is back up by its junctions at up to UNDER_MAX_GRADE, as deep as fits: rather a lower bridge than
# a sunken neighbourhood (Samara: 3.2-3.8 m under the girders, 6-7 m before). A motorway's or trunk's dip (no
# junctions at grade: APPROACH_SKIP) spreads as before, and so does one whose street has room for less than
# UNDER_RUN_MIN_M (a junction right by the bridge is part of the underpass) or is a ring.
UNDER_RUN_ON = os.environ.get("BNE_UNDERPASS_RUN", "on") != "off"
# A short overpass mapped as several parts end to end (a 3 m stub split off at its end, two ways meeting mid-span) is one
# span for the underpass: each part had another joined to it, so none was a single span and the road under kept its
# ground: the M1's bridges near Dundalk 3.3-4 m over the motorway (GitHub #960), an overpass at the trunk's height by
# Orte (#967). Parts joined at a node where only they meet (no branch), the same road or rail kind, are one line here.
UNDER_CHAIN_ON = os.environ.get("BNE_UNDERPASS_CHAIN", "on") != "off"
UNDER_CHAIN_JOIN_M = 0.75
UNDER_COVER_M = 0.75       # m: a bridge piece within this of a longer one's line all along is a copy of part of it
UNDER_CHAIN_MAX_M = UNDER_MAX_BRIDGE_M   # m: such a chain spans this at most (Orte's two parts, 194 m: their dip, 8 m
                            # deep, ran into the trunk's next structure as a 3 m step in 12 m; left as it was)
UNDER_STUB_M = 2 * APPROACH_MIN_CROSS_M     # m: a part this short (the carriageways' fork a deck ends on, 3 m stubs on the
                                            # M1's) joined to a span leaves it a single span
FORK_BESIDE_M = 40.0        # m: a bridge's other carriageway this near crosses the same roads, dug out for either (_none_dips)
UNDER_RUN_MIN_M = 2.0
ABUT_UNDER_GRADE = 0.08     # past a road's abutment end, over the deck, its ground falls at this grade (grade_points)
ABUT_NEAR_M = 14.0          # m from the bridge end the road is checked ...
ABUT_FAR_M = 40.0           # ... against its grade from ABUT_NEAR_M to this far
ABUT_STEEP = 0.15           # a fall this much steeper than that grade, near the end: the valley's side, not the road
ABUT_CLIMB = 0.1            # a climb onto a bridge steeper than this is no grade to carry on over level ground
BANK_FAR_M = 60.0           # m past a tram bridge's end its ground is read, past the slope's top (banks.rs TRAM_REACH_M)
ABUT_MIN_M = 0.3            # m: a smaller fill at the end is left out
ABUT_MAX_M = 8.0            # m filled at most
# A fast road near a deck end reads its own line across the elevation's gap (ski ramps, 2026-11-17): at each landing
# (the free end of a motorway's or trunk's deck) its approach, the ground parts of the deck's class joined end to end
# from it (_landing_chain: the road a car drives off the deck on, whatever its pieces, bends included), on the map's
# own lines (the features' rings as mapped, before any cell's lane placement: the same copy whoever asks), and one line,
# the grade of the ground read along that approach (gap_line); every sample of any plan within FAST_GAP_ON_M of the
# approach and nearer one of its parts than any other ground road's line, within the line's reach, is filled up to it
# (gap_apply), up to FAST_GAP_MAX_M: one height per point whichever part (a lane section's stub between the road and
# the deck, the road ending short of it, a lane section's placed copy), extension or cell has it, and nothing for the
# other carriageway beside it (Codex, rounds 2 to 4). The A20's lidar opening under a track
# bridge near Rostock is 10 m deep and wider than the mapped bridge: filled 8 m at most, both ends stood 2 m low and
# the 16-19 m decks joined them at 13-20 % (5.35 g); the A7 over the B 27 at Thulba ran 1.2 m into its hole 4 m short of
# its deck (a 9 % deck, 1.5 g). BNE_FAST_GAP=on.
FAST_GAP = os.environ.get("BNE_FAST_GAP", "off") == "on"
FAST_GAP_CLASSES = ("motorway", "trunk")
FAST_GAP_ON_M = 3.0         # m off a landing's approach line a sample of no known road is on it at most ...
FAST_GAP_ID_M = 12.0        # ... and one of its own roads' (a lane placement's shift: left_of on a four-lane road),
FAST_GAP_BACK_M = 1.0       # never more than this behind the deck's end (the bridge's other bank)
FAST_GAP_START_M = 6.0      # m from a deck end the first part of its approach may start (heading on, FAST_GAP_COS)
FAST_GAP_LINK_M = 3.0       # m from a part's far end the next may start (a lane section's joint offset 2 m sideways)
FAST_GAP_COS = 0.707        # (within 45 degrees)
FAST_GAP_CHAIN_M = 250.0    # m of approach followed: past the line's reach and any part's extensions into it
FAST_GAP_JOIN_M = 0.75      # m: a deck end this near another deck's, which goes on from it, is a joint, no landing
FAST_GAP_MAX_M = 15.0       # m filled at most
FAST_GAP_FAR_M = 60.0       # m of ground read back from the deck's end for the road's grade ...
FAST_GAP_LOW_M = 0.5        # ... without what lies this far under it (the elevation's opening)
FAST_GAP_FITS = 4
# A track crossing a road at grade (or running along the street, Fells Point's Thames Street) has its bed flushed RAIL_TOP_M
# (~0.55 m) under the road's surface (railways._flush), and the bed's plan, whose ballast top never gives way, pulled the
# road's own ground down toward it: a 0.3-0.7 m pothole across the road at every level crossing, a 30 cm step along
# Fells Point's streets (bumpscan, 2026-11-12: 97 crossings in Fells Point, a mean 0.19 m off the road's line). The bed's
# plan is cut out of the road's carriageway and its own half width round it (rail_yield_pieces): the road alone grades
# its surface there, and the track's mesh is flushed with that surface anyway (railways.tile_mesh).
RAIL_YIELD_ON = os.environ.get("BNE_RAIL_YIELD", "on") != "off"
RAIL_YIELD_PAD_M = 0.5      # m past the road's carriageway + the bed plan's half width (its core's round end) the bed stops
RAIL_YIELD_SKIP = {"motorway", "trunk"}     # classes a bed never yields to
RAIL_YIELD_STEP_M = 2.0    # m between the cut bed line's points (the cut lands within this of where it should)
# A rail bed coupled to the roads beside it (railroadseam.couple) allowing the ground's own slope between them (the road
# revamp; the user's reports r61 / r62 / r80, 2026-11-17): couple asks the room between a road's band and the bed's for
# SEAM_SLOPE : 1 of height difference, and a road up the hillside beside the track, 10 m higher 35 m away on the
# natural slope, stood the bed 3.2 m over its ground for 140 m along Schleiden's Oleftalbahn (Poensgenstrasse: the
# street, the parking and the track at grade there, the DEM and Street View agree); the E6 / Fv761 ramps at Vist
# (Trondelag) stood the Nordlandsbanen's bed 3.3-4.9 m up for 130 m by its bridge (real: at the fields' level). The
# drawn track (railprofile's bed on the DEM) lay buried in the mound. The ground's own difference past what the room
# allows is taken off a road's height for the band (seam_on_ground, earthfast.rail_seam_couple_ground), while whether a
# road crosses on a bridge is still told by its own height; within it, and what grading made of a road (a cut, a fill),
# moves the bed as before. BNE_RAIL_SEAM_NATURAL=on (named anew after the separation test changed: plans kept under the
# earlier BNE_RAIL_SEAM_DEM are never read for it); off by default until reviewed in game (the Revamped roads set).
RAIL_SEAM_NATURAL = os.environ.get("BNE_RAIL_SEAM_NATURAL", "off") == "on"
SEAMS_ON = os.environ.get("BNE_SEAMS", "on") != "off"
SEAM_MIN_M = 0.05          # m: a carriageway road's abutment end this far off its deck's end is pulled back to it
SEAM_GRADE = 0.03           # ... eased out along the road at this grade (XS_FIXED_GRADE's: a freeway's ramp) ...
SEAM_RUN_MIN_M = 24.0       # ... over at least this ...
SEAM_RUN_MAX_M = 80.0       # ... and at most this
SEAM_SIDE_M = 3.0           # m: a road's end this close to a pinned end meets the same abutment: it goes down from it
SEAM_SIDE_GRADE = 0.10      # ... at this grade (a street off a freeway's bridge end), over SEAM_SIDE_RUN_M at least ...
SEAM_SIDE_RUN_M = (12.0, 40.0)
SEAM_MOUTH_M = 12.0         # m a street off a deck's abutment keeps the abutment's height: the junction's wedge of the deck's
                            # level (a wider mouth than the carriageway's own) stands over the street's road no lower than this
SEAM_MOUTH_GRADE = 0.08     # ... and goes back to its own profile at this grade
SEAM_DECK_GRADE = 0.05      # a single span between two abutments is not tilted more than this by the ground at its ends: the
                            # rest of their difference is shared between the two approaches (_grade_match; at 1 % a long
                            # bridge on a real slope had its ends moved 1.8 m off the road's, GitHub #1374) ...
SEAM_MATCH_MAX_M = 4.0      # ... at most this each (bad data: rather a steep deck)
SEAM_FILLED_ON = os.environ.get("BNE_SEAM_FILLED", "on") != "off"   # (_grade_match reads each end as filled: fill_abutment)
# BNE_DECK_STRUCT=abut (road revamp RS S2b part 2a, structures.ABUT): the decks of one structure side by side share one
# abutment height at each common end (earthfast.structure_abutments; _struct_end, _pin_struct_ends). Off: never read.
STRUCT_ST_ALONE, STRUCT_ST_SHARED, STRUCT_ST_JOINT = 0, 1, 5    # (abutments.rs ST_*)
STRUCT_GROUP_MAX = 8        # ends in one end group at most (abutments.rs GROUP_MAX)
STRUCT_COPY_PAD_M = 60.0    # m round a deck's line its cells are read in (each cell's copy of it: the lanes placed per
                            # cell move a wide deck metres, and copies' spans differ by tens of metres)
STRUCT_RAISED_M = 0.05      # m: a plan end this far over its own ground estimate was raised: never lowered to share
STRUCT_NEAR_M = 110.0       # m round an end group's ends the decks are taken from (each end's reach, structures.halo's
                            # 73 m, plus the widest deck's half width and its end's margin)
STRUCT_SEAM_GRADE = 0.01    # an approach's end moved to its structure's height is eased out at this grade at most ...
STRUCT_SEAM_K = 15.0        # ... and a vertical curve of this K (m per 1 % of grade change) at least ...
STRUCT_SEAM_RUN_M = (24.0, 120.0)   # ... over this (within its plan; a move needing more is left)


def median_profile(z, step, width):
    """The running median of a profile sampled every `step` m over `width` m (the window shrunk evenly near the ends, so
    an end keeps its height). Pure."""
    import fast
    half = int(round(width / 2.0 / step))
    if half < 1 or len(z) < 3:
        return np.asarray(z, np.float64)
    fast.require(71, "median_profile")
    return fast._ef.median_profile(np.ascontiguousarray(z, np.float64), half)


def smooth_profile(z, step, sigma):
    """Gaussian smoothing of a profile sampled every `step` m (turned about its end points past the ends: the ends keep
    their heights, so the parts of a road split at a junction meet at one height). Pure."""
    import fast
    fast.require(69, "smooth_profile")      # the Rust loop (~7000 roads a 9-tile set)
    return fast._ef.smooth_profile(np.ascontiguousarray(z, np.float64), float(step), float(sigma))


def resample(xy, step):
    """Points every `step` m along a polyline (xy (k, 2)), the last point kept, and their arc lengths."""
    import fast
    if not len(xy):
        return xy[:1].copy(), np.zeros(1)
    fast.require(0, "resample")
    return fast._ef.resample(np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2]), float(step))


def raceway_surface(frame, elev, xy, hw, sigma=None):
    """(line (k, 2) every RACEWAY_STEP_M, its stations (k,), offsets across (nt,), surface (k, nt) m) of one raceway
    segment xy (half width hw, its margin in): RACEWAY_* above. None for a line under 2 points."""
    sigma = RACEWAY_SIGMA_M if sigma is None else float(sigma)
    xy = np.asarray(xy, np.float64)[:, :2]
    line, st = resample(xy, RACEWAY_STEP_M)
    k = len(line)
    if k < 2 or st[-1] <= 0.0:
        return None
    step = float(st[-1]) / (k - 1) if k > 1 else RACEWAY_STEP_M
    m = max(1, int(math.ceil(RACEWAY_EXTEND * sigma / RACEWAY_STEP_M)))
    closed = k > 3 and math.hypot(*(line[0] - line[-1])) < 1.0
    if closed and k > 2 * m + 2:
        head, tail = line[-1 - m:-1], line[1:m + 1]
    else:
        def unit(v):
            return v / max(math.hypot(*v), 1e-9)
        t0, t1 = unit(line[0] - line[1]), unit(line[-1] - line[-2])
        d = step * np.arange(1, m + 1)[:, None]
        head, tail = (line[0] + t0 * d)[::-1], line[-1] + t1 * d
    full = np.concatenate([head, line, tail])
    tan = np.gradient(full, axis=0)
    tan /= np.maximum(dnp.hypot(tan[:, 0], tan[:, 1]), 1e-9)[:, None]
    nor = np.stack([-tan[:, 1], tan[:, 0]], axis=1)             # (left)
    nt = int(math.ceil(2.0 * hw / RACEWAY_ACROSS_M)) + 1
    offs = np.linspace(-hw, hw, nt)
    pts = full[:, None, :] + offs[None, :, None] * nor[:, None, :]
    la, lo, _ = frame.enu_to_geodetic(pts[..., 0].ravel(), pts[..., 1].ravel(), 0.0)
    z = np.asarray(elev(la, lo), np.float64).reshape(len(full), nt)
    zs = np.stack([smooth_profile(z[:, j], step, sigma) for j in range(nt)], axis=1)
    return line, np.arange(k) * step, offs, zs[len(head):len(head) + k]


def raceway_ground(e, n, base, zones, margin=None, joins=None, blend=0.0):
    """base (the ground at points e, n) as the raceways' smoothed surfaces (zones: [(line, stations, offsets, surface)]
    from raceway_surface): each point by its nearest zone it lies on (station on the segment, offset within), all of
    it on the carriageway, fading out over margin (UNGRADED_MARGIN_M) to base at its edge. A point on none keeps base.
    joins (BNE_RACEWAY_DIG, racedig.ON): per zone the joins where it gives way [(zone, x, y[, lo, hi])]
    (raceway_dominance; lo, hi: the zone's stations the join holds over, when it is a window of a longer line);
    round each join the zone giving way is laid first, eased to the other's surface at that band's edge over blend m
    on its own side, every zone elsewhere by the nearest line over it (a raceway's carriageway never rewritten by one
    joining it: the user's Atlanta reports 65 / 70, 2026-11-17), and (surface, covered: the points on a zone) is
    returned. earthfast racejoin (Rust; joins None: the numpy rule it replaced, bit for bit)."""
    margin = UNGRADED_MARGIN_M if margin is None else float(margin)
    e = np.ascontiguousarray(e, np.float64).ravel()
    n = np.ascontiguousarray(n, np.float64).ravel()
    base = np.ascontiguousarray(base, np.float64).ravel()
    if not len(e) or not zones:
        out = np.array(base, np.float64, copy=True)
        return (out, np.zeros(len(e), bool)) if joins is not None else out
    import fast
    fast.require(440, "raceway_ground")
    zs = [(np.ascontiguousarray(line, np.float64), np.ascontiguousarray(corr, np.float64), float(st[1] - st[0]),
           float(st[-1]), float(offs[0]), float(offs[1] - offs[0]), float(offs[-1])) for line, st, offs, corr in zones]
    if joins is None:
        return np.asarray(fast._ef.raceway_ground(e, n, base, zs, margin)[0], np.float64)
    jj = [[(int(j[0]), float(j[1]), float(j[2]), float(j[3]) if len(j) > 3 else math.nan,
            float(j[4]) if len(j) > 4 else math.nan) for j in js] for js in joins]
    out, cov = fast._ef.raceway_ground(e, n, base, zs, margin, jj, float(blend))
    return np.asarray(out, np.float64), np.asarray(cov, bool)


def raceway_dominance(lines):
    """Per raceway line [(line (k, 2), its band's half width)] its joins [(the line it gives way to, x, y of its end
    there)], each from the two lines alone: one end of it on the other's band where the other passes through, or both
    end there without going on from each other and the other is wider (longer at equal widths): earthfast
    racejoin.dominance."""
    if not lines:
        return []
    import fast
    fast.require(440, "raceway_dominance")
    return [list(d) for d in fast._ef.raceway_dominance(
        [(np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2]), float(hw)) for xy, hw in lines])]


class Plan:
    """One road's grading: vertices (n, 2) in the frame's ENU metres, their target heights, core half width; abut: does
    it lead onto a bridge at its (first, last) vertex (grade_points). mouth, only while a cell's roads are planned and
    where set: is its (first, last) vertex the portal of a tunnel whose road was cut into the hill (_Junctions)."""
    __slots__ = ("xy", "z", "half", "bbox", "abut", "cut", "road_half", "rid", "rank", "max_wall", "bank", "steep",
                 "widen", "open_tunnel", "tunnel_ramp", "tunnel_mouth", "surface_width", "mouth")

    def __init__(self, xy, z, half, abut=(False, False), cut=None, road_half=None):
        self.xy, self.z, self.half, self.abut = xy, z, float(half), (bool(abut[0]), bool(abut[1]))
        # (n - 1, 6) per segment, NaN where none: a cutting's wall offset from the centre line, its top's height and
        # the top's offset, on the left, then the right (_add_cuts)
        self.cut = cut
        self.road_half = float(road_half) if road_half is not None else float(half)    # the carriageway's half width
        self.rid = -1           # the road (map feature) it is part of: _plan_cell (each cell plans its own stretch of it)
        self.rank = -1          # grade_rank of its road: a lower one gives way over a higher one's core (-1: no road)
        self.max_wall = WALL_MAX_H_M    # its cuttings' walls at most this tall (wall_max_h)
        self.bank = None                # (n,) its cross slope (m per m toward its left: a banked curve, bank) or None
        self.steep = False              # a mountain pass road's: steep sides (STEEP_RUN, roads._mountain_roads)
        self.tunnel_ramp = False        # a tunnel's open section, a portal's ramp too: kept clear (_plan_flags)
        self.open_tunnel = False        # a tunnel part's open section: a lower road crossing it eases onto it (_plan_flags)
        self.tunnel_mouth = False       # a tunnel's floor from a mouth inwards: no side ease round it (_plan_flags)
        self.surface_width = False       # width sampled on a welded pavement outline
        self.widen = None               # (n,) m its core and carriageway are wider each side there (hairpin_cores) or None
        pad = half + T_MAX
        self.bbox = (xy[:, 0].min() - pad, xy[:, 1].min() - pad, xy[:, 0].max() + pad, xy[:, 1].max() + pad)


def clip_polyline(xy, box):
    """The runs (each (k, 2), k >= 2) of polyline xy (k, 2) inside box (x0, y0, x1, y1), segments cut at its edges
    (Liang-Barsky). Pure."""
    x0, y0, x1, y1 = box
    runs, cur = [], None
    for i in range(len(xy) - 1):
        px, py = float(xy[i, 0]), float(xy[i, 1])
        dx, dy = float(xy[i + 1, 0]) - px, float(xy[i + 1, 1]) - py
        ta, tb, ok = 0.0, 1.0, True
        for p, q in ((-dx, px - x0), (dx, x1 - px), (-dy, py - y0), (dy, y1 - py)):
            if p == 0.0:
                if q < 0.0:
                    ok = False
                    break
                continue
            r = q / p
            if p < 0.0:
                if r > tb:
                    ok = False
                    break
                ta = max(ta, r)
            else:
                if r < ta:
                    ok = False
                    break
                tb = min(tb, r)
        if not ok or tb <= ta:
            if cur is not None:
                runs.append(cur)
                cur = None
            continue
        a = (px + dx * ta, py + dy * ta) if ta > 0.0 else (px, py)
        b = (px + dx * tb, py + dy * tb) if tb < 1.0 else (float(xy[i + 1, 0]), float(xy[i + 1, 1]))
        if cur is not None and ta == 0.0:
            cur.append(b)
        else:
            if cur is not None:
                runs.append(cur)
            cur = [a, b]
        if tb < 1.0:
            runs.append(cur)
            cur = None
    if cur is not None:
        runs.append(cur)
    return [np.array(r, np.float64) for r in runs if len(r) >= 2]


def plan_road(frame, lonlat, spec, elev):
    """The Plan of one road part (lonlat (k, 2)); elev(lat, lon) -> m at PROFILE_ZOOM. Pure given elev."""
    return plan_roads(frame, [(lonlat, spec)], elev)[0]


def _normals(xy):
    """Unit normals (k, 2) of a polyline's points (the direction from the neighbours). Pure."""
    xy = np.asarray(xy, np.float64)[:, :2]
    if len(xy) < 2:
        return np.zeros((len(xy), 2))
    d = np.gradient(xy, axis=0)
    ln = np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-9)
    return np.stack([-d[:, 1] / ln, d[:, 0] / ln], axis=1)


_STENCILS = {}


def _stencil(r, sigma):
    """(offsets (19, 2) m, weights summing to 1): hexagonal rings out to r (the centre, 6 at r / 2, 12 at r), Gaussian
    weights of sigma."""
    got = _STENCILS.get((r, sigma))
    if got is None:
        pts = [(0.0, 0.0)]
        for ring, n in ((0.5, 6), (1.0, 12)):
            pts += [(r * ring * dmath.cos(2 * math.pi * i / n), r * ring * dmath.sin(2 * math.pi * i / n)) for i in range(n)]
        off = np.array(pts, np.float64)
        w = dnp.exp(-0.5 * dnp.sq(dnp.hypot(off[:, 0], off[:, 1]) / sigma))
        got = _STENCILS[(r, sigma)] = (off, w / w.sum())
    return got


def field_heights(frame, elev, xy, r, sigma):
    """elev's Gaussian-weighted mean over the _stencil(r, sigma) around each point xy (n, 2) in the frame: one call."""
    off, wts = _stencil(r, sigma)
    xy = np.asarray(xy, np.float64).reshape(-1, 2)
    cloud = (xy[None, :, :] + off[:, None, :]).reshape(-1, 2)
    la, lo, _ = frame.enu_to_geodetic(cloud[:, 0], cloud[:, 1], 0.0)
    z = np.asarray(elev(la, lo), np.float64).reshape(len(off), -1)
    return (wts[:, None] * z).sum(axis=0)


def older_than_ground(o, z):
    """Is a measured approach o (m, NaN where not measured) older than the ground z at the same samples? The survey is
    asked for the embankment our elevation smooths away, so it stands over that ground or on it; one lying
    OBS_OLD_UNDER_M or more under it (its median station) was flown before the ramp was built. A few low stations (the
    abutment's slope, a dropout) leave it standing."""
    ok = np.isfinite(o) & np.isfinite(z)
    return bool(ok.any()) and float(np.median(z[ok] - o[ok])) >= OBS_OLD_UNDER_M


def plan_roads(frame, parts, elev, abut=None, ext=None, pins=None, cuts=True, coarse=False, obs=None, decks=None,
               rings=None, landings=None, part_ids=None, ext_ids=None, bank_through=None, rough=None, elev_decks=None,
               benches=False, bench_z=False):
    """plan_road for many (lonlat, spec) parts with one elev call (its cost is per call); abut: per part (start, end)
    flags, the ends leading onto a bridge (fill_abutment), and after them, where known, whether the lines it goes on in
    before and after end where one leads onto a bridge, in any cell (_ext_abut; without them: looked for among the parts'
    own ends in abut); ext: per part (before, after), the lines (k, 2) in the frame
    from its start / end outward along the part the road goes on in (Grader._extensions), or None: their ground is in
    the part's profile smoothing; pins: per part (start, end) heights its ends are held at, or None (Grader._pins: a
    road ending on a more smoothed one meets it at its height); obs(xy (m, 2), spec) -> measured heights (m,) of a
    part's samples (NaN where none) or None: they stand in for the DEM's (roadz.py, on coarse elevation: Grader._obs);
    decks: [(line (k, 2) in the frame, half width)] crossing over the roads, their ground read beside them
    (deck_capped; not on coarse elevation); rings: per part, True for a mapped roundabout's ring (roads.is_ring: not
    banked, RING_LEVEL_ON); landings: the fast roads' deck ends round the parts [(approach line (k, 2) from the deck
    end on, class, its parts' lines, the other ground roads' lines round it, its parts' feature ids, the deck's
    direction out (2,))] in the frame
    (FAST_GAP: gap_line, gap_apply), or None; part_ids, ext_ids: the features of the parts and of their extensions (per
    part (before, after), None unknown), whose samples a landing then takes by their road (gap_apply); bank_through(xy
    (2,)) -> bool (BNE_ROADSHAPE=decks: Grader._deck_end_simple): a banked road's end onto a bridge whose deck banks
    with it (a simple structure's, roadshape) keeps its curve's context and is not faded level there; elev_decks: the
    elevation with the bridges it holds, where elev has them taken out (_slope_ends: the next bridge's height is the
    road's); benches: the elevation shows the real roads (lidar, not the coarse global model): the country roads' cross
    slopes are read off it (BNE_RURAL_BANK, bench_lean; False: RURAL_CURVE_SHARE of the design rule's lean stands in);
    bench_z: the paved roads' heights are read on the real carriageway in it (ROAD_BENCH_ON, _bench_read), "plans": and
    the main roads' cross slopes (ROAD_LEAN; not needed for a pin's height). Pure given elev, obs and
    bank_through."""
    if not parts:
        return []
    ll = np.concatenate([lonlat for lonlat, _ in parts])
    E, N, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
    onto_xy = np.zeros((0, 2))          # the part ends leading onto a bridge (fill_abutment's)
    if abut is not None and ABUT_FILL_ON:
        last = np.cumsum([len(lonlat) for lonlat, _ in parts]) - 1
        onto_xy = np.array([(E[i], N[i]) for j, (lonlat, _) in enumerate(parts) if len(lonlat)
                            for at_end, i in ((0, last[j] - len(lonlat) + 1), (1, last[j])) if abut[j][at_end]],
                           np.float64).reshape(-1, 2)
    prof, k = [], 0
    for j, (lonlat, spec) in enumerate(parts):
        m = len(lonlat)
        line = np.stack([E[k:k + m], N[k:k + m]], axis=1)
        k += m
        # (an even step, PROFILE_STEP or a little under, so the samples end on both ends: a short last step made the
        # smoothing lean at that end, and the parts of a road met 0.2 m apart on a 20 % grade)
        length = float(dnp.hypot(*np.diff(line, axis=0).T).sum()) if m >= 2 else 0.0
        step = length / max(1, math.ceil(length / PROFILE_STEP - 1e-9)) * (1.0 + 1e-9) if length > 0 else PROFILE_STEP
        xy, _ = resample(line, step)
        if len(xy) < 2:
            prof.append(None)
            continue
        side, bank_side, onto = [], [], []
        for end, out in enumerate(ext[j] if ext is not None else (None, None)):
            if out is None or len(out) < 2:
                side.append(np.zeros((0, 2)))
                bank_side.append(np.zeros((0, 2)))
                onto.append(False)
            else:                       # (from the node outward; the node is the part's own end sample)
                bank_side.append(resample(np.asarray(out, np.float64), step)[0][1:])
                # Extra bank geometry must not change longitudinal DEM sampling
                # or the bridge solver's established approach/underpass profiles.
                reach = 3.0 * smoothing_reach(road_smoothing(spec, coarse)) + PROFILE_STEP
                arc = np.r_[0., np.cumsum(dnp.norm(np.diff(out, axis=0), axis=1))]
                if arc[-1] > reach + 1e-8:
                    out = np.vstack([np.asarray(out)[arc < reach], _point_along(out, reach)])
                    onto.append(False)
                elif abut is not None and ABUT_FILL_ON and len(abut[j]) > 2:
                    # (_ext_abut's flags alone: with the parts of this call looked at too, a part planned in a batch
                    # could differ from the same part planned by itself)
                    onto.append(bool(abut[j][2 + end]))
                else:                   # (does it end where another part leads onto a bridge?)
                    onto.append(bool(len(onto_xy)) and
                                float(dnp.hypot(*(onto_xy - np.asarray(out, np.float64)[-1]).T).min()) <= CHAIN_JOIN_M)
                side.append(resample(np.asarray(out, np.float64), step)[0][1:])
        prof.append((xy, side[0][::-1], side[1], step, bank_side[0][::-1], bank_side[1], onto))
    pts = [np.concatenate([b, xy, a]) for xy, b, a, *_ in (p for p in prof if p is not None)]
    if not pts:
        return [None] * len(parts)
    # (FAST_GAP: each landing's ground read straight back into the road from the deck end, asked with the rest: one
    # line per landing, whichever part or cell asks it)
    rays, nray = [], []
    if landings:
        for ap, *_r in landings:
            q = _along(np.asarray(ap, np.float64), np.arange(0.0, FAST_GAP_FAR_M + 1e-6, PROFILE_STEP))
            rays.append(q)
            nray.append(len(q))
        rays = np.concatenate(rays) if rays else np.zeros((0, 2))
    # (a road with a bridge at either end, no longer than a slope: its ground a little way onto each, _slope_ends)
    slope = _slope_ends(prof, abut) if abut is not None and ABUT_FILL_ON and not coarse else {}
    if slope:
        q = np.concatenate([v for _j, v in sorted(slope.items())])
        la, lo, _ = frame.enu_to_geodetic(q[:, 0], q[:, 1], 0.0)
        zq = np.split(np.asarray((elev_decks or elev)(la, lo), np.float64), np.cumsum([len(v) for _j, v in sorted(slope.items())])[:-1])
        slope = dict(zip(sorted(slope), zq))
    allxy = np.concatenate(pts)
    if coarse:
        # coarse elevation (dem.coarse_at, GitHub #414): the median of the centre line and COARSE_SIDE_M to either side,
        # so a pit or a spike narrower than the data's own cells does not drag the road into a walled trench (Perm's
        # primary sat 4-5 m under the ground 7 m beside it, at grade in the street photos)
        nrm = np.concatenate([_normals(q) for q in pts])
        three = np.concatenate([allxy, allxy + nrm * COARSE_SIDE_M, allxy - nrm * COARSE_SIDE_M])
        la, lo, _ = frame.enu_to_geodetic(three[:, 0], three[:, 1], 0.0)
        z3 = np.asarray(elev(la, lo), np.float64).reshape(3, -1)
        zall = np.median(z3, axis=0)
    else:
        la, lo, _ = frame.enu_to_geodetic(allxy[:, 0], allxy[:, 1], 0.0)
        zall = np.asarray(elev(la, lo), np.float64)
        if bench_z:
            js = [j for j, p in enumerate(prof) if p is not None]
            lift, main = _bench_read(frame, elev, [parts[j][1] for j in js], pts, bench_z == "plans")
            zall = zall + lift
    leans = {}                          # (RURAL_BENCH_*: part j -> (bench_lean of its samples and of the road going on
    if benches and RURAL_BANK_ON:       # past its ends, how many samples before, after))
        offs = bench_offsets()
        rq, rj = [], []
        for j, ((_ll, spec), pr) in enumerate(zip(parts, prof)):
            if pr is None or not (spec.kind in roadsmod.BUILT and rural_banked(spec)) or \
                    (rings is not None and RING_LEVEL_ON and rings[j]):
                continue
            m = int(math.ceil(3.0 * RURAL_LEAN_SIGMA_M / pr[3])) + 1
            ends = [np.zeros((0, 2)) if abut is not None and ABUT_FILL_ON and abut[j][e] else side
                    for e, side in ((0, pr[4][max(0, len(pr[4]) - m):]), (1, pr[5][:m]))]
            rq.append(np.concatenate([ends[0], pr[0], ends[1]])[:, :2].astype(np.float64))
            rj.append((j, len(ends[0]), len(ends[1])))
        if rq:
            # (every part's at once, in the native kernels: the reads' places, the samples across a point on the line
            # between its two ends' geodetic places, then the strips' slopes, per sample; earthfast ruralbank.rs)
            ef = _rural_kernel("rural_bench_points")
            st = np.r_[0, np.cumsum([len(x) for x in rq])].astype(np.int64)
            la, lo = ef.rural_bench_points(np.ascontiguousarray(np.concatenate(rq)), st, RURAL_BENCH_EVERY, offs,
                                           frame.origin, frame.rot)
            got = ef.rural_bench_lean(np.asarray(elev(la, lo), np.float64).reshape(-1, len(offs)), offs, st,
                                      RURAL_BENCH_EVERY, _bench_params())
            for (j, n0, n1), a, b in zip(rj, st[:-1], st[1:]):
                leans[j] = (got[a:b], n0, n1)
    if bench_z:                         # (a motorway's, a trunk's and a slip road's: ROAD_LEAN_*)
        for i, lean in main.items():
            if rings is None or not RING_LEVEL_ON or not rings[js[i]]:
                leans[js[i]] = (lean, len(prof[js[i]][1]), len(prof[js[i]][2]))
    lines_ = []                         # (FAST_GAP: each landing's line, gap_line, the plain elevation on its approach)
    if len(rays):
        rla, rlo, _ = frame.enu_to_geodetic(rays[:, 0], rays[:, 1], 0.0)
        zr = np.split(np.asarray(elev(rla, rlo), np.float64), np.cumsum(nray)[:-1])
        lines_ = [(np.asarray(ap, np.float64), c_, own_, other_, ids_, v_, gap_line(zr[n]))
                  for n, (ap, c_, own_, other_, ids_, v_) in enumerate(landings)]
    out, k = [], 0
    if obs is not None and hasattr(obs, "prepare"):     # (its parts' questions at once: _Planner._obs)
        obs.prepare([pr[0] for pr in prof if pr is not None])
    for j, ((lonlat, spec), pr) in enumerate(zip(parts, prof)):
        if pr is None:
            out.append(None)
            continue
        xy, before, after, step, bank_before, bank_after, onto = pr
        nb, na = len(before), len(after)
        zx = zall[k:k + nb + len(xy) + na]
        k += nb + len(xy) + na
        if decks and not coarse:        # (the part's samples and its extensions', smoothed together)
            on = abut[j] if abut is not None and ABUT_FILL_ON else (False, False)
            zx = deck_capped(np.concatenate([before, xy, after]), zx, decks,
                             (ABUT_NEAR_M if on[0] and not nb else 0.0, ABUT_NEAR_M if on[1] and not na else 0.0))
        if obs is not None:
            o = obs(xy, spec)
            # (an interchange newer than its lidar survey: the ramps dug 6 m into their own embankments down to the old
            # field, and the flyover between them pulled down with its ends, Illinois I-74, GitHub #1731)
            if getattr(obs, "approach", False) and o is not None and len(o) == len(xy) \
                    and older_than_ground(np.asarray(o, np.float64), zx[nb:nb + len(xy)]):
                o = None
            if o is not None and len(o) == len(xy) and np.isfinite(o).any():
                zx = zx.copy()
                zx[nb:nb + len(xy)] = np.where(np.isfinite(o), o, zx[nb:nb + len(xy)])
        ab = (False, False)
        if abut is not None and ABUT_FILL_ON:
            ab = (bool(abut[j][0]), bool(abut[j][1]))
            if ab[0] and nb:            # (no extension past an end onto a bridge)
                zx, nb = zx[nb:], 0
            if ab[1] and na:
                zx, na = zx[:len(zx) - na], 0
            # A short road between two bridges first, both its ends at once: the grade fill_abutment reads behind one end
            # held the other's embankment, and a level road was laid 5 m over its ground (Chestnut Street over CT 72 in
            # New Britain, 41.66627 N 72.77352 W). Filled here, that grade reads right below.
            if (ab[0] or (nb and onto[0])) and (ab[1] or (na and onto[1])):
                zx = fill_between(zx, step)
            # Filled with the road it goes on in past its other end: a part split at a junction by the bridge alone had
            # too few samples for the grade, and its end stayed at the slope's foot, 6 m under the road (Kurna - Tuhala
            # over Tallinna ringtee, 59.3364 N 24.8239 E, GitHub #684). An extension running onto a bridge's end (the
            # part on the other side of that junction) is filled the same, so the two parts meet.
            for at_end, n_ext in ((False, nb), (True, na)):
                if ab[int(at_end)] or (n_ext and onto[int(at_end)]):
                    zx = fill_abutment(zx, at_end, step, slope.get((j, not at_end)), spec.cls)
        pin = pins[j] if pins is not None else (None, None)
        if pin[0] is not None and not nb and not ab[0]:     # (the end sample held: the smoothing keeps an end's height)
            zx = zx.copy()
            zx[0] = pin[0]
        if pin[1] is not None and not na and not ab[1]:
            zx = zx.copy()
            zx[-1] = pin[1]
        if lines_ and spec.cls in FAST_GAP_CLASSES and not _is_link(spec) and spec.kind in roadsmod.BUILT:
            # (every sample of the part and of its extensions on a landing's line: the same height whichever part,
            # extension or cell has it)
            q_ = np.concatenate([before[:nb], xy, after[:na]])
            eid = ext_ids[j] if ext_ids is not None else (None, None)
            pid_ = None if part_ids is None or part_ids[j] is None else str(part_ids[j])   # (None: no known piece)
            sid = [eid[0]] * nb + [pid_] * len(xy) + [eid[1]] * na
            for ap_, c_, own_, other_, ids_, v_, ln_ in lines_:
                if c_ == spec.cls and ln_ is not None:
                    zx = gap_apply(zx, q_, ap_, ln_, own_, other_, sid, ids_, v_)
        # Curvature and its runoff need the joined-road context too. Computing
        # banking on xy alone puts a partial curvature window at every map
        # segment end, even where the longitudinal profile is continuous.
        thr = (False, False)
        if bank_through is not None and (ab[0] or ab[1]) and BANK_ON and spec.cls in BANK_DESIGN:
            thr = (bool(ab[0] and bank_through(xy[0])), bool(ab[1] and bank_through(xy[-1])))
        if ab[0] and not thr[0]:
            bank_before = bank_before[:0]
        if ab[1] and not thr[1]:
            bank_after = bank_after[:0]
        bank_xy = np.concatenate([bank_before, xy, bank_after])
        p = _plan(xy, zx, spec, ab, (nb, na), step, bank_xy=bank_xy,
                  bank_ext=(len(bank_before), len(bank_after)),
                  banked=not (RING_LEVEL_ON and rings is not None and rings[j]), coarse=coarse,
                  bank_abut=(ab[0] and not thr[0], ab[1] and not thr[1]) if thr != (False, False) else None,
                  rough=None if rough is None else rough[j],
                  lean=leans.get(j))
        # (road roughness, PR #639 by subformatdnb: off unless BNE_BUMPS > 0; cached plans keep whatever they were
        # planned with, so a change takes effect on places planned after it)
        out.append(bumps.apply(frame, p, spec, ab) if bumps.SCALE > 0 else p)
    if SHARP_ON and cuts:           # (cuts False: the profile alone, Grader._stronger_z)
        _add_cuts(frame, [p if p is not None and sp.kind in roadsmod.BUILT else None
                          for p, (_ll, sp) in zip(out, parts)], elev)
    return out


WALL_MAX_H_M = 4.0      # m a sharp cutting's wall stands over the road at most (the slope above it is graded) ...
WALL_MAX_H_CITY_M = 10.0  # ... a major road's in town (concrete): the full depth of its trench (Munich's McGraw-Graben:
                        # vertical concrete walls the whole way up, Mapillary 2026-10-21; with the 4 m cap the bank above
                        # stood as a bare cliff over the wall once the near ground was drawn sharp, 2026-10-22)


def wall_max_h(spec):
    """How tall a sharp cutting's wall beside road spec (roads.Spec) may stand: WALL_MAX_H_CITY_M for a major road in
    town (roads.CONCRETE_WALL_CLASSES, the concrete walls), else WALL_MAX_H_M (stone walls, mountain passes)."""
    return WALL_MAX_H_CITY_M if (spec.urban and spec.cls in roadsmod.CONCRETE_WALL_CLASSES) else WALL_MAX_H_M
HAIRPIN_SPAN_M = 20.0   # a road's direction this far back and on ...
HAIRPIN_TURN_DEG = 90.0  # ... turned this much: a tight bend (earthfast.tight_bends) ...
HAIRPIN_PAD_M = 15.0    # ... and this far either side of it: no sharp cutting, no retaining wall


def bend_zone(xy):
    """Which points of a polyline (k, 2) lie at or within HAIRPIN_PAD_M (along it) of a tight bend."""
    import fast
    fast.require(42, "tight_bends")
    xy = np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2])
    m = np.asarray(fast._ef.tight_bends(xy, float(HAIRPIN_SPAN_M), float(HAIRPIN_TURN_DEG)))
    if not m.any():
        return m
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    sb = s[m]
    return np.abs(s[:, None] - sb[None, :]).min(axis=1) <= HAIRPIN_PAD_M


def _add_cuts(frame, plans, elev):
    """Sets Plan.cut on the plans (None entries skipped): per segment and side a cutting's wall (SHARP_*), from the raw
    ground elev(lat, lon) sampled outward from the carriageway's edge: the ground rising SHARP_MIN_M or more at
    SHARP_GRADE or steeper on average. The data spreads a vertical wall evenly round where it stands: its wall is put
    where the climb is half done (never on the carriageway; a fall: never inside the core, its sidewalk on the level),
    its top where it is done (the Rust kernels earthfast.sharp_probes / sharp_cuts; the ground lookup between them)."""
    import fast
    fast.require(42, "sharp cuttings")
    f64 = np.float64
    keep = [p for p in plans if p is not None and len(p.xy) >= 2]
    jobs = []
    for p in keep:
        q, o = fast._ef.sharp_probes(np.ascontiguousarray(p.xy[:, :2], f64), float(p.road_half), float(p.half),
                                     float(SHARP_REACH_M), float(SHARP_STEP_M))
        jobs.append((p, q, o))
    if not jobs:
        return
    allp = np.concatenate([q for _, q, _ in jobs])
    la, lo = enu_to_ll_dense(frame, allp[:, 0], allp[:, 1])
    g = np.asarray(elev(np.asarray(la), np.asarray(lo)), f64)       # (as plan_roads' heights)
    k = 0
    for p, q, o in jobs:
        cut = fast._ef.sharp_cuts(np.ascontiguousarray(g[k:k + len(q)]), np.ascontiguousarray(p.z, f64), o,
                                  float(p.road_half), float(p.half), float(SHARP_MIN_M), float(SHARP_GRADE),
                                  float(SHARP_STEP_M), int(SHARP_RUN_N))
        k += len(q)
        if cut is not None:
            # (none at a tight bend: a hairpin's apex and approaches are graded smoothly, no wall into the turn)
            bend = bend_zone(p.xy[:, :2])
            cut = cut.copy()
            if bend.any():
                cut[bend[:-1] | bend[1:]] = np.nan
            # (a cutting's wall at most WALL_MAX_H_M tall, the ground above it sloping back to the hill as real pass
            # walls do; a 12 m wall stood between the Stelvio's hairpin legs, 2026-10-21)
            zmin = np.minimum(p.z[:-1], p.z[1:])
            # (a shallow climb on one side only: no cutting there, SHARP_LONE_MIN_M)
            climb = np.isfinite(cut[:, [1, 4]])
            shallow = climb & ((cut[:, [1, 4]] - zmin[:, None]) < SHARP_LONE_MIN_M)
            lone = shallow & ~climb[:, ::-1]
            for side, c0 in ((0, 0), (1, 3)):
                cut[lone[:, side], c0:c0 + 3] = np.nan
            for c in (1, 4):
                cut[:, c] = np.minimum(cut[:, c], zmin + getattr(p, "max_wall", WALL_MAX_H_M))
            if np.isfinite(cut[:, 0]).any() or np.isfinite(cut[:, 3]).any():
                p.cut = cut


LL_GRID_M = 32.0       # m: enu_to_ll_dense's node spacing (the frame's conversion is smooth to < 0.1 mm over a cell)


def enu_to_ll_dense(frame, x, y, step=LL_GRID_M):
    """(lat, lon) of many points (x, y) in frame: the frame's exact conversion at the nodes of a step-m grid over
    them, interpolated between the nodes (earthfast grid_bilinear2); a scattered few (more nodes than a quarter of
    the points) converted one by one. _add_cuts' millions of probes: their conversion was most of its time."""
    import fast
    fast.require(158, "grid_bilinear2")
    x = np.ascontiguousarray(x, np.float64)
    y = np.ascontiguousarray(y, np.float64)
    if len(x) == 0:
        return np.zeros(0), np.zeros(0)
    x0 = math.floor(float(x.min()) / step) * step
    y0 = math.floor(float(y.min()) / step) * step
    nx = int(math.ceil((float(x.max()) - x0) / step)) + 2
    ny = int(math.ceil((float(y.max()) - y0) / step)) + 2
    if nx * ny * 4 > len(x):
        la, lo, _ = frame.enu_to_geodetic(x, y, 0.0)
        return np.asarray(la, np.float64), np.asarray(lo, np.float64)
    gx, gy = np.meshgrid(x0 + step * np.arange(nx), y0 + step * np.arange(ny))
    gla, glo, _ = frame.enu_to_geodetic(gx.ravel(), gy.ravel(), 0.0)
    return fast._ef.grid_bilinear2(np.asarray(gla, np.float64).reshape(ny, nx),
                                   np.asarray(glo, np.float64).reshape(ny, nx), x0, y0, step, x, y)


def _point_along(line, d):
    """The point d m along polyline line (k, 2) from its first point (its last when shorter). Walks only as far as it
    needs (a whole line's cumulative length per road end cost Grader._extensions most of its time, 2026-10-25)."""
    acc = 0.0
    for i in range(len(line) - 1):
        ax, ay = float(line[i][0]), float(line[i][1])
        bx, by = float(line[i + 1][0]), float(line[i + 1][1])
        seg = math.hypot(bx - ax, by - ay)
        if seg > 0 and acc + seg >= d:
            t = (d - acc) / seg
            return np.array([ax + (bx - ax) * t, ay + (by - ay) * t])
        acc += seg
    return np.array([float(line[-1][0]), float(line[-1][1])])


def _follows(spec, coarse=False):
    """Does a paved road of this spec keep the land's own crests and dips (FOLLOW_ON), its elevation coarse or not?"""
    if FOLLOW_LIDAR:        # (by class speed; a driveway or a car park's lane as before: nothing gained at its speed)
        return not coarse and spec.cls in FOLLOW_KMH
    return FOLLOW_ON and spec.cls not in ("motorway", "trunk")


def profile_median(spec, coarse=False):
    """m: the median window of a road's profile before profile_sigma's smoothing: MEDIAN_M (a dirt road's DIRT_MEDIAN_M);
    with FOLLOW_ON FOLLOW_MEDIAN_M below trunk roads, the roads profile_sigma follows the land on."""
    if spec.kind not in roadsmod.BUILT:
        return DIRT_MEDIAN_M
    if _follows(spec, coarse) and spec.cls not in ("motorway", "trunk"):
        return min(MEDIAN_M, FOLLOW_MEDIAN_M)
    return MEDIAN_M


def profile_sigma(spec, coarse=False):
    """m: the profile smoothing of a road of this spec (coarse: on the coarse global elevation, plan_roads)."""
    if spec.kind not in roadsmod.BUILT:
        if coarse:
            return max(DIRT_SIGMA_COARSE_M, DIRT_SIGMA_M)
        if spec.cls in DIRT_SOFT_CLASSES:
            return DIRT_SIGMA_M          # a main dirt road stays as smooth as it was (dirt_bumps' "main" ones too)
        if spec.cls in CLASS_SIGMA_M or spec.cls in ("service", "living_street"):
            # (a graded gravel road is built to its class's alignment: smoothed as the paved road of its class. At 6 m
            # minor dirt roads rode the elevation data's metre noise: IRI 1.5-2.3 against 0.6-1.2, Norfolk, Latvia)
            return max(SIGMA_M, CLASS_SIGMA_M.get(spec.cls, SIGMA_M))
        return DIRT_SIGMA_MINOR_M        # a track keeps more of the ground's own shape
    link = getattr(spec, "link", False)
    if _follows(spec, coarse):
        return FOLLOW_LINK_SIGMA_M if link else FOLLOW_CLASS_SIGMA_M.get(spec.cls, FOLLOW_CLASS_SIGMA_M["service"])
    if spec.cls in MAJOR_CLASSES and not link:
        return max(SIGMA_M, SIGMA_MAJOR_M)
    return max(SIGMA_M, CLASS_SIGMA_M.get(spec.cls, SIGMA_M)) if not link else SIGMA_M


def road_smoothing(spec, coarse=False):
    """How a road of this spec takes its heights from the ground along it (road_profile): (running median's window m,
    Gaussian's sigma m), and where it follows the lidar (FOLLOW_LIDAR) those of the other roads and the tightest crest
    or dip of its class (1/m) after them."""
    short = (profile_median(spec, coarse), profile_sigma(spec, coarse))
    if not (FOLLOW_LIDAR and spec.kind in roadsmod.BUILT and _follows(spec, coarse)):
        return short
    v = (FOLLOW_LINK_KMH if getattr(spec, "link", False) else FOLLOW_KMH[spec.cls]) / 3.6
    return short + (profile_median(spec, True), profile_sigma(spec, True), FOLLOW_G * 9.81 / (v * v))


def smoothing_reach(how):
    """m: the longest sigma of a road_smoothing."""
    return max(how[1], how[3]) if len(how) > 2 else how[1]


def road_profile(z, step, how):
    """(n,) the heights a road takes from the ground z sampled every step m along it: smoothed as how (road_smoothing)
    says, the short way as far as a road of its class bends and the long one elsewhere (earthfast follow_profile)."""
    if len(how) > 2 and step > 0.0:
        import fast
        return fast._ef.follow_profile(np.ascontiguousarray(z, np.float64), float(step),
                                       (int(round(how[0] / 2.0 / step)), float(how[1])),
                                       (int(round(how[2] / 2.0 / step)), float(how[3])), float(how[4]))
    return smooth_profile(median_profile(z, step, how[0]), step, how[1])


# strength of a minor dirt road's damage (1: as below). Off by default: its 3-4 cm potholes every ~5 m across the
# whole carriageway read as constant whoops at speed (~100 jolts per km at 45 mph, IRI 8-10 against 2-3.5 without;
# GitHub #830, #835, #964, Discord 2026-11-06 .. 11-09 "more like a motocross track"). BNE_DIRT_BUMP=1 for the rally feel
DIRT_ROUGH = float(os.environ.get("BNE_DIRT_BUMP", "0"))
DIRT_MAJOR_SHARE = float(os.environ.get("BNE_DIRT_MAJOR", "0.15"))  # a MAIN dirt road is this much of it (softer)
# which dirt roads count as "main" (the ones kept soft): the classes a country road is signed as, not just the
# motorway ones (a mapped `secondary` gravel road is a main road where you drive it at 80 km/h)
DIRT_SOFT_CLASSES = {"motorway", "trunk", "primary", "secondary", "tertiary"}
# a forest track (highway=track) is worse than any of them: "you cannot even get up to speed on it" (the user, 2026-11-02)
DIRT_TRACK_SHARE = float(os.environ.get("BNE_DIRT_TRACK", "1.3"))
DIRT_TRACK_WAVE_SHARE = float(os.environ.get("BNE_DIRT_TRACK_WAVE", "0.5"))   # ... but less of the soft undulation:
                                                                              # waves read as a pattern, holes do not
DIRT_VERTEX_STEP = 2.0          # m between a dirt road's plan vertices (4 m smoothed a pothole away)
DIRT_UNDULATION_M = 0.02        # m: centimetre-scale wear, not waves along the whole carriageway
DIRT_UNDULATION_WAVES = ((10.0, 1.0), (6.0, 0.8))
DIRT_POTHOLE_EVERY_M = 5.0      # m of road per pothole, on average
DIRT_POTHOLE_W_M = (3.0, 6.0)   # m: a pothole's width
DIRT_POTHOLE_D_M = (0.025, 0.045)  # m: its depth (before the track/main share and aggregate bound)
DIRT_PATCH_EVERY_M = 10.0       # m of road per broken patch (a step of a few cm with soft edges)
DIRT_PATCH_W_M = (3.0, 7.0)
DIRT_PATCH_D_M = (0.015, 0.030)
DIRT_PIT_EVERY_M = 150.0        # m of road per deep pit
DIRT_PIT_W_M = (2.0, 4.5)
DIRT_PIT_D_M = (0.04, 0.07)
DIRT_DEPTH_MAX_M = 0.08        # total synthetic damage, not per hole: overlapping/track-scaled pits must stay local
DIRT_RISE_MAX_M = 0.025        # removing the damage's mean must not turn the ground between holes into hills
DIRT_STEP_MAX_M = float(os.environ.get("BNE_DIRT_STEP", "0.35"))   # m: steepest artificial damage change per 2 m
DIRT_BASE_M = 25.0             # m: the bump pattern's own long waves are removed over this length, so a road keeps
                               # the terrain's course instead of sinking into it (the roads sat in a ditch, further in
                               # the worse it got: the damage's mean pulled them down along their length)
DIRT_TAPER_M = 22.0            # m at each end of a dirt road where its damage fades out: a junction meets the road it
                               # joins at that road's height, not on a berm of its own potholes


def dirt_taper(s_, length):
    """(n,) 0 at a dirt part's two ends (s_ from 0 to length) rising smoothly to 1 within DIRT_TAPER_M (half a short
    part's length): its damage and lean fade out where it meets another road, whatever its length."""
    s_ = np.asarray(s_, np.float64)
    if length <= 0.0 or DIRT_TAPER_M <= 0.0:
        return np.zeros(len(s_)) if length <= 0.0 else np.ones(len(s_))
    tap = np.clip(np.minimum(s_, length - s_) / min(DIRT_TAPER_M, 0.5 * length), 0.0, 1.0)
    return tap * tap * (3.0 - 2.0 * tap)


def _dirt_noise(seed):
    """The dirt profile's random numbers (earthfast.DirtNoise, dirtnoise.rs): integer splitmix64, Irwin-Hall normals and
    multiplication-method Poisson counts, the same bits on every platform. numpy's Generator drew them before, and its
    normal and poisson call the platform's C maths library (glibc, the UCRT and Apple's differ in last bits: one flipped
    accept / reject shifted the whole road's stream, GitHub #1169)."""
    import fast
    fast.require(470, "the dirt profile's noise (DirtNoise)")
    return fast._ef.DirtNoise(int(seed))


def dirt_bumps(xy, spec, n, ext=(0, 0), step=PROFILE_STEP, gain=None):
    """What a minor dirt road is really like, one value per profile sample (n samples, ext: how many lie past the
    part's ends): a soft undulation plus discrete damage -- potholes, broken patches (a step with soft edges) and the
    odd deep pit -- placed from the road's own position, so every process builds the same ones. None for a built
    road. The sizes are metres; BNE_DIRT_BUMP scales the lot (1: as here, 0: off). DEM smoothing extensions get zero
    damage: neighbouring samples must not change this part's pattern or move its junction taper."""
    # (gain: BNE_UNPAVED's mapped grade, drivefeat.rough_gain: the road's tracktype / smoothness scale the lot, on at
    # BNE_DIRT_BUMP's strength or 1 where that is off; None: as before)
    rough = DIRT_ROUGH if gain is None else (DIRT_ROUGH if DIRT_ROUGH > 0.0 else 1.0) * float(gain)
    if spec.kind in roadsmod.BUILT or rough <= 0.0:
        return None
    if spec.cls == "track":
        scale, wave = DIRT_TRACK_SHARE, DIRT_TRACK_WAVE_SHARE
    elif spec.cls in DIRT_SOFT_CLASSES:
        scale = wave = DIRT_MAJOR_SHARE
    else:
        scale = wave = 1.0
    if scale <= 0.0 and wave <= 0.0:
        return None
    xy = np.asarray(xy, np.float64)[:, :2]
    n_core = n - ext[0] - ext[1]
    if len(xy) < 2 or n_core <= 0:
        return None
    n = n_core
    s_ = np.arange(n, dtype=np.float64) * float(step)
    seed = (int(round(float(xy[0, 0]) * 7.0)) * 7919 + int(round(float(xy[0, 1]) * 7.0)) * 104729) & 0x7FFFFFFF
    rng = _dirt_noise(seed)
    out = np.zeros(n)
    share2 = 0.0
    for knot_m, wshare in DIRT_UNDULATION_WAVES:           # the road's own soft rise and fall
        if s_[-1] < knot_m:
            continue
        knots = rng.normals(int(s_[-1] / knot_m) + 3)
        t = s_ / knot_m
        i0 = np.clip(np.floor(t).astype(int), 0, len(knots) - 2)
        f = t - i0
        f = f * f * (3.0 - 2.0 * f)
        out += wshare * (knots[i0] * (1.0 - f) + knots[i0 + 1] * f)
        share2 += wshare * wshare
    if float(out.std()) > 1e-9:
        out *= DIRT_UNDULATION_M * wave / math.sqrt(share2)

    i_of = lambda pos: pos / float(step)    # (sample index of a distance along the part)

    def add(c, half, fn):                                  # a feature's few metres only (it is ~0 farther out):
        i0 = max(0, int(math.floor(i_of(c - half))))       # the whole road per pothole was O(length^2)
        i1 = min(n, int(math.ceil(i_of(c + half))) + 1)
        if i1 > i0:
            out[i0:i1] += fn(s_[i0:i1])

    def bowl(c, w, d):                                     # a rounded hole: full depth in the middle, soft rim
        add(c, 1.5 * w, lambda x: -d * dnp.exp(-dnp.sq((x - c) / (0.45 * w))))

    length = float(s_[-1]) if len(s_) else 0.0
    if length > 10.0:
        for _ in range(rng.poisson(max(1.0, length / DIRT_POTHOLE_EVERY_M))):
            bowl(rng.uniform(0.0, length), rng.uniform(*DIRT_POTHOLE_W_M),
                 rng.uniform(*DIRT_POTHOLE_D_M) * rough * scale)
        for _ in range(rng.poisson(max(1.0, length / DIRT_PATCH_EVERY_M))):   # broken patch: a step, soft edges
            c = rng.uniform(0.0, length)
            w = rng.uniform(*DIRT_PATCH_W_M)
            d = rng.uniform(*DIRT_PATCH_D_M) * rough * scale * (1.0 if rng.uniform(0.0, 1.0) < 0.5 else -1.0)
            edge = 0.35 * w
            add(c, 0.5 * w + 4.0 * edge, lambda x, c=c, w=w, d=d, edge=edge:
                d * 0.5 * (dnp.tanh((x - (c - 0.5 * w)) / edge) - dnp.tanh((x - (c + 0.5 * w)) / edge)))
        for _ in range(rng.poisson(max(0.3, length / DIRT_PIT_EVERY_M))):      # the odd deep pit
            bowl(rng.uniform(0.0, length), rng.uniform(*DIRT_PIT_W_M),
                 rng.uniform(*DIRT_PIT_D_M) * rough * scale)
        if DIRT_BASE_M > 0.0 and length > 1.5 * DIRT_BASE_M:   # keep the terrain's own course: no net rise or fall
            k = max(1, int(DIRT_BASE_M / max(step, 1e-6)))
            pad = k // 2
            padded = np.r_[np.full(pad, out[0]), out, np.full(k - pad - 1, out[-1])]
            out = out - dnp.convolve(padded, np.ones(k) / k, mode="valid")[:len(out)]
    # Tracks still get more damage, but not arbitrarily deep overlapping holes. Main roads keep their smaller
    # share; BNE_DIRT_BUMP still scales the bounds. Bound after removing the mean, which can itself raise berms.
    strength = rough * min(1.0, max(scale, wave))
    out = np.clip(out, -DIRT_DEPTH_MAX_M * strength, DIRT_RISE_MAX_M * strength)
    # The asymmetric bounds can leave a net depression. Balance by reducing the stronger side only, so neither
    # the depth nor the rise can exceed its bound again (and a zero sample never turns into a raised berm).
    if DIRT_BASE_M > 0.0 and length > 1.5 * DIRT_BASE_M:
        positive, negative = out > 0.0, out < 0.0
        up, down = float(out[positive].sum()), -float(out[negative].sum())
        if down > up:
            out[negative] *= up / down
        elif up > down:
            out[positive] *= down / up
    out *= dirt_taper(s_, length)       # (nothing right at a junction, short parts too: that road sets the height)
    return np.pad(out, ext)


def _plan(xy, z, spec, abut=(False, False), ext=(0, 0), step=PROFILE_STEP, bank_xy=None, bank_ext=None, banked=True,
          coarse=False, bank_abut=None, rough=None, lean=None):
    """ext: (before, after), samples of z past the part's ends (plan_roads): smoothed with it, then dropped. step: m
    between the samples. bank_xy: the matching extended geometry, trimmed after the curvature/runoff pass. banked
    False: level across (a roundabout's ring). lean: (bench_lean of the samples and of the road going on past the
    part's ends, samples before, after) of a country road where the elevation shows the roads, else None."""
    built = spec.kind in roadsmod.BUILT
    zs = road_profile(z, step, road_smoothing(spec, coarse))[ext[0]:len(z) - ext[1]]
    bumps = dirt_bumps(xy, spec, len(z), ext, step, rough)
    if bumps is not None:                       # (not smoothed again: a pothole's edge is sharp, that is the point)
        damage = bumps[ext[0]:len(z) - ext[1]].copy()
        cap = DIRT_STEP_MAX_M
        if spec.cls == "track":
            cap *= 1.6
        cap *= step / PROFILE_STEP
        if cap > 0.0 and len(damage) > 1:
            # Limit the artificial damage alone, not the real climb. Integrating clipped TOTAL height differences
            # then smoothing the lost height back over 40 m made local pits into long hills/dips. Two local sweeps
            # bound neighbouring damage values without accumulating an offset down the road. Keep the ends pinned.
            # (native: dirtsteps.rs, the same two sweeps; Python loops per sample before)
            import fast
            fast.require(157, "dirt_step_clamp")
            damage = np.asarray(fast._ef.dirt_step_clamp(np.ascontiguousarray(damage, np.float64), float(cap)))
        if rough is not None and len(zs) > 2:
            # (BNE_UNPAVED: the damage on the road's own profile as it is drawn without it, the VERTEX_STEP vertices
            # joined linearly; every PROFILE_STEP sample kept below would otherwise also bring back the elevation
            # data's own 2 m detail the thinning smooths: rides measured 20-25 cm dips that were not damage at all)
            every4 = max(1, int(round(VERTEX_STEP / PROFILE_STEP)))
            k4 = np.r_[np.arange(0, len(zs) - 1, every4), len(zs) - 1]
            zs = dnp.interp(np.arange(len(zs), dtype=np.float64), k4.astype(np.float64), zs[k4])
        zs = zs + damage
    # thin to VERTEX_STEP (the profile stays smooth between: linear in the grading pass); a minor dirt road keeps
    # every sample, or its potholes would be smoothed away by the linear stretches between the vertices
    minor_dirt = bumps is not None and spec.cls not in DIRT_SOFT_CLASSES
    vstep = DIRT_VERTEX_STEP if minor_dirt else VERTEX_STEP
    every = max(1, int(round(vstep / PROFILE_STEP)))
    keep = np.r_[np.arange(0, len(xy) - 1, every), len(xy) - 1]
    if rough is not None and bumps is not None and minor_dirt:
        # (BNE_UNPAVED: the VERTEX_STEP vertices, and every sample only where there is damage: the junctions' tapered
        # ends keep the drawn road's own vertices, so their flat cores and ramps stay where they were)
        every4 = max(1, int(round(VERTEX_STEP / PROFILE_STEP)))
        keep = np.union1d(np.r_[np.arange(0, len(xy) - 1, every4), len(xy) - 1],
                          np.flatnonzero(np.abs(damage) > 1e-3))
    # Where a street-edge profile is known, grade its actual carriageway.
    # Legacy streets still allow enough flat ground for their urban width.
    width = max(spec.width, roadsmod.carriageway(spec.cls, spec.kind, True, None, spec.oneway)) \
        if built and not getattr(spec, "mountain", False) and getattr(spec, "street", None) is None else spec.width
    # the painted carriageway (the road's own urban / rural width), not the wider city-street grading core: the rank
    # hold and the ground blend start at the asphalt's edge, not a parking lane or an edge strip out (a rural tertiary
    # held 2.3 m of shoulder as carriageway, so a side road blended that far from the asphalt)
    paint = max(spec.width, roadsmod.carriageway(spec.cls, spec.kind, bool(getattr(spec, "urban", False)), None,
                                                  spec.oneway)) \
        if built and not getattr(spec, "mountain", False) and spec.cls not in ("motorway", "trunk") \
        and getattr(spec, "street", None) is None else width
    if spec.median:             # a divided road's carriageway: never over the other one
        width = max(spec.width, roadsmod.dual_cap(spec.median, width))
        paint = max(spec.width, roadsmod.dual_cap(spec.median, paint))
    plan = Plan(xy[keep], zs[keep], width / 2 + shoulder(spec), abut, road_half=paint / 2)
    plan.rank = grade_rank(spec)
    plan.max_wall = wall_max_h(spec)
    plan.steep = bool(getattr(spec, "mountain", False))
    bext = ext if bank_ext is None else bank_ext
    fab = abut if bank_abut is None else bank_abut
    rural = banked and built and rural_banked(spec)
    share = RURAL_CURVE_SHARE.get(spec.cls, 0.0) if rural else 1.0
    b = None
    if rural and lean is not None and len(lean[0]) == lean[1] + len(xy) + lean[2]:
        # (the land's lean alone, plan_roads' bench_lean of the samples, where the elevation shows the roads: RURAL_*)
        b = rural_lean(lean[0], step, (bool(fab[0] or not ext[0]), bool(fab[1] or not ext[1])), lean[1:])
    elif banked and share > 0.0:
        # (the design rule: a motorway's or trunk's; a country road's share of it where the elevation shows no roads)
        b = bank(xy if bank_xy is None else bank_xy, spec, fab, bext)
        if b is not None and bank_xy is not None:
            b = b[bext[0]:len(bank_xy) - bext[1]]
        if b is not None and rural:
            b = share * b
        if lean is not None and not rural and len(lean[0]) == lean[1] + len(xy) + lean[2]:
            b = _rural_kernel("road_lean_mix").road_lean_mix(
                np.ascontiguousarray(lean[0], np.float64),
                np.ascontiguousarray(np.zeros(len(xy)) if b is None else b, np.float64), float(step),
                bool(abut[0]), bool(abut[1]), int(lean[1]), int(lean[2]), ROAD_LEAN)
    if rural and b is not None and not np.any(np.abs(b) > 1e-4):
        b = None
    if b is not None:
        if not built:           # a dirt road's lean: level across where it meets another road (after the trim: the
            sp = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(np.asarray(xy, np.float64)[:, :2], axis=0).T))]  # ramp
            b = b * dirt_taper(sp, float(sp[-1]))                                      # was trimmed away with ext)
        plan.bank = b[keep]
    return plan


# Banked curves (the user, 2026-10-27: "improve how roads generate"; BeamNG's Hero Road editor banks its curves, our
# carriageways were graded level across): a motorway's or trunk's curve leans into its turn, the cross slope by the
# design-speed rule e = BANK_E_MAX x min(1, r_min / R), r_min = v² / (127 (e_max + f)) of the class's design speed v
# (km/h) and side friction f; a gentle bend (under 1 %) keeps level. It comes in over BANK_RUNOFF_M and fades out over
# BANK_FADE_M where the road meets a bridge (a deck is level across) or ends without a road going on (a tunnel's
# floor, a junction). The grading pass (grade_points) tilts the core across the carriageway by it.
BANK_ON = os.environ.get("BNE_BANK", "on") != "off"
BANK_E_MAX = 0.08
BANK_DESIGN = {"motorway": (110.0, 0.10), "trunk": (90.0, 0.12)}     # km/h, side friction
BANK_LINK = (60.0, 0.16)                                              # their slip roads
# Sparse motorway map lines are straight chords, often ~100 m between vertices: a 12 m stencil saw each chord as level
# and each corner as a tight bend, 8 % bank pulses (I-80, 41.41135, -105.83960; Discord 2026-10-28 and PR #410). The
# curvature is the road's mean turning over this far either side (earthfast.bank_profile), its context the joined
# roads' too (plan_roads bank_xy), then smoothed.
BANK_STENCIL_M = 100.0      # 200 m baseline
BANK_RUNOFF_M = 100.0       # full 8 % transition at <= 0.08 / 100 m away from ends
BANK_FADE_M = 100.0         # smoothstep to level at a bridge / loose end; no deck-height changes
BANK_SIGMA_M = 12.0         # remove discrete box-window steps in cross slope, not road elevation
# ... but not a mapped roundabout's ring (roads.is_ring): the Jüri roundabout of Tallinna ringtee (59.3535 N 24.8820 E,
# trunk, about 190 m across) was banked 8 % into the ring as a trunk's curve; the real one falls 2.4-2.9 % outward (the
# Estonian lidar). Rings are graded level across. BNE_RING_LEVEL=off: banked as before.
RING_LEVEL_ON = os.environ.get("BNE_RING_LEVEL", "on") != "off"
# Country roads' camber (the user, 2026-11-21: "aggressive camber typically seen on rural roads/streets", then of the
# design rule alone, up to 10 %: "feels too much like a racetrack ... respect terrain and not every road has inward
# banking"): the country roads below a trunk take the real road's cross slope where the elevation shows it (RURAL_LEAN_*
# and RURAL_BENCH_* below). The design-speed rule is only their stand-in where the elevation shows no roads: at their
# own design speed (the mapped speed limit when there is one, else the class's) and side friction, up to
# RURAL_BANK_E_MAX, a share of it by class (RURAL_CURVE_SHARE). Their bends are tens of metres long, not a motorway's
# hundreds, and their map lines dense: the curvature is read over RURAL_BANK_STENCIL_M and the lean comes in over
# RURAL_BANK_RUNOFF_M (a 100 m window saw a 40 m hairpin as a gentle bend). Not a town's streets (Spec.urban), a slip
# road, a mountain pass road (graded to its walls and parapets: Plan.steep) or a roundabout's ring (RING_LEVEL_ON);
# level across on a bridge's deck. BNE_RURAL_BANK=on (the settings page's "Banked country roads").
RURAL_BANK_ON = os.environ.get("BNE_RURAL_BANK", "off") == "on"
RURAL_BANK_ON = RURAL_BANK_ON or ROAD_LIDAR_ON
RURAL_BANK_E_MAX = 0.06
RURAL_BANK_DESIGN = {"primary": (90.0, 0.13), "secondary": (80.0, 0.14), "tertiary": (70.0, 0.15),
                     "unclassified": (60.0, 0.16), "residential": (50.0, 0.17)}    # km/h without a limit, friction
RURAL_BANK_KMH = (40.0, 100.0)  # a mapped limit taken as the design speed within this
RURAL_BANK_STENCIL_M = 30.0
RURAL_BANK_RUNOFF_M = 40.0
RURAL_BANK_FADE_M = 30.0
RURAL_BANK_SIGMA_M = 6.0
# ... and the land first (the user: "respect terrain and not every road has inward banking"): where the elevation is
# lidar the real road is in it, a strip more level across than the hillside it is cut into, and its own cross slope is
# what the road here takes (a curve's real superelevation, its adverse camber, a straight's fall to the valley side),
# with nothing made up on top. The strip is looked for, not assumed under the map line (bench_lean): the map's line
# lies 1-3 m beside the real carriageway often enough (Bakers Ridge Road, Morgantown: p90 2.5 m), and a slope read
# between two points 0.75 m inside the mapped edges (the first try at this) then spanned the cut bank or the
# fill: straights tilted 6-8 % where the real road is level, 78 % of that road's bend length leaning in against the
# real road's 30 %. Along the road the strip's slopes go through a median over RURAL_LEAN_MEDIAN_M (a driveway's apron,
# a junction's mouth) and a Gaussian of RURAL_LEAN_SIGMA_M, held within RURAL_LEAN_MAX; where no strip shows the road
# is level across. Where the elevation shows no roads at all (plan_roads' benches False: the coarse global model, a
# caller without a DEM) the design rule's lean stands in, its class's RURAL_CURVE_SHARE of it: what the real roads
# measured so take of the rule in their bends (tools/roadcorpus/camber.py's share over 64 km round Morgantown WV and
# Uniontown PA, 2026-11-21: primary 0.59-0.91, secondary 0.06-0.74, tertiary 0.08-0.71, unclassified -0.04-0.27,
# residential 0.00-0.13, a few hundred metres of bends per class and place: the main roads are superelevated, by less
# than the rule; the back roads and streets are not).
# Faded level over RURAL_BANK_FADE_M where the road meets a bridge or ends without a road going on. (A crown, the fall
# from the middle to both edges, is not a single cross slope: not here.)
RURAL_LEAN_MEDIAN_M = 10.0
RURAL_LEAN_SIGMA_M = 10.0
RURAL_LEAN_MAX = 0.08
RURAL_CURVE_SHARE = {"primary": 0.6, "secondary": 0.4, "tertiary": 0.3, "unclassified": 0.1, "residential": 0.0}
# bench_lean: the elevation every RURAL_BENCH_STEP_M across the road, out to where a strip RURAL_BENCH_BAND_M wide (a
# lane and a little: a narrow country road's carriageway still holds it beside its middle) centred up to
# RURAL_BENCH_REACH_M off the map line ends, and RURAL_BENCH_HILL_M out to either side (the land the road crosses), at
# every RURAL_BENCH_EVERY-th sample along the road. (0.5 m across at every sample at first: 21 points per 2 m of road,
# +15 % CPU on a first visit's plans. Read at 0.75 m, about the lidar's own cell, every 4 m, a third of the points,
# the lean along 83 km of country roads is within 0.41 % slope rms of that reading's, and two such readings of one
# road from alternate samples differ by 0.58 %: the reading's own noise.) A
# strip is a straight fit across no rougher than RURAL_BENCH_RMS_M and no steeper than RURAL_BENCH_SLOPE_MAX (no
# carriageway is: Smithtown Road's bends south of Morgantown are banked 11-12 %, the steepest found; a fill's or a
# cutting's face is). Of those the road is the most level one, the smoother and the nearer to the line at equal slope
# (m per m a metre of roughness / a metre off the line: RURAL_BENCH_ROUGH, RURAL_BENCH_OFF: a strip half on a banked
# carriageway and half on the level land beside it is bent, 1 cm of roughness at a 6 % bank, and loses to the
# carriageway). Not believed: a strip steeper than RURAL_BENCH_FLAT that leans as the land round it does (within
# RURAL_BENCH_APART: an open slope, or elevation too coarse to hold a road, not a carriageway) or that lies at the
# reach's end (the road may lie further out).
RURAL_BENCH_STEP_M = 0.75
RURAL_BENCH_EVERY = 2
RURAL_BENCH_BAND_M = 3.0
RURAL_BENCH_REACH_M = 3.0
RURAL_BENCH_HILL_M = 12.0
RURAL_BENCH_RMS_M = 0.03
RURAL_BENCH_SLOPE_MAX = 0.14
RURAL_BENCH_ROUGH = 2.0
RURAL_BENCH_OFF = 0.01
RURAL_BENCH_FLAT = 0.03
RURAL_BENCH_APART = 0.02
# The road's height from the same strip (BNE_ROAD_LIDAR): a paved road's profile is read on the real carriageway's
# plane where it meets the map's line, not off the elevation under that line, which lies on the bank or in the ditch
# where the map is a metre or three out. Every class (a slip road, a motorway's carriageway); lidar only.
ROAD_BENCH_ON = ROAD_LIDAR_ON
ROAD_BENCH_MAX_M = 1.5      # m, either way
# ... and the cross slope of the motorways, trunks and their slip roads from it (road_lean_mix), where bank()'s design rule
# gave the straights none (the A 61's fall 2 % to the side, I-70's in Glenwood Canyon 1-2.5 %) and the slip roads at Bad
# Neuenahr 3 % too much or too little, one of them the wrong way. Where too little of the road shows, and at a bridge's
# end (its deck banks by the rule), the rule's. A carriageway from ROAD_LEAN_WIDE_M on is read by a strip of most of it
# about the line: a 3 m one took the level middle of a crowned road for its slope.
ROAD_LEAN = {"median_m": 16.0, "sigma_m": 20.0, "max": 0.09, "fade_m": 60.0}
ROAD_LEAN_WIDE_M = 7.0
ROAD_LEAN_WIDE = {"band_m": 6.0, "reach_m": 1.5, "rms_m": 0.05, "slope_max": 0.12, "flat": 1.0}


def _rural_kernel(what):
    """The native module, holding earthfast's ruralbank.rs (asked for by name: the version counter is shared by many
    branches), or NativeMissing. Only asked while the switch is on (RURAL_BANK_ON)."""
    import fast
    if not hasattr(fast._ef, "rural_bench_points"):
        raise fast.NativeMissing(f"{what} needs a server native module (earthfast) with ruralbank.rs: {fast.REBUILD}")
    return fast._ef


def bench_lift(zc, step=None):
    """(n,) m from the elevation on a road's line to the real carriageway's height there, of the elevation zc (n, k) read
    at bench_offsets(step) across n points of it (0 where none shows). Pure (earthfast road_bench_lift)."""
    zc = np.ascontiguousarray(zc, np.float64)
    return _rural_kernel("road_bench_lift").road_bench_lift(zc, bench_offsets(step), np.array([0, len(zc)], np.int64), 1,
                                                            _bench_params(), float(ROAD_BENCH_MAX_M))


def _bench_read(frame, elev, specs, pts, want_leans):
    """What the elevation shows of the real carriageways beside or under the lines pts (one (k, 2) per part, their Specs
    specs), read across them once: ((n,) m to add to the elevation on the lines, end to end, for the roads' own height
    (road_bench_lift; 0 on dirt roads), {part: (k,) the cross slope, NaN where none shows} of the motorways, trunks and
    slip roads (ROAD_LEAN_*) if want_leans)."""
    ef = _rural_kernel("road_bench_lift")
    at = np.r_[0, np.cumsum([len(q) for q in pts])]
    out, leans = np.zeros(int(at[-1])), {}
    who = [i for i, sp in enumerate(specs) if sp.kind in roadsmod.BUILT]
    if not who:
        return out, leans
    offs = bench_offsets()
    q = np.ascontiguousarray(np.concatenate([np.asarray(pts[i], np.float64)[:, :2] for i in who]))
    st = np.r_[0, np.cumsum([len(pts[i]) for i in who])].astype(np.int64)
    la, lo = ef.rural_bench_points(q, st, RURAL_BENCH_EVERY, offs, frame.origin, frame.rot)
    z = np.asarray(elev(la, lo), np.float64).reshape(-1, len(offs))
    # (a wide carriageway: a strip of most of it, about the line, whatever the land beyond it does)
    wide = np.array([specs[i].cls in BANK_DESIGN and specs[i].width >= ROAD_LEAN_WIDE_M for i in who], bool)
    reads = np.r_[0, np.cumsum([-(-len(pts[i]) // RURAL_BENCH_EVERY) for i in who])]
    for group, params in ((~wide, _bench_params()), (wide, dict(_bench_params(), **ROAD_LEAN_WIDE))):
        g = np.flatnonzero(group)
        if not len(g):
            continue
        gst = np.r_[0, np.cumsum([st[n + 1] - st[n] for n in g])].astype(np.int64)
        gz = z if len(g) == len(who) else np.concatenate([z[reads[n]:reads[n + 1]] for n in g])
        got = ef.road_bench_lift(gz, offs, gst, RURAL_BENCH_EVERY, params, float(ROAD_BENCH_MAX_M))
        main = [m for m, n in enumerate(g) if want_leans and main_banked(specs[who[n]])]
        lean = ef.rural_bench_lean(gz, offs, gst, RURAL_BENCH_EVERY, params) if main else None
        for m, n in enumerate(g):
            out[at[who[n]]:at[who[n] + 1]] = got[gst[m]:gst[m + 1]]
        for m in main:
            leans[who[g[m]]] = lean[gst[m]:gst[m + 1]]
    return out, leans


def main_banked(spec):
    """Is this one of the roads that bank by the design rule (a motorway, a trunk, their slip roads)?"""
    return BANK_ON and spec.kind in roadsmod.BUILT and spec.cls in BANK_DESIGN


def rural_banked(spec):
    """Does this road take the rural banking (RURAL_BANK_DESIGN: not a motorway / trunk's BANK_DESIGN)?"""
    return getattr(spec, "cls", None) not in BANK_DESIGN and bank_design(spec) is not None


def bench_offsets(step=None):
    """(k,) m to the left of a road's line where bench_lean reads the elevation: RURAL_BENCH_HILL_M out to the right,
    the strips' samples from right to left every step m (None: RURAL_BENCH_STEP_M), RURAL_BENCH_HILL_M out to the
    left. Pure."""
    half = RURAL_BENCH_REACH_M + RURAL_BENCH_BAND_M / 2.0
    step = RURAL_BENCH_STEP_M if step is None else float(step)
    return np.r_[-RURAL_BENCH_HILL_M, np.linspace(-half, half, int(round(2.0 * half / step)) + 1), RURAL_BENCH_HILL_M]


def _bench_params():
    """RURAL_BENCH_* as the native kernel takes them (earthfast ruralbank.rs Bench)."""
    return {"band_m": RURAL_BENCH_BAND_M, "reach_m": RURAL_BENCH_REACH_M, "hill_m": RURAL_BENCH_HILL_M,
            "rms_m": RURAL_BENCH_RMS_M, "slope_max": RURAL_BENCH_SLOPE_MAX, "rough": RURAL_BENCH_ROUGH,
            "off": RURAL_BENCH_OFF, "flat": RURAL_BENCH_FLAT, "apart": RURAL_BENCH_APART}


def bench_lean(zc, step=None):
    """(n,) the cross slope (m per m, + raises the left: bank's sign) of the real road in the elevation zc (n, k) read
    at bench_offsets(step) across n points of a road's line; NaN where no carriageway shows (RURAL_BENCH_*: of every
    point's strips the most level believable one). Pure (earthfast ruralbank.rs, one fixed order of sums)."""
    zc = np.ascontiguousarray(zc, np.float64)
    return _rural_kernel("rural_bench_lean").rural_bench_lean(zc, bench_offsets(step), np.array([0, len(zc)], np.int64), 1, _bench_params())


def rural_lean(lean, step, fade, ext=(0, 0)):
    """(n,) the cross slope a rural road takes from the land: the strips' slopes lean (bench_lean, NaN: none there,
    level) of the part's samples and ext (before, after) samples of the road going on past its ends (smoothed with
    them, then dropped), step m apart: held within RURAL_LEAN_MAX, through a median over RURAL_LEAN_MEDIAN_M and a
    Gaussian of RURAL_LEAN_SIGMA_M along the road, faded to level over RURAL_BANK_FADE_M at the ends fade (start, end)
    flags. Pure (earthfast ruralbank.rs)."""
    return _rural_kernel("rural_lean").rural_lean(
        np.ascontiguousarray(lean, np.float64), float(step), bool(fade[0]), bool(fade[1]), int(ext[0]), int(ext[1]),
        {"median_m": RURAL_LEAN_MEDIAN_M, "sigma_m": RURAL_LEAN_SIGMA_M, "max": RURAL_LEAN_MAX,
         "fade_m": RURAL_BANK_FADE_M})


def bank_design(spec):
    """(e_max, r_min m, stencil m, runoff m, fade m, smoothing sigma m) of a road that banks its curves, else None."""
    cls = getattr(spec, "cls", None)
    if not BANK_ON:
        return None
    link = getattr(spec, "link", False)
    if cls in BANK_DESIGN:
        v, f = BANK_LINK if link else BANK_DESIGN[cls]
        return (BANK_E_MAX, v * v / (127.0 * (BANK_E_MAX + f)), BANK_STENCIL_M, BANK_RUNOFF_M, BANK_FADE_M,
                BANK_SIGMA_M)
    if not RURAL_BANK_ON or cls not in RURAL_BANK_DESIGN or link or getattr(spec, "urban", False) \
            or getattr(spec, "mountain", False):
        return None
    v, f = RURAL_BANK_DESIGN[cls]
    kmh = getattr(spec, "kmh", None)
    if isinstance(kmh, (int, float)) and kmh > 0:
        v = min(max(float(kmh), RURAL_BANK_KMH[0]), RURAL_BANK_KMH[1])
    e = RURAL_BANK_E_MAX
    return (e, v * v / (127.0 * (e + f)), RURAL_BANK_STENCIL_M, RURAL_BANK_RUNOFF_M, RURAL_BANK_FADE_M,
            RURAL_BANK_SIGMA_M)


DIRT_BANK_M = float(os.environ.get("BNE_DIRT_BANK", "0"))   # cross slope a worn dirt road leans to (m per m); off with
# the damage (BNE_DIRT_BANK=0.015 as it was)
DIRT_BANK_EDGE_M = 0.04         # maximum synthetic lift/drop of either edge, also on wide gravel roads
DIRT_BANK_WAVES = ((27.0, 1.0), (13.0, 0.6), (7.0, 0.35))      # how often the lean changes sides (m)


def dirt_bank(xy, spec, ext=(0, 0), step=PROFILE_STEP):
    """The cross slope a dirt road leans to along itself (m per m toward its left): now the left side is low, now the
    right, at a few scales -- a pothole on one side of the road rather than a wave across the whole of it. Seeded by the
    road's own position, so every process builds the same. None for a built road or BNE_DIRT_BANK 0."""
    if spec.kind in roadsmod.BUILT or DIRT_BANK_M <= 0.0:
        return None
    xy = np.asarray(xy, np.float64)[:, :2]
    if len(xy) < 3:
        return None
    s_ = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    seed = (int(round(float(xy[0, 0]) * 11.0)) * 2654435761 + int(round(float(xy[0, 1]) * 11.0)) * 40503) & 0x7FFFFFFF
    rng = _dirt_noise(seed)
    out = np.zeros(len(xy))
    norm = 0.0
    for size, share in DIRT_BANK_WAVES:
        if s_[-1] < size:
            continue
        knots = rng.uniforms(-1.0, 1.0, int(s_[-1] / size) + 3)
        t = s_ / size
        i0 = np.clip(np.floor(t).astype(int), 0, len(knots) - 2)
        f = t - i0
        f = f * f * (3.0 - 2.0 * f)
        out += share * (knots[i0] * (1.0 - f) + knots[i0 + 1] * f)
        norm += share * share
    if float(out.std()) > 1e-9:
        out *= DIRT_BANK_M / math.sqrt(norm)
    # A slope-only limit grew with road width: a 3.5 m track at Mering kept ~83 cm edge-to-edge waves even after
    # bounding the centreline damage. Bound the edge displacement itself, before the junction fade.
    edge_slope = DIRT_BANK_EDGE_M / max(float(spec.width) / 2.0, 1e-6)
    out = np.clip(out, -edge_slope, edge_slope)
    if ext[0] or ext[1]:                      # a junction is level across: the lean fades out at the ends
        n = len(out)
        k = max(1, int(min(n, 12)))
        ramp = np.ones(n)
        ramp[:k] = np.linspace(0.0, 1.0, k)
        ramp[-k:] = np.linspace(1.0, 0.0, k)
        out *= ramp
    return out


def bank(xy, spec, abut=(False, False), ext=(0, 0)):
    """(n,) the cross slope of a road part's centreline xy (n, 2) (m per m toward its left), or None (not banked)."""
    if spec.kind not in roadsmod.BUILT:
        return dirt_bank(xy, spec, ext)
    design = bank_design(spec)
    if design is None or len(xy) < 3:
        return None
    e_max, r_min, stencil, runoff, fade_m, sigma = design
    import fast
    fast.require(84, "bank_profile")
    fade = [fade_m if (abut[k] or not ext[k]) else 0.0 for k in (0, 1)]
    b = np.asarray(fast._ef.bank_profile(np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2]), float(e_max),
                                         float(r_min), float(stencil), float(runoff),
                                         float(fade[0]), float(fade[1])), np.float64)
    step = float(np.median(dnp.norm(np.diff(np.asarray(xy)[:, :2], axis=0), axis=1)))
    if step > 0.0:
        b = smooth_profile(b, step, sigma)  # pinned ends keep bridge abutments level
    if fade[0]:
        b[0] = 0.0
    if fade[1]:
        b[-1] = 0.0
    return b if np.any(b != 0.0) else None


def road_rank(spec):
    """Higher: the road that keeps its profile at a junction (snap_junctions); a link ranks just under its class."""
    cls = spec.cls or ""
    base = cls.removesuffix("_link")
    r = JUNCTION_RANK.get(base, 0) * 2
    return r - 1 if cls != base else r


# A road's rank in the ground blend (grade_points): a paved / cobbled road keeps its own ground where a lower-ranked
# one runs beside or joins it, and the lower one adapts to it instead of pulling it down (the user, 2026-11-09: an
# asphalt road dipped where a dirt track ran along its edge). A built surface outranks every unpaved one; among roads
# of one surface the class decides (road_rank). Rust: grade_points' hrank / hid (a lower road gives way under a higher
# one's ground: its carriageway held whole, easing over the shoulder from the painted edge out).
GRADE_RANK_BUILT = 100      # added to a built (paved / cobble) road's class rank: above every unpaved road's
GRADE_RANK_NONE = -1        # a plan that is no road (a railway's bed): gives way to none, holds none


def dug_rank(rank):
    """The rank of a road dug out under a deck (_lower_underpasses): below 0, as GRADE_RANK_NONE's (it gives way to none
    and holds none), with its own rank kept in it: gradebins reads it back (-2 - rank) where a road it runs along
    outranks it (GitHub #1707). Pure."""
    return rank if rank < 0 else -2 - rank




def roads_ground_points(g, la, lo, base):
    """base (the ground at the points la, lo) graded by the roads' plans alone, each point read on its own by the
    planner of its region (g: a _Planner, a PlanStore's, or a Grader over the store): the one road-stage sampler of
    the tunnels' stores (the grading's _roads_ground, the blocks' and the tiles' TunnelProfiles.stage), so a point's
    height is the same whichever store asks and whatever other points it asks with (a batch takes in the plans of every
    cell its points' box reaches, Codex round 2)."""
    la = np.asarray(la, np.float64)
    lo = np.asarray(lo, np.float64)
    base = np.asarray(base, np.float64)
    if base.size == 0:
        return base
    store = getattr(g, "store", None)
    la_, lo_, b = la.ravel(), lo.ravel(), base.ravel()
    out = np.array(b, np.float64, copy=True)
    for q in range(len(b)):
        pl = g if store is None else store.planners_of(la_[q:q + 1], lo_[q:q + 1])[0][0]
        out[q] = pl.apply(la_[q:q + 1], lo_[q:q + 1], b[q:q + 1], ROAD_LIFT, roads_only=True)[0]
    return out.reshape(base.shape)


def grade_rank(spec):
    """A road's rank in grade_points' blend: a built surface first, then its class (road_rank). Pure."""
    return (GRADE_RANK_BUILT if spec.kind in roadsmod.BUILT else 0) + road_rank(spec)


def _nearest_on(p, x, y):
    """(distance, height, arc position from p's nearer end) of the point of Plan p's centreline nearest (x, y)
    (native/earthfast planset.rs)."""
    import fast
    fast.require(211, "plan_nearest_on")
    return fast._ef.plan_nearest_on(np.asarray(p.xy, np.float64), np.asarray(p.z, np.float64), float(x), float(y))


def _plan_lines(ps):
    """(xy (n, 2), off (plans + 1,), z (n,)): the Plans ps' vertices one after another, plan j's from off[j] to
    off[j + 1] (the planset kernels' plans)."""
    f64 = np.float64
    off = np.zeros(len(ps) + 1, np.int64)
    if not ps:
        return np.zeros((0, 2)), off, np.zeros(0)
    xys = [np.asarray(p.xy, f64)[:, :2] for p in ps]
    np.cumsum([len(a) for a in xys], out=off[1:])
    xy = np.ascontiguousarray(np.concatenate(xys), f64)
    z = np.ascontiguousarray(np.concatenate([np.asarray(p.z, f64).reshape(-1) for p in ps]), f64)
    return xy, off, z


def _plan_ranks(ps, specs):
    """(plans,) int64: each plan's grade_rank (from its Spec, -10**9 where none) or, without specs, its own rank."""
    if specs is not None:
        return np.array([grade_rank(sp) if sp is not None else -10 ** 9 for sp in specs], np.int64)
    return np.array([int(getattr(p, "rank", GRADE_RANK_NONE)) for p in ps], np.int64)


def _raised(p, z, widen=True):
    """Plan p at the heights z, on its own line: what a cell's passes over its roads carry over (widen: its hairpins'
    and tapers' too). The marks of a tunnel's own plans are no ground road's here,
    nor is the mark of a tunnel's portal kept (Plan.mouth, only the plans _mouth_high lowers have it): with it a ramp out of
    a tunnel stayed 4 m down in front of the street that crosses there without a lid (Porte Maillot, Paris)."""
    q = Plan(p.xy, z, p.half, p.abut, p.cut, p.road_half)
    q.rid, q.max_wall, q.bank = p.rid, p.max_wall, getattr(p, "bank", None)
    q.rank = getattr(p, "rank", GRADE_RANK_NONE)
    q.steep = getattr(p, "steep", False)
    if widen:
        set_widen(q, getattr(p, "widen", None))
    return q


def _replan(p, xy, z, abut=None, cut=False):
    """A new Plan of p's road on line xy / heights z (abut: its ends' abutments, p's by default; cut: p's cuttings
    kept, else none), p's other attributes carried over."""
    q = Plan(xy, z, p.half, p.abut if abut is None else abut, p.cut if cut else None, p.road_half)
    q.rid, q.max_wall, q.bank = p.rid, p.max_wall, getattr(p, "bank", None)
    q.rank = getattr(p, "rank", GRADE_RANK_NONE)
    q.steep = bool(getattr(p, "steep", False))
    q.open_tunnel = bool(getattr(p, "open_tunnel", False))
    q.tunnel_ramp = bool(getattr(p, "tunnel_ramp", False))
    q.tunnel_mouth = bool(getattr(p, "tunnel_mouth", False))
    q.surface_width = getattr(p, "surface_width", False)
    set_widen(q, getattr(p, "widen", None))
    return q


def couple_neighbours(plans, specs, trend):
    """NEIGHBOUR_* above: plans (in place) running alongside a higher- or equal-ranked one take its height plus the ground's
    fall between them. specs: their Specs; trend(xy (n, 2)) -> the far smoother surface's heights there. Plans leading
    onto a bridge (abut) are left as they are, and are no neighbour to follow either."""
    rank = np.array([road_rank(sp) for sp in specs])
    order = sorted(range(len(plans)), key=lambda j: (-rank[j], j))
    reach = NEIGHBOUR_GAP_M
    boxes = np.array([[p.xy[:, 0].min(), p.xy[:, 1].min(), p.xy[:, 0].max(), p.xy[:, 1].max()] for p in plans],
                     np.float64).reshape(-1, 4)
    cos_par = dmath.cos(math.radians(NEIGHBOUR_PARALLEL_DEG))
    ends = np.array([[p.xy[0, :2], p.xy[-1, :2]] for p in plans], np.float64).reshape(-1, 2, 2)
    for j in order:
        p = plans[j]
        if len(p.xy) < 2 or p.abut[0] or p.abut[1]:
            continue
        P = np.asarray(p.xy, np.float64)[:, :2]
        g = np.gradient(P, axis=0)
        tdir = g / np.maximum(dnp.hypot(g[:, 0], g[:, 1]), 1e-9)[:, None]
        pad = reach + p.road_half + 20.0
        cand = np.flatnonzero((rank >= rank[j]) & (boxes[:, 0] <= boxes[j, 2] + pad) & (boxes[:, 2] >= boxes[j, 0] - pad)
                              & (boxes[:, 1] <= boxes[j, 3] + pad) & (boxes[:, 3] >= boxes[j, 1] - pad))
        best_w = np.zeros(len(P))
        best_q = np.zeros((len(P), 2))
        best_zq = np.zeros(len(P))
        for k in cand:
            q = plans[k]
            if k == j or len(q.xy) < 2 or q.abut[0] or q.abut[1] or q.rid == p.rid:
                continue
            # (roads that meet at a node are a junction, snap_junctions': a road's two parts either side of a junction, a
            # slip road leaving its motorway)
            if dnp.hypot(*(ends[j][:, None, :] - ends[k][None, :, :]).reshape(-1, 2).T).min() <= CHAIN_JOIN_M:
                continue
            a, b = q.xy[:-1, :2], q.xy[1:, :2]
            d = b - a
            ll = np.maximum((d * d).sum(1), 1e-12)
            t = np.clip(((P[:, None, 0] - a[None, :, 0]) * d[None, :, 0] + (P[:, None, 1] - a[None, :, 1]) * d[None, :, 1])
                        / ll[None, :], 0.0, 1.0)
            qx = a[None, :, 0] + t * d[None, :, 0]
            qy = a[None, :, 1] + t * d[None, :, 1]
            dist = dnp.hypot(qx - P[:, None, 0], qy - P[:, None, 1])
            si = dist.argmin(1)
            r_ = np.arange(len(P))
            dmin = dist[r_, si]
            gap = dmin - q.road_half - p.road_half
            sdir = d[si] / np.sqrt(ll[si])[:, None]
            par = np.abs((tdir * sdir).sum(1)) >= cos_par
            u = np.clip((gap - NEIGHBOUR_FULL_M) / max(NEIGHBOUR_GAP_M - NEIGHBOUR_FULL_M, 1e-9), 0.0, 1.0)
            w = (1.0 - u * u * (3.0 - 2.0 * u)) * par * (gap <= NEIGHBOUR_GAP_M)
            w *= 1.0 if rank[k] > rank[j] else 0.5
            zq = q.z[si] + (q.z[si + 1] - q.z[si]) * t[r_, si]
            take = w > best_w
            best_w[take] = w[take]
            best_q[take] = np.c_[qx[r_, si], qy[r_, si]][take]
            best_zq[take] = zq[take]
        on = best_w > 0
        if not on.any():
            continue
        idx = np.flatnonzero(on)
        f = np.asarray(trend(np.vstack([P[idx], best_q[idx]])), np.float64)
        target = best_zq[idx] + (f[:len(idx)] - f[len(idx):])
        diff = target - p.z[idx]
        keep = np.abs(diff) <= NEIGHBOUR_MAX_M
        delta = np.zeros(len(P))
        wt = np.zeros(len(P))
        delta[idx[keep]] = best_w[idx[keep]] * diff[keep]
        wt[idx[keep]] = best_w[idx[keep]]
        if not wt.any():
            continue
        # smoothed along the road (a Gaussian over arc length), as a fraction of the coupled share: it fades out where the
        # neighbour ends instead of stepping
        s_ = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(P, axis=0).T))]
        kern = dnp.exp(-0.5 * dnp.sq((s_[:, None] - s_[None, :]) / NEIGHBOUR_SMOOTH_M))
        kern /= kern.sum(1, keepdims=True)
        p.z = np.asarray(p.z, np.float64) + dnp.matmul(kern, delta)


def snap_junctions(plans, specs):
    """A side road's end at a junction takes the height of the road it joins, eased in over
    JUNCTION_TAPER_M along the side road (each road is smoothed on its own: a side road met the main road up to a metre
    off, blended over BLEND_R only: a bump at every turn-off). Plans are changed in place, the higher ranks first, so
    a residential street joining a tertiary road meets it at its already adjusted height. With the coarse easing
    (BNE_COARSE_EASE=1) also the crossings (GitHub #414, Perm: service roads crossing a primary at a shared node stood
    as 4-5 m walls across it): where a road runs over a higher-ranked road's carriageway away from its own ends, it takes
    that road's height there. A one-way's end moved to its own lane of a two-way road of its class (oneway_joins) takes
    that road's height too. plans: [Plan], specs: their Specs. In Rust (earthfast.snap_junctions: 15 CPU-s of a
    teleport's road plans in Python, 2026-10-30)."""
    if not plans:
        return
    rank = np.array([road_rank(sp) for sp in specs], np.int64)
    js = _Junctions(plans, [bool(getattr(sp, "oneway", False)) for sp in specs])
    changed = js.snap(rank)
    # (a road joining one that the hold changed meets it at its new height: snapped again)
    if _hold_junction_corridors(js, rank, changed):
        _hold_junction_corridors(js, rank, js.snap(rank))
    js.store()


class _Junctions:
    """snap_junctions' plans as earthfast's flat arrays, made once for all its passes (each pass made them again:
    0.2-0.4 CPU-s per 16 road tiles), their heights kept here between the passes; store() puts them back on the plans
    changed."""

    def __init__(self, plans, oneway=None):
        import fast
        fast.require(726, "snap_junctions' oneway")
        # (a one-way's end moved to its lane beside a two-way's of its class, oneway_joins, comes to that road's height,
        # GitHub #1681)
        fast.require_abi("SNAP_JUNCTIONS_ABI", 2, "the junctions' heights")
        self.kw = {} if oneway is None else {"oneway": np.array(oneway, np.uint8)}
        self.plans = plans
        n = [len(p.xy) for p in plans]
        self.off = np.concatenate([[0], np.cumsum(n)]).astype(np.int64)
        self.xy = np.ascontiguousarray(np.concatenate([np.asarray(p.xy, np.float64)[:, :2] for p in plans])
                                       .reshape(-1, 2))
        self.z = np.ascontiguousarray(np.concatenate([np.asarray(p.z, np.float64) for p in plans]))
        self.half = np.array([p.road_half for p in plans], np.float64)
        # (an end at a tunnel's portal cut into the hill joins nothing beside it either: _mouth_high)
        self.abut = np.array([[bool(a or m) for a, m in zip(p.abut, getattr(p, "mouth", (False, False)))]
                              for p in plans], np.uint8).reshape(-1, 2)
        self.boxes = np.ascontiguousarray(np.array([q.bbox for q in plans], np.float64).reshape(-1, 4))
        self.touched = np.zeros(len(plans), bool)

    def snap(self, rank):
        """One pass of earthfast.snap_junctions; the plans it changed (bool array)."""
        import fast
        self.z, changed = fast._ef.snap_junctions(self.xy, self.z, self.off, rank, self.half, self.abut, self.boxes,
                                                  JUNCTION_REACH_M, JUNCTION_END_M, JUNCTION_TAPER_M, JUNCTION_MAX_M,
                                                  bool(COARSE_EASE_ON), **self.kw)
        changed = np.asarray(changed, bool)
        self.touched |= changed
        return changed

    def store(self):
        off = self.off
        for j in np.flatnonzero(self.touched):
            self.plans[j].z = self.z[off[j]:off[j + 1]].copy()


def _hold_junction_corridors(js, rank, changed):
    """A side road's end snapped to a wide road (snap_junctions) holds that road's height, at the nearest point of it,
    across its carriageway and shoulder (JUNCTION_HOLD_PAD_M), then returns to the profile the snap gave it at most
    JUNCTION_HOLD_GRADE steep. The snap eases from the end's first vertex, so on a 13 m trunk the next vertices lay on
    its lanes already 45-90 cm low, and the ground under the lane was blended down to them: a trench across the lane at
    a track's junction (48.83116, 29.33644, the user 2026-11-02; a hole the car took at speed). Only ends the snap
    changed and the road itself reaches (not a bridge abutment, not a gap the snap left as it was); a road shorter than
    three corridors, or one that does not meet its own profile again within its first half, is left as the snap made
    it. A second call changes nothing (the held heights and the limited grade stay). js: _Junctions (its heights changed
    in place); True when any was. In Rust (earthfast.hold_junction_corridors: 1.2 CPU-s per 16 road tiles in numpy)."""
    import fast
    if not changed.any():
        return False
    js.z, held = fast._ef.hold_junction_corridors(js.xy, js.z, js.off, rank, js.half, js.abut, js.boxes,
                                                  np.ascontiguousarray(changed, np.uint8), JUNCTION_REACH_M,
                                                  JUNCTION_HOLD_PAD_M, JUNCTION_HOLD_GRADE)
    held = np.asarray(held, bool)
    js.touched |= held
    return bool(held.any())


# Junction pads (the user, 2026-10-29: "lower ranked roads impacting higher ranked ones ... side streets coming in from a
# sloped hill create bumps and likewise dips on the lower side"; "roads facing each other having more influence ... especially
# when the facing roads are the same class"). grade_points blends every road's flat cross-section by distance alone, so
# inside a junction each road pulls the ground toward its own surface: where they disagree (equal ranks, which never
# snap; a road crossing another with no node; a crossroads on a slope, which no set of flat cross-sections can meet) the
# middle of the junction is a compromise, a bump on one side and a dip on the other. Weighting the blend by rank only
# moves the compromise (and needs the Rust loop changed); here every road is made to agree instead, so the blend's
# weights no longer matter there:
#   - each branch at a node (a road's end; or a road crossing another's centreline away from its ends: two branches)
#     gets an authority, its class's weight (PAD_CLASS_W) times its "through" factor (a branch with another one facing
#     it, PAD_FACE_DEG: a through road; a T's stem keeps PAD_STEM_F), normalised by the node's strongest, ** PAD_GAMMA;
#   - one plane is fitted to the branches' heights at the node and their grades leaving it, weighted by authority (and
#     pulled level by PAD_RIDGE): a T on a hillside is the main road's own grade and height, with next to no tilt
#     across it; a crossroads of equal roads a plane that matches both their grades;
#   - over the pad (each branch out to the other branches' cores + PAD_LANDING_M) every road lies on that plane: its
#     centreline height and its cross slope (Plan.bank: grade_points tilts its core by it), then back to its own
#     profile and cross slope over JUNCTION_TAPER_M / PAD_BANK_TAPER_M.
# The strongest road is all but unchanged (the plane is its own surface); the others warp to it, as real junctions are
# built. BNE_JUNCTION_PAD=1: on (off by default: NEIGHBOUR_ON).
PAD_ON = os.environ.get("BNE_JUNCTION_PAD", "0") == "1"
PAD_CLASS_W = {"motorway": 1.0, "trunk": 0.9, "primary": 0.8, "secondary": 0.65, "tertiary": 0.5,
               "residential": 0.35, "unclassified": 0.35, "living_street": 0.3, "service": 0.2, "track": 0.15}
PAD_OTHER_W = 0.25          # a class not listed
PAD_LINK_F = 0.75           # a slip road: its class's weight times this
PAD_UNBUILT_F = 0.6         # a gravel / dirt road: times this
PAD_FACE_DEG = (120.0, 160.0)   # angle to the most opposite other branch: no through road under the first, fully at it
PAD_STEM_F = 0.35           # a branch with none facing it keeps this share of its class's weight
PAD_GAMMA = 2.0             # authority = (weight / the node's strongest) ** this
PAD_MIN = 0.02
PAD_FIT_POW = 2.0           # the plane fitted with the authorities ** this (the strongest road all but decides it)
PAD_GRADE_M = 15.0          # m along a branch its grade leaving the node is taken over
PAD_FLAT_W = 1.0            # how much a road wants its own cross section across it, against its grade along it
PAD_RIDGE = 0.05            # the plane's tilt pulled to level with this weight (an authority is at most 1)
PAD_MAX_TILT = 0.15         # never steeper (bad data)
PAD_LANDING_M = 3.0         # m past the other branches' cores the pad reaches ...
PAD_LANDING_MINOR_M = 0.5   # ... on a branch weighing less than PAD_LANDING_MIN_W (a track, a driveway)
PAD_LANDING_MIN_W = 0.3
PAD_MIN_SIN = 0.35          # (a branch at a shallow angle: its core reaches along the other at most 1 / this)
PAD_REACH_F = 0.4           # a pad reaches at most this share of the branch (a short part keeps the rest to climb)
PAD_BANK_TAPER_M = 15.0     # m the cross slope returns to the road's own over
PAD_TAPERS_M = (8.0, 12.0, 16.0, 24.0, 32.0)    # m: the shorter eases back to a road's own profile (pad's edge on)
PAD_SINK_M = 0.25           # m a road is let sink under (or stand over) its own profile on the ease, past the pad's step
PAD_CROSS_MAX_M = 1.5       # m: two roads crossing with no node further apart than this are not at grade (left)
PAD_MIN_DELTA_M = 0.01      # m: a smaller change is not made
PAD_GRID_M = 32.0           # m: the crossing search's buckets
PAD_MIN_PART_M = 20.0       # m: a branch shorter than this (to its part's end) is left out of the pad


def pad_class_w(spec):
    """A road's own weight at a junction by its class (PAD_CLASS_W), less for a slip road or an unbuilt one. Pure."""
    cls = spec.cls or ""
    w = PAD_CLASS_W.get(cls.removesuffix("_link"), PAD_OTHER_W)
    if cls.endswith("_link") or getattr(spec, "link", False):
        w *= PAD_LINK_F
    if spec.kind not in roadsmod.BUILT:
        w *= PAD_UNBUILT_F
    return w


def pad_authority(weights, dirs):
    """The authority (0, 1] of each branch at one node: weights (n,) by class (pad_class_w), dirs (n, 2) the way each
    leaves the node. A branch with another facing it (PAD_FACE_DEG; fully only one of its own weight) is through, a stem
    keeps PAD_STEM_F of its weight;
    then each over the node's strongest, ** PAD_GAMMA. Equal through roads all 1. Pure."""
    w = np.asarray(weights, np.float64)
    n = len(w)
    if n < 2:
        return np.ones(n)
    d = np.asarray(dirs, np.float64).reshape(n, 2)
    d = d / np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-12)[:, None]
    cos = np.clip(dnp.matmul(d, d.T), -1.0, 1.0)
    np.fill_diagonal(cos, 1.0)
    lo, hi = PAD_FACE_DEG
    u = np.clip((np.degrees(dnp.arccos(cos)) - lo) / (hi - lo), 0.0, 1.0)
    # (facing: by angle, and fully only by a branch of its own weight: a street across a primary from a driveway is
    # hardly a through road)
    sim = np.minimum(w[:, None], w[None, :]) / np.maximum(np.maximum(w[:, None], w[None, :]), 1e-12)
    face = (u * u * (3.0 - 2.0 * u) * sim).max(axis=1)
    raw = w * (PAD_STEM_F + (1.0 - PAD_STEM_F) * face)
    top = raw.max()
    if top <= 0:
        return np.ones(n)
    return np.clip(dnp.power(raw / top, PAD_GAMMA), PAD_MIN, 1.0)


def pad_plane(z, grades, dirs, auth, cross=None):
    """(z0, g (2,)): the plane z0 + g . (p - node) fitted to the branches' heights z (n,) at the node, their grades (n,)
    along dirs (n, 2) leaving it and their own cross slopes (cross (n,), toward each branch's left; None: level),
    weighted by auth (n,) (a road wants its own grade along it and its own cross section across it, PAD_FLAT_W), the
    tilt pulled level by PAD_RIDGE and capped at PAD_MAX_TILT. Pure."""
    z, gr, a = (np.asarray(v, np.float64) for v in (z, grades, auth))
    cr = np.zeros(len(a)) if cross is None else np.asarray(cross, np.float64)
    d = np.asarray(dirs, np.float64).reshape(-1, 2)
    d = d / np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-12)[:, None]
    nl = np.c_[-d[:, 1], d[:, 0]]
    z0 = float((a * z).sum() / max(a.sum(), 1e-12))
    # least squares: a_i (g . d_i - grade_i)^2 + PAD_FLAT_W a_i (g . n_i - cross_i)^2 + PAD_RIDGE |g|^2
    M = (a[:, None, None] * (d[:, :, None] * d[:, None, :] + PAD_FLAT_W * nl[:, :, None] * nl[:, None, :])).sum(0) \
        + PAD_RIDGE * np.eye(2)
    g = dnp.solve(M, (a[:, None] * (d * gr[:, None] + PAD_FLAT_W * nl * cr[:, None])).sum(0))
    t = float(dnp.hypot(*g))
    if t > PAD_MAX_TILT:
        g *= PAD_MAX_TILT / t
    return z0, g


def _arcs(p):
    return np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(np.asarray(p.xy, np.float64)[:, :2], axis=0).T))]


def _pad_nodes(plans, rank, boxes):
    """[(node xy (2,), [(plan j, arc at the node, direction +1 / -1)])]: the plans' ends joined within CHAIN_JOIN_M
    (three branches or more, or two of different roads at an angle), and the at-grade crossings of two plans away from
    their ends (two branches each)."""
    ends = []
    for j, p in enumerate(plans):
        if len(p.xy) < 2:
            continue
        s = _arcs(p)
        for e, (arc, sgn) in enumerate(((0.0, 1), (float(s[-1]), -1))):
            if p.abut[e]:
                continue
            ends.append((j, arc, sgn, float(p.xy[-1 if e else 0, 0]), float(p.xy[-1 if e else 0, 1])))
    nodes = []
    if ends:
        xy = np.array([[e[3], e[4]] for e in ends])
        used = np.zeros(len(ends), bool)
        order = np.argsort(xy[:, 0], kind="stable")
        sx = xy[order, 0]
        for ii, i in enumerate(order):
            if used[i]:
                continue
            lo = np.searchsorted(sx, xy[i, 0] - CHAIN_JOIN_M)
            hi = np.searchsorted(sx, xy[i, 0] + CHAIN_JOIN_M, side="right")
            grp = [int(k) for k in order[lo:hi] if not used[k] and math.hypot(*(xy[k] - xy[i])) <= CHAIN_JOIN_M]
            used[grp] = True
            br = [(ends[k][0], ends[k][1], ends[k][2]) for k in grp]
            # (and a road going on through the node in one part: two branches)
            x, y = float(xy[i, 0]), float(xy[i, 1])
            mine = {b[0] for b in br}
            for k in np.flatnonzero((boxes[:, 0] <= x) & (x <= boxes[:, 2]) & (boxes[:, 1] <= y) & (y <= boxes[:, 3])):
                if int(k) in mine or len(plans[k].xy) < 2:
                    continue
                dist, _zq, from_end = _nearest_on(plans[k], x, y)
                if dist <= CHAIN_JOIN_M and from_end >= JUNCTION_END_M:
                    sk = _arcs(plans[k])
                    A = np.asarray(plans[k].xy, np.float64)[:, :2]
                    dd = A[1:] - A[:-1]
                    ll = np.maximum((dd * dd).sum(1), 1e-12)
                    t = np.clip(((x - A[:-1, 0]) * dd[:, 0] + (y - A[:-1, 1]) * dd[:, 1]) / ll, 0.0, 1.0)
                    m = int(np.argmin(dnp.hypot(A[:-1, 0] + t * dd[:, 0] - x, A[:-1, 1] + t * dd[:, 1] - y)))
                    at = float(sk[m] + t[m] * (sk[m + 1] - sk[m]))
                    br += [(int(k), at, 1), (int(k), at, -1)]
            if len({plans[b[0]].rid for b in br}) < 2:
                continue        # (one road's own parts: its chain)
            nodes.append((xy[i].copy(), br))
    # crossings with no node: proper intersections of two plans' centrelines, each away from both plans' ends (every
    # segment bucketed on a PAD_GRID_M grid, the pairs within a bucket tested at once)
    segs = [(j, np.asarray(p.xy, np.float64)[:, :2]) for j, p in enumerate(plans) if len(p.xy) >= 2]
    if not segs:
        return nodes
    P0 = np.concatenate([xy[:-1] for _j, xy in segs])
    P1 = np.concatenate([xy[1:] for _j, xy in segs])
    J = np.concatenate([np.full(len(xy) - 1, j) for j, xy in segs])
    K = np.concatenate([np.arange(len(xy) - 1) for _j, xy in segs])
    rid = np.array([p.rid for p in plans])
    lo = np.floor(np.minimum(P0, P1) / PAD_GRID_M).astype(np.int64)
    hi = np.floor(np.maximum(P0, P1) / PAD_GRID_M).astype(np.int64)
    nx_ = hi[:, 0] - lo[:, 0] + 1
    ny_ = hi[:, 1] - lo[:, 1] + 1
    cnt = nx_ * ny_
    sid = np.repeat(np.arange(len(P0)), cnt)
    loc = np.arange(len(sid)) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    cx = lo[sid, 0] + loc % np.repeat(nx_, cnt)
    cy = lo[sid, 1] + loc // np.repeat(nx_, cnt)
    key = cx * 2000003 + cy
    o = np.argsort(key, kind="stable")
    key, sid = key[o], sid[o]
    start = np.r_[0, np.flatnonzero(np.diff(key)) + 1]
    size = np.diff(np.r_[start, len(key)])
    gsize = np.repeat(size, size)
    lidx = np.arange(len(key)) - np.repeat(start, size)
    m = gsize - 1 - lidx                        # partners after each one in its bucket
    ia = np.repeat(np.arange(len(key)), m)
    ib = ia + (np.arange(len(ia)) - np.repeat(np.cumsum(m) - m, m)) + 1
    sa_, sb_ = sid[ia], sid[ib]
    keep = (J[sa_] != J[sb_]) & (rid[J[sa_]] != rid[J[sb_]])
    sa_, sb_ = sa_[keep], sb_[keep]
    if len(sa_):
        pair = np.unique(np.c_[np.minimum(sa_, sb_), np.maximum(sa_, sb_)], axis=0)
        sa_, sb_ = pair[:, 0], pair[:, 1]
        r = P1[sa_] - P0[sa_]
        t_ = P1[sb_] - P0[sb_]
        qp = P0[sb_] - P0[sa_]
        den = r[:, 0] * t_[:, 1] - r[:, 1] * t_[:, 0]
        with np.errstate(divide="ignore", invalid="ignore"):
            u = (qp[:, 0] * t_[:, 1] - qp[:, 1] * t_[:, 0]) / den
            v = (qp[:, 0] * r[:, 1] - qp[:, 1] * r[:, 0]) / den
        hit = np.flatnonzero((np.abs(den) > 1e-12) & (u >= 0) & (u < 1) & (v >= 0) & (v < 1))
        arcs = {}
        for h in hit:
            j, k = int(J[sa_[h]]), int(J[sb_[h]])
            for x in (j, k):
                if x not in arcs:
                    arcs[x] = _arcs(plans[x])
            sj, sk = arcs[j], arcs[k]
            i, mm = int(K[sa_[h]]), int(K[sb_[h]])
            a_arc = float(sj[i] + u[h] * (sj[i + 1] - sj[i]))
            b_arc = float(sk[mm] + v[h] * (sk[mm + 1] - sk[mm]))
            if min(a_arc, sj[-1] - a_arc) < JUNCTION_END_M or min(b_arc, sk[-1] - b_arc) < JUNCTION_END_M:
                continue    # (at an end: a node, found above, or a near miss)
            nodes.append((P0[sa_[h]] + u[h] * r[h], [(j, a_arc, 1), (j, a_arc, -1), (k, b_arc, 1), (k, b_arc, -1)]))
    return nodes


def junction_pads(plans, specs, nodes=None):
    """PAD_* above: the plans (in place) at every node lie on one plane over the junction's pad, its height and tilt
    weighted by each branch's authority (rank, and whether a branch faces it). plans: [Plan], specs: their Specs;
    nodes: a previous call's (the same plans' lines, other heights: the pass after the dips). Returns the nodes."""
    if not PAD_ON or len(plans) < 2:
        return nodes
    rank = np.array([road_rank(sp) for sp in specs])
    if nodes is None:
        boxes = np.array([q.bbox for q in plans], np.float64).reshape(-1, 4)
        nodes = _pad_nodes(plans, rank, boxes)
    # the strongest junctions first: a short part between two takes the stronger one's pad
    nodes.sort(key=lambda nd: (-max(rank[b[0]] for b in nd[1]), float(nd[0][0]), float(nd[0][1])))
    arcs = {}
    for node, br in nodes:
        for j, _a, _s in br:
            if j not in arcs:
                arcs[j] = _arcs(plans[j])
        crossing = all(0.0 < arc < float(arcs[j][-1]) for j, arc, _s in br)
        info = []
        for j, arc, sgn in br:
            p = plans[j]
            s = arcs.get(j)
            if s is None:
                s = arcs[j] = _arcs(p)
            avail = float(s[-1] - arc) if sgn > 0 else float(arc)
            if avail < PAD_MIN_PART_M:
                continue            # (a median's crossover, a short link: its two ends' landings, snap_junctions)
            look = min(CHAIN_LOOK_M, avail)
            px_ = dnp.interp(arc + sgn * look, s, p.xy[:, 0]) - dnp.interp(arc, s, p.xy[:, 0])
            py_ = dnp.interp(arc + sgn * look, s, p.xy[:, 1]) - dnp.interp(arc, s, p.xy[:, 1])
            gl = min(PAD_GRADE_M, avail)
            z_n = float(dnp.interp(arc, s, p.z))
            grade = (float(dnp.interp(arc + sgn * gl, s, p.z)) - z_n) / gl
            b_n = 0.0 if p.bank is None else float(dnp.interp(arc, s, p.bank)) * sgn     # (toward the branch's left)
            info.append((j, arc, sgn, avail, np.array([px_, py_]), z_n, grade, pad_class_w(specs[j]), b_n))
        if len(info) < 2 or len({plans[i[0]].rid for i in info}) < 2:
            continue
        if len(info) == 2 and float(dnp.matmul(info[0][4], info[1][4])) < -dmath.cos(math.radians(PAD_FACE_DEG[0])) * \
                math.hypot(*info[0][4]) * math.hypot(*info[1][4]):
            continue                # (a road going on into its next part: its chain's)
        zs = np.array([i[5] for i in info])
        if zs.max() - zs.min() > (PAD_CROSS_MAX_M if crossing else JUNCTION_MAX_M):
            continue                # (a ramp to an overpass, bad data, two roads crossing at two levels: as they were)
        dirs = np.array([i[4] for i in info])
        dirs /= np.maximum(dnp.hypot(dirs[:, 0], dirs[:, 1]), 1e-12)[:, None]
        auth = pad_authority([i[7] for i in info], dirs)
        # (only the node's highest-ranked branch(es) set the pad: a subordinate road's own height may not move the
        # main road's surface at a junction; it lies on the pad and eases to its own profile after it)
        top = max(rank[b[0]] for b in info)
        auth = np.asarray(auth, np.float64).copy()
        for n, b in enumerate(info):
            if rank[b[0]] < top:
                auth[n] = 0.0
        # each branch's tangent at the node: through a road (a branch facing it, PAD_FACE_DEG[1]) the central difference
        # of the two (a crest's or a sag's one-sided grades both lean the same way), else its own grade leaving it
        gr = np.array([i[6] for i in info])
        cosd = dnp.matmul(dirs, dirs.T)
        np.fill_diagonal(cosd, 1.0)
        tang = gr.copy()
        lim = -dmath.cos(math.radians(PAD_FACE_DEG[1]))
        for n in range(len(info)):
            m = int(np.argmin(cosd[n]))
            if cosd[n, m] <= lim:
                tang[n] = 0.5 * (gr[n] - gr[m])
        z0, g = pad_plane(zs, tang, dirs, dnp.power(auth, PAD_FIT_POW), [i[8] for i in info])
        nx, ny = float(node[0]), float(node[1])
        for n, (j, arc, sgn, avail, _d, z_n, _g, _w, _b) in enumerate(info):
            p = plans[j]
            s = arcs[j]
            # the pad along this branch: out to the other branches' cores (at their angle) and PAD_LANDING_M past
            # (a landing past them for a street's traffic to stop on; a track or a driveway climbs from the other's
            # carriageway edge, over its verge)
            street = pad_class_w(specs[j]) >= PAD_LANDING_MIN_W
            land = PAD_LANDING_M if street else PAD_LANDING_MINOR_M
            reach = 0.0
            for m, other in enumerate(info):
                if other[0] == j:
                    continue
                sin = abs(dirs[n, 0] * dirs[m, 1] - dirs[n, 1] * dirs[m, 0])
                if float(dnp.matmul(dirs[n], dirs[m])) > 0 or sin >= PAD_MIN_SIN:      # (not the branch facing it)
                    q = plans[other[0]]
                    reach = max(reach, (q.half if street else q.road_half) / max(sin, PAD_MIN_SIN))
            reach = min(reach + land, PAD_REACH_F * avail)
            d_all = (s - arc) * sgn
            win = np.flatnonzero((d_all >= -1e-9) & (d_all <= reach + JUNCTION_TAPER_M))    # (all it can change)
            if not len(win):
                continue
            d = d_all[win]
            xy = np.asarray(p.xy, np.float64)[:, :2]
            zw = np.asarray(p.z, np.float64)[win]
            # the plane, less the branch's own tangent: added to its profile, its height and tangent at the node become
            # the plane's and its own vertical curve stays (a road the plane is made from is all but unchanged)
            # (by its authority: a weak branch, a side road whose own end is the landing's step, lies on the plane itself)
            flat = z0 + g[0] * (xy[win, 0] - nx) + g[1] * (xy[win, 1] - ny)
            plane = flat + auth[n] * (zw - (z_n + tang[n] * d))
            tan = np.gradient(xy, axis=0)[win] if len(xy) > 1 else np.zeros((len(win), 2))
            tan /= np.maximum(dnp.hypot(tan[:, 0], tan[:, 1]), 1e-12)[:, None]
            bank_plane = g[0] * -tan[:, 1] + g[1] * tan[:, 0]      # (m per m toward the plan's left)
            own_bank = np.zeros(len(win)) if p.bank is None else np.asarray(p.bank, np.float64)[win]
            pad = d <= reach
            if not pad.any():
                continue
            z = zw.copy()
            bank = own_bank.copy()
            z[pad] = plane[pad]
            bank[pad] = bank_plane[pad]
            # back to its own: from the plane (carried on past the pad) to its own profile, the share eased out
            # (cosine): the grade runs on from the pad's without a break (easing the pad edge's height difference
            # alone kept the pad's level to its edge and its own grade right after: a 5-7 % kink there on a hillside)
            # (a track's or a driveway's as short as it must be: a side road leaving up a steep bank, held to the pad's level over a long ease,
            # ran in a trench 2.4 m deep, its own grade 30 %, the user 2026-10-29 at -32.0951, 116.03866: the longest
            # ease of PAD_TAPERS_M, up to JUNCTION_TAPER_M, that sinks it (or raises it) at most PAD_SINK_M more than the
            # pad edge's step faded out would, as a real one's ramp is: short and sharp on a bank, long on a gentle slope)
            de = float(d[pad].max())
            out = d > de
            k_e = int(np.argmax(np.where(pad, d, -np.inf)))
            step_ = abs(float(plane[k_e] - zw[k_e]))     # (the pad edge's own step: kept, whatever the ease)
            longest = max(min(JUNCTION_TAPER_M, 0.5 * avail - de, ease_length(step_, not street)), VERTEX_STEP)
            # (a street keeps its long ease: a junction's grade break is what its drivers feel)
            for taper in [longest] + ([] if street else sorted((t for t in PAD_TAPERS_M if t < longest), reverse=True)):
                w = 0.5 * (1.0 + dnp.cos(np.pi * np.clip((d - de) / taper, 0.0, 1.0)))
                if not out.any() or float((np.abs(w[out] * (plane[out] - zw[out])) - w[out] * step_).max()) <= PAD_SINK_M:
                    break
            btaper = max(min(PAD_BANK_TAPER_M, taper), VERTEX_STEP)
            wb = 0.5 * (1.0 + dnp.cos(np.pi * np.clip((d - de) / btaper, 0.0, 1.0)))
            z[out] += w[out] * (plane[out] - z[out])
            bank[out] += wb[out] * (bank_plane[out] - bank[out])
            if np.abs(z - zw).max() < PAD_MIN_DELTA_M and np.abs(bank - own_bank).max() < 1e-3:
                continue
            znew = np.asarray(p.z, np.float64).copy()
            znew[win] = z
            p.z = znew
            if p.bank is not None or np.abs(bank).max() > 1e-4:
                bnew = np.zeros(len(xy)) if p.bank is None else np.asarray(p.bank, np.float64).copy()
                bnew[win] = bank
                p.bank = bnew
    return nodes


def guard_limits(spec, plan):
    """(grade ceiling, window m, window height m) of a road: its class's, a slip road's and a pass road's more."""
    cls = spec.cls or ""
    base = cls.removesuffix("_link")
    g = GUARD_GRADE.get(base, GUARD_GRADE_OTHER)
    if cls != base:
        g += GUARD_LINK_BONUS
    if plan.steep:
        g += GUARD_MOUNTAIN_BONUS
    n, h = GUARD_WINDOW.get(base, GUARD_WINDOW_OTHER)
    return g, n, h


def grade_guard(plans, specs, bases, skip=()):
    """The cell's finished plans (every pass done) put under the grade ceilings and the window rule, as one graph (see
    GUARD_*): changed in place. bases: each plan's natural profile (the heights before the passes), skip: indices of plans
    left as they are (tunnels). Returns the kernel's stats (changed points, largest change, edges over the ceiling before
    / the worst excess, after / the worst excess, the worst point's index) or None. In Rust (earthfast.grade_guard)."""
    if not plans:
        return None
    import fast
    fast.require(165, "the grade guard")
    n = [len(p.xy) for p in plans]
    off = np.concatenate([[0], np.cumsum(n)]).astype(np.int64)
    xy = np.ascontiguousarray(np.concatenate([np.asarray(p.xy, np.float64)[:, :2] for p in plans]).reshape(-1, 2))
    z = np.ascontiguousarray(np.concatenate([np.asarray(p.z, np.float64) for p in plans]))
    base = np.ascontiguousarray(np.concatenate([np.asarray(b, np.float64) for b in bases]))
    lim = np.array([guard_limits(sp, p) for sp, p in zip(specs, plans)], np.float64).reshape(-1, 3)
    gmax = np.ascontiguousarray(lim[:, 0])
    for k in skip:
        gmax[k] = 0.0
    rank = np.array([road_rank(sp) for sp in specs], np.int64)
    half = np.array([p.road_half for p in plans], np.float64)
    abut = np.array([[bool(p.abut[0]), bool(p.abut[1])] for p in plans], np.uint8).reshape(-1, 2)
    out, stats, changed = fast._ef.grade_guard(xy, z, base, off, gmax, np.ascontiguousarray(lim[:, 1]),
                                               np.ascontiguousarray(lim[:, 2]), rank, half, abut, GUARD_REACH_M,
                                               GUARD_DESIGNED_M, JUNCTION_MAX_M)
    for j in np.flatnonzero(changed):
        plans[j].z = out[off[j]:off[j + 1]].copy()
    return stats


LEG_RID_SHIFT = 44           # PlanPack: a pass road's leg (between hairpins) as rid + leg << this (rids < 2^41; earthfast's
                             # LEG_ROAD_MASK alike)
HAIRPIN_FOLD_RATIO = 0.5      # hairpin_cores: a point of the road's own line this much nearer than along it is another leg


def hairpin_cores(plans, specs, frame):
    """The pass roads' plans among plans ([(fid, Plan)], specs alike) widened, in place, round their widened hairpins
    (roads.hairpin_extra: the drawn road's own widening, on the plan's line): Plan.widen, their cuttings' walls and tops
    moved out by as much. A plan of its own over each hairpin (wider all along it, its ends held at their heights)
    reached the hairpin's other leg and stepped the lanes by up to 18 cm (the Stelvio; the user, 2026-11-01: "Fix the
    bumps"). Returns how many were widened."""
    n = 0
    for (_fid, p), sp in zip(plans, specs):
        if sp is None or not getattr(sp, "mountain", False) or len(p.xy) < 3:
            continue
        ex = roadsmod.hairpin_extra(frame, sp, np.asarray(p.xy, np.float64)[:, :2])
        if ex is None or float(np.max(ex)) < 0.05:
            continue
        ex = np.maximum(np.asarray(ex, np.float64), 0.0)
        # (never over half way to its own other leg: a point of the plan nearer than FOLD_RATIO of the way along to it,
        # across a hairpin's narrow middle; there the wider cores met and blended the legs' heights, a 22 cm dip)
        rows = np.nonzero(ex > 0.0)[0]
        import fast
        fast.require(126, "fold_clearance")
        room = np.asarray(fast._ef.fold_clearance(np.ascontiguousarray(np.asarray(p.xy, np.float64)[:, :2]),
                                                  rows.astype(np.int64), HAIRPIN_FOLD_RATIO)) / 2.0 - p.half
        ex[rows] = np.minimum(ex[rows], np.maximum(room, 0.0))
        if float(ex.max()) < 0.05:
            continue
        set_widen(p, ex)
        if p.cut is not None:
            seg = np.maximum(ex[:-1], ex[1:])
            c = np.asarray(p.cut, np.float64).copy()
            for col in (0, 2, 3, 5):        # (the walls' and the tops' offsets from the centre line)
                c[:, col] += seg
            p.cut = c
        n += 1
    return n


def set_widen(p, widen):
    """Plan p's widen (hairpin_cores; None: none), its box grown to reach as far."""
    p.widen = widen
    if widen is not None and len(widen):
        pad = p.half + float(np.max(widen)) + T_MAX
        xy = np.asarray(p.xy)
        p.bbox = (xy[:, 0].min() - pad, xy[:, 1].min() - pad, xy[:, 0].max() + pad, xy[:, 1].max() + pad)


def shoulder(spec):
    """Metres of flat ground beyond the carriageway edge, on each side."""
    if spec.kind not in roadsmod.BUILT:
        return 0.0
    if getattr(spec, "mountain", False):        # (a pass road between its wall and its parapet: roads._mountain_roads)
        return MOUNTAIN_SHOULDER_M
    street = getattr(spec, "street", None)
    if street is not None:
        attached = [w.width + SIDEWALK_MARGIN_M for _, w in street.walks() if w.setback == 0.]
        if attached:
            return max(attached)
        if spec.urban:
            return SHOULDER_M
        # (a rural lane's street context with no sidewalk: its own small verge below)
    if not spec.urban and spec.cls in RURAL_MINOR_CLASSES:
        return RURAL_MINOR_SHOULDER_M
    if spec.cls in roadsmod.SIDEWALK_CLASSES or (spec.cls == "trunk" and (not spec.oneway
                                                                          or roadsmod._arterial(spec))):
        return spec.walk + SIDEWALK_MARGIN_M
    return SHOULDER_M


def _end_key(xy):
    """An end's place as _tunnel_sections' portals have it."""
    return tuple(np.round(np.asarray(xy, np.float64), 3))


def _open_ends(secs, portals):
    """The ends of the open sections in secs (_tunnel_sections'), and of each covered one shorter than roads.SECTION_MIN_M with a
    portal at one end: it is all mouth, and ground kept from the joint behind it stood in it as a ridge. Pure."""
    out = []
    for f, _s, xy, _z, k in secs:
        xy = np.asarray(xy, np.float64)[:, :2]
        if k and (len(xy) < 2 or float(dnp.hypot(*np.diff(xy, axis=0).T).sum()) >= roadsmod.SECTION_MIN_M
                  or not any(portals.get((str(f), _end_key(xy[e])), True) for e in (0, -1))):
            continue
        out.extend(xy[e] for e in (0, -1) if len(xy))
    return out


def _covered_joints(fid, xy, portals, open_ends, box=None):
    """(first, last): is that end of covered section fid's line xy a joint (portals: _tunnel_sections') where no open section
    begins (open_ends: _open_ends')? Ground kept past such a joint stood across the open one's lanes. Not one outside box
    (x0, y0, x1, y1; None: anywhere): what begins there only the cells it lies in know, and the points near it read theirs too.
    Pure."""
    ends = np.asarray(xy, np.float64)[[0, -1], :2]
    there = np.zeros(2, bool)
    if len(open_ends):
        d = ends[:, None] - np.asarray(open_ends, np.float64).reshape(-1, 2)[None]
        there = (dnp.hypot(d[..., 0], d[..., 1]) < 1.0).any(1)
    return [not portals.get((str(fid), _end_key(xy[e])), True) and not there[e]
            and (box is None or bool(box[0] <= ends[e][0] <= box[2] and box[1] <= ends[e][1] <= box[3])) for e in (0, -1)]


def _past_joints(line, joints):
    """line ((n, 3): x, y, floor) of a covered tunnel going on straight 2 TUNNEL_KEEP_IN_M past each end that is a joint
    with the next covered piece (joints: (first, last)): its ground is kept from TUNNEL_KEEP_IN_M inside its ends, so
    between two pieces 6 m of it were not, and what else is graded there cut pits of half a metre, 7 m deep, in the streets
    over a fork (GitHub #201). Its floor there goes on level. Pure."""
    if len(line) < 2:
        return line
    out = np.array(line, np.float64)
    for (p, q), on in zip(((0, 1), (-1, -2)), joints):
        if on:      # (the end itself moved: the kernel leaves out a point right on a vertex)
            d = (line[p] - line[q]) * np.array([1.0, 1.0, 0.0])    # (a last segment of 0.1 m may slope anyhow)
            out[p] += d * (2.0 * TUNNEL_KEEP_IN_M / max(float(dnp.hypot(d[0], d[1])), 1e-9))
    return out


def _twin_trimmed(secs, portals=None):
    """secs ([(fid, spec, xy, z, kind)]) with the covered sections of twin tunnels (roads.twin_tunnels: side by side,
    one tube round both) cut to the stretch they share: one twin's portal a few metres deeper than the other's, the
    other's ground kept as it is over it (TUNNEL_KEEP_M wide) left the deeper one's approach on the hill there, its road
    mesh a wedge up into their shared mouth (Réunion's Route des Tamarins, GitHub #84). Pure."""
    cov = [n for n, sec in enumerate(secs) if sec[4] and len(sec[2]) >= 2]
    if len(cov) < 2:
        return secs
    parts = [(secs[n][0], secs[n][1], np.asarray(secs[n][2], np.float64), np.asarray(secs[n][3], np.float64), 0.0)
             for n in cov]
    out = list(secs)
    # (portals: _tunnel_sections'; no fork is a pair then, as in the tubes)
    mouths = None if portals is None else {
        str(secs[n][0]): tuple(portals.get((str(secs[n][0]), _end_key(secs[n][2][e])), True) for e in (0, -1)) for n in cov}
    for i, j, _mid, _w in roadsmod.twin_tunnels(parts, mouths):
        for a, b in ((i, j), (j, i)):
            xa, xb = parts[a][2], parts[b][2]
            ub = xb[-1] - xb[0]
            ub = ub / max(float(dnp.hypot(*ub)), 1e-9)
            t = dnp.matmul(xa - xb[0], ub)                   # along b, from its start
            keep = (t >= 0.0) & (t <= float(dnp.matmul(xb[-1] - xb[0], ub)))
            if keep.sum() >= 2 and not keep.all():
                fid, spec, xy, z, kind = secs[cov[a]]
                k = np.flatnonzero(keep)
                out[cov[a]] = (fid, spec, np.asarray(xy)[k[0]:k[-1] + 1], np.asarray(z)[k[0]:k[-1] + 1], kind)
    return out


_UNSET = object()


# .n: the cells this thread read as nothing (their fetch failed a moment ago, RETRY_S): a plan set made over one is not
# kept, whichever thread planned the cell before the set was put in (_plan_set, tq390)
_GAPS = threading.local()
_MAKING = threading.local()     # .stack: the fault scopes of the kept answers this thread is making now (_marked)


def _point_key(xy):
    """The key a kept answer about a point goes by: the point itself, to the bit. Rounded (to half a metre until
    2026-12-29), two road ends near each other shared the answer worked out for whichever was asked first, so a cell's
    plans followed which cells this process had planned before it: 0.28 mm in a ramp in Washington DC."""
    return (float(xy[0]), float(xy[1]))


def _marked(memo, keyfn):
    """A planner's method whose answer is kept in its memory under self.<memo>[keyfn(self, ...)]: what the making
    read short of something (a failed read, the lidar rule: the thread's faults while it ran) is kept with the answer
    and said again to every later reader of the kept one, as _short_read does for plans. An answer made on fallback
    data was read again without a word, by another cell's planning in a clean scope: plans kept as complete, or a
    road stage shared as complete, that were not.
    The marks are written by whoever puts an entry in the memory, in the same hold of the planner's lock as the entry
    itself (_Planner._marks_at, from the making's scope on this thread's _MAKING stack), and read in the same hold of
    the lock as the entry is taken out (_marks_seen: into this call's slot on the thread's _MAKING.seen): the marks
    said are those of the very entry returned, whatever is put in its place a moment later."""
    def deco(fn):
        def run(self, *a, **k):
            import revisit
            st = _MAKING.__dict__.setdefault("stack", [])
            seen = _MAKING.__dict__.setdefault("seen", [])
            seen.append(None)
            try:
                with revisit.scope() as b:
                    st.append(b)
                    try:
                        out = fn(self, *a, **k)
                    finally:
                        st.pop()
            finally:
                m = seen.pop()
            if m:
                if m[0]:
                    revisit.fault(here=True)
                if m[1]:
                    revisit.fault(lidar=True)
            return out
        run.__name__, run.__doc__, run.__qualname__ = fn.__name__, fn.__doc__, fn.__qualname__
        run.marked = (memo, keyfn)
        return run
    return deco


# The errors of the computation itself that leave a fallback persistable (_caught): kept short on purpose. Each is
# raised by arithmetic on values already read, never by reading them, and only counts when nothing was read short
# before it in the making (then the values are the complete data's, and the error the same at every visit).
_COMPUTED = (
    ZeroDivisionError,      # a division by a zero length / span of a degenerate part (two equal vertices)
    FloatingPointError,     # numpy's raised arithmetic errors (np.errstate raise) on such a part
    OverflowError,          # int() / round() of an infinite or huge value computed from it
)


def _caught(e):
    """In a handler that goes on with a fallback ("... rather than no grading"): pools.Abandoned goes on up (a job of
    a place the player left is never planned on). Any other error makes what is built on the fallback short
    (revisit.fault: not kept for later visits, made again), whatever its type: a malformed survey array raises a
    ValueError or IndexError deep in a kernel as readily as a failed read raises an OSError, and a fallback kept as
    complete would stay after the source was repaired. Only the few errors of _COMPUTED, in a making that read
    nothing short, leave it persistable; those are logged with the cell (WARNING), to be found and fixed: marked
    short, a place with one would never be kept, which costs speed and never a wrong world."""
    if type(e).__name__ == "Abandoned":
        raise e
    import revisit
    st = getattr(_MAKING, "stack", None) or revisit._stack()
    clean = not (st and (st[-1].n or st[-1].lidar))
    cell = getattr(_MAKING, "cell", None)
    said = (str(cell), type(e).__name__, str(e)[:80])
    first = said not in _CAUGHT_SAID        # (each once a process: a failing source raises the same error all along)
    if first and len(_CAUGHT_SAID) < 512:
        _CAUGHT_SAID.add(said)
    if clean and isinstance(e, _COMPUTED):
        if first:
            log.warning("grading: cell %s: a fallback after an error of the computation on complete inputs, kept as "
                        "planned: %s: %s", cell, type(e).__name__, e)
        return
    if first:
        log.warning("grading: cell %s: a fallback after %s: %s: what is planned on it is not kept", cell,
                    type(e).__name__, e)
    revisit.fault(here=True)


_CAUGHT_SAID = set()


class _Planner:
    """The road plans of one planning region (geotiles.PLAN_Z), in its frame, per map cell, made once (worker threads;
    it fetches the road cells it lacks). store: the PlanStore it belongs to (its other regions, its settings)."""

    def __init__(self, frame, mapdata, elev, widths=None, store=None, region=None):
        self.frame, self.md, self.elev, self.widths = frame, mapdata, elev, widths
        # (the elevation as read; the plans read it with the bridges it holds under mapped decks taken out: DECK_GROUND_*)
        self.elev_raw = elev
        if DECK_GROUND_ON and elev is not None:
            self.elev = self._elev_decked
        self.store, self.region = store, region
        self.cells = {}
        self.failed = {}        # cell key -> monotonic time of the last failed fetch
        self.lock = threading.Lock()
        self.key_locks = {}     # cell key -> Lock: one thread plans a cell, the others wait for it
        self.covers = {}        # cell key -> [(xy and the floor's height (k, 3), half width)]: the tunnels whose ground over them stays
        self.keeps = {}         # cell key -> [(xy (k, 2), half width)]: the UNGRADED roads' carriageways
        self.opens = {}         # cell key -> [(xy (k, 2), Spec)]: the tunnels' open sections (roads in the open)
        self.dgcells = {}       # cell key -> the corrected decks within reach of it (_cell_deck_patches)
        # (cell key -> its road stage's plans, where its plans replaced some of them (an underwater tunnel's approaches
        # lowered under their own ids, _approach_plans): what a tunnel's portals are graded by, _cell_road_plans)
        self.stages = {}
        # (cell keys whose plans / road stage were made short of something, this session's: whatever reads them is not
        # kept either, _short_read; their own plans not kept for later visits)
        self.short = set()
        self.stage_short = set()
        self._dg_local = threading.local()  # (stack: the corrected decks of the cells this thread is planning)

    # the store's settings (set on the anchors' Graders after they are made): shared: plancache.PlanCache (the cells'
    # plans shared with the server's other processes); wet(lat, lon) -> water depth (m): tunnels under water are left
    # out, as roads.TunnelProfiles leaves them (their "open" sections graded a dam across the river: the Maastunnel's
    # bed raised from -6 m to -0.4 m, storm-ace's GitHub #85); dem: its urgent lane (_plan_missing)
    def _store_attr(name):
        def get(self):
            own = self.__dict__.get("_own_" + name, _UNSET)
            if own is not _UNSET:
                return own
            return getattr(getattr(self, "store", None), name, None)

        def put(self, v):           # (a planner of its own: tests)
            self.__dict__["_own_" + name] = v
        return property(get, put)
    shared = _store_attr("shared")
    wet = _store_attr("wet")
    water = _store_attr("water")
    tunnel_raw = _store_attr("tunnel_raw")
    dem = _store_attr("dem")
    del _store_attr

    def _foreign(self, key):
        """The planner of cell key's region when it is not this one's (None: this one plans it)."""
        if self.store is None:
            return None
        import geotiles
        r = geotiles.region_of_cell(key)
        return None if r == self.region else self.store.planner(r)

    def _import(self, src, key):
        """Cell key planned by src (another region's planner), its vertices mapped exactly into this frame."""
        plans = src._cell_plans(key)
        # (src.lock released before self.lock is taken: two regions importing from each other never nest them in
        # opposite orders, tq460)
        with src.lock:
            if key not in src.cells:            # (its fetch failed: asked again later)
                return []
            short = key in src.short
            keeps, covers, opens = src.keeps.get(key, []), src.covers.get(key, []), src.opens.get(key, [])
            dg = src.dgcells.get(key, [])
            stage = src.stages.get(key)
        import geotiles

        def m(xy):
            return np.c_[geotiles.world_xy_map(src.frame, self.frame, xy[:, :2]), xy[:, 2:]]       # (a cover's floor too)
        got = ([(fid, mapped_plan(p, m)) for fid, p in plans], [(m(xy), hw) for xy, hw in keeps],
               [(m(xy), w) for xy, w in covers], [(m(xy), sp) for xy, sp in opens],
               [(dk, m(line), half, rows) for dk, line, half, rows in dg])
        with self.lock:
            if short:
                self.short.add(key)
            if stage is not None:
                self.stages.setdefault(key, [(fid, mapped_plan(p, m)) for fid, p in stage])
            self.cells.setdefault(key, got[0])
            self.keeps.setdefault(key, got[1])
            self.covers.setdefault(key, got[2])
            self.opens.setdefault(key, got[3])
            self.dgcells.setdefault(key, got[4])
            return self.cells[key]

    def _marks_at(self, memo, key):
        """With self.lock held, as self.<memo>[key] is put in: its marks, from the scope of the making this thread is
        in (_marked's, _MAKING): read short of something, on the lidar rule; none when it was made complete (or put in
        outside any making: nothing to say of it)."""
        st = getattr(_MAKING, "stack", None)
        marks = self.__dict__.setdefault("_marks", {})
        b = st[-1] if st else None
        if b is not None and (b.n or b.lidar):
            marks[(memo, key)] = (bool(b.n), bool(b.lidar))
        else:
            marks.pop((memo, key), None)
        self._marks_seen(memo, key)     # (the maker returns the entry it has just put in)

    def _marks_seen(self, memo, key):
        """With self.lock held, as the entry self.<memo>[key] is taken out to be returned: its marks into the slot of
        the _marked call this thread is in (the innermost: the method whose memory it is)."""
        seen = getattr(_MAKING, "seen", None)
        if seen:
            seen[-1] = self.__dict__.get("_marks", {}).get((memo, key))

    def _short_read(self, keys):
        """Plans (or road stages: stages) of cells keys read: those made short of something make the build reading them
        short too (revisit.fault, in this thread: its own builds alone)."""
        with self.lock:
            short = any(k in self.short or k in self.stage_short for k in keys)
            reads = ([(k, "memo" if k in self.short else "stage") for k in keys
                      if k in self.short or k in self.stage_short] if short and jobtrace.ON else None)
        if short:
            if jobtrace.ON and reads:   # (BNGE_JOBTRACE, tq457: each short plan / stage read, its reader's job)
                for k, src in reads:
                    jobtrace.plan_read(k, src)
            import revisit
            revisit.fault(here=True)

    def _cell_plans(self, key):
        with self.lock:
            got = self.cells.get(key)
            kl = self.key_locks.setdefault(key, threading.Lock())
        if got is not None:
            self._short_read((key,))
            return got
        src = self._foreign(key)
        if src is not None:
            with (jobtrace.locked("l_cell", kl) if jobtrace.ON else kl):    # (tq441: a plan window's wait for it)
                return self._import(src, key)
        with (jobtrace.locked("l_cell", kl) if jobtrace.ON else kl):
            return self._plan_cell(key)

    def _plan_cell(self, key):
        with self.lock:
            got = self.cells.get(key)
            failed = self.failed.get(key)
        if got is not None:
            self._short_read((key,))
            return got
        if failed is not None and time.monotonic() - failed < RETRY_S:
            _note_plans(key, False)
            _GAPS.n = getattr(_GAPS, "n", 0) + 1
            return []               # offline: no block waits on the same failing fetch again
        import xproc
        xproc.check_cancel()        # (a block / road tile of a place a teleport left: not planned for it)
        deleg = getattr(self.store, "delegate", None)
        if deleg is not None and self.shared is not None:
            # (the server's own process: a worker process plans the cell, this thread waits for its plans and reads
            # them below as any other process's, PlanStore.delegate; planned here as before when it could not)
            try:
                if not self.shared.has(key):
                    deleg(key)
            except Exception as e:
                log.debug("grading: cell %s's plans not made elsewhere: %s: %s", key, type(e).__name__, e)
        shared, mine = (self.shared.claim(key) if self.shared is not None else (None, False))
        pt = None                   # (BNGE_JOBTRACE: this cell planned here, its "plan" record)
        try:
            import revisit
            # (this cell's own faults, its scope's: the planning threads of a process plan cells side by side, and
            # another's fault kept this one's complete plans from later visits and baked packs: 2026-11-02)
            b = revisit.begin()
            if shared is not None:
                got = shared
                if self.shared.is_short(key):      # (another process's, made short of something: read so)
                    if jobtrace.ON:     # (BNGE_JOBTRACE, tq457: that read, its reader's job)
                        jobtrace.plan_read(key, "shared")
                    revisit.fault(here=True)
            else:
                import stackdump    # (a slow plan holds every process waiting for it: say where it waits)
                if jobtrace.ON:
                    pt = jobtrace.plan_begin(key)   # (tq441: its thread's CPU and run-queue wait sampled while open)
                watch = stackdump.watch(PLAN_SLOW_S, f"cell {key}'s plans still being made after {PLAN_SLOW_S:.0f} s")
                try:
                    # (the corrected decks within reach of the cell first: its plans' own elevation reads them while
                    # it is planned, _elev_decked; the decks of the cells its plans read anyway, _decks_near's)
                    dg = self._cell_deck_patches(key)
                    stack = self._dg_local.__dict__.setdefault("stack", [])
                    stack.append(self._stack_entry(key, dg))
                    try:
                        got = self._make_cell(key)
                    finally:
                        stack.pop()
                    if got is not None:     # (plans, keeps, covers, opens, corrected decks, road stage or None)
                        got = tuple(got[:4]) + (dg, got[4] if len(got) > 4 else None)
                        with self.lock:
                            theirs = self.__dict__.get("_stage_decks", {}).pop(key, None)
                        if theirs is not None and theirs != deck_patches_id(dg):
                            # (its road stage was another process's, made under other corrected decks than the ones
                            # kept with these plans: one of the two was short of something; not kept for later visits)
                            log.info("grading: cell %s's shared road stage was made under other corrected decks than "
                                     "this process's: its plans are not kept", key)
                            revisit.fault(here=True)
                finally:
                    watch.cancel()
            revisit.end(b)
            whole = b.n == 0 and b.lidar == 0
            if got is None:
                _note_plans(key, False)
                return []
            if shared is not None:      # (another process's: complete when the cache says so)
                known = getattr(self.shared, "known_complete", None)
                _note_plans(key, whole and known is not None and known(key))
            else:
                _note_plans(key, whole)
            if not whole:
                with self.lock:
                    self.short.add(key)     # (whole: its stage's short mark is dropped with the stage, below)
            if not whole and revisit.SITES:
                log.info("revisit: cell %s's plans made short: %s", key, b.why_not())
            if mine:        # (kept for later visits too when complete: nothing it read failed or was missing)
                self.shared.store(key, *got[:5], stage=got[5] if len(got) > 5 else None, persist=whole)
                refused = getattr(self.shared, "refused", None)
                if whole and refused is not None and refused(key):
                    # (planned across a change of the map data's versions: short here too, plancache.store)
                    _note_plans(key, False)
                    with self.lock:
                        self.short.add(key)
        finally:
            revisit.end(b)
            try:
                if mine:
                    self.shared.release(key)
            finally:
                if pt is not None:
                    jobtrace.plan_end(pt, key, mine, b, locals().get("got"))
        plans, keeps, covers, opens = got[:4]
        # (plans kept without their corrected decks, a pinned bundle's: made here, from the map's road data)
        dg = got[4] if len(got) > 4 and got[4] is not None else self._cell_deck_patches(key)
        stage = got[5] if len(got) > 5 else None
        with self.lock:
            if stage is not None:
                self.stages.setdefault(key, stage)
            self.cells.setdefault(key, plans)
            self.keeps.setdefault(key, keeps)
            self.covers.setdefault(key, covers)
            self.opens.setdefault(key, opens)
            self.dgcells.setdefault(key, dg)
            self.__dict__.get("_road_stages", {}).pop(key, None)    # (its road stage: the plans hold it now)
            if whole:
                # (its stage's short mark with it, in this hold: cleared in an earlier one, a reader between them read
                # the old short stage as complete, tq390)
                self.stage_short.discard(key)
            self.__dict__.get("_road_kept", {}).pop(key, None)
            return self.cells[key]

    def _make_cell(self, key):
        """(plans, keeps, covers, opens, stage) of cell key, or None when its roads could not be fetched: its roads'
        plans (_road_stage) and its tunnels' (their open sections and mouths), the tunnels as the process's tunnel
        networks solved them (_tunnel_sections), from the roads' plans alone; stage: the road stage's plans where the
        cell's plans replaced some of them (_approach_plans: the same ids at other heights), else None."""
        got = self._road_stage(key)
        if got is None:
            return None
        feats, plans, keeps = got
        base = plans
        plans = list(plans)
        covers, opens = [], []
        if feats is not None and len(feats):
            portals = {}
            secs = self._tunnel_sections(feats, key, portals=portals)
            covered = {f.rsplit("#", 1)[0] for f, _s, _xy, _z, k in secs if k}
            for fid, spec, xy, z, k in secs:
                if k == 0:
                    whole = fid.rsplit("#", 1)[0] not in covered
                    p = Plan(xy, z, spec.width / 2 + shoulder(spec),
                             road_half=spec.width / 2 + (shoulder(spec) if whole else TUNNEL_EDGE_M))
                    p.rank = grade_rank(spec)
                    # (a tunnel part open all along, no cover anywhere over it: the map's underpass under a deck or lid
                    # the elevation leaves out. A road crossing it is that deck, mapped on the ground over the tunnel:
                    # it eases onto the held carriageway whatever its class, gradebins OPEN_TUNNEL (Kennedybruecke in
                    # Vienna: a bus lane stepped 1.2 m down to it, GitHub #1169). An open stretch by a portal is a real
                    # trench, the roads beside it on the cover: they keep their ground)
                    p.tunnel_ramp = TUNNEL_RAMP_CLEAR
                    p.open_tunnel = OPEN_TUNNEL_EASE and whole
                    plans.append((fid + TUNNEL_TAG, p))
            if roadsmod.UNDERWATER_BOX:
                plans = self._approach_plans(plans, self._approach_profiles(key))
            plans.extend(self._mouth_plans(secs, portals))
            ends, own = _open_ends(secs, portals), self._clip_box(key, TUNNEL_OWN_MARGIN_M)
            covers = [(run, spec.width / 2 + TUNNEL_KEEP_M) for f, spec, xy, z, k in _twin_trimmed(secs, portals) if k
                      for run in self._shallow_runs(_past_joints(
                          np.c_[np.asarray(xy, np.float64)[:, :2], np.asarray(z, np.float64)],
                          _covered_joints(f, xy, portals, ends, own)))]
            opens = [(xy, spec) for _f, spec, xy, _z, k in secs if k == 0]
        # (the plans' roads as the road stage made them, or not: a tunnel's portals are graded by the stage alone,
        # whether its cells are planned yet or not (_cell_road_plans). The lowered approaches under their own ids fed
        # one solve's approach into the next as its ground: Dartford's south portal 0.22 m lower each solve, t1k)
        nt = [(f, p) for f, p in plans if TUNNEL_TAG not in f]
        same = len(nt) == len(base) and all(a[0] == b[0] and a[1] is b[1] for a, b in zip(nt, base))
        return plans, keeps, covers, opens, (None if same else list(base))

    ROAD_STAGES_KEPT = 48       # cells' road stages kept until their cell is planned (_road_stage)

    def _road_stage(self, key):
        """_make_cell_roads(key), made once and kept until the cell's plans are (or ROAD_STAGES_KEPT others came): the
        cell's own planning takes it, and a tunnel network's portals in other cells are graded by it (apply with
        roads_only, _cell_road_plans) while those cells' own plans, which need that network, are not made yet. Under the
        cell's corrected decks (as _plan_cell plans it)."""
        with self.lock:
            memo = self.__dict__.setdefault("_road_stages", OrderedDict())
            got = memo.get(key)
            short = key in self.stage_short     # (with the stage itself: its cell planned whole a moment later clears it)
            kl = self.__dict__.setdefault("_road_stage_locks", {}).setdefault(key, threading.Lock())
        if got is not None:
            self._stage_read(key, short)
            return got
        with (jobtrace.locked("l_stage", kl) if jobtrace.ON else kl):
            with self.lock:
                got = memo.get(key)
                short = key in self.stage_short
            if got is not None:
                self._stage_read(key, short)
                return got
            # (one process of the run makes a cell's road stage, the others wait for it and read it: the shared plan
            # cache's stage_*, earthfast's stageshare. Each made its neighbours' stages again for its own cell's
            # tunnels: a first block's cells planned side by side in four processes cost 13.5 CPU-s each where 6.5
            # were its own, 2026-11-13)
            claim = getattr(self.shared, "stage_claim", None) if self.shared is not None else None
            shared, mine = (None, False)
            # (its claim only when this process makes no other stage meanwhile, _STAGE_CROWD: a block's process plans
            # its cells side by side on one interpreter lock, and a road tile's process waiting for one of those
            # stages waited several times as long as making it itself; such a process still reads the others')
            with _STAGE_CROWD_LOCK:
                alone = _STAGE_CROWD[0] == 0
                _STAGE_CROWD[0] += 1
            if claim is not None:
                try:
                    shared, mine = claim(key, hold=alone)
                except Exception as e:
                    if type(e).__name__ == "Abandoned":
                        with _STAGE_CROWD_LOCK:
                            _STAGE_CROWD[0] -= 1
                        raise
                    log.debug("grading: road stage of %s not shared: %s: %s", key, type(e).__name__, e)
            try:
                if shared is not None:
                    got = self._stage_adopt(key, *shared)
                    if got is not None:
                        return got
                import revisit
                _MAKING.cell = key
                # (the cell's corrected decks inside the stage's own scope: made short of something (a side probe's
                # elevation that failed, a neighbour cell missing: _deck_patches says so at every read), the stage
                # is short too. They were made before the scope: a stage on fallback corrections was kept for the
                # run's other processes as complete, and one of them could keep plans made from it for later visits)
                with revisit.scope() as b:
                    dg = self._cell_deck_patches(key)
                    stack = self._dg_local.__dict__.setdefault("stack", [])
                    stack.append(self._stack_entry(key, dg))
                    try:
                        got = self._make_cell_roads(key)
                    finally:
                        stack.pop()
                if got is not None:
                    with self.lock:
                        if b.n or b.lidar:
                            self.stage_short.add(key)
                        else:
                            self.stage_short.discard(key)
                        memo[key] = got
                        while len(memo) > self.ROAD_STAGES_KEPT:
                            memo.popitem(last=False)
                    if mine:
                        try:
                            self.shared.stage_store(key, got[1], got[2], bool(b.n or b.lidar), deck_patches_id(dg))
                        except Exception as e:      # (the others make it themselves)
                            log.debug("grading: road stage of %s not kept for the run: %s: %s", key,
                                      type(e).__name__, e)
            finally:
                with _STAGE_CROWD_LOCK:
                    _STAGE_CROWD[0] -= 1
                if mine:
                    self.shared.stage_release(key)
            return got

    def _stage_adopt(self, key, plans, keeps, short, decks=None):
        """Cell key's road stage as another process of the run made it (plans, keeps; short: made short of something,
        read so; decks: the identity of the corrected decks it was made under, checked against this process's own
        when it plans the cell: _plan_cell) taken as this process's: (feats, plans, keeps) with the cell's roads as
        _make_cell_roads fetches them, or None when they cannot be fetched (made here then: its failure handled
        there)."""
        try:
            feats = self.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
        except Exception as e:
            log.debug("grading: roads of %s for its shared road stage: %s: %s", key, type(e).__name__, e)
            return None
        got = (feats, plans, keeps)
        with self.lock:
            memo = self.__dict__.setdefault("_road_stages", OrderedDict())
            self.__dict__.setdefault("_stage_decks", {})[key] = decks
            if short:
                self.stage_short.add(key)
            else:
                self.stage_short.discard(key)
            got = memo.setdefault(key, got)
            while len(memo) > self.ROAD_STAGES_KEPT:
                memo.popitem(last=False)
            short = key in self.stage_short
        self._stage_read(key, short, "adopt")
        return got

    def _stage_read(self, key, short=None, src="stage"):
        """Cell key's road stage read from memory: made short of something, the reader is short too (_short_read).
        short: its mark as read in the same hold of the lock as the stage (tq390). src: BNGE_JOBTRACE's plan_read
        source (stage: a memoized stage; adopt: another process's stage taken here, _stage_adopt)."""
        if short is None:
            with self.lock:
                short = key in self.stage_short
        if short:
            if jobtrace.ON:     # (BNGE_JOBTRACE, tq457: that read, its reader's job)
                jobtrace.plan_read(key, src)
            import revisit
            revisit.fault(here=True)

    def _cell_road_plans(self, key):
        """[(fid, Plan)] of cell key's roads alone, without its tunnels' plans (TUNNEL_TAG): its road stage's, whether the
        cell's plans are made (here, by another process: the shared cache; their stage where they replaced some of its
        plans, self.stages) or not. Never plans a tunnel: what a tunnel network's portals are graded by, the same
        whichever cells were planned first."""
        with self.lock:
            got = self.cells.get(key)
            stage = self.stages.get(key)
        if got is None:
            src = self._foreign(key)
            if src is not None:
                import geotiles

                def m(xy):
                    return geotiles.world_xy_map(src.frame, self.frame, xy)
                return [(fid, mapped_plan(p, m)) for fid, p in src._cell_road_plans(key)]
            with self.lock:
                failed = self.failed.get(key)
                staged = self.__dict__.get("_road_stages", {}).get(key)
                read = self.__dict__.setdefault("_road_kept", OrderedDict())
                got = read.get(key)
            if got is not None:
                self._short_read((key,))
                return got
            if staged is None and failed is not None and time.monotonic() - failed < RETRY_S:
                # (read as nothing: the reader is short, as the one whose fetch failed (_caught); asked again after
                # RETRY_S. A tunnel's portals graded without the cell's roads were kept as complete, tq390)
                import revisit
                revisit.fault(here=True)
                _GAPS.n = getattr(_GAPS, "n", 0) + 1
                return []
            if staged is None and self.shared is not None:
                try:
                    kept = self.shared.load(key)
                except Exception as e:      # (planned here then)
                    log.debug("grading: the kept plans of %s: %s: %s", key, type(e).__name__, e)
                    kept = None
                if kept is not None:        # (read once: the cell's own planning takes them in later, _plan_cell)
                    got = (kept[5] if len(kept) > 5 and kept[5] is not None else
                           [(fid, p) for fid, p in kept[0] if TUNNEL_TAG not in fid])
                    if self.shared.is_short(key):  # (another process's, made short of something)
                        with self.lock:
                            self.short.add(key)
                        if jobtrace.ON:     # (BNGE_JOBTRACE, tq457: that read, its reader's job)
                            jobtrace.plan_read(key, "shared_load")
                        import revisit
                        revisit.fault(here=True)
                    with self.lock:
                        read[key] = got
                        while len(read) > self.ROAD_STAGES_KEPT:
                            read.popitem(last=False)
                    return got
            staged = self._road_stage(key)
            return [] if staged is None else staged[1]
        self._short_read((key,))
        if stage is not None:
            return stage
        return [(fid, p) for fid, p in got if TUNNEL_TAG not in fid]

    def _make_cell_roads(self, key):
        """(feats, plans, keeps) of cell key: its roads (the map's), the plans of its roads on the ground (and its
        railways' beds) within its own box and its ungraded roads' strips, or None when its roads could not be fetched.
        Nothing of its tunnels: _make_cell."""
        widths = getattr(self, "widths", None)
        if widths is not None and hasattr(widths, "prefetch"):
            # the cell's buildings (its roads' widths) fetched while its roads are: one after the other before
            def walls():
                try:
                    widths.prefetch([key])
                except Exception as e:
                    log.debug("grading: walls of %s: %s: %s", key, type(e).__name__, e)
            threading.Thread(target=walls, daemon=True, name="walls-ahead").start()
        try:
            feats = self.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
        except Exception as e:      # no road data: ungraded (asked again after RETRY_S)
            _caught(e)
            log.debug("grading: roads of %s: %s: %s", key, type(e).__name__, e)
            with self.lock:
                self.failed[key] = time.monotonic()
            return None
        plans = []
        if feats is not None and len(feats):
            specs = roadsmod.road_specs(feats, None, self.widths)
            placement = roadsmod.placement_context([feats], None, self.widths)     # (as the road tiles draw them)
            parts, ids, clipped, rings, pids = [], [], [], [], []
            rough = [] if drivefeat.UNPAVED else None       # (BNE_UNPAVED: each part's mapped grade, rough_gain)
            box = self._clip_box(key)
            keeps = []
            for i in range(len(feats)):
                if specs[i] is not None and specs[i].cls in UNGRADED:
                    for ring in roadsmod.ground_parts(feats, i):
                        ring = placement.ring(self.frame, feats, i, ring, specs[i])
                        e, n, _ = self.frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
                        keeps.append((np.stack([np.asarray(e), np.asarray(n)], axis=1),
                                      specs[i].width / 2 + UNGRADED_MARGIN_M))
                    continue
                if specs[i] is None:
                    continue
                gps = roadsmod.ground_parts(feats, i)                         # not bridges / tunnels
                gids = _piece_ids(feats, i, gps) if FAST_GAP else [None] * len(gps)   # (FAST_GAP: its pieces)
                for ring, pid in zip(gps, gids):
                    ring = placement.ring(self.frame, feats, i, ring, specs[i])
                    pieces = self._near_cell(np.asarray(ring, np.float64), box)
                    for r in pieces:
                        parts.append((r, specs[i]))
                        ids.append(str(feats.ids[i]))
                        pids.append(pid)
                        clipped.append(len(pieces) > 1 or r is not ring)
                        rings.append(roadsmod.is_ring(feats, i))
                        if rough is not None:
                            rough.append(drivefeat.rough_gain(feats, i))
            pspecs = []
            abut = None
            if (ABUT_FILL_ON or APPROACH_ON) and parts:
                try:
                    pe = np.array([[r[0], r[-1]] for r, _sp in parts], np.float64).reshape(-1, 2)
                    e, n, _ = self.frame.geodetic_to_enu(pe[:, 1], pe[:, 0], 0.0)
                    abut = self._abut_ends(key, np.stack([np.asarray(e), np.asarray(n)], axis=1)).reshape(-1, 2)
                except Exception as e:      # no fills rather than no grading
                    _caught(e)
                    log.debug("grading: abutments of %s: %s: %s", key, type(e).__name__, e)
            ext = pins = ext_ids = None
            if CHAIN_ON and parts:
                try:
                    self._chain_cands(key, feats, specs)        # (this cell's own: its specs are at hand)
                    if FAST_GAP:        # (and the extensions' own roads: a sample's provenance, gap_apply)
                        ext, ext_ids = self._extensions(parts, ids, with_ids=True)
                    else:
                        ext = self._extensions(parts, ids)
                    pins = self._pins(parts, ids, ext, key)
                    if abut is not None:
                        abut = self._ext_abut(key, abut, ext)
                except Exception as e:      # each part smoothed alone rather than no grading
                    _caught(e)
                    log.debug("grading: road chains of %s: %s: %s", key, type(e).__name__, e)
            landings = None
            if FAST_GAP and parts:
                try:
                    landings = self._landings_of(parts)
                except Exception as e:      # no gap fills rather than no grading
                    _caught(e)
                    log.debug("grading: fast deck ends of %s: %s: %s", key, type(e).__name__, e)
            pclip = []
            pparts = []                         # (fid, spec, lon/lat ring) of each plan (roadcorners.grade_rows)
            coarse = COARSE_EASE_ON and self._coarse(key)
            through = self._deck_end_simple if roadshape.DECKS else None
            for fid, part, cl, p in zip(ids, parts, clipped, plan_roads(self.frame, parts, self.elev, abut, ext, pins,
                                                                         coarse=coarse, obs=self._obs(key),
                                                                         decks=self._decks_near(key), rings=rings,
                                                                         landings=landings, part_ids=pids,
                                                                         ext_ids=ext_ids, bank_through=through,
                                                                         rough=rough,
                                                                         elev_decks=getattr(self, "elev_raw", None),
                                                                         benches=RURAL_BANK_ON
                                                                         and not self._coarse(key),
                                                                         bench_z="plans" if ROAD_BENCH_ON
                                                                         and not self._coarse(key) else False)):
                if p is not None:
                    p.rid = road_id(fid)
                    import lanesections
                    fi = feats.index(fid)
                    # (the graded core follows the tapers: a lane section's, and with the speed tapers every
                    # road's, roads.SPEED_TAPERS)
                    if fi >= 0 and (roadsmod.SPEED_TAPERS or lanesections.profile(feats, fi)):
                        la, lo, _ = self.frame.enu_to_geodetic(p.xy[:, 0], p.xy[:, 1], 0.)
                        tp = roadsmod.road_tapers(feats, None, self.widths)[fi]
                        ws = roadsmod.taper_widths(part[1].width, tp, lo, la)
                        if ws is not None:
                            set_widen(p, (ws - part[1].width) / 2.)
                    plans.append((fid, p))
                    pspecs.append(part[1])
                    pclip.append(cl)
                    pparts.append((fid, part[1], part[0]))
            bases = [np.array(p.z, np.float64) for _f, p in plans] if GUARD_ON else None
            if NEIGHBOUR_ON and plans and self._coarse(key):
                try:
                    r = 2.0 * NEIGHBOUR_TREND_SIGMA_M
                    couple_neighbours([p for _f, p in plans], pspecs,
                                      lambda xy: field_heights(self.frame, self.elev, xy, r, NEIGHBOUR_TREND_SIGMA_M))
                except Exception as e:      # each road on its own rather than no grading
                    _caught(e)
                    log.debug("grading: neighbours of %s: %s: %s", key, type(e).__name__, e)
            pad_nodes = None
            if JUNCTION_SNAP_ON and plans:
                try:
                    snap_junctions([p for _f, p in plans], pspecs)
                    pad_nodes = junction_pads([p for _f, p in plans], pspecs)
                except Exception as e:      # blended as before rather than no grading
                    _caught(e)
                    log.debug("grading: junctions of %s: %s: %s", key, type(e).__name__, e)
            if COARSE_EASE_ON and plans:
                try:
                    self._ease_coarse(key, plans, pspecs)
                except Exception as e:      # as they were rather than no grading
                    _caught(e)
                    log.debug("grading: coarse easing of %s: %s: %s", key, type(e).__name__, e)
            if APPROACH_ON and plans:
                try:
                    self._lift_approaches(key, plans, pspecs)
                except Exception as e:      # ungraded approaches rather than no grading
                    _caught(e)
                    log.debug("grading: approaches of %s: %s: %s", key, type(e).__name__, e)
            # (the carriageways' profiles before the dips: a motorway under another road's low deck still dips)
            if CW_ON and plans:
                try:
                    self._apply_carriageways(plans, pspecs)
                except Exception as e:      # as they were rather than no grading
                    _caught(e)
                    log.debug("grading: carriageways of %s: %s: %s", key, type(e).__name__, e)
            if MOUTH_CUT and plans:
                try:            # (before the dips and the last snaps: the side roads come down with the road)
                    appr = self._mouth_high(plans, self._mouth_ramps(key))
                    if appr:
                        was = [p for _f, p in plans]
                        plans[:] = self._approach_plans(plans, appr, MOUTH_EASE_M, lower=True)
                        if bases is not None:       # (the road's own profile now: the grade guard drew it back up)
                            bases = [b if p is o else b + (np.asarray(p.z, np.float64) - np.asarray(o.z, np.float64))
                                     for b, (_f, p), o in zip(bases, plans, was)]
                        # (its end at the portal is no side road's: the last snaps drew it up to the street that
                        # crosses over the tunnel behind the mouth)
                        at = np.array([a[0][0] for a in appr], np.float64)
                        for (_f, p), o in zip(plans, was):
                            if p is not o:
                                ends = np.asarray(p.xy, np.float64)[[0, -1], :2]
                                p.mouth = tuple(bool((dnp.hypot(*(at - v).T) < 1.5).any()) for v in ends)
                except Exception as e:      # on the hillside as before rather than no grading
                    _caught(e)
                    log.debug("grading: tunnel mouths of %s: %s: %s", key, type(e).__name__, e)
            if UNDER_ON and plans:
                try:
                    self._lower_underpasses(key, plans)
                except Exception as e:      # as the data has it rather than no grading
                    _caught(e)
                    log.debug("grading: underpasses of %s: %s: %s", key, type(e).__name__, e)
            if JUNCTION_SNAP_ON and plans and (APPROACH_ON or UNDER_ON):
                # the side roads again, at their roads' heights after the approaches' lifts and the underpasses' dips
                # (snapped before them, every alley along Baltimore's Haven Street stood up to 3.5 m over the street
                # the dip had lowered: a hump at each, the user 2026-10-28)
                try:
                    snap_junctions([p for _f, p in plans], pspecs)
                    junction_pads([p for _f, p in plans], pspecs, pad_nodes)
                except Exception as e:
                    _caught(e)
                    log.debug("grading: junctions after the dips of %s: %s: %s", key, type(e).__name__, e)
            if SEAMS_ON and CW_ON and plans:
                try:            # the deck's height at each carriageway road's abutment end, whatever the passes did to it
                    if self._pin_cw_ends(plans, pspecs) and JUNCTION_SNAP_ON:
                        snap_junctions([p for _f, p in plans], pspecs)      # (the side roads meet it again)
                except Exception as e:      # the plans as the passes left them rather than no grading
                    _caught(e)
                    log.debug("grading: carriageway ends of %s: %s: %s", key, type(e).__name__, e)
            with self.lock:
                ctx = self.__dict__.setdefault("_ramp_ctx", {}).pop(str(key), None) if APPROACH_ON and plans else None
            if ctx:                 # (the raised junctions' roads on ramps no steeper than RAMP_GRADE, after every snap)
                log.debug("grading: ramp envelope of %s: %d raised, %d held", key, len(ctx[0]), len(ctx[1]))
                try:
                    # (its floor no higher than the plans now: the dips under the decks and the snaps after the first
                    # envelope lowered roads, and the floor taken before them stood a dipped slip road back up to its
                    # undipped height, 6.9 m over the dipped trunk it leaves at its gore: Sao Paulo's 23 de Maio under
                    # the Radial Leste-Oeste, GitHub #1329)
                    ctx = (ctx[0], ctx[1], _floor_now(ctx[2], plans) if RAMP_FLOOR_NOW else ctx[2]) + tuple(ctx[3:])
                    ramp_envelope(plans, pspecs, *ctx)
                except Exception as e:
                    _caught(e)
                    log.debug("grading: ramp envelope of %s: %s: %s", key, type(e).__name__, e)
            if GUARD_ON and plans:
                try:            # the finished plans under the grade ceilings and the window rule (grade_guard)
                    st = grade_guard([p for _f, p in plans], pspecs, bases,
                                     [i for i, (f, _p) in enumerate(plans) if TUNNEL_TAG in f])
                    if st is not None and st[4] > 0:
                        log.info("grading: grade guard %s: %d edges still over their ceiling, worst %.1f m", key,
                                 int(st[4]), float(st[5]))
                except Exception as e:      # the plans as the passes left them rather than no grading
                    _caught(e)
                    log.debug("grading: grade guard of %s: %s: %s", key, type(e).__name__, e)
            if CORRIDOR_ON and plans:
                try:            # roads side by side at one height (before the welds and snaps that join them again)
                    share_corridors(plans, pspecs, self._decks_near(key) if CORRIDOR_UNDER_ON else ())
                except Exception as e:      # each on its own rather than no grading
                    _caught(e)
                    log.debug("grading: corridors of %s: %s: %s", key, type(e).__name__, e)
            if WELD_ON and plans:
                try:            # one road planned in pieces meets itself at one height (a dip across a junction)
                    weld_continuations(plans, pspecs)
                except Exception as e:      # the pieces as planned rather than no grading
                    _caught(e)
                    log.debug("grading: welded continuations of %s: %s: %s", key, type(e).__name__, e)
            if JUNCTION_SNAP_ON and plans:
                try:            # the side roads meet the welded main again, at its new height (no step at the mouth)
                    snap_junctions([p for _f, p in plans], pspecs)
                except Exception as e:      # the welded heights alone rather than no grading
                    _caught(e)
                    log.debug("grading: junctions after welding of %s: %s: %s", key, type(e).__name__, e)
            if _st.ABUT and APPROACH_ON and plans:
                try:            # one abutment height per structure end (BNE_DECK_STRUCT=abut), after every pass that moves ends
                    if self._pin_struct_ends(plans, pspecs) and JUNCTION_SNAP_ON:
                        snap_junctions([p for _f, p in plans], pspecs)      # (the side roads meet it again)
                except Exception as e:      # the plans as the passes left them rather than no grading
                    _caught(e)
                    log.debug("grading: structure ends of %s: %s: %s", key, type(e).__name__, e)
            if plans:
                try:            # a pass road's widened hairpins (roads.HAIRPIN_*): its core wider round each
                    hairpin_cores(plans, pspecs, self.frame)
                except Exception as e:      # the road's own core rather than none
                    _caught(e)
                    log.debug("grading: hairpins of %s: %s: %s", key, type(e).__name__, e)
            if (drivefeat.CALMING or drivefeat.UNPAVED) and plans:
                # the mapped speed bumps / humps / tables in the roads' profiles (calming.py), after every pass that
                # moves a road's heights (before the corners graded to them and the trim to the cell's box)
                try:
                    import calming
                    calming.apply(self.md, self.frame, plans[:len(pspecs)], calming.lattice_min_base(), feats)
                except Exception as e:      # the roads as graded rather than no grading
                    _caught(e)
                    log.debug("grading: traffic calming of %s: %s: %s", key, type(e).__name__, e)
            if drivefeat.ENDS and plans:
                # the mapped turning circles' bulbs and passing places held at their roads' heights (roadends.py)
                try:
                    import roadcorners
                    import roadends
                    # Read the same urban-road specs and neighbouring road candidates as the renderer.
                    import countrybounds
                    import europeinfra
                    import navgraph
                    urban = getattr(self.store, "roadend_urban", None)
                    country = countrybounds.bundled().at(*key.center())
                    left_hand = country in navgraph.LEFT_HAND or country in europeinfra.LEFT_HAND
                    cells = [feats] + [cell.layers.get("roads") for cell in
                                       mapcells.load_cells(self.md, key.neighbours(), ("roads",))]
                    _, _, corners = roadcorners.source(cells, urban, self.widths, self.frame, left_hand, bounds=box)
                    epads = [pad for pad in corners if pad.get("drive_pad")]
                    eplans = roadends.grade(epads, plans[:len(pspecs)])
                    plans.extend(eplans)
                    pclip.extend([True] * len(eplans))
                except Exception as e:      # the roads' own grading rather than none
                    _caught(e)
                    log.debug("grading: road ends of %s: %s: %s", key, type(e).__name__, e)
            if CORNERS_ON and plans:
                # the rounded corners of curbless junctions (roadcorners.py): the ground under each graded to its roads'
                # solved heights (trimmed to the cell's box with the roads' plans below)
                try:
                    import roadcorners
                    rings = roadcorners.ring_ids(feats)
                    crows, heights = roadcorners.grade_rows(pparts, [p for _f, p in plans], self.frame, rings)
                    corner_plans = roadcorners.grade(crows, rings, self._clip_box(key, 0.0), heights)
                    plans.extend(corner_plans)
                    pclip.extend([True] * len(corner_plans))
                except Exception as e:      # the roads' own grading rather than none
                    _caught(e)
                    log.debug("grading: road corners of %s: %s: %s", key, type(e).__name__, e)
            # a long road's piece (planned with CLIP_MARGIN_M of the road either side for its profile) kept only within
            # the cell's own box: every stretch of road in one cell's plans, once (overlapping pieces from neighbouring
            # cells counted a road up to 9 times, and every batch of points graded differently: patches of ground
            # through the Stelvio's asphalt, GitHub #108's 2.5 m step at a bridge end in Meppen, 2026-10-21)
            own = self._clip_box(key, 0.0)
            sub = feats.attrs.get("subtype")
            if roadshape.SURFACE_PROFILE:
                import countrybounds
                import roadsurf3
                try:
                    roadsurf3.grade_plans(self, own, plans, pspecs, countrybounds.bundled().at(*key.center()))
                except Exception as e:
                    _caught(e)
                    log.warning("surface grading of %s: %s", key, e)
            if RAIL_GRADE_ON and own is not None and sub is not None and (np.asarray(sub).astype(str) == "rail").any():
                try:            # the railways' bed lines (railways.grade_plans): cuttings and embankments for the track
                    import railways     # (the cells around only where this one has a line: their fetches cost)
                    rcells = [self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
                              for k in railways.cells_near(self.frame, own)]
                    beside = [(np.asarray(q.xy, np.float64)[:, :2], np.asarray(q.z, np.float64), q.half)
                              for _f, q in plans[:len(pspecs)] if SEAMS_ON and TUNNEL_TAG not in _f]
                    decks = [q.abut for _f, q in plans[:len(pspecs)] if SEAMS_ON and TUNNEL_TAG not in _f]
                    # (no motorway or trunk: they have no level crossings, and a track in a freeway's median whose
                    # modelled carriageway reaches over it keeps its bed, Perth's Kwinana Freeway)
                    cways = [(np.asarray(q.xy, np.float64)[:, :2], np.asarray(q.z, np.float64), q.road_half)
                             for (_f, q), sp in zip(plans[:len(pspecs)], pspecs)
                             if TUNNEL_TAG not in _f and (getattr(sp, "cls", None) or "").removesuffix("_link")
                             not in RAIL_YIELD_SKIP] if RAIL_YIELD_ON else []
                    seam = None
                    for fid, xy, z in railways.grade_plans(
                            self.frame, rcells, own, self.elev,
                            load=lambda k: self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")):
                        if beside:      # (the bed beside a road: where the ground between has room for its slope)
                            import railroadseam
                            if RAIL_SEAM_NATURAL:
                                if seam is None:            # (the roads' points and their ground, once a cell)
                                    seam = (seam_pack(self.frame, self.elev, beside),)
                                z = seam_on_ground(self.frame, self.elev, xy, z, beside, seam[0], decks)
                            else:
                                z = railroadseam.couple(xy, z, railways.GRADE_HALF_M, beside,
                                                        railways.seam_lowered(xy, z, beside), railways.SEAM_LOWER_M,
                                                        decks)
                            if railways.railxing.ENABLED:   # (flush with the roads' plans, as tile_mesh with the graded road)
                                z = railways.flush_to_plans(xy, z, beside)
                        # (the carriageway of the bed's plan is the ballast's top, not the whole flat band: past it the band
                        # gives way to a road beside it. A track 3 m past a primary's edge, prospekt Heroiv in Nemiia, was
                        # blended with the road over the road's shoulder: a ditch at its edge; as upstream's #920)
                        for pxy, pz in rail_yield_pieces(xy, z, cways, railways.GRADE_HALF_M):
                            p = Plan(pxy, pz, railways.GRADE_HALF_M,
                                     road_half=railways.BALLAST_TOP_M if SEAMS_ON else None)
                            p.rid = road_id(RAIL_TAG + fid)
                            plans.append((RAIL_TAG + fid, p))
                            pclip.append(True)
                except Exception as e:      # no rail grading rather than no grading
                    _caught(e)
                    log.debug("grading: railways of %s: %s: %s", key, type(e).__name__, e)
            # every plan only within the cell's own box, so each stretch of road is planned by one cell (its dips
            # made with every road around: _lower_underpasses); the tunnels' ends graded as before, a part shorter
            # than LONG_PART_M by all of it (TunnelProfiles.ends grades them by the roads' plans alone)
            if own is not None:
                # (by the cell's quad in this frame, not its box: a cell at a planning region's edge stands turned
                # ~0.16 deg in it, and boxes left slivers planned twice or not at all between neighbouring cells)
                quad = self._clip_quad(key)
                kept = []
                for fid, p in plans:
                    kept.extend((fid, q) for q in trim_plan(p, own if quad is None else quad))
                plans = kept
        else:
            keeps = []
        return feats, plans, keeps

    @_marked("_chain_memo", lambda self, key, feats=None, specs=None: key)
    def _chain_cands(self, key, feats=None, specs=None):
        """The graded ground parts of cell key's roads, as the continuations at a node in it are looked for (every cell
        that plans a part looks in its nodes' own cells, so its plan is the same in each): [(xy (k, 2) in the frame,
        smoothing sigma, road id, lon/lat ring, spec, feature id)], in the map's feature order. Kept per cell. feats, specs: the cell's roads and their
        road_specs when the caller has them."""
        memo = self.__dict__.setdefault("_chain_memo", {})
        with self.lock:
            got = memo.get(key)
            self._marks_seen("_chain_memo", key)
        if got is not None:
            return got
        out = []
        if feats is None:
            feats = self.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
        if feats is not None and len(feats):
            if specs is None:
                specs = roadsmod.road_specs(feats, None, self.widths)
            placement = roadsmod.placement_context([feats], None, self.widths)     # (as _make_cell's parts)
            rows = []
            for i in range(len(feats)):
                if specs[i] is None or specs[i].cls in UNGRADED:
                    continue
                gps = roadsmod.ground_parts(feats, i)
                gids = _piece_ids(feats, i, gps) if FAST_GAP else [None] * len(gps)
                for ring, pid in zip(gps, gids):
                    rows.append((i, placement.ring(self.frame, feats, i, np.asarray(ring, np.float64), specs[i]), pid))
            if rows:            # (the frame's conversion once for all: it is per call)
                allr = np.concatenate([r for _, r, _g in rows])
                e, n, _ = self.frame.geodetic_to_enu(allr[:, 1], allr[:, 0], 0.0)
                en = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
                k0 = 0
                for i, ring, gj in rows:
                    out.append((en[k0:k0 + len(ring)], profile_sigma(specs[i]), road_id(str(feats.ids[i])), ring,
                                specs[i], str(feats.ids[i]), gj))
                    k0 += len(ring)
        with self.lock:
            if len(memo) > 64:
                memo.clear()
            memo[key] = out
            self._marks_at("_chain_memo", key)
        return out

    def _extensions(self, parts, ids, with_ids=False):
        """plan_roads' ext of a cell's parts [(lonlat, spec)] (ids: their features'): per part (before, after), the line
        from each end outward along the part the road goes on in there (earthfast.chain_extensions), 3 sigma of its
        smoothing long, or None. with_ids: (ext, the features those lines are of: per part (before, after), the feature
        id or None) (FAST_GAP: a sample's own road)."""
        import fast
        fast.require(412, "road chains")    # (412: the chosen candidates too)
        f64 = np.float64
        q_node, q_dir, q_class, q_road, q_reach, q_cell = [], [], [], [], [], []
        if not parts:
            return []
        # (the frame's conversion once for every part: it is per call)
        alll = np.concatenate([np.asarray(ll, f64) for (ll, _sp) in parts])
        ae, an, _ = self.frame.geodetic_to_enu(alll[:, 1], alll[:, 0], 0.0)
        axy = np.stack([np.asarray(ae, f64), np.asarray(an, f64)], axis=1)
        k0 = 0
        for (lonlat, spec), fid in zip(parts, ids):
            xy = axy[k0:k0 + len(lonlat)]
            k0 += len(lonlat)
            sg = profile_sigma(spec)
            for end in (0, 1):
                line = xy if end == 0 else xy[::-1]          # from this end inward
                p = _point_along(line, CHAIN_LOOK_M)
                q_node.append(line[0])
                q_dir.append(line[0] - p)                    # the way the road goes on out of this end
                q_class.append(int(round(sg * 1000)))
                q_road.append(road_id(fid))
                # (sg names the road's class for chain_extensions, the same in every cell; the line reaches as far as
                # the longer smoothing coarse elevation may ask for: plan_roads cuts it to its own)
                reach = 3.0 * max(sg, profile_sigma(spec, FOLLOW_LIDAR)) + PROFILE_STEP
                bd = bank_design(spec) if spec.kind in roadsmod.BUILT else None
                if bd is not None:
                    # Runoff averages curvature beyond the join, and that
                    # curvature needs its own stencil on either side too.
                    reach = max(reach, bd[2] + bd[3] / 2 + 3 * bd[5] + PROFILE_STEP)
                q_reach.append(reach)
                q_cell.append(lonlat[0] if end == 0 else lonlat[-1])
        if q_cell:                  # (the ends' cells at once)
            qll = np.asarray(q_cell, np.float64).reshape(-1, 2)
            q_cell = mapcells.cells_of(qll[:, 1], qll[:, 0])
        out = [[None, None] for _ in parts]
        oid = [[None, None] for _ in parts]
        for key in sorted(set(q_cell), key=str):
            cands = self._chain_cands(key)
            qs = [i for i, c in enumerate(q_cell) if c == key]
            if not cands or not qs:
                continue
            cxy, coff, ccls, croad = self._cand_arrays(key, cands)
            pts, off, which = fast._ef.chain_extensions(
                cxy, coff, ccls, croad,
                np.ascontiguousarray([q_node[i] for i in qs], f64), np.ascontiguousarray([q_dir[i] for i in qs], f64),
                np.array([q_class[i] for i in qs], np.int64), np.array([q_road[i] for i in qs], np.int64),
                np.array([q_reach[i] for i in qs], f64), float(CHAIN_JOIN_M), float(CHAIN_TURN_DEG), float(CHAIN_LOOK_M))
            for j, i in enumerate(qs):
                if off[j + 1] - off[j] >= 2:
                    out[i // 2][i % 2] = np.asarray(pts[off[j]:off[j + 1]])
                    if with_ids and int(which[j]) >= 0:
                        oid[i // 2][i % 2] = cands[int(which[j])][6]       # (the selector's own choice's piece)
        if with_ids:
            return [tuple(o) for o in out], [tuple(o) for o in oid]
        return [tuple(o) for o in out]

    def _cand_arrays(self, key, cands):
        """_chain_cands(key) as the Rust kernels take them (points, offsets, sigma class, road id), made once per cell."""
        memo = self.__dict__.setdefault("_cand_arrays_memo", {})
        got = memo.get(str(key))
        if got is not None and got[0] is cands:
            return got[1]
        arr = (np.ascontiguousarray(np.concatenate([c[0] for c in cands]), np.float64),
               np.r_[0, np.cumsum([len(c[0]) for c in cands])].astype(np.int64),
               np.array([int(round(c[1] * 1000)) for c in cands], np.int64),
               np.array([c[2] for c in cands], np.int64))
        with self.lock:
            if len(memo) > 64:
                memo.clear()
            memo[str(key)] = (cands, arr)
        return arr

    def _pins(self, parts, ids, ext, cell=None):
        """plan_roads' pins of a cell's parts: an end that no part of its own smoothing goes on from (ext None there) and
        that ends on another road's part smoothed as much or more (a slip road on a motorway, a side road on a trunk or
        on a street of its own class) is held at that road's planned height there (_stronger_z), so the two meet at one
        height (a same-class side road ended at the raw ground, the street through the junction at its smoothed height:
        0.6 m apart on a hill). The most smoothed such road, the first of equals. None when no end is held."""
        import fast
        fast.require(70, "road pins")
        f64 = np.float64
        q_node, q_cell, q_who = [], [], []
        for j, ((lonlat, spec), fid) in enumerate(zip(parts, ids)):
            for end in (0, 1):
                if ext is not None and ext[j][end] is not None:
                    continue
                ll = lonlat[-1] if end else lonlat[0]
                q_node.append((float(ll[1]), float(ll[0])))         # (lat, lon: converted below, all at once)
                q_who.append((j, end, profile_sigma(spec), road_id(fid)))
        if q_node:
            qa = np.asarray(q_node, f64)
            q_cell = mapcells.cells_of(qa[:, 0], qa[:, 1])
            qe, qn, _ = self.frame.geodetic_to_enu(qa[:, 0], qa[:, 1], 0.0)
            q_node = list(zip(np.asarray(qe, f64).tolist(), np.asarray(qn, f64).tolist()))
        out = [[None, None] for _ in parts]
        held = False
        todo = []                           # (part, end, candidate, at its last point): heights asked all at once
        for key in sorted(set(q_cell), key=str):
            cands = self._chain_cands(key)
            qs = [i for i, c in enumerate(q_cell) if c == key]
            weakest = min(q_who[i][2] for i in qs)
            strong = [c for c in cands if c[1] >= weakest]
            if not strong:
                continue
            cxy = np.concatenate([c[0] for c in strong])
            coff = np.r_[0, np.cumsum([len(c[0]) for c in strong])].astype(np.int64)
            hits, off = fast._ef.node_parts(np.ascontiguousarray(cxy, f64), coff,
                                            np.ascontiguousarray([q_node[i] for i in qs], f64), float(CHAIN_JOIN_M))
            for k, i in enumerate(qs):
                j, end, sg, rid = q_who[i]
                best = None
                for h in hits[off[k]:off[k + 1]]:
                    c = strong[int(h) // 2]
                    if c[1] >= sg and c[2] != rid and (best is None or c[1] > best[0][1]):
                        best = (c, bool(int(h) % 2))
                if best is not None:
                    todo.append((j, end, best[0], best[1]))
        for (j, end, _c, _l), z in zip(todo, self._stronger_zs([(c, last) for _j, _e, c, last in todo], cell)):
            if z is not None:
                out[j][end] = z
                held = True
        return [tuple(o) for o in out] if held else None

    def _stronger_zs(self, asks, cell=None):
        """_stronger_z of each (candidate, at_last) of asks for the plans of cell (the one being planned), the ones not
        kept yet planned in one plan_roads call per context (the same plans: each part is planned on its own; its cost
        is per call, ~1 ms, 935 calls in 4 Penn Station cells, 2026-10-25). Each answer a function of the candidate, its
        end and the cell (_strong_key, _strong_args): one call for all of them planned every part in the first one's
        context, and a memo by road id and end answered with whichever cell's copy of the road, in whichever cell's
        context, had asked first: a cell's plans depended on which cells the process had planned before it (Fells Point,
        2026-11-12)."""
        memo = self.__dict__.setdefault("_strong_memo", {})
        keys = [self._strong_key(c, last, cell) for c, last in asks]
        with self.lock:
            miss = [n for n, k in enumerate(keys) if k not in memo]
        if miss:        # (the ones made at once below are one making: each kept with its marks, _strong_keep)
            import revisit
            st = _MAKING.__dict__.setdefault("stack", [])
            with revisit.scope() as b:
                st.append(b)
                try:
                    self._stronger_groups(asks, cell, keys, miss)
                finally:
                    st.pop()
        return [self._stronger_z(c, last, cell) for c, last in asks]

    def _stronger_groups(self, asks, cell, keys, miss):
        """_stronger_zs' parts planned at once, kept (_strong_keep)."""
        groups, seen = {}, set()
        for n in miss:
            if keys[n] not in seen:
                seen.add(keys[n])
                prep = self._strong_part(*asks[n])
                ctx = None if hasattr(cell, "bounds") else self._strong_ctx(prep[0])
                groups.setdefault(ctx, []).append((n, prep))
        for jobs in groups.values():
            if len(jobs) < 2:
                continue            # (_stronger_z below)
            try:
                parts = [(part, asks[n][0][4]) for n, (part, _last, _whole) in jobs]
                fids = [asks[n][0][5] for n, _p in jobs]
                ext, eids = self._extensions(parts, fids, with_ids=True) if FAST_GAP else \
                    (self._extensions(parts, fids), None)
                # (the batch's landings: the union round all its parts. Each landing touching a part is found round
                # that part alone too, and under BNE_ROADSYS=surface it is the same whichever cells were read
                # (_landings_in: its end at its 0.1 m key), so each pin is the same planned alone (_stronger_z) or in
                # any batch, also after _strong_memo or the road stages were evicted: the least of the copies read was
                # taken, and Castlegar's 0a58d21e differed by 5e-6 m between batch and alone, M5 round 7)
                plans = plan_roads(self.frame, parts, self.elev, self._strong_abut(cell, parts, ext), ext, cuts=False,
                                   landings=self._landings_of(parts), part_ids=[asks[n][0][6] for n, _p in jobs],
                                   ext_ids=eids,
                                   **self._strong_args(cell, parts[0][0]))
                for (n, (part, last, whole)), p in zip(jobs, plans):
                    self._strong_keep(asks[n][0], keys[n], p, last, whole)
            except Exception as e:      # one at a time, each its own failure (_stronger_z)
                _caught(e)
                log.debug("grading: pin heights at once: %s: %s", type(e).__name__, e)

    def _strong_abut(self, cell, parts, ext):
        """plan_roads' abut (n, 4) for _stronger_z plans of the lon/lat parts, as those roads' own plans read it
        (_make_cell_roads): which of their own ends and of their extensions' lead onto a bridge, in any cell (_ext_abut).
        A road held at the end of a street whose map line starts down a bridge's embankment was held at the street's
        height without its fill, 2 m under it (New Britain, 41.66628 N 72.77353 W), and at a junction 7 m from a bridge
        1.3 m under the street's own plan, every road there pulled down to it (Randolph Street in Chicago, GitHub #1785).
        Each answer is the part's alone, whatever it is planned with. cell: _strong_args' (none: the parts' own, the one
        of the first's middle: one context's parts have one, _strong_ctx)."""
        if not ABUT_FILL_ON:
            return None
        mid = np.asarray(parts[0][0], np.float64)[len(parts[0][0]) // 2]
        key = cell if hasattr(cell, "bounds") else mapcells.cell_of(float(mid[1]), float(mid[0]))
        pe = np.array([[r[0], r[-1]] for r, _sp in parts], np.float64).reshape(-1, 2)
        e, n, _ = self.frame.geodetic_to_enu(pe[:, 1], pe[:, 0], 0.0)
        abut = self._abut_ends(key, np.stack([np.asarray(e), np.asarray(n)], axis=1)).reshape(-1, 2)
        return self._ext_abut(key, abut, ext)

    def _strong_args(self, cell, part):
        """plan_roads' coarse / obs / decks for a _stronger_z plan of lon/lat part: the cell being planned's, as its own
        plans' (_make_cell_roads), or without a cell the part's own (its middle's cell)."""
        if hasattr(cell, "bounds"):
            return {"coarse": COARSE_EASE_ON and self._coarse(cell), "obs": self._obs(cell),
                    "decks": self._decks_near(cell), "bench_z": ROAD_BENCH_ON and not self._coarse(cell)}
        return {"coarse": COARSE_EASE_ON and self._coarse_ll(part), "obs": self._obs(None, part),
                "decks": self._decks_ll(part), "bench_z": ROAD_BENCH_ON and not self._coarse_ll(part)}

    def _strong_ctx(self, part):
        """_strong_args' context of a part without a cell: its coarse elevation (and so its measured heights, _obs) and
        its middle's cell (its decks, _decks_ll). Parts of one context are planned in one call."""
        mid = np.asarray(part, np.float64)[len(part) // 2] if len(part) else None
        return (bool((COARSE_EASE_ON or ROAD_BENCH_ON) and self._coarse_ll(part)),
                None if mid is None else str(mapcells.cell_of(float(mid[1]), float(mid[0]))))

    @staticmethod
    def _strong_key(cand, at_last, cell=None):
        """_stronger_z's memo key: the cell being planned (its context: _strong_args), the candidate's road, its own
        geometry (each cell's copy of a road lies ~1e-5 m from the others': not one road id's) and its end."""
        import hashlib
        xy = np.ascontiguousarray(cand[0], np.float64)
        return (str(cell), cand[2], hashlib.blake2b(xy.tobytes(), digest_size=16).digest(), bool(at_last))

    def _strong_part(self, cand, at_last):
        """(the lon/lat part planned for _stronger_z, whose end is asked for: its last point?, the whole part?)"""
        xy, _sg, rid, ring, spec, fid = cand[:6]
        part = ring
        if float(dnp.hypot(*np.diff(xy, axis=0).T).sum()) > LONG_PART_M:
            end = xy[-1] if at_last else xy[0]
            m = CLIP_MARGIN_M
            runs = clip_polyline(xy, (end[0] - m, end[1] - m, end[0] + m, end[1] + m))
            run = min(runs, key=lambda r: min(dnp.hypot(*(r[0] - end)), dnp.hypot(*(r[-1] - end)))) if runs else None
            if run is not None:
                la, lo, _ = self.frame.enu_to_geodetic(run[:, 0], run[:, 1], 0.0)
                part = np.stack([np.asarray(lo), np.asarray(la)], axis=1)
                at_last = bool(dnp.hypot(*(run[-1] - end)) <= dnp.hypot(*(run[0] - end)))
        return part, at_last, part is ring

    def _strong_keep(self, cand, k, p, at_last, whole):
        """Keep a _stronger_z height (and the other end's, for a part planned whole)."""
        z, other = None, None
        if p is not None:
            z = float(p.z[-1] if at_last else p.z[0])
            if whole:           # (k's own last flag is the part's end asked: at_last may be the run's, _strong_part)
                other = (k[:3] + (not k[3],), float(p.z[0] if at_last else p.z[-1]))
        memo = self.__dict__.setdefault("_strong_memo", {})
        with self.lock:
            if len(memo) > 4096:
                memo.clear()
            # (both ends of a part planned whole are this making's: each kept with its marks, _marks_at)
            for kk, zz in ((k, z),) + ((other,) if other is not None else ()):
                if kk not in memo:
                    memo[kk] = zz
                    self._marks_at("_strong_memo", kk)

    @_marked("_strong_memo", lambda self, cand, at_last, cell=None: self._strong_key(cand, at_last, cell))
    def _stronger_z(self, cand, at_last, cell=None):
        """The planned height of a candidate part (_chain_cands') at its first or last point: its own plan (its chains,
        no pins), within CLIP_MARGIN_M of that point when it is long, for the plans of cell. Kept per part end and cell
        (_strong_key; a short part's plan gives both ends' heights: the other kept too)."""
        k = self._strong_key(cand, at_last, cell)
        memo = self.__dict__.setdefault("_strong_memo", {})
        with self.lock:
            if k in memo:
                self._marks_seen("_strong_memo", k)
                return memo[k]
        try:
            part, last, whole = self._strong_part(cand, at_last)
            # (the profile alone: its cutting's walls cost most of a plan and no height, 2026-10-25)
            ext, eids = self._extensions([(part, cand[4])], [cand[5]], with_ids=True) if FAST_GAP else \
                (self._extensions([(part, cand[4])], [cand[5]]), None)
            p = plan_roads(self.frame, [(part, cand[4])], self.elev,
                           self._strong_abut(cell, [(part, cand[4])], ext), ext, cuts=False,
                           landings=self._landings_of([(part, cand[4])]), part_ids=[cand[6]], ext_ids=eids,
                           **self._strong_args(cell, part))[0]
            self._strong_keep(cand, k, p, last, whole)
        except Exception as e:      # not held rather than no grading
            _caught(e)
            log.debug("grading: pin height of %s: %s: %s", cand[5], type(e).__name__, e)
            with self.lock:
                memo[k] = None
                self._marks_at("_strong_memo", k)
        with self.lock:
            self._marks_seen("_strong_memo", k)
            return memo.get(k)

    def _clip_quad(self, key):
        """The cell's quad (4, 2: its corners SW, SE, NE, NW at h = 0) in the frame, or None for a key without bounds:
        the cells' own pieces of the plans (trim_plan), each place in one cell's whatever the frame."""
        if not hasattr(key, "bounds"):
            return None
        lon0, lat0, lon1, lat1 = key.bounds()
        e, n, _ = self.frame.geodetic_to_enu(np.array([lat0, lat0, lat1, lat1]), np.array([lon0, lon1, lon1, lon0]),
                                             0.0)
        return np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)

    def _clip_box(self, key, margin=CLIP_MARGIN_M):
        """The cell's box in the frame (east / north), margin wider each side; None for a key without bounds."""
        if not hasattr(key, "bounds"):
            return None
        lon0, lat0, lon1, lat1 = key.bounds()
        e, n, _ = self.frame.geodetic_to_enu(np.array([lat0, lat0, lat1, lat1]), np.array([lon0, lon1, lon0, lon1]),
                                             0.0)
        e, n = np.asarray(e), np.asarray(n)
        m = margin
        return float(e.min()) - m, float(n.min()) - m, float(e.max()) + m, float(n.max()) + m

    def _near_cell(self, ring, box):
        """A road part (lon/lat ring) as planned for a cell: as it is, or, longer than LONG_PART_M, the pieces of it
        within the cell's box (each its own plan). A cell's plans sampled the ground along every road through it
        to its ends: on the Bonneville salt flats, tracks one segment 27 km long, ~2,500 DEM tiles for one road
        tile's four cells (2026-10-20). The profile's smoothing (SIGMA_M) reaches a few tens of metres: the plan
        within the cell is the same."""
        if box is None or len(ring) < 2:
            return [ring]
        e, n, _ = self.frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
        xy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
        if float(dnp.hypot(*np.diff(xy, axis=0).T).sum()) <= LONG_PART_M:
            return [ring]
        out = []
        for run in clip_polyline(xy, box):
            la, lo, _ = self.frame.enu_to_geodetic(run[:, 0], run[:, 1], 0.0)
            out.append(np.stack([np.asarray(lo, np.float64), np.asarray(la, np.float64)], axis=1))
        return out

    def _obs(self, key, lonlat=None):
        """plan_roads' obs: the measured heights of ground roads (_obs_measured). (A road's embankment in the surface
        model's ground is the plans' ground's own: embankfield, through plan_elev.)"""
        return self._obs_measured(key, lonlat)

    def _obs_measured(self, key, lonlat=None):
        """The measured heights of ground roads (roadz.PROVIDER, level 0) where cell key's (or the part's) elevation
        is only the coarse global model (dem.coarse_at): on lidar terrain the DTM is the better height (decimetres; BD
        TOPO's Z is 1.5-2.5 m), so None there, as when roadz is off."""
        import roadz
        prov = roadz.PROVIDER
        if prov is None or not prov.enabled:
            return None
        if not (self._coarse(key) if key is not None else self._coarse_ll(lonlat)):
            if not APPROACH_LIDAR_ON or not getattr(prov, "lidar", False):
                return None
            return self._approach_obs(prov)
        # (Hong Kong's terrain is coarse to the grading (dem.coarse_at) and its source measures approaches as the lidar
        # does (roadz._hk_approaches): taken first there, the source's ground lines where the approach has none)
        appr = None
        if APPROACH_LIDAR_ON and hasattr(prov, "approaches_on_coarse"):
            if key is not None:
                lon0, lat0, lon1, lat1 = key.bounds()
                at = ((lat0 + lat1) / 2, (lon0 + lon1) / 2)
            else:
                at = tuple(np.asarray(lonlat, np.float64)[len(lonlat) // 2][1::-1]) if len(lonlat) else None
            if at is not None and prov.approaches_on_coarse(float(at[0]), float(at[1])):
                appr = self._approach_obs(prov)

        def obs(xy, spec):
            try:
                got = prov.observed(self.frame, xy, spec.width / 2, 0)
            except Exception as e:      # the DEM's rather than no grading
                _caught(e)
                log.debug("grading: measured road heights: %s: %s", type(e).__name__, e)
                got = None
            if appr is None:
                return got
            first = appr(xy, spec)
            if first is None or got is None or len(got) != len(first):
                return got if first is None else first
            return np.where(np.isfinite(first), first, got)
        if appr is not None:
            obs.prepare = appr.prepare
        return obs

    def _approach_obs(self, prov):
        """plan_roads' obs of the measured approaches alone (roadz APPROACH_*): the parts from a bridge's end, their
        embankments our DTM smooths away; None for any other part."""
        ready = {}          # id(xy) -> (xy, _touches_bridge_ends' answer): plan_roads' parts at once (prepare)

        def approach_obs(xy, spec):
            got = ready.get(id(xy))
            touch = got[1] if got is not None and got[0] is xy else self._touches_bridge_end(xy)
            if isinstance(touch, BaseException):
                raise touch
            if not touch:
                return None
            try:
                return prov.observed(self.frame, xy, spec.width / 2, 0, lidar_ground=True)
            except Exception as e:  # the DEM's rather than no grading
                _caught(e)
                log.debug("grading: measured approach: %s: %s", type(e).__name__, e)
                return None

        def prepare(xys):
            ready.clear()
            try:
                ready.update((id(xy), (xy, t)) for xy, t in zip(xys, self._touches_bridge_ends(xys)))
            except Exception as e:      # (each asked on its own then)
                _caught(e)
                log.debug("grading: bridge ends at once: %s: %s", type(e).__name__, e)
        approach_obs.prepare = prepare
        approach_obs.approach = True            # (plan_roads: not where it is older than the ground)
        return approach_obs

    def _touches_bridge_ends(self, xys):
        """_touches_bridge_end of each road part of xys at once (both tips' cells read once for all, earthfast
        plan_ends_near): per part True / False, or the exception its own call would raise (a tip's cell unread, the
        first tip's before the second's, a first tip at an end answering before its second's cell is asked)."""
        import fast
        fast.require(194, "plan_ends_near")
        f64 = np.float64
        xs = [np.asarray(xy, f64) for xy in xys]
        has = [i for i, xy in enumerate(xs) if len(xy) >= 2]
        out = [False] * len(xs)
        if not has:
            return out
        tips = np.array([(float(xs[i][j][0]), float(xs[i][j][1])) for i in has for j in (0, -1)], f64).reshape(-1, 2)
        la, lo, _ = self.frame.enu_to_geodetic(tips[:, 0], tips[:, 1], 0.0)
        cells = mapcells.cells_of(np.asarray(la, f64), np.asarray(lo, f64))
        uniq = sorted({(c.x, c.y) for c in cells})
        cends, cerr = [], {}
        for x, y in uniq:
            try:
                cends.append(np.asarray(self._cell_enu(mapcells.CellKey(mapcells.ZOOM, x, y), ground=False)["ends"],
                                        f64).reshape(-1, 2))
            except Exception as e:      # (raised where the part's own call reads it)
                cends.append(np.zeros((0, 2), f64))
                cerr[(x, y)] = e
        cx = np.array([c.x for c in cells], np.int64)
        cy = np.array([c.y for c in cells], np.int64)
        st, off, _cand = fast._ef.plan_ends_near(
            tips, cx, cx, cy, cy, np.zeros((0, 2), f64), np.array([u[0] for u in uniq], np.int64),
            np.array([u[1] for u in uniq], np.int64), np.array([u not in cerr for u in uniq], bool),
            np.r_[0, np.cumsum([len(c) for c in cends])].astype(np.int64),
            np.ascontiguousarray(np.concatenate(cends), f64), 1 << mapcells.ZOOM, -1.0, float(APPROACH_TOUCH_M), 0.0,
            False)
        for n, i in enumerate(has):
            for t in (2 * n, 2 * n + 1):
                if not st[t]:
                    out[i] = cerr[(cells[t].x, cells[t].y)]
                    break
                if off[t + 1] > off[t]:
                    out[i] = True
                    break
        return out

    def _touches_bridge_end(self, xy):
        """Does a road part (xy (k, 2) in this frame) start or end at a bridge's end (APPROACH_TOUCH_M)?"""
        xy = np.asarray(xy, np.float64)
        if len(xy) < 2:
            return False
        tips = xy[[0, -1]]
        las, los, _ = self.frame.enu_to_geodetic(tips[:, 0], tips[:, 1], 0.0)     # (both ends in one call: per point)
        for p, la, lo in zip(tips, las.tolist(), los.tolist()):
            ends = np.asarray(self._cell_enu(mapcells.cell_of(la, lo), ground=False)["ends"], np.float64).reshape(-1, 2)
            if len(ends) and (dnp.hypot(ends[:, 0] - p[0], ends[:, 1] - p[1]) <= APPROACH_TOUCH_M).any():
                return True
        return False

    def _observed_lift(self, bridge, xy, z_at):
        """(m the abutment at bridge end xy is raised, the measured deck end's height) when a source measured the deck
        (roadz.PROVIDER, level 1): the measured deck end over the ground there, 0 or more; None when none did (the
        inference: bridge_lifts)."""
        import roadz
        prov = roadz.PROVIDER
        if prov is None or not prov.enabled:
            return None
        try:
            z = prov.observed(self.frame, bridge, OBS_HALF_M, 1)
        except Exception as e:
            _caught(e)
            log.debug("grading: measured deck at %s: %s: %s", xy, type(e).__name__, e)
            return None
        if z is None:
            return None
        z = np.asarray(z, np.float64)
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(bridge, axis=0).T))]
        at_end = bool(dnp.hypot(*(bridge[-1] - xy)) < dnp.hypot(*(bridge[0] - xy)))
        d = (s[-1] - s) if at_end else s
        near = np.flatnonzero(np.isfinite(z) & (d <= OBS_END_M))
        if not len(near):
            return None
        k = int(near[np.argmin(d[near])])
        return max(0.0, float(z[k]) - float(z_at(np.asarray([xy], np.float64))[0])), float(z[k])

    def _measured_corridor(self, bridge, corridor):
        """The measured deck's lowest height (m) along a bridge between arcs corridor (lo, hi), every DECK_STEP; None
        unless at least half of it is measured."""
        import roadz
        b = np.asarray(bridge, np.float64)[:, :2]
        sb = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(b, axis=0).T))]
        a = np.linspace(corridor[0], corridor[1], max(2, int(math.ceil((corridor[1] - corridor[0]) / roadsmod.DECK_STEP)) + 1))
        line = np.stack([dnp.interp(a, sb, b[:, 0]), dnp.interp(a, sb, b[:, 1])], axis=1)
        if roadz.PROVIDER is None:      # (no survey: nothing measured, as its handler answered before)
            return None
        try:
            z = roadz.PROVIDER.observed(self.frame, line, OBS_HALF_M, 1)
        except Exception as e:
            _caught(e)
            log.debug("grading: measured deck over a road: %s: %s", type(e).__name__, e)
            return None
        if z is None:
            return None
        z = np.asarray(z, np.float64)
        ok = np.isfinite(z)
        if 2 * int(ok.sum()) < len(z):
            return None
        return float(np.min(z[ok]))

    def _measured_over(self, bridge, z_at, cs=None):
        """The measured deck's most over the ground under it (m), along the bridge every DECK_STEP (a straight overpass is
        often mapped as two points, both on the ground); None when nothing is measured. cs (cells, their _cell_enu): 0
        where it lies on the ground at each freeway the bridge crosses, from before the bridge, whatever it is over a
        ditch beside them (GitHub #2156: earthfast surveyage.rs)."""
        import roadz
        prov = roadz.PROVIDER
        if prov is None:                # (no survey: nothing measured, as its handler answered before)
            return None
        try:
            line = roadsmod.densify(np.asarray(bridge, np.float64)[:, :2], roadsmod.DECK_STEP)
            z = prov.observed(self.frame, line, OBS_HALF_M, 1)
        except Exception as e:
            _caught(e)
            log.debug("grading: measured deck over the ground: %s: %s", type(e).__name__, e)
            return None
        if z is None:
            return None
        z = np.asarray(z, np.float64)
        ok = np.isfinite(z)
        if not ok.any():
            return None
        g = np.full(len(z), np.nan)
        g[ok] = np.asarray(z_at(line[ok]), np.float64)
        import fast
        if cs is not None and hasattr(fast._ef, "survey_older_at"):
            at = [float(c[1]) for cr in self._freeway_crossings(line, cs) for c in cr]
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
            if at and fast._ef.survey_older_at(np.ascontiguousarray(z), g, s, np.asarray(at, np.float64)):
                return 0.0
        return float(np.nanmax(z[ok] - g[ok]))

    def _coarse(self, key):
        """Is cell key's elevation only the coarse global model (dem.coarse_at its centre)? False without a DEM."""
        dem = getattr(self, "dem", None) or getattr(self.md, "dem", None)
        if dem is None or not hasattr(dem, "coarse_at"):
            return False
        lon0, lat0, lon1, lat1 = key.bounds()
        try:
            return bool(dem.coarse_at((lat0 + lat1) / 2, (lon0 + lon1) / 2))
        except Exception:
            return False

    def _coarse_ll(self, lonlat):
        """dem.coarse_at the middle of a part's (lon, lat) points (the pins' and chains' own plans sample as the cell's)."""
        dem = getattr(self, "dem", None) or getattr(self.md, "dem", None)
        if dem is None or not hasattr(dem, "coarse_at") or not len(lonlat):
            return False
        lon, lat = np.asarray(lonlat, np.float64)[len(lonlat) // 2][:2]
        try:
            return bool(dem.coarse_at(float(lat), float(lon)))
        except Exception:
            return False

    def _ease_coarse(self, key, plans, pspecs):
        """COARSE_* above: the cell's plans eased together where its elevation is coarse (in place)."""
        if not self._coarse(key):
            return
        ps = [p for _f, p in plans]
        if len(ps) < 2:
            return
        import fast
        fast.require(94, "ease_coarse")
        off = np.r_[0, np.cumsum([len(p.xy) for p in ps])].astype(np.int64)
        xy = np.ascontiguousarray(np.concatenate([np.asarray(p.xy, np.float64)[:, :2] for p in ps]))
        z = np.ascontiguousarray(np.concatenate([np.asarray(p.z, np.float64) for p in ps]))
        rank = np.array([road_rank(sp) for sp in pspecs], np.int64)
        half = np.array([p.road_half for p in ps], np.float64)
        take = np.array([0 if (p.abut[0] or p.abut[1]) else 1 for p in ps], np.uint8)
        out = fast._ef.ease_coarse(xy, z, off, rank, half, take, COARSE_REACH_M, COARSE_MAX_STEP_M, COARSE_MAX_SLOPE,
                                   COARSE_SIGMA_M)
        for j, p in enumerate(ps):
            p.z = np.asarray(out[off[j]:off[j + 1]], np.float64)

    def _lift_approaches(self, key, plans, specs):
        """Raise, in place, the plans of the roads leading onto overpasses (APPROACH_ON). A road is raised where one of
        its ends is a bridge's abutment that must go up for the deck to clear the road under it (_end_lift); the raise
        falls off along the road (approach_add) and never comes nearer another road than its fill slope allows. Only
        what the plan's own line and the map around its ends say counts, the same in every cell that plans it (a long
        road is planned in each cell it passes; two cells raising the same road differently drew the road under a
        raised ground, 2026-10-20 I-20 in Greene County, AL). Major roads (APPROACH_SKIP) are never raised."""
        # every plan end at once: near the cell, and on a bridge end of its own cell (most touch none)
        pe = np.array([[p.xy[0][:2], p.xy[-1][:2]] for _f, p in plans], np.float64).reshape(-1, 2)
        ok = np.repeat([s is not None for s in specs], 2)       # (a motorway's or trunk's: over water only, below)
        touch = self._abut_ends(key, pe, ok).reshape(-1, 2)
        held = set()                    # (approaches onto a measured or solved deck: ramp_envelope leaves them be)
        freeway_approach = set()        # (approaches onto a deck over a freeway: ramp_envelope's seeds with the junctions')
        floor = [np.asarray(p.z, np.float64).copy() for _f, p in plans]     # (the plans before any ramp: its floor)
        for i, (fid, p) in enumerate(plans):
            if not touch[i].any():
                continue
            add = None
            for at_end in (False, True):
                e = p.xy[-1] if at_end else p.xy[0]
                if not touch[i, int(at_end)]:
                    continue
                got = self._end_lift(e)
                if got is None:
                    gm = self._grade_match(e) if SEAMS_ON else None
                    if gm is not None and not _never_raised(specs[i]):
                        # (the deck is the chord between its abutments: the ground at the ends 3-4 m apart over 17 m, a wall
                        # in it, or a 2 m hump to meet it; the approaches take the difference half each, the lower up, the
                        # higher down: road 303 at Zdrina, Velke Petrovice, 2026-11-09)
                        a = approach_add(p.xy, at_end, abs(gm), p.half, (), SLOPE_RUN)
                        if a is not None:
                            add = (a if gm > 0 else -a) if add is None else add + (a if gm > 0 else -a)
                    continue
                if (len(got) > 4 and got[4] is not None) or (len(got) > 5 and got[5]):
                    held.add(i)
                elif JUNCTION_RAISE_ON and self._jr_at(e):
                    freeway_approach.add(i)     # (an overpass over a freeway: its ramp smoothed, ramp_envelope)
                if _never_raised(specs[i]) and not got[3] and not (len(got) > 5 and got[5]):
                    continue            # (a long freeway deck's landing: _freeway_ramps, below)
                lift, others = got[0], got[1]
                zp = float(np.asarray(p.z, np.float64)[-1 if at_end else 0])
                if len(got) > 6 and got[5]:
                    # (crossings.ON: up to the solved end's height from the plan's own there)
                    lift = min(float(got[6]) - zp, APPROACH_MAX_LIFT)
                    if lift < APPROACH_MIN_LIFT:
                        continue
                elif len(got) > 4 and got[4] is not None:
                    # (a measured deck end: up to its height from the plan's own there, not from the ground under the
                    # point, which may lie down the cut the deck spans: Charles Street's approach over I-83 rose 2.2 m
                    # over its plan to a deck end measured at the street's height, 2026-10-29)
                    lift = min(float(got[4]) - zp, APPROACH_MAX_LIFT)
                    if lift < APPROACH_MIN_LIFT:
                        continue
                else:
                    # (the lift is over the ground at the bridge's end point (bridge_lifts): where the plan is higher
                    # there, filled up the embankment its map line ends down (fill_abutment), only what it still lacks.
                    # The fill and the whole lift on top took Kurna - Tuhala's deck end 6 m over the embankment it
                    # stands on, over Tallinna ringtee, 59.3364 N 24.8239 E, GitHub #684)
                    ela, elo, _ = self.frame.enu_to_geodetic(np.array([e[0]]), np.array([e[1]]), 0.0)
                    lift -= max(0.0, zp - float(np.asarray(self.elev(ela, elo), np.float64).reshape(-1)[0]))
                    if lift < APPROACH_MIN_LIFT:
                        continue
                measured = len(got) > 4 and got[4] is not None
                # (a solved crossing's approach walled beside the road at grade, as a measured one: the street splitting
                # into its two carriageways past Wezep's A28 deck, 19 m off its abutment, held the ramp's 1:2 fill to
                # 3.3 m of 4.7, its deck end 1 m under the ramp, a dip where the deck met it, the user 2026-11-01)
                solved = len(got) > 6 and bool(got[5])
                # (a motorway's or trunk's ramp at XS_FIXED_GRADE: a hump at 5 % on a freeway, Perth's Mitchell
                # Freeway rising 3-4 m to each of its street bridges, the user 2026-11-01)
                a = approach_add(p.xy, at_end, lift, p.half, others,
                                 MEASURED_SIDE_RUN if measured or solved else SLOPE_RUN,
                                 XS_FIXED_GRADE if solved and _never_raised(specs[i]) else None,
                                 fill_z=p.z if APPROACH_FILL else None)
                _la, _lo, _ = self.frame.enu_to_geodetic(np.array([e[0]]), np.array([e[1]]), 0.0)
                log.debug("grading: approach %s at %s (%.6f, %.6f): lift %.1f m, raised %s, %d caps", fid, np.round(e[:2], 1),
                          float(_la[0]), float(_lo[0]), lift, None if a is None else round(float(np.max(a)), 2),
                          len(others))
                if a is not None:
                    add = a if add is None else np.maximum(add, a)
            if add is not None:
                np_ = _raised(p, p.z + add)
                plans[i] = (fid, np_)
        before = [np.asarray(p.z, np.float64).copy() for _f, p in plans]
        if FREEWAY_LONG_LIFT:
            # (after `before`: the ramp envelope takes the raised freeway plans as its seeds, bringing the links and
            # the roads joining them up to it, the freeway itself held at its raised height)
            lifted = self._apply_freeway_ramps(key, plans, specs)
        else:
            lifted = set()
        if JUNCTION_RAISE_ON and JR_RAISE:
            self._raise_junctions(plans, specs, touch)
        if RAMP_ENVELOPE_ON:
            # the roads a junction raise lifted and the approaches onto decks over a freeway, and the roads round them,
            # on ramps no steeper than RAMP_GRADE (the user: "the ramp up to the bridges should be gradual and smooth";
            # seeded from every approach, Los Angeles' and Baltimore's city overpasses near measured decks moved: p90
            # deck error 0.30 -> 1.11 m)
            changed = [i for i, (_f, p) in enumerate(plans) if len(before[i]) == len(p.z)
                       and (np.abs(np.asarray(p.z, np.float64) - before[i]).max() > 0.05
                            or (i in freeway_approach and np.abs(before[i] - floor[i]).max() > 0.05))]
            if changed:             # (now, and once more after the junctions' last snap and the decks' pins: _plan_cell)
                ramp_envelope(plans, specs, changed, held, floor, lifted)
                with self.lock:
                    self.__dict__.setdefault("_ramp_ctx", {})[str(key)] = (changed, held, floor, lifted)

    def _raise_junctions(self, plans, specs, touch):
        """The roads leaving a junction that a short approach (JUNCTION_STUB_M) runs into from a raised abutment, raised
        from that end with what is left of the approach's ramp there (_junction_lift), falling off along each as an
        approach ramp does: the junction rises as one (an 8 m stub of Overpass Road between its deck over I-75 and the
        signalled junction at Wesley Chapel: its ramp could not rise in 8 m and the deck stood 1-2 m over the
        interstate, GitHub #1043). Never a motorway or trunk (_never_raised). The same in every cell: _junction_lift is a
        function of the map round the point."""
        # (the bridge ends round every end asked, at once: _ends_near; one at a time each read its cells' ends sorted
        # unique, ~4 % of a cold Fells Point planning, 2026-11-10)
        ask = [(i, at_end) for i, (_f, p) in enumerate(plans)
               if not (specs[i] is None or _never_raised(specs[i]) or len(p.xy) < 2 or touch[i].any())
               for at_end in (False, True)]
        cands = self._junction_cands([(plans[i][1].xy[-1] if at_end else plans[i][1].xy[0],
                                       plans[i][1].xy[0] if at_end else plans[i][1].xy[-1]) for i, at_end in ask])
        cands = dict(zip(ask, cands)) if cands is not None else {}
        for i, (fid, p) in enumerate(plans):
            # (an approach itself has its own ramp, its height from its abutment's rules: raised again from the other
            # bridge's junction it stood 8 m too high over I-75, a diverging diamond's two decks sharing the crossovers)
            if specs[i] is None or _never_raised(specs[i]) or len(p.xy) < 2 or touch[i].any():
                continue            # (a freeway's link does rise: its ramp climbs to the raised junction, left on the
                                    # ground it ran into the junction's fill, Findlay's diverging diamond, the user)
            add = None
            for at_end in (False, True):
                e = p.xy[-1] if at_end else p.xy[0]
                got = self._junction_lift(e, p.xy[0] if at_end else p.xy[-1], cands.get((i, at_end), _UNSET))
                if got is None or self._under_a_deck(p.xy):
                    continue                # (a road under a deck keeps its clearance: never raised from a junction)
                lift, _others = got
                # (its fill kept clear of the roads beside this road itself, not only those round the bridge: in
                # Baltimore's interchanges a raised street's fill reached a measured motorway deck's abutment and stood
                # the deck 4.7 m high)
                a = approach_add(p.xy, at_end, lift, p.half,
                                 self._roads_beside(p.xy, e, lift) if JR_BESIDE else _others, SLOPE_RUN,
                                 fill_z=p.z if JR_FILL else None)
                if a is not None:
                    add = a if add is None else np.maximum(add, a)
            if add is not None:
                np_ = _raised(p, p.z + add)
                plans[i] = (fid, np_)

    def _crosses_freeway(self, bridge, cs):
        """Does the bridge line (k, 2) itself cross a freeway's carriageway (JUNCTION_UNDER_CLASSES, not a link) among
        the ground roads of the cells cs (their _cell_enu)?"""
        return any(self._freeway_crossings(bridge, cs))

    @staticmethod
    def _freeway_crossings(bridge, cs):
        """Where the bridge line (k, 2) crosses freeways (_crosses_freeway): per carriageway roads._crossings_by's."""
        b = np.asarray(bridge, np.float64)[:, :2]
        lo_, hi_ = b.min(0) - 5.0, b.max(0) + 5.0
        fw = [np.asarray(line, np.float64)[:, :2] for c in cs
              for (line, _h, cls), lk in zip(c["ground"], c.get("ground_link") or [False] * len(c["ground"]))
              if cls in JUNCTION_UNDER_CLASSES and not lk and len(line) >= 2
              and not ((np.asarray(line)[:, :2].max(0) < lo_).any() or (np.asarray(line)[:, :2].min(0) > hi_).any())]
        return roadsmod._crossings_by([b], fw) if fw else []

    def _jr_at(self, xy, computed=False):
        """Does the bridge whose abutment is at xy span a freeway (JUNCTION_UNDER_CLASSES: _end_lift_raw found it)?
        computed: _end_lift_raw has run for xy already (from inside _end_lift_calc: asking _end_lift there recursed)."""
        if not computed:
            self._end_lift(np.asarray(xy, np.float64))
        with self.lock:
            return _point_key(xy) in self.__dict__.get("_jr_ok", set())

    @staticmethod
    def _under_trusted(ground, half, z_at):
        """under_z for bridge_lifts: at each crossing point (n, 2) on one of the ground road lines (within
        JR_UNDER_ON_M of it), the lower of the elevation there and that road's own ground beside the deck
        (crossings.trusted_under: past half + its gap, either way along the road); z_at elsewhere (a track). An
        elevation model that holds the deck, or lidar's fill under it, reads the deck's height over the road under."""
        lines = [np.asarray(ln, np.float64)[:, :2] for ln in ground if len(ln) >= 2]
        # (every line's box once: each point's near lines at one test; the test below again only on those)
        lo = np.array([ln.min(0) for ln in lines], np.float64).reshape(-1, 2)
        hi = np.array([ln.max(0) for ln in lines], np.float64).reshape(-1, 2)

        def under_z(p):
            p = np.asarray(p, np.float64).reshape(-1, 2)
            z = np.asarray(z_at(p), np.float64).reshape(-1).copy()
            for k, q in enumerate(p):
                best, bl = JR_UNDER_ON_M, None
                far = (lo > q + best).any(1) | (hi < q - best).any(1)
                for ln in [lines[i] for i in np.flatnonzero(~far).tolist()]:
                    if (ln.min(0) > q + best).any() or (ln.max(0) < q - best).any():
                        continue
                    d = _seg_dist(ln, q)
                    if d <= best:
                        best, bl = d, ln
                if bl is None:
                    continue
                t = _xs.trusted_under(q, _xs.dir_at(bl, q), half, z_at)
                if t is not None and np.isfinite(t):
                    z[k] = min(z[k], float(t))
            return z
        return under_z

    def _roads_beside(self, xy, e, lift):
        """[(line, half width)] of the ground roads near the road line xy (k, 2) within its ramp's fill reach (SLOPE_RUN x
        lift and the widest road), but its junction's arms (an end within JUNCTION_ZONE_M of e) and itself."""
        xy = np.asarray(xy, np.float64)[:, :2]
        reach = SLOPE_RUN * float(lift) + 20.0
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        pad = reach / 111320.0
        keys = sorted(set(mapcells.cells_for_points(np.asarray(la), np.asarray(lo), pad,
                                                    pad / max(0.05, dmath.cos(math.radians(float(np.mean(la))))))), key=str)
        cs = [self._cell_enu(k) for k in keys]
        lines, halves, lo_l, hi_l, first, last = self._ground_table(keys, cs)
        if not lines:
            return []
        blo, bhi = xy.min(0) - reach, xy.max(0) + reach
        e = np.asarray(e, np.float64)[:2]
        out = []
        for i in np.flatnonzero(~((hi_l < blo).any(1) | (lo_l > bhi).any(1))):
            ln = lines[i]
            if min(dnp.hypot(*(first[i] - e)), dnp.hypot(*(last[i] - e))) <= JUNCTION_ZONE_M:
                continue            # (an arm of its junction: rises with it)
            if len(ln) == len(xy) and np.allclose(ln[:, :2], xy, atol=0.5):
                continue            # (itself)
            out.append((ln, halves[i]))
        return out

    def _under_a_deck(self, xy):
        """Does the road line xy (k, 2) pass under any bridge part of the cells round it?"""
        xy = np.asarray(xy, np.float64)[:, :2]
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        pad = 20.0 / 111320.0
        keys = sorted(set(mapcells.cells_for_points(np.asarray(la), np.asarray(lo), pad,
                                                    pad / max(0.05, dmath.cos(math.radians(float(np.mean(la))))))), key=str)
        lo_, hi_ = xy.min(0) - 20.0, xy.max(0) + 20.0
        decks = [b for k in keys for b in self._cell_enu(k, ground=False)["bridges"]
                 if len(b) >= 2 and not ((b[:, :2].max(0) < lo_).any() or (b[:, :2].min(0) > hi_).any())]
        if not decks:
            return False
        return any(cr for cr in roadsmod._crossings_by(decks, [xy]))

    @staticmethod
    def _junction_key(e, other):
        return _point_key(e) + _point_key(other)

    def _junction_cands(self, pairs):
        """_junction_lift's bridge ends round each (e, other) of pairs whose answer is not kept yet (_ends_near; a
        later pair of an earlier one's key: that one's), all at once: [cands, None (a cell unread) or _UNSET (kept)],
        or None when they could not be had at once (each asked on its own then)."""
        if not pairs:
            return []
        memo = self.__dict__.setdefault("_junction_memo", {})
        with self.lock:
            todo = [n for n, (e, o) in enumerate(pairs) if self._junction_key(e, o) not in memo]
        out = [_UNSET] * len(pairs)
        if not todo:
            return out
        try:
            r = JUNCTION_STUB_M + JUNCTION_ZONE_M
            got = self._ends_near([pairs[n][0] for n in todo], r, APPROACH_TOUCH_M, r, [pairs[n][1] for n in todo])
        except Exception as ex:     # (each its own then, and its own failure)
            _caught(ex)
            log.debug("grading: junction ends at once: %s: %s", type(ex).__name__, ex)
            return None
        for n, c in zip(todo, got):
            out[n] = c
        return out

    def _ends_near(self, pts, reach, rmin, rmax, others=None):
        """Per point of pts [(2+,)] in the frame: the bridge ends (_cell_enu's) of its cells (cells_for_points of the
        point alone, padded reach m), rounded to the mm and each once in (x, y) order, at rmin < d <= rmax from it and,
        with others [(2+,)], not within APPROACH_TOUCH_M of its other point; None for a point one of whose cells could
        not be read. earthfast.plan_ends_near: the cells read once for all the points."""
        import fast
        fast.require(194, "plan_ends_near")
        f64 = np.float64
        q = np.array([(float(p[0]), float(p[1])) for p in pts], f64).reshape(-1, 2)
        if not len(q):
            return []
        la, lo, _ = self.frame.enu_to_geodetic(q[:, 0], q[:, 1], 0.0)
        la, lo = np.asarray(la, f64), np.asarray(lo, f64)
        pad = reach / 111320.0
        padlon = np.array([pad / max(0.05, dmath.cos(math.radians(v))) for v in la.tolist()], f64)
        ix0, ix1, iy0, iy1 = mapcells.bbox_ranges(la - pad, lo - padlon, la + pad, lo + padlon)
        n = 1 << mapcells.ZOOM
        codes = set()
        for dx in range(int((ix1 - ix0).max()) + 1):
            for dy in range(int(max(0, (iy1 - iy0).max())) + 1):
                ok = (ix0 + dx <= ix1) & (iy0 + dy <= iy1)
                codes.update(zip(((ix0[ok] + dx) % n).tolist(), (iy0[ok] + dy).tolist()))
        cells = sorted(codes)
        cok, cends = [], []
        for x, y in cells:
            try:
                cends.append(np.asarray(self._cell_enu(mapcells.CellKey(mapcells.ZOOM, x, y), ground=False)["ends"],
                                        f64).reshape(-1, 2))
                cok.append(True)
            except Exception as ex:     # (the points asking it: None)
                _caught(ex)
                log.debug("grading: bridge ends of %d/%d/%d: %s: %s", mapcells.ZOOM, x, y, type(ex).__name__, ex)
                cends.append(np.zeros((0, 2), f64))
                cok.append(False)
        o = (np.array([(float(p[0]), float(p[1])) for p in others], f64).reshape(-1, 2) if others is not None
             else np.zeros((0, 2), f64))
        st, off, cand = fast._ef.plan_ends_near(
            q, ix0, ix1, iy0, iy1, o, np.array([c[0] for c in cells], np.int64), np.array([c[1] for c in cells], np.int64),
            np.array(cok, bool), np.r_[0, np.cumsum([len(c) for c in cends])].astype(np.int64),
            np.ascontiguousarray(np.concatenate(cends) if cends else np.zeros((0, 2)), f64), n, float(rmin), float(rmax),
            float(APPROACH_TOUCH_M), True)
        return [cand[off[i]:off[i + 1]] if st[i] else None for i in range(len(q))]

    @_marked("_junction_memo", lambda self, e, other, cands=_UNSET: self._junction_key(e, other))
    def _junction_lift(self, e, other, cands=_UNSET):
        """(m to raise a road end e at a junction, the roads its ramp keeps clear of) when e is within JUNCTION_ZONE_M of
        the far end of a short approach (JUNCTION_STUB_M) to a raised abutment (_end_lift) and the road is not that
        approach (its other end, other, not at the abutment): what is left there of that approach's cosine ramp
        (approach_add's run). None otherwise. Cached per point; a function of the map round it."""
        k = self._junction_key(e, other)
        memo = self.__dict__.setdefault("_junction_memo", {})
        with self.lock:
            if k in memo:
                self._marks_seen("_junction_memo", k)
                return memo[k]
        res = None
        try:
            if cands is _UNSET:         # (the abutments round it, the approach itself left out: its own ramp)
                r = JUNCTION_STUB_M + JUNCTION_ZONE_M
                cands = self._ends_near([e], r, APPROACH_TOUCH_M, r, [other])[0]
            if cands is None:
                raise LookupError("a cell's road parts round it could not be read")
            if len(cands):
                found = []          # (lift, stub length, its junction end, the abutment, its _end_lift)
                for b in cands:
                    got = self._end_lift(b)
                    if got is None or len(got) != 4 or got[3] or float(got[0]) < JUNCTION_MIN_LIFT or not self._jr_at(b):
                        continue            # (an inferred lift of JUNCTION_MIN_LIFT or more over a freeway only)
                    lift = min(float(got[0]), APPROACH_MAX_LIFT)
                    for line, _half in got[2]:
                        ln = np.asarray(line, np.float64)[:, :2]
                        if len(ln) < 2:
                            continue
                        far = ln[-1] if dnp.hypot(*(ln[0] - b)) <= dnp.hypot(*(ln[-1] - b)) else ln[0]
                        L = float(dnp.hypot(*np.diff(ln, axis=0).T).sum())
                        if L > JUNCTION_STUB_M or dnp.hypot(*(far - e[:2])) > JUNCTION_ZONE_M:
                            continue
                        found.append((lift, L, far, b, got))
                if found:
                    e2 = np.asarray(e, np.float64)[:2]
                    nf = len(found)
                    zg = self._z_raw(np.array([f[2] for f in found] + [f[3] for f in found] + [e2], np.float64))
                    zf, zb, ze = (zg[:nf], zg[nf:2 * nf], float(zg[-1])) if JR_FILL else \
                        (np.zeros(nf), np.zeros(nf), 0.0)
                    import fast
                    best = fast._ef.junction_arm_raise(np.array([f[0] for f in found], np.float64),
                                                       np.array([f[1] for f in found], np.float64),
                                                       np.ascontiguousarray(zb, np.float64),
                                                       np.ascontiguousarray(zf, np.float64), ze, float(APPROACH_GRADE),
                                                       float(APPROACH_MIN_RUN), float(APPROACH_MAX_RUN),
                                                       float(APPROACH_MIN_LIFT))
                    if best is not None:
                        v, n = best
                        lift, L, _far, b, got = found[n]
                        log.debug("grading: junction at %s: %.1f m from the abutment at %s (lift %.1f, stub %.0f m)",
                                  np.round(e2, 1), v, np.round(b, 1), lift, L)
                        res = (v, [o for o in got[1] if float(roadsmod._seg_dist(e2[None], np.asarray(o[0], np.float64)
                                                                                 [:-1, :2], np.asarray(o[0], np.float64)
                                                                                 [1:, :2]).min()) > o[1] + APPROACH_TOUCH_M])
        except Exception as ex:     # no junction raise rather than no grading
            _caught(ex)
            log.debug("grading: junction lift at %s: %s: %s", k, type(ex).__name__, ex)
            res = None
        with self.lock:
            if len(memo) > 4096:
                memo.clear()
            if k not in memo:
                memo[k] = res
                self._marks_at("_junction_memo", k)
            self._marks_seen("_junction_memo", k)
            return memo[k]

    def _lower_underpasses(self, key, plans):
        """Lower, in place, the plans that cross under a short never-raised overpass (UNDER_*), and the roads joined
        to them (underpass_offsets), only within the cell's box (each plan is trimmed to it after). Solved on every
        ground road and span within UNDER_REACH_M of the box, from whichever cells they lie in, each road whole, its
        depth from its ground (_under_ground) rather than its plan: every cell gets the same dips. (On its own cell's roads alone, a road ending at a junction whose other roads
        lay only in the next cell was pinned there by one cell and lowered 3.5 m by the other; their copies met as a
        step on US-101 by Los Angeles' Union Station, 2026-10-27.)"""
        f64 = np.float64
        box = self._clip_box(key, UNDER_NEAR_M)
        if box is None:
            return
        xys = [np.asarray(p.xy, f64)[:, :2] for _fid, p in plans]
        lo = np.array(box[:2]) - UNDER_REACH_M
        hi = np.array(box[2:]) + UNDER_REACH_M
        # (the spans' cells a span's length further: one joined to another past the box is no single span)
        pad = UNDER_MAX_BRIDGE_M + 10.0
        cla, clo, _ = self.frame.enu_to_geodetic(np.array([lo[0] - pad, hi[0] + pad] * 2),
                                                 np.array([lo[1] - pad] * 2 + [hi[1] + pad] * 2), 0.0)
        cla, clo = np.asarray(cla, f64), np.asarray(clo, f64)
        keys = sorted(set(mapcells.cells_for_bbox(float(cla.min()), float(clo.min()), float(cla.max()),
                                                  float(clo.max()))) | {key}, key=str)
        bridges, ground, over, limits, pins = [], {}, [], [], []
        for k in keys:
            c = self._cell_enu(k)
            limits += c.get("height_limits", ())
            if UNDER_DECK_ON:               # (every deck, for the ground under it: _under_ground)
                over += [(line, half) for line, half in zip(c["bridges"], c.get("bridge_half", ())) if half > 0]
                over += [(line, railwaysmod.DECK_HALF_M) for line in c.get("rail_bridges", ())]
            for line, cls in zip(c["bridges"], c.get("bridge_cls", [None] * len(c["bridges"]))):
                if cls is None:
                    continue
                if not (UNDER_ANY_ON or cls in APPROACH_SKIP or cls.endswith("_link")):
                    continue
                bridges.append((line, cls in APPROACH_SKIP, False))     # (a link's "<cls>_link": raised)
            # (a line's deck: never raised; straight between its ends whatever its length or what it joins, as
            # railways.deck_heights lays it: no single-span test)
            bridges += [(line, True, True) for line in c.get("rail_decks", ())]
            gl, gi = c["ground"], c["ground_ids"]
            links = c.get("ground_link") or [False] * len(gl)
            pins += [np.asarray(c[w], f64).reshape(-1, 2) for w in ("ends", "mouths") if w in c]
            for n_ in np.flatnonzero(_boxes_meet(c["ground_box"], lo, hi)).tolist():
                (line, _h, cls), (fid, j, how) = gl[n_], gi[n_]
                if cls in UNGRADED or len(line) < 2:
                    continue
                got = ground.get((fid, j))      # (the longest copy of a part, as each cell has it)
                if got is None or len(line) > len(got[0]):
                    ground[(fid, j)] = (line, how, cls, links[n_])
        if not bridges or not ground:
            return
        # (single spans: neither end continues into another bridge part; deduplicated across cells, a piece lying
        # along a longer one of its kind dropped: a deck clipped at one cell's box beside the whole deck from the
        # next, joined at their shared end into a chain doubling back over its own carriageway, #1020)
        if len(bridges) > 1:
            import fast
            fast.require(175, "lines_covered")
            bl = [np.ascontiguousarray(np.asarray(b, f64)[:, :2]) for b, _f, _r in bridges]
            cov = fast._ef.lines_covered(np.concatenate(bl), np.r_[0, np.cumsum([len(b) for b in bl])].astype(
                np.int64), np.array([2 * int(f) + int(r) for _b, f, r in bridges], np.int64), UNDER_COVER_M)
            bridges = [t for t, c in zip(bridges, cov) if not c]
        uniq, seen = [], set()
        for b, fixed, rail in bridges:
            k2 = (round(float(b[0, 0]), 1), round(float(b[0, 1]), 1), round(float(b[-1, 0]), 1), len(b))
            if k2 not in seen:
                seen.add(k2)
                uniq.append((b, fixed, rail))
        chained = set()
        if UNDER_CHAIN_ON:
            n0 = [len(b) for b, _f, _r in uniq]
            uniq = _merge_span_chains(uniq)
            chained = {i for i, (b, _f, _r) in enumerate(uniq) if len(b) not in n0}
        spans, rail_span = [], []
        ue = np.array([[b[0, :2], b[-1, :2]] for b, _f, _r in uniq], f64)        # (n, 2 ends, 2)
        stub = np.array([float(dnp.hypot(*np.diff(b[:, :2], axis=0).T).sum()) < UNDER_STUB_M for b, _f, _r in uniq])
        coarse = self._coarse(key)      # (there the railway rises over the road: railways.coarse_underpasses)
        for n, (b, fixed, rail) in enumerate(uniq):
            if rail and coarse:
                continue
            L = float(dnp.hypot(*np.diff(b, axis=0).T).sum())
            # (a carriageway's deck, any length, joined or not: its height is its profile's, the roads under it dip
            # to clear it)
            cw_deck = CW_ON and not rail and self._cw_z_at(b, b[:1]) is not None
            max_l = UNDER_CHAIN_MAX_M if n in chained else UNDER_MAX_BRIDGE_M
            mc = RAIL_MIN_CROSS_M if rail and limits else APPROACH_MIN_CROSS_M     # (shorter: signed roads only)
            if L < 2 * mc or (L > max_l and not rail and not cw_deck):
                continue
            d = dnp.hypot(ue[:, :, None, 0] - ue[n, None, None, :, 0], ue[:, :, None, 1] - ue[n, None, None, :, 1])
            d[n] = np.inf                       # (another part's end within 0.75 m of either of its ends: joined)
            if UNDER_CHAIN_ON and L >= UNDER_STUB_M:
                d[stub] = np.inf                # (a stub at its end, too short to span a road: no inner end)
            if rail or cw_deck or not (d < 0.75).any():
                spans.append((b, L, fixed, rail))
                rail_span.append(rail)
        if not spans:
            return
        gids = sorted(ground)
        lines = [ground[g][0] for g in gids]
        crs = roadsmod._crossings_by([b for b, _L, _f, _r in spans], lines)
        ez, raised = {}, set()

        def deck_ends(j):           # (an overpass's abutments' ground, raised when it is: as high as its ramps could
            got = ez.get(j)         # take them; asked only for one a road crosses under: every span's took 2 s a
            if got is None:         # Canton cell, 2026-10-25)
                b, _L, fixed, rail = spans[j]
                ends = np.array([b[0], b[-1]], f64)
                ela, elo, _ = self.frame.enu_to_geodetic(ends[:, 0], ends[:, 1], 0.0)
                got = np.asarray(self.elev(np.asarray(ela), np.asarray(elo)), f64).reshape(2).copy()
                if rail:            # (the track's level beyond its ends, as railways.profile lays the deck)
                    def ground_xy(q):
                        qla, qlo, _ = self.frame.enu_to_geodetic(q[:, 0], q[:, 1], 0.0)
                        return np.asarray(self.elev(np.asarray(qla), np.asarray(qlo)), f64)
                    for e, lv in enumerate(railwaysmod.approach_levels(b[:, :2], ground_xy)):
                        if lv is not None:
                            got[e] = max(got[e], lv[0])
                if not fixed or (XS_ON and not rail and self._xsolve(b) is not None):
                    got[0] += self._end_raised(b[0])
                    got[1] += self._end_raised(b[-1])
                if not rail:        # (or on its embankment's top, where its line ends down the slope: #684's fill)
                    got = np.maximum(got, [self._end_filled(b, False), self._end_filled(b, True)])
                ez[j] = got
            return got
        cands, decks, cand_xs, cand_cw = [], [], [], []
        signed = set()                  # (the candidates under a rail deck whose road has a height limit)
        for i, cr in enumerate(crs):
            if not cr:
                continue
            xy = lines[i]
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            ab = np.diff(xy, axis=0)
            for c in cr:
                bi, arc_b, pt = c[0], c[1], np.asarray(c[2], f64)
                b, L, fixed, rail = spans[bi]
                sign = (_limit_at(limits, pt) if RAIL_SIGNED_ON else None) if rail and limits else None
                road_sign = None if rail else roadsmod.road_sign_at(limits, pt)
                mc = RAIL_MIN_CROSS_M if sign is not None else APPROACH_MIN_CROSS_M
                if L < 2 * mc:
                    continue                    # (a short rail deck: a span only over a road with a height limit)
                if arc_b < mc or arc_b > L - mc:
                    continue                    # a junction at the bridge's end
                corridor = np.clip([arc_b - roadsmod.DECK_CLEAR_REACH_M, arc_b + roadsmod.DECK_CLEAR_REACH_M], 0.0, L)
                cz, measured = None, False
                if CW_ON and not rail_span[bi]:
                    sb = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(b, axis=0).T))]
                    cpts = np.stack([dnp.interp(corridor, sb, b[:, 0]), dnp.interp(corridor, sb, b[:, 1])], axis=1)
                    cz = self._cw_z_at(b, np.r_[cpts, pt[None]])
                if cz is not None:
                    deck = float(np.min(cz))
                else:
                    ze = deck_ends(bi)
                    # (or higher where it climbs from its ends as the abutments' lifts were asked: bridge_lifts; the
                    # straight line between its ends alone dug I-75 under SR 56's decks at Wesley Chapel, GitHub #1043)
                    import fast
                    deck = float(fast._ef.under_deck_reach(float(ze[0]), float(ze[1]), float(L), float(corridor[0]),
                                                           float(corridor[1]), float(roadsmod.DECK_GRADE),
                                                           float(APPROACH_FLAT_M), bool(UNDER_CLIMB and not rail)))
                    if UNDER_MEASURED_ON and not rail:
                        # (a measured deck stands where it was measured: an arched overpass's middle over its ends'
                        # straight line, which dug I-75 1.5 m down under the 108 m deck at Findlay, Ohio, flat in the
                        # photos; stale lidar of the ground under a removed deck reads lower and changes nothing)
                        mz = self._measured_corridor(b, corridor)
                        if mz is not None:
                            measured = mz >= deck - UNDER_MEASURED_TOL_M
                            deck = max(deck, mz)
                # where along this road (its nearest vertex segment)
                t = np.clip(((pt - xy[:-1]) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
                j = int(np.argmin(dnp.norm(xy[:-1] + t[:, None] * ab - pt, axis=1)))
                # (the deck's own clearance: its depth scales with its span, roads.deck_depth; the full-depth
                # UNDER_CLEAR_M dug the road out under a short overpass that sits lower)
                # (a rail deck's height is its bed: its own depth under the ballast's top, railways.DECK_D)
                depth = railwaysmod.DECK_D - railwaysmod.BALLAST_H if rail else \
                    roadsmod.deck_depth(roadsmod.geom_span([b]))
                # (LEVEL_SPACING: this crossing's own target, its road's class, the one the deck's solve asks over it
                # (roads.crossing_clear); a measured deck: that clearance at most UNDER_MEASURED_HEADROOM_M)
                if rail or not roadsmod.LEVEL_SPACING:
                    clear = roadsmod.deck_road_clear(depth) + ROAD_LIFT
                    headroom = roadsmod.MIN_BRIDGE_HEADROOM_M
                else:
                    cls_i = ground[gids[i]][2]
                    clear = float(roadsmod.crossing_clear(depth, cls_i)) + ROAD_LIFT
                    headroom = roadsmod.lower_clear([cls_i])
                if measured:                    # (its real headroom, not the one a guessed deck is given)
                    clear -= max(0.0, headroom - UNDER_MEASURED_HEADROOM_M)
                if sign is not None:            # (a rail deck over a road with a height limit: that, not the guess)
                    clear = depth + sign + RAIL_SIGN_MARGIN_M + ROAD_LIFT
                    signed.add(len(cands))
                elif road_sign is not None:     # (a road deck over one: the same, roads.signed_road_clear)
                    clear = float(roadsmod.signed_road_clear(road_sign, depth)) + ROAD_LIFT
                cands.append((i, float(s[j] + t[j] * (s[j + 1] - s[j])), deck - clear))
                decks.append((deck, fixed))
                cand_xs.append((bi, pt))
                cand_cw.append(None if cz is None else deck - (CW_HEADROOM_M + roadsmod.deck_depth(
                    roadsmod.geom_span([b])) + ROAD_LIFT))
        if not cands:
            return
        # (over as _Decks: its boxes and segments made once for every road's test, not per deck per road)
        zc = self._under_ground(lines, [ground[g][1] for g in gids], cands, None if coarse else _Decks(over))
        dem = getattr(self, "dem", None) or getattr(self.md, "dem", None)
        lidar = UNDER_LIDAR_ON and not coarse and dem is not None and hasattr(dem, "coarse_at")
        requirements, xs_floor = [], []
        floor = seatiles.SEA_E + UNDER_SEA_M
        for n_c, ((i, sc, top), (deck, fixed), z, (bi, pt), top_cw) in enumerate(zip(cands, decks, zc, cand_xs,
                                                                                         cand_cw)):
            if top_cw is not None and _cw.family(ground[gids[i]][2]) is not None:
                continue                        # (a carriageway under a carriageway's deck: solved together)
            if top_cw is not None:
                # (a carriageway's deck, its height solved: the road under at its trusted height (beside the deck's
                # embankment, not lidar's fill under it), lower only where the deck needs it)
                u = _xs.dir_at(lines[i], pt)
                tl = _xs.trusted_under(pt, u, 8.0, lambda p_: self._z_raw(p_))
                tl = z if tl is None else min(tl, z)
                target = max(min(tl, top_cw), z - UNDER_MAX_DROP_M)
                if UNDER_SEA_ON and z >= floor:
                    target = max(target, floor)
                if os.environ.get("BNE_CW_DEBUG"):
                    log.debug("grading: CWDIP at %s: road %.1f trusted %.1f deck %.1f -> %.1f", np.round(pt), z, tl,
                              deck, target)
                if target < z - 0.1:
                    requirements.append((i, sc, z - target))
                    xs_floor.append((np.asarray(pt, f64), target, _road_fids(i, lines, [ground[g][2] for g in gids],
                                                                            gids), 8.0 + _xs.UNDER_GAP_M))
                continue
            sol = self._xsolve(spans[bi][0]) if XS_ON and not rail_span[bi] else None
            if sol is not None and sol["cross"]:
                # (crossings.ON: the road's target from the solve: its trusted height, less its share of the
                # separation; lidar's fill under the deck taken off whatever the deck does)
                k = int(np.argmin([dnp.hypot(*(q - pt)) for q, _t in sol["cross"]]))
                if dnp.hypot(*(sol["cross"][k][0] - pt)) <= 5.0:
                    # (off lidar, no higher than what the deck as its ramps raised it clears: one held down by the
                    # roads beside its ramps leaves the rest to the road under, as before. On lidar, as #504: the deck
                    # rises over the road instead, whose ground the lidar has)
                    target = sol["cross"][k][1] if lidar else min(sol["cross"][k][1], top)
                    target = max(target, z - UNDER_MAX_DROP_M)
                    if UNDER_SEA_ON and z >= floor:
                        target = max(target, floor)
                    if target < z - 0.1:
                        requirements.append((i, sc, z - target))
                        xs_floor.append((np.asarray(pt, f64), target, _road_fids(i, lines, [ground[g][2] for g in gids],
                                                                                gids), sol["reach"]))
                    continue
            if rail_span[bi] and lidar and n_c not in signed and \
                    railwaysmod.level_bridge(self.frame, spans[bi][0], lines[i], sc):
                continue                        # (a short rail bridge over a road on level ground: no bridge, a level
                                                # crossing; railways.parts lays it on the ground: plan 035)
            if lidar and not fixed and deck < z + UNDER_LIDAR_DECK_M:
                continue                        # (the ends' ground is not the deck: the road keeps its own, the deck
                                                # rises; a never-raised deck, a railway's or a motorway's, cannot)
            target = max(top, z - UNDER_MAX_DROP_M)
            if rail_span[bi] and lidar and RAIL_UNDER_LIDAR_DROP_M is not None:
                target = max(target, z - (RAIL_UNDER_SIGNED_DROP_M if n_c in signed else RAIL_UNDER_LIDAR_DROP_M))
            if UNDER_SEA_ON and z >= floor:
                target = max(target, floor)     # (not under the sea's surface: its water tiles would flood it)
            if target < z - 0.1:
                requirements.append((i, sc, z - target))
        if not requirements:
            return
        # each plan on its road's line (of its feature's parts, the nearest)
        by_fid = {}
        for n, (fid, _j) in enumerate(gids):
            by_fid.setdefault(fid, []).append(n)
        queries, which = [], []
        inside = []
        for n, (fid, p) in enumerate(plans):
            cand = by_fid.get(fid)
            xy = xys[n]
            near = (xy[:, 0] >= box[0]) & (xy[:, 1] >= box[1]) & (xy[:, 0] <= box[2]) & (xy[:, 1] <= box[3])
            if not cand or not near.any():
                continue
            mid = xy[near][int(near.sum()) // 2]
            best = min(cand, key=lambda m: float(np.min(dnp.hypot(*(lines[m] - mid).T))))
            queries.append((best, xy[near]))
            which.append(n)
            inside.append(near)
        if not queries:
            return
        # on coarse elevation a street's dip stays on its run (UNDER_RUN_*: street_runs), each run alone. (Every cell
        # sees the same runs: a dip reaches at most UNDER_FLAT_M + its longest ramp (~221 m) along its street, so the
        # street's nodes it can depend on lie within UNDER_REACH_M of every cell's box the dip reaches, as do all the
        # lines meeting there)
        net, runs = requirements, []
        if coarse and UNDER_RUN_ON:
            net, runs = street_runs(lines, [ground[g][2] for g in gids], requirements)
        if UNDER_SPEED:         # (a fast road's own dips on speed-based curves: under_speed_grade)
            net = [(i, sc, d, under_speed_grade(ground[gids[int(i)]][2],
                                                 smoothing_reach(ground[gids[int(i)]][1]), d))
                   for i, sc, d in net]
        # (a motorway or trunk never follows a lowered road it meets, its slip roads do: _never_raised's, the other way round)
        hold = [ground[g][2] in APPROACH_SKIP and not ground[g][3] for g in gids]
        # (nor any road at its own bridge's end or its tunnel's mouth: a street through the dip, its bridge 40 m on, took
        # the abutment down with it, 1.6 m of a 3 m dip)
        offsets = underpass_offsets(lines, net, queries, hold, np.concatenate(pins) if pins else None)
        for rxy, members, reqs in runs:
            on = [k for k, (ln, _q) in enumerate(queries) if ln in members]
            if on:
                for k, got in zip(on, underpass_offsets([rxy], reqs, [(0, queries[k][1]) for k in on])):
                    offsets[k] = np.minimum(offsets[k], got)
        for n, near, got in zip(which, inside, offsets):
            if not np.any(got < -1e-8):
                continue
            fid, p = plans[n]
            offset = np.zeros(len(near))        # (past the box: the plan's piece there is another cell's)
            offset[near] = got
            z0 = np.asarray(p.z, f64)
            z1 = z0 + offset
            if xs_floor:
                # (crossings.ON: a solved crossing's target is a height, not a depth: the dip, made as a depth from the
                # road's ground there, went on 1.5 m under it where the plan beside lidar's fill was already lower,
                # Wezep's street 10 m from the A28. Nothing near one goes under it, nor over its own height)
                # The road itself is held at its target across the fill (the dip, a depth from the ground at the
                # crossing, left the fill's far shoulders standing), rising away at UNDER_GRADE past it.
                xy = xys[n]
                # (the floor: the lowest target near, not each in turn: a street under a motorway and its slip road
                # side by side was held at the slip road's target, 1.3 m over the motorway's, and the motorway's deck
                # humped over it, Perth's Mitchell Freeway at Roe Street, the user 2026-11-01)
                low_t = np.full(len(z1), np.inf)
                for q, t, qfids, reach in xs_floor:
                    dq = dnp.hypot(xy[:, 0] - q[0], xy[:, 1] - q[1])
                    if dq.min() > XS_FLOOR_M:
                        continue
                    if fid in qfids and not (coarse and UNDER_RUN_ON):
                        # (and the parts continuing it, of its class: a dual carriageway's halves past the deck. Not on
                        # coarse elevation: there the dip stays as deep as fits on its street's run, #655's rather a
                        # lower bridge than a sunken neighbourhood; held at the solve's target it went on 8 m deep)
                        cap = t + np.maximum(dq - reach, 0.0) * UNDER_GRADE
                        z1 = np.where(dq <= XS_FLOOR_M, np.minimum(z1, np.maximum(cap, np.minimum(z0, t))), z1)
                    low_t = np.where(dq <= XS_FLOOR_M, np.minimum(low_t, t), low_t)
                z1 = np.where(np.isfinite(low_t), np.maximum(z1, np.minimum(z0, low_t)), z1)
            if UNDER_SEA_ON:                    # (every point: a dip's flat and ramps, a joined road's share)
                z1 = np.where(z0 >= UNDER_POLDER_M, np.maximum(z1, np.minimum(z0, floor)), z1)
            np_ = _raised(p, z1)
            # (a road dipped under a deck crosses the roads there, it does not join them: no grade rank, the plain blend
            # (grade_rank's side ease pulled Perth's Tonkin Highway out of its dip toward the road over it, a 3.4 m step
            # in 4 m where it met the dipped roads, test_interchanges, PR #1050))
            dipped = float(np.max(z0 - z1)) > UNDER_RANK_DIP_M if len(z0) else False
            if dipped:
                np_.rank = dug_rank(np_.rank)
            plans[n] = (fid, np_)

    def _under_ground(self, lines, smooth, cands, decks=None):
        """The heights of ground roads where they cross under a bridge, cands [(line, arc m, _)]: their ground along
        them, read beside the decks over them (decks: deck_capped's, None: as it is), median-filtered and smoothed as
        their plans are (_plan: smooth, a road_smoothing per line), at the crossing. A pure function of the road
        and the ground (its plan's own height is only in the cells planning it)."""
        f64 = np.float64
        pts, spans = [], []
        for i, sc, _d in cands:
            how = smooth[i]
            xy = lines[i]
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            k = int(math.ceil(3.0 * smoothing_reach(how) / PROFILE_STEP))
            raw = sc + PROFILE_STEP * np.arange(-k, k + 1)
            a = np.clip(raw, 0.0, s[-1])
            pts.append(np.stack([dnp.interp(a, s, xy[:, 0]), dnp.interp(a, s, xy[:, 1])], axis=1))
            ext = None
            if decks:
                # (and on straight past the part's ends, for deck_capped's ground beside a deck near one: Järve tee's
                # part ends 12 m past Tartu mnt's deck, still on the lidar's hump)
                d0 = (xy[0] - xy[1]) / max(float(dnp.hypot(*(xy[0] - xy[1]))), 1e-9)
                d1 = (xy[-1] - xy[-2]) / max(float(dnp.hypot(*(xy[-1] - xy[-2]))), 1e-9)
                ext = pts[-1] + np.where(raw < 0.0, -raw, 0.0)[:, None] * d0 \
                    + np.where(raw > s[-1], raw - s[-1], 0.0)[:, None] * d1
            spans.append((k, how, raw, a, ext))
        allp = np.concatenate(pts)
        la, lo, _ = self.frame.enu_to_geodetic(allp[:, 0], allp[:, 1], 0.0)
        z = np.asarray(self.elev(np.asarray(la, f64), np.asarray(lo, f64)), f64).ravel()
        zp = None                   # (the ground past the parts' ends, at once; capped on the parts alone without it)
        past = [raw != a for _k, _how, raw, a, _e in spans]
        if decks and any(m.any() for m in past):
            try:
                ep = np.concatenate([sp[4][m] for sp, m in zip(spans, past)])
                ela, elo, _ = self.frame.enu_to_geodetic(ep[:, 0], ep[:, 1], 0.0)
                zp = np.asarray(self.elev(np.asarray(ela, f64), np.asarray(elo, f64)), f64).ravel()
            except Exception as e:
                _caught(e)
                log.debug("grading: ground past the ends under decks: %s: %s", type(e).__name__, e)
        out, k0, j0 = [], 0, 0
        for (k, how, raw, a, ext), p, m in zip(spans, pts, past):
            zz = z[k0:k0 + 2 * k + 1]
            k0 += 2 * k + 1
            if decks:
                zx, q = zz, p
                if zp is not None and m.any():
                    zx, q = zz.copy(), ext
                    zx[m] = zp[j0:j0 + int(m.sum())]
                j0 += int(m.sum())
                capped = deck_capped(q, zx, decks)
                if capped is not zx:            # (the clipped samples at most the capped ground there)
                    zz = np.minimum(zz, dnp.interp(a, raw, capped))
            out.append(float(road_profile(zz, PROFILE_STEP, how)[k]))
        return out

    # ---- carriageways (carriageways.py): a motorway's roads and decks as one profile ----

    @_marked("_cw_cells", lambda self, k: str(k))
    def _cw_cell_parts(self, k):
        """Cell k's parts of the motorway and trunk families: [(key, line (n, 2), is_bridge, cls, feature id, level,
        half width)], each once (level: a bridge's OSM layer, 1 without one; 0 on the ground)."""
        memo = self.__dict__.setdefault("_cw_cells", {})
        sk = str(k)
        with self.lock:
            got = memo.get(sk)
            self._marks_seen("_cw_cells", sk)
        if got is not None:
            return got
        c = self._cell_enu(k)
        out, seen = [], set()
        nb = len(c["bridges"])
        items = [(ln, False, cls, gid[0], 0.0, float(h)) for (ln, h, cls), gid in zip(c["ground"], c["ground_ids"])]
        items += [(ln, True, cls, fid, float(lv), float(h))
                  for ln, cls, fid, lv, h in zip(c["bridges"], c.get("bridge_cls", [None] * nb),
                                                 c.get("bridge_ids", [None] * nb), c.get("bridge_levels", [1.0] * nb),
                                                 c.get("bridge_half", [4.0] * nb))]
        for ln, br, cls, fid, lv, half in items:
            if _cw.family(cls) is None or len(ln) < 2:
                continue
            ln = np.asarray(ln, np.float64)[:, :2]
            key = ("b" if br else "g", round(float(ln[0, 0]), 1), round(float(ln[0, 1]), 1),
                   round(float(ln[-1, 0]), 1), round(float(ln[-1, 1]), 1))
            if key in seen:
                continue
            seen.add(key)
            out.append((key, ln, br, str(cls), fid, lv, half))
        with self.lock:
            if len(memo) > 512:
                memo.clear()
            memo[sk] = out
            self._marks_at("_cw_cells", sk)
        return out

    def _z_raw(self, p):
        """The raw elevation at points p (n, 2) of this frame."""
        p = np.asarray(p, np.float64).reshape(-1, 2)
        a, b, _ = self.frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
        return np.asarray(self.elev(np.asarray(a, np.float64), np.asarray(b, np.float64)), np.float64).ravel()

    @_marked("_cw_regions", lambda self, home: str(home))
    def _cw_region(self, home):
        """Cell home's carriageways: the family parts within CW_MARGIN_M of it (from every cell there, each once), their
        chains (carriageways.chains) and those solved together (_cw_solve): {"parts": [...], "chains": [...],
        "prof": {part key: (chain samples xy, z)}}, cached. Every road and deck is answered by the region of the cell
        holding its middle, so every cell and process asking gets the same heights."""
        memo = self.__dict__.setdefault("_cw_regions", {})
        hk = str(home)
        with self.lock:
            got = memo.get(hk)
            self._marks_seen("_cw_regions", hk)
        if got is None:
            got = self._cw_region_shared(home)
            with self.lock:
                if len(memo) > 64:
                    memo.clear()
                memo[hk] = got
                self._marks_at("_cw_regions", hk)
        if got.get("failed"):
            import revisit
            revisit.fault()         # on the original solve, the shared marker and every memory hit
        return got

    def _cw_region_shared(self, home):
        # (the run's other processes: the first to need a region solves it, the rest read it; each road-tile process
        # solving the same regions for itself, a worker's tiles waited past earthd's 300 s, 2026-11-02)
        sh, mine = self.shared, False
        hkey = (int(home.z), int(home.x), int(home.y)) if hasattr(home, "z") else None
        tag = f"{float(self.frame.lat0):.6f}_{float(self.frame.lon0):.6f}"
        if sh is not None and hkey is not None and hasattr(sh, "region_claim"):
            try:
                got, mine = sh.region_claim(tag, hkey)
            except Exception as e:      # (no shared copy: solved here)
                log.debug("grading: carriageways of %s: shared: %s: %s", home, type(e).__name__, e)
                got, mine = None, False
            if got is not None:
                return got
        try:
            import revisit
            with revisit.scope() as inputs:
                try:
                    got = self._cw_region_calc(home)
                except _cw.SolveFailure as e:
                    log.warning("grading: carriageways of %s: %s", home, e)
                    got = {"parts": [], "prof": {}, "failed": True}
                except Exception as e:
                    _caught(e)
                    log.warning("grading: carriageways of %s: %s: %s", home, type(e).__name__, e)
                    return {"parts": [], "prof": {}, "failed": True}
            if mine and inputs.complete:
                sh.region_store(tag, hkey, got)
            return got
        finally:
            if mine:
                sh.region_release(tag, hkey)

    def _cw_region_calc(self, home):
        f64 = np.float64
        lon0, lat0, lon1, lat1 = (float(v) for v in home.bounds())
        ce, cn, _ = self.frame.geodetic_to_enu(np.array([lat0, lat0, lat1, lat1]), np.array([lon0, lon1, lon0, lon1]),
                                               0.0)
        box_lo = np.array([np.min(ce), np.min(cn)]) - CW_MARGIN_M
        box_hi = np.array([np.max(ce), np.max(cn)]) + CW_MARGIN_M
        pad = CW_MARGIN_M / 111320.0
        mid_la = (lat0 + lat1) / 2
        keys = sorted(set(mapcells.cells_for_bbox(lat0 - pad, lon0 - pad / max(0.05, dmath.cos(math.radians(mid_la))),
                                                  lat1 + pad, lon1 + pad / max(0.05, dmath.cos(math.radians(mid_la))))),
                      key=str)
        parts, seen = [], set()
        for k in keys:
            for q in self._cw_cell_parts(k):
                if q[0] in seen:
                    continue
                if ((q[1] >= box_lo) & (q[1] <= box_hi)).all(1).any():
                    seen.add(q[0])
                    parts.append(q)
        parts.sort(key=lambda q: str(q[0]))
        chains = []
        for seq in _cw.chains(parts):
            chains.append(([parts[i] for i, _r in seq], [(n, r) for n, (_i, r) in enumerate(seq)]))
        chains = [ch for ch in chains if any(p_[2] for p_ in ch[0]) or len(ch[0]) > 0]
        prof = self._cw_cluster_solve(chains) if chains else {}
        return {"parts": parts, "prof": prof}

    def _cw_cluster_solve(self, chains):
        f64 = np.float64
        data, samples = [], []
        for ch in chains:
            parts, order = ch
            xy, s, pi, br, fe = _cw.sample(parts, order)
            raw = self._z_raw(xy)
            ok = np.isfinite(raw)
            if not ok.any():
                raw = np.zeros(len(raw))
                ok[:] = True
            elif not ok.all():                          # (no elevation there: the nearest that is)
                raw = dnp.interp(s, s[ok], raw[ok])
            g = ~br
            if g.sum() >= 2:
                t = dnp.interp(s, s[g], raw[g])          # (the ground across the bridges, for the filters)
                t = smooth_profile(median_profile(t, _cw.STEP_M, MEDIAN_M), _cw.STEP_M, SIGMA_MAJOR_M)
            else:
                t = raw.copy()
            w = _cw.weights(br, fe) * _cw.GROUND_W
            # (its ends, where it meets the rest of the network, on their ground: unless on a bridge, a joint of decks)
            for e in (0, len(w) - 1):
                if not br[e]:
                    w[e] = _cw.ANCHOR_W
            if g.sum() < 2:
                w = np.where(np.arange(len(w)) < 0, 0.0, 1e-3)      # (all bridge: held lightly to the ground)
            # the steepest of its parts' classes' limits (a chain is of one family; a link's limits are looser)
            gr = max(_cw.limits(p_[3])[0] for p_ in parts)
            K = min(_cw.limits(p_[3])[1] for p_ in parts)
            data.append(dict(t=t, w=w, grade=gr, K=K, lo=np.full(len(s), -np.inf), hi=np.full(len(s), np.inf)))
            samples.append((xy, s, pi, br, raw))
        # bounds: tracks under its decks; other decks (not of the family) over its roads
        allpts = np.concatenate([x[0] for x in samples])
        la, lo, _ = self.frame.enu_to_geodetic(allpts[:, 0], allpts[:, 1], 0.0)
        pad = 40.0 / 111320.0
        keys = sorted(set(mapcells.cells_for_points(np.asarray(la, f64), np.asarray(lo, f64), pad,
                                                    pad / max(0.05, dmath.cos(math.radians(float(np.mean(la))))))),
                      key=str)
        cs = [self._cell_enu(k) for k in keys]
        rails = [np.asarray(r, f64)[:, :2] for c in cs for r in c.get("rail_ground", ()) if len(r) >= 2]
        fam_keys = {p_[0] for ch in chains for p_ in ch[0]}
        nonfam = []
        for c in cs:
            for line, bc in zip(c["bridges"], c.get("bridge_cls", [None] * len(c["bridges"]))):
                if bc is not None and _cw.family(bc) is None and len(line) >= 2:
                    nonfam.append(np.asarray(line, f64)[:, :2])

        def zraw(q):
            a, b_, _ = self.frame.enu_to_geodetic(np.array([q[0]]), np.array([q[1]]), 0.0)
            return float(np.asarray(self.elev(np.asarray(a, f64), np.asarray(b_, f64)), f64).ravel()[0])

        def zat(p):
            p = np.asarray(p, f64).reshape(-1, 2)
            a, b_, _ = self.frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
            return np.asarray(self.elev(np.asarray(a, f64), np.asarray(b_, f64)), f64).ravel()
        # the other roads on the ground (under the decks: they dip to clear them, except on low ground, where the
        # deck rises instead: a dug road there is under the water table, Wezep's street under the A28)
        by_cell = [self._cw_streets(c) for c in cs]
        streets = [st for rows, _box in by_cell for st in rows]
        cands = {}

        def nearest(n, part_i, q):
            if (n, part_i) not in cands:
                on = np.flatnonzero(samples[n][2] == part_i)
                cands[n, part_i] = on, samples[n][0][on]
            on, at = cands[n, part_i]
            return int(on[np.argmin(dnp.hypot(*(at - q).T))])
        # (bounding boxes: a deck meets only the streets and tracks near it, a scan of them all at each crossing was
        # most of a region's time: 43 s of a Perth cell's 110, 2026-11-02)
        st_box, rl_box = np.concatenate([_line_boxes([]), *(box for _rows, box in by_cell)]), _line_boxes(rails)

        def near_of(box, line, pad=2.0):
            return np.flatnonzero(_boxes_meet(box, line.min(0) - pad, line.max(0) + pad))
        for n, ch in enumerate(chains):
            parts = ch[0]
            whole = np.concatenate([p_[1] for p_ in parts])     # (a few of all of them for a chain, of those for each part)
            rl_n, st_n = near_of(rl_box, whole), near_of(st_box, whole)
            for i, p_ in enumerate(parts):
                clear = CW_HEADROOM_M + roadsmod.deck_depth(roadsmod.geom_span([p_[1]])) + ROAD_LIFT
                rails_n = [rails[m] for m in rl_n[near_of(rl_box[rl_n], p_[1])]] if p_[2] else []
                streets_n = [streets[m] for m in st_n[near_of(st_box[st_n], p_[1])]] if p_[2] else []
                if p_[2] and rails_n:
                    for c in roadsmod._crossings([p_[1]], rails_n):
                        j = nearest(n, i, np.asarray(c[2], f64))
                        data[n]["lo"][j] = max(data[n]["lo"][j], zraw(c[2]) + clear)
                if p_[2] and streets_n:
                    for c in roadsmod._crossings([p_[1]], [st[0] for st in streets_n]):
                        L = float(dnp.hypot(*np.diff(p_[1], axis=0).T).sum())
                        if c[1] < APPROACH_MIN_CROSS_M or c[1] > L - APPROACH_MIN_CROSS_M:
                            continue
                        q = np.asarray(c[2], f64)
                        sl = min(streets_n, key=lambda st: _seg_dist(st[0], q))[0]
                        tl = _xs.trusted_under(q, _xs.dir_at(sl, q), 8.0, zat)
                        if tl is None or tl >= seatiles.SEA_E + _xs.LOW_M:
                            continue
                        j = nearest(n, i, q)
                        data[n]["lo"][j] = max(data[n]["lo"][j], tl + clear)
                if not p_[2] and nonfam and CW_NONFAM_HI:
                    for c in roadsmod._crossings(nonfam, [p_[1]]):
                        b = nonfam[c[0]]
                        L = float(dnp.hypot(*np.diff(b, axis=0).T).sum())
                        if c[1] < APPROACH_MIN_CROSS_M or c[1] > L - APPROACH_MIN_CROSS_M:
                            continue
                        ze = np.array([zraw(b[0]) + self._end_raised(b[0]), zraw(b[-1]) + self._end_raised(b[-1])])
                        deck = float(ze[0] + (ze[1] - ze[0]) * c[1] / max(L, 1e-9))
                        bc = roadsmod.deck_road_clear(roadsmod.deck_depth(roadsmod.geom_span([b]))) + ROAD_LIFT
                        j = nearest(n, i, np.asarray(c[2], f64))
                        # (lowered under it CW_MAX_DIG_M at most: past that the deck is too low, as before)
                        data[n]["hi"][j] = min(data[n]["hi"][j], max(deck - bc, data[n]["t"][j] - CW_MAX_DIG_M))
        # the ground under any deck (and beside it, its abutments' fill) is not the road's: the elevation fills the gap
        # under a bridge at about the deck's height (a freeway read 2 m up under each street bridge over it)
        decks_all = [np.asarray(line, f64)[:, :2] for c in cs for line in c["bridges"] if len(line) >= 2]
        if decks_all:
            A = np.concatenate([d[:-1] for d in decks_all])
            B = np.concatenate([d[1:] for d in decks_all])
            AB = B - A
            L2 = np.maximum((AB * AB).sum(1), 1e-12)
            box = np.concatenate([np.minimum(A, B), np.maximum(A, B)], axis=1)
            for n, (xy, s_, pi, br, raw) in enumerate(samples):
                g_ = np.flatnonzero(~br)
                # (a stretch of the road at a time, each with the decks near it: past 2 CW_UNDER_M a deck is nothing to it)
                on = near_of(box, xy[g_], 30.0) if len(g_) else g_
                for k in range(0, len(g_) if len(on) else 0, 48):
                    some = g_[k:k + 48]
                    q = xy[some]
                    near = on[near_of(box[on], q, 30.0)]
                    if not len(near):
                        continue
                    t_ = np.clip(((q[:, None, :] - A[near][None]) * AB[near][None]).sum(2) / L2[near][None], 0.0, 1.0)
                    d = dnp.hypot(*(q[:, None, :] - (A[near][None] + t_[..., None] * AB[near][None])).transpose(2, 0, 1)).min(1)
                    u = np.clip((d - CW_UNDER_M) / CW_UNDER_M, 0.0, 1.0)
                    data[n]["w"][some] *= u * u * (3.0 - 2.0 * u)
        # couplings: ends at a branch point equal; one carriageway over another
        couplings = []
        ends = []
        for n, (xy, s, pi, br, raw) in enumerate(samples):
            ends += [(n, 0, xy[0]), (n, len(xy) - 1, xy[-1])]
        tips = np.array([p for _n, _i, p in ends])
        for a in range(len(ends)):
            na, ia, pa = ends[a]
            for b in (a + 1 + np.flatnonzero((np.abs(tips[a + 1:] - pa) < _cw.COUPLE_M + 0.01).all(1))).tolist():
                nb, ib, pb = ends[b]
                if na != nb and dnp.hypot(*(pa - pb)) <= _cw.COUPLE_M:
                    couplings.append((na, ia, nb, ib, "eq", 0.0))
        # (an end meeting the inside of another chain: a slip road at its overpass road's node, solved with it)
        joined = _cw.branch_ties([x[0] for x in samples], [x[3] for x in samples])
        couplings += [(na, ia, nb, jb, "eq", 0.0) for na, ia, nb, jb in joined]
        cross = []
        boxes = [(x[0].min(0), x[0].max(0)) for x in samples]
        for na in range(len(chains)):
            for nb in range(na + 1, len(chains)):
                if (boxes[na][1] < boxes[nb][0]).any() or (boxes[nb][1] < boxes[na][0]).any():
                    continue
                hits = roadsmod._crossings_by([p_[1] for p_ in chains[na][0]], [p_[1] for p_ in chains[nb][0]])
                for ib, lst in enumerate(hits):
                    pb = chains[nb][0][ib]
                    for c in lst:
                        ia = int(c[0])
                        pa = chains[na][0][ia]
                        if pa[2] == pb[2] and not pa[2]:
                            continue            # (two roads on the ground: a junction, not a separation)
                        q = np.asarray(c[2], f64)
                        ua, ub = _xs.dir_at(pa[1], q), _xs.dir_at(pb[1], q)
                        sin = abs(ua[0] * ub[1] - ua[1] * ub[0])
                        # (two decks mapped at different levels: a separation however shallow the angle, the ramps of a
                        # stack cross at a few degrees; else lines lying along each other are a duplicate or a merge)
                        stacked = pa[2] and pb[2] and _cw_level(pa) != _cw_level(pb)
                        if sin < CW_MIN_SIN and not (stacked and sin >= CW_STACK_SIN):
                            continue
                        if min(dnp.hypot(*(pa[1][0] - q)), dnp.hypot(*(pa[1][-1] - q)), dnp.hypot(*(pb[1][0] - q)),
                               dnp.hypot(*(pb[1][-1] - q))) < 2.0:
                            continue            # (joined there)
                        cross.append((na, ia, nb, ib, q, sin, ua))
        # the interchange built from the ground up (OSM's layer the order, 2026-11-02): each chain's level is its
        # highest part's (a bridge's layer, 1 without one; 0 for a chain all on the ground). The lowest level's chains
        # are solved first, on the elevation, and kept; then each level up, over and joined to what is below and not
        # moving it: a crossing of a kept chain is a bound (its height plus the clearance, wherever the two overlap),
        # a branch point on one is a pin. Only two parts of one level crossing within a level are ordered by a
        # solve of that level without them.
        stage = [max(_cw_level(p_) for p_ in ch[0]) for ch in chains]
        # (one road through a branch point: the chains either side continuing the same way (its parts there of one
        # feature) are built at one level, together: Graham Farmer's ground beyond its deck, solved first and kept,
        # made the deck dive to it)
        par = list(range(len(chains)))

        def root(n):
            while par[n] != n:
                par[n] = par[par[n]]
                n = par[n]
            return n
        for a_, i_, b_, j_, kind, _v in couplings:
            if kind != "eq":
                continue
            pa_ = chains[a_][0][int(samples[a_][2][i_])]
            pb_ = chains[b_][0][int(samples[b_][2][j_])]
            if pa_[4] is not None and pa_[4] == pb_[4]:
                par[root(a_)] = root(b_)
        for na, _ia, nb, _jb in joined:
            par[root(na)] = root(nb)
        # (the roads leaving a deck's end: its approaches rise with it. Solved first, on the ground, they pinned the deck to
        # it, a 95 m span that must clear a road 7 m under it left 2 m over its own approaches)
        for a_, i_, b_, j_, kind, _v in couplings:
            if kind == "eq" and bool(samples[a_][3][i_]) != bool(samples[b_][3][j_]):
                par[root(a_)] = root(b_)
        top = {}
        for n in range(len(chains)):
            top[root(n)] = max(top.get(root(n), 0.0), stage[n])
        stage = [top[root(n)] for n in range(len(chains))]
        seps = []           # (upper chain, its sample, lower chain, its sample, clearance) per overlap sample; or a tie
        ties = []           # (na, ia, nb, ib, q, sin, ua): one level's two parts, the order its solve's
        for na, ia, nb, ib, q, sin, ua in cross:
            pa, pb = chains[na][0][ia], chains[nb][0][ib]
            if pa[2] and not pb[2]:
                a_up = True
            elif pb[2] and not pa[2]:
                a_up = False
            elif _cw_level(pa) != _cw_level(pb):
                a_up = _cw_level(pa) > _cw_level(pb)
            elif stage[na] != stage[nb]:
                a_up = stage[na] > stage[nb]        # (one level's decks: the one of the higher-built chain over)
            else:
                ties.append((na, ia, nb, ib, q, sin, ua))
                continue
            seps += self._cw_overlap(chains, samples, nearest, (na, ia, nb, ib, q, sin, ua), a_up)
        zs = [None] * len(chains)
        remaining_work = _cw.REGION_WORK_LIMIT
        for L in sorted(set(stage)):
            idx = [n for n in range(len(chains)) if stage[n] == L]
            loc = {n: m for m, n in enumerate(idx)}
            d_ = [dict(data[n], t=data[n]["t"].copy(), w=data[n]["w"].copy(), lo=data[n]["lo"].copy(),
                       hi=data[n]["hi"].copy()) for n in idx]
            cp = []
            for a_, i_, b_, j_, kind, v in couplings:          # (the branch points: "eq")
                if a_ in loc and b_ in loc:
                    cp.append((loc[a_], i_, loc[b_], j_, kind, v))
                elif a_ in loc and zs[b_] is not None:
                    d = d_[loc[a_]]
                    d["lo"][i_] = max(d["lo"][i_], zs[b_][j_])
                    d["hi"][i_] = min(d["hi"][i_], zs[b_][j_])
                elif b_ in loc and zs[a_] is not None:
                    d = d_[loc[b_]]
                    d["lo"][j_] = max(d["lo"][j_], zs[a_][i_])
                    d["hi"][j_] = min(d["hi"][j_], zs[a_][i_])

            def bound(lst, cp_):
                for nu, ju, nl, jl, clear in lst:
                    if nu in loc and nl in loc:
                        cp_.append((loc[nu], ju, loc[nl], jl, "ge", clear))
                    elif nu in loc and zs[nl] is not None:      # (over a kept chain)
                        d_[loc[nu]]["lo"][ju] = max(d_[loc[nu]]["lo"][ju], zs[nl][jl] + clear)
                    elif nl in loc and zs[nu] is not None:      # (under a kept chain's deck)
                        d_[loc[nl]]["hi"][jl] = min(d_[loc[nl]]["hi"][jl], zs[nu][ju] - clear)
            bound(seps, cp)
            mine = [t_ for t_ in ties if t_[0] in loc]

            def solve_stage():
                nonlocal remaining_work
                work_per_round = sum(len(d["t"]) for d in d_) + len(cp)
                reservation = _cw.ROUNDS * work_per_round
                if reservation > remaining_work:
                    raise _cw.SolveFailure(f"carriageway level {L}: region work limit "
                                           f"({reservation} required, {remaining_work} remaining)")
                info = {}
                try:
                    profiles = _cw.solve(d_, cp, rounds=_cw.ROUNDS, diagnostics=info)
                except _cw.SolveFailure as e:
                    raise _cw.SolveFailure(f"carriageway level {L}: {e}") from e
                remaining_work -= info["rounds"] * work_per_round
                return profiles

            if mine:
                pre = solve_stage()
                tie_seps = []
                for na, ia, nb, ib, q, sin, ua in mine:
                    a_up = pre[loc[na]][nearest(na, ia, q)] >= pre[loc[nb]][nearest(nb, ib, q)]
                    tie_seps += self._cw_overlap(chains, samples, nearest, (na, ia, nb, ib, q, sin, ua), a_up)
                bound(tie_seps, cp)
            got = solve_stage()
            for n in idx:
                zs[n] = got[loc[n]]
        couplings = couplings + [(nu, ju, nl, jl, "ge", c_) for nu, ju, nl, jl, c_ in seps]
        if os.environ.get("BNE_CW_DUMP"):
            import pickle
            with open(os.environ["BNE_CW_DUMP"] + f".{len(chains)}.{len(couplings)}.pkl", "wb") as fh:
                pickle.dump(dict(data=data, couplings=couplings, zs=zs, samples=samples,
                                 parts=[[(p_[0], p_[2], p_[3]) for p_ in ch[0]] for ch in chains]), fh)
        out = {}
        for n, ch in enumerate(chains):
            for p_ in ch[0]:
                out[p_[0]] = (samples[n][0], zs[n])
        moved = [float(np.max(np.abs((zs[n] - d["t"])[~samples[n][3]]))) if (~samples[n][3]).any() else 0.0
                 for n, d in enumerate(data)]
        log.debug("grading: carriageway cluster of %d chains, %d couplings: moved at most %.1f m from the ground",
                  len(chains), len(couplings), max(moved) if moved else 0.0)
        if os.environ.get("BNE_CW_DEBUG") and moved:
            n = int(np.argmax(moved))
            xy, s_, pi, br, raw = samples[n]
            d = np.where(~br, np.abs(zs[n] - data[n]["t"]), 0.0)
            j = int(np.argmax(d))
            log.debug("grading: CWDBG chain %d (%s) at %s: t %.1f z %.1f raw %.1f w %.2f; lo %s hi %s; parts %s",
                      n, chains[n][0][0][3], np.round(xy[j]), data[n]["t"][j], zs[n][j], raw[j], data[n]["w"][j],
                      np.round(data[n]["lo"][np.isfinite(data[n]["lo"])], 1)[:5],
                      np.round(data[n]["hi"][np.isfinite(data[n]["hi"])], 1)[:5], [(p_[2], len(p_[1])) for p_ in chains[n][0]])
        return out

    @staticmethod
    def _cw_streets(c):
        """The streets of cell c (its _cell_enu) a motorway's deck may stand over, [(line (n, 2), half width)], and their
        _line_boxes. Looked at once and kept in c: a region reads some forty cells, its neighbour most of them again."""
        got = c.get("_cw_streets")
        if got is None:
            rows = [(np.asarray(line, np.float64)[:, :2], float(half)) for line, half, gc in c["ground"]
                    if _cw.family(gc) is None and gc not in _xs.PATHS and gc not in UNGRADED and len(line) >= 2]
            got = c["_cw_streets"] = rows, _line_boxes([ln for ln, _h in rows])
        return got

    def _cw_overlap(self, chains, samples, nearest, x, a_up):
        """The clearance couplings of crossing x = (na, ia, nb, ib, q, sin, ua), a over b when a_up: (upper chain, its
        sample, lower chain, its sample, clearance), at the crossing and along the length the two decks overlap (at a
        shallow angle tens of metres, a stack's ramps)."""
        f64 = np.float64
        na, ia, nb, ib, q, sin, ua = x
        pa, pb = chains[na][0][ia], chains[nb][0][ib]
        (nu, iu, pu), (nl, il, pl_) = ((na, ia, pa), (nb, ib, pb)) if a_up else ((nb, ib, pb), (na, ia, pa))
        clear = CW_HEADROOM_M + roadsmod.deck_depth(roadsmod.geom_span([pu[1]])) + ROAD_LIFT
        wide = _cw_half(pa) + _cw_half(pb)
        run = min(CW_OVERLAP_MAX_M, wide / max(sin, 1e-3))
        st = CW_OVERLAP_STEP_M      # (between them the curve limits keep the deck smooth: fewer couplings)
        offs = [0.0] + [d for k in range(1, 64) for d in (k * st, -k * st) if k * st <= run]
        out, seen = [], set()
        for d in offs:
            qd = q + d * np.asarray(ua, f64)
            ju, jl = nearest(nu, iu, qd), nearest(nl, il, qd)
            xu = samples[nu][0][ju]
            if d and (dnp.hypot(*(xu - qd)) > 3.0 or _seg_dist(pl_[1], xu) > wide):
                continue        # (past the overlap, or off these parts)
            if (ju, jl) not in seen:
                seen.add((ju, jl))
                out.append((nu, ju, nl, jl, clear))
        return out

    def _cw_z_at(self, line, pts, fid=None):
        """Heights of points pts (n, 2) on the family part line (of feature fid) from its carriageway's profile, or
        None."""
        line = np.asarray(line, np.float64)[:, :2]
        mid = line[len(line) // 2]
        la, lo, _ = self.frame.enu_to_geodetic(np.array([mid[0]]), np.array([mid[1]]), 0.0)
        try:
            reg = self._cw_region(mapcells.cell_of(float(la[0]), float(lo[0])))
        except Exception as e:      # (the rules as before)
            _caught(e)
            log.debug("grading: carriageway at %s: %s: %s", np.round(mid, 1), type(e).__name__, e)
            return None
        if reg.get("failed"):
            return None
        best = None
        for q in reg["parts"]:
            if fid is not None and q[4] != fid:
                continue
            if (q[1].max(0) < mid - 2.0).any() or (q[1].min(0) > mid + 2.0).any():
                continue
            d = _seg_dist(q[1], mid)
            if d <= 1.0 and (best is None or d < best[0]):
                best = (d, q)
        if best is None:
            return None
        prof = reg["prof"].get(best[1][0])
        if prof is None:
            return None
        xy, z = prof
        pts = np.asarray(pts, np.float64).reshape(-1, 2)
        a, b = xy[:-1], xy[1:]
        ab = b - a
        L2 = np.maximum((ab * ab).sum(1), 1e-12)
        out = np.empty(len(pts))
        for n, q in enumerate(pts):
            t = np.clip(((q - a) * ab).sum(1) / L2, 0.0, 1.0)
            d = dnp.hypot(*(a + t[:, None] * ab - q).T)
            j = int(np.argmin(d))
            if d[j] > 3.0:
                return None
            out[n] = z[j] + (z[j + 1] - z[j]) * t[j]
        return out

    def _apply_carriageways(self, plans, specs):
        """CW_ON: the plans of motorway- and trunk-family roads set to their carriageways' profiles (in place)."""
        for n, ((fid, p), sp) in enumerate(zip(plans, specs)):
            if sp is None or _cw.family(getattr(sp, "cls", None) + ("_link" if _is_link(sp) else "")) is None:
                continue
            xy = np.asarray(p.xy, np.float64)[:, :2]
            if len(xy) < 2:
                continue
            z = self._cw_z_at(xy, xy, str(fid).split(":")[0])
            if z is None:
                continue
            np_ = _raised(p, z, widen=False)
            plans[n] = (fid, np_)

    def _pin_cw_ends(self, plans, specs):
        """SEAMS_ON: each motorway- or trunk-family plan's end that is a bridge abutment (Plan.abut) back to the height
        of its carriageway's profile there, which is the height the deck was drawn at (roads.DECK_Z_HOOK). The passes
        after _apply_carriageways (the grade guard, the junction snaps) fit a plan's end to the roads and the ground
        beside it, so the road came up to its deck's end 1.4-1.7 m under it: a step into the bridge (the M-21 over a
        street in Nemiia, 48.4656 N 27.7711 E, 2026-11-08). The profile is taken back where the plan has it within
        3 m, the plan's own offset there where not; either eased out over SEAM_GRADE (SEAM_RUN_MIN_M .. MAX_M) so no
        new step lies further on. Plans changed in place; whether any was."""
        done = False
        pins = []                           # (x, y, z) of the ends pulled back to their decks
        for n, ((fid, p), sp) in enumerate(zip(plans, specs)):
            if sp is None or _cw.family(getattr(sp, "cls", None) + ("_link" if _is_link(sp) else "")) is None:
                continue
            ab = getattr(p, "abut", None)
            if ab is None or not (ab[0] or ab[1]):
                continue
            xy = np.asarray(p.xy, np.float64)[:, :2]
            if len(xy) < 2:
                continue
            base = str(fid).split(":")[0]
            z = np.array(p.z, np.float64)
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            prof = self._cw_z_at(xy, xy, base)      # (None where a vertex is off the profile: ends read one by one)
            out = z.copy()
            for end, flag in ((0, ab[0]), (-1, ab[1])):
                if not flag:
                    continue
                at = self._cw_z_at(xy, xy[end:end + 1] if end == 0 else xy[end:], base)
                if at is None:
                    continue
                d = float(np.asarray(at)[0]) - float(z[end])
                if abs(d) < SEAM_MIN_M:
                    pins.append((float(xy[end][0]), float(xy[end][1]), float(z[end]) + d))     # (the streets' mouths)
                    continue
                run = float(np.clip(abs(d) / SEAM_GRADE, SEAM_RUN_MIN_M, SEAM_RUN_MAX_M))
                a = s if end == 0 else s[-1] - s
                t = np.clip(1.0 - a / run, 0.0, 1.0)
                w = t * t * (3.0 - 2.0 * t)
                out = out + ((prof - z) if prof is not None else d) * w
                pins.append((float(xy[end][0]), float(xy[end][1]), float(z[end]) + d))
            if np.abs(out - z).max() > 1e-6:
                np_ = _raised(p, out)
                plans[n] = (fid, np_)
                done = True
        # the roads that end at the same abutment (a street off the bridge's end): down from the deck's height
        for n, ((fid, p), sp) in enumerate(zip(plans, specs)):
            if not pins or sp is None or _cw.family(getattr(sp, "cls", None) + ("_link" if _is_link(sp) else "")) is not None:
                continue
            xy = np.asarray(p.xy, np.float64)[:, :2]
            if len(xy) < 2:
                continue
            z = np.array(p.z, np.float64)
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            out = z.copy()
            for end in (0, -1):
                near = [q for q in pins if math.hypot(q[0] - xy[end][0], q[1] - xy[end][1]) <= SEAM_SIDE_M]
                if not near:
                    continue
                d = float(np.mean([q[2] for q in near])) - float(z[end])
                a = s if end == 0 else s[-1] - s
                if abs(d) >= SEAM_MIN_M:
                    run = float(np.clip(abs(d) / SEAM_SIDE_GRADE, *SEAM_SIDE_RUN_M))
                    t = np.clip(1.0 - a / run, 0.0, 1.0)
                    out = out + d * t * t * (3.0 - 2.0 * t)
                out = self._hold_mouth(out, a)
            if np.abs(out - z).max() > 1e-6:
                np_ = _raised(p, out)
                plans[n] = (fid, np_)
                done = True
        return done

    @staticmethod
    def _hold_mouth(z, a):
        """z (n,) of a street at the end of a deck, a (n,) the distance of each vertex from that end: the end's height held
        for SEAM_MOUTH_M (the wedge of the deck's level the junction makes beside the carriageway: 48.46547 N 27.77097 E,
        Nemiia, 2026-11-09: it stood 0.5 m over the street, as a step with a concrete edge), then back to the street's own
        profile at SEAM_MOUTH_GRADE. A street that does not meet its own profile again inside its length is left as it was."""
        n = len(z)
        order = np.argsort(a, kind="stable")
        za, aa = np.asarray(z, np.float64)[order], np.asarray(a, np.float64)[order]
        held = aa <= SEAM_MOUTH_M
        if n < 3 or held.sum() < 2 or held.all():
            return z
        out = za.copy()
        out[held] = za[0]
        prev, ap = za[0], max(float(aa[held][-1]), 0.0)
        for i in np.flatnonzero(~held):
            lim = SEAM_MOUTH_GRADE * (aa[i] - ap)
            dz = za[i] - prev
            if abs(dz) <= lim:
                res = np.asarray(z, np.float64).copy()
                res[order] = out
                return res
            prev += lim if dz > 0 else -lim
            ap = aa[i]
            out[i] = prev
        return z

    def _abut_ends(self, key, pe, ok=None):
        """Which of the points pe (n, 2) (road ends; ok: those to look at) near cell key are within APPROACH_TOUCH_M
        of a bridge's end in their own cell."""
        la, lo, _ = self.frame.enu_to_geodetic(pe[:, 0], pe[:, 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        lon0, lat0, lon1, lat1 = (float(v) for v in key.bounds())
        dla = np.maximum(np.maximum(lat0 - la, la - lat1), 0.0) * 111320.0
        dlo = np.maximum(np.maximum(lon0 - lo, lo - lon1), 0.0) * 111320.0 * dnp.cos(np.radians(la))
        touch = dnp.hypot(dla, dlo) <= APPROACH_CELL_M
        if ok is not None:
            touch &= ok
        homes = {}
        tj = np.flatnonzero(touch)
        for j, home in zip(tj.tolist(), mapcells.cells_of(la[tj], lo[tj])):
            homes.setdefault(home, []).append(j)
        for home, js in homes.items():
            ends = self._cell_enu(home, ground=False)["ends"]
            js = np.asarray(js)
            if not len(ends):
                touch[js] = False
                continue
            d = dnp.hypot(pe[js, None, 0] - ends[None, :, 0], pe[js, None, 1] - ends[None, :, 1])
            touch[js] = (d <= APPROACH_TOUCH_M).any(axis=1)
        return touch

    def _ext_abut(self, key, abut, ext):
        """abut (n, 2) of cell key's parts with their extensions' (_extensions) outer ends beside it, (n, 4): does the
        line before a part, after it end where a bridge begins? A bridge's end past the cell's border is no end of a
        part of this cell, and its embankment was read there as the road's own grade."""
        out = np.zeros((len(abut), 4), bool)
        out[:, :2] = abut
        at = [(j, k) for j, pair in enumerate(ext) for k, line in enumerate(pair) if line is not None and len(line) >= 2]
        if at:
            on = self._abut_ends(key, np.array([np.asarray(ext[j][k], np.float64)[-1, :2] for j, k in at]))
            for (j, k), v in zip(at, on.tolist()):
                out[j, 2 + k] = v
        return out

    def _end_raised(self, xy):
        """m the abutment at bridge end xy is raised by its approach ramps (_lift_approaches: the most any road leading
        onto it rises there, its fill slope kept clear of the roads beside), 0 when it is not raised."""
        got = self._end_lift(xy)
        if got is None:
            return 0.0
        lift, others, approaches = got[:3]
        best = 0.0
        for line, half in approaches:
            at_end = bool(dnp.hypot(*(line[-1] - xy)) <= dnp.hypot(*(line[0] - xy)))
            a = approach_add(line, at_end, lift, half, others,
                             MEASURED_SIDE_RUN if (len(got) > 4 and got[4] is not None) or (len(got) > 6 and got[5])
                             else SLOPE_RUN)
            if a is not None:
                best = max(best, float(a[-1] if at_end else a[0]))
            if JR_CARRY and JUNCTION_RAISE_ON and JR_RAISE and best < lift:
                # (its short approach's junction raised by another deck's: as high as that carries it, the approach
                # climbing RAMP_GRADE at most from it: ramp_envelope)
                ln = np.asarray(line, np.float64)[:, :2]
                L = float(dnp.hypot(*np.diff(ln, axis=0).T).sum())
                if L <= JUNCTION_STUB_M:
                    far = ln[0] if at_end else ln[-1]
                    jl = self._junction_lift(far, np.asarray(xy, np.float64)[:2])
                    if jl is not None:
                        zf, zb = self._z_raw(np.array([far, np.asarray(xy, np.float64)[:2]]))
                        import fast
                        best = fast._ef.stub_carried_raise(best, float(lift), float(zb), float(zf), float(jl[0]), L,
                                                           float(RAMP_GRADE))
        return best

    def _bridge_cls_at(self, p, q):
        """The class of the mapped bridge whose end is p and whose vertex before it is q (m), or None."""
        la, lo, _ = self.frame.enu_to_geodetic(np.array([p[0]]), np.array([p[1]]), 0.0)
        hc = self._cell_enu(mapcells.cell_of(float(la[0]), float(lo[0])), ground=False)
        ends = hc["ends"]
        if not len(ends) or not hc.get("bridge_cls"):
            return None
        for i in np.flatnonzero(dnp.hypot(ends[:, 0] - p[0], ends[:, 1] - p[1]) < 0.05).tolist():
            bi = hc["end_of"][i]
            b = np.asarray(hc["bridges"][bi], np.float64)[:, :2]
            if any(dnp.hypot(*(a - p)) < 0.05 and dnp.hypot(*(c - q)) < 0.05 for a, c in ((b[0], b[1]), (b[-1], b[-2]))):
                return hc["bridge_cls"][bi]
        return None

    def _end_filled(self, line, at_end, past=False):
        """m: the ground at a bridge's first (at_end False) or last end as fill_abutment lays its approach there, read
        straight on past the end (the approach roads' own plans are not made yet): its embankment's top where the
        line ends down the slope, else the ground at the end. With past, never above the highest ground read past the
        end: an embankment rises out of a hollow to the level the road comes from, and where the ground only falls
        away from the end (a span on a hill's brow, the slope steepening below it) fill_abutment's line through the
        far ground runs above every point of it. -inf when ABUT_FILL_ON is off."""
        if not ABUT_FILL_ON:
            return -np.inf
        b = np.asarray(line, np.float64)[:, :2]
        p, q = (b[-1], b[-2]) if at_end else (b[0], b[1])
        u = p - q
        n = float(dnp.hypot(*u))
        if n < 1e-9:
            return -np.inf
        cls = self._bridge_cls_at(p, q)
        d = np.arange(0.0, max(ABUT_FAR_M, BANK_FAR_M if cls == "busway" else 0.0) + 1e-6, PROFILE_STEP)
        pts = p[None] + d[:, None] * (u / n)[None]
        la, lo, _ = self.frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        try:
            z = np.asarray(self.elev(np.asarray(la), np.asarray(lo)), np.float64).reshape(-1)
        except Exception as e:      # (ground past the end unread: the end's own estimate, as before)
            _caught(e)
            log.debug("grading: fill past bridge end %s: %s: %s", np.round(p), type(e).__name__, e)
            return -np.inf
        top = float(fill_abutment(z, False, cls=cls)[0])
        return min(top, float(z.max())) if past else top

    @_marked("end_cache", lambda self, xy: _point_key(xy))
    def _end_lift(self, xy):
        """(lift m, other road lines [(xy (k, 2), half width)], the roads leading onto it [(xy, half width)]) when the
        road end xy is a bridge abutment to raise, else None. A pure function of the map around the bridge (its cells,
        fetched as needed), cached per point (_point_key)."""
        k = _point_key(xy)
        with self.lock:
            if not hasattr(self, "end_cache"):
                self.end_cache = {}
            if k in self.end_cache:
                self._marks_seen("end_cache", k)
                return self.end_cache[k]
        res = None
        try:
            res = self._end_lift_calc(np.asarray(xy, np.float64))
        except Exception as e:      # no ramp rather than no grading
            _caught(e)
            log.debug("grading: approach at %s: %s: %s", k, type(e).__name__, e)
        with self.lock:
            if k not in self.end_cache:
                self.end_cache[k] = res
                self._marks_at("end_cache", k)
            self._marks_seen("end_cache", k)
            return self.end_cache[k]

    def _cell_enu(self, k, ground=True):
        """Cell k's road parts in the anchor frame, made once: {"bridges": [line (k, 2)], "ends": (n, 2) bridge end
        points, "end_of": [bridge index per end], "ground": [(line, half width, cls)], "ground_ids":
        [(feature id, part index, road_smoothing)] per ground part} (the longest copy of each part).
        With ground False, only the bridges (most plan ends touch none: their cells' ground roads are not needed).
        Kept for the ENU_CACHE_MAX cells used last; a cell another thread is making is waited for (cleared whole at
        128 cells, while the planning threads made the same cells at once, a 36-tile downtown Los Angeles set made
        318 cells for 242, ~125 ms each, 2026-10-27)."""
        key = (str(k), ground)
        with self.lock:
            if not hasattr(self, "enu_cache"):
                self.enu_cache, self.enu_making = OrderedDict(), {}
            while True:
                hit = key if key in self.enu_cache else (str(k), True)
                got = self.enu_cache.get(key) or (self.enu_cache.get((str(k), True)) if not ground else None)
                if got is not None:
                    self.enu_cache.move_to_end(hit)
                    short = self.__dict__.get("enu_short", {}).get(hit)
                    break
                ev = self.enu_making.get(key)
                if ev is None:
                    ev = self.enu_making[key] = threading.Event()
                    break
                self.lock.release()
                try:
                    jobtrace.ev_wait("e_enu", ev, 60.0) if jobtrace.ON else ev.wait(60.0)
                finally:
                    self.lock.acquire()
                if key not in self.enu_cache and self.enu_making.get(key) is ev:    # (its maker gave up: make it here)
                    break
        import revisit
        if got is not None:
            # (made while something it read failed, or on the lidar rule: who reads the kept copy is short of it too,
            # as _short_read. It was read again without a word: a deck's correction made again from the kept geometry
            # of a cell on the rule counted as complete)
            if short:
                if short[0]:
                    revisit.fault(here=True)
                if short[1]:
                    revisit.fault(lidar=True)
            return got
        try:
            with revisit.scope() as made:
                out = self._cell_enu_calc(k, ground)
            with self.lock:
                self.enu_cache[key] = out
                self.enu_cache.move_to_end(key)
                marks = self.__dict__.setdefault("enu_short", {})
                if made.n or made.lidar:
                    marks[key] = (bool(made.n), bool(made.lidar))
                else:
                    marks.pop(key, None)
                while len(self.enu_cache) > ENU_CACHE_MAX:
                    marks.pop(self.enu_cache.popitem(last=False)[0], None)
            return out
        finally:
            with self.lock:
                if self.enu_making.get(key) is ev:
                    del self.enu_making[key]
            ev.set()

    def _cell_enu_calc(self, k, ground):
        parts = {}
        f = self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
        span_ll = []
        if f is not None and len(f):
            bs = roadsmod.bridge_specs(f)
            rs = roadsmod.road_specs(f, None, self.widths) if ground else [None] * len(f)
            placement = roadsmod.placement_context([f], None, self.widths)     # (as the road tiles draw them)
            classes = f.attrs.get("class")
            subtypes = f.attrs.get("subtype")
            for i in range(len(f)):
                if bs[i] is None and rs[i] is None:
                    cls = str(classes[i]) if classes is not None else ""
                    sub = str(subtypes[i]) if subtypes is not None else "road"
                    if sub == "road" and cls in WALK_SPAN_CLASSES:
                        for ring in roadsmod.bridge_parts(f, i):
                            ring = np.asarray(ring, np.float64)
                            if len(ring) >= 2:
                                span_ll.append(ring)
                    continue
                fid = str(f.ids[i])
                # (a bridge part's level: OSM's layer as Overture's level rules, 1 without one; stacked decks' order)
                blv = roadsmod.bridge_levels(f, i) if bs[i] is not None else []
                for kind, sp, ps in (("bridge", bs[i], roadsmod.bridge_parts(f, i) if bs[i] is not None else ()),
                                     ("ground", rs[i], roadsmod.ground_parts(f, i) if rs[i] is not None else ())):
                    # (keyed as in every cell's copy: roads.part_keys; a long road's copies number them differently)
                    for n, (j, ring) in enumerate(roadsmod.keyed(roadsmod.part_keys(f, i, kind) if ps else None, ps)):
                        ring = placement.ring(self.frame, f, i, np.asarray(ring, np.float64), sp, fid)
                        kk = (fid, kind, j)
                        lv = float(blv[n]) if kind == "bridge" and n < len(blv) else 0.0
                        if len(ring) >= 2 and (kk not in parts or len(ring) > len(parts[kk][0])):
                            parts[kk] = (ring, sp, lv)
        # the rail bridges (railways.DRAWN lines' bridge pieces): the roads under them dip as under a road overpass
        # (_lower_underpasses), nothing else (no ramps, no abutments: a line's deck is never raised for a road).
        # (GitHub #311 / #345 / #364: the track lay across the road under a rail bridge)
        rail, rail_g, rail_track = [], [], []
        if f is not None and len(f) and f.attrs.get("subtype") is not None:
            import railways
            sub, rcls = f.attrs["subtype"], f.attrs.get("class")
            for i in range(len(f)):
                got = railways.drawn(f, i, bridges=True) if str(sub[i]) == "rail" else None
                if got is None:
                    continue
                # (an abandoned line has no track: no road dips under its bridge. The bridge may still stand in the
                # elevation, which is taken out of the ground as any deck's: rail_bridges, not rail_decks. A road
                # bridge built over the line stands as high as ever, and its approaches rise to it: rail_ground)
                gone = railways.hidden(got[1])
                for kind, rings in railways._pieces(f, i):
                    if kind == "bridge":
                        rings = [np.asarray(r, np.float64) for r in rings if len(r) >= 2]
                        rail += rings
                        rail_track += [not gone] * len(rings)
                    elif kind == "ground" and ground and got[0] != "tram":
                        # (and the tracks on the ground: a road bridge's approaches rise over them as over a road,
                        # GitHub #324)
                        rail_g += [np.asarray(r, np.float64) for r in rings if len(r) >= 2]
        bridges, ground_l, ends, end_of, bcls, ground_ids, bids, blevels, bhalf = [], [], [], [], [], [], [], [], []
        bparts = []                     # (per bridge: its part key, roads.part_keys': _struct_parts' one copy a part)
        ground_link = []                # (per ground part: a freeway's link: the junction raise, _end_lift_raw)
        items = sorted(parts.items())
        if items:               # (the frame's conversion once for every part: it is per call)
            allr = np.concatenate([ring for _k, (ring, _sp, _lv) in items])
            ae, an, _ = self.frame.geodetic_to_enu(allr[:, 1], allr[:, 0], 0.0)
            axy = np.stack([np.asarray(ae, np.float64), np.asarray(an, np.float64)], axis=1)
        k0 = 0
        for (fid, kind, j), (ring, sp, lv) in items:
            line = axy[k0:k0 + len(ring)]
            k0 += len(ring)
            if kind == "bridge":
                end_of += [len(bridges), len(bridges)]
                ends += [line[0], line[-1]]
                bridges.append(line)
                bids.append(fid)
                bparts.append(j)
                blevels.append(lv)
                # (one half width a bridge: two merged changes each appended it, and bridge i got bridge i // 2's)
                bhalf.append(float(getattr(sp, "width", None) or 8.0) / 2)
                cls = getattr(sp, "cls", None)
                bcls.append(cls + "_link" if cls is not None and _is_link(sp) else cls)
            else:
                ground_l.append((line, sp.width / 2 + shoulder(sp), sp.cls))
                far = FOLLOW_LIDAR and self._coarse_ll(ring)
                ground_ids.append((fid, j, road_smoothing(sp, far)))
                ground_link.append(_is_link(sp))
        rail_xy, rail_gxy = [], []
        if rail or rail_g:
            allr = np.concatenate(rail + rail_g)
            re_, rn, _ = self.frame.geodetic_to_enu(allr[:, 1], allr[:, 0], 0.0)
            rxy = np.stack([np.asarray(re_, np.float64), np.asarray(rn, np.float64)], axis=1)
            k0 = 0
            for ring, out_ in [(r, rail_xy) for r in rail] + [(r, rail_gxy) for r in rail_g]:
                out_.append(rxy[k0:k0 + len(ring)])
                k0 += len(ring)
        mouths = []
        if f is not None and len(f) and ground:
            ml = [placement.ring(self.frame, f, i, np.asarray(r, np.float64), sp, str(f.ids[i]))[[0, -1]]
                  for i, sp in enumerate(roadsmod.tunnel_specs(f)) if sp is not None
                  for r in roadsmod.tunnel_parts(f, i) if len(r) >= 2]
            if ml:
                ml = np.concatenate(ml)
                me, mn, _ = self.frame.geodetic_to_enu(ml[:, 1], ml[:, 0], 0.0)
                mouths = np.stack([np.asarray(me, np.float64), np.asarray(mn, np.float64)], axis=1)
        limits = []
        if f is not None and len(f) and ground and (RAIL_SIGNED_ON or roadsmod.ROAD_SIGNED_ON):
            # (not a bridge's own limit, with the road signs on: a road under is not cleared by it; off: as before)
            hl = roadsmod.height_limit_lines(f, on_bridges=not roadsmod.ROAD_SIGNED_ON)
            if hl:
                allh = np.concatenate([r for r, _h in hl])
                he, hn, _ = self.frame.geodetic_to_enu(allh[:, 1], allh[:, 0], 0.0)
                hxy = np.stack([np.asarray(he, np.float64), np.asarray(hn, np.float64)], axis=1)
                k0 = 0
                for r, h in hl:
                    limits.append((hxy[k0:k0 + len(r)], h))
                    k0 += len(r)
        span_xy = []
        if span_ll:
            alls = np.concatenate(span_ll)
            se, sn, _ = self.frame.geodetic_to_enu(alls[:, 1], alls[:, 0], 0.0)
            sxy = np.stack([np.asarray(se, np.float64), np.asarray(sn, np.float64)], axis=1)
            k0 = 0
            for ring in span_ll:
                span_xy.append(sxy[k0:k0 + len(ring)])
                k0 += len(ring)
        return {"bridges": bridges, "bridge_cls": bcls, "bridge_ids": bids, "bridge_parts": bparts,
                "bridge_levels": blevels,
                "bridge_half": bhalf, "ground": ground_l, "ground_ids": ground_ids, "ground_link": ground_link,
                "end_of": end_of, "span_bridges": span_xy,
                "ends": np.asarray(ends, np.float64).reshape(-1, 2), "rail_bridges": rail_xy, "rail_ground": rail_gxy,
                "rail_decks": [r for r, track in zip(rail_xy, rail_track) if track],      # (those with a track on them)
                "height_limits": limits,
                "mouths": np.asarray(mouths, np.float64).reshape(-1, 2),        # (the ends of the tunnels' parts)
                # (each line's box [min e, min n, max e, max n], made once: the passes skip the far ones at once)
                "ground_box": _line_boxes([g[0] for g in ground_l]), "rail_ground_box": _line_boxes(rail_gxy)}

    def _decks_ll(self, lonlat):
        """_decks_near of the cell holding the middle of a lon/lat part (a pin height's plan: the cell's own plans
        read the same decks)."""
        if not UNDER_DECK_ON or lonlat is None or not len(lonlat):
            return []
        mid = np.asarray(lonlat, np.float64)[len(lonlat) // 2]
        return self._decks_near(mapcells.cell_of(float(mid[1]), float(mid[0])))

    @_marked("_decks_memo", lambda self, key: str(key))
    def _decks_near(self, key):
        """[(line (k, 2), half width)] of the road and rail decks within UNDER_DECK_PAD_M of cell key (deck_capped's),
        each once, made once per cell; [] with UNDER_DECK_ON off."""
        if not UNDER_DECK_ON or key is None:
            return []
        memo = self.__dict__.setdefault("_decks_memo", {})
        with self.lock:
            got = memo.get(str(key))
            self._marks_seen("_decks_memo", str(key))
        if got is not None:
            return got
        lon0, lat0, lon1, lat1 = (float(v) for v in key.bounds())
        pla = UNDER_DECK_PAD_M / 111320.0
        plo = pla / max(0.05, dmath.cos(math.radians((lat0 + lat1) / 2)))
        keys = sorted(set(mapcells.cells_for_bbox(lat0 - pla, lon0 - plo, lat1 + pla, lon1 + plo)) | {key}, key=str)
        out, seen, short = [], set(), False
        for k in keys:
            try:
                # (its bridges only: the decks and their widths are in both tables; the ground roads of every cell
                # within UNDER_DECK_PAD_M were ~0.35 s of each Manhattan road tile, 2026-11-03)
                c = self._cell_enu(k, ground=False)
            except Exception as e:      # (that cell's decks left out rather than no plans; not kept: asked again)
                _caught(e)
                log.debug("grading: decks of %s: %s: %s", k, type(e).__name__, e)
                short = True
                continue
            halves = c.get("bridge_half") or [0.0] * len(c["bridges"])
            for line, half in (list(zip(c["bridges"], halves))
                               + [(r, railwaysmod.DECK_HALF_M) for r in c.get("rail_bridges", ())]
                               + [(r, WALK_SPAN_HALF_M) for r in c.get("span_bridges", ())]):
                if len(line) < 2 or half <= 0:
                    continue
                k2 = (round(float(line[0, 0]), 1), round(float(line[0, 1]), 1), round(float(line[-1, 0]), 1), len(line))
                if k2 not in seen:
                    seen.add(k2)
                    out.append((line, half))
        out = _Decks(out)
        if not short:
            with self.lock:
                memo[str(key)] = out
                self._marks_at("_decks_memo", str(key))
        else:           # (a cell's decks left out: who reads these is short of them)
            import revisit
            revisit.fault(here=True)
        return out

    # --- bridges in the elevation (DECK_GROUND_*) ------------------------------------------------------------------
    @staticmethod
    def _deck_rows(c):
        """[(key, line (k, 2), half width)] of a cell's road, rail and walkway decks (_cell_enu's)."""
        halves = c.get("bridge_half") or [0.0] * len(c["bridges"])
        out = []
        for line, half in (list(zip(c["bridges"], halves))
                           + [(r, railwaysmod.DECK_HALF_M) for r in c.get("rail_bridges", ())]
                           + [(r, WALK_SPAN_HALF_M) for r in c.get("span_bridges", ())]):
            line = np.asarray(line, np.float64)[:, :2]
            if len(line) < 2 or not half > 0:
                continue
            out.append((deck_key(line, half), line, float(half)))
        return out

    def _enu_ahead(self, keys):
        """_cell_enu(k, ground=False) of the cells of keys not made yet, made side by side (up to ENU_AHEAD_THREADS):
        each one's level ranges can wait up to roadz.LIDAR_GAPS_WAIT_S for its lidar's answer, and one after another a
        cold first block's deck patches (_cell_deck_patches, before its cell's plans) waited 28 of its 42 s on them
        at Grand Island (py-spy, 2026-11-11). The same tables as one by one (the callers read them in their order);
        the helper threads' revisit faults go to the caller's thread (what is planned on a table made short is not
        kept), and a failed one is left to the caller (made again there, its error handled as before)."""
        with self.lock:
            cache = self.__dict__.get("enu_cache") or {}
            now = time.monotonic()
            todo = [k for k in keys if (str(k), False) not in cache and (str(k), True) not in cache
                    and not (self.failed.get(k) is not None and now - self.failed[k] < RETRY_S)]
        if len(todo) < 2:
            return
        import revisit
        dem = getattr(self, "dem", None)
        urgent = dem is not None and getattr(dem, "is_urgent", lambda: False)()

        def one(k):
            f0, l0 = revisit.thread_faults(), revisit.thread_lidar_faults()
            try:
                if urgent:
                    with dem.urgent():
                        self._cell_enu(k, ground=False)
                else:
                    self._cell_enu(k, ground=False)
            except Exception as e:      # (the caller makes it again and handles it)
                log.debug("grading: bridges of %s ahead: %s: %s", k, type(e).__name__, e)
            return revisit.thread_faults() - f0, revisit.thread_lidar_faults() - l0
        with ThreadPoolExecutor(min(len(todo), ENU_AHEAD_THREADS), thread_name_prefix="enu-ahead") as ex:
            got = list(ex.map(one, todo))
        revisit.carry(sum(n for n, _ in got), sum(m for _, m in got))

    def _decks_in(self, keys, seen=None):
        """({key: (line, half width)} of the decks of cells keys, each once (the first cell's copy); whether a cell was
        missing). seen, a dict: where the read was short of anything (a cell faulted, missing or short), filled with
        {key: (faults, lidar rule faults)} of the whole read for EVERY deck found (for _deck_patches(decks, seen)): which
        cell's copy of a deck is found, and so its home and its line, depends on every cell read (a short cell may have
        left out the copy a clean read takes first), tq428. The dict is kept with the cells' rows it was made from, and
        handed out again while every cell still gives those very rows (read, and short, anew each time): callers must
        not change it."""
        import revisit
        got, short = [], False
        with revisit.scope() as read:       # (the outer scopes count it too)
            if ENU_AHEAD_ON:
                self._enu_ahead(keys)
            for k in keys:
                rows = self._deck_rows_of(k)
                short = short or rows is None
                got.append(rows)
            if short:       # (a cell's decks left out, also one that failed a moment ago and is not asked again yet:
                revisit.fault(here=True)    # who reads these, with or without any deck in them, is short of that cell)
        mk = tuple(str(k) for k in keys)
        memo = self.__dict__.setdefault("_dg_in", OrderedDict())
        with self.lock:
            kept = memo.get(mk)
            if kept is not None:
                memo.move_to_end(mk)
        if kept is not None and all(a is b for a, b in zip(kept[0], got)):
            out = kept[1]
        else:
            out = {}
            for rows in got:
                for key, line, half in rows or ():
                    out.setdefault(key, (line, half))
            with self.lock:
                memo[mk] = (got, out)
                memo.move_to_end(mk)
                while len(memo) > DECK_GROUND_PACKS_KEPT:
                    memo.popitem(last=False)
        if seen is not None and (read.n or read.lidar):
            seen.update(dict.fromkeys(out, (read.n, read.lidar)))
        return out, short

    def _deck_rows_of(self, k):
        """_deck_rows of cell k (made once per cell's parts), or None when its road data could not be read (asked
        again after RETRY_S, as its plans are). None is short to its reader, also in the retry time (tq428: a deck's
        correction made without its home cell's copy was kept complete)."""
        import revisit
        with self.lock:
            failed = self.failed.get(k)
        if failed is not None and time.monotonic() - failed < RETRY_S:
            revisit.fault(here=True)
            return None
        try:
            c = self._cell_enu(k, ground=False)
        except Exception as e:      # (that cell's decks left out; nothing kept)
            _caught(e)
            log.debug("grading: deck ground of %s: %s: %s", k, type(e).__name__, e)
            with self.lock:
                self.failed[k] = time.monotonic()
            revisit.fault(here=True)        # (also after an error _caught lets pass: the decks are left out)
            return None
        rm = self.__dict__.setdefault("_dg_rows", {})
        got = rm.get(str(k))
        if got is None or got[0] is not c:      # (made once per cell's parts)
            got = rm[str(k)] = (c, self._deck_rows(c))
            if len(rm) > 2 * ENU_CACHE_MAX:
                rm.clear()
        return got[1]

    def _cells_round(self, lat, lon, reach):
        """The map cells within reach m of the points (as _keys)."""
        pad = reach / 111320.0
        padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(lat)))))
        keys = mapcells.cells_for_points(lat, lon, pad, padlon)
        if len(keys) > SPREAD_CELLS:
            keys = mapcells.cells_near_points(lat, lon, pad, padlon)
        return keys

    def _home_copies(self, keys, decks, seen=None):
        """[(line, half width)] of the decks keys of decks {key: (line, half)}: each its home cell's copy (the cell holding
        its first point, one of the cells it lies in, which its patch reads anyway), else the one given. Every cell
        decodes its own copy of a road (~1e-5 m from the others'), and a deck's correction (kept per deck) was made from
        the copy of whichever cell asked first: plans depended on the order cells were planned in (2026-11-12).
        Also [(faults, lidar rule faults)] of each one's read, said as it was read (tq428: a mark looked up later in
        the shared enu_short table can be gone by then, evicted or popped by a clean copy made since). The faults of
        each one's finding (seen, _decks_in) are its too, whether its home holds it or not: the home is chosen from the
        line found (its first point), and where the home cell does not hold it, the line found is used."""
        import revisit
        firsts = np.array([decks[k][0][0] for k in keys], np.float64).reshape(-1, 2)
        la, lo, _ = self.frame.enu_to_geodetic(firsts[:, 0], firsts[:, 1], 0.0)
        homes = mapcells.cells_of(np.asarray(la, np.float64), np.asarray(lo, np.float64))
        out, faults = [], []
        for k, home in zip(keys, homes):
            with revisit.scope() as read:       # (each deck's own read: the outer scopes count it too)
                rows = self._deck_rows_of(home)
            # (a clean finding whose home misses the deck (its first point within ~1e-5 m of a cell edge) uses the line
            # found, kept complete: an order dependence without a fault, tq row 'clean-edge deck home')
            out.append(next(((ln, h) for kk, ln, h in rows or () if kk == k), decks[k]))
            sn, sl = (seen or {}).get(k, (0, 0))
            faults.append((read.n + sn, read.lidar + sl))
        return out, faults

    def _deck_patches(self, decks, seen=None):
        """{key: patch or None} of decks {key: (line, half width)}: a patch (line, half, rows (m, 6): station arc, ground
        left, ground right, foot left, foot right, weight) where the elevation holds a bridge under the deck, else None.
        Each deck's own (its samples and the decks round it within DECK_GROUND_REACH_M, whatever cell asks), made once;
        the missing ones in one probe. seen: _decks_in's faults of the decks' finding (where it was short)."""
        memo = self.__dict__.setdefault("_dg_memo", OrderedDict())
        short_memo = self.__dict__.setdefault("_dg_short", {})     # key -> (monotonic time, patch): made short
        out, todo = {}, []
        now = time.monotonic()
        # (the corrections made while something they read failed, or stood on the lidar rule: never among the kept
        # ones. Each is used, and said to its reader (as _short_read), for DECK_GROUND_RETRY_S at most, then made
        # again: once its inputs are there it is complete and kept. key -> (monotonic time, patch, lidar only))
        faulted = self.__dict__.setdefault("_dg_faulted", {})
        stats = self.__dict__.setdefault("_dg_stats", {"batches": 0, "faulted": 0, "alone": 0, "short": 0,
                                                       "portal_made": 0})
        was_short, was_lidar = False, False
        with self.lock:
            for k in decks:
                if k in memo:
                    memo.move_to_end(k)
                    out[k] = memo[k]
                elif k in faulted and now - faulted[k][0] < DECK_GROUND_RETRY_S:
                    out[k] = faulted[k][1]
                    was_short, was_lidar = was_short or not faulted[k][2], was_lidar or faulted[k][2]
                elif k in short_memo and now - short_memo[k][0] < RETRY_S:
                    out[k] = short_memo[k][1]
                    was_short = True
                else:
                    todo.append(k)
        import revisit
        if was_short:
            revisit.fault(here=True)
        if was_lidar:
            revisit.fault(lidar=True)
        if not todo:
            return out
        with revisit.scope() as made:       # (what making them reads short: its faults reach the reader's scope too)
            got, elev = self._deck_patches_make(todo, decks, now, seen)
        stats["batches"] += 1
        # Which of them are short of something, each by what its own making depends on: the cells whose kept geometry
        # it was made from (its home cell's and those it lies in: short ones say so as they are read, _cell_enu,
        # whether this batch made them or read the kept copies) and the batch's elevation read. That read is one call
        # for the whole batch: when it failed, each correction is made alone to see whose read it was.
        own = {k: elev for k in todo}
        if (elev[0] or elev[1]) and len(todo) > 1:
            stats["faulted"] += 1
            for k in todo:
                with revisit.scope():
                    one, own[k] = self._deck_patches_make([k], decks, now, seen)
                got[k] = one[k]
                stats["alone"] += 1
        marks = {k: (bool(own[k][0] or got[k][2][0]), bool(own[k][1] or got[k][2][1])) for k in todo}
        # (a fault of the batch that none of them accounts for, read through something kept without its mark: all of
        # them are short of it, never none)
        for kind, seen in ((0, made.n), (1, made.lidar)):
            if seen and not any(m[kind] for m in marks.values()):
                marks = {k: ((True, m[1]) if kind == 0 else (m[0], True)) for k, m in marks.items()}
        with self.lock:
            for k, (patch, ok, _f) in got.items():
                n, lidar = marks[k]
                if not ok:          # (a neighbour cell missing: made again after RETRY_S, as the cell is asked again)
                    short_memo[k] = (now, patch)
                elif n or lidar:
                    faulted[k] = (now, patch, not n)
                    stats["short"] += 1
                else:
                    memo[k] = patch
                    faulted.pop(k, None)
            while len(memo) > DECK_GROUND_KEPT:
                memo.popitem(last=False)
            if len(short_memo) > DECK_GROUND_KEPT:
                short_memo.clear()
            if len(faulted) > DECK_GROUND_KEPT:
                faulted.clear()
        if any(not ok for _p, ok, _d in got.values()):
            revisit.fault(here=True)        # (a neighbour cell missing: nothing else says so to the reader)
        out.update({k: patch for k, (patch, _ok, _d) in got.items()})
        return out

    def _deck_patches_make(self, todo, decks, now, seen=None):
        """({key: (patch or None, whether every cell round it was read, (faults, lidar rule faults) of the kept geometry
        its making read: its home cell's and those it lies in, said as they were read)}, (faults, lidar rule faults) of
        the elevation read) of the decks todo (_deck_patches)."""
        import fast
        import revisit
        lines, home_faults = self._home_copies(todo, decks, seen)
        read_faults = []
        # each deck's neighbours (the decks of the cells it lies in: no cells read past them): their footprints are
        # left out of its side samples
        masks, mask_of, mbox, keep, by_cells = [], [], [], [], {}
        for (line, half), hf in zip(lines, home_faults):
            la, lo, _ = self.frame.enu_to_geodetic(line[:, 0], line[:, 1], 0.0)
            cells = tuple(self._cells_round(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0))
            got = by_cells.get(cells)
            if got is None:             # (the decks of those cells, their boxes: once per cell set)
                # (the set's read faults kept with it: every deck made from it is short of them, not only the first)
                with revisit.scope() as read:
                    near, short = self._decks_in(cells)
                # (per cell set: another set's copy of a neighbour deck is another cell's, and a deck's patch then
                # depended on the decks patched with it)
                idx = np.arange(len(masks), len(masks) + len(near), dtype=np.int64)
                masks += [v for _k, v in sorted(near.items())]
                mbox.append(_line_boxes([ml for ml, _mh in masks[len(masks) - len(near):]]))
                mh = np.array([h for _ml, h in masks[len(masks) - len(near):]], np.float64).reshape(-1, 1)
                bx = np.concatenate([mbox[-1][:, :2] - mh, mbox[-1][:, 2:] + mh], axis=1)
                got = by_cells[cells] = (idx, bx, short, (read.n, read.lidar))
            idx, bx, short, sf = got
            keep.append(not short)
            read_faults.append((hf[0] + sf[0], hf[1] + sf[1]))
            r = DECK_GROUND_REACH_M + DECK_GROUND_MASK_M
            lo_, hi_ = line.min(0) - r, line.max(0) + r
            near_ = (bx[:, 2] >= lo_[0]) & (bx[:, 3] >= lo_[1]) & (bx[:, 0] <= hi_[0]) & (bx[:, 1] <= hi_[1])
            mask_of.append([int(j) for j in idx[near_]])
        dirs = np.radians(np.asarray(DECK_GROUND_DIRS_DEG, np.float64))
        args = (DECK_GROUND_STEP_M, DECK_GROUND_OFFS_M, DECK_GROUND_FIX_M, dirs, DECK_GROUND_REACH_M)
        pts = fast.deck_ground_probe(lines, *args)
        elev = (0, 0)
        if len(pts):
            la, lo, _ = self.frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            with revisit.scope() as read:
                z = np.asarray(self.elev_raw(np.asarray(la, np.float64), np.asarray(lo, np.float64)), np.float64).ravel()
            elev = (read.n, read.lidar)
        else:
            z = np.zeros(0)
        active, soff, rows = fast.deck_ground_fit(lines, *args, z, masks, mask_of, DECK_GROUND_SLOPE,
                                                  DECK_GROUND_T0_M, DECK_GROUND_T1_M, DECK_GROUND_MASK_M)
        a = 0
        got = {}
        mboxes = np.concatenate(mbox) if mbox else np.zeros((0, 4))
        for k, (line, half), on, mo in zip(todo, lines, active, mask_of):
            if on:
                r = np.array(rows[soff[a]:soff[a + 1]], np.float64)
                if DECK_GROUND_ABUT_M > 0 and len(r):
                    r[:, 5] *= deck_ground_abut_taper(line, r[:, 0], [masks[j][0] for j in mo],
                                                      boxes=mboxes[np.array(mo, np.int64)])
                got[k] = (line, half, r)
                a += 1
            else:
                got[k] = None
        return {k: (got[k], ok, d) for k, ok, d in zip(todo, keep, read_faults)}, elev

    def _pack_of(self, act):
        """deck_ground_apply's arrays of corrected decks act [(line, half, rows)]: (lat/lon box (4,), off, xy, half,
        soff, rows), or None without any."""
        if not act:
            return None
        import fast
        off, xy, half = fast._lines_flat([(p[0], p[1]) for p in act])
        soff = np.r_[0, np.cumsum([len(p[2]) for p in act])].astype(np.int64)
        rows = np.ascontiguousarray(np.concatenate([p[2] for p in act]), np.float64)
        r = max(float(np.max(p[2][:, 3:5])) for p in act) + DECK_GROUND_BLEND_M + DECK_GROUND_END_M + 1.0
        lo_, hi_ = xy.min(0) - r, xy.max(0) + r
        ce = np.array([lo_[0], hi_[0], lo_[0], hi_[0]])
        cn = np.array([lo_[1], lo_[1], hi_[1], hi_[1]])
        bla, blo, _ = self.frame.enu_to_geodetic(ce, cn, 0.0)
        bla, blo = np.asarray(bla, np.float64), np.asarray(blo, np.float64)
        # (the box's corners in lat/lon, widened a little: the frame's lines are not parallels and meridians)
        g = 2.0 * r / 111320.0
        gl = g / max(0.05, dmath.cos(math.radians(min(89.0, float(np.abs(bla).max()) + g))))
        box = np.array([bla.min() - g, blo.min() - gl, bla.max() + g, blo.max() + gl])
        return _DeckPack((box, off, xy, half, soff, rows))

    def _cell_deck_patches(self, key):
        """[(deck key, line (k, 2), half width, rows (m, 6))] of the corrected decks within reach of cell key's box,
        kept with its plans (plancache): the ground it grades reads them without the map's road data
        (_deck_pack_cells)."""
        if not DECK_GROUND_ON:
            return []
        try:
            lon0, lat0, lon1, lat1 = (float(v) for v in key.bounds())
            keys = self._cells_round(np.array([lat0, lat1]), np.array([lon0, lon1]),
                                     DECK_GROUND_REACH_M + DECK_GROUND_END_M + DECK_GROUND_BLEND_M)
            seen = {}
            decks, _short = self._decks_in(keys, seen)
            # (only the decks within reach of the cell: the other decks of those cells lie in further cells, whose
            # parts their side samples' neighbours would be read from; 18 more cells per Baltimore cell, 2026-11-10)
            r = DECK_GROUND_REACH_M + DECK_GROUND_END_M + DECK_GROUND_BLEND_M
            ce, cn, _ = self.frame.geodetic_to_enu(np.array([lat0, lat0, lat1, lat1]), np.array([lon0, lon1, lon0, lon1]),
                                                   0.0)
            ce, cn = np.asarray(ce, np.float64), np.asarray(cn, np.float64)
            x0, y0, x1, y1 = ce.min() - r, cn.min() - r, ce.max() + r, cn.max() + r
            decks = {k: (ln, h) for k, (ln, h) in decks.items()
                     if ln[:, 0].max() >= x0 and ln[:, 1].max() >= y0 and ln[:, 0].min() <= x1 and ln[:, 1].min() <= y1}
            patches = self._deck_patches(decks, seen)
        except Exception as e:      # (the elevation as it is there rather than no plans; what is planned on it short)
            if type(e).__name__ == "Abandoned":
                raise
            log.debug("grading: deck ground of cell %s: %s: %s", key, type(e).__name__, e)
            import revisit
            revisit.fault(here=True)
            return []
        return [(k, p[0], p[1], p[2]) for k, p in sorted(patches.items()) if p is not None]

    def _portal_cell_decks(self, key):
        """(cell key's corrected decks (_cell_deck_patches), whether they are kept) for a tunnel portal's ground (apply
        roads_only): made here, in this planner's frame, from the map and the elevation alone, whatever this process
        has planned. The ones kept with the cells planned (dgcells: filled as this process plans a cell or reads in
        another region's) made a portal's height depend on the order cells were planned in, on whether their plans came
        from the plan cache and on the planner they were made in (tq425). Kept in memory (PORTAL_DECKS_KEPT) only when
        made complete (revisit.saveable, rule K); else used for this read alone (its faults are in the reader's scopes
        already) and made again at the next (_deck_patches' retry times). The complete ones also in the revisit cache
        (plancache.portal_store: half a second of a road process per cell, in each process of every session)."""
        import revisit
        kept = self.__dict__.setdefault("_portal_decks", OrderedDict())
        with self.lock:
            if key in kept:
                kept.move_to_end(key)
                return kept[key], True
        disk = self.shared if DECK_GROUND_ON and hasattr(self.shared, "portal_load") else None
        item, dg = disk.portal_load(key, self.region) if disk is not None else (None, None)
        if dg is not None:
            with self.lock:
                dg = kept.setdefault(key, dg)
                kept.move_to_end(key)
                while len(kept) > PORTAL_DECKS_KEPT:
                    kept.popitem(last=False)
            return dg, True
        with revisit.scope() as made:
            dg = self._cell_deck_patches(key)
        if item is not None and revisit.saveable(made) and made.until is None:
            disk.portal_store(item, key, self.region, dg)
        stats = self.__dict__.setdefault("_dg_stats", {"batches": 0, "faulted": 0, "alone": 0, "short": 0,
                                                       "portal_made": 0})
        with self.lock:
            stats["portal_made"] = stats.get("portal_made", 0) + 1
            if not revisit.saveable(made):
                return dg, False
            dg = kept.setdefault(key, dg)
            kept.move_to_end(key)
            while len(kept) > PORTAL_DECKS_KEPT:
                kept.popitem(last=False)
        return dg, True

    def _deck_pack_cells(self, keys, portal=False):
        """_pack_of the corrected decks kept with the plans of cells keys (planned: _cell_plans), each deck once.
        portal (a tunnel portal's ground, apply roads_only): the cells' own corrected decks instead, made whatever is
        planned (_portal_cell_decks; never dgcells). Kept per cell set and kind."""
        mk = (tuple(sorted(str(k) for k in keys)), bool(portal))
        memo = self.__dict__.setdefault("_dg_cell_packs", OrderedDict())
        with self.lock:
            if mk in memo:
                memo.move_to_end(mk)
                return memo[mk]
            if not portal:
                recs = [self.dgcells.get(k) for k in keys]
        if portal:
            got = [self._portal_cell_decks(k) for k in keys]
            recs = [dg for dg, _kept in got]
            done = all(kept for _dg, kept in got)
        else:
            done = all(r is not None for r in recs)
        seen = {}
        for r in recs:
            for dk, line, half, rows in (r or ()):
                seen.setdefault(dk, (line, half, rows))
        pack = self._pack_of([seen[k] for k in sorted(seen)])
        if done:
            with self.lock:
                memo[mk] = pack
                while len(memo) > DECK_GROUND_PACKS_KEPT:
                    memo.popitem(last=False)
        return pack

    def _stack_entry(self, key, dg):
        """What the elevation reads while cell key is planned (_deck_ground): its corrected decks dg
        (_cell_deck_patches) as a pack, and its bounds (lon0, lat0, lon1, lat1): the points they hold every deck of."""
        return self._pack_of([(ln, h, r) for _k, ln, h, r in dg]), (key.bounds() if hasattr(key, "bounds") else None)

    def _deck_ground(self, lat, lon, z, e=None, n=None, keys=None, portal=False):
        """z (n,) at points (lat, lon) (frame ENU e, n when at hand) with the bridges the elevation holds under mapped
        decks taken out (DECK_GROUND_*): z itself when nothing changes. keys: the planned cells round the points whose
        kept corrections are used (apply); None: the cell this thread is planning's for its own points and the decks
        round the others (_near_pack), else the planned cells' the points lie in (the plans' own elevation: never a cell
        read for it). Pure in the map and the elevation (each point's decks are those within DECK_GROUND_REACH_M of it,
        whatever else is asked with it: every one of them is kept with the plans of the point's own cell). A point past
        the cell being planned read that cell's decks alone, and a height kept per point (railways' ground, the rail
        nodes, the abutments') was the first planned cell's: plans depended on the order cells were planned in
        (2026-11-12). portal (with keys: a tunnel portal's ground, apply roads_only): the cells' own corrected decks,
        made whatever is planned (_deck_pack_cells)."""
        if not DECK_GROUND_ON or not len(z):
            return z
        try:
            past = None
            if keys is None:
                stack = self._dg_local.__dict__.get("stack")
                if stack:
                    pack, bounds = stack[-1]
                    if bounds is not None:
                        lon0, lat0, lon1, lat1 = (float(v) for v in bounds)
                        past = ~((lat >= lat0) & (lat <= lat1) & (lon >= lon0) & (lon <= lon1))
                        if not past.any():
                            past = None
                else:
                    keys = self._planned_keys(self._cells_round(lat, lon, 0.0))
                    pack = self._deck_pack_cells(keys) if keys else None
            else:
                pack = self._deck_pack_cells(keys, portal=portal)
            out = self._apply_pack(pack, lat, lon, z, e, n, None if past is None else ~past)
            if past is not None:
                zp = np.asarray(out, np.float64)[past]
                got = self._apply_pack(self._near_pack(lat[past], lon[past]), lat[past], lon[past], zp,
                                       None if e is None else e[past], None if n is None else n[past])
                if got is not zp:
                    out = np.array(out, np.float64, copy=True)
                    out[past] = got
            return out
        except Exception as ex:     # (the elevation as it is rather than none)
            _caught(ex)
            log.debug("grading: deck ground: %s: %s", type(ex).__name__, ex)
            return z

    def _apply_pack(self, pack, lat, lon, z, e=None, n=None, which=None):
        """z lowered under the decks of pack (_pack_of) at the points (lat, lon) (which: only those), or z itself."""
        if pack is None:
            return z
        box = pack[0]
        inside = (lat >= box[0]) & (lat <= box[2]) & (lon >= box[1]) & (lon <= box[3])
        if which is not None:
            inside &= which
        if not inside.any():
            return z
        if e is None:
            ei, ni, _ = self.frame.geodetic_to_enu(lat[inside], lon[inside], 0.0)
        else:
            ei, ni = e[inside], n[inside]
        import fast
        parts = _decks_reaching(pack, ei, ni)
        if parts is None:
            return z
        got = fast.deck_ground_apply(ei, ni, np.asarray(z, np.float64)[inside], *parts, DECK_GROUND_BLEND_M,
                                     DECK_GROUND_END_M)
        if got is None:
            return z
        out = np.array(z, np.float64, copy=True)
        out[inside] = got
        return out

    def _near_pack(self, lat, lon):
        """_pack_of the corrected decks that can reach any of the points (lat, lon): every deck within
        DECK_GROUND_REACH_M + END + BLEND of them, from the cells round them (_cell_deck_patches' rule round a cell), or
        None. Kept per deck set."""
        r = DECK_GROUND_REACH_M + DECK_GROUND_END_M + DECK_GROUND_BLEND_M
        pad = r / 111320.0          # (the cells within r of each point, not of their box: no cells read for nothing)
        cells = mapcells.cells_near_points(lat, lon, pad, pad / max(0.05, dmath.cos(math.radians(float(np.mean(lat))))))
        import revisit
        seen = {}
        with revisit.scope() as found:      # (a cell missing or short: its decks may be among those that reach them)
            keys, lines, boxes = self._near_decks(cells, seen)
        if not keys:
            return None
        e, n, _ = self.frame.geodetic_to_enu(lat, lon, 0.0)
        e, n = np.asarray(e, np.float64), np.asarray(n, np.float64)
        hit = np.flatnonzero((boxes[:, 2] >= e.min() - r) & (boxes[:, 3] >= n.min() - r) & (boxes[:, 0] <= e.max() + r)
                             & (boxes[:, 1] <= n.max() + r))
        if len(hit) and len(e) > 1:     # (a deck within r of one of the points, not only of their box)
            hit = hit[_boxes_hold(boxes[hit], e, n, r)]
        if not len(hit):
            return None
        mk = tuple(sorted(keys[i] for i in hit))
        memo = self.__dict__.setdefault("_dg_near_packs", OrderedDict())
        with self.lock:
            got = memo.get(mk)
            if got is not None and (got[1] is None or time.monotonic() - got[1] < DECK_GROUND_RETRY_S):
                memo.move_to_end(mk)
            else:
                got = None
        if got is not None:
            # (a pack of corrections short of something says so at every read, as they do themselves: it was handed
            # to the next cell's planning in a clean scope, whose plans were kept, or shared, as complete)
            if got[2][0]:
                revisit.fault(here=True)
            if got[2][1]:
                revisit.fault(lidar=True)
            return got[0]
        with revisit.scope() as b:
            patches = self._deck_patches({keys[i]: lines[i] for i in hit}, seen)
        act = [p for _k, p in sorted(patches.items()) if p is not None]
        pack = self._pack_of(act) if act else None
        dm = self.__dict__.get("_dg_memo", {})
        with self.lock:
            # (of corrections short of something, or made from a missing cell's neighbours: made again after
            # DECK_GROUND_RETRY_S, as _deck_patches makes them again)
            # (and the faults of their finding, where a deck's line came from a short read: _near_decks keeps none)
            fn = b.n or any(seen.get(k, (0, 0))[0] for k in mk)
            fl = b.lidar or any(seen.get(k, (0, 0))[1] for k in mk)
            fn, fl = fn or found.n, fl or found.lidar
            whole = all(k in dm for k in mk) and not (fn or fl)
            memo[mk] = (pack, None if whole else time.monotonic(), (bool(fn), bool(fl)))
            while len(memo) > DECK_GROUND_PACKS_KEPT:
                memo.popitem(last=False)
        return pack

    def _near_decks(self, keys, seen=None):
        """(deck keys, [(line, half width)], boxes (n, 4): min e, min n, max e, max n) of the decks of cells keys
        (_decks_in), kept per cell set while every cell was read and none of them short of something (_near_pack asks
        for the same few sets all along). seen: as _decks_in's (nothing on a kept set's read: kept only clean).
        A set read short is read again at every ask, but its boxes are made again only when its decks are other ones
        (while the lidar's answers were missing, a Berlin cell made them at every elevation read)."""
        import revisit
        mk = tuple(str(k) for k in keys)
        memo = self.__dict__.setdefault("_dg_near_cells", OrderedDict())
        with self.lock:
            if mk in memo:
                memo.move_to_end(mk)
                return memo[mk]
        # (a cell's short kept geometry says so as it is read, not by its being missing: its decks kept here were
        # handed to later packs silently, and once the cell was made again clean, a stale deck's patch, its home cell
        # no longer holding it, was made with nothing short and kept whole, tq428)
        with revisit.scope() as read:
            decks, short = self._decks_in(keys, seen)
        boxed = self.__dict__.setdefault("_dg_near_boxes", OrderedDict())
        with self.lock:
            had = boxed.get(mk)
        if had is not None and had[0] is decks:
            got = had[1]
        else:
            got = (list(decks), list(decks.values()), _line_boxes([ln for ln, _h in decks.values()]))
            with self.lock:
                boxed[mk] = (decks, got)
                boxed.move_to_end(mk)
                while len(boxed) > DECK_GROUND_PACKS_KEPT:
                    boxed.popitem(last=False)
        if not (short or read.n or read.lidar):
            with self.lock:
                memo[mk] = got
                while len(memo) > DECK_GROUND_PACKS_KEPT:
                    memo.popitem(last=False)
        return got

    def _elev_decked(self, la, lo):
        """self.elev: elev_raw with the bridges it holds under mapped decks taken out (_deck_ground)."""
        z = self.elev_raw(la, lo)
        lat = np.asarray(la, np.float64).ravel()
        lon = np.asarray(lo, np.float64).ravel()
        zz = np.asarray(z, np.float64)
        if zz.size != lat.size or not lat.size:
            return z
        got = self._deck_ground(lat, lon, zz.ravel())
        return z if got is zz.ravel() or got is None else got.reshape(zz.shape)

    def _ground_table(self, keys, cs):
        """The ground road parts of the cells keys (cs: their _cell_enu), each once (the first copy, by its first point
        and length), in their order: (lines, half widths, boxes' lo (n, 2), hi (n, 2), first points, last points).
        Kept per cell set (every bridge end near them asks: a loop over each part per end was most of
        _lift_approaches, 2026-10-25)."""
        mk = tuple(str(k) for k in keys)
        memo = self.__dict__.setdefault("_ground_tables", {})
        with self.lock:
            got = memo.get(mk)
        if got is not None and all(a is b for a, b in zip(got[0], cs)):
            return got[1]
        lines, halves, seen = [], [], set()
        for c in cs:
            for line, half, _cls in c["ground"]:
                key = (round(float(line[0, 0]), 1), round(float(line[0, 1]), 1), len(line))
                if key in seen:
                    continue
                seen.add(key)
                lines.append(line)
                halves.append(half)
        f64 = np.float64
        if lines:
            tab = (lines, halves, np.array([ln.min(0) for ln in lines], f64), np.array([ln.max(0) for ln in lines], f64),
                   np.array([ln[0] for ln in lines], f64), np.array([ln[-1] for ln in lines], f64))
        else:
            z = np.zeros((0, 2), f64)
            tab = (lines, halves, z, z, z, z)
        with self.lock:
            if len(memo) > 64:
                memo.clear()
            memo[mk] = (list(cs), tab)
        return tab

    def _end_lift_calc(self, xy):
        """_end_lift_raw with the roads beside the ramp that lead onto another abutment near it, itself raised at least
        TWIN_SHARE as much, left out of its caps: the two rise together (a divided road's two carriageways onto their
        decks, side by side 10 m apart: each capped the other's ramp to nothing, both abutments 3.3 m under the decks'
        measured ends, Springfield's Old Keene Mill Road, 2026-10-31, approachlidar.py)."""
        got = self._end_lift_raw(xy)
        if got is None or not TWIN_ON or not got[1]:
            return got
        cand = self._ends_near([xy], TWIN_M + APPROACH_TOUCH_M, APPROACH_TOUCH_M, TWIN_M)[0]
        if cand is None:
            raise LookupError("a cell's road parts round it could not be read")
        if not len(cand):
            return got
        keep, lifts, rising = [], {}, []

        def ground_z(p):
            la_, lo_, _ = self.frame.enu_to_geodetic(np.array([p[0]]), np.array([p[1]]), 0.0)
            return float(np.asarray(self.elev(la_, lo_), np.float64).reshape(-1)[0])
        top = ground_z(xy) + float(got[0])      # (this abutment's raised top)
        # each line's first and last point against every candidate, all in one dnp.hypot (elementwise: the same bits
        # as one call per end; rows 2 i and 2 i + 1 are line i's ends)
        pe = np.array([np.asarray(line, np.float64)[j, :2] for line, _half in got[1] for j in (0, -1)], np.float64)
        dd_all = dnp.hypot(cand[None, :, 0] - pe[:, None, 0], cand[None, :, 1] - pe[:, None, 1])
        for i, (line, half) in enumerate(got[1]):
            twin = False
            for dd in (dd_all[2 * i], dd_all[2 * i + 1]):
                k = int(np.argmin(dd))
                if dd[k] <= APPROACH_TOUCH_M:
                    kk = (round(float(cand[k, 0]), 2), round(float(cand[k, 1]), 2))
                    if kk not in lifts:
                        other = self._end_lift_raw(cand[k])
                        lift_o = 0.0 if other is None else float(other[0])
                        if FAST_DECK_GROUND and other is not None and not other[3] and \
                                not (len(other) > 5 and other[5]) and self._end_never_raised(cand[k]):
                            lift_o = 0.0        # (asked, never raised: its road stays down beside this ramp)
                        if JUNCTION_RAISE_ON and JR_CAPS and other is not None and len(other) == len(got) == 4 and \
                                lift_o >= max(JUNCTION_MIN_LIFT, TWIN_SHARE * float(got[0])) and \
                                self._jr_at(cand[k], computed=True):
                            rising.append({_line_key(ln) for ln, _h in other[1]})
                        lifts[kk] = (lift_o, ground_z(cand[k]) + lift_o)
                    # (raised as much, or standing as high already: its approach's fill is at this one's level, no
                    # conflict between them: Overpass Road's westbound deck starts 9 m higher than the eastbound's,
                    # its approach on the old embankment, and capped the eastbound ramp to 3 m of 9.9, GitHub #1043)
                    twin = twin or lifts[kk][0] >= TWIN_SHARE * float(got[0]) or \
                        (JUNCTION_RAISE_ON and JR_TWIN and len(got) == 4 and not got[3] and float(got[0]) >= JUNCTION_MIN_LIFT
                         and self._jr_at(xy, computed=True) and lifts[kk][1] >= top - TWIN_TOP_TOL_M)
            if not twin:
                keep.append((line, half))
        # (a road that does not cap such a twin rises with it, or has its junction raised by it: it does not cap this ramp
        # either. A busway between a street's two carriageways, all three onto new bridges over I-94, crosses their
        # junction without a node of its own: its ramp fell back to the old ground, 4 m under the lanes beside it, GitHub
        # #2156; one that passes right beside this abutment stands at its own ground there and caps it as before: the
        # lanes beside a street's end at Porte Maillot in Paris, GitHub #1083)
        if rising:
            keep = [(ln, h) for ln, h in keep if all(_line_key(ln) in r for r in rising) or
                    _seg_dist(np.asarray(ln, np.float64)[:, :2], np.asarray(xy, np.float64)[:2]) <= RISING_BESIDE_M]
        return (got[0], keep) + tuple(got[2:])

    @_marked("_xsolve_cache", lambda self, bridge: np.asarray(bridge, np.float64)[:, :2].tobytes())
    def _xsolve(self, bridge):
        """crossings.ON: the bridge (line (k, 2), a single span no other bridge part joins) and the roads under it
        solved together (crossings.solve), cached per bridge: {"ends": (2, 2) its end points, "raise": (2,) m each end
        is raised over its own ground (its trusted height, filled up to its road's past it, + the lift), "lift": m,
        "cross": [(point (2,), the road's target height there)]}. None where it does not apply (a chain, a long or a
        rail bridge, no road under it, no trusted ground), and the rules as before decide."""
        bridge = np.asarray(bridge, np.float64)[:, :2]
        k = bridge.tobytes()            # (this very line: _point_key)
        with self.lock:
            memo = self.__dict__.setdefault("_xsolve_cache", {})
            if k in memo:
                self._marks_seen("_xsolve_cache", k)
                return memo[k]
        res = None
        try:
            res = self._xsolve_calc(bridge)
        except Exception as e:      # the rules as before rather than no grading
            _caught(e)
            log.debug("grading: crossing solve at %s: %s: %s", np.round(bridge[0], 1), type(e).__name__, e)
        with self.lock:
            if len(memo) > 4096:
                memo.clear()
            if k not in memo:
                memo[k] = res
                self._marks_at("_xsolve_cache", k)
            self._marks_seen("_xsolve_cache", k)
            return memo[k]

    def _xsolve_calc(self, bridge):
        import crossings as xs
        f64 = np.float64
        L = float(dnp.hypot(*np.diff(bridge, axis=0).T).sum())
        if L < 2 * APPROACH_MIN_CROSS_M or L > UNDER_MAX_BRIDGE_M:
            return None
        la, lo, _ = self.frame.enu_to_geodetic(bridge[:, 0], bridge[:, 1], 0.0)
        la, lo = np.asarray(la, f64), np.asarray(lo, f64)
        pad = (xs.TIE_M + 20.0) / 111320.0
        keys = sorted(set(mapcells.cells_for_points(la, lo, pad, pad / max(0.05, dmath.cos(math.radians(float(la[0]))))))
                      | {mapcells.cell_of(float(la[0]), float(lo[0]))}, key=str)
        cs = [self._cell_enu(kk) for kk in keys]
        bridges, cls = [], None
        for c in cs:
            for line, bc in zip(c["bridges"], c.get("bridge_cls", [None] * len(c["bridges"]))):
                bridges.append(line)
                if cls is None and len(line) == len(bridge) and np.allclose(line[:, :2], bridge, atol=0.05):
                    cls = bc
        if cls is None or bridge_chain(bridge, bridges):
            return None                 # (not a road bridge we know, or a chain: stage 1 is single spans)
        if CW_ON and _cw.family(cls) is not None and self._cw_z_at(bridge, bridge[:1]) is not None:
            return None                 # (a carriageway's: its profile decides, carriageways.py)
        # the ground roads near it, each once, with their class (paths apart: they neither tie nor weigh much)
        lo_b, hi_b = bridge.min(0) - xs.TIE_M - 20.0, bridge.max(0) + xs.TIE_M + 20.0
        lines, halves, classes, seen = [], [], [], set()
        for c in cs:
            for line, half, gc in c["ground"]:
                if gc in UNGRADED or len(line) < 2:
                    continue
                if (line.max(0) < lo_b).any() or (line.min(0) > hi_b).any():
                    continue
                kk = (round(float(line[0, 0]), 1), round(float(line[0, 1]), 1), len(line))
                if kk in seen:
                    continue
                seen.add(kk)
                lines.append(np.asarray(line, f64)[:, :2])
                halves.append(float(half))
                classes.append(gc)
        if not lines:
            return None
        crs = roadsmod._crossings([bridge], lines)
        crs = [c for c in crs if APPROACH_MIN_CROSS_M <= c[1] <= L - APPROACH_MIN_CROSS_M]
        if not crs:
            return None
        # which line each crossing is on (roads._crossings reports the point; the nearest line holds it)
        cr_line = []
        for c in crs:
            pt = np.asarray(c[2], f64)
            cr_line.append(int(np.argmin([_seg_dist(ln, pt) for ln in lines])))

        def z_at(p):
            p = np.asarray(p, f64).reshape(-1, 2)
            la_, lo_, _ = self.frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
            return np.asarray(self.elev(np.asarray(la_, f64), np.asarray(lo_, f64)), f64).ravel()
        # the bridge: its half width (its approaches' carriageway, as wide as the widest road meeting its ends)
        ends = np.array([bridge[0], bridge[-1]], f64)
        half_over = 0.0
        for ln, h in zip(lines, halves):
            if min(dnp.hypot(*(ln[0] - ends).T).min(), dnp.hypot(*(ln[-1] - ends).T).min()) <= APPROACH_TOUCH_M:
                half_over = max(half_over, h)
        half_over = half_over or 6.0
        g_end = z_at(ends)
        u0, u1 = xs.end_dirs(bridge)
        t_end = [xs.trusted_over(ends[0], u0, z_at), xs.trusted_over(ends[1], u1, z_at)]
        base = np.array([g if t is None else max(g, min(t, g + xs.FILL_MAX_M)) for g, t in zip(g_end, t_end)], f64)
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(bridge, axis=0).T))]
        clear = roadsmod.deck_road_clear(roadsmod.deck_depth(roadsmod.geom_span([bridge]))) + ROAD_LIFT
        low_ground = bool(np.min(base) < seatiles.SEA_E + xs.LOW_M)
        fixed = str(cls) in APPROACH_SKIP
        # (a motorway or trunk off low ground is not lifted: the roads under it give way, as #126. Lifted, Perth's
        # Mitchell Freeway rose 1-4 m to each of its street bridges, humps along it where a street dipping 1-2 m under
        # it was all it took. Its ends are still brought up to its road's trend past them: left on their embankments'
        # slopes, the freeway dipped 1-2 m into each bridge and humped over the street, the user 2026-11-01)
        roads_ = [ln for ln, gc in zip(lines, classes) if gc not in xs.PATHS]
        deck, low, w_down, drop_max, pts = [], [], [], [], []
        floor = seatiles.SEA_E + UNDER_SEA_M
        for c, li in zip(crs, cr_line):
            pt = np.asarray(c[2], f64)
            arc = float(c[1])
            ln = lines[li]
            u = xs.dir_at(ln, pt)
            t_low = xs.trusted_under(pt, u, half_over, z_at)
            here = float(z_at(pt)[0])
            # (a real cutting the DEM has keeps its depth: the trusted height is never over the road's own there)
            tl = here if t_low is None else min(t_low, here)
            deck.append(base[0] + (base[1] - base[0]) * arc / max(L, 1e-9))
            low.append(tl)
            nt = 0 if classes[li] in xs.PATHS else xs.ties(pt, roads_, ln)
            w_down.append(xs.down_cost(classes[li], nt, low_ground))
            dm = UNDER_MAX_DROP_M
            if UNDER_SEA_ON and tl >= floor:
                dm = min(dm, max(0.0, tl - floor))
            drop_max.append(dm)
            pts.append(pt)
        cap = xs.MAX_LIFT_FIXED_M if str(cls) in APPROACH_SKIP else min(xs.MAX_LIFT_M, APPROACH_MAX_LIFT)
        if fixed and not low_ground:
            cap = 0.0
        lift, drops = xs.solve(deck, low, clear, xs.up_cost(cls), np.array(w_down), cap, np.array(drop_max))
        out = {"ends": ends, "raise": base - g_end + lift, "lift": lift, "top": base + lift,
               "reach": half_over + xs.UNDER_GAP_M,
               "cross": [(p, float(t - d)) for p, t, d in zip(pts, low, drops)]}
        log.debug("grading: crossing solve %s (%.0f m, ends %s, trusted %s, clear %.1f, cost %.1f) over %s: lift %.1f, "
                  "roads to %s", cls, L, np.round(g_end, 1), np.round(base, 1), clear, xs.up_cost(cls),
                  [(classes[li], round(t, 1), round(w, 1)) for li, t, w in zip(cr_line, low, w_down)], lift,
                  [round(t, 1) for _p, t in out["cross"]])
        return out

    @_marked("_gm_cache", lambda self, xy: _point_key(xy))
    def _grade_match(self, xy):
        """m (signed) the approach at the bridge end xy is raised (> 0) or lowered (< 0) so the single span it ends is no
        steeper than SEAM_DECK_GRADE: half of what the ground at its two ends differs by over that, the lower end up, the
        higher down, within SEAM_MATCH_MAX_M; None for a chain, a carriageway's or never-raised class's bridge, or when the
        slope is fine. A pure function of the map around the bridge, cached per point."""
        k = _point_key(xy)
        with self.lock:
            cache = self.__dict__.setdefault("_gm_cache", {})
            if k in cache:
                self._marks_seen("_gm_cache", k)
                return cache[k]
        res = None
        try:
            res = self._grade_match_calc(np.asarray(xy, np.float64))
        except Exception as e:      # no match rather than no grading
            _caught(e)
            log.debug("grading: grade match at %s: %s: %s", k, type(e).__name__, e)
        with self.lock:
            if k not in cache:
                cache[k] = res
                self._marks_at("_gm_cache", k)
            self._marks_seen("_gm_cache", k)
            return cache[k]

    def _grade_match_calc(self, xy):
        la, lo, _ = self.frame.enu_to_geodetic(np.array([xy[0]]), np.array([xy[1]]), 0.0)
        home = mapcells.cell_of(float(la[0]), float(lo[0]))
        hc = self._cell_enu(home, ground=False)
        if not len(hc["ends"]):
            return None
        d = dnp.hypot(hc["ends"][:, 0] - xy[0], hc["ends"][:, 1] - xy[1])
        hit = np.flatnonzero(d <= APPROACH_TOUCH_M)
        if not len(hit):
            return None
        if NEAREST_END:
            hit = hit[np.argsort(d[hit], kind="stable")]
        bi = hc["end_of"][int(hit[0])]
        bridge = np.asarray(hc["bridges"][bi], np.float64)[:, :2]
        cls = (hc.get("bridge_cls") or [None] * len(hc["bridges"]))[bi]
        if cls is None or cls in APPROACH_SKIP or str(cls).endswith("_link") or (
                CW_ON and _cw.family(cls) is not None):
            return None
        lam, lom, _ = self.frame.enu_to_geodetic(bridge[:, 0], bridge[:, 1], 0.0)
        pad = 50.0 / 111320.0
        padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(lam)))))
        keys = sorted(set(mapcells.cells_for_points(lam, lom, pad, padlon)) | {home}, key=str)
        bridges = [b for kk in keys for b in self._cell_enu(kk, ground=False)["bridges"]]
        if bridge_chain(bridge, bridges) or not bridge_chain_ends_free(bridge, bridges, bridge[0])                 or not bridge_chain_ends_free(bridge, bridges, bridge[-1]):
            return None             # (a chain, or a joint: its ends are no abutments)
        L = float(dnp.hypot(*np.diff(bridge, axis=0).T).sum())
        if L < 4.0:
            return None
        ends = np.array([bridge[0], bridge[-1]])
        ela, elo, _ = self.frame.enu_to_geodetic(ends[:, 0], ends[:, 1], 0.0)
        z = np.asarray(self.elev(ela, elo), np.float64).reshape(-1)
        if SEAM_FILLED_ON:
            # (each end as its approach is laid there: on its embankment's top where the map line ends down the bank,
            # fill_abutment, as overpass_cands' deck_ends. A stream bridge's north end mapped 3 m down the bank by
            # Alsfeld (B 62, 50.7563 N 9.2870 E) read 240.3 m against 243.3 at its south end on the same flat road:
            # the north approach, already filled level, was raised 1.4 m more and the south one lowered 1.5 m, a
            # crest and a 2.6 m drop over the 16 m deck that threw cars into the air at 80 km/h, 2026-11-16; at most
            # the ground past the end: a 7 m track bridge on the hill above Riva del Garda's Pontera tunnel, the ground
            # falling ever more steeply past its lower end, read 198.9 m there against 194.9 and 196.3 at its ends,
            # turning the match round and stepping 0.29 m onto the deck, test_drivability)
            z = np.maximum(z, [self._end_filled(bridge, False, past=True), self._end_filled(bridge, True, past=True)])
        deficit = abs(float(z[1] - z[0])) - SEAM_DECK_GRADE * L
        if deficit < 2 * APPROACH_MIN_LIFT:
            return None
        half = min(deficit / 2.0, SEAM_MATCH_MAX_M)
        mine = 0 if dnp.hypot(*(ends[0] - xy)) <= dnp.hypot(*(ends[1] - xy)) else 1
        return half if z[mine] < z[1 - mine] else -half

    # ---- BNE_DECK_STRUCT=abut (road revamp RS S2b part 2a): one abutment height per structure end -------------------

    def _struct_end(self, xy):
        """(m, the other roads beside its approach [(line, half width)], its own ground estimate m) for the road end xy
        at a bridge's end: the
        height every approach road ending there is planned to (_pin_struct_ends), shared with the twins' abutments
        beside it (earthfast.structure_abutments' end group: the decks that are one structure side by side), or None
        (no deck end within APPROACH_TOUCH_M, no twin's end there, a joint, a group over its limits). The deck end is
        the one nearest xy itself among the decks read complete round it (every cell of each copy: _struct_decks);
        its group's answer is kept per deck end (_struct_end_at), so no answer depends on which nearby point asked
        first. A pure function of the map round the end group."""
        try:
            xy = np.asarray(xy, np.float64)[:2]
            parts, read = {}, set()
            keys = self._struct_decks(parts, read, [xy])
            best, bd = None, APPROACH_TOUCH_M
            for kk in keys:
                ln = parts[kk][0]
                for e, p in ((0, ln[0]), (1, ln[-1])):
                    d_ = float(dnp.hypot(p[0] - xy[0], p[1] - xy[1]))
                    if d_ <= bd and (best is None or d_ < bd):
                        best, bd = (kk, e), d_
            if best is None:
                return None
            ln = parts[best[0]][0]
            p = ln[-1] if best[1] else ln[0]
            got = self._struct_end_at((float(p[0]), float(p[1])))
        except Exception as e:      # the plan's own end rather than no grading
            _caught(e)
            log.debug("grading: structure end at %s: %s: %s", np.round(xy, 1), type(e).__name__, e)
            return None
        return got

    def _roads_cell(self, k):
        """Map cell k's roads features (the chain stores' cell_fn)."""
        return self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")

    def _deck_end_simple(self, xy):
        """BNE_ROADSHAPE=decks: does the road end xy lead onto a deck that banks with it? The deck end nearest xy within
        APPROACH_TOUCH_M (roadshape.deck_end_at: the decks near it read whole), its deck simple at both its ends
        (_deck_end_simple_at: roadshape.end_simple, the very rule and inputs the chain solve shapes and banks the deck
        by, roadshape.part_simple) and of a banked class (roadshape.deck_bank's). Its deck then banks with the road, so
        the road keeps its bank there (plan_roads bank_through). False on any failure (the deck's own solve: drawn
        level on a failure too)."""
        try:
            got = roadshape.deck_end_at(self._roads_cell, self.frame, np.asarray(xy, np.float64)[:2], APPROACH_TOUCH_M)
            if got is None:
                return False
            key, _end, ends, spec = got
            if getattr(spec, "cls", None) not in BANK_DESIGN:
                return False
            return bool(self._deck_end_simple_at(key, 0, ends[0]) and self._deck_end_simple_at(key, 1, ends[1]))
        except Exception as e:      # the road faded level at the deck rather than no grading
            _caught(e)
            log.debug("grading: deck end at %s: %s: %s", np.round(xy, 1), type(e).__name__, e)
            return False

    @_marked("_des_cache", lambda self, key, end, ll: (str(key[0]), str(key[1]), int(end)))
    def _deck_end_simple_at(self, key, end, ll):
        """roadshape.end_simple(key, end) (ll: (lon, lat) of that end), kept per deck end with what its making read
        short (_marked: said again to every reader); an answer made short is made again."""
        k = (str(key[0]), str(key[1]), int(end))
        with self.lock:
            cache = self.__dict__.setdefault("_des_cache", {})
            if k in cache and ("_des_cache", k) not in self.__dict__.get("_marks", {}):
                self._marks_seen("_des_cache", k)
                return cache[k]
        got = bool(roadshape.end_simple(self._roads_cell, key, int(end), ll))
        with self.lock:
            cache = self.__dict__.setdefault("_des_cache", {})
            if k not in cache or ("_des_cache", k) in self.__dict__.get("_marks", {}):
                cache[k] = got              # (first, or over one made short: _marks_at notes this making's marks)
                self._marks_at("_des_cache", k)
            else:
                self._marks_seen("_des_cache", k)
            return cache[k]

    def _struct_decks(self, parts, read, anchors):
        """The road decks round anchors (points): every cell within an end's reach of each (structures.halo) read
        into parts / read (_struct_parts), then every cell each deck within STRUCT_NEAR_M of one lies in, so all its
        cells' copies are read and the copy taken is the same whichever cells were read first. Their keys, sorted."""
        import structures
        A = np.asarray(anchors, np.float64).reshape(-1, 2)
        pts = np.concatenate([structures.halo(A[i:i + 1], structures.HALF_MAX_M) for i in range(len(A))])
        a, b, _ = self.frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        todo = set(mapcells.cells_of(np.asarray(a, np.float64), np.asarray(b, np.float64)))
        while True:
            new = todo - read
            self._struct_parts(new, parts)
            read |= new
            keys = []
            for kk in sorted(parts):
                ln = parts[kk][0]
                lo_, hi_ = ln.min(0), ln.max(0)
                dx = np.maximum(np.maximum(lo_[0] - A[:, 0], A[:, 0] - hi_[0]), 0.0)
                dy = np.maximum(np.maximum(lo_[1] - A[:, 1], A[:, 1] - hi_[1]), 0.0)
                if float((dx * dx + dy * dy).min()) <= STRUCT_NEAR_M * STRUCT_NEAR_M:
                    keys.append(kk)
            more = set()
            pad = STRUCT_COPY_PAD_M / 111320.0
            for kk in keys:
                ln = parts[kk][0]
                a, b, _ = self.frame.enu_to_geodetic(ln[:, 0], ln[:, 1], 0.0)
                a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
                more |= set(mapcells.cells_for_points(a, b, pad, pad / max(0.05, dmath.cos(math.radians(float(a[0]))))))
            if not (more - read):
                return keys
            todo = more

    def _struct_parts(self, cells, into):
        """The road decks of cells (each _cell_enu's) into `into` {(fid, part): (line (k, 2) to the mm, half, class,
        level)}: one copy a part, the one with the most points (then the least by its coordinates), so the members are
        the same whatever cells were read first."""
        for key in sorted(cells, key=str):
            c = self._cell_enu(key, ground=False)
            nb = len(c["bridges"])
            for line, fid, j, cls, lv, half in zip(c["bridges"], c.get("bridge_ids", [None] * nb),
                                                   c.get("bridge_parts", [None] * nb),
                                                   c.get("bridge_cls", [None] * nb), c.get("bridge_levels", [1.0] * nb),
                                                   c.get("bridge_half", [4.0] * nb)):
                ln = np.round(np.asarray(line, np.float64)[:, :2], 3)
                if fid is None or j is None or len(ln) < 2:
                    continue
                kk = (str(fid), str(j))
                old = into.get(kk)
                if old is None or len(ln) > len(old[0]) or (len(ln) == len(old[0]) and ln.tobytes() < old[0].tobytes()):
                    into[kk] = (ln, float(half), cls, float(lv))

    @_marked("_se_cache", lambda self, e0: (round(float(e0[0]), 3), round(float(e0[1]), 3)))
    def _struct_end_at(self, e0):
        """_struct_end's answer for the deck end e0 (x, y to the mm, a deck copy's end as _struct_decks takes it),
        cached per deck end."""
        k = (round(float(e0[0]), 3), round(float(e0[1]), 3))
        with self.lock:
            cache = self.__dict__.setdefault("_se_cache", {})
            if k in cache:
                self._marks_seen("_se_cache", k)
                return cache[k]
        res = None
        try:
            res = self._struct_end_calc(np.asarray(k, np.float64))
        except Exception as e:      # the plan's own end rather than no grading
            _caught(e)
            log.debug("grading: structure end at %s: %s: %s", k, type(e).__name__, e)
        with self.lock:
            if k not in cache:
                cache[k] = res
                self._marks_at("_se_cache", k)
            self._marks_seen("_se_cache", k)
            return cache[k]

    def _struct_end_calc(self, e0):
        import fast
        import structures
        fast.require(505, "structure_abutments")     # (493 on its branch: merged as 505)
        parts, read = {}, set()

        def run(keys, h=None, need=None):
            pts, off = [], [0]
            for kk in keys:
                pts.append(parts[kk][0])
                off.append(off[-1] + len(parts[kk][0]))
            fid_of = {f: n for n, f in enumerate(sorted({kk[0] for kk in keys}))}
            n = len(keys)
            return fast._ef.structure_abutments(
                np.ascontiguousarray(np.concatenate(pts)), np.asarray(off, np.int64),
                np.asarray([structures.half_of(2.0 * parts[kk][1]) for kk in keys], np.float64),
                np.asarray([structures.WALK if str(parts[kk][2] or "").replace("_link", "") in structures.WALK_CLASSES
                            else structures.ROAD for kk in keys], np.int64),
                np.asarray([parts[kk][3] for kk in keys], np.float64),
                np.asarray([fid_of[kk[0]] for kk in keys], np.int64),
                np.full(2 * n, np.nan) if h is None else np.asarray(h, np.float64),
                np.full(2 * n, np.nan) if need is None else np.asarray(need, np.float64))

        def end_pt(kk, e):
            ln = parts[kk][0]
            return ln[-1] if e else ln[0]

        def mine(keys):
            for i, kk in enumerate(keys):
                for e in (0, 1):
                    if np.array_equal(end_pt(kk, e), e0):
                        return 2 * i + e
            return None
        # (the end group as a closure: the decks round each of its ends read complete (_struct_decks), until no end is
        # added. Decks farther than STRUCT_NEAR_M from every end it has had can neither pair with nor take an end of
        # its final ends, so which provisional ends it had on the way changes nothing)
        anchors, seen = [e0], {tuple(e0)}
        while True:
            keys = self._struct_decks(parts, read, anchors)
            g, _hgt, st = run(keys)
            me = mine(keys)
            if me is None or g[me] < 0 or st[me] in (STRUCT_ST_ALONE, STRUCT_ST_JOINT):
                log.debug("grading: structure end %s: %s", np.round(e0, 1),
                          "not a deck end" if me is None else f"status {int(st[me])} of {len(keys)} decks")
                return None
            group = [k_ for k_ in range(len(g)) if g[k_] == g[me]]
            grew = [p for p in (end_pt(keys[k_ // 2], k_ % 2) for k_ in group) if tuple(p) not in seen]
            if not grew:
                break
            seen |= {tuple(p) for p in grew}
            anchors += grew
            if len(seen) > 8 * STRUCT_GROUP_MAX:
                return None     # (a safety stop: no end group of real decks gathers this many ends on the way)
        # (each end's ground as its approach is laid there, _grade_match's; its clearance target as _lift_approaches
        # would raise it, a lower bound of the shared height however small (the group's mean can be lower), read
        # at the deck end itself, not kept)
        h = np.full(2 * len(keys), np.nan)
        need = np.full(2 * len(keys), np.nan)
        beside = None
        for k_ in group:
            kk, e = keys[k_ // 2], k_ % 2
            ln, cls = parts[kk][0], parts[kk][2]
            p = end_pt(kk, e)
            pla, plo, _ = self.frame.enu_to_geodetic(np.array([p[0]]), np.array([p[1]]), 0.0)
            zg = float(np.asarray(self.elev(pla, plo), np.float64).reshape(-1)[0])
            z = max(zg, self._end_filled(ln, bool(e), past=True)) if SEAM_FILLED_ON else zg
            h[k_] = z
            got = self._end_lift_calc(np.asarray(p, np.float64))
            if k_ == me and got is not None:
                beside = list(got[1])       # (the caps its own lift is laid under)
            never = cls in APPROACH_SKIP
            if got is None or (never and not got[3] and not (len(got) > 5 and got[5])):
                continue
            if len(got) > 6 and got[5]:
                want = float(got[6])
            elif len(got) > 4 and got[4] is not None:
                want = float(got[4])
            else:
                want = zg + float(got[0])
            need[k_] = min(want, z + APPROACH_MAX_LIFT)
        _g, hgt, st = run(keys, h, need)
        me = mine(keys)
        if me is None or st[me] != STRUCT_ST_SHARED or not np.isfinite(hgt[me]):
            log.debug("grading: structure end %s: status %s, h %s", np.round(e0, 1), None if me is None else
                      int(st[me]), np.round(h[group], 3).tolist())
            return None
        if beside is None:
            # (no lift of its own, so none of its caps: a twin's need or the group's mean can still raise it, and its fill
            # must keep clear of the roads beside it all the same (Codex review): found from the map round it. A twin's
            # approach is let in the fill only where it stands at the shared height anyway, its end's own ground or
            # clearance need there: one raised only by its own pin may be left low, a short plan (Codex review))
            own, decks = keys[me // 2], sorted({keys[k_ // 2] for k_ in group})
            top = float(hgt[me]) - 1e-3
            rise = [end_pt(keys[k_ // 2], k_ % 2) for k_ in group
                    if k_ == me or h[k_] >= top or (np.isfinite(need[k_]) and need[k_] >= top)]
            beside = self._struct_beside(end_pt(own, me % 2), [end_pt(keys[k_ // 2], k_ % 2) for k_ in group], rise,
                                         [(parts[kk][0], parts[kk][1]) for kk in decks],
                                         FAST_DECK_GROUND and parts[own][2] not in APPROACH_SKIP)
        return float(hgt[me]), beside, float(h[me])

    def _struct_beside(self, p, ends, rise, spans, fast_decks=False):
        """[(line, half width)] the fill of a shared raise at the structure end p keeps clear of, for an end whose own
        lift gave no caps (_struct_end_calc): the ground roads within a seam's reach of p (STRUCT_SEAM_RUN_M along the
        road and the fill slope of APPROACH_MAX_LIFT out from it, which bound any move _pin_struct_ends makes), but those
        leading onto one of rise (end points of the group whose approaches stand at its height: the plan's own among
        them); of those the structure's decks spans [(line, half)] cross, only the pieces out from under them (its
        abutment stands between: a road passing under and then along the approach is kept there, Codex review). Then,
        with fast_decks (FAST_DECK_GROUND, the end's own deck not fast), the motorway and trunk decks in that reach
        but the group's (an end at one of ends). A pure function of the map round p."""
        reach = STRUCT_SEAM_RUN_M[1] + SLOPE_RUN * APPROACH_MAX_LIFT + 40.0
        p = np.asarray(p, np.float64)[:2]
        lo_b, hi_b = p - reach, p + reach
        la, lo, _ = self.frame.enu_to_geodetic(np.array([p[0]]), np.array([p[1]]), 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        pad = reach / 111320.0
        keys = sorted(set(mapcells.cells_for_points(la, lo, pad, pad / max(0.05, dmath.cos(math.radians(float(la[0])))))),
                      key=str)
        cs = [self._cell_enu(k) for k in keys]
        lines, halves, lo_l, hi_l, first, last = self._ground_table(keys, cs)
        E = np.asarray(ends, np.float64).reshape(-1, 2)
        R = np.asarray(rise, np.float64).reshape(-1, 2)

        def touches(q, at):
            return len(at) > 0 and float(dnp.hypot(at[:, 0] - q[0], at[:, 1] - q[1]).min()) <= APPROACH_TOUCH_M
        out = []
        if lines:
            near = np.flatnonzero(~((hi_l < lo_b).any(1) | (lo_l > hi_b).any(1)))
            cand = [int(i) for i in near if not touches(first[i], R) and not touches(last[i], R)]
            crossed = roadsmod._crossings_by([ln for ln, _h in spans], [lines[i] for i in cand]) if cand else []
            for i, cr in zip(cand, crossed):
                if not cr:
                    out.append((lines[i], halves[i]))
                    continue
                # (a road the decks span: its points within its own and a deck's half width (and APPROACH_GAP_M) of a
                # deck's line are under it; the pieces between, resampled at 1 m, are kept)
                ln = np.asarray(lines[i], np.float64)[:, :2]
                seg = dnp.hypot(*np.diff(ln, axis=0).T)
                q = [ln[:1]]
                for j in range(len(seg)):
                    m = max(1, int(math.ceil(float(seg[j]))))
                    t = np.arange(1, m + 1, dtype=np.float64)[:, None] / m
                    q.append(ln[j] + t * (ln[j + 1] - ln[j]))
                q = np.concatenate(q)
                under = np.zeros(len(q), bool)
                for dl, dh in spans:
                    d_ = np.asarray(dl, np.float64)[:, :2]
                    if len(d_) >= 2:
                        under |= roadsmod._seg_dist(q, d_[:-1], d_[1:]).min(axis=1) <= float(dh) + float(halves[i]) + \
                            APPROACH_GAP_M
                run = []
                for k in range(len(q) + 1):
                    if k < len(q) and not under[k]:
                        run.append(k)
                        continue
                    if len(run) >= 2:
                        out.append((q[run], halves[i]))
                    run = []
        if fast_decks:
            seen = set()
            for c in cs:
                nb = len(c["bridges"])
                for bl, bc, bh in zip(c["bridges"], c.get("bridge_cls") or [None] * nb,
                                      c.get("bridge_half") or [4.0] * nb):
                    bl = np.asarray(bl, np.float64)
                    kb = (round(float(bl[0, 0]), 1), round(float(bl[0, 1]), 1), len(bl)) if len(bl) else None
                    if bc not in APPROACH_SKIP or len(bl) < 2 or kb in seen:
                        continue
                    if (bl[:, :2].max(0) < lo_b).any() or (bl[:, :2].min(0) > hi_b).any():
                        continue
                    if touches(bl[0], E) or touches(bl[-1], E):
                        continue        # (one of the structure's own decks)
                    seen.add(kb)
                    out.append((bl[:, :2], float(bh)))
        return out

    @staticmethod
    def _fill_clear(xy, add, half, others):
        """Whether the fill slope of raising the plan line xy (n, 2) by add (n,) (SLOPE_RUN x the height out from its
        edge, half) keeps APPROACH_GAP_M clear of each other road [(line, half width)] beside it, at every vertex."""
        up = np.flatnonzero(add > 1e-6)
        if not len(up) or not others:
            return True
        reach = half + SLOPE_RUN * add[up] + APPROACH_GAP_M
        for line, oh in others:
            ln = np.asarray(line, np.float64)[:, :2]
            if len(ln) < 2:
                continue
            d = roadsmod._seg_dist(xy[up], ln[:-1], ln[1:]).min(axis=1)
            if (d < reach + float(oh)).any():
                return False
        return True

    def _pin_struct_ends(self, plans, specs):
        """BNE_DECK_STRUCT=abut (road revamp RS S2b part 2a): each plan end that is a bridge abutment (Plan.abut) to
        its structure end's shared height (_struct_end), so the decks of one structure side by side (twin carriageways)
        start from one height at each common end: the deck solve pins its abutments to the graded ground there. Eased
        out along the road on a smoothstep whose steepest added grade is STRUCT_SEAM_GRADE, with a vertical curve of
        STRUCT_SEAM_K at least (STRUCT_SEAM_RUN_M). An end is left as it is where the plan is too short for its run
        (both ends' runs when both move) or where a raise would put its fill slope on the roads beside its approach
        (approach_add's cap, as _lift_approaches'). Plans changed in place; whether any was."""
        done = False
        for n, ((fid, p), sp) in enumerate(zip(plans, specs)):
            ab = getattr(p, "abut", None)
            if sp is None or ab is None or not (ab[0] or ab[1]):
                continue
            if CW_ON and _cw.family(getattr(sp, "cls", None) + ("_link" if _is_link(sp) else "")) is not None:
                continue            # (its deck is drawn at its carriageway's profile: _pin_cw_ends, roads.DECK_Z_HOOK)
            xy = np.asarray(p.xy, np.float64)[:, :2]
            if len(xy) < 2:
                continue
            z = np.array(p.z, np.float64)
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            moves = []
            for end, flag in ((0, ab[0]), (-1, ab[1])):
                if not flag:
                    continue
                got = self._struct_end(xy[end])
                if got is None:
                    continue
                target, others, own = got
                d = float(target) - float(z[end])
                if abs(d) < 1e-4:
                    continue
                if d < 0 and float(z[end]) > own + STRUCT_RAISED_M:
                    # (never lowered where something raised it over its own ground: a solved or measured deck end, a
                    # clearance lift too small for _end_lift to report (Codex review): one height there is not worth
                    # the headroom)
                    continue
                run = max(1.5 * abs(d) / STRUCT_SEAM_GRADE, math.sqrt(600.0 * STRUCT_SEAM_K * abs(d)),
                          STRUCT_SEAM_RUN_M[0])
                if run > STRUCT_SEAM_RUN_M[1]:
                    continue        # (more than the grade and curve allow within the longest run: left)
                moves.append((end, d, run, others))
            if not moves or sum(m[2] for m in moves) > float(s[-1]):
                continue
            out = z.copy()
            for end, d, run, others in moves:
                a = s if end == 0 else s[-1] - s
                t = np.clip(1.0 - a / run, 0.0, 1.0)
                add = d * (t * t * (3.0 - 2.0 * t))
                if d > 0 and not self._fill_clear(xy, add, p.half, others):
                    log.debug("grading: structure end of %s: a raise of %.2f m would fill onto the roads beside", fid, d)
                    continue
                out = out + add
            if np.abs(out - z).max() > 1e-6:
                np_ = _raised(p, out)
                plans[n] = (fid, np_)
                done = True
        return done

    def _landings_of(self, parts):
        """plan_roads' landings for parts [(lonlat, spec)] (FAST_GAP: _fast_landings round every point of the fast
        ones), or None."""
        cells = self._landing_cells(parts)
        return None if cells is None else (self._landings_in(cells) or None)

    def _landing_cells(self, parts):
        """The cells _landings_of(parts) reads the deck ends of (_gap_cells round the fast parts' points), or None."""
        if not FAST_GAP or not parts:
            return None
        want = [np.asarray(ll, np.float64) for ll, sp in parts if sp is not None and sp.cls in FAST_GAP_CLASSES
                and not _is_link(sp) and sp.kind in roadsmod.BUILT and len(ll)]
        if not want:
            return None
        allp = np.concatenate(want)
        return tuple(self._gap_cells(allp[:, 1], allp[:, 0], FAST_GAP_CHAIN_M + FAST_GAP_FAR_M))

    def _memo_get(self, name, key):
        """(True, entry) of self.<name>[key] (its marks said: _marks_seen), or (False, None)."""
        with self.lock:
            memo = self.__dict__.setdefault(name, {})
            if key in memo:
                self._marks_seen(name, key)
                return True, memo[key]
        return False, None

    def _memo_put(self, name, key, res, cap=4096):
        """res kept as self.<name>[key] when its making read nothing short (this thread's making scope: _marked), and
        returned; made short, returned unkept (its faults are this thread's already). An entry another thread kept
        first is the one returned, with its marks."""
        st = getattr(_MAKING, "stack", None)
        b = st[-1] if st else None
        if b is not None and (b.n or b.lidar):
            return res
        with self.lock:
            memo = self.__dict__.setdefault(name, {})
            if key not in memo:
                if len(memo) > cap:
                    memo.clear()
                memo[key] = res
                self._marks_at(name, key)
            self._marks_seen(name, key)
            return memo[key]

    @_marked("_raw_lines_memo", lambda self, k: str(k))
    def _raw_lines(self, k):
        """FAST_GAP: cell k's roads as mapped, in the frame, before any lane placement (the same copy whichever cell
        or plan asks): {"bridges": [(line (m, 2), class, link)], "ground": [(line, class, link, built, feature id)]}.
        Its pieces are made here from the published level ranges of the very layers they come from (the layer's own,
        or its features' home copies' as they are now), read only once every one of them is done and not short (never
        a row made here, never the pieces or specs another reader left in the layer's memory). Kept per cell when read
        complete; a layer another thread is making (busy) is waited for (roads.ranges_settled), and a read with any of
        them still busy after that, short (roads._cell_ranges' _ranges_short_until, marked before done) or on the lidar
        rule is said short every time and not kept."""
        got, res = self._memo_get("_raw_lines_memo", str(k))
        if got:
            return res
        f = self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
        out = {"bridges": [], "ground": []}
        short = False
        if f is not None and len(f):
            # every layer the features take their ranges from (their own, their home copies): each build claimed here
            # when unstarted (roads._cell_ranges claims it under the facts lock) and all of them published done and not
            # short before a row or a spec is read; a layer another thread is making (busy) makes the read short with
            # nothing read from it (a row read there would be made here into its memory, where the build's setdefault
            # keeps it). Done never goes back: from here on no read makes a row
            homes = [roadsmod.home_copy(f, i) if roadsmod.HOME_RANGES_ON else None for i in range(len(f))]
            layers = {id(f): f}
            for h in homes:
                if h is not None:
                    layers.setdefault(id(h[0]), h[0])
            # (a layer made short stays short until the map data decodes it again: a new layer, its ranges and every
            # input they are made of (the cell's grade separation hooks, its lidar answers, its raw and rule ranges)
            # made afresh. Its ranges are never made again in place: those inputs, kept on it, may be short too)
            # (BNE_ROADSYS=surface, roads.MAPPED_RANGES: the pieces are the map's own, mapped_ranges, read from
            # the layer alone: no layer's made ranges are read, so none is waited for. A layer another thread was making
            # its ranges for made this read short and empty: the fast roads' landings, the pins planned with them and
            # the plans of the cell differed by which thread had touched the layer first, and the bridge chains' end
            # heights on those plans by ~0.2 mm, railramp and Seal Beach, M5 round 6)
            mapped = roadsmod.MAPPED_RANGES()
            if not mapped:
                # (a layer another thread is making waited for. Read short, a cell planned while a road tile's thread was
                # making them had no landings, and so no freeway ramps (_freeway_ramps): the A1's deck at Pitesti 1.3 m
                # over its slip roads again, #1496, for the session)
                roadsmod.ranges_settled([lay for _i, lay in sorted(layers.items(), key=lambda kv: kv[0])])
            with roadsmod._FACTS_LOCK:
                short = not mapped and any(lay.__dict__.get("_ranges_state") != "done"
                                           or lay.__dict__.get("_ranges_short_until") is not None
                                           for lay in layers.values())
                snaps = {lid: lay.__dict__.get("_rows") for lid, lay in layers.items()}    # (tq456 C1: one each)
            if not mapped and any(lay.__dict__.get("_lidar_rule") or (snaps[lid] is not None and snaps[lid].rule)
                                  for lid, lay in layers.items()):
                import revisit          # (the rule for want of the lidar, as level_ranges says: nothing on it kept)
                revisit.fault(lidar=True)
                short = True
        if f is not None and len(f) and not short:
            # (a road's class from its road spec, its bridge and ground pieces from the published rows read here:
            # never from the layer's kept bridge_specs' being a deck, made from ranges that may have been short since
            # replaced, but for a road with no ground spec)
            rs = roadsmod.road_specs(f, None, self.widths)
            bs = roadsmod.bridge_specs(f)   # (only for a road with no ground spec, bridged its whole length by its tags:
            rows = []                       # its being a deck stands on them, not on ranges that may have been short)
            for i in range(len(f)):
                if rs[i] is None and bs[i] is None:
                    continue
                h = homes[i]
                src, j = (h[0], h[1]) if h is not None else (f, i)
                if roadsmod.MAPPED_RANGES():      # (BNE_ROADSYS=surface: the map's own ranges, roads.MAPPED_RANGES)
                    rngs = roadsmod.mapped_ranges(f, i)
                else:
                    snap = snaps.get(id(src))
                    row = snap.lvl.get(j) if snap is not None else None
                    if row is None:
                        short = True        # (not published: never made here)
                        continue
                    rngs = roadsmod.home_ranges(f, i, h[0], h[1], list(row)) if h is not None else list(row)
                for kind, sp, want in (("bridges", rs[i] if rs[i] is not None else bs[i], "bridge"),
                                       ("ground", rs[i], "ground")):
                    if sp is None:
                        continue
                    ps = roadsmod._parts_by_level_new(f, i, want, rngs=list(rngs))
                    pids = _piece_ids(f, i, ps, list(rngs)) if want == "ground" else [None] * len(ps)
                    for ring, pid in zip(ps, pids):         # (ground_parts' pieces: the same ranges)
                        ring = np.asarray(ring, np.float64)
                        if len(ring) >= 2:
                            rows.append((kind, sp, ring, pid))
            if rows:
                allr = np.concatenate([r for _k, _s, r, _f in rows])
                e, n, _ = self.frame.geodetic_to_enu(allr[:, 1], allr[:, 0], 0.0)
                xy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
                k0 = 0
                for kind, sp, ring, fid in rows:
                    line = xy[k0:k0 + len(ring)]
                    k0 += len(ring)
                    cls = getattr(sp, "cls", None)
                    if kind == "bridges":
                        out[kind].append((line, cls, _is_link(sp)))
                    else:
                        out[kind].append((line, cls, _is_link(sp), sp.kind in roadsmod.BUILT, fid))
        if short:
            # (ranges made short, or taken from a short shared entry: the layers keep them, and a read again says
            # nothing. Short here too, every time, and never kept: roads._cell_ranges' mark)
            import revisit
            revisit.fault()
            return out
        return self._memo_put("_raw_lines_memo", str(k), out, cap=256)

    def _gap_cells(self, la, lo, reach):
        """FAST_GAP: the cells round the points (lat, lon) and reach m past them, in their keys' order."""
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        pad = reach / 111320.0
        padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(la)))))
        return sorted(set(mapcells.cells_for_points(la, lo, pad, padlon)), key=str)

    def _fast_landings(self, la, lo):
        """FAST_GAP: [(approach line (k, 2), class, its parts' lines, the other ground roads' lines round it, its
        parts' feature ids, the deck's direction out into the road (2,))] of the
        free ends of the motorways' and trunks' decks (FAST_GAP_CLASSES, not links') within FAST_GAP_CHAIN_M +
        FAST_GAP_FAR_M of the points (lat, lon), on the map's own lines (_raw_lines), in the frame, each once (by its end
        rounded to 0.1 m: the least of its copies), those with an approach (_landing_chain). A deck end another deck
        goes on from (FAST_GAP_JOIN_M) is a joint, no landing. A function of the map round the points: of the cells
        round them (_landings_in)."""
        return self._landings_in(tuple(self._gap_cells(la, lo, FAST_GAP_CHAIN_M + FAST_GAP_FAR_M)))

    @_marked("_landings_in_memo", lambda self, cells: tuple(str(k) for k in cells))
    def _landings_in(self, cells):
        """_fast_landings of the cells' deck ends; kept per cell set when read complete (_memo_put: each pin's part
        asks its own, _landings_each)."""
        mkey = tuple(str(k) for k in cells)
        got, res = self._memo_get("_landings_in_memo", mkey)
        if got:
            return res
        # (landings.rs landing_ends: both ends of every deck line of the cells, in their order, the joint test and each
        # end once at its 0.1 m key. BNE_ROADSYS=surface (roads.MAPPED_RANGES): the end at its key and its direction
        # to 1e-4, the same whichever copy: every map cell has its own copy of a deck, ~1e-5 m from the others', and
        # the least of those read was taken, so two neighbouring cells' plans, each reading round its own points, took
        # other copies of one end and met apart at their seam, M5 round 7. Reading the end's own cell for its copy cost
        # 4x the CPU at Express, every cell past a place's edge read for its ends)
        lines, cls = [], []
        for k in cells:
            for b, c, link in self._raw_lines(k)["bridges"]:
                lines.append(np.asarray(b, np.float64)[:, :2])
                cls.append(None if link else c)
        rows = []
        if lines:
            import fast
            fast.require(638, "landing_ends")
            rows = fast._ef.landing_ends(np.concatenate(lines), [0] + np.cumsum([len(x) for x in lines]).tolist(),
                                         cls, list(FAST_GAP_CLASSES), FAST_GAP_JOIN_M, roadsmod.TURN_LOOK_M,
                                         bool(roadsmod.MAPPED_RANGES()))
        out = []
        for r in rows:
            got = self._landing_chain(r[0], r[1], r[2], r[3], r[4])
            if got is not None:
                out.append((got[0], r[4], got[1], got[2], got[3], np.array([r[2], r[3]], np.float64)))
        return self._memo_put("_landings_in_memo", mkey, out, cap=1024)

    @_marked("_landing_memo", lambda self, ex, ey, vx, vy, cls: (ex, ey, vx, vy, cls))
    def _landing_chain(self, ex, ey, vx, vy, cls):
        """FAST_GAP: (approach line (k, 2), its parts' lines, the other ground roads' lines round its first
        FAST_GAP_FAR_M + FAST_GAP_ID_M, its parts' feature ids) of a deck end (ex, ey; direction (vx, vy) into the road; the deck's class cls),
        on the map's own lines (_raw_lines): from the end, the ground part of class cls (not a link) starting at it
        (within FAST_GAP_START_M, heading on within FAST_GAP_COS), then at each of its far ends the part of that class
        going on most straight (one joined there, CHAIN_JOIN_M, before one starting within FAST_GAP_LINK_M; the least
        key of equals), FAST_GAP_CHAIN_M long at most; None without one. Kept per exact end, direction and class when
        read complete (_memo_put); a short read is said to every caller (_marked)."""
        key = (ex, ey, vx, vy, cls)
        got, res = self._memo_get("_landing_memo", key)
        if got:
            return res
        la, lo, _ = self.frame.enu_to_geodetic(np.array([ex]), np.array([ey]), 0.0)
        lines, cand, fids = [], [], []
        for k in self._gap_cells(la, lo, FAST_GAP_CHAIN_M + 20.0):
            for g, gc, lk, built, gfid in self._raw_lines(k)["ground"]:
                lines.append(np.asarray(g, np.float64)[:, :2])
                cand.append(bool(gc == cls and not lk and built))
                fids.append(gfid)
        res = None
        if lines:
            # (landings.rs landing_chain: the lines each once, the chain walked, the approach and the roads round it)
            import fast
            fast.require(638, "landing_chain")
            got = fast._ef.landing_chain(
                (ex, ey), (vx, vy), np.concatenate(lines), [0] + np.cumsum([len(x) for x in lines]).tolist(), cand,
                np.arange(0.0, FAST_GAP_FAR_M + 1e-6, PROFILE_STEP),
                (FAST_GAP_START_M, FAST_GAP_LINK_M, CHAIN_JOIN_M, FAST_GAP_COS, FAST_GAP_CHAIN_M, FAST_GAP_ID_M,
                 roadsmod.TURN_LOOK_M))
            if got is not None:
                ap, used, other = got
                res = (ap, [lines[i] for i in used], [lines[i] for i in other], frozenset(fids[i] for i in used))
        return self._memo_put("_landing_memo", key, res)

    def _freeway_ramps(self, key, near):
        """FREEWAY_LONG_LIFT: [(approach line (k, 2) from the deck's end, its arc lengths, m to add along it, its chain's
        features)] of the motorways' and trunks' landings (_fast_landings: their decks' free ends, each followed back
        along its own road by _landing_chain, FAST_GAP_CHAIN_M at most) round cell key that are raised (_freeway_ramp).
        near(line, features) -> bool: whether the caller has a road on that landing; the others are not worked out (a
        cell's landings reach FAST_GAP_CHAIN_M past it, and each one's lift reads the map round its deck, though most
        cells have no motorway of their own on any)."""
        lon0, lat0, lon1, lat1 = (float(v) for v in key.bounds())
        out = []
        for ap, cls, _parts, _other, fids, _out in self._fast_landings(np.array([lat0, lat0, lat1, lat1]),
                                                                       np.array([lon0, lon1, lon0, lon1])):
            ap = np.asarray(ap, np.float64)
            chain = frozenset(_piece_feature(f) for f in fids or ())
            got = self._freeway_ramp(ap, cls) if near(ap, chain) else None
            if got is not None:
                out.append((ap, *got, chain))
        return out

    @_marked("_freeway_ramp_memo", lambda self, ap, cls: ap.tobytes())
    def _freeway_ramp(self, ap, cls):
        """FREEWAY_LONG_LIFT: (arc lengths, m to add along it) of the landing with approach line ap (its deck's end first)
        where its deck chain is a viaduct (_deck_chain over FREEWAY_LONG_DECK_M: no road under it dips) crossing a
        road near the end (_crossed_near_end, FREEWAY_CROSS_NEAR_M), or an overpass that forks (_none_dips: no road
        under it dips either), and its abutment one the clearance asks to raise
        (_end_lift: not over water, nor a measured or solved deck, which keep their own rules): one cosine ramp from the
        lift at the deck's end along the whole approach, whichever plans its pieces are (the A1's at Pitesti: a 42 m and
        a 7 m piece between the junction and each abutment), the same in every cell; else None. No caps: the freeway's
        fill is its own, its links and the roads round them rise to it (ramp_envelope). A function of the map round the
        deck, kept per approach line when read complete (_memo_put)."""
        mkey = ap.tobytes()
        got, res = self._memo_get("_freeway_ramp_memo", mkey)
        if got:
            return res
        return self._memo_put("_freeway_ramp_memo", mkey, self._freeway_ramp_calc(ap, cls), cap=1024)

    def _freeway_ramp_calc(self, ap, cls):
        end = ap[0]
        span, parts = self._deck_chain(end, FREEWAY_LONG_DECK_M)
        if not (span <= UNDER_MAX_BRIDGE_M and self._none_dips(parts)) and \
                (span <= FREEWAY_LONG_DECK_M or not self._crossed_near_end(end, FREEWAY_CROSS_NEAR_M)):
            return None
        got = self._end_lift(end)
        if got is None or got[3] or (len(got) > 4 and got[4] is not None) or (len(got) > 5 and got[5]):
            return None
        half = max([float(h) for _l, h in got[2]] or [FREEWAY_RAMP_HALF_M])
        add = approach_add(ap, False, float(got[0]), half, (), SLOPE_RUN)
        if add is None:
            return None
        arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ap, axis=0).T))]
        la_, lo_, _ = self.frame.enu_to_geodetic(np.array([end[0]]), np.array([end[1]]), 0.0)
        log.debug("grading: freeway ramp %s at (%.6f, %.6f): lift %.1f m over %.0f m of its approach, deck chain "
                  "%.0f m+", cls, float(la_[0]), float(lo_[0]), float(got[0]), float(arc[-1]), span)
        return arc, np.asarray(add, np.float64)

    def _apply_freeway_ramps(self, key, plans, specs):
        """Raise, in place, the motorways' and trunks' own plans (not their links') lying on a long deck's landing
        (_freeway_ramps) by its ramp there: each vertex within FREEWAY_RAMP_ON_M of the approach line, by the ramp at
        its place along it, the most of any ramp it lies on; only the plans of the landing's own roads (its chain's
        features, in every map cell's clipped or split copy of them): another carriageway or a freeway crossing over or
        under the approach within FREEWAY_RAMP_ON_M is not lifted (review of PR #1502). Never lowers. The indices of
        the plans raised."""
        raised, own = set(), {}         # (own: the boxes of the plans a ramp may raise, by feature)
        for i, (fid, p) in enumerate(plans):
            if specs[i] is not None and _never_raised(specs[i]) and len(p.xy) >= 2:
                xy = np.asarray(p.xy, np.float64)[:, :2]
                own.setdefault(_piece_feature(fid), []).append((xy.min(0), xy.max(0)))
        if not own:
            return raised

        def near(ap, chain):
            lo, hi = ap.min(0) - FREEWAY_RAMP_ON_M, ap.max(0) + FREEWAY_RAMP_ON_M
            return any(not ((a > hi).any() or (b < lo).any()) for f in chain for a, b in own.get(f, ()))

        ramps = self._freeway_ramps(key, near)
        if not ramps:
            return raised
        for i, (fid, p) in enumerate(plans):
            sp = specs[i]
            if sp is None or not _never_raised(sp) or len(p.xy) < 2:
                continue
            xy = np.asarray(p.xy, np.float64)[:, :2]
            add = np.zeros(len(xy))
            feature = _piece_feature(fid)
            for ap, arc, ramp, chain in ramps:
                if feature not in chain:
                    continue
                if (xy.min(0) > ap.max(0) + FREEWAY_RAMP_ON_M).any() or \
                        (xy.max(0) < ap.min(0) - FREEWAY_RAMP_ON_M).any():
                    continue
                s_, off = _project_on(xy, ap, arc)
                on = off <= FREEWAY_RAMP_ON_M
                if on.any():
                    add = np.maximum(add, np.where(on, dnp.interp(s_, arc, ramp), 0.0))
            if float(add.max()) < 0.05:
                continue
            np_ = _raised(p, np.asarray(p.z, np.float64) + add)
            plans[i] = (fid, np_)
            raised.add(i)
        return raised

    def _crossed_near_end(self, xy, near_m):
        """Does a ground road cross under the deck part ending at xy (within APPROACH_TOUCH_M, its home cell's nearest)
        past APPROACH_FLAT_M and within near_m of that end, along the part? (Nearer: the abutment's own street, the
        map's deck end a few metres off it: Boylston Street 10 m inside the end of Charlesgate's deck in Boston.) The
        roads from the cells round the part. A pure function of the map round the deck."""
        la, lo, _ = self.frame.enu_to_geodetic(np.array([float(xy[0])]), np.array([float(xy[1])]), 0.0)
        home = mapcells.cell_of(float(la[0]), float(lo[0]))
        hc = self._cell_enu(home, ground=False)
        if not len(hc["ends"]):
            return False
        d = dnp.hypot(hc["ends"][:, 0] - float(xy[0]), hc["ends"][:, 1] - float(xy[1]))
        k = int(np.argmin(d))
        if float(d[k]) > APPROACH_TOUCH_M:
            return False
        bridge = np.asarray(hc["bridges"][hc["end_of"][k]], np.float64)[:, :2]
        if len(bridge) < 2:
            return False
        L = float(dnp.hypot(*np.diff(bridge, axis=0).T).sum())
        at0 = dnp.hypot(*(bridge[0] - xy)) <= dnp.hypot(*(bridge[-1] - xy))
        lam, lom, _ = self.frame.enu_to_geodetic(bridge[:, 0], bridge[:, 1], 0.0)
        pad = 50.0 / 111320.0
        padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(lam)))))
        keys = sorted(set(mapcells.cells_for_points(lam, lom, pad, padlon)) | {home}, key=str)
        blo, bhi = bridge.min(0), bridge.max(0)
        near, cls, seen = [], [], set()
        for kk in keys:
            for line, _h, c in self._cell_enu(kk)["ground"]:
                g = np.asarray(line, np.float64)[:, :2]
                kg = (round(float(g[0, 0]), 1), round(float(g[0, 1]), 1), round(float(g[-1, 0]), 1), len(g))
                if len(g) < 2 or kg in seen or (g.max(0) < blo).any() or (g.min(0) > bhi).any():
                    continue
                seen.add(kg)
                near.append(g)
                cls.append(c)
        for cr, c in zip(roadsmod._crossings_by([bridge], near), cls):
            for _pi, arc, _pt in cr:
                off = float(arc) if at0 else L - float(arc)
                if APPROACH_FLAT_M < off <= near_m:
                    log.debug("grading: freeway deck end at %s: a %s crosses under it %.0f m in", np.round(xy, 1), c,
                              off)
                    return True
        return False

    def _deck_chain(self, xy, cap):
        """(m of deck, its parts) from the bridge end at xy (within APPROACH_TOUCH_M, its home cell's nearest): its part and the
        parts joined to it (bridge_chain), read from the cells within cap m of the part; once over cap, that much and no
        more is said (a chain going on past those cells is longer still). 0 for no deck end there. A pure function of
        the map round the deck (FREEWAY_LONG_LIFT, GitHub #1496)."""
        la, lo, _ = self.frame.enu_to_geodetic(np.array([float(xy[0])]), np.array([float(xy[1])]), 0.0)
        home = mapcells.cell_of(float(la[0]), float(lo[0]))
        hc = self._cell_enu(home, ground=False)
        if not len(hc["ends"]):
            return 0.0, []
        d = dnp.hypot(hc["ends"][:, 0] - float(xy[0]), hc["ends"][:, 1] - float(xy[1]))
        k = int(np.argmin(d))
        if float(d[k]) > APPROACH_TOUCH_M:
            return 0.0, []
        bridge = np.asarray(hc["bridges"][hc["end_of"][k]], np.float64)[:, :2]
        total = float(dnp.hypot(*np.diff(bridge, axis=0).T).sum())
        parts = [bridge]
        if total > cap:
            return total, parts
        lam, lom, _ = self.frame.enu_to_geodetic(bridge[:, 0], bridge[:, 1], 0.0)
        pad = (cap + 10.0) / 111320.0
        padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(lam)))))
        keys = sorted(set(mapcells.cells_for_points(lam, lom, pad, padlon)) | {home}, key=str)
        bridges = [b for b, _never in self._bridges_of(keys)]
        for b in bridge_chain(bridge, bridges):
            ends = bridge[[0, -1]]
            if float(min(np.abs(b[[0, -1]] - ends).max(), np.abs(b[[-1, 0]] - ends).max())) < 0.75:
                continue        # (the deck itself, as another cell's copy has it)
            total += float(dnp.hypot(*np.diff(b, axis=0).T).sum())
            parts.append(b)
            if total > cap:
                break
        return total, parts

    def _bridges_of(self, keys):
        """[(line, never raised: a motorway's or trunk's own)] of the map's bridges in cells keys, each once."""
        bridges, never, seen = [], [], set()
        for kk in keys:
            c = self._cell_enu(kk, ground=False)
            for b, cls in zip(c["bridges"], c.get("bridge_cls") or [None] * len(c["bridges"])):
                b = np.asarray(b, np.float64)[:, :2]
                kb = (round(float(b[0, 0]), 1), round(float(b[0, 1]), 1), round(float(b[-1, 0]), 1),
                      round(float(b[-1, 1]), 1), len(b))
                if len(b) >= 2 and kb not in seen:
                    seen.add(kb)
                    bridges.append(b)
                    never.append(cls in APPROACH_SKIP)
        if len(bridges) > 1:
            # (a piece lying along a longer one dropped, as _lower_underpasses does: a deck clipped at one cell's box
            # beside the whole deck from the next is no part of a chain)
            import fast
            fast.require(175, "lines_covered")
            bl = [np.ascontiguousarray(b) for b in bridges]
            cov = fast._ef.lines_covered(np.concatenate(bl), np.r_[0, np.cumsum([len(b) for b in bl])].astype(
                np.int64), np.zeros(len(bl), np.int64), UNDER_COVER_M)
            bridges, never = [b for b, c in zip(bridges, cov) if not c], [v for v, c in zip(never, cov) if not c]
        return list(zip(bridges, never))

    def _none_dips(self, parts):
        """Whether no road under the overpass of these bridge parts dips for it (_lower_underpasses): it forks between
        its abutments, so it is no single span, and no other motorway or trunk bridge within FORK_BESIDE_M of it is one
        (the other carriageway without the slip road: the road under is dug out for that one, and for both)."""
        if not _forks(parts):
            return False
        la, lo, _ = self.frame.enu_to_geodetic(*np.concatenate(parts).T[:2], 0.0)
        pad = (UNDER_MAX_BRIDGE_M + FORK_BESIDE_M) / 111320.0
        padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(la)))))
        near = self._bridges_of(sorted(set(mapcells.cells_for_points(la, lo, pad, padlon)), key=str))
        return not near or not _bridge_ends().bridge_span_beside(
            _f64_lines(parts), _f64_lines([b for b, _v in near]), [bool(v) for _b, v in near], 0.75, UNDER_STUB_M,
            UNDER_MAX_BRIDGE_M, FORK_BESIDE_M)

    def _end_never_raised(self, xy):
        """Is the bridge end at xy (within APPROACH_TOUCH_M, its home cell's nearest) a motorway's or trunk's own deck
        (APPROACH_SKIP, not a link's), whose approaches are never raised? False when its cell has none there."""
        la, lo, _ = self.frame.enu_to_geodetic(np.array([float(xy[0])]), np.array([float(xy[1])]), 0.0)
        hc = self._cell_enu(mapcells.cell_of(float(la[0]), float(lo[0])), ground=False)
        if not len(hc["ends"]):
            return False
        d = dnp.hypot(hc["ends"][:, 0] - float(xy[0]), hc["ends"][:, 1] - float(xy[1]))
        k = int(np.argmin(d))
        if float(d[k]) > APPROACH_TOUCH_M:
            return False
        cls = (hc.get("bridge_cls") or [None] * len(hc["bridges"]))[hc["end_of"][k]]
        return cls in APPROACH_SKIP

    @_marked("_end_raw_cache", lambda self, xy: (float(xy[0]), float(xy[1])))
    def _end_lift_raw(self, xy):
        """_end_lift_raw_calc, kept per point: _end_lift_calc asks it for an abutment and for each abutment near it (its
        twins), and every one of those is asked again as an abutment of its own (448 calls for 203 points in a Las
        Vegas 3 x 3 road tile build, 36 % of their time, 2026-11-13; PR #1238). An error is not kept: its cells may be
        read by the next call. Keyed on the exact point (two ends within a centimetre do not share an answer whichever
        was made first), its marks kept with it (_marked: it reads the deck-corrected elevation, which can be short
        without raising), at most 4096 kept."""
        k = (float(xy[0]), float(xy[1]))
        with self.lock:
            memo = self.__dict__.setdefault("_end_raw_cache", {})
            if k in memo:
                self._marks_seen("_end_raw_cache", k)
                return memo[k]
        res = self._end_lift_raw_calc(xy)
        with self.lock:
            if len(memo) > 4096:
                memo.clear()
            if k not in memo:
                memo[k] = res
                self._marks_at("_end_raw_cache", k)
            self._marks_seen("_end_raw_cache", k)
            return memo[k]

    def _end_lift_raw_calc(self, xy):
        la, lo, _ = self.frame.enu_to_geodetic(np.array([xy[0]]), np.array([xy[1]]), 0.0)
        home = mapcells.cell_of(float(la[0]), float(lo[0]))
        hc = self._cell_enu(home, ground=False)
        if not len(hc["ends"]):
            return None
        d = dnp.hypot(hc["ends"][:, 0] - xy[0], hc["ends"][:, 1] - xy[1])
        hit = np.flatnonzero(d <= APPROACH_TOUCH_M)
        if not len(hit):
            return None
        if NEAREST_END:
            hit = hit[np.argsort(d[hit], kind="stable")]
        bridge = hc["bridges"][hc["end_of"][int(hit[0])]]
        sol = self._xsolve(bridge) if XS_ON else None
        # the bridge's own cells (a few, it is short): the roads crossing under it and the parts it joins
        lam, lom, _ = self.frame.enu_to_geodetic(bridge[:, 0], bridge[:, 1], 0.0)
        pad = 50.0 / 111320.0
        padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(lam)))))
        keys = sorted(set(mapcells.cells_for_points(lam, lom, pad, padlon)) | {home}, key=str)
        cs = [self._cell_enu(k) for k in keys]
        bridges = [b for c in cs for b in c["bridges"]]
        lo_b, hi_b = bridge.min(0) - APPROACH_MAX_RUN - 50.0, bridge.max(0) + APPROACH_MAX_RUN + 50.0
        ground, others, approaches = [], [], []
        chain = bridge_chain(bridge, bridges)
        spans = [bridge] + chain        # (a road under any part of the chain is spanned, not beside the ramp: #138)
        if sol is not None:
            # (and under the decks beside it: a dual carriageway's other deck over the same road. The street passing
            # under Wezep's other A28 deck, 10 m off, capped this one's ramp at its abutment: the deck's end 1 m under
            # its ramp, a dip where it met the ground, the user 2026-11-01)
            # (measured only where a deck's box comes that near: every deck of a rail city's cells was, at every end)
            spans = spans + [b for c in cs for b in _reaching(c, xy, TWIN_M) if b is not bridge and len(b) >= 2
                             and float(np.min(dnp.hypot(*(b[:, :2] - xy).T))) <= TWIN_M]
        blo = np.min([b.min(0) for b in spans], axis=0)
        bhi = np.max([b.max(0) for b in spans], axis=0)
        lines, halves, lo_l, hi_l, first, last = self._ground_table(keys, cs)
        near = np.flatnonzero(~((hi_l[:, 0] < lo_b[0]) | (hi_l[:, 1] < lo_b[1])         # (the rest nowhere near the bridge)
                                | (lo_l[:, 0] > hi_b[0]) | (lo_l[:, 1] > hi_b[1])))
        tch = np.minimum(dnp.hypot(first[near, 0] - xy[0], first[near, 1] - xy[1]),
                         dnp.hypot(last[near, 0] - xy[0], last[near, 1] - xy[1])) <= APPROACH_TOUCH_M
        box = ~((hi_l[near] < blo).any(1) | (lo_l[near] > bhi).any(1))
        inbox = np.flatnonzero(box)     # (which of them cross under the chain: one kernel call for all)
        crossing = np.zeros(len(near), bool)
        for n, cr in zip(inbox, roadsmod._crossings_by(spans, [lines[near[n]] for n in inbox])):
            crossing[n] = bool(cr)
        gcls_of = {id(gl_): cl_ for c in cs for gl_, _h, cl_ in c["ground"]} if roadsmod.LEVEL_SPACING else None
        ground_cls = [] if gcls_of is not None else None
        for n, i in enumerate(near):
            line, half = lines[i], halves[i]
            ground.append(line)
            if ground_cls is not None:
                ground_cls.append(gcls_of.get(id(line)))
            touches = bool(tch[n])
            under = bool(crossing[n])
            if touches:
                approaches.append((line, half))
            # the roads beside the ramp, which its fill slope must not reach (not the ones the bridge spans: its
            # abutment stands between)
            if not touches and not under:
                others.append((line, half))

        above = self._decks_above(cs, float((hc.get("bridge_levels") or [1.0] * len(hc["bridges"]))[
            hc["end_of"][int(hit[0])]]), xy, bridge, [ln for ln, _h in approaches])
        if FAST_DECK_GROUND:
            # (and a motorway's or trunk's own deck beside it, of its chain or not, unless this is one: nothing lifts
            # the ground under a fast deck. A link leaving the A7's deck at the B 286 (Schweinfurt) had its abutment
            # raised 4.3 m beside the motorway's deck it forks from, and the motorway's last 6 m stood on that fill)
            bi0 = hc["end_of"][int(hit[0])]
            if (hc.get("bridge_cls") or [None] * len(hc["bridges"]))[bi0] not in APPROACH_SKIP:
                seen_b = set()
                for c in cs:
                    for b, bc, bh in zip(c["bridges"], c.get("bridge_cls") or [None] * len(c["bridges"]),
                                         c.get("bridge_half") or [4.0] * len(c["bridges"])):
                        kb = (round(float(b[0, 0]), 1), round(float(b[0, 1]), 1), len(b))
                        if bc not in APPROACH_SKIP or len(b) < 2 or b is bridge or kb in seen_b or id(b) in above:
                            continue
                        if (b[:, :2].max(0) < lo_b).any() or (b[:, :2].min(0) > hi_b).any():
                            continue
                        seen_b.add(kb)
                        others.append((np.asarray(b, np.float64)[:, :2], float(bh)))

        # (the tracks near it: crossed under like a road, never an approach or a road beside the ramp)
        rails = [c["rail_ground"][n_] for c in cs for n_ in
                 np.flatnonzero(_boxes_meet(c["rail_ground_box"], lo_b, hi_b)).tolist()]
        # (the height limits of the roads under it: a road deck honours a maxheight sign, roads.road_sign_at)
        limits = [x for c in cs for x in c.get("height_limits", ())] if roadsmod.ROAD_SIGNED_ON else []

        def z_at(p):
            la_, lo_, _ = self.frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
            return np.asarray(self.elev(la_, lo_), np.float64)
        others_all = others
        under_cls = set()           # (the classes of the roads the chain spans: JUNCTION_UNDER_CLASSES)
        cls_of = {}
        if JUNCTION_RAISE_ON and approaches and others:
            cls_of = {id(line): (cls + "_link" if lk else cls) for c in cs
                      for (line, _h, cls), lk in zip(c["ground"], c.get("ground_link") or [False] * len(c["ground"]))}
            under_cls = {cls_of.get(id(lines[near[n]]), "") for n in np.flatnonzero(crossing)}   # (a link: "<cls>_link")
        # (only over a freeway: the junction raise is for a short overpass mapped up to its junctions; over city streets
        # Baltimore's inferred lifts, which the junction's roads had capped, stood measured decks 2-6 m high)
        jr_here = bool(under_cls & JUNCTION_UNDER_CLASSES)
        if jr_here:
            # (nor a bridge a source measured: its height is known, the clearance rules' guess at an end its measurement
            # does not reach was 10 m too high for a JFX ramp's deck at Penn Station in Baltimore; a "measurement" lying
            # on the ground, from before the bridge, is none: GitHub #1045)
            over = self._measured_over(bridge, z_at, cs)
            if over is not None and over < OBS_NO_DECK_M:
                # (measured on the ground: from before the bridge only where its own line crosses a freeway, as no real
                # deck lies on one; a JFX ramp's short deck at Penn Station, measured 0.06 m over the bare earth on its
                # fill, spans none itself, its chain does, and is a real measurement)
                jr_here = self._crosses_freeway(bridge, cs)
            else:
                jr_here = over is None
        if jr_here and JR_OWN_CLASS:
            # (nor a freeway's own deck: it is never raised (_never_raised), so neither is a junction at its approach's
            # end. Its abutment's lift is asked (the roads under it dip instead), and the links at the gore 30-60 m
            # past it were raised as that junction's roads, 5-7 m over the motorway they leave: the A-7 at La Ballabona,
            # Spain, GitHub #1077)
            bi = hc["end_of"][int(hit[0])]
            jr_here = (hc.get("bridge_cls") or [None] * len(hc["bridges"]))[bi] not in APPROACH_SKIP
        if jr_here and JR_TRUSTED:
            # (and only for a lift the road under it asks from its own ground beside the deck (crossings.trusted_under),
            # not from an elevation model that holds the deck itself, or its lidar fill, over the road: Spain's has
            # the A-334's roundabout decks 7 m over the motorway in a cut, which asked 8.5 m where 1.5 m clears it, and
            # the roundabout, its links and the roads round them rose 8 m for 400 m, GitHub #1077. The lift itself is
            # left as the rules give it: the decks' caps keep it down as before)
            bi = hc["end_of"][int(hit[0])]
            half_b = float((hc.get("bridge_half") or [JR_TRUSTED_HALF_M] * len(hc["bridges"]))[bi])
            lt = [lf for end, lf in bridge_lifts(bridge, bridges, ground, z_at, chain, rails,
                                                 under_z=self._under_trusted(ground, half_b, z_at),
                                                 limits=limits, classes=ground_cls)
                  if dnp.hypot(*(end - xy)) <= APPROACH_TOUCH_M]
            jr_here = bool(lt) and float(lt[0]) >= JUNCTION_MIN_LIFT
            if not jr_here:
                log.debug("grading: no junction raise at %s: the road under asks %s m from its own ground", xy,
                          round(float(lt[0]), 1) if lt else 0)
        if jr_here:
            with self.lock:
                self.__dict__.setdefault("_jr_ok", set()).add(_point_key(xy))
        if JUNCTION_RAISE_ON and JR_CAPS and jr_here and approaches and others:
            # the roads meeting an approach at its junction (its far end from the abutment, within their half width and
            # APPROACH_TOUCH_M) rise with it rather than cap its ramp: a short bridge mapped right up to a signalled
            # junction (Overpass Road over I-75, Wesley Chapel, GitHub #1043; a diverging diamond's crossovers, #1045) had
            # the junction's own roads inside its fill slope, its ramp capped to nothing, the deck 1-2 m over the
            # interstate. They are raised from the junction on (_junction_lift) and snapped to it after (snap_junctions)
            far = np.array([ln[-1] if dnp.hypot(*(ln[0] - xy)) <= dnp.hypot(*(ln[-1] - xy)) else ln[0]
                            for ln, _h in approaches], np.float64).reshape(-1, 2)
            kept = []
            for line, half in others:
                if cls_of.get(id(line)) in APPROACH_SKIP:
                    kept.append((line, half))       # (a freeway never rises: it caps the ramp whatever its ends)
                    continue
                if len(line) >= 2 and (float(roadsmod._seg_dist(far, line[:-1, :2], line[1:, :2]).min()) <= half +
                                       APPROACH_TOUCH_M or float(dnp.hypot(*(far[:, None, :] - line[None, [0, -1], :2])
                                                                          .transpose(2, 0, 1)).min()) <= JUNCTION_ZONE_M):
                    continue        # (through the junction, or one of its arms: a turn lane, the cross street's other half)
                kept.append((line, half))
            # (and clear of the other decks round it, a twin's aside: a ramp let rise over its junction's arms lifted the
            # ground at the end of the JFX's deck beside it 4.7 m, Charles Street at Penn Station in Baltimore)
            chain_ids = {id(b) for b in spans}
            bcls_of = {id(b): bc for c in cs for b, bc in zip(c["bridges"], c.get("bridge_cls") or [None] * len(c["bridges"]))}
            for b in bridges:
                if id(b) in chain_ids or len(b) < 2 or id(b) in above:
                    continue
                freeway = bcls_of.get(id(b)) in APPROACH_SKIP        # (a freeway's own deck, not its link's: never rises)
                if not freeway and min(dnp.hypot(*(b[0, :2] - xy)), dnp.hypot(*(b[-1, :2] - xy))) <= TWIN_M:
                    continue        # (a twin carriageway's deck: rises with it, _end_lift_calc)
                if (b[:, :2].max(0) < lo_b - APPROACH_MAX_RUN).any() or (b[:, :2].min(0) > hi_b + APPROACH_MAX_RUN).any():
                    continue
                kept.append((np.asarray(b, np.float64)[:, :2], 4.0))
            others = kept

        best = None
        # (the road under's ground read beside the deck, as its own plan reads it: not on the coarse models, UNDER_DECK_ON)
        bhalf = None
        if LIFT_UNDER_BESIDE and UNDER_DECK_ON and not self._coarse(home):
            bi = hc["end_of"][int(hit[0])]
            hs = hc.get("bridge_half") or ()
            bhalf = float(hs[bi]) if bi < len(hs) and hs[bi] > 0 else 4.0
        for end, lift in bridge_lifts(bridge, bridges, ground, z_at, chain, rails, half=bhalf,
                                      limits=limits, classes=ground_cls):
            if dnp.hypot(*(end - xy)) <= APPROACH_TOUCH_M:
                best = lift
                break
        seen = self._observed_lift(bridge, xy, z_at)
        if seen is not None and seen[0] < APPROACH_MIN_LIFT and best is not None and best >= OBS_STALE_LIFT_M \
                and (self._measured_over(bridge, z_at, cs) or 0.0) < OBS_NO_DECK_M and self._crosses_freeway(bridge, cs):
            # (a "deck" measured nowhere OBS_NO_DECK_M over the ground under it, its own line over a freeway, where the
            # clearance over the road under it needs this lift: a measurement from before the bridge was built: a
            # diverging diamond's new deck over I-75 in Ohio sat 0.7 m over the interstate, GitHub #1045. A real deck
            # over a road in a cutting stands high over the cut, a short deck on its fill over no freeway is low: both
            # trusted as before)
            log.debug("grading: measured deck end at %s on the ground, %.1f m needed: from before the bridge", xy, best)
            seen = None
        if seen is not None:            # (a measured deck: its own end, not what the clearance rules would need)
            seen, target = seen
            return None if seen < APPROACH_MIN_LIFT else (min(seen, APPROACH_MAX_LIFT), others_all, approaches, False,
                                                          target)
        if sol is not None:             # (crossings.ON: the bridge and the roads under it solved together)
            i = int(np.argmin(dnp.hypot(*(sol["ends"] - xy).T)))
            lift = float(sol["raise"][i])
            # (lift: over the abutment's own ground; the last: the height its roads reach there, the trusted end + the
            # lift, which _lift_approaches raises a plan to from its own height, as for a measured deck)
            return None if lift < APPROACH_MIN_LIFT else (min(lift, APPROACH_MAX_LIFT), others_all, approaches, False,
                                                          None, True, float(sol["top"][i]))
        wl = self._water_lift(bridge, chain, xy, z_at) if bridge_chain_ends_free(bridge, bridges, xy) else 0.0
        if wl >= APPROACH_MIN_LIFT and (best is None or wl > best):
            return min(wl, WATER_MAX_LIFT), others_all, approaches, True
        # (the junction rises with an approach only for a big lift the clearance rules ask for: a measured deck or a
        # solved crossing keeps every cap, and a small lift too; in Baltimore's and Los Angeles' interchanges raising
        # every junction near a deck stood measured decks 3-6 m high and lifted roads under other decks)
        if best is None:
            return None
        return best, (others if best >= JUNCTION_MIN_LIFT else others_all), approaches, False

    @staticmethod
    def _decks_above(cs, level, xy, bridge, approaches):
        """The ids of the cells' bridges mapped a level or more over `level` that cross over the bridge, its approaches
        or the APPROACH_MAX_RUN straight on past its abutment at xy (a ramp goes on over the roads joined to its
        approach) with no end of theirs within OVERHEAD_END_M of xy: overhead, so no cap for the ramp under them.
        Manila's Skyway passes two storeys over the ramp of the street bridge under it: taken for a motorway's deck
        beside the ramp it left the street's bridge 1 m over the expressway's lanes (GitHub #1371)."""
        high = [b for c in cs for b, lv in zip(c["bridges"], c.get("bridge_levels") or [1.0] * len(c["bridges"]))
                if float(lv) >= level + 1.0 and len(b) >= 2
                and min(dnp.hypot(*(b[0, :2] - xy)), dnp.hypot(*(b[-1, :2] - xy))) > OVERHEAD_END_M]
        if not high:
            return set()
        end = 0 if dnp.hypot(*(bridge[0, :2] - xy)) <= dnp.hypot(*(bridge[-1, :2] - xy)) else -1
        d = bridge[end, :2] - bridge[1 if end == 0 else -2, :2]
        past = np.array([xy, xy + d * (APPROACH_MAX_RUN / max(float(dnp.hypot(*d)), 1e-9))])
        got = roadsmod._crossings_by([bridge, past] + list(approaches), high)
        return {id(b) for b, cr in zip(high, got) if cr}

    def _water_lift(self, bridge, chain, xy, z_at):
        """m the abutment at xy of a bridge over water must be raised for its deck to reach the water's clearance
        (roads.BridgeProfiles._water, the deck's own depth) at DECK_DESIGN_GRADE after WATER_CURVE_M of vertical curve,
        0 when it need not. A causeway's 100 m channel bridge over 3.8 m of navigation clearance, its ends 0.7 m short
        of it 12 m out, humped 1.8 m over a curve squeezed under its grade cap (the Sunshine Skyway, 2026-10-27)."""
        if self.wet is None or not WATER_LIFT_ON:
            return 0.0
        try:
            import bridgetypes
            ch = self._chains_for()
            lines = [roadsmod.densify(np.asarray(c, np.float64)[:, :2], roadsmod.DECK_STEP)       # (as the deck's)
                     for c in [bridge] + list(chain or ())]
            try:
                nav = bridgetypes.nav_clearance(self.frame, lines)
            except Exception:
                nav = 0.0
            req = ch._water(lines, nav, ch._depth(lines))
            if not req:
                return 0.0
            pts, need = [], []
            for k, arc, base, c in req:
                ln = lines[k]
                s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
                pts.append([dnp.interp(arc, s, ln[:, 0]), dnp.interp(arc, s, ln[:, 1])])
                need.append(base + c)
            d = dnp.hypot(*(np.asarray(pts) - np.asarray(xy)[:2]).T)
            reach = np.asarray(need) - roadsmod.DECK_DESIGN_GRADE * np.maximum(d - roadsmod.DECK_ROAD_HALF - WATER_CURVE_M, 0.0)
            # (need is in the frame's ENU heights, where the Earth's curvature has dropped them d^2 / 2R under the
            # geodetic ones z_at gives: both on one scale, or a frame 15 km from the bridge saw 18 m of headroom
            # and raised nothing: Zdrina's 17 m bridge over a river, 50.5172 N 16.2121 E, 2026-11-08)
            p0 = np.asarray(xy, np.float64)[None, :2]
            la0, lo0, _ = self.frame.enu_to_geodetic(p0[:, 0], p0[:, 1], 0.0)
            z0 = float(self.frame.geodetic_to_enu(la0, lo0, np.asarray(z_at(p0), np.float64))[2][0])
            return max(0.0, float(reach.max() - z0))
        except Exception as e:      # no fill rather than no grading
            _caught(e)
            log.debug("grading: water lift: %s: %s", type(e).__name__, e)
            return 0.0

    def _chains_for(self):
        """A roads.TunnelProfiles of this frame for its chain questions (drowned): the same chains, from the same map
        cells, as the road tiles' and terrain blocks' own."""
        if getattr(self, "_chains", None) is None:
            md = self.md
            t = roadsmod.TunnelProfiles(self.frame, lambda key: md.cell(key, layers=("roads",), kind="demand")
                                        .layers.get("roads"), self.elev)
            t.wet = self.wet
            t.raw = self.tunnel_raw      # (the tunnels' raw ground, as the road tiles' chain store reads it: _tunnel_pins)
            self._chains = t
        return self._chains

    def _roads_ground(self, la, lo, base):
        """base (the ground at the points) graded by the roads' plans alone (apply with roads_only, by the points'
        planning regions): the ground a tunnel's portals stand on. Never plans a tunnel (_cell_road_plans). Each point
        on its own: a part's two portals asked together took in every cell of the box between them, whose roads reach
        neither (three more cells' road stages for four Fells Point cells, +44 % of their planning, 2026-11-12)."""
        la = np.asarray(la, np.float64)
        lo = np.asarray(lo, np.float64)
        base = np.asarray(base, np.float64)
        if base.size == 0:
            return base
        return roads_ground_points(self, la, lo, base)

    def _tunnel_chains(self):
        """The tunnel networks of this process's plans (a roads.ChainStore of roads.TunnelProfiles, one for the
        PlanStore's every region): the same solve as the road tiles' and the terrain blocks' stores, on the same raw
        ground (tunnel_raw), its portals on the ground the roads' plans alone grade (_roads_ground): the grading takes a
        tunnel's floor and sections from it instead of working them out again from its own cell's copy of the part
        (2026-11-12: I-395's ramps under Washington, a 1.4 m step in the ground where the store and the grading had
        read one network from different cells; Porte Maillot's ramp, a tube in the meshes and an open cut in the
        ground, 6 m apart)."""
        holder = self.store if self.store is not None else self
        with holder.lock:
            cs = holder.__dict__.get("_tunnel_cs")
        if cs is not None:
            return cs
        raw = self.tunnel_raw or self.elev
        md, wet, water = self.md, self.wet, self.water

        def ends(la, lo):
            return self._roads_ground(la, lo, raw(la, lo))

        def setup(t):
            t.wet, t.water, t.raw, t.ends = wet, water, raw, ends
            t.stage = ends          # (the road stage point by point: roads_ground_points, as the other stores)
        cs = roadsmod.ChainStore(roadsmod.TunnelProfiles,
                                 lambda k: md.cell(k, layers=("roads",), kind="demand").layers.get("roads"), ends, setup)
        with holder.lock:
            return holder.__dict__.setdefault("_tunnel_cs", cs)

    def _shallow_runs(self, line):
        """[(k, 3)]: the stretches of a covered tunnel (line (n, 3): x, y, its floor) whose ground a road's cutting could cut
        down to the tube. Over the Gotthard road tunnel, some 100 m down, a slip road in a cutting at Hospental kept its
        bare ground for the tunnel's width, a 1.8 m step at each edge (GitHub #1648). All of the tunnel, not the cell's
        part of it: a block's points take the covers of every cell they reach (_zones_of). On the elevation as it is
        (elev_raw): self.elev takes the bridges out of it, and read the roads of every cell along the tunnel for that
        (a deck still in the elevation over a shallow tunnel can count as deep ground, under that deck only). The first
        TUNNEL_MOUTH_KEEP_M from each end always: the mouth's own plan goes on into the tube (_mouth_plans), and in steep
        ground, over 25 m deep some 10 m in, it cut the hill over the tube down to the road."""
        if len(line) < 2:
            return [line]
        la, lo, _ = self.frame.enu_to_geodetic(line[:, 0], line[:, 1], 0.0)
        deep = np.asarray(self.elev_raw(la, lo), np.float64) - line[:, 2] > TUNNEL_DEEP_M    # (NaN: kept)
        if not deep.any():
            return [line]
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line[:, :2], axis=0).T))]
        deep &= (s > TUNNEL_MOUTH_KEEP_M) & (s < s[-1] - TUNNEL_MOUTH_KEEP_M)
        seg = np.r_[False, ~(deep[1:] & deep[:-1]), False]      # (a segment with an end that is not deep stays whole)
        a, b = np.flatnonzero(seg[1:] & ~seg[:-1]), np.flatnonzero(seg[:-1] & ~seg[1:])
        return [line[i:j + 1] for i, j in zip(a, b)]

    def _tunnel_sections(self, feats, key=None, road_plans=(), portals=None):
        """[(fid, spec, xy, z, kind)] of the tunnels' sections, as the tunnel networks have them (_tunnel_chains: the
        floor and the sections the road tiles draw and the terrain blocks cut their holes for): kind 0 an open road at
        z, 1 a low arch, 2 a full tunnel; z the plans' (the terrain's datum: the floor less ROAD_LIFT, which apply
        adds). portals ({(fid, an end's xy rounded): is a portal}): filled for the covered sections' ends
        (_mouth_plans). A part left out by the networks (under water, GitHub #128) has none."""
        import geotiles
        import pools
        out, had = [], set()
        ts = roadsmod.tunnel_specs(feats)
        cs = None
        own = self._clip_box(key, TUNNEL_OWN_MARGIN_M) if key is not None else None
        for i in range(len(feats)):
            if ts[i] is None:
                continue
            fid = str(feats.ids[i])
            for j, ring in roadsmod._keyed(roadsmod.TunnelProfiles.keys_of, roadsmod.tunnel_parts, feats, i):
                if len(ring) < 2:
                    continue
                if own is not None:
                    # (a part wholly outside the cell's own box is the plans' of the cells it lies in: solved here too,
                    # its portals' cells' road stages were planned for a cell that never grades them, +44 % of four
                    # Fells Point cells' planning, 2026-11-12)
                    r = np.asarray(ring, np.float64)
                    e_, n_, _ = self.frame.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)
                    e_, n_ = np.asarray(e_), np.asarray(n_)
                    if e_.max() < own[0] or e_.min() > own[2] or n_.max() < own[1] or n_.min() > own[3]:
                        continue
                cs = self._tunnel_chains() if cs is None else cs
                k = (fid, j)
                try:
                    st = cs.store_at(float(ring[0][1]), float(ring[0][0]))
                    whole = roadsmod.BridgeProfiles.parts_todo(st, [(k, feats, i)])
                    subs = st._closed_of(whole) + st._open_of(whole)
                    with st.lock:
                        secs = list(st.sections.get(whole[0][0], ())) if whole else []    # (a merged copy: its piece's)
                except pools.Abandoned:
                    raise
                except Exception as e:      # (no plans for this tunnel rather than none for the cell)
                    _caught(e)
                    log.debug("grading: tunnel %s: %s: %s", k, type(e).__name__, e)
                    continue
                for sub, _spec, xy, z, _lon in sorted(subs, key=lambda q: int(str(q[0]).rsplit("#", 1)[1])):
                    n = int(str(sub).rsplit("#", 1)[1])
                    if str(sub) in had:     # (two pieces of this copy, one piece in the copy it goes by)
                        continue
                    had.add(str(sub))
                    kind = int(secs[n][2]) if n < len(secs) else 2
                    xy = np.asarray(xy, np.float64)[:, :2]
                    z = np.asarray(z, np.float64)
                    if len(xy) < 2 or not np.isfinite(z).all():
                        continue
                    la, lo, h = geotiles.world_to_geodetic(st.frame, np.c_[xy, z])
                    e_, n_, _ = self.frame.geodetic_to_enu(la, lo, 0.0)
                    pxy = np.stack([np.asarray(e_, np.float64), np.asarray(n_, np.float64)], axis=1)
                    # (by the section's own id, the networks' fid.part#section: its mouths are the networks' too)
                    out.append((str(sub), ts[i], pxy, np.asarray(h, np.float64) - ROAD_LIFT, kind))
                    if kind and portals is not None:
                        for at, is_mouth in zip((0, -1), st.mouth(sub)):
                            portals[(str(sub), tuple(np.round(pxy[at], 3)))] = bool(is_mouth)
        return out

    def _approach_profiles(self, key):
        """(t1j, subsea.ONE_PROFILE) [(xy (n, 2) in this frame from the portal outward, its solved heights in the
        plans' datum, its cut under the road's own surface there (<= 0), the metres before its outer end over which the
        road goes back to its own height)] of the underwater networks' approaches near cell key: of every tunnel part within
        APPROACH_REACH_M of its box, in the cells that box touches (their keys' order; a network once). The same
        whichever cell is planned first: a pure reading of those cells and their networks' solves."""
        import pools
        import mapcells
        box = self._clip_box(key, APPROACH_REACH_M)
        if box is None:
            return []
        la, lo, _ = self.frame.enu_to_geodetic(np.array([box[0], box[2], box[2], box[0]]),
                                               np.array([box[1], box[1], box[3], box[3]]), np.zeros(4))
        cells = sorted(mapcells.cells_for_bbox(float(np.min(la)), float(np.min(lo)), float(np.max(la)),
                                               float(np.max(lo))), key=str)
        out, seen, cs = [], set(), None
        for ck in cells:
            try:
                feats = self.md.cell(ck, layers=("roads",), kind="demand").layers.get("roads")
            except Exception as e:      # (its approaches not known: what is planned without them is short)
                _caught(e)
                import revisit
                revisit.fault()
                log.debug("grading: approaches: roads of %s: %s: %s", ck, type(e).__name__, e)
                continue
            if feats is None or not len(feats):
                continue
            specs = None            # (once a cell: a cell with a source missing does not keep them)
            for i in range(len(feats)):
                # (by the map's tags and the feature's box first: a neighbour cell's specs ask for its buildings, and
                # every planned cell asked for its eight neighbours': only a tunnel-tagged road reaching the box is
                # looked at further)
                if not any(kd == "tunnel" for _a, _b, kd in roadsmod.tag_level_ranges(feats, i)):
                    continue
                if not self._feature_near(feats, i, box):
                    continue
                specs = roadsmod.tunnel_specs(feats) if specs is None else specs
                if specs[i] is None:
                    continue
                fid = str(feats.ids[i])
                for j, ring in roadsmod._keyed(roadsmod.TunnelProfiles.keys_of, roadsmod.tunnel_parts, feats, i):
                    if len(ring) < 2:
                        continue
                    r = np.asarray(ring, np.float64)
                    e_, n_, _ = self.frame.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)
                    e_, n_ = np.asarray(e_), np.asarray(n_)
                    if e_.max() < box[0] or e_.min() > box[2] or n_.max() < box[1] or n_.min() > box[3]:
                        continue
                    cs = self._tunnel_chains() if cs is None else cs
                    k = (fid, j)
                    try:
                        st = cs.store_at(float(ring[0][1]), float(ring[0][0]))
                        if not st.drowned(k, ring, (feats, i)):
                            continue            # (a dry network has no approach profile: not solved for this cell)
                        whole = roadsmod.BridgeProfiles.parts_todo(st, [(k, feats, i)])
                        if not whole:
                            continue
                        pid = whole[0][0]           # (by the name it was found under)
                        with st.lock:
                            got = list(st.approaches.get(pid, ()))
                    except pools.Abandoned:
                        raise
                    except Exception as e:
                        _caught(e)
                        log.debug("grading: approaches of %s: %s: %s", k, type(e).__name__, e)
                        continue
                    if not got or pid in seen:
                        continue
                    seen.add(pid)
                    for _last, la_, lo_, h, hg, back in got:
                        if len(h) < 2 or not np.isfinite(h).all() or not np.isfinite(hg).all():
                            continue
                        pe, pn, _ = self.frame.geodetic_to_enu(la_, lo_, 0.0)
                        out.append((np.stack([np.asarray(pe, np.float64), np.asarray(pn, np.float64)], axis=1),
                                    np.asarray(h, np.float64) - ROAD_LIFT,
                                    np.minimum(np.asarray(h, np.float64) - np.asarray(hg, np.float64), 0.0), back))
        return out

    def _mouth_ramps(self, key):
        """(MOUTH_CUT) The roads cut into the hill before the dry tunnels' portals near cell key, as _approach_profiles'
        [(xy from the portal outward, heights in the plans' datum, the cut (<= 0))], where the plans stand over them (_mouth_high). From the map and the elevation
        alone (no plan, no solve): the same whichever cell is planned first. Then whether the tunnel is an underwater one, and
        the approach's room (0: none), beside which a road that climbs keeps its own height."""
        import mapcells
        box, wide = self._clip_box(key, APPROACH_REACH_M), self._clip_box(key, 2.0 * APPROACH_REACH_M)
        if box is None:
            return []

        def cells_of(b):
            la, lo, _ = self.frame.enu_to_geodetic(np.array([b[0], b[2], b[2], b[0]]),
                                                   np.array([b[1], b[1], b[3], b[3]]), np.zeros(4))
            return sorted(mapcells.cells_for_bbox(float(np.min(la)), float(np.min(lo)), float(np.max(la)),
                                                  float(np.max(lo))), key=str)

        def line(ring):
            r = np.asarray(ring, np.float64)
            e, n, _ = self.frame.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)
            return np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)

        got, made = {}, {}      # cell -> its roads, their tunnels' specs
        copies = {}             # a tunnel part's key -> the roads it is read from, its feature there

        def roads_of(ck):
            if str(ck) not in got:
                try:
                    got[str(ck)] = self.md.cell(ck, layers=("roads",), kind="demand").layers.get("roads")
                except Exception as e:      # (its portals not known: what is planned without them is short)
                    _caught(e)
                    import revisit
                    revisit.fault()
                    log.debug("grading: tunnel mouths: roads of %s: %s: %s", ck, type(e).__name__, e)
                    got[str(ck)] = None
            return got[str(ck)]

        def tunnels(cells, b):
            out = {}
            for ck in cells:
                feats = roads_of(ck)
                for i in range(len(feats) if feats is not None else 0):
                    if (not any(kd == "tunnel" for _a, _b, kd in roadsmod.tag_level_ranges(feats, i))
                            or not self._feature_near(feats, i, b)):
                        continue
                    if str(ck) not in made:         # (once a cell: a cell with a source missing does not keep them)
                        made[str(ck)] = roadsmod.tunnel_specs(feats)
                    sp = made[str(ck)][i]
                    if sp is None:
                        continue
                    for j, ring in roadsmod._keyed(roadsmod.TunnelProfiles.keys_of, roadsmod.tunnel_parts, feats, i):
                        if len(ring) >= 2:
                            out.setdefault((str(feats.ids[i]), j), (sp, ring, line(ring)))
                            copies.setdefault((str(feats.ids[i]), j), (feats, i))
            return out

        def graded(sp):
            return MOUTH_LINK_GRADE if _is_link(sp) else MOUTH_GRADES.get(getattr(sp, "cls", None))

        if not any(graded(sp) for sp, _r, _xy in tunnels(cells_of(box), box).values()):
            return []
        cells = cells_of(wide)
        tubes = tunnels(cells, wide)
        ends = [(k, *xy[at], *(xy[at] - xy[nb])) for k, (_sp, _r, xy) in tubes.items() for at, nb in ((0, 1), (-1, -2))]
        rows = np.array([e[1:] for e in ends], np.float64)
        inside = ((rows[:, 0] >= box[0]) & (rows[:, 0] <= box[2]) & (rows[:, 1] >= box[1]) & (rows[:, 1] <= box[3]))
        portals = []            # (its tunnel part's key, its grade, [x, y, the way out, step], its end)
        for n, (k, x, y, ox, oy) in enumerate(ends):
            g = graded(tubes[k][0])
            if not g or not (inside[n] or inside[n ^ 1]):       # (both portals of a tunnel, or neither: Rust's tilts)
                continue
            # (no portal where another part goes on from it; an end that leaves the same way is a copy of it from
            # another cell, or the other tube of a fork behind one mouth: the first is the portal)
            at = dnp.hypot(rows[:, 0] - x, rows[:, 1] - y) < 1.0
            same = rows[:, 2] * ox + rows[:, 3] * oy > 0.0
            if (at & ~same).any() or (at & same)[:n].any():
                continue
            portals.append((k, g, [x, y, ox, oy, MOUTH_STEP_M], n))
        lines, whose = {}, {}
        for ck in cells if portals else ():
            feats = roads_of(ck)
            if feats is None or not len(feats):
                continue
            cls, sub = feats.attrs.get("class"), feats.attrs.get("subtype")
            for i in range(len(feats)):
                if (cls is None or str(cls[i]) in UNGRADED or (sub is not None and str(sub[i]) != "road")
                        or not self._feature_near(feats, i, wide)):
                    continue
                for j, ring in enumerate(roadsmod.ground_parts(feats, i)):
                    if len(ring) >= 2:
                        lines.setdefault((str(feats.ids[i]), j), line(ring))
                        whose.setdefault((str(feats.ids[i]), j), (feats, i))
        if not lines:
            return []
        import fast
        names, roads_no = list(lines), {}
        lines = list(lines.values())
        lxy = np.ascontiguousarray(np.concatenate(lines).reshape(-1))
        lst = np.r_[0, np.cumsum([len(v) for v in lines])].astype(np.int64)
        import subsea
        flat, offs = fast._ef.tunnel_approach_lines(
            np.array([p[2] for p in portals], np.float64).reshape(-1), lxy, lst, float(APPROACH_REACH_M),
            float(subsea.APPROACH_JOIN_M), float(subsea.APPROACH_NODE_M), float(APPROACH_COS))
        flat, offs = np.asarray(flat, np.float64).reshape(-1, 2), np.asarray(offs, np.int64)
        # (a road that forks right at a portal: its other arms too, each from the same portal. Prague: the
        # slip road kept the hill's height there and drew the portal up with it, 4 m over the road, GitHub #2202)
        fast.require(711, "tunnel_portal_arms")
        mains = len(portals)
        arms = np.asarray(fast._ef.tunnel_portal_arms(
            np.array([p[2] for p in portals], np.float64).reshape(-1), np.ascontiguousarray(flat.reshape(-1)), offs, lxy, lst,
            float(subsea.APPROACH_JOIN_M), MOUTH_ARM_COS, MOUTH_ARM_M, MOUTH_ARM_OFF_M), np.float64).reshape(-1, 3)
        of = [int(a[0]) for a in arms]      # (an arm's portal)
        trail = np.zeros((0, 4))            # [arm's approach, line it follows, from m, to m]: they do not cross it there
        if of:
            portals += [(portals[n][0], portals[n][1], [*portals[n][2][:2], dx, dy, MOUTH_STEP_M], portals[n][3])
                        for n, dx, dy in zip(of, arms[:, 1].tolist(), arms[:, 2].tolist())]
            f2, o2, trail = fast._ef.tunnel_approach_walks(
                np.array([p[2] for p in portals[mains:]], np.float64).reshape(-1), lxy, lst, float(APPROACH_REACH_M),
                float(subsea.APPROACH_JOIN_M), float(subsea.APPROACH_NODE_M), float(APPROACH_COS))
            flat = np.concatenate([flat, np.asarray(f2, np.float64).reshape(-1, 2)])
            offs = np.concatenate([offs, offs[-1] + np.asarray(o2, np.int64)[1:]])
            trail = np.asarray(trail, np.float64) + [mains, 0, 0, 0]
        ways = [np.concatenate([[p[2][:2]], flat[offs[n]:offs[n + 1]]]) for n, p in enumerate(portals)]
        xy = np.concatenate(ways)
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        ground = np.asarray(self.elev(np.asarray(la), np.asarray(lo)), np.float64).reshape(-1)
        starts = np.r_[0, np.cumsum([len(w) for w in ways])].astype(np.int64)
        # (Revamped: an underwater network's approaches are its own solve's, _approach_profiles; with standard roads its
        # portals are held to these very lines on the raw ground, subsea._road_portals)
        cs = self._tunnel_chains()
        wet = [cs.store_at(float(tubes[p[0]][1][0][1]), float(tubes[p[0]][1][0][0])).drowned(
            p[0], tubes[p[0]][1], copies[p[0]]) for p in portals]
        face, own = ground.copy(), np.full(len(portals), np.nan)
        if any(wet) and not roadsmod.UNDERWATER_BOX:    # (an underwater tunnel's: the wall its point stands halfway up)
            u = np.array([p[2][2:4] for p in portals], np.float64)
            q = np.array([p[2][:2] for p in portals], np.float64) - MOUTH_IN_M * u / np.maximum(
                dnp.hypot(u[:, 0], u[:, 1]), 1e-9)[:, None]
            la, lo, _ = self.frame.enu_to_geodetic(q[:, 0], q[:, 1], 0.0)
            top = np.asarray(self.elev(np.asarray(la), np.asarray(lo)), np.float64).reshape(-1)
            for n in np.flatnonzero(wet & (top > ground[starts[:-1]] + MOUTH_WALL_M)):
                own[n], face[starts[n]] = ground[starts[n]], top[n]
        at = {p[3]: n for n, p in enumerate(portals[:mains])}   # (an end of a part -> its portal: ends come in pairs)
        long = [dnp.hypot(*np.diff(tubes[p[0]][2], axis=0).T).sum() for p in portals]
        # (the roads that may hold an approach up: without their own ends in their own tunnels, and where they run on
        # beside a dry one their ground there)
        gxy, gst = fast._ef.tunnel_own_ends(lxy, lst, np.array([roads_no.setdefault(k[0], len(roads_no)) for k in names],
                                                               np.int64),
                                            np.array([p[2][:4] for p in portals], np.float64).reshape(-1),
                                            np.array([roads_no.get(p[0][0], -1) for p in portals], np.int64))
        side = np.asarray(fast._ef.tunnel_mouth_sides(
            np.ascontiguousarray(xy.reshape(-1)), starts, gxy, gst, max(MOUTH_BESIDE_M, MOUTH_RULES[8]), MOUTH_SIDE_M),
            np.float64)
        if len(side):
            la, lo, _ = self.frame.enu_to_geodetic(side[:, 2], side[:, 3], 0.0)
            z = np.asarray(self.elev(np.asarray(la), np.asarray(lo)), np.float64).reshape(-1)
            # (a path for no cars holds no road up; nor does one with room beside the cut, by the two half widths)
            half, foot = {}, {}
            for k in {int(k) for k in side[:, 1]}:
                feats, i = whose[names[k]]
                foot[k] = str(feats.attrs["class"][i]) in MOUTH_FOOT
                sp = None if foot[k] else roadsmod.road_specs(feats)[i]
                half[k] = np.inf if sp is None else sp.width / 2
            side = np.c_[side[:, :2], [-np.inf if foot[int(k)] else v for k, v in zip(side[:, 1], z)],
                         [MOUTH_ROOM * (tubes[portals[int(n)][0]][0].width / 2 + half[int(k)]) for n, k in side[:, :2]]]

        deep = self._portal_room(portals[:mains], tubes, ground[starts[:-1]], lines, [str(whose[k][0].attrs["class"][whose[k][1]])
                                                                                          for k in names])
        deep = np.r_[deep, np.full(len(portals) - mains, np.nan)]
        room = {}               # portal -> m from its approach's line a road beside it has its own room from

        dry = [n for n, w in enumerate(wet) if not w]

        def ramps(ns, z0=None):
            """{portal: its line} of the portals ns, with one another alone. z0: the height of the portal ns forks off at."""
            if not ns:
                return {}
            here = {n: q for q, n in enumerate(ns)}
            beside = np.array([(here[int(n)], k, v, w) for n, k, v, w in side[:, :4]
                               if int(n) in here and not wet[int(n)]], np.float64).reshape(-1, 4)
            walked = np.array([(here[int(n)], k, a, b) for n, k, a, b in trail if int(n) in here],
                              np.float64).reshape(-1, 4)    # (gxy's lines are lxy's, in their order)
            z, zs, apart = fast._ef.tunnel_mouth_ramps(
                np.ascontiguousarray(np.concatenate([ways[n] for n in ns]).reshape(-1)),
                np.concatenate([MOUTH_STEP_M * np.arange(len(ways[n])) for n in ns]),
                np.concatenate([face[starts[n]:starts[n + 1]] for n in ns]),
                np.r_[0, np.cumsum([len(ways[n]) for n in ns])].astype(np.int64),
                np.array([[portals[n][1], portals[n][1] + MOUTH_STEEPER, 0.0 if wet[n] else MOUTH_BESIDE_M]
                          for n in ns], np.float64).reshape(-1),
                np.array([here.get(at.get(portals[n][3] ^ 1, -1), -1) for n in ns], np.int64),
                np.array([long[n] for n in ns], np.float64), gxy, gst, [float(v) for v in MOUTH_RULES], own[ns], beside,
                np.where(np.isin(ns, dry), deep[ns], np.nan), None if z0 is None else np.full(len(ns), z0),
                walked)
            z, zs = np.asarray(z, np.float64), np.asarray(zs, np.int64)
            room.update({n: tubes[portals[n][0]][0].width / 2 for n, q in here.items() if apart[q]})
            return {n: z[zs[q]:zs[q + 1]] for n, q in here.items() if zs[q + 1] > zs[q]}

        # (an underwater tunnel's among themselves, as its floor's portals are read: a dry tunnel's portal beside them
        # that keeps its height held their road up in one of two cells, 5 m over the Harbor Tunnel's north entrances)
        got = {n: h for n, h in ramps(list(range(mains))).items() if not wet[n]}
        for q, n in enumerate(of, mains):       # (an arm: cut only with its portal, from its portal's height on, held up as it is)
            if n in got:
                got.update(ramps([q], float(got[n][0])))
        if not roadsmod.UNDERWATER_BOX:
            got.update(ramps([n for n, w in enumerate(wet[:mains]) if w]))
        out = []
        for n, h in sorted(got.items()):
            m, w = len(h), wet[n]
            out.append((ways[n][:m], h, np.minimum(h - ground[starts[n]:starts[n] + m], 0.0), bool(w), room.get(n, 0.0)))
        return out

    def _portal_room(self, portals, tubes, ground, lines, classes):
        """Per portal of _mouth_ramps (its ground there) the height it needs for the streets over the first metres of its
        tunnel to have the closed tunnel's roof under them (earthfast tunnel_portal_room), NaN: none."""
        streets = [v for v, c in zip(lines, classes) if c in roadsmod.BURY_STREETS]
        if not streets or not roadsmod.BURY_ON:
            return np.full(len(portals), np.nan)
        import fast
        fast.require(711, "tunnel_portal_room")
        inner = [np.asarray(tubes[p[0]][2], np.float64)[::-1 if p[3] % 2 else 1] for p in portals]
        long = np.array([dnp.hypot(*np.diff(v, axis=0).T).sum() for v in inner], np.float64)
        xy, st = fast._ef.tunnel_first_metres(np.ascontiguousarray(np.concatenate(inner).reshape(-1)),
                                              np.r_[0, np.cumsum([len(v) for v in inner])].astype(np.int64),
                                              MOUTH_STEP_M, APPROACH_REACH_M)
        p = np.asarray(xy, np.float64).reshape(-1, 2)
        la, lo, _ = self.frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
        g = np.ascontiguousarray(self.elev(np.asarray(la), np.asarray(lo)), np.float64).reshape(-1)
        return np.asarray(fast._ef.tunnel_portal_room(
            xy, g, st, MOUTH_STEP_M, np.ascontiguousarray(ground[:len(portals)], np.float64), long,
            np.ascontiguousarray(np.concatenate(streets).reshape(-1)),
            np.r_[0, np.cumsum([len(v) for v in streets])].astype(np.int64), float(roadsmod.BURY_OPEN_M),
            float(roadsmod.MAJOR_LOW_H), float(roadsmod.BURY_MAX_GRADE), MOUTH_ROOM_M), np.float64)

    @staticmethod
    def _mouth_high(plans, appr):
        """The approaches (_mouth_ramps) whose road stands MOUTH_HIGH_M or more over them at the portal (an underwater
        tunnel's: MOUTH_WET_HIGH_M)."""
        road = [p for fid, p in plans if TUNNEL_TAG not in str(fid) and len(p.xy) >= 2]
        if not appr or not road:
            return []
        import fast
        dry, wet = (np.asarray(fast._ef.tunnel_mouth_high(
            np.concatenate([a[0][0] for a in appr]), np.array([a[1][0] for a in appr], np.float64),
            np.ascontiguousarray(np.concatenate([np.asarray(p.xy, np.float64)[:, :2] for p in road]).reshape(-1)),
            np.concatenate([np.asarray(p.z, np.float64) for p in road]), least))
            for least in (MOUTH_HIGH_M, MOUTH_WET_HIGH_M))
        kept = np.array([bool(w if a[3] else d) for a, d, w in zip(appr, dry, wet)])
        # (the open metres between two dry tunnels are one road: lowered from one portal alone it kept its own height
        # before the other, a hump the second tunnel's floor started on)
        pair = np.array([not a[3] and len(a[0]) >= 2 for a in appr])
        if (kept & pair).any() and (~kept & pair).any():
            at = np.flatnonzero(pair)
            fast.require(0, "tunnel_mouth_mates")
            kept[at] = np.asarray(fast._ef.tunnel_mouth_mates(
                np.ascontiguousarray(np.concatenate([np.asarray(appr[i][0], np.float64)[:, :2] for i in at]).reshape(-1)),
                np.r_[0, np.cumsum([len(appr[i][0]) for i in at])].astype(np.int64), kept[at].astype(np.int64),
                MOUTH_MATE_M, 2.0 * MOUTH_RULES[0])) > 0
        return [a for a, k in zip(appr, kept) if k]

    def _feature_near(self, feats, i, box):
        """Does feature i's line reach the frame box (x0, y0, x1, y1)? By its points' bounds: cheap, no specs."""
        for part in feats.parts(i):
            for ring in part:
                r = np.asarray(ring, np.float64)
                if len(r) < 2:
                    continue
                e_, n_, _ = self.frame.geodetic_to_enu(r[:, 1], r[:, 0], 0.0)
                e_, n_ = np.asarray(e_), np.asarray(n_)
                if not (e_.max() < box[0] or e_.min() > box[2] or n_.max() < box[1] or n_.min() > box[3]):
                    return True
        return False

    @staticmethod
    def _approach_plans(plans, appr, blend=APPROACH_BLEND_M, lower=False):
        """(t1j) plans ([(fid, Plan)]) with the road plans along the solved approaches (appr: _approach_profiles) at
        their heights (earthfast tunnel_approach_apply); a railway's bed yields to them as to a ramped approach
        (_ramp_yield). The road stage's plans are shared: a moved one is a new Plan (_replan). The metres before an
        approach's outer end over which the road goes back to its own height: its own (its fourth value); lower
        (_mouth_ramps', no road is raised to them): blend."""
        if not appr:
            return plans
        idx = [i for i, (fid, p) in enumerate(plans) if TUNNEL_TAG not in str(fid) and len(p.xy) >= 2
               and getattr(p, "rank", GRADE_RANK_NONE) >= 0]
        if not idx:
            return plans
        import fast
        fast.require(667, "tunnel_approach_apply")
        xy = [np.asarray(plans[i][1].xy, np.float64)[:, :2] for i in idx]
        starts = np.r_[0, np.cumsum([len(v) for v in xy])].astype(np.int64)
        z, moved, mouth = fast._ef.tunnel_approach_apply(
            np.ascontiguousarray(np.concatenate(xy).reshape(-1), np.float64),
            np.ascontiguousarray(np.concatenate([np.asarray(plans[i][1].z, np.float64) for i in idx]), np.float64),
            starts, np.ascontiguousarray(np.concatenate([a[0] for a in appr]).reshape(-1), np.float64),
            np.ascontiguousarray(np.concatenate([a[1] for a in appr]), np.float64),
            np.ascontiguousarray(np.concatenate([a[2] for a in appr]), np.float64),
            np.r_[0, np.cumsum([len(a[1]) for a in appr])].astype(np.int64), float(APPROACH_JOIN_M),
            float(APPROACH_COS), float(blend), float(APPROACH_WIDE_M),
            *([(np.array([a[4] for a in appr], np.float64),
                np.array([plans[i][1].road_half for i in idx], np.float64))] if any(len(a) > 4 and a[4] for a in appr) else ()),
            **({"short_m": 2.0 * MOUTH_RULES[0]} if lower else {"blends": np.array([a[3] for a in appr], np.float64)}))
        z = np.asarray(z, np.float64)
        if lower:
            old = np.concatenate([np.asarray(plans[i][1].z, np.float64) for i in idx])
            z = np.asarray(fast._ef.tunnel_mouth_lower(
                np.ascontiguousarray(np.concatenate(xy).reshape(-1), np.float64), old, z, starts, MOUTH_ROUND_M))
        mouth = np.asarray(mouth, np.float64)
        # (a plan on the line of an approach that a road climbs beside: nothing of that road stands in it)
        beside = None
        lined = [a[0][:, :2] for a in appr if len(a) > 4 and a[4]]
        if lined:
            at = np.concatenate([v[:2] for v in lined])
            beside = [bool((dnp.hypot(v[:, None, 0] - at[None, :, 0], v[:, None, 1] - at[None, :, 1]) < 1.5).any()) for v in xy]
        out = list(plans)
        ramped = []
        for n, i in enumerate(idx):
            fid, p = plans[i]
            # (its core APPROACH_WIDEN_M wider each side at the mouth: the tunnel's floor reaches its shoulders' width
            # past the carriageway, and the strip between two carriageways of one trench is cut with them; the cut's
            # side stood 10-12 cm over the slab's outer corners at Fort McHenry's mouths. Wherever that widens the plan,
            # moved or not: a centre line already at the approach's height kept its narrower core, t1k)
            w = APPROACH_WIDEN_M * mouth[starts[n]:starts[n + 1]]
            old_w = getattr(p, "widen", None)
            wider = bool(w.any()) and (old_w is None or bool((w > np.asarray(old_w, np.float64)).any()))
            if not (moved[n] or wider):
                continue
            q = _replan(p, p.xy, (z[starts[n]:starts[n + 1]] if moved[n] else np.asarray(p.z)).copy(), cut=True)
            if w.any():
                set_widen(q, w if old_w is None else np.maximum(np.asarray(old_w, np.float64), w))
            out[i] = (fid, q)
            if moved[n]:
                ramped.append(q)
                if TUNNEL_RAMP_CLEAR and beside is not None and beside[n]:
                    q.tunnel_ramp = True
        return _Planner._ramp_yield(out, ramped, [a[0][0] for a in appr]) if ramped else out

    @staticmethod
    def _ramp_yield(plans, ramped, pr):
        """(t1i) plans with every railway bed's plan cut out of the ramped approaches' carriageways (ramped: their new
        Plans; rail_yield_pieces, the streets' rule) within PORTAL_YIELD_M of their portals (pr: _portal_ramps'
        rows). A bed never yields to a motorway (RAIL_YIELD_SKIP: a median's track keeps its bed), and the ramp moves
        the road alone: the bed, planned on the road's own ground, stood 0.45 m over the Harbor Tunnel's north approach
        3 m out of its mouth (2026-11-27). The road alone grades its surface there."""
        if not RAIL_YIELD_ON or not any(str(f).startswith(RAIL_TAG) for f, _p in plans):
            return plans
        import railways
        ports = np.asarray([[q[0], q[1]] for q in pr], np.float64)
        cways = []
        for p in ramped:
            xy = np.asarray(p.xy, np.float64)[:, :2]
            zz = np.asarray(p.z, np.float64)
            near = (dnp.hypot(xy[:, None, 0] - ports[None, :, 0], xy[:, None, 1] - ports[None, :, 1]).min(1)
                    <= PORTAL_YIELD_M)
            # (each run of its vertices near a portal, with the vertex before and after it)
            edges = np.flatnonzero(np.diff(np.concatenate([[0], near.astype(np.int8), [0]])))
            for a, b in zip(edges[::2], edges[1::2]):
                a, b = max(a - 1, 0), min(b + 1, len(xy))
                if b - a >= 2:
                    cways.append((xy[a:b], zz[a:b], p.road_half))
        if not cways:
            return plans
        out = []
        for fid, p in plans:
            if not str(fid).startswith(RAIL_TAG) or len(p.xy) < 2:
                out.append((fid, p))
                continue
            pieces = rail_yield_pieces(p.xy, p.z, cways, railways.GRADE_HALF_M)
            if len(pieces) == 1 and len(pieces[0][0]) == len(p.xy) and np.array_equal(pieces[0][0], np.asarray(p.xy)[:, :2]):
                out.append((fid, p))
                continue
            out.extend((fid, _replan(p, pxy, pz, cut=True)) for pxy, pz in pieces)
        return out

    @staticmethod
    def _mouth_plans(secs, portals=None):
        """(fid, Plan) of the covered sections' mouths: the floor MOUTH_PLAN_M into the tube from a portal (where an
        open section or nothing comes before / after it): the ground at the portal graded to the road on both sides
        of it (the grading faded from the road's plan into the ungraded hill there, and the road tile and the
        terrain block, sampled at different zooms, came out a few cm apart: the block poked through the road
        outside 97th Street's arch, 2026-10-17)."""
        out = []
        for n, (fid, spec, xy, z, kind) in enumerate(secs):
            if not kind or len(xy) < 2:
                continue
            same = lambda m: 0 <= m < len(secs) and secs[m][0] == fid     # noqa: E731
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            hw = spec.width / 2 + shoulder(spec)
            for at_start in (True, False):
                endpoint = xy[0 if at_start else -1]
                if portals is not None and portals.get((fid, tuple(np.round(endpoint, 3)))) is False:
                    continue
                nb = n - 1 if at_start else n + 1
                if same(nb) and secs[nb][4] != 0:
                    continue                    # inside the hill: a full tunnel goes on
                if at_start:
                    m = s <= MOUTH_PLAN_M
                    t = dnp.interp(MOUTH_PLAN_M, s, np.arange(len(s)))
                else:
                    m = s >= s[-1] - MOUTH_PLAN_M
                    t = dnp.interp(s[-1] - MOUTH_PLAN_M, s, np.arange(len(s)))
                i0 = int(np.floor(t))
                p = xy[i0] + (t - i0) * (xy[min(i0 + 1, len(xy) - 1)] - xy[i0])
                pz = z[i0] + (t - i0) * (z[min(i0 + 1, len(z) - 1)] - z[i0])
                if at_start:
                    pxy, pzz = np.r_[xy[m], p[None]], np.r_[z[m], pz]
                else:
                    pxy, pzz = np.r_[p[None], xy[m]], np.r_[pz, z[m]]
                if len(pxy) >= 2:
                    mp = Plan(pxy, pzz, hw, road_half=spec.width / 2 + TUNNEL_EDGE_M)
                    mp.rank = GRADE_RANK_NONE    # (no grade rank: PR #1050's rank rule pulled the road over a
                    # portal 1.3-1.9 m down to the floor beside the covered zone, a 2.3 m step: Norway #1137)
                    # (and the open road's own rank reaches round its end at the mouth and from beside its cut:
                    # no side ease onto it there for a road a level over it, PLAN_TUNNEL_MOUTH)
                    mp.tunnel_mouth = MOUTH_NO_EASE
                    out.append((fid + TUNNEL_TAG + ("m0" if at_start else "m1"), mp))
        return out

    def _open_tunnels(self, feats):
        """(fid, Plan) of the tunnels' open sections (roads.TUNNEL_OPEN_COVER): the ground graded to the road's floor
        (the lower hull of the ground), as the road is drawn (roads._tunnel_chunks): over a footbridge's hump in the
        DEM the road climbed it, the ground over the road (Central Park's transverses, 2026-10-17)."""
        out = []
        for fid, spec, xy, z, kind in self._tunnel_sections(feats):
            if kind == 0:
                p = Plan(xy, z, spec.width / 2 + shoulder(spec))
                p.rank = grade_rank(spec)
                out.append((fid, p))
        return out

    def planned(self, key):
        """True once cell key's plans exist (made, or failed recently)."""
        src = self._foreign(key)
        if src is not None:
            return src.planned(key)
        with self.lock:
            f = self.failed.get(key)
            return key in self.cells or (f is not None and time.monotonic() - f < RETRY_S)

    def warm(self, key):
        """Make cell key's plans now (worker threads: the lookahead ahead of the player)."""
        self._cell_plans(key)

    def _plan_missing(self, keys):
        """The cells of keys not planned yet, planned at once on up to PLAN_THREADS threads (their map data and
        elevation downloads overlap: a fresh place's first block planned its 3-4 cells one after another, 27-35 s of
        its wait, 2026-10-22); the caller's urgent elevation lane (a teleport's first block) carried over."""
        with self.lock:
            missing = [k for k in keys if k not in self.cells]
        if len(missing) < 2:
            return
        dem = getattr(self, "dem", None)
        urgent = dem is not None and getattr(dem, "is_urgent", lambda: False)()

        def one(k):
            if urgent:
                with dem.urgent():
                    return self._cell_plans(k)
            return self._cell_plans(k)
        n = min(len(missing), PLAN_THREADS)
        with _STAGE_CROWD_LOCK:         # (their road stages made side by side: none of them claimed, _road_stage)
            _STAGE_CROWD[0] += n
        try:
            with ThreadPoolExecutor(n, thread_name_prefix="plans") as ex:
                list(ex.map(one, missing))
        finally:
            with _STAGE_CROWD_LOCK:
                _STAGE_CROWD[0] -= n

    def plans(self, lat, lon, roads_only=False):
        """The Plans touching the points' area (each road once); roads_only: not the tunnels' (TUNNEL_TAG)."""
        return self._plan_set(self._keys(lat, lon), roads_only)[0]

    @staticmethod
    def _keys(lat, lon, reach_m=None):
        """The map cells whose plans can reach the points (reach_m: those within that distance)."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        # (the vanilla slopes reach BATTER_R_MAX past a core, not T_MAX: their roads' cells too, BATTER_ON)
        pad = ((BATTER_R_MAX if BATTER_ON else T_MAX) + 40.0 if reach_m is None else reach_m) / 111320.0
        padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(lat)))))
        keys = mapcells.cells_for_points(lat, lon, pad, padlon)
        if len(keys) > SPREAD_CELLS:        # points far apart: only the cells around them
            keys = mapcells.cells_near_points(lat, lon, pad, padlon)
        return keys

    @staticmethod
    def _own_cells(lat, lon, reach_m=None):
        """[(the cells whose plans can reach a point, the points' indices)] of the points (flat arrays), those with the
        same cells together: _keys of each point by itself. A point is graded by its own cells' plans alone: with the
        cells of the whole call's box a road joined up through a cell further off (merge_plan_set), another cell's copy
        of a tunnel or the next cell's road near a portal changed its height by the points asked with it, up to 2.4 m.
        None: past the map cells' last row, one set for all. (Without reach_m OWN_CELLS_IN_M less than _keys: never a
        cell that _keys of the call leaves out, whose latitude for a degree's width is the points' mean.)"""
        la0, la1, lo0, lo1 = float(lat.min()), float(lat.max()), float(lon.min()), float(lon.max())
        pad = ((BATTER_R_MAX if BATTER_ON else T_MAX) + 40.0 - OWN_CELLS_IN_M if reach_m is None else reach_m) / 111320.0
        if not (la0 - pad > -mapcells.MAX_LAT and la1 + pad < mapcells.MAX_LAT):
            return None
        z, n = mapcells.ZOOM, 1 << mapcells.ZOOM
        y0, y1 = (mapcells.cell_of(v, 0.0).y for v in (la1 + pad, la0 - pad))
        bounds = [mapcells.CellKey(z, 0, y).bounds() for y in range(y0, y1 + 1)]
        north = -np.array([b[3] for b in bounds], np.float64)       # (rising: a point on an edge is the cell south's)

        def row(v):
            return np.maximum(np.searchsorted(north, -v, side="right") - 1, 0)
        padlon = np.array([pad / max(0.05, dmath.cos(math.radians(min(abs(b[1]), abs(b[3]))))) for b in bounds])
        far = float(padlon.max())
        x0, x1 = (math.floor((v / 360.0 + 0.5) * n) for v in (lo0 - far, lo1 + far))
        if y0 == y1 and x0 == x1:
            return [([mapcells.CellKey(z, x0 % n, y0)], None)]
        dlon = padlon[row(lat)]
        ix0, ix1 = (np.floor(((lon + d) / 360.0 + 0.5) * n).astype(np.int64) for d in (-dlon, dlon))
        iy0, iy1 = row(lat + pad), row(lat - pad)
        # (one number per point: its first column and row, and how many more of each)
        wide, high = int((ix1 - ix0).max()) + 1, int((iy1 - iy0).max()) + 1
        code = (((ix0 - x0) * len(bounds) + iy0) * wide + (ix1 - ix0)) * high + (iy1 - iy0)
        out = []
        for c in [code[0]] if (code == code[0]).all() else np.unique(code):
            idx = np.flatnonzero(code == c)
            k = idx[0]
            keys = [mapcells.CellKey(z, int(x) % n, y0 + int(y)) for y in range(int(iy0[k]), int(iy1[k]) + 1)
                    for x in range(int(ix0[k]), int(ix1[k]) + 1)]
            out.append((keys, idx if len(idx) < len(lat) else None))
        return out

    def _planned_keys(self, keys):
        """The cells of keys planned already (here, or a neighbouring region's planned there: read in by _cell_plans)."""
        with self.lock:
            have = {k for k in keys if k in self.cells}
        for k in keys:
            src = None if k in have else self._foreign(k)
            if src is not None:
                with src.lock:
                    if k in src.cells:
                        have.add(k)
        return [k for k in keys if k in have]

    def _plan_set(self, keys, roads_only):
        """(plans, PlanPack of them) of the cells keys: each road once, in the order of their keys. Remembered once all
        the cells are planned (a road tile asks for the same few cells' plans dozens of times: merging them cost a
        Canton tile set ~1.6 s, 2026-10-25)."""
        if not roads_only:
            self._plan_missing(keys)
        mk = (tuple(sorted(str(k) for k in keys)), bool(roads_only))
        memo = self.__dict__.setdefault("_plan_sets", {})
        import plansetmem
        hit = plansetmem.read(memo, mk, self.lock)
        if hit is not None:
            self._short_read(keys)
            return hit
        got = {}
        import revisit
        gaps = getattr(_GAPS, "n", 0)
        # (roads_only: made short of something (a cell's road stage made short), never kept: the stage's short mark
        # is cleared when it is made again complete or its cell planned whole, and a set kept from it was read again as
        # complete, a tunnel portal graded on it kept and shared (tq390). Made again at each read while short: one
        # merge a call, kept once its stages are complete. The cells' own plans' marks stay (self.short): kept)
        with revisit.scope() as b:
            for key in keys:
                # (roads_only: the cells' roads' plans alone, without planning their tunnels: a tunnel network's
                # portals are graded by them while the cells that hold it are planned, _cell_road_plans)
                for fid_part, p in (self._cell_road_plans(key) if roads_only else self._cell_plans(key)):
                    if roads_only and TUNNEL_TAG in fid_part:
                        continue
                    got.setdefault((fid_part, float(p.xy[0, 0]), float(p.xy[0, 1])), p)
        # in the order of their keys: grade_points' sums run in plan order, so every caller (the block, a road
        # tile, a far tile) gets the same heights at a point whatever other cells its points reached
        plans = [got[k] for k in sorted(got)]
        # (the pieces of one road a cell edge cut apart meet at one height too, WELD_ON; a side road starts at the
        # main's painted edge, not in its middle, TRIM_SIDE_MOUTHS_ON)
        out = (plans, merge_plan_set(plans))
        with self.lock:
            stages = self.__dict__.get("_road_stages", {})
            # (not while a cell's fetch failed: it is asked again; the roads' plans alone: a cell's road stage is its
            # plans' roads already)
            read = self.__dict__.get("_road_kept", {})
            if (not (roads_only and (b.n or b.lidar)) and getattr(_GAPS, "n", 0) == gaps
                    and all(k in self.cells or (roads_only and (k in stages or k in read)) for k in keys)):
                if len(memo) >= PLAN_SETS_MAX:
                    memo.pop(next(iter(memo)))
                memo[mk] = out
        plansetmem.shorten(memo, self.lock)
        return out

    def _pin_field(self, lat, lon, e, n, z, lift=ROAD_LIFT):
        """The second stage's change at the points (BNE_ROADSHAPE=profile, road revamp v2 P3b), or None: the joint
        profile's approach ground (roadshape._built's pins: each approach member's knots, the solve's change, today's
        height, its road's half width) as earthfast.profile_pin_field lays it over the first stage's graded heights z:
        on an approach's line its solved height exactly, tapering to nothing over T_MAX past its road's edge, a point
        at another level kept (PIN_GATE_M). PROFILE_PINS gives the pins within reach of the points (solving the bridge
        chains there on the first stage). A point's change reads only pins within that reach of it: the same heights
        whichever query asked. (The pins on the plans' own heights did not hold: where two plans blend at an approach
        the graded ground moved 0.16 m down where the solve asked 0.77 m up, Fort Pitt.)"""
        import fast
        import roadshape
        t0 = time.perf_counter()
        if e is None:
            e, n, _ = self.frame.geodetic_to_enu(lat, lon, 0.0)
        pad = PIN_TAPER_M + roadshape.PIN_HALF_MAX_M + 1.0
        try:
            pins = PROFILE_PINS(self, float(lat.min()), float(lon.min()), float(lat.max()), float(lon.max()), pad)
        except Exception as ex:
            import pools
            import revisit
            if isinstance(ex, (pools.Abandoned, revisit.StaleMiss)):    # (the build's own control flow: not a fault)
                raise
            # (graded on the first stage alone, never kept (a fault: built again on a later visit), logged at ERROR with
            # its traceback once per exception type (a bounded set, whatever the messages): a block whose pins threw
            # failed whole, and an anchor's first block with it, asked again every 6 s for ever; the server's own
            # process's missing state, a player's log 2026-11-26. Everything is caught, programming errors too: the
            # player gets a world whichever bug it is; tests see the ERROR line (assertNoLogs))
            import roadsys
            revisit.fault()
            roadsys.missed()
            sig = type(ex).__name__
            with _PIN_FAILED_LOCK:
                first = sig not in _PIN_FAILED
                _PIN_FAILED.add(sig)
            if first:
                log.error("road profile pins failed (%s: %s): graded without them, not kept", sig, ex, exc_info=True)
            return None
        t1 = time.perf_counter()
        PIN_STATS["calls"] += 1
        PIN_STATS["pins_s"] += t1 - t0      # (the chains' solves it asked included)
        if not pins:
            return None
        fast.require(562 if roadshape.ROBUST_PROFILE else roadshape.PIN_KERNEL, "profile_pin_field")
        qxy, qoff = [], [0]
        for p in pins:
            x, y, _ = self.frame.geodetic_to_enu(p[0], p[1], 0.0)
            qxy.append(np.stack([np.asarray(x, np.float64), np.asarray(y, np.float64)], axis=1))
            qoff.append(qoff[-1] + len(p[0]))
        flat = []
        if hasattr(fast._ef, "PIN_FLAT") and any(len(p) > 7 and p[7].any() for p in pins):
            flat = [np.ascontiguousarray(np.concatenate([p[7] if len(p) > 7 else np.zeros(len(p[0])) for p in pins]),
                                         np.float64)]
        hold = {}
        if hasattr(fast._ef, "PIN_HOLD") and any(len(p) > 8 for p in pins):
            hold = {"qhold": np.ascontiguousarray(np.concatenate([p[8] if len(p) > 8 else np.zeros(len(p[0]))
                                                                  for p in pins]), np.float64)}
        got = fast._ef.profile_pin_field(
            np.ascontiguousarray(np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)),
            np.ascontiguousarray(z, np.float64), np.ascontiguousarray(np.concatenate(qxy)), qoff,
            np.ascontiguousarray(np.concatenate([p[2] for p in pins]), np.float64),
            np.ascontiguousarray(np.concatenate([p[3] for p in pins]), np.float64),
            np.ascontiguousarray(np.concatenate([p[5] for p in pins]), np.float64),
            np.ascontiguousarray(np.concatenate([p[6] for p in pins]), np.float64), [float(p[4]) for p in pins],
            [PIN_TAPER_M, *PIN_GATE_M] + ([ROAD_LIFT - lift] if roadshape.ROBUST_PROFILE else
                                         [ROAD_LIFT - lift, 0.0] if flat else []), *flat, **hold)
        PIN_STATS["field_s"] += time.perf_counter() - t1
        PIN_STATS["pinned"] += 1
        return np.asarray(got, np.float64)

    def _batter_window(self, pack, x, y):
        """Slope data for the query, taken from the fully welded and trimmed set.
        Hold the most recent window per pack. A short DEM or wall read is retried."""
        import fast
        from types import SimpleNamespace

        # Nearby deck stations reuse a window. Rounding only expands the search.
        bounds = tuple(float(v) for v in (np.floor(np.min(x) / 64) * 64, np.floor(np.min(y) / 64) * 64,
                                           np.ceil(np.max(x) / 64) * 64, np.ceil(np.max(y) / 64) * 64))
        cached = getattr(pack, "_batter_window", None)
        if cached is not None and cached[0] == bounds:
            return cached[1]
        fast.require(574, "batter_window")
        rows, nb = fast._ef.batter_window(pack.a, pack.b, pack.h, pack.of, pack.nb, bounds,
                                          max(BATTER_R_MAX, T_MAX + BATTER_OLD_FADE_M, BATTER_CORE_BLEND_M))
        local = SimpleNamespace(nb=nb)
        for name in ("a", "b", "za", "zb", "h", "rh", "ba", "bb", "rk", "rid", "ab", "st", "cut", "of",
                     "probe_half", "width_delta"):
            values = getattr(pack, name, None)
            if values is not None:
                setattr(local, name, values[rows])
        if not len(rows) or self._batter_of(local):
            pack._batter_window = (bounds, local)
        return local

    def _batter_of(self, pack):
        """pack.bt: the vanilla slopes' params of a plan set's segments (batter_params) from the plans' ground (elev)
        and the buildings (widths: RoadWidths' walls, the cells within BATTER_R_MAX of each segment's core). Each
        segment's from its own samples only: a sample whose ground could not be read (BATTER_CHUNK points at a time)
        makes its segment's side today's, a stand-in cell's buildings are taken as they are, and either marks the
        request short (revisit.fault: not kept, made again). True when the set may be kept."""
        import revisit
        short = [False]
        # (a read that falls back to finite heights while it says so, a fault: Hong Kong's DEM, the lidar rule)
        f0, l0 = revisit.thread_faults(), revisit.thread_lidar_faults()

        def elev_xy(x, y):
            # (each point's own conversion: enu_to_ll_dense's grid and its exact branch follow the whole batch's extent
            # and count, so a segment's samples moved by bits with the plan set: Codex review of ff9d2c55)
            la, lo, _ = self.frame.enu_to_geodetic(x, y, 0.0)
            la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
            # (the elevation as read, elev_raw: the deck patches of self.elev come from the cells planned so far, so a
            # probe beside a deck read another ground once a neighbour was warm: Codex review of 861e550f)
            elev = getattr(self, "elev_raw", None) or self.elev
            try:
                return np.asarray(elev(la, lo), np.float64)
            except Exception as e:      # (the ground not at hand somewhere: read in chunks, the rest NaN)
                _caught(e)
                short[0] = True
            out = np.full(len(la), np.nan)
            for i in range(0, len(la), BATTER_CHUNK):
                try:
                    out[i:i + BATTER_CHUNK] = np.asarray(elev(la[i:i + BATTER_CHUNK], lo[i:i + BATTER_CHUNK]),
                                                         np.float64)
                except Exception as e:
                    _caught(e)
            return out
        # (the planner holds RoadWidths.get, a bound method: its RoadWidths' walls)
        widths = getattr(getattr(self, "widths", None), "__self__", getattr(self, "widths", None))
        rays = None
        if widths is not None and hasattr(widths, "_walls"):
            def rays(org, dirs, reach):
                return self._batter_rays(widths, org, dirs, reach, short)
        # (each segment's ground and buildings beside it read once per planner, not once per plan set: the sets of
        # neighbouring tiles share most of their segments, ~0.4 s each at Fells Point; kept only from a read with no
        # fault, BatterMemo. Not with the tunnel lids: their cells are kept from a build that read short without a
        # fault on the later reads, Codex review of 44ab3958)
        import tunnellids
        memo = None
        if not tunnellids.ON:
            with self.lock:
                token = self.__dict__.setdefault("_batter_token", next(_BATTER_TOKENS))
            memo = BatterMemo.of(token)
        info = {}
        try:
            pack.bt = batter_params(pack, elev_xy, rays, memo, info)
        except Exception as e:         # (a kernel's error: today's grading everywhere in the set, asked again)
            _caught(e)
            pack.bt = None
            short[0] = True
        if revisit.thread_faults() != f0 or revisit.thread_lidar_faults() != l0:
            short[0] = True
        if short[0]:
            if info.get("hits"):
                # (a short read: all of it again without the memo, as before it, so the ground not read is that of the
                # same chunks; the set is not kept either way)
                try:
                    pack.bt = batter_params(pack, elev_xy, rays)
                except Exception as e:
                    _caught(e)
                    pack.bt = None
            revisit.fault(here=True)
            return False
        if info.get("rows"):
            memo.add(*info["rows"])
        return True

    def _batter_rays(self, widths, org, dirs, reach, short):
        """(k,) distance from each origin (this frame) along its unit direction to the first building wall within
        reach (inf: none), over the walls of every cell the rays reach (each cell's own frame). short[0] set when a
        cell's buildings are a stand-in's."""
        out = np.full(len(org), np.inf)
        if not len(org):
            return out
        end = org + dirs * reach
        both = np.concatenate([org, end])
        la, lo, _ = self.frame.enu_to_geodetic(both[:, 0], both[:, 1], 0.0)     # (each point's own: elev_xy)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        # (each ray against the walls of every cell its own box meets within BATTER_WALL_PAD_M, decided by that ray
        # alone: a diagonal ray crossing a cell near its corner, whatever other rays share the call. The cells
        # gathered from the boxes' four corners with a wider margin than any ray's own test, so none a ray's test
        # takes is ever missing)
        k = len(org)
        la0, la1 = np.minimum(la[:k], la[k:]), np.maximum(la[:k], la[k:])
        lo0, lo1 = np.minimum(lo[:k], lo[k:]), np.maximum(lo[:k], lo[k:])
        pad = BATTER_WALL_PAD_M / 111320.0
        padlo = pad / np.maximum(0.05, dnp.cos(np.radians(np.maximum(np.abs(la0), np.abs(la1)))))
        wide = 5.0 * pad
        cla, clo = np.r_[la0, la0, la1, la1], np.r_[lo0, lo1, lo0, lo1]
        keys = sorted(mapcells.cells_near_points(cla, clo, wide, wide / max(0.05, dmath.cos(math.radians(float(
            np.max(np.abs(la))))))), key=str)
        if hasattr(widths, "prefetch"):
            widths.prefetch(keys)
        for key in keys:
            frame_c, walls = widths._walls(key)
            if getattr(walls, "stand_in", False):
                short[0] = True
            if not len(walls.segs):
                continue
            lon0, lat0, lon1, lat1 = key.bounds()
            near = ~((la1 < lat0 - pad) | (la0 > lat1 + pad) | (lo1 < lon0 - padlo) | (lo0 > lon1 + padlo))
            if not near.any():
                continue
            idx = np.nonzero(near)[0]
            e, n_, _ = frame_c.geodetic_to_enu(np.r_[la[:k][idx], la[k:][idx]], np.r_[lo[:k][idx], lo[k:][idx]], 0.0)
            e, n_ = np.asarray(e, np.float64), np.asarray(n_, np.float64)
            p0 = np.column_stack((e[:len(idx)], n_[:len(idx)]))
            d = np.column_stack((e[len(idx):], n_[len(idx):])) - p0
            ln = np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-9)
            got = _walls_rays(walls, p0, d / ln[:, None], reach)
            hit = np.isfinite(got)
            out[idx[hit]] = np.minimum(out[idx[hit]], got[hit])
        return out

    @profile_step('Road grading')
    def apply(self, lat, lon, base, lift=0.0, roads_only=False, planned_only=False, pinned=False):
        """base (the ungraded heights at the points) graded under the roads. Same shape as base.
        lift: m added under the roads (tapering with the grading's weight): the physics block and the
        road mesh use ROAD_LIFT, the visible ground tiles 0, so the road mesh lies exactly on the
        ground the tyres touch while the visible ground stays a little below it (no z-fighting;
        2026-10-11 the user saw the tyres sink into a road mesh lifted above the physics ground).
        planned_only: graded only under the cells planned already (none planned here: the AI graph's wide window, whose
        planning held a Windows PC's road processes for minutes, 2026-10-25)."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        base = np.asarray(base, np.float64)
        shape = base.shape
        if base.size == 0:
            return base
        # (roads_only, a tunnel's portal: the cells within PORTAL_REACH_M of it. A portal stands on its own road; the
        # roads of a cell further off weigh under 2 % there, and reading them planned that cell's road stage for a
        # cell that may never be visited: 2.9 CPU-s of four Fells Point cells' 13, 2026-11-12)
        reach = PORTAL_REACH_M if roads_only else None
        keys = self._keys(lat, lon, reach)
        if planned_only:
            keys = self._planned_keys(keys)
            if not keys:
                return base
        elif not roads_only:        # (all of the call's cells planned at once, as its builder looks for them)
            self._plan_missing(keys)
            for k in keys:
                self._cell_plans(k)
        groups = self._own_cells(lat.ravel(), lon.ravel(), reach) or [(keys, None)]
        if planned_only:
            have = set(keys)
            groups = [([k for k in own if k in have], idx) for own, idx in groups]
        if len(groups) == 1:
            return self._apply_cells(groups[0][0], lat, lon, base, lift, roads_only, planned_only, pinned)
        la, lo, b = lat.ravel(), lon.ravel(), base.ravel()
        out = np.empty(len(b), np.float64)
        for own, idx in groups:
            out[idx] = self._apply_cells(own, la[idx], lo[idx], b[idx], lift, roads_only, planned_only, pinned)
        return out.reshape(shape)

    def _apply_cells(self, keys, lat, lon, base, lift, roads_only, planned_only, pinned):
        """apply for points that are all graded by the plans of the cells keys (_own_cells)."""
        if not keys:
            return base
        shape = base.shape
        plans, pack = self._plan_set(keys, roads_only)
        if roads_only:
            # (roads_only, a tunnel's portal: no raceway step, below. Its smoothing was switched on by the carriageways
            # kept with the cells planned here and sampled the decked elevation without a cell's stack (the corrected
            # decks kept with those cells): a portal's height followed what was planned before, tq425)
            graded = bool(plans)
        elif racedig.ON:      # (a raceway round the points by the map cells round them, not by what was planned
            # before: Codex review of 05a15e20, the same query unsmoothed on a cold planner and smoothed on a warm one)
            graded = bool(plans) or (RACEWAY_SMOOTH_ON and bool(self._raceway_lines(lat.ravel(), lon.ravel())))
        else:
            graded = bool(plans) or (RACEWAY_SMOOTH_ON and self._has_keeps(keys))
        e = n = None
        if graded:
            e, n, _ = self.frame.geodetic_to_enu(lat.ravel(), lon.ravel(), 0.0)
            e, n = np.asarray(e), np.asarray(n)
        if DECK_GROUND_ON:      # (the ground under a deck, not the bridge the elevation holds there: DECK_GROUND_*)
            flat = base.ravel()
            # (roads_only, a tunnel's portal: its cells' corrected decks made for it, never the ones kept with the
            # cells planned here: a portal's height followed which cells were planned first, tq425)
            got = self._deck_ground(lat.ravel(), lon.ravel(), flat, e, n, keys=keys, portal=roads_only)
            if got is not flat:
                base = np.asarray(got, np.float64).reshape(shape)
        if not graded:
            return base
        batter = self._batter_window(pack, e, n) if BATTER_ON and pack.n else None
        out = grade_points(e, n, base.ravel(), pack, lift, batter) if plans else np.array(base.ravel(), np.float64, copy=True)
        race = None
        if roads_only:
            pass            # (a portal on a raceway's band: the graded ground, never the smoothed surface: above)
        elif racedig.ON:      # (the raceways by their joins where they meet, the band by its sampled line: racedig)
            band = self._raceway_band(e, n, base.ravel(), lat.ravel(), lon.ravel())
            if band is not None and len(band[0]):
                race = np.zeros(len(e), bool)
                race[band[0]] = True
                out[band[0]] = band[1]
        else:
            race = self._on_kept(e, n, keys)     # (the points' cells' roads alone: _zones_of)
            if race is not None:            # (the terrain is a racetrack's surface: GitHub #143, smoothed: #833)
                out[race] = self._raceway_ground(e[race], n[race], base.ravel()[race], keys=keys)
        # (roads_only: the roads' grading alone, the same whichever cells' tunnels are planned already: a tunnel's
        # portal was at the graded road or at the bare ground by whether its own cover was known yet)
        keep = None if roads_only else self._over_tunnels(e, n, keys)
        if keep is not None:
            # (a small change stays: a road over the tunnel lies on its own graded profile, the ground over the tunnel
            # left ungraded under it stood a few cm over the E6's lanes as patches of bare ground, GitHub #2)
            # (and a road over it that lies higher than the bare ground: only what would cut the cover down is undone;
            # a street's smoothed profile 1 m over a dip in the ground over Vienna's A23 tunnel fell back to that dip
            # in the strip over the tube, a ledge at each edge of it, 2026-11-12)
            keep &= base.ravel() - out >= OVER_TUNNEL_SMALL_M
            lid = self._clear_opens(keep, e, n, base.ravel(), pack, keys, out)
            if race is not None and racedig.ON:
                keep &= ~race       # (a racetrack over the tunnel: its surface, the tube dug under it, racedig)
            out[keep] = base.ravel()[keep] if lid is None else np.minimum(base.ravel()[keep], lid[keep])
        if pinned and PROFILE_PINS is not None and not roads_only and not planned_only:
            # (BNE_ROADSHAPE=profile, P3b: the second stage, the joint profile's approach ground: _pin_field)
            d = self._pin_field(lat.ravel(), lon.ravel(), e, n, out, lift)
            if d is not None:
                if keep is not None:
                    d[keep] = 0.0
                out = out + d
        return out.reshape(shape)

    def road_band(self, lat, lon, reach, planned_only=False):
        """(n,) bool: the points within reach m of a built road's core (rank GRADE_RANK_BUILT or more: not the dirt
        roads, tracks or railway beds) planned in the cells that grade them (_keys, planning those not yet planned;
        planned_only: only the cells planned already, as apply's: the AI graph's wide window past NAV_GRADED_M)."""
        lat = np.asarray(lat, np.float64).ravel()
        lon = np.asarray(lon, np.float64).ravel()
        out = np.zeros(lat.shape, bool)
        if not len(lat):
            return out
        keys = self._keys(lat, lon)
        if planned_only:
            keys = self._planned_keys(keys)
            if not keys:
                return out
        plans, pack = self._plan_set(keys, False)
        if not plans:
            return out
        e, n, _ = self.frame.geodetic_to_enu(lat, lon, 0.0)
        e, n = np.asarray(e, np.float64), np.asarray(n, np.float64)
        pad = reach + float(np.max(pack.h, initial=0.0)) + 1.0
        got = pack.near(e.min() - pad, n.min() - pad, e.max() + pad, n.max() + pad)
        if got is None:
            return out
        a, b, h, rk = got[0], got[1], got[4], got[7]
        keep = (np.asarray(rk) >= GRADE_RANK_BUILT) & (np.asarray(h) > 0.0)
        if not keep.any():
            return out
        import fast
        fast.require(0, "points_near_segments")
        return np.asarray(fast._ef.points_near_segments(
            np.ascontiguousarray(np.column_stack((e, n)), np.float64), np.ascontiguousarray(a[keep], np.float64),
            np.ascontiguousarray(b[keep], np.float64), np.ascontiguousarray(h[keep] + reach, np.float64)), bool)

    def open_tunnels(self, lat, lon):
        """[(lat (k,), lon (k,), Spec)] of the tunnels' open sections planned near the points: roads on the ground
        that the map calls tunnels (surface.paint_roads paints them: grass grew over the open road of Central Park's
        79th Street Transverse, 2026-10-17). The points' own cells' sections, in their keys' order: one section is in
        every cell its tunnel part reaches, each with its own copy's Spec (a road's tunnel spec is its cell's copy's:
        roads.tunnel_specs, 10 m in one cell and 8.6 m in the next at CA-1's Malibu tunnel), and the first of them was
        taken in the order the cells happened to be planned, with whatever cells other threads had planned: two
        builds of one place painted the mouth's asphalt and dirt 1.4 m apart (the tunnel corpus's Malibu S, 2026-11-26)."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        if lat.size == 0:
            return []
        keys = sorted(set(mapcells.cells_for_points(lat, lon)))
        for key in keys:
            self._cell_plans(key)
        with self.lock:
            secs = [o for key in keys for o in self.opens.get(key, ())]
        out, seen = [], set()
        for xy, spec in secs:
            k = (round(float(xy[0, 0]), 2), round(float(xy[0, 1]), 2), len(xy))
            if k in seen:
                continue
            seen.add(k)
            la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            la, lo = np.asarray(la), np.asarray(lo)
            if la.max() < lat.min() - 0.001 or la.min() > lat.max() + 0.001 or \
                    lo.max() < lon.min() - 0.0015 or lo.min() > lon.max() + 0.0015:
                continue
            out.append((la, lo, spec))
        return out

    def _zones_of(self, memo, keys):
        """With self.lock held: the zones of memo (self.covers / self.keeps: cell key -> [zone]) of the cells keys, in
        their order (keys None: of every cell planned so far). A query's own cells (apply's keys, planned by it): each
        cell holds a tunnel part / an UNGRADED road with its own copy's width (roads.tunnel_specs is its cell's copy's:
        10 m in one cell and 8.6 m in the next at CA-1's Malibu tunnel, b29a785a1), so a wider copy from a cell some
        other thread happened to plan widened the mask, by the order the cells were planned in."""
        if keys is None:
            return [z for v in memo.values() for z in v]
        return [z for k in keys for z in memo.get(k, ())]

    def _has_keeps(self, keys=None):
        """Any UNGRADED road kept by the cells keys (None: by any cell planned so far)?"""
        with self.lock:
            return bool(_Planner._zones_of(self, self.keeps, keys))

    def _raceway_cell(self, key):
        """[(xy (k, 2), band half width)]: the UNGRADED roads of map cell key as _plan_cell keeps them (placed as the
        road tiles draw them), read from the cell's roads layer whether or not it is planned; remembered per cell."""
        import revisit
        memo = self.__dict__.setdefault("_race_cells", OrderedDict())
        with self.lock:
            got = memo.get(key)
            was = self.__dict__.get("_marks", {}).get(("_race_cells", key))
        if got is not None:
            # (a read that was short or on the lidar rule stays so for every query that uses it: Codex review of
            # d40a5fcb, as the surfaces' memo)
            if was and was[0]:
                revisit.fault(here=True)
            if was and was[1]:
                revisit.fault(lidar=True)
            return got
        st = _MAKING.__dict__.setdefault("stack", [])
        with revisit.scope() as b:
            st.append(b)
            try:
                out = self._raceway_cell_read(key)
                if out is None:
                    return []
                with self.lock:
                    memo[key] = out
                    self._marks_at("_race_cells", key)
                    while len(memo) > 512:
                        memo.popitem(last=False)
            finally:
                st.pop()
        return out

    def _raceway_cell_read(self, key):
        """_raceway_cell's read (None: the cell's roads could not be read, nothing kept)."""
        try:
            feats = self.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
        except Exception as e:      # (no road data: none here this time, the result not kept anywhere)
            _caught(e)
            import revisit
            revisit.fault()
            return None
        out = []
        if feats is not None and len(feats):
            specs = roadsmod.road_specs(feats, None, self.widths)
            placement = roadsmod.placement_context([feats], None, self.widths)
            for i in range(len(feats)):
                if specs[i] is not None and specs[i].cls in UNGRADED:
                    for ring in roadsmod.ground_parts(feats, i):
                        ring = placement.ring(self.frame, feats, i, ring, specs[i])
                        e, n, _ = self.frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
                        out.append((np.stack([np.asarray(e), np.asarray(n)], axis=1),
                                    specs[i].width / 2 + UNGRADED_MARGIN_M))
        return out

    def _raceway_lines(self, lat, lon):
        """[(xy, band half width)] the raceways that can shape the points' ground (BNE_RACEWAY_DIG): those of the map
        cells within RACEWAY_REACH_M of them, and those of the cells round each of their ends (a join's node: all the
        raceways ending there, racejoin.dominance's through lines), from the cells' own roads layers, whatever this
        planner has planned or read before (Codex review of 80e9b3da: the zones were every planned cell's, so a cell
        planned since could change a point's ground)."""
        lat = np.asarray(lat, np.float64).ravel()
        lon = np.asarray(lon, np.float64).ravel()
        if not len(lat):
            return []

        def cells(la, lo, reach):
            pad = reach / 111320.0
            padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(la)))))
            ks = mapcells.cells_for_points(la, lo, pad, padlon)
            if len(ks) > SPREAD_CELLS:
                ks = mapcells.cells_near_points(la, lo, pad, padlon)
            return ks
        found = {}

        def add(keys):
            for k in sorted(keys, key=str):
                for xy, hw in self._raceway_cell(k):
                    # (a line by all of it: two branches with the same ends and vertex count are two lines, and the
                    # surface remembered for one never serves the other; Codex review of b68ade87)
                    found[("line", float(hw), np.asarray(xy, np.float64).tobytes())] = (xy, hw)
        add(cells(lat, lon, RACEWAY_REACH_M))
        if found:
            ends = np.array([p for xy, _hw in found.values() for p in (xy[0], xy[-1])], np.float64)
            la, lo, _ = self.frame.enu_to_geodetic(ends[:, 0], ends[:, 1], 0.0)
            add(cells(np.asarray(la), np.asarray(lo), RACEWAY_NODE_REACH_M))
        return sorted(found.items())

    def _raceway_zones(self, lat=None, lon=None, keys=None):
        """(zones, kept): the raceways' smoothed surfaces (raceway_surface), each line once, and per zone its (key,
        line, band half width): of the UNGRADED roads kept by the cells keys (None: by the planned cells; _zones_of),
        or (lat, lon given: BNE_RACEWAY_DIG) those that can shape the points' ground (_raceway_lines)."""
        if lat is not None:
            lines = self._raceway_lines(lat, lon)
        else:
            with self.lock:
                lines = sorted({(round(float(xy[0, 0]), 2), round(float(xy[0, 1]), 2), round(float(xy[-1, 0]), 2),
                                 round(float(xy[-1, 1]), 2), len(xy), round(float(hw), 3)): (xy, hw)
                                for xy, hw in _Planner._zones_of(self, self.keeps, keys)}.items())
        memo = self.__dict__.setdefault("_raceway_memo", OrderedDict())
        zones, kept = [], []
        for key, (xy, hw) in lines:
            with self.lock:
                got = memo.get(key)
                was = self.__dict__.get("_marks", {}).get(("_raceway_memo", key))
            if got is None:
                import revisit
                st = _MAKING.__dict__.setdefault("stack", [])
                with revisit.scope() as b:
                    st.append(b)
                    try:
                        got = raceway_surface(self.frame, self.elev, xy, hw) or ()
                        with self.lock:
                            memo[key] = got
                            self._marks_at("_raceway_memo", key)
                            while len(memo) > 256:
                                memo.popitem(last=False)
                    finally:
                        st.pop()
            elif was:
                import revisit
                if was[0]:
                    revisit.fault(here=True)
                if was[1]:
                    revisit.fault(lidar=True)
            if got:
                zones.append(got)
                kept.append((key, xy, hw))
        return zones, kept

    def _raceway_joins(self, kept):
        """raceway_dominance of the kept raceway lines (each join from its two lines alone), by their keys."""
        dk = tuple(k for k, _xy, _hw in kept)
        with self.lock:
            dmemo = self.__dict__.setdefault("_raceway_dom", OrderedDict())
            got = dmemo.get(dk)
        if got is None:
            got = raceway_dominance([(xy, hw) for _k, xy, hw in kept])
            with self.lock:
                dmemo[dk] = got
                while len(dmemo) > 64:
                    dmemo.popitem(last=False)
        return got

    def _raceway_ground(self, e, n, base, layered=False, keys=None):
        """base at the points on a raceway (_on_kept) smoothed along it (raceway_ground; RACEWAY_SMOOTH_ON).
        layered (BNE_RACEWAY_DIG): the raceways that can shape the points (_raceway_lines) laid by their joins
        (raceway_dominance, racedig.JOIN_BLEND_M): (surface, covered) then."""
        if not RACEWAY_SMOOTH_ON or self.elev is None:
            return (base, np.ones(len(base), bool)) if layered else base
        if not layered:
            zones, kept = self._raceway_zones(keys=keys)
            return raceway_ground(e, n, base, zones)
        la, lo, _ = self.frame.enu_to_geodetic(np.asarray(e, np.float64), np.asarray(n, np.float64), 0.0)
        zones, kept = self._raceway_zones(np.asarray(la), np.asarray(lo))
        return raceway_ground(e, n, base, zones, joins=self._raceway_joins(kept), blend=racedig.JOIN_BLEND_M)

    def _raceway_band(self, e, n, base, lat=None, lon=None):
        """BNE_RACEWAY_DIG: (indices, heights) of the points (e, n) on a raceway's band as the raceways lay it
        (_raceway_ground layered), or None. The band by the lines the surfaces are sampled on (each raceway's line
        every RACEWAY_STEP_M, its vertices' outsides in: the over_tunnel test by segment left a wedge out at every
        vertex, single samples left to other roads' grading, spikes of up to 2.3 m along the outside of Atlanta's
        turn 3-4, the user's report 69, 2026-11-17; Codex review of 98a65723: the band by the map's own line and the
        surface by the resampled one disagreed at corners)."""
        if not len(e):
            return None
        pts = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
        if lat is None:
            lat, lon, _ = self.frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        if not RACEWAY_SMOOTH_ON or self.elev is None:
            lines = [v for _k, v in self._raceway_lines(lat, lon)]
            if not lines:
                return None
            idx = np.flatnonzero(racedig.near(pts, lines, 1e-9))
            return (idx, np.asarray(base, np.float64)[idx]) if len(idx) else None
        zones, kept = self._raceway_zones(np.asarray(lat), np.asarray(lon))
        if not zones:
            return None
        idx = np.flatnonzero(racedig.near(pts, [(z[0], float(z[2][-1])) for z in zones], 1e-9))
        if not len(idx):
            return None
        got, cov = raceway_ground(pts[idx, 0], pts[idx, 1], np.asarray(base, np.float64)[idx], zones,
                                  joins=self._raceway_joins(kept), blend=racedig.JOIN_BLEND_M)
        return idx[cov], got[cov]

    def _on_kept(self, e, n, keys=None):
        """Which points lie on an UNGRADED road's carriageway (+ UNGRADED_MARGIN_M), or None: the roads kept by the
        cells keys (None: by every cell planned so far; _zones_of)."""
        with self.lock:
            zones = _Planner._zones_of(self, self.keeps, keys)
        if not zones or not len(e):
            return None
        return _over_lines(e, n, zones, 0.0)

    def _over_tunnels(self, e, n, keys=None):
        """Which points lie over a covered tunnel (its half width + TUNNEL_KEEP_M), or None: the tunnels of the cells
        keys (None: of every cell planned so far; _zones_of)."""
        with self.lock:
            zones = _Planner._zones_of(self, self.covers, keys)
        if not zones or not len(e):
            return None
        return _over_lines(e, n, zones, float(TUNNEL_KEEP_IN_M))

    def _clear_opens(self, keep, e, n, base, pack, keys=None, out=None):
        """keep (_over_tunnels' mask, in place) without the lanes of a road in a cut (pack's plans) beside a roofed bore:
        the strip of ground kept past that bore's road (TUNNEL_KEEP_M) stood in them as a wall before their own mouth
        (Freiburg's Schuetzenalleetunnel, 4-6 m high; GitHub #1744, #534). The streets over a tunnel and the ground
        over the roofed road itself keep theirs (earthfast openclear.rs), told by the tunnel's floor where the cover has it,
        and where the road's segment reaches over a roofed road, told by the lines alone, whatever other points are asked:
        the tunnels a segment that reaches a point can reach. A road with room under it for the tubes (ROOFED_M) keeps its whole
        grading, out (None: not known, no such road); with less, the ground kept in its lanes reaches no higher than the roof
        needs: returned per point (infinite: as high as it is), or None: nowhere."""
        if not pack.n or not keep.any():
            return None
        with self.lock:
            covers = _Planner._zones_of(self, self.covers, keys)
        import fast
        # (the points kept alone: tunnel_clear_lanes reads no other, and a block has a million)
        at = np.flatnonzero(keep)
        ee, nn = np.asarray(e, np.float64)[at], np.asarray(n, np.float64)[at]
        kept, roof, tubes = np.ones(len(at), bool), np.zeros(len(at), bool), np.zeros(len(at), bool)
        floor, foot = np.full(len(at), -np.inf), np.zeros((len(at), 2))
        under, foot_ = floor.copy(), foot.copy()        # (minus the highest floor: the lowest of them turned over)
        for xy, hw in _zones_near(covers, ee, nn):
            fast._ef.over_tunnel(roof, ee, nn, np.ascontiguousarray(xy[:, :2], np.float64),
                                 float(hw - TUNNEL_KEEP_M + OPEN_CLEAR_M), float(TUNNEL_KEEP_IN_M))
            fast._ef.over_tunnel(tubes, ee, nn, np.ascontiguousarray(xy[:, :2], np.float64),
                                 float(hw - TUNNEL_KEEP_M + TUBE_SIDE_M), 0.0)
            if xy.shape[1] > 2:
                xyz = np.array(xy, np.float64, order="C")
                fast._ef.tunnel_floor_under(floor, foot, ee, nn, xyz, float(hw))
                xyz[:, 2] *= -1.0
                fast._ef.tunnel_floor_under(under, foot_, ee, nn, xyz, float(hw))
        reach = 2.0 * (float(np.max(pack.rh)) + OPEN_CLEAR_M) + 1.0 + float(np.max(dnp.hypot(*(pack.b - pack.a).T)))
        lines = [(np.ascontiguousarray(xy if xy.shape[1] > 2 else np.c_[xy, np.full(len(xy), np.nan)], np.float64),
                  float(hw - TUNNEL_KEEP_M + OPEN_CLEAR_M)) for xy, hw in _zones_near(covers, ee, nn, reach)]
        # (a tunnel road's own tube stands round its shoulder too, which Plan.road_half leaves out: TUNNEL_EDGE_M)
        wide = np.where(pack.st & (PLAN_TUNNEL_RAMP | PLAN_TUNNEL_MOUTH), pack.h, pack.rh).astype(np.float64)
        lid = np.full(len(keep), np.inf)
        lid[at] = fast._ef.tunnel_clear_lanes(kept, ee, nn, np.asarray(base, np.float64)[at],
                                    np.full(len(at), np.nan) if out is None else np.asarray(out, np.float64)[at], roof, tubes, floor, -under, foot, foot_, pack.a,
                                    pack.b, pack.za, pack.zb, pack.rh, wide, lines, float(TUNNEL_KEEP_IN_M), float(OPEN_CLEAR_M), float(OPEN_DROP_M))
        keep[at] = kept
        return lid


def _reaching(cell, xy, reach):
    """Those of a cell's bridges (_cell_enu's, in order) whose box comes within reach of point xy. Their boxes are kept
    with the cell."""
    bridges = cell["bridges"]
    got = cell.get("_bridge_boxes")
    if got is None or len(got) != len(bridges):
        none = np.r_[np.full(2, np.inf), np.full(2, -np.inf)]
        got = np.array([np.r_[b[:, :2].min(0), b[:, :2].max(0)] if len(b) else none for b in bridges],
                       np.float64).reshape(-1, 4)
        cell["_bridge_boxes"] = got
    r = reach + 1e-3
    at = np.flatnonzero((got[:, :2] <= np.asarray(xy, np.float64)[:2] + r).all(1)
                        & (got[:, 2:] >= np.asarray(xy, np.float64)[:2] - r).all(1))
    return [bridges[i] for i in at.tolist()]


def _over_lines(e, n, zones, keep_in):
    """(k,) bool: the points (e, n) over one of zones [(xy (k, 2+), half width)], from keep_in m inside its ends
    (earthfast.over_tunnels: all of those near them in one call, without the GIL), or None when none is."""
    import fast
    fast.require(713, "over_tunnels")
    ee, nn = np.ascontiguousarray(e, np.float64), np.ascontiguousarray(n, np.float64)
    zones = _zones_near(zones, ee, nn)
    if not zones:
        return None
    mask = np.zeros(len(e), bool)
    lines = [np.asarray(xy, np.float64)[:, :2] for xy, _hw in zones]
    fast._ef.over_tunnels(mask, ee, nn, np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64),
                          np.ascontiguousarray(np.concatenate(lines)), np.array([hw for _xy, hw in zones], np.float64),
                          keep_in)
    return mask if mask.any() else None


def _zones_near(zones, e, n, reach=0.0):
    """The zones [(line (k, 2+), half width)] that can reach the points, in their order, each once: those whose box (half
    width + 1 m + reach round the line) meets the points' box. A map cell holds every tunnel part that touches it, kilometres long
    and in dozens of sections (the Fort McHenry Tunnel's four tubes at a block by the Harbor Tunnel: 54 of 56 zones), and
    every cell it touches holds the same one again: over_tunnel and tunnel_floor_under change nothing for a zone too far
    away or taken already."""
    x0, x1, y0, y1 = e.min(), e.max(), n.min(), n.max()     # (a NaN compares false: nothing is left out for it)
    out, seen = [], set()
    for xy, hw in zones:
        if not len(xy):
            continue
        r = float(hw) + 1.0 + reach
        lo, hi = xy[:, :2].min(axis=0) - r, xy[:, :2].max(axis=0) + r
        if lo[0] > x1 or hi[0] < x0 or lo[1] > y1 or hi[1] < y0:
            continue
        k = (float(hw), xy.shape, xy.tobytes())
        if k not in seen:
            seen.add(k)
            out.append((xy, hw))
    return out


def mapped_plan(p, fn):
    """Plan p with its vertices through fn (xy (n, 2) -> (n, 2): geotiles.world_xy_map); heights, widths, cuttings and
    banking as they are (geodetic, or along / across the road)."""
    q = Plan(fn(p.xy), p.z, p.half, p.abut, p.cut, p.road_half)
    q.rid, q.max_wall, q.bank = p.rid, p.max_wall, getattr(p, "bank", None)
    q.rank = getattr(p, "rank", GRADE_RANK_NONE)
    q.steep = getattr(p, "steep", False)
    q.open_tunnel = getattr(p, "open_tunnel", False)
    q.tunnel_ramp = getattr(p, "tunnel_ramp", False)
    q.tunnel_mouth = getattr(p, "tunnel_mouth", False)
    q.surface_width = getattr(p, "surface_width", False)
    set_widen(q, getattr(p, "widen", None))
    return q


REGION_BOX_MIN = 4096       # points from which planners_of tries the points' box first
REGION_BOX_PAD = 1e-9       # degrees (~0.1 mm): far over the rounding of a point's tile coordinates (~1e-13)


class PlanStore:
    """Every road plan of a process, whatever the anchor: one _Planner per planning region (geotiles.PLAN_Z), made on
    first use. mapdata, elev (lat, lon -> m at PROFILE_ZOOM, raw), widths as the Grader's; wet, dem, shared (the
    planners' settings) set after it is made, as on a Grader (which forwards them here). active False: not the
    process's store yet (activate, once it is set up: earthd.Server.late_publish)."""

    def __init__(self, mapdata, elev, widths=None, active=True, roadend_urban=None):
        self.md, self.elev, self.widths = mapdata, elev, widths
        self.roadend_urban = roadend_urban
        if active:
            self.activate()
        self.wet = None
        self.water = None
        self.tunnel_raw = None
        self.dem = None
        self.shared = None
        # delegate(cell key): has another process plan the cell (its plans come through shared), returning when it has
        # or could not; None: every cell is planned where it is asked for. The server's own process sets it
        # (earthd.Server.plan_elsewhere): a first visit's far tiles, lakes and tunnels asked it for ~20 cells' plans,
        # ~23 CPU-s on its "plans" threads under the interpreter lock its far textures and event loop need
        # (22 % of its lock-holding samples on a cold Dijon visit, 2026-11-12)
        self.delegate = None
        self.lock = threading.Lock()
        self.planners = OrderedDict()   # (rx, ry) -> _Planner, the least recently used first

    def activate(self):
        global _ACTIVE_STORE
        _ACTIVE_STORE = self

    @staticmethod
    def frame_of(region):
        """The planning frame of a region (geotiles.region_frame; a test replaying samples captured in one frame
        sets its own)."""
        import geotiles
        return geotiles.region_frame(*region)

    def planner(self, region):
        region = (int(region[0]), int(region[1]))
        with self.lock:
            got = self.planners.get(region)
            if got is None:
                got = self.planners[region] = _Planner(self.frame_of(region), self.md, self.elev, self.widths,
                                                       store=self, region=region)
                # (the regions far behind go: their plans are on disk, plancache; a drive across a continent kept
                # every cell it passed)
                while len(self.planners) > PLANNERS_KEPT:
                    self.planners.popitem(last=False)
            else:
                self.planners.move_to_end(region)
            return got

    def planner_of_cell(self, key):
        import geotiles
        return self.planner(geotiles.region_of_cell(key))

    def planners_of(self, lat, lon):
        """[(planner, index array)] of the points' regions (most calls: one)."""
        import geotiles
        lat = np.asarray(lat, np.float64).ravel()
        lon = np.asarray(lon, np.float64).ravel()
        if len(lat) > REGION_BOX_MIN and len(lat) == len(lon):
            # (a block's million points: their box, a hair wider than any rounding of a point's tile, in one region is
            # all of them in it; the tile of each point was ~40 ms, 2-3 times a block)
            la0, la1, lo0, lo1 = float(lat.min()), float(lat.max()), float(lon.min()), float(lon.max())
            if la1 - la0 < 1.0 and lo1 - lo0 < 1.0:     # (not with a NaN)
                bx, by = geotiles.region_of(np.array([la0 - REGION_BOX_PAD, la1 + REGION_BOX_PAD]),
                                            np.array([lo0 - REGION_BOX_PAD, lo1 + REGION_BOX_PAD]))
                if bx[0] == bx[1] and by[0] == by[1]:
                    return [(self.planner((int(bx[0]), int(by[0]))), None)]
        rx, ry = geotiles.region_of(lat, lon)
        rx, ry = np.atleast_1d(rx), np.atleast_1d(ry)
        if len(rx) and (rx == rx[0]).all() and (ry == ry[0]).all():
            return [(self.planner((int(rx[0]), int(ry[0]))), None)]
        out = []
        # (the regions in (rx, ry) order, as sorted tuples: np.unique's rows, not a Python set of a block's million
        # points, ~0.3 s a block across a region edge)
        for a, b in np.unique(np.stack([rx, ry], axis=1), axis=0).tolist():
            out.append((self.planner((a, b)), np.flatnonzero((rx == a) & (ry == b))))
        return out


_ACTIVE_STORE = None    # the process's PlanStore (the last made): the carriageways' deck heights (_deck_z_hook)


def _deck_z_hook(frame, lines, fids=None):
    """roads.DECK_Z_HOOK: per deck line (frame ENU (k, 2+)), its heights (frame up m) from its carriageway's profile, or
    None where it is not one's."""
    store = _ACTIVE_STORE
    if store is None:
        return None
    out = []
    for n, ln in enumerate(lines):
        fid = None if fids is None else str(fids[n])
        ln = np.asarray(ln, np.float64)[:, :2]
        la, lo, _ = frame.enu_to_geodetic(ln[:, 0], ln[:, 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        pl, _idx = store.planners_of(la[len(la) // 2:len(la) // 2 + 1], lo[len(lo) // 2:len(lo) // 2 + 1])[0]
        e, n, _ = pl.frame.geodetic_to_enu(la, lo, 0.0)
        xy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
        z = pl._cw_z_at(xy, xy, fid)
        if z is None:
            out.append(None)
            continue
        out.append(np.asarray(frame.geodetic_to_enu(la, lo, np.asarray(z, np.float64))[2], np.float64))
    return out if any(o is not None for o in out) else None


if CW_ON:
    roadsmod.DECK_Z_HOOK = _deck_z_hook


def cells_of_points(lat, lon):
    """The map cells Grader.prepare plans for the points (each planning region's _Planner._keys of its own points, in
    its order), without a store: the server's own process asks which cells a first block will wait for
    (earthd.Server.plan_first)."""
    import geotiles
    lat = np.asarray(lat, np.float64).ravel()
    lon = np.asarray(lon, np.float64).ravel()
    rx, ry = geotiles.region_of(lat, lon)
    rx, ry = np.atleast_1d(rx), np.atleast_1d(ry)
    out = []
    for a, b in sorted({(int(a), int(b)) for a, b in zip(rx, ry)}):
        m = (rx == a) & (ry == b)
        for k in _Planner._keys(lat[m], lon[m]):
            if k not in out:
                out.append(k)
    return out


def deck_patches_id(dg):
    """The identity of a cell's corrected decks ([(deck key, line, half width, rows)], _cell_deck_patches): a digest of
    their keys and arrays, kept with the cell's shared road stage (plancache stage_store)."""
    import hashlib
    h = hashlib.sha1()
    for dk, line, half, rows in dg or ():
        h.update(repr(dk).encode())
        h.update(np.ascontiguousarray(line, np.float64).tobytes())
        h.update(repr(float(half)).encode())
        h.update(np.ascontiguousarray(rows, np.float64).tobytes())
    return h.hexdigest()


_STAGE_CROWD = [0]              # road stages being made, or cells planned side by side, in this process now
_STAGE_CROWD_LOCK = threading.Lock()


PLANNERS_KEPT = 6               # planning regions a PlanStore keeps in memory (~30 km each)
MAPPED_MAX = 256                # cells' plans mapped into an anchor's world kept (Grader._cell_plans)


class Grader:
    """The road plans as one anchor frame sees them (the PlanStore's, store: shared by the process's anchors; its own
    without one). Heights (apply) are the planners', in their regions' frames: the same at a place whatever the
    anchor. Plans and outlines handed out (plans, _cell_plans) are in this frame's world."""

    def __init__(self, frame, mapdata, elev, widths=None, store=None):
        self.frame = frame
        self.store = store if store is not None else PlanStore(mapdata, elev, widths)
        self.md, self.elev, self.widths = self.store.md, self.store.elev, self.store.widths
        self.lock = threading.Lock()
        self._mapped = OrderedDict()        # cell key -> its plans in this frame

    def _set(name):
        return property(lambda self: getattr(self.store, name), lambda self, v: setattr(self.store, name, v))
    wet = _set("wet")
    water = _set("water")
    tunnel_raw = _set("tunnel_raw")
    dem = _set("dem")
    shared = _set("shared")
    del _set

    def planned(self, key):
        """True once cell key's plans exist (made, or failed recently), by any anchor of the store."""
        return self.store.planner_of_cell(key).planned(key)

    def warm(self, key):
        """Make cell key's plans now (worker threads: the lookahead ahead of the player)."""
        self.store.planner_of_cell(key)._cell_plans(key)

    def _cell_plans(self, key):
        """[(fid, Plan)] of cell key, in this frame's world (mapped from its region's frame; kept)."""
        with self.lock:
            got = self._mapped.get(key)
            if got is not None:
                self._mapped.move_to_end(key)
        pl = self.store.planner_of_cell(key)
        if got is not None:
            pl._short_read((key,))      # (the copy of plans made short of something: read so, as the plans themselves)
            return got
        plans = pl._cell_plans(key)
        with pl.lock:
            done = key in pl.cells
        import geotiles

        def m(xy):
            return geotiles.world_xy_map(pl.frame, self.frame, xy)
        got = [(fid, mapped_plan(p, m)) for fid, p in plans]
        if done:
            with self.lock:
                got = self._mapped.setdefault(key, got)
                while len(self._mapped) > MAPPED_MAX:
                    self._mapped.popitem(last=False)
        return got

    _clip_box = _Planner._clip_box          # (in this frame: self.frame only)
    _keys = staticmethod(_Planner._keys)
    _over_tunnels = _Planner._over_tunnels  # (a namespace with covers and lock: tests)
    _clear_opens = _Planner._clear_opens
    _on_kept = _Planner._on_kept
    _raceway_ground = _Planner._raceway_ground
    _raceway_zones = _Planner._raceway_zones
    _raceway_joins = _Planner._raceway_joins
    _raceway_band = _Planner._raceway_band
    _raceway_cell = _Planner._raceway_cell
    _raceway_cell_read = _Planner._raceway_cell_read
    _raceway_lines = _Planner._raceway_lines

    def plans(self, lat, lon, roads_only=False):
        """The Plans touching the points' area (each road once), in this frame's world; roads_only: not the tunnels'
        (TUNNEL_TAG). In the order of the plans' own region (as _Planner._plan_set)."""
        keys = self._keys(lat, lon)
        got = {}
        for key in keys:
            for fid_part, p in self._cell_plans(key):
                if roads_only and TUNNEL_TAG in fid_part:
                    continue
                got.setdefault((fid_part, float(p.xy[0, 0]), float(p.xy[0, 1])), p)
        return [got[k] for k in sorted(got)]

    def prepare(self, lat, lon):
        """Plan the cells the points' area needs now (several at once, _Planner._plan_missing), returning when they are:
        a block's builder starts it beside its own work (its sea floor waited on the water cells, then its grading on
        the road cells: 4 + 9 s of a fresh place's first block, one after the other, Lincoln 2026-10-30)."""
        lat = np.asarray(lat, np.float64).ravel()
        lon = np.asarray(lon, np.float64).ravel()
        for pl, idx in self.store.planners_of(lat, lon):
            keys = pl._keys(lat[idx], lon[idx])
            pl._plan_missing(keys)      # (two or more at once; one is planned here)
            for k in keys:
                pl._cell_plans(k)

    @profile_step('Road grading')
    def apply(self, lat, lon, base, lift=0.0, roads_only=False, planned_only=False, pinned=None):
        """_Planner.apply by the points' regions (the anchor plays no part). Same shape as base. pinned (None: whenever
        PROFILE_PINS is set): the plans' second stage, with the joint profile's approach pins (BNE_ROADSHAPE=profile,
        _Planner._pinned); False: the first stage alone (the bridge chains' own ground: their solve reads it)."""
        lat = np.asarray(lat, np.float64)
        lon = np.asarray(lon, np.float64)
        base = np.asarray(base, np.float64)
        if base.size == 0:
            return base
        if pinned is None:
            pinned = PROFILE_PINS is not None
        parts = self.store.planners_of(lat, lon)
        if len(parts) == 1:
            return parts[0][0].apply(lat, lon, base, lift, roads_only, planned_only, pinned)
        la, lo, b = lat.ravel(), lon.ravel(), base.ravel()
        out = np.array(b, np.float64, copy=True)
        for pl, idx in parts:
            out[idx] = pl.apply(la[idx], lo[idx], b[idx], lift, roads_only, planned_only, pinned)
        return out.reshape(base.shape)

    def road_band(self, lat, lon, reach, planned_only=False):
        """_Planner.road_band by the points' regions (n,) bool (the anchor plays no part)."""
        lat = np.asarray(lat, np.float64).ravel()
        lon = np.asarray(lon, np.float64).ravel()
        out = np.zeros(lat.shape, bool)
        for pl, idx in self.store.planners_of(lat, lon):
            if idx is None:
                return pl.road_band(lat, lon, reach, planned_only)
            out[idx] = pl.road_band(lat[idx], lon[idx], reach, planned_only)
        return out

    def deck_ground(self, lat, lon, base):
        """base at the points with the bridges the elevation holds under mapped decks taken out (DECK_GROUND_*), from
        the decks and corrections the planners have made already (no reads, nothing planned: the far tiles past the
        graded levels, DeckGroundDem). Same shape as base."""
        base = np.asarray(base, np.float64)
        if not DECK_GROUND_ON or base.size == 0:
            return base
        la = np.asarray(lat, np.float64).ravel()
        lo = np.asarray(lon, np.float64).ravel()
        b = base.ravel()
        out = b
        for pl, idx in self.store.planners_of(la, lo):
            zb = b if idx is None else b[idx]
            pla, plo = (la, lo) if idx is None else (la[idx], lo[idx])
            keys = pl._planned_keys(pl._keys(pla, plo))
            if not keys:
                continue
            for k in keys:              # (a neighbouring region's: its kept corrections read in)
                pl._cell_plans(k)
            got = pl._deck_ground(pla, plo, zb, keys=keys)
            if got is zb:
                continue
            if out is b:
                out = np.array(b, np.float64, copy=True)
            if idx is None:
                out[:] = got
            else:
                out[idx] = got
        return out.reshape(base.shape)

    def open_tunnels(self, lat, lon):
        """_Planner.open_tunnels by the points' regions: [(lat (k,), lon (k,), Spec)], each section once."""
        lat = np.asarray(lat, np.float64).ravel()
        lon = np.asarray(lon, np.float64).ravel()
        if lat.size == 0:
            return []
        out, seen = [], set()
        for pl, idx in self.store.planners_of(lat, lon):
            for la, lo, spec in pl.open_tunnels(lat if idx is None else lat[idx], lon if idx is None else lon[idx]):
                k = (round(float(la[0]), 7), round(float(lo[0]), 7), len(la))
                if k not in seen:
                    seen.add(k)
                    out.append((la, lo, spec))
        return out


def trim_plan(p, box):
    """The pieces of Plan p within box (x0, y0, x1, y1), or a convex polygon (k, 2): cut at its edges (earthfast.clip_segments), heights and
    cuttings with them; an end not at p's own end leads onto no bridge. [Plan]."""
    import fast
    xy = np.ascontiguousarray(np.asarray(p.xy, np.float64)[:, :2])
    if len(xy) < 2:
        return [p]
    if np.ndim(box) == 2:               # a convex polygon (a cell's quad: _Planner._clip_quad)
        fast.require(104, "clip_segments_convex")
        t = np.asarray(fast._ef.clip_segments_convex(xy, np.ascontiguousarray(box, np.float64)))
    else:
        fast.require(44, "clip_segments")
        t = np.asarray(fast._ef.clip_segments(xy, tuple(float(v) for v in box)))
    ok = np.isfinite(t[:, 0])
    if ok.all() and (t[:, 0] == 0.0).all() and (t[:, 1] == 1.0).all():
        return [p]
    out, i, n = [], 0, len(ok)
    while i < n:
        if not ok[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and ok[j + 1] and t[j, 1] == 1.0 and t[j + 1, 0] == 0.0:
            j += 1
        t0, t1 = t[i, 0], t[j, 1]
        a = xy[i] + (xy[i + 1] - xy[i]) * t0
        b = xy[j] + (xy[j + 1] - xy[j]) * t1
        za = p.z[i] + (p.z[i + 1] - p.z[i]) * t0
        zb = p.z[j] + (p.z[j + 1] - p.z[j]) * t1
        pxy = np.vstack([a, xy[i + 1:j + 1], b])
        pz = np.r_[za, p.z[i + 1:j + 1], zb]
        pb = getattr(p, "bank", None)
        if pb is not None:
            pb = np.r_[pb[i] + (pb[i + 1] - pb[i]) * t0, pb[i + 1:j + 1], pb[j] + (pb[j + 1] - pb[j]) * t1]
        pw = getattr(p, "widen", None)
        if pw is not None:
            pw = np.r_[pw[i] + (pw[i + 1] - pw[i]) * t0, pw[i + 1:j + 1], pw[j] + (pw[j + 1] - pw[j]) * t1]
        if dnp.hypot(*(pxy[-1] - pxy[0])) > 1e-6 or len(pxy) > 2:
            q = Plan(pxy, pz, p.half, (p.abut[0] and i == 0 and t0 == 0.0, p.abut[1] and j == n - 1 and t1 == 1.0),
                     None if p.cut is None else np.asarray(p.cut)[i:j + 1].copy(), p.road_half)
            q.rid = getattr(p, "rid", -1)
            q.max_wall = getattr(p, "max_wall", WALL_MAX_H_M)
            q.rank = getattr(p, "rank", GRADE_RANK_NONE)
            q.bank = pb
            q.steep = getattr(p, "steep", False)
            q.open_tunnel = getattr(p, "open_tunnel", False)
            q.tunnel_ramp = getattr(p, "tunnel_ramp", False)
            q.tunnel_mouth = getattr(p, "tunnel_mouth", False)
            q.surface_width = getattr(p, "surface_width", False)
            set_widen(q, pw)
            out.append(q)
        i = j + 1
    return out


def road_id(fid):
    """A stable integer id of a map feature (grade_points: a road never gives way to itself, though each map cell
    plans its own stretch of it: the Stelvio Pass's hairpins sank under their own other stretches, 2026-10-21)."""
    import zlib
    return zlib.crc32(str(fid).encode()) & 0x7FFFFFFF


DUPE_XY_M = 0.05             # consecutive plan vertices this close are one vertex (a repeated OSM node, a trim
                            # cut at a vertex, a junction snap moved an end centimetres to its junction): a centimetre
                            # segment with metres of height divides by its length downstream (seen as a 430 m spike
                            # and a pit beside it from 1.5 cm for 5.8 m)


def rail_plan(fid, xy, z):
    """The Plan of a railway's bed line (railways.grade_plans' fid, xy (k, 2), z (k,)): the ground flat to the bed
    GRADE_HALF_M either side of the track, its carriageway (grade_points' rh: what never gives way) the ballast's top.
    Past the ballast the band gives way to another road's carriageway at another level, as a road's verge does: the
    whole band its own, it blended into the approach of a short bridge over it whose abutment stood inside the band, and
    the deck end, which takes that ground, sat 2.5-3.4 m under the road going on from it (GitHub #909, the A11 over the
    Gramzower Museumsbahn)."""
    p = Plan(xy, z, railwaysmod.GRADE_HALF_M, road_half=railwaysmod.BALLAST_TOP_M)
    p.rid = road_id(RAIL_TAG + fid)
    return p


def deck_ground_abut_taper(line, s, others, fade=None, joint=None, boxes=None):
    """(m,) factors of a deck's ground correction at its stations' arcs s (DECK_GROUND_*): 0 at an end no other deck
    goes on from (others: their lines (k, 2+); an abutment: no line within DECK_GROUND_JOINT_M of the point
    DECK_GROUND_JOINT_M + 2 m on past the end), rising smoothly to 1 over DECK_GROUND_ABUT_M into the deck; 1 all along
    between two joints. (Another copy of the same deck, or a twin carriageway's beside it, does not go on.) boxes: the
    others' (_line_boxes) when the caller has them: only those that near the point are measured. Pure."""
    fade = DECK_GROUND_ABUT_M if fade is None else fade
    joint = DECK_GROUND_JOINT_M if joint is None else joint
    s = np.asarray(s, np.float64)
    out = np.ones(len(s))
    line = np.asarray(line, np.float64)[:, :2]
    seg = dnp.hypot(*np.diff(line, axis=0).T)
    if fade <= 0 or len(line) < 2 or not (seg > 1e-9).any():
        return out
    length = float(seg.sum())
    k0, k1 = int(np.argmax(seg > 1e-9)), len(seg) - 1 - int(np.argmax(seg[::-1] > 1e-9))
    for end, out_dir, d in ((line[0], (line[0] - line[k0 + 1]) / seg[k0], s),
                            (line[-1], (line[-1] - line[k1]) / seg[k1], length - s)):
        probe = end + out_dir * (joint + 2.0)
        free = True
        # (SLACK 1 mm: past any rounding of a distance)
        for o in others if boxes is None else [others[i] for i in np.flatnonzero(
                _boxes_meet(boxes, probe - joint - 1e-3, probe + joint + 1e-3)).tolist()]:
            o = np.asarray(o, np.float64)[:, :2]
            if len(o) < 2:
                continue
            a0, a1 = o[:-1], o[1:]
            ab = a1 - a0
            t = np.clip(((probe - a0) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
            if float(dnp.hypot(*(a0 + t[:, None] * ab - probe).T).min()) < joint:
                free = False
                break
        if free:
            x = np.clip(d / fade, 0.0, 1.0)
            out *= x * x * (3.0 - 2.0 * x)
    return out


def _ground_at(frame, elev, xy):
    xy = np.asarray(xy, np.float64)[:, :2]
    la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], np.zeros(len(xy)))
    return np.asarray(elev(np.asarray(la, np.float64), np.asarray(lo, np.float64)), np.float64).reshape(len(xy))


def seam_pack(frame, elev, beside):
    """RAIL_SEAM_NATURAL: the grader's DEM under the roads' points as railroadseam packs them (_packed(beside)[0]), once a
    cell; None without a road of 2 points or more."""
    import railroadseam
    got = railroadseam._packed(beside)
    return None if got is None else _ground_at(frame, elev, got[0])


def seam_on_ground(frame, elev, xy, z, beside, rdem, decks=None):
    """RAIL_SEAM_NATURAL: railroadseam.couple of the bed z (n,) on xy (n, 2) beside the roads beside with the ground's own
    slope between them allowed (railroadseam.couple_ground; rdem: seam_pack(beside)): a road up the hillside beside the
    track asks nothing of the bed, a road graded off its ground still moves it as before; a road the track crosses on a
    bridge is still told by its own height; the crossings at grade (railways.seam_lowered) as before. decks: the roads'
    ends on bridges (railroadseam.couple). Pure given elev."""
    import railroadseam
    import railways
    lowered = railways.seam_lowered(xy, z, beside)
    if rdem is None:
        return railroadseam.couple(xy, z, railways.GRADE_HALF_M, beside, lowered, railways.SEAM_LOWER_M, decks)
    return railroadseam.couple_ground(xy, z, _ground_at(frame, elev, xy), railways.GRADE_HALF_M, beside, rdem,
                                      lowered, railways.SEAM_LOWER_M, decks)


def rail_yield_pieces(xy, z, roads_, half):
    """[(xy (k, 2), z (k,))]: the pieces of a rail bed line (xy, bed heights z) outside every road of roads_ ([(xy, z,
    carriageway half width)]) it meets at grade (its bed within railways.CROSSING_DZ of the road's plan): the stretches
    on a carriageway (+ RAIL_YIELD_PAD_M) cut out and RAIL_YIELD_PAD_M + half (the bed plan's core round its cut end)
    further along the line (RAIL_YIELD_ON). A track beside a road, or in a motorway's median, keeps its bed. The line as
    it is ([(xy, z)]) when it meets none. Pure."""
    import railways
    xy = np.asarray(xy, np.float64)[:, :2]
    z = np.asarray(z, np.float64)
    if not RAIL_YIELD_ON or not roads_ or len(xy) < 2:
        return [(xy, z)]
    reach = RAIL_YIELD_PAD_M - railways.CROSSING_PAD_M
    lo, hi = xy.min(0) - 30.0, xy.max(0) + 30.0
    crossers = []
    lines, box = railways._seam_boxes(roads_)       # (the roads near the line by their boxes, all at once)
    for k in np.flatnonzero(~((box[:, 2] < lo[0]) | (box[:, 3] < lo[1]) | (box[:, 0] > hi[0])
                              | (box[:, 1] > hi[1]))).tolist():
        _rxy, rz, rh = roads_[k]
        r = lines[k]
        crossers.append((r, float(rh) + reach, np.asarray(rz, np.float64)[:len(r)]))
    if not crossers:
        return [(xy, z)]
    pts, s = resample(xy, RAIL_YIELD_STEP_M)
    s0 = railways._arc(xy)
    zz = dnp.interp(s, s0, z)
    blk = railways._blocked(pts, zz, crossers)
    if not blk.any():
        return [(xy, z)]
    grow = half + RAIL_YIELD_PAD_M       # (along the line past the carriageway: the cut piece's round end clears it)
    import fast
    fast.require(302, "grow_along")     # (one pass along the line: was every point against every cut one)
    blk = np.asarray(fast._ef.grow_along(np.ascontiguousarray(s, np.float64), np.ascontiguousarray(blk, bool),
                                         float(grow + 1e-9)), bool)
    out = []
    keep = ~blk
    idx = np.flatnonzero(np.diff(np.concatenate([[0], keep.astype(np.int8), [0]])))
    for a, b in zip(idx[::2], idx[1::2]):
        if b - a >= 2:
            out.append((pts[a:b].copy(), zz[a:b].copy()))
    return out


def merge_plan_set(plans):
    """A plan set's merge as _Planner._plan_set makes it, in one Rust call (planset::plan_merge, one reading of the
    plans): weld_continuations (WELD_ON; a failure logged, the plans left as they were), trim_side_mouths
    (TRIM_SIDE_MOUTHS_ON), each with the plans' own ranks, on plans (a plain [Plan], in place); returns PlanPack(plans)."""
    import fast
    fast.require(560, "plan_merge")     # (217: the trimmed plans' banks / widens; 283: the plans' flags, _plan_flags)
    f64 = np.float64
    xy, off, z = _plan_lines(plans)
    wds = [getattr(p, "widen", None) for p in plans]
    rids = [getattr(p, "rid", -1) for p in plans]
    got = fast._ef.plan_merge(
        xy, off, z, *_per_plan([getattr(p, "bank", None) for p in plans]), *_per_plan(wds),
        np.array([p.half for p in plans], f64), np.array([getattr(p, "road_half", p.half) for p in plans], f64),
        np.array([r if r is not None and r >= 0 else -1 for r in rids], np.int64), _plan_ranks(plans, None),
        np.array([getattr(p, "abut", (False, False)) for p in plans], bool).reshape(-1, 2),
        _plan_flags(plans), np.array([p.bbox for p in plans], f64).reshape(-1, 4),
        *_per_plan([getattr(p, "cut", None) for p in plans], 6),
        np.array([float(np.max(w)) if w is not None and len(w) else 0.0 for w in wds], f64), bool(WELD_ON),
        bool(TRIM_SIDE_MOUTHS_ON), float(CHAIN_JOIN_M), float(WELD_MAX_STEP_M), float(WELD_TAPER_M),
        float(JUNCTION_REACH_M), float(TRIM_RAMP_M), float(DUPE_XY_M), -dmath.cos(math.radians(CONT_TURN_DEG)),
        float(CONT_JOIN_M), -dmath.cos(math.radians(LINK_TURN_DEG)), float(ABUT_NEAR_M), float(T_MAX),
        int(LEG_RID_SHIFT), float(roadsmod.MOUNTAIN_SPAN_M), float(roadsmod.MOUNTAIN_TURN_DEG))
    if got["weld_err"] is not None:
        log.debug("grading: welded plan set: %s", got["weld_err"])
    wz = got["wz"]
    for i in np.flatnonzero(got["welded"]).tolist():
        plans[i] = _replan(plans[i], plans[i].xy, wz[off[i]:off[i + 1]].copy(), cut=True)
    txy, tz, toff = got["txy"], got["tz"], got["toff"]
    for r, (i, e) in enumerate(zip(got["trimmed"], got["ends"])):
        p = plans[i]
        abut = list(p.abut)
        abut[e] = False
        q = _replan(p, txy[toff[r]:toff[r + 1]].copy(), tz[toff[r]:toff[r + 1]].copy(), abut=tuple(abut))
        q.bank = got["tbank"][r]            # (its bank and widen cut with its line: planset::trim_vals)
        set_widen(q, got["twiden"][r])
        plans[i] = q
    pack = PlanPack.__new__(PlanPack)
    pack.__dict__.update(got["pack"])
    return pack


PLAN_STEEP, PLAN_OPEN_TUNNEL, PLAN_SURFACE_WIDTH, PLAN_TUNNEL_RAMP = 1, 2, 4, 8   # (earthfast gradebins' flags)
PLAN_TUNNEL_MOUTH = 16


def _plan_flags(plans):
    """(plans,) uint8: each plan's flags as grade_points reads them (PlanPack's st): PLAN_STEEP a pass road's
    (Plan.steep), PLAN_OPEN_TUNNEL a tunnel's open section (Plan.open_tunnel: a lower-ranked road crossing it takes the
    side ease onto it, whatever the class gap), PLAN_TUNNEL_RAMP any open section (Plan.tunnel_ramp: a road well over
    its lanes gives way there, and one along it keeps its own lanes level), PLAN_TUNNEL_MOUTH a tunnel's floor at a mouth (Plan.tunnel_mouth: round it a road a
    level over a higher-ranked road takes no side ease onto that road's ground)."""
    return np.array([(PLAN_STEEP if getattr(p, "steep", False) else 0)
                     | (PLAN_OPEN_TUNNEL if getattr(p, "open_tunnel", False) else 0)
                     | (PLAN_TUNNEL_RAMP if getattr(p, "tunnel_ramp", False) else 0)
                     | (PLAN_TUNNEL_MOUTH if getattr(p, "tunnel_mouth", False) else 0)
                     | (PLAN_SURFACE_WIDTH if getattr(p, "surface_width", False) else 0) for p in plans], np.uint8)


def _per_plan(vs, width=None):
    """(values, offsets (plans + 1,), has (plans,)): the arrays vs (None: none) one after another, each as long as it
    is (rows of width values when width)."""
    f64 = np.float64
    has = np.array([v is not None for v in vs], bool)
    arrs = [np.asarray(v, f64).reshape(-1) if width is None else np.asarray(v, f64).reshape(-1, width)
            for v in vs if v is not None]
    o = np.zeros(len(vs) + 1, np.int64)
    if len(vs):
        it = iter(arrs)
        np.cumsum([len(next(it)) if h else 0 for h in has], out=o[1:])
    empty = np.zeros(0) if width is None else np.zeros((0, width))
    return np.ascontiguousarray(np.concatenate(arrs) if arrs else empty, f64), o, has


class PlanPack:
    """Plans (a list, in grade_points' order) as grade_points takes them: every segment's arrays concatenated once, with
    each plan's box; a call keeps the segments of the plans whose boxes meet its points', in the same order (built per
    call, the plans' Python loop cost a Canton tile set ~1 s, 2026-10-25). Built in Rust (native/earthfast planset.rs;
    ~21 CPU-s of a cold teleport to Santa Fe NM in numpy, 2026-11-11):
    - each plan without its zero-length segments (DUPE_XY_M: a run of duplicates keeps the last height, a junction
      snap's); plans under 2 vertices left out;
    - a road planned in pieces (an OSM way cut at a junction, or a road renamed at a point) is one road in the blend:
      two of its pieces whose ends meet and which carry straight on through that point (outward directions within
      CONT_TURN_DEG of opposite, the heights they meet at within CONT_JOIN_M) share one id, so an equal-ranked
      continuation never turns the higher road's own hard hold off (a primary's short piece between two junctions let
      the side roads pull its painted edge down 0.4-0.8 m). A true equal-ranked junction (a crossing, a T's stem, a
      fork whose branches meet at another level) keeps its pieces apart;
    - a pass road's legs between its hairpins' apexes (roads.hairpin_apex_rows) count as roads of their own (rid + leg
      << LEG_RID_SHIFT): the one leg's ground gives way over the other's carriageway at another level as another
      road's does, not the same road's own (a 30 cm step across a hairpin's narrow middle, the Stelvio, 2026-11-01);
    - a plan's end where another plan's end lies and the road carries straight on (LINK_TURN_DEG) goes on (lk: bit 0
      its plan goes on before the segment, bit 1 after it, grade_points' EXTRAP_M);
    - per segment near a bridge abutment (ab, abd): the distance along its road back to a start abutment and on to an
      end abutment within ABUT_NEAR_M, NaN if none, through the plans it goes on into too (the piece a map cell's edge
      cut a few metres short of an abutment; Codex's review of PR #920, GitHub #909): the ground past the abutment
      falls away at ABUT_UNDER_GRADE (grade_points);
    - a plan widened in places (Plan.widen): each segment by the more of its ends', with width_delta for welded outlines.
    Its arrays: a, b (segments, 2), za, zb, ba, bb, h, rh, rid, rk, ab, abd (segments, 2), cut (segments, 6), st, lk;
    box (plans, 4); of: each segment's plan; s0 (plans + 1,): each plan's first segment; nb (segments, 2): each
    segment end's continuation (-1 none, else 2 k + j: segment k's end j lies there; its own plan's next segment, or at
    a plan's end the only plan it goes on into, as lk), batter.rs's end caps'."""

    def __init__(self, plans):
        import fast
        fast.require(560, "plan_pack")     # (283: the plans' flags, _plan_flags)
        f64 = np.float64
        xy, off, z = _plan_lines(plans)
        rids = [getattr(p, "rid", -1) for p in plans]
        got = fast._ef.plan_pack(
            xy, off, z, *_per_plan([getattr(p, "bank", None) for p in plans]),
            *_per_plan([getattr(p, "widen", None) for p in plans]), np.array([p.half for p in plans], f64),
            np.array([getattr(p, "road_half", p.half) for p in plans], f64),
            np.array([r if r is not None and r >= 0 else -1 for r in rids], np.int64),
            np.array([int(getattr(p, "rank", GRADE_RANK_NONE)) for p in plans], np.int64),
            np.array([getattr(p, "abut", (False, False)) for p in plans], bool).reshape(-1, 2),
            _plan_flags(plans), np.array([p.bbox for p in plans], f64).reshape(-1, 4),
            *_per_plan([getattr(p, "cut", None) for p in plans], 6), float(DUPE_XY_M),
            -dmath.cos(math.radians(CONT_TURN_DEG)), float(CONT_JOIN_M), -dmath.cos(math.radians(LINK_TURN_DEG)),
            float(ABUT_NEAR_M), float(T_MAX), int(LEG_RID_SHIFT), float(roadsmod.MOUNTAIN_SPAN_M),
            float(roadsmod.MOUNTAIN_TURN_DEG))
        self.__dict__.update(got)

    def seg_keep(self, x0, y0, x1, y1):
        """(segments,) uint8: 1 for the segments of the plans whose boxes meet (x0, y0, x1, y1) (near's, without
        copying the arrays), or None when none do."""
        if not self.n:
            return None
        bx = self.box
        keep = ~((bx[:, 2] < x0) | (bx[:, 0] > x1) | (bx[:, 3] < y0) | (bx[:, 1] > y1))
        if not keep.any():
            return None
        return np.ascontiguousarray(keep[self.of]).view(np.uint8)

    def near(self, x0, y0, x1, y1):
        """The segment arrays of the plans whose boxes meet (x0, y0, x1, y1), or None."""
        if not self.n:
            return None
        import fast
        got = fast._ef.plan_pack_near(self.box, self.s0, float(x0), float(y0), float(x1), float(y1), self.a, self.b,
                                      self.za, self.zb, self.h, self.rh, self.rid, self.rk, self.ab, self.cut,
                                      self.ba, self.bb, self.st, self.lk, self.abd)
        if got is True:
            return self.a, self.b, self.za, self.zb, self.h, self.rh, self.rid, self.rk, self.ab, self.cut, self.ba, \
                self.bb, self.st, self.lk, self.abd
        return got


def grade_points(px, py, base, plans, lift=0.0, batter=None):
    """base at the points (px, py) graded under the plans (see the module doc; a list or a PlanPack of them), by the
    Rust loop (native/earthfast grade_points: a Python loop per segment was the server's largest CPU cost while driving,
    2026-10-12). Pure."""
    px = np.asarray(px, np.float64)
    py = np.asarray(py, np.float64)
    base = np.asarray(base, np.float64)
    out = base.copy()
    if not len(px):
        return out
    pack = plans if isinstance(plans, PlanPack) else PlanPack(plans)
    slopes = pack if batter is None else batter
    bt = getattr(slopes, "bt", None) if BATTER_ON else None
    if bt is None or not len(pack.h):
        return _grade_points_today(px, py, base, pack, lift, out)
    import fast
    # (batter.rs: the vanilla slopes, every segment within its reach; 503: the corridors' heights v and today's weight w
    # apart, so today's grading is made only at the points whose weight is not 0, the cores and the sides that keep
    # it: each point's today's height is its own whatever other points a call holds, gradebins)
    # (522: a corridor loosened behind an end its plan does not carry it on past, batter.rs cap_loosen; 531: each end's
    # continuation from the pack (nb: its own plan's next segment, the one plan it goes on into), not inferred from the
    # pack's order and coincident points)
    fast.require(560, "batter_apply_vw")
    f64 = np.float64
    v, w = fast._ef.batter_apply_vw(
        np.ascontiguousarray(px, f64), np.ascontiguousarray(py, f64), np.ascontiguousarray(base, f64),
        slopes.a, slopes.b, slopes.za, slopes.zb, slopes.h, slopes.rh, slopes.ba, slopes.bb, bt[0], bt[1], bt[2], slopes.nb,
        (float(BATTER_L0_M), float(BATTER_CREST_M), float(BATTER_STRIP_LO), float(BATTER_STRIP_UP),
         float(BATTER_CLOSE_T), float(BATTER_CLOSE_K), float(BATTER_SMOOTH_K), float(BATTER_CORE_BLEND_M),
         float(T_MAX), float(BATTER_OLD_FADE_M), float(lift), float(BATTER_BIN_M)), getattr(slopes, "width_delta", None))
    out = v
    need = w > 0.0
    sub = np.flatnonzero(need)
    if len(sub):
        # (today's over these points as over the whole call: the plans chosen by the whole call's box, and the points
        # that make the call's bounds along (gradebins pairs segments and points by bucket squares from the bounds'
        # corner and leaves out the segments past them; it reads the plans it is given beyond each point's reach too, a
        # far cutting's NaN base rule): Codex review of a5814cb3)
        box = (px.min(), py.min(), px.max(), py.max())
        take = need.copy()
        for c in (px, py):
            if not np.isnan(c).all():
                take[np.nanargmin(c)] = take[np.nanargmax(c)] = True
        idx = np.flatnonzero(take)
        got = _grade_points_today(px[idx], py[idx], base[idx], pack, lift, base[idx].copy(), box)
        g0 = np.ascontiguousarray(np.asarray(got, f64)[need[idx]])
        # (batter::combine: v + w (g0 - v), today's alone at 1: batter_apply's own arithmetic, a NaN's bits too)
        out[sub] = fast._ef.batter_combine(np.ascontiguousarray(v[sub]), np.ascontiguousarray(w[sub]), g0)
    return out


_BATTER_TOKENS = itertools.count(1)       # (each planner's own: BatterMemo's rows of it)


class BatterMemo:
    """The vanilla slopes' reads beside each segment (batter_params: the natural ground at its probes, the distance to
    the first building each side), by the planner (its token: its frame, its ground, its buildings) and the segment's
    a, b and h to the bit; one store for the process. Kept in numpy arrays (~150 bytes a segment), the oldest let go
    past CAP segments, dropped whole by the worker's memory shed (budget.register_shed); a lookup takes the exact rows
    only (a hash's match checked against the whole key: anything else is read again). BatterMemo.of(token): the view
    a planner looks up and adds through."""
    CAP = 196608            # segments (~30 MB): a dense town's plan set holds 50-110 thousand
    _all = None
    _all_lock = threading.Lock()

    def __init__(self):
        self.lock = threading.Lock()
        self.keys = np.zeros((0, 6), np.uint64)
        self.vals = np.zeros((0, 0))
        self.hs = np.zeros(0, np.uint64)        # (the keys' hashes, sorted) ...
        self.pos = np.zeros(0, np.int64)        # (... and their rows)

    class _View:
        def __init__(self, memo, token):
            self.memo, self.token = memo, np.uint64(token)

        def _k(self, keys):
            return np.column_stack((np.full(len(keys), self.token, np.uint64), keys))

        def find(self, keys):
            return self.memo.find(self._k(keys))

        def add(self, keys, vals):
            self.memo.add(self._k(keys), vals)

    @classmethod
    def of(cls, token):
        """The process's store as the planner of this token sees it (find / add by keys_of's rows)."""
        with cls._all_lock:
            if cls._all is None:
                cls._all = cls()
                try:
                    import budget
                    budget.register_shed(cls._all.clear)
                except Exception as e:      # (no budget module: the cap alone)
                    _caught(e)
            return cls._View(cls._all, token)

    @staticmethod
    def keys_of(a, b, h):
        """(n, 5) uint64: each segment's a, b, h as bits."""
        f64 = np.float64
        return np.ascontiguousarray(np.column_stack((np.asarray(a, f64)[:, :2], np.asarray(b, f64)[:, :2],
                                                     np.asarray(h, f64)))).view(np.uint64)

    @staticmethod
    def _hash(keys):
        hv = np.full(len(keys), 0xCBF29CE484222325, np.uint64)
        with np.errstate(over="ignore"):
            for c in range(keys.shape[1]):
                hv ^= keys[:, c]
                hv *= np.uint64(0x100000001B3)
                hv ^= hv >> np.uint64(29)
        return hv

    def find(self, keys):
        """(hit (n,) bool, the hits' values (hits, w)) of rows keys (n, 6: token, then keys_of's)."""
        with self.lock:
            ks, vs, hs, pos = self.keys, self.vals, self.hs, self.pos
        n = len(keys)
        if not len(hs) or not n:
            return np.zeros(n, bool), vs[:0]
        hv = self._hash(keys)
        i = np.minimum(np.searchsorted(hs, hv), len(hs) - 1)
        row = pos[i]
        hit = (hs[i] == hv) & np.all(ks[row] == keys, axis=1)
        return hit, vs[row[hit]]

    def add(self, keys, vals):
        """Remember the rows keys (n, 6) -> vals (n, w): new arrays of the rows kept alone (no slice of a larger
        buffer held)."""
        if not len(keys):
            return
        with self.lock:
            if self.vals.ndim != 2 or self.vals.shape[1] != vals.shape[1]:
                self.keys, self.vals = self.keys[:0], np.zeros((0, vals.shape[1]))
            new = min(len(keys), self.CAP)
            old = min(len(self.keys), self.CAP - new)
            ks = np.concatenate([self.keys[len(self.keys) - old:], keys[len(keys) - new:]])
            vs = np.concatenate([self.vals[len(self.vals) - old:], vals[len(vals) - new:]])
            hv = self._hash(ks)
            order = np.argsort(hv, kind="stable")
            self.keys, self.vals, self.hs, self.pos = ks, vs, hv[order], order

    def clear(self):
        with self.lock:
            self.keys, self.vals = self.keys[:0].copy(), np.zeros((0, 0))
            self.hs, self.pos = self.hs[:0].copy(), self.pos[:0].copy()


def batter_params(pack, elev_xy, walls_rays=None, memo=None, info=None):
    """(m, r, fl) of the vanilla slopes (BATTER_ON) for a PlanPack's segments (batter.rs: each side's batter slope and
    reach past its core at the segment's ends, (segments, 4): left, right at a, then at b; its flags, (segments, 2)):
    the natural ground elev_xy(x, y) at BATTER_OFFS past each side's
    core edge, and the distance from that edge to the first building along it (walls_rays(origins (k, 2), dirs (k, 2),
    reach) -> (k,) distances, NaN or inf: none; None: no buildings known). A pure function of the segments, the ground
    and the buildings: the same for a segment in every plan set. memo: a BatterMemo of segments read before (their
    natural ground and buildings taken from it); info (a dict): "hits", the segments taken from the memo, and "rows",
    the segments read here and their values, for the caller to add to the memo once it knows the reads were sound."""
    import fast
    fast.require(497, "batter_params")
    f64 = np.float64
    offs = np.asarray(BATTER_OFFS, f64)
    ns = len(pack.h)
    k2 = 2 * len(offs)
    nat = np.empty((ns, k2))
    bld = np.full((ns, 2), np.inf)
    todo = np.arange(ns)
    keys = None
    probe_half = getattr(pack, "probe_half", pack.h)
    if memo is not None and ns:
        # (a segment's probes and rays are a pure function of its a, b and h: batter_probes; their reads each point's
        # and ray's own, the same in any batch)
        keys = BatterMemo.keys_of(pack.a, pack.b, probe_half)
        hit, vals = memo.find(keys)
        if info is not None:
            info["hits"] = int(hit.sum())
        if hit.any():
            nat[hit] = vals[:, :k2]
            bld[hit] = vals[:, k2:]
        todo = np.flatnonzero(~hit)
    if len(todo):
        a_t, b_t, h_t = (np.ascontiguousarray(pack.a[todo], f64), np.ascontiguousarray(pack.b[todo], f64),
                         np.ascontiguousarray(probe_half[todo], f64))
        pts, org, dirs = fast._ef.batter_probes(a_t, b_t, h_t, offs)
        nat[todo] = np.asarray(elev_xy(pts[:, 0], pts[:, 1]), f64).reshape(len(todo), k2)
        if walls_rays is not None:
            got = np.asarray(walls_rays(org, dirs, float(BATTER_R_MAX + BATTER_BLD_GAP_M + 1.0)), f64)
            bld[todo] = np.where(np.isfinite(got), got, np.inf).reshape(len(todo), 2)
        if info is not None and keys is not None and walls_rays is not None:
            info["rows"] = (keys[todo], np.concatenate([nat[todo], bld[todo]], axis=1))
    nat = nat.ravel()
    bld = bld.ravel()
    prm = np.array([BATTER_L0_M, BATTER_CREST_M, BATTER_STRIP_LO, BATTER_STRIP_UP, BATTER_RURAL, BATTER_URBAN,
                    BATTER_STEEP, BATTER_M_MAX, BATTER_R_MAX, BATTER_R_PAD, BATTER_URBAN_M, BATTER_BLD_GAP_M,
                    BATTER_DM, BATTER_DR, BATTER_GAP_N, BATTER_RUN_N, BATTER_FIT_K, BATTER_FIT_ADD, BATTER_DIL_N], f64)
    return fast._ef.batter_params(pack.za, pack.zb, pack.rk, pack.rid, pack.ab, pack.st, pack.cut,
                                  np.ascontiguousarray(pack.of, np.int64), np.ascontiguousarray(nat, f64),
                                  np.ascontiguousarray(bld, f64), offs, list(prm))


def _walls_rays(walls, p, d, reach):
    """roadwidth.Walls.rays by the Rust loop (earthfast walls_rays: the same intersections ray by ray; the numpy one
    was 1.1 s of a Fells Point plan set's 1.5): (k,) distance along each unit d from p to the first wall, NaN: none."""
    import fast
    import roadwidth
    fast.require(497, "walls_rays")
    f64 = np.float64
    if not len(p) or not len(walls.keys):
        return np.full(len(p), np.nan)
    f32 = walls.segs.dtype == np.float32
    fn = fast._ef.walls_rays32 if f32 else fast._ef.walls_rays
    return np.asarray(fn(np.ascontiguousarray(p, f64), np.ascontiguousarray(d, f64),
                         np.ascontiguousarray(walls.keys, np.int64), np.ascontiguousarray(walls.first, np.int64),
                         np.ascontiguousarray(walls.counts, np.int64), np.ascontiguousarray(walls.seg_of, np.int64),
                         np.ascontiguousarray(walls.segs, np.float32 if f32 else f64), float(roadwidth.BUCKET),
                         float(reach)), f64)


def _grade_points_today(px, py, base, pack, lift, out, box=None):
    """grade_points without the vanilla slopes (gradebins.rs). box: the (x0, y0, x1, y1) the plans are chosen by (their
    boxes meeting it; default the points'): a call's subset graded as the whole call grades it."""
    import fast
    f64 = np.float64
    x0, y0, x1, y1 = (px.min(), py.min(), px.max(), py.max()) if box is None else box
    if GRADE_BINNED_ON:
        keep = pack.seg_keep(x0, y0, x1, y1)
        if keep is None:
            return out
        fast.require(560, "grade_points_binned")    # (gradebins.rs)
        return fast._ef.grade_points_binned(
            np.ascontiguousarray(px, f64), np.ascontiguousarray(py, f64), np.ascontiguousarray(base, f64), pack.a,
            pack.b, pack.za, pack.zb, pack.h, pack.rh, pack.rid, pack.rk, pack.ab, pack.cut, pack.ba, pack.bb, pack.st,
            pack.lk, float(EXTRAP_M), float(lift), float(SLOPE_RUN), float(T_MIN), float(T_MAX), float(STEEP_RUN),
            float(STEEP_T_MIN), float(BLEND_R), float(BUCKET), float(WALL_CUT_M), float(WALL_T_M), float(WALL_FLAT_M),
            float(WALL_AHEAD_M), bool(SEP_ON), float(SEP_FROM_M), float(SEP_FULL_M), float(CORE_FADE_M),
            float(SIDE_FADE_M), float(SHARP_STEP_M), float(YIELD_RAMP_M), float(RANK_SIDE_FADE_M),
            float(RANK_HEIGHT_FADE_M), float(ABUT_UNDER_GRADE), np.ascontiguousarray(pack.abd, f64), keep,
            float(GRADE_BIN_M), getattr(pack, "width_delta", None))
    # every segment of the plans near the points: ends, end heights, reach (core half width + T_MAX)
    got = pack.near(x0, y0, x1, y1)
    if got is None:
        return out
    A, B, ZA, ZB, H, RH, RID, RK, AB, CUT, BA, BB, ST, LK, ABD = got
    delta = getattr(pack, "width_delta", None)
    if delta is not None and len(A) != len(delta):
        delta = delta[pack.seg_keep(x0, y0, x1, y1).astype(bool)]
    fast.require(560, "grade_points")        # (the Rust loop: native/earthfast; its segments' links: 125, yield_ramp: 126,
                                             # legs blend over each other's bands: 133, a pass road's core
                                             # given way to whole: 134, no carriageway past an abutment end: 169,
                                             # a lower road over a higher one's core, easing onto it: 181)
    return fast._ef.grade_points(np.ascontiguousarray(px, f64), np.ascontiguousarray(py, f64),
                                 np.ascontiguousarray(base, f64), A, B, ZA, ZB, H, RH, RID, RK, AB, CUT, BA, BB, ST, LK,
                                 float(EXTRAP_M), float(lift), float(SLOPE_RUN), float(T_MIN), float(T_MAX), float(STEEP_RUN),
                                 float(STEEP_T_MIN), float(BLEND_R), float(BUCKET),
                                 float(WALL_CUT_M), float(WALL_T_M), float(WALL_FLAT_M), float(WALL_AHEAD_M),
                                 bool(SEP_ON), float(SEP_FROM_M), float(SEP_FULL_M), float(CORE_FADE_M),
                                 float(SIDE_FADE_M), float(SHARP_STEP_M), float(YIELD_RAMP_M), float(RANK_SIDE_FADE_M),
                                 float(RANK_HEIGHT_FADE_M), float(ABUT_UNDER_GRADE),
                                 np.ascontiguousarray(ABD, f64), delta)


class _DeckPack(tuple):
    """_Planner._pack_of's arrays; reach: each deck's box out to where it changes nothing (made at its first use)."""
    reach = None


def _deck_reach(ln, half, r):
    """[min e, min n, max e, max n] past which a corrected deck (line ln (k, 2), stations r (m, 6)) changes nothing: the box
    of its line from the station before the first with a weight to the one after the last (a viaduct of 2 km corrected
    over one pier stretch was measured at every point under all of it), out to its feet, the
    blend and the end. A point whose nearest place on the line is a bend of turn t lies up to 1 / cos t times as far off
    as its distance across it says (deckground.rs' project), so the feet are taken that much further out, and a line
    with a sharp bend (60 degrees) keeps its whole box. Pure."""
    if not len(ln):
        return np.inf, np.inf, -np.inf, -np.inf
    o = float(half) + max(0.0, float(r[:, 3:5].max()) if len(r) else 0.0) + DECK_GROUND_BLEND_M
    end = DECK_GROUND_END_M + 1.0
    lo, hi = ln.min(0) - (o + end), ln.max(0) + (o + end)
    on = np.flatnonzero(r[:, 5] > 0.0)
    if len(r) < 2 or len(ln) < 2:
        return *lo, *hi
    if not len(on):
        return np.inf, np.inf, -np.inf, -np.inf
    d = np.diff(ln, axis=0)
    sl = np.sqrt((d * d).sum(1))
    if not float(sl.min()) > 1e-6:      # (a repeated point: at an end, project takes no point as past that end)
        return *lo, *hi
    u = d / sl[:, None]
    c = float((u[1:] * u[:-1]).sum(1).min()) if len(u) > 1 else 1.0
    if not c > 0.5:
        return *lo, *hi
    s = np.r_[0.0, np.cumsum(sl)]
    # (the first and last stations' own weights hold on to the line's ends)
    s0 = float(r[on[0] - 1, 0]) - 0.01 if on[0] > 0 else 0.0
    s1 = float(r[on[-1] + 1, 0]) + 0.01 if on[-1] < len(r) - 1 else float(s[-1])
    a = min(max(int(np.searchsorted(s, s0, "right")) - 1, 0), len(s) - 2)
    b = min(int(np.searchsorted(s, s1, "left")), len(s) - 1)
    # (the ends' points on the line, the whole vertices between them)
    q = np.concatenate([[_at_arc(ln, s, a, s0)], ln[a + 1:b], [_at_arc(ln, s, max(b - 1, 0), s1)]])
    o = o / c + end
    return *np.maximum(lo, q.min(0) - o), *np.minimum(hi, q.max(0) + o)


def _at_arc(ln, s, k, at):
    """The point at arc at of line ln's segment k (s: its vertices' arcs), held to the segment."""
    w = s[k + 1] - s[k]
    t = min(max((at - s[k]) / w, 0.0), 1.0) if w > 0.0 else 0.0
    return ln[k] + t * (ln[k + 1] - ln[k])


def _decks_reaching(pack, e, n):
    """pack's (off, xy, half, soff, rows) of only the decks whose box meets the points' (e, n), in their order, or None
    without any: earthfast's deck_ground_apply passes over the others anyway, but it builds each deck's table first,
    and a tunnel's portals ask point by point (each point rebuilt every deck of central Yokohama, 2026-12-23)."""
    _box, off, xy, half, soff, rows = pack
    if len(half) < 2 or not len(e):
        return pack[1:]
    e0, e1, n0, n1 = float(np.min(e)), float(np.max(e)), float(np.min(n)), float(np.max(n))
    if not (math.isfinite(e0 + e1) and math.isfinite(n0 + n1)):
        return pack[1:]
    bx = getattr(pack, "reach", None)
    if bx is None:
        bx = np.array([_deck_reach(xy[off[i]:off[i + 1]], float(half[i]), rows[soff[i]:soff[i + 1]])
                       for i in range(len(half))], np.float64).reshape(-1, 4)
        if isinstance(pack, _DeckPack):
            pack.reach = bx
    at = np.flatnonzero((bx[:, 0] <= e1) & (bx[:, 2] >= e0) & (bx[:, 1] <= n1) & (bx[:, 3] >= n0)).tolist()
    if not at:
        return None
    if len(at) == len(half):
        return pack[1:]
    return (np.r_[0, np.cumsum([off[i + 1] - off[i] for i in at])].astype(np.int64),
            np.ascontiguousarray(np.concatenate([xy[off[i]:off[i + 1]] for i in at]), np.float64), half[at],
            np.r_[0, np.cumsum([soff[i + 1] - soff[i] for i in at])].astype(np.int64),
            np.ascontiguousarray(np.concatenate([rows[soff[i]:soff[i + 1]] for i in at]), np.float64))


def _line_boxes(lines):
    """(n, 4): each line's (k >= 1, 2+) [min e, min n, max e, max n]."""
    if not lines:
        return np.zeros((0, 4), np.float64)
    pts = np.concatenate([np.asarray(ln, np.float64)[:, :2] for ln in lines])
    st = np.r_[0, np.cumsum([len(ln) for ln in lines])[:-1]]
    return np.concatenate([np.minimum.reduceat(pts, st, axis=0), np.maximum.reduceat(pts, st, axis=0)], axis=1)


HOLD_STRIDE = 16        # _boxes_hold: every so many points asked first


def _boxes_hold(boxes, e, n, r):
    """(k,) bool: which boxes (k, 4), r m wider all round, hold at least one of the points (e, n) (m,). A few of the
    points first: most boxes hold one of those (not every point against every box). Pure."""
    def holds(b, e, n):
        return ((e[None, :] >= b[:, :1] - r) & (e[None, :] <= b[:, 2:3] + r) & (n[None, :] >= b[:, 1:2] - r)
                & (n[None, :] <= b[:, 3:4] + r)).any(axis=1)
    if len(e) < 4 * HOLD_STRIDE:
        return holds(boxes, e, n)
    out = holds(boxes, e[::HOLD_STRIDE], n[::HOLD_STRIDE])
    left = np.flatnonzero(~out)
    if len(left):
        out[left] = holds(boxes[left], e, n)
    return out


def _boxes_meet(boxes, lo, hi):
    """(n,) bool: boxes (n, 4) (_line_boxes) not wholly below lo (2,) nor above hi (2,) on either axis: the lines whose
    `not ((line.max(0) < lo).any() or (line.min(0) > hi).any())`."""
    return ~((boxes[:, 2] < lo[0]) | (boxes[:, 3] < lo[1]) | (boxes[:, 0] > hi[0]) | (boxes[:, 1] > hi[1]))


def bridge_chain(line, all_bridges):
    """The bridge parts joined to line through their ends (within 0.75 m), line itself excluded. Pure."""
    import fast
    fast.require(194, "plan_bridge_chain")      # (planends.rs: the frontier search over the parts' ends)
    line = np.asarray(line, np.float64)[:, :2]
    return [np.asarray(all_bridges[k], np.float64)[:, :2]
            for k in fast._ef.plan_bridge_chain(_f64_lines(all_bridges), line, 0.75)]


def _f64_lines(lines):
    """lines as float64 arrays (the native kernels' argument; the planner's are already)."""
    return [b if isinstance(b, np.ndarray) and b.dtype == np.float64 and b.ndim == 2 else
            np.asarray(b, np.float64).reshape(len(b), -1) for b in lines]


def _forks(parts):
    """Do three or more ends of these bridge parts meet in one point (earthfast bridge_forks; not its stubs under
    UNDER_STUB_M, too short to span a road, as _lower_underpasses leaves them out)?"""
    return _bridge_ends().bridge_forks(_f64_lines(parts), 0.75, UNDER_STUB_M)


def bridge_chain_ends_free(line, all_bridges, xy):
    """Whether the end of bridge line nearest xy is an abutment: no other bridge part ends within 0.75 m. Pure."""
    import fast
    fast.require(194, "plan_bridges_joined")
    line = np.asarray(line, np.float64)
    end = line[0, :2] if dnp.hypot(*(line[0, :2] - xy[:2])) <= dnp.hypot(*(line[-1, :2] - xy[:2])) else line[-1, :2]
    return not fast._ef.plan_bridges_joined(_f64_lines(all_bridges), line, end[None], 0.75, False)[0]


def _line_key(line):
    """A line's key whatever cell's copy it is (_end_lift_calc): its ends to 0.1 m and its points."""
    return deck_key(line, 0.0)


def deck_key(line, half):
    """A deck's key (DECK_GROUND_*: each deck once, whatever cell's copy): its ends, points and half width."""
    line = np.asarray(line, np.float64)
    return (round(float(line[0, 0]), 1), round(float(line[0, 1]), 1), round(float(line[-1, 0]), 1),
            round(float(line[-1, 1]), 1), len(line), round(float(half), 2))


def ground_under_deck(deck, half, crossings, z_at):
    """m: the ground of each road crossing under a deck (deck (k, 2), half width half), read as the road's own plan reads
    it (deck_capped): at most the straight line between its ground UNDER_DECK_SIDE_M past the deck's sides, along the
    road's line there. crossings: [(point xy (2,), the road's line (m, 2))]. An elevation that keeps the deck (a lidar
    model's or a national one's) has the deck's own height on the crossing itself: read there, the A-334's motorway
    stood 7 m over its cut under the overpasses at Albox and the abutments were raised 8 m to clear it, the links
    lifted with them along the mainline (GitHub #1077). Never higher than the crossing's own ground. Pure given z_at."""
    deck = np.asarray(deck, np.float64)[:, :2]
    if not crossings:
        return np.zeros(0)
    reach = UNDER_DECK_MAX_M + UNDER_DECK_SIDE_M + 2 * PROFILE_STEP
    offs = np.arange(-reach, reach + 1e-6, PROFILE_STEP)
    mid = int(np.argmin(np.abs(offs)))
    rows = []
    for pt, gl in crossings:
        gl = np.asarray(gl, np.float64)[:, :2]
        a, b = gl[:-1], gl[1:]
        ab = b - a
        t = np.clip(((pt - a) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
        k = int(np.argmin(dnp.hypot(*(a + t[:, None] * ab - pt).T)))
        tan = ab[k] / max(float(dnp.hypot(*ab[k])), 1e-9)
        rows.append(np.asarray(pt, np.float64)[None] + offs[:, None] * tan[None])  # (straight along the road there)
    pts = np.concatenate(rows)
    z = np.asarray(z_at(pts), np.float64).reshape(len(crossings), len(offs))
    out = np.empty(len(crossings))
    one = _Decks([(deck, half)])        # (its box and segments made once for all its crossings)
    for i, r in enumerate(rows):
        out[i] = float(np.asarray(deck_capped(r, z[i], one), np.float64)[mid])
    return np.minimum(out, z[:, mid])


def bridge_lifts(line, all_bridges, ground_lines, z_at, chain=None, rail_lines=(), under_z=None, half=None,
                 limits=(), classes=None):
    """[(end xy (2,), lift m)] of a bridge part (line (k, 2) ENU m): at each of its ends that no other bridge part
    continues from (an abutment), how far the ground there must be raised for the deck to clear every road crossing
    under it (roads.DECK_ROAD_CLEAR + APPROACH_MARGIN_M over the road, full height within APPROACH_FLAT_M of the end,
    then falling at roads.DECK_GRADE), within [APPROACH_MIN_LIFT, APPROACH_MAX_LIFT]. Roads crossing within
    APPROACH_MIN_CROSS_M of either end meet it at grade and do not count; railways (rail_lines) always count (a track
    never meets a road deck at grade: the deck ended 3 m past one at Vitebsk, GitHub #324). z_at(xy (n, 2)) -> ground
    m; under_z(xy (n, 2)) -> m, when given: the heights of the roads under at their crossings instead of z_at there
    (_Planner._under_trusted). half: the deck's half width, the road under's ground then read beside the deck
    (ground_under_deck) where under_z is not given; None: on the crossing itself. limits: the height limits [(xy (k, 2),
    m)] of the roads (roads.road_sign_at): a road under with one asks its limit under the girders (roads.signed_road_clear)
    instead. classes: per ground line its road class (roads.LEVEL_SPACING: each crossing asks the clearance of its own
    road's class, roads.crossing_clear, a railway's for a railway: the target BridgeProfiles._solve and the dip under it
    ask at that crossing); None: roads.deck_road_clear's unknown. Pure given z_at and under_z."""
    per = roadsmod.LEVEL_SPACING and classes is not None

    def cls_of(g):
        return classes[g] if per and g < len(classes) else None

    def tagged(ln, gls, boxes):
        """roads._crossings([ln], gls), each with its ground line's index after it when per (fast_crossing_ground).
        boxes: gls' (_line_boxes)."""
        at = met(ln, boxes)
        sub = [gls[i] for i in at]
        got = roadsmod._crossings([ln], sub)
        return [c + (at[g],) for c, g in zip(got, roadsmod.fast_crossing_ground([ln], sub))] if per and got else got

    def met(ln, boxes):
        """The lines (their boxes) whose box meets ln's, in order: the crossing kernel's own first test, made here so
        that it is not handed every road round a long chain of decks once a part."""
        return np.flatnonzero(_boxes_meet(boxes, ln.min(0), ln.max(0))).tolist() if len(ln) else []

    def by_line(ln, gls, boxes):
        """[(index, crossings)] of the lines gls that cross under ln (roads._crossings_by), in order."""
        at = met(ln, boxes)
        return [(i, cs) for i, cs in zip(at, roadsmod._crossings_by([ln], [gls[i] for i in at])) if cs]
    zu_at = z_at if under_z is None else under_z
    line = np.asarray(line, np.float64)[:, :2]
    if len(line) < 2:
        return []
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
    # (a short part, or one no road crosses under, still raises its free end for the roads under the rest of its chain:
    # the deck carried a few metres onto the road joined at its end (roads._skew_decks) left that end unraised and the
    # whole deck ~4.5 m low over BR-343 at Teresina, GitHub #306)
    if s[-1] < 2 * APPROACH_MIN_CROSS_M and not chain:
        return []
    ground_lines = list(ground_lines)
    gends = np.array([[g[0][:2], g[-1][:2]] for g in ground_lines], np.float64).reshape(-1, 2) if ground_lines \
        else np.zeros((0, 2))
    rail_lines = [ln for ln in rail_lines if len(ln)]
    gbox, rbox = _line_boxes(ground_lines), _line_boxes(rail_lines)

    def off_joint(cs, sp):
        if not JOINT_ROADS_ON or not len(gends):
            return cs
        return [c for c in cs if min(float(c[1]), sp - float(c[1])) > JOINT_TOL_M
                or float(dnp.hypot(*(gends - c[2]).T).min()) > JOINT_TOL_M]
    by = by_line(line, ground_lines, gbox) if half is not None and under_z is None else None
    if by is not None:
        by = [(g, off_joint(cs, s[-1])) for g, cs in by]
    cr = [c for _g, cs in by for c in cs] if by is not None else off_joint(tagged(line, ground_lines, gbox), s[-1])
    # (per: each road crossing's class, by its ground line)
    ccls = ([cls_of(g) for g, cs in by for _c in cs] if by is not None else [cls_of(c[3]) for c in cr]) \
        if per else []
    nr = len(cr)
    if rail_lines:
        cr = cr + roadsmod._crossings([line], [rail_lines[i] for i in met(line, rbox)])
    if not cr and not chain:
        return []
    zu = zu_at(np.array([c[2] for c in cr], np.float64).reshape(-1, 2)) if cr else np.zeros(0)
    if by is not None and nr:
        zu = np.asarray(zu, np.float64).copy()
        zu[:nr] = ground_under_deck(line, half, [(c[2], ground_lines[g]) for g, cs in by for c in cs], z_at)
    arcs = np.array([c[1] for c in cr], np.float64)
    import fast
    fast.require(194, "plan_bridges_joined")
    bl = _f64_lines(all_bridges)

    def joined_ends(own):
        """(first, last): does another bridge part (not own) have an end within 0.75 m of own's first / last point."""
        own = np.asarray(own, np.float64)[:, :2]
        a, b = fast._ef.plan_bridges_joined(bl, own, np.ascontiguousarray(own[[0, -1]]), 0.75, True)
        return bool(a), bool(b)
    joined = joined_ends(line)
    # (not a junction at an abutment; at a joint with the chain's next part the crossing is mid-bridge: Commerce
    # Street's bridge over I-95 in Springfield VA, split 2 m from where the motorway passes under, GitHub #138)
    rail = np.arange(len(cr)) >= nr
    under = ((arcs >= APPROACH_MIN_CROSS_M) | joined[0]) & ((arcs <= s[-1] - APPROACH_MIN_CROSS_M) | joined[1]) | rail
    # a road crossing a deck within roads.AT_GRADE_REACH_M of a free abutment that the deck cannot get
    # roads.AT_GRADE_M over is a junction at grade, the rule roads.deck_profile_once and deck_curve already
    # have: the deck leaves that road's height there, so it asks no clearance under it. A track meeting a
    # deck's mapped end (a node the two ways share) came under an end skewed onto its junction, and the
    # approach fill rose the road 8 m over its own ground to clear it
    dend = np.minimum(arcs, s[-1] - arcs)
    free_end = np.where(dend == arcs, not joined[0], not joined[1])
    ends_z = np.asarray(z_at(np.array([line[0], line[-1]], np.float64)), np.float64).reshape(-1)
    junction = (~rail) & free_end & (dend <= roadsmod.AT_GRADE_REACH_M) & \
        (float(np.min(ends_z)) + roadsmod.DECK_MAX_GRADE * dend < zu + roadsmod.AT_GRADE_M)
    under &= ~junction
    if per:
        ccls = [k for k, u in zip(ccls + [None] * (len(cr) - nr), under) if u]
    zu, arcs, rail = zu[under], arcs[under], rail[under]
    pts = np.array([c[2] for c in cr], np.float64)[under].reshape(-1, 2)
    # (the crossings under the rest of its chain, by their distance from the abutment: Overture splits a bridge where
    # other ways meet it, and the road under it may pass under the next part, GitHub #138)
    # (a road meeting a part's free end is a junction at grade there, as for the line itself: the trunk's own next
    # carriageway at the far abutment of its chain counted as a road under it and raised a residential bridge joined
    # to the chain 9.7 m, the trunk deck climbing 10 m in 20 m to it, US-24 near Buena Vista CO, 2026-10-27)
    more, more_z, more_rail = [], [], []
    for part in (chain or ()):
        part = np.asarray(part, np.float64)[:, :2]
        sp = float(dnp.hypot(*np.diff(part, axis=0).T).sum())
        pj = joined_ends(part)
        if by is not None:
            got = [(c, ground_lines[g], g) for g, cs in by_line(part, ground_lines, gbox) for c in off_joint(cs, sp)]
        else:
            got = [(c, None, c[3] if per else None) for c in off_joint(tagged(part, ground_lines, gbox), sp)]
        got = [(c, gl, g) for c, gl, g in got if (float(c[1]) >= APPROACH_MIN_CROSS_M or pj[0])
               and (float(c[1]) <= sp - APPROACH_MIN_CROSS_M or pj[1])]
        if per:
            ccls += [cls_of(g) for _c, _gl, g in got]
        if by is not None and got:
            zg = ground_under_deck(part, half, [(c[2], gl) for c, gl, _g in got], z_at)
        else:
            zg = zu_at(np.array([c[2] for c, _gl, _g in got], np.float64).reshape(-1, 2)) if got else np.zeros(0)
        more += [np.asarray(c[2], np.float64) for c, _gl, _g in got]
        more_z += [float(v) for v in np.asarray(zg, np.float64).reshape(-1)]
        more_rail += [False] * len(got)
        rl = roadsmod._crossings([part], [rail_lines[i] for i in met(part, rbox)]) if rail_lines else ()
        if rl:
            more += [np.asarray(c[2], np.float64) for c in rl]
            more_z += [float(v) for v in np.asarray(zu_at(np.array([c[2] for c in rl], np.float64)), np.float64).reshape(-1)]
            more_rail += [True] * len(rl)
            if per:
                ccls += [None] * len(rl)
    # (the railways under the chain's other parts: their own clearance under LEVEL_SPACING; rail itself, which every
    # part's crossing counts as a road in, stays as it was for the reach rules)
    rail_cl = np.r_[rail, np.asarray(more_rail, bool)] if more else rail
    if more:
        mp = np.array(more, np.float64)
        zu = np.r_[zu, np.asarray(more_z, np.float64)]
        pts = np.r_[pts, mp]
        rail = np.r_[rail, np.zeros(len(mp), bool)]
    if not len(zu):
        return []
    out = []
    for (end, at), jn in zip(((line[0], 0.0), (line[-1], s[-1])), joined):
        if jn:
            continue
        d = np.r_[np.abs(arcs - at), dnp.hypot(*(pts[len(arcs):] - end).T)] if more else np.abs(arcs - at)
        far = (d >= APPROACH_MIN_CROSS_M) | rail     # (a road meeting the abutment itself: a junction at grade)
        if not far.any():
            continue
        d, zu_e = d[far], zu[far]
        depth = roadsmod.deck_depth(roadsmod.geom_span([line] + list(chain or ())))
        if per:
            # (each crossing its own road's clearance, a railway's for a railway)
            clear = np.array([roadsmod.deck_road_clear(depth, ["rail"]) if r else float(roadsmod.crossing_clear(depth, k))
                              for r, k in zip(rail_cl[far], np.array(ccls, object)[far])], np.float64)
        else:
            clear = np.full(len(zu_e), roadsmod.deck_road_clear(depth))
        if limits:
            # (LEVEL_SPACING with the classes: the chain's other parts' railways keep their flag here too, a road sign
            # near one never lowering its 6.0 m; otherwise as before)
            rmask = rail_cl if per else rail
            for n, (p, r) in enumerate(zip(pts[far], rmask[far])):
                h = None if r else roadsmod.road_sign_at(limits, p)
                if h is not None:
                    clear[n] = float(roadsmod.signed_road_clear(h, depth))
        need = zu_e + clear + APPROACH_MARGIN_M - roadsmod.DECK_GRADE * np.maximum(d - APPROACH_FLAT_M, 0.0)
        lift = float(need.max() - z_at(end[None])[0])
        if lift >= APPROACH_MIN_LIFT:
            out.append((np.asarray(end, np.float64), min(lift, APPROACH_MAX_LIFT)))
    return out


class _Decks(list):
    """deck_capped's decks [(line (k, 2), half width)] with box (n, 4): each line's x0, y0, x1, y1; and flat(): every
    line's segments, made once (deck_capped tests every near deck's at once)."""

    def __init__(self, decks):
        super().__init__(decks)
        self.box = np.array([(*np.asarray(ln, np.float64)[:, :2].min(0), *np.asarray(ln, np.float64)[:, :2].max(0))
                             for ln, _h in self], np.float64).reshape(-1, 4)

    def flat(self):
        """Every line's segments in one: (off (n + 1,): line k's rows off[k]..off[k + 1] (none without a segment),
        starts (m, 2), vectors (m, 2), lengths (m,), each line's half width (n,)), made once (deck_capped's native
        test: each line's own differences and np.hypot, elementwise)."""
        got = getattr(self, "_flat", None)
        if got is None:
            lines = [np.asarray(ln, np.float64)[:, :2] for ln, _h in self]
            have = [b for b in lines if len(b) >= 2]
            off = np.r_[0, np.cumsum([max(len(b) - 1, 0) for b in lines])].astype(np.int64)
            if have:
                pts = np.concatenate(have)
                d = np.diff(pts, axis=0)
                keep = np.ones(len(d), bool)
                keep[np.cumsum([len(b) for b in have])[:-1] - 1] = False      # (from one line's end to the next)
                q, s = np.ascontiguousarray(pts[:-1][keep]), np.ascontiguousarray(d[keep])
                lb = dnp.hypot(*s.T)
            else:
                q, s, lb = np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0)
            got = self._flat = (off, q, s, lb, np.array([float(h) for _ln, h in self], np.float64))
        return got


def deck_capped(pts, z, decks, near=(0.0, 0.0)):
    """z (n,), the ground at points pts (n, 2) along a road in order, capped where decks [(line (k, 2), half width)]
    cross over it (UNDER_DECK_*): from UNDER_DECK_SIDE_M past the deck's sides, at most the straight line between the
    ground there. A crossing within APPROACH_MIN_CROSS_M of a deck's end is a junction at grade and is left. near: m
    from the line's start and end that lie on the slope of the abutment it leads onto: a deck's side there takes the
    ground across the deck where that is higher (GitHub #1599). Returns z itself when nothing is capped. Pure. (native underdeck.rs: every near deck's segments against the road's in one
    call; numpy per road part was ~half of plan_roads on a dense tile, 2026-11-08)"""
    if not decks or len(pts) < 2:
        return z
    pts = np.ascontiguousarray(np.asarray(pts, np.float64)[:, :2])
    test_box = isinstance(decks, _Decks)    # (every deck's box at once)
    if not test_box:                        # (a plain list: each deck's own test, the near ones' segments made here)
        lo_p, hi_p = pts.min(0) - UNDER_DECK_MAX_M, pts.max(0) + UNDER_DECK_MAX_M
        lines = [(np.asarray(ln, np.float64)[:, :2], h) for ln, h in decks]
        decks = _Decks([(ln, h) for ln, h in lines
                        if len(ln) >= 2 and not ((ln.max(0) < lo_p).any() or (ln.min(0) > hi_p).any())])
        if not len(decks):
            return z
    r = np.diff(pts, axis=0)
    la = dnp.hypot(*r.T)
    import fast
    code, out = fast.deck_capped(pts, z, la, decks.box, test_box, decks.flat(), UNDER_DECK_MAX_M,
                                 UNDER_DECK_SIDE_M, APPROACH_MIN_CROSS_M, near)
    return z if code == 0 else np.asarray(z, np.float64) if code == 1 else out


def gap_line(zb):
    """FAST_GAP: (a, b, reach) of a landing: the straight grade z = a + b d of the ground read straight back into the
    road from a deck end (zb: every PROFILE_STEP m from it, FAST_GAP_FAR_M long), fitted from ABUT_NEAR_M on without the
    samples lying FAST_GAP_LOW_M or more under it (the elevation's opening, refitted FAST_GAP_FITS times); reach: m from
    the end it holds (ABUT_NEAR_M, or as far as the opening goes on past it). None when nothing lies ABUT_MIN_M under
    it within reach (no opening: nothing to fill) or too little ground was read. A function of the landing alone. Pure."""
    zb = np.asarray(zb, np.float64)
    db = np.arange(len(zb)) * PROFILE_STEP
    use = (db >= ABUT_NEAR_M) & (db <= FAST_GAP_FAR_M) & np.isfinite(zb)
    if use.sum() < 4:
        return None
    for _ in range(FAST_GAP_FITS):
        b, a = dnp.polyfit(db[use], zb[use], 1)
        low = (db >= ABUT_NEAR_M) & np.isfinite(zb) & (zb < a + b * db - FAST_GAP_LOW_M)
        keep = use & ~low
        if keep.sum() < 4 or np.array_equal(keep, use):
            break
        use = keep
    b, a = dnp.polyfit(db[use], zb[use], 1)
    low = np.isfinite(zb) & (zb < a + b * db - FAST_GAP_LOW_M)
    out_of = np.flatnonzero((db >= ABUT_NEAR_M) & ~low)       # (the hole: low from the end on, past ABUT_NEAR_M)
    reach = float(db[out_of[0]]) if len(out_of) else float(db[-1])
    near = (db < reach) & np.isfinite(zb)
    if not near.any() or float(np.max(a + b * db[near] - zb[near])) < ABUT_MIN_M:
        return None
    return float(a), float(b), reach


def _piece_ids(feats, i, pieces, rngs=None):
    """FAST_GAP: the ids of feature i's ground pieces (lon/lat polylines, ground_parts' order) made from level ranges
    rngs (level_ranges' as they are now by default): the feature, the piece's key (roads' part key: the same in every
    map cell's copy of the feature, however far its decks reach in each) and how many ground pieces the feature has, so
    one feature's pieces on a bridge's two banks are told apart and pieces made from other ranges (one unsplit piece
    over both banks) never match the landing's. The keys are made from the very ranges that give these pieces: pieces
    that rngs do not give (a layer's kept ground_parts from a short home copy since replaced) have none, only their
    feature ("fid#?": one of the landing's features' goes by where it lies, another feature's never takes its line),
    and, from the layer's ranges (rngs None), the build is said short: nothing planned on them is kept."""
    n = len(pieces)
    if rngs is not None:
        return _piece_ids_new(feats, i, pieces, list(rngs))
    rngs = list(roadsmod.level_ranges(feats, i))
    memo = feats.__dict__.setdefault("_piece_ids", {})      # (a layer's kept pieces, the same ranges: made once)
    got = memo.get(i)
    if got is not None and got[0] == rngs and len(got[1]) == n and all(a is b for a, b in zip(got[1], pieces)):
        out = got[2]
    else:
        out = _piece_ids_new(feats, i, pieces, rngs)
        memo[i] = (rngs, list(pieces), out)
    if out and out[0].endswith("#?"):
        import revisit                  # (pieces kept from other ranges than the layer's now: what is built on them
        revisit.fault()                 # is not kept, every time)
    return list(out)


def _piece_ids_new(feats, i, pieces, rngs):
    n = len(pieces)
    made = roadsmod._parts_by_level_new(feats, i, "ground", rngs=list(rngs))
    fid = str(feats.ids[i])
    if len(made) != n or any(np.shape(p) != np.shape(q) or not np.array_equal(np.asarray(p), np.asarray(q))
                             for p, q in zip(made, pieces)):
        return [f"{fid}#?"] * n
    keys = roadsmod._part_keys_new(feats, i, "ground", list(rngs))
    if len(keys) != n:
        return [f"{fid}#?"] * n
    return [f"{fid}#{int(k)}/{n}" for k in keys]


def _piece_feature(pid):
    """The feature id of a _piece_ids id (a plain feature id as itself). Pure."""
    q = str(pid)
    return q.rsplit("#", 1)[0] if "#" in q else q


def _along(line, d):
    """Points (n, 2) d m along polyline line (k, 2) from its start (clipped to its length). Pure."""
    line = np.asarray(line, np.float64)[:, :2]
    sl = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
    d = np.asarray(d, np.float64)
    d = d[d <= sl[-1] + 1e-9]
    return np.stack([dnp.interp(d, sl, line[:, 0]), dnp.interp(d, sl, line[:, 1])], axis=1)


def _on_line(pts, line):
    """(arc m along polyline line from its start, distance m off it) of each point (n, 2): its nearest point on line
    (the first segment of equals). Pure."""
    line = np.asarray(line, np.float64)[:, :2]
    pts = np.asarray(pts, np.float64)[:, :2]
    a, ab = line[:-1], np.diff(line, axis=0)
    L = dnp.hypot(ab[:, 0], ab[:, 1])
    sl = np.r_[0.0, np.cumsum(L)]
    t = np.clip(((pts[:, None, 0] - a[None, :, 0]) * ab[None, :, 0] + (pts[:, None, 1] - a[None, :, 1]) * ab[None, :, 1])
                / np.maximum(L * L, 1e-12)[None], 0.0, 1.0)
    nx, ny = a[None, :, 0] + t * ab[None, :, 0], a[None, :, 1] + t * ab[None, :, 1]
    dd = dnp.hypot(pts[:, None, 0] - nx, pts[:, None, 1] - ny)
    k = np.argmin(dd, axis=1)
    i = np.arange(len(pts))
    return sl[k] + t[i, k] * L[k], dd[i, k]


def _nearest_off(pts, lines):
    """m from each point (n, 2) to the nearest of lines [(k, 2)] (inf without any). Pure."""
    best = np.full(len(pts), np.inf)
    for ln in lines:
        ln = np.asarray(ln, np.float64)[:, :2]
        if len(ln) >= 2:
            best = np.minimum(best, _on_line(pts, ln)[1])
    return best


def gap_apply(z, pts, approach, line, own=None, other=None, sid=None, own_ids=None, out_dir=None):
    """FAST_GAP: z (n,) at a fast road's samples pts (n, 2) raised to a landing's line (gap_line's (a, b, reach), its
    arc measured along its approach line (k, 2) from the deck's end), by FAST_GAP_MAX_M at most, never lowered, within
    the reach: a sample of a known road piece (sid: per sample its ground piece's id, _piece_ids, or None) takes it when
    that piece is one of the approach's (own_ids: one feature's pieces on a bridge's two banks told apart), however its
    lanes are placed (FAST_GAP_ID_M off at most) and not behind the deck's end
    (FAST_GAP_BACK_M along out_dir, the deck's direction out into the road: the same feature's piece on the bridge's
    other bank), never when it is another feature's; a sample of no known road, or of another piece of one of the
    approach's features (it may stem from other ranges), where it lies on the approach (FAST_GAP_ON_M) and,
    with own and other (the approach's parts' lines, the other ground roads' lines round it), no nearer another road
    than one of its parts. Which samples, and their
    heights, are the approach's and the map's alone, whichever plan or placed copy has them. z itself when nothing is
    raised. Pure."""
    a, b, reach = line
    pts = np.asarray(pts, np.float64)[:, :2]
    if not len(pts) or len(approach) < 2:
        return z
    s_, off = _on_line(pts, approach)
    known = np.zeros(len(pts), bool)
    mine = np.zeros(len(pts), bool)
    if sid is not None and own_ids is not None:
        # (a piece of one of the approach's features but not one of its pieces is not known: it may stem from other
        # ranges than the landing's (a layer's kept ground_parts from a short home copy since replaced), so it goes by
        # where it lies, as one of no known road)
        feats_ = {_piece_feature(q) for q in own_ids}
        known = np.array([q is not None and _piece_feature(q) not in feats_ for q in sid], bool)
        mine = np.array([q is not None and str(q) in own_ids for q in sid], bool)
    # (every sample on the landing's own side: a feature spanning the bridge has a ground piece on each bank, and one
    # beyond the deck end projects onto the approach's start, behind it)
    d0 = (approach[1] - approach[0]) if out_dir is None else np.asarray(out_dir, np.float64)
    d0 = d0 / max(float(dnp.hypot(*d0)), 1e-9)          # (the deck's own direction out: not a connector's)
    ahead = (pts[:, 0] - approach[0, 0]) * d0[0] + (pts[:, 1] - approach[0, 1]) * d0[1] >= -FAST_GAP_BACK_M
    on = ~known & ~mine & ahead & (off <= FAST_GAP_ON_M) & (s_ <= reach)
    if on.any() and other:
        idx = np.flatnonzero(on)
        near = _nearest_off(pts[idx], own if own else [approach])
        on[idx] = near <= _nearest_off(pts[idx], other)
    on |= mine & ahead & (off <= FAST_GAP_ID_M) & (s_ <= reach)
    if not on.any():
        return z
    z = np.asarray(z, np.float64)
    e = a + b * s_[on]
    if not (e > z[on]).any():
        return z
    out = z.copy()
    out[on] = np.maximum(z[on], np.minimum(e, z[on] + FAST_GAP_MAX_M))
    return out


def gap_fill(z, d, zb):
    """gap_line of zb applied to samples d (n,) m along its straight approach. z itself when nothing is raised. Pure."""
    line = gap_line(zb)
    if line is None:
        return z
    d = np.asarray(d, np.float64)
    far = max(float(np.max(d)) if len(d) else 0.0, FAST_GAP_FAR_M) + 1.0
    return gap_apply(z, np.stack([d, np.zeros(len(d))], axis=1), np.array([[0.0, 0.0], [far, 0.0]]), line)


def fill_abutment(z, at_end, step=PROFILE_STEP, past=None, cls=None):
    """The raw profile z (a sample every step m) of a road leading onto a bridge at its first (at_end False) or last
    sample, its last ABUT_NEAR_M filled up to the straight grade of the stretch from there to ABUT_FAR_M where they
    fall at least ABUT_STEEP more steeply than it toward the bridge (ABUT_FILL_ON). Else a bridge that ends on the side
    of the cutting it crosses: the slope filled to the height of its top (_bank_filled), also where the next bridge
    begins there and no road is left to take a grade from (past: z's other end is that bridge's, and the ground on
    from it, a sample every step m; GitHub #1670). cls: the road's
    class (a busway or tram line climbs less than a street: a gentler slope is no road of its). Returns z itself when nothing is filled. Pure."""
    z = np.asarray(z, np.float64)
    q = _grade_filled(z, at_end, step)
    return _bank_filled(z, at_end, step, past, cls) if q is z else q


SLOPE_PAST_M = 5.0      # m onto the next bridge the top of the slope between the two is looked for (roadsys prof.rs: a
                        # station, H_M)
SLOPE_MAX_M = 30.0      # m: a longer road between two bridges has its slope's top on itself (roadsys banks.rs REACH_M)


def _slope_ends(prof, abut):
    """{(part, end 0 / 1): points (n, 2)} of plan_roads' parts prof that lead onto a bridge at both ends (abut, or
    through their extensions) and are SLOPE_MAX_M long at most: SLOPE_PAST_M straight on past each end, a point every
    step of the part."""
    out = {}
    for j, pr in enumerate(prof):
        if pr is None:
            continue
        xy, before, after, step, _b, _a, onto = pr
        ab = (bool(abut[j][0]), bool(abut[j][1]))
        nb, na = (0 if ab[0] else len(before)), (0 if ab[1] else len(after))
        if not ((ab[0] or (nb and onto[0])) and (ab[1] or (na and onto[1]))):
            continue
        q = np.concatenate([before[len(before) - nb:], xy, after[:na]])
        if (len(q) - 1) * step > SLOPE_MAX_M:
            continue
        for e, (a, b) in enumerate(((q[1], q[0]), (q[-2], q[-1]))):
            d = np.arange(1, int(math.ceil(SLOPE_PAST_M / step)) + 1)[:, None] * step
            out[(j, e)] = b + d * ((b - a) / max(float(dnp.hypot(*(b - a))), 1e-9))
    return out


def _bridge_ends():
    """The native module with the bridge ends' kernels (underdeck.rs bank_top_of: BRIDGE_ENDS_ABI)."""
    import fast
    fast.require(0, "bridge ends")
    fast.require_abi("BRIDGE_ENDS_ABI", 3, "bank_top_of, bridge_forks, bridge_span_beside")
    return fast._ef


def _bank_filled(z, at_end, step, past, cls=None):
    """The profile z with the samples of the slope a bridge ends on at its top's height (roadsys banks.rs: past the
    end the ground climbs 2 to 10 m, steeper than a road can), or z itself."""
    p = z[::-1] if at_end else z
    if past is not None:
        p = np.concatenate([p, past])
    p = np.ascontiguousarray(p)
    n = _bridge_ends().bank_top_of(p, float(step), past is not None, str(cls or ""))
    if not n:
        return z
    out = z.copy()
    r = out[::-1] if at_end else out
    r[:n] = np.maximum(r[:n], p[n])         # (a slice past the end: all of it)
    return out


def _grade_filled(z, at_end, step):
    """fill_abutment's straight grade."""
    z = np.asarray(z, np.float64)
    p = z[::-1] if at_end else z
    d = np.arange(len(p)) * step
    far = (d >= ABUT_NEAR_M) & (d <= ABUT_FAR_M)
    if far.sum() < 4:
        return z
    b, a = dnp.polyfit(d[far], p[far], 1)
    n = int((d < ABUT_NEAR_M).sum())
    e = a + b * d[:n]
    if e[0] - p[0] < ABUT_MIN_M or (np.diff(p[:n + 1]) / step - b).max() < ABUT_STEEP:
        return z
    # (after a climb steeper than ABUT_CLIMB the ground itself has to fall: a street that climbs 25 % out of a dip and is
    # level for its last 14 m falls away from that grade too, and went on climbing to 4.6 m over its bridge, Breakfast
    # Creek in Brisbane)
    if b < -ABUT_CLIMB and p[:n + 1].max() - p[0] < ABUT_MIN_M:
        return z
    q = p.copy()
    q[:n] = np.minimum(np.maximum(p[:n], e), p[:n] + ABUT_MAX_M)
    return q[::-1] if at_end else q


def fill_between(z, step):
    """The raw profile z (a sample every step m) of a road between two bridges with both ends filled as fill_abutment
    fills one, by the grade of the ground between their embankments; z itself where the road is too long or too short
    for that. The Rust kernel (abutfill.rs). Pure."""
    import fast
    fast.require(708, "abut_between")
    got = fast._ef.abut_between(np.ascontiguousarray(z, np.float64), float(step),
                                (ABUT_NEAR_M, ABUT_FAR_M, ABUT_STEEP, ABUT_MIN_M, ABUT_MAX_M))
    return z if got is None else got


def _limit_at(limits, pt):
    """m: the lowest height limit [(xy (k, 2), m)] holding at pt (a limit's polyline passing within LIMIT_NEAR_M), or
    None (roads.limit_at)."""
    return roadsmod.limit_at(limits, pt, LIMIT_NEAR_M)


def underpass_offsets(lines, requirements, queries=None, hold=None, pins=None):
    """Smooth underpass dips along joined ground roads, never across space (earthfast.underpass_offsets; after
    wyo-backroads' PR #374): m (<= 0) to add to the roads' heights.

    lines: the ground roads [(k, 2)]; requirements [(line, arc m, depth m)] of the overpasses they cross under, or
    [(line, arc m, depth m, ramp grade)] (UNDER_SPEED: its own steepest grade, 0 for UNDER_GRADE).
    queries: [(line, points (k, 2) on it)] where the offsets are asked (default: every line's own points); one
    array per query (per line by default). Roads join where their ends meet; a node shared by several roads takes
    one offset in each, the eighth norm combines nearby dips without summing their depths, loose ends stay pinned
    and only joined ground junctions carry a dip past the road under the bridge; a road going on through a junction with
    a lowered one takes its drop there (UNDER_THROUGH_GRADE), but for those of hold (per line, True: never), and never at one of pins
    ((k, 2): the bridges' ends and tunnels' mouths). Pure."""
    import fast
    fast.require(85, "underpass_offsets")
    f64 = np.float64
    pts = [np.asarray(ln, f64)[:, :2] for ln in lines]
    if queries is None:
        queries = list(enumerate(pts))
    if not queries:
        return []
    qs = [np.asarray(q, f64).reshape(-1, 2) for _l, q in queries]
    if not pts or not requirements:
        return [np.zeros(len(q)) for q in qs]
    starts = np.r_[0, np.cumsum([len(p) for p in pts])].astype(np.int64)
    xy = np.ascontiguousarray(np.vstack(pts)) if len(starts) and starts[-1] else np.zeros((0, 2))
    ncol = 4 if any(len(r) > 3 for r in requirements) else 3
    if ncol == 4:
        fast.require(411, "underpass_offsets ramp grades")
    req = np.ascontiguousarray(np.asarray([tuple(r) + (0.0,) * (ncol - len(r)) for r in requirements],
                                          f64).reshape(-1, ncol))
    qxy = np.ascontiguousarray(np.vstack(qs)) if sum(len(q) for q in qs) else np.zeros((0, 2))
    qline = np.repeat(np.array([int(l) for l, _q in queries], np.int64), [len(q) for q in qs])
    prm = np.array([UNDER_FLAT_M, UNDER_GRADE, UNDER_MAX_GRADE, UNDER_MAX_DROP_M, UNDER_JOINT_FLAT_M,
                    UNDER_JOINT_FADE_M, UNDER_NODE_M, UNDER_THROUGH_GRADE], f64)
    fast.require(0, "underpass_offsets' hold")     # (its interface: fast.ROAD_ABIS)
    held = np.asarray([False] * len(pts) if hold is None else hold, np.uint8)
    out = fast._ef.underpass_offsets(xy, starts, req, qxy, qline, prm, held,
                                     np.ascontiguousarray(np.zeros((0, 2)) if pins is None else pins, f64))
    return np.split(out, np.cumsum([len(q) for q in qs])[:-1])


def under_speed_grade(cls, sigma, depth):
    """UNDER_SPEED: the steepest grade of a dip depth m deep on a road of class cls (profile smoothing sigma: a link's
    is not a major road's) whose bend stays under 1 / UNDER_SPEED_R (the cosine ramp's 2 grade^2 / depth), within
    depth * UNDER_GRADE / UNDER_MAX_DROP_M .. UNDER_GRADE; 0 (UNDER_GRADE, the kernel's own) for any other road. Pure."""
    r = UNDER_SPEED_R.get(cls)
    if r is None or sigma < SIGMA_MAJOR_M or not depth > 0.0:
        return 0.0
    return float(min(UNDER_GRADE, max(depth * UNDER_GRADE / UNDER_MAX_DROP_M, dmath.sqrt(depth / (2.0 * r)))))


def street_runs(lines, classes, requirements):
    """UNDER_RUN_* (coarse elevation): requirements [(line, arc m, depth m)] on the ground roads lines [(k, 2)] (classes:
    each one's road class) split into (those spread along the joined roads as before: [(line, arc, depth)], those kept
    on their street: [(run xy (k, 2), {its lines}, [(0, arc m along the run, depth m)])]). A run: a line carried on
    through every node where only its next piece joins it (the map splits a road at more than its junctions) to its
    junctions (3+ lines) and loose ends; underpass_offsets on a run alone lays each dip inside it (flat, then ramps up
    to UNDER_MAX_GRADE, as deep as fits). Kept on its run: a street's dip (not a motorway's or trunk's: APPROACH_SKIP)
    whose run has room for UNDER_RUN_MIN_M of it (or all of it, when shallower) and is no ring. Pure."""
    if not requirements:
        return list(requirements), []
    pts = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
    nodes, edges, _adj = roadsmod._chain_graph(pts)
    inc = [[] for _ in nodes]
    for l, (a, b, _s) in enumerate(edges):
        inc[a].append(l)
        inc[b].append(l)
    memo = {}

    def run_of(i):
        """(xy, its arc lengths, {line: (arc of its start in the run, reversed, its own length)}, ring), the same for
        every line of the run."""
        got = memo.get(i)
        if got is not None:
            return got
        seq, ring = [(i, False)], False
        for ahead in (True, False):
            l, rev = i, False
            while True:
                a, b, _s = edges[l]
                end = (a if rev else b) if ahead else (b if rev else a)
                if len(inc[end]) != 2:
                    break
                m = inc[end][1] if inc[end][0] == l else inc[end][0]
                if any(m == k for k, _r in seq):
                    ring = True
                    break
                ma, mb, _s = edges[m]
                rev = (ma != end) if ahead else (mb != end)
                if ahead:
                    seq.append((m, rev))
                else:
                    seq.insert(0, (m, rev))
                l = m
        xy, first = [], []
        for m, rev in seq:
            p = pts[m][::-1] if rev else pts[m]
            first.append(sum(len(q) for q in xy) - (1 if xy else 0))
            xy.append(p if not xy else p[1:])
        xy = np.vstack(xy)
        sx = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
        got = (xy, sx, {m: (float(sx[k]), rev, float(edges[m][2][-1])) for (m, rev), k in zip(seq, first)}, ring)
        for m, _rev in seq:
            memo[m] = got
        return got
    net, runs = [], {}
    for i, sc, depth in requirements:
        i = int(i)
        if classes[i] in APPROACH_SKIP:
            net.append((i, sc, depth))
            continue
        xy, sx, at, ring = run_of(i)
        s0, rev, length = at[i]
        arc = float(np.clip(s0 + (length - sc if rev else sc), 0.0, sx[-1]))
        fit = max(0.0, min(arc, float(sx[-1]) - arc) - UNDER_FLAT_M) * 2.0 * UNDER_MAX_GRADE / math.pi
        if ring or fit < min(depth, UNDER_RUN_MIN_M):
            net.append((i, sc, depth))
            continue
        runs.setdefault(id(xy), (xy, set(at), []))[2].append((0, arc, depth))
    return net, list(runs.values())


def under_dip(d, depth, room=(math.inf, math.inf)):
    """m added (<= 0) to a road's heights d m (along it, signed) from where it crosses under an overpass, for a dip
    depth m deep: flat under the deck (UNDER_FLAT_M either way), then back up on a cosine ramp whose steepest grade is
    UNDER_GRADE (a V of straight UNDER_GRADE ramps was a 6 % kink at each end and at the bottom: at motorway speed a
    jolt). room: m from the crossing to the road part's (start, end): a ramp that would run past it is made shorter,
    up to UNDER_MAX_GRADE, so the dip ends inside the part (its next part, past a junction, is not lowered: a step).
    None when that is too steep. Pure."""
    d = np.asarray(d, np.float64)
    run = depth * math.pi / (2 * UNDER_GRADE)
    runs = []
    for r in room:
        avail = r - UNDER_FLAT_M
        if avail >= run:
            runs.append(run)
        elif avail > 0 and depth * math.pi / (2 * avail) <= UNDER_MAX_GRADE:
            runs.append(avail)
        else:
            return None
    rr = np.where(d < 0, runs[0], runs[1])
    u = np.clip((np.abs(d) - UNDER_FLAT_M) / np.maximum(rr, 1e-9), 0.0, 1.0)
    return -depth * 0.5 * (1.0 + dnp.cos(math.pi * u))


RAMP_ENVELOPE_ON = os.environ.get("BNE_RAMP_ENVELOPE", "on") != "off"
BREAK_STEP_M = 0.3          # m: roads meeting this far apart at a node are a break (ramp_envelope) ...
BREAK_GRADE = 0.12          # ... and a raised road climbing faster than this (and than before the passes)
RAMP_GRADE = 0.06            # the steepest a road is left climbing to a raised junction or approach (ramp_envelope)
RAMP_NODE_M = 1.5           # m: road ends this close are one node
LIFT_JOIN_COS = 0.8         # a link's end beside a lifted freeway joins it when they run within ~37 deg of each other
RAMP_REACH_M = 400.0        # m along the roads from a raised one the envelope goes at most
RAMP_OVER_M = 2.5           # m: a motorway's bridge end this much over a street passes over it, no node of theirs


RAMP_FLOOR_NOW = os.environ.get("BNE_RAMP_FLOOR_NOW", "on") != "off"


def _floor_now(floor, plans):
    """ramp_envelope's floor (the plans before any ramp) no higher than the plans (fid, Plan) are now, where a plan has
    the same vertices: a road the passes since lowered (a dip under a deck, a snap) is not raised back over it. Pure."""
    if floor is None:
        return None
    out = []
    for f, (_fid, p) in zip(floor, plans):
        f = np.asarray(f, np.float64)
        z = np.asarray(p.z, np.float64)
        out.append(np.minimum(f, z) if len(f) == len(z) else f)
    out += [np.asarray(f, np.float64) for f in floor[len(out):]]
    return out


def ramp_envelope(plans, specs, seeds, held=(), floor=None, lifted=()):
    """Raise, in place, the plans (fid, Plan) around the raised ones (indices seeds) so no road meets a higher one with a
    step and none climbs to it steeper than RAMP_GRADE. Nodes: road ends within RAMP_NODE_M of each other, and where a
    road's end meets another's middle (a side road joining it: the junction's snap tapered it over 40 m, a 16 % hump).
    Each road's heights at least (a node's highest height there) - RAMP_GRADE x the distance along the road from it,
    over the roads within RAMP_REACH_M of a raised one. A motorway or trunk (_never_raised), or an approach onto a
    measured or solved deck (held: its height is the deck's), is never raised; a node one is at is held at its height,
    and from those the roads around stand at most RAMP_GRADE x the distance over it (coming down where their own ramp
    stood higher, never under their height before any ramp: floor). Per raised approach and junction its plans were
    raised each on its own and met 2-7 m apart: 45-58 % steps at Findlay's diverging diamond (the user: "the ramp up to
    the bridges should be gradual and smooth"). lifted: the freeway plans a long deck's landing raised
    (FREEWAY_LONG_LIFT): a node one of them is at is no ceiling but a floor at its height, as a raised road's (the A1's
    links at Pitesti, meeting it on its new fill). Pure in the plans."""
    if not seeds:
        return
    n = len(plans)
    held = set(held)
    lifted = set(lifted)
    xys = [np.asarray(p.xy, np.float64)[:, :2] for _f, p in plans]
    # (only the roads that can be within RAMP_REACH_M of a raised one along the network: their boxes within that of a
    # seed's; every road of a dense cell took part, clustered against every node in Python: a downtown Denver cell's
    # plans took over 90 s, the four road processes waiting on its plan lock, 2026-11-10)
    lo = np.array([xy.min(0) if len(xy) else (np.inf, np.inf) for xy in xys], np.float64)
    hi = np.array([xy.max(0) if len(xy) else (-np.inf, -np.inf) for xy in xys], np.float64)
    reach = RAMP_REACH_M + RAMP_NODE_M + 20.0
    near = np.zeros(n, bool)
    for i in seeds:
        near |= ((lo <= hi[i] + reach) & (hi >= lo[i] - reach)).all(axis=1)
    cand = np.flatnonzero(near).tolist()
    arcs = [np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))] if len(xy) >= 2 and near[i] else
            np.zeros(max(len(xy), 1)) for i, xy in enumerate(xys)]

    def before(i, v):
        f = floor[i] if floor is not None and i < len(floor) else None
        return float((plans[i][1].z if f is None or len(f) != len(xys[i]) else f)[v])

    # nodes: clusters of road ends (a grid of RAMP_NODE_M cells, its neighbours looked in); members (plan, arc position,
    # vertex index)
    centres, members, grid = [], [], {}
    for i in cand:
        if len(xys[i]) < 1:
            continue
        for e in (0, 1):
            q = xys[i][0 if e == 0 else -1]
            gx, gy = int(math.floor(q[0] / RAMP_NODE_M)), int(math.floor(q[1] / RAMP_NODE_M))
            found = None
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for c in grid.get((gx + dx, gy + dy), ()):
                        if dnp.hypot(*(centres[c] - q)) <= RAMP_NODE_M:
                            found = c
                            break
                    if found is not None:
                        break
                if found is not None:
                    break
            m = (i, float(arcs[i][0 if e == 0 else -1]), 0 if e == 0 else len(xys[i]) - 1)
            if found is None:
                centres.append(q)
                members.append([m])
                grid.setdefault((gx, gy), []).append(len(centres) - 1)
            else:
                members[found].append(m)
    # a node on another road's middle: that road's nearest vertex joins it
    # (the roads whose box a node is within, all of them at once per node: asked road by road, two small numpy calls a
    # pair, a city tile's 1,587 plans made 3.6 million of them and this loop was 15 % of the tile, Sydney 2026-11-14)
    mid = np.array([i for i in cand if len(xys[i]) >= 3], np.int64)
    mid_half = np.array([float(plans[i][1].half) for i in mid], np.float64)[:, None]
    mid_lo, mid_hi = lo[mid], hi[mid]
    for c, ms in zip(centres, members):
        own = {i for i, _a, _v in ms}
        # (a motorway or trunk that ends at its bridge's abutment: how high it stands before any ramp)
        deck = min((before(i, v) if (plans[i][1].abut or (False, False))[0 if v == 0 else 1]
                    and specs[i] is not None and _never_raised(specs[i]) else -math.inf
                    for i, _a, v in ms), default=-math.inf)
        inside = ((mid_lo <= (c + RAMP_NODE_M)[None, :] + mid_half).all(axis=1)
                  & (mid_hi >= (c - RAMP_NODE_M)[None, :] - mid_half).all(axis=1))
        for i in mid[inside].tolist():
            if i in own:
                continue
            d = dnp.hypot(*(xys[i] - c).T)
            v = int(np.argmin(d))
            # (one that ends at its bridge beside a street and over it passes over it, it does not meet it: Perth's
            # Mitchell Freeway, 8 m off the street under it, held that street's one vertex down while the rest rose 3 m.
            # Not one at the street's level: it does meet it there, Porte Maillot)
            wide = 0.0 if deck - before(i, v) >= RAMP_OVER_M else float(plans[i][1].half)
            if 0 < v < len(xys[i]) - 1 and d[v] <= RAMP_NODE_M + wide:
                ms.append((i, float(arcs[i][v]), v))
    # (and a raised freeway plan (lifted) joins every node within its half width of any of its vertices, its ends too:
    # a link leaving it is placed beside its lanes, 4.6 m off the node where the A1's westbound carriageway diverges at
    # Pitesti, no node of the freeway's, and stayed on the ground under it)
    # Only a node a link leaves it at, running along it (LIFT_JOIN_COS): a road passing under or by it, its end near
    # but no part of the freeway's junction, is not brought up to it; nor a node a held road (a measured deck) is at,
    # whose height stays that road's (review of PR #1502)
    for i in sorted(lifted):
        if i >= n or len(xys[i]) < 2:
            continue
        reach_i = RAMP_NODE_M + float(plans[i][1].half)
        for c, ms in zip(centres, members):
            if any(j == i for j, _a, _v in ms):
                continue
            if (c < lo[i] - reach_i).any() or (c > hi[i] + reach_i).any():
                continue
            d = dnp.hypot(*(xys[i] - c).T)
            v = int(np.argmin(d))
            if d[v] > reach_i or any(j in held for j, _a, _v in ms):
                continue
            t = _tangent(xys[i], v)

            def along(j, vj):
                u = _tangent(xys[j], vj)
                return abs(float(t[0]) * float(u[0]) + float(t[1]) * float(u[1])) >= LIFT_JOIN_COS
            if any(specs[j] is not None and _is_link(specs[j]) and along(j, vj) for j, _a, vj in ms):
                ms.append((i, float(arcs[i][v]), v))
    plan_nodes = [[] for _ in range(n)]
    for k, ms in enumerate(members):
        for i, a_, v in ms:
            plan_nodes[i].append((k, a_, v))
    fixed = {k for k, ms in enumerate(members)
             if any((specs[i] is not None and _never_raised(specs[i])) or i in held for i, _a, _v in ms)}
    lift_h = {k: max(float(np.asarray(plans[i][1].z, np.float64)[v]) for i, _a, v in ms if i in lifted)
              for k, ms in enumerate(members) if any(i in lifted for i, _a, _v in ms)}
    # (only the roads within RAMP_REACH_M of a raised one, along the network)
    dist = {i: 0.0 for i in seeds}
    frontier = list(seeds)
    while frontier:
        nxt = []
        for i in frontier:
            for k, _a, _v in plan_nodes[i]:
                for j, _a2, _v2 in members[k]:
                    if j not in dist and dist[i] <= RAMP_REACH_M:
                        dist[j] = dist[i] + float(arcs[j][-1])
                        nxt.append(j)
        frontier = nxt
    scope = [i for i in dist if specs[i] is not None and not _never_raised(specs[i]) and i not in held
             and len(arcs[i]) >= 2]
    z = {i: np.asarray(plans[i][1].z, np.float64).copy() for i in scope}
    log.debug("grading: ramp envelope: %d plans, %d seeds, %d in scope (rids %s), %d held, %d nodes (%d fixed)", n,
              len(seeds), len(scope), sorted({getattr(plans[i][1], "rid", -1) for i in scope})[:40], len(held),
              len(members), len(fixed))
    # (only where the geometry breaks, the user: "we should only use this road smoothing whenever the road geometry
    # breaks": a step where roads meet, BREAK_STEP_M or more apart, and a road the passes raised that now climbs past
    # BREAK_GRADE, steeper than before them (a real steep street left as it is); none of either: nothing changes)
    def spread(k):
        hs = [float(z[i][v]) if i in z else float(np.asarray(plans[i][1].z, np.float64)[v]) for i, _a, v in members[k]
              if specs[i] is not None]
        return (max(hs) - min(hs)) if len(hs) > 1 else 0.0

    def too_steep(i, zz):
        ds = np.maximum(np.diff(arcs[i]), 1e-6)
        g = np.abs(np.diff(zz)) / ds
        g0 = np.abs(np.diff(np.asarray(floor[i], np.float64))) / ds if floor is not None and len(floor[i]) == len(zz) else g
        return (g > BREAK_GRADE) & (g > g0 + 0.02)
    broken = {k for k in range(len(members)) if spread(k) >= BREAK_STEP_M}
    steep = {i for i in scope if too_steep(i, z[i]).any()}
    if not broken and not steep:
        return
    fix_h = {}
    for k in fixed & broken:       # (a fixed node only bounds the roads round it where they break there)
        hs = [float(np.asarray(plans[i][1].z, np.float64)[v]) for i, _a, v in members[k]
              if (specs[i] is not None and _never_raised(specs[i])) or i in held]
        if hs:
            fix_h[k] = max(hs)
    if fix_h:                   # (the ceiling from the fixed nodes)
        up = {i: np.full(len(z[i]), np.inf) for i in scope}
        for _round in range(12):
            moved = False
            node_up = dict(fix_h)
            for i in scope:
                for k, _a, v in plan_nodes[i]:
                    if k not in fix_h and np.isfinite(up[i][v]):
                        node_up[k] = min(node_up.get(k, np.inf), float(up[i][v]))
            for i in scope:
                cap = up[i]
                for k, a_, _v in plan_nodes[i]:
                    if k in node_up:
                        cap = np.minimum(cap, node_up[k] + RAMP_GRADE * np.abs(arcs[i] - a_))
                if np.isfinite(cap).any() and (up[i] - cap).max() > 0.01:
                    up[i] = cap
                    moved = True
            if not moved:
                break
        for i in scope:
            fl = np.asarray(floor[i], np.float64) if floor is not None and len(floor[i]) == len(z[i]) else z[i]
            z[i] = np.maximum(fl, np.minimum(z[i], up[i]))
    for _round in range(16):    # (the floor from the broken nodes: no road under its height - RAMP_GRADE x the way)
        moved = False
        node_h = {}
        broken = {k for k in range(len(members)) if spread(k) >= BREAK_STEP_M}
        for i in scope:
            for k, _a, v in plan_nodes[i]:
                if k not in fixed and k in broken:
                    node_h[k] = max(node_h.get(k, -np.inf), float(z[i][v]))
        for k, h in lift_h.items():
            if k in broken:
                node_h[k] = max(node_h.get(k, -np.inf), h)
        for i in scope:
            lo = z[i].copy()
            for k, a_, _v in plan_nodes[i]:
                if k in node_h:
                    lo = np.maximum(lo, node_h[k] - RAMP_GRADE * np.abs(arcs[i] - a_))
            # (and along a road the passes made too steep: no stretch climbing faster than RAMP_GRADE, its lower side
            # raised; a raised road's own ramp, capped by the roads beside, fell 15 % over its first 30 m)
            if i in steep or too_steep(i, lo).any():
                ds = np.diff(arcs[i])
                for q in range(1, len(lo)):
                    lo[q] = max(lo[q], lo[q - 1] - RAMP_GRADE * ds[q - 1])
                for q in range(len(lo) - 2, -1, -1):
                    lo[q] = max(lo[q], lo[q + 1] - RAMP_GRADE * ds[q])
            for k, _a, v in plan_nodes[i]:
                if k in fixed and k not in lift_h:
                    lo[v] = z[i][v]                 # (a fixed node keeps its height)
            if (lo - z[i]).max() > 0.01:
                z[i] = lo
                moved = True
        if not moved:
            break
    for i in scope:
        p = plans[i][1]
        if getattr(p, "rid", None) == int(os.environ.get("BNE_RAMP_DEBUG_RID", "-9")):
            log.debug("grading: ramp envelope rid %s: %s -> %s, nodes %s", p.rid, np.round(np.asarray(p.z), 2).tolist(),
                      np.round(z[i], 2).tolist(), [(k, round(a_, 1), v, k in fixed) for k, a_, v in plan_nodes[i]])
        if np.abs(z[i] - np.asarray(p.z, np.float64)).max() > 0.01:
            np_ = _raised(p, z[i])
            plans[i] = (plans[i][0], np_)


def _corridor_key(p, spec, fid):
    """share_corridors' who-holds key of a plan: -1 out of it (no road carriageway, a tunnel's own plan); a through
    road over a slip road (Overture's link subclass, a _link class), then grade_rank. (A road dipped under a deck held
    over every other, DIP_HOLDS, along its whole plan: a slip road dipped under the M1's overpass 500 m off held at the
    roundabout it leaves, beside the raised road it forks from, and stepped 1.4 m off that road's fill, GitHub #960;
    Wesley Chapel's and Findlay's dips, which it was made for, ride the same without it.)"""
    if spec is None or len(p.xy) < 2 or p.road_half < CORRIDOR_MIN_RH or TUNNEL_TAG in str(fid):
        return -1
    if DIP_HOLDS and getattr(p, "rank", GRADE_RANK_NONE) < 0:
        return 10 ** 6
    link = bool(getattr(spec, "link", False)) or (spec.cls or "").endswith("_link")
    return int(grade_rank(spec)) + (0 if link else CORRIDOR_THROUGH)


def _wall_vertices(p):
    """(n,) bool: a vertex of Plan p beside a cutting's wall (its cut, either side, on a segment it ends)."""
    n = len(p.xy)
    out = np.zeros(n, bool)
    cut = getattr(p, "cut", None)
    if cut is None or n < 2:
        return out
    c = np.asarray(cut, np.float64).reshape(-1, 6)
    if len(c) != n - 1:
        return out
    seg = np.isfinite(c[:, 0]) | np.isfinite(c[:, 3])
    out[:-1] |= seg
    out[1:] |= seg
    return out


def share_corridors(plans, specs, decks=()):
    """Roads whose carriageways touch or overlap side by side agree in height there: the difference left between two is
    what their gap holds at CORRIDOR_BANK, none where the pavements overlap. A through road holds over a slip road (a
    dipped one's dip carried onto the ramp beside it; DIP_HOLDS: a dipped road over every other), a higher grade_rank
    over a lower; of two equal slip roads the lower rises, two through roads (a dual carriageway's halves, one dipped)
    keep their own. Not beside a cutting's wall (two levels). Each plan's corrections eased along it on a smoothing
    spline, its ends and its bridge ends held (native/earthfast corridor.rs). Two branches leaving a fork at a few degrees each
    climbed or fell on their own while their pavements still overlapped, and the blend gave the overlap to one: a
    0.4-0.8 m ramp across the lanes within 3 m (GitHub #1043 Wesley Chapel, #1045 Findlay's diverging diamond). plans
    [(fid, Plan)] in place; specs: their Specs; decks [(line (k, 2), half width)]: a plan the corridors would raise
    more than CORRIDOR_UNDER_RAISE_M where it passes under one keeps its heights (CORRIDOR_UNDER_ON). Returns how many
    changed."""
    if not plans:
        return 0
    import fast
    fast.require(234, "plan_share_corridors")
    ps = [p for _f, p in plans]
    xy, off, z = _plan_lines(ps)
    rh = np.array([float(p.road_half) for p in ps], np.float64)
    key = np.array([_corridor_key(p, sp, f) for (f, p), sp in zip(plans, specs)], np.int64)
    if (key >= 0).sum() < 2:
        return 0
    abut = np.array([p.abut for p in ps], bool).reshape(-1, 2)
    wall = np.concatenate([_wall_vertices(p) for p in ps]) if ps else np.zeros(0, bool)
    zn, changed = fast._ef.plan_share_corridors(xy, off, z, wall, rh, key, abut, float(CORRIDOR_ANG_DEG),
                                                float(CORRIDOR_BANK), float(CORRIDOR_GAP_M),
                                                float(CORRIDOR_MAX_DIFF_M), float(CORRIDOR_ABUT_HOLD_M),
                                                float(CORRIDOR_WREQ), float(CORRIDOR_W0), float(CORRIDOR_LAM),
                                                CORRIDOR_THROUGH, *((_plan_banks(ps),) if ROAD_BENCH_ON else ()))
    idx = np.flatnonzero(changed).tolist()
    if CORRIDOR_UNDER_ON and decks and idx:
        idx = [i for i in idx if not _raised_under(ps[i].xy, zn[off[i]:off[i + 1]] - ps[i].z, decks)]
    for i in idx:
        plans[i] = (plans[i][0], _replan(ps[i], ps[i].xy, zn[off[i]:off[i + 1]].copy(), cut=True))
    return len(idx)


def _plan_banks(ps):
    """(n,) the plans' cross slopes, vertex by vertex end to end, 0 on a level one (share_corridors: two leaning
    carriageways agree where they meet)."""
    return np.concatenate([np.zeros(len(p.xy)) if getattr(p, "bank", None) is None
                           else np.asarray(p.bank, np.float64) for p in ps])


def _raised_under(xy, dz, decks):
    """Is a plan (vertices xy (n, 2)) raised by dz (n,) more than CORRIDOR_UNDER_RAISE_M at a vertex inside a deck's
    footprint (its line, half width)? Pure."""
    xy = np.asarray(xy, np.float64)[:, :2]
    up = np.asarray(dz, np.float64) > CORRIDOR_UNDER_RAISE_M
    if not up.any():
        return False
    pts = xy[up]
    lo, hi = pts.min(0), pts.max(0)
    for line, half in decks:
        b = np.asarray(line, np.float64)[:, :2]
        if len(b) < 2 or half <= 0 or (b.max(0) < lo - half).any() or (b.min(0) > hi + half).any():
            continue
        if float(roadsmod._seg_dist(pts, b[:-1], b[1:]).min()) <= float(half):
            return True
    return False


def weld_continuations(plans, specs=None):
    """One road planned in pieces (an OSM way cut at its side roads) meets itself at one height at each shared end:
    the higher end's, eased over WELD_TAPER_M along the lower piece. The pieces of a primary 10-26 cm apart made a
    dip across its whole width at a junction (the user, 2026-11-10). Never lowers a piece; a step over
    WELD_MAX_STEP_M, a true junction of different classes, or a bridge end is left alone. plans ([(fid, Plan)] or a
    plain [Plan]) in place; specs: their Specs (their grade_rank), else each plan's own rank. The ends within
    CHAIN_JOIN_M found through a grid of CHAIN_JOIN_M cells (every pair of ends compared was 85 s of a 126 s cold plan
    of 16 Fells Point road tiles), in Rust (native/earthfast planset.rs: in numpy it was ~12 CPU-s of a cold teleport
    to Santa Fe NM, 2026-11-11)."""
    if not plans:
        return
    import fast
    fast.require(211, "plan_weld")
    plain = not isinstance(plans[0], tuple)
    ps = list(plans) if plain else [p for _f, p in plans]
    xy, off, z = _plan_lines(ps)
    abut = np.array([p.abut for p in ps], bool).reshape(-1, 2)
    zn, changed = fast._ef.plan_weld(xy, off, z, abut, _plan_ranks(ps, specs), float(CHAIN_JOIN_M),
                                     float(WELD_MAX_STEP_M), float(WELD_TAPER_M))
    for i in np.flatnonzero(changed).tolist():
        q = _replan(ps[i], ps[i].xy, zn[off[i]:off[i + 1]].copy(), cut=True)
        plans[i] = q if plain else (plans[i][0], q)


TRIM_SIDE_MOUTHS_ON = os.environ.get("BNE_TRIM_SIDE_MOUTHS", "on") != "off"
TRIM_RAMP_M = 20.0          # m from the main's painted edge a trimmed side road eases to its own profile


def approach_add(xy, at_end, lift, half, others=(), side_run=None, grade=None, fill_z=None):
    """m to add to a road plan's vertices (xy (n, 2)) rising to `lift` at its first (at_end False) or last vertex (a
    bridge's abutment), falling off along the road (arc length) on a cosine ramp whose steepest grade is APPROACH_GRADE;
    at most what keeps the fill slope (side_run x the height out, SLOPE_RUN by default) clear of the other roads
    [(line (k, 2), half width)] beside it, with APPROACH_GAP_M to spare. Where that caps the raised end itself, a ramp up to
    what is left there. fill_z (the plan's heights): less by what the
    road climbs above its raised end (a ramp's surface, not an offset). None when nothing is raised. earthfast
    approach_add (approach.rs). Pure."""
    import fast
    fast.require(236, "approach_add")
    side_run = SLOPE_RUN if side_run is None else side_run
    xy = np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2])
    lines = [np.asarray(line, np.float64)[:, :2] for line, _oh in others]
    oxy = np.ascontiguousarray(np.concatenate(lines) if lines else np.zeros((0, 2)), np.float64)
    ooff = np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64)
    ohalf = np.array([float(oh) for _line, oh in others], np.float64)
    fz = np.zeros(0) if fill_z is None else np.ascontiguousarray(np.asarray(fill_z, np.float64))
    return fast._ef.approach_add(xy, bool(at_end), float(lift), float(half), oxy, ooff, ohalf, float(side_run),
                                 float(grade or 0.0), float(APPROACH_MIN_LIFT), float(APPROACH_GRADE),
                                 float(APPROACH_MIN_RUN), float(APPROACH_MAX_RUN), float(APPROACH_GAP_M),
                                 float(APPROACH_CAP_GRADE), fz)


def _is_link(spec):
    return bool(getattr(spec, "link", False))


def _tangent(xy, v):
    """The unit direction of polyline xy (n, 2) at vertex v (from the vertex before to the one after). Pure."""
    xy = np.asarray(xy, np.float64)
    d = xy[min(v + 1, len(xy) - 1)] - xy[max(v - 1, 0)]
    m = float(dnp.hypot(d[0], d[1]))
    return d / m if m > 1e-9 else np.zeros(2)


def _road_fids(i, lines, classes, gids, reach=XS_FLOOR_M, touch=3.0):
    """The feature ids of ground line i and of the lines continuing it within reach m (joined end to end, of its class:
    a road split at junctions, a dual carriageway's halves meeting it). Pure."""
    base = lines[i]
    c0 = np.asarray(base, np.float64)[len(base) // 2]
    road, frontier = {i}, [i]
    ends = np.array([[ln[0, :2], ln[-1, :2]] for ln in lines], np.float64)
    while frontier:
        k = frontier.pop()
        for e in (ends[k, 0], ends[k, 1]):
            if dnp.hypot(*(e - c0)) > reach:
                continue
            d = np.minimum(dnp.hypot(*(ends[:, 0] - e).T), dnp.hypot(*(ends[:, 1] - e).T))
            for m in np.flatnonzero(d <= touch):
                if m not in road and classes[m] == classes[i]:
                    road.add(int(m))
                    frontier.append(int(m))
    return {gids[m][0] for m in road}


def _project_on(pts, line, arc):
    """(arc m along line (k, 2), with its arc lengths arc, of each point's nearest point on it; m off it) of pts (n, 2).
    Pure."""
    a, b = line[:-1], line[1:]
    ab = b - a
    ll = np.maximum((ab * ab).sum(1), 1e-12)
    t = np.clip(((pts[:, None, :] - a[None]) * ab[None]).sum(2) / ll[None], 0.0, 1.0)     # (n, segs)
    q = a[None] + t[..., None] * ab[None]
    d = dnp.hypot(pts[:, None, 0] - q[..., 0], pts[:, None, 1] - q[..., 1])
    j = np.argmin(d, axis=1)
    r = np.arange(len(pts))
    return arc[j] + t[r, j] * (arc[j + 1] - arc[j]), d[r, j]


def _seg_dist(line, p):
    """m from p to the polyline line (k, 2). Pure."""
    a, b = line[:-1], line[1:]
    ab = b - a
    t = np.clip(((p - a) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
    return float(dnp.hypot(*(a + t[:, None] * ab - p).T).min())


def _never_raised(spec):
    """A road whose approaches are never raised: a motorway or trunk (APPROACH_SKIP), not one of their links. A link
    leaving a motorway's bridge runs down a fill to the street: kept at the ground, its deck fell 11 m within 90 m and
    dropped beside its mainline while they still overlapped, and an AI car drove into the mainline's parapet trying to
    take the exit (US-101's exit 1E over the Los Angeles River, 2026-10-27)."""
    return spec.cls in APPROACH_SKIP and not _is_link(spec)


TERRAIN_ROUGH_M = float(os.environ.get("BNE_TERRAIN_BUMP", "0.35"))   # off-road roughness (std), about twice a minor
                                                                       # dirt road's: beside it is rougher than on it
TERRAIN_ROUGH_WAVES = ((9.0, 1.0), (4.5, 0.6), (2.4, 0.3))             # (feature size m, share)


def _hash01(i, j, salt=0):
    """A stable pseudo-random value in [0, 1) for lattice points (Python's hash() is randomised per process)."""
    i = np.asarray(i, np.int64)
    j = np.asarray(j, np.int64)
    h = (i * np.int64(73856093)) ^ (j * np.int64(19349663)) ^ np.int64(int(salt) * 83492791)
    h = h.astype(np.uint64)
    h ^= h >> np.uint64(13)
    h *= np.uint64(1274126177)
    h ^= h >> np.uint64(16)
    return (h & np.uint64(0xFFFFFF)).astype(np.float64) / float(0x1000000)


# The land off the roads roughened (PR #677): opt-in (BNE_TERRAIN_BUMPS=on) until it is one kernel applied the same way
# on every ground path (provisional blocks and far tiles too) and kept off towns, water and building sites; on, it is
# ~0.3-0.5 s of numpy per million samples on every block, road tile and far tile (2026-11-05 merge review).
TERRAIN_BUMPS_ON = os.environ.get("BNE_TERRAIN_BUMPS", "off") == "on"
# m past a built road's core (Plan.half) where the land stays smooth (terrain_bumps with a grader): a divided road's
# median and its verges are graded land, and its barriers and rails stand on them. With the bumps there, a median's
# concrete barrier stood module by module on them, jagged (I-40 near 36.029 N 87.175 W, the user's report 2026-11-16).
# The lattice points within it hold no bump, so the bumps fade in over one lattice step past it (no ledge): smooth at
# least BUMP_CLEAR_M - 9 m (the largest wave) past the core, full from BUMP_CLEAR_M + 9 m; a median up to ~2 x
# BUMP_CLEAR_M wide (medians.MAX_GAP_M: 22 m) lies in both carriageways' bands, smooth across. T_MAX: the grading's
# own reach. (Dirt roads and tracks keep the bumps beside them: PR #925's forest floor.)
BUMP_CLEAR_M = T_MAX
_CORNERS = ((0, 0), (1, 0), (0, 1), (1, 1))


def _bump_corner_values(i0, j0, size, grader):
    """[4 x (n,)]: the wave's lattice values (_hash01 - 0.5) at the corners (i0 + di, j0 + dj) of _CORNERS (lattice step
    size m), 0 at the lattice points within BUMP_CLEAR_M of a built road's core (grader.road_band). Each lattice point
    is computed and asked once: on a grid over the points' corners when that is no larger than four per point (a
    block's samples), else at the distinct corners."""
    n = i0.size
    imin, jmin = int(i0.min()), int(j0.min())
    nx, ny = int(i0.max()) - imin + 2, int(j0.max()) - jmin + 2

    def values(ii, jj):
        la = jj * size / 110574.0
        lo = ii * size / (111320.0 * dnp.cos(np.radians(la)))
        v = _hash01(ii, jj, size) - 0.5
        v[np.asarray(grader.road_band(la, lo, BUMP_CLEAR_M), bool).ravel()] = 0.0
        return v
    if nx * ny <= 4 * n:
        gi, gj = np.meshgrid(np.arange(nx, dtype=np.int64) + imin, np.arange(ny, dtype=np.int64) + jmin)
        grid = values(gi.ravel(), gj.ravel())
        flat = (j0 - jmin) * nx + (i0 - imin)
        return [grid[flat + dj * nx + di] for di, dj in _CORNERS]
    key = np.concatenate([(i0 + di - imin) * ny + (j0 + dj - jmin) for di, dj in _CORNERS])
    uniq, inv = np.unique(key, return_inverse=True)
    v = values(uniq // ny + imin, uniq % ny + jmin)[inv.ravel()]
    return [v[k * n:(k + 1) * n] for k in range(4)]


def terrain_bumps(lat, lon, grader=None):
    """World-locked roughness of the land off the roads (m), the same value whatever process or tile asks: value noise
    at a few sizes, about TERRAIN_ROUGH_M (std). 0.0 (nothing added) unless TERRAIN_BUMPS_ON, or when BNE_TERRAIN_BUMP
    is 0. grader (a Grader: the ground graded under the roads after this): none within BUMP_CLEAR_M of a built road's
    core, fading in past it (its lattice points there hold no bump)."""
    if not TERRAIN_BUMPS_ON or TERRAIN_ROUGH_M <= 0.0:
        return 0.0
    la = np.asarray(lat, np.float64)
    lo = np.asarray(lon, np.float64)
    shape = np.shape(la)
    y = (la * 110574.0).ravel()
    x = (lo * 111320.0 * dnp.cos(np.radians(la))).ravel()
    ok = np.isfinite(x) & np.isfinite(y)
    roads = grader is not None and getattr(grader, "road_band", None) is not None and ok.any()
    out = np.zeros(x.shape, np.float64)
    norm = 0.0
    for size, share in TERRAIN_ROUGH_WAVES:
        fx = x / size
        fy = y / size
        i0 = np.floor(fx)
        j0 = np.floor(fy)
        tx = fx - i0
        ty = fy - j0
        sx = tx * tx * (3.0 - 2.0 * tx)
        sy = ty * ty * (3.0 - 2.0 * ty)
        i0 = np.where(ok, i0, 0.0).astype(np.int64)
        j0 = np.where(ok, j0, 0.0).astype(np.int64)
        if not roads:
            vs = [_hash01(i0 + di, j0 + dj, size) - 0.5 for di, dj in _CORNERS]
        elif ok.all():
            vs = _bump_corner_values(i0, j0, size, grader)
        else:
            vs = [np.zeros(x.shape, np.float64) for _ in _CORNERS]
            for v, got in zip(vs, _bump_corner_values(i0[ok], j0[ok], size, grader)):
                v[ok] = got
        v00, v10, v01, v11 = vs
        v = (v00 * (1.0 - sx) + v10 * sx) * (1.0 - sy) + (v01 * (1.0 - sx) + v11 * sx) * sy
        out += share * v
        norm += share * share
    return (out * (TERRAIN_ROUGH_M / (0.1875 * math.sqrt(norm)))).reshape(shape)


class GradedDem:
    """dem.Dem with sample() graded under the roads; everything else passes through."""

    def __init__(self, dem, grader):
        self._dem, self._grader = dem, grader

    def sample(self, lat, lon, zoom, progress=None):
        base = self._dem.sample(lat, lon, zoom, progress) if progress is not None else self._dem.sample(lat, lon, zoom)
        # the land off the roads is rougher than the roads themselves (the grading flattens the road's own strip)
        base = np.asarray(base, np.float64) + terrain_bumps(np.asarray(lat, np.float64), np.asarray(lon, np.float64),
                                                            self._grader)
        return self._grader.apply(lat, lon, base)

    def __getattr__(self, name):
        return getattr(self._dem, name)


class DeckGroundDem:
    """dem.Dem with sample() lowered under the decks where the elevation holds a bridge (Grader.deck_ground: from the
    corrections made already, no grading): the far tiles past the graded levels, which showed the Pont de Normandie's
    ridge from afar while the near ground had none (GitHub #1098)."""

    def __init__(self, dem, grader):
        self._dem, self._grader = dem, grader

    def sample(self, lat, lon, zoom, progress=None):
        base = self._dem.sample(lat, lon, zoom, progress) if progress is not None else self._dem.sample(lat, lon, zoom)
        return self._grader.deck_ground(lat, lon, base)

    def __getattr__(self, name):
        return getattr(self._dem, name)


import smoothroads     # noqa: E402  (the setting smoothRoads: wraps functions of this module while it is on)
smoothroads.attach("grading")
