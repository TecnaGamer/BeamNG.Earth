"""Real road heights (docs/research/2026-10-28-3d-road-data.md; the user, 2026-10-28: "Find a way to pull actual 3d
road data", then "Ok work on the 3d road / lidar"): a height-source override for bridge decks, tunnel floors and
(on coarse elevation only) ground roads, today's inference staying the fallback everywhere else.

Sources, each per z14 map-data cell, kept on disk under <cache>/roadz/v<VERSION>/<source>/<z>/<x>/<y>.npz:
- "ign": France, IGN BD TOPO troncon_de_route (Etalab Licence Ouverte 2.0) from the Geoplateforme WFS: per-vertex Z
  (photogrammetry, 1.5-2.5 m; -1000 = none), position_par_rapport_au_sol (>0 on a bridge, <0 in a tunnel), cpx_numero
  (the road's number), nom_collaboratif_gauche (its name). The WFS request is the one Madderose's PR #456 (ign_fr.py)
  reads BD TOPO with (CRS:84 bbox, GeoJSON, the "ign_wfs" lane).
- "nvdb": Norway, the Norwegian Public Roads Administration's NVDB API v4 road network (NLOD 2.0): LINESTRING Z,
  10-15 cm; medium L (in the air: a bridge), U / B (underground, in a building: a tunnel); vegsystem (E18, R4 ...).
- "tlm": Switzerland and Liechtenstein, swisstopo's swissTLM3D (Open Government Data, free with the attribution
  "swisstopo"): its roads as 3D lines (LV95; heights above the sea, LN02, 0.2-1.5 m), each with its kind of structure
  (KUNSTBAUTE: bridges, tunnels, underpasses, galleries; server/tlmcodes.py). swisstopo serves it only whole (one
  ~5 GB file a release, no service by area), so it is cut into this source's cells once (tools/build_swisstlm.py:
  every road of a cell, in the Lines file this module keeps): a cell is read from the tool's folder,
  BNE_ROADZ_TLM_DIR (<dir>/14/<x>/<y>.npz; none there: no roads), or from BNGE_ROADZ_TLM_URL (the same layout; a 404:
  no roads there). Offered, and the plans tagged (tlm_tags), from those two settings alone, never from what a process
  finds on disk, so every process keys a plan alike; with neither nothing is asked and the inference stands.
- "hk": Hong Kong, the Transport Department's Road Network centrelines (ELEVATION: a signed level tier, 0 ground, 1-4
  decks, -1 / -2 tunnels; ROUTE_NUM; STREET_ENAME) with heights from CEDD's 2020 airborne LiDAR (0.5 m DTM and DSM, a
  750 x 600 m sheet a zip): ground roads the DTM, decks the one surface earthfast.deck_lidar finds in the DSM's pixels
  round the line, none in a tunnel or on a deck under a higher one (roadzhk.py). From the CSDI Portal (DATA.GOV.HK
  terms: free use with attribution). The sheets a cell reads are kept (hklidar.py, shared with the terrain) for its
  neighbours; a road build waits for a cell as for the lidar's (gap_answers), the read going on for the next run. Its
  heights are the HK government's: plans made with them stay on this computer (hk_cell: no world bundle, BeamMP share
  or baked pack).
- "lidar": the US, USGS 3DEP point clouds (Entwine Point Tiles on AWS, public domain): for every road bridge of the
  cell, its deck measured along its own map line (earthfast.deck_lidar: the points' surfaces per 4 m station, one
  drivable surface picked by a Viterbi pass; any non-noise class, as class 17 is not to be trusted: Baltimore 2014
  put it on the ground), the dataset's heights brought onto our DEM's (the median of its ground points' difference;
  feet found by the scale that fits). The EPT nodes of one octree depth (the first with LIDAR_DENSITY points a m2)
  along the bridges only: ~0.3 MB a node, a few per bridge. Then the drawn roads' ground pieces going on from a deck
  end that the lidar shows elevated (roads.lidar_gap_candidates: an untagged viaduct stretch), read where the
  deck's measured end stands over the DTM only (the nodes the decks' read had not): their elevated start is a deck
  in roads.level_ranges (gap_answers, one decision per cell and server run; BNE_LIDAR_GAPS=off: none).
  Before any point is read, a cell's answer is asked of the project's CDN (lidarz.py, BNGE_LIDARZ: the same answer
  measured by the project's builder along the same map lines and DEM, signed; a planning process that would take the
  rule waits lidarz.WAIT_S for it); any miss reads the point clouds as below.
Matching (earthfast.roadz_match): each station of a map road takes the nearest source segment of its level (bridge,
tunnel, ground) within reach whose direction agrees and whose name / number does not contradict the map's; the
heights then lose their spikes and impossible grades (earthfast.profile_clean). Vector heights are taken relative to
the source's own ground: the median of (source Z - our DEM) over its ground roads near the part (else the cell's) is
taken off, so a datum or survey offset of 0.5-2 m makes no step where the deck meets our graded approach.

Off: BNE_ROADZ=off (every source), BNE_LIDAR_DECKS=off (the US lidar decks only), BNE_ROADZ_HK=off (Hong Kong
only), BNE_ROADZ_TLM=off (Switzerland only). Pure given the cached data: every process reads the same files; a fetch
that fails is a revisit fault (netfetch) and the inference stands in.
Malformed vector survey records are isolated: invalid XY splits a line into valid runs, invalid Z is missing, and
bridge/tunnel levels stay attached to each run. Cached invalid coordinates trigger a refetch; if unavailable, the
existing inference remains the fallback. This validation does not smooth or alter finite surveyed heights.
"""
import contextlib
import gzip
import jobtrace
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata
from collections import OrderedDict

import numpy as np

import dedom
import fast
import dmath
import dnp
import hkdtm
import hklidar
import lidarz
import mapcells
import roadzhk
import xproc

log = logging.getLogger("earthd.roadz")

VERSION = 3                 # (2: the lidar cells carry the ground stretches found elevated: <y>.npz.gaps.json;
                            # 3: and the approaches' measured surfaces, level 0)
NATIVE = 102                # earthfast.VERSION of the kernels below
ON = os.environ.get("BNE_ROADZ", "on") != "off"
LIDAR_ON = os.environ.get("BNE_LIDAR_DECKS", "on") != "off"
DE_ON = os.environ.get("BNE_DE_DECKS", "on") != "off"    # Germany's surface-model decks (dedom.py)
HK_ON = os.environ.get("BNE_ROADZ_HK", "on") != "off"
TLM_ON = os.environ.get("BNE_ROADZ_TLM", "on") != "off"
TLM_URL = os.environ.get("BNGE_ROADZ_TLM_URL", "").rstrip("/")     # (where the cut cells are served)
TLM_DIR = os.environ.get("BNE_ROADZ_TLM_DIR", "")   # (or a folder of them: tools/build_swisstlm.py's --out)
TLM_CELLS = "tlm1"          # the "tlm" source's cell folder and the tag of the plans made with it (tlm_tags): changed
                            # with a new cut of its cells (another release, other rules), so that old ones are not read
# the "hk" source's cell folder (<source> above) and the tag of the plans made with it (hk_tags): changed with its
# heights, so that cells and plans kept under the old one are not read (hk / hk1: a deck the median of 15 DSM reads
# across it; hk2: the one surface deck_lidar finds in the DSM pixels round its line; hk3: the lines asked for to
# HK_LINE_TOL_DEG and their vertices roadzhk.VERTEX_MIN_M apart or more, a cell before held up to a million; hk4: the
# untagged stretches of an elevated structure and the approaches down from its ends, _hk_gaps, _hk_approaches, and the
# bridge parts measured on their own lines beside the government's, OWN_ROWS, each read off the DSM pixels that are
# no other deck's and only where that is the surface across the part, roadzhk.hidden_pixels, across). Not VERSION:
# every source's cells
HK_CELLS = "hk4"
LIDAR_INDEX_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "usgs3dep_index.json.gz")
PROVIDER = None             # the server's RoadZ (MapData makes it): BridgeProfiles / Grader ask it

FR_BOUNDS = (41.3, -5.2, 51.2, 9.7)         # lat0, lon0, lat1, lon1: metropolitan France (PR #456's box)
NO_BOUNDS = (57.9, 4.0, 71.3, 31.3)         # mainland Norway
HK_BOUNDS = hklidar.BOUNDS
CH_BOUNDS = (45.80, 5.94, 47.82, 10.50)     # Switzerland and Liechtenstein (swissTLM3D's extent; a box: with
                                            # BNGE_ROADZ_TLM_URL set its French, German, Austrian and Italian border
                                            # cells are keyed apart too, their cells 404s, no roads)
US_BOUNDS = ((24.0, -125.0, 49.5, -66.5), (51.0, -170.0, 71.5, -129.0), (18.5, -161.0, 22.5, -154.5))
WFS_URL = "https://data.geopf.fr/wfs/ows"
WFS_LANE = "ign_wfs"
WFS_PAGE = 1000
WFS_PAGES = 30
NVDB_URL = "https://nvdbapiles.atlas.vegvesen.no/vegnett/api/v4/veglenkesekvenser/segmentert"
NVDB_HEADERS = {"X-Client": "BeamNG.Earth", "Accept": "application/json"}     # (NVDB asks clients to name themselves)
NVDB_PAGE = 1000
NVDB_PAGES = 40
HK_TD_URL = ("https://portal.csdi.gov.hk/server/rest/services/common/td_rcd_1638949160594_2844/FeatureServer/10/"
             "query")
HK_LINE_TOL_DEG = 1e-7      # degrees (~1 cm): how far from its line a vertex may lie that the service leaves out
                            # (maxAllowableOffset). Asked for whole, some curves come in vertices 0.03 mm apart: 3.3 MB
                            # for one 57 m line, 139 MB for the cell at Hong Kong (22.28 N 114.16 E), 2026-11-15
EPT_BASE = "https://s3-us-west-2.amazonaws.com/usgs-lidar-public/"
EPT_R = 6378137.0           # EPSG:3857's sphere

LIDAR_DENSITY = 0.5         # points a m2 the octree depth read gives at least (~20 a 4 m station of a 10 m deck)
LIDAR_MAX_DEPTH = 14
LIDAR_NODES_MAX = 160       # EPT nodes a cell reads at most (~50 MB): a denser city's bridges keep the inference
LIDAR_STEP_M = 4.0          # m between a deck's stations
LIDAR_PAD_M = 2.0           # m beyond the carriageway's half width a deck's points count
LIDAR_MAX_GRADE = 0.10
LIDAR_DATASETS = 2          # the newest datasets tried at a place
LIDAR_FETCH_THREADS = int(os.environ.get("BNGE_LIDAR_THREADS", "16"))     # node reads at once (the host's policy: 16)
RAW_NODES_MB = 48            # nodes' .laz kept in memory per process (RoadZ._node_bytes; ~0.25 MB a node)
BOX_STEP_M = 40.0           # m of a bridge's line per box its nodes are picked by
MASK_M = 8.0                # m, the cells of the boxes' mask the points are kept by
DATUM_MIN_PTS = 50
DATUM_MAX_MAD_M = 2.0       # the dataset's ground off ours by more than this (spread): not used there
CLIP_PAD_M = 60.0           # m past a cell's box its bridges are measured (the next cell measures on)

# NVDB flags few bridges on its road links (medium "L"; most bridges are objects of their own, type 60), but its links'
# heights are the road's own, on a deck too: a map bridge may take any link of it that is not in a tunnel (the
# direction, reach and the spike / grade cleaning keep a road under it out). BD TOPO flags its bridges.
LOOSE_BRIDGES = ("nvdb",)
MATCH_REACH_M = 6.0         # m past the map road's half width a vector source's line may lie
LIDAR_REACH_M = 3.0         # (the lidar decks are measured on the map's own lines)
MATCH_COS = 0.85            # directions within ~32 deg
CLEAN_GRADE = 0.12
CLEAN_SPIKE_M = 1.5
CLEAN_WIN_M = 20.0
CLEAN_GAP_M = 30.0
CLEAN_SIGMA_M = 3.0
TIER_CROSS_M = 60.0         # m: a run on another deck tier this short, the same tier before and after, is a deck
                            # crossing over or under the road (a road's own change of tier and back is two ramps)
TIER_NATIVE = 261           # earthfast.VERSION of tier_crossing_runs (a run of stations on another tier only a
                            # deck crossing: True on every run of one tier at most TIER_CROSS_M long with one
                            # other, equal tier before and after it)
MIN_COVER = 0.6             # share of a part's stations with a height, or the part keeps the inference
DATUM_NEAR_M = 300.0        # m round a part's ends its source's ground roads give the datum offset
DATUM_NEAR_MIN = 5
DEM_ZOOM = 15
MEM_CELLS = 96
# A bridge measured under an elevated railway (RoadZ._rail_topped, earthfast raildeck.rs): the survey sees the tracks. Its
# measured line is left out where a railway above the ground lies within RAIL_TOP_REACH_M of RAIL_TOP_SHARE of it and it
# ends RAIL_TOP_STEP_M or more over the ground 10 to 30 m past a free end (no other bridge's end within RAIL_TOP_JOINT_M).
# Chicago's Lake Street under the "L" stood 6 m over its own street (GitHub #1785). A bridge the trains share with the
# cars (Manhattan's) comes down to its streets, so its heights are kept.
RAIL_TOP_REACH_M = 6.0
RAIL_TOP_SHARE = 0.5
RAIL_TOP_STEP_M = 4.0
RAIL_TOP_JOINT_M = 2.5
RAIL_TOP_CLASSES = ("standard_gauge", "narrow_gauge", "light_rail", "subway", "tram", "monorail")
# The elevated ground stretches (roads.lidar_gap_candidates / _lidar_gaps): measured in the decks' own lidar read, a
# stretch is elevated from the deck's end while its surface stays LIDAR_GAP_RISE_M or more over our DTM (the first
# station within LIDAR_GAP_END_TOL_M of the deck's measured end), LIDAR_GAP_MISS stations without passed over; kept when
# LIDAR_GAP_MIN_M or longer. gap_answers waits LIDAR_GAPS_WAIT_S at most for a cell's lidar (the rule meanwhile, for the
# whole session: the decision is kept in a session folder every process of the server reads, BNGE_ROADZ_SESSION).
LIDAR_GAP_RISE_M = 3.0
LIDAR_GAP_END_TOL_M = 1.5
LIDAR_GAP_MISS = 1
LIDAR_GAP_MIN_M = 8.0
HK_GAP_ROUNDS = 4           # times Hong Kong asks the pieces going on from the stretches found (_hk_gaps)
# Hong Kong's stretch goes on down to this far over the DTM, not LIDAR_GAP_RISE_M: a flyover's ramp there stands on
# walls with a road at grade either side, and the planner draws the ground piece going on from the stretch on fill:
# the roads beside a piece 3 m up were raised with it (share_corridors: 1.6 m at 22.37046 N 114.13449 E and at
# 22.24973 N 114.16882 E, lab 2026-11-15). A deck raises nothing beside it.
HK_GAP_RISE_M = 1.0
# The LiDAR index's answers for a box (hklidar.Sheets.index: the sheets meeting it) are asked this much wider and the
# last HK_INDEX_KEPT of a layer kept for the process (_hk_sheets_in): a cell's reads ask the same sheets again, its
# lines', its decks', each round of its stretches' and its approaches', 10-14 requests a cell of a host limited to
# 2 a second where the lines alone made 2. The index is the 2020 survey's: it does not change.
HK_INDEX_PAD_M = 500.0
# A bridge part whose own row stands HK_GAP_RISE_M over the DTM at under this share of its measured stations is no
# structure in the survey (built after the 2020 flight, or held as ground by the DTM): it has no row, and is left to
# the government's line and the inference as before. A deck was drawn along the floor of a 2020 building site, 22 m
# under the decks it meets: Hong Kong (22.30192 N 114.23322 E, lab 2026-11-16).
HK_DECK_MIN_SHARE = 0.25
HK_INDEX_KEPT = 8
LIDAR_GAPS_WAIT_S = float(os.environ.get("BNE_LIDAR_GAPS_WAIT", "8"))
# the sources a road build waits that long at most for a cell of, the inference for the rest of the run meanwhile
# (gap_answers). Hong Kong's read goes on where the lidar's stops (_read): its heights apply only once each sheet of the
# cell is kept, 167 MB in 62 s for a dense one (a cold place planned in 647 s, 115 s with it off; 2026-11-10), and the
# server's processes read each sheet once (hklidar)
DEFERRED = ("lidar", "hk")
# once a cell's lidar has missed LIDAR_GAPS_WAIT_S in this process (a slow connection, a busy source), the next cells
# wait this long at most: each call of a road tile's cells waited 8 s anew, 43 s of one cold Denver road tile's 132 s
# (2026-11-05); those left to the rule are faults (built again with their lidar on a later visit)
LIDAR_GAPS_SLOW_WAIT_S = 1.0
# Fast pre-cache's world builds (blockworker.prebuild_geo, its own road processes and the game paused) wait this long
# for a cell's lidar instead of dropping it: the area's own lidar steps read only the cells round its box, and a
# geotile's roads reach cells further out; dropping those made every geotile of a pre-cache fail without a sound reason
# (2026-11-08: 9 of 16 at Lower Manhattan on a slow connection, each read cut off after 8 s). Live play, and the slow
# pre-cache that shares the live road pool, keep LIDAR_GAPS_WAIT_S.
PRECACHE_LIDAR_WAIT_S = float(os.environ.get("BNGE_PRECACHE_LIDAR_WAIT", "900"))
GAP_NATIVE = 107            # earthfast.VERSION of lidar_gap_stretch
_LONG_WAIT = [0]            # precache_gaps_wait contexts open in this process (their long wait, not PREFETCHED_WAIT_S)


@contextlib.contextmanager
def precache_gaps_wait(seconds=None):
    """Wait as long as a fast pre-cache's geotile build can for its cells' lidar (blockworker.prebuild_geo): its own
    road processes, the game paused, no live tile waits on them. Restores the live values after."""
    global LIDAR_GAPS_WAIT_S, LIDAR_GAPS_SLOW_WAIT_S
    old = LIDAR_GAPS_WAIT_S, LIDAR_GAPS_SLOW_WAIT_S
    LIDAR_GAPS_WAIT_S = LIDAR_GAPS_SLOW_WAIT_S = float(PRECACHE_LIDAR_WAIT_S if seconds is None else seconds)
    _LONG_WAIT[0] += 1
    try:
        yield
    finally:
        _LONG_WAIT[0] -= 1
        LIDAR_GAPS_WAIT_S, LIDAR_GAPS_SLOW_WAIT_S = old


# The lidar off planning's critical path (2026-11-13; a cold Manhattan visit read 541 MB of 3DEP EPT nodes from inside
# planning before its graded first block, and left 53 of its 95 cells on the rule): in a server run (earthd sets
# PREFETCH_ENV before its workers start) the server's own process reads the cells' lidar ahead (RoadZ.prefetch: the
# place's road cells at the teleport, the cells along the player's path while driving, the cells a planning process
# asked for; nearest the player first, PREFETCH_CELLS at once, never stopped by a rule decision), and a planning process
# takes a cell's lidar only when it is on disk already: PREFETCHED_WAIT_S (0) instead of LIDAR_GAPS_WAIT_S, the rule
# meanwhile, decided for the run as before (gap_answers). A cell asked for and not on disk is asked of the server's
# process (a "want" file in the run's decisions folder, read by its prefetch). What was planned on the rule is planned
# again once the lidar is in, in the background (earthd.LateWork). BNE_LIDAR_PREFETCH=off: the waits as before.
PREFETCH_ENV = "BNGE_LIDAR_PREFETCH"
PREFETCH_ON = os.environ.get("BNE_LIDAR_PREFETCH", "on") != "off"
PREFETCHED_WAIT_S = float(os.environ.get("BNGE_LIDAR_PREFETCH_WAIT", "0"))
PREFETCH_CELLS = int(os.environ.get("BNGE_LIDAR_PREFETCH_CELLS", "4"))     # cells read at once (each: the node pool)
PREFETCH_POLL_S = 1.0       # s between the prefetch's looks at the cells the run's processes asked for
PREFETCH_FAR_M = 8000.0     # m: a queued cell this far from the player when its turn comes is dropped (teleported away)
# ... and a cell a planning process asked for (a want file): planning a cell near the player reads its neighbours'
# roads, and their candidates' deck ends lie in the cells beyond, 8-16 km out at Fells Point (z14 cells ~1.9 km). Those
# were dropped at PREFETCH_FAR_M, so they were never read, the rule stood for them on every visit, and no plan near
# their edge, nor any block or road tile built on one, was ever kept (a 16 GB Windows PC, the small tier with no late
# pool to read them: 0 blocks kept in four sessions, 2026-11-14)
PREFETCH_WANT_FAR_M = 24000.0
# A want lasts PREFETCH_WANT_KEEP_S after its last ask (a planning process asking again renews it) and
# PREFETCH_WANT_TRIES failed reads (the retries PREFETCH_RETRY_S x 1, 2, 4 ... apart); a 404 (netfetch.NotFound: no data
# there) ends it at once. An ended want is a queued cell like any other (dropped past PREFETCH_FAR_M): a cell 8-24 km out
# whose read keeps failing was read again every minute for as long as the player stayed within 24 km
PREFETCH_WANT_KEEP_S = 900.0
PREFETCH_WANT_TRIES = 3
PREFETCH_RETRY_S = 60.0     # s before a cell whose read failed is read again
SHORT_FIT_TTL_S = 20.0      # s a short lidar fit is taken again (its faults replayed) before it is measured anew: below
                            # PREFETCH_RETRY_S, so the prefetch's retry measures it again (tq187 final review #2)
WANT_DIR = "want"
_tl = threading.local()     # .prefetch: this thread reads for the prefetch (its reads never stop: _read)


def _not_found(e):
    """Is e (an error of a cell's read, or None) a host's 404 / 410 (netfetch.NotFound: no data there, final)?"""
    if e is None:
        return False
    import netfetch
    return isinstance(e, netfetch.NotFound)


def prefetched():
    """Does this process plan with the server's lidar prefetch (PREFETCH_ENV, set by earthd), i.e. take a cell's
    lidar only when it is on disk (gap_answers)? Not inside a pre-cache's long wait (precache_gaps_wait)."""
    return PREFETCH_ON and os.environ.get(PREFETCH_ENV) == "1" and not _LONG_WAIT[0]


# The approaches (the user, 2026-10-31: "use the lidar data to improve how ramps connect"): every drawn road going on
# from a measured deck end (the gap candidates) is measured too, from that end while its surface starts within
# APPROACH_END_TOL_M of the deck's measured end, up to where it is back on our DTM (APPROACH_REJOIN_M, two stations
# running); kept (a ground line, level 0) when it stands APPROACH_MIN_DEV_M or more off the DTM somewhere. The grader
# takes it for those roads' heights (Grader._obs: on lidar terrain too): an approach's embankment, narrower than a
# road, our DTM smooths away (abutments 2-4 m under their decks' measured ends at Springfield, Dallas, Houston,
# approachlidar.py), and the inferred ramp (a cosine at APPROACH_GRADE) ran 100 m and more where the real one falls in 30.
APPROACH_END_TOL_M = 1.0
APPROACH_REJOIN_M = 0.3
APPROACH_MIN_DEV_M = 0.5
APPROACH_SOURCES = ("lidar", "hk")      # (Hong Kong's on its DSM and DTM: RoadZ._hk_approaches)
APPROACH_BESIDE = ("hk",)               # (kept beside the source's own ground lines; on coarse terrain too)
# the least share of an approach's stations (to where it is back on the DTM) the DSM reader finds a surface at: the
# lidar's road points lie all along an embankment, the reader's surface does not. A road given a row of 4 measured
# stations in 20 is planned as a measured approach all the same, and was pinned to its deck's end 4 m over the deck
# with a 20 % ramp down, where the planner before left it on the ground: Hong Kong (22.24755 N 114.15572 E)
HK_APPROACH_MIN_SHARE = 0.5
# Hong Kong's approach is given only where our terrain (the game's) is the survey's at the approach's ground end, within
# this: the row's last height after the datum offset against our DEM there. Over reclaimed land our terrain is 0.0 and
# the survey's ground 3-4 m up: an approach that ended "on the ground" 16 m from the deck's end at 4.9 m left the
# planner no lift to ramp, and the road fell to 0 at 18 %, Hong Kong (22.31204 N 113.95722 E). Not given, the
# planner ramps the road down itself
HK_APPROACH_TERRAIN_M = 1.0
# Sources whose ground line gives a ground part no height where a line of another tier lies OTHER_TIER_NEARER_M or more
# nearer the station and its height is nearer our terrain under the station than the ground line's by over
# APPROACH_END_TOL_M: that one is the road's own (the government holds as a deck a road the map draws on the ground),
# the ground line a carriageway's beside it at another height. A street took the one 6-10 m beside it, 2.6 m over its
# own ground, and the ramp of the bridge after it was filled up to that, 6.9 m over the road beside: Hong Kong
# (22.27946 N 114.16113 E). (A ground line under or beside a deck's, the terrain's own height: kept.)
OTHER_TIER_NEARER = ("hk",)
OTHER_TIER_NEARER_M = 3.0
# The sources whose bridge parts have deck lines measured on the map's own lines too (Lines.own, as the lidar's
# decks are: RoadZ._decks): a part takes its own row alone (OWN_REACH_M off its line at most: another part's is
# another deck's, a viaduct's row 5 to 7 m beside a road 12 m under it was taken for the road's, Hong Kong
# (22.33168 N 114.14187 E)), joined with the government's deck lines into one surface (observed,
# roadzhk.one_surface): the government's heights where it has them, as before, the own row's where it has none.
OWN_ROWS = ("hk",)
OWN_REACH_M = 1.5
SESSION_ENV = xproc.RUN_ENV

class GapAnswers(dict):
    """RoadZ.gap_answers' {key: gaps or None}; short: the keys a short fit answered None (the rule for that call alone,
    not the session's: roads._lidar_answers keeps no _lidar_rule for them, tq456 C2a)."""
    short = frozenset()


class LidarDropped(Exception):
    """A cell's lidar read stopped: this run goes without it (RoadZ._read)."""


class _CellBuilt(Exception):
    """Another process built the whole cell while this one read its nodes (RoadZ._read): its file is taken."""


class _NoProduct(Exception):
    """No CDN answer for a cell whose lidar would have to be read (RoadZ._lidar's cdn_only)."""


def ept_parts_dir(root, key):
    """The folder of cell key's partial EPT node reads of this epoch (revisit.ISO_TAG) under a RoadZ dir root. A cell
    measured whole removes this folder only: the cell's other folders (a release before's interrupted measurement,
    another epoch's claims while that release measures the cell) are never deleted (tq557 Codex r8 P2-1)."""
    import revisit
    return os.path.join(root, "eptparts", str(key).replace("/", "_"), revisit.ISO_TAG)


def drop_ept_parts(root, key):
    """Cell key's partial node reads of this epoch removed (its whole file written: they have done their job), and the
    cell's folder too when nothing else is left in it."""
    import shutil
    d = ept_parts_dir(root, key)
    shutil.rmtree(d, ignore_errors=True)
    try:
        os.rmdir(os.path.dirname(d))    # (only when empty: another epoch's files keep it)
    except OSError:
        pass


# A node's read is claimed across the server's processes (xproc: a lock file beside its part file): the main process
# builds the place's cells ahead (Server.warm_place -> RoadZ.warm) while the block and road-tile processes ask for the
# same cells, and each downloaded and decoded every node until the cell's file was down. A node another process reads
# is left for last, then its part file waited for (PART_WAIT_S at most, then read here too). BNGE_LIDAR_CLAIMS=0 off.
PART_CLAIMS = os.environ.get("BNGE_LIDAR_CLAIMS", "1") != "0"
PART_WAIT_S = 20.0
ELSEWHERE = object()        # (_read's first pass: a node another process is reading)


def _await_part(lock, pp, wait_s=None):
    """(pp, False) once another process has written the node's part file pp; (None, True) when this process now holds
    its claim (released, or its holder gone: a dead process's claim taken over at once); (None, False) after wait_s
    (PART_WAIT_S). Whoever holds it is waited for, whatever its urgency (a holder is reading that node now), and a
    job's cancel check plays no part (as xproc.once's would: a teleport's abandoned block must not leave the cell to
    the rule for the session through its read's wait)."""
    end = time.monotonic() + (PART_WAIT_S if wait_s is None else wait_s)
    seen = token = None
    pid, recheck = None, 0.0
    try:
        while True:
            if os.path.exists(pp):
                return pp, False
            if xproc.take(lock):
                xproc._wait_clear()
                if os.path.exists(pp):              # (written just before its holder let go)
                    xproc.release(lock)
                    return pp, False
                return None, True
            loc = xproc.where(lock)                 # (in the local folder with xproc.local_locks on)
            try:
                st = os.stat(loc)
                now = (st.st_mtime_ns, st.st_size)
            except OSError:
                now = None
            if now is None:
                xproc._wait_clear()
            elif now[1] > 0 and now != seen:     # (a new holder: its pid read once, as xproc.once)
                seen = now
                h = xproc._holder(lock)
                token = xproc._token(lock)
                pid, recheck = (h[2] if h is not None else None), time.monotonic() + xproc.ALIVE_RECHECK_S
                if h is not None and not xproc.alive(h[2]) and xproc.break_dead(lock, token):
                    seen = None                         # (that holder's lock only; not broken now: the deadline below)
                    xproc._wait_clear()
                    continue
                if pid is not None:
                    xproc._wait_set(pid, loc)
                else:
                    xproc._wait_clear()
            elif seen is not None and now == seen and pid is not None and time.monotonic() >= recheck:
                recheck = time.monotonic() + xproc.ALIVE_RECHECK_S       # (one that died since: xproc.once's)
                if not xproc.alive(pid):
                    xproc._wait_clear()
                    if xproc.break_dead(lock, token):
                        seen = None
                        continue
            if time.monotonic() > end:
                return None, False
            time.sleep(xproc.POLL_S)
    finally:
        xproc._wait_clear()


_TOKEN = re.compile(r"[a-z0-9]+")
_REF = re.compile(r"^([a-z]{0,3})(\d{1,4})([a-z]?)$")


def _in(b, lat, lon):
    return b[0] <= lat <= b[2] and b[1] <= lon <= b[3]


def sources_at(lat, lon, lidar=None):
    """The sources that may know heights at (lat, lon): 'ign', 'nvdb', 'tlm' (TLM_ON), 'hk' (HK_ON), 'lidar' (bridges
    only; lidar: on, default LIDAR_ON)."""
    lidar = LIDAR_ON if lidar is None else lidar
    out = []
    if _in(FR_BOUNDS, lat, lon):
        out.append("ign")
    if _in(NO_BOUNDS, lat, lon):
        out.append("nvdb")
    if TLM_ON and _in(CH_BOUNDS, lat, lon) and (TLM_URL or TLM_DIR):
        out.insert(0, "tlm")    # (before "ign": its box reaches over Switzerland, where BD TOPO has nothing)
    if HK_ON and _in(HK_BOUNDS, lat, lon):
        out.append("hk")
    if lidar and (any(_in(b, lat, lon) for b in US_BOUNDS) or (DE_ON and dedom.service_at(lat, lon) is not None)):
        out.append("lidar")     # (in Germany: a state's open surface model instead of a point cloud, dedom.py)
    return out


def hk_tags(key):
    """The Hong Kong government data map cell key's road plans are made with, when its box meets HK_BOUNDS with
    CLIP_PAD_M to spare: HK_CELLS, its measured road heights (this source on), "hkdtm1", its terrain (hkdtm.py on)."""
    lon0, lat0, lon1, lat1 = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2])).bounds()
    pad = CLIP_PAD_M / 111320.0
    if not (lat0 - pad <= HK_BOUNDS[2] and HK_BOUNDS[0] <= lat1 + pad
            and lon0 - pad <= HK_BOUNDS[3] and HK_BOUNDS[1] <= lon1 + pad):
        return ()
    return ((HK_CELLS,) if ON and HK_ON else ()) + (("hkdtm1",) if hkdtm.ON else ())


def tlm_tags(key):
    """(TLM_CELLS,) when map cell key's road plans are made with Switzerland's measured heights (the "tlm" source on,
    the cell in CH_BOUNDS, its cut cells served, BNGE_ROADZ_TLM_URL, or in a folder, BNE_ROADZ_TLM_DIR), else (): the
    plans made there before, and the baked packs and shared decisions made without them, are not those (plancache).
    From the settings alone (no look at the disk): every process, whatever it has read or built, keys a cell alike."""
    if not (ON and TLM_ON):
        return ()
    k = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2]))
    lon0, lat0, lon1, lat1 = k.bounds()
    pad = CLIP_PAD_M / 111320.0     # (as hk_tags: a road part of the cell whose middle is in CH_BOUNDS reads "tlm")
    if not (lat0 - pad <= CH_BOUNDS[2] and CH_BOUNDS[0] <= lat1 + pad
            and lon0 - pad <= CH_BOUNDS[3] and CH_BOUNDS[1] <= lon1 + pad):
        return ()
    return (TLM_CELLS,) if (TLM_URL or TLM_DIR) else ()


def de_cell(key):
    """Can map cell key's plans read Germany's measured decks (dedom.py: the source on and a state's service box within
    one cell of the cell's box, so a road part of the cell reaching a cell measured there counts too)? No network.
    (The decision archives' slice of such a cell holds the build: decisions.slice_digest.)"""
    if not (ON and DE_ON):
        return False
    lon0, lat0, lon1, lat1 = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2])).bounds()
    dla, dlo = lat1 - lat0, lon1 - lon0
    return any(lat0 - dla <= b[2] and b[0] <= lat1 + dla and lon0 - dlo <= b[3] and b[1] <= lon1 + dlo
               for b in (s["box"] for s in dedom.SERVICES))


def hk_cell(key):
    """Are map cell key's road plans made with Hong Kong's measured heights or terrain (hk_tags)? They are then kept on
    this computer only: the HK government's terms allow redistribution, but with an indemnity and terms that may change
    without notice, so they never go into a world bundle (plancache: no .complete marker), a BeamMP share
    (mpshare.note_built) or a baked pack (made with both off)."""
    return bool(hk_tags(key))


def hk_folder():
    """The folder of this server's Hong Kong cells: HK_CELLS, "-nogaps" when they are built without the ground
    stretches (roads.LIDAR_GAPS_ON off), as the lidar's "lidar-nogaps" (RoadZ._path)."""
    import roads
    return HK_CELLS + ("" if roads.LIDAR_GAPS_ON else "-nogaps")


_HK_LINES = {}          # path -> (mtime, has lines) of the Hong Kong cells hk_credited_near looked at


def hk_credited_near(cache_dir, lat, lon, near_m):
    """Is a Hong Kong cell with lines kept on this computer within near_m of (lat, lon) (credits.feature_ids)? Disk
    only."""
    if not (ON and HK_ON and cache_dir and _in(HK_BOUNDS, lat, lon)):
        return False
    d = near_m / 111320.0
    k = max(0.05, dmath.cos(math.radians(lat)))
    for key in mapcells.cells_for_bbox(lat - d, lon - d / k, lat + d, lon + d / k):
        p = os.path.join(cache_dir, "roadz", f"v{VERSION}", hk_folder(), str(key) + ".npz")
        try:
            mt = os.stat(p).st_mtime
            got = _HK_LINES.get(p)
            if got is None or got[0] != mt:
                with np.load(p, allow_pickle=False) as z:
                    got = _HK_LINES[p] = (mt, len(z["off"]) > 1)
        except (OSError, ValueError, KeyError):
            continue
        if got[1]:
            return True
    return False


def _box_candidates(feats, key):
    """roads.lidar_gap_candidates of roads layer feats whose deck end (the line's first point) lies in cell key's box:
    the cell's own (RoadZ._gap_candidates)."""
    import roads
    lon0, lat0, lon1, lat1 = key.bounds()
    return [c for c in roads.lidar_gap_candidates(feats)
            if lon0 <= c[1][0, 0] < lon1 and lat0 <= c[1][0, 1] < lat1]


def _covered(feats):
    """The ids of the roads layer feats' roads the map has covered anywhere (is_covered: the DSM there is the cover, a
    noise enclosure's roof)."""
    t = feats.rules.get("flags")
    if t is None or not len(t.feature):
        return set()
    return {str(feats.ids[f]) for f, v in zip(t.feature.tolist(), t.value) if "is_covered" in str(v)}


_HK_MEMO_LOCK = threading.Lock()
# hk_chain_owners' cells and each neighbour's reach, by the cell (_bnge_cell: the cell, the layer, the map data's
# versions) beyond the layer object, as roads._FACTS_MEM: the map data's memory cache reloads the layers, and each
# reloaded copy made them again, 407 times for the 69 cells of a cold first visit at Kwun Tong, ~10 s each
# (2026-12-01). Not roads._cell_memo: that shares nothing of a layer on the lidar rule, and these do not read the lidar.
_HK_MEMO = OrderedDict()
HK_MEMO_KEPT = 1024         # entries (a few road ids or cell names each)
HK_CHAIN_FORMAT = 1         # hk_chain_owners' cells on disk (roads._facts_store): bump when what they are made of changes


def _hk_kept(feats, name, make, store=None):
    """make() of roads layer feats, kept on it and in _HK_MEMO by its cell (a stand-in's not: _bnge_fallback), and
    handed to store. make returns (value, whole): one made short (not whole, or this thread faulted while it ran) is
    kept nowhere."""
    st = feats.__dict__
    got = st.get(name)
    if got is not None:
        return got
    cid = st.get("_bnge_cell") if "_bnge_fallback" not in st else None
    mk = (cid, name) if cid is not None else None
    if mk is not None:
        with _HK_MEMO_LOCK:
            got = _HK_MEMO.get(mk)
            if got is not None:
                _HK_MEMO.move_to_end(mk)
        if got is not None:
            st[name] = got
            return got
    import revisit
    f0 = revisit.thread_faults()
    got, whole = make()
    if whole and revisit.thread_faults() == f0:
        st[name] = got
        if mk is not None:
            with _HK_MEMO_LOCK:
                _HK_MEMO[mk] = got
                while len(_HK_MEMO) > HK_MEMO_KEPT:
                    _HK_MEMO.popitem(last=False)
            if store is not None:
                store(got)
    return got


def _hk_reach(feats, key):
    """The ids of the roads cell key's Hong Kong rounds may find a stretch on (feats: its roads layer, with every road
    touching it): every round's candidates (_hk_rounds) from its own first ones on (_box_candidates), each one's whole
    line taken for a stretch (a real one ends there or before it). Pure in feats: kept by its cell (_hk_kept)."""
    def make():
        def whole(new):
            return [(c[0], tuple(float(v) for v in c[1][0]), tuple(float(v) for v in c[1][-1])) for c in new]
        asked, _got = _hk_rounds(feats, _box_candidates(feats, key), _covered(feats), whole)
        return frozenset(c[0] for a in asked[:-1] for c in a), True     # (asked[-1]: the approaches')
    return _hk_kept(feats, "_hk_reach", make)


def hk_chain_owners(feats):
    """The cells round roads layer feats' cell (mapdata's _bnge_neighbours) whose Hong Kong rounds may find a stretch
    on a road whose level ranges are made in feats' cell (its home cell, roads.HOME_RANGES_ON; every road of feats
    without): a stretch going on from a deck there over pieces in a row (_hk_rounds) may end on a piece at home here,
    where no bridge and no candidate leads to that cell (review of PR 1449). By _hk_reach, from the layers at hand (a
    cell without one has no roads to reach); every one when they could not be read (not kept, nor any made with a
    stand-in's). Kept by the cell (_hk_kept) and on disk with its facts (roads._facts_store, HK_CHAIN_FORMAT): the
    next visit's process has them without making its neighbours' reach (12 to 48 thread-s of each first warm plan of
    four places, 2026-12-02)."""
    import roads
    me = feats.__dict__.get("_bnge_cell")
    hook = feats.__dict__.get("_bnge_neighbours")
    if me is None or hook is None or not len(feats):
        return set()
    try:
        key = mapcells.CellKey(*(int(v) for v in str(me[0]).split("/")))
    except (TypeError, ValueError):     # (not a z/x/y cell: a test's name)
        return set()

    loaded = []

    def make():
        kept = roads._facts_load(feats, "hkchain", HK_CHAIN_FORMAT)
        try:
            if isinstance(kept, list):
                got = frozenset(mapcells.CellKey(*(int(v) for v in str(n).split("/"))) for n in kept)
                loaded.append(True)
                return got, True
        except (TypeError, ValueError):
            pass
        ids = feats.ids.tolist()
        mine = ({fid for fid, home in zip(ids, roads._home_cells(feats)) if home == me[0]} if roads.HOME_RANGES_ON
                else set(ids))
        want = {str(k): k for k in key.neighbours() if "hk" in sources_at(*k.center(), True)}
        if not mine or not want:
            return frozenset(), True
        try:
            layers = roads._near_layers(hook, set(want))
        except Exception as e:          # (asked: gap_answers' rule and fault while one is not in)
            log.debug("hk chain owners of %s: %s: %s", me[0], type(e).__name__, e)
            return frozenset(want.values()), False
        out, whole = set(), True
        for f in layers:
            name = (f.__dict__.get("_bnge_cell") or (None,))[0] if f is not None else None
            if name in want:
                whole = whole and "_bnge_fallback" not in f.__dict__
                if _hk_reach(f, want[name]) & mine:
                    out.add(want[name])
        return frozenset(out), whole

    def store(got):
        if not loaded:
            roads._facts_store(feats, "hkchain", HK_CHAIN_FORMAT, sorted(str(k) for k in got))
    return _hk_kept(feats, "_hk_chain_owners", make, store)


def _hk_rounds(feats, cands, covered, answer):
    """(asked, got) of a Hong Kong cell's rounds (RoadZ._hk_gaps): the candidates asked in each round, from cands
    (the cell's first) on, and the stretches answer(those candidates) gave in it [(fid, lon / lat from, lon / lat to,
    ...)], HK_GAP_ROUNDS rounds at most, each of the pieces going on from the stretches found (roads.
    lidar_gap_candidates of feats, the roads layer); after them in asked the candidates going on from them all (the
    approaches'). One that found nothing is asked again (a stretch found since may end at its start, at its height);
    none of covered (fids: the DSM there is the cover)."""
    import roads
    asked, got, found, seen = [], [], {}, set()
    for turn in range(HK_GAP_ROUNDS):
        new = [c for c in cands if c[0] not in covered and (c[0], float(c[1][0, 0]), float(c[1][0, 1])) not in seen]
        res = answer(new)
        asked.append(new)
        got.append(res)
        for fid, a, b, *_ in res:
            seen.add((fid, a[0], a[1]))
            found.setdefault(fid, []).append((a, b))
        if not res:
            break
        cands = roads.lidar_gap_candidates(feats, found)
        if turn == HK_GAP_ROUNDS - 1:
            break
    asked.append([c for c in cands if c[0] not in covered])
    return asked, got


def _hk_identity(key, parts, asked, got):
    """A Hong Kong cell's identity "BNHK1 <digest> <stretches per round>": the digest lidarz.inputs_digest of what its
    measuring took from the map, cell key's bridge parts (_bridge_parts, their levels as names) and every round's
    candidates (asked: _hk_rounds, each round's count as a name); the stretches per round (got) replay its rounds on
    a map later (RoadZ._hk_kept_ok)."""
    names = [f"level {lv!r}" for _r, _h, lv in parts] + [f"round {len(a)}" for a in asked]
    d = lidarz.inputs_digest(key, [(r, h) for r, h, _lv in parts], [c for a in asked for c in a], names)
    return f"BNHK1 {d.hex()} {','.join(str(len(g)) for g in got)}"


def _norm(text):
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return "" if t in ("none", "null", "nan") else t


def refs_of(text):
    """The road numbers in a name or ref ('A 75', 'E18', 'D41A' -> {'a75', 'e18', 'd41a'}): letters + digits."""
    toks = _TOKEN.findall(_norm(text))
    out, i = set(), 0
    while i < len(toks):
        t = toks[i]
        if t.isalpha() and len(t) <= 2 and i + 1 < len(toks) and toks[i + 1].isdigit():
            out.add(t + toks[i + 1])
            i += 2
            continue
        if _REF.match(t) and any(c.isdigit() for c in t):
            out.add(t)
        i += 1
    return out


def _digits(r):
    m = _REF.match(r)
    return m.group(2) if m else r


def name_ok(map_name, src_name, src_ref):
    """May a map road named map_name be the source's road (src_name, src_ref)? Only a contradiction says no: both have
    road numbers and none agrees (on its digits: 'E 18' and 'E18', 'R4' and '4'), or both have names that share no
    word of 4 letters or more. Pure."""
    m = _norm(map_name)
    if not m:
        return True
    mr, sr = refs_of(m), refs_of(src_ref) | refs_of(src_name)
    if mr and sr and not ({_digits(r) for r in mr} & {_digits(r) for r in sr}):
        return False
    s = _norm(src_name)
    if s:
        mw = {t for t in _TOKEN.findall(m) if len(t) >= 4}
        sw = {t for t in _TOKEN.findall(s) if len(t) >= 4}
        if mw and sw and not (mw & sw):
            return False
    return True


class SurveyDataError(ValueError):
    """A survey's arrays do not fit each other (a damaged or cut file, a source's malformed answer): its lines are
    not used, and read again from the source (a ValueError, as the callers of Lines.load expect)."""


def _count(v):
    """A WFS count member as an int, or None (absent, WFS 2.0's "unknown", not an integer)."""
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def wfs_page(d, start, count):
    """(features, numberMatched or None) of one Geoplateforme WFS GetFeature page (GeoJSON) asked at STARTINDEX start
    with COUNT count, or SurveyDataError when it is not a whole feature page: not a FeatureCollection with a features
    list (RFC 7946 3.3), an exception or error member, numberReturned (when given) not its features' count, or fewer
    features than numberMatched (when an integer) leaves from start: max(0, min(count, numberMatched - start)) (a page
    asked past the end is empty and valid: the service's own answer, captured 2026-12-10, tests/fixtures/
    ign_wfs_pages.json). The caller checks numberMatched stays the same across a cell's pages. Its failure is not a
    FetchError (no netfetch fault): the reader's handler counts it (roadz lines(), bdtopo load()); tq457."""
    if not isinstance(d, dict) or d.get("type") != "FeatureCollection":
        raise SurveyDataError("WFS: not a FeatureCollection")
    feats = d.get("features")
    if not isinstance(feats, list):
        raise SurveyDataError("WFS: no features list")
    if any(k in d for k in ("exception", "exceptions", "error")):
        raise SurveyDataError("WFS: an exception answer")
    if "numberReturned" in d and _count(d["numberReturned"]) != len(feats):
        raise SurveyDataError(f"WFS: numberReturned {d['numberReturned']!r}, {len(feats)} features")
    nm = _count(d.get("numberMatched"))
    if nm is not None and len(feats) != max(0, min(int(count), nm - int(start))):
        raise SurveyDataError(f"WFS: {len(feats)} features at {start} of {nm} matched (COUNT {count})")
    return feats, nm


def wfs_matched(prev, nm, read):
    """numberMatched of a cell's pages so far (prev: the earlier pages', None while none gave an integer; nm: this
    page's; read: the cell's features so far, this page's included), or SurveyDataError: once a total is known every
    later page must give the same integer (none, or another one: the data changed between them, or a page of another
    answer; without it an empty page would end the read short of the total), and a total is never below the features
    already read (Codex tq457 rv1)."""
    if prev is not None and nm != prev:
        raise SurveyDataError(f"WFS: numberMatched {nm!r} after {prev}")
    if nm is not None and nm < read:
        raise SurveyDataError(f"WFS: numberMatched {nm} below the {read} features read")
    return nm


def wfs_done(nm, read):
    """A cell's read ends (its last page short): SurveyDataError when a total is known and the features read are not
    it (nothing saved; tq457)."""
    if nm is not None and read != nm:
        raise SurveyDataError(f"WFS: the pages ended at {read} features of {nm} matched")


class Lines:
    """3D road lines of one cell and source: lonlat (n, 2) and z (n,) (m; NaN: none) of every vertex, off (L + 1,) the
    lines' vertex ranges, level (L,) int8 (>0 bridge, 0 ground, <0 tunnel), ref / name (L,) text, corrected: the
    heights already on our DEM's datum (the lidar decks)."""

    def __init__(self, lonlat, z, off, level, ref, name, corrected=False):
        self.lonlat = np.asarray(lonlat, np.float64).reshape(-1, 2)
        if not (np.isfinite(self.lonlat).all() and (np.abs(self.lonlat) <= [180.0, 90.0]).all()):
            # Reject old/corrupt cached geometry too: lines() will fetch it again through the validated parser.
            raise ValueError("road survey coordinates must be finite longitude/latitude")
        self.z = np.asarray(z, np.float64).ravel().copy()
        self.z[~np.isfinite(self.z)] = np.nan
        self.off = np.asarray(off, np.int64).ravel()
        self.level = np.asarray(level, np.int8).ravel()
        self.ref = np.asarray(ref, dtype=str).ravel() if len(ref) else np.zeros(0, "U1")
        self.name = np.asarray(name, dtype=str).ravel() if len(name) else np.zeros(0, "U1")
        self.corrected = bool(corrected)
        # (checked where they come in: arrays that do not fit each other raised a ValueError or IndexError deep in
        # observed() / _segments (np.repeat of negative counts, an index past the vertices), caught there as "the
        # DEM's rather than no grading": a fallback that looked complete)
        n, lines = len(self.lonlat), len(self.off) - 1
        if len(self.z) != n:
            raise SurveyDataError(f"road survey: {len(self.z)} heights for {n} vertices")
        if lines < 0 or self.off[0] != 0 or self.off[-1] != n or (np.diff(self.off) < 0).any():
            raise SurveyDataError("road survey: the lines' vertex ranges do not cover its vertices in order")
        if len(self.level) != lines or len(self.ref) not in (0, lines) or len(self.name) not in (0, lines):
            raise SurveyDataError(f"road survey: {lines} lines with {len(self.level)} levels, {len(self.ref)} refs, "
                                  f"{len(self.name)} names")

    @classmethod
    def build(cls, rows, corrected=False):
        """From [(lonlat (k, 2), z (k,), level, ref, name)]."""
        rows = [r for r in rows if len(r[0]) >= 2]
        if not rows:
            return cls(np.zeros((0, 2)), np.zeros(0), [0], [], [], [], corrected)
        off = np.r_[0, np.cumsum([len(r[0]) for r in rows])]
        return cls(np.concatenate([np.asarray(r[0], np.float64)[:, :2] for r in rows]),
                   np.concatenate([np.asarray(r[1], np.float64) for r in rows]), off,
                   [int(r[2]) for r in rows], [str(r[3] or "") for r in rows], [str(r[4] or "") for r in rows],
                   corrected)

    def __len__(self):
        return len(self.off) - 1

    def save(self, path):
        """The lines to path (one file, replaced whole). A cell the CDN's product gave carries its identity inside
        it (array "lidarz": lidarz.identity_bytes), a Hong Kong cell its own (array "hkid": RoadZ._hk_kept_ok), so no
        eviction can part the heights from what they must be checked against (Codex review of 866ebb97: a file of its
        own beside them could be evicted alone)."""
        import staging
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = staging.tmp_for(path)
        extra = {}
        ident = getattr(self, "lidarz", None)
        if ident is not None:
            extra["lidarz"] = np.frombuffer(lidarz.identity_bytes(ident), np.uint8)
        hkid = getattr(self, "hkid", None)
        if hkid is not None:            # (a Hong Kong cell's: RoadZ._hk_kept_ok)
            extra["hkid"] = np.frombuffer(hkid.encode("ascii"), np.uint8)
        for attr, pre in (("approaches", "appr"), ("own", "own")):
            ln = getattr(self, attr, None)
            if ln is not None and len(ln):      # (Hong Kong's approaches, own rows: inside the file, as the identity)
                extra.update({pre + "_lonlat": ln.lonlat, pre + "_z": ln.z, pre + "_off": ln.off})
        with open(tmp, "wb") as fh:
            np.savez_compressed(fh, lonlat=self.lonlat, z=self.z, off=self.off, level=self.level, ref=self.ref,
                                name=self.name, corrected=np.array(self.corrected), **extra)
        staging.replace_cached(tmp, path)

    @classmethod
    def load(cls, path):
        with np.load(path, allow_pickle=False) as d:
            return cls.from_arrays(d)

    @classmethod
    def from_arrays(cls, d):
        """Same validation and optional identities for NPZ and native CIP arrays."""
        names = getattr(d, "files", d)
        got = cls(d["lonlat"], d["z"], d["off"], d["level"], d["ref"], d["name"], bool(d["corrected"]))
        if "lidarz" in names:     # (a CDN cell: its identity, lidarz.kept_ok)
            got.lidarz = lidarz.identity_of(d["lidarz"].tobytes())
        if "hkid" in names:       # (a Hong Kong cell: its identity, RoadZ._hk_kept_ok)
            got.hkid = d["hkid"].tobytes().decode("ascii", "replace")
        for attr, pre, level in (("approaches", "appr", 0), ("own", "own", 1)):
            if pre + "_off" in names:
                n = len(d[pre + "_off"]) - 1
                setattr(got, attr, cls(d[pre + "_lonlat"], d[pre + "_z"], d[pre + "_off"],
                                       np.full(n, level, np.int8), [""] * n, [""] * n))
        return got


# ---- the vector sources ----------------------------------------------------------------------------------------

def _mapping(value):
    return value if isinstance(value, dict) else {}


def _survey_runs(vertices, lat_first=False):
    """Finite geographic runs, split at bad XY rather than drawing a new segment across missing geometry.
    A missing/bad Z keeps its vertex with NaN: the profile cleaner handles height gaps separately."""
    run = []
    for vertex in vertices:
        try:
            if not isinstance(vertex, (list, tuple)) or len(vertex) < 2:
                raise ValueError("missing coordinate")
            lon, lat = float(vertex[1 if lat_first else 0]), float(vertex[0 if lat_first else 1])
            if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
                raise ValueError("invalid coordinate")
        except (TypeError, ValueError, OverflowError):
            if len(run) >= 2:
                yield np.asarray(run, np.float64)
            run = []
            continue
        try:
            z = float(vertex[2]) if len(vertex) > 2 else math.nan
        except (TypeError, ValueError, OverflowError):
            z = math.nan
        run.append((lon, lat, z if math.isfinite(z) else math.nan))
    if len(run) >= 2:
        yield np.asarray(run, np.float64)


def parse_ign(features):
    """[(lonlat, z, level, ref, name)] of BD TOPO troncon_de_route GeoJSON features (CRS:84, xyz). Fictitious
    (fictif) links have no surveyed heights: left out; Z -1000 (none) is NaN."""
    rows = []
    for f in features or ():
        f = _mapping(f)
        p = _mapping(f.get("properties"))
        if p.get("fictif") in (True, "true", "1", 1):
            continue
        g = _mapping(f.get("geometry"))
        coords = g.get("coordinates")
        coords = coords if isinstance(coords, (list, tuple)) else []
        lines = [coords] if g.get("type") == "LineString" else (
            coords if g.get("type") == "MultiLineString" else [])
        try:
            pos = int(str(p.get("position_par_rapport_au_sol") or "0").strip())
        except ValueError:
            pos = 0
        lvl = 1 if pos > 0 else (-1 if pos < 0 else 0)
        for ln in lines:
            if not isinstance(ln, (list, tuple)):
                continue
            for a in _survey_runs(ln):
                a[a[:, 2] <= -999.0, 2] = np.nan
                rows.append((a[:, :2], a[:, 2], lvl, p.get("cpx_numero") or "", p.get("nom_collaboratif_gauche") or ""))
    return rows


_WKT = re.compile(r"\s*LINESTRING\s*Z?\s*\(([^()]*)\)\s*", re.I)


def parse_nvdb(objects):
    """[(lonlat, z, level, ref, name)] of NVDB v4 segmented road links (srid 4326: WKT in lat lon z order)."""
    rows = []
    for o in objects or ():
        o = _mapping(o)
        g = _mapping(o.get("geometri"))
        wkt = g.get("wkt")
        m = _WKT.fullmatch(wkt) if isinstance(wkt, str) else None
        if not m:
            continue
        med = str(g.get("medium") or o.get("medium") or "T").upper()
        lvl = 1 if med == "L" else (-1 if med in ("U", "B") else 0)
        vs = _mapping(_mapping(o.get("vegsystemreferanse")).get("vegsystem"))
        ref = f"{vs.get('vegkategori', '')}{vs.get('nummer', '')}" if vs.get("nummer") is not None else ""
        for a in _survey_runs((tri.split() for tri in m.group(1).split(",")), lat_first=True):
            rows.append((a[:, :2], a[:, 2], lvl, ref, ""))
    return rows


# ---- the US lidar ------------------------------------------------------------------------------------------------

def merc_xy(lat, lon):
    lat = np.clip(np.asarray(lat, np.float64), -85.0, 85.0)
    return (np.radians(np.asarray(lon, np.float64)) * EPT_R,
            dnp.log(dnp.tan(np.pi / 4 + np.radians(lat) / 2)) * EPT_R)


def merc_ll(x, y):
    return (np.degrees(2 * dnp.arctan(dnp.exp(np.asarray(y, np.float64) / EPT_R)) - np.pi / 2),
            np.degrees(np.asarray(x, np.float64) / EPT_R))


def _in_ring(lon, lat, ring):
    c = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[i - 1]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            c = not c
    return c


_index = None
_index_lock = threading.Lock()


def lidar_datasets(lat, lon):
    """The 3DEP datasets covering (lat, lon), the newest first (then by name): [name]."""
    global _index
    with _index_lock:
        if _index is None:
            try:
                with gzip.open(LIDAR_INDEX_PATH, "rt", encoding="utf-8") as fh:
                    _index = json.load(fh)["datasets"]
            except Exception as e:
                log.warning("3DEP index %s: %s", LIDAR_INDEX_PATH, e)
                _index = []
    hits = [d for d in _index if d["b"][0] <= lon <= d["b"][2] and d["b"][1] <= lat <= d["b"][3]
            and any(_in_ring(lon, lat, r) for r in d["p"])]
    hits.sort(key=lambda d: (-int(d["y"]), d["n"]))
    return [d["n"] for d in hits]


def resample_line(xy, step):
    """(points (m, 2), arc (m,)) every ~step m along polyline xy, ending on both ends."""
    xy = np.asarray(xy, np.float64)[:, :2]
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    if len(xy) < 2 or s[-1] <= 0:
        return xy[:1], np.zeros(min(1, len(xy)))
    m = max(1, int(math.ceil(s[-1] / step - 1e-9))) + 1
    t = np.linspace(0.0, s[-1], m)
    return np.stack([dnp.interp(t, s, xy[:, 0]), dnp.interp(t, s, xy[:, 1])], 1), t


def datum_fit(z_src, z_dem):
    """(scale, offset) bringing a source's heights onto our DEM's (z_dem ~ z_src * scale - offset): scale 1, or 0.3048
    for a dataset in feet; offset the median difference. None when the spread (median absolute deviation) is over
    DATUM_MAX_MAD_M or there are too few points. Pure."""
    z_src, z_dem = np.asarray(z_src, np.float64), np.asarray(z_dem, np.float64)
    ok = np.isfinite(z_src) & np.isfinite(z_dem)
    if ok.sum() < DATUM_MIN_PTS:
        return None
    best = None
    for scale in (1.0, 0.3048):
        d = z_src[ok] * scale - z_dem[ok]
        off = float(np.median(d))
        mad = float(np.median(np.abs(d - off)))
        if best is None or mad < best[2]:
            best = (scale, off, mad)
    return None if best[2] > DATUM_MAX_MAD_M else best[:2]


class Ept:
    """One 3DEP dataset's Entwine Point Tiles: its ept.json and hierarchy (kept on disk: they do not change), node
    reads (not kept: the decks made from them are)."""

    def __init__(self, name, fetch_json):
        self.name = name
        self._json = fetch_json
        self.meta = fetch_json(f"{name}/ept.json")
        b = self.meta["bounds"]
        self.x0, self.y0, self.z0 = b[0], b[1], b[2]
        self.w = b[3] - b[0]
        srs = self.meta.get("srs") or {}
        if str(srs.get("horizontal", "")) != "3857":
            raise ValueError(f"{name}: srs {srs.get('horizontal')}")
        self.hier = {}
        self._files = set()
        self._lock = threading.Lock()
        self._load("0-0-0-0")

    def _load(self, key):
        with self._lock:
            if key in self._files:
                return
        h = self._json(f"{self.name}/ept-hierarchy/{key}.json")
        with self._lock:
            self._files.add(key)
            self.hier.update(h)

    def box(self, key):
        d, x, y, _z = map(int, key.split("-"))
        w = self.w / 2 ** d
        return self.x0 + x * w, self.y0 + y * w, self.x0 + (x + 1) * w, self.y0 + (y + 1) * w

    def nodes(self, boxes, depth):
        """Keys of the nodes of `depth` (all their Z) whose XY overlaps any of boxes [(x0, y0, x1, y1)], sorted."""
        out, todo = set(), ["0-0-0-0"]
        while todo:
            k = todo.pop()
            c = self.hier.get(k)
            if c is None:
                continue
            if c == -1:
                self._load(k)
                c = self.hier.get(k, 0)
                if c == -1:
                    continue
            b = self.box(k)
            if not any(b[0] <= q[2] and q[0] <= b[2] and b[1] <= q[3] and q[1] <= b[3] for q in boxes):
                continue
            d, x, y, z = map(int, k.split("-"))
            if d == depth:
                if c > 0:
                    out.add(k)
                continue
            for dx in (0, 1):
                for dy in (0, 1):
                    for dz in (0, 1):
                        todo.append(f"{d + 1}-{2 * x + dx}-{2 * y + dy}-{2 * z + dz}")
        return sorted(out, key=lambda k: tuple(map(int, k.split("-"))))

    def depth_at(self, x, y):
        """The first depth whose nodes at (x, y) (all Z) hold LIDAR_DENSITY points a m2 (LIDAR_MAX_DEPTH at most)."""
        for d in range(6, LIDAR_MAX_DEPTH + 1):
            w = self.w / 2 ** d
            keys = self.nodes([(x, y, x, y)], d)
            n = 0
            for k in keys:
                c = self.hier.get(k, 0)
                n += c if c > 0 else 0
            if n / (w * w) >= LIDAR_DENSITY:
                return d
        return LIDAR_MAX_DEPTH


_ASK = object()          # (an argument not given)

# What a cell's heights are measured along (RoadZ._measured: its bridge parts and gap candidates on the measuring
# layer) is kept on disk with the cells' facts, by the cell, the map data's versions and the rules it is made by: a kept
# file is checked against it in every process (lidarz.kept_ok, _hk_kept_ok), and each decoded the measuring layer of the
# cell and of those round it for that. MEASURED_FORMAT: bump when _bridge_parts or _box_candidates make other values.
MEASURED_FORMAT = 1
# A kept Hong Kong cell's yes (RoadZ._hk_kept_ok), kept beside it: bump when _hk_rounds, _hk_identity or _covered give
# other values.
HK_KEPT_FORMAT = 1
MEASURED_KEPT = 128         # cells' kept in memory too (a few KB each)


def _measured_pack(parts, cands):
    """The blobs of _measured_unpack."""
    rings = [np.asarray(r, np.float64)[:, :2] for r, _h, _l in parts] + [np.asarray(c[1], np.float64)[:, :2] for c in cands]
    head = {"n": [len(r) for r in rings], "parts": [[float(h), float(v)] for _r, h, v in parts],
            "cands": [[str(c[0]), float(c[2])] for c in cands]}
    return {"measured.json": json.dumps(head).encode("utf-8"),
            "lonlat.f8": (np.concatenate(rings) if rings else np.zeros((0, 2))).astype("<f8").tobytes()}


def _measured_unpack(blobs):
    """(parts, cands) of _measured_pack's blobs, bit for bit (json gives a float64 back as it was). Raises on others."""
    head = json.loads(blobs["measured.json"])
    n, parts, cands = head["n"], head["parts"], head["cands"]
    pts = np.frombuffer(blobs["lonlat.f8"], "<f8").reshape(-1, 2).astype(np.float64)
    if len(n) != len(parts) + len(cands) or sum(n) != len(pts):
        raise ValueError("measured inputs: lengths")
    rings = [r.copy() for r in np.split(pts, np.cumsum(n)[:-1])] if n else []
    return ([(r, h, v) for r, (h, v) in zip(rings, parts)],
            [(f, r, h) for r, (f, h) in zip(rings[len(parts):], cands)])


class RoadZ:
    """The heights the sources know, per cell (see the module docstring). md: the server's MapData (its fetcher, its
    road cells and its DEM)."""

    def __init__(self, cache_dir, fetcher, md=None):
        self.dir = os.path.join(cache_dir, "roadz", f"v{VERSION}") if cache_dir else None
        self.fetcher = fetcher
        self.md = md
        self._mem = OrderedDict()           # (source, cell) -> Lines
        self._measured_mem = OrderedDict()  # _measured's key -> (parts, cands)
        self._enu = OrderedDict()           # (frame, source, cell) -> segment arrays
        self._off = {}                      # (source, cell) -> the cell's datum offset (None: none)
        self.lidar_in = None                # cell -> None: told of each cell the prefetch has read (latework)
        self._dropped = set()               # cells this run goes without the lidar of: their reads stop (_read)
        self._names = {}                    # (source, cell, map name) -> name_ok per line
        self._ept = {}                      # dataset name -> Ept
        self._lock = threading.Lock()
        self._cell_locks = {}
        self.sheets = hklidar.at(cache_dir, fetcher)     # (Hong Kong's LiDAR sheets: the terrain reads them too)
        dedom.configure(cache_dir, fetcher)             # (Germany's deck shards: their manifest pinned in the cache)
        self._hk_index = {}     # layer -> [(box, the index's rows)] the last asked (_hk_sheets_in)
        self.stats = {"cells": 0, "requests": 0, "bytes": 0, "seconds": 0.0}     # (built here, not read from disk)
        self._raw = OrderedDict()           # (dataset, node) -> its .laz bytes (_node_bytes; RAW_NODES_MB kept)
        self._raw_bytes = 0
        self._raw_flight = {}               # (dataset, node) -> threading.Event of the read under way
        self._pool = None                   # the node reads' FIFO pool (_node_pool)
        self.enabled = ON                   # (the probes measure with it on whatever BNE_ROADZ says)
        self.lidar = LIDAR_ON

    # ---- cells ----
    def lidar_sources(self, key):
        """The DEFERRED sources (a LiDAR: the US's, Hong Kong's) this cell's road heights read. No network."""
        if not self.enabled or self.fetcher is None:
            return []
        la, lo = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2])).center()
        return [s for s in sources_at(la, lo, self.lidar) if s in DEFERRED]

    def lidar_wanted(self, key):
        """Do this cell's road heights read a LiDAR (gap_answers)? No network."""
        return bool(self.lidar_sources(key))

    def lidar_on_disk(self, key):
        """Is this cell's LiDAR kept on disk already, including in a local CIP record?"""
        k = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2]))
        return all(p and self._available(s, k, p, materialize=True)
                   for p, s in ((self._path(s, k, network=False), s) for s in self.lidar_sources(k)))

    @staticmethod
    def _section_source(path):
        # Includes the gap mode and any regional source identity in _path.
        return os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(path))))

    def _reader(self):
        import cip
        return self.md.cip if hasattr(self.md, "cip") else cip.any_reader()

    def _available(self, src, key, path, materialize=False, fetch=False):
        """A direct read still needs both sections. Local probes must see
        eviction even when the reader has already cached the section list."""
        if os.path.isfile(path):
            return True
        import cip
        if not cip.DIRECT:
            return materialize and self._cip_fill(src, key, path)
        import revisit
        if revisit.endpoint_session():
            return False
        reader = self._reader()
        if reader is None:
            return False
        name = "z:" + self._section_source(path)
        if fetch:
            names = reader.names(key)
            return bool(names and name in names and (src not in ("lidar", "hk") or name + ".gaps" in names))
        arch = reader.opened()
        return (arch is not None and arch.cached((key.z, key.x, key.y)) and reader.has_section(key, name)
                and (src not in ("lidar", "hk") or reader.has_section(key, name + ".gaps")))

    def _cip_fill(self, src, key, p):
        """Cell key's answer file of source src written from its CIP cell (cip.py: the builder's own measurement of
        the same inputs, the same arrays), when CIP is on and the build has it. True when written."""
        import cip
        r = cip.any_reader()
        if r is None or not p:
            return False
        got = cip.roadz_files(r, self._section_source(p), key)
        if got is None:
            return False
        npz, gaps = got
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if gaps is not None:            # (the gaps first: lines() reads them beside the lines)
            tmp = f"{p}.gaps.json.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as fh:
                fh.write(gaps)
            os.replace(tmp, p + ".gaps.json")
        tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as fh:
            fh.write(npz)
        os.replace(tmp, p)
        if jobtrace.ON:     # (BNGE_JOBTRACE: this cell's file is CIP's, in its "lidar" record)
            jobtrace.lz_note(cip=True)
        return True

    def lidar_root(self):
        """The answer-file root keyed by the DEM used for lidar datum fitting."""
        if not self.dir:
            return None
        import dem
        # (fitted on the live endpoint's heights: kept apart, and per start, dem.provenance_id)
        return os.path.join(self.dir, dem.provenance_id())

    def lidar_files(self):
        """The folder of the lidar sources' answer files (their source folders under it), or None: lidar_root's."""
        root = self.lidar_root()
        if not root:
            return None
        # (measured along the roads' bridge ranges and widths, the decision archive's answers among them with it on:
        # kept under the revisit namespace, a folder past the DEM's, so an archive-on run's cell is never read by an
        # archive-off run nor the other way. The source's folder name stays the last but two (_cip_fill reads it).
        # tq557 iso-A, Codex r4 P1-2. tq557 iso-F: a release before kept answers measured along the archive's bridge
        # ranges under () too: every namespace's files under the salt's folder (revisit.ISO_TAG), never read again)
        import revisit
        root = os.path.join(root, revisit.ISO_TAG)
        ns = revisit.namespace()
        if ns:
            root = os.path.join(root, "ns-" + "-".join(str(v) for v in ns))
        return root

    def _path(self, src, key, network=True):
        """The cell's answer file of source src (None: not kept). A German cell's measured decks (dedom.py, through the
        "lidar" source) are kept under their build's folder (dedom.identity). Lidar measurements also include the
        elevation identity used for the datum fit. network false: None until the dedecks manifest is decided."""
        import roads
        root = self.lidar_files() if src == "lidar" else self.dir
        if src == "lidar" and DE_ON:
            la, lo = key.center()
            if dedom.service_at(la, lo) is not None:
                ident = dedom.identity(network)
                if ident is None:
                    return None
                src = "dedecks-" + ident + ("" if roads.LIDAR_GAPS_ON else "-nogaps")
        if src == "lidar" and not roads.LIDAR_GAPS_ON:
            src = "lidar-nogaps"            # (built without the ground stretches: not the cells with them)
        if src == "hk":
            src = hk_folder()               # (built without the ground stretches: not the cells with them)
        elif src == "tlm":
            if TLM_DIR:
                return None                 # (BNE_ROADZ_TLM_DIR: read from that folder every run, never kept here,
                                            # so a cut finished, redone or replaced is what is read next)
            src = TLM_CELLS
        return os.path.join(root, src, str(key.z), str(key.x), f"{key.y}.npz") if root else None

    def lines(self, src, key, cdn_only=False):
        """The cell's Lines of source src (fetched and kept on disk the first time), or None when it could not be
        had (offline, a failed fetch: asked again next time). cdn_only: the lidar's from disk or the CDN's product
        only (lidarz.py), Hong Kong's from disk only, None (no fault) when it would have to be read."""
        key = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2]))
        mk = (src, str(key))
        with self._lock:
            got = self._mem.get(mk)
            if got is not None:
                self._mem.move_to_end(mk)
                return got
            lock = self._cell_locks.setdefault(mk, threading.Lock())
        with lock:
            with self._lock:
                got = self._mem.get(mk)
            if got is not None:
                return got
            if jobtrace.ON and src == "lidar":      # (BNGE_JOBTRACE: this cell's "lidar" record, at each exit below)
                jobtrace.lz_begin(key)
            p = self._path(src, key)
            import cip
            direct = None
            stored = p and os.path.isfile(p)
            if p and not stored:
                if cip.DIRECT:
                    direct = cip.roadz_sections(self._reader(), self._section_source(p), key)
                else:
                    stored = self._cip_fill(src, key, p)
            if stored or direct is not None:
                try:
                    got = Lines.load(p) if stored else Lines.from_arrays(direct[0])
                    if direct is not None and jobtrace.ON:
                        jobtrace.lz_note(cip=True)
                    if src in ("lidar", "hk"):
                        if stored:
                            with open(p + ".gaps.json", encoding="utf-8") as fh:
                                gaps = json.load(fh)
                        else:
                            gaps = json.loads(direct[1])
                        got.gaps = [(str(f), tuple(a), tuple(b)) for f, a, b in gaps]
                        # (a cell the CDN's product gave (its identity inside the file, Lines.load): taken again
                        # only while this server's map, DEM and lkey still make the builder's measurement, else made
                        # anew; Codex reviews of 206afb6f and 866ebb97. Hong Kong's the same way, on the inputs its
                        # measuring took from the map, _hk_kept_ok; review of PR 1449)
                        stale = None
                        if getattr(got, "lidarz", None) is not None and not lidarz.kept_ok(self, key, got):
                            stale = "a CDN cell no longer this server's measurement"
                        elif src == "hk" and not self._hk_kept_ok(key, got):
                            stale = "a Hong Kong cell measured on other inputs than this server's map gives"
                        if stale:
                            if stored:
                                for q in (p + ".gaps.json", p):
                                    try:
                                        os.remove(q)
                                    except OSError:
                                        pass
                            if prefetched() and not getattr(_tl, "prefetch", False):
                                # (a planning process of a server run reads no point clouds and measures no Hong
                                # Kong cell, gap_answers: the CDN, else None and the rule, the server's prefetch
                                # measuring it meanwhile)
                                cdn_only = True
                                self._want(src, key)
                            raise ValueError(stale)
                    # (used: the download cache's eviction takes a file's mtime for its last use when this server's
                    # own process did not read it, and these are read in the workers; a cell read on every visit was
                    # as old as its download, among the first evicted when the disk ran short of its reserve, and
                    # the next visit read its ~5 MB again and planned on the rule meanwhile: Windows PC, 2026-11-14)
                    if stored:
                        import cache as cachemod
                        cachemod.touch_once(p)
                        if src in ("lidar", "hk"):
                            cachemod.touch_once(p + ".gaps.json")
                except Exception as e:
                    log.debug("roadz read %s: %s", p, e)
                    got = None
                    if jobtrace.ON:     # (BNGE_JOBTRACE: why the kept file was not taken: gaps_absent, kept_refused)
                        jobtrace.lz_note(disk=jobtrace.lz_fault(e))
            short = False
            if got is None and src == "lidar":
                got = self._short_fit(mk)
                if got is not None:
                    if jobtrace.ON:
                        jobtrace.lz_end(src, key, "short_fit", got, cdn_only)
                    return got
            if got is None:
                t0 = time.monotonic()
                import revisit
                f0 = (revisit.thread_faults(), revisit.thread_lidar_faults())
                try:
                    try:
                        if src == "lidar":
                            got = self._lidar(key, cdn_only=True) if cdn_only else self._lidar(key)
                        elif src == "hk" and cdn_only:
                            raise _NoProduct(str(key))      # (from disk only: measured by the server's prefetch)
                        else:
                            got = {"ign": self._ign, "nvdb": self._nvdb, "tlm": self._tlm, "hk": self._hk}[src](key)
                    except _CellBuilt:      # (another process's: read as any cell on disk, not written again)
                        got = Lines.load(p)
                        with open(p + ".gaps.json", encoding="utf-8") as fh:
                            got.gaps = [(str(f), tuple(a), tuple(b)) for f, a, b in json.load(fh)]
                        p = None
                        if jobtrace.ON:
                            jobtrace.lz_note(src="came")
                except _NoProduct:
                    if jobtrace.ON:
                        jobtrace.lz_end(src, key, "no_product", None, cdn_only)
                    return None             # (left to the server's prefetch: gap_answers)
                except Exception as e:      # (a FetchError is a revisit fault already)
                    log.debug("roadz %s %s: %s: %s", src, key, type(e).__name__, e)
                    _tl.failed = e          # (the prefetch's: a 404 ends a want, _pf_loop)
                    import revisit
                    revisit.fault()
                    if jobtrace.ON:
                        jobtrace.lz_end(src, key, "error", None, cdn_only, jobtrace.lz_fault(e))
                    return None
                if got is None:
                    if jobtrace.ON:
                        jobtrace.lz_end(src, key, "none", None, cdn_only)
                    return None
                with self._lock:
                    self.stats["cells"] += 1
                    self.stats["seconds"] += time.monotonic() - t0
                # (a measurement whose datum fit read short heights, a stand-in for a failed elevation tile (its faults
                # in this thread, dem._replay): this build's alone, neither kept on disk nor in memory, so a complete
                # plan never takes it; tq187 review #3)
                f1 = (revisit.thread_faults(), revisit.thread_lidar_faults())
                short = src == "lidar" and f1 != f0
                if short:
                    p = None
                if p:
                    try:
                        if src in ("lidar", "hk"):
                            import staging
                            os.makedirs(os.path.dirname(p), exist_ok=True)
                            tmp = staging.tmp_for(p + ".gaps.json")
                            with open(tmp, "w", encoding="utf-8") as fh:
                                json.dump([[f, list(a), list(b)] for f, a, b in getattr(got, "gaps", [])], fh)
                            staging.replace_cached(tmp, p + ".gaps.json")
                        got.save(p)
                        if src == "lidar":      # (the cell whole on disk: its partial node reads have done their job)
                            drop_ept_parts(self.dir, key)
                    except Exception as e:
                        log.debug("roadz write %s: %s", p, e)
            if short:
                # (marked: another thread's reader, gap_answers' build threads, takes it for no answer, and _segments
                # does not memoise its heights; round 2 #3)
                got.short = True
                with self._lock:    # (taken again for SHORT_FIT_TTL_S, its faults replayed: _short_fit)
                    memo = self.__dict__.setdefault("_shortfits", OrderedDict())
                    memo[mk] = (got, f1[0] - f0[0], f1[1] - f0[1], time.monotonic())
                    memo.move_to_end(mk)
                    while len(memo) > MEM_CELLS:
                        memo.popitem(last=False)
                if jobtrace.ON:
                    jobtrace.lz_end(src, key, None, got, cdn_only)
                return got
            with self._lock:
                self.__dict__.get("_shortfits", {}).pop(mk, None)
                self._mem[mk] = got
                while len(self._mem) > MEM_CELLS:
                    self._mem.popitem(last=False)
            if jobtrace.ON:
                jobtrace.lz_end(src, key, None, got, cdn_only)
            return got

    def _short_fit(self, mk):
        """The short fit of mk measured less than SHORT_FIT_TTL_S ago, its faults replayed in this thread (a short fit
        is kept nowhere, so each gap_answers / observed call measured the cell again: point clouds and DEM reads for a
        fit that comes out short again while the elevation tile is down; as seacarve._replay), else None."""
        with self._lock:
            memo = self.__dict__.get("_shortfits")
            hit = memo.get(mk) if memo else None
            if hit is not None and time.monotonic() - hit[3] >= SHORT_FIT_TTL_S:
                memo.pop(mk, None)
                hit = None
        if hit is None:
            return None
        import revisit
        if hit[1]:
            revisit.fault(here=True)
        if hit[2]:
            revisit.fault(lidar=True)
        return hit[0]

    def _fetch(self, url, headers=None, lane=None, retry_fault=None):
        # (retry_fault: netfetch's, passed only when set: the IGN WFS lane's "final", its pages checked, wfs_page)
        kw = {"retry_fault": retry_fault} if retry_fault else {}
        res = self.fetcher.get(url, kind="demand", headers=headers, lane=lane, **kw)
        with self._lock:
            self.stats["requests"] += 1
            self.stats["bytes"] += len(res.body)
        return res.body

    def _node_bytes(self, name, k):
        """Node k's .laz of dataset name: read once in this process while RAW_NODES_MB of them are kept. Neighbouring
        cells' boxes share nodes (~7 % of a fresh place's node reads were a node this process had read for another
        cell, 2026-11-11); two cells asking at once wait for the one read."""
        key = (name, k)
        while True:
            with self._lock:
                got = self._raw.get(key)
                if got is not None:
                    self._raw.move_to_end(key)
                    self.stats["shared"] = self.stats.get("shared", 0) + 1
                    return got
                ev = self._raw_flight.get(key)
                if ev is None:
                    ev = self._raw_flight[key] = threading.Event()
                    break
            ev.wait(60.0)
            with self._lock:
                if key not in self._raw and self._raw_flight.get(key) is ev:
                    return self._fetch(f"{EPT_BASE}{name}/ept-data/{k}.laz")    # (the reader hangs: our own read)
        try:
            body = self._fetch(f"{EPT_BASE}{name}/ept-data/{k}.laz")
            with self._lock:
                self._raw[key] = body
                self._raw_bytes += len(body)
                while self._raw_bytes > RAW_NODES_MB * 1e6 and len(self._raw) > 1:
                    _, old = self._raw.popitem(last=False)
                    self._raw_bytes -= len(old)
            return body
        finally:
            with self._lock:
                self._raw_flight.pop(key, None)
            ev.set()

    def _node_pool(self):
        """The process's pool of node reads (LIDAR_FETCH_THREADS), first asked first read: each cell's read had a pool
        of its own and the cells' reads went side by side through the host's slots, every cell of a block finishing
        at the end; in turn, the first asked has its points first."""
        with self._lock:
            if self._pool is None:
                from runtimeprofiler import ThreadPoolExecutor
                self._pool = ThreadPoolExecutor(LIDAR_FETCH_THREADS, thread_name_prefix="roadz-ept")
            return self._pool

    def warm(self, keys, where=None):
        """Fetch / build the sources' cells of keys (in that order) in the background, so the road processes find them
        on disk (earthd.Server.warm_place): the prefetch (PREFETCH_ON: nearest the player first, where(key) -> m) or a
        thread of its own. Returns at once."""
        if not self.enabled or self.fetcher is None or not keys:
            return
        if PREFETCH_ON:
            self.prefetch(keys, where)
            return

        def run():
            for k in keys:
                la, lo = k.center()
                for src in sources_at(la, lo, self.lidar):
                    try:
                        self.lines(src, k)
                    except Exception as e:      # (the road processes ask again)
                        log.debug("roadz warm %s %s: %s", src, k, e)
        threading.Thread(target=run, name="roadz-warm", daemon=True).start()

    # ---- the lidar prefetch (the server's own process: PREFETCH_ON) ----
    def _pf(self):
        with self._lock:
            st = self.__dict__.get("_pf_state")
            if st is None:
                st = self._pf_state = {"queue": {}, "seq": 0, "where": None, "done": {}, "failed": {}, "threads": 0,
                                       "busy": set(), "cv": threading.Condition(), "polled": 0.0,
                                       "t0": None, "last": None, "n": 0, "logged": True,
                                       "wanted": {}}    # (cell -> [last ask, failed reads]: asked by planning)
            return st

    def prefetch(self, keys, where=None):
        """Queue cells keys' road heights (every source at each: the lidar's first of all) to be read in the
        background, PREFETCH_CELLS at once, a prefetch's reads never stopped (_read); where(key) -> m from the player
        (the server's latest focus, kept for the next calls too): the nearest queued cell is read first, one past
        PREFETCH_FAR_M dropped (one a planning process asked for: past PREFETCH_WANT_FAR_M); without one, the newest
        call's cells first in their order. Returns at once."""
        if not self.enabled or self.fetcher is None:
            return
        st = self._pf()
        with st["cv"]:
            if where is not None:
                st["where"] = where
            st["seq"] -= 1000000    # (a newer call's cells before an older one's when there is no where)
            added = 0
            for i, k in enumerate(keys):
                k = mapcells.CellKey(int(k[0]), int(k[1]), int(k[2]))
                if k in st["done"] or k in st["busy"]:
                    continue
                if k not in st["queue"]:
                    added += 1
                st["queue"][k] = min(st["queue"].get(k, float("inf")), st["seq"] + i)
            if not added:
                return
            if st["t0"] is None:
                st["t0"] = time.monotonic()
            st["logged"] = False
            want = min(PREFETCH_CELLS, max(1, len(st["queue"])))
            while st["threads"] < want:
                st["threads"] += 1
                threading.Thread(target=self._pf_loop, name="roadz-prefetch", daemon=True).start()
            st["cv"].notify_all()

    def prefetch_state(self, key):
        """The prefetch's state of cell key: "done" (read: on disk, or nothing to read), "failed" (tried, failed),
        "queued", "busy" or None (never asked for). No network."""
        st = self._pf()
        k = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2]))
        with st["cv"]:
            if k in st["done"]:
                return "done"
            if k in st["busy"]:
                return "busy"
            if k in st["failed"]:       # (queued again for a later try: its builds do without it meanwhile)
                return "failed"
            if k in st["queue"]:
                return "queued"
        return None

    def _pf_wants(self, st):
        """The cells the run's processes asked for (want files: gap_answers), queued (under st's lock)."""
        now = time.monotonic()
        if now - st["polled"] < PREFETCH_POLL_S:
            return
        st["polled"] = now
        d = self._session_dir()
        if not d:
            return
        d = os.path.join(d, WANT_DIR)
        try:
            names = os.listdir(d)
        except OSError:
            return
        for name in names:
            try:
                os.remove(os.path.join(d, name))
                _src, z, x, y = name.split("_")
                k = mapcells.CellKey(int(z), int(x), int(y))
            except (OSError, ValueError):
                continue
            if k not in st["done"]:
                st["wanted"][k] = [now, 0]  # (dropped only past PREFETCH_WANT_FAR_M: _pf_next; asked again: renewed)
                if k not in st["busy"]:
                    st["queue"].setdefault(k, st["seq"])
                st["logged"] = False
                if st["t0"] is None:
                    st["t0"] = now

    def _pf_next(self, st):
        """The next cell to read (under st's lock), or None: the nearest the player (st["where"]), else the first."""
        where = st["where"]
        best, bd = None, None
        now = time.monotonic()
        for k, seq in list(st["queue"].items()):
            w = st["wanted"].get(k)
            if w is not None and now - w[0] > PREFETCH_WANT_KEEP_S:
                del st["wanted"][k]         # (asked for long ago and not since: a cell like the rest)
                w = None
            f = st["failed"].get(k)
            if f is not None and now - f < PREFETCH_RETRY_S * (2 ** max(0, w[1] - 1) if w is not None else 1):
                continue
            d = seq
            if where is not None:
                try:
                    d = float(where(k))
                except Exception:
                    d = float("inf")
                if d > (PREFETCH_WANT_FAR_M if w is not None else PREFETCH_FAR_M):
                    del st["queue"][k]      # (the player is far from it now: asked again when near)
                    st["wanted"].pop(k, None)
                    st["failed"].pop(k, None)   # (not queued for a later try any more: prefetch_state)
                    continue
            if bd is None or (d, str(k)) < bd:
                best, bd = k, (d, str(k))
        if best is not None:
            del st["queue"][best]       # (still wanted while read, and when queued again after a failed read)
        return best

    def _pf_loop(self):
        st = self._pf()
        _tl.prefetch = True
        while True:
            with st["cv"]:
                k = None
                while k is None:
                    self._pf_wants(st)
                    k = self._pf_next(st)
                    if k is None:
                        if (not st["busy"] and not st["logged"] and st["t0"] is not None
                                and st.get("logged_n") != len(st["done"]) + len(st["failed"])):
                            st["logged"] = True
                            st["logged_n"] = len(st["done"]) + len(st["failed"])
                            log.info("lidar prefetch: %d cells read, %d failed, last %.1f s after the first was asked "
                                     "for (%d requests, %.1f MB)", len(st["done"]), len(st["failed"]),
                                     (st["last"] or st["t0"]) - st["t0"], self.stats["requests"],
                                     self.stats["bytes"] / 1e6)
                        st["cv"].wait(PREFETCH_POLL_S)
                st["busy"].add(k)
            ok, missing = self._pf_read(k)
            with st["cv"]:
                st["busy"].discard(k)
                st["last"] = time.monotonic()
                w = st["wanted"].get(k)
                if ok:
                    st["done"][k] = st["last"]
                    st["failed"].pop(k, None)
                    st["wanted"].pop(k, None)
                else:
                    if w is not None:
                        w[1] += 1
                        if missing or w[1] >= PREFETCH_WANT_TRIES:
                            del st["wanted"][k]     # (a 404, or tried enough: the want ends)
                    st["failed"][k] = st["last"]
                    st["queue"].setdefault(k, st["seq"])    # (again once PREFETCH_RETRY_S is past)
            if ok and self.lidar_in is not None:
                try:
                    self.lidar_in(k)        # (latework.LateWork.lidar_in: what was built without it starts over)
                except Exception as e:
                    log.debug("roadz prefetch %s: its late work: %s: %s", k, type(e).__name__, e)

    def _pf_read(self, k):
        """The prefetch's read of cell k's sources: (ok, missing: a 404, the want ends)."""
        ok, missing = True, False
        try:
            la, lo = k.center()
            for src in sources_at(la, lo, self.lidar):
                _tl.failed = None
                ln = self.lines(src, k)
                if ln is None or getattr(ln, "short", False):
                    # (a short fit, read on a stand-in for a failed elevation tile, is kept nowhere: a failure,
                    # measured again after PREFETCH_RETRY_S, never the cell done; tq187 final review #1)
                    ok = False
                    missing = missing or _not_found(getattr(_tl, "failed", None))
        except Exception as e:      # (asked again after PREFETCH_RETRY_S, or by the planning processes)
            log.debug("roadz prefetch %s: %s: %s", k, type(e).__name__, e)
            ok = False
            missing = missing or _not_found(e)
        return ok, missing

    def _want(self, src, key):
        """Ask the server's prefetch for cell key's src (a want file in the run's decisions folder: _pf_wants)."""
        d = self._session_dir()
        if not d:
            return
        p = os.path.join(d, WANT_DIR, f"{src}_{key.z}_{key.x}_{key.y}")
        try:
            if not os.path.exists(p):
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "wb"):
                    pass
        except OSError:
            pass

    def _get_json(self, url, headers=None, lane=None, retry_fault=None):
        return json.loads(self._fetch(url, headers, lane, retry_fault).decode("utf-8"))

    def _ign(self, key):
        lon0, lat0, lon1, lat1 = key.bounds()
        rows = []
        nm, read = None, 0
        props = "geometrie,position_par_rapport_au_sol,cpx_numero,nom_collaboratif_gauche,fictif"
        for page in range(WFS_PAGES):
            url = (f"{WFS_URL}?SERVICE=WFS&VERSION=2.0.0&REQUEST=GetFeature&TYPENAMES=BDTOPO_V3:troncon_de_route"
                   f"&PROPERTYNAME={props}&BBOX={lon0:.6f},{lat0:.6f},{lon1:.6f},{lat1:.6f},CRS:84&SRSNAME=CRS:84"
                   f"&OUTPUTFORMAT=application/json&COUNT={WFS_PAGE}&STARTINDEX={page * WFS_PAGE}&SORTBY=cleabs")
            # (a retry that answers counts for nothing; a failed request, or a page that is not a whole one
            # (wfs_page: SurveyDataError), fails the cell: none of it saved, the build short; tq457)
            if jobtrace.ON:     # (BNGE_JOBTRACE, tq449: this page's attempts, errors, seconds, outcome: "roadz_wfs")
                d = jobtrace.wfs_get(lambda u, lane: self._get_json(u, lane=lane, retry_fault="final"), url,
                                     WFS_LANE, key, page, WFS_PAGES, WFS_PAGE, getattr(_tl, "prefetch", False))
            else:
                d = self._get_json(url, lane=WFS_LANE, retry_fault="final")
            feats, got = wfs_page(d, page * WFS_PAGE, WFS_PAGE)
            read += len(feats)
            nm = wfs_matched(nm, got, read)
            rows += parse_ign(feats)
            if len(feats) < WFS_PAGE:
                wfs_done(nm, read)
                break
        return Lines.build(rows)

    def _tlm(self, key):
        """Switzerland's cell, cut from swissTLM3D beforehand (tools/build_swisstlm.py): from BNE_ROADZ_TLM_DIR, or
        BNGE_ROADZ_TLM_URL; none there (no file, a 404): the cell has no roads; neither set: left to the inference, no
        fault (sources_at offers the source only with one of them)."""
        if TLM_DIR:
            path = os.path.join(TLM_DIR, str(key.z), str(key.x), f"{key.y}.npz")
            return Lines.load(path) if os.path.exists(path) else Lines.build([])
        if not TLM_URL:
            raise _NoProduct()
        import io
        import netfetch
        try:
            body = self._fetch(f"{TLM_URL}/{key.z}/{key.x}/{key.y}.npz")
        except netfetch.NotFound:
            return Lines.build([])
        return Lines.load(io.BytesIO(body))

    def _nvdb(self, key):
        lon0, lat0, lon1, lat1 = key.bounds()
        rows, start = [], None
        for _ in range(NVDB_PAGES):
            url = (f"{NVDB_URL}?kartutsnitt={lon0:.6f},{lat0:.6f},{lon1:.6f},{lat1:.6f}&srid=4326"
                   f"&trafikantgruppe=K&antall={NVDB_PAGE}" + (f"&start={start}" if start else ""))
            d = self._get_json(url, headers=NVDB_HEADERS)
            objs = d.get("objekter") or []
            rows += parse_nvdb(objs)
            nxt = ((d.get("metadata") or {}).get("neste") or {}).get("start")
            if len(objs) < NVDB_PAGE or not nxt or nxt == start:
                break
            start = nxt
        return Lines.build(rows)

    def _hk(self, key):
        lon0, lat0, lon1, lat1 = key.bounds()
        k = 1.0 / max(0.05, dmath.cos(math.radians((lat0 + lat1) / 2)))
        plat = CLIP_PAD_M / 111320.0
        plon = plat * k
        # (the lines a little further out too: a higher deck there hides a lower one in the box)
        qlat = (CLIP_PAD_M + roadzhk.OCCLUDE_M) / 111320.0
        env = f"{lon0 - qlat * k:.6f},{lat0 - qlat:.6f},{lon1 + qlat * k:.6f},{lat1 + qlat:.6f}"
        fields = "OBJECTID,ELEVATION,ROUTE_NUM,STREET_ENAME"
        lines = roadzhk.parse_td(hklidar.arcgis(self._get_json, HK_TD_URL, {
            "where": "1=1", "geometry": env, "geometryType": "esriGeometryEnvelope", "inSR": 4326,
            "spatialRel": "esriSpatialRelIntersects", "outSR": 4326, "outFields": fields, "orderByFields": "OBJECTID",
            "maxAllowableOffset": f"{HK_LINE_TOL_DEG:.9f}"}))

        def inside(ll):
            return ((ll[:, 0] >= lon0 - plon) & (ll[:, 0] <= lon1 + plon)
                    & (ll[:, 1] >= lat0 - plat) & (ll[:, 1] <= lat1 + plat))
        runs = roadzhk.stations(lines, inside)
        more, gaps, appr, decks, hkid = self._hk_gaps(key)
        got = Lines.build(roadzhk.rows(lines, runs, self._hk_reader("dtm"), self._hk_reader("dsm")))
        got.gaps, got.hkid = gaps, hkid
        got.approaches = Lines.build(appr)
        got.own = Lines.build(decks + more)     # (the map's own lines: the bridge parts', the stretches')
        return got

    def _hk_gaps(self, key):
        """(rows, gaps, approaches, decks, identity): the cell's elevated ground stretches [(fid, lon / lat from, lon /
        lat to)], their measured lines (Lines.build rows, decks), the measured approaches going on from the decks' and
        stretches' ends (Lines.build rows, ground: _hk_approaches), the bridge parts' measured lines (rows, decks:
        _hk_own_rows) and the identity of what the measuring took from the map (_hk_identity), as the lidar's
        (_stretches, _approaches, _decks): a drawn road's
        ground piece going on from a deck's end (_gap_candidates) is elevated from that end while the DSM's surface
        along it (roadzhk._deck_heights, the decks' own read) goes on from the deck's measured end HK_GAP_RISE_M or
        more over the DTM, by the lidar's kernel and its other limits. A piece shorter than LIDAR_GAP_MIN_M counts
        when all of it is. The pieces going on from a stretch's end are asked the same way, HK_GAP_ROUNDS times at
        most (an elevated junction is untagged pieces in a row; a stretch longer than the reach: _hk_rounds). None on
        a road the map has covered anywhere (is_covered: the DSM there is its cover, a noise enclosure's roof)."""
        dtm, dsm = self._hk_reader("dtm"), self._hk_reader("dsm")
        parts, cands, feats, covered = self._hk_map(key)
        decks = self._hk_decks(parts, dsm, dtm)
        if not cands:
            return [], [], [], self._hk_own_rows(decks), _hk_identity(key, parts, [], [])
        fast.require(GAP_NATIVE, "roadz hk gaps")
        ends = self._hk_deck_ends(decks, cands)
        bridges = [(d[1], d[6]) for d in decks]
        rows = []

        def answer(new):
            got = self._hk_stretches(new, ends, bridges, dtm, dsm)
            rows.extend(g[4] for g in got)
            ends.extend(g[3] for g in got)
            return got
        asked, got = _hk_rounds(feats, cands, covered, answer)
        gaps = [(fid, a, b) for res in got for fid, a, b, _end, _row in res]
        # (asked[-1]: the ground pieces going on from every deck's and stretch's end, the last round's too)
        return rows, gaps, self._hk_approaches(asked[-1], ends, bridges, dtm, dsm), self._hk_own_rows(decks), \
            _hk_identity(key, parts, asked, got)

    def _hk_map(self, key):
        """(parts, cands, feats, covered): what cell key's Hong Kong measuring takes from the map (_hk_gaps), its
        bridge parts (_bridge_parts), first candidates (_gap_candidates), roads layer and the ids of the roads it has
        covered anywhere (is_covered); none of them without a map, no layer without candidates."""
        if not hasattr(self.md, "cell"):
            return [], [], None, set()
        parts, cands = self._bridge_parts(key), self._gap_candidates(key)
        if not cands:
            return parts, cands, None, set()
        feats = self._measured_roads(key)
        return parts, cands, feats, _covered(feats)

    def _hk_kept_ok(self, key, lines):
        """May Hong Kong cell key kept on disk (lines as loaded, its stretches .gaps and identity .hkid) stand now? Its
        rounds replayed on this server's map with the stretches kept (_hk_rounds) give its identity: the bridge parts
        and every round's candidates its measuring took are still the map's, as lidarz.kept_ok's inputs digest. Never
        raises."""
        if getattr(lines, "hkid", None) is None:
            return False
        try:
            magic, _digest, counts = lines.hkid.split(" ")
            if magic != "BNHK1":
                return False
            rounds, at = [], 0
            for n in (int(v) for v in counts.split(",") if v):
                rounds.append(lines.gaps[at:at + n])
                at += n
            if at != len(lines.gaps):
                return False
            # (the rounds go through the measuring layer itself: a yes is kept as _measured's answer is, for this
            # identity and these stretches)
            import revisit
            import roads
            mine = self._measured_key(key)
            vk = revisit.format_key("cellfacts", roads.FACTS_FORMAT, "hkkept", HK_KEPT_FORMAT, HK_GAP_ROUNDS, mine[1], lines.hkid,
                                    repr(lines.gaps)) if mine is not None else None
            if vk is not None and revisit.load(revisit.CACHE_DIR, "cellfacts", vk) is not None:
                return True
            faults = (revisit.thread_faults(), revisit.thread_lidar_faults())
            parts, cands, feats, covered = self._hk_map(key)
            asked, got = [], []
            if cands:
                kept = iter(rounds)
                asked, got = _hk_rounds(feats, cands, covered, lambda new: next(kept, []))
            ok = _hk_identity(key, parts, asked, got) == lines.hkid
            if ok and vk is not None and feats is not None and roads.measured_final(feats, mine[0]) \
                    and faults == (revisit.thread_faults(), revisit.thread_lidar_faults()) and self._measured_key(key) == mine:
                revisit.store(revisit.CACHE_DIR, "cellfacts", vk, {"kept.json": b"true"})
            return ok
        except Exception as e:
            log.info("roadz: kept Hong Kong cell %s: %s: %s", key, type(e).__name__, e)
            return False

    def _hk_decks(self, parts, dsm, dtm):
        """[(lon / lat ring, its HK1980 Grid xy, stations (n, 2), their s, the DSM's surface z along them
        (roadzhk._deck_heights), the map's level, half width)] of the cell's bridge parts (parts: _bridge_parts), each
        measured along its own line as the lidar's decks are (_decks), on the DSM pixels that are not a bridge's that
        may stand over the part (roadzhk.hidden_pixels; a join is the ends within 2 LIDAR_STEP_M). No height where
        such a bridge's line runs over the part's (roadzhk.stacked), none where the surface found is not the one across
        the part's width (roadzhk.across, OWN_TOL_M: the ground at the edge of a hole in the survey, a barrier beside
        the road), and none at all for a part that is no structure in the survey (HK_DECK_MIN_SHARE). One read of the
        DTM, two of the DSM for them all."""
        runs, halves = [], []
        for ring, half, level in parts:
            x, y = hkdtm.grid(ring[:, 1], ring[:, 0])
            xy = np.stack([x, y], 1)
            pts, s = resample_line(xy, LIDAR_STEP_M)
            if len(pts) >= 2:
                runs.append((ring, xy, pts, s, level))
                halves.append(half)
        if not runs:
            return []
        allp = np.vstack([r[2] for r in runs])
        ground = np.split(np.asarray(dtm(np.ascontiguousarray(allp[:, 0]), np.ascontiguousarray(allp[:, 1])), np.float64),
                          np.cumsum([len(r[2]) for r in runs])[:-1])
        parts, lines = [(xy, pts, level) for _ring, xy, pts, _s, level in runs], [r[2] for r in runs]
        under = roadzhk.stacked(parts, 2.0 * LIDAR_STEP_M)
        theirs = roadzhk.hidden_pixels(parts, halves, 2.0 * LIDAR_STEP_M)
        out = []
        for (ring, xy, pts, s, level), half, z, mid, hide, g in zip(runs, halves,
                                                                    roadzhk._deck_heights(lines, dsm, theirs),
                                                                    roadzhk.across(lines, halves, dsm, theirs), under,
                                                                    ground):
            z = np.where(hide | ~(np.abs(z - mid) <= roadzhk.OWN_TOL_M), np.nan, z)
            known = np.isfinite(z) & np.isfinite(g)
            if known.any() and float((z[known] - g[known] >= HK_GAP_RISE_M).mean()) < HK_DECK_MIN_SHARE:
                z = np.full(len(z), np.nan)
            out.append((ring, xy, pts, s, z, level, half))
        return out

    def _hk_own_rows(self, decks):
        """Lines.build rows (level 1) of the bridge parts measured on their own lines (_hk_decks)."""
        rows = []
        for ring, xy, _pts, s, z, _level, _half in decks:
            arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            rows.append((np.stack([dnp.interp(s, arc, ring[:, 0]), dnp.interp(s, arc, ring[:, 1])], 1), z, 1, "", ""))
        return rows

    def _hk_deck_ends(self, decks, cands):
        """[(x, y, z)] (HK1980 Grid, the DSM's datum): the measured ends of the cell's bridge parts (_hk_decks) that end
        within 2 LIDAR_STEP_M of a candidate's start, as the lidar's (_decks)."""
        clon, clat = np.array([c[1][0, 0] for c in cands]), np.array([c[1][0, 1] for c in cands])
        cx, cy = hkdtm.grid(clat, clon)
        ends = []
        for _ring, _xy, pts, s, z, _level, _half in decks:
            if min(dnp.hypot(cx - pts[0, 0], cy - pts[0, 1]).min(),
                   dnp.hypot(cx - pts[-1, 0], cy - pts[-1, 1]).min()) > 2.0 * LIDAR_STEP_M:
                continue
            ok = np.flatnonzero(np.isfinite(z))
            if not len(ok):
                continue
            for at, far in ((ok[0], s[ok[0]]), (ok[-1], s[-1] - s[ok[-1]])):
                if far <= LIDAR_STEP_M:             # (measured right at its end: where a stretch must go on from)
                    ends.append((float(pts[at, 0]), float(pts[at, 1]), float(z[at])))
        return ends

    def _hk_profiles(self, cands, ends, bridges, dtm, dsm):
        """[(fid, lon / lat line, its HK1980 Grid xy, stations (n, 2), their s, the DSM's surface z along them
        (roadzhk._deck_heights), the DTM g under them, the heights of the measured ends within 2 LIDAR_STEP_M of its
        start)] of the candidates cands that start at a measured end (ends [(x, y, z)]), read as the bridge parts'
        own rows are (_hk_decks): not on the pixels of a bridge of bridges [(HK1980 Grid xy, half width)] it is not
        joined with (roadzhk.hidden_by_bridges: a road under a viaduct, a service road 4 m from a ramp, read the
        deck's surface: a 3 m wide road on open ground held 3 m up for 55 m, Hong Kong (22.27508 N 114.17521 E); a
        72 m stretch at a viaduct's height over the road under it, Hong Kong (22.33451 N 114.10796 E)), and no
        height where it stands over the surface across the candidate's own width (roadzhk.across, OWN_TOL_M: a
        ramp beside a narrow road), not where it stands under it: a median 6 to 9 m over a deck's own surface at two
        stations lost a 75 m ramp's stretch, Hong Kong (22.24685 N 114.15551 E). One read of each surface for them
        all."""
        de = np.asarray(ends, np.float64).reshape(-1, 3)
        runs, halves = [], []
        for fid, ring, half in cands:
            ring = np.asarray(ring, np.float64)[:, :2]
            x, y = hkdtm.grid(ring[:, 1], ring[:, 0])
            xy = np.stack([x, y], 1)
            near = de[dnp.hypot(de[:, 0] - xy[0, 0], de[:, 1] - xy[0, 1]) <= 2.0 * LIDAR_STEP_M, 2]
            pts, s = resample_line(xy, LIDAR_STEP_M)
            if len(near) and len(pts) >= 2:
                runs.append((fid, ring, xy, pts, s, near))
                halves.append(half)
        if not runs:
            return []
        allp = np.vstack([r[3] for r in runs])
        ground = np.split(np.asarray(dtm(allp[:, 0], allp[:, 1]), np.float64),
                          np.cumsum([len(r[3]) for r in runs])[:-1])
        lines = [r[3] for r in runs]
        theirs = roadzhk.hidden_by_bridges(lines, bridges, 2.0 * LIDAR_STEP_M)
        return [(fid, ring, xy, pts, s, np.where(z - mid <= roadzhk.OWN_TOL_M, z, np.nan), g, near)
                for (fid, ring, xy, pts, s, near), z, mid, g
                in zip(runs, roadzhk._deck_heights(lines, dsm, theirs), roadzhk.across(lines, halves, dsm, theirs),
                       ground)]

    def _hk_stretches(self, cands, ends, bridges, dtm, dsm):
        """[(fid, lon / lat from, lon / lat to, (x, y, z) of its last station, its Lines.build row: a deck's)] of the
        candidates cands that go on elevated from a measured deck end (ends: of those within 2 LIDAR_STEP_M of the
        candidate's start, the one nearest its first height; a junction on a structure has several)."""
        out = []
        for fid, ring, xy, pts, s, z, g, near in self._hk_profiles(cands, ends, bridges, dtm, dsm):
            first = np.flatnonzero(np.isfinite(z[:2]))
            if not len(first):
                continue
            z_end = float(near[np.argmin(np.abs(near - z[first[0]]))])
            m = float(fast._ef.lidar_gap_stretch(np.ascontiguousarray(s), np.ascontiguousarray(z),
                                                 np.ascontiguousarray(g), z_end,
                                                 HK_GAP_RISE_M, LIDAR_GAP_END_TOL_M, LIDAR_GAP_MISS))
            if m < min(LIDAR_GAP_MIN_M, s[-1] - 1e-6):
                continue
            arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            k = int(np.argmin(np.abs(s - m)))
            keep = s <= m + 1e-6
            lonlat = np.stack([dnp.interp(s[keep], arc, ring[:, 0]), dnp.interp(s[keep], arc, ring[:, 1])], 1)
            out.append((str(fid), (float(ring[0, 0]), float(ring[0, 1])),
                        (float(dnp.interp(m, arc, ring[:, 0])), float(dnp.interp(m, arc, ring[:, 1]))),
                        (float(pts[k, 0]), float(pts[k, 1]), float(z[k])), (lonlat, z[keep], 1, "", "")))
        return out

    def _hk_approaches(self, cands, ends, bridges, dtm, dsm):
        """Lines.build rows (ground) of the approaches, as the lidar's (_approaches, APPROACH_*), on the DSM and the
        DTM: each candidate of cands (a ground piece going on from a deck's or a stretch's end) measured from that
        end, while its surface starts within APPROACH_END_TOL_M of the end's height, up to where it is back on the DTM
        (APPROACH_REJOIN_M, two stations running); none where it never stands APPROACH_MIN_DEV_M off it. A stretch
        ends where the structure stands under HK_GAP_RISE_M over the DTM: the road is that high there still. A DSM has
        a height everywhere, the lidar's road points do not: where the decks' reader finds no surface, the DSM at the
        station says whether the road is back on the DTM (a road down a hillside from a deck's end read no surface for
        40 m and then a structure beside it, and was drawn 4.4 m up: 22.41404 N 114.21331 E, lab 2026-11-16); and an
        approach the reader finds a surface on at under HK_APPROACH_MIN_SHARE of its stations is none."""
        profs = self._hk_profiles(cands, ends, bridges, dtm, dsm)
        if not profs:
            return []
        allp = np.vstack([p[3] for p in profs])
        tops = np.split(np.asarray(dsm(np.ascontiguousarray(allp[:, 0]), np.ascontiguousarray(allp[:, 1])), np.float64),
                        np.cumsum([len(p[3]) for p in profs])[:-1])
        rows = []
        for (_fid, ring, xy, _pts, s, z, g, near), top in zip(profs, tops):
            ok = np.flatnonzero(np.isfinite(z))
            if not len(ok) or s[ok[0]] > 2.0 * LIDAR_STEP_M:
                continue
            if np.abs(near - z[ok[0]]).min() > APPROACH_END_TOL_M:
                continue
            dev = np.abs(z - g)
            back = np.abs(np.where(np.isfinite(z), z, top) - g)
            on = np.isfinite(back) & (back < APPROACH_REJOIN_M)
            stop = len(s)
            for k in range(int(ok[0]) + 1, len(s) - 1):
                if on[k] and on[k + 1]:
                    stop = k + 2
                    break
            if not (np.isfinite(dev[:stop]) & (dev[:stop] >= APPROACH_MIN_DEV_M)).any():
                continue
            if np.isfinite(z[:stop]).mean() < HK_APPROACH_MIN_SHARE:
                continue
            arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            keep = np.arange(len(s)) < stop
            rows.append((np.stack([dnp.interp(s[keep], arc, ring[:, 0]), dnp.interp(s[keep], arc, ring[:, 1])], 1),
                         z[keep], 0, "", ""))
        return rows

    def _hk_sheets_in(self, layer, box):
        """hklidar.Sheets.index's rows of the layer's sheets meeting box (HK1980 Grid), or those of a wider box asked
        before that holds it (HK_INDEX_PAD_M, HK_INDEX_KEPT: by name as the index gives them, so a point takes the
        same sheet either way). A failed request keeps nothing."""
        box = tuple(float(v) for v in box)
        with self._lock:
            for b, rows in self._hk_index.get(layer, ()):
                if b[0] <= box[0] and b[1] <= box[1] and b[2] >= box[2] and b[3] >= box[3]:
                    return rows
        wide = (box[0] - HK_INDEX_PAD_M, box[1] - HK_INDEX_PAD_M, box[2] + HK_INDEX_PAD_M, box[3] + HK_INDEX_PAD_M)
        rows = self.sheets.index(layer, wide)
        with self._lock:
            kept = self._hk_index.setdefault(layer, [])
            kept.append((wide, rows))
            del kept[:-HK_INDEX_KEPT]
        return rows

    def _hk_reader(self, layer):
        """(x, y) -> the LiDAR layer's ("dtm" / "dsm") heights at those HK1980 Grid points, NaN where it has none: the
        sheets under them (hklidar: kept, or downloaded)."""
        def read(x, y):
            out = np.full(len(x), np.nan)
            if not len(x):
                return out
            todo, taken = [], np.zeros(len(x), bool)
            for name, url, (x0, y0, x1, y1) in self._hk_sheets_in(layer, (x.min() - 1, y.min() - 1, x.max() + 1,
                                                                           y.max() + 1)):
                m = (x >= x0) & (x < x1) & (y >= y0) & (y < y1) & ~taken
                if m.any():
                    taken |= m
                    todo.append((m, name, url))

            def one(t):
                m, name, url = t
                return m, self.sheets.get(layer, name, url).sample(x[m], y[m])
            from runtimeprofiler import ThreadPoolExecutor
            # (the host serves ~0.8 MB/s a connection)
            with ThreadPoolExecutor(hklidar.FETCH_THREADS, thread_name_prefix="roadz-hk") as pool:
                for m, got in pool.map(one, todo):
                    out[m] = got
            return out
        return read

    def _ept_of(self, name):
        with self._lock:
            e = self._ept.get(name)
        if e is None:
            e = Ept(name, self._ept_json)
            with self._lock:
                self._ept.setdefault(name, e)
                e = self._ept[name]
        return e

    def _ept_json(self, rel):
        p = os.path.join(self.dir, "ept", rel) if self.dir else None
        if p and os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                return json.load(fh)
        body = self._fetch(EPT_BASE + rel)
        d = json.loads(body.decode("utf-8"))
        if p:
            import staging
            os.makedirs(os.path.dirname(p), exist_ok=True)
            # (a name of its own: a cell's neighbours read the same EPT file from threads of their own, and on Windows
            # a temporary file another thread has open cannot be opened: that cell then took the rule for the run)
            tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as fh:
                fh.write(body)
            staging.replace_cached(tmp, p)
        return d

    def _measured_roads(self, key):
        """The cell's roads layer everything measured is measured along: decoded by the measuring rules
        (MapData.measuring, roads.MEASURING_LANES_2026_12_28), never the layer the world is drawn from. (A map data without measuring rules, a test's or a tool's: its roads.)"""
        view = getattr(self.md, "measuring", None)
        return (view() if view is not None else self.md).cell(key, layers=("roads",), kind="demand").layers.get("roads")

    def _measured_key(self, key):
        """The key _measured's answer for cell key is kept under now, or None (nothing kept: a stand-in for the map
        data). The cell and its map data's versions are the facts' own key (roads._facts_key), without a decode."""
        view = getattr(self.md, "measuring", None)
        import revisit
        if view is None or not revisit.ON or revisit.CACHE_DIR is None:
            return None
        import roads
        cid = (str(key), "roads", json.dumps(view().versions(), sort_keys=True))
        return cid, revisit.format_key(
            "cellfacts", roads.FACTS_FORMAT, "measured", MEASURED_FORMAT, cid, bool(roads.LIDAR_GAPS_ON),
            bool(roads.MAPPED_RANGES()), CLIP_PAD_M, roads.MIN_PART, roads.LIDAR_GAP_TOUCH_M, roads.LIDAR_GAP_REACH_M)

    def _measured(self, key):
        """(parts, cands): _bridge_parts and _gap_candidates of cell key on the measuring layer (_measured_roads), from
        memory or disk where they were made before (MEASURED_FORMAT). One made short of anything (a stand-in layer, a
        fault, versions that moved meanwhile) is kept nowhere."""
        import revisit
        import roads
        key = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2]))
        got = self._measured_key(key)
        if got is not None:
            cid, k = got
            with self._lock:
                have = self._measured_mem.get(k)
                if have is not None:
                    self._measured_mem.move_to_end(k)
                    return have
            kept = revisit.load(revisit.CACHE_DIR, "cellfacts", k)
            if kept is not None:
                try:
                    return self._measured_keep(k, _measured_unpack(kept[0]))
                except (KeyError, ValueError, TypeError):
                    pass                            # (unreadable: made again)
        faults = (revisit.thread_faults(), revisit.thread_lidar_faults())
        feats = self._measured_roads(key)
        if feats is None or not len(feats):
            return [], []
        out = (self._bridge_parts(key, feats), _box_candidates(feats, key) if roads.LIDAR_GAPS_ON else [])
        if got is not None and roads.measured_final(feats, cid) \
                and faults == (revisit.thread_faults(), revisit.thread_lidar_faults()) and self._measured_key(key) == got:
            revisit.store(revisit.CACHE_DIR, "cellfacts", k, _measured_pack(*out))
            self._measured_keep(k, out)
        return out

    def _measured_keep(self, k, out):
        with self._lock:
            self._measured_mem[k] = out
            while len(self._measured_mem) > MEASURED_KEPT:
                self._measured_mem.popitem(last=False)
        return out

    def _bridges(self, key):
        """[(lonlat (k, 2), half width)] of the cell's road bridge parts within CLIP_PAD_M of its box."""
        return [(ring, half) for ring, half, _level in self._bridge_parts(key)]

    def _bridge_parts(self, key, feats=_ASK):
        """[(lonlat (k, 2), half width, the map's level)] of _bridges' parts. The level (roads._bridge_level_spans: the
        map's level rule, 1 for a bridge without one) as roads.bridge_levels has it; 1 where a part's pieces do not
        line up with the spans. feats: the roads layer (default the measuring one, _measured)."""
        import roads
        if feats is _ASK:
            return list(self._measured(key)[0]) if self.md else []
        if feats is None or not len(feats):
            return []
        lon0, lat0, lon1, lat1 = key.bounds()
        pad_lat = CLIP_PAD_M / 111320.0
        pad_lon = pad_lat / max(0.05, dmath.cos(math.radians((lat0 + lat1) / 2)))
        out = []
        # (the rule's ranges: roads.level_ranges asks this provider for the lidar's stretches, gap_answers)
        for i, rr in sorted(roads.rule_level_ranges_near(feats).items()):
            if not any(k == "bridge" for _, _, k in rr):
                continue
            w = roads._structure_width(feats, i)
            if w is None:
                continue
            rings = roads._parts_by_level_new(feats, i, "bridge", rr)
            spans = [v for _, _, v in roads._bridge_level_spans(feats, i, rr)]
            same = bool(spans) and len(rings) % len(spans) == 0
            levels = spans * (len(rings) // len(spans)) if same else [1.0] * len(rings)
            for ring, level in zip(rings, levels):
                ring = np.asarray(ring, np.float64)[:, :2]
                inside = ((ring[:, 0] >= lon0 - pad_lon) & (ring[:, 0] <= lon1 + pad_lon)
                          & (ring[:, 1] >= lat0 - pad_lat) & (ring[:, 1] <= lat1 + pad_lat))
                if len(ring) >= 2 and inside.any():
                    out.append((ring, max(2.5, w / 2), float(level)))
        return out

    def _gap_candidates(self, key):
        """roads.lidar_gap_candidates of the cell whose deck end (the line's first point) lies in its box: [(fid, lonlat
        (k, 2), half width)] ([] off)."""
        import roads
        if not roads.LIDAR_GAPS_ON or not self.md:
            return []
        return list(self._measured(key)[1])

    def lidar_inputs(self, key):
        """(parts, cands, names) of what cell key's lidar read measures along: its bridge parts [(lonlat, half
        width)], gap candidates [(fid, lonlat, half width)] and the 3DEP datasets to try (LIDAR_DATASETS at most; []:
        nothing to read). From the map alone (no point clouds): the CDN product's inputs digest (lidarz.py)."""
        parts = self._bridges(key)
        cands = self._gap_candidates(key)
        if not parts and not cands:
            return parts, cands, []
        lat_c, lon_c = key.center()
        names = lidar_datasets(lat_c, lon_c)
        if not names:
            first = parts[0][0] if parts else cands[0][1]
            mid = first[len(first) // 2]
            names = lidar_datasets(float(mid[1]), float(mid[0]))
        return parts, cands, names[:LIDAR_DATASETS]

    def _lidar(self, key, cdn_only=False, inputs=None):
        """The cell's lidar Lines (.gaps: the elevated stretches' answers). cdn_only: never read the point clouds
        (_NoProduct when the CDN's product has no answer and a read would be needed: gap_answers' planning processes,
        which leave the reads to the server's prefetch). inputs: the (parts, cands, names) of lidar_inputs(key) the
        caller read (the lidarz builder, lidarz.record_for: it measures along exactly what it keyed); None (a player's
        server): read here."""
        import geodesy
        lat_c, lon_c = key.center()
        svc = dedom.service_at(lat_c, lon_c) if DE_ON else None
        if svc is not None:     # (Germany: the dedom shards, small files like the CDN's product, read here too)
            if jobtrace.ON:     # (BNGE_JOBTRACE: the source, in this cell's "lidar" record; also below)
                jobtrace.lz_note(src="dedom")
            return self._dedom(key, svc, inputs)
        parts, cands, names = self.lidar_inputs(key) if inputs is None else inputs
        if not names:
            if jobtrace.ON:
                jobtrace.lz_note(src="no_lidar")
            return Lines.build([], corrected=True)
        if parts and lidarz.enabled():
            # (a read would follow: the builder's answer for exactly these inputs first, lidarz.py; a miss reads here)
            got = lidarz.cell(self, key, parts, cands, names)
            if got is not None:
                return got
        if parts and cdn_only:
            raise _NoProduct(str(key))
        if jobtrace.ON:     # (the raw fallback: the point clouds read here)
            jobtrace.lz_note(src="raw")
        lat_c, lon_c = key.center()
        frame = geodesy.EnuFrame(lat_c, lon_c)
        nb = len(parts)
        parts = parts + [(ring, half) for _fid, ring, half in cands]     # (the candidates measured in the same read)
        local = []
        for ring, half in parts:
            e, n, _ = frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
            local.append((np.stack([np.asarray(e), np.asarray(n)], 1), half))
        for name in names:
            got = self._lidar_from(name, key, frame, parts, local, nb, [c[0] for c in cands])
            if got is not None:
                return got
        return Lines.build([], corrected=True)

    def _dedom(self, key, svc, inputs=None):
        """The cell's decks (and their stretches and approaches, as _lidar_from) measured on a German state's surface
        model: the dedom shards' samples round the cell (made offline along every bridge, tools/build_de_decks.py) are
        the points (class 1), their DGM heights the datum onto our DEM. No samples (outside the state, no bridge, no
        shard yet): none, the inference stands. inputs: _lidar's (its parts and cands measured, not read again)."""
        import geodesy
        if inputs is None:
            parts = self._bridges(key)
            cands = self._gap_candidates(key)
        else:
            parts, cands = inputs[0], inputs[1]
        empty = Lines.build([], corrected=True)
        empty.gaps = []
        if not parts:
            return empty
        lat_c, lon_c = key.center()
        frame = geodesy.EnuFrame(lat_c, lon_c)
        nb = len(parts)
        parts = parts + [(ring, half) for _fid, ring, half in cands]
        local = []
        for ring, half in parts:
            e, n, _ = frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
            local.append((np.stack([np.asarray(e), np.asarray(n)], 1), half))
        allr = np.concatenate([ring for ring, _h in parts])
        pad = 60.0 / 111320.0
        padx = pad / max(0.2, dmath.cos(math.radians(lat_c)))
        la, lo, dom, dgm = dedom.points(lambda u: self._fetch(u, lane="dedom"), float(allr[:, 1].min()) - pad,
                                        float(allr[:, 0].min()) - padx, float(allr[:, 1].max()) + pad,
                                        float(allr[:, 0].max()) + padx)
        ok = np.isfinite(dom)
        if ok.sum() < DATUM_MIN_PTS:
            return empty
        gi = np.flatnonzero(np.isfinite(dgm))
        if len(gi) > 4000:
            gi = gi[:: int(math.ceil(len(gi) / 4000))]
        fit = datum_fit(dgm[gi], self._dem_raw(la[gi], lo[gi])) if len(gi) else None
        if fit is None or fit[0] != 1.0:
            log.debug("roadz dedom %s %s: no datum fit (%d ground samples)", svc["name"], key, len(gi))
            return empty
        off = fit[1]
        e, n, _ = frame.geodetic_to_enu(la[ok], lo[ok], 0.0)
        pts = np.ascontiguousarray(np.stack([np.asarray(e), np.asarray(n), dom[ok] - off], 1))
        cls = np.ascontiguousarray(np.ones(int(ok.sum()), np.uint8))
        g = np.isfinite(dgm)
        ge, gn, _ = frame.geodetic_to_enu(la[g], lo[g], 0.0)
        ground = np.stack([np.asarray(ge, np.float64), np.asarray(gn, np.float64), dgm[g] - off], 1)
        dropped = []

        def check(i, xy, half, s, z):
            """dedom.plausible: a deck whose samples read no road surface (tree canopy) is not measured."""
            def dem(x, y):
                ela, elo, _ = frame.enu_to_geodetic(np.array([x]), np.array([y]), 0.0)
                return float(self._dem_raw(np.asarray(ela, np.float64), np.asarray(elo, np.float64))[0])
            got, why = dedom.plausible(xy, half, s, z, pts, ground, dem,
                                       [o for j, (o, _h) in enumerate(local[:nb]) if j != i])
            if not got:
                dropped.append(why)
            return got
        fast.require(GAP_NATIVE, "roadz surface-model decks")
        rows, gaps = self._measure(frame, parts, local, nb, [c[0] for c in cands], pts, cls, dedom.DECK_PAD_M, check)
        log.debug("roadz dedom %s %s: %d decks, %d samples, datum %.2f, %d rows, %d stretches, dropped %s",
                  svc["name"], key, nb, len(pts), off, len(rows), len(gaps), dropped)
        got = Lines.build(rows, corrected=True)
        got.gaps = gaps
        return got

    def dedom_samples(self, key, svc, box_m=250.0, sample=None):
        """(lat, lon, dom, dgm) of the cell's bridges sampled on the state's services (tools/build_de_decks.py: the
        build machine's side, never the game's): each deck and its candidate stretches on dedom's 1 m grid across its
        width plus LIDAR_PAD_M, in requests of at most box_m (or read by sample(lat, lon) -> (dom, dgm))."""
        import geodesy
        parts = self._bridges(key)
        if not parts:
            return tuple(np.zeros(0) for _ in range(4))
        parts = parts + [(ring, half) for _fid, ring, half in self._gap_candidates(key)]
        lat_c, lon_c = key.center()
        frame = geodesy.EnuFrame(lat_c, lon_c)
        grid = []
        for ring, half in parts:
            e, n, _ = frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
            grid.append(dedom.grid_along(np.stack([np.asarray(e), np.asarray(n)], 1), half + LIDAR_PAD_M))
        g = np.concatenate(grid)
        la, lo, _ = frame.enu_to_geodetic(g[:, 0], g[:, 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        if sample is not None:          # (a state's tiles, tools/de_dom_tiles.py)
            dom, dgm = sample(la, lo)
        else:
            dom, dgm = dedom.sample(lambda u: self._fetch(u, lane="dedom"), svc, la, lo, box_m)
        return la, lo, dom, dgm

    def _boxes(self, frame, parts, local):
        """EPT boxes (Mercator) along parts: one per BOX_STEP_M of each line, padded by its half width."""
        boxes = []
        for (ring, half), (xy, _h) in zip(parts, local):
            # (a box per BOX_STEP_M of the line: a curving ramp's own box took in every node round its curve)
            pts_, _ = resample_line(xy, BOX_STEP_M)
            la_, lo_, _ = frame.enu_to_geodetic(pts_[:, 0], pts_[:, 1], 0.0)
            x, y = merc_xy(la_, lo_)
            k = 1.0 / dmath.cos(math.radians(float(ring[0, 1])))         # (Mercator metres are longer)
            pad = (half + LIDAR_PAD_M + 2.0) * k
            for j in range(max(1, len(x) - 1)):
                xs, ys = x[j:j + 2], y[j:j + 2]
                boxes.append((float(xs.min()) - pad, float(ys.min()) - pad, float(xs.max()) + pad,
                              float(ys.max()) + pad))
        return boxes

    def _read(self, name, nodes, boxes, key=None):
        """(xyz (n, 3) Mercator / the dataset's heights, class (n,)) of the EPT nodes' points in boxes, LIDAR_FETCH_THREADS
        reads at once, in node order. Stops (LidarDropped) once this run goes without cell key's lidar (gap_answers):
        the reads went on after the decision, ~1.2 GB in 78 s of a Seattle first visit beside everything the road
        tiles waited for (2026-11-04). A prefetch's read (_tl.prefetch: the server's own, nearest the player first)
        goes on to the end."""
        pf = getattr(_tl, "prefetch", False)    # (the caller's thread: the node reads run on the pool's)
        bb = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
        # the boxes as a grid of MASK_M cells (the points kept: those in a box's cells)
        nx = int(math.ceil((bb[2] - bb[0]) / MASK_M)) + 1
        ny = int(math.ceil((bb[3] - bb[1]) / MASK_M)) + 1
        mask = np.zeros((ny, nx), bool)
        for b in boxes:
            mask[int((b[1] - bb[1]) // MASK_M):int((b[3] - bb[1]) // MASK_M) + 1,
                 int((b[0] - bb[0]) // MASK_M):int((b[2] - bb[0]) // MASK_M) + 1] = True

        # each node's points (the boxes' only) kept on disk as they come in: a read this run stops (LidarDropped) goes
        # on from there on the next visit instead of from nothing (a busy cell's read was dropped at every visit and
        # downloaded again: a Fells Point road tile 43 s warm, 2026-11-06); keyed by the boxes, so other bridges or a
        # changed map read their own
        part_dir = None
        if self.dir and key is not None:
            import hashlib
            h = hashlib.sha1(np.round(np.asarray(boxes, np.float64), 1).tobytes()).hexdigest()[:16]
            # (tq557 iso-F: the points a release before kept were filtered by its boxes (the archive's bridge ranges
            # among them): under the salt's folder inside the cell's, the one folder the cell's whole file removes)
            part_dir = os.path.join(ept_parts_dir(self.dir, key), name.replace("/", "_"), h)

        final = self._path("lidar", key) if key is not None else None
        if final and os.path.exists(final):
            final = None                # (a damaged file of the cell: built again here)

        def built():
            if final and os.path.exists(final):
                raise _CellBuilt(str(key))  # (built whole by another process meanwhile: its parts removed)

        def load(pp):
            try:
                with np.load(pp) as z:
                    return z["p"], z["c"]
            except Exception as e:
                log.debug("roadz part %s: %s", pp, e)
                built()
                return None

        def read(k, wait=False):
            """The node's points: kept on disk, or read here. A node another process of the server is reading (its
            part's claim, PART_CLAIMS) is left (ELSEWHERE) on the first pass and waited for on the second (wait):
            the main process builds the place's cells ahead (warm) while the block and road-tile processes ask for
            the same cells, and each read every node of them until its files were down."""
            if key is not None and not pf and str(key) in self._dropped:
                raise LidarDropped(str(key))
            pp = os.path.join(part_dir, f"{k}.npz") if part_dir else None
            if pp and os.path.exists(pp):
                got = load(pp)
                if got is not None:
                    return got
            if pp is None or not PART_CLAIMS:
                return fetch(k, pp)
            built()
            lock = pp + ".lock"
            if not wait:
                if not xproc.take(lock):
                    return ELSEWHERE
                mine = True
            else:
                got, mine = _await_part(lock, pp)
                if got is not None:
                    got = load(pp)
                    if got is not None:
                        return got
            try:
                if os.path.exists(pp):          # (written by the holder just before our claim)
                    got = load(pp)
                    if got is not None:
                        return got
                return fetch(k, pp)
            finally:
                if mine:
                    xproc.release(lock)

        def fetch(k, pp):
            p, c = fast._ef.las_decode(self._node_bytes(name, k), bb)
            if len(p):
                keep = mask[((p[:, 1] - bb[1]) // MASK_M).astype(int).clip(0, ny - 1),
                            ((p[:, 0] - bb[0]) // MASK_M).astype(int).clip(0, nx - 1)]
                p, c = p[keep], c[keep]
            if pp:
                try:
                    import staging
                    os.makedirs(part_dir, exist_ok=True)
                    tmp = f"{pp}.{os.getpid()}.{threading.get_ident()}.tmp.npz"
                    np.savez(tmp, p=p, c=c)
                    staging.replace_cached(tmp, pp)
                except Exception as e:
                    log.debug("roadz part write %s: %s", pp, e)
            return p, c
        got = list(self._node_pool().map(read, nodes))   # (in node order: the same points whichever came first)
        later = [i for i, g in enumerate(got) if g is ELSEWHERE]
        if later:
            # (the nodes another process reads: waited for on threads of this read's own, not the shared pool's)
            from runtimeprofiler import ThreadPoolExecutor
            with ThreadPoolExecutor(min(LIDAR_FETCH_THREADS, len(later)), thread_name_prefix="roadz-ept-wait") as pool:
                for i, g in zip(later, pool.map(lambda i: read(nodes[i], True), later)):
                    got[i] = g
        xyz = [p for p, _c in got if len(p)]
        cls = [c for p, c in got if len(p)]
        if not xyz:
            return np.zeros((0, 3)), np.zeros(0, np.uint8)
        return np.concatenate(xyz), np.concatenate(cls)

    def _lidar_from(self, name, key, frame, parts, local, nb=None, fids=()):
        """The cell's decks from dataset name, or None when it has no usable points there. parts[nb:] are ground
        stretches from a deck's end (roads.lidar_gap_candidates, of the features fids): read (the EPT nodes the decks'
        read had not) only where a deck's measured end stands LIDAR_GAP_RISE_M or more over the DTM; the elevated ones
        go in as decks (their measured lines) and in the result's gaps [(fid, lon / lat from, lon / lat to)]."""
        nb = len(parts) if nb is None else nb
        if nb == 0:
            got = Lines.build([], corrected=True)
            got.gaps = []
            return got
        ept = self._ept_of(name)
        boxes = self._boxes(frame, parts[:nb], local[:nb])
        b0 = boxes[len(boxes) // 2]            # (at a bridge: the cell's centre may lie outside the dataset)
        depth = ept.depth_at((b0[0] + b0[2]) / 2, (b0[1] + b0[3]) / 2)
        nodes = ept.nodes(boxes, depth)
        if not nodes:
            return None
        if len(nodes) > LIDAR_NODES_MAX:
            log.debug("roadz lidar %s %s: %d nodes, over %d", name, key, len(nodes), LIDAR_NODES_MAX)
            return None
        fast.require(NATIVE, "roadz lidar decks")
        # (the points of these nodes along every candidate kept too: a stretch's own nodes are partly the decks')
        xyz, cls = self._read(name, nodes, boxes + self._boxes(frame, parts[nb:], local[nb:]), key)
        if not len(xyz):
            return None
        la, lo = merc_ll(xyz[:, 0], xyz[:, 1])
        # the dataset's datum onto ours: its ground points (class 2) against our DEM
        gi = np.flatnonzero(cls == 2)
        if len(gi) > 4000:
            gi = gi[:: int(math.ceil(len(gi) / 4000))]
        fit = datum_fit(xyz[gi, 2], self._dem_raw(la[gi], lo[gi])) if len(gi) else None
        if fit is None:
            log.debug("roadz lidar %s %s: no datum fit (%d ground points)", name, key, len(gi))
            return None
        scale, off = fit

        def local_pts(xyz_, la_, lo_):
            e, n, _ = frame.geodetic_to_enu(la_, lo_, 0.0)
            return np.ascontiguousarray(np.stack([np.asarray(e), np.asarray(n), xyz_[:, 2] * scale - off], 1))
        pts = local_pts(xyz, la, lo)
        cls = np.ascontiguousarray(cls, np.uint8)
        rows, ends = self._decks(frame, parts[:nb], local[:nb], pts, cls)
        gaps, extra = [], 0
        # the stretches from an elevated deck end, their nodes the decks' read had not; the approaches from any
        # measured deck end (read with them)
        todo = [n_ for n_ in range(nb, len(parts)) if self._elevated_end(frame, ends, local[n_][0][0])]
        appr = [n_ for n_ in range(nb, len(parts)) if np.isfinite(self._end_z(ends, local[n_][0][0]))]
        if appr:
            fast.require(GAP_NATIVE, "roadz lidar gaps")
            cb = self._boxes(frame, [parts[n_] for n_ in appr], [local[n_] for n_ in appr])
            had = set(nodes)
            more = [k for k in ept.nodes(cb, depth) if k not in had]
            if len(more) + len(nodes) <= LIDAR_NODES_MAX:
                extra = len(more)
                if more:
                    x2, c2 = self._read(name, more, cb, key)
                    if len(x2):
                        la2, lo2 = merc_ll(x2[:, 0], x2[:, 1])
                        pts = np.ascontiguousarray(np.vstack([pts, local_pts(x2, la2, lo2)]))
                        cls = np.ascontiguousarray(np.r_[cls, np.asarray(c2, np.uint8)])
                r2, gaps = self._stretches(frame, [parts[n_] for n_ in todo], [local[n_] for n_ in todo],
                                           [fids[n_ - nb] for n_ in todo], pts, cls, ends)
                rows += r2
                rows += self._approaches(frame, [parts[n_] for n_ in appr], [local[n_] for n_ in appr], pts, cls, ends)
        log.debug("roadz lidar %s %s: depth %d, %d + %d nodes, %d points, %d decks, %d of %d stretches elevated, datum "
                  "%.3f x - %.2f", name, key, depth, len(nodes), extra, len(pts), nb, len(gaps), len(parts) - nb, scale,
                  off)
        got = Lines.build(rows, corrected=True)
        got.gaps = gaps
        return got

    @staticmethod
    def _profile(frame, xy, half, pts, cls, pad=LIDAR_PAD_M):
        """deck_lidar along line xy: (s, z, the stations' x, y, lat, lon, arc of xy) or None without a surface. The
        points within half + pad of the line count."""
        s, z, _cnt = fast._ef.deck_lidar(np.ascontiguousarray(xy), pts, cls, float(half + pad),
                                         LIDAR_STEP_M, LIDAR_MAX_GRADE, 3, 24.0, 4.0)
        s, z = np.asarray(s, np.float64), np.asarray(z, np.float64)
        if len(s) < 2 or not np.isfinite(z).any():
            return None
        arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
        sx, sy = dnp.interp(s, arc, xy[:, 0]), dnp.interp(s, arc, xy[:, 1])
        sla, slo, _ = frame.enu_to_geodetic(sx, sy, 0.0)
        return s, z, sx, sy, np.asarray(sla, np.float64), np.asarray(slo, np.float64), arc

    def _decks(self, frame, parts, local, pts, cls, pad=LIDAR_PAD_M, check=None):
        """(rows, ends): the decks' measured lines (Lines.build rows) and their measured ends [(x, y, z)]. check(i, xy,
        half, s, z) -> False drops deck i's measurement (not a road surface: the inference stands for it)."""
        rows, ends = [], []
        for i, ((ring, half), (xy, _h)) in enumerate(zip(parts, local)):
            got = self._profile(frame, xy, half, pts, cls, pad)
            if got is None:
                continue
            s, z, sx, sy, sla, slo, _arc = got
            if check is not None and not check(i, xy, half, s, z):
                continue
            rows.append((np.stack([slo, sla], 1), z, 1, "", ""))
            ok = np.flatnonzero(np.isfinite(z))
            for at, far in ((ok[0], s[ok[0]]), (ok[-1], s[-1] - s[ok[-1]])):
                if far <= LIDAR_STEP_M:             # (measured right at its end: where a stretch must go on from)
                    ends.append((float(sx[at]), float(sy[at]), float(z[at])))
        return rows, ends

    def _end_z(self, ends, p):
        """The measured deck end height within 2 LIDAR_STEP_M of p (x, y), NaN: none."""
        if not ends:
            return np.nan
        de = np.asarray(ends, np.float64)
        d = dnp.hypot(de[:, 0] - p[0], de[:, 1] - p[1])
        k = int(np.argmin(d))
        return float(de[k, 2]) if d[k] <= 2.0 * LIDAR_STEP_M else np.nan

    def _elevated_end(self, frame, ends, p):
        """Does a measured deck end at p (x, y) stand LIDAR_GAP_RISE_M or more over our DTM?"""
        z = self._end_z(ends, p)
        if not np.isfinite(z):
            return False
        la, lo, _ = frame.enu_to_geodetic(np.array([p[0]]), np.array([p[1]]), 0.0)
        g = float(self._dem_raw(np.asarray(la, np.float64), np.asarray(lo, np.float64))[0])
        return np.isfinite(g) and z - g >= LIDAR_GAP_RISE_M

    def _stretches(self, frame, parts, local, fids, pts, cls, ends, pad=LIDAR_PAD_M):
        """(rows, gaps) of the ground stretches parts (from a deck's end: lidar_gap_stretch) of the features fids."""
        rows, gaps = [], []
        for fid, (ring, half), (xy, _h) in zip(fids, parts, local):
            z_end = self._end_z(ends, xy[0])
            got = self._profile(frame, xy, half, pts, cls, pad) if np.isfinite(z_end) else None
            if got is None:
                continue
            s, z, sx, sy, sla, slo, arc = got
            dem = self._dem_raw(sla, slo)
            m = float(fast._ef.lidar_gap_stretch(np.ascontiguousarray(s), np.ascontiguousarray(z),
                                                 np.ascontiguousarray(dem, np.float64), z_end, LIDAR_GAP_RISE_M,
                                                 LIDAR_GAP_END_TOL_M, LIDAR_GAP_MISS))
            if m < LIDAR_GAP_MIN_M:
                continue
            keep = s <= m + 1e-6
            rows.append((np.stack([slo, sla], 1)[keep], z[keep], 1, "", ""))
            ex, ey = dnp.interp(m, arc, xy[:, 0]), dnp.interp(m, arc, xy[:, 1])
            ela, elo, _ = frame.enu_to_geodetic(np.array([ex]), np.array([ey]), 0.0)
            gaps.append((str(fid), (float(ring[0, 0]), float(ring[0, 1])), (float(elo[0]), float(ela[0]))))
        return rows, gaps

    def _approaches(self, frame, parts, local, pts, cls, ends, pad=LIDAR_PAD_M):
        """Lines.build rows (level 0) of the approaches parts (drawn roads from a deck end, as the gap candidates): each
        measured from its deck's measured end to where it is back on our DTM (APPROACH_*); none where it never stands
        APPROACH_MIN_DEV_M off it (the DTM is right) or starts off the deck's end (another surface: a deck over it)."""
        rows = []
        for (ring, half), (xy, _h) in zip(parts, local):
            z_end = self._end_z(ends, xy[0])
            got = self._profile(frame, xy, half, pts, cls, pad) if np.isfinite(z_end) else None
            if got is None:
                continue
            s, z, sx, sy, sla, slo, _arc = got
            ok = np.flatnonzero(np.isfinite(z))
            if not len(ok) or s[ok[0]] > 2.0 * LIDAR_STEP_M or abs(float(z[ok[0]]) - z_end) > APPROACH_END_TOL_M:
                continue
            dev = np.abs(z - np.asarray(self._dem_raw(sla, slo), np.float64))
            on = np.isfinite(dev) & (dev < APPROACH_REJOIN_M)
            stop = len(s)
            for k in range(int(ok[0]) + 1, len(s) - 1):
                if on[k] and on[k + 1]:
                    stop = k + 2
                    break
            if not (np.isfinite(dev[:stop]) & (dev[:stop] >= APPROACH_MIN_DEV_M)).any():
                continue
            keep = np.arange(len(s)) < stop
            rows.append((np.stack([slo, sla], 1)[keep], z[keep], 0, "", ""))
        return rows

    def _measure(self, frame, parts, local, nb, fids, pts, cls, pad=LIDAR_PAD_M, check=None):
        """(rows, gaps): _decks of parts[:nb], then _stretches of the rest (of the features fids) that go on from an
        elevated measured deck end, all from the points pts (n, 3) in frame (heights on our DEM's datum), cls (n,).
        pad, check: as _decks (a deck check drops has no measured ends: nothing goes on from it)."""
        rows, ends = self._decks(frame, parts[:nb], local[:nb], pts, cls, pad, check)
        todo = [n_ for n_ in range(nb, len(parts)) if self._elevated_end(frame, ends, local[n_][0][0])]
        r2, gaps = self._stretches(frame, [parts[n_] for n_ in todo], [local[n_] for n_ in todo],
                                   [fids[n_ - nb] for n_ in todo], pts, cls, ends, pad)
        r3 = self._approaches(frame, parts[nb:], local[nb:], pts, cls, ends, pad)
        return rows + r2 + r3, gaps

    # ---- the elevated ground stretches, one answer per cell and session ----
    def _session_dir(self):
        """The folder this server run's decisions are kept in (xproc.run_dir). None without a cache."""
        if not self.dir:
            return None
        got = getattr(self, "_sdir", None)
        if got is None:
            got = self._sdir = xproc.run_dir(os.path.join(self.dir, "gapsession"))
        return got

    def _decision(self, src, key):
        d = self._session_dir()
        # (tq557 iso-F: the salt in the name, so a session id a release before used (an inherited BNGE_ROADZ_SESSION /
        # run id) never gives its elevated-stretch answers)
        import revisit
        return os.path.join(d, f"{src}_{key.z}_{key.x}_{key.y}.{revisit.ISO_TAG}.json") if d else None

    def _decide(self, key, gaps, src="lidar"):
        """This session's decision for cell key's source src: gaps (a list, or None: the rule) unless a process decided
        first, whose decision is taken (xproc.decide)."""
        p = self._decision(src, key)
        if p is None:
            return gaps
        got = xproc.decide(p, {"gaps": None if gaps is None else [[f, list(a), list(b)] for f, a, b in gaps]})
        try:
            got = got["gaps"]
            return None if got is None else [(str(f), tuple(a), tuple(b)) for f, a, b in got]
        except (KeyError, TypeError, ValueError):
            return gaps

    def forget_rules(self, every=False):
        """The cells left to the rule for this run are asked again when next needed (blockworker.late_refresh): the
        decisions of those whose source is on disk now, or of all (every: a late process's, its next try reads them
        itself). This process's memory of them all goes: one still without data takes the run's decision again."""
        with self._lock:
            for mk in [m for m, v in self._off.items() if m[0] == "gapans" and v is None]:
                del self._off[mk]
                self._dropped.discard(mk[2])
        d = self._session_dir()
        try:
            names = os.listdir(d) if d else ()
        except OSError:
            return
        for name in names:
            p = os.path.join(d, name)
            try:
                src, z, x, y = name.split(".", 1)[0].split("_")
                key = mapcells.CellKey(int(z), int(x), int(y))
                if p != self._decision(src, key) or self._committed(src, key) is not None:
                    continue
                f = None if every else self._path(src, key, network=False)
                if every or (f and self._available(src, key, f)):
                    os.remove(p)
            except (OSError, ValueError):
                continue

    def _committed(self, src, key):
        """The decision a process committed for cell key's source src (gaps or None: the rule), read only; ... when
        there is none (or it cannot be read)."""
        p = self._decision(src, key)
        ok, got = xproc.decided(p) if p else (False, None)
        if not ok:
            return ...
        try:
            got = got["gaps"]
            return None if got is None else [(str(f), tuple(a), tuple(b)) for f, a, b in got]
        except (KeyError, TypeError, ValueError):
            return ...

    def gap_answers(self, keys, src="lidar"):
        """{key: [(fid, lon / lat from, lon / lat to)] the cell's elevated ground stretches, or None: the rule} for the
        cells keys (the cells holding the deck ends of a roads layer's candidates), the same in every process of this
        server run: the cell's lidar (built if need be, LIDAR_GAPS_WAIT_S at most, in parallel) or this run's decision.
        A cell left to the rule is a revisit fault (no cached ranges from it). [] outside the lidar's reach. src: the
        DEFERRED source asked ("hk": [] once the cell's lines are built, None: the inference)."""
        out, todo = GapAnswers(), []
        for key in keys:
            key = mapcells.CellKey(int(key[0]), int(key[1]), int(key[2]))
            if src not in self.lidar_sources(key):
                out[key] = []
                continue
            mk = ("gapans", src, str(key))
            with self._lock:
                got = self._off.get(mk, ...)
            if got is not ...:
                if got is None:
                    # Seated terrain and skins are retried within this session. Once the cell's
                    # measurement arrives, even a tier without a late process can use it.
                    import deckseat
                    if deckseat.active():
                        path = self._path(src, key, network=False)
                        if path and self._available(src, key, path):
                            try:
                                lines = self.lines(src, key, cdn_only=True)
                            except OSError:
                                lines = None
                            if lines is not None and not getattr(lines, "short", False):
                                got = list(getattr(lines, "gaps", ()))
                                with self._lock:
                                    self._off[mk] = got
                                    self._dropped.discard(str(key))
                if got is None:             # (each build that takes the rule from it is not kept either)
                    import revisit
                    revisit.fault(lidar=True)   # (the session's answer: roads._FACTS_MEM keeps the facts made on it)
                out[key] = got
                continue
            todo.append(key)
        if todo:
            done, short, seen = {}, set(), set()

            def build(key):
                try:
                    ln = self.lines(src, key)
                    if getattr(ln, "short", False):
                        # (a short fit's faults are this thread's, not the planner's: its gaps no answer, the rule
                        # and its lidar fault below for this call alone, no decision recorded (short), so a later
                        # call measures it again; round 2 #3, tq187 final review #1)
                        short.add(str(key))
                        done[str(key)] = None
                    else:
                        done[str(key)] = None if ln is None else list(getattr(ln, "gaps", []))
                except Exception as e:
                    log.debug("roadz %s gaps %s: %s: %s", src, key, type(e).__name__, e)
                    done[str(key)] = None
            def from_cdn(key):
                try:
                    ln = self.lines(src, key, cdn_only=True)
                    if getattr(ln, "short", False):
                        short.add(str(key))
                    elif ln is not None:
                        done[str(key)] = list(getattr(ln, "gaps", []))
                except Exception as e:
                    log.debug("roadz %s gaps %s from the CDN: %s: %s", src, key, type(e).__name__, e)
            # (BNGE_JOBTRACE: the cell threads' records kept in sink, written below once decided: a thread only appends
            # to a deque, no lock and no write, so nothing of the trace holds it up before its answer; a thread still
            # running at the close writes its own once its fn has returned, lz_run; Codex r384 P1 #2, round 4)
            sink = jobtrace.LzSink() if jobtrace.ON else None

            def start(fn, key, name):
                if sink is None:
                    t = threading.Thread(target=fn, args=(key,), name=name, daemon=True)
                else:
                    t = threading.Thread(target=jobtrace.lz_run, args=(sink, fn, key), name=name, daemon=True)
                t.start()
                return t
            threads, cdn = [], []
            t0 = time.monotonic()
            pre = prefetched()      # (the server's prefetch reads them: taken only when on disk, PREFETCHED_WAIT_S)
            for key in todo:
                p = self._decision(src, key)
                if p and os.path.exists(p):
                    seen.add(str(key))      # (decided already: read below, never decided again here)
                    continue
                if pre:
                    f = self._path(src, key)
                    if f and self._available(src, key, f, materialize=True, fetch=True):
                        if src == "lidar" and lidarz.enabled():
                            # (a kept CDN cell is checked first, lidarz.kept_ok: its DEM reads may download tiles and a
                            # dropped one asks the CDN again, so on a thread with the same wait as a CDN read, the rule
                            # past it; Codex review of 1b5ba25e)
                            cdn.append(start(from_cdn, key, "roadz-lidarz"))
                        else:
                            # (a read of the files on disk, at once; with the product off a kept CDN cell fails its
                            # check at once and, in this planning process, is no point-cloud read: lines)
                            build(key)
                        continue
                    self._want(src, key)    # (asked of the server's prefetch)
                    if src == "lidar" and lidarz.enabled():
                        # (the builder's answer from the CDN: a block read, not the point clouds; lidarz.WAIT_S at
                        # most, then the rule as before while the prefetch reads it)
                        cdn.append(start(from_cdn, key, "roadz-lidarz"))
                        continue
                    if PREFETCHED_WAIT_S <= 0:
                        continue            # (the rule for the run: planned again once the lidar is in, LateWork)
                threads.append(start(build, key, "roadz-gaps"))
            if pre:
                wait = PREFETCHED_WAIT_S
            else:
                wait = LIDAR_GAPS_SLOW_WAIT_S if getattr(self, "_gaps_slow", False) else LIDAR_GAPS_WAIT_S
            end = t0 + wait
            tj = time.monotonic() if jobtrace.ON else 0.0
            for t in threads:
                t.join(max(0.0, end - time.monotonic()))
            if any(t.is_alive() for t in threads):
                self._gaps_slow = True          # (LIDAR_GAPS_SLOW_WAIT_S from now on)
            for t in cdn:
                t.join(max(0.0, t0 + max(wait, lidarz.WAIT_S) - time.monotonic()))
            # (BNGE_JOBTRACE: the joins' end, one clock read (~50 ns); the record itself is made after the decisions
            # below, so the trace adds no time between the joins and _decide's reads of done; Codex r384 P1 #2)
            tje = time.monotonic() if jobtrace.ON else 0.0
            for key in todo:
                if str(key) in short and done.get(str(key)) is None:
                    # (a short fit: the rule for this call, faulted, but no session decision and nothing in _off: a
                    # brief elevation failure would otherwise leave the cell on the rule in every process for the
                    # whole run; another process's decision, when there is one, is taken; tq187 final review #1)
                    # (this process's decision, or another's read as it is (nothing written): the session's; none: the
                    # short fit's own None, said in .short; Codex C2a r2)
                    with self._lock:
                        got = self._off.get(("gapans", src, str(key)), ...)
                    if got is ...:
                        got = self._committed(src, key)
                    import revisit
                    if got is ...:
                        revisit.fault(lidar=True)
                        out.short = out.short | {key}
                        out[key] = None
                        continue
                    if got is None:
                        revisit.fault(lidar=True)
                    out[key] = got
                    continue
                if str(key) in seen:
                    got = self._committed(src, key)
                    if got is ...:
                        # (seen decided above, gone or unreadable now (its run folder pruned, the folder itself still
                        # there): not decided again here, which would commit the rule over another process's decision;
                        # the rule for this call alone, faulted, said short, nothing kept: the next call looks again)
                        import revisit
                        revisit.fault(lidar=True)
                        out.short = out.short | {key}
                        out[key] = None
                        continue
                else:
                    got = self._decide(key, done.get(str(key)), src)    # (not built in time: None, the rule)
                if got is None:
                    import revisit
                    revisit.fault(lidar=True)
                    self._dropped.add(str(key))     # (its read, still going, stops: _read)
                with self._lock:
                    self._off[("gapans", src, str(key))] = got
                out[key] = got
            if jobtrace.ON:     # (this thread's wait for the cells' reads, in its plan / job frames; late: the read
                late, cells = jobtrace.late_cells(threads + cdn)    # threads still running once decided, one scan)
                if sink is not None:
                    sink.close()
                jobtrace.wait("lidar_join", tje - tj, src=src, n=len(threads), cdn=len(cdn), late=late,
                              late_cells=cells, lost=sink.lost if sink is not None else 0,
                              ago=round(time.monotonic() - tje, 4))    # (ago: its end before t)
        return out

    def _lidar_skipped(self, keys, src="lidar"):
        """Does this server run go without src (a lidar) for one of these cells? Its decision for each (gap_answers, the cells
        at once: the lidar built
        within LIDAR_GAPS_WAIT_S, else the rule for the whole run, the same in every process), so a road tile never
        waits for a cell's whole read: up to LIDAR_NODES_MAX nodes, ~50 MB a cell, ~1.5 GB of a 20 km drive through
        Seattle, and its tiles waited 18 s on average, 86 s at most, on a slow connection (BNGE_NET_MBPS=1,
        2026-11-04). The read goes on and is kept for the next run; a tile built without it is not cached."""
        try:
            return any(v is None for v in self.gap_answers(keys, src).values())
        except Exception as e:
            log.debug("roadz lidar decision %s: %s: %s", keys, type(e).__name__, e)
            return False

    def _lidar_away(self, keys, src):
        """The cells of keys this server run goes without src for (_lidar_skipped's decision, per cell)."""
        try:
            return {k for k, v in self.gap_answers(keys, src).items() if v is None}
        except Exception as e:
            log.debug("roadz lidar decision %s: %s: %s", keys, type(e).__name__, e)
            return set()

    # ---- heights for a map road ----
    def _dem_raw(self, la, lo):
        """Our DEM's heights at (la, lo) (DEM_ZOOM). Every call is logged while this thread's _tl.dem_log is a list
        (the lidarz builder: where the measuring read the DEM, and what it read there, lidarz.measure)."""
        d = getattr(self.md, "dem", None) if self.md is not None else None
        if d is None and self.md is not None:
            import gradesep
            d = gradesep._dem(self.md)
        if d is None:
            out = np.full(len(np.atleast_1d(la)), np.nan)
        else:
            out = np.asarray(d.sample(np.asarray(la, np.float64), np.asarray(lo, np.float64), DEM_ZOOM), np.float64)
        rec = getattr(_tl, "dem_log", None)
        if rec is not None:
            rec.append((np.array(la, np.float64).ravel(), np.array(lo, np.float64).ravel(), np.array(out).ravel()))
        return out

    def _cell_offset(self, src, key, ln):
        mk = (src, str(key))
        with self._lock:
            if mk in self._off:
                return self._off[mk]
        import revisit
        f0 = (revisit.thread_faults(), revisit.thread_lidar_faults())
        off = None
        if ln is not None and len(ln):
            ground = np.repeat(ln.level == 0, np.diff(ln.off)) & np.isfinite(ln.z)
            gi = np.flatnonzero(ground)
            if len(gi) > 1500:
                gi = gi[:: int(math.ceil(len(gi) / 1500))]
            if len(gi) >= DATUM_NEAR_MIN:
                d = ln.z[gi] - self._dem_raw(ln.lonlat[gi, 1], ln.lonlat[gi, 0])
                d = d[np.isfinite(d)]
                off = float(np.median(d)) if len(d) >= DATUM_NEAR_MIN else None
        if getattr(ln, "short", False) or (revisit.thread_faults(), revisit.thread_lidar_faults()) != f0:
            return off      # (read on short heights, its faults this thread's: this call's alone, as lines'; final #3)
        with self._lock:
            self._off[mk] = off
        return off

    def _rail_topped(self, key, ln):
        """(L,) bool: the measured lines of cell key that are an elevated railway's tracks over a street's bridge, not the
        bridge (RAIL_TOP_*), or None for none. Kept on ln (the same map and DEM as its heights)."""
        got = ln.__dict__.get("_rail_topped", False)
        if got is not False:
            return got
        import revisit
        f0 = (revisit.thread_faults(), revisit.thread_lidar_faults())
        out = None
        if self.md is not None and hasattr(fast._ef, "rail_deck_ends") and (ln.level > 0).any():
            import geodesy
            import roads
            feats = self.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
            rails = []
            sub, cls = (None, None) if feats is None else (feats.attrs.get("subtype"), feats.attrs.get("class"))
            if sub is not None and cls is not None:
                # (by the map's class: a metro line is not among railways.drawn's)
                on = (np.asarray(sub).astype(str) == "rail") & np.isin(np.asarray(cls).astype(str), RAIL_TOP_CLASSES)
                for i in np.flatnonzero(on).tolist():
                    rails += roads._parts_by_level_new(feats, i, "bridge", rngs=roads.tag_level_ranges(feats, i))
            if rails:
                lon0, lat0, lon1, lat1 = key.bounds()
                frame = geodesy.EnuFrame((lat0 + lat1) / 2, (lon0 + lon1) / 2)

                def xy(ll):
                    ll = np.asarray(ll, np.float64)
                    e, n, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
                    return np.ascontiguousarray(np.stack([e, n], 1), np.float64)
                # (the drawn layer's bridge ends, not the measuring one's: this is asked of kept heights too, which must
                # not decode the cell again; an end moved by its road's lanes stays within RAIL_TOP_JOINT_M)
                tips = [p for ring, _h, _l in self._bridge_parts(key, feats) for p in (ring[0], ring[-1])]
                line, z, past = fast._ef.rail_deck_ends(
                    xy(ln.lonlat), np.ascontiguousarray(ln.z), ln.off,
                    [xy(r) for r in rails], xy(tips) if tips else np.zeros((0, 2)), RAIL_TOP_REACH_M, RAIL_TOP_SHARE,
                    RAIL_TOP_JOINT_M)
                if len(line):
                    la, lo, _ = frame.enu_to_geodetic(past[:, 0], past[:, 1], 0.0)
                    g = np.asarray(self._dem_raw(la, lo), np.float64).reshape(len(line), -1)
                    bad = line[np.asarray(z) - g.max(axis=1) >= RAIL_TOP_STEP_M]     # (NaN ground: kept)
                    if len(bad):
                        out = np.zeros(len(ln), bool)
                        out[bad] = True
        if getattr(ln, "short", False) or (revisit.thread_faults(), revisit.thread_lidar_faults()) != f0:
            return out      # (read on short heights or a short ground: this call's alone, as _cell_offset's)
        ln.__dict__["_rail_topped"] = out
        return out

    def _segments(self, frame, src, key, ln):
        """(seg (m, 4), segz (m, 2), line of each segment (m,), vertex xy (n, 2)) of Lines ln in frame, made once."""
        fk = (round(frame.lat0, 9), round(frame.lon0, 9), src, str(key))
        with self._lock:
            got = self._enu.get(fk)
        if got is not None:
            return got
        e, n, _ = frame.geodetic_to_enu(ln.lonlat[:, 1], ln.lonlat[:, 0], 0.0)
        xy = np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], 1)
        cnt = np.diff(ln.off)
        line_of_v = np.repeat(np.arange(len(cnt)), cnt)
        a = np.arange(len(xy) - 1)
        a = a[line_of_v[a] == line_of_v[a + 1]] if len(a) else a
        got = (np.ascontiguousarray(np.hstack([xy[a], xy[a + 1]])),
               np.ascontiguousarray(np.stack([ln.z[a], ln.z[a + 1]], 1)), line_of_v[a], xy)
        if getattr(ln, "short", False):
            return got                  # (a short fit's heights: this call's alone, never memoised; round 2 #3)
        with self._lock:
            self._enu[fk] = got
            while len(self._enu) > MEM_CELLS * 2:
                self._enu.popitem(last=False)
        return got

    def approaches_on_coarse(self, lat, lon):
        """Does a source at (lat, lon) measure approaches where the grading's elevation is coarse (APPROACH_BESIDE:
        Hong Kong's, Grader._obs)? No network."""
        return bool(self.enabled and self.fetcher is not None
                    and any(s in APPROACH_BESIDE for s in sources_at(lat, lon, self.lidar)))

    def observed(self, frame, xy, half, level, name="", info=None, lidar_ground=False, partial=False):
        """Heights (m, geodetic like dem.sample: on our DEM's datum) at the points xy (k, 2) of a map road part in the
        anchor frame, its carriageway half width `half`, level > 0 a bridge, 0 ground, < 0 a tunnel, `name` its map
        name: NaN where no source knows; None when none covers MIN_COVER of it (or it is off). info: a dict the
        caller may pass for what was used (source, coverage, datum offset). partial: a cell whose lidar is not there
        leaves the points in reach of it unknown (NaN), not the whole part (a road system's run is up to 3.4 km:
        #1584, one cell's lidar missing at its far end took a bridge's every height); its fault is said either way."""
        if not self.enabled or self.fetcher is None:
            return None
        xy = np.asarray(xy, np.float64)[:, :2]
        if len(xy) < 2:
            return None
        la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        mid = len(xy) // 2
        # (the lidar's ground lines are the approaches alone: asked for those (lidar_ground), any share of the part;
        # lidar_ground alone asks no vector source either)
        srcs = [s for s in sources_at(float(la[mid]), float(lo[mid]), self.lidar)
                if (s in APPROACH_SOURCES if lidar_ground else (s != "lidar" or level > 0))]
        if not srcs:
            return None
        pad = (half + MATCH_REACH_M) / 111320.0
        keys = sorted(set(mapcells.cells_for_points(la, lo, pad, pad / max(0.05, dmath.cos(math.radians(la[mid]))))),
                      key=str)
        fast.require(NATIVE, "roadz matching")
        d = np.gradient(xy, axis=0)
        qdir = np.ascontiguousarray(d / np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None])
        for src in srcs:
            away = set()                    # (partial: the cells whose lidar is not there)
            some = partial and src == "lidar"
            if src in DEFERRED:             # (this run goes without a cell's lidar: the inference, every process)
                if some:
                    away = self._lidar_away(keys, src)
                    if len(away) == len(keys):
                        return None
                elif self._lidar_skipped(keys, src):
                    return None
            # (Hong Kong's approaches are kept beside its lines, whose ground lines are the government's on the DTM)
            beside = lidar_ground and src in APPROACH_BESIDE
            # (and its own rows, the bridge parts' measured lines, beside them: one surface with the government's)
            rows = level > 0 and not lidar_ground and src in OWN_ROWS
            # (the lines matched: the cell's own, or those kept beside them; _segments keeps each under its tag)
            kinds = ("approaches",) if beside else ("own", "") if rows else ("",)
            sets, cells, ground_ends = {kind: ([], [], [], []) for kind in kinds}, [], []
            missing = False
            for k in keys:
                whole = self.lines(src, k) if k not in away else None
                if whole is None:
                    if some:
                        import revisit      # (said here too: a cell left to the server's prefetch says nothing itself)
                        revisit.fault(lidar=True)
                        away.add(k)
                        continue
                    if src == "tlm":        # (Switzerland's cells not to be had now: the next source, BD TOPO at
                        missing = True      # the French border, else the inference)
                        break
                    if src in DEFERRED:     # (a cell left to the server's prefetch says nothing itself, lines: what
                        import revisit      # is made without its lidar would be kept)
                        revisit.fault(lidar=True)
                    return None             # (incomplete: the inference rather than half a source)
                for kind in kinds:
                    ln = getattr(whole, kind, None) if kind else whole
                    if ln is None or not len(ln):
                        continue
                    tag = src + "+" + kind if kind else src
                    seg, sz, line_of, vxy = self._segments(frame, tag, k, ln)
                    ln_d, at = ln, vxy
                    if kind == "approaches":    # (the datum from the cell's own ground lines: _local_offset)
                        ln_d, vxy = whole, self._segments(frame, src, k, whole)[3]
                    lv = ln.level[line_of]
                    if level > 0 and src in LOOSE_BRIDGES:
                        want = lv >= 0      # (its own heights on a bridge whatever its flag: not a tunnel's)
                    else:
                        want = (lv > 0) if level > 0 else ((lv < 0) if level < 0 else (lv == 0))
                    nm_ok = self._names_ok(tag, k, ln, name)
                    if src == "lidar" and level >= 0:
                        top = self._rail_topped(k, ln)
                        if top is not None:
                            nm_ok = nm_ok & ~top
                    if kind == "approaches":
                        # (the approach going on from this part's own end alone: another road's, beside or over it,
                        # is at another height: a service road under a ramp took the ramp's, 4.4 m up, lab 2026-11-15)
                        ends = at[ln.off[:-1]]
                        nm_ok = nm_ok & (np.minimum(dnp.hypot(*(ends - xy[0]).T), dnp.hypot(*(ends - xy[-1]).T))
                                         <= 2.0 * LIDAR_STEP_M)
                        for j in np.flatnonzero(nm_ok).tolist():
                            v = ln.off[j] + np.flatnonzero(np.isfinite(ln.z[ln.off[j]:ln.off[j + 1]]))
                            if len(v):
                                ground_ends.append((at[v[-1]], ln.lonlat[v[-1]], ln.z[v[-1]]))
                    for got, v in zip(sets[kind], (seg, sz, (want & nm_ok[line_of]).astype(np.uint8), lv)):
                        got.append(v)
                    if kind != "own":
                        cells.append((k, ln_d, vxy))
            segs, segz, oks, lvs = sets["approaches" if beside else ""]
            if missing or not segs:
                continue
            reach = half + (LIDAR_REACH_M if src == "lidar" or beside else MATCH_REACH_M)
            q, seg, ok = np.ascontiguousarray(xy), np.ascontiguousarray(np.vstack(segs)), np.concatenate(oks)
            z, dist = fast._ef.roadz_match(q, qdir, seg, np.ascontiguousarray(np.vstack(segz)), ok, float(reach),
                                           MATCH_COS)
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            tiers = np.concatenate(lvs)[ok > 0]
            if level > 0 and len(tiers) and tiers.min() > 0 and tiers.max() > tiers.min():
                # decks of several tiers (Hong Kong's ELEVATION 1, 2, ...): the same match again, for each station's
                # tier (the tier as the segments' "height"), and never another tier's deck where it only crosses
                tier, _ = fast._ef.roadz_match(q, qdir, seg, np.repeat(np.concatenate(lvs)[:, None], 2, 1).astype(
                    np.float64), ok, float(reach), MATCH_COS)
                fast.require(TIER_NATIVE, "roadz tier crossings")
                z = np.where(fast._ef.tier_crossing_runs(s, np.ascontiguousarray(tier, np.float64),
                                                         TIER_CROSS_M), np.nan, z)
            taken = np.zeros(len(z), bool)
            if rows and sets["own"][0]:
                zo, _ = fast._ef.roadz_match(q, qdir, np.ascontiguousarray(np.vstack(sets["own"][0])),
                                             np.ascontiguousarray(np.vstack(sets["own"][1])),
                                             np.concatenate(sets["own"][2]), OWN_REACH_M, MATCH_COS)
                z, zo = roadzhk.one_surface(s, z, dist, zo)
                taken = np.isfinite(zo)
                z = np.where(taken, zo, z)
            near = np.zeros(len(z), bool)   # (the points a missing cell's lines could be the nearest of)
            if away:
                pad_lon = pad / max(0.05, dmath.cos(math.radians(la[mid])))
                for k in sorted(away, key=str):
                    w, so, e, n = k.bounds()
                    near |= (lo >= w - pad_lon) & (lo <= e + pad_lon) & (la >= so - pad) & (la <= n + pad)
                z = np.where(near, np.nan, z)
            if not np.isfinite(z).any():
                continue
            off = 0.0
            if src != "lidar":
                off = self._local_offset(src, cells, xy, frame)
                if off is None:
                    continue
            if self._approach_off_terrain(ground_ends, xy, reach, off):
                continue                    # (HK_APPROACH_TERRAIN_M)
            if level == 0 and not lidar_ground and src in OTHER_TIER_NEARER:
                other = (np.concatenate(lvs) != 0).astype(np.uint8)
                if other.any():     # (the road's own line of another tier: OTHER_TIER_NEARER)
                    zown, own = fast._ef.roadz_match(q, qdir, seg, np.ascontiguousarray(np.vstack(segz)), other,
                                                     float(reach), MATCH_COS)
                    far = np.isfinite(z) & (np.asarray(dist) >= np.asarray(own) + OTHER_TIER_NEARER_M)
                    if far.any():
                        g = np.asarray(self._dem_raw(la, lo), np.float64) + off
                        with np.errstate(invalid="ignore"):
                            z = np.where(far & (np.abs(z - g) > np.abs(np.asarray(zown) - g) + APPROACH_END_TOL_M),
                                         np.nan, z)
            zc = np.asarray(fast._ef.profile_clean(s, np.ascontiguousarray(z - off), CLEAN_GRADE, CLEAN_SPIKE_M,
                                                   CLEAN_WIN_M, CLEAN_GAP_M, CLEAN_SIGMA_M), np.float64)
            zc[near] = np.nan               # (nor a height drawn over the gap)
            cover = float(np.isfinite(zc[~near]).mean())
            if info is not None:
                info.update(source=src, cover=cover, offset=off, matched=float(np.isfinite(z).mean()))
                if rows:
                    info["own"] = float(taken.mean())
            if cover < (0.0 if (lidar_ground and level == 0) else MIN_COVER) or not np.isfinite(zc).any():
                return None
            return zc
        return None

    def _approach_off_terrain(self, ground_ends, xy, reach, off):
        """Does an approach row's ground end in ground_ends [(anchor frame xy, lon / lat, z)] that lies within reach of
        the part xy stand over HK_APPROACH_TERRAIN_M off our terrain there, after the datum offset off?"""
        for at, ll, z in ground_ends:
            if float(dnp.hypot(*(xy - at).T).min()) <= reach:
                g = float(self._dem_raw(np.array([ll[1]]), np.array([ll[0]]))[0])
                if abs(z - off - g) > HK_APPROACH_TERRAIN_M:
                    return True
        return False

    def _names_ok(self, src, key, ln, name):
        """Per line of ln: may it be the map road called name (name_ok)? Kept per (source, cell, name)."""
        if not name:
            return np.ones(len(ln), bool)
        mk = (src, str(key), name)
        with self._lock:
            got = self._names.get(mk)
        if got is None:
            got = np.array([name_ok(name, ln.name[j], ln.ref[j]) for j in range(len(ln))], bool)
            with self._lock:
                if len(self._names) > 4096:
                    self._names.clear()
                self._names[mk] = got
        return got

    def _local_offset(self, src, cells, xy, frame):
        """The datum offset of a vector source at a part: the median (Z - our DEM) of its ground roads' vertices within
        DATUM_NEAR_M of the part's ends, else the cell's; None when neither has enough."""
        ends = xy[[0, -1]]
        zs, lls = [], []
        for k, ln, vxy in cells:
            ground = np.repeat(ln.level == 0, np.diff(ln.off)) & np.isfinite(ln.z)
            near = ground & (np.minimum(dnp.hypot(*(vxy - ends[0]).T), dnp.hypot(*(vxy - ends[1]).T)) <= DATUM_NEAR_M)
            gi = np.flatnonzero(near)
            zs.append(ln.z[gi])
            lls.append(ln.lonlat[gi])
        z = np.concatenate(zs) if zs else np.zeros(0)
        if len(z) >= DATUM_NEAR_MIN:
            ll = np.concatenate(lls)
            if len(z) > 400:
                sel = np.arange(0, len(z), int(math.ceil(len(z) / 400)))
                z, ll = z[sel], ll[sel]
            d = z - self._dem_raw(ll[:, 1], ll[:, 0])
            d = d[np.isfinite(d)]
            if len(d) >= DATUM_NEAR_MIN:
                return float(np.median(d))
        offs = [self._cell_offset(src, k, ln) for k, ln, _ in cells]
        offs = [o for o in offs if o is not None]
        return float(np.median(offs)) if offs else None


def install(cache_dir, fetcher, md):
    """Make the server's provider (MapData calls it), unless one is there already (tests set their own)."""
    global PROVIDER
    if PROVIDER is None and ON:
        PROVIDER = RoadZ(cache_dir, fetcher, md)
    return PROVIDER
