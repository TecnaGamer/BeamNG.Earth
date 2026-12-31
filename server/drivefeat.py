"""Mapped driving features (the user, 2026-11-22: "feel free to use as many [OSM/Overture data points] as possible if
they would improve the generator"): the switches and the shared rules of the mapped traffic calming, unpaved road
grades and fords, road barriers and gates, road ends (turning circles, mini roundabouts, passing places), mapped stop
/ give-way / zebra markings, railway signals / points / buffer stops and the street lamps' mapped colour, count and
mount. Each one off by default; on, it is a BNE_* build switch (revisit.keyed_env: the plans', facts' and tiles' keys),
and the ones that read the "drive" shards (drivetags.py) put that build in MapData.versions().

Sources: Overture's infrastructure layer (barriers, gates, bollards, cattle grids, height restrictors, highway=stop /
give_way / crossing with crossing:markings, street lamps with their OSM tags) and the weekly drive shards (traffic
calming, turning circles, mini roundabouts, passing places, fords, railway signals / points / buffer stops; the
tracktype / ford / traffic_calming of highway ways).

Switches (environment, read at import):
  BNE_CALMING=on         speed bumps / humps / tables / cushions in the road's graded profile (the physics ground and
                         everything drawn on it), their markings; chicanes / chokers / islands as kerbed build-outs
  BNE_UNPAVED=on         tracktype / smoothness choose an unpaved road's look and roughness; fords dip to water
  BNE_ROAD_BARRIERS=on   gates, lift gates, bollards, cattle grids, height restrictors where mapped on roads
  BNE_ROAD_ENDS=on       turning circles / loops as paved bulbs, mini roundabouts painted, passing places widened
  BNE_NODE_MARKINGS=on   stop lines, give-way lines and zebras at the mapped nodes, every country
  BNE_RAIL_PROPS=on      railway signals, points and buffer stops where mapped
  BNE_LAMP_TAGS=on       the mapped street lamps' light:colour / light:count / lamp_mount
"""
import os  # noqa: F401  (environment for driveinputs.rs)


VERSION = 3                 # the rules' version (MapData.versions()' "drive" entry): bumped when one changes output
                            # (2: BNE_NODE_MARKINGS restyles or drops the junctions' crosswalks by the mapped crossings; 3: mapped turning
                            # circles on through roads at their node and measured size, PR #1595)

SWITCHES = ("BNE_CALMING", "BNE_UNPAVED", "BNE_ROAD_BARRIERS", "BNE_ROAD_ENDS", "BNE_NODE_MARKINGS", "BNE_RAIL_PROPS",
            "BNE_LAMP_TAGS")


_df_api = None
_df_ctx = None


def _df_native():
    global _df_api, _df_ctx
    import fast
    import sys
    fast.require(714, "mapped driving features")
    if getattr(fast._ef, "DRIVE_FEATURES_ABI", None) != 2:
        raise fast.NativeMissing("Rebuild earthfast for mapped driving features. " + fast.REBUILD)
    _df_ctx = sys.modules[__name__]
    _df_api = fast._ef
    return _df_api


# SHARDS and COUNTRY control the drive and border inputs in the cache key.
(CALMING, UNPAVED, BARRIERS, ENDS, MARKINGS, RAIL_PROPS,
 LAMP_TAGS, SHARDS, COUNTRY) = _df_native().df_settings(_df_ctx)


def identity(md):
    """MapData.versions()' "drive" entry (the plans', cell facts' and tiles' keys) while a mapped-feature switch that
    reads data is on: (VERSION, the drive shards' build in use or None, the border data's signature
    (countrybounds.signature) or None); None with them off (nothing keyed: every switch off keeps trunk's keys)."""
    if not (SHARDS or COUNTRY):
        return None
    t = getattr(md, "drive_tags", None) if SHARDS else None
    border = None
    if COUNTRY:
        import countrybounds
        border = countrybounds.signature()      # (may wait for the dataset's manifest: not under a native call)
    return (VERSION, t.known() if t is not None else None, border)


# --- BNE_NODE_MARKINGS: the mapped stop / give-way / zebra nodes as paint (roads.build_tile, every country but Sweden
# and Germany, which read the same nodes their own way) ----------------------------------------------------------------
ARM_NEAR_M = 30.0           # m along a junction arm a mapped stop / give-way node is that arm's
ARM_OFF_M = 3.0             # m off the arm's half width it may stand (mapped on the way, or on the kerb by the sign)
SAME_CROSSWALK_M = 6.0      # m between a mapped zebra and a drawn crosswalk: the same crossing
DOUBLE_DASH = ("GB", "IE", "IM", "JE", "GG")    # TSRGD diagram 1003: the give-way line is a double broken line
D1003_W, D1003_DASH, D1003_GAP, D1003_SEP = 0.20, 0.60, 0.30, 0.30


def _arms_near(arms, pts, spec_of=lambda a: a[1]):
    """The arms (furniture.give_way_arms') with a point of pts (n, 2) within ARM_NEAR_M along their first stretch and
    the arm's half width + ARM_OFF_M off it."""
    return (_df_api or _df_native()).df_arms_near(_df_ctx, arms, pts, spec_of)


def _double_dash(lines):
    """TSRGD 1003's two broken lines (quads (4, 3)) in place of each stop-line row {"a", "b"} (across the lanes coming
    in): 0.6 m marks, 0.3 m gaps, 0.2 m wide, 0.3 m apart."""
    return (_df_api or _df_native()).df_double_dash(_df_ctx, lines)


STYLE_NEAR_M = SAME_CROSSWALK_M     # m from a crosswalk's line (kerb to kerb) a mapped crossing node is that crossing


def restyle(crosswalks, styles):
    """crosswalks (junctions.find's and the mapped zebras: dicts a, b, w; stop lines kept as they are) as the map's
    crossing nodes say they are painted (styles: secrossings.nodes' [(x, y, mapped_style)]): a crosswalk and a node
    each the other's nearest within STYLE_NEAR_M are one crossing; "none" drops the crosswalk (its kerb ramps stay:
    an unmarked crossing's kerbs are lowered too), any other style is kept on it ("style": roads.build_tile draws
    zebra bars without the ladder's lines, a ladder with them, lines as the two lines alone). A crosswalk without such
    a node is drawn as guessed. Ties: the first (the lists' order, the nodes' as read). A new list; the dicts copied
    where changed."""
    import dnp
    import numpy as np
    crosswalks = list(crosswalks)
    idx = [j for j, cw in enumerate(crosswalks) if not cw.get("stop")]
    if not styles or not idx:
        return crosswalks
    P = np.array([(x, y) for x, y, _ in styles], np.float64)
    d = np.empty((len(idx), len(P)))
    for r, j in enumerate(idx):             # (each node's distance to the crosswalk's kerb-to-kerb segment)
        a = np.asarray(crosswalks[j]["a"], np.float64)[:2]
        ab = np.asarray(crosswalks[j]["b"], np.float64)[:2] - a
        L2 = ab[0] * ab[0] + ab[1] * ab[1]
        t = np.zeros(len(P)) if L2 <= 1e-12 else \
            np.clip(((P[:, 0] - a[0]) * ab[0] + (P[:, 1] - a[1]) * ab[1]) / L2, 0.0, 1.0)
        d[r] = dnp.hypot(P[:, 0] - (a[0] + t * ab[0]), P[:, 1] - (a[1] + t * ab[1]))
    best_node = np.argmin(d, axis=1)
    best_cw = np.argmin(d, axis=0)
    drop = set()
    for r, j in enumerate(idx):
        k = int(best_node[r])
        if float(d[r, k]) > STYLE_NEAR_M or int(best_cw[k]) != r:
            continue
        what = styles[k][2]
        if what == "none":
            drop.add(j)
        else:
            crosswalks[j] = {**crosswalks[j], "style": what}
    return [cw for j, cw in enumerate(crosswalks) if j not in drop]


def mapped_marks(roads, found, crosswalks, jlines, signals, country, left_hand):
    """(crosswalks, teeth, jlines, the zebras added) with the mapped nodes' paint added (found: secrossings.nodes of the tile's cells),
    every crosswalk restyled (or dropped where unmarked) by its mapped crossing (restyle):
    a zebra at each mapped striped crossing (secrossings.marked) not already drawn (SAME_CROSSWALK_M), a stop line on
    each junction arm with a mapped stop node that has none, give-way paint on each arm with a mapped give-way node
    (shark's teeth, markings.give_way_lines; TSRGD 1003's double broken line in DOUBLE_DASH countries) in place of a
    drawn stop line there. The other arms and crosswalks as before."""
    return (_df_api or _df_native()).df_mapped_marks(_df_ctx, roads, found, crosswalks, jlines, signals, country, left_hand)


def tile_inputs(md, frame, keys, nodes=None):
    """build_tile's drive= for the road tile of map cells keys: {"marks": secrossings.nodes of them (BNE_NODE_MARKINGS;
    the tile's own nodes when it read them), "nodes": [(x, y, tags, id)] of the drive shards' nodes over the cells (a
    switch that reads them), ascending by id, "infra": infra_points of BARRIER_CLASSES (BNE_ROAD_BARRIERS)}; None with
    every switch off."""
    if not (MARKINGS or SHARDS or BARRIERS):
        return None
    native = _df_api or _df_native()
    # (the reads may wait for a download: not under a native call)
    out = {"marks": None, "nodes": [], "infra": []}
    if BARRIERS:
        out["infra"] = infra_points(md, keys, frame, BARRIER_CLASSES)
    if MARKINGS:
        import secrossings
        out["marks"] = nodes if nodes is not None else secrossings.read(md, frame, keys)
    if SHARDS:
        import drivetags
        t = drivetags.of(md)
        if t is not None and keys:
            out["nodes"] = native.df_node_rows(frame, t.nodes(*native.df_keys_box(keys)))
    return out


# --- the drive nodes' paint in the road tiles (roads.build_tile's teeth): the humps' triangles, mini roundabouts ------
HUMP_MARK_COUNTRIES = ("GB", "IE", "IM", "JE", "GG", "US", "CA", "AU", "NZ")   # TSRGD 1062, MUTCD 3B-29 (an option)
MINI_R = (1.0, 2.0)         # m: a mini roundabout's disc radius, a quarter of its narrowest road's width within this
MARK_REACH_M = 1.5


def tile_teeth(roads, nodes, country, left_hand):
    """[(k, 3) polygons] of white paint for the tile's drive nodes [(x, y, tags, id)] (tile_inputs): with BNE_CALMING
    the triangles on each mapped hump / table / cushion's up-ramps in HUMP_MARK_COUNTRIES (calming.profile_of: its
    ramp and top), with BNE_ROAD_ENDS a mini roundabout's disc (TSRGD 1003.4: a white disc at its middle). The roads
    [(fid, spec, pts (k, 3), lon)] the tile's; paved ones only. [] none."""
    return (_df_api or _df_native()).df_tile_teeth(_df_ctx, roads, nodes, country, left_hand)


# --- BNE_UNPAVED: an unpaved road's mapped grade as its roughness (grading.dirt_bumps' gain) --------------------------
# OpenStreetMap's tracktype (grade1 solid .. grade5 soft) and smoothness (excellent .. impassable): how rough the
# surface damage of grading.dirt_bumps is, 1 = its calibrated minor dirt road. smoothness, where mapped, decides (it is
# the mapper's word on the ride); else tracktype.
TRACK_GAIN = {"grade1": 0.35, "grade2": 0.6, "grade3": 0.9, "grade4": 1.2, "grade5": 1.5}
SMOOTH_GAIN = {"excellent": 0.1, "good": 0.2, "intermediate": 0.45, "bad": 0.8, "very_bad": 1.15, "horrible": 1.5,
               "very_horrible": 1.8, "impassable": 2.0}


# ... and where neither is mapped (sparse data: most of the world's tracks), a plausible default from what is known: the
# surface value (OSM's, else Overture's rule: roads._map_surface_values), else the class
SURFACE_GAIN = {"compacted": 0.4, "fine_gravel": 0.5, "pebblestone": 0.7, "gravel": 0.7, "wbm": 0.6,
                "laterite": 0.8, "unpaved": 0.9, "ground": 1.0, "dirt": 1.0, "earth": 1.0, "soil": 1.0,
                "clay": 1.1, "sand": 0.8, "grass": 1.2, "grass_paver": 0.6, "mud": 1.4, "rock": 1.3, "rocky": 1.3}
# (an unclassified gravel road is often a county road driven at 45-55 mph: a gentle prior; a track the full one)
CLASS_GAIN = {"track": 1.0, "path": 1.0, "unclassified": 0.45, "service": 0.6, "residential": 0.45}
DEFAULT_GAIN = 0.5


def rough_resolve(feats, i):
    """(gain, source rank, confidence) of an unpaved road feature i's roughness, the evidence model's ladder
    (~/bnge-tests/adaptiveplan/PLAN.md 2.1; mapped and inferred kept apart): "S1:smoothness" / "S1:tracktype" /
    "S1:surface" (mapped, confidence 3), "S4:class" (a prior by class, 1), "S5:default" (0). The surface's own source
    (OSM mapped, or filled from the tracktype: drivetags.join's surface_src "S3:tracktype") counts as it is."""
    return (_df_api or _df_native()).df_rough_resolve(_df_ctx, feats, i)


def rough_gain(feats, i):
    """grading.dirt_bumps' gain of road feature i (an unpaved road's: dirt_bumps leaves built roads alone):
    rough_resolve's; None with BNE_UNPAVED off (the road as BNE_DIRT_BUMP has it)."""
    return (_df_api or _df_native()).df_rough_gain(_df_ctx, feats, i)


# --- BNE_UNPAVED: the fords' water (the sea message's River pieces: earthd's river plan) ------------------------------
FORD_REACH_M = 400.0        # m round the player the fords' water is sent (riverlines.RADIUS_M's job for the rivers)
FORD_SIDE_M = 5.0           # m the water reaches past the carriageway's edges either side
FORD_RIVER_DEPTH_M = 0.5    # the River object's own depth below its surface (its shape; the ground decides the rest)


def ford_rivers(md, frame, x, y, ground, raw):
    """[riverlines.River] of the mapped fords within FORD_REACH_M of (x, y): one short piece across the road at each
    (a ford node, or a ford way's middle: calming.ford_ways), its surface calming.FORD_WATER_M over the dipped road's
    graded height there (ground(lat, lon), graded where planned; raw(lat, lon): the DEM, to tell a cell not planned yet:
    no water there until it is), as wide along the road as the dip's water reaches. [] when off or none."""
    if not UNPAVED or md is None:
        return []
    import drivetags
    import mapdata
    native = _df_api or _df_native()
    box, keys = native.df_ford_box(_df_ctx, frame, x, y)
    # (the shards, the cells and the heights may wait for a download: not under a native call)
    t = drivetags.of(md)
    nodes = t.nodes(*box) if t is not None else None
    cells = [md.cell(k, layers=("roads",)).layers.get("roads") for k in keys if md.has(mapdata._key(k), "roads")]
    sites = native.df_ford_sites(frame, nodes, cells)
    return native.df_ford_rivers(_df_ctx, frame, sites, [(ground(s[0], s[1]), raw(s[0], s[1])) for s in sites])


# --- BNE_ROAD_BARRIERS: gates, lift gates, bollards, height restrictors and cattle grids on roads --------------------
# Overture's infrastructure points (barrier subtype; their OSM tags). A barrier is the road's where its point is within
# its carriageway's half width + BARRIER_ON_M of the road's line. Never a closed one on a road the AI drives
# (navgraph.DRIVE classes, not a driveway / parking aisle: the AI graph's own rule): there a gate stands open and the
# bollards stand at the carriageway's edges. Closed (drawn across the road, colliding) only with access=private / no
# on a road the AI graph leaves out.
BARRIER_CLASSES = ("gate", "lift_gate", "swing_gate", "bollard", "height_restrictor", "cattle_grid")
BARRIER_ON_M = 1.0
CLOSED_ACCESS = ("private", "no")
GATE_LEAF_M = 3.6           # tools/build_drive_props.py's field gate leaf
BOOM_M = 4.6                # ... and lift gate boom
HR_WIDTHS = (4, 6, 8, 10)
EDGE_PAD_M = 0.35           # m outside the carriageway's edge a post / cabinet / moved bollard stands
CATTLE_GRID_LEN_M = 2.6     # m along the road (a vehicle grid's 2.4-3 m)
CATTLE_GRID_MAT = "m_metal_grid_drain"      # (stock, driver_training: loaded by roads.lua for the storm drains)


def infra_points(md, keys, frame, classes):
    """[(x, y, class, tags, id)] of the cells' infrastructure points of classes, each once, ascending by id."""
    cells = []
    for key in keys:        # (a cell may wait for a download: not under a native call)
        try:
            cells.append(md.cell(key, layers=("infrastructure",), kind="demand").layers.get("infrastructure"))
        except Exception:
            continue
    return (_df_api or _df_native()).df_infra_points(_df_ctx, cells, frame, classes)


def routed_of(cells):
    """{fid: whether the AI graph drives the road} of road Features cells (navgraph's rule: a DRIVE class, not a
    SKIP_SUBCLASSES subclass)."""
    return (_df_api or _df_native()).df_routed_of(_df_ctx, cells)


def _on_roads(roads, pts):
    """line_feet of pts (m, 2) on the roads' lines: (m, 6) rows, and the roads it indexes."""
    return (_df_api or _df_native()).df_on_roads(_df_ctx, roads, pts)


def _on_ground(frame, elev, rows):
    """The Forest rows of placed props [(group, x, y, yaw, height, r01)] at their ground heights (elev may wait for a
    download: not under a native call)."""
    if not rows:
        return []
    import areaprops
    import numpy as np
    xy = np.array([r[1:3] for r in rows], np.float64)
    return (_df_api or _df_native()).df_prop_rows(rows, areaprops._z(frame, elev, xy[:, 0], xy[:, 1]).tolist())


def barrier_rows(frame, box, points, roads, elev, routed):
    """Forest rows of the barriers on the roads (points: infra_points of BARRIER_CLASSES; roads: build_tile's roads_out
    rows (fid, spec, pts (k, 3), lon); routed: routed_of) with their point in box (x0, y0, x1, y1): a gate's leaf (two
    leaves on a road wider than one), a lift gate's cabinet and boom, a height restrictor's frame (the narrowest
    HR_WIDTHS one spanning the road), bollards. Open / closed as the module says. Cattle grids: cattle_grid_chunks."""
    return _on_ground(frame, elev, (_df_api or _df_native()).df_barrier_rows(_df_ctx, box, points, roads, routed))


def cattle_grid_chunks(points, roads, box):
    """Road chunks (roads.build_tile's) of the cattle grids on the roads: a grid of CATTLE_GRID_MAT across the
    carriageway, CATTLE_GRID_LEN_M along it, flush (draped on the road: no collision of its own)."""
    return (_df_api or _df_native()).df_cattle_grid_chunks(_df_ctx, points, roads, box)


# --- BNE_RAIL_PROPS: railway signals and point machines where mapped (the drive shards' railway nodes) -----------------
SIGNAL_OFF_M = 2.4          # m from the track's axis a signal's mast stands (beside the structure gauge)
DWARF_OFF_M = 1.6
POINT_OFF_M = 1.5           # a point machine beside its switch
RAIL_ON_M = 2.0             # m from a track's line its node is that track's


def _signal_kind(tags):
    """'main' / 'dwarf' / None of a railway=signal node: a ground signal where it is mapped as one (a minor signal
    alone, or railway:signal:*:height / position=ground), else a main mast; overhead / bridge ones: None (their
    gantries are not drawn)."""
    return (_df_api or _df_native()).df_signal_kind(_df_ctx, tags)


def rail_rows(frame, box, nodes, rail_lines, elev, left_running=False):
    """Forest rows of the mapped railway signals and point machines in box (nodes: tile_inputs' drive nodes; rail_lines:
    the tracks' lines (k, 2) in frame): a signal beside its track on the side railway:signal:position says (else the
    right of its direction; left_running: the left), facing the trains railway:signal:direction gives (forward: along the
    way, which the shards do not carry: along the nearest track's own points), a point machine beside each switch."""
    return _on_ground(frame, elev, (_df_api or _df_native()).df_rail_rows(_df_ctx, box, nodes, rail_lines, left_running))


def rail_lines_of(frame, cells):
    """The cells' railway lines (roads layer subtype rail, ground parts) in frame, each feature once."""
    return (_df_api or _df_native()).df_rail_lines_of(_df_ctx, frame, cells)


# --- BNE_LAMP_TAGS: a mapped street lamp's mount, head count and colour (worldprops._street_lamps) --------------------
NO_POST_MOUNTS = ("wall", "wall_mounted", "suspended", "cable", "wire", "ceiling", "building")
LAMP_COLOURS = {"white": "white", "cool_white": "white", "warm_white": "yellow", "yellow": "yellow",
                "orange": "orange", "amber": "orange"}
# (lamp_type: the light's source where no colour is mapped: LEDs and metal halide white, sodium orange)
LAMP_TYPE_COLOURS = {"led": "white", "metal-halide": "white", "metal_halide": "white", "mercury": "white",
                     "fluorescent": "white", "sodium": "orange", "high_pressure_sodium": "orange",
                     "low_pressure_sodium": "orange"}


def lamp_tags(tags):
    """(group, height, colour or None) of a mapped street lamp's tags (worldprops.MAPPED_LAMP_MODELS' posts), None for
    one without a post of its own (lamp_mount on a wall or a wire): light:count 2+ on a plain or straight mast is the
    double-arm post; the colour from light:colour, else lamp_type / light:method (LED, sodium ...)."""
    return (_df_api or _df_native()).df_lamp_tags(_df_ctx, tags)


KERB_KINDS = {"island": 3.0, "choker": 4.0, "chicane": 5.0}


def tile_kerbs(roads, nodes):
    """[(k, 3) outlines] of the kerbed traffic calming on the tile's roads (BNE_CALMING): a mapped island's refuge on
    the centre line, a choker's two build-outs, a chicane's two (earthfast drive_marks kinds 3-5); roads.build_tile
    draws each as a kerbed island (its splitters' curbs)."""
    return (_df_api or _df_native()).df_tile_kerbs(_df_ctx, roads, nodes)
