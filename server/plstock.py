"""Use the same Polish sign artwork for measured signs and the project's generated sign layers."""
from collections import defaultdict
from functools import lru_cache
import hashlib
import dmath
import dnp
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import numpy as np
import plsigns

# Only roles that specify this exact Polish design. The three roundabout roles are independent.
ROLES = {
    "warn.roundabout": "A-8", "mand.roundabout": "C-12", "prio.give_way": "A-7", "prio.stop": "B-20",
    "reg.no_entry": "B-2", "info.dead_end": "D-4a", "info.crossing_right": "D-6",
    "warn.curve_right": "A-1", "warn.curve_left": "A-2", "warn.double_right": "A-3", "warn.double_left": "A-4",
    "warn.signals": "A-29", "info.motorway": "D-9", "info.motorway_end": "D-10",
    "warn.side_right": "A-6b", "warn.side_left": "A-6c",
    "info.living_street": "D-40", "info.living_street_end": "D-41", "info.oneway": "D-3",
    "warn.narrow_both": "A-12a", "info.tunnel": "D-37", "mand.bicycle": "C-13",
    "info.bus_stop": "D-15", "info.parking": "D-18",
}
FURNITURE = {"giveway": "A-7", "stop": "B-20"}
MATCH_M = 12.
# Only variants of the same restriction compete. Starts and ends stay distinct.
LIMITS = ("B-5", "B-7", "B-15", "B-16", "B-17", "B-18", "B-19", "B-33", "B-34", "B-43", "B-44", "C-14", "C-15")
POST = "pl_a_7_c_12"
POST_REACH = 20.  # Allow for a detection upstream of the generated shoulder point.
BUNDLED = (Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) /
           "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/pl_signs")


def approach_distance(row, x, y, yaw, reach, lateral, angle):
    dx, dy = row[1] - x, row[2] - y
    a = dmath.radians(yaw)
    if abs((row[4] - yaw + 180) % 360 - 180) > angle or abs(dx*dmath.cos(a) + dy*dmath.sin(a)) > lateral:
        return dmath.inf
    distance = dmath.hypot(dx, dy)
    return distance if distance <= reach else dmath.inf


def in_country(frame, x, y):
    lat, lon, _ = frame.enu_to_geodetic(x, y, 0.)
    return _in_poland(lon, lat)


def _in_poland(lon, lat):
    return 14. < lon < 25. and 48.9 < lat < 55.1 and plsigns.inside_poland(float(lon), float(lat))


def local_codes(codes, lat, lon):
    """Use the plate positions already projected for terrain sampling, before stacking or matching."""
    return [code if code and _in_poland(x, y) else None for code, y, x in zip(codes, lat, lon)]


class Nearby:
    def __init__(self, rows, anchors=(), templates=None):
        import guardrails
        self.rows = rows
        self.templates = {} if templates is None else templates
        self.items = defaultdict(list)
        groups = guardrails.polish_groups()
        for row in (*rows, *anchors):
            name = row[0] if isinstance(row[0], str) else groups[row[0]]
            self.items[name].append(row)

    def matched(self, code, x, y, yaw):
        # Yield/stop and conflicting values of one restriction describe one control on this approach.
        # Roundabout warning, mandatory circulation and yield are separate controls.
        name = plsigns.group(code)
        if code in ("A-7", "C-12", "B-20") and any(
                dmath.isfinite(approach_distance(r, x, y, yaw, POST_REACH, 4., 40.))
                for r in self.items.get(POST, ())):
            return True
        groups = ("pl_a_7", "pl_b_20") if code in ("A-7", "B-20") else (name,)
        family = "-".join(code.split("-", 2)[:2])
        if family in LIMITS:
            prefix = plsigns.group(family)
            groups = [g for g in self.items if g == prefix or g.startswith(prefix + "_")]
        for g in groups:
            for r in self.items.get(g, ()):
                if dmath.isfinite(approach_distance(r, x, y, yaw, MATCH_M, 2.5, 30.)):
                    return True
        return False


def published_rows(data):
    """Positions and headings of the Polish replacements carried in a road tile's Forest rows."""
    layer = data.get("guardrails") or {}
    groups = {i: name for i, name in enumerate(layer.get("groups", ())) if name.startswith("pl_")}
    if not groups:
        return ()
    return tuple(sorted((groups[row[0]], *row[1:5]) for row in layer.get("items", ()) if row[0] in groups))


def furniture(rows, frame, nearby):
    if not rows:
        return rows
    result = []
    for row in rows:
        code = FURNITURE.get(row[0])
        if not code or not in_country(frame, row[1], row[2]):
            result.append(row)
        elif not nearby.matched(code, row[1], row[2], row[4]):
            localized = [plsigns.group(code), *row[1:6], plsigns.HEIGHT, *row[7:]]
            result.append(localized)
    return result


def ring_entries(roads, ring, frame, bounds):
    """Nominal roadside posts on incoming arms, including split one-way entrances."""
    import furniture
    if not ring:
        return []
    nodes = np.vstack([p[[0, -1], :2] for fid, _, p, _ in roads if fid in ring])
    result = []
    for fid, spec, line, _ in roads:
        if fid in ring or len(line) < 2:
            continue
        for start in (False, True):
            p = line[0 if start else -1, :2]
            if not (bounds[0]-10 <= p[0] <= bounds[2]+10 and bounds[1]-10 <= p[1] <= bounds[3]+10):
                continue
            if (spec.oneway and (spec.dir > 0) == start) or np.min(np.sum(dnp.sq(nodes - p), axis=1)) > 2.5 * 2.5:
                continue
            arm = line if start else line[::-1]
            spot, direction = furniture._at(arm, np.array([min(8., furniture._arclen(arm)[-1] / 2)]))
            side, yaw = furniture.approach_pose(direction[0], furniture.G_YIELD)
            x, y = spot[0, :2] + side * (spec.width / 2 + 1.)
            if in_country(frame, x, y):
                result.append([None, x, y, None, yaw])
    return sorted(result, key=lambda row: tuple(row[1:3]) + (row[4],))


def roundabout_layout(entries, observed, frame, elev, pavement=()):
    """A measured circle or an incoming arm owns one assembly. A yield sign alone cannot identify a roundabout."""
    import guardrails
    import exitsigns
    groups = guardrails.polish_groups()
    circle, priority, stop, pair = (groups.index(g) for g in ("pl_c_12", "pl_a_7", "pl_b_20", POST))
    anchors = list(entries)
    assignments = [[] for _ in anchors]
    use_arm_pose = set()
    remaining = []
    for row in sorted(observed, key=lambda r: (r[0] != circle, tuple(r[:5]))):
        if row[0] not in (circle, priority, stop):
            remaining.append(row)
            continue
        dist, i = min(((approach_distance(a, row[1], row[2], row[4], POST_REACH, 4., 40.), i)
                       for i, a in enumerate(anchors)), default=(dmath.inf, -1))
        if not dmath.isfinite(dist) and row[0] == priority:
            # Two plates at one surveyed spot can inherit different headings from neighbouring road segments.
            dist, i = min(((approach_distance(r, row[1], row[2], row[4], 3., 3., 65.), j)
                           for j, hits in enumerate(assignments) for r in hits if r[0] == circle),
                          default=(dmath.inf, -1))
        if not dmath.isfinite(dist) and row[0] == circle:
            # A detection snapped to the circulating road can face across its own approach.
            # Accept a wider bearing only when there is one plausible incoming arm.
            close = sorted((approach_distance(a, row[1], row[2], row[4], 14., 9., 65.), j)
                           for j, a in enumerate(entries))
            if close and dmath.isfinite(close[0][0]) and (len(close) == 1 or close[1][0] - close[0][0] > 4.):
                dist, i = close[0]
                use_arm_pose.add(i)
        if dmath.isfinite(dist):
            assignments[i].append(row)
        elif row[0] == circle:
            anchors.append(row)
            assignments.append([row])
        else:
            remaining.append(row)
    aliases = []
    needs_ground = []
    for i, (anchor, hits) in enumerate(zip(anchors, assignments)):
        # A mapped STOP is a different priority control; do not infer a yield above it.
        stops = [r for r in hits if r[0] == stop]
        if stops:
            remaining.append(stops[0])
        at = min((r for r in hits if r[0] != stop),
                 key=lambda r: (r[0] != circle, dmath.hypot(r[1]-anchor[1], r[2]-anchor[2])),
                 default=anchor)
        pose = anchor if i in use_arm_pose else at
        # Clear the 0.90 m yield plate plus a 0.15 m gap to the pavement edge.
        if not exitsigns._clear(np.asarray(pose[1:3]), 0.60, pavement):
            if pose is anchor or not exitsigns._clear(np.asarray(anchor[1:3]), 0.60, pavement):
                continue
            pose = anchor
        x, y, z, yaw = pose[1:5]
        a = dmath.radians(yaw)
        fx, fy = round(dmath.cos(a), 6), round(dmath.sin(a), 6)
        group, height = (circle, plsigns.HEIGHT) if stops else (pair, 3.6)
        row = [group, x, y, z if z is not None else 0., yaw, 0., height, 0., fx, fy, 0., -fy, fx, 0., 0., 0., 1.]
        remaining.append(row)
        if z is None and elev is not None:
            needs_ground.append(row)
        aliases.append([group, *anchor[1:5]])
        aliases.extend([group, *r[1:5]] for r in hits if r[0] != stop)
    if needs_ground:
        x, y = np.array([r[1:3] for r in needs_ground]).T
        lat, lon, _ = frame.enu_to_geodetic(x, y, 0.)
        heights = frame.geodetic_to_enu(lat, lon, elev(lat, lon))[2]
        for r, height in zip(needs_ground, heights):
            r[3] = float(height)
    return Nearby(remaining, aliases)


def roads_in_window(feats, raw, window):
    """Cache ground road bounds with the decoded map cell. A new lane or anchor projection replaces the index."""
    cached = getattr(feats, "_pl_road_bounds", None)
    if cached is None or cached[0] is not raw:
        rows = [(fid, xy, meta) for fid, (_, xy, meta, _, _, skips, _) in raw.items()
                if not skips and len(xy) >= 2]
        bounds = np.empty((0, 4), dtype=np.float64)
        if rows:
            xy = np.concatenate([line[:, :2] for _, line, _ in rows])
            starts = np.cumsum([0] + [len(line) for _, line, _ in rows[:-1]])
            bounds = np.column_stack((np.minimum.reduceat(xy, starts, axis=0),
                                      np.maximum.reduceat(xy, starts, axis=0)))
        cached = raw, rows, bounds.T
        feats._pl_road_bounds = cached
    _, rows, (west, south, east, north) = cached
    x0, y0, x1, y1 = window
    pad = plsigns.REACH
    selected = (west <= x1+pad) & (south <= y1+pad) & (east >= x0-pad) & (north >= y0-pad)
    for i in np.flatnonzero(selected):
        fid, xy, meta = rows[i]
        spec = SimpleNamespace(width=2*meta[0], dir=meta[1], oneway=bool(meta[1]))
        yield fid, spec, xy, 0.


def post_layout(md, frame, bounds, elev, context, left_hand, mph, local_roads=()):
    """Place the Polish Forest instances using the road geometry and survey matching."""
    import mapcells
    import roadsigns
    import speedsigns
    x0, y0, x1, y1 = bounds
    pad = 2 * POST_REACH
    window = (x0-pad, y0-pad, x1+pad, y1+pad)
    if context is None:
        import islands
        roads = [(fid, sp, np.asarray(p), lon) for fid, sp, p, lon in local_roads]
        ring = islands.ring_fids(roads)
    else:
        coverage = plsigns._polish_tile_bounds(frame, bounds, pad + 30.)
        if coverage is None:
            return Nearby([])
        west, south, east, north = coverage
        by_id, ring = {}, set()
        for key in mapcells.cells_for_bbox(south, west, north, east):
            try:
                feats = context.cell(key)
            except OSError:
                import revisit
                revisit.fault(here=True)
                continue
            if feats is None or not len(feats):
                continue
            raw = speedsigns._cell_rows(feats, frame, context.urban, context.widths, left_hand, mph)
            ring.update(roadsigns.cell_rings(feats, frame, context.urban, context.widths, left_hand, mph, raw))
            for road in roads_in_window(feats, raw, window):
                by_id.setdefault(road[0], road)
        roads = list(by_id.values())
        ring.intersection_update(by_id)
        if not roads and local_roads:
            import islands
            roads = list(local_roads)
            ring = islands.ring_fids(roads)
            context = None
    found = plsigns.tile_rows(frame, window, roads, elev, getattr(md, "cache_dir", None), getattr(md, "fetcher", None))
    entries = ring_entries(roads, ring, frame, window)
    import guardrails
    circle = guardrails.polish_groups().index("pl_c_12")
    if not entries and not any(row[0] == circle for row in found):
        return roundabout_layout(entries, found, frame, elev)
    import exitsigns
    if context is not None:
        x, y = np.asarray([r[1:3] for r in (*entries, *found)]).T
        lat, lon, _ = frame.enu_to_geodetic(x, y, 0.)
        pavement = exitsigns._outlines(context.pavements(frame, np.c_[lon, lat], left_hand))
    else:
        pavement = exitsigns._outlines([(fid, sp, np.asarray(line), sp.width) for fid, sp, line, _ in roads])
    return roundabout_layout(entries, found, frame, elev, pavement)


def _revision(f):
    st = os.fstat(f.fileno())
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


_plates = {}


def _read_plate(path):
    """Keep the last bytes and digest per resolved model. Inspect the same handle we read."""
    with path.open("rb", buffering=0) as f:
        revision = _revision(f)
        cached = _plates.get(path.name)
        if cached is not None and cached[:2] == (path, revision):
            return cached[2]
        raw = f.read()
        result = raw, hashlib.sha256(raw).hexdigest()
        if _revision(f) == revision:
            _plates[path.name] = path, revision, result
        return result


def _plate_input(code):
    """Recheck the preferred location on every lookup, including after an optional install."""
    import plsignart
    group = plsigns.group(code)
    directory = BUNDLED / "cc-by-sa-2.5" if code == "C-9" else BUNDLED
    file = directory / (group + "_plate.dae")
    try:
        return _read_plate(file)
    except FileNotFoundError:
        user = os.environ.get("BNGE_USER_DIR")
        if not user:
            raise
        file = plsignart.folder(user) / file.name
        return _read_plate(file)


def template_bytes(code):
    return _plate_input(code)[0]


def template_inputs():
    """Pin replacement meshes before the cache lookup so the builder sees the bytes in its key."""
    sources = {}
    hashes = []
    roles = set(ROLES.values())
    for code in sorted(plsigns.supported_codes()):
        if code not in roles and not code.startswith("B-33-"):
            continue
        try:
            raw, digest = _plate_input(code)
        except OSError:
            raw = digest = None
        sources[code] = raw
        hashes.append((code, digest))
    return sources, hashes


# Heights in metres, indexed by earthfast's existing size class. Ordinary signs
# have town/country/major. Speed signs also have a motorway class. These are
# visible heights, so a rounded warning triangle uses less than its nominal side.
_WARNING = (.72542 * 750 / 900, .72542, .72542 * 1050 / 900)
_DISC = (.6, .8, .9, 1.)
_HEIGHTS = {
    "A-7": (.72542, .72542, _WARNING[2]), "B-20": (.8, .8, .9),
    "C-13": (.4, .4, .4), "D-15": (.75, .75, .75),
    "D-9": (1.5, 1.5, 1.5), "D-10": (1.5, 1.5, 1.5),
    "D-37": (.75, .75, 1.125), "D-40": (.6, .6, .6), "D-41": (.6, .6, .6),
}


def plate_height(code, size):
    heights = _HEIGHTS.get(code)
    if heights is None:
        heights = {"A": _WARNING, "D": (.6, .6, .9)}.get(code[0], _DISC)
    return heights[size]


@lru_cache(maxsize=128)
def _parse_template(code, raw, height):
    group = plsigns.group(code)
    mesh = ET.fromstring(raw).find(".//{*}geometry/{*}mesh")
    pos_id = mesh.find("{*}vertices/{*}input").get("source")[1:]
    def array(ident, width):
        elem = mesh.find(f"{{*}}source[@id='{ident}']/{{*}}float_array")
        return np.fromstring(elem.text, sep=" ").reshape(-1, width)
    pos = array(pos_id, 3)
    blocks = mesh.findall("{*}triangles")
    uv = array(blocks[0].find("{*}input[@semantic='TEXCOORD']").get("source")[1:], 2)
    tris, mats, indices = [], [], []
    for b in blocks:
        t = np.fromstring(b.find("{*}p").text, dtype=np.int64, sep=" ").reshape(-1, 3)
        mats.append(b.get("material").removesuffix("-mat"))
        indices.append(np.full(len(t), len(mats)-1, dtype=np.int64))
        tris.append(t)
    face = pos[tris[mats.index(group)].ravel(), 2]
    bottom, top = face.min(), face.max()
    triangles = np.vstack(tris)
    if height is not None and abs(top - bottom - height) > 0.00001:
        if top <= bottom:
            raise ValueError("Empty Polish sign face")
        # The post touches the back at y=-.032. Only triangles fully in front
        # of that plane belong to the plate. Keep UVs, thickness and post fixed.
        plate = np.unique(triangles[(pos[triangles, 1] <= -.032).all(axis=1)])
        scale = height / (top - bottom)
        pos[plate, 0] = pos[plate, 0] * scale
        pos[plate, 2] = top + (pos[plate, 2] - top) * scale
        bottom = top - height
    return pos, triangles, uv, mats, np.concatenate(indices), bottom


def template(code, sources=None, height=None):
    if sources is None:
        return _parse_template(code, template_bytes(code), height)
    if code not in sources:
        sources[code] = template_bytes(code)
    raw = sources[code]
    if raw is None:
        raise FileNotFoundError(code)
    return _parse_template(code, raw, height)


def replacement(code, row, origin, mount=None, geometry=None):
    pos, triangles, uv, mats, indices, bottom = template(code) if geometry is None else geometry
    x, y, zg, zr, tx, ty = row[:6]
    length = dmath.hypot(tx, ty)
    tx, ty = tx / length, ty / length
    px, py, pz = pos.T
    dz = 0 if mount is None else max(zg + 1.2, zr + mount) - zg - bottom
    world = np.column_stack((x - origin[0] + px*ty + py*tx, y - origin[1] - px*tx + py*ty,
                             zg + pz + np.where(pz > 0, dz, 0)))
    return world, triangles, uv, mats, indices


def split(signs, table, codes, nearby, origin, stacked=False):
    """Resolve local_codes after the stock rules ran, retaining stock artwork for unverified variants."""
    keep, parts = [], []
    ready = set(plsigns.supported_codes())
    for i, (s, row, code) in enumerate(zip(signs, table, codes)):
        if not code:
            keep.append(i)
            continue
        yaw = dmath.degrees(dmath.atan2(-s[2], s[3]))
        if nearby.matched(code, s[0], s[1], yaw):
            continue
        if code not in ready:
            keep.append(i)
            continue
        try:
            height = plate_height(code, int(s[5])) if len(s) > 5 else None
            geometry = template(code, nearby.templates, height)
        except (OSError, KeyError, ET.ParseError, AttributeError, IndexError, TypeError, ValueError):
            import revisit
            revisit.fault(here=True)
            keep.append(i)
            continue
        mount = row[9] if stacked else None
        if not stacked and len(row) > 8:
            mount = 2.2 if row[8] else 2.
        parts.append(replacement(code, row, origin, mount, geometry))
    return table[keep], _merge_signs(parts)


def _merge_signs(parts):
    """Join signs in row order, copying each vertex and triangle a bounded number of times."""
    if len(parts) < 2:
        return parts[0] if parts else None
    positions, triangles, uvs, face_materials = [], [], [], []
    material_ids = {}
    offset = 0
    for pos, tri, uv, names, face_ids in parts:
        indices = np.array([material_ids.setdefault(name, len(material_ids)) for name in names], dtype=np.int64)
        positions.append(pos)
        triangles.append(tri + offset)
        uvs.append(uv)
        face_materials.append(indices[face_ids])
        offset += len(pos)
    return (np.vstack(positions), np.vstack(triangles), np.vstack(uvs), list(material_ids),
            np.concatenate(face_materials))
