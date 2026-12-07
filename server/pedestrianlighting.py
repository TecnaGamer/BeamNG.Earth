"""Place street lamps beside standalone paths with direct OSM lighting evidence."""

from collections import defaultdict
import logging
import math

import numpy as np

import citylamps
import dnp
import fast
import furniture
import mapcells
import lightingranges
import mapgeom
import pathlayout
import pools
import revisit
import roads

log = logging.getLogger("earthd.pedestrianlighting")

# Spacing and mounting height in metres, by Overture path class.
PROFILES = {"pedestrian": (20.0, 4.0), "footway": (20.0, 4.0), "cycleway": (25.0, 5.0), "path": (20.0, 3.5)}


class Neighbors:
    """Fixed-radius queries over occupied XY buckets."""

    size = 16.0

    def __init__(self):
        self.cells = defaultdict(list)

    def add(self, x, y):
        self.cells[math.floor(x / self.size), math.floor(y / self.size)].append((x, y))

    def near(self, x, y, radius):
        reach2 = radius * radius
        for i in range(math.floor((x - radius) / self.size), math.floor((x + radius) / self.size) + 1):
            for j in range(math.floor((y - radius) / self.size), math.floor((y + radius) / self.size) + 1):
                if any(dnp.sq(a - x) + dnp.sq(b - y) < reach2 for a, b in self.cells.get((i, j), ())):
                    return True
        return False


def stations(xy, spacing, phase, box):
    """Walk full-feature chainage but allocate stations only on segments near the tile."""
    chain = furniture._arclen(xy)
    lo = np.asarray(box[:2]) - roads.NEAR_M
    hi = np.asarray(box[2:]) + roads.NEAR_M
    near = np.all((np.maximum(xy[:-1], xy[1:]) >= lo) & (np.minimum(xy[:-1], xy[1:]) <= hi), axis=1)
    for j in np.flatnonzero(near & (np.diff(chain) > 1e-6)):
        delta = xy[j + 1] - xy[j]
        length = chain[j + 1] - chain[j]
        direction = delta / length
        start, end = 0.0, length
        for axis in range(2):
            if abs(direction[axis]) > 1e-12:
                low, high = sorted(
                    ((lo[axis] - xy[j, axis]) / direction[axis], (hi[axis] - xy[j, axis]) / direction[axis])
                )
                start, end = max(start, low), min(end, high)
        first = math.ceil((chain[j] + start - phase) / spacing)
        stop = math.ceil((chain[j] + end - phase) / spacing)
        for k in range(first, stop):
            yield k, j, xy[j] + (k * spacing + phase - chain[j]) * direction, direction


# Look across the path on both sides. A shoreline ahead of a path ending at a
# beach does not select a verge. Distances include the station halo at tile seams.
SHORE_REACH = 80.0
SHORE_PROBES = np.array([2.0, 4.0, 8.0, 12.0, 18.0, 25.0, 35.0, 50.0, 65.0, SHORE_REACH])


def lake_side(frame, md, centres, normals, offsets):
    """Side of the first lake water across each path, +1 for its normal, -1 opposite."""
    distances = np.column_stack((offsets, np.broadcast_to(SHORE_PROBES, (len(offsets), len(SHORE_PROBES)))))
    probes = centres[:, None, None, :] + normals[:, None, None, :] * (
        np.array([1.0, -1.0])[None, :, None, None] * distances[:, None, :, None]
    )
    points = probes.reshape(-1, 2)
    wet = np.zeros(len(points), bool)
    low, high = points.min(0), points.max(0)
    lat, lon, _ = frame.enu_to_geodetic(
        np.array([low[0], low[0], high[0], high[0]]), np.array([low[1], high[1], low[1], high[1]]), 0.0
    )
    keys = mapcells.cells_for_points(lat, lon)
    for cell in mapcells.load_cells(md, keys, ("water",)):
        f = cell.layers.get("water")
        if f is None or "subtype" not in f.attrs:
            continue
        boxes = f.boxes(frame)
        near = np.all(boxes[:, :2] <= high, axis=1) & np.all(boxes[:, 2:] >= low, axis=1)
        lakes = np.isin(f.attrs["subtype"], ("lake", "reservoir"))
        for i in np.flatnonzero(near & lakes & (f.kind == mapgeom.POLYGON)):
            for part in f.parts(i):
                if not part or len(part[0]) < 3:
                    continue
                outer, *holes = mapgeom.enu_rings(f, frame, part)
                idx = np.flatnonzero(
                    ~wet & np.all(points >= outer.min(0), axis=1) & np.all(points <= outer.max(0), axis=1)
                )
                if not len(idx):
                    continue
                inside = np.asarray(fast._ef.points_inside(outer, points[idx]), bool)
                for hole in holes:
                    inside &= ~np.asarray(fast._ef.points_inside(hole, points[idx]), bool)
                wet[idx[inside]] = True
    wet = wet.reshape(probes.shape[:-1])
    shore = np.where(wet[:, :, 1:], SHORE_PROBES, np.inf).min(axis=2)
    side = np.where(shore[:, 1] < shore[:, 0], -1, 1)
    side = np.where(wet[:, 0, 0], -1, np.where(wet[:, 1, 0], 1, side))
    return np.where(wet[:, 0, 0] & wet[:, 1, 0], 0, side)


def path_sites(parts, cells, box, frame, md=None):
    wanted = {part.fid for part in parts if part.runs}
    if not wanted:
        return
    profiles = {}
    for f in cells:
        if f is None or "osm_way_lit" not in f.attrs:
            continue
        for i, fid in enumerate(f.ids):
            if fid not in wanted or fid in profiles:
                continue
            spans = lightingranges.ranges(f, i, frame)
            lit = spans.has_yes if spans is not None else f.attrs["osm_way_lit"][i] == "yes"
            if lit:
                profiles[fid] = str(f.attrs["class"][i]), spans
    pending = []
    for fid, xy, width, _, runs in parts:
        if fid not in profiles:
            continue
        kind, spans = profiles[fid]
        spacing = PROFILES[kind][0]
        phase = (0.25 + 0.5 * furniture._h01(fid, "lighting")) * spacing
        run = 0
        for k, _, (x, y), (dx, dy) in stations(xy, spacing, phase, box):
            distance = phase + k * spacing
            while run < len(runs) and distance >= runs[run][1]:
                run += 1
            if run == len(runs):
                break
            if distance < runs[run][0]:
                continue
            if spans is not None and spans.at(np.array([x, y])) != "yes":
                continue
            pending.append(((fid, k), (x, y), (-dy, dx), width / 2 + 0.75, kind))
    if not pending:
        return
    centres = np.array([site[1] for site in pending])
    normals = np.array([site[2] for site in pending])
    if md is not None:
        try:
            normals *= lake_side(frame, md, centres, normals, [site[3] for site in pending])[:, None]
        except pools.Abandoned:
            raise
        except Exception as e:
            log.debug("path lighting: shoreline unavailable: %s", e)
            revisit.fault(here=True)  # use the default verge for this build only
    for (key, centre, _, offset, kind), normal in zip(pending, normals):
        if not np.any(normal):
            continue
        yield key, *(centre + normal * offset), furniture._yaw(*-normal), kind


def tile_rows(parts, cells, frame, box, md, elev, props, mapped, rings, clearance, road_rows, country_at):
    candidates = sorted(
        site
        for site in path_sites(parts, cells, box, frame, md)
        if box[0] - 20 <= site[1] <= box[2] + 20 and box[1] - 20 <= site[2] <= box[3] + 20
    )
    if not candidates:
        return []
    paths = pathlayout.blockers(parts)
    # Include the mapped sidewalk on both sides in the footprint exclusion.
    for _, sp, line, _ in road_rows:
        walk = max((w.setback + w.width for _, w in sp.street.walks()), default=0.0) if sp.street else sp.walk
        paths.append((line[:, :2], sp.width / 2 + walk))
    pts = np.array([c[1:3] for c in candidates])
    keep = pathlayout.keep_outside(pts, paths, 0.25)
    lat, lon, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
    z = frame.geodetic_to_enu(lat, lon, elev(lat, lon))[2]
    covered, occupied = Neighbors(), Neighbors()
    for row in mapped or ():
        covered.add(*row[1:3])
    for row in props:
        occupied.add(*row[1:3])
        if row[0] in furniture.LAMP_HEADS or row[0] in furniture.MAPPED_LAMP_HEADS:
            covered.add(*row[1:3])
    # A higher-priority candidate reserves its neighbourhood before tile-local obstacle
    # rejection. This one-hop rule gives both owners the same decision at a seam.
    reserved = Neighbors()
    rows = []
    for ok, (_, x, y, yaw, kind), height in zip(keep, candidates, z):
        if not ok or not math.isfinite(height):
            continue
        spacing, mount = PROFILES[kind]
        competing = reserved.near(x, y, spacing * 0.63)
        reserved.add(x, y)
        if competing or covered.near(x, y, spacing * 0.63) or occupied.near(x, y, 1.5):
            continue
        row = [furniture.G_LAMP, float(x), float(y), float(height), yaw, 1.0, mount, 0.0]
        row = citylamps.localize([row], country_at)[0]
        if clearance and not clearance.clear(row):
            continue
        if furniture._owns(box, x, y):
            rows.append(row)
    posts = furniture.off_buildings(rows, rings, furniture.LAMP_HEADS, clear=0.65)
    return posts + furniture.lamp_lenses(posts)
