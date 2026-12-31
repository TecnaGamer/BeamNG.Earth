"""Parking spots for BeamNG's own parked cars (gameplay_parking, the player's traffic settings): curbside
spots along town and city streets, from the sidewalk runs of a road tile (roads.build_tile), and rows of
spots in the mapped parking lots (Overture infrastructure polygons of class "parking").

Stall markings (lot_markings, aisle_markings): the same rows, drawn as white lines on the ground the way
lane lines are (a line_white ribbon in the road mesh). A mapped lot (class "parking", unless its surface
is grass or gravel) gets a divider and a line across the head of each stall. A lot that the map gives
only as its aisles (road subclass parking_aisle) gets the same lines along both sides of each aisle.
The asphalt under them is the ground itself (surface.paint_lots, surface.photo_lots).

The stock system spawns its parked cars onto the spots of a sites object and moves them to spots near the
player as the player drives (the mod's parking.lua feeds it these). Each spot is a row [x, y, z, heading]:
the anchor frame's position of the spot's centre on the road surface, and the direction the parked car
faces (degrees, counter-clockwise from +x); lot spots carry a fifth value, 1 (the mod tags them as lot
spots: either way in, no "street" tracking). Cars park along the curb facing the traffic on their side
(right-hand traffic). Deterministic: the stations are arc lengths along the road, as furniture.py's.
"""
import dataclasses
import math

import numpy as np
import dmath
import dnp  # noqa: F401  (used by parkplan.rs)
from polygon import Path  # noqa: F401  (used by parkplan.rs)

import furniture  # noqa: F401  (used by parkplan.rs)

PARK_CLASSES = {"residential", "tertiary", "secondary", "unclassified", "living_street"}
SPOT_LEN_M = 6.5            # a spot's length along the curb (US parallel parking: 6-7 m)
SPOT_W_M = 2.5              # the stock spot size (city.sites.json: 2.5 x 6 x 3)
CURB_OFF_M = 1.25           # the spot's centre this far from the curb into the road
# Countries whose streets get no curbside spots (their lots' and aisles' spots stay). Japan: on-street parking needs a
# permit and is rare, and the stock parked cars stood along every Yokohama street (615 spots in 16 tiles, 2026-12-20)
NO_CURB_COUNTRIES = frozenset({"JP"})


def curb_parking(country):
    """Does a road tile in country (ISO alpha-2 or None) get curbside spots?"""
    return str(country or "").upper() not in NO_CURB_COUNTRIES
MIN_WIDTH_M = 7.0           # narrower streets: no parking lane
BOTH_SIDES_M = 9.0          # wider streets park on both sides, narrower ones on one (hashed per street)
STREET_SHARE = 0.85         # the share of eligible streets with curbside parking (hashed per street)
CORNER_CLEAR_M = 9.0        # m kept clear of a run's ends (corners, crosswalks; US: 20 ft from a crosswalk)
HYDRANT_CLEAR_M = 4.6       # m kept clear of a hydrant (US: 15 ft)
DRIVE_CLEAR_M = 4.2         # m from a driveway's mouth to a spot's centre




_pk_api = None
_pk_ctx = None


def _pk_native():
    global _pk_api, _pk_ctx
    import sys
    import fast
    fast.require(718, "parking plans")
    if getattr(fast._ef, "PARK_PLAN_ABI", None) != 1:
        raise RuntimeError("Rebuild earthfast for parking plans")
    _pk_ctx = sys.modules[__name__]
    _pk_api = fast._ef
    return _pk_api


def _owns(box, x, y):
    """Is (x, y) the tile's own point (geotiles.box_owns: a geotile's exactly, an anchor tile's half-open box)?"""
    return (_pk_api or _pk_native()).pk_owns(_pk_ctx, box, x, y)

def curb_spots(roads, walks, box, left_hand=False, directions=None):
    """Rows [x, y, z, heading] of the curbside spots of a tile box (x0, y0, x1, y1). roads: build_tile's
    (fid, spec, centreline (k, 3), lon); walks: its sidewalk runs (dicts with fid, pts, side, w). left_hand:
    traffic drives on the left (the car's left side to the curb). directions: fid -> +1 / -1, a one-way street's
    traffic along / against its geometry (Overture's one-way rule; +1 when unknown)."""
    return (_pk_api or _pk_native()).pk_curb_spots(_pk_ctx, roads, walks, box, left_hand, directions)


def clear_of(spots, props, drives):
    """The spots not in front of a hydrant (props rows of group furniture.G_HYDRANT) or a driveway's mouth
    (drives: buildings.doors' driveway chunks, "n" points from the house to the road's edge)."""
    return (_pk_api or _pk_native()).pk_clear_of(_pk_ctx, spots, props, drives)


CAR_HALF_M = (2.4, 0.95)    # m: half a parked car's length and width
WAY_HALF_M = (1.2, 1.3)     # m either side of a road's centre line no car stands in, kerbside and in a car park: a path
                            # of some 2.5 m (a 7 m street with cars along one side has 1.3 m)
WAY_LEVEL_M = 1.5           # m a road over or under a car leaves it be


def clear_ways(spots, near_roads):
    """spots without those whose car would stand in the path along the middle of a road as it is drawn (near_roads:
    roads.build_tile's roads_out): a mapped lot's rows are laid over its whole outline, and stood across the service
    roads through it (GitHub #576); the kerbside ones follow the sidewalk, and where the pavement narrows it brought
    both sides' cars to the middle (a one-way street in New Britain, 0.6 m from its centre line). As they are with a
    kernel from before the check."""
    import fast
    import roads
    lines = [np.asarray(r[2], np.float64)[:, :3] for r in near_roads or ()
             if r[1].kind is not None and r[1].cls not in roads.FOOT_CLASSES and len(r[2]) >= 2]
    if not spots or not lines or not hasattr(fast._ef, "parked_in_way"):
        return spots
    ways = np.ascontiguousarray(np.concatenate(lines)), np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64)
    drop = set()
    for lot, path in enumerate(WAY_HALF_M):
        at = [i for i, r in enumerate(spots) if (len(r) > 4 and r[4] == 1) == bool(lot)]
        if at:
            cars = np.array([(*spots[i][:3], dmath.cos(math.radians(spots[i][3])), dmath.sin(math.radians(spots[i][3])))
                             for i in at], np.float64)
            drop.update(i for i, h in zip(at, fast._ef.parked_in_way(cars, *ways, *CAR_HALF_M, path, WAY_LEVEL_M)) if h)
    return [r for i, r in enumerate(spots) if i not in drop] if drop else spots


LOT_SPOT_W_M = 2.6          # a lot's stall: width along its row ...
LOT_SPOT_D_M = 5.5          # ... and depth (US: 8.5-9 ft x 18 ft)
LOT_AISLE_M = 7.0           # the driving aisle between rows (two-way, 90-degree stalls: ~24 ft)
LOT_MARGIN_M = 0.8          # kept in from the lot's edge
LOT_MAX_PER_TILE = 500
LOT_CLASSES = {"parking"}   # (surface.PARKING_CLASSES: the lots painted asphalt)
# a mapped surface that is not a paved lot (OSM surface= on amenity=parking): no asphalt, no paint
LOT_UNPAVED = {"unpaved", "ground", "dirt", "earth", "mud", "grass", "sand", "soil", "gravel",
               "fine_gravel", "compacted", "woodchips", "grass_paver", "pebblestone"}
# stall paint, the road mesh's line layer (roads.EDGE_LINE's material: solid white, over the asphalt)
STALL_LINE = {"m": "line_white", "tl": 6.4, "p": 2, "w": 0.10}
MIN_MARK_M = 0.4            # a clipped stall line shorter than this is dropped
MARK_EDGE_M = 1e-3          # the tile box is half-open: a line on the far edge belongs to the next tile


def _lot_rows(hw):
    """Offsets across a lot (from its -v edge, which is at -hw) of its stall rows' centres and the side their
    noses point (-1: toward -v), for a lot 2 * hw wide: a single row along the -v edge, then double rows
    back to back, an aisle before each."""
    return (_pk_api or _pk_native()).pk_lot_rows(_pk_ctx, hw)


LOT_ROAD_CLEAR_M = 5.0      # a lot stall whose centre is this close to a public road's centre line is on its lanes: left
                            # out (a parking polygon drawn over a road: parked cars spawned across an Interstate's
                            # lanes, Tann2019 on I-94 / I-90 in Montana, 2026-11-05)


def lot_spots(rings, box, z_at, blockers=(), roads_xy=()):
    """Rows [x, y, z, heading, 1] of the stalls of parking lots (rings: (k, 2) arrays in the anchor frame)
    whose centres are in the tile box: rows along each lot's long side, every stall wholly inside the lot and
    its centre in none of the blockers (building footprints: a garage's ground floor) nor within LOT_ROAD_CLEAR_M of
    a public road (roads_xy: buildings.road_lines in the anchor frame). z_at(x, y) -> the ground (arrays).
    Deterministic."""
    api = _pk_api or _pk_native()
    stalls = api.pk_lot_stalls(_pk_ctx, rings, box, blockers, roads_xy)
    if stalls is None:
        return []
    x, y, headings = stalls
    return api.pk_lot_rows_at(x, y, headings, np.asarray(z_at(x, y), np.float64))


def lot_unpaved(feats, i):
    """A parking polygon whose mapped surface is not a hard lot (grass, gravel, dirt): no asphalt, no stall
    lines. No surface mapped: a paved lot, as the ones the map leaves blank."""
    return (_pk_api or _pk_native()).pk_lot_unpaved(_pk_ctx, feats, i)


def _buried_tags(tags):
    """Do an OSM car park's tags put it under the ground? parking= says so itself (underground; any other value is a lot,
    a deck or a building at or over it); without it location=underground, or a layer or every level under 0."""
    kind = str(tags.get("parking") or "").strip().lower()
    if kind:
        return kind == "underground"
    if str(tags.get("location") or "").strip().lower() == "underground":
        return True
    for key in ("layer", "level"):
        try:
            vals = [float(v) for v in str(tags.get(key) or "").split(";") if v.strip()]
        except ValueError:              # ("-3-0", a range: not all under the ground, or unknown)
            continue
        if vals and max(vals) < 0:
            return True
    return False


def buried(feats):
    """Bool array: the parking polygons of Features feats that are underground car parks (_buried_tags); None when there
    are none. Mapped as an area, such a car park was a lot at the surface over whatever lies on top of it: asphalt,
    stall lines and parked cars on a square's lawns. Kept on feats (immutable, as decoded)."""
    if "_buried_lots" not in feats.__dict__:
        import streetfront
        cls = feats.attrs.get("class")
        out = np.zeros(len(feats), bool)
        if cls is not None and feats.attrs.get("tags") is not None:
            for i in np.flatnonzero(np.isin(cls.astype(str), list(LOT_CLASSES)) & (feats.kind == 3)):
                out[i] = _buried_tags(streetfront.tags_of(feats, i))
        feats.__dict__["_buried_lots"] = out if out.any() else None
    return feats.__dict__["_buried_lots"]


def _surface_lots(feats):
    """feats with its underground car parks no polygons (kind 0), itself without any."""
    if feats is None or not len(feats):
        return feats
    under = buried(feats)
    return feats if under is None else dataclasses.replace(feats, kind=np.where(under, 0, feats.kind))


def lot_rings(frame, feats_list, paved_only=False, bay_rings=None):
    """The parking lot polygons (outer rings) of Overture infrastructure Features, in the anchor frame, without the
    underground car parks (buried). paved_only: grass and gravel lots left out (the stall lines)."""
    feats_list = [_surface_lots(f) for f in feats_list]
    return (_pk_api or _pk_native()).pk_lot_rings(_pk_ctx, frame, feats_list, paved_only, bay_rings)


# (The map cells and the ground can be downloads: they are asked for here, between the kernels' calls, never from a
# Rust frame: an exit unwinds a thread that waits there, tests/test_exit_network.py.)
def _tile_layers(frame, tx, ty, md, layers):
    """The layers ({name: Features}) of the map cells under road tile (tx, ty); None when one cannot be read."""
    import roads
    try:
        return [md.cell(k, layers=layers, kind="demand").layers
                for k in roads.cells_of_tile(frame, tx, ty, margin=0.0)]
    except Exception:
        return None


def _ground_at(frame, elev):
    """z_at(x, y): the anchor frame's up, as the ground drawn (the Earth's curve: raw heights stood a spot ~6 m up
    10 km from the anchor, 18 m at 15 km)."""
    def z_at(x, y):
        la, lo, _ = frame.enu_to_geodetic(np.asarray(x, np.float64), np.asarray(y, np.float64), 0.0)
        return frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2]
    return z_at


def tile_lot_spots(frame, tx, ty, md, elev, items=None, existing=None, separate_bays=False):
    """existing (the tile's other spots) with its lot stalls (aisle_spots' rows, kind 1) inside a building or a
    mapped lot dropped, plus lot_spots of road tile (tx, ty): the lots of the map cells under it (md:
    mapdata.MapData), the tile's buildings (items: buildings.road_tile_items' result, rings tile-local) as blockers,
    elev(lat, lon) the ground."""
    import roads
    box = roads.tile_bbox(tx, ty)
    layers = _tile_layers(frame, tx, ty, md, ("infrastructure", "roads"))
    existing, rings, blockers, roads_xy = (_pk_api or _pk_native()).pk_tile_lots(
        _pk_ctx, frame, box, layers, items, existing, separate_bays)
    if not rings:
        return existing
    return existing + lot_spots(rings, box, _ground_at(frame, elev), blockers, roads_xy)


AISLE_END_M = 6.0           # stalls kept this far from an aisle's ends (its junctions)


def aisle_spots(roads, aisles, box, blockers=(), lots=()):
    """Rows [x, y, z, heading, 1] of 90-degree stalls along both sides of the parking aisles (aisles: their
    fids; Overture maps many lots by their aisles alone), LOT_SPOT_W_M apart at stations of the aisle, clear
    of its ends, of other roads, of buildings (blockers) and of mapped lots (lots: lot_spots covers those);
    nose in, away from the aisle."""
    return (_pk_api or _pk_native()).pk_aisle_spots(_pk_ctx, roads, aisles, box, blockers, lots)


def _hits(paths, pts):
    """Per point of pts (k, 2): does it lie in any of the polygons (Path.contains_points)? One
    contains_points call per polygon whose bounding box meets the points' (not one per point and polygon:
    aisle_spots and lot_markings tested every stall against every building of the tile, 480k calls and
    ~3 s of a Las Vegas road tile's build, 2026-11-01)."""
    return (_pk_api or _pk_native()).pk_hits(_pk_ctx, paths, pts)


def _groups(ok):
    """Inclusive index ranges of consecutive True values in ok."""
    return (_pk_api or _pk_native()).pk_groups(_pk_ctx, ok)


def _clip_seg(a, b, box):
    """The part of segment a..b inside box (x0, y0, x1, y1), or None. a and b are (x, y) or (x, y, z);
    z is lerped. Cohen-Sutherland."""
    return (_pk_api or _pk_native()).pk_clip_seg(_pk_ctx, a, b, box)


def _line_chunk(a, b):
    return (_pk_api or _pk_native()).pk_line_chunk(_pk_ctx, a, b)


def _boxed_chunks(segs, box):
    """2-point line chunks of segs [((x, y, z), (x, y, z))] clipped to the half-open tile box."""
    return (_pk_api or _pk_native()).pk_boxed_chunks(_pk_ctx, segs, box)


def _row_segs(c, u, v, along, off, hw, nose, ok, back):
    """Divider segments and (back) the line across the heads of one stall row. ok: which stalls stand."""
    return (_pk_api or _pk_native()).pk_row_segs(_pk_ctx, c, u, v, along, off, hw, nose, ok, back)


def lot_markings(rings, box, z_at, blockers=()):
    """line_white chunks of the stall lines of parking lots (the rows lot_spots parks cars in): a divider
    between stalls and a line across their heads, each stall wholly inside its lot and its centre in none of
    the blockers (a garage). A back-to-back pair shares one head line. Clipped to the tile box. z_at(x, y)
    the ground. Deterministic."""
    api = _pk_api or _pk_native()
    lines = api.pk_lot_lines(_pk_ctx, rings, box, blockers)
    if lines is None:
        return []
    chunks, pts = lines
    return api.pk_lines_at(chunks, np.asarray(z_at(pts[:, 0], pts[:, 1]), np.float64))


def _aisle_side_segs(line, spec, st, keep, side):
    """Divider and head-line segments along one side of an aisle, for the stations keep marks."""
    return (_pk_api or _pk_native()).pk_aisle_side_segs(_pk_ctx, line, spec, st, keep, side)


def aisle_markings(roads, aisles, box, blockers=(), lots=()):
    """line_white chunks of the stall lines along both sides of the parking aisles (aisles: their fids),
    the rows aisle_spots parks in: clear of the aisle's ends, of other roads, of buildings and of mapped
    lots. Nose away from the aisle. Clipped to the tile box. Deterministic."""
    return (_pk_api or _pk_native()).pk_aisle_markings(_pk_ctx, roads, aisles, box, blockers, lots)


def drop_covered(chunks, rings):
    """The line chunks whose midpoint lies in none of the rings (a mapped lot or a building: that ground
    is marked by lot_markings, or is indoors)."""
    return (_pk_api or _pk_native()).pk_drop_covered(_pk_ctx, chunks, rings)


def finish_markings(frame, tx, ty, md, elev, items=None, marks=(), separate_bays=False):
    """A road tile's stall-line chunks: the aisle lines (marks, from build_tile) that are not inside a
    building or a mapped lot, plus lot_markings of the paved lots under the tile. elev(lat, lon) the ground."""
    import roads
    box = roads.tile_bbox(tx, ty)
    layers = _tile_layers(frame, tx, ty, md, ("infrastructure",))
    rings, blockers = (_pk_api or _pk_native()).pk_tile_paint(_pk_ctx, frame, box, layers, items, separate_bays)
    return drop_covered(marks, blockers + rings) + lot_markings(rings, box, _ground_at(frame, elev), blockers)
