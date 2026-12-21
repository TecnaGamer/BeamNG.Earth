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
border roads keep the stock pass, as indiaroads does). Without the border data (Absent) nothing changes. The flag is
read at process start and is in every cache key (revisit.code_key, the code hash covers this module); the props are
in the geotiles, keyed by the code, so no format number moves.

Assets: tools/build_india_walls.py writes in_walls/bne_in_wall_<style>.dae (PANEL_M long) and inWallAssets.lua;
trees.lua registers them like the French panels. Sources: the dimensions are the common practice of PWD / CPWD
boundary walls (230 mm brick wall on a 300 mm plinth, 350 mm piers at 3 m, 1.8 m high); estimates, not surveyed.
"""
import os

import numpy as np

ON = os.environ.get("BNE_IN_SCENERY", "on").lower() not in ("off", "0", "false", "no")
VERSION = "in-scenery-v3"      # 2: poles, street lights and stop signs (in the road tiles' keys with pole_profile); 3: the walls on the estimated plot (fences.indian_rows)
BOX = (6.0, 68.0, 37.5, 97.5)       # (lat0, lon0, lat1, lon1): India's extent, a cheap pre-check before the borders

# style -> panel height (m); the group is "in_wall_<style>" (inWallAssets.lua)
WALLS = {"plaster": 1.8, "ochre": 1.8, "brick": 1.7, "grill": 1.9}
PALETTE = ("plaster", "plaster", "plaster", "ochre", "grill", "grill", "brick", "plaster")   # (an unmapped wall's mix)
GATE_HALF_M = 1.5           # m each side of the entry: a 3 m gate, a car's width with room
# the estimated plot (fences.indian_rows): its front line this far behind the kerb (a drain's width), its sides this
# far past the house at most when no neighbour bounds it, its depth to the house's rear at most this, a front shorter
# than this not walled (two panels), and this share of the plots left open
FRONT_SETBACK_M, SIDE_MAX_M, PLOT_DEPTH_MAX_M, MIN_FRONT_M, PLOT_SKIP = .8, 4., 25., 4.4, .03
MAX_MAPPED_H = 2.6          # m: a mapped wall taller than this is a compound of another kind, left to the stock pass


def indian_point(lat, lon):
    """Whether (lat, lon) is in India by the country borders (None where the data is absent or the point is not)."""
    if not ON or not (BOX[0] <= lat <= BOX[2] and BOX[1] <= lon <= BOX[3]):
        return False
    import countrybounds
    return countrybounds.bundled().at(float(lat), float(lon)) == "IN"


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
