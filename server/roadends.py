"""Mapped road ends and roadside pads (BNE_ROAD_ENDS=on, drivefeat.py): OpenStreetMap's highway=turning_circle /
turning_loop nodes at a road's dead end as a paved bulb, highway=passing_place as a lay-by beside a single-track road,
highway=mini_roundabout as its painted disc (roads.build_tile: mini_discs). The pads ride on the rounded corners'
machinery (roadcorners.py): their outlines are "fills" of pseudo-corners in its entry, so the ground paint, the photo's
asphalt, the near tiles' road mask and the trees' clearance take them as they take the corners'; grading.Grader holds
the ground under each at its road's planned height (grade). A circle is centred on the mapped node, whether the road
ends there or continues through it. All pads use earthfast drivefeat.rs drive_pads.

Sizes: a mapped diameter=* (6-40 m), used as drawn for turning circles. Otherwise a turning circle's paved radius
is 13 m in the Americas and Australia and 9 m elsewhere, at least the road's half width + 3 m. A loop is 3 m larger
by default. A passing place 2.5 m wide, 15 m long with 6 m tapers (Highland Council
single-track road guidance). A mini roundabout's disc: 1/4 of the narrower crossing road's width each side, 1-2 m
radius (TSRGD diagram 1003.4 domes 1-4 m across).
"""
import logging
import re

import numpy as np
import dnp

import drivefeat
import drivetags

log = logging.getLogger("earthd.roadends")

NATIVE = 612
REACH_M = 4.0               # tolerance for a node on a road whose current OSM and rendered geometry differ
SEGS = 32                   # a disc's sides
BIG = ("US", "CA", "MX", "AU", "NZ", "BR", "AR", "CL")
R_BIG, R_SMALL, LOOP_EXTRA = 13.0, 9.0, 3.0
PASS_W = 2.5
CIRCLE_KERB_W = 0.30
KIND = {"turning_circle": 1, "turning_loop": 1, "passing_place": 2}


def _diameter(tags):
    try:
        d = float(str(tags.get("diameter", "")).split()[0].replace(",", "."))
    except (ValueError, IndexError):
        return None
    return d if 6.0 <= d <= 40.0 else None


def _circle_diameter(tags):
    unit = re.fullmatch(r"""\s*(\d+(?:[.,]\d+)?)\s*(m|ft|')?\s*""", str(tags.get("diameter", "")))
    if unit is None:
        return None
    val = float(unit[1].replace(",", ".")) * (0.3048 if unit[2] in ("ft", "'") else 1)
    return val if 6.0 <= val <= 40.0 else None


def node_rows(nodes):
    """(m, 6) rows [x, y, kind, radius, side, flags] for drive_pads. Flags: 1 = mapped turning circle
    (through roads too), 2 = measured radius, without the default road-width clearance."""
    import countrybounds
    import europeinfra
    import navgraph
    cb = countrybounds.bundled()
    out = []
    for x, y, tags, _id, la, lo in nodes:
        k = KIND.get(tags.get("highway"))
        if k is None:
            continue
        c = str(cb.at(la, lo) or "").upper()
        if k == 1:
            circle = tags.get("highway") == "turning_circle"
            d = _circle_diameter(tags) if circle else _diameter(tags)
            r = d / 2 if d else (R_BIG if c in BIG else R_SMALL)
            if not circle and not d:
                r += LOOP_EXTRA
            flags = (1 | (2 if d is not None else 0)) if circle else 0
            out.append([x, y, 1.0, r, 0.0, flags])
        else:
            left = c in navgraph.LEFT_HAND or c in europeinfra.LEFT_HAND
            out.append([x, y, 2.0, PASS_W, 1.0 if left else -1.0, 0.0])
    return np.array(out, np.float64).reshape(-1, 6)


def _nodes_ll(lon0, lat0, lon1, lat1):
    t = drivetags.DEFAULT[0] if drivetags.DEFAULT else None
    if t is None:
        return None
    return t.nodes(lat0, lon0, lat1, lon1)


def _pad(poly, kind, fid, centre):
    return {"fills": [np.c_[poly, np.zeros(len(poly))]], "drive_pad": kind, "fid": fid, "centre": np.asarray(centre)}


def corner_pads(rows, frame, driveways=()):
    """roadcorners' pseudo-corners [{"fills": [outline (k, 3)], "drive_pad": kind, "fid", "centre"}] of the road-end
    and passing-place nodes on rows [(fid, spec, pts (k, 3), lon)] (roadcorners._rows, in frame); [] when off, none or
    the shards cannot be had."""
    if not drivefeat.ENDS or not rows or frame is None:
        return []
    xy = np.vstack([np.asarray(r[2], np.float64)[:, :2] for r in rows])
    x0, y0 = xy.min(axis=0) - 20.0
    x1, y1 = xy.max(axis=0) + 20.0
    la, lo, _ = frame.enu_to_geodetic(np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), np.zeros(4))
    got = _nodes_ll(float(np.min(lo)), float(np.min(la)), float(np.max(lo)), float(np.max(la)))
    if not got:
        return []
    got = [g for g in got if g[3].get("highway") in KIND]
    if not got:
        return []
    ll = np.array([[g[1], g[2]] for g in got], np.float64)
    e, n, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
    nodes = [(float(a), float(b), g[3], g[0], float(g[2]), float(g[1])) for a, b, g in zip(np.asarray(e), np.asarray(n), got)]
    import roads
    paved = [r for r in rows if r[1].kind in roads.BUILT]
    if not paved:
        return []
    import fast
    fast.require(NATIVE, "drive_pads")
    lines = [np.ascontiguousarray(np.asarray(r[2], np.float64)[:, :2]) for r in paved]
    half = [float(r[1].width) / 2 for r in paved]
    circle_allowed = [fid not in driveways and spec.cls not in roads.NON_PUBLIC_UNDER and spec.cls != "motorway"
                      for fid, spec, _, _ in paved]
    nodes_of_circles = {(x, y) for x, y, tags, *_ in nodes if tags.get("highway") == "turning_circle"}
    flare_for = getattr(fast._ef, "drive_circle_flare", None)
    if flare_for is None:
        raise fast.NativeMissing(f"Mapped turning circles need the updated drive_pads kernel: {fast.REBUILD}")
    out = []
    mapped = node_rows(nodes)
    candidates = fast._ef.drive_pads(lines, half, mapped, REACH_M, SEGS, circle_allowed)
    found = {tuple(c) for _, _, c in candidates}
    # Prefer the public approach at a bulb, but a mapped circle may itself be on a private driveway.
    private_allowed = [fid in driveways for fid, _, _, _ in paved]
    missing = [node for node in mapped if int(node[5]) & 1 and tuple(node[:2]) not in found]
    if missing and any(private_allowed):
        candidates += fast._ef.drive_pads(lines, half, np.asarray(missing), REACH_M, SEGS, private_allowed)
    for poly, li, c in candidates:
        p = np.asarray(poly, np.float64)
        fid = paved[li][0]
        kind = 1 if len(p) == SEGS else 2
        pad = _pad(p, kind, fid, c)
        if kind == 1:
            pad["radius"] = float(dnp.norm(p[0] - c))
            if tuple(c) in nodes_of_circles and not any(
                    other != fid and ok and roads._seg_dist_min(line, c) <= REACH_M
                    for (other, *_), ok, line in zip(paved, circle_allowed, lines)):
                flare = flare_for(lines[li], c, pad["radius"], half[li], REACH_M, SEGS)
                if flare is not None:
                    outline, cuts = flare
                    pad["fills"] = [np.c_[outline, np.zeros(len(outline))]]
                    pad["flare_cuts"] = {side: (np.asarray(start), np.asarray(tangent), station)
                                         for side, start, tangent, station in cuts}
        out.append(pad)
    return out


def circle_cuts(pads):
    """Point buffers covering the turning circles, for clipping kerbs along the approaching roads."""
    return [(np.repeat(p["centre"][None, :], 2, axis=0),
             p["radius"]) for p in pads]


def circle_edges(pads, rows, box, driveways=(), lowered=False, profiles=None):
    """Raised kerbs on residential turning circles with openings for roads and crossings for driveways."""
    import roads
    if not pads:
        return []
    kerbed = {fid for fid, spec, _, _ in rows if spec.cls in roads.RESIDENTIAL_KERB_CLASSES}
    if profiles is None:
        profiles = {fid: ((1, -1), None) for fid in kerbed}
    clearance = [(fid, pts[:, :2], spec.width / 2 + CIRCLE_KERB_W / 2)
                 for fid, spec, pts, _ in rows if (not lowered or fid not in driveways)
                 and (spec.kind in roads.BUILT or spec.cls in ("service", "track"))]
    crossovers = [(pts[:, :2], spec.width / 2) for fid, spec, pts, _ in rows if lowered and fid in driveways]
    walks = []
    for pad in pads:
        sides, height = profiles.get(pad["fid"], ((), None))
        if not sides:
            continue
        ring = pad["fills"][0]
        flared = "flare_cuts" in pad
        line = (roads.offset_polyline(ring, -CIRCLE_KERB_W / 2) if flared else
                roads.offset_polyline(np.vstack((ring[-1:], ring, ring[:2])), -CIRCLE_KERB_W / 2)[1:-1])
        if not roads._box_meets(line, box):
            continue
        blockers = [(xy, half) for fid, xy, half in clearance if not flared or fid != pad["fid"]]
        for arc in roads.cut_outside(line, blockers, spacing=0.15, min_piece=0.5):
            pieces = [arc]
            if len(sides) == 1:
                # In the road's own oriented frame, clip the perimeter to its tagged side.
                centre = np.asarray(pad["centre"])
                _, _, road, _ = min((r for r in rows if r[0] == pad["fid"]),
                                     key=lambda r: roads._seg_dist_min(r[2][:, :2], centre))
                stations = roads._arc(road[:, :2])
                i = min(len(road) - 2, max(0, int(np.searchsorted(stations, roads._station(road[:, :2], centre))) - 1))
                direction = road[i + 1, :2] - road[i, :2]
                length = dnp.norm(direction)
                if length <= 0:
                    continue
                u = direction / length
                normal = sides[0] * np.array([-u[1], u[0]])
                axes = np.asarray([u, normal])
                local = np.c_[dnp.matmul(arc[:, :2] - centre, axes.T), arc[:, 2]]
                reach = float(np.max(np.abs(local[:, :2]))) + 1.
                pieces = [np.c_[dnp.matmul(part[:, :2], axes) + centre, part[:, 2]]
                          for part in roads.clip_polyline(local, -reach, 0., reach, reach)]
            for run in (run for piece in pieces for run in roads.clip_polyline(piece, *box)):
                edge = {"pts": run, "side": -1, "w": CIRCLE_KERB_W, "fid": pad["fid"],
                        "ramps": [], "caps": (False, False), "kerb_only": True}
                if height is not None:
                    edge["h"] = height
                if lowered:
                    edge.update(roll=0.0, minor=True, drives=roads.walk_drives(run, crossovers))
                walks.append(edge)
    return walks


def circle_meshes(pads, rows, box, carriageways=()):
    """Draw the circle inside the exact tile and outside already drawn carriageways."""
    from frontage_geometry import Coverage, _convex_parts
    from mapgeom import clip_ring
    import roads
    import roadmesh

    if not pads:
        return []
    cover = Coverage(box) if carriageways else None
    if cover is not None:
        base = [c for c in carriageways if roadmesh.layer_of(c) == "base" and not c.get("deck")]
        for left, right, *_ in roadmesh.ribbons(base):
            for a, b, c, d in zip(left[:-1], right[:-1], right[1:], left[1:]):
                cover.reserve(np.array([a, b, c, d]))
        for chunk in base:
            if chunk.get("poly"):
                cover.reserve(chunk["poly"])
    chunks = []
    for pad in pads:
        outline = pad["fills"][0][:, :2]
        # A concave flare can produce disconnected pieces at a tile edge. Clip its convex pieces separately.
        rings = _convex_parts(outline) if "flare_cuts" in pad else (outline,)
        _, spec, pts, _ = min((row for row in rows if row[0] == pad["fid"]),
                              key=lambda row: roads._seg_dist_min(row[2][:, :2], pad["centre"]))
        look = roads.look_of(spec, pad["fid"])
        for ring in rings:
            clipped = clip_ring(ring, box)
            if clipped is None:
                continue
            for part in cover.claim(clipped[:-1]) if cover is not None else (clipped[:-1],):
                fill = np.column_stack((part, _profile_at(pts[:, :2], pts[:, 2], part)))
                chunks.append({"m": look["m"], "w": 0., "tl": look["tl"], "p": look["p"],
                               "poly": np.round(fill, 4).tolist(), "n": []})
    return chunks


def _profile_at(line, heights, points):
    import roads

    return dnp.interp(np.array([roads._station(line, point) for point in points]), roads._arc(line), heights)


def grade(pads, plans, frame=None):
    """[(fid, Plan)] holding the ground under each pad at its road's planned height (plans [(fid, Plan)] of the cell):
    a disc as one closed ring Plan of half its radius round its centre (the ring's core reaches the centre and the
    rim); a lay-by as a Plan along its middle. Heights follow the selected road's interpolated profile."""
    import grading
    import roads
    out = []
    by = {}
    for fid, p in plans:
        by.setdefault(fid, []).append(p)
    for k, pd in enumerate(pads):
        ps = by.get(pd["fid"])
        if not ps:
            continue
        c = pd["centre"]
        closest = min(ps, key=lambda plan: roads._seg_dist_min(plan.xy[:, :2], c))
        poly = np.asarray(pd["fills"][0], np.float64)[:, :2]
        if pd["drive_pad"] == 1:
            r = pd["radius"]
            t = np.linspace(0.0, 2 * np.pi, 25)
            ring = np.c_[c[0] + 0.5 * r * dnp.cos(t), c[1] + 0.5 * r * dnp.sin(t)]
            q = grading.Plan(ring, _profile_at(closest.xy[:, :2], closest.z, ring), 0.5 * r + 0.3, road_half=0.0)
        else:
            u = poly[3] - poly[2] if len(poly) == 4 else poly[1] - poly[0]
            u = u / max(float(dnp.hypot(*u)), 1e-9)
            h = 0.5 * 15.0 + 3.0
            line = np.array([c - u * h, c + u * h], np.float64)
            q = grading.Plan(line, _profile_at(closest.xy[:, :2], closest.z, line), 0.5 * PASS_W + 0.3, road_half=0.0)
        fid = "drivepad:" + repr((pd["fid"], tuple(np.round(c, 1).tolist())))
        q.rid = grading.road_id(fid)
        out.append((fid, q))
        if "flare_cuts" in pd:
            # The two concave flanks extend beyond the bulb. Grade only there, using overlapping strips
            # from the bulb perimeter to the flare edge instead of flattening the whole surrounding disc.
            radial = poly - c
            distances = dnp.norm(radial, axis=1)
            outside = np.flatnonzero(distances > pd["radius"] + .01)
            for j, ids in enumerate(np.split(outside, np.flatnonzero(np.diff(outside) > 1) + 1)):
                if len(ids) < 2:
                    continue
                edge = radial[ids]
                inner = edge * (pd["radius"] / distances[ids])[:, None]
                steps = max(1, int(np.ceil(float((distances[ids] - pd["radius"]).max()))))
                for step in range(1, steps + 1):
                    xy = c + inner + (edge - inner) * (step / steps)
                    p = grading.Plan(xy, _profile_at(closest.xy[:, :2], closest.z, xy), .75, road_half=0.0)
                    p.rid = q.rid
                    out.append((f"{fid}:flare:{j}:{step}", p))
    return out
