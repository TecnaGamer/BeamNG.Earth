"""India's roadside scenery (BNE_IN_SCENERY, on by default): compound walls where the stock pass drew a US yard fence
or nothing; concrete utility poles, steel street lights and the octagonal STOP in place of the US wooden pole, cobra-head
lamp and MUTCD sign (furniture_rows, poleprofiles.selector / lamp_country_selector: India's gate beside the European
modes, whatever --regional-poles says).

An Indian plot is walled on its street front: a 1.7-1.9 m plastered or exposed-brick masonry wall on a plinth, piers
every few metres, a concrete coping, often a steel grill over a dwarf wall, and a gate wide enough for a car. The stock
pass gives a pitched-roof house a 30 % chance of the East Coast USA low wooden fence (buildings._front_fence) and
drops every mapped barrier=wall; the French pass (fences.inferred_rows, PR #505) infers a front boundary from the
house, the street and the sidewalk. India takes the French machinery with its own panels (WALLS), its own palette
(panel) and no garden test: the wall stands whatever the ground behind it, so the French greenness gates are off.

Gate: a tile is Indian (indian_tile) when its centre is in BOX and the country borders say "IN" (countrybounds; the
border roads keep the stock pass, as indiaroads does); a compound wall also needs its house inside India (indian_points:
a border tile holds houses of both countries). Without the border data (Absent) nothing changes. The flag is
read at process start and is in every cache key (revisit.code_key, the code hash covers this module); the props are
in the geotiles, keyed by the code, so no format number moves.

Kilometre stones (stones): a 1 m stone with a rounded top every kilometre along a rural National (trunk, motorway: the
yellow top) or State Highway (primary: the green top) on its left verge (left-hand traffic), the road's class standing
for its ref (the specs carry no ref). Kerbs (paint_kerbs): the medians', junction returns' and islands' kerbs painted in
0.5 m black and yellow bands (IRC:35 / IRC:67 practice), the sidewalk mesh's curb strip in bne_in_kerb (sidewalks.py).
Bus shelters (SHELTER): the Yatri Pratikshalaya, a steel-framed shelter with a curved roof, side panels and a bench on a
concrete plinth (Mohit_3dWorld's CC BY model, CREDITS.md), in place of the stock glass one (shelters.shelter_for).

Assets: tools/build_india_walls.py writes in_walls/bne_in_wall_<style>.dae (PANEL_M long) and inWallAssets.lua;
trees.lua registers them like the French panels; tools/build_india_props.py (with tools/blender_india_props.py in
Blender) the stones (in_stones/), the shelter (in_shelters/), the kerb's texture (in_kerbs/) and inPropAssets.lua. Sources: the dimensions are the common practice of PWD / CPWD
boundary walls (230 mm brick wall on a 300 mm plinth, 350 mm piers at 3 m, 1.8 m high); estimates, not surveyed.
"""
import os

import numpy as np

ON = os.environ.get("BNE_IN_SCENERY", "on").lower() not in ("off", "0", "false", "no")
VERSION = "in-scenery-v12"      # 2: poles, street lights and stop signs (in the road tiles' keys with pole_profile); 3: the walls on the estimated plot (fences.indian_rows); 4: kilometre stones (stones), black-and-yellow kerbs (paint_kerbs) and the RCC bus shelter (SHELTER); 5: the stones and shelter as Blender-made shapes (tools/blender_india_props.py), the shelter's footprint changed; 6: no street wall for a house more than FRONT_DEPTH_MAX_M behind it; 7: no front-line panel in a junction's mouth (MOUTH_REACH_M, MOUTH_SPREAD_DEG), none more than ORPHAN_GAP_M from its house, and no run of fewer than MIN_RUN_PANELS left of a cut piece; 8: nor a side wall's panel in the mouth; 9: a plain continuation (two ways of one road meeting end to end) is no mouth, ORPHAN_GAP_M 10; 10: a house with a yard (in_house, #1841) is told of its wall (fences._tell_house_of_wall: walled, the yard cut back to the wall's inner face); the walls themselves are unchanged; 11: no compound wall for a house across the border (indian_points); 12: the mapped utility poles are India's concrete ones too (mappedpoles)
BOX = (6.0, 68.0, 37.5, 97.5)       # (lat0, lon0, lat1, lon1): India's extent, a cheap pre-check before the borders

# style -> panel height (m); the group is "in_wall_<style>" (inWallAssets.lua)
WALLS = {"plaster": 1.8, "ochre": 1.8, "brick": 1.7, "grill": 1.9}
PALETTE = ("plaster", "plaster", "plaster", "ochre", "grill", "grill", "brick", "plaster")   # (an unmapped wall's mix)
GATE_HALF_M = 1.5           # m each side of the entry: a 3 m gate, a car's width with room
# the estimated plot (fences.indian_rows): its front line this far behind the kerb (a drain's width), its sides this
# far past the house at most when no neighbour bounds it, its depth to the house's rear at most this, a front shorter
# than this not walled (two panels), and this share of the plots left open
FRONT_SETBACK_M, SIDE_MAX_M, PLOT_DEPTH_MAX_M, MIN_FRONT_M, PLOT_SKIP = 1.2, 4., 25., 4.4, .03
FRONT_DEPTH_MAX_M = 9.     # a house further back than this from its street line stands in an open yard or lot: no plot walls
                           # (at 25 m, U-shaped walls stood in open ground at Shahjahanpur's old town)
# no panel of a front line within MOUTH_REACH_M of the carriageway edges of two roads whose directions differ by more
# than MOUTH_SPREAD_DEG (a corner or bell-mouth), none over ORPHAN_GAP_M from its own house, and a
# piece cut by either left with fewer than MIN_RUN_PANELS panels loses them (no single stub)
MOUTH_REACH_M, MOUTH_SPREAD_DEG, ORPHAN_GAP_M, MIN_RUN_PANELS = 4., 30., 10., 2    # (10 >= hypot(FRONT_DEPTH_MAX_M, SIDE_MAX_M): a corner front panel stays joined)
# the wall's real half thickness (tools/build_india_walls.py: the pier's cap, PIER + .03), the gap left before it,
# the shortest yard kept and the room a yard's tree has behind that wall
WALL_HALF_M, YARD_GAP_M, YARD_MIN_M, YARD_TREE_M = .20, .05, 1., 1.
MAX_MAPPED_H = 2.6          # m: a mapped wall taller than this is a compound of another kind, left to the stock pass


def indian_point(lat, lon):
    """Whether (lat, lon) is in India by the country borders (None where the data is absent or the point is not)."""
    if not ON or not (BOX[0] <= lat <= BOX[2] and BOX[1] <= lon <= BOX[3]):
        return False
    import germany              # (a lookup that fails: no, and the build is not kept, as buildings._in_india)
    return germany.code_at(lat, lon) == "IN"


def indian_points(frame, points):
    """Per ENU point (n, 2) of the tile's frame: whether it is in India by the country borders (one lookup for all)."""
    points = np.asarray(points, np.float64).reshape(-1, 2)
    if not ON or not len(points):
        return np.zeros(len(points), bool)
    import countrybounds
    lat, lon, _ = frame.enu_to_geodetic(points[:, 0], points[:, 1], np.zeros(len(points)))
    try:
        codes = countrybounds.bundled().codes_at(np.column_stack([lat, lon]))
    except Exception:           # (as a failed indian_point: none, and the build is not kept)
        import revisit
        revisit.fault()
        return np.zeros(len(points), bool)
    return np.array([c == "IN" for c in codes], bool)


def indian_tile(frame, box):
    """Whether the tile's centre lies in India (the tile takes the Indian scenery)."""
    if not ON:
        return False
    lat, lon, _ = frame.enu_to_geodetic((box[0] + box[2]) / 2., (box[1] + box[3]) / 2., 0.)
    return indian_point(float(lat), float(lon))


STOP_GROUP, STOP_H = "eu_stop_vienna", 2.506      # (the European kit's Vienna STOP: India's is the same octagon)
LAMP_CONCRETE_SHARE = 0.2       # (citylamps: most Indian street lights are galvanised steel tubes; some on PSC poles)


def at_frame(frame):
    """x, y, z -> whether the point of the tile's ENU frame is in India (None frame: never)."""
    if not ON or frame is None:
        return lambda x, y, z: False

    def at(x, y, z):
        lat, lon, _ = frame.enu_to_geodetic(x, y, z)
        return indian_point(float(lat), float(lon))
    return at


def furniture_rows(rows, frame):
    """rows (furniture.place's) with the MUTCD stop signs standing in India turned into the Vienna octagon: the group
    and its catalog height; the rest as they are."""
    at = at_frame(frame)
    if not ON or frame is None:
        return rows
    out = []
    for r in rows:
        if r[0] == "stop" and at(float(r[1]), float(r[2]), float(r[3])):
            r = [STOP_GROUP, *r[1:6], STOP_H, *r[7:]]
        out.append(r)
    return out


def panel(cls, tags, fid):
    """The wall style for a boundary: a mapped one by its tags (cls: its class; None where it is not a compound wall:
    a retaining wall, a hedge, a noise barrier), an unmapped one (cls "wall", no tags) from PALETTE by fid's hash."""
    import furniture
    kind = tags.get("barrier") or cls
    if kind == "hedge":
        return None
    mat = tags.get("material", "")
    style = tags.get("fence_type") or tags.get("fence:type") or ""
    wall = tags.get("wall", "")
    if kind == "wall":
        if wall in {"retaining", "retaining_wall", "seawall", "flood_wall", "dyke", "castle_wall", "noise_barrier"}:
            return None
        if mat == "brick" or wall == "brick":
            return "brick"
        if mat in {"concrete", "plaster", "stone", "block", "cement_block", "concrete_block"}:
            return "plaster"
    elif kind in {"fence", "chain_link", "railing", "wall_fence"} or style:
        if style in {"railing", "railings", "wrought_iron", "metal", "bars"} or mat in {"iron", "steel", "metal"}:
            return "grill"
        return "grill"         # (a mapped fence of any other kind: the grill over a dwarf wall, the common city one)
    elif kind != "wall":
        return None
    return PALETTE[int(furniture._h01("in-wall", fid) * len(PALETTE))]


# Kilometre stones (stones): the group by the road's class (trunk / motorway: a National Highway's yellow top; primary:
# a State Highway's green; district roads' black-topped stones are left out), one every STONE_EVERY_M of station on
# the left verge, STONE_OUT_M outside the carriageway's edge, rural roads only, STONE_CLEAR_M from any other prop.
STONE_GROUPS = {"motorway": "in_kmstone_nh", "trunk": "in_kmstone_nh", "primary": "in_kmstone_sh"}
STONE_H = 1.0           # m above the ground (the catalog's height; the shape is buried 0.15 m more)
STONE_EVERY_M, STONE_OUT_M, STONE_CLEAR_M = 1000.0, 1.5, 1.5
STONE_JUNCTION_M = 30.0     # m from any road's end (a junction, its paved mouth wider than the centrelines say)
# the stone's collider in its frame (furniture.COLLISION_BOXES: the face toward local +x, the road)
COLLISION_BOXES = {g: (STONE_H, ((-.15, -.29, -.15, .15, .29, 1.0),)) for g in set(STONE_GROUPS.values())}   # (its base)


def stones(roads, box, frame, clearance=None, others=()):
    """Rows [group, x, y, z, yaw, scale, height, rank] of the kilometre stones of the tile box (x0, y0, x1, y1) along
    roads (build_tile's (fid, spec, centreline (k, 3), lon)): one every STONE_EVERY_M of station from a phase hashed
    from the road's id, on its left verge (a one-way carriageway's, by its direction of travel), its face turned to the
    road; only where the point is in India, STONE_JUNCTION_M from every road's ends, clear of the carriageways (clearance: furniture.RoadClearance; None: one
    of these roads) and STONE_CLEAR_M from the rows of others. Nothing when OFF or without a frame."""
    if not ON or frame is None:
        return []
    import dnp
    import furniture
    at = at_frame(frame)
    picked = [(fid, spec, np.asarray(line, np.float64)) for fid, spec, line, _ in roads
              if spec.cls in STONE_GROUPS and not spec.urban and not spec.link and len(line) >= 2]
    if not picked:
        return []
    if clearance is None:
        clearance = furniture.RoadClearance([(spec.width / 2, np.asarray(pts)) for _, spec, pts, _ in roads
                                             if len(pts) >= 2], bounds=box)
    taken = np.array([[float(r[1]), float(r[2])] for r in others], np.float64).reshape(-1, 2)
    # the junctions: every road's ends (the user's review 2026-12-21: a stone on the paved mouth of a side road)
    ends = np.array([q[:2] for _, _, pts, _ in roads if len(pts) >= 2 for q in (pts[0], pts[-1])],
                    np.float64).reshape(-1, 2)
    rows = []
    for fid, spec, line in picked:
        length = float(furniture._arclen(line)[-1])
        phase = furniture._h01("in-km-stone-v1", fid) * STONE_EVERY_M
        if length < phase:
            continue
        s = phase + STONE_EVERY_M * np.arange(int((length - phase) // STONE_EVERY_M) + 1)
        points, tangents = furniture._at(line, s)
        travel = -1. if spec.dir and int(spec.dir) < 0 else 1.
        for p, d in zip(points, tangents):
            t = d[:2] * travel
            left = np.array([-t[1], t[0]])
            q = p[:2] + left * (spec.width / 2 + STONE_OUT_M)
            if not furniture._owns(box, q[0], q[1]) or not at(float(q[0]), float(q[1]), float(p[2])):
                continue
            if len(taken) and float(np.min(dnp.hypot(*(taken - q).T))) < STONE_CLEAR_M:
                continue
            if len(ends) and float(np.min(dnp.hypot(*(ends - q).T))) < STONE_JUNCTION_M:
                continue
            row = [STONE_GROUPS[spec.cls], round(float(q[0]), 2), round(float(q[1]), 2), round(float(p[2]), 2),
                   round(furniture._yaw(-left[0], -left[1]), 1), 1.0, STONE_H, 0.0]
            if not clearance.clear(row):
                continue
            rows.append(row)
            taken = np.vstack([taken, q[None]])
    return rows


# Kerb paint (paint_kerbs): the walk records whose kerb is painted, and the material (sidewalks.IN_KERB)
PAINTED_FIDS = {"island", "splitter", "ringcurb"}      # (a roundabout's island and outer kerb, a refuge's)


def paint_kerbs(walks, frame, box):
    """Mark the walk records (roads.build_tile's) of an Indian tile whose kerbs are painted black and yellow: the
    medians', the junctions' curb returns and the islands' (walk["paint"] = "in": sidewalks.Builder draws their curb
    strip in IN_KERB); the footways' kerbs stay plain. Returns how many were marked."""
    if not ON or frame is None or not walks or not indian_tile(frame, box):
        return 0
    n = 0
    for wk in walks:
        if "disc" in wk or "town" in wk:
            continue
        if wk.get("median") or "corner" in wk or wk.get("fid") in PAINTED_FIDS:
            wk["paint"] = "in"
            n += 1
    return n


# Bus shelters (shelters.shelter_for): the Yatri Pratikshalaya (tools/build_india_props.py: a steel-framed shelter with a
# curved roof, side panels and a bench on a concrete plinth), open toward its local -x (the street) like the stock ones:
# (group, m from the origin to the street side, to the back, half length, m its base lies under the origin, height)
SHELTER_GROUP = "in_busshelter"
SHELTER_DIMS = (1.3, 1.3, 2.37, 0.0, 2.95)


def shelter():
    """India's bus shelter (shelters.Shelter), or None when OFF."""
    if not ON:
        return None
    import shelters
    return shelters.Shelter(SHELTER_GROUP, *SHELTER_DIMS)
