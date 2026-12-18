"""Ground-level walking and cycling geometry for surfaces and lights."""
import math
from typing import NamedTuple

import numpy as np

import dmath
import mapgeom
import roads


WIDTH = {"footway": 1.4, "path": 1.2, "cycleway": 2.0, "pedestrian": 3.0}
EXCLUDE = {"sidewalk", "crossing", "crosswalk", "cycle_crossing", "traffic_island", "link", "stairs", "steps"}
# An unlabelled line following the roadside can be a separately surveyed sidewalk.
VERGE_M = 4.0
PARALLEL = dmath.cos(dmath.radians(35))


class PathPart(NamedTuple):
    fid: str
    xy: np.ndarray  # original ground path, including portions excluded by verges
    width: float
    material: str
    runs: list[tuple[float, float, np.ndarray]]  # start and end chainage, accepted polyline


def profile(f, i):
    cls = str(f.attrs["class"][i])
    if cls not in WIDTH or f.kind[i] != mapgeom.LINE or roads.unbuilt(f, i):
        return None
    for key in ("subclass", "osm_footway", "osm_cycleway", "osm_path"):
        col = f.attrs.get(key)
        if col is not None and str(col[i]) in EXCLUDE:
            return None
    sub = f.rules.get("subclass")
    if sub is not None and any(sub.value[j] in EXCLUDE for j in sub.rows(i)):
        return None
    width = roads._osm(f, "width", i, .4, 12.)
    if width is None:
        try:
            width = float(roads._rule_value(f.rules.get("width"), i))
        except (ValueError, TypeError):
            width = None
    if width is None or not .4 <= width <= 12.:
        width = WIDTH[cls]
    raw = roads._map_surface_value(f, i)
    kind = roads.surface_kind("track" if cls == "path" else cls, raw)
    return width, kind


def _outside_verges(xy, width, starts, delta, lengths, radii, bounds):
    """Discard only the portions that run along an existing street. Perpendicular entrances can meet it."""
    lo, hi = xy.min(axis=0) - width / 2, xy.max(axis=0) + width / 2
    near = np.flatnonzero((bounds[:, 0] <= hi[0]) & (bounds[:, 1] <= hi[1])
                         & (bounds[:, 2] >= lo[0]) & (bounds[:, 3] >= lo[1]))
    if not len(near):
        return [(0., math.inf, xy)]
    xyz = roads.densify(np.c_[xy, np.zeros(len(xy))], 1.)
    step = np.diff(xyz[:, :2], axis=0)
    mid = xyz[:-1, :2] + step * .5
    step_x, step_y = step.T
    size = np.sqrt(step_x * step_x + step_y * step_y)
    keep = size > 1e-8
    # Test segments in batches, with bounded temporary arrays even for long paths.
    # Rounded ends still exclude parallel sidewalks at street bends and junctions.
    for first in range(0, len(near), 32):
        j = near[first:first + 32]
        unit_x, unit_y = (delta[j] / lengths[j, None]).T
        reach = radii[j] + width / 2
        reach2 = reach * reach
        for offset in range(0, len(mid), 1024):
            idx = np.flatnonzero(keep[offset:offset + 1024]) + offset
            rel_x = mid[idx, None, 0] - starts[j, 0]
            rel_y = mid[idx, None, 1] - starts[j, 1]
            along = rel_x * unit_x + rel_y * unit_y
            across = rel_x * unit_y - rel_y * unit_x
            past_end = np.maximum(np.maximum(-along, along - lengths[j]), 0.)
            # Keep the two products and the addition separate at the angular cutoff.
            dot = step_x[idx, None] * unit_x + step_y[idx, None] * unit_y
            parallel = np.abs(dot) >= PARALLEL * size[idx, None]
            keep[idx] &= ~np.any(parallel & (across * across + past_end * past_end <= reach2), axis=1)
    if keep.all():
        return [(0., math.inf, xy)]
    switches = np.flatnonzero(np.diff(np.r_[False, keep, False]))
    chain = np.r_[0., np.cumsum(size)]
    return [(chain[a], chain[b], xyz[a:b + 1, :2])
            for a, b in switches.reshape(-1, 2) if size[a:b].sum() >= 1.]


def keep_outside(points, blockers, radii=None):
    """Keep footprints off accepted strips, including their rounded ends and bends.

    With no radii this is a point test. Vegetation supplies its ground clearance radius;
    checking only its centre lets a bush beside a narrow path cover the paving.
    """
    import fast
    if not blockers or not len(points):
        return np.ones(len(points), bool)
    points = np.ascontiguousarray(points, np.float64)
    if radii is None:
        return ~np.asarray(fast._ef.inside_blockers(points, *roads._blocker_segments(blockers)), bool)
    radii = np.broadcast_to(np.asarray(radii, np.float64), (len(points),))
    x, y = points.T
    left, right = x - radii, x + radii
    bottom, top = y - radii, y + radii
    keep = np.ones(len(points), bool)
    for line, half in blockers:
        line = np.ascontiguousarray(line, np.float64)
        if len(line) < 2:
            continue
        xmin, ymin = line.min(0) - half
        xmax, ymax = line.max(0) + half
        near = np.flatnonzero(keep & (right >= xmin) & (left <= xmax) & (top >= ymin) & (bottom <= ymax))
        if len(near):
            keep[near] = fast._ef.polyline_dist(line, points[near]) > half + radii[near]
    return keep


def parts(frame, box, cells, urban=None, widths=None, quick=False):
    """Ground paths near a square, with accepted runs measured from the original path origin."""
    x0, y0, x1, y1 = box
    nearby = []
    for f in cells:
        if f is None or not len(f) or "class" not in f.attrs:
            continue
        boxes = f.boxes(frame)
        indices = np.flatnonzero((boxes[:, 0] <= x1 + roads.NEAR_M) & (boxes[:, 2] >= x0 - roads.NEAR_M)
                                 & (boxes[:, 1] <= y1 + roads.NEAR_M) & (boxes[:, 3] >= y0 - roads.NEAR_M))
        if len(indices):
            nearby.append((f, indices))
    # No class accepted by profile() in reach means no verges to build. Keep all
    # nearby streets, including those from cells preceding the first path.
    if all(WIDTH.keys().isdisjoint(f.attrs["class"][indices].tolist()) for f, indices in nearby):
        return []

    parts_of = roads.quick_ground_parts if quick else roads.ground_parts
    candidates, segments, half = [], [], []
    seen = set()
    placement = roads.placement_context(cells, urban, widths)
    for f, indices in nearby:
        specs = roads.road_specs(f, urban, widths)
        for i in indices:
            fid = str(f.ids[i])
            if fid in seen or ("subtype" in f.attrs and f.attrs["subtype"][i] != "road"):
                continue
            seen.add(fid)
            sp = specs[i]
            style = profile(f, i) if sp is None else None
            if sp is None and style is None:
                continue
            for ring in parts_of(f, i):
                if sp is not None:
                    ring = placement.ring(frame, f, i, ring, sp, fid)
                xy = np.column_stack(mapgeom.enu_xy(f, frame, ring))
                if len(xy) < 2:
                    continue
                if sp is None:
                    candidates.append((fid, xy, *style))
                else:
                    edge = max((w.setback + w.width for _, w in sp.street.walks()), default=0.) if sp.street else sp.walk
                    radius = sp.width / 2 + max(VERGE_M, edge)
                    segments.append(np.column_stack((xy[:-1], xy[1:])))
                    half.append(np.full(len(xy) - 1, radius))
    if not segments or not candidates:
        return [PathPart(fid, xy, width, kind, [(0., math.inf, xy)]) for fid, xy, width, kind in candidates]
    seg = np.concatenate(segments)
    delta = seg[:, 2:] - seg[:, :2]
    dx, dy = delta.T
    lengths = np.sqrt(dx * dx + dy * dy)
    valid = lengths > 1e-8
    a, b, delta, lengths, radii = seg[valid, :2], seg[valid, 2:], delta[valid], lengths[valid], np.concatenate(half)[valid]
    bounds = np.c_[np.minimum(a, b) - radii[:, None], np.maximum(a, b) + radii[:, None]]
    return [PathPart(fid, xy, width, kind, _outside_verges(xy, width, a, delta, lengths, radii, bounds))
            for fid, xy, width, kind in candidates]


def blockers(parts):
    return [(xy, part.width / 2) for part in parts for _, _, xy in part.runs]


def cell_parts(bounds, cells, urban=None, widths=None):
    """Prepare the accepted walking and cycling strips around a vegetation cell."""
    import geodesy
    lon0, lat0, lon1, lat1 = bounds
    frame = geodesy.EnuFrame((lat0 + lat1) / 2, (lon0 + lon1) / 2)
    e, n, _ = frame.geodetic_to_enu(np.array([lat0, lat1]), np.array([lon0, lon1]), 0.)
    box = (min(e), min(n), max(e), max(n))
    return frame, box, parts(frame, box, cells, urban, widths)
