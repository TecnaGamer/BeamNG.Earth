"""Measured Polish roadside signs. Coordinates are WGS84; absolute bearings face the viewer."""
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import logging
import dmath
import dnp
import os
from pathlib import Path

import numpy as np
import plmapillary
from roadsigns import ON

DATA = Path(__file__).with_name("data") / "pl_signs"
SOURCES = ("mapillary", "wroclaw", "osm")
HEIGHT = 2.75
REACH = 24.0
JUNCTION_MARGIN = 20.


def group(code):
    return "pl_" + code.lower().replace("-", "_").replace(".", "_")


@lru_cache(maxsize=1)
def supported_codes():
    base = tuple(json.loads((DATA / "catalog.json").read_bytes()))
    import plsignart
    user = os.environ.get("BNGE_USER_DIR")
    if not user:
        return base
    root = plsignart.folder(user)
    try:
        ready = json.loads((root / "ready.json").read_bytes())
    except (OSError, ValueError):
        return base
    inventory = json.loads((DATA / "commons.json").read_bytes())
    extra = [code for code, item in ready.items() if code in inventory and code not in base and
             item.get("sha1") == inventory[code]["sha1"] and item.get("group") == group(code) and
             (root / (group(code) + "_plate.dae")).is_file() and (root / (group(code) + "_face_256.dds")).is_file()]
    return base + tuple(sorted(extra))


@lru_cache(maxsize=1)
def catalog():
    return tuple(group(c) for c in supported_codes())


@lru_cache(maxsize=1)
def signature():
    digest = hashlib.sha256()
    digest.update(repr(supported_codes()).encode())
    digest.update((DATA / "prg.npz").read_bytes())
    for name in ("catalog", "mapillary-classes", *SOURCES):
        path = DATA / (name + ".json")
        digest.update(name.encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def _polish_tile_bounds(frame, box, pad=0.):
    """Return the tile's lon/lat bounds inside the Polish survey envelope."""
    x0, y0, x1, y1 = box[:4]
    lat, lon, _ = frame.enu_to_geodetic(np.array([x0-pad, x0-pad, x1+pad, x1+pad]),
                                        np.array([y0-pad, y1+pad, y0-pad, y1+pad]), 0.)
    if not (np.isfinite(lat).all() and np.isfinite(lon).all()):
        return None
    west, east = min(lon), max(lon)
    if east - west >= 180:  # local tile crosses the date line
        return None
    west, south = max(west, 14.), max(min(lat), 48.9)
    east, north = min(east, 25.), min(max(lat), 55.1)
    return (west, south, east, north) if west <= east and south <= north else None


def covers(frame, box):
    bounds = _polish_tile_bounds(frame, box) if ON else None
    return bounds is not None and intersects_poland(bounds)


def live_cells(bounds):
    import mapcells
    west, south, east, north = bounds
    return [key for key in mapcells.cells_for_bbox(south, west, north, east) if intersects_poland(key.bounds())]


@plmapillary.build_inputs()
def cache_parts(frame=None, box=None, rsigns=True, md=None, cache_dir=None):
    if not rsigns or not ON:
        return ()
    if box is not None:
        if isinstance(frame, tuple):
            import geodesy
            frame = geodesy.EnuFrame(*frame)
        if not covers(frame, box):
            return ()
    live = "road-rules"
    if plmapillary.token():
        import plstock
        live = "bundled"
        cache_dir = getattr(md, "cache_dir", cache_dir)
        if cache_dir and box is not None:
            # Road junction furniture looks 20 m into its neighbour. The post layout
            # then searches both arms, and tile_rows adds the survey placement reach.
            bounds = _polish_tile_bounds(frame, box, JUNCTION_MARGIN + 2 * plstock.POST_REACH + REACH)
            digest = hashlib.sha256()
            for key in live_cells(bounds):
                rows = plmapillary.snapshot(key, cache_dir, getattr(md, "fetcher", None))
                digest.update(json.dumps([list(key), rows], separators=(",", ":")).encode())
            live = digest.hexdigest()
    return (("pl_signs", "roundabout-post-v3", signature(), live),)


def cell(lon, lat):
    return dmath.floor(lon * 100), dmath.floor(lat * 100)


@lru_cache(maxsize=1)
def border_bands():
    with np.load(DATA / "prg.npz", allow_pickle=False) as archive:
        edges = archive["edges"]
    low = np.minimum(edges[:, 1], edges[:, 3])
    high = np.maximum(edges[:, 1], edges[:, 3])
    # A margin includes all edges within a metre across a band boundary.
    return {i: edges[(low < (i + 1) / 10 + 0.00002) & (high > i / 10 - 0.00002)].T
            for i in range(dmath.floor(low.min() * 10), dmath.floor(high.max() * 10) + 1)}


def inside_poland(lon, lat):
    edges = border_bands().get(dmath.floor(lat * 10))
    if edges is None:
        return False
    ax, ay, bx, by = edges
    k = (ay > lat) != (by > lat)
    crossing = ax[k] + (lat - ay[k]) * (bx[k] - ax[k]) / (by[k] - ay[k])
    if np.count_nonzero(crossing > lon) % 2 == 0:
        return False
    # Leave room for the whole plate and the millimetre rounding of Forest coordinates.
    # 0.00002 degrees exceeds one metre on both axes throughout Poland.
    pad = 0.00002
    nearby = ((np.minimum(ax, bx) <= lon + pad) & (np.maximum(ax, bx) >= lon - pad) &
              (np.minimum(ay, by) <= lat + pad) & (np.maximum(ay, by) >= lat - pad))
    if not np.any(nearby):
        return True
    start = np.column_stack((ax[nearby] - lon, ay[nearby] - lat))
    delta = np.column_stack((bx[nearby] - ax[nearby], by[nearby] - ay[nearby]))
    length2 = (delta * delta).sum(axis=1)
    t = np.clip(-(start * delta).sum(axis=1) / np.maximum(length2, 1e-30), 0, 1)
    return bool(np.all(dnp.sq(start + t[:, None] * delta).sum(axis=1) > pad * pad))


@lru_cache(maxsize=1024)
def intersects_poland(bounds):
    west, south, east, north = bounds
    if inside_poland((west + east) / 2, (south + north) / 2):
        return True
    for band in range(dmath.floor(south * 10), dmath.floor(north * 10) + 1):
        edges = border_bands().get(band)
        if edges is None:
            continue
        ax, ay, bx, by = edges
        if np.any((np.minimum(ax, bx) <= east) & (np.maximum(ax, bx) >= west) &
                  (np.minimum(ay, by) <= north) & (np.maximum(ay, by) >= south)):
            return True
    return False


@lru_cache(maxsize=1)
def index():
    cells = defaultdict(list)
    # Compare across cell boundaries; retain separately surveyed opposite-facing signs.
    seen = defaultdict(list)
    for source in SOURCES:
        path = DATA / (source + ".json")
        if not path.is_file():
            continue
        records = json.loads(path.read_text(encoding="utf8"))
        allowed = set(supported_codes())
        for ident, lon, lat, code, angle in records:
            if code not in allowed:
                continue
            gx, gy = dmath.floor(lon * 10000), dmath.floor(lat * 10000)
            nearby = (item for i in range(gx - 1, gx + 2) for j in range(gy - 1, gy + 2)
                      for item in seen.get((i, j, code), ()))
            def same(other):
                ox, oy, a, src = other
                if src == source or (a is not None and angle is not None and abs((angle - a + 180) % 360 - 180) > 30):
                    return False
                dx = (lon - ox) * 111320 * dmath.cos(dmath.radians(lat))
                return dmath.hypot(dx, (lat - oy) * 111320) < 2.0
            if any(same(item) for item in nearby):
                continue
            cells[cell(lon, lat)].append((lon, lat, group(code), angle, ident if source == "mapillary" else None))
            seen[gx, gy, code].append((lon, lat, angle, source))
    return dict(cells)


def road_segments(roads, box):
    """Ground carriageway segments near the tile, in matching order for nearest-road ties."""
    starts, ends, widths, directions = [], [], [], []
    for _, spec, points, *_ in roads:
        xy = np.asarray(points, dtype=float)[:, :2]
        if len(xy) < 2:
            continue
        a, b = xy[:-1], xy[1:]
        starts.append(a)
        ends.append(b)
        widths.append(spec.width / 2)
        directions.append(spec.dir if spec.oneway else 0)
    if not starts:
        return None
    counts = [len(a) for a in starts]
    a, b = np.concatenate(starts), np.concatenate(ends)
    low, high = np.minimum(a, b), np.maximum(a, b)
    vector = b - a
    length = dnp.norm(vector, axis=1)
    keep = ((low[:, 0] <= box[2] + REACH) & (high[:, 0] >= box[0] - REACH) &
            (low[:, 1] <= box[3] + REACH) & (high[:, 1] >= box[1] - REACH) & (length > 0.01))
    if not keep.any():
        return None
    return a[keep], vector[keep] / length[keep, None], length[keep], np.repeat(widths, counts)[keep], np.repeat(directions, counts)[keep]


def placement(point, angle, segments, measured=False):
    """Keep a marker on the shoulder. Infer travel from its side only when a side can be resolved."""
    starts, units, lengths, widths, directions = segments
    offsets = point - starts
    along = np.clip((offsets * units).sum(axis=1), 0, lengths)
    deltas = offsets - along[:, None] * units
    squared = (deltas * deltas).sum(axis=1)
    i = squared.argmin()
    distance = dmath.sqrt(squared[i])
    if distance >= REACH:
        return None
    delta, unit, half, oneway = deltas[i], units[i], widths[i], directions[i]
    foot = point - delta
    right = np.array([unit[1], -unit[0]])
    lateral = float(dnp.dot(delta, right))
    if angle is None:
        if oneway:
            travel = unit if oneway > 0 else -unit
        elif abs(lateral) >= 0.8:
            travel = unit if lateral > 0 else -unit
        elif measured:
            travel = unit
        else:
            return None
    else:
        r = dmath.radians(angle)
        travel = np.array([-dmath.sin(r), -dmath.cos(r)])
    if distance < half + 0.45:
        side = lateral if abs(lateral) >= 0.8 else float(dnp.dot(travel, unit))
        point = foot + right * dmath.copysign(half + 0.45, side)
    return point, travel


@plmapillary.build_inputs()
def tile_rows(frame, box, roads, elev, cache_dir=None, fetcher=None):
    if not ON or not plmapillary.token():
        return []
    x0, y0, x1, y1 = box
    bounds = _polish_tile_bounds(frame, box, REACH)
    if bounds is None:
        return []
    west, south, east, north = bounds
    a, b = cell(west, south)
    c, d = cell(east, north)
    records = [r for i in range(a, c + 1) for j in range(b, d + 1) for r in index().get((i, j), ())
               if west <= r[0] <= east and south <= r[1] <= north]
    if cache_dir and fetcher is not None and intersects_poland((west, south, east, north)):
        by_id = {r[4]: r for r in records if r[4]}
        local = [r for r in records if r[4] is None]
        for key in live_cells(bounds):
            for ident, lng, lat_, value in plmapillary.snapshot(key, cache_dir, fetcher):
                if not (west <= lng <= east and south <= lat_ <= north):
                    continue
                code = plmapillary.mapillary_code(value)
                by_id.pop(ident, None)
                if code not in supported_codes():
                    continue
                if not inside_poland(lng, lat_):
                    continue
                name = group(code)
                match = next((r for r in local if r[2] == name and
                              dmath.hypot((r[0]-lng)*111320*dmath.cos(dmath.radians(lat_)),
                                         (r[1]-lat_)*111320) < 2), None)
                if match is not None:
                    local.remove(match)
                by_id[ident] = (lng, lat_, name, match[3] if match else None, ident)
        records = local + list(by_id.values())
    if not records:
        return []
    import guardrails
    import geotiles
    segments = road_segments(roads, box)
    rows = []
    ground_points = []
    for lng, lat, name, angle, mapillary_id in records:
        east, north, _ = frame.geodetic_to_enu(lat, lng, 0.)
        point = np.array([east, north])
        pos = placement(point, angle, segments, measured=bool(mapillary_id)) if segments else None
        if pos is None and mapillary_id:
            # A sign on a cycle path can have no car road. Keep its measured point.
            # Where direction is unresolved the front faces north.
            pos = (point, (0., -1.))
        if pos is None:
            continue
        (x, y), (tx, ty) = pos
        if not geotiles.box_owns(box, float(x), float(y)):
            continue
        la, lo, _ = frame.enu_to_geodetic(np.array([x]), np.array([y]), 0.)
        if not inside_poland(float(lo[0]), float(la[0])):
            continue
        ground_points.append((la[0], lo[0]))
        fx, fy = round(float(ty), 6), round(float(-tx), 6)
        rows.append([guardrails.polish_groups().index(name), round(float(x), 3), round(float(y), 3), 0.,
                     round(dmath.degrees(dmath.atan2(fy, fx)), 2), 0., HEIGHT, 0., fx, fy, 0., -fy, fx, 0., 0., 0., 1.])
    if rows and elev is not None:
        la, lo = np.asarray(ground_points).T
        heights = frame.geodetic_to_enu(la, lo, elev(la, lo))[2]
        for row, height in zip(rows, heights):
            row[3] = round(float(height), 3)
    return rows


def road_layer(frame, box, roads, elev, md, props, guardrail_rows, urban=None, widths=None, left_hand=False, mph=False):
    """Add measured signs owned by this tile and localize its generated junction furniture."""
    if not covers(frame, box):
        return props
    import geotiles
    import plstock
    # Junction furniture may extend 20 m into the next tile.
    pad = JUNCTION_MARGIN
    window = (box[0]-pad, box[1]-pad, box[2]+pad, box[3]+pad)
    try:
        source = getattr(md, "highway_signs", None)
        context = source.context(urban, widths) if source is not None else None
        layout = plstock.post_layout(md, frame, window, elev, context, left_hand, mph, roads)
    except (OSError, ValueError) as error:
        import revisit
        revisit.fault(here=True)
        logging.getLogger(__name__).warning("Using generated Polish junction signs: %s", error)
        layout = plstock.Nearby([])
    guardrail_rows.extend(r for r in layout.rows if geotiles.box_owns(box, r[1], r[2]))
    return plstock.furniture(props, frame, layout)
