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
A road's widths are those the road tiles paint: the plans read the road specs with the same land cover (#413), and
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
FOLLOW_ON = os.environ.get("BNE_ROAD_FOLLOW", "off") == "on"
# (first cut 14 / 11 / 9 / 8 / 7 / 6 m and a 12 m median; the user on Bakers Ridge Road, Morgantown, a rough residential
# street: "roads still feel a little flattened", 2026-11-21. The plan's 4 m vertices and the physics block's 2 m lattice
# take nothing much shorter than ~8 m to the tyres either way.)
FOLLOW_CLASS_SIGMA_M = {"primary": 12.0, "secondary": 9.0, "tertiary": 6.0, "unclassified": 5.0,
                        "residential": 4.0, "service": 4.0, "living_street": 4.0}
FOLLOW_LINK_SIGMA_M = 8.0   # a slip road's (SIGMA_M otherwise)
FOLLOW_MEDIAN_M = 8.0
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
WELD_TAPER_M = 20.0         # m over which two same-road pieces meet at one height (weld_continuations)
WELD_MAX_STEP_M = 1.0       # m: a bigger step is a real junction / bad data, not a split piece
# Roads side by side agree in height (share_corridors): a fork's branches, a slip road along its motorway or the road it
# joins, a dual carriageway's halves, a road dipped under a deck and the ramp beside it (GitHub #1043, #1045)
CORRIDOR_ANG_DEG = 45.0     # deg: another road this near the plan's own direction runs beside it (more: it crosses)
CORRIDOR_MIN_RH = 2.4       # m: a carriageway at least this wide (half): no paths, no tracks
# A road where it passes under a deck is on another level than a road beside it there (the ramp up to that deck, a
# road on its embankment): one corridors would raise more than this under a deck keeps its own heights (the Bowker
# Overpass, Boston: a Storrow Drive ramp under it was raised 3.1 m to the ramp beside it once the deck's abutments rose
# less for its maxheight signs, its 3.35 m sign left with no headroom, 2026-11-13). BNE_CORRIDOR_UNDER=off: as before.
                            # (a dual carriageway's halves on a hillside, BR-381's) each keep their own height
# Two roads side by side at other levels (their heights more than WALL_CUT_M apart, within CORRIDOR_ANG_DEG of each
# other's direction, the lower road's core and its wall's band behind it, WALL_FLAT_M + WALL_T_M, reaching the higher
# road's core) meet at one line (level_boundary): the lower road's edge as built on that side, where the 3D solve's
# shoulders fit it (grade3d.shoulders, #161: the room between the two roads' travel lanes shared by their bands in
# proportion to each one's own, the lower one's counting its wall's band behind the face, never in either one's lanes:
# the user's choice on #169, "Wall in lower road's band"), its wall's band its own, the ground past that the higher
# road's; where their travel lanes overlap in plan all the same, as deep in the one's as in the other's (the painter's law for carriageways
# overlapping at other levels, grade_points, #1083). Its retaining wall's face stands there (roads.retaining_walls reads the same line); the lower
# road's lanes and its rank's hold end at the face (Plan.cut: that road's cutting wall on that side, its top the higher
# road's height; gradebins pair0 / pair1 end a road's carriageway at its wall, 308) and the higher road's ground ends
# behind that wall's band (Plan.cut without a top: a fall; every Plan.cut line is where the road's own ground ends,
# which the paint reads: _narrow_hook), so each road keeps the ground under its own lanes and neither
# moves the other's: a road on the ground keeps its ground, a cut's slope or flat band may not undercut another road's
# carriageway. Before, three rules put the line in three places: the grade rank's hold gave the residential street
# beside Popoli's SR17 (dug 4-7 m under the railway, the centre lines 6.3 m apart, the carriageways overlapping
# 0.75-1.45 m) its whole carriageway over the SR17's lanes, the overlap law the deeper one, and the wall rule a face
# past the SR17's own painted edge, on the street's carriageway, so none stood: the trucks on the SR17 in the street's
# ground. And Goeschenen's link road over the exit ramp in its cutting (centre lines 9.3 m apart, the carriageways
# overlapping 1.85 m, 7.2 m in height): the ramp's lanes and its rank's hold reached on past the face over the link's,
# which stood 7.3 m under its own survey height (the survey's truth replay).
# BNE_LEVEL_WALLS=off: as before.
LEVEL_WALLS_ON = os.environ.get("BNE_LEVEL_WALLS", "on") != "off"
# A deck's end that stands on the carriageway of a road in a cutting under it (the map's centre line of a wide road, 6.4 m
# from the deck's end on a carriageway 11 m each side: Boston's Bowker Overpass over Storrow Drive): the road's rank held
# its lanes over the approach's core, and the embankment, planned up to the deck's height, fell away to the road's level
# over its last 4 m, a 6 m step against the deck's top at its end. The deck's end is an abutment, a wall across the road
# under it (abutment_walls): the road's lanes and its rank's hold end at the end line, the approach's ground goes on to it
# at the deck's height. BNE_ABUT_WALLS=off: as before.
ABUT_WALLS_ON = os.environ.get("BNE_ABUT_WALLS", "on") != "off"
ABUT_LEVEL_M = 2.5          # m: a road this far under a deck's end is on another level (gradebins ARANK_LEVEL_M: nearer, the painter
                            # turns the road's hold off over the approach's last metres itself)
EXTRAP_M = float(os.environ.get("BNE_GRADE_EXTRAP", "4"))             # m a segment's line is carried on past an end where its plan goes on (grade_points: no
                            # washboard of the vertex step on a grade)
STEEP_RUN = 0.5
STEEP_T_MIN = 1.5
SIDEWALK_MARGIN_M = 0.5     # m of flat ground beyond a sidewalk (roads.SIDEWALK_CLASSES)
LONG_PART_M = 3000.0        # a road part longer than this is planned per cell, only within CLIP_MARGIN_M of the cell
CLIP_MARGIN_M = 400.0
PLAN_THREADS = 4            # cells planned at once (_plan_missing)
PLAN_SETS_MAX = 16          # cell sets whose merged plans are kept (Grader._plan_set; ~1 MB each in a town), as many
#                             of the sets without the tunnels' own roads (_over_tunnel_ground's _over_sets: up to ~16 MB
#                             more per planner in a town with a tunnel)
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
# Fill walls (the user, 2026-11-25: "retaining wall is for earthwork that close to the road give the jagged edge due to
# resolution limits of the terrain ... the wall need to be thick enough so that it covers the defect and earthwork steep
# enough to minimize the wall width, and it need to receede from the road so earthwork defect don't leak out of the wall
# and into the road"). Only the earthwork the grading makes beside a road, a fill from the core's edge down to the natural
# ground (fill_walls): a natural cliff or slope gets none, and the cuttings' walls above (WALL_CUT_M, level_walls,
# abutment_walls) stay as they are.
# The terrain is a lattice of squares GRID_M apart (heightmap.SQUARE), planar across each. Where the ground is planar over
# a square the lattice draws it true, and a break in it (a slope's top, its foot) is drawn in teeth in the squares the
# break crosses, as far either side of it as the squares reach: a square's extent across a line of unit normal (nx, ny)
# is GRID_M (|nx| + |ny|), at most GRID_DIAG_M (the break along the lattice's diagonal; the road's angle to the lattice
# is any, and a rule that changed with it would change along every bend). So the rule is the one for the worst angle:
#   - a flat strip at the road's level FILL_FLAT_M = GRID_DIAG_M past the core's edge, the teeth's reach, so that no tooth
#     of the break after it comes into the core (the carriageway and its shoulder: they recede from the break);
#   - the break a step, no run: a step is as steep as the lattice draws, its square all its run, and a gentler slope
#     widens what the wall covers by its whole run (a 1:2 batter 4-12 m);
#   - the wall's top (roads.fill_walls) over the whole band, flush with the road at its inner side: the strip and the
#     teeth's reach past the step, 2 x GRID_DIAG_M from the core's edge.
# Where: a smooth slope's teeth are bounded by its curvature (the linear interpolation of a function on the lattice's
# right triangles errs by at most its largest second derivative x GRID_M^2 / 4, at the diagonal), and the blend's
# (a smoothstep of the height difference dz over blend_run(dz): 6 dz / run^2 at its ends) is under FILL_TEETH_M = 0.1 m,
# the step the user set as a discontinuity, for a gentle fill; the wall stands only where the blend would be over it
# and the fill is a wall's height (to wall_max_h).
# The cutting's wall (the user, 2026-11-25: "both fixes": a cut deeper than WALL_CUT_M beside a road) is the same wall: the
# flat strip FILL_FLAT_M behind the core's edge (it was one grid step, GRID_M, under the teeth's reach: the teeth of the step
# came into the core's shoulder) and the body over the whole band, the strip and the teeth's reach past the step
# (2 x GRID_DIAG_M + WALL_T_M, roads.WALL_THICK_MAX_M). And the same along the road: where the wall was the point's own height
# over the road's more than WALL_CUT_M, a bank hovering round 2 m turned the step on and off from one metre to the next, a
# sawtooth the grid's teeth made worse, now the plan's (fill_walls: the cut where the natural ground behind the strip stands
# WALL_CUT_M over the road over a run, its depth held while over roads.WALL_KEEP_M), the kernel's weight -1 on the side. Where
# the plan's rule does not decide (a side with a wall of the data's or the levels', a pass or mountain road, a tunnel's plan,
# another road's core near the side, a bank over wall_max_h: a hillside) the weight is NaN and the point's own rule holds, as it
# was, with its flat strip.
FILL_WALLS_ON = os.environ.get("BNE_FILL_WALLS", "on") != "off"
FILL_TEETH_M = 0.10         # m: the lattice's error that counts as a defect (drivability.METRICS step_m's limit)
FILL_FLAT_M = roadsmod.roadmesh.GRID_DIAG_M    # m of the road's level past the core's edge (the teeth's worst reach)
FILL_RUN_N = 3              # vertices (VERTEX_STEP apart) a fill holds for at least: a shorter one is no embankment
FILL_GAP_N = 1              # ... closed over gaps of this many (its height wavering round the gate)
FILL_SLOPE_M = 4.0          # m past the strip's end the natural ground's slope is read over
CUT_RUN_N = 2               # vertices a cutting's wall holds for at least
CUT_WALLS_ON = os.environ.get("BNE_CUT_WALLS", "on") != "off"       # (fill_walls: the cutting's wall by the plan's weight)
OPEN_TUNNEL_EASE = os.environ.get("BNE_OPEN_TUNNEL_EASE", "on") != "off"    # (_make_cell: Plan.open_tunnel)
# a road running beside a covered tunnel's section in the open (a trench) keeps its own ground past the section's
# painted edge whatever the rank gap; one crossing it, and a lower road on its carriageway, as before (_make_cell:
# Plan.tunnel_section, gradebins TUNNEL)
BESIDE_TRENCH_KEEPS = os.environ.get("BNE_BESIDE_TRENCH_KEEPS", "on") != "off"
TUNNEL_TAG = ":tun"          # in the fid of the tunnels' own plans (open sections, mouths): apply(roads_only) skips them
MOUTH_PLAN_M = 4.0          # m into a tunnel from a portal its floor is a grading plan too (Grader._mouth_plans)
# (t1j, subsea.ONE_PROFILE) a free underwater portal's approach is solved with its floor as one profile and handed to
# the road plans along it (_Planner._approach_profiles / _approach_plans, earthfast tunnel_approach_apply): a plan's
# vertex within APPROACH_JOIN_M of the approach's line (wholly within half of it), running within APPROACH_COS of it,
# takes the solved height, eased back to its own over the approach's outermost APPROACH_BLEND_M. The approaches of the
# networks with a part within APPROACH_REACH_M of the cell's box (subsea.APPROACH_M and the tunnel margin), read from
# the cells that box touches: an approach runs on across a map cell's edge, and the cell it runs into may hold none of
# its tunnel. (t1h's portal ramp is gone: a portal with no approach keeps its road as it was.)
APPROACH_JOIN_M = 3.5
APPROACH_BLEND_M = 48.0
APPROACH_WIDEN_M = 1.5      # m a plan's core is wider each side at the mouth of its approach (earthfast MOUTH_*_M)
APPROACH_WIDE_M = 20.0      # m from the approach's line a road that lies on it somewhere and draws away is still lowered
                            # by its cut (less and less: a slip road, a fork's other branch)
APPROACH_REACH_M = 150.0
APPROACH_COS = 0.866        # ... the plan within this of the approach's direction there
PORTAL_YIELD_M = 80.0       # (t1i) m round such a portal a railway's bed yields to the ramped approach (the ramp's reach)
TUNNEL_KEEP_IN_M = 3.0      # (roads.LOW_HOLE_M: a low arch's mouths, flat at its floor)
TUNNEL_KEEP_M = 5.0         # m beside a covered tunnel's road where the ground over it is left ungraded ...
PORTAL_REACH_M = 30.0       # m: the cells this near a tunnel's portal grade it (apply roads_only)
TUNNEL_OWN_MARGIN_M = 30.0  # m round a cell's box: the tunnel parts reaching into it are its plans' (_tunnel_sections)
OVER_TUNNEL_SMALL_M = 0.5   # ... but for a change smaller than this (a road crossing over it, graded flush)
OVER_TUNNEL_APPROACH_M = 1.0  # m: a road ending this near a tunnel's portal is its approach (_cell_own_roads)
# A road over a low arch is held over its cover by its own laws (_over_arches: the road stage, made before the tunnels,
# never saw the arch; roads.arch_raise then raised the ground over the vault through the road: Popoli's street over
# the A25's east tube, a 5 m box 0.04 m under it, a 0.56 m step at each side of the tube). BNE_ARCH_COVER=off: as before.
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


def _tunnel_feature(fid):
    """The map feature of plan fid: a tunnel's plans are named for its sections, "<fid>.<n>#<k>" + TUNNEL_TAG (the map
    part, roads.TunnelProfiles._part_id, then the section), a road's for the feature itself."""
    fid = str(fid)
    if TUNNEL_TAG not in fid:
        return fid
    part = fid.split(TUNNEL_TAG)[0].rsplit("#", 1)[0]
    return part.rsplit(".", 1)[0]


def _note_plans(key, complete):
    _PLANS_COMPLETE[(int(key[0]), int(key[1]), int(key[2]))] = bool(complete)


def plans_complete(keys):
    """Are the plans of every cell of keys held by this process and known complete (_PLANS_COMPLETE)?"""
    return all(_PLANS_COMPLETE.get((int(k[0]), int(k[1]), int(k[2]))) is True for k in keys)


PLAN_SLOW_S = 60.0          # s: a cell's plans still being made this long: its process's stacks to the log (stackdump)

# Junctions: a side road's end takes the height of the road it joins (snap_junctions; mpsteppe's PR #290)
JUNCTION_RANK = {"motorway": 9, "trunk": 8, "primary": 7, "secondary": 6, "tertiary": 5, "unclassified": 4,
                 "residential": 3, "living_street": 2, "service": 1}
JUNCTION_REACH_M = 3.0      # m beyond the joined road's carriageway edge a side road's end still counts as joining it
JUNCTION_END_M = 10.0       # m: a same-class road ending this close to the other's end continues it (no snap)
JUNCTION_TAPER_M = 40.0     # m along the side road the height change is eased in over (half the road when shorter)
JUNCTION_MAX_M = 6.0        # m: a bigger difference is left as it was (bad data; Perm, GitHub #414: 4-5 m steps where a
                            # 30 m DEM smeared an embankment into the junctions)
# A higher-ranked road ending on a lower road's middle (not at its ends: those are the end snap's) is met by the lower
# road: it takes the end's height at the nearest point (eased over JUNCTION_TAPER_M both ways, up to JUNCTION_MAX_M), and
# holds it across the higher road's carriageway + JUNCTION_HOLD_PAD_M, back to its own profile at most
# JUNCTION_HOLD_GRADE steep. The end snap moves only a road's own end onto a road of its rank or higher, so the two
# profiles stayed apart (Mt Fuji, the Subaru Line's 5th station: a secondary ends on the parking lot's service loop,
# 0.70 m higher), and the grade holds the higher road's round end at its height while the lower road gives way over
# YIELD_RAMP_M: a 0.73 m near-vertical edge across the loop. BNE_JUNCTION_MAJOR_END=0 turns it off.
JUNCTION_MAJOR_END_ON = os.environ.get("BNE_JUNCTION_MAJOR_END", "1") != "0"
# The grade guard (grade_guard; docs/new/003_grade-guard): the last pass over a cell's plans. Per class: the steepest
# grade a road of it may have unless the ground itself is steeper there (GUARD_GRADE, over the ground's own + 2 %), and
# the window rule (GUARD_WINDOW: the points WIN_N m before and after standing within WIN_H of each other, the point
# between may not stand more than WIN_H outside them). The ceilings stand over the norms (ДБН В.2.3-4: 3-6 % on a
# motorway, up to 8 % in a town) because the old roads are steeper than the new ones.
GUARD_ON = False   # (an old height pass: gone with the 3D solve)
GUARD_GRADE = {"motorway": 0.06, "trunk": 0.06, "primary": 0.09, "secondary": 0.09, "tertiary": 0.12,
               "unclassified": 0.12, "residential": 0.12, "living_street": 0.18, "service": 0.18}
GUARD_GRADE_OTHER = 0.30    # tracks, paths, anything else
GUARD_LINK_BONUS = 0.02     # a slip road may be this much steeper than its class
GUARD_MOUNTAIN_BONUS = 0.04  # a pass road
GUARD_WINDOW = {"motorway": (50.0, 0.5), "trunk": (50.0, 0.5), "primary": (40.0, 0.75), "secondary": (40.0, 0.75),
                "tertiary": (25.0, 1.0), "unclassified": (25.0, 1.0), "residential": (25.0, 1.0),
                "living_street": (15.0, 1.5), "service": (15.0, 1.5)}
GUARD_WINDOW_OTHER = (10.0, 2.0)
JUNCTION_HOLD_PAD_M = 2.0   # m beyond the joined road's carriageway a side road keeps its height (_hold_junction_corridors)
JUNCTION_HOLD_GRADE = 0.12  # ... and goes back to its own profile at most this steep
# A road's change at a junction eased back to its own profile no longer than it must be (junction_pads): the cosine adds
# at most JUNCTION_EASE_GRADE to the road's own grade (over 40 m whatever the step, a track leaving up a 30 % bank ran
# in a trench 1-2.4 m deep for 30 m, the user 2026-10-29 at -32.0951, 116.03866: "a closer and a bit more aggressive"
# curve), JUNCTION_EASE_MIN_M at least (a small step over a short ease: a kink). (The side road's landing on the joined
# road's surface, and equal-ranked T junctions, are the pads': snap_junctions, in Rust since 1.7.3, is left as it was.)
JUNCTION_EASE_GRADE = float(os.environ.get("BNE_JUNCTION_EASE_GRADE", "0.04"))
JUNCTION_EASE_MIN_M = 30.0


# Roads side by side where the elevation is only the coarse global model (dem.coarse_at: no lidar; GitHub #414, Perm on
# Copernicus' 30 m: service roads 7 m beside the primary stood 4-5 m over it, where Mapillary shows them at grade): a
# lower-ranked road within COARSE_REACH_M of a higher-ranked one's edge eased to its height (equal ranks halfway), less a
# COARSE_MAX_SLOPE cross slope between their edges (a real hillside keeps its fall); over COARSE_MAX_STEP_M apart they
# are taken as truly separated. Rust: earthfast.ease_coarse.
# (off by default: at Perm the trench turned out to be the underpass dip, which this does not touch; an A/B across
# coarse-elevation places comes first, BNE_COARSE_EASE=1 turns it on)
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


# Overpass approach ramps (from KyzoFox's 1.5.4, PR #64). A short bridge over a road had its ends on the ground on both
# sides (the DEM is too coarse for the real approach embankments), and roads.deck_profile_once caps how steeply a deck
# climbs from its ends: the deck over I-20 near Temple, GA reached ~2.5 m over the lanes (trucks hit it, 2026-10-19).
# The roads leading onto such a bridge are now graded up to the height the deck needs, over a smooth ramp, as real
# approach fills are: the bridge's ends (sampled from this graded ground) then sit high enough.
import gradeshapes as _gsh
# Tunnel and bridge grading by interchange (gradeshapes.py): each system of decks and underpasses solved as one shape,
# placed on the ground, the roads leading to it on embankments (or cuts) at their max grade to the ground. Off by
# default: BNE_SHAPES=1. With it the per-bridge approach lifts and ramp envelope are off (the embankments replace them);
# the underpass dips stay (a road under a track at grade over its mapped tunnel: the tunnel face as before).
SHAPES_ON = True            # (the 3D solve: the only height solve there is; BNE_SHAPES no longer switches it)
# (the game's decks: the shapes clear what the meshes draw)
_gsh.HEADROOM_M, _gsh.HEADROOM_MARGIN_M = roadsmod.MIN_BRIDGE_HEADROOM_M, roadsmod.BRIDGE_HEADROOM_MARGIN_M
_gsh.RAIL_HEADROOM_M = roadsmod.RAIL_HEADROOM_M
_gsh.DECK_MIN_DEPTH_M, _gsh.DECK_FULL_DEPTH_M = roadsmod.DECK_MIN_DEPTH, roadsmod.DECK_FULL_DEPTH
_gsh.DECK_SPAN_RATIO = roadsmod.DECK_SPAN_RATIO
_gsh.DECK_MAX_GRADE = roadsmod.DECK_MAX_GRADE
_gsh.RAIL_DECK_DEPTH_M = railwaysmod.RAIL_TOP_M + railwaysmod.DECK_D - railwaysmod.BALLAST_H
_gsh.CAR_PARK_CURVE_M, _gsh.CAR_PARK_SLAB_M = roadsmod.CAR_PARK_CURVE_M, roadsmod.CAR_PARK_SLAB_M
_gsh.CAR_PARK_RAMP_OPEN_GRADE, _gsh.CAR_PARK_RAMP_COVERED_GRADE = roadsmod.CAR_PARK_RAMP_OPEN_GRADE, roadsmod.CAR_PARK_RAMP_COVERED_GRADE
_gsh.CAR_PARK_LANDING_M, _gsh.CAR_PARK_LANDING_GRADE = roadsmod.CAR_PARK_LANDING_M, roadsmod.CAR_PARK_LANDING_GRADE
SHAPES_NEAR_M = 3.0         # m: a plan vertex this near a shape's or a ramp's line takes its height
SHAPES_ALONG_M = 2.0 * _gsh.STEP_M    # m of a line either side of a point: of a road's pieces within reach, the one this
                            # stretch of the line runs along gives the point its height (two sample steps: the chords
                            # a piece is sampled in). The nearest piece alone cannot tell a road's own piece from
                            # another of its levels, which a road winding over itself passes nearer than the chords
                            # of its own piece stand off its line
SHAPES_CELL_STEP_M = 200.0  # m: a line's cells are read this often along it (_shape_at under the 3D solve; cells ~2 km)
SHAPES_BLOCK = 256          # points of a line met with a piece's segments at once (_shape_at: memory on a long line)
# The road laws on every road (roadlaws.py): the cell's finished ground plans under the grade and the vertical curve
# their speed allows (with the shapes: on unless BNE_ROAD_LAWS=off)
ROAD_LAWS_ON = False   # (an old height pass: gone with the 3D solve)
# The ground under a raised road (embankment_flanks): a road the passes lifted over its natural profile (a ramp from a
# deck's end, a solved shape) stands on an embankment whose sides fall at SLOPE_RUN to the natural ground. A plan's own
# transition reaches T_MAX past its core (a 6 m fill at 1:2): a 24 m fill stood on a 12 m wide cliff, and the roads
# beside it ran into its side (Dallas' High Five). The rest of the slope is a flank plan each side: its core tilted at
# 1 / SLOPE_RUN (Plan.bank) from the road's edge down, as wide as the slope needs past T_MAX (in FLANK_STEP_M steps),
# the lowest grade rank, so a road crossing it keeps its own ground (the fill opened for it).
FLANKS_ON = SHAPES_ON and os.environ.get("BNE_FLANKS", "on") != "off"
FLANK_MIN_M = 4.0           # m of slope past T_MAX below which a fill needs no flank
FLANK_STEP_M = 8.0          # m: a flank's width in steps of this (a piece of road per width)
FLANK_TAG = ":flank"
APPROACH_GRADE = float(os.environ.get("BNE_APPROACH_GRADE", "0.05"))   # steepest grade of a ramp (its middle)
APPROACH_MAX_LIFT = 10.0    # m an abutment is raised at most
APPROACH_MIN_LIFT = 0.5     # m: less is left as it is
APPROACH_MIN_RUN = 30.0     # m: the shortest ramp
APPROACH_MAX_RUN = 320.0    # m: the longest ramp
APPROACH_TOUCH_M = 2.5      # m: a road whose end is this close to an abutment leads onto the bridge
APPROACH_MIN_CROSS_M = 6.0  # m: a road crossing a deck closer than this to its end is a junction at grade (not
                            # under it)
                            # is 10-12 m, a road's 6 m rule left it out; without a limit the 6 m rule stands: the
                            # drivability ratchet's Compiegne roundabout dipped under a 7 m rail deck, 89 -> 113, and again
                            # when findground's cost law asked every rail span, 3.9 -> 41.4: a road cannot dip in the
                            # few metres a roundabout's arms leave it; the railways' profile reads the same rule:
                            # railways.AT_GRADE_END_M)
APPROACH_FLAT_M = 20.0      # m from an abutment the deck needs its full clearance (beyond: it may fall at DECK_GRADE)
APPROACH_MARGIN_M = 0.3     # m over the clearance (the deck profile's smoothing takes a little off near its ends)
JUNCTION_RAISE_ON = os.environ.get("BNE_JUNCTION_RAISE", "on") != "off"   # an approach's junction rises with it
JUNCTION_ZONE_M = 40.0      # m from an approach's junction a road's end makes it one of the junction's arms
JR_CAPS = os.environ.get("BNE_JR_CAPS", "on") != "off"      # (its parts apart, for A/B: the junction's arms out of the caps,
JR_TWIN = os.environ.get("BNE_JR_TWIN", "on") != "off"      # a twin standing as high, the junction's roads raised)
# (GitHub #1077: no junction raise at a freeway's own deck, nor for a lift only an elevation model holding the deck over
# the road under asks: _end_lift_raw)
JR_OWN_CLASS = os.environ.get("BNE_JR_OWN_CLASS", "on") != "off"
JR_TRUSTED = os.environ.get("BNE_JR_TRUSTED", "on") != "off"
JR_TRUSTED_HALF_M = 4.0     # m: a deck's half width where its cell has none (the road under is read past it)
# a raised junction is a height, not an offset (GitHub #1043, Wesley Chapel's diverging diamond: its arms climbing 8.6 m
# from a pond to the next junction stood 18 m over the ground there, the decks 13 m over I-75 for its real 7 m): an arm
# end higher than the junction rises only to the junction's height, and an arm is filled to the ramp's surface, less
# where it climbs above its raised end (approach.rs junction_arm_raise, approach_add's fill_z)
# an abutment's approach ramp is a surface too (approach_add's fill_z, smoothed: approach.rs FILL_SMOOTH_M): the road's
# own climb above its end is taken off the ramp; as an offset on top, the bank roads beside Vienna's S1 trench, whose
# ends lie down in the cut, rose 7 m over the bank (GitHub #1083)
# a ground road ending at a deck's joint goes on from it, it does not pass under it (bridge_lifts): a lid junction's arms,
# met by its decks at their joints, asked 8 m of clearance over themselves (S1 Rautenweg, Suedtiroler Platz, #1083)
JOINT_ROADS_ON = os.environ.get("BNE_JOINT_ROADS", "on") != "off"
JOINT_TOL_M = 0.75          # m: a crossing this near a part's end and a ground road's end is that road joining there
# an abutment's lift from the bridge whose end is nearest the road end, not the first within APPROACH_TOUCH_M: a 1.4 m
# deck piece's end took its neighbour's joint 1.4 m off (no lift: its approach stayed down in the cut, #1083)
NEAREST_END = os.environ.get("BNE_NEAREST_END", "on") != "off"
# an abutment whose short approach ends at a junction another deck raises is as high as that junction carries it, for
# the dips under its deck (_end_raised: I-75 dipped 1.6 m under SR 56's decks 11-13 m over it, stub_carried_raise)
JR_UNDER_ON_M = 1.5         # m: a crossing point this near a ground road's line is that road's (_Planner._under_trusted)
JUNCTION_UNDER_CLASSES = {"motorway", "trunk"}     # ... over a road of these classes (a freeway overpass)
JUNCTION_MIN_LIFT = 3.0     # m: an inferred abutment lift this big (or more) raises its junction with it ...
APPROACH_SKIP = ("motorway", "trunk")   # never raised (their links are: _never_raised); the roads over them rise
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
APPROACH_LIDAR_ON = os.environ.get("BNE_APPROACH_LIDAR", "on") != "off"   # (roadz APPROACH_*: Grader._obs)
TWIN_ON = os.environ.get("BNE_APPROACH_TWINS", "on") != "off"
# Nothing lifts the ground under a fast road's deck (ski ramps, 2026-11-17): a motorway's or trunk's abutment is never
# raised (APPROACH_SKIP) though its clearance asks a lift, so a ramp beside its road is no twin of it: its fill keeps
# clear of that road. Counted as rising with it, the 417's exit ramp at Carling Avenue in Ottawa (45.3852 N 75.7383 W)
# stood 4.7 m over the motorway 11 m beside it and its fill lifted the ground under the 417's deck start 1.7 m: a 1.4 m
# crest in 8 m, 3.0 g at 130 km/h. BNE_FAST_DECK_GROUND=on.
FAST_DECK_GROUND = os.environ.get("BNE_FAST_DECK_GROUND", "off") == "on"
TWIN_M = 60.0               # m: another abutment this near whose approach runs beside a ramp ...
TWIN_TOP_TOL_M = 1.0        # m: ... or stands within this of its top already (its fill at the same level)
TWIN_SHARE = 0.5            # ... and is raised at least this share as much rises with it (no cap between them)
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
# over where the last ended, a ramp at every junction (GitHub #266). (BNE_GRADE_CHAIN=off, each part alone, is gone: the 3D
# solve decides the heights, and the switch changed none of them, #406)
CHAIN_JOIN_M = 1.0          # m: two parts' ends this close are one node
CHAIN_TURN_DEG = 35.0       # the part that goes on turns at most this at the node
CHAIN_LOOK_M = 10.0         # m along each part its direction at the node is taken over
# Underpasses (GitHub #138, #142, #126's rule: "the road under gives way"): a ground road crossing under a short
# overpass that is never raised (APPROACH_SKIP classes and links: a motorway's bridge over a local road) dips to the
# deck's height (its abutments' ground, interpolated) minus UNDER_CLEAR_M, falling back at UNDER_GRADE. Lidar terrain
# removes bridges and interpolates across the gap, at about the deck's height: the road under ran 0.7-2.5 m under the
# girders (A28 near Zwolle, I-84 over NE 181st Ave in Portland, I-395 in Springfield VA, 2026-10-22). Never raises.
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
UNDER_MAX_BRIDGE_M = 120.0  # only single short spans (both ends on the ground): a chain's inner ends are no abutments
UNDER_MAX_DROP_M = 8.0      # never lowered more than this (bad data: rather a low bridge than a pit)
# Speed-based vertical curves for a fast road's dip under a deck (ski ramps, 2026-11-17): a cosine ramp at UNDER_GRADE
# bends at 2 grade^2 / depth, 0.95 / depth g at 130 km/h (a 1 m dip throws a car 0.95 g at its crests), and a shallower
# dip is sharper still. A motorway's or trunk's own dip (not a link's) ramps no steeper than keeps that bend under
# 1 / UNDER_SPEED_R of its class (half the sag radius of its design speed, the road revamp plan's relaxed K: 120 / 100
# km/h), never so gentle that it outruns UNDER_MAX_DROP_M's ramp (underpass_offsets' 4th column). Not a primary: a city
# street's long dip ran on through its junctions (downtown Los Angeles by the Four Level, a 0.8 g crest at a corner).
# BNE_UNDER_SPEED=on.
# A road with a height limit under a rail bridge that spans the road's own mapped tunnel (a maxheight sign: Overture's
# vehicle-height access restriction, the "max_height_m" rule) is lowered for the limit itself, its height and
# RAIL_SIGN_MARGIN_M over it under the deck. (Over a plain road the track rises for the limit: railways.plain_underpasses.)
# BNE_RAIL_SIGNED_UNDER=off: the limit is not read.
RAIL_SIGNED_ON = os.environ.get("BNE_RAIL_SIGNED_UNDER", "on") != "off"
LIMIT_NEAR_M = 4.0          # m: a limit's range holds where the road crosses under the bridge when it passes this near
# m: road ends this close are one node of the dip's network (underpass_offsets). At 0.5 m a trunk road whose end the map
# left 1.7 m short of its junction (Tonkin Highway at Morley Drive, Perth, GitHub #915) was not lowered with the
# junction's other roads, 6.1 m down for the underpass: more than snap_junctions takes (JUNCTION_MAX_M), so it stood
# as a 5 m step in 8 m (a 91 % grade) where it met them. Within a lane's width, as the junctions' own reach.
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
# (the 3D solve holds the same rule, a bound on every ground sample: grade3d.laws.lay's lo)
# Where the elevation is lidar, a deck (its ends' ground, as raised) standing less than this over the road crossing
# under it is not at deck height in the data: the lidar has the road's own ground there, and the road keeps it (the deck
# rises instead). Sassafras Way runs on level ground under Pittsburgh's 28th Street Bridge (Street View), the bridge's
# mapped end 0.4 m under it in the lidar; dug 8 m to clear that, its dip ran on through 28th Street and lowered Liberty
# Avenue 3 m into a walled trench (the user's report, 2026-10-29). (Not on the coarse models: no cutting there, BR-381.)
# A deck a source measured (roadz) is as high as measured over the road under it, not its ends' straight line, and the
# road under it needs only real headroom under it (UNDER_MEASURED_HEADROOM_M, not MIN_BRIDGE_HEADROOM_M's guess for an
# unmeasured deck): I-75 dipped 1.5 m under a measured overpass at Findlay, Ohio, flat in the photos, its deck 6.7 m
# over the road (about 5 m under its girders, the US interstate's 16 ft). Measured within UNDER_MEASURED_TOL_M of the
# ends' line or over it (lower is the ground under a removed deck, not a deck).
# m: Europe's least on main roads, never more than the headroom a road with no limit gets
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
# them, never raised. Samples inside another deck (a twin carriageway's, DECK_GROUND_MASK_M round it) are left out.
# Looking across a deck finds no ridge where the deck spans a cut from bank to bank: the elevation holds the deck over
# the road in the cut, and the banks either side stand as high as it (I-90 and the rail lines in the Turnpike's cut
# under the BU Bridge's decks read 8 m, the cut 50 m on 0.3 m, and the 3D block had no answer, fork #318). So along each
# road or track on the ground passing under a deck the ground is also lowered, never raised, to the straight line
# between its own ground UNDER_DECK_SIDE_M past the sides of the decks over it, along its line (deck_capped, as its
# plan reads it; deck_under_strips), across its graded width, with no threshold on the elevation (the coordinator,
# 2026-12-04: the DEM under a deck is not ground, one rule every reader reads). The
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
# ... and under any other short overpass, by what its ramps could not raise it (BR-381 near Pouso Alegre: a local
# road's bridge whose ramps the frontage roads at both ends held down sat ~1 m over the motorway; the 30 m elevation
# data has no cutting under it, and the AI car drove into its abutment wall, 2026-10-25)
# ... and a bridge over a road the map has in a short tunnel there (railways.road_underpasses: the lower road's tunnel,
# an underpass gradesep made open ground included) is never raised: the map says the road under goes below the ground,
# so the elevation at the crossing is the upper road's own, and it is the road under that dips to clear the deck, as
# under a motorway's bridge. Raised over the elevation's reading of the road under (its own level there), the SR17 at
# Popoli stood on 5 m and 8 m approach fills either side of its deck over Via Aldo Moro (42.1779 N 13.8246 E), the deck
# climbing 8 m in 44 m between them, where the road is level with the ground. Not over a motorway's or trunk's tunnel:
# those are never lowered for a street (their own profile, their tunnel networks), and Avenue de Neuilly's deck over the
# Peripherique at Porte Maillot stepped 4.6 m at its abutment. BNE_UNDERPASS_TUNNEL_FIXED=off: as before.
UNDER_TUNNEL_FIXED_ON = os.environ.get("BNE_UNDERPASS_TUNNEL_FIXED", "on") != "off"
# A single-span bridge and the roads under it solved as one height problem (crossings.py; BNE_INTERCHANGE=1, off by
# default): its ends raised, or the roads under it lowered, whichever costs less, from the ground they can be trusted
# for (not lidar's fill under the deck, not an abutment on its slope). Replaces the dip, its lidar exception and the
# ramps for those bridges (a motorway's too); the rules above decide for every other.
import crossings as _xs
# The 3D solve (grade3d, #100): with the shapes on, one solve gives every road, deck, tunnel and track its height
# (_shape_region_calc: grade3d.region), the plans take it (_apply_shapes, "set"), and the passes that set heights of their
# own are the solve's and off: the interchange pipeline, the carriageways' profiles, the underpasses' dips, the snaps,
# welds, corridors, laws and guard, and the railways' bed lattice (railprofile: the tracks' beds are the solve's,
# railways.TRACK_Z_HOOK). BNE_GRADE3D=off: the shapes from the interchange pipeline, as before.
roadsmod.SHAPED_PORTALS = True          # (a tunnel's portals at the solve's height)


XS_ON = _xs.ON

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
# A road under a railway that stays at grade over the road's own mapped short tunnel (_lower_underpasses' `mapped`) keeps its
# dip on its own street, on lidar too (street_runs), with the measured clearance (UNDER_MEASURED_HEADROOM_M), and a run's
# end at a dead end (no other map line within UNDER_DEAD_END_M) is not held at the ground: the run goes on straight past
# it. Spread along the joined roads (underpass_offsets) the dips stopped short at Popoli: the SR17's held 2.5 m by its
# own bridge 134 m away, the service road's 0.2 m by its dead end 38 m away, the residential road beside the track dipped
# 3.3 m under nothing; the trucks hit the railway's decks. Off with BNE_UNDERPASS_MAPPED_RUN=off.
# A short overpass mapped as several parts end to end (a 3 m stub split off at its end, two ways meeting mid-span) is one
# span for the underpass: each part had another joined to it, so none was a single span and the road under kept its
# ground: the M1's bridges near Dundalk 3.3-4 m over the motorway (GitHub #960), an overpass at the trunk's height by
# Orte (#967). Parts joined at a node where only they meet (no branch), the same road or rail kind, are one line here.
                            # deep, ran into the trunk's next structure as a 3 m step in 12 m; left as it was)
                                            # M1's) joined to a span leaves it a single span
# A deck longer than UNDER_MAX_BRIDGE_M with no carriageway profile (a viaduct, a long ramp) was no span for the dips at all,
# and a road crossing under it near an abutment kept its own ground: the deck there is no higher than it climbs from the
# abutment (DECK_MAX_GRADE), 3 m over the road 50 m in, so a truck stood under a 1.7 m ceiling (Popoli's SS17 ramps under the
# A25's 500 m viaduct, Boston's Storrow Drive ramps under the Bowker Overpass' 150-270 m ramps). Such a deck is a span for
# the crossings within UNDER_MAX_BRIDGE_M of either end, its height over them the climb from that end alone (under_deck_reach
# with both ends that end's: the straight line between ends 500 m apart says nothing there); further along it is left
# as it was (a long bridge's middle is not modelled). BNE_UNDERPASS_LONG=off: as before.

# Past a road's abutment end, under the deck, its ground falls at ABUT_UNDER_GRADE where the elevation holds a fill there
# (a short overpass's ends on the approach's fill), else as the abutment's slope, 1 in SLOPE_RUN (grade_points): at
# 8 % alone it stood within a deck's depth across a short span, and a road's cutting under it rose into the girders
ABUT_UNDER_GRADE = 0.08
ABUT_NEAR_M = 14.0          # m from the bridge end the road is checked ...
ABUT_FAR_M = 40.0           # ... against its grade from ABUT_NEAR_M to this far
ABUT_STEEP = 0.15           # a fall this much steeper than that grade, near the end: the valley's side, not the road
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
SEAMS_ON = os.environ.get("BNE_SEAMS", "on") != "off"
                            # level (a wider mouth than the carriageway's own) stands over the street's road no lower than this
                            # rest of their difference is shared between the two approaches (_grade_match) ...
# BNE_DECK_STRUCT=abut (road revamp RS S2b part 2a, structures.ABUT): the decks of one structure side by side share one
# abutment height at each common end (earthfast.structure_abutments; _struct_end, _pin_struct_ends). Off: never read.
STRUCT_ST_ALONE, STRUCT_ST_SHARED, STRUCT_ST_JOINT = 0, 1, 5    # (abutments.rs ST_*)
                            # cell move a wide deck metres, and copies' spans differ by tens of metres)
                            # 73 m, plus the widest deck's half width and its end's margin)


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
    it lead onto a bridge at its (first, last) vertex (grade_points)."""
    __slots__ = ("xy", "z", "half", "bbox", "abut", "cut", "road_half", "rid", "rank", "max_wall", "bank", "steep",
                 "widen", "open_tunnel", "tunnel_section", "surface_width")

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
        self.open_tunnel = False        # a tunnel part's open section: a lower road crossing it eases onto it (_plan_flags)
        self.tunnel_section = False     # a covered tunnel's section in the open: a road beside it keeps its ground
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


def _normals(xy):
    """Unit normals (k, 2) of a polyline's points (the direction from the neighbours). Pure."""
    xy = np.asarray(xy, np.float64)[:, :2]
    if len(xy) < 2:
        return np.zeros((len(xy), 2))
    d = np.gradient(xy, axis=0)
    ln = np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-9)
    return np.stack([-d[:, 1] / ln, d[:, 0] / ln], axis=1)


def plan_roads(frame, parts, elev, abut=None, ext=None, pins=None, cuts=True, coarse=False, obs=None, decks=None,
               rings=None, mouth=None, landings=None, part_ids=None, ext_ids=None, bank_through=None, rough=None):
    """The plans of many (lonlat, spec) parts with one elev call (its cost is per call); abut: per part (start, end)
    flags, the ends leading onto a bridge (fill_abutment); ext: per part (before, after), the lines (k, 2) in the frame
    from its start / end outward along the part the road goes on in (Grader._extensions), or None: their ground is in
    the part's profile smoothing; pins: per part (start, end) heights its ends are held at, or None (Grader._pins: a
    road ending on a more smoothed one meets it at its height); obs(xy (m, 2), spec) -> measured heights (m,) of a
    part's samples (NaN where none) or None: they stand in for the DEM's (roadz.py, on coarse elevation: Grader._obs);
    decks: [(line (k, 2) in the frame, half width)] crossing over the roads, their ground read beside them
    (deck_capped; not on coarse elevation); rings: per part, True for a mapped roundabout's ring (roads.is_ring: not
    banked, RING_LEVEL_ON); mouth: per part (start, end) flags, the ends leading into a tunnel (fill_mouth);
    landings: the fast roads' deck ends round the parts [(approach line (k, 2) from the deck
    end on, class, its parts' lines, the other ground roads' lines round it, its parts' feature ids, the deck's
    direction out (2,))] in the frame
    (FAST_GAP: gap_line, gap_apply), or None; part_ids, ext_ids: the features of the parts and of their extensions (per
    part (before, after), None unknown), whose samples a landing then takes by their road (gap_apply); bank_through(xy
    (2,)) -> bool (BNE_ROADSHAPE=decks: Grader._deck_end_simple): a banked road's end onto a bridge whose deck banks
    with it (a simple structure's, roadshape) keeps its curve's context and is not faded level there. Pure given elev,
    obs and bank_through."""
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
        for out in (ext[j] if ext is not None else (None, None)):
            if out is None or len(out) < 2:
                side.append(np.zeros((0, 2)))
                bank_side.append(np.zeros((0, 2)))
                onto.append(False)
            else:                       # (from the node outward; the node is the part's own end sample)
                bank_side.append(resample(np.asarray(out, np.float64), step)[0][1:])
                # Extra bank geometry must not change longitudinal DEM sampling
                # or the bridge solver's established approach/underpass profiles.
                reach = 3.0 * profile_sigma(spec, coarse) + PROFILE_STEP
                arc = np.r_[0., np.cumsum(dnp.norm(np.diff(out, axis=0), axis=1))]
                if arc[-1] > reach + 1e-8:
                    out = np.vstack([np.asarray(out)[arc < reach], _point_along(out, reach)])
                    onto.append(False)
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
            zx = deck_capped(np.concatenate([before, xy, after]), zx, decks)
        if obs is not None:
            o = obs(xy, spec)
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
            # Filled with the road it goes on in past its other end: a part split at a junction by the bridge alone had
            # too few samples for the grade, and its end stayed at the slope's foot, 6 m under the road (Kurna - Tuhala
            # over Tallinna ringtee, 59.3364 N 24.8239 E, GitHub #684). An extension running onto a bridge's end (the
            # part on the other side of that junction) is filled the same, so the two parts meet.
            for at_end, n_ext in ((False, nb), (True, na)):
                if ab[int(at_end)] or (n_ext and onto[int(at_end)]):
                    zx = fill_abutment(zx, at_end, step)
        if mouth is not None:           # (a road going on past the end, ext, does not end at a mouth there)
            for at_end, n_ext in ((False, nb), (True, na)):
                if mouth[j][int(at_end)] and not n_ext and not ab[int(at_end)]:
                    zx = roadsmod.fill_mouth(zx, at_end, step)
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
                  rough=None if rough is None else rough[j])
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
            # (and down toward the road over the ends of each of its runs as the wall's top comes down there,
            # roads.wall_taper: the cut stood at full height over a tapered wall's top, the bank through its soil top in
            # shards beside the street between the A25's boxes at Popoli, GitHub fork #265)
            low = zmin + roadsmod.WALL_TAPER_LOW_M
            for c in (1, 4):
                cut[:, c] = np.minimum(cut[:, c], zmin + getattr(p, "max_wall", WALL_MAX_H_M))
                run = np.isfinite(cut[:, c])
                if run.any():
                    f = _cut_taper(p.xy, run)
                    cut[run, c] = np.minimum(cut[run, c], low[run] + (cut[run, c] - low[run]).clip(0) * f[run])
            if np.isfinite(cut[:, 0]).any() or np.isfinite(cut[:, 3]).any():
                p.cut = cut


def _cut_taper(xy, run):
    """Per segment of a plan's line xy (k, 2): the wall's height factor (roads.wall_taper) over each run of segments run
    (k - 1,), measured along the run from its first vertex to its last, the mean of a segment's two vertices'. Pure."""
    f = np.zeros(len(run))
    i = 0
    while i < len(run):
        if not run[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(run) and run[j + 1]:
            j += 1
        fv = roadsmod.wall_taper(np.asarray(xy, np.float64)[i:j + 2, :2], np.ones(j - i + 2, bool))
        f[i:j + 1] = 0.5 * (fv[:-1] + fv[1:])
        i = j + 1
    return f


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


def _piece_nodes(nodes, fid, piece):
    """(map nodes, where each lies) of the piece of road feature fid along line piece (its deck, a ground part, a
    tunnel), from _cell_nodes' nodes: the feature's nodes on the stretch the piece covers, (None, None) without them.
    Each piece had all its feature's: Pregerson's HOV connector loops over its own start on its level-2 deck, and
    the deck, holding the node its ground part starts at, was joined there to the ground 12.7 m under it."""
    got = nodes.get(str(fid))
    if got is None:
        return None, None
    _ids, at, s_at, line, s = got
    piece = np.asarray(piece, np.float64)[:, :2]
    if len(piece) < 2 or len(line) < 2:
        return None, None
    a, b = sorted(float(_gsh.proj(line, s, p)[0]) for p in (piece[0], piece[-1]))
    keep = [n for n, sa in enumerate(s_at) if a - _gsh.NODE_EPS_M <= sa <= b + _gsh.NODE_EPS_M]
    if not keep:
        return None, None
    return frozenset(at[n][0] for n in keep), tuple(at[n] for n in keep)


def _signs_of(line, limits):
    """A ground road's height limit for the shapes (gradeshapes Member.limit): q -> the limit its signs hold at a
    crossing q (roads.road_sign_at, the dips' own reading: one rule for both), or None where no sign's range comes
    near the line. Without it the shapes cleared the game's 6.15 m under every deck where the dips cleared the sign's
    3.8 m, two answers for one crossing: the A5 by Heidelberg raised 3 m over a service road for headroom it does not
    have."""
    if not limits or len(line) < 2:
        return None
    lo, hi = line.min(axis=0) - roadsmod.LIMIT_NEAR_M, line.max(axis=0) + roadsmod.LIMIT_NEAR_M
    near = [(xy, h) for xy, h in limits
            if len(xy) >= 2 and (xy.min(axis=0) <= hi).all() and (xy.max(axis=0) >= lo).all()]
    if not near:
        return None
    return lambda q: roadsmod.road_sign_at(near, q)


def profile_median(spec):
    """m: the median window of a road's profile before profile_sigma's smoothing: MEDIAN_M (a dirt road's DIRT_MEDIAN_M);
    with FOLLOW_ON FOLLOW_MEDIAN_M below trunk roads, the roads profile_sigma follows the land on."""
    if spec.kind not in roadsmod.BUILT:
        return DIRT_MEDIAN_M
    if FOLLOW_ON and spec.cls not in ("motorway", "trunk"):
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
    if FOLLOW_ON and spec.cls not in ("motorway", "trunk"):
        return FOLLOW_LINK_SIGMA_M if link else FOLLOW_CLASS_SIGMA_M.get(spec.cls, FOLLOW_CLASS_SIGMA_M["service"])
    if spec.cls in MAJOR_CLASSES and not link:
        return max(SIGMA_M, SIGMA_MAJOR_M)
    return max(SIGMA_M, CLASS_SIGMA_M.get(spec.cls, SIGMA_M)) if not link else SIGMA_M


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


def plan_halves(spec):
    """(carriageway, core) half widths (m) of road spec's grading plan (_plan: Plan.road_half, Plan.half); the walls
    read the same where two roads at other levels meet (roads.retaining_walls, level_boundary). Pure."""
    built = spec.kind in roadsmod.BUILT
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
    return paint / 2, width / 2 + shoulder(spec)


def _plan(xy, z, spec, abut=(False, False), ext=(0, 0), step=PROFILE_STEP, bank_xy=None, bank_ext=None, banked=True,
          coarse=False, bank_abut=None, rough=None):
    """ext: (before, after), samples of z past the part's ends (plan_roads): smoothed with it, then dropped. step: m
    between the samples. bank_xy: the matching extended geometry, trimmed after the curvature/runoff pass. banked
    False: level across (a roundabout's ring)."""
    built = spec.kind in roadsmod.BUILT
    zs = smooth_profile(median_profile(z, step, profile_median(spec)), step,
                        profile_sigma(spec, coarse))[ext[0]:len(z) - ext[1]]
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
    road_half, half = plan_halves(spec)
    plan = Plan(xy[keep], zs[keep], half, abut, road_half=road_half)
    plan.rank = grade_rank(spec)
    plan.max_wall = wall_max_h(spec)
    plan.steep = bool(getattr(spec, "mountain", False))
    bext = ext if bank_ext is None else bank_ext
    b = bank(xy if bank_xy is None else bank_xy, spec, abut if bank_abut is None else bank_abut, bext) \
        if banked else None
    if b is not None:
        if bank_xy is not None:
            b = b[bext[0]:len(bank_xy) - bext[1]]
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
    if not BANK_ON or spec.cls not in BANK_DESIGN or len(xy) < 3:
        return None
    v, f = BANK_LINK if getattr(spec, "link", False) else BANK_DESIGN[spec.cls]
    r_min = v * v / (127.0 * (BANK_E_MAX + f))
    import fast
    fast.require(84, "bank_profile")
    fade = [BANK_FADE_M if (abut[k] or not ext[k]) else 0.0 for k in (0, 1)]
    b = np.asarray(fast._ef.bank_profile(np.ascontiguousarray(np.asarray(xy, np.float64)[:, :2]), float(BANK_E_MAX),
                                         float(r_min), float(BANK_STENCIL_M), float(BANK_RUNOFF_M),
                                         float(fade[0]), float(fade[1])), np.float64)
    step = float(np.median(dnp.norm(np.diff(np.asarray(xy)[:, :2], axis=0), axis=1)))
    if step > 0.0:
        b = smooth_profile(b, step, BANK_SIGMA_M)  # pinned ends keep bridge abutments level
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


def _replan(p, xy, z, abut=None, cut=False):
    """A new Plan of p's road on line xy / heights z (abut: its ends' abutments, p's by default; cut: p's cuttings
    kept, else none), p's other attributes carried over."""
    q = Plan(xy, z, p.half, p.abut if abut is None else abut, p.cut if cut else None, p.road_half)
    q.rid, q.max_wall, q.bank = p.rid, p.max_wall, getattr(p, "bank", None)
    q.rank = getattr(p, "rank", GRADE_RANK_NONE)
    q.steep = bool(getattr(p, "steep", False))
    q.open_tunnel = bool(getattr(p, "open_tunnel", False))
    q.tunnel_section = bool(getattr(p, "tunnel_section", False))
    q.surface_width = getattr(p, "surface_width", False)
    set_widen(q, getattr(p, "widen", None))
    return q


def snap_junctions(plans, specs):
    """A side road's end at a junction takes the height of the road it joins, eased in over
    JUNCTION_TAPER_M along the side road (each road is smoothed on its own: a side road met the main road up to a metre
    off, blended over BLEND_R only: a bump at every turn-off). Plans are changed in place, the higher ranks first, so
    a residential street joining a tertiary road meets it at its already adjusted height. With the coarse easing
    (BNE_COARSE_EASE=1) also the crossings (GitHub #414, Perm: service roads crossing a primary at a shared node stood
    as 4-5 m walls across it): where a road runs over a higher-ranked road's carriageway away from its own ends, it takes
    that road's height there. A higher-ranked road's end on a lower road's middle is met by the lower road
    (JUNCTION_MAJOR_END_ON). plans: [Plan], specs: their Specs. In Rust (earthfast.snap_junctions: 15 CPU-s of a
    teleport's road plans in Python, 2026-10-30)."""
    if not plans:
        return
    rank = np.array([road_rank(sp) for sp in specs], np.int64)
    js = _Junctions(plans)
    changed = js.snap(rank)
    # (a road joining one that the hold changed meets it at its new height: snapped again)
    if _hold_junction_corridors(js, rank, changed):
        _hold_junction_corridors(js, rank, js.snap(rank))
    js.store()


class _Junctions:
    """snap_junctions' plans as earthfast's flat arrays, made once for all its passes (each pass made them again:
    0.2-0.4 CPU-s per 16 road tiles), their heights kept here between the passes; store() puts them back on the plans
    changed."""

    def __init__(self, plans):
        import fast
        fast.require(306, "the junctions' heights")
        self.plans = plans
        n = [len(p.xy) for p in plans]
        self.off = np.concatenate([[0], np.cumsum(n)]).astype(np.int64)
        self.xy = np.ascontiguousarray(np.concatenate([np.asarray(p.xy, np.float64)[:, :2] for p in plans])
                                       .reshape(-1, 2))
        self.z = np.ascontiguousarray(np.concatenate([np.asarray(p.z, np.float64) for p in plans]))
        self.half = np.array([p.road_half for p in plans], np.float64)
        self.abut = np.array([[bool(p.abut[0]), bool(p.abut[1])] for p in plans], np.uint8).reshape(-1, 2)
        self.boxes = np.ascontiguousarray(np.array([q.bbox for q in plans], np.float64).reshape(-1, 4))
        self.touched = np.zeros(len(plans), bool)

    def snap(self, rank):
        """One pass of earthfast.snap_junctions; the plans it changed (bool array)."""
        import fast
        self.z, changed = fast._ef.snap_junctions(self.xy, self.z, self.off, rank, self.half, self.abut, self.boxes,
                                                  JUNCTION_REACH_M, JUNCTION_END_M, JUNCTION_TAPER_M, JUNCTION_MAX_M,
                                                  False, bool(JUNCTION_MAJOR_END_ON),
                                                  JUNCTION_HOLD_PAD_M, JUNCTION_HOLD_GRADE)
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


LEG_RID_SHIFT = 44           # PlanPack: a pass road's leg (between hairpins) as rid + leg << this (rids < 2^41; earthfast's
                             # LEG_ROAD_MASK alike)
HAIRPIN_FOLD_RATIO = 0.5      # hairpin_cores: a point of the road's own line this much nearer than along it is another leg


def _core_hits(pts, segs, own):
    """bool (m,): which of pts (m, 2) lie in the core of a plan other than own; segs: (plan, a, b, half, lo, hi) of
    every plan's segments, as arrays."""
    SN, SA, SB, SH, SLO, SHI = segs
    hit = np.zeros(len(pts), bool)
    if not len(SN) or not len(pts):
        return hit
    lo, hi = pts.min(0), pts.max(0)
    sel = np.flatnonzero((SN != own) & (SHI[:, 0] >= lo[0]) & (SHI[:, 1] >= lo[1]) & (SLO[:, 0] <= hi[0]) &
                         (SLO[:, 1] <= hi[1]))
    if not len(sel):
        return hit
    a, ab, h = SA[sel], SB[sel] - SA[sel], SH[sel]
    den = np.maximum((ab * ab).sum(1), 1e-12)
    for c0 in range(0, len(pts), 256):
        q = pts[c0:c0 + 256]
        t = np.clip(((q[:, None] - a[None]) * ab[None]).sum(2) / den[None], 0.0, 1.0)
        d = dnp.hypot(*(a[None] + ab[None] * t[..., None] - q[:, None]).transpose(2, 0, 1))
        hit[c0:c0 + 256] = (d < h[None]).any(1)
    return hit


def embankment_flanks(plans, specs, bases):
    """[(fid, Plan)]: the flanks of the raised roads among plans ([(fid, Plan)], specs and bases (their natural
    profiles) alike): where a road stands more than (T_MAX + FLANK_MIN_M) / SLOPE_RUN over its natural profile, a plan
    each side whose core is the embankment's slope from the road's core edge down at 1 / SLOPE_RUN, rank 0. Its width
    at a vertex is the slope's whole run down to the natural ground there, rounded down to FLANK_STEP_M (the plan's
    own transition takes the rest): never under the ground. A piece reaches a vertex into its neighbours only where
    they are as wide (a 112 m flank reached over a vertex 22 m lower and dug 22 m under the motorway beside it), and a
    flank stops where its band covers another road's core (it painted over a motorway beside the fill). Pure."""
    out = []
    parts = []
    for n, (_fid, p) in enumerate(plans):
        xy = np.asarray(p.xy, np.float64)[:, :2]
        if len(xy) >= 2:
            parts.append((np.full(len(xy) - 1, n), xy[:-1], xy[1:], np.full(len(xy) - 1, float(p.half))))
    if parts:
        SN, SA, SB, SH = (np.concatenate([q[k] for q in parts]) for k in range(4))
        segs = (SN, SA, SB, SH, np.minimum(SA, SB) - SH[:, None], np.maximum(SA, SB) + SH[:, None])
    else:
        segs = (np.zeros(0, int),) + (np.zeros((0, 2)),) * 2 + (np.zeros(0),) + (np.zeros((0, 2)),) * 2
    for n, ((fid, p), sp) in enumerate(zip(plans, specs)):
        if sp is None or TUNNEL_TAG in str(fid) or n >= len(bases):
            continue
        xy = np.asarray(p.xy, np.float64)[:, :2]
        z = np.asarray(p.z, np.float64)
        b = np.asarray(bases[n], np.float64)
        if len(xy) < 2 or len(b) != len(z):
            continue
        total = SLOPE_RUN * (z - b)                 # (m of slope from the core's edge down to the natural ground)
        need = total - T_MAX                        # (past the plan's own transition)
        if float(need.max()) < FLANK_MIN_M:
            continue
        width0 = np.where(need >= FLANK_MIN_M, np.floor(total / FLANK_STEP_M) * FLANK_STEP_M, 0.0)
        seg = np.diff(xy, axis=0)
        nrm = np.stack([-seg[:, 1], seg[:, 0]], axis=1)
        nrm /= np.maximum(dnp.hypot(nrm[:, 0], nrm[:, 1]), 1e-9)[:, None]
        vn = np.zeros_like(xy)
        vn[:-1] += nrm
        vn[1:] += nrm
        vn /= np.maximum(dnp.hypot(vn[:, 0], vn[:, 1]), 1e-9)[:, None]       # (each vertex's normal, to its left)
        for side in (1.0, -1.0):        # (left: the slope falls to its left; right: rises to its left)
            width = width0.copy()
            on = np.flatnonzero(width > 0)
            for f in (0.25, 0.5, 0.75, 1.0):        # (across the band: another road's core in it, no flank there)
                pts = xy[on] + side * (p.half + f * width[on])[:, None] * vn[on]
                width[on[_core_hits(pts, segs, n)]] = 0.0
            k = 0
            while k < len(xy):
                if width[k] <= 0:
                    k += 1
                    continue
                j = k
                while j + 1 < len(xy) and width[j + 1] == width[k]:
                    j += 1
                w = float(width[k])
                a = k - 1 if k > 0 and width[k - 1] >= w else k        # (a vertex more each side where it is as wide)
                e = j + 1 if j + 1 < len(xy) and width[j + 1] >= w else j
                if e - a >= 1:
                    c = p.half + w / 2.0
                    q = Plan(xy[a:e + 1] + side * c * vn[a:e + 1], z[a:e + 1] - (w / 2.0) / SLOPE_RUN, w / 2.0,
                             road_half=w / 2.0)
                    q.bank = np.full(e - a + 1, -side / SLOPE_RUN)
                    q.rid = road_id(str(fid) + FLANK_TAG + ("L" if side > 0 else "R") + str(k))
                    q.rank = 0
                    out.append((str(fid) + FLANK_TAG, q))
                k = j + 1
    return out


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


def _twin_trimmed(secs, portals=None):
    """secs ([(fid, spec, xy, z, kind)]) with the covered sections of twin tunnels (roads.twin_tunnels: side by side,
    one tube round both) cut to the stretch they share: one twin's portal a few metres deeper than the other's, the
    other's ground kept as it is over it (TUNNEL_KEEP_M wide) left the deeper one's approach on the hill there, its road
    mesh a wedge up into their shared mouth (Réunion's Route des Tamarins, GitHub #84). A tube's covered run (its
    covered sections one after the other, each joined to the next) is paired and cut whole, at its portals only: an end
    is cut back to its twin's where both are portals (portals: _tunnel_sections', {(fid, end's xy rounded): is a
    portal}; None: every end is one); a section ends where it is cut. Paired section by section, the sections a tube
    has under a deck (roads.under_ceiling) were cut at their joins, gaps of 7-8 m in the covers inside the hill, each
    taken for an entrance, and a short section paired with its twin's last was cut back to that twin's portal: the
    ground at a service road's deck end over them went down to the tubes' floor, a 6.8 m step (Porte Maillot's
    9eeccc1a, #269). Pure."""
    runs = []               # [[index in secs]]: the covered runs
    for n, sec in enumerate(secs):
        if not sec[4] or len(sec[2]) < 2:
            continue
        base, _, k = str(sec[0]).rpartition("#")
        if runs:
            pn = secs[runs[-1][-1]]
            pb, _, pk = str(pn[0]).rpartition("#")
            if (pb == base and pk.isdigit() and k.isdigit() and int(k) == int(pk) + 1
                    and np.allclose(np.asarray(pn[2])[-1], np.asarray(sec[2])[0], atol=1e-6)):
                runs[-1].append(n)
                continue
        runs.append([n])
    if len(runs) < 2:
        return secs
    parts, spans = [], []   # (each run as twin_tunnels takes a part; each run's sections' [start, end) in its points)
    for run in runs:
        xs, zs, sp, at = [], [], [], 0
        for q, n in enumerate(run):
            xy, z = np.asarray(secs[n][2], np.float64), np.asarray(secs[n][3], np.float64)
            if q:
                xy, z, at = xy[1:], z[1:], at - 1       # (a join is one point, its section's last and the next's first)
            sp.append((at, at + len(np.asarray(secs[n][2]))))
            at += len(np.asarray(secs[n][2]))
            xs.append(xy)
            zs.append(z)
        parts.append((secs[run[0]][0], secs[run[0]][1], np.concatenate(xs), np.concatenate(zs), 0.0))
        spans.append(sp)
    out = list(secs)

    def mouth(q, at):
        n = runs[q][0 if at == 0 else -1]
        xy = np.asarray(secs[n][2], np.float64)
        return True if portals is None else bool(portals.get((str(secs[n][0]), tuple(np.round(xy[at], 3))), True))
    for i, j, _mid, _w in roadsmod.twin_tunnels(parts):
        for a, b in ((i, j), (j, i)):
            xa, xb = parts[a][2], parts[b][2]
            ub = xb[-1] - xb[0]
            ub = ub / max(float(dnp.hypot(*ub)), 1e-9)
            t = dnp.matmul(xa - xb[0], ub)                   # along b, from its start
            outside = [(t < 0.0) & mouth(b, 0), (t > float(dnp.matmul(xb[-1] - xb[0], ub))) & mouth(b, -1)]
            lo, hi = 0, len(t) - 1
            for side in outside:            # (the run past b's portal from each of a's ends that is a portal itself)
                if mouth(a, 0):
                    while lo <= hi and side[lo]:
                        lo += 1
                if mouth(a, -1):
                    while hi >= lo and side[hi]:
                        hi -= 1
            if hi - lo < 1 or (lo == 0 and hi == len(t) - 1):
                continue
            for n, (s0, s1) in zip(runs[a], spans[a]):
                fid, spec, xy, z, kind = out[n]
                k0, k1 = max(lo, s0) - s0, min(hi + 1, s1) - s0     # (its points within the run's kept stretch)
                k1 = max(k1, k0)
                out[n] = (fid, spec, np.asarray(secs[n][2])[k0:k1], np.asarray(secs[n][3])[k0:k1], kind)
    return out


_UNSET = object()


# .n: the cells this thread read as nothing (their fetch failed a moment ago, RETRY_S): a plan set made over one is not
# kept, whichever thread planned the cell before the set was put in (_plan_set, tq390)
_GAPS = threading.local()
_MAKING = threading.local()     # .stack: the fault scopes of the kept answers this thread is making now (_marked)


def _union_marks(marks):
    """The marks (revisit.marks_of's (short, lidar, stand-in); None: none) of several kept answers read together, as
    one: each kind that any of them has."""
    got = [m for m in marks if m]
    return tuple(any(m[i] for m in got) for i in range(3))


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
            revisit.replay(m)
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


# No handler goes on with a fallback: the error goes up, to be found and its source fixed, not a cell planned without
# it (the user, 2026-11-27: "we should not trap exception at this stage so we can capture errors"). BNE_STRICT=off: the
# fallbacks of _caught as they were.
STRICT = os.environ.get("BNE_STRICT", "on") not in ("0", "off")


def _caught(e):
    """In a handler that goes on with a fallback ("... rather than no grading"): pools.Abandoned goes on up (a job of
    a place the player left is never planned on). Any other error makes what is built on the fallback short
    (revisit.fault: not kept for later visits, made again), whatever its type: a malformed survey array raises a
    ValueError or IndexError deep in a kernel as readily as a failed read raises an OSError, and a fallback kept as
    complete would stay after the source was repaired. Only the few errors of _COMPUTED, in a making that read
    nothing short, leave it persistable; those are logged with the cell (WARNING), to be found and fixed: marked
    short, a place with one would never be kept, which costs speed and never a wrong world."""
    if type(e).__name__ in ("Abandoned", "SolveMissing", "NotSolved") or STRICT:
        raise e                 # (the 3D solve's faults: its heights or none, never a fallback)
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


def _deck_segments(decks, pad):
    """Every deck's segments as arrays once, for _under_decks: (a, b, reach: its half width + pad, the first of its
    deck's, the last of its deck's, its deck's first and last points); decks [(line (k, 2), half width)]."""
    decks = [(np.asarray(ln, np.float64)[:, :2], float(h)) for ln, h in decks if len(ln) >= 2]
    if not decks:
        return (np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0), np.zeros(0, bool), np.zeros(0, bool),
                np.zeros((0, 2)), np.zeros((0, 2)))
    return (np.concatenate([ln[:-1] for ln, _h in decks]), np.concatenate([ln[1:] for ln, _h in decks]),
            np.concatenate([np.full(len(ln) - 1, h + pad) for ln, h in decks]),
            np.concatenate([np.arange(len(ln) - 1) == 0 for ln, _h in decks]),
            np.concatenate([np.arange(len(ln) - 1) == len(ln) - 2 for ln, _h in decks]),
            np.concatenate([np.repeat(ln[:1], len(ln) - 1, axis=0) for ln, _h in decks]),
            np.concatenate([np.repeat(ln[-1:], len(ln) - 1, axis=0) for ln, _h in decks]))


def _under_decks(xy, segs):
    """bool (n,): the points of xy (n, 2+) under a deck (segs: _deck_segments): within its reach of its line, beside
    it, not past its ends, and not at them. Past a deck's end is the ground it ends on, not under it: counted under (the
    disc of its reach round its end), a motorway branch leaving its node 15 m past the High Five's 15 m wide deck could
    only go down, 2.8 m under the main road on the abutment's fill it landed on there, and Pregerson's motorway 8 m past
    a deck's start 2.4 m under its own: neither network had an answer, each left as it was. At its end (within
    gradeshapes.JOIN_M of it, where the shapes' systems have it meet a road: the deck's end is at that road's height)
    there is no headroom to keep: a street through the node of a Paris bridge's end (48.9052 N 2.2876 E) could only go
    down from its own plan, 9 mm under the secondary road the deck's end puts at its ground, the road laws' network
    of 66 chains without an answer. Pure."""
    xy = np.asarray(xy, np.float64)[:, :2]
    out = np.zeros(len(xy), bool)
    SA, SB, SH, SF, SL, EA, EB = segs
    if not len(SA) or not len(xy):
        return out
    lo, hi = xy.min(0), xy.max(0)
    blo, bhi = np.minimum(SA, SB) - SH[:, None], np.maximum(SA, SB) + SH[:, None]
    sel = np.flatnonzero((bhi[:, 0] >= lo[0]) & (bhi[:, 1] >= lo[1]) & (blo[:, 0] <= hi[0]) & (blo[:, 1] <= hi[1]))
    if not len(sel):
        return out
    a, b, h = SA[sel], SB[sel], SH[sel]
    ab = b - a
    t = ((xy[:, None] - a[None]) * ab[None]).sum(2) / np.maximum((ab * ab).sum(1), 1e-12)[None]
    past = (SF[sel][None] & (t < 0.0)) | (SL[sel][None] & (t > 1.0))
    meet = _gsh.JOIN_M
    at_end = (dnp.hypot(*(xy[:, None] - EA[sel][None]).transpose(2, 0, 1)) <= meet) \
        | (dnp.hypot(*(xy[:, None] - EB[sel][None]).transpose(2, 0, 1)) <= meet)
    t = np.clip(t, 0.0, 1.0)
    d = dnp.hypot(*(a[None] + ab[None] * t[..., None] - xy[:, None]).transpose(2, 0, 1))
    out[((d <= h[None]) & ~past & ~at_end).any(1)] = True
    return out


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
        self.urban = getattr(store, "urban", None)      # (the build's land cover: the widths it paints, PlanStore)
        self.cells = {}
        self.failed = {}        # cell key -> monotonic time of the last failed fetch
        self.lock = threading.Lock()
        self.key_locks = {}     # cell key -> Lock: one thread plans a cell, the others wait for it
        self.covers = {}        # cell key -> [(xy (k, 2), half width, tunnel feature)]: the tunnels whose ground over them stays
        self.keeps = {}         # cell key -> [(xy (k, 2), half width)]: the UNGRADED roads' carriageways
        self.opens = {}         # cell key -> [(xy (k, 2), Spec)]: the tunnels' open sections (roads in the open)
        self.dgcells = {}       # cell key -> the corrected decks within reach of it (_cell_deck_patches)
        self.unders = {}        # cell key -> its roads' decks as the 3D solve laid them (_deck_unders)
        # (cell key -> its road stage's plans, where its plans replaced some of them (an underwater tunnel's approaches
        # lowered under their own ids, _approach_plans): what a tunnel's portals are graded by, _cell_road_plans)
        self.stages = {}
        # (cell key -> the marks (revisit.marks_of's) of its plans / road stage made short of something, this session's:
        # whatever reads them is short, or not kept, as they are, _short_read; their own plans not kept for later visits)
        self.short = {}
        self.stage_short = {}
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
            short = src.short.get(key)     # (its marks, or None)
            keeps, covers, opens = src.keeps.get(key, []), src.covers.get(key, []), src.opens.get(key, [])
            dg = src.dgcells.get(key, [])
            stage = src.stages.get(key)
        un = src._cell_unders(key)
        import geotiles

        def m(xy):
            return geotiles.world_xy_map(src.frame, self.frame, xy)
        got = ([(fid, mapped_plan(p, m)) for fid, p in plans], [(m(xy), hw) for xy, hw in keeps],
               [(m(c[0]),) + tuple(c[1:]) for c in covers], [(m(xy), sp) for xy, sp in opens],
               [(dk, m(line), half, rows) for dk, line, half, rows in dg])
        with self.lock:
            if short:
                self.short[key] = short
            if stage is not None:
                self.stages.setdefault(key, [(fid, mapped_plan(p, m)) for fid, p in stage])
            self.cells.setdefault(key, got[0])
            self.keeps.setdefault(key, got[1])
            self.covers.setdefault(key, got[2])
            self.opens.setdefault(key, got[3])
            self.dgcells.setdefault(key, got[4])
            if un is not None:
                self.unders.setdefault(key, [(np.c_[m(ln[:, :2]), ln[:, 2]], half) for ln, half in un])
            return self.cells[key]

    def _marks_at(self, memo, key):
        """With self.lock held, as self.<memo>[key] is put in: its marks, from the scope of the making this thread is
        in (_marked's, _MAKING): read short of something, on the lidar rule; none when it was made complete (or put in
        outside any making: nothing to say of it)."""
        import revisit
        st = getattr(_MAKING, "stack", None)
        marks = self.__dict__.setdefault("_marks", {})
        b = st[-1] if st else None
        m = revisit.marks_of(b) if b is not None else None
        if m:
            marks[(memo, key)] = m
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
        short (or not kept) too (revisit.replay, in this thread: its own builds alone)."""
        with self.lock:
            marks = _union_marks([self.short.get(k) for k in keys] + [self.stage_short.get(k) for k in keys])
            reads = ([(k, "memo" if k in self.short else "stage") for k in keys
                      if k in self.short or k in self.stage_short] if any(marks) and jobtrace.ON else None)
        if any(marks):
            if jobtrace.ON and reads:   # (BNGE_JOBTRACE, tq457: each short plan / stage read, its reader's job)
                for k, src in reads:
                    jobtrace.plan_read(k, src)
            import revisit
            revisit.replay(marks)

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
                # (another process's, made short of something: read so, its stand-ins as stand-ins)
                sm = self.shared.is_short(key)
                if sm and jobtrace.ON:      # (BNGE_JOBTRACE, tq457: that read, its reader's job)
                    jobtrace.plan_read(key, "shared")
                revisit.replay(sm)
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
                    if got is not None:     # (plans, keeps, covers, opens, corrected decks, the solve's decks, road stage or None)
                        got = tuple(got[:4]) + (dg, self._deck_unders(key), got[4] if len(got) > 4 else None)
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
                    self.short[key] = revisit.marks_of(b)     # (whole: its stage's short mark is dropped with the stage, below)
            if not whole and revisit.SITES:
                log.info("revisit: cell %s's plans made short: %s", key, b.why_not())
            if mine:        # (kept for later visits too when complete: nothing it read failed or was missing)
                self.shared.store(key, *got[:6], stage=got[6] if len(got) > 6 else None, persist=whole,
                                  marks=revisit.marks_of(b))
                refused = getattr(self.shared, "refused", None)
                if whole and refused is not None and refused(key):
                    # (planned across a change of the map data's versions: short here too, plancache.store)
                    _note_plans(key, False)
                    with self.lock:
                        self.short[key] = (True, False, False)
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
        # (and without the decks the solve laid: made here too)
        un = got[5] if len(got) > 5 and got[5] is not None else self._deck_unders(key)
        stage = got[6] if len(got) > 6 else None
        with self.lock:
            self.unders.setdefault(key, un)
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
                self.stage_short.pop(key, None)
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
            portals, arches = {}, {}
            secs = self._tunnel_sections(feats, key, portals=portals, arches=arches)
            # (a road over a low arch: the 3D solve cleared it over the tunnel, whose floor is the solve's too)
            covered = {f.rsplit("#", 1)[0] for f, _s, _xy, _z, k in secs if k}
            for fid, spec, xy, z, k in secs:
                if k == 0:
                    # (graded over its road's carriageway and shoulders as the road on the ground beside it is, the
                    # same halves either side of a portal (plan_halves): a trench at its tube's width made the blend
                    # of two carriageways side by side jump there, a 0.25 m step on a wheel track at Vienna A23's
                    # portal, GitHub fork #231; the SOP: the earth is cut wide enough for the whole road, #408)
                    road_half, half = plan_halves(spec)
                    p = Plan(xy, z, half, road_half=road_half)
                    p.rank = grade_rank(spec)
                    # (a tunnel part open all along, no cover anywhere over it: the map's underpass under a deck or lid
                    # the elevation leaves out. A road crossing it is that deck, mapped on the ground over the tunnel:
                    # it eases onto the held carriageway whatever its class, gradebins OPEN_TUNNEL (Kennedybruecke in
                    # Vienna: a bus lane stepped 1.2 m down to it, GitHub #1169). An open stretch by a portal is a real
                    # trench, the roads beside it on the cover: they keep their ground)
                    p.open_tunnel = OPEN_TUNNEL_EASE and fid.rsplit("#", 1)[0] not in covered
                    # (and that trench, the tunnel covered elsewhere: the streets along its top keep their ground past
                    # its painted edge whatever the rank gap, gradebins TUNNEL. Within it a primary beside a trunk took
                    # the side ease down toward the floor 5 m under it: its lanes tilted 1-3.5 m toward the trench, the
                    # trucks on it in the ground at the kerb, a 5 m pit in it where it passed a portal)
                    p.tunnel_section = BESIDE_TRENCH_KEEPS and not p.open_tunnel
                    plans.append((fid + TUNNEL_TAG, p))
            if roadsmod.UNDERWATER_BOX:
                plans = self._approach_plans(plans, self._approach_profiles(key))
            plans.extend(self._mouth_plans(secs, portals))
            covers = [(xy, spec.width / 2 + TUNNEL_KEEP_M, _tunnel_feature(f + TUNNEL_TAG))
                      for f, spec, xy, _z, k in _twin_trimmed(secs, portals) if k and len(xy) >= 2]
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
            short = self.stage_short.get(key)     # (with the stage itself: its cell planned whole a moment later clears it)
            kl = self.__dict__.setdefault("_road_stage_locks", {}).setdefault(key, threading.Lock())
        if got is not None:
            self._stage_read(key, short)
            return got
        with (jobtrace.locked("l_stage", kl) if jobtrace.ON else kl):
            with self.lock:
                got = memo.get(key)
                short = self.stage_short.get(key)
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
                            self.stage_short[key] = revisit.marks_of(b)
                        else:
                            self.stage_short.pop(key, None)
                        memo[key] = got
                        while len(memo) > self.ROAD_STAGES_KEPT:
                            memo.popitem(last=False)
                    if mine:
                        try:
                            self.shared.stage_store(key, got[1], got[2], revisit.marks_of(b), deck_patches_id(dg))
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
        """Cell key's road stage as another process of the run made it (plans, keeps; short: the marks of one made short
        of something (revisit.marks_of's; True: a fault other than a stand-in), read so; decks: the identity of the corrected decks it was made under, checked against this process's own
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
                self.stage_short[key] = (True, False, False) if short is True else tuple(short)
            else:
                self.stage_short.pop(key, None)
            got = memo.setdefault(key, got)
            while len(memo) > self.ROAD_STAGES_KEPT:
                memo.popitem(last=False)
            short = self.stage_short.get(key)
        self._stage_read(key, short, "adopt")
        return got

    def _stage_read(self, key, marks=False, src="stage"):
        """Cell key's road stage read from memory: made short of something, the reader is short (or not kept) too
        (_short_read). marks: its marks as read in the same hold of the lock as the stage (tq390; False: read here).
        src: BNGE_JOBTRACE's plan_read source (stage: a memoized stage; adopt: another process's stage taken here,
        _stage_adopt)."""
        if marks is False:
            with self.lock:
                marks = self.stage_short.get(key)
        if marks:
            if jobtrace.ON:     # (BNGE_JOBTRACE, tq457: that read, its reader's job)
                jobtrace.plan_read(key, src)
            import revisit
            revisit.replay(marks)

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
                    got = (kept[6] if len(kept) > 6 and kept[6] is not None else
                           [(fid, p) for fid, p in kept[0] if TUNNEL_TAG not in fid])
                    marks = self.shared.is_short(key)  # (another process's, made short of something)
                    if marks:
                        with self.lock:
                            self.short[key] = marks
                        if jobtrace.ON:     # (BNGE_JOBTRACE, tq457: that read, its reader's job)
                            jobtrace.plan_read(key, "shared_load")
                        import revisit
                        revisit.replay(marks)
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
            specs = roadsmod.road_specs(feats, self.urban, self.widths)
            placement = roadsmod.placement_context([feats], self.urban, self.widths)     # (as the road tiles draw them)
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
            if ABUT_FILL_ON and parts:
                try:
                    pe = np.array([[r[0], r[-1]] for r, _sp in parts], np.float64).reshape(-1, 2)
                    e, n, _ = self.frame.geodetic_to_enu(pe[:, 1], pe[:, 0], 0.0)
                    abut = self._abut_ends(key, np.stack([np.asarray(e), np.asarray(n)], axis=1)).reshape(-1, 2)
                except Exception as e:      # no fills rather than no grading
                    _caught(e)
                    log.debug("grading: abutments of %s: %s: %s", key, type(e).__name__, e)
            mouth = None
            try:
                mouth = self._mouth_ends(parts) if parts else None
            except Exception as e:      # the elevation's own ends rather than no grading
                _caught(e)
                log.debug("grading: tunnel mouths of %s: %s: %s", key, type(e).__name__, e)
            ext = pins = ext_ids = None
            if parts:
                try:
                    self._chain_cands(key, feats, specs)        # (this cell's own: its specs are at hand)
                    if FAST_GAP:        # (and the extensions' own roads: a sample's provenance, gap_apply)
                        ext, ext_ids = self._extensions(parts, ids, with_ids=True)
                    else:
                        ext = self._extensions(parts, ids)
                    pins = self._pins(parts, ids, ext, key)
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
            coarse = False
            through = self._deck_end_simple if roadshape.DECKS else None
            for fid, part, cl, p in zip(ids, parts, clipped, plan_roads(self.frame, parts, self.elev, abut, ext, pins,
                                                                         coarse=coarse, obs=self._obs(key),
                                                                         decks=self._decks_near(key), rings=rings,
                                                                         mouth=mouth, landings=landings, part_ids=pids,
                                                                         ext_ids=ext_ids, bank_through=through,
                                                                         rough=rough)):
                if p is not None:
                    p.rid = road_id(fid)
                    fi = feats.index(fid)
                    # (the graded core follows every road's tapers, roads.road_tapers)
                    if fi >= 0:
                        la, lo, _ = self.frame.enu_to_geodetic(p.xy[:, 0], p.xy[:, 1], 0.)
                        tp = roadsmod.road_tapers(feats, self.urban, self.widths)[fi]
                        ws = roadsmod.taper_widths(part[1].width, tp, lo, la)
                        if ws is not None:
                            set_widen(p, (ws - part[1].width) / 2.)
                    plans.append((fid, p))
                    pspecs.append(part[1])
                    pclip.append(cl)
                    pparts.append((fid, part[1], part[0]))
            bases = [np.array(p.z, np.float64) for _f, p in plans]
            if plans:           # the roads' heights: the 3D solve's lines (grade3d), no other pass and no fallback
                self._apply_shapes(plans, pspecs, key)
            if FLANKS_ON and plans and bases is not None:
                try:            # the ground under the raised roads: their embankments' sides (embankment_flanks)
                    fl = embankment_flanks(plans[:len(pspecs)], pspecs, bases)
                    plans.extend(fl)
                    pclip.extend([True] * len(fl))
                    if fl:
                        log.info("grading: %d embankment flanks in %s", len(fl), key)
                except Exception as e:      # the roads' own transitions rather than no grading
                    _caught(e)
                    log.warning("grading: embankment flanks of %s: %s: %s", key, type(e).__name__, e)
            if plans:
                try:            # a pass road's widened hairpins (roads.HAIRPIN_*): its core wider round each
                    hairpin_cores(plans, pspecs, self.frame)
                except Exception as e:      # the road's own core rather than none
                    _caught(e)
                    log.debug("grading: hairpins of %s: %s: %s", key, type(e).__name__, e)
            if LEVEL_WALLS_ON and plans:
                try:            # roads side by side at other levels: one line between them, a wall's (level_walls)
                    level_walls(plans, pspecs, lambda i: self._plan_edges(*plans[i], key))
                except Exception as e:      # each road's own core rather than no grading
                    _caught(e)
                    log.debug("grading: level walls of %s: %s: %s", key, type(e).__name__, e)
            if ABUT_WALLS_ON and plans:
                try:            # a deck's end on another road's lanes: the wall across it (abutment_walls)
                    abutment_walls(plans, pspecs, self._ground_line)
                except Exception as e:      # the road's own core rather than no grading
                    _caught(e)
                    log.debug("grading: abutment walls of %s: %s: %s", key, type(e).__name__, e)
            if FILL_WALLS_ON and plans:
                try:            # the earthwork the grading makes beside the roads: a wall over its edge (fill_walls)
                    fill_walls(plans, pspecs, self._raw_at)
                except Exception as e:      # the blend as before rather than no grading
                    _caught(e)
                    log.debug("grading: fill walls of %s: %s: %s", key, type(e).__name__, e)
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
                    import roadends
                    epads = roadends.corner_pads(roadends.rows_of(pparts, self.frame), self.frame)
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
                    # (no motorway or trunk: they have no level crossings, and a track in a freeway's median whose
                    # modelled carriageway reaches over it keeps its bed, Perth's Kwinana Freeway)
                    cways = [(np.asarray(q.xy, np.float64)[:, :2], np.asarray(q.z, np.float64), q.road_half)
                             for (_f, q), sp in zip(plans[:len(pspecs)], pspecs)
                             if TUNNEL_TAG not in _f and (getattr(sp, "cls", None) or "").removesuffix("_link")
                             not in RAIL_YIELD_SKIP] if RAIL_YIELD_ON else []
                    # The ground under a track is laid to the bed the solve gave it, the one the mesh draws: the solve
                    # is the decision (docs/solver_design_constraints.md, section 1; the user on #207: "there's one
                    # solution to the roads/rails that is driveable, and terrain should conform to that"). The bed was
                    # moved here toward the roads beside it, by up to 6 m (railroadseam.couple, held near a deck's
                    # end), a move the mesh never took: at Compiegne the ground lay 0.3 to 1.7 m under the drawn
                    # track over 60 m stretches either side of the roundabout's bridges.
                    for fid, xy, z in railways.grade_plans(
                            self.frame, rcells, own, self.elev,
                            load=lambda k: self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")):
                        if beside and railways.railxing.ENABLED:    # (flush with the roads' plans, as tile_mesh with the
                            z = railways.flush_to_plans(xy, z, beside)      # graded road)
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
                specs = roadsmod.road_specs(feats, self.urban, self.widths)
            placement = roadsmod.placement_context([feats], self.urban, self.widths)     # (as _make_cell's parts)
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
                reach = 3.0 * sg + PROFILE_STEP
                if BANK_ON and spec.kind in roadsmod.BUILT and spec.cls in BANK_DESIGN:
                    # Runoff averages curvature beyond the join, and that
                    # curvature needs its own stencil on either side too.
                    reach = max(reach, BANK_STENCIL_M + BANK_RUNOFF_M / 2 + 3 * BANK_SIGMA_M + PROFILE_STEP)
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
                plans = plan_roads(self.frame, parts, self.elev, None, ext, cuts=False, mouth=self._mouth_ends(parts),
                                   landings=self._landings_of(parts), part_ids=[asks[n][0][6] for n, _p in jobs],
                                   ext_ids=eids,
                                   **self._strong_args(cell, parts[0][0]))
                for (n, (part, last, whole)), p in zip(jobs, plans):
                    self._strong_keep(asks[n][0], keys[n], p, last, whole)
            except Exception as e:      # one at a time, each its own failure (_stronger_z)
                _caught(e)
                log.debug("grading: pin heights at once: %s: %s", type(e).__name__, e)

    def _strong_args(self, cell, part):
        """plan_roads' coarse / obs / decks for a _stronger_z plan of lon/lat part: the cell being planned's, as its own
        plans' (_make_cell_roads), or without a cell the part's own (its middle's cell)."""
        if hasattr(cell, "bounds"):
            return {"coarse": False, "obs": self._obs(cell),
                    "decks": self._decks_near(cell)}
        return {"coarse": False, "obs": self._obs(None, part),
                "decks": self._decks_ll(part)}

    def _strong_ctx(self, part):
        """_strong_args' context of a part without a cell: its coarse elevation (and so its measured heights, _obs) and
        its middle's cell (its decks, _decks_ll). Parts of one context are planned in one call."""
        mid = np.asarray(part, np.float64)[len(part) // 2] if len(part) else None
        return (False,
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
            p = plan_roads(self.frame, [(part, cand[4])], self.elev, None, ext, cuts=False,
                           mouth=self._mouth_ends([(part, cand[4])]),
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
        """A road part (lon/lat ring) as planned for a cell: none when it never comes into the cell's box (another
        cell's: a long way's ground parts between its bridges far from the cell, each under LONG_PART_M, were planned
        whole for every cell the way passes through, and their deck ground read the map 11 km away, Otto Road, #432;
        the user's reach rule of #390), as it is, or, longer than LONG_PART_M, the pieces of it within the cell's box
        (each its own plan). A cell's plans sampled the ground along every road through it
        to its ends: on the Bonneville salt flats, tracks one segment 27 km long, ~2,500 DEM tiles for one road
        tile's four cells (2026-10-20). The profile's smoothing (SIGMA_M) reaches a few tens of metres: the plan
        within the cell is the same."""
        if box is None or len(ring) < 2:
            return [ring]
        e, n, _ = self.frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
        xy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
        runs = clip_polyline(xy, box)
        if not runs:
            return []
        if float(dnp.hypot(*np.diff(xy, axis=0).T).sum()) <= LONG_PART_M:
            return [ring]
        out = []
        for run in runs:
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

            ready = {}          # id(xy) -> (xy, _touches_bridge_ends' answer): plan_roads' parts at once (prepare)

            def approach_obs(xy, spec):
                # (on lidar terrain: the lidar's measured approaches alone, the parts from a bridge's end: roadz
                # APPROACH_*; their embankments our DTM smooths away)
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
            return approach_obs

        def obs(xy, spec):
            try:
                return prov.observed(self.frame, xy, spec.width / 2, 0)
            except Exception as e:      # the DEM's rather than no grading
                _caught(e)
                log.debug("grading: measured road heights: %s: %s", type(e).__name__, e)
                return None
        return obs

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


    def _measured_over(self, bridge, z_at):
        """The measured deck's most over the ground under it (m), along the bridge every DECK_STEP (a straight overpass is
        often mapped as two points, both on the ground); None when nothing is measured."""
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
        return float(np.nanmax(z[ok] - np.asarray(z_at(line[ok]), np.float64)))

    def _coarse(self, key):
        """Is cell key's elevation only the coarse global model (dem.coarse_at its centre)? False without a DEM."""
        dem = getattr(self, "dem", None) or getattr(self.md, "dem", None)
        if dem is None or not hasattr(dem, "coarse_at"):
            return False
        lon0, lat0, lon1, lat1 = key.bounds()
        try:
            return bool(dem.coarse_at((lat0 + lat1) / 2, (lon0 + lon1) / 2))
        except Exception as e:
            _caught(e)
            return False

    def _coarse_ll(self, lonlat):
        """dem.coarse_at the middle of a part's (lon, lat) points (the pins' and chains' own plans sample as the cell's)."""
        dem = getattr(self, "dem", None) or getattr(self.md, "dem", None)
        if dem is None or not hasattr(dem, "coarse_at") or not len(lonlat):
            return False
        lon, lat = np.asarray(lonlat, np.float64)[len(lonlat) // 2][:2]
        try:
            return bool(dem.coarse_at(float(lat), float(lon)))
        except Exception as e:
            _caught(e)
            return False


    def _crosses_freeway(self, bridge, cs):
        """Does the bridge line (k, 2) itself cross a freeway's carriageway (JUNCTION_UNDER_CLASSES, not a link) among
        the ground roads of the cells cs (their _cell_enu)?"""
        b = np.asarray(bridge, np.float64)[:, :2]
        lo_, hi_ = b.min(0) - 5.0, b.max(0) + 5.0
        fw = [np.asarray(line, np.float64)[:, :2] for c in cs
              for (line, _h, cls), lk in zip(c["ground"], c.get("ground_link") or [False] * len(c["ground"]))
              if cls in JUNCTION_UNDER_CLASSES and not lk and len(line) >= 2
              and not ((np.asarray(line)[:, :2].max(0) < lo_).any() or (np.asarray(line)[:, :2].min(0) > hi_).any())]
        return bool(fw) and any(cr for cr in roadsmod._crossings_by([b], fw))

    def _jr_at(self, xy, computed=False):
        """Does the bridge whose abutment is at xy span a freeway (JUNCTION_UNDER_CLASSES: _end_lift_raw found it)?
        computed: _end_lift_raw has run for xy already (from inside _end_lift_calc: asking _end_lift there recursed)."""
        if not computed:
            self._end_lift(np.asarray(xy, np.float64))
        with self.lock:
            return (round(float(xy[0]) * 2), round(float(xy[1]) * 2)) in self.__dict__.get("_jr_ok", set())

    @staticmethod
    def _under_trusted(ground, half, z_at):
        """under_z for bridge_lifts: at each crossing point (n, 2) on one of the ground road lines (within
        JR_UNDER_ON_M of it), the lower of the elevation there and that road's own ground beside the deck
        (crossings.trusted_under: past half + its gap, either way along the road); z_at elsewhere (a track). An
        elevation model that holds the deck, or lidar's fill under it, reads the deck's height over the road under."""
        lines = [np.asarray(ln, np.float64)[:, :2] for ln in ground if len(ln) >= 2]

        def under_z(p):
            p = np.asarray(p, np.float64).reshape(-1, 2)
            z = np.asarray(z_at(p), np.float64).reshape(-1).copy()
            for k, q in enumerate(p):
                best, bl = JR_UNDER_ON_M, None
                for ln in lines:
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


    # ---- carriageways (carriageways.py): a motorway's roads and decks as one profile ----

    # ---- tunnel and bridge grading by interchange (gradeshapes.py) ----

    def _shape_members(self, k):
        """Cell k's roads and tracks as gradeshapes members (frame ENU), keyed the same from every cell. Made once per
        cell: a region's growths read the cells round each interchange's seeds again, the same 11 cells 189 times in
        Boston's Bowker's region (each read rebuilding its ~400 members: 29 s, a third of the region), and a member is
        read-only (its line interpolated, never written), so one cell's are every net's."""
        memo = self.__dict__.setdefault("_shape_members_memo", {})
        mk = (str(k), roadsmod._mode(), roadsmod.in_map_only())    # (the solve's, of the map's own roads: map_only)
        with self.lock:
            got = memo.get(mk)
        if got is not None:
            return got
        c = self._cell_enu(k)
        nodes = self._cell_nodes(k)
        out = []
        gk = c.get("ground_kmh") or [None] * len(c["ground"])
        lims = c.get("height_limits") or []
        # (a link's ground part a link, as its deck and tunnel are: held to its road's laws, Pregerson's HOV connector
        # climbed onto its level-2 deck at a motorway's 934 m curves and 6.5 %, not a link's 278 m and 10 %, and its
        # block had no answer)
        gl = c.get("ground_link") or [False] * len(c["ground"])
        for (line, half, cls), gid, kmh, lk, lane, core in zip(c["ground"], c.get("ground_ids", []), gk, gl,
                                                                c["ground_lane"], c["ground_core"]):
            line = np.asarray(line, np.float64)[:, :2]
            ids, at = _piece_nodes(nodes, gid[0], line)
            out.append(_gsh.Member((str(gid[0]), "ground", str(gid[1])), line, "ground",
                                   cls + "_link" if lk and cls is not None else cls, kmh, 0.0, float(half),
                                   _signs_of(line, lims), ids, node_xy=at, lane=float(lane), core=float(core),
                                   park=roadsmod.car_park_road(line, lims), ramp=roadsmod.car_park_ramp(line, lims)))
        nb = len(c["bridges"])
        for line, cls, fid, lv, h, kmh, lane, ly in zip(c["bridges"], c.get("bridge_cls", [None] * nb),
                                                        c.get("bridge_ids", [None] * nb),
                                                        c.get("bridge_levels", [1.0] * nb),
                                                        c.get("bridge_half", [4.0] * nb),
                                                        c.get("bridge_kmh") or [None] * nb, c["bridge_lane"],
                                                        c.get("bridge_layered") or [False] * nb):
            line = np.asarray(line, np.float64)[:, :2]
            mid = line[len(line) // 2]
            ids, at = _piece_nodes(nodes, fid, line)
            # (held: the deck the underpasses never raise, the road under dug instead (_over_mapped_underpass); the
            # shapes raising it as an overpass over that road's ground as well cleared it twice, Popoli's 15 m)
            out.append(_gsh.Member((str(fid), "deck", int(round(mid[0])), int(round(mid[1]))), line, "deck",
                                   cls or "road", kmh, float(lv), float(h), _signs_of(line, lims), ids,
                                   bool(self._over_mapped_underpass(line)), at, float(lane),
                                   park=roadsmod.car_park_road(line, lims), ramp=roadsmod.car_park_ramp(line, lims),
                                   layered=bool(ly)))
        nr = len(c.get("rail_bridges", ()))
        # (a track's level: the ground's on the ground, the map's on a bridge (rail_bridge_levels), as a road's: every
        # track was level 1, a viaduct on level 3 under the road bridge on level 2 it crosses over)
        for kind, lines, fids, lvs in (("rail", c.get("rail_ground", ()), c.get("rail_ground_ids", ()), None),
                                       ("rail_deck", c.get("rail_bridges", ()), c.get("rail_bridge_ids", ()),
                                        c.get("rail_bridge_levels") or [1.0] * nr)):
            for n, (line, fid) in enumerate(zip(lines, fids)):
                line = np.asarray(line, np.float64)[:, :2]
                if len(line) < 2:
                    continue
                # (its line's id: its height is the railways' bed of that line, _track_bed)
                key = ("rail", kind, fid) + tuple(int(round(v)) for v in (line[0][0], line[0][1], line[-1][0],
                                                                          line[-1][1]))
                # (its map nodes, as a road's: a track's are the same connectors. Without them a track met a road
                # wherever a point of each lay within 5 cm, and the 3D solve's lines are read every 2 m: Yokohama's
                # rail deck ending by a street it bridges, two such points 4.6 cm apart, was joined to the street and
                # held 5.83 m over it at once, its block left with no roads)
                ids, at = _piece_nodes(nodes, fid, line)
                out.append(_gsh.Member(key, line, kind, "rail", None, float(lvs[n]) if lvs is not None else 0.0, 2.0,
                                       None, ids, node_xy=at, lane=_gsh.TRAIN_HALF_M))
        out += self._shape_tunnels(k)
        with self.lock:
            if len(memo) > 256:
                memo.clear()
            memo[mk] = out
        return out

    def _shape_tunnels(self, k):
        """Cell k's road tunnel parts as gradeshapes members (an underpass is a short one), made once per cell."""
        memo = self.__dict__.setdefault("_shape_tun_memo", {})
        mk = (str(k), roadsmod._mode(), roadsmod.in_map_only())    # (the roads as this thread reads them: map_only)
        with self.lock:
            got = memo.get(mk)
        if got is not None:
            return got
        out = []
        f = self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
        # (its height limit, as a ground road's: Compiegne's underground car park aisle, maxheight 2.1, was held a full
        # road's 5.15 m under the courtyard's aisle 8.6 m from its portal)
        lims = self._cell_enu(k).get("height_limits") or []
        if f is not None and len(f):
            rs = roadsmod.road_specs(f, self.urban, self.widths)
            # (the tunnels TunnelProfiles builds: tunnel_specs, a feature all in its tunnel too, which road_specs
            # leaves out: Suedtiroler Platz's garage aisles were built with no height from the solve)
            ts = roadsmod.tunnel_specs(f)
            for i in range(len(f)):
                spec = rs[i] if rs[i] is not None else ts[i]
                if spec is None:
                    continue
                tly = roadsmod.tunnel_layered(f, i)
                for n, ring in enumerate(roadsmod.tunnel_parts(f, i)):
                    ring = np.asarray(ring, np.float64)
                    if len(ring) < 2:
                        continue
                    e, n_, _ = self.frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
                    line = np.stack([np.asarray(e, np.float64), np.asarray(n_, np.float64)], axis=1)
                    mid = line[len(line) // 2]
                    ids, at = _piece_nodes(self._cell_nodes(k), f.ids[i], line)
                    # (its half the carriageway's and the shoulder's, as a ground road's (_cell_enu) and its open
                    # section's plan: the carriageway's alone held the A23's street clear of the asphalt and not the
                    # shoulders, and the deck over it ended 1.4 m inside the trench its plan cut, a 5.9 m step)
                    out.append(_gsh.Member((str(f.ids[i]), "tunnel", int(round(mid[0])), int(round(mid[1]))), line,
                                           "tunnel", spec.cls + ("_link" if _is_link(spec) else ""), spec.kmh, -1.0,
                                           float(spec.width) / 2 + shoulder(spec), _signs_of(line, lims), ids,
                                           node_xy=at, lane=roadsmod.travel_width(spec) / 2,
                                           park=roadsmod.car_park_road(line, lims),
                                           ramp=roadsmod.car_park_ramp(line, lims),
                                           layered=n < len(tly) and bool(tly[n])))
        with self.lock:
            if len(memo) > 256:
                memo.clear()
            memo[mk] = out
        return out

    def _shape_region(self, home):
        """Cell home's shapes and ramps: {road feature id: [(xy (m, 2), z (m,), mode)]} (mode "deck", "fill", "cut" or
        "set"), from every system within SHAPES_PAD_M of the cell, each followed until it is closed."""
        memo = self.__dict__.setdefault("_shape_regions", {})
        hk = str(home)
        with self.lock:
            got = memo.get(hk)
        if got is not None:
            return got
        got = self._shape_region_calc(home, hk)
        with self.lock:
            if len(memo) > 64:
                memo.clear()
            memo[hk] = got
        return got

    def _raw_at(self, xy):
        """The natural ground (the elevation as the roads' profiles read it) at points xy (k, 2) in the frame."""
        f64 = np.float64
        la, lo = enu_to_ll_dense(self.frame, xy[:, 0], xy[:, 1])
        return np.asarray(self.elev(np.asarray(la, f64), np.asarray(lo, f64)), f64).ravel()

    def _ground_line(self, xy):
        """The ground along points xy (frame ENU), smoothed as a road's plan reads it."""
        f64 = np.float64
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        raw = np.asarray(self.elev(np.asarray(la, f64), np.asarray(lo, f64)), f64).ravel()
        ok = np.isfinite(raw)
        if not ok.any():
            return np.zeros(len(raw))
        if not ok.all():
            raw = dnp.interp(np.arange(len(raw)), np.flatnonzero(ok), raw[ok])
        if len(raw) >= 5:
            raw = smooth_profile(median_profile(raw, _gsh.STEP_M, 12.0), _gsh.STEP_M, 6.0)
        return raw


    def _ground_lines(self, xys):
        """_ground_line of k lines of n points each (k, n, 2), the elevation read once for all (a crossing's footprint
        reads a road's ground every metre along it: gradeshapes.under_pairs)."""
        f64 = np.float64
        k, n = xys.shape[:2]
        flat = np.asarray(xys, f64).reshape(-1, 2)
        la, lo, _ = self.frame.enu_to_geodetic(flat[:, 0], flat[:, 1], 0.0)
        raws = np.asarray(self.elev(np.asarray(la, f64), np.asarray(lo, f64)), f64).ravel().reshape(k, n)
        out = np.zeros((k, n))
        for r, raw in enumerate(raws):
            ok = np.isfinite(raw)
            if not ok.any():
                continue
            if not ok.all():
                raw = dnp.interp(np.arange(n), np.flatnonzero(ok), raw[ok])
            out[r] = smooth_profile(median_profile(raw, _gsh.STEP_M, 12.0), _gsh.STEP_M, 6.0) if n >= 5 else raw
        return out

    def _shape_region_calc(self, home, hk):
        """The 3D solve's heights of the cell (grade3d.region): {road feature id: [(xy, z, mode)]}."""
        from grade3d import region as _g3d_region
        return _g3d_region.cell_profiles(self, home)


    def _shape_at(self, line, pts, fid, modes, homes=None):
        """Per point of pts on road fid (its line in the frame): (height, mode) from the shapes and ramps of its cell's
        region within SHAPES_NEAR_M, else (NaN, None). Of the pieces within reach of a point, the one the line runs
        along (the least worst standoff over SHAPES_ALONG_M of the line either side), then the nearest. pts follow
        the line in order."""
        items, pick = _Planner._shape_pick(self, line, pts, fid, modes, homes)
        z_out = np.full(len(pick), np.nan)
        m_out = [None] * len(pick)
        for n, (q, j, t) in enumerate(pick):
            if q < 0:
                continue
            z = items[q][1]
            z_out[n] = z[j] + (z[j + 1] - z[j]) * t
            m_out[n] = items[q][2]
        return z_out, m_out

    def _shape_narrow_at(self, line, pts, fid, modes, homes=None, deck=False):
        """Per point of pts on road fid, as _shape_at reads its height there: (left, right), m its piece's band is
        narrowed by on its own left and right (the shoulders that fit, grade3d.shoulders.narrowing: #161), 0 where it
        fits whole, NaN where no piece is. Left and right are the piece's own: a line running against it has them the
        other way round. deck: a road on the ground's piece the solve makes a deck of read as that deck (its piece's
        fifth value, grade3d.region.cell_profiles), not as the road on the ground."""
        items, pick = _Planner._shape_pick(self, line, pts, fid, modes, homes)
        out = np.full((len(pick), 2), np.nan)
        pts = np.asarray(pts, np.float64).reshape(-1, 2)
        tan = np.gradient(pts, axis=0) if len(pts) > 1 else np.zeros_like(pts)
        for n, (q, j, t) in enumerate(pick):
            if q < 0 or len(items[q]) < 4:
                continue
            xy, e = items[q][0], np.asarray(items[q][4 if deck and len(items[q]) > 4 else 3], np.float64)
            w = e[j] + (e[j + 1] - e[j]) * t
            same = float(dnp.dot(tan[n], np.asarray(xy[j + 1], np.float64) - np.asarray(xy[j], np.float64))) >= 0.0
            out[n] = w if same else w[::-1]
        return out[:, 0], out[:, 1]

    def _homes_of(self, line):
        """Every map cell the line (k, 2) in the frame runs through, sorted: a long tunnel's whole line, not its middle
        cell's (_shape_pick)."""
        line = np.asarray(line, np.float64)[:, :2]
        s_ = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
        ss = np.r_[np.arange(0.0, s_[-1], SHAPES_CELL_STEP_M), s_[-1]]
        dense = np.c_[dnp.interp(ss, s_, line[:, 0]), dnp.interp(ss, s_, line[:, 1])]
        la, lo, _ = self.frame.enu_to_geodetic(dense[:, 0], dense[:, 1], 0.0)
        return sorted({mapcells.cell_of(float(a), float(b)) for a, b in zip(la, lo)}, key=str)

    def _narrowed(self, home):
        """The roads (a lane section's road: _shape_pick's family) whose pieces in cell home's shapes the 3D solve's
        shoulders narrow anywhere (grade3d.shoulders, #161): the roads _shape_narrow_at finds a cut on there. Once per
        region read."""
        reg = self._shape_region(home)
        memo = self.__dict__.setdefault("_narrowed_memo", {})
        got = memo.get(id(reg))
        if got is None or got[0] is not reg:
            got = (reg, frozenset(k.partition("~lanes")[0] for k, items in reg.items()
                                  if any(np.nanmax(np.asarray(e, np.float64), initial=0.0) > 0.0
                                         for it in items for e in it[3:])))
            with self.lock:
                if len(memo) > 64:
                    memo.clear()
                memo[id(reg)] = got
        return got[1]

    def _shape_pick(self, line, pts, fid, modes, homes=None):
        """(items, [(item, segment, t)] per point of pts: its piece (-1: none) and where on it) of _shape_at."""
        line = np.asarray(line, np.float64)[:, :2]
        if homes is None:
            homes = _Planner._homes_of(self, line)
        reg = {}
        for h in homes:
            for k_, v_ in self._shape_region(h).items():
                reg.setdefault(k_, []).extend(v_)
        # (a road's family: the shapes solve the member one_road kept, a lane section "<road>~lanes<a>-<b>" in place of
        # its road or the road itself, and the roads build either id: the A25's decks at Popoli were solved 6.8 m over
        # the streets under them as sections and built under the road's own id, so none of the solve was found and
        # the decks stood 1 m over the streets, the trucks in them)
        road = str(fid).partition("~lanes")[0]
        items = [it for k in sorted(reg) if k.partition("~lanes")[0] == road for it in reg[k] if it[2] in modes]
        pts = np.asarray(pts, np.float64).reshape(-1, 2)
        pick_q = np.full(len(pts), -1, np.int64)
        pick_j = np.zeros(len(pts), np.int64)
        pick_t = np.zeros(len(pts))
        if not items:
            return items, list(zip(pick_q.tolist(), pick_j.tolist(), pick_t.tolist()))
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(pts, axis=0).T))] if len(pts) > 1 else np.zeros(len(pts))
        w0 = np.searchsorted(s, s - SHAPES_ALONG_M, side="left")
        w1 = np.searchsorted(s, s + SHAPES_ALONG_M, side="right")
        best = np.full(len(pts), np.inf)
        best_at = np.full(len(pts), np.inf)
        for q_it, (xy, _z, _mode, *_e) in enumerate(items):
            if len(xy) < 2:
                continue
            a, b = np.asarray(xy[:-1], np.float64), np.asarray(xy[1:], np.float64)
            ab = b - a
            L2 = np.maximum((ab * ab).sum(1), 1e-12)
            dn, tn, j = np.empty(len(pts)), np.empty(len(pts)), np.empty(len(pts), np.int64)
            raw = np.empty(len(pts))
            for c0 in range(0, len(pts), SHAPES_BLOCK):     # (blocks of points: a long line against a long piece)
                q = pts[c0:c0 + SHAPES_BLOCK, None]
                tr = ((q - a) * ab).sum(2) / L2
                t = np.clip(tr, 0.0, 1.0)
                d = dnp.hypot(*(a + t[..., None] * ab - q).transpose(2, 0, 1))
                r = np.arange(len(d))
                jb = np.argmin(d, axis=1)
                dn[c0:c0 + len(d)], tn[c0:c0 + len(d)], j[c0:c0 + len(d)] = d[r, jb], t[r, jb], jb
                raw[c0:c0 + len(d)] = tr[r, jb]
            past = ((tn <= 0.0) & (j == 0)) | ((tn >= 1.0) & (j == len(ab) - 1))
            # (how far a point lies past the piece's end along its last segment: a point level with the end, its line
            # beside the piece, is at the end, however far to the side; the whole distance to the end point counted
            # that side offset as overshoot, and a deck whose line runs a metre beside its piece lost its endpoint,
            # and with it the solve's height for the whole deck)
            seg = np.sqrt(L2[j])
            over = np.where(past, np.where(raw < 0.0, -raw, raw - 1.0) * seg, 0.0)
            cand = np.flatnonzero((dn <= SHAPES_NEAR_M) & ~(over > 0.5))   # (past the piece's end: not its)
            if not len(cand):
                continue
            # (the piece's worst standoff over the stretch of the line round each point, where the piece is: the
            # line runs along its own piece the whole stretch, and meets one that only crosses it at the crossing.
            # Past the piece's end the line says nothing of it (a deck of a road winding over itself ends right over
            # another of its levels), so those points of the stretch are left out. Standoffs are taken to the
            # millimetre: copies of one stretch stand off alike, whatever their rounding, and then the nearest goes)
            stand = np.where(past, -1.0, dn)
            worst = np.array([stand[w0[n]:w1[n]].max() for n in cand])
            along = np.round(np.where(worst >= 0.0, worst, dn[cand]), 3)    # (all past its end: the point's own)
            better = (along < best[cand]) | ((along == best[cand]) & (dn[cand] < best_at[cand]))
            take = cand[better]
            if not len(take):
                continue
            best[take] = along[better]
            best_at[take] = dn[take]
            pick_q[take], pick_j[take], pick_t[take] = q_it, j[take], tn[take]
        return items, list(zip(pick_q.tolist(), pick_j.tolist(), pick_t.tolist()))


    def _cell_nodes(self, k):
        """{road feature id: (its map nodes (a frozenset of connector ids), where each lies ((id, x, y) frame ENU, at its
        place along the road's line), each one's arc length along that line, the line (k, 2), its arc lengths)} of cell
        k's roads, {} without the map's connectors; made once per cell. A piece of the road takes its own
        (_piece_nodes)."""
        memo = self.__dict__.setdefault("_cell_nodes_memo", {})
        mk = (str(k), roadsmod.in_map_only())       # (the roads' lines as this thread reads them: map_only)
        with self.lock:
            got = memo.get(mk)
        if got is not None:
            return got
        out = {}
        f = self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
        tab = f.rules.get("connectors") if f is not None and len(f) else None
        if tab is not None:
            for i in range(len(f)):
                fid = str(f.ids[i])
                if fid in out:
                    continue
                rows = list(tab.rows(i))
                r0 = int(f.ring_off[f.part_off[i]])
                ll = np.asarray(f.lonlat[int(f.coord_off[r0]):int(f.coord_off[r0 + 1])], np.float64)
                e, n_, _ = self.frame.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
                line = np.stack([np.asarray(e, np.float64), np.asarray(n_, np.float64)], axis=1)
                s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
                at = [float(tab.start[r]) * float(s[-1]) for r in rows]
                out[fid] = (frozenset(str(tab.value[r]) for r in rows),
                            tuple((str(tab.value[r]), float(dnp.interp(a, s, line[:, 0])), float(dnp.interp(a, s, line[:, 1])))
                                  for r, a in zip(rows, at)), tuple(at), line, s)
        with self.lock:
            if len(memo) > 256:
                memo.clear()
            memo[mk] = out
        return out


    def _apply_shapes(self, plans, specs, key=None):
        """SHAPES_ON: each plan on a shape's ramp or cut takes its height there: up to an embankment ("fill"), down to
        a cut ("cut"), onto a lerp between two shapes ("set"), each carried on at its grade to the plan (shape_reach).
        Whether any changed."""
        done = False
        from grade3d import network as _g3n
        for n, ((fid, p), sp) in enumerate(zip(plans, specs)):
            # (a way on foot on the ground is not in the solve (network.solved): it is built on its terrain, the solve's
            # height never asked for it)
            if sp is None or _g3n.is_foot(getattr(sp, "cls", None)):
                continue
            xy = np.asarray(p.xy, np.float64)[:, :2]
            if len(xy) < 2:
                continue
            if key is not None:
                # (the cell's own region: a plan holds its feature's whole line, kilometres past the cell, trimmed to
                # the cell's box after the passes; the solve's height is asked where the cell builds it)
                import grade3d.region as _g3r
                b0, b1 = _g3r.cell_box(self, key)
                inside = ((xy >= b0 - _g3r.CELL_PAD_M) & (xy <= b1 + _g3r.CELL_PAD_M)).all(1)
                if not inside.any():
                    continue
                zs, modes = self._shape_at(xy, xy, str(fid).split(":")[0], ("fill", "cut", "set"), homes=[key])
                zs = np.where(inside, zs, np.nan)
            else:
                zs, modes = self._shape_at(xy, xy, str(fid).split(":")[0], ("fill", "cut", "set"))
            # (the solve's line, whole: its own height nowhere along it. The solve's height is the surface the wheels
            # meet, as its decks' and tunnels' are; a plan's is the terrain's datum, that surface less ROAD_LIFT, which
            # apply adds back under the road (_tunnel_sections' too). Taken as the datum, the road on the ground stood
            # ROAD_LIFT over the deck it runs onto: a 4 cm step at each of Otto's I-80 abutments, #778)
            z = solved_line(xy, zs, "road %s" % fid) - ROAD_LIFT
            if np.abs(z - np.asarray(p.z, np.float64)).max() < 1e-6:
                continue
            np_ = Plan(p.xy, z, p.half, p.abut, p.cut, p.road_half)
            np_.rid, np_.max_wall, np_.bank = p.rid, p.max_wall, getattr(p, "bank", None)
            np_.rank = getattr(p, "rank", GRADE_RANK_NONE)
            np_.steep = getattr(p, "steep", False)
            for a_ in ("tunnel_section", "open_tunnel"):
                if hasattr(p, a_):
                    setattr(np_, a_, getattr(p, a_))
            plans[n] = (fid, np_)
            done = True
        return done


    def _deck_unders(self, key):
        """[(line (k, 3): x, y and its top's height in the frame, half width of its slab)] of the decks of cell key's
        roads as the 3D solve laid them (its "deck" pieces, _shape_region): what the ground stays under (under_decks,
        #195), kept with the cell's plans (_plan_cell, plancache). The slab is the deck builder's (the road's width
        and roadmesh.PARAPET_W each side). A deck the solve makes of a road on the ground over a tube (grade3d.decks:
        its "set" piece's points on the deck, cell_profiles' on) is one of them: left out, the ground stood over it,
        the slope of the road beside the Peripherique's trunk at Porte Maillot 0.6 m over the deck the solve made of it
        over the tube under it (#339). A track's span over a road tunnel too, at its deck's underside (_span_unders)."""
        from grade3d import outputs as _g3o
        from grade3d import region as _g3d_region
        half, ghalf = {}, {}    # (by the road: the solve lays its lane sections, the cell may list its unsplit copy)
        for m in self._shape_members(key):
            if m.kind in ("deck", "ground"):
                road = _g3o.fid_of(m).partition("~lanes")[0]
                into = half if m.kind == "deck" else ghalf
                into[road] = max(into.get(road, 0.0), float(m.half))
        out = self._span_unders(key)
        if not half and not ghalf:
            return out
        reg = self._shape_region(key)

        def add(xy, z, h):
            if len(xy) >= 2 and np.isfinite(z).all() and float(dnp.hypot(*np.diff(xy, axis=0).T).sum()) > 0.0:
                out.append((np.ascontiguousarray(np.c_[xy, z]), h + roadsmod.roadmesh.PARAPET_W))

        for fid in sorted(reg):
            road = fid.partition("~lanes")[0]
            for it in reg[fid]:
                xy, z = np.asarray(it[0], np.float64)[:, :2], np.asarray(it[1], np.float64)
                if it[2] == "deck" and road in half:
                    add(xy, z, half[road])
                elif it[2] == "set" and len(it) > 5 and road in ghalf:
                    on = np.asarray(it[5], bool)
                    if on.any():            # (each deck from its own ends, as the build draws it: region.deck_lines)
                        for dxy, dz in _g3d_region.deck_lines(xy, z, _g3d_region.decks_at(self, fid, xy[on])):
                            add(dxy, dz, ghalf[road])
        return out

    def _span_unders(self, key):
        """[(line (k, 3), half width)] as _deck_unders' of the tracks' spans over road tunnels in cell key
        (railways.span_undersides), each line's height its deck's underside and DECK_UNDER_M (under_decks holds the
        ground that far under a deck's top): the ground never stands over a span's deck, as over a road's (#269)."""
        if not RAIL_GRADE_ON:
            return []
        feats = self.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
        sub = None if feats is None else feats.attrs.get("subtype")
        if sub is None or not (np.asarray(sub).astype(str) == "rail").any():
            return []
        import railways
        own = self._clip_box(key, 0.0)
        rcells = [self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
                  for k in railways.cells_near(self.frame, own)]
        return [(np.ascontiguousarray(np.c_[xy, under + DECK_UNDER_M]), railways.DECK_HALF_M)
                for xy, under in railways.span_undersides(
                    self.frame, rcells, own, self.elev,
                    load=lambda k: self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads"))
                if len(xy) >= 2 and np.isfinite(under).all()]

    def _cell_unders(self, key):
        """_deck_unders of cell key: its plans' own (kept with them; another region's cell: that region's, in this
        frame), made here for a cell not planned (a portal's roads_only read). None when it cannot be made (the
        cell's roads not at hand: no ground lowered rather than no ground; who reads it is short of it)."""
        with self.lock:
            got = self.unders.get(key)
            failed = self.failed.get(key)
        if got is not None:
            return got
        if failed is not None and time.monotonic() - failed < RETRY_S:
            return None             # (its road data failed: asked for again after RETRY_S, as its plans are)
        try:
            src = self._foreign(key)
            if src is not None:
                un = src._cell_unders(key)
                if un is None:
                    return None
                import geotiles
                got = [(np.c_[geotiles.world_xy_map(src.frame, self.frame, ln[:, :2]), ln[:, 2]], half)
                       for ln, half in un]
            else:
                got = self._deck_unders(key)
        except Exception as e:
            _caught(e)
            log.debug("grading: the decks over cell %s's ground: %s: %s", key, type(e).__name__, e)
            import revisit
            revisit.fault(here=True)
            return None
        with self.lock:
            return self.unders.setdefault(key, got)

    def _under_pack(self, keys):
        """The DeckPack of the decks the solve laid in cells keys (_cell_unders), each once, in their own order
        whatever the cells', or None (none there). Kept per cell set."""
        mk = tuple(sorted(str(k) for k in keys))
        memo = self.__dict__.setdefault("_under_packs", OrderedDict())
        with self.lock:
            if mk in memo:
                memo.move_to_end(mk)
                return memo[mk]
        recs = [self._cell_unders(k) for k in keys]
        seen = {}
        for r in recs:
            for ln, half in (r or ()):
                seen.setdefault((round(float(ln[0, 0]), 2), round(float(ln[0, 1]), 2), round(float(ln[-1, 0]), 2),
                                 round(float(ln[-1, 1]), 2), len(ln)), (ln, half))
        pack = DeckPack([seen[k] for k in sorted(seen)]) if seen else None
        if all(r is not None for r in recs):
            with self.lock:
                memo[mk] = pack
                while len(memo) > DECK_GROUND_PACKS_KEPT:
                    memo.popitem(last=False)
        return pack

    def _plan_edges(self, fid, p, key=None):
        """(n, 2): road plan p's (of feature fid) half widths as built left and right at its vertices: its core's, less
        what the 3D solve's shoulders narrow it by there (_shape_narrow_at, grade3d.shoulders, #161)."""
        xy = np.asarray(p.xy, np.float64)[:, :2]
        h = float(p.half)
        road = str(fid).split(":")[0]
        homes = self._homes_of(xy) if key is None else [key]
        if len(xy) < 2 or not any(road.partition("~lanes")[0] in self._narrowed(k) for k in homes):
            return np.full((len(xy), 2), h)     # (narrowed nowhere it runs: its core all along, read at once)
        left, right = self._shape_narrow_at(xy, xy, road, ("fill", "cut", "set"), homes=homes)
        cut = np.stack([left, right], axis=1)
        return np.maximum(h - np.where(np.isfinite(cut), np.maximum(cut, 0.0), 0.0), 0.0)

    def _mouth_ends(self, parts):
        """(n, 2) bool: which ends of the parts [(lon / lat (k, 2), spec)] are within PORTAL_JOIN_M of a tunnel's end in
        their own cell: the road leads into the tunnel there (plan_roads mouth, fill_mouth)."""
        out = np.zeros((len(parts), 2), bool)
        if not parts:
            return out
        pe = np.array([[r[0], r[-1]] for r, _sp in parts], np.float64).reshape(-1, 2)
        e, n, _ = self.frame.geodetic_to_enu(pe[:, 1], pe[:, 0], 0.0)
        e, n = np.asarray(e, np.float64), np.asarray(n, np.float64)
        homes = {}
        for j, home in enumerate(mapcells.cells_of(pe[:, 1], pe[:, 0])):
            homes.setdefault(home, []).append(j)
        flat = out.reshape(-1)
        for home, js in homes.items():
            ends = self._cell_enu(home, ground=False)["mouths"]
            if not len(ends):
                continue
            js = np.asarray(js)
            d = dnp.hypot(e[js, None] - ends[None, :, 0], n[js, None] - ends[None, :, 1])
            flat[js] = (d <= roadsmod.PORTAL_JOIN_M).any(axis=1)
        return out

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
            near = d <= APPROACH_TOUCH_M
            # (a road end near a bridge's end is no abutment when a ground part going on from it reaches that end: the
            # end is the junction behind a stub, the abutment is the stub's far end. Riva del Garda, Via Gardesana: a way
            # with 1.03 m of ground between its junction and its bridge: the junction's three roads and the stub's
            # start all stood within 2.5 m of the bridge's end and all were flagged; held at their own heights, the stub
            # took the hillside's raw 28 % fall in its metre, 0.86 m under the approach at the same node)
            behind = np.zeros_like(near)
            for a, j in enumerate(js.tolist()):
                mates = np.flatnonzero(dnp.hypot(pe[:, 0] - pe[j, 0], pe[:, 1] - pe[j, 1]) <= CHAIN_JOIN_M)
                for far in {int(j) ^ 1} | {int(k) ^ 1 for k in mates if k != j}:    # (the ends are start, end per part)
                    if far < len(pe):
                        behind[a] |= dnp.hypot(pe[far, 0] - ends[:, 0], pe[far, 1] - ends[:, 1]) <= CHAIN_JOIN_M
            touch[js] = (near & ((d <= CHAIN_JOIN_M) | ~behind)).any(axis=1)
        return touch


    @_marked("end_cache", lambda self, xy: (round(float(xy[0]) * 2), round(float(xy[1]) * 2)))
    def _end_lift(self, xy):
        """(lift m, other road lines [(xy (k, 2), half width)], the roads leading onto it [(xy, half width)]) when the
        road end xy is a bridge abutment to raise, else None. A pure function of the map around the bridge (its cells,
        fetched as needed), cached per point."""
        k = (round(float(xy[0]) * 2), round(float(xy[1]) * 2))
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
        [(feature id, part index, profile sigma, median width)] per ground part} (the longest copy of each part).
        With ground False, only the bridges (most plan ends touch none: their cells' ground roads are not needed).
        Kept for the ENU_CACHE_MAX cells used last; a cell another thread is making is waited for (cleared whole at
        128 cells, while the planning threads made the same cells at once, a 36-tile downtown Los Angeles set made
        318 cells for 242, ~125 ms each, 2026-10-27)."""
        mode = roadsmod._mode()         # (the 3D solve's, on the map's own ranges, apart from the build's: map_only)
        key = (str(k), ground, mode)
        whole = (str(k), True, mode)
        with self.lock:
            if not hasattr(self, "enu_cache"):
                self.enu_cache, self.enu_making = OrderedDict(), {}
            while True:
                hit = key if key in self.enu_cache else whole
                got = self.enu_cache.get(key) or (self.enu_cache.get(whole) if not ground else None)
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
            revisit.replay(short)
            return got
        try:
            with revisit.scope() as made:
                out = self._cell_enu_calc(k, ground)
            with self.lock:
                self.enu_cache[key] = out
                self.enu_cache.move_to_end(key)
                marks = self.__dict__.setdefault("enu_short", {})
                m = revisit.marks_of(made)
                if m:
                    marks[key] = m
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

    def _cell_enu_calc(self, k, ground, feats=None):
        parts = {}
        f = feats if feats is not None else self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
        span_ll = []
        mouth_ll = []                   # (the ends of the tunnels' pieces, lon / lat, placed as the roads' are)
        if f is not None and len(f):
            bs = roadsmod.bridge_specs(f)
            rs = roadsmod.road_specs(f, self.urban, self.widths) if ground else [None] * len(f)
            placement = roadsmod.placement_context([f], self.urban, self.widths)     # (as the road tiles draw them)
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
                bly = roadsmod.bridge_layered(f, i) if bs[i] is not None else []
                for kind, sp, ps in (("bridge", bs[i], roadsmod.bridge_parts(f, i) if bs[i] is not None else ()),
                                     ("ground", rs[i], roadsmod.ground_parts(f, i) if rs[i] is not None else ())):
                    # (keyed as in every cell's copy: roads.part_keys; a long road's copies number them differently)
                    for n, (j, ring) in enumerate(roadsmod.keyed(roadsmod.part_keys(f, i, kind) if ps else None, ps)):
                        ring = placement.ring(self.frame, f, i, np.asarray(ring, np.float64), sp, fid)
                        kk = (fid, kind, j)
                        lv = float(blv[n]) if kind == "bridge" and n < len(blv) else 0.0
                        ly = bool(bly[n]) if kind == "bridge" and n < len(bly) else False
                        if len(ring) >= 2 and (kk not in parts or len(ring) > len(parts[kk][0])):
                            parts[kk] = (ring, sp, lv, ly)
            ts = roadsmod.tunnel_specs(f)
            for i in range(len(f)):
                if ts[i] is None:
                    continue
                for ring in roadsmod.tunnel_parts(f, i):
                    ring = placement.ring(self.frame, f, i, np.asarray(ring, np.float64), ts[i], str(f.ids[i]))
                    if len(ring) >= 2:
                        mouth_ll += [ring[0], ring[-1]]
        # the rail bridges (railways.DRAWN lines' bridge pieces): the roads under them dip as under a road overpass
        # (_lower_underpasses), nothing else (no ramps, no abutments: a line's deck is never raised for a road).
        # (GitHub #311 / #345 / #364: the track lay across the road under a rail bridge)
        rail, rail_g, rail_ids, rail_gids, rail_lv = [], [], [], [], []
        if f is not None and len(f) and f.attrs.get("subtype") is not None:
            import railways
            sub, rcls = f.attrs["subtype"], f.attrs.get("class")
            for i in range(len(f)):
                got = railways.drawn(f, i, bridges=True) if str(sub[i]) == "rail" else None
                if got is None:
                    continue
                rlv = railways.bridge_levels(f, i)
                for kind, rings in railways._pieces(f, i):
                    if kind == "bridge":
                        rail += [np.asarray(r, np.float64) for r in rings if len(r) >= 2]
                        rail_ids += [str(f.ids[i]) for r in rings if len(r) >= 2]
                        # (a rail deck's level: the map's, as a road bridge's; stacked with it by it)
                        rail_lv += [float(rlv[n]) if n < len(rlv) else 1.0 for n, r in enumerate(rings) if len(r) >= 2]
                    elif kind == "ground" and ground and got[0] != "tram":
                        # (and the tracks on the ground: a road bridge's approaches rise over them as over a road,
                        # GitHub #324)
                        rail_g += [np.asarray(r, np.float64) for r in rings if len(r) >= 2]
                        rail_gids += [str(f.ids[i]) for r in rings if len(r) >= 2]
        bridges, ground_l, ends, end_of, bcls, ground_ids, bids, blevels, bhalf = [], [], [], [], [], [], [], [], []
        bparts = []                     # (per bridge: its part key, roads.part_keys': _struct_parts' one copy a part)
        ground_link = []                # (per ground part: a freeway's link: the junction raise, _end_lift_raw)
        ground_core = []                # (per ground part: its graded core's half, plan_halves: what the shoulders
                                        # fit beside its lanes, grade3d.shoulders, #161)
        ground_lane = []                # (per ground part: half its travel width, roads.travel_width: its volume's,
                                        # #155)
        blane = []                      # (per bridge: the same)
        blayered = []                   # (per bridge: OSM's layer alone, no bridge tag: roads.bridge_layered,
                                        # gradeshapes.Member's layered)
        gkmh, bkmh = [], []             # (per ground part / bridge: its speed limit, km/h or None)
        items = sorted(parts.items())
        if items:               # (the frame's conversion once for every part: it is per call)
            allr = np.concatenate([ring for _k, (ring, _sp, _lv, _ly) in items])
            ae, an, _ = self.frame.geodetic_to_enu(allr[:, 1], allr[:, 0], 0.0)
            axy = np.stack([np.asarray(ae, np.float64), np.asarray(an, np.float64)], axis=1)
        k0 = 0
        for (fid, kind, j), (ring, sp, lv, ly) in items:
            line = axy[k0:k0 + len(ring)]
            k0 += len(ring)
            if kind == "bridge":
                end_of += [len(bridges), len(bridges)]
                ends += [line[0], line[-1]]
                bridges.append(line)
                bids.append(fid)
                bparts.append(j)
                blevels.append(lv)
                blayered.append(ly)
                # (one half width a bridge: two merged changes each appended it, and bridge i got bridge i // 2's)
                bhalf.append(float(getattr(sp, "width", None) or 8.0) / 2)
                blane.append(roadsmod.travel_width(sp) / 2)
                bkmh.append(getattr(sp, "kmh", None))
                cls = getattr(sp, "cls", None)
                bcls.append(cls + "_link" if cls is not None and _is_link(sp) else cls)
            else:
                ground_l.append((line, sp.width / 2 + shoulder(sp), sp.cls))
                ground_ids.append((fid, j, profile_sigma(sp), profile_median(sp)))
                ground_link.append(_is_link(sp))
                ground_lane.append(roadsmod.travel_width(sp) / 2)
                ground_core.append(plan_halves(sp)[1])
                gkmh.append(getattr(sp, "kmh", None))
        rail_xy, rail_gxy = [], []
        if rail or rail_g:
            allr = np.concatenate(rail + rail_g)
            re_, rn, _ = self.frame.geodetic_to_enu(allr[:, 1], allr[:, 0], 0.0)
            rxy = np.stack([np.asarray(re_, np.float64), np.asarray(rn, np.float64)], axis=1)
            k0 = 0
            for ring, out_ in [(r, rail_xy) for r in rail] + [(r, rail_gxy) for r in rail_g]:
                out_.append(rxy[k0:k0 + len(ring)])
                k0 += len(ring)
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
        mouths = np.zeros((0, 2))
        if mouth_ll:
            ml = np.asarray(mouth_ll, np.float64)
            me, mn, _ = self.frame.geodetic_to_enu(ml[:, 1], ml[:, 0], 0.0)
            mouths = np.stack([np.asarray(me, np.float64), np.asarray(mn, np.float64)], axis=1)
        return {"mouths": mouths, "bridges": bridges, "bridge_cls": bcls, "bridge_ids": bids, "bridge_parts": bparts,
                "bridge_levels": blevels, "bridge_layered": blayered,
                "bridge_half": bhalf, "bridge_lane": blane, "ground": ground_l, "ground_ids": ground_ids,
                "ground_link": ground_link,
                "ground_lane": ground_lane, "ground_core": ground_core,
                "ground_kmh": gkmh, "bridge_kmh": bkmh,
                "end_of": end_of, "span_bridges": span_xy,
                "ends": np.asarray(ends, np.float64).reshape(-1, 2), "rail_bridges": rail_xy, "rail_ground": rail_gxy,
                "rail_bridge_ids": rail_ids, "rail_ground_ids": rail_gids, "rail_bridge_levels": rail_lv,
                "height_limits": limits,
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
            mode = roadsmod._mode()
            todo = [k for k in keys if (str(k), False, mode) not in cache and (str(k), True, mode) not in cache
                    and not (self.failed.get(k) is not None and now - self.failed[k] < RETRY_S)]
        if len(todo) < 2:
            return
        import revisit
        dem = getattr(self, "dem", None)
        urgent = dem is not None and getattr(dem, "is_urgent", lambda: False)()

        def one(k):
            f0, l0, s0 = revisit.thread_faults(), revisit.thread_lidar_faults(), revisit.thread_standin_faults()
            if mode:                    # (the caller's ranges, the map's alone in the 3D solve: map_only)
                with roadsmod.map_only():
                    return _one(k, f0, l0, s0)
            return _one(k, f0, l0, s0)

        def _one(k, f0, l0, s0):
            try:
                if urgent:
                    with dem.urgent():
                        self._deck_enu(k)
                else:
                    self._deck_enu(k)
            except Exception as e:      # (the caller makes it again and handles it)
                log.debug("grading: bridges of %s ahead: %s: %s", k, type(e).__name__, e)
            return (revisit.thread_faults() - f0, revisit.thread_lidar_faults() - l0,
                    revisit.thread_standin_faults() - s0)
        with ThreadPoolExecutor(min(len(todo), ENU_AHEAD_THREADS), thread_name_prefix="enu-ahead") as ex:
            got = list(ex.map(one, todo))
        revisit.carry(sum(g[0] for g in got), sum(g[1] for g in got), sum(g[2] for g in got))

    def _decks_in(self, keys, seen=None):
        """({key: (line, half width)} of the decks of cells keys, each once (the first cell's copy); whether a cell was
        missing). seen, a dict: where the read was short of anything (a cell faulted, missing or short), filled with
        {key: (faults, lidar rule faults)} of the whole read for EVERY deck found (for _deck_patches(decks, seen)): which
        cell's copy of a deck is found, and so its home and its line, depends on every cell read (a short cell may have
        left out the copy a clean read takes first), tq428."""
        import revisit
        out, short = {}, False
        with revisit.scope() as read:       # (the outer scopes count it too)
            if ENU_AHEAD_ON:
                self._enu_ahead(keys)
            for k in keys:
                rows = self._deck_rows_of(k)
                if rows is None:
                    short = True
                    continue
                for key, line, half in rows:
                    out.setdefault(key, (line, half))
            if short:       # (a cell's decks left out, also one that failed a moment ago and is not asked again yet:
                revisit.fault(here=True)    # who reads these, with or without any deck in them, is short of that cell)
        if seen is not None and (read.n or read.lidar):
            for key in out:
                seen[key] = (read.n, read.lidar)
        return out, short

    def _deck_enu(self, k):
        """_cell_enu(k, ground=False) for deck rows: the map's own cell, and where a ground road crosses a tube its
        map layer with the solve's solved decks (no planned_roads: #876)."""
        if roadsmod.in_map_only():
            return self._cell_enu(k, ground=False)
        key = str(k)
        with self.lock:
            got = self.__dict__.get("_deck_solved_c", {}).get(key)
        if got is not None:
            import revisit
            revisit.replay(got[1])
            return got[0]
        with roadsmod.map_only():
            f = self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
            if f is None or not len(f) or not _tubes_crossed(f):
                return self._cell_enu(k, ground=False)
        import revisit
        with revisit.scope() as made:
            c = self._cell_enu_calc(k, ground=False, feats=f)
        marks = revisit.marks_of(made)
        with self.lock:
            d = self.__dict__.setdefault("_deck_solved_c", {})
            c, marks = d.setdefault(key, (c, marks))
        revisit.replay(marks)
        return c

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
            c = self._deck_enu(k)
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
            sn, sl = (seen or {}).get(k, (0, 0))[:2]
            faults.append((read.n + sn, read.lidar + sl, read.standin))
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
        # again: once its inputs are there it is complete and kept. key -> (monotonic time, patch, its marks:
        # revisit.marks_of's (short, lidar, stand-in)))
        faulted = self.__dict__.setdefault("_dg_faulted", {})
        stats = self.__dict__.setdefault("_dg_stats", {"batches": 0, "faulted": 0, "alone": 0, "short": 0,
                                                       "portal_made": 0})
        hits = []       # (the marks of the kept ones read here: said again below)
        with self.lock:
            for k in decks:
                if k in memo:
                    memo.move_to_end(k)
                    out[k] = memo[k]
                elif k in faulted and now - faulted[k][0] < DECK_GROUND_RETRY_S:
                    out[k] = faulted[k][1]
                    hits.append(faulted[k][2])
                elif k in short_memo and now - short_memo[k][0] < RETRY_S:
                    out[k] = short_memo[k][1]
                    hits.append((True, False, False))
                else:
                    todo.append(k)
        import revisit
        revisit.replay(_union_marks(hits))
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
        if (elev[0] or elev[1]) and len(todo) > 1:     # (elev: the read's faults, lidar rule faults, stand-ins)
            stats["faulted"] += 1
            for k in todo:
                with revisit.scope():
                    one, own[k] = self._deck_patches_make([k], decks, now, seen)
                got[k] = one[k]
                stats["alone"] += 1
        marks = {}
        for k in todo:
            n, lidar, standin = own[k]
            rn, rl, rs = got[k][2]     # (the faults of the kept geometry its making read, as read: tq428)
            marks[k] = _union_marks([(n > standin, lidar > 0, standin > 0), (rn > rs, rl > 0, rs > 0)])
        # (a fault of the batch that none of them accounts for, read through something kept without its mark: all of
        # them are short of it, never none)
        for kind, any_ in enumerate((made.n > made.standin, made.lidar > 0, made.standin > 0)):
            if any_ and not any(m[kind] for m in marks.values()):
                marks = {k: tuple(True if i == kind else m[i] for i in range(3)) for k, m in marks.items()}
        with self.lock:
            for k, (patch, ok, _f) in got.items():
                if not ok:          # (a neighbour cell missing: made again after RETRY_S, as the cell is asked again)
                    short_memo[k] = (now, patch)
                elif any(marks[k]):
                    faulted[k] = (now, patch, marks[k])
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
        """({key: (patch or None, whether every cell round it was read, (faults, lidar rule faults, stand-ins) of the
        kept geometry its making read: its home cell's and those it lies in, said as they were read)}, (faults, lidar
        rule faults, stand-ins) of the elevation read) of the decks todo (_deck_patches)."""
        import fast
        import revisit
        lines, home_faults = self._home_copies(todo, decks, seen)
        read_faults = []
        # each deck's neighbours (the decks of the cells it lies in: no cells read past them): their footprints are
        # left out of its side samples
        masks, mask_of, mindex, keep, by_cells, deck_cells = [], [], {}, [], {}, []
        for (line, half), hf in zip(lines, home_faults):
            la, lo, _ = self.frame.enu_to_geodetic(line[:, 0], line[:, 1], 0.0)
            cells = tuple(self._cells_round(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0))
            deck_cells.append(cells)
            got = by_cells.get(cells)
            if got is None:             # (the decks of those cells, their boxes: once per cell set)
                # (the set's read faults kept with it: every deck made from it is short of them, not only the first)
                with revisit.scope() as read:
                    near, short = self._decks_in(cells)
                items = sorted(near.items())
                for mk, (ml, mh) in items:
                    # (per cell set: another set's copy of a neighbour deck is another cell's, and a deck's patch then
                    # depended on the decks patched with it)
                    if (cells, mk) not in mindex:
                        mindex[(cells, mk)] = len(masks)
                        masks.append((ml, mh))
                idx = np.array([mindex[(cells, mk)] for mk, _v in items], np.int64)
                bx = np.array([(*ml.min(0) - mh, *ml.max(0) + mh) for _mk, (ml, mh) in items],
                              np.float64).reshape(-1, 4)
                got = by_cells[cells] = (idx, bx, short, (read.n, read.lidar, read.standin))
            idx, bx, short, sf = got
            keep.append(not short)
            read_faults.append(tuple(a + c for a, c in zip(hf, sf)))
            r = DECK_GROUND_REACH_M + DECK_GROUND_MASK_M
            lo_, hi_ = line.min(0) - r, line.max(0) + r
            near_ = (bx[:, 2] >= lo_[0]) & (bx[:, 3] >= lo_[1]) & (bx[:, 0] <= hi_[0]) & (bx[:, 1] <= hi_[1])
            mask_of.append([int(j) for j in idx[near_]])
        dirs = np.radians(np.asarray(DECK_GROUND_DIRS_DEG, np.float64))
        args = (DECK_GROUND_STEP_M, DECK_GROUND_OFFS_M, DECK_GROUND_FIX_M, dirs, DECK_GROUND_REACH_M)
        pts = fast.deck_ground_probe(lines, *args)
        elev = (0, 0, 0)
        if len(pts):
            la, lo, _ = self.frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            with revisit.scope() as read:
                z = np.asarray(self.elev_raw(np.asarray(la, np.float64), np.asarray(lo, np.float64)), np.float64).ravel()
            elev = (read.n, read.lidar, read.standin)
        else:
            z = np.zeros(0)
        active, soff, rows = fast.deck_ground_fit(lines, *args, z, masks, mask_of, DECK_GROUND_SLOPE,
                                                  DECK_GROUND_T0_M, DECK_GROUND_T1_M, DECK_GROUND_MASK_M)
        a = 0
        got = {}
        for k, (line, half), on, mo in zip(todo, lines, active, mask_of):
            if on:
                r = np.array(rows[soff[a]:soff[a + 1]], np.float64)
                if DECK_GROUND_ABUT_M > 0 and len(r):
                    r[:, 5] *= deck_ground_abut_taper(line, r[:, 0], [masks[j][0] for j in mo])
                got[k] = (line, half, r)
                a += 1
            else:
                got[k] = None
        # (and along each road or track on the ground under it: its own ground either side, DECK_GROUND_UNDER)
        strips, read2 = self._deck_strips(lines, deck_cells, masks, mask_of)
        elev = tuple(int(x) + int(y) for x, y in zip(elev, read2))
        for k, (line, half), st in zip(todo, lines, strips):
            if st:
                own = got[k]
                got[k] = (line, half, own[2] if own is not None else np.zeros((0, 6)), tuple(st))
        return {k: (got[k], ok, d) for k, ok, d in zip(todo, keep, read_faults)}, elev

    def _deck_strips(self, lines, deck_cells, masks, mask_of):
        """([[(line, half, rows)] per deck of lines], (faults, lidar rule faults, stand-ins) of the elevation read):
        deck_under_strips of each deck [(line, half)] of lines over the roads and tracks on the ground of its cells
        deck_cells (the map's own: roads.map_only, whatever the caller plans on), its neighbour decks masks[mask_of]
        with it, the elevation read once for them all."""
        import revisit
        grounds, todo = {}, []
        for d, ((line, half), cells, mo) in enumerate(zip(lines, deck_cells, mask_of)):
            g = grounds.get(cells)
            if g is None:
                g = grounds[cells] = self._ground_lines_in(cells)
            for pts, gh in deck_under_roads(line, half, g):
                todo.append((d, pts, gh, [(line, half)] + [masks[j] for j in mo]))
        out = [[] for _ in lines]
        if not todo:
            return out, (0, 0, 0)
        allp = np.concatenate([t[1] for t in todo])
        la, lo, _ = self.frame.enu_to_geodetic(allp[:, 0], allp[:, 1], 0.0)
        with revisit.scope() as read:
            z = np.asarray(self.elev_raw(np.asarray(la, np.float64), np.asarray(lo, np.float64)), np.float64).ravel()
        k0 = 0
        for d, pts, gh, near in todo:
            zp = z[k0:k0 + len(pts)]
            k0 += len(pts)
            out[d] += deck_under_strips(lines[d][0], lines[d][1], pts, zp, gh, near)
        return out, (read.n, read.lidar, read.standin)

    def _ground_lines_in(self, cells):
        """[(line (k, 2), half width)] of the roads on the ground (their graded halves) and the tracks on the ground
        (railways.GRADE_HALF_M) of cells, the map's own (roads.map_only: the same whatever the caller plans on), each
        once."""
        import revisit
        out, seen = [], set()
        with roadsmod.map_only():
            for k in cells:
                try:
                    c = self._cell_enu(k)
                except Exception as e:      # (that cell's roads left out; what is made of it short)
                    _caught(e)
                    log.debug("grading: deck ground roads of %s: %s: %s", k, type(e).__name__, e)
                    revisit.fault(here=True)
                    continue
                for line, half in ([(g[0], g[1]) for g in c.get("ground", ())]
                                   + [(t, railwaysmod.GRADE_HALF_M) for t in c.get("rail_ground", ())]):
                    line = np.asarray(line, np.float64)[:, :2]
                    if len(line) < 2:
                        continue
                    key = (round(float(line[0, 0]), 1), round(float(line[0, 1]), 1), round(float(line[-1, 0]), 1),
                           round(float(line[-1, 1]), 1), len(line))
                    if key not in seen:
                        seen.add(key)
                        out.append((line, float(half)))
        return out

    def _pack_of(self, act):
        """deck_ground_apply's arrays of corrected decks act [(line, half, rows)]: (lat/lon box (4,), off, xy, half,
        soff, rows), or None without any."""
        act = [p for p in act if len(p[2])]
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
        return (box, off, xy, half, soff, rows)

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
            _caught(e)
            log.debug("grading: deck ground of cell %s: %s: %s", key, type(e).__name__, e)
            import revisit
            revisit.fault(here=True)
            return []
        return [part for k, p in sorted(patches.items()) for part in deck_patch_parts(k, p)]

    def _portal_cell_decks(self, key):
        """(cell key's corrected decks (_cell_deck_patches), whether they are kept) for a tunnel portal's ground (apply
        roads_only): made here, in this planner's frame, from the map and the elevation alone, whatever this process
        has planned. The ones kept with the cells planned (dgcells: filled as this process plans a cell or reads in
        another region's) made a portal's height depend on the order cells were planned in, on whether their plans came
        from the plan cache and on the planner they were made in (tq425). Kept in memory (PORTAL_DECKS_KEPT) only when
        made complete (revisit.saveable, rule K); else used for this read alone (its faults are in the reader's scopes
        already) and made again at the next (_deck_patches' retry times)."""
        import revisit
        kept = self.__dict__.setdefault("_portal_decks", OrderedDict())
        with self.lock:
            if key in kept:
                kept.move_to_end(key)
                return kept[key], True
        with revisit.scope() as made:
            dg = self._cell_deck_patches(key)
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

    def _deck_ground(self, lat, lon, z, e=None, n=None, keys=None, near=False, portal=False):
        """z (n,) at points (lat, lon) (frame ENU e, n when at hand) with the bridges the elevation holds under mapped
        decks taken out (DECK_GROUND_*): z itself when nothing changes. keys: the planned cells round the points whose
        kept corrections are used (apply); None: the cell this thread is planning's for its own points and the decks
        round the others (_near_pack), else the planned cells' the points lie in (the plans' own elevation: never a cell
        read for it). near: every point by the decks round it (_near_pack), whatever this thread plans and whatever was
        planned before (tunnel_ground). Pure in the map and the elevation (each point's decks are those within
        DECK_GROUND_REACH_M of it, whatever else is asked with it: every one of them is kept with the plans of the
        point's own cell). A point past
        the cell being planned read that cell's decks alone, and a height kept per point (railways' ground, the rail
        nodes, the abutments') was the first planned cell's: plans depended on the order cells were planned in
        (2026-11-12). portal (with keys: a tunnel portal's ground, apply roads_only): the cells' own corrected decks,
        made whatever is planned (_deck_pack_cells)."""
        if not DECK_GROUND_ON or not len(z):
            return z
        if roadsmod.in_map_only():
            # (the 3D solve reads the elevation raw: the deck patches come from the cells planned so far, and its own
            # under_decks handles the decks in the network; #852)
            return z
        try:
            past = None
            if near:
                pack, past = None, np.ones(len(z), bool)
            elif keys is None:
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
        got = fast.deck_ground_apply(ei, ni, np.asarray(z, np.float64)[inside], *pack[1:], DECK_GROUND_BLEND_M,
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
            b = boxes[hit]
            near = ((e[None, :] >= b[:, :1] - r) & (e[None, :] <= b[:, 2:3] + r) & (n[None, :] >= b[:, 1:2] - r)
                    & (n[None, :] <= b[:, 3:4] + r)).any(axis=1)
            hit = hit[near]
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
            revisit.replay(got[2])
            return got[0]
        with revisit.scope() as b:
            patches = self._deck_patches({keys[i]: lines[i] for i in hit}, seen)
        act = [(ln, h, r) for k, p in sorted(patches.items()) for _dk, ln, h, r in deck_patch_parts(k, p)]
        pack = self._pack_of(act) if act else None
        dm = self.__dict__.get("_dg_memo", {})
        with self.lock:
            # (of corrections short of something, or made from a missing cell's neighbours: made again after
            # DECK_GROUND_RETRY_S, as _deck_patches makes them again)
            # (and the faults of their finding, where a deck's line came from a short read: _near_decks keeps none)
            fm = _union_marks([revisit.marks_of(b), revisit.marks_of(found)]
                              + [(bool(seen[k][0]), bool(seen[k][1]), False) for k in mk if k in seen])
            whole = all(k in dm for k in mk) and not (fm[0] or fm[1])
            memo[mk] = (pack, None if whole else time.monotonic(), fm if any(fm) else None)
            while len(memo) > DECK_GROUND_PACKS_KEPT:
                memo.popitem(last=False)
        return pack

    def _near_decks(self, keys, seen=None):
        """(deck keys, [(line, half width)], boxes (n, 4): min e, min n, max e, max n) of the decks of cells keys
        (_decks_in), kept per cell set while every cell was read and none of them short of something (_near_pack asks
        for the same few sets all along). seen: as _decks_in's (nothing on a kept set's read: kept only clean)."""
        import revisit
        # (the decks as this thread reads the roads, map_only: the 3D solve's read of a cell has the map's decks, the build's
        # the solved ones too: one set kept for both gave each the other's, by whichever read first, #852)
        mk = (roadsmod.in_map_only(), *(str(k) for k in keys))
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
        ks = list(decks)
        got = (ks, [decks[k] for k in ks],
               np.array([(*decks[k][0].min(0), *decks[k][0].max(0)) for k in ks], np.float64).reshape(-1, 4))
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

    def tunnel_ground(self, la, lo):
        """The tunnel networks' ground at the points (roads.TunnelProfiles.raw: the cover over a tunnel, its sections,
        its portals' faces): tunnel_raw (the elevation shaped as the blocks' ground; the plans' own elevation without
        one) with the bridges the elevation holds under mapped decks taken out as the plans' own elevation has them
        (_deck_ground, DECK_GROUND_*), by the decks round each point whatever was planned before. On the elevation as
        read, the street bridge over Barcelona's Ronda trench was 5 m of cover over its floor: a low arch under the
        deck, whose portals' lintels and stone tops stood through the deck, while the plans graded the trench's open
        floor under it (2026-11-17)."""
        return _tunnel_ground(self.store, self, la, lo)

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
        keep, lifts = [], {}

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
                        lifts[kk] = (lift_o, ground_z(cand[k]) + lift_o)
                    # (raised as much, or standing as high already: its approach's fill is at this one's level, no
                    # conflict between them: Overpass Road's westbound deck starts 9 m higher than the eastbound's,
                    # its approach on the old embankment, and capped the eastbound ramp to 3 m of 9.9, GitHub #1043)
                    twin = twin or lifts[kk][0] >= TWIN_SHARE * float(got[0]) or \
                        (JUNCTION_RAISE_ON and JR_TWIN and len(got) == 4 and not got[3] and float(got[0]) >= JUNCTION_MIN_LIFT
                         and self._jr_at(xy, computed=True) and lifts[kk][1] >= top - TWIN_TOP_TOL_M)
            if not twin:
                keep.append((line, half))
        return (got[0], keep) + tuple(got[2:])

    @_marked("_xsolve_cache", lambda self, bridge: (
        round(float(bridge[0][0]), 1), round(float(bridge[0][1]), 1), round(float(bridge[-1][0]), 1),
        round(float(bridge[-1][1]), 1), len(bridge)))
    def _xsolve(self, bridge):
        """crossings.ON: the bridge (line (k, 2), a single span no other bridge part joins) and the roads under it
        solved together (crossings.solve), cached per bridge: {"ends": (2, 2) its end points, "raise": (2,) m each end
        is raised over its own ground (its trusted height, filled up to its road's past it, + the lift), "lift": m,
        "cross": [(point (2,), the road's target height there)]}. None where it does not apply (a chain, a long or a
        rail bridge, no road under it, no trusted ground), and the rules as before decide."""
        bridge = np.asarray(bridge, np.float64)[:, :2]
        k = (round(float(bridge[0, 0]), 1), round(float(bridge[0, 1]), 1), round(float(bridge[-1, 0]), 1),
             round(float(bridge[-1, 1]), 1), len(bridge))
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
            log.debug("grading: crossing solve at %s: %s: %s", k, type(e).__name__, e)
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


    # ---- BNE_DECK_STRUCT=abut (road revamp RS S2b part 2a): one abutment height per structure end -------------------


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
        if b is not None and b.short:      # (a stand-in's answer is kept, with its marks: nothing better comes, #222)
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
        Its pieces are the map's own ranges' (roads.level_ranges), read from the layer alone. Kept per cell."""
        got, res = self._memo_get("_raw_lines_memo", str(k))
        if got:
            return res
        f = self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
        out = {"bridges": [], "ground": []}
        if f is not None and len(f):
            # (a road's class from its road spec, its bridge and ground pieces from the published rows read here:
            # never from the layer's kept bridge_specs' being a deck, made from ranges that may have been short since
            # replaced, but for a road with no ground spec)
            rs = roadsmod.road_specs(f, self.urban, self.widths)
            bs = roadsmod.bridge_specs(f)   # (only for a road with no ground spec, bridged its whole length by its tags:
            rows = []                       # its being a deck stands on them, not on ranges that may have been short)
            for i in range(len(f)):
                if rs[i] is None and bs[i] is None:
                    continue
                rngs = roadsmod.tag_level_ranges(f, i)      # (the map's own: as mapped)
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
        return self._memo_put("_raw_lines_memo", str(k), out, cap=256)

    def _gap_cells(self, la, lo, reach):
        """FAST_GAP: the cells round the points (lat, lon) and reach m past them, in their keys' order."""
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        pad = reach / 111320.0
        padlon = pad / max(0.05, dmath.cos(math.radians(float(np.mean(la)))))
        return sorted(set(mapcells.cells_for_points(la, lo, pad, padlon)), key=str)


    @_marked("_landings_in_memo", lambda self, cells: tuple(str(k) for k in cells))
    def _landings_in(self, cells):
        """_fast_landings of the cells' deck ends; kept per cell set when read complete (_memo_put: each pin's part
        asks its own, _landings_each)."""
        mkey = tuple(str(k) for k in cells)
        got, res = self._memo_get("_landings_in_memo", mkey)
        if got:
            return res
        # (landings.rs landing_ends: both ends of every deck line of the cells, in their order, the joint test and each
        # end once at its 0.1 m key. With the map's own ranges: the end at its key and its direction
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
                                         True)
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

    def _over_mapped_underpass(self, bridge):
        """Does a road bridge (line (k, 2) in the frame) span a short road tunnel the map has (railways.road_underpasses:
        the lower road's tunnel part, gradesep's open underpass included), not a motorway's or trunk's (APPROACH_SKIP),
        away from its ends (APPROACH_MIN_CROSS_M)?
        Such a bridge is never raised (UNDER_TUNNEL_FIXED_ON), unless it also spans, away from its ends, a road that
        never dips (APPROACH_SKIP's, on the ground or in a short tunnel) or a track on the ground. A pure function of the map round the bridge, kept per
        bridge (at most 4096)."""
        if not UNDER_TUNNEL_FIXED_ON:
            return False
        b = np.asarray(bridge, np.float64)[:, :2]
        if len(b) < 2:
            return False
        k = (round(float(b[0, 0]), 1), round(float(b[0, 1]), 1), round(float(b[-1, 0]), 1), round(float(b[-1, 1]), 1),
             len(b))
        with self.lock:
            memo = self.__dict__.setdefault("_over_underpass", {})
            if k in memo:
                return memo[k]
        L = float(dnp.hypot(*np.diff(b, axis=0).T).sum())
        res = False
        if L >= 2 * APPROACH_MIN_CROSS_M and self.md is not None:
            la, lo, _ = self.frame.enu_to_geodetic(b[:, 0], b[:, 1], 0.0)
            la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
            pad = 30.0 / 111320.0
            keys = sorted(set(mapcells.cells_for_points(la, lo, pad, pad / max(0.05, dmath.cos(math.radians(float(la[0])))))),
                          key=str)
            # (its cells' short tunnels, each cell's made once: a tunnel crossing the bridge is in a cell of its points;
            # one in two cells is there twice, which changes no crossing)
            got = [u for kk in keys for u in self._cell_underpasses(kk)]
            tun = [xy for xy, c in got if c not in APPROACH_SKIP]

            def mid(hits):
                return any(APPROACH_MIN_CROSS_M <= float(c[1]) <= L - APPROACH_MIN_CROSS_M for c in hits)
            if tun and mid(roadsmod._crossings([b], tun)):
                # (not when the deck also spans what never dips: a motorway's or trunk's road, on the ground or in its
                # own short tunnel, or a track: the deck rises over that as before. Dalton Street in Boston spans a
                # service tunnel and the Mass Pike's carriageway: fixed, its north abutment stood 0.3-1.0 m into the
                # Pike's clearance)
                cs = [self._cell_enu(kk) for kk in keys]
                hard = [np.asarray(line, np.float64)[:, :2] for c in cs for line, _h, gc in c["ground"]
                        if str(gc) in APPROACH_SKIP and len(line) >= 2]
                hard += [xy for xy, c in got if c in APPROACH_SKIP]
                hard += [np.asarray(r, np.float64)[:, :2] for c in cs for r in c.get("rail_ground", ()) if len(r) >= 2]
                res = not (hard and mid(roadsmod._crossings([b], hard)))
        with self.lock:
            if len(memo) > 4096:
                memo.clear()
            memo[k] = res
        return res

    def _cell_underpasses(self, k):
        """Cell k's short road tunnels (railways.road_underpasses over the whole cell, gradesep's open underpasses
        included) as [(xy (k, 2), road class)], made once a cell: each bridge _over_mapped_underpass was asked of read its
        cells and looked for them again, 1,844 times over Yokohama's 110 cells (21 s of a growth's reads). A cell whose
        roads are not there is not kept."""
        memo = self.__dict__.setdefault("_underpass_cells", {})
        with self.lock:
            got = memo.get(str(k))
        if got is not None:
            return got
        feats = self.md.cell(k, layers=("roads",), kind="demand").layers.get("roads")
        cls = []
        inf = float("inf")
        got = railwaysmod.road_underpasses(self.frame, [feats], (-inf, -inf, inf, inf), 10.0, classes=cls)
        out = [(np.asarray(xy, np.float64)[:, :2], str(c)) for (xy, _h), c in zip(got, cls) if len(xy) >= 2]
        if feats is not None and len(feats):
            with self.lock:
                if len(memo) > 1024:
                    memo.clear()
                memo[str(k)] = out
        return out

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
        if self._over_mapped_underpass(bridge):
            return None             # (a bridge over a mapped underpass is not raised: the road under dips)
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
            spans = spans + [b for b in bridges if b is not bridge and len(b) >= 2
                             and float(np.min(dnp.hypot(*(b[:, :2] - xy).T))) <= TWIN_M]
        blo = np.min([b.min(0) for b in spans], axis=0)
        bhi = np.max([b.max(0) for b in spans], axis=0)
        lines, halves, lo_l, hi_l, first, last = self._ground_table(keys, cs)
        near = np.flatnonzero(~((hi_l < lo_b).any(1) | (lo_l > hi_b).any(1)))   # (the rest nowhere near the bridge)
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
                        if bc not in APPROACH_SKIP or len(b) < 2 or b is bridge or kb in seen_b:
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
            over = self._measured_over(bridge, z_at)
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
                self.__dict__.setdefault("_jr_ok", set()).add((round(float(xy[0]) * 2), round(float(xy[1]) * 2)))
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
                if id(b) in chain_ids or len(b) < 2:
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
                and (self._measured_over(bridge, z_at) or 0.0) < OBS_NO_DECK_M and self._crosses_freeway(bridge, cs):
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
            except Exception as e:
                _caught(e)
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
            t.raw = self.tunnel_ground   # (the tunnels' ground, as the road tiles' chain store reads it: _tunnel_pins)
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
        PlanStore's every region): the same solve as the road tiles' and the terrain blocks' stores, on the same
        ground (tunnel_ground), its portals on the ground the roads' plans alone grade (_roads_ground): the grading
        takes a tunnel's floor and sections from it instead of working them out again from its own cell's copy of the
        part (2026-11-12: I-395's ramps under Washington, a 1.4 m step in the ground where the store and the grading
        had read one network from different cells; Porte Maillot's ramp, a tube in the meshes and an open cut in the
        ground, 6 m apart)."""
        holder = self.store if self.store is not None else self
        with holder.lock:
            cs = holder.__dict__.get("_tunnel_cs")
        if cs is not None:
            return cs
        # (the cover read on tunnel_ground; the portals' ground graded from the elevation as read: apply takes the
        # bridges under decks out itself)
        raw = self.tunnel_raw or self.elev_raw
        md, wet, water = self.md, self.wet, self.water

        def ends(la, lo, base=None):
            return self._roads_ground(la, lo, raw(la, lo) if base is None else base)

        def setup(t):
            t.wet, t.water, t.raw, t.ends = wet, water, self.tunnel_ground, ends
            t.stage = ends          # (the road stage point by point: roads_ground_points, as the other stores)
        cs = roadsmod.ChainStore(roadsmod.TunnelProfiles,
                                 lambda k: md.cell(k, layers=("roads",), kind="demand").layers.get("roads"), ends, setup)
        with holder.lock:
            return holder.__dict__.setdefault("_tunnel_cs", cs)

    def _tunnel_sections(self, feats, key=None, road_plans=(), portals=None, arches=None):
        """[(fid, spec, xy, z, kind)] of the tunnels' sections, as the tunnel networks have them (_tunnel_chains: the
        floor and the sections the road tiles draw and the terrain blocks cut their holes for): kind 0 an open road at
        z, 1 a low arch, 2 a full tunnel; z the plans' (the terrain's datum: the floor less ROAD_LIFT, which apply
        adds). portals ({(fid, an end's xy rounded): is a portal}): filled for the covered sections' ends
        (_mouth_plans); arches ({fid: (tube height, mouths)}): for the covered sections lower than a full tube (the
        networks' heights, as roads.arch_raise takes them: _over_arches). A part left out by the networks (under water,
        GitHub #128) has none."""
        import geotiles
        import pools
        out = []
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
                        secs = list(st.sections.get(st._part_id(st._canon_key(k)), ()))   # (a merged copy: its piece's)
                except pools.Abandoned:
                    raise
                except Exception as e:      # (no plans for this tunnel rather than none for the cell)
                    _caught(e)
                    log.debug("grading: tunnel %s: %s: %s", k, type(e).__name__, e)
                    continue
                for sub, _spec, xy, z, _lon in sorted(subs, key=lambda q: int(str(q[0]).rsplit("#", 1)[1])):
                    n = int(str(sub).rsplit("#", 1)[1])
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
                    if kind and arches is not None:
                        with st.lock:
                            th, mo = st.heights.get(str(sub)), st.mouths.get(str(sub))
                        if th is not None:
                            arches[str(sub)] = (float(th), mo)
        return out

    def _approach_profiles(self, key):
        """(t1j, subsea.ONE_PROFILE) [(xy (n, 2) in this frame from the portal outward, its solved heights in the
        plans' datum, its cut under the road's own surface there (<= 0))] of the underwater networks' approaches near cell key: of every tunnel part within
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
            for i in range(len(feats)):
                # (by the map's tags and the feature's box first: a neighbour cell's specs ask for its buildings, and
                # every planned cell asked for its eight neighbours': only a tunnel-tagged road reaching the box is
                # looked at further)
                if not any(kd == "tunnel" for _a, _b, kd in roadsmod.tag_level_ranges(feats, i)):
                    continue
                if not self._feature_near(feats, i, box):
                    continue
                if roadsmod.tunnel_specs(feats)[i] is None:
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
                        if not st.drowned(k, ring):
                            continue            # (a dry network has no approach profile: not solved for this cell)
                        roadsmod.BridgeProfiles.parts_todo(st, [(k, feats, i)])
                        pid = st._part_id(st._canon_key(k))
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
                    for _last, la_, lo_, h, hg in got:
                        if len(h) < 2 or not np.isfinite(h).all() or not np.isfinite(hg).all():
                            continue
                        pe, pn, _ = self.frame.geodetic_to_enu(la_, lo_, 0.0)
                        out.append((np.stack([np.asarray(pe, np.float64), np.asarray(pn, np.float64)], axis=1),
                                    np.asarray(h, np.float64) - ROAD_LIFT,
                                    np.minimum(np.asarray(h, np.float64) - np.asarray(hg, np.float64), 0.0)))
        return out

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
    def _approach_plans(plans, appr):
        """(t1j) plans ([(fid, Plan)]) with the road plans along the solved approaches (appr: _approach_profiles) at
        their heights (earthfast tunnel_approach_apply); a railway's bed yields to them as to a ramped approach
        (_ramp_yield). The road stage's plans are shared: a moved one is a new Plan (_replan)."""
        if not appr:
            return plans
        idx = [i for i, (fid, p) in enumerate(plans) if TUNNEL_TAG not in str(fid) and len(p.xy) >= 2
               and getattr(p, "rank", GRADE_RANK_NONE) != GRADE_RANK_NONE]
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
            float(APPROACH_COS), float(APPROACH_BLEND_M), float(APPROACH_WIDE_M))
        z = np.asarray(z, np.float64)
        mouth = np.asarray(mouth, np.float64)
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
            road_half, hw = plan_halves(spec)      # (its road's carriageway and shoulders, as on the ground: #231)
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
                    mp = Plan(pxy, pzz, hw, road_half=road_half)
                    mp.rank = GRADE_RANK_NONE    # (no grade rank: PR #1050's rank rule pulled the road over a
                    # portal 1.3-1.9 m down to the floor beside the covered zone, a 2.3 m step: Norway #1137)
                    out.append((fid + TUNNEL_TAG + ("m0" if at_start else "m1"), mp))
        return out

    def _open_tunnels(self, feats):
        """(fid, Plan) of the tunnels' open sections (roads.TUNNEL_OPEN_COVER): the ground graded to the road's floor
        (the lower hull of the ground), as the road is drawn (roads._tunnel_chunks): over a footbridge's hump in the
        DEM the road climbed it, the ground over the road (Central Park's transverses, 2026-10-17)."""
        out = []
        for fid, spec, xy, z, kind in self._tunnel_sections(feats):
            if kind == 0:
                road_half, half = plan_halves(spec)    # (as _make_cell's open sections: the road's own halves, #231)
                p = Plan(xy, z, half, road_half=road_half)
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
        with self.lock:
            hit = memo.get(mk)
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
        # (the pieces of one road a cell edge cut apart meet at one height too, WELD_ON)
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
            revisit.fault()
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
        got = fast._ef.profile_pin_field(
            np.ascontiguousarray(np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)),
            np.ascontiguousarray(z, np.float64), np.ascontiguousarray(np.concatenate(qxy)), qoff,
            np.ascontiguousarray(np.concatenate([p[2] for p in pins]), np.float64),
            np.ascontiguousarray(np.concatenate([p[3] for p in pins]), np.float64),
            np.ascontiguousarray(np.concatenate([p[5] for p in pins]), np.float64),
            np.ascontiguousarray(np.concatenate([p[6] for p in pins]), np.float64), [float(p[4]) for p in pins],
            [PIN_TAPER_M, *PIN_GATE_M] + ([ROAD_LIFT - lift] if roadshape.ROBUST_PROFILE else []))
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
        keys = self._keys(lat, lon, PORTAL_REACH_M if roads_only else None)
        if planned_only:
            keys = self._planned_keys(keys)
            if not keys:
                return base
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
        decks = self._under_pack(keys)      # (the decks the solve laid: the ground stays under them, #195)
        graded = graded or decks is not None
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
            if race is not None and racedig.ON:
                keep &= ~race       # (a racetrack over the tunnel: its surface, the tube dug under it, racedig)
            if keep.any():
                # (each tunnel's cover by that tunnel's own roads alone (_over_tunnels_by): a motorway that has tunnels
                # of its own further on was the own road of every tunnel in its cell, and its grading over a primary's
                # tube under it was undone, the bare ground's 2.7 m hump across its lanes, Vienna's A23, #118)
                # (what is undone there is the tunnels' own roads' grading, whose approaches reached up over the tube;
                # a road crossing over it keeps its own cutting: undone too, the hillside stood back up across the road
                # in a strip over each tube, the road's mesh on its profile up to 2.8 m off the ground and banks and
                # pits beside it; the stage road over the A25's twin tubes at Popoli, 2026-11-14)
                # (never below the full grading: what the other roads cut stays as it is, what the tunnel's own plans
                # cut beyond it is undone; the full grading where the other roads cut deeper, so no ledge where a
                # point's cut reaches OVER_TUNNEL_SMALL_M: a trunk's wheel track over the Peripherique's tube at
                # Porte Maillot stepped 2.5 m there from its full grading to the other roads', test_drivability)
                ek, nk, bk = e[keep], n[keep], base.ravel()[keep]
                over = np.full(len(ek), -np.inf)
                for tfeat, m in self._over_tunnels_by(ek, nk).items():
                    over[m] = np.maximum(over[m], self._over_tunnel_ground(keys, ek[m], nk[m], bk[m], lift, tfeat))
                out[keep] = np.maximum(out[keep], over)
        if pinned and PROFILE_PINS is not None and not roads_only and not planned_only:
            # (BNE_ROADSHAPE=profile, P3b: the second stage, the joint profile's approach ground: _pin_field)
            d = self._pin_field(lat.ravel(), lon.ravel(), e, n, out, lift)
            if d is not None:
                if keep is not None:
                    d[keep] = 0.0
                out = out + d
        if decks is not None:
            # (the solve is the decision: the ground is nowhere over a deck's road, #195. Over a tunnel's cover too, as
            # a road crossing over the tube keeps its own cutting there: the solve holds the deck clear of the tube's
            # roof, and the cover kept whole stood 1.2 to 1.6 m over the deck of Rue du General Anselin over Voie AX)
            out = under_decks(e, n, out, decks)
        if plans:
            # (the solve is the decision: under a road's carriageway the ground is that road's solved surface, #154)
            # (the entrances of the cells' covered tunnels, as kept with their plans: read from the cells' map data,
            # a run whose plans came from the revisit cache fetched it again, test_plancache)
            with self.lock:
                zones = _Planner._zones_of(self, self.covers, keys)
            lanes = lane_surface(e, n, pack, lift, decks, self._entrances_of([z[0] for z in zones]))
            if lanes is not None:
                surf, share = lanes
                on = share > 0
                out[on] = share[on] * surf[on] + (1.0 - share[on]) * out[on]
        return out.reshape(shape)

    def _entrances_of(self, covers):
        """tunnel_entrances of the cell covers' lines (their (k, 2+) arrays as kept in self.covers), made once per set of
        covers: it reads nothing but the lines, which a cover keeps for the planner's life (the memo holds them, so their
        ids stay theirs)."""
        memo = self.__dict__.setdefault("_entrances", OrderedDict())
        mk = tuple(id(c) for c in covers)
        with self.lock:
            hit = memo.get(mk)
        if hit is not None:
            return hit[1]
        got = tunnel_entrances([c[:, :2] for c in covers])
        with self.lock:
            if len(memo) >= PLAN_SETS_MAX:
                memo.pop(next(iter(memo)))
            memo[mk] = (covers, got)
        return got

    def _over_tunnel_ground(self, keys, e, n, base, lift, tfeat=None):
        """base at the points over tunnel tfeat's cover graded under the plans of the cells keys that are not that
        tunnel's own road (its sections, mouths and approaches, _cell_own_roads), so a road crossing over the tube keeps
        its grading there while the tunnel's approaches leave the ground over it as it is. tfeat None: no tunnel's own
        road (a cover with no feature)."""
        mk = (tuple(sorted(str(k) for k in keys)), tfeat)
        memo = self.__dict__.setdefault("_over_sets", {})
        with self.lock:
            hit = memo.get(mk, False)
        if hit is False:
            # (which plans are a tunnel's own: each cell's own verdict, _cell_own_roads, not one made from whatever
            # cells this call reached: the block and a road tile reaching other cells grade the same point alike)
            cells = [self._cell_own_roads(k) for k in keys]
            own = set().union(*(s for _ps, o in cells for t, s in o.items() if tfeat is None or t == tfeat))
            got = {}
            for ps, _o in cells:
                for fid, p in ps:
                    pk = (fid, float(p.xy[0, 0]), float(p.xy[0, 1]))
                    if pk not in own:
                        got.setdefault(pk, p)
            plans = [got[k] for k in sorted(got)]   # (in key order and merged, as _plan_set: the same sums everywhere)
            # (no copies: the merge replaces its list's items, it never changes a Plan, and this list is our own)
            hit = merge_plan_set(plans) if plans else None
            with self.lock:
                if all(k in self.cells for k in keys):
                    if len(memo) >= PLAN_SETS_MAX:
                        memo.pop(next(iter(memo)))
                    memo[mk] = hit
        if hit is None:
            return base
        # (never above the bare ground: only what would cut the cover down is undone here, and it stays a cut)
        return np.minimum(grade_points(e, n, base, hit, lift), base)

    def _cell_own_roads(self, key):
        """(plans of cell key, {tunnel feature: {(fid, first x, first y)} of the plans that are its own road}): its
        sections and mouths (TUNNEL_TAG), the plans of its map feature, and a road ending within OVER_TUNNEL_APPROACH_M
        of one of their ends. Per tunnel: a road that is one tunnel's own is another's road over it. Made once per cell
        from that cell's plans alone, so the verdict on a plan is the same whatever other cells a call reaches; a
        cell's plans are kept for good, and so is this."""
        ps = self._cell_plans(key)
        memo = self.__dict__.setdefault("_own_roads", {})
        with self.lock:
            got = memo.get(key)
        if got is not None and got[0] is ps:
            return got
        ends_of = {}            # tunnel feature -> its plans' ends
        for fid, p in ps:
            if TUNNEL_TAG in fid:
                ends_of.setdefault(_tunnel_feature(fid), []).extend(np.asarray(p.xy)[[0, -1], :2])
        # (an approach mapped as a way of its own, ending at the portal: the Peripherique's trunk into its tube at Porte
        # Maillot, its descent cutting the ground over the tube under Avenue de Neuilly)
        # (every end of the tunnel's plans, not its real portals alone (the mouth plans' portal ends): those ends are
        # its sections' joins too, a T junction at a portal or a side road ending at a trench's joint counts as the
        # tunnel's own and loses its grading over the tubes, as every road's was undone before. The portals alone lost
        # that trunk, which reaches its tube at a join: Porte Maillot 296.2 -> 296.8, test_drivability, 2026-11-15)
        own = {}
        if ends_of:
            ends = np.asarray([np.asarray(p.xy)[[0, -1], :2] for _f, p in ps], np.float64)     # (plans, 2, 2)
            for t, pts in sorted(ends_of.items()):
                pt = np.asarray(pts, np.float64)
                d = dnp.hypot(ends[:, :, None, 0] - pt[None, None, :, 0], ends[:, :, None, 1] - pt[None, None, :, 1])
                near = (d <= OVER_TUNNEL_APPROACH_M).any(axis=(1, 2))
                own[t] = {(fid, float(p.xy[0, 0]), float(p.xy[0, 1])) for (fid, p), nr in zip(ps, near)
                          if nr or _tunnel_feature(fid) == t}
        got = (ps, own)
        with self.lock:
            if key in self.cells:
                memo[key] = got
        return got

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
            revisit.replay(was)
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
            specs = roadsmod.road_specs(feats, self.urban, self.widths)
            placement = roadsmod.placement_context([feats], self.urban, self.widths)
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
                revisit.replay(was)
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
        import fast
        fast.require(0, "over_tunnel")
        mask = np.zeros(len(e), bool)
        ee, nn = np.ascontiguousarray(e, np.float64), np.ascontiguousarray(n, np.float64)
        for xy, hw in zones:
            fast._ef.over_tunnel(mask, ee, nn, np.ascontiguousarray(xy[:, :2], np.float64), float(hw), 0.0)
        return mask if mask.any() else None

    def _over_tunnels(self, e, n, keys=None):
        """Which points lie over a covered tunnel (its half width + TUNNEL_KEEP_M), or None: the tunnels of the cells
        keys (None: of every cell planned so far; _zones_of)."""
        with self.lock:
            zones = _Planner._zones_of(self, self.covers, keys)
        if not zones or not len(e):
            return None
        import fast
        fast.require(0, "over_tunnel")      # (Rust: per segment near the points, without the GIL)
        mask = np.zeros(len(e), bool)
        ee, nn = np.ascontiguousarray(e, np.float64), np.ascontiguousarray(n, np.float64)
        for z in zones:
            fast._ef.over_tunnel(mask, ee, nn, np.ascontiguousarray(z[0][:, :2], np.float64), float(z[1]),
                                 float(TUNNEL_KEEP_IN_M))
        return mask if mask.any() else None

    def _over_tunnels_by(self, e, n):
        """{tunnel feature (None: a cover with none): (n,) bool, the points over its covers} (_over_tunnels per
        tunnel), in feature order."""
        with self.lock:
            zones = [z for v in self.covers.values() for z in v]
        import fast
        fast.require(0, "over_tunnel")
        out = {}
        ee, nn = np.ascontiguousarray(e, np.float64), np.ascontiguousarray(n, np.float64)
        for z in zones:
            t = z[2] if len(z) > 2 else None
            m = out.setdefault(t, np.zeros(len(e), bool))
            fast._ef.over_tunnel(m, ee, nn, np.ascontiguousarray(z[0][:, :2], np.float64), float(z[1]),
                                 float(TUNNEL_KEEP_IN_M))
        return {t: out[t] for t in sorted(out, key=lambda t: (t is not None, str(t))) if out[t].any()}


def mapped_plan(p, fn):
    """Plan p with its vertices through fn (xy (n, 2) -> (n, 2): geotiles.world_xy_map); heights, widths, cuttings and
    banking as they are (geodetic, or along / across the road)."""
    q = Plan(fn(p.xy), p.z, p.half, p.abut, p.cut, p.road_half)
    q.rid, q.max_wall, q.bank = p.rid, p.max_wall, getattr(p, "bank", None)
    q.rank = getattr(p, "rank", GRADE_RANK_NONE)
    q.steep = getattr(p, "steep", False)
    q.open_tunnel = getattr(p, "open_tunnel", False)
    q.tunnel_section = getattr(p, "tunnel_section", False)
    q.surface_width = getattr(p, "surface_width", False)
    set_widen(q, getattr(p, "widen", None))
    return q


class PlanStore:
    """Every road plan of a process, whatever the anchor: one _Planner per planning region (geotiles.PLAN_Z), made on
    first use. mapdata, elev (lat, lon -> m at PROFILE_ZOOM, raw), widths as the Grader's; urban the build's land
    cover (roads.road_specs' urban_fn: the road tiles' own, so a road is planned at the width they paint, #413; None:
    rural everywhere, as the tiles of a run without it); wet, dem, shared (the planners' settings) set after it is made,
    as on a Grader (which forwards them here)."""

    def __init__(self, mapdata, elev, widths=None, urban=None):
        self.md, self.elev, self.widths, self.urban = mapdata, elev, widths, urban
        global _ACTIVE_STORE
        _ACTIVE_STORE = self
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


class SolveMissing(RuntimeError):
    """GRADE3D_ON: a road, deck, tunnel or track the build lays has no height from the 3D solve: a fault of the solve's
    members or pieces to fix, not one to build round (there is no fallback)."""


def solved_line(xy, z, what=None):
    """GRADE3D_ON: z (a line's heights read on the solve's pieces, nan off them) with the points off them filled along
    the line from those on them (held level past the last): the build lays a road, deck or tunnel on the solve's line
    whole, not on its own heights where its mapped line runs a little past a piece (an end, a fused copy). No point on
    one: SolveMissing (what: the line's name for it), or None without what."""
    z = np.asarray(z, np.float64)
    ok = np.isfinite(z)
    if not ok.any():
        if what is not None:
            xy = np.asarray(xy, np.float64)[:, :2]
            raise SolveMissing("grade3d: no solved height on %s, %d points from %s to %s" % (
                what, len(xy), np.round(xy[0], 1).tolist(), np.round(xy[-1], 1).tolist()))
        return None
    if ok.all():
        return z
    xy = np.asarray(xy, np.float64)[:, :2]
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    return dnp.interp(s, s[ok], z[ok])


def _deck_z_hook(frame, lines, fids=None):
    """roads.DECK_Z_HOOK: per deck line (frame ENU (k, 2+)), (its heights (frame up m) from its carriageway's profile,
    the m of structure the solve held under its road where it laid it as a road on the ground over a tube
    (gradeshapes.COVER_M, the tube's roof: clearance_need), None for a deck it laid as a deck), or None where it is not
    one's."""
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
        z = None
        depth = None
        if fid is not None:
            # (a deck the solve made of a road on the ground over a tube (grade3d.decks): the solve laid it as that
            # road, its "set" piece there)
            modes = ("deck", "set") if fid in _SOLVED_DECK_FIDS else ("deck",)
            zz, got = pl._shape_at(xy, xy, fid, modes)
            z = solved_line(xy, zz, "deck %s" % fid)
            laid = {m for m in got if m is not None}
            if z is not None:
                # (a car park's storey: the slab the solve held under it, gradeshapes.structure_depth, as its members
                # read it: roads.car_park_road on the cell's limits; a road on the ground the solve made a deck of over
                # a tube: the tube's roof, a car park's road its slab over its car park's aisle, #723)
                mid = len(la) // 2
                lims = pl._cell_enu(mapcells.cell_of(float(la[mid]), float(lo[mid]))).get("height_limits") or []
                park = roadsmod.car_park_road(xy, lims)
                depth = _gsh.CAR_PARK_SLAB_M if park else _gsh.COVER_M if laid == {"set"} else None
        if z is None:
            out.append(None)
            continue
        out.append((np.asarray(frame.geodetic_to_enu(la, lo, np.asarray(z, np.float64))[2], np.float64), depth))
    return out if any(o is not None for o in out) else None


roadsmod.DECK_Z_HOOK = _deck_z_hook


def _road_plans(pl, key):
    """({road: [Plan]}, the roads with a line on either side somewhere: Plan.cut) of cell key's plans on the ground
    (planner pl's frame): a road's pieces and its lane sections' under the road's id (_shape_pick's family), not a
    tunnel's own plans. Kept per plans list."""
    plans = pl._cell_plans(key)
    memo = pl.__dict__.setdefault("_road_plans_memo", {})
    got = memo.get(key)
    if got is None or got[0] is not plans:
        by, lined = {}, set()
        for fid, p in plans or ():
            if p is not None and TUNNEL_TAG not in str(fid):
                road = str(fid).split(":")[0].partition("~lanes")[0]
                by.setdefault(road, []).append(p)
                if p.cut is not None and np.isfinite(np.asarray(p.cut, np.float64)[:, [0, 3]]).any():
                    lined.add(road)
        got = (plans, by, frozenset(lined))
        with pl.lock:
            if len(memo) > 64:
                memo.clear()
            memo[key] = got
    return got[1], got[2]


def _ground_ends(store, la, lo, road, homes):
    """(left (k,), right (k,), core (k,)) per point (la, lo) of road's line: m out from the line on each side, in its own
    direction, to where the road's own ground at its level ends by the grading's lines (Plan.cut: a level wall's face,
    or the higher road's fall past the lower one's wall band, level_walls; a cutting's wall, _add_cuts; an abutment's),
    NaN where none or off its plans; core: that plan's core half (Plan.half). Its plans in the cells homes, the nearest
    within its core of each point."""
    k = len(la)
    best = np.full(k, np.inf)
    left, right, core = np.full(k, np.nan), np.full(k, np.nan), np.full(k, np.nan)
    cells = [(key, store.planner_of_cell(key)) for key in homes]
    cells = [(key, pl, _road_plans(pl, key)) for key, pl in cells]
    if not any(road in lined for _k, _pl, (_by, lined) in cells):
        return left, right, core         # (no line anywhere it runs: the most of a map's roads, read at once)
    for key, pl, (by, _lined) in cells:
        plans = by.get(road)
        if not plans:
            continue
        e, n, _ = pl.frame.geodetic_to_enu(la, lo, 0.0)
        xy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
        tu = np.gradient(xy, axis=0) if k >= 2 else np.tile([1.0, 0.0], (k, 1))
        for p in plans:
            if len(p.xy) < 2:
                continue
            q, u, _t, j = nearest_on_line(xy, p.xy)
            d = dnp.hypot(*(xy - q).T)
            take = (d < best) & (d <= float(p.half))
            if not take.any():
                continue
            c = np.full((len(p.xy) - 1, 6), np.nan) if p.cut is None else np.asarray(p.cut, np.float64)
            side = u[:, 0] * (xy[:, 1] - q[:, 1]) - u[:, 1] * (xy[:, 0] - q[:, 0])     # (the point left of its line)
            lo_, ro_ = c[j, 0] - side, c[j, 3] + side
            same = (tu * u).sum(1) >= 0.0
            best[take] = d[take]
            left[take] = np.where(same, lo_, ro_)[take]
            right[take] = np.where(same, ro_, lo_)[take]
            core[take] = float(p.half)
    return left, right, core


def _narrow_hook(frame, lines, fids, deck):
    """roads.NARROW_HOOK: per line (frame ENU (k, 2+)) of road fids[n], a deck's (deck True) or one on the ground's,
    (left (k,), right (k,), core (k,) bool): m the 3D solve's shoulders narrow its piece's band by there on its left and
    right, in the line's own direction (_shape_narrow_at, grade3d.shoulders, #161), NaN where it has none, and whether
    that band is a road on the ground's graded core there: a road on the ground's always, and a deck's where the solve
    laid it as that road (its "set" piece: a deck it made over a tube), not a deck's own slab; None for a line with
    none at all. On the ground also to where its own ground at its level ends by the grading's own lines
    (_ground_ends: the core less that, where more): what the road is painted and walled to is the ground the grading
    laid for it."""
    store = _ACTIVE_STORE
    if store is None:
        return None
    out = []
    for fid, ln in zip(fids, lines):
        ln = np.asarray(ln, np.float64)[:, :2]
        la, lo, _ = frame.enu_to_geodetic(ln[:, 0], ln[:, 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        pl, _idx = store.planners_of(la[len(la) // 2:len(la) // 2 + 1], lo[len(lo) // 2:len(lo) // 2 + 1])[0]
        e, n, _ = pl.frame.geodetic_to_enu(la, lo, 0.0)
        xy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
        homes = pl._homes_of(xy)
        road = str(fid).partition("~lanes")[0]
        left = right = np.full(len(xy), np.nan)
        cored = np.full(len(xy), not deck)
        if any(road in pl._narrowed(h) for h in homes):     # (else none from the solve: the most of a map's roads)
            modes = ((("deck", "set") if str(fid) in _SOLVED_DECK_FIDS else ("deck",)) if deck else
                     ("fill", "cut", "set"))
            left, right = pl._shape_narrow_at(xy, xy, str(fid), modes, homes, deck)
            if deck and "set" in modes:
                cored = np.array([m == "set" for m in pl._shape_at(xy, xy, str(fid), modes, homes)[1]], bool)
        if not deck:
            el, er, core = _ground_ends(store, la, lo, road, homes)
            left, right = np.fmax(left, core - el), np.fmax(right, core - er)
        out.append((left, right, cored) if np.isfinite(left).any() or np.isfinite(right).any() else None)
    return out


roadsmod.NARROW_HOOK = _narrow_hook

_SOLVED_DECK_FIDS = set()      # the roads a solve made a deck of (_solved_decks_hook): their decks' heights are "set"
_TUBES_MEMO = "_solved_tubes"


def _tubes(feats):
    """[(lon/lat line (k, 2), bbox (4,))] of the map's tunnel pieces of a layer (roads and tracks), kept on it."""
    got = feats.__dict__.get(_TUBES_MEMO)
    if got is None:
        got = []
        for j in range(len(feats)):
            rng = [(a, b) for a, b, kd in roadsmod.tag_level_ranges(feats, j) if kd == "tunnel"]
            if not rng:
                continue
            rings = [r for part in feats.parts(j) for r in part if len(r) >= 2]
            for r in roadsmod.sub_polylines(rings, rng, whole=False):
                r = np.asarray(r, np.float64)
                if len(r) >= 2:
                    got.append((r, np.r_[r.min(axis=0), r.max(axis=0)]))
        feats.__dict__[_TUBES_MEMO] = got
    return got


def _ring_fraction(ring, p):
    """The fraction of lon/lat polyline ring (sub_polyline's metric: metres, lon scaled by the cos of its mean lat) of
    its point nearest p (lon, lat), and that point's distance (m)."""
    c = dmath.cos(math.radians(float(np.mean(ring[:, 1]))))
    q = np.c_[ring[:, 0] * c, ring[:, 1]] * 111320.0
    pp = np.array([p[0] * c, p[1]]) * 111320.0
    a, b = q[:-1], q[1:]
    ab = b - a
    L = dnp.hypot(ab[:, 0], ab[:, 1])
    t = np.clip(((pp - a) * ab).sum(1) / np.maximum(L * L, 1e-12), 0.0, 1.0)
    d = dnp.hypot(*(a + t[:, None] * ab - pp).T)
    k = int(np.argmin(d))
    s = np.r_[0.0, np.cumsum(L)]
    return float((s[k] + t[k] * L[k]) / max(s[-1], 1e-9)), float(d[k])


def _solved_decks_hook(feats, i):
    """roads.SOLVED_DECKS_HOOK: [(a, b)] fractions of feature i the 3D solve makes a deck over (grade3d.decks): where
    one of its ground pieces crosses a tunnel piece of the layer, the blocks there solved and their decks of it taken.
    Kept on the layer."""
    store = _ACTIVE_STORE
    if store is None:
        return []
    memo = feats.__dict__.setdefault("_solved_decks", {})
    got = memo.get(i)
    if got is not None:
        return got
    got = memo[i] = _solved_decks(store, feats, i)
    return got


def _tubes_crossed(feats):
    """Whether a road on the ground of feats crosses a tube piece of the layer (the blocks _solved_decks asks)."""
    tubes = _tubes(feats)
    if not tubes:
        return False
    for i in range(len(feats)):
        rings = [np.asarray(r, np.float64) for part in feats.parts(i) for r in part if len(r) >= 2]
        pieces = roadsmod.ground_ranges(roadsmod.tag_level_ranges(feats, i), 0.0)
        if len(rings) != 1 or not pieces:
            continue
        for g in roadsmod.sub_polylines(rings, pieces, whole=True):
            g = np.asarray(g, np.float64)
            if len(g) < 2:
                continue
            lo, hi = g.min(axis=0), g.max(axis=0)
            for t, box in tubes:
                if (box[2:] < lo).any() or (box[:2] > hi).any() or not roadsmod._crosses(g, t):
                    continue
                return True
    return False


def _solved_decks(store, feats, i):
    tubes = _tubes(feats)
    if not tubes:
        return []
    rings = [np.asarray(r, np.float64) for part in feats.parts(i) for r in part if len(r) >= 2]
    pieces = roadsmod.ground_ranges(roadsmod.tag_level_ranges(feats, i), 0.0)
    if len(rings) != 1 or not pieces:
        return []
    ring = rings[0]
    hits = []
    for g in roadsmod.sub_polylines(rings, pieces, whole=True):
        g = np.asarray(g, np.float64)
        if len(g) < 2:
            continue
        lo, hi = g.min(axis=0), g.max(axis=0)
        for t, box in tubes:
            if (box[2:] < lo).any() or (box[:2] > hi).any() or not roadsmod._crosses(g, t):
                continue
            hits.append(_cross_point(g, t))
    if not hits:
        return []
    hits = np.asarray(hits, np.float64)
    pl, _idx = store.planners_of(hits[:1, 1], hits[:1, 0])[0]
    e, n, _ = pl.frame.geodetic_to_enu(hits[:, 1], hits[:, 0], 0.0)
    from grade3d import region as _region
    spans = _region.decks_at(pl, str(feats.ids[i]), np.c_[np.asarray(e, np.float64), np.asarray(n, np.float64)])
    out = []
    for a, b in spans:
        # (the deck's points every metre on this copy of the road: a layer holds a long road cut to its cell, and the
        # blocks hold the road's decks wherever they are along it)
        n = max(2, int(np.ceil(float(dnp.hypot(*(np.asarray(b) - np.asarray(a)))))) + 1)
        ab = np.linspace(np.asarray(a, np.float64), np.asarray(b, np.float64), n)
        la, lo_, _ = pl.frame.enu_to_geodetic(ab[:, 0], ab[:, 1], 0.0)
        on = [_ring_fraction(ring, (float(x), float(y))) for x, y in zip(np.asarray(lo_), np.asarray(la))]
        fs = [f for f, d in on if d <= DECK_ON_LINE_M]
        if fs:
            out.append((min(fs), max(fs)))
    if out:
        _SOLVED_DECK_FIDS.add(str(feats.ids[i]))
    return sorted(out)


DECK_ON_LINE_M = 3.0       # m: a solved deck's ends lie on its road's line (grade3d samples it); farther is an error


def _cross_point(a, b):
    """The first point where polylines a and b (lon/lat) cross."""
    for j in range(len(a) - 1):
        p, r = a[j], a[j + 1] - a[j]
        for k in range(len(b) - 1):
            q, s = b[k], b[k + 1] - b[k]
            den = r[0] * s[1] - r[1] * s[0]
            if abs(den) < 1e-18:
                continue
            t = ((q - p)[0] * s[1] - (q - p)[1] * s[0]) / den
            u = ((q - p)[0] * r[1] - (q - p)[1] * r[0]) / den
            if 0 <= t <= 1 and 0 <= u <= 1:
                return p + t * r
    return a[len(a) // 2]


roadsmod.SOLVED_DECKS_HOOK = _solved_decks_hook


# The roads layer as the build reads it (#319): the 3D solve pushes a road on the ground aside in plan where the wall
# between it and a road in a cutting beside it has no room (grade3d.plan), and every reader of the layer (the road
# meshes and paint, the AI graph, grading's plans, walls and fills, the buildings' clearance, the lane sections) reads
# the road there: MapData hands the build this layer (MapData.plan_store_fn: the process's PlanStore), the solve the
# map's own (roads.map_only). One line, the one the solve put the road on; no reader moves it again.
PLAN_MOVED_M = 1e-4         # m: a road moved less than this is where the map has it
PLAN_KEPT_KEYS = ("_bnge_stamp", "_bnge_fallback", "_osm_built", "_rails_built", "_lanes_built", "_drive_built",
                  "_lidar_rule")    # (what the decode set on a layer, kept on its moved copy: not memos made from it)


def planned_roads(store, md, key, feats, at=None):
    """feats (cell key's roads layer, as the decode made it) as the build reads it: each road the 3D solve moves in
    plan (the blocks over the layer: grade3d.region.blended's moves of its "set" pieces) moved there, its line read
    every roads.LINE_STEP_M where it moves (as its lines are where they taper, shift or move); feats itself where none moves. Kept on feats (one copy per layer object).
    at (lon / lat (n, 2) points of its roads): the roads right at those points alone, for a reader of a few places
    (MapData.roads_at): of the cell's blocks only those round the points are solved, so elsewhere a road may lie where
    the map has it. Kept by the blocks read, never as the whole cell's."""
    memo = feats.__dict__.get("_bnge_planned")
    if memo is None or memo[0] is not store:
        memo = feats.__dict__["_bnge_planned"] = (store, {})
    if at is None and None in memo[1]:
        return memo[1][None]
    if not len(feats) or not len(feats.lonlat):
        return feats
    from grade3d import region as _region
    key = mapcells.parse(str(key)) if not isinstance(key, mapcells.CellKey) else key
    pl = store.planner_of_cell(key)
    # (the blocks over the cell and CELL_PAD_M round it, as its heights' (region.cell_profiles): a long road's copy is
    # moved where its cell's are, not along its whole length kilometres off)
    lo, hi = _region.cell_box(pl, key)
    need = _region.blocks_over(lo - _region.CELL_PAD_M, hi + _region.CELL_PAD_M)
    if at is not None:
        at = np.asarray(at, np.float64).reshape(-1, 2)
        e, n, _ = pl.frame.geodetic_to_enu(at[:, 1], at[:, 0], 0.0)
        near = set(_region.blocks_round(np.c_[np.asarray(e, np.float64), np.asarray(n, np.float64)]))
        need = [b for b in need if b in near]
    kept = None if at is None else tuple(need)
    if kept not in memo[1]:
        memo[1][kept] = _planned_roads(pl, md, key, feats, need)
    return memo[1][kept]


def _planned_roads(pl, md, key, feats, need):
    """planned_roads' layer: feats with its roads moved as the blocks need [(bx, by)] of planner pl move them."""
    import geodesy
    import hashlib
    import mapgeom
    import neighbours
    from grade3d import region as _region
    xy = feats.xy_in(pl.frame)
    got = {k: _region.block(pl, *k) for k in need}
    fids = {f for blk in got.values() for f, mode in blk.moves if mode == "set"}
    if not fids:
        return feats
    co = np.asarray(feats.coord_off, np.int64)
    ro = np.asarray(feats.ring_off, np.int64)
    po = np.asarray(feats.part_off, np.int64)
    rings = [feats.lonlat[co[r]:co[r + 1]] for r in range(len(co) - 1)]
    changed = False
    for i, fid in enumerate(feats.ids.tolist()):
        if str(fid) not in fids:
            continue
        for r in range(ro[po[i]], ro[po[i + 1]]):
            pts = xy[co[r]:co[r + 1]]
            if len(pts) < 2:
                continue
            dense = roadsmod.densify(pts, roadsmod.LINE_STEP_M)
            keep = (dense[:, None, :] == pts[None, :, :]).all(-1).any(1)        # (its own points)
            _z, v = _region.blended(got.values(), str(fid), "set", dense)
            moved = dnp.hypot(v[:, 0], v[:, 1]) >= PLAN_MOVED_M
            if not moved.any():
                continue
            near = moved | np.r_[moved[1:], False] | np.r_[False, moved[:-1]]
            pick = keep | near
            q = dense[pick] + v[pick]
            la, lo, _ = pl.frame.enu_to_geodetic(q[:, 0], q[:, 1], 0.0)
            rings[r] = np.stack([np.asarray(lo, np.float64), np.asarray(la, np.float64)], axis=1)
            changed = True
    if not changed:
        return feats
    out = mapgeom.Features(feats.layer, feats.ids, feats.kind, feats.part_off, feats.ring_off,
                           np.r_[0, np.cumsum([len(r) for r in rings])].astype(np.int64),
                           np.concatenate(rings).astype(np.float64), None, feats.own, feats.clipped,
                           dict(feats.attrs), dict(feats.rules))
    lat_c, lon_c = key.center()
    out.localize(geodesy.EnuFrame(lat_c, lon_c, 0.0))
    for k in PLAN_KEPT_KEYS:
        if k in feats.__dict__:
            out.__dict__[k] = feats.__dict__[k]
    cell = feats.__dict__.get("_bnge_cell")
    if cell is not None:
        # (what is kept of a layer is keyed by its cell and its map data's versions: the moved layer's by its lines too)
        # (no baked pack or shared archive holds it: theirs are the map's layers, their versions JSON this is not)
        dig = hashlib.sha1(np.ascontiguousarray(out.lonlat).tobytes()).hexdigest()[:16]
        out.__dict__["_bnge_cell"] = (cell[0], cell[1], "%s plan:%s" % (cell[2], dig))
    out.__dict__["_bnge_neighbours"] = neighbours.neighbours_hook(md, key)
    out.__dict__["_bnge_map"] = feats      # (what its roads are is read there: roads.map_layer)
    return out


def _track_z_hook(frame, rails):
    """railways.TRACK_Z_HOOK: per rail part of rails ([(fid, class, kind, xy (k, 2))] in frame), the bed (an elevation,
    as the solve's heights are) an interchange's solve gave its track (the profile "rail:<fid>" of its shapes: the rails'
    top less RAIL_TOP_M), NaN where it gave none, or None for a part with none of it. Whoever draws it in a frame takes
    it to that frame's heights (railways._read_back)."""
    store = _ACTIVE_STORE
    if store is None:
        return None
    out = []
    for fid, _cls, _kind, xy in rails:
        xy = np.asarray(xy, np.float64)[:, :2]
        if len(xy) < 2:
            out.append(None)
            continue
        la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        pl, _idx = store.planners_of(la[len(la) // 2:len(la) // 2 + 1], lo[len(lo) // 2:len(lo) // 2 + 1])[0]
        e, n, _ = pl.frame.geodetic_to_enu(la, lo, 0.0)
        pxy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
        z, _m = pl._shape_at(pxy, pxy, "rail:" + str(fid), ("track",))
        out.append(np.asarray(solved_line(pxy, z, "track %s" % fid), np.float64))
    return out if any(o is not None for o in out) else None


railwaysmod.TRACK_Z_HOOK = _track_z_hook


def _tunnel_z_hook(frame, lines, fids):
    """roads.TUNNEL_Z_HOOK: per tunnel line (frame ENU (k, 2+)) of road fids[n], its heights (frame up m) from its
    interchange's shape (the dip the road goes down in under what crosses it), or None where the shape has not all of
    it."""
    store = _ACTIVE_STORE
    if store is None:
        return None
    out = []
    for fid, ln in zip(fids, lines):
        ln = np.asarray(ln, np.float64)[:, :2]
        la, lo, _ = frame.enu_to_geodetic(ln[:, 0], ln[:, 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        pl, _idx = store.planners_of(la[len(la) // 2:len(la) // 2 + 1], lo[len(lo) // 2:len(lo) // 2 + 1])[0]
        e, n, _ = pl.frame.geodetic_to_enu(la, lo, 0.0)
        xy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
        z, _m = pl._shape_at(xy, xy, str(fid), ("cut",))
        z = solved_line(xy, z, "tunnel %s" % fid)
        out.append(np.asarray(frame.geodetic_to_enu(la, lo, z)[2], np.float64))
    return out


roadsmod.TUNNEL_Z_HOOK = _tunnel_z_hook


def _tunnel_ceil_hook(frame, lines, fids, mode="ceil"):
    """roads.TUNNEL_CEIL_HOOK: per tunnel line (frame ENU (k, 2+)) of road fids[n], the underside of what the 3D solve
    holds over it (grade3d.outputs.ceilings) at its points (frame up m), NaN where nothing is; None for a line with none.
    mode "carry" (roads.TUNNEL_CARRY_HOOK): of the tracks on the ground over it alone."""
    store = _ACTIVE_STORE
    if store is None:
        return None
    out = []
    for fid, ln in zip(fids, lines):
        ln = np.asarray(ln, np.float64)[:, :2]
        la, lo, _ = frame.enu_to_geodetic(ln[:, 0], ln[:, 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        pl, _idx = store.planners_of(la[len(la) // 2:len(la) // 2 + 1], lo[len(lo) // 2:len(lo) // 2 + 1])[0]
        e, n, _ = pl.frame.geodetic_to_enu(la, lo, 0.0)
        xy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
        z, _m = pl._shape_at(xy, xy, str(fid), (mode,))
        z = np.asarray(z, np.float64)
        if not np.isfinite(z).any():
            out.append(None)
            continue
        up = np.asarray(frame.geodetic_to_enu(la, lo, np.where(np.isfinite(z), z, 0.0))[2], np.float64)
        out.append(np.where(np.isfinite(z), up, np.nan))
    return out


roadsmod.TUNNEL_CEIL_HOOK = _tunnel_ceil_hook
roadsmod.TUNNEL_CARRY_HOOK = lambda frame, lines, fids: _tunnel_ceil_hook(frame, lines, fids, "carry")
roadsmod.ROAD_CORE_HOOK = lambda spec: plan_halves(spec)[1]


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


def _tunnel_ground(store, own, la, lo):
    """_Planner.tunnel_ground / Grader.tunnel_ground: store's tunnel_raw (own's without a store) at the points, each
    point's bridges under mapped decks taken out by its planning region's planner (own without a store)."""
    raw = (store if store is not None else own).tunnel_raw or (own.elev_raw if own is not None else store.elev)
    la = np.asarray(la, np.float64)
    lo = np.asarray(lo, np.float64)
    z = np.asarray(raw(la, lo), np.float64)
    if not DECK_GROUND_ON or z.size == 0 or z.size != la.size:
        return z
    la_, lo_, b = la.ravel(), lo.ravel(), z.ravel()
    out = b
    for pl, idx in ([(own, None)] if store is None else store.planners_of(la_, lo_)):
        zb = b if idx is None else b[idx]
        got = pl._deck_ground(la_ if idx is None else la_[idx], lo_ if idx is None else lo_[idx], zb, near=True)
        if got is zb:
            continue
        if out is b:
            out = np.array(b, np.float64, copy=True)
        if idx is None:
            out[:] = got
        else:
            out[idx] = got
    return out.reshape(z.shape)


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
            # (keyed by where each plan starts in its region's frame, as _plan_set keys them: by its start in this
            # frame two plans of one road part level in x there were ordered by the anchor's rotation)
            region = self.store.planner_of_cell(key)._cell_plans(key)
            for (fid_part, r), (_fid, p) in zip(region, self._cell_plans(key)):
                if roads_only and TUNNEL_TAG in fid_part:
                    continue
                got.setdefault((fid_part, float(r.xy[0, 0]), float(r.xy[0, 1])), p)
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

    def tunnel_ground(self, la, lo):
        """_Planner.tunnel_ground by the points' regions: the tunnel networks' ground (roads.TunnelProfiles.raw), the
        road tiles' and terrain blocks' chain stores' as the plans' own (_tunnel_chains)."""
        return _tunnel_ground(self.store, None, la, lo)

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
            q.tunnel_section = getattr(p, "tunnel_section", False)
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


def deck_ground_abut_taper(line, s, others, fade=None, joint=None):
    """(m,) factors of a deck's ground correction at its stations' arcs s (DECK_GROUND_*): 0 at an end no other deck
    goes on from (others: their lines (k, 2+); an abutment: no line within DECK_GROUND_JOINT_M of the point
    DECK_GROUND_JOINT_M + 2 m on past the end), rising smoothly to 1 over DECK_GROUND_ABUT_M into the deck; 1 all along
    between two joints. (Another copy of the same deck, or a twin carriageway's beside it, does not go on.) Pure."""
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
        for o in others:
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
    plans): weld_continuations (WELD_ON; a failure logged, the plans left as they were), with the plans' own ranks, on
    plans (a plain [Plan], in place); returns PlanPack(plans). A side road keeps its whole plan where it joins a higher
    road: the solve put both there, within their junction's lean of each other. Trimmed to the higher road's painted
    edge, a side road lost its solved line short of the junction and was blended back across the gap (#775: m1's
    2bc2ec27 at 1.75 g; 248 to 188 summed over the drivability sites without it)."""
    import fast
    fast.require(703, "plan_merge")     # (703: no trim; the fill walls' weights in the cut rows: 582; 283: the plans' flags, _plan_flags; 305: TUNNEL; 560: surface widths)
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
        *_per_plan([_cut8(getattr(p, "cut", None)) for p in plans], CUT_COLS),
        np.array([float(np.max(w)) if w is not None and len(w) else 0.0 for w in wds], f64), False,
        float(CHAIN_JOIN_M), float(WELD_MAX_STEP_M), float(WELD_TAPER_M),
        float(DUPE_XY_M), -dmath.cos(math.radians(CONT_TURN_DEG)),
        float(CONT_JOIN_M), -dmath.cos(math.radians(LINK_TURN_DEG)), float(ABUT_NEAR_M), float(T_MAX),
        int(LEG_RID_SHIFT), float(roadsmod.MOUNTAIN_SPAN_M), float(roadsmod.MOUNTAIN_TURN_DEG))
    if got["weld_err"] is not None:
        log.debug("grading: welded plan set: %s", got["weld_err"])
    wz = got["wz"]
    for i in np.flatnonzero(got["welded"]).tolist():
        plans[i] = _replan(plans[i], plans[i].xy, wz[off[i]:off[i + 1]].copy(), cut=True)
    pack = PlanPack.__new__(PlanPack)
    pack.__dict__.update(got["pack"])
    return pack


PLAN_STEEP, PLAN_OPEN_TUNNEL, PLAN_TUNNEL, PLAN_SURFACE_WIDTH = 1, 2, 4, 8     # (earthfast gradebins STEEP / OPEN_TUNNEL / TUNNEL; planset SURFACE_WIDTH)


def _plan_flags(plans):
    """(plans,) uint8: each plan's flags as grade_points reads them (PlanPack's st): PLAN_STEEP a pass road's
    (Plan.steep), PLAN_OPEN_TUNNEL a tunnel's open section (Plan.open_tunnel: a lower-ranked road crossing it takes the
    side ease onto it, whatever the class gap), PLAN_TUNNEL a covered tunnel's section in the open (Plan.tunnel_section:
    a road running beside it keeps its ground past its painted edge)."""
    return np.array([(PLAN_STEEP if getattr(p, "steep", False) else 0)
                     | (PLAN_OPEN_TUNNEL if getattr(p, "open_tunnel", False) else 0)
                     | (PLAN_TUNNEL if getattr(p, "tunnel_section", False) else 0)
                     | (PLAN_SURFACE_WIDTH if getattr(p, "surface_width", False) else 0) for p in plans], np.uint8)


CUT_COLS = 8    # the pack's cut columns: a cutting's wall, top and top offset on the left, then the right (Plan.cut), then
                # the fill walls' weights left and right (fill_walls)


def _cut8(cut):
    """Plan.cut (n - 1, 6 or 8) as the pack takes it, CUT_COLS wide (NaN where a plan has no fill walls); None as None."""
    if cut is None:
        return None
    c = np.asarray(cut, np.float64).reshape(len(cut), -1)
    if c.shape[1] >= CUT_COLS:
        return c
    return np.concatenate([c, np.full((len(c), CUT_COLS - c.shape[1]), np.nan)], axis=1)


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
        fast.require(583, "plan_pack")     # (the fill walls' weights in the cut rows: 582; 283: the plans' flags, _plan_flags; 305: the TUNNEL flag; 560: surface widths)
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
            *_per_plan([_cut8(getattr(p, "cut", None)) for p in plans], CUT_COLS), float(DUPE_XY_M),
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


LANE_CELL_M = 16.0      # m: the grid lane_surface pairs points and segments on
LANE_CHUNK = 1 << 18    # points lane_surface takes at a time (its point-segment pairs: ~200 MB at Porte Maillot's density)
LANE_UNDER_M = 2.45     # m: surfaces further apart than this where carriageways overlap are two levels (the least headroom
                        # a road under another has: a car park aisle's 2.3 m and its margin, docs/solver_design_constraints.md)
LANE_HELD = 1.0e6       # m added to a road's depth where its line holds the point (_lane_pick: before any core's depth)
LANE_LINE_M = 0.01      # m: a point this near a road's line is on it (_lane_pick's weights)


def tunnel_entrances(lines):
    """(points (k, 2), inward (k, 2)) of the tunnels' entrances among the ends of their pieces' lines [(m, 2)] (the
    cells' covers): where a tunnel meets the ground (AGENTS.md invariant 1), each end with the unit direction into its
    tube. An end where another piece's tube goes on is a joint inside the tunnel, not an entrance: that piece's line
    passes within roads.PORTAL_JOIN_M of it along its length (a branch joining it), or ends there going on the other
    way (the tunnel going on as that piece). Another piece ending there going the same way is a copy of this one (each
    cell keeps its own copy of a tunnel crossing it), and its end the same entrance. A piece of one point has none.
    Pure."""
    lines = [np.asarray(ln, np.float64).reshape(-1, 2) for ln in lines]
    lines = [ln for ln in lines if len(ln) >= 2]
    tol = roadsmod.PORTAL_JOIN_M
    pts, dirs = [], []
    for k, ln in enumerate(lines):
        for end, nxt in ((ln[0], ln[1]), (ln[-1], ln[-2])):
            d = nxt - end
            n = float(dnp.hypot(d[0], d[1]))
            if n <= 0.0:
                continue
            d = d / n
            joined = False
            for j, other in enumerate(lines):
                if j == k:
                    continue
                a, ab = other[:-1], np.diff(other, axis=0)
                t = np.clip(((end - a) * ab).sum(axis=1) / np.maximum((ab * ab).sum(axis=1), 1e-12), 0.0, 1.0)
                q = a + t[:, None] * ab
                dist = dnp.hypot(end[0] - q[:, 0], end[1] - q[:, 1])
                i = int(np.argmin(dist))
                if float(dist[i]) > tol:
                    continue
                to_a = float(dnp.hypot(*(q[i] - other[0])))
                to_b = float(dnp.hypot(*(q[i] - other[-1])))
                if min(to_a, to_b) > tol:
                    joined = True           # (along its length: a branch)
                    break
                # (at its end: into its tube from there, against this one's way in)
                o = (other[1] - other[0]) if to_a <= to_b else (other[-2] - other[-1])
                if float(o[0] * d[0] + o[1] * d[1]) < 0.0:
                    joined = True
                    break
            if joined:
                continue
            pts.append(end)
            dirs.append(d)
    if not pts:
        return np.zeros((0, 2)), np.zeros((0, 2))
    return np.asarray(pts, np.float64), np.asarray(dirs, np.float64)


def lane_surface(px, py, pack, lift=0.0, decks=None, portals=None):
    """(surface (n,), share (n,)) of the roads at the points, or None (#154: the solve is the decision, the build only
    realises it). Under a road plan's carriageway (road_half each side) the ground is its solved line, tilted by its
    bank, plus lift: share 1. Over its shoulder (to its core's half width, round past its ends as the grading's core)
    the share falls to 0, the grading round it taking over. Round past its end a road has no solved line: its last
    height goes on there, and under the deck it goes on into (decks: a DeckPack; joined_tops) no higher than that
    deck's own top, the road its ground goes on under. The road a deck comes off ended round under the deck's first
    5 m at its own last height, and where the deck falls away from it that ground stood over the deck's asphalt: a
    half circle of earth 0.42 m high on a bridge of Mount Fuji's Subaru Line, which falls at 10 % there (#235). At the
    deck's top and not under it as the ground further in (DECK_UNDER_M): the road drives on the terrain up to the
    joint, and a square of the lattice across it going down 0.14 m is a dip before the deck (measured: a 0.14 m step
    on the road's wheel tracks at the joints of 15 sites). The deck it goes on into, not any deck over the point: by
    the lowest, a road's end at Boston's Bowker Overpass went 0.14 m down to a wide deck beside its own, and one at
    Prague 0.6 m to the deck forking from its own. Beside the deck the road's end stays (the abutment's ground).
    What is no road (a railway's bed) holds nothing. A tunnel's
    section in the open (PLAN_TUNNEL, PLAN_OPEN_TUNNEL: a trench, drawn on the ground as any road, roads._tunnel_chunks)
    is a carriageway on the ground and holds its floor: left out, the floor of Paris's Voie AX at its trench's mouth
    under the Porte Maillot was the ground of the ramp forking from it, 10 cm under the floor at the portal (#229). A
    trench's floor gives way to any other road there at another level, however deep in its core the point lies: the
    streets on its cover keep their ground (held as any road, it was their ground metres down, a 7 to 14 m step on the
    Porte Maillot's primaries, DC's Capitol Crossing and Vienna's Mooslacken). It holds beside its line only, not round
    past its ends, where the portal, the deck or the road it goes on into hold the ground. So does a road ending at a
    tunnel's entrance it goes on into (portals: (points (k, 2), inward (k, 2)), tunnel_entrances in the frame; a plan's
    end within roads.PORTAL_JOIN_M of one, the tube going on ahead of it): past the joint (PORTAL_JOIN_M on from the
    entrance) lies the tube's cover, and the
    portal's mouth plan holds the ground there. Its last height laid round past its end cut the cover 1.33 m, 4 m in
    from the portal (#368).
    Where the cores of several roads overlap, the point is the road's whose carriageway it is on, else the road's whose
    core it lies deepest in, with the roads at its level (within LANE_UNDER_M): those the solve has not made one surface
    yet (#155), the surface going from one to the other across the overlap (each weighted by how deep in its core the
    point lies, so it is continuous at every core's edge). On a carriageway only the roads whose carriageway it is on
    weigh: each road keeps its own solved line across its own carriageway, and the difference from a neighbour's is
    taken between the carriageways (#317). A road at another level gives way there: one terrain cannot hold two levels,
    and the solve has not held them apart across the overlap yet (#155). Pure."""
    px = np.asarray(px, np.float64).ravel()
    py = np.asarray(py, np.float64).ravel()
    segs = _lane_segments(pack, px, py)
    if segs is None:
        return None
    surf, share = np.full(len(px), np.nan), np.zeros(len(px))
    for k in range(0, len(px), LANE_CHUNK):
        got = _lane_pick(px[k:k + LANE_CHUNK], py[k:k + LANE_CHUNK], segs, lift, decks, portals)
        if got is not None:
            surf[k:k + LANE_CHUNK], share[k:k + LANE_CHUNK] = got
    return surf, share


def _lane_segments(pack, px, py):
    """The road segments of the pack near the points, as lane_surface reads them: (a, b, za, zb, h, rh, rid, ba, bb,
    ends (k, 2): where the grading ends the road's own ground on its left, then its right (Plan.cut's line; NaN: none),
    links (k,): bit 1 a segment of the plan before it, bit 2 one after it (the pack's lk), trench (k,): a tunnel's
    section in the open, covered or not (PLAN_TUNNEL, PLAN_OPEN_TUNNEL), mitre, goes_on: _mitres), or None."""
    px = np.asarray(px, np.float64)
    py = np.asarray(py, np.float64)
    if not len(px) or not pack.n or not (np.isfinite(px) & np.isfinite(py)).any():
        return None
    got = pack.near(float(np.nanmin(px)), float(np.nanmin(py)), float(np.nanmax(px)), float(np.nanmax(py)))
    if got is None:
        return None
    a, b, za, zb, h, rh, rid, rk, _ab, cut, ba, bb, st, lk, _abd = got
    rk, st, rh, h = np.asarray(rk), np.asarray(st).astype(np.int64), np.asarray(rh, np.float64), np.asarray(h, np.float64)
    use = (rk >= 0) & np.isfinite(za) & np.isfinite(zb) & (rh > 0)
    if not use.any():
        return None
    pa, pb, trench = np.asarray(a, np.float64)[use], np.asarray(b, np.float64)[use], (st[use] & (PLAN_TUNNEL | PLAN_OPEN_TUNNEL)) != 0
    links, mitre, goes_on = _mitres(pa, pb, np.asarray(za, np.float64)[use], np.asarray(zb, np.float64)[use],
                                    np.asarray(rid)[use], np.asarray(lk).astype(np.int64)[use], trench)
    return (pa, pb, np.asarray(za, np.float64)[use],
            np.asarray(zb, np.float64)[use], np.maximum(h[use], rh[use]), rh[use], np.asarray(rid)[use],
            np.nan_to_num(np.asarray(ba, np.float64)[use]), np.nan_to_num(np.asarray(bb, np.float64)[use]),
            np.asarray(cut, np.float64)[use][:, [0, 3]], links, trench, mitre, goes_on)


def _mitres(a, b, za, zb, rid, links, trench):
    """(links, mitre (k, 4), goes_on (k, 2)) of the segments. mitre: the unit direction the road runs at each one's start,
    then at its end: across it, where the road bends into the next segment, lies the line that parts the two (half way
    between their directions); at a road's end the segment's own. A plan whose end one other plan's end meets, no third
    road's line there, goes on as that one where it leads on from it, turning less than a right angle (two that leave a deck's end side by
    side fork there): goes_on is that plan's segment at the start and at the end (-1: none), and
    links counts it as a segment before or after."""
    d = b - a
    d = d / np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
    mitre, links, goes_on = np.hstack([d, d]), links.copy(), np.full((len(a), 2), -1, np.int64)
    on = np.flatnonzero((rid[1:] == rid[:-1]) & ((links[1:] & 1) > 0) & (a[1:] == b[:-1]).all(1))    # (segment i and i + 1)
    # (i, its end: 0 its start, 1 its end; j, its end)
    pairs = [np.c_[on, np.ones_like(on), on + 1, np.zeros_like(on)]]
    seg = np.r_[np.flatnonzero(((links & 1) == 0) & ~trench), np.flatnonzero(((links & 2) == 0) & ~trench)]
    end = np.r_[np.zeros(int((((links & 1) == 0) & ~trench).sum()), np.int64), np.ones(int((((links & 2) == 0) & ~trench).sum()), np.int64)]
    if len(seg):
        xy, z = np.where(end[:, None] > 0, b[seg], a[seg]), np.where(end > 0, zb[seg], za[seg])
        _u, at, n = np.unique(np.round(xy / LANE_LINE_M).astype(np.int64), axis=0, return_inverse=True, return_counts=True)
        order = np.argsort(np.ravel(at), kind="stable")
        k = np.flatnonzero(n == 2)
        first = (np.cumsum(n) - n)[k]
        p, q = order[first], order[first + 1]
        way = np.where(end[p] == end[q], -1.0, 1.0) * (d[seg[p]] * d[seg[q]]).sum(1)
        meet = (np.abs(z[p] - z[q]) <= CONT_JOIN_M) & (seg[p] != seg[q]) & (way > 0.0)
        p, q = p[meet], q[meet]
        if len(p):                          # (a road running through the point: a crossroads, not one road)
            at, g = _lane_pairs(xy[p, 0], xy[p, 1], a, b, np.full(len(a), LANE_LINE_M))
            u, w = b[g] - a[g], xy[p[at]] - a[g]
            f = np.clip((w * u).sum(1) / np.maximum((u * u).sum(1), 1e-12), 0.0, 1.0)
            on_it = (dnp.hypot(*(w - f[:, None] * u).T) <= LANE_LINE_M) & (g != seg[p[at]]) & (g != seg[q[at]])
            alone = np.bincount(at[on_it], minlength=len(p)) == 0
            p, q = p[alone], q[alone]
        goes_on[seg[p], end[p]], goes_on[seg[q], end[q]] = seg[q], seg[p]
        np.bitwise_or.at(links, seg[p], 1 << end[p])
        np.bitwise_or.at(links, seg[q], 1 << end[q])
        pairs.append(np.c_[seg[p], end[p], seg[q], end[q]])
    i, ie, j, je = np.vstack(pairs).T
    # (each one's direction through the joint, from i to j)
    m = d[i] * np.where(ie > 0, 1.0, -1.0)[:, None] + d[j] * np.where(je > 0, -1.0, 1.0)[:, None]
    n = dnp.hypot(m[:, 0], m[:, 1])
    ok = n > 1e-6                           # (a line that turns back on itself has no such line)
    i, ie, j, je, m = i[ok], ie[ok], j[ok], je[ok], m[ok] / n[ok, None]
    for s, e, way in ((i, ie, np.where(ie > 0, 1.0, -1.0)), (j, je, np.where(je > 0, -1.0, 1.0))):
        mitre[s, 2 * e], mitre[s, 2 * e + 1] = m[:, 0] * way, m[:, 1] * way
    return links, mitre, goes_on


def _lane_index(a, b, reach):
    """(key, seg) of the segments' LANE_CELL_M cells (each segment's box grown by reach), sorted by cell key: the
    segments' side of _lane_pairs, which depends on no point. Pure."""
    lo = np.floor((np.minimum(a, b) - reach[:, None]) / LANE_CELL_M).astype(np.int64)
    hi = np.floor((np.maximum(a, b) + reach[:, None]) / LANE_CELL_M).astype(np.int64)
    nx, ny = hi[:, 0] - lo[:, 0] + 1, hi[:, 1] - lo[:, 1] + 1
    per = nx * ny
    seg = np.repeat(np.arange(len(a)), per)
    k = np.arange(len(seg)) - np.repeat(np.cumsum(per) - per, per)
    key = (lo[seg, 0] + k % nx[seg]) * 1000003 + (lo[seg, 1] + k // nx[seg])
    order = np.argsort(key, kind="stable")
    return key[order], seg[order]


def _lane_pairs(px, py, a, b, reach, index=None):
    """(point, segment) index pairs of the points and the segments whose box (grown by reach) shares a LANE_CELL_M cell.
    index: _lane_index(a, b, reach) where the caller holds it (a pack's segments are the same on every call)."""
    key, seg = _lane_index(a, b, reach) if index is None else index
    pi = np.flatnonzero(np.isfinite(px) & np.isfinite(py))
    kp = np.floor(px[pi] / LANE_CELL_M).astype(np.int64) * 1000003 + np.floor(py[pi] / LANE_CELL_M).astype(np.int64)
    first, m = np.searchsorted(key, kp, "left"), np.searchsorted(key, kp, "right")
    m = m - first
    tot = int(m.sum())
    starts = np.repeat(first, m) + np.arange(tot) - np.repeat(np.cumsum(m) - m, m)
    return np.repeat(pi, m), seg[starts]


def _lane_pick(px, py, segs, lift, decks=None, portals=None):
    """lane_surface's (surface, share) at the points from _lane_segments' segs, under the decks (a DeckPack or None),
    with the tunnels' entrances (points (k, 2), inward (k, 2): tunnel_entrances) or None."""
    px = np.asarray(px, np.float64)
    py = np.asarray(py, np.float64)
    a, b, za, zb, h, rh, rid, ba, bb, ends, links, trench, mitre, goes_on = segs
    P, S = _lane_pairs(px, py, a, b, h)
    if not len(P):
        return None
    abx, aby = b[S, 0] - a[S, 0], b[S, 1] - a[S, 1]
    ln = np.sqrt(np.maximum(abx * abx + aby * aby, 1e-12))
    qx, qy = px[P] - a[S, 0], py[P] - a[S, 1]
    t = (qx * abx + qy * aby) / (ln * ln)
    tc = np.clip(t, 0.0, 1.0)
    d = dnp.hypot(qx - tc * abx, qy - tc * aby)
    # (the core and carriageway on the point's side end at the road's line, as gradebins' hs = min(h, cwall) on the
    # same side of the segment; beside the segment, inside its line, the point is the road's own, #173: not round past
    # its ends, where a road's plan stops at a bridge's abutment and its round end reached over the road under the
    # deck, 5 to 7 m lower: Prague 924, the A61, Porte Maillot). Round past the plan's ends, not its inner vertices: on
    # the outside of a bend a point lies past one segment's end and before the next one's start, and there the road
    # lost its own lanes to a road 2.45 m higher whose core reached over them (#174: Kennedy's secondary, its line
    # 2.05 m then 3.10 m round its bend at (-18.3, 63.3))
    line = np.where((qy * abx - qx * aby) > 0.0, ends[S, 0], ends[S, 1])
    hs = np.where(np.isfinite(line), np.minimum(h[S], line), h[S])
    rs = np.minimum(rh[S], hs)
    on = d <= hs
    if not on.any():
        return None
    beside = ((t >= 0.0) | ((links[S] & 1) > 0)) & ((t <= 1.0) | ((links[S] & 2) > 0))
    held = np.isfinite(line) & beside
    # (past its end by more than LANE_LINE_M: the end's own line is the road's, whichever side of it the round-off of
    # a point on it falls)
    ended = ~beside & (np.maximum(-t, t - 1.0) * ln > LANE_LINE_M)
    P, S, tc, d, qx, qy, abx, aby, ln, hs, rs, held, beside, ended = (
        P[on], S[on], tc[on], d[on], qx[on], qy[on], abx[on], aby[on], ln[on], hs[on], rs[on], held[on], beside[on],
        ended[on])
    # (past a segment's end at a tunnel's entrance it goes on into: the end within PORTAL_JOIN_M of the entrance, the
    # tube going on ahead of the road (its inward direction and the road's past its end less than a right angle apart)
    # and the point past the entrance by more than PORTAL_JOIN_M, over the tube: the road's end and the entrance are
    # one place within it, the joint, and the road holds the joint (the last sample of a dual carriageway's wheel track
    # at the twin tubes of Porte Maillot lay 1 cm past its end, and took the ground beside the tubes 0.85 m under the
    # road: a step on its track at the joint, test_drivability). The road's plan may stop at the portal or go on as the
    # tube's section (a segment after it, so "beside"), #368. Only where none of the road's segments has the point
    # beside it: a road going on on the ground past a vertex by a portal keeps its lanes there. Any tunnel's end near
    # the road's end, not the one it goes into, also took the lanes of a bridge's abutment by the Voie AX's trench at
    # Porte Maillot, and the ground fell 7.37 m into the trench there)
    portal = np.zeros(len(P), bool)
    tt = (qx * abx + qy * aby) / (ln * ln)
    inside = (tt >= 0.0) & (tt <= 1.0)
    if portals is not None and len(portals[0]):
        away = np.flatnonzero(~inside)
        if len(away):
            at_a = tt[away] < 0.0
            sa = S[away]
            pe = np.where(at_a[:, None], a[sa], b[sa])
            sgn = np.where(at_a, -1.0, 1.0) / ln[away]
            ux, uy = abx[away] * sgn, aby[away] * sgn           # (the road's direction past its end)
            ex, ey = portals[0][None, :, 0], portals[0][None, :, 1]
            ix, iy = portals[1][None, :, 0], portals[1][None, :, 1]
            wx, wy = qx[away] + a[sa, 0], qy[away] + a[sa, 1]   # (the point)
            near = dnp.hypot(pe[:, None, 0] - ex, pe[:, None, 1] - ey) <= roadsmod.PORTAL_JOIN_M
            ahead = ux[:, None] * ix + uy[:, None] * iy > 0.0
            over = (wx[:, None] - ex) * ix + (wy[:, None] - ey) * iy > roadsmod.PORTAL_JOIN_M
            portal[away] = (near & ahead & over).any(axis=1)
    off = np.clip((qy * abx - qx * aby) / ln, -rs, rs)      # (m to the segment's left, as gradebins' bank)
    # (how far along its segment the point's height is read: from the line that parts it from the segment before to the one
    # that parts it from the next. By its nearest place on the line, the inside edge of a bend jumped along the road at
    # every vertex: a 0.13 m drop each 4 m round a hairpin at Popoli climbing 10.7 %, #945)
    da = qx * mitre[S, 0] + qy * mitre[S, 1]
    db = (abx - qx) * mitre[S, 2] + (aby - qy) * mitre[S, 3]
    along = np.where((da + db > 1e-9) & beside, np.clip(da / np.maximum(da + db, 1e-9), 0.0, 1.0), tc)
    z = za[S] + along * (zb[S] - za[S])
    past = np.flatnonzero(ended) if decks is not None else ()
    decked = np.zeros(len(P), bool)
    if len(past):               # (round past its end: its line's last height, no higher than the top of the deck it
        k = S[past]             # goes on into, #235; tilted and lifted as the road. The deck's top is a surface, as
        end = np.where((tc[past] <= 0.0)[:, None], a[k], b[k])     # the lifted road is: the plans' datum is it
        tops = joined_tops(px[P[past]], py[P[past]], end, decks)   # less the lift, #778)
        z[past] = np.minimum(z[past], tops - lift)
        decked[past] = np.isfinite(tops)
    z = z + (ba[S] + along * (bb[S] - ba[S])) * off + lift
    # (each road once per point: its nearest segment; a road's pieces share its rid)
    # (outside a bend the vertex is nearest to both its segments: the one on whose side of their parting line it lies)
    r = rid[S]
    order = np.lexsort((np.maximum(-da, -db), np.round(d, 6), r, P))
    P, z, d, S, r, hs, rs, held, beside, decked, portal, inside = (
        P[order], z[order], d[order], S[order], r[order], hs[order], rs[order], held[order], beside[order],
        decked[order], portal[order], inside[order])
    first = np.r_[True, (P[1:] != P[:-1]) | (r[1:] != r[:-1])]
    if portal.any():
        grp = np.cumsum(first) - 1
        beside_any = np.zeros(int(grp[-1]) + 1, bool)
        np.logical_or.at(beside_any, grp, inside)
        portal &= ~beside_any[grp]
    # (a trench's floor beside its line only, by its segment nearest the point, never round past its ends: it ends at
    # a portal, at the deck its road comes off or at its road on the ground, each holding the ground past it. Past its
    # end, its segment before the last (a segment after it, so "beside" on a bend's outside) held the points 6 m on:
    # the floor's height there stood the ground 0.6 m over Casagranda's deck, #229)
    first &= beside | ~trench[S]
    # (over the line that parts its plan from the one it goes on as, on that one's carriageway, the point is that one's)
    for e, over in ((0, da[order] < 0.0), (1, db[order] < 0.0)):
        k = np.flatnonzero(first & over & (goes_on[S, e] >= 0))
        if len(k):
            g = goes_on[S[k], e]
            u = b[g] - a[g]
            at = np.array([px[P[k]], py[P[k]]]).T - a[g]
            f = np.clip((at * u).sum(1) / np.maximum((u * u).sum(1), 1e-12), 0.0, 1.0)
            first[k] = dnp.hypot(*(at - f[:, None] * u).T) > rh[g]
    first &= ~portal                # (past a road's end at a portal: the mouth plan holds the ground there, #368)
    P, z, S, deep, hs, rs, held, decked = (P[first], z[first], S[first], hs[first] - d[first], hs[first], rs[first],
                                           held[first], decked[first])
    # (on a road's carriageway: its own, whatever another core's depth there, #317. Not round past its plan's end under
    # the deck it goes on into: the deck carries the road there, and the ground under it is the road's below. The A61's
    # motorway, its plan stopped at its deck's abutment over a road 6 m lower: its round end held the ground at its
    # level 2 m further under the deck, 4 cm over it, the measure 0.53 g over the deck's chord, #321. Round past an end
    # where the ways split at a junction its carriageway goes on: beside its line only, two cores' depths stepped there)
    carr = (hs - deep <= rs) & ~decked
    # (the level the point keeps: a road's whose carriageway it is on, then a road's whose line holds it, before the
    # deepest core's: a road at another level whose own line is missing there reached into the lanes of the road the
    # line holds them for, #173. The carriageway before the line: a tertiary 6.7 m over a motorway beside it, its
    # cutting's line 14 m off on the motorway's side, held 4.5 m of the motorway's lanes at its own level and the
    # motorway gave way there as a road at another level, a 6.7 m ramp across its lanes at DC's Capitol Crossing, #775)
    rank = deep + LANE_HELD * (held + 2.0 * carr)
    # (a trench's floor gives way to the other roads there at another level, whatever its depth: its floor is metres
    # under the streets on its cover beside and over it, which keep their ground (one terrain holds one level; the tube
    # and its walls are built round the floor). At its own level it is one of them, as any road: where a ramp forks
    # from it the ground goes from one to the other, #229)
    tr = trench[S]
    if tr.any() and not tr.all():
        other = np.full(len(px), -np.inf)
        np.maximum.at(other, P[~tr], rank[~tr])
        olevel = np.full(len(px), np.nan)
        ow = ~tr & (rank >= other[P])
        olevel[P[ow]] = z[ow]
        stay = ~tr | ~np.isfinite(olevel[P]) | (np.abs(z - olevel[P]) <= LANE_UNDER_M)
        P, z, S, deep, hs, rs, rank, carr = (P[stay], z[stay], S[stay], deep[stay], hs[stay], rs[stay], rank[stay],
                                             carr[stay])
    best = np.full(len(px), -np.inf)
    np.maximum.at(best, P, rank)
    win = rank >= best[P]
    level = np.full(len(px), np.nan)
    level[P[win]] = z[win]
    keep = np.abs(z - level[P]) <= LANE_UNDER_M          # (the winner's level; a road at another gives way)
    P, z, S, deep, hs, rs, carr = P[keep], z[keep], S[keep], deep[keep], hs[keep], rs[keep], carr[keep]
    # (a point on a carriageway is the roads' whose carriageway it is on, at its level, alone: a neighbour's core
    # reaching over it weighs nothing there, the difference taken between the carriageways (the grading round them: a
    # slope, or a wall). By depth, the Peripherique's ground carriageway at Porte Maillot took a trunk's 1.66 m higher
    # beside it, the point 4.3 m deep in that one's 11.6 m core and 1.7 m in its own: its right wheel track 1.1 m over
    # its centre line for 13 m, #317)
    held_c = np.zeros(len(px), bool)
    held_c[P[carr]] = True
    keep = carr | ~held_c[P]
    P, z, deep, hs, rs, carr = P[keep], z[keep], deep[keep], hs[keep], rs[keep], carr[keep]
    # (each road's own line keeps its solved height: a road's weight is its depth over its distance from its line, so
    # on a road's line the others weigh nothing; between two lines the ground leans straight from the one to the other
    # (by the square of the distance it was level across each line and 2.6 times as steep half way). By depth alone a
    # road's line lay between its height and its neighbour's: a slip road forking 4.8 m from a trench at Bologna had
    # its centre line 0.23 m under its solved height, back on it where the trench's core ended, #230. On carriageways
    # its depth in its carriageway, so a road weighs nothing at its carriageway's edge, where the carriageway beside it
    # is the other's alone; off them its depth in its core over its distance from its carriageway's edge (more than 0
    # there), so the ground goes on from each carriageway's own surface at its edge with no step, and leans from one
    # edge to the other, #317)
    dd = hs - deep
    w = np.where(carr, np.maximum(rs - dd, 1e-6) / (dd + LANE_LINE_M),
                 np.maximum(deep, 1e-6) / np.maximum(dd - rs, 1e-12))
    num = np.bincount(P, weights=w * z, minlength=len(px))
    den = np.bincount(P, weights=w, minlength=len(px))
    share = np.zeros(len(px))
    np.maximum.at(share, P, np.clip(deep / np.maximum(hs - rs, 1e-6), 0.0, 1.0))
    surf = np.full(len(px), np.nan)
    ok = den > 0
    surf[ok] = num[ok] / den[ok]
    return surf, share


# The ground under the decks (#195: "sometime the road graded solution cut below ground level, ground need to be lowered
# when that happens"). A deck costs the 3D solve no earthwork, so it lays one wherever its laws and its ends put it,
# through a rise of the ground too, and no plan grades under a deck: Popoli's A25 viaduct ran its last 80 m 0.2 to 1.4 m
# under the ground, which stood over its asphalt on 808 m2. Under each deck the solve laid the ground is at most
# DECK_UNDER_M under its top (as under a road on the ground it is that road's surface, lane_surface: the deck's own
# structure may lie in it, as at every abutment, never the ground over its road), across its slab and DECK_UNDER_PAST_M
# past it (a square and a half of the terrain's lattice: every square its slab touches), rising again beside it at
# DECK_UNDER_RAMP (1 in 2, a cutting's side) for DECK_UNDER_REACH_M. Not past its ends: the road it goes on into is
# graded by its own plan, and drives on the terrain (lowered 1.5 m before two decks at Prague, the shoulders there
# stepped 0.17 and 0.27 m; two decks forking from one point, each read as going on from the other, lowered the ground
# behind it 0.9 m off the shoulder of the road beside them). Only the gap to a deck it goes on into, where that one
# starts a little ahead or beside it, is under it too: no row of the lattice left standing between two decks.
# DECK_UNDER_M is small for the same reason: a square of the lattice dug deeper where the deck leaves its road is a
# pothole before the deck.
DECK_UNDER_M = 0.1
DECK_UNDER_RAMP = 0.5
DECK_UNDER_PAST_M = 1.5
DECK_UNDER_REACH_M = 30.0


class DeckPack:
    """The decks the solve laid, [(line (k, 3): x, y and its top's height, half width of its slab)], as under_decks
    reads them: every segment's a, b (m, 2), za, zb, flat (the half width the ground is held under its top over), of
    (its deck), seg_first / seg_last (the deck starts / ends with it; not "last": genground writes a .last, and the
    planning reads no attribute of that name, test_plan_neutral), before / after (m its band goes on before its start
    / past its end: to the deck it goes on into); box (x0, y0, x1, y1): the points it can lower."""

    def __init__(self, decks):
        f64 = np.float64
        lines = [np.asarray(ln, f64) for ln, _h in decks]
        if not lines:
            raise ValueError("DeckPack: no decks")
        halves = np.array([float(h) for _l, h in decks], f64) + DECK_UNDER_PAST_M
        # each deck's two ends, the way its line runs on past each (out), and how far past it the deck it goes on
        # into starts: a deck whose end lies ahead within DECK_UNDER_PAST_M, beside this one's line within its band,
        # and which runs on from there the same way (not back along it: two decks forking from one point)
        ends = np.array([ln[k, :2] for ln in lines for k in (0, -1)], f64)
        out = np.array([ln[k, :2] - ln[j, :2] for ln in lines for k, j in ((0, 1), (-1, -2))], f64)
        out /= np.maximum(dnp.hypot(out[:, 0], out[:, 1]), 1e-12)[:, None]
        own = np.repeat(np.arange(len(lines)), 2)
        gap = np.zeros(len(ends))
        for c0 in range(0, len(ends), 1024):
            r = slice(c0, c0 + 1024)
            wx, wy = ends[None, :, 0] - ends[r, None, 0], ends[None, :, 1] - ends[r, None, 1]
            along = wx * out[r, None, 0] + wy * out[r, None, 1]
            beside = np.abs(wx * out[r, None, 1] - wy * out[r, None, 0])
            onward = -(out[None, :, 0] * out[r, None, 0] + out[None, :, 1] * out[r, None, 1]) > 0.0
            ok = (onward & (along > 0.0) & (along <= DECK_UNDER_PAST_M) & (beside <= halves[own[r], None])
                  & (own[None, :] != own[r, None]))
            gap[r] = np.where(ok, along, 0.0).max(1)
        flat, of, first, last, before, after = [], [], [], [], [], []
        for i, ln in enumerate(lines):
            m = len(ln) - 1
            flat.append(np.full(m, halves[i]))
            of.append(np.full(m, i, np.int64))
            f0, f1 = np.zeros(m, bool), np.zeros(m, bool)
            f0[0], f1[-1] = True, True
            first.append(f0)
            last.append(f1)
            before.append(np.where(f0, gap[2 * i], 0.0))
            after.append(np.where(f1, gap[2 * i + 1], 0.0))
        self.before, self.after = np.concatenate(before), np.concatenate(after)
        self.n = len(lines)
        self.ends = ends                # (2 n, 2): deck i's start, then its end (joined_tops)
        self.a = np.ascontiguousarray(np.concatenate([ln[:-1, :2] for ln in lines]), f64)
        self.b = np.ascontiguousarray(np.concatenate([ln[1:, :2] for ln in lines]), f64)
        self.za = np.concatenate([ln[:-1, 2] for ln in lines])
        self.zb = np.concatenate([ln[1:, 2] for ln in lines])
        self.flat = np.concatenate(flat)
        self.of, self.seg_first, self.seg_last = np.concatenate(of), np.concatenate(first), np.concatenate(last)
        r = float(self.flat.max()) + DECK_UNDER_REACH_M
        lo, hi = np.minimum(self.a, self.b).min(0), np.maximum(self.a, self.b).max(0)
        self.box = (float(lo[0]) - r, float(lo[1]) - r, float(hi[0]) + r, float(hi[1]) + r)


def under_decks(px, py, z, decks):
    """The ground z (n,) at the points (px, py) lowered under the decks (a DeckPack, or None: none; the rule above).
    Never raised; a point's height is its own whatever other points are asked with it. Pure."""
    px = np.asarray(px, np.float64).ravel()
    py = np.asarray(py, np.float64).ravel()
    out = np.array(z, np.float64, copy=True).ravel()
    if decks is None or not len(px):
        return out
    x0, y0, x1, y1 = decks.box
    idx = np.flatnonzero(np.isfinite(out) & (px >= x0) & (px <= x1) & (py >= y0) & (py <= y1))
    for k in range(0, len(idx), LANE_CHUNK):
        sub = idx[k:k + LANE_CHUNK]
        got = _under_pick(px[sub], py[sub], out[sub], decks)
        if got is not None:
            out[sub] = got
    return out


def _under_pairs(px, py, decks, extra):
    """(point, segment, tc, d) of each point and each deck it lies under or beside: once per deck, by its segment
    nearest the point, tc the place along that segment, d (m) from the deck's line, at most reach (m, per segment:
    its band's half width plus extra). Past a deck's own end only as far as the deck it goes on into starts (the rule
    above). The segments' cell index is the pack's, made once per extra."""
    none = np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0), np.zeros(0)
    reach = decks.flat + extra
    held = decks.__dict__.setdefault("_cell_index", {})
    index = held.get(extra)
    if index is None:
        index = held[extra] = _lane_index(decks.a, decks.b, reach)
    P, S = _lane_pairs(px, py, decks.a, decks.b, reach, index)
    if not len(P):
        return none
    abx, aby = decks.b[S, 0] - decks.a[S, 0], decks.b[S, 1] - decks.a[S, 1]
    ln = np.sqrt(np.maximum(abx * abx + aby * aby, 1e-12))
    qx, qy = px[P] - decks.a[S, 0], py[P] - decks.a[S, 1]
    t = (qx * abx + qy * aby) / (ln * ln)
    tc = np.clip(t, 0.0, 1.0)
    near = dnp.hypot(qx - tc * abx, qy - tc * aby)
    dk = decks.of[S]
    order = np.lexsort((near, dk, P))               # (each deck once per point: its nearest segment)
    P, S, t, tc, near, dk, qx, qy, abx, aby, ln = (v[order] for v in (P, S, t, tc, near, dk, qx, qy, abx, aby, ln))
    first = np.r_[True, (P[1:] != P[:-1]) | (dk[1:] != dk[:-1])]
    P, S, t, tc, near, qx, qy, abx, aby, ln = (v[first] for v in (P, S, t, tc, near, qx, qy, abx, aby, ln))
    # (past the deck's own end: only as far as the deck it goes on into starts, its band straight on, square-ended)
    before, after = decks.seg_first[S] & (t < 0.0), decks.seg_last[S] & (t > 1.0)
    past = np.where(before, -t, np.where(after, t - 1.0, 0.0)) * ln
    d = np.where(before | after, np.abs(qy * abx - qx * aby) / ln, near)
    on = (d <= reach[S]) & (past <= np.where(before, decks.before[S], decks.after[S]))
    return P[on], S[on], tc[on], d[on]


def _under_pick(px, py, z, decks):
    """under_decks' heights at the points, or None where no deck lowers any."""
    P, S, tc, d = _under_pairs(px, py, decks, DECK_UNDER_REACH_M)
    if not len(P):
        return None
    top = decks.za[S] + tc * (decks.zb[S] - decks.za[S])
    held = top - DECK_UNDER_M + DECK_UNDER_RAMP * np.maximum(d - decks.flat[S], 0.0)
    hit = held < z[P]
    if not hit.any():
        return None
    out = np.array(z, np.float64, copy=True)
    np.minimum.at(out, P[hit], held[hit])
    return out


def joined_tops(px, py, end, decks):
    """(n,) the top, over each point (px, py), of the deck the road ending at end (n, 2) goes on into: a deck (of a
    DeckPack) one of whose ends is within APPROACH_TOUCH_M of the road's end (the lowest of them over the point),
    across its band (under_decks'); inf where none is over the point. Not any deck over it: a wider deck beside the
    one a road goes on into, or one forking from the same point, lies at another height (lane_surface, #235). Pure."""
    out = np.full(len(px), np.inf)
    ends = decks.ends
    for c0 in range(0, len(px), LANE_CHUNK):
        r = slice(c0, c0 + LANE_CHUNK)
        joined = dnp.hypot(end[r, None, 0] - ends[None, :, 0], end[r, None, 1] - ends[None, :, 1]) <= APPROACH_TOUCH_M
        joined = joined[:, 0::2] | joined[:, 1::2]             # (row, deck): by either of the deck's ends
        rows = np.flatnonzero(joined.any(axis=1))
        if not len(rows):
            continue
        P, S, tc, _d = _under_pairs(px[r][rows], py[r][rows], decks, 0.0)
        mine = joined[rows[P], decks.of[S]]
        P, S, tc = P[mine], S[mine], tc[mine]
        got = np.full(len(rows), np.inf)
        np.minimum.at(got, P, decks.za[S] + tc * (decks.zb[S] - decks.za[S]))
        out[c0 + rows] = got
    return out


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
        fast.require(583, "grade_points_binned")    # (gradebins.rs; under_deck: 306, TUNNEL: 307, surface widths: 560, fill walls: 582)
        return fast._ef.grade_points_binned(
            np.ascontiguousarray(px, f64), np.ascontiguousarray(py, f64), np.ascontiguousarray(base, f64), pack.a,
            pack.b, pack.za, pack.zb, pack.h, pack.rh, pack.rid, pack.rk, pack.ab, pack.cut, pack.ba, pack.bb, pack.st,
            pack.lk, float(EXTRAP_M), float(lift), float(SLOPE_RUN), float(T_MIN), float(T_MAX), float(STEEP_RUN),
            float(STEEP_T_MIN), float(BLEND_R), float(BUCKET), float(WALL_CUT_M), float(WALL_T_M), float(WALL_FLAT_M),
            float(WALL_AHEAD_M), float(FILL_FLAT_M), bool(SEP_ON), float(SEP_FROM_M), float(SEP_FULL_M), float(CORE_FADE_M),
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
    fast.require(583, "grade_points")        # (the Rust loop: native/earthfast; its segments' links: 125, yield_ramp: 126,
                                             # legs blend over each other's bands: 133, a pass road's core
                                             # given way to whole: 134, no carriageway past an abutment end: 169,
                                             # a lower road over a higher one's core, easing onto it: 181,
                                             # the abutment's slope under a deck, a road beside a trench
                                             # keeping its ground: 306)
    return fast._ef.grade_points(np.ascontiguousarray(px, f64), np.ascontiguousarray(py, f64),
                                 np.ascontiguousarray(base, f64), A, B, ZA, ZB, H, RH, RID, RK, AB, CUT, BA, BB, ST, LK,
                                 float(EXTRAP_M), float(lift), float(SLOPE_RUN), float(T_MIN), float(T_MAX), float(STEEP_RUN),
                                 float(STEEP_T_MIN), float(BLEND_R), float(BUCKET),
                                 float(WALL_CUT_M), float(WALL_T_M), float(WALL_FLAT_M), float(WALL_AHEAD_M),
                                 float(FILL_FLAT_M), bool(SEP_ON), float(SEP_FROM_M), float(SEP_FULL_M), float(CORE_FADE_M),
                                 float(SIDE_FADE_M), float(SHARP_STEP_M), float(YIELD_RAMP_M), float(RANK_SIDE_FADE_M),
                                 float(RANK_HEIGHT_FADE_M), float(ABUT_UNDER_GRADE),
                                 np.ascontiguousarray(ABD, f64), delta)


def _line_boxes(lines):
    """(n, 4): each line's (k >= 1, 2+) [min e, min n, max e, max n]."""
    if not lines:
        return np.zeros((0, 4), np.float64)
    pts = np.concatenate([np.asarray(ln, np.float64)[:, :2] for ln in lines])
    st = np.r_[0, np.cumsum([len(ln) for ln in lines])[:-1]]
    return np.concatenate([np.minimum.reduceat(pts, st, axis=0), np.maximum.reduceat(pts, st, axis=0)], axis=1)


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


def bridge_chain_ends_free(line, all_bridges, xy):
    """Whether the end of bridge line nearest xy is an abutment: no other bridge part ends within 0.75 m. Pure."""
    import fast
    fast.require(194, "plan_bridges_joined")
    line = np.asarray(line, np.float64)
    end = line[0, :2] if dnp.hypot(*(line[0, :2] - xy[:2])) <= dnp.hypot(*(line[-1, :2] - xy[:2])) else line[-1, :2]
    return not fast._ef.plan_bridges_joined(_f64_lines(all_bridges), line, end[None], 0.75, False)[0]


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
    for i, r in enumerate(rows):
        out[i] = float(np.asarray(deck_capped(r, z[i], [(deck, half)]), np.float64)[mid])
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

    def tagged(lns, gls):
        """roads._crossings(lns, gls), each with its ground line's index after it when per (fast_crossing_ground)."""
        got = roadsmod._crossings(lns, gls)
        return [c + (g,) for c, g in zip(got, roadsmod.fast_crossing_ground(lns, gls))] if per and got else got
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

    def off_joint(cs, sp):
        if not JOINT_ROADS_ON or not len(gends):
            return cs
        return [c for c in cs if min(float(c[1]), sp - float(c[1])) > JOINT_TOL_M
                or float(dnp.hypot(*(gends - c[2]).T).min()) > JOINT_TOL_M]
    by = roadsmod._crossings_by([line], ground_lines) if half is not None and under_z is None else None
    if by is not None:
        by = [off_joint(g, s[-1]) for g in by]
    cr = [c for g in by for c in g] if by is not None else off_joint(tagged([line], ground_lines), s[-1])
    # (per: each road crossing's class, by its ground line)
    ccls = ([cls_of(g) for g, cs in enumerate(by) for _c in cs] if by is not None else [cls_of(c[3]) for c in cr]) \
        if per else []
    nr = len(cr)
    if rail_lines:
        cr = cr + roadsmod._crossings([line], list(rail_lines))
    if not cr and not chain:
        return []
    zu = zu_at(np.array([c[2] for c in cr], np.float64).reshape(-1, 2)) if cr else np.zeros(0)
    if by is not None and nr:
        zu = np.asarray(zu, np.float64).copy()
        zu[:nr] = ground_under_deck(line, half, [(c[2], ground_lines[g]) for g, cs in enumerate(by) for c in cs], z_at)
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
            got = [(c, ground_lines[g], g) for g, cs in enumerate(roadsmod._crossings_by([part], ground_lines))
                   for c in off_joint(cs, sp)]
        else:
            got = [(c, None, c[3] if per else None) for c in off_joint(tagged([part], ground_lines), sp)]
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
        rl = roadsmod._crossings([part], list(rail_lines)) if rail_lines else ()
        if rl:
            more_rail += [True] * len(rl)
            more += [np.asarray(c[2], np.float64) for c in rl]
            more_z += [float(v) for v in np.asarray(zu_at(np.array([c[2] for c in rl], np.float64)), np.float64).reshape(-1)]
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
            clear = np.where(rail_cl[far], roadsmod.deck_rail_clear(depth), roadsmod.deck_road_clear(depth))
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


def deck_capped(pts, z, decks):
    """z (n,), the ground at points pts (n, 2) along a road in order, capped where decks [(line (k, 2), half width)]
    cross over it (UNDER_DECK_*): from UNDER_DECK_SIDE_M past the deck's sides, at most the straight line between the
    ground there. A crossing within APPROACH_MIN_CROSS_M of a deck's end is a junction at grade and is left. Returns z
    itself when nothing is capped. Pure. (native underdeck.rs: every near deck's segments against the road's in one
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
                                 UNDER_DECK_SIDE_M, APPROACH_MIN_CROSS_M)
    return z if code == 0 else np.asarray(z, np.float64) if code == 1 else out


def deck_patch_parts(k, p):
    """[(key, line, half, rows)] of deck k's correction p (_Planner._deck_patches: (line, half, rows) across the deck,
    and the strips along the roads under it, (line, half, rows, strips)): its own across it (key k, where it has rows)
    and each strip (key k with ("under", j)). [] for None."""
    if p is None:
        return []
    out = [(k, p[0], p[1], p[2])] if len(p[2]) else []
    for j, (ln, h, r) in enumerate(p[3] if len(p) > 3 else ()):
        out.append(((k + ("under", j)) if isinstance(k, tuple) else (k, "under", j), ln, h, r))
    return out


def _under_footprint(pts, deck, half):
    """(n,) bool: the points pts (n, 2) within half of the deck's line (k, 2) with their foot on it between its ends
    (not past them: the deck's own approach goes on from its end)."""
    pts = np.asarray(pts, np.float64)[:, :2]
    deck = np.asarray(deck, np.float64)[:, :2]
    out = np.zeros(len(pts), bool)
    if len(deck) < 2 or not len(pts):
        return out
    a, ab = deck[:-1], np.diff(deck, axis=0)
    l2 = np.maximum((ab * ab).sum(1), 1e-12)
    t = ((pts[:, None, :] - a[None]) * ab[None]).sum(2) / l2[None]
    dv = pts[:, None, :] - (a[None] + np.clip(t, 0.0, 1.0)[..., None] * ab[None])
    d = dnp.hypot(dv[..., 0], dv[..., 1])
    k = d.argmin(1)
    r = np.arange(len(pts))
    past = ((k == 0) & (t[r, k] <= 0.0)) | ((k == len(ab) - 1) & (t[r, k] >= 1.0))
    return (d[r, k] <= half) & ~past


def deck_under_roads(deck, half, roads):
    """[(points (n, 2), half width)] of the roads and tracks on the ground [(line (k, 2), half width)] that pass under
    the deck (line (k, 2), half width half: _under_footprint): each one's part within DECK_GROUND_REACH_M of it, read
    every PROFILE_STEP along its line (as its plan reads it). Pure."""
    deck = np.asarray(deck, np.float64)[:, :2]
    lo, hi = deck.min(0) - half, deck.max(0) + half
    out = []
    for line, gh in roads:
        line = np.asarray(line, np.float64)[:, :2]
        if (line.max(0) < lo).any() or (line.min(0) > hi).any():
            continue
        rlo, rhi = lo - DECK_GROUND_REACH_M, hi + DECK_GROUND_REACH_M
        a, b = line[:-1], line[1:]
        seg = np.flatnonzero((np.minimum(a, b) <= rhi).all(1) & (np.maximum(a, b) >= rlo).all(1))
        if not len(seg):
            continue
        part = line[seg[0]:seg[-1] + 2]         # (its segments reaching the box round the deck)
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(part, axis=0).T))]
        if not s[-1] > 0.0:
            continue
        q = np.linspace(0.0, s[-1], max(2, int(np.ceil(s[-1] / PROFILE_STEP)) + 1))
        pts = np.stack([dnp.interp(q, s, part[:, 0]), dnp.interp(q, s, part[:, 1])], axis=1)
        inb = np.flatnonzero(((pts >= rlo) & (pts <= rhi)).all(1))
        if len(inb) < 2:
            continue
        pts = pts[inb[0]:inb[-1] + 1]
        if _under_footprint(pts, deck, half).any():
            out.append((pts, float(gh)))
    return out


def deck_under_strips(deck, half, pts, z, road_half, decks):
    """[(line (m, 2), half width, rows (m, 6))]: deck_ground_apply's strips under the deck (line (k, 2), half width
    half) along a road or track on the ground under it (points pts (n, 2) along its line, z (n,) the elevation there,
    road_half its half width): where the elevation along it stands over the straight line between its own ground on
    either side of the decks over it (deck_capped against decks [(line, half)], the deck's neighbours with it: its
    ground UNDER_DECK_SIDE_M past their sides), each run that reaches under the deck, held at that line across the
    road's width (whole weight: no threshold on the elevation). Pure."""
    pts = np.asarray(pts, np.float64)[:, :2]
    z = np.asarray(z, np.float64)
    capped = deck_capped(pts, z, decks)
    if capped is z:
        return []
    capped = np.asarray(capped, np.float64)
    low = capped < z
    if not low.any():
        return []
    under = _under_footprint(pts, deck, half)
    edge = np.flatnonzero(np.diff(np.r_[0, low.astype(np.int8), 0]))
    out = []
    for a, b in zip(edge[::2], edge[1::2]):
        if not under[a:b].any():
            continue
        a0, b0 = max(0, int(a) - 1), min(len(pts), int(b) + 1)     # (with the road's ground at either end)
        ln = pts[a0:b0]
        if len(ln) < 2:
            continue
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
        zc = capped[a0:b0]
        w = np.full(len(ln), float(road_half))
        out.append((ln, float(road_half), np.stack([s, zc, zc, w, w, np.ones(len(ln))], axis=1)))
    return out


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


def fill_abutment(z, at_end, step=PROFILE_STEP):
    """The raw profile z (a sample every step m) of a road leading onto a bridge at its first (at_end False) or last
    sample, its last ABUT_NEAR_M filled up to the straight grade of the stretch from there to ABUT_FAR_M where they
    fall at least ABUT_STEEP more steeply than it toward the bridge (ABUT_FILL_ON). Returns z itself when nothing is
    filled. Pure."""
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
    q = p.copy()
    q[:n] = np.minimum(np.maximum(p[:n], e), p[:n] + ABUT_MAX_M)
    return q[::-1] if at_end else q


def level_runs(dz):
    """bool (k,): where along one road beside another (dz (k,): the other's height less this one's at each of its
    points in order, NaN where the other is not beside) a wall stands between them: the cutting wall's rule
    (roads._wall_runs): it starts where the two stand more than WALL_CUT_M apart and goes on while they stay more than
    roads.WALL_KEEP_M apart, each run of the other beside it at one side of it on its own. Point by point at WALL_CUT_M
    a bank hovering round 2 m turned the wall on and off along the road, a step into the higher road's lanes where it
    went (Boston's Bowker ramp beside its link, 2.10 to 1.91 m apart: #496). Pure."""
    dz = np.asarray(dz, np.float64)
    out = np.zeros(dz.shape, bool)
    for sign in (1.0, -1.0):
        keep = np.isfinite(dz) & (sign * dz > roadsmod.WALL_KEEP_M)
        edges = np.flatnonzero(np.diff(np.r_[0, keep.astype(np.int8), 0]))
        for a, b in zip(edges[::2], edges[1::2]):
            if (sign * dz[a:b] > WALL_CUT_M).any():
                out[a:b] = True
    return out


def level_boundary(o, edge, h, edge_o, h_o, dz, wall=None):
    """Where a road meets another running beside it at another level (LEVEL_WALLS_ON), per point (arrays broadcast): o
    the other's centre line's offset from this road's (m), edge / h this road's half width as built on the side facing
    the other (the edge the 3D solve's shoulders fit it to there: grade3d.shoulders, #161; h where they fit it whole)
    and its core's, edge_o / h_o the other's on its side facing this one, dz the other's height less this one's.
    Returns (face, fall): the lower road's wall's face, its offset from this road's centre (where this road is the
    lower), and where this road's ground ends (the higher: past the lower one's face and its wall's band, seen from its
    own centre: the band is the lower road's, its ground carried up to the higher one's height over it); NaN where
    neither (one level, or the two grounds clear of each other). The line: the lower road's edge, its wall's band
    behind it (WALL_FLAT_M + WALL_T_M: the ground flat at its level, then its climb) its own too, the ground past that
    the higher road's. The shoulders share the room between the two roads' travel lanes with that band in the lower
    one's (grade3d.shoulders, the user's choice on #169: "Wall in lower road's band"), so the lower road's edge, its band
    and the higher road's edge meet or leave room between them; where they overlap all the same (travel lanes
    overlapping in plan: no band to share), the lower road's edge and band against the higher road's edge, as deep in
    the one's as in the other's. None where the two lie on each other (no ground left to one of them: a bridge the map
    lacks, the painter's blend). wall: where a wall stands between the two at all (level_runs along the road), None:
    where they stand more than WALL_CUT_M apart. Pure (the grading's level_walls and roads.retaining_walls: the same
    line)."""
    o, edge, h, edge_o, h_o, dz = np.broadcast_arrays(*(np.asarray(v, np.float64)
                                                        for v in (o, edge, h, edge_o, h_o, dz)))
    wall = np.abs(dz) > WALL_CUT_M if wall is None else np.broadcast_to(np.asarray(wall, bool), dz.shape)
    band = WALL_FLAT_M + WALL_T_M
    near = o < h + h_o + band                           # (the lower road's core and band reach the other's core)
    mine = np.minimum((o + edge + band - edge_o) / 2.0, edge + band) - band     # (the face, this road the lower)
    theirs = np.minimum((o + edge_o + band - edge) / 2.0, edge_o + band) - band  # (the face, the other the lower)
    face = np.where(near & wall & (dz > 0.0) & (mine > 0.0) & (o - mine - WALL_FLAT_M > 0.0), mine, np.nan)
    fall = o - theirs - band
    fall = np.where(near & wall & (dz < 0.0) & (theirs > 0.0) & (fall > 0.0), fall, np.nan)
    return face, fall


def edges_toward(line, edges, at, toward):
    """Per point of at (k, 2) on the polyline line (m, 2): its half width as built (edges (m, 2): left, right at each
    vertex, _Planner._plan_edges) on the side facing the point of toward (k, 2) across from it. Pure."""
    line = np.asarray(line, np.float64)[:, :2]
    e = np.asarray(edges, np.float64)
    _q, u, t, j = nearest_on_line(at, line)
    left = (u[:, 0] * (toward[:, 1] - at[:, 1]) - u[:, 1] * (toward[:, 0] - at[:, 0])) > 0.0
    w = e[j] + (e[j + 1] - e[j]) * t[:, None]
    return np.where(left, w[:, 0], w[:, 1])


def nearest_on_line(pts, line):
    """(nearest point (k, 2), its segment's unit direction (k, 2), its fraction along that segment (k,), the segment
    (k,)) on the polyline line (m, 2) of each of pts (k, 2). Pure."""
    pts = np.asarray(pts, np.float64)[:, :2]
    line = np.asarray(line, np.float64)[:, :2]
    a, b = line[:-1], line[1:]
    ab = b - a
    l2 = np.maximum((ab * ab).sum(1), 1e-12)
    t = np.clip((((pts[:, None, :] - a[None]) * ab[None]).sum(2)) / l2[None], 0.0, 1.0)
    q = a[None] + t[..., None] * ab[None]
    d = dnp.hypot(q[..., 0] - pts[:, None, 0], q[..., 1] - pts[:, None, 1])
    j = np.argmin(d, axis=1)
    k = np.arange(len(pts))
    u = ab[j] / np.sqrt(l2[j])[:, None]
    return q[k, j], u, t[k, j], j


class LevelLines:
    """level_pairs' others [(key, line (m, 2), heights (m,) or None)] with their boxes, read once (a city cell's 500
    plans each against all the others)."""

    def __init__(self, rows):
        self.rows = [(k, np.asarray(ln, np.float64)[:, :2], z) for k, ln, z in rows]
        self.boxes = np.array([np.r_[ln.min(0), ln.max(0)] if len(ln) else np.r_[np.inf, np.inf, -np.inf, -np.inf]
                               for _k, ln, _z in self.rows], np.float64).reshape(-1, 4)


def level_pairs(pts, tu, own, others):
    """The other roads beside a road's points: per point of pts (k, 2) going along tu (k, 2) (unit), for each of others
    [(key, line (m, 2), heights (m,) or None)] (or a LevelLines of them) but own whose nearest point lies across from
    it (not ahead of it) within 2 T_MAX and runs within CORRIDOR_ANG_DEG of its direction: (key, the nearest point's
    signed offset (k,) (left +, NaN where not beside), its height (k,) (None without heights), the nearest points
    (k, 2)). Pure (level_walls and roads.retaining_walls)."""
    f64 = np.float64
    cos_ang = dmath.cos(math.radians(CORRIDOR_ANG_DEG))
    nl = np.stack([-tu[:, 1], tu[:, 0]], 1)
    reach = 2 * T_MAX           # (beside: within two cores and a band at most)
    lo, hi = pts.min(0) - reach, pts.max(0) + reach
    if isinstance(others, LevelLines):
        boxes = others.boxes
        cand = np.flatnonzero((boxes[:, 0] <= hi[0]) & (boxes[:, 2] >= lo[0]) & (boxes[:, 1] <= hi[1])
                              & (boxes[:, 3] >= lo[1])).tolist()
        others = [others.rows[c] for c in cand]
    out = []
    for key, line, zl in others:
        if key == own or len(line) < 2:
            continue
        line = np.asarray(line, f64)[:, :2]
        llo, lhi = line.min(0) - reach, line.max(0) + reach
        if (llo > hi - reach).any() or (lhi < lo + reach).any():
            continue
        # (only the points near the line's box, against its segments near theirs: a long road's samples against a
        # long road's vertices)
        at = np.flatnonzero((pts[:, 0] >= llo[0]) & (pts[:, 0] <= lhi[0]) & (pts[:, 1] >= llo[1])
                            & (pts[:, 1] <= lhi[1]))
        if not len(at):
            continue
        plo, phi = pts[at].min(0) - reach, pts[at].max(0) + reach
        sl = np.flatnonzero((np.maximum(line[:-1, 0], line[1:, 0]) >= plo[0])
                            & (np.minimum(line[:-1, 0], line[1:, 0]) <= phi[0])
                            & (np.maximum(line[:-1, 1], line[1:, 1]) >= plo[1])
                            & (np.minimum(line[:-1, 1], line[1:, 1]) <= phi[1]))
        if not len(sl):
            continue
        runs = np.split(sl, np.flatnonzero(np.diff(sl) > 1) + 1)
        best = np.full(len(at), np.inf)
        q, qu, qt, qs = np.zeros((len(at), 2)), np.zeros((len(at), 2)), np.zeros(len(at)), np.zeros(len(at), np.int64)
        for r in runs:             # (each run of near segments: its polyline)
            q1, u1, t1, s1 = nearest_on_line(pts[at], line[r[0]:r[-1] + 2])
            d1 = dnp.hypot(q1[:, 0] - pts[at, 0], q1[:, 1] - pts[at, 1])
            b = d1 < best
            best[b], q[b], qu[b], qt[b], qs[b] = d1[b], q1[b], u1[b], t1[b], s1[b] + r[0]
        rel = q - pts[at]
        off = (rel * nl[at]).sum(1)
        o = np.abs(off)
        beside = (np.abs((rel * tu[at]).sum(1)) <= o) & (np.abs((qu * tu[at]).sum(1)) >= cos_ang) & (o > 1e-6)
        if not beside.any():
            continue
        offs = np.full(len(pts), np.nan)
        offs[at] = np.where(beside, off, np.nan)
        qq = np.array(pts, f64, copy=True)
        qq[at] = q
        zq = None
        if zl is not None:
            zl = np.asarray(zl, f64)
            zq = np.full(len(pts), np.nan)
            zq[at] = zl[qs] + (zl[qs + 1] - zl[qs]) * qt
        out.append((key, offs, zq, qq))
    return out


def level_walls(plans, specs, edges=None):
    """Plan.cut on the plans of roads running beside another at another level (LEVEL_WALLS_ON, level_boundary): per
    segment and side the lower road's wall (its top the other's height there, the top reaching over the band and the
    climb behind the face, and across its own carriageway) and the higher road's fall; the nearer of these and of a
    sharp cutting's (_add_cuts) kept. plans [(fid, Plan)] in place, the first len(specs) the roads' (no paths or tracks:
    CORRIDOR_MIN_RH; the ground roads only, as roads.retaining_walls has them: not a tunnel's own plans). edges(i): road
    plan i's half widths as built at its vertices ((n, 2) left, right: _Planner._plan_edges, the 3D solve's shoulders),
    asked only of the plans beside another; None: each one's core all along. Returns how many plans changed."""
    f64 = np.float64
    built = {}

    def edges_of(i):
        if i not in built:
            p_ = plans[i][1]
            built[i] = (np.full((len(p_.xy), 2), float(p_.half)) if edges is None else
                        np.asarray(edges(i), f64))
        return built[i]
    idx = [i for i in range(min(len(plans), len(specs))) if len(plans[i][1].xy) >= 2
           and float(plans[i][1].road_half) >= CORRIDOR_MIN_RH and TUNNEL_TAG not in plans[i][0]]
    others = LevelLines([(i, np.asarray(plans[i][1].xy, f64)[:, :2], np.asarray(plans[i][1].z, f64)) for i in idx])
    n_changed = 0
    for i, xy, z in others.rows:
        p = plans[i][1]
        k = len(xy) - 1
        seg = xy[1:] - xy[:-1]
        ln = dnp.hypot(seg[:, 0], seg[:, 1])
        if not (ln > 1e-6).any():
            continue
        tu = seg / np.maximum(ln, 1e-12)[:, None]
        mid = (xy[1:] + xy[:-1]) / 2.0
        zm = (z[1:] + z[:-1]) / 2.0
        new = np.full((k, 6), np.nan)
        for j, off, zq, q in level_pairs(mid, tu, i, others):
            q_ = plans[j][1]
            ev = edges_of(i)
            es = (ev[1:] + ev[:-1]) / 2.0               # (each segment's edges, left and right)
            mine = np.where(off > 0.0, es[:, 0], es[:, 1])
            ok = np.isfinite(off)
            ej = edges_of(j)
            theirs = np.full(k, float(ej[0, 0]) if len(ej) else float(q_.half))
            if ok.any() and not (ej == ej[0, 0]).all():     # (one width all along: no need to find where)
                theirs[ok] = edges_toward(q_.xy, ej, q[ok], mid[ok])
            face, fall = level_boundary(np.abs(off), mine, p.half, theirs, q_.half, zq - zm,
                                         level_runs(np.where(np.isfinite(off), zq - zm, np.nan)))
            top = np.maximum(face + WALL_FLAT_M + WALL_T_M, float(p.road_half))
            for c0, sd in ((0, off > 0.0), (3, off < 0.0)):
                for cw, row in ((face, (face, zq, top)), (fall, (fall, np.full(k, np.nan), np.full(k, np.nan)))):
                    take = sd & np.isfinite(cw) & ~(new[:, c0] <= cw)      # (the nearest line)
                    for c, v in enumerate(row):
                        new[take, c0 + c] = v[take]
        if not np.isfinite(new[:, [0, 3]]).any():
            continue
        cut = np.full((k, 6), np.nan) if p.cut is None else np.asarray(p.cut, f64).copy()
        for c0 in (0, 3):
            take = np.isfinite(new[:, c0]) & ~(cut[:, c0] <= new[:, c0])       # (a sharp cutting's nearer wall kept)
            cut[take, c0:c0 + 3] = new[take, c0:c0 + 3]
        p.cut = cut
        n_changed += 1
    return n_changed


def _in_other_cores(pts, segs, own):
    """bool (m,): which of pts (m, 2) lie in the core of a plan other than own (_core_hits' test, by the Rust loop over a grid of
    the points: segs, the plans' segments as _core_hits has them)."""
    import fast
    SN, SA, SB, SH, SLO, SHI = segs
    if not len(SN) or not len(pts):
        return np.zeros(len(pts), bool)
    lo, hi = pts.min(0), pts.max(0)
    sel = np.flatnonzero((SN != own) & (SHI[:, 0] >= lo[0]) & (SHI[:, 1] >= lo[1]) & (SLO[:, 0] <= hi[0]) &
                         (SLO[:, 1] <= hi[1]))
    if not len(sel):
        return np.zeros(len(pts), bool)
    fast.require(0, "points_near_segments")
    return np.asarray(fast._ef.points_near_segments(np.ascontiguousarray(pts, np.float64), np.ascontiguousarray(SA[sel]),
                                                    np.ascontiguousarray(SB[sel]), np.ascontiguousarray(SH[sel])), bool)


def blend_teeth_m(dz):
    """The most (m) the terrain's lattice can err on the blend over a fill dz m high (arrays broadcast): the blend is a
    smoothstep of the height difference over its run (SLOPE_RUN x dz, T_MIN to T_MAX), curving 6 dz / run^2 at its ends,
    and linear interpolation on the lattice's right triangles errs by at most the curvature x GRID_M^2 / 4 (the
    break across the square's diagonal: roadmesh.GRID_DIAG_M). Pure."""
    dz = np.asarray(dz, np.float64)
    run = np.clip(SLOPE_RUN * dz, T_MIN, T_MAX)
    return 6.0 * dz / dnp.sq(run) * dnp.sq(roadsmod.roadmesh.GRID_M) / 4.0


def fill_wall_at(dz, max_h):
    """Where a fill dz m high (arrays broadcast) gets a wall (FILL_WALLS_ON): at most max_h (wall_max_h), where the
    blend's teeth (blend_teeth_m) are over FILL_TEETH_M, at any height (a fill under WALL_CUT_M too: the teeth are what
    counts). Pure."""
    dz = np.asarray(dz, np.float64)
    return (dz > 0.0) & (dz <= max_h) & (blend_teeth_m(dz) > FILL_TEETH_M)


def fill_walls(plans, specs, ground):
    """The earthwork walls' weights in Plan.cut (columns 6 and 7: left, right) of the plans of the roads (ground(xy (k, 2))
    -> the natural ground's heights, the raw elevation). Per side and segment, +1 a fill's wall, -1 a cutting's wall, 0 neither
    (NaN: the plan holds the side's own wall, the data's or the levels': it keeps its rule), the kernel's flat strip and step
    (gradebins pair1), the same along the whole run.
    A fill (the built roads off the mountains): both vertices of a segment stand over the natural ground at the strip's end
    (the step's line, FILL_FLAT_M past the core's edge) by a height fill_wall_at takes, that ground falling away no steeper
    than the batter's own slope 1 / SLOPE_RUN over the next FILL_SLOPE_M (a natural slope as steep as the fill's is the slope
    the road runs along, not an embankment: no wall on a natural cliff or slope), over runs of FILL_RUN_N vertices at least
    (gaps of FILL_GAP_N closed: no wall of a few metres), no tight bend (bend_zone), where no other road's core lies within
    the blend's reach (T_MAX) of the side (roads close together meet gently: a crossing or a road alongside took the blend
    of this one's ground, and would take the step).
    A cutting (every road but the pass and mountain roads and the tunnels' plans, where no other road's core is near the side
    and the bank is no hillside, wall_max_h): the natural ground behind the strip, the step and a probe (roads.WALL_PROBE_M)
    stands over the road by more than roads.WALL_KEEP_M along a run that reaches WALL_CUT_M somewhere, of CUT_RUN_N vertices at
    least: the wall's rule as the builder (roads.retaining_walls) takes it, at the plan's vertices, not at each point's own
    height. Elsewhere NaN: the kernel's own rule.
    plans [(fid, Plan)] in place, the first len(specs) the roads' (as level_walls: the ground roads, not a tunnel's own plans,
    no pass roads: their parapets and walls are their own). Returns how many plans changed."""
    f64 = np.float64
    jobs = []
    for i in range(min(len(plans), len(specs))):
        fid, p = plans[i]
        spec = specs[i]
        if spec is None or TUNNEL_TAG in str(fid) or len(p.xy) < 2:
            continue
        xy = np.asarray(p.xy, f64)[:, :2]
        d = np.gradient(xy, axis=0)
        d /= np.maximum(dnp.hypot(*d.T), 1e-9)[:, None]
        nl = np.stack([-d[:, 1], d[:, 0]], axis=1)         # (to the road's left)
        fillable = FILL_WALLS_ON and spec.kind in roadsmod.BUILT and not getattr(spec, "mountain", False)
        # (a cutting's wall by the plan's weight on a road with its own laws for its walls (a pass road's, a mountain road's,
        # a tunnel's open section or covered one: their grounds stay under the point's own rule, as before))
        cuttable = CUT_WALLS_ON and not (getattr(p, "steep", False) or getattr(p, "open_tunnel", False)
                                         or getattr(p, "tunnel_section", False) or getattr(spec, "mountain", False))
        jobs.append((i, xy, nl, np.asarray(p.z, f64), wall_max_h(spec), float(p.half), fillable, cuttable))
    if not jobs:
        return 0
    # (every road's segments, for the cores that lie within the blend's reach of a side)
    parts = [(np.full(len(p.xy) - 1, n), np.asarray(p.xy, f64)[:-1, :2], np.asarray(p.xy, f64)[1:, :2],
              np.full(len(p.xy) - 1, float(p.half))) for n, (_f, p) in enumerate(plans[:len(specs)]) if len(p.xy) >= 2]
    segs = None
    if parts:
        SN, SA, SB, SH = (np.concatenate([q[c] for q in parts]) for c in range(4))
        segs = (SN, SA, SB, SH, np.minimum(SA, SB) - SH[:, None], np.maximum(SA, SB) + SH[:, None])
    reach = (0.5 * FILL_FLAT_M, FILL_FLAT_M, 3.0, 6.0, 9.0, T_MAX)
    cut_at = FILL_FLAT_M + WALL_T_M + roadsmod.WALL_PROBE_M      # (past the strip, the step and a probe: where the cut is read)
    pts = np.concatenate([xy + nl * side * (h + off) for _i, xy, nl, _z, _m, h, _f, _c in jobs
                          for side in (1.0, -1.0) for off in (FILL_FLAT_M, FILL_FLAT_M + FILL_SLOPE_M, cut_at)])
    g = np.asarray(ground(pts), f64)
    k = 0
    n_changed = 0
    for i, xy, nl, z, max_h, h, fillable, cuttable in jobs:
        n = len(xy)
        p = plans[i][1]
        side_v, side_c, side_n = [], [], []
        for side in (1.0, -1.0):
            at, past, behind = g[k:k + n], g[k + n:k + 2 * n], g[k + 2 * n:k + 3 * n]
            k += 3 * n
            near = np.zeros(n, bool)       # (another road's core within the blend's reach of the side)
            if (fillable or cuttable) and segs is not None:
                across = np.concatenate([xy + nl * side * (h + off) for off in reach])
                near = _in_other_cores(across, segs, i).reshape(len(reach), n).any(axis=0)
            side_v.append(fillable & fill_wall_at(z - at, max_h) & ((at - past) / FILL_SLOPE_M < 1.0 / SLOPE_RUN) & ~near)
            side_c.append(behind - z)
            side_n.append(near)
        ok = np.stack(side_v)                              # (left, right) per vertex
        depth = np.stack(side_c)                           # (the natural ground behind the strip over the road)
        near = np.stack(side_n)                            # (another road's core near the side)
        ok &= ~bend_zone(xy)[None, :]
        cut = np.full((n - 1, CUT_COLS), np.nan) if p.cut is None else _cut8(p.cut).copy()
        if len(cut) != n - 1:
            continue
        for s, c0 in ((0, 0), (1, 3)):
            free = ~np.isfinite(cut[:, c0])                  # (a side with a wall of the data's or the levels': its own)
            # (decided where the cutting's rule is the plan's: the vertices on both ends of the segment have no other road's
            # core near the side, whose blend this one's step would cut off: the ground there is the point's own rule's, as
            # before)
            w = np.where(free & cuttable & ~near[s][:-1] & ~near[s][1:], 0.0, np.nan)
            v = ok[s].copy()
            i0 = 0
            while i0 < n:                   # (gaps of FILL_GAP_N closed, between two vertices that hold)
                if v[i0]:
                    i0 += 1
                    continue
                e = i0
                while e < n and not v[e]:
                    e += 1
                if i0 > 0 and e < n and e - i0 <= FILL_GAP_N:
                    v[i0:e] = True
                i0 = e
            i0 = 0
            while i0 < n:                   # (runs shorter than FILL_RUN_N out)
                if not v[i0]:
                    i0 += 1
                    continue
                e = i0
                while e < n and v[e]:
                    e += 1
                if e - i0 < FILL_RUN_N:
                    v[i0:e] = False
                i0 = e
            w[v[:-1] & v[1:] & free] = 1.0
            # (the cutting's wall: the depth over WALL_KEEP_M along a run that reaches WALL_CUT_M somewhere, no run of
            # fewer than CUT_RUN_N vertices)
            c = np.isfinite(depth[s]) & (depth[s] > roadsmod.WALL_KEEP_M)
            i0 = 0
            while i0 < n:
                if not c[i0]:
                    i0 += 1
                    continue
                e = i0
                while e < n and c[e]:
                    e += 1
                if not (depth[s][i0:e] > WALL_CUT_M).any() or e - i0 < CUT_RUN_N:
                    c[i0:e] = False
                i0 = e
            w[c[:-1] & c[1:] & (w == 0.0)] = -1.0
            # (a bank over a wall's height, wall_max_h, is a natural cliff or hillside, the slope above the wall: no wall of the
            # plan's, the point's own rule as before)
            tall = depth[s] > max_h
            w[(tall[:-1] | tall[1:]) & (w <= 0.0)] = np.nan
            cut[:, 6 + s] = w
        p.cut = cut
        if ((cut[:, 6:8] != 0.0) & np.isfinite(cut[:, 6:8])).any():
            n_changed += 1
    return n_changed


def abutment_walls(plans, specs, ground):
    """Plan.cut on the plans of roads whose lanes lie under a deck's end (ABUT_WALLS_ON). An approach (a plan leading onto
    a bridge, Plan.abut) on an embankment (its end more than WALL_CUT_M over its ground: ground(xy (k, 2)) -> heights;
    one on its ground, a lid's deck over its trench street, keeps the road's hold) ends at its abutment, a line across its
    core at the deck's end. Where that end stands on the carriageway of another road more than ABUT_LEVEL_M under it and
    cut more than WALL_CUT_M into its ground (a road in a cutting has its wall already: the abutment is one more across
    it), the road's lanes and its rank's hold end at the face, each segment's distance to the nearest point of the end
    line (WALL_FLAT_M less: the ground goes on at the approach's height one terrain grid step under the deck, the end
    itself and the triangles round it the approach's), the approach's height the wall's top, as level_walls puts
    the wall between two roads side by side (gradebins pair0 / pair1 end a carriageway at its wall, by the distance to
    the segment: its end caps too). plans [(fid, Plan)] in place, the first len(specs) the roads' (as level_walls; the walls
    on those of at least CORRIDOR_MIN_RH, no paths or tracks, with a grade rank: the rank's hold is what reaches over the
    approach). Returns how many plans changed."""
    f64 = np.float64
    idx = [i for i in range(min(len(plans), len(specs))) if len(plans[i][1].xy) >= 2 and TUNNEL_TAG not in plans[i][0]]
    others = LevelLines([(i, np.asarray(plans[i][1].xy, f64)[:, :2], np.asarray(plans[i][1].z, f64)) for i in idx
                         if float(plans[i][1].road_half) >= CORRIDOR_MIN_RH and int(plans[i][1].rank) >= 0])
    new = {}                    # plan index -> (segments, 6): the walls
    for i in idx:
        a = plans[i][1]
        for e in (0, 1):
            if not a.abut[e]:
                continue
            xy = np.asarray(a.xy, f64)[:, :2]
            z = np.asarray(a.z, f64)
            end, back, ze = (xy[0], xy[1], float(z[0])) if e == 0 else (xy[-1], xy[-2], float(z[-1]))
            along = end - back
            if float(dnp.hypot(*along)) <= 1e-6 or ze - float(np.asarray(ground(end[None, :]), f64)[0]) <= WALL_CUT_M:
                continue
            along /= dnp.hypot(*along)
            # (the end line across the approach's core, the end itself first: a point about every metre)
            q = np.concatenate([end[None, :], end[None, :] + np.linspace(-a.half, a.half, max(2, int(math.ceil(
                2.0 * a.half)) + 1))[:, None] * np.array([-along[1], along[0]])[None, :]])
            lo, hi = q.min(0), q.max(0)
            for j, line, zl in others.rows:
                b = plans[j][1]
                if j == i or (b.rid >= 0 and b.rid == a.rid):
                    continue
                lb = np.asarray(line, f64)
                if (lb.max(0) < lo - b.road_half).any() or (lb.min(0) > hi + b.road_half).any():
                    continue
                ab = lb[1:] - lb[:-1]
                l2 = (ab * ab).sum(1)
                ok = l2 > 1e-12
                if not ok.any():
                    continue
                rel = q[None, :, :] - lb[:-1, None, :]                      # (segments, points, 2)
                t = np.clip((rel * ab[:, None, :]).sum(2) / np.maximum(l2, 1e-12)[:, None], 0.0, 1.0)
                dist = dnp.hypot(*(rel - t[..., None] * ab[:, None, :]).transpose(2, 0, 1))
                left = (ab[:, None, 0] * rel[..., 1] - ab[:, None, 1] * rel[..., 0]) > 0.0
                zm = (zl[1:] + zl[:-1]) / 2.0
                # (the deck's end on the road's carriageway, the road more than ABUT_LEVEL_M under it there and cut more
                # than WALL_CUT_M into its ground: a road in a cutting has its wall, the abutment one more)
                low = ok & (ze - zm > ABUT_LEVEL_M)
                if not (low & (dist[:, 0] < b.road_half)).any():
                    continue
                mid = (lb[1:] + lb[:-1]) / 2.0
                low[low] = np.asarray(ground(mid[low]), f64) - zm[low] > WALL_CUT_M
                if not (low & (dist[:, 0] < b.road_half)).any():
                    continue
                on = low[:, None] & (dist < b.road_half)
                on[:, 0] = False
                if j not in new:
                    new[j] = np.full((len(lb) - 1, 6), np.nan)
                for side, c0 in ((left, 0), (~left, 3)):
                    dd = np.where(on & side, dist, np.inf).min(1) - WALL_FLAT_M
                    dd[dd <= 0.0] = np.inf                                  # (an end across the road's own line: no wall)
                    k = np.flatnonzero(np.isfinite(dd))
                    if not len(k):
                        continue
                    top = np.maximum(dd[k] + WALL_FLAT_M + WALL_T_M, float(b.road_half))
                    take = ~(new[j][k, c0] <= dd[k])                        # (the nearest line)
                    for col, v in enumerate((dd[k], np.full(len(k), ze), top)):
                        new[j][k[take], c0 + col] = v[take]
    n_changed = 0
    for j, w in new.items():
        if not np.isfinite(w[:, [0, 3]]).any():
            continue
        p = plans[j][1]
        cut = np.full(w.shape, np.nan) if p.cut is None else np.asarray(p.cut, f64).copy()
        for c0 in (0, 3):
            take = np.isfinite(w[:, c0]) & ~(cut[:, c0] <= w[:, c0])           # (a nearer wall kept)
            cut[take, c0:c0 + 3] = w[take, c0:c0 + 3]
        p.cut = cut
        n_changed += 1
    return n_changed




def approach_add(xy, at_end, lift, half, others=(), side_run=None, grade=None, fill_z=None):
    """m to add to a road plan's vertices (xy (n, 2)) rising to `lift` at its first (at_end False) or last vertex (a
    bridge's abutment), falling off along the road (arc length) on a cosine ramp whose steepest grade is APPROACH_GRADE;
    at most what keeps the fill slope (side_run x the height out, SLOPE_RUN by default) clear of the other roads
    [(line (k, 2), half width)] beside it, with APPROACH_GAP_M to spare. fill_z (the plan's heights): less by what the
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


def _seg_dist(line, p):
    """m from p to the polyline line (k, 2). Pure."""
    a, b = line[:-1], line[1:]
    ab = b - a
    t = np.clip(((p - a) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
    return float(dnp.hypot(*(a + t[:, None] * ab - p).T).min())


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
