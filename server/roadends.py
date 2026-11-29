"""Mapped road ends and roadside pads (BNE_ROAD_ENDS=on, drivefeat.py): OpenStreetMap's highway=turning_circle /
turning_loop nodes at a road's dead end as a paved bulb, highway=passing_place as a lay-by beside a single-track road,
highway=mini_roundabout as its painted disc (roads.build_tile: mini_discs). The pads ride on the rounded corners'
machinery (roadcorners.py): their outlines are "fills" of pseudo-corners in its entry, so the ground paint, the photo's
asphalt, the near tiles' road mask and the trees' clearance take them as they take the corners'; grading.Grader holds
the ground under each at its road's planned height (grade). A circle is centred on the mapped node, whether the road
ends there or continues through it. Turning loops and lay-bys use earthfast drivefeat.rs drive_pads.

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


def node_rows(nodes, half_of=None):
    """(m, 5) rows [x, y, kind, radius, side] of the drive nodes [(x, y, tags, id)] that make pads (KIND), in their
    order. half_of(x, y): the half width of the road there (None: not known, 3 m)."""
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
            d = _diameter(tags)
            r = d / 2 if d else (R_BIG if c in BIG else R_SMALL)
            if tags.get("highway") == "turning_loop" and not d:
                r += LOOP_EXTRA
            out.append([x, y, 1.0, r, 0.0])
        else:
            left = c in navgraph.LEFT_HAND or c in europeinfra.LEFT_HAND
            out.append([x, y, 2.0, PASS_W, 1.0 if left else -1.0])
    return np.array(out, np.float64).reshape(-1, 5)


def _nodes_ll(lon0, lat0, lon1, lat1):
    t = drivetags.DEFAULT[0] if drivetags.DEFAULT else None
    if t is None:
        return None
    return t.nodes(lat0, lon0, lat1, lon1)


def _pad(poly, kind, fid, centre):
    return {"fills": [np.c_[poly, np.zeros(len(poly))]], "drive_pad": kind, "fid": fid, "centre": np.asarray(centre)}


def _turning_pads(nodes, rows):
    import countrybounds
    import fast
    import roads

    rows = [(fid, sp, pts) for fid, sp, pts, _ in rows
            if len(pts) >= 2 and sp.cls not in roads.NON_PUBLIC_UNDER and sp.cls != "motorway"]
    if not nodes or not rows:
        return []
    lines = [np.ascontiguousarray(pts[:, :2], np.float64) for _, _, pts in rows]
    xy = np.array([[n[0], n[1]] for n in nodes], np.float64)
    feet = fast._ef.line_feet(lines, xy)
    angle = np.arange(SEGS) * (2 * np.pi / SEGS)
    unit = np.c_[dnp.cos(angle), dnp.sin(angle)]
    borders = countrybounds.bundled()
    pads = []
    for (x, y, tags, _id, lat, lon), foot in zip(nodes, feet):
        if not foot[5] <= REACH_M:
            continue
        fid, spec, _ = rows[int(foot[0])]
        diameter = _circle_diameter(tags)
        default = R_BIG if str(borders.at(lat, lon) or "").upper() in BIG else R_SMALL
        radius = max(default, spec.width / 2 + 3.0) if diameter is None else diameter / 2
        pads.append(_pad(unit * radius + (x, y), 1, fid, (x, y)))
    return pads


def corner_pads(rows, frame, *, circles_only=False):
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
    got = [g for g in got if g[3].get("highway") in KIND
           and (not circles_only or g[3]["highway"] == "turning_circle")]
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
    fast.require(NATIVE, "road-end pads")
    out = _turning_pads([n for n in nodes if n[2]["highway"] == "turning_circle"], paved)
    remaining = [n for n in nodes if n[2]["highway"] != "turning_circle"]
    if not remaining:
        return out
    lines = [np.ascontiguousarray(np.asarray(r[2], np.float64)[:, :2]) for r in paved]
    half = [float(r[1].width) / 2 for r in paved]
    for poly, li, c in fast._ef.drive_pads(lines, half, node_rows(remaining), REACH_M, SEGS):
        p = np.asarray(poly, np.float64)
        kind = 1 if len(p) == SEGS else 2
        if kind == 1:
            r = float(np.max(dnp.hypot(*(p - np.asarray(c)).T)))
            want = half[li] + 3.0
            if r < want:
                p = np.asarray(c) + (p - np.asarray(c)) * (want / r)
        out.append(_pad(p, kind, paved[li][0], c))
    return out


def circle_cuts(pads):
    """Point buffers covering the turning circles, for clipping kerbs along the approaching roads."""
    return [(np.repeat(p["centre"][None, :], 2, axis=0),
             float(np.linalg.norm(p["fills"][0][0, :2] - p["centre"]))) for p in pads]


def circle_edges(pads, rows, box):
    """Raised kerbs on residential turning circles, open where driveable approaches meet them."""
    import roads
    if not pads:
        return []
    kerbed = {fid for fid, spec, _, _ in rows if spec.cls in roads.RESIDENTIAL_KERB_CLASSES}
    clearance = [(pts[:, :2], spec.width / 2 + CIRCLE_KERB_W / 2)
                 for _, spec, pts, _ in rows if spec.kind in roads.BUILT or spec.cls in ("service", "track")]
    walks = []
    for pad in pads:
        if pad["fid"] not in kerbed:
            continue
        ring = pad["fills"][0]
        closed = np.vstack((ring[-1:], ring, ring[:2]))
        line = roads.offset_polyline(closed, -CIRCLE_KERB_W / 2)[1:-1]
        if not roads._box_meets(line, box):
            continue
        for arc in roads.cut_outside(line, clearance, spacing=0.15, min_piece=0.5):
            for run in roads.clip_polyline(arc, *box):
                walks.append({"pts": run, "side": -1, "w": CIRCLE_KERB_W, "fid": pad["fid"],
                              "ramps": [], "caps": (False, False)})
    return walks


def circle_meshes(pads, rows, box):
    """Draw the same footprint in mesh mode, at the height of the road at the circle."""
    import roads
    chunks = []
    for pad in pads:
        x, y = pad["centre"]
        if not (box[0] <= x < box[2] and box[1] <= y < box[3]):
            continue
        matches = [(float(d.min()), float(pts[d.argmin(), 2]), spec)
                   for fid, spec, pts, _ in rows if fid == pad["fid"]
                   for d in (np.hypot(pts[:, 0] - x, pts[:, 1] - y),)]
        _, z, spec = min(matches, key=lambda item: item[0])
        fill = pad["fills"][0].copy()
        fill[:, 2] = z
        look = roads.look_of(spec, pad["fid"])
        chunks.append({"m": look["m"], "w": 0., "tl": look["tl"], "p": look["p"],
                       "poly": np.round(fill, 4).tolist(), "n": []})
    return chunks


def grade(pads, plans, frame=None):
    """[(fid, Plan)] holding the ground under each pad at its road's planned height (plans [(fid, Plan)] of the cell):
    a disc as one closed ring Plan of half its radius round its centre (the ring's core reaches the centre and the
    rim); a lay-by as a Plan along its middle. The height: the nearest planned point of its road."""
    import grading
    out = []
    by = {}
    for fid, p in plans:
        by.setdefault(fid, []).append(p)
    for k, pd in enumerate(pads):
        ps = by.get(pd["fid"])
        if not ps:
            continue
        c = pd["centre"]
        best = None
        for p in ps:
            xy = np.asarray(p.xy, np.float64)[:, :2]
            d = dnp.hypot(*(xy - c).T)
            i = int(np.argmin(d))
            if best is None or d[i] < best[0]:
                best = (float(d[i]), float(np.asarray(p.z)[i]))
        z = best[1]
        poly = np.asarray(pd["fills"][0], np.float64)[:, :2]
        if pd["drive_pad"] == 1:
            r = float(np.max(dnp.hypot(*(poly - c).T)))
            t = np.linspace(0.0, 2 * np.pi, 25)
            ring = np.c_[c[0] + 0.5 * r * dnp.cos(t), c[1] + 0.5 * r * dnp.sin(t)]
            q = grading.Plan(ring, np.full(len(ring), z), 0.5 * r + 0.3, road_half=0.0)
        else:
            u = poly[3] - poly[2] if len(poly) == 4 else poly[1] - poly[0]
            u = u / max(float(dnp.hypot(*u)), 1e-9)
            h = 0.5 * 15.0 + 3.0
            line = np.array([c - u * h, c + u * h], np.float64)
            q = grading.Plan(line, np.full(2, z), 0.5 * PASS_W + 0.3, road_half=0.0)
        fid = "drivepad:" + repr((pd["fid"], tuple(np.round(c, 1).tolist())))
        q.rid = grading.road_id(fid)
        out.append((fid, q))
    return out


def rows_of(parts, frame):
    """junctions-style rows [(fid, spec, pts (k, 3), lon)] of a grading cell's parts [(fid, spec, lon/lat ring)]."""
    got = [(fid, sp, np.asarray(r, np.float64)) for fid, sp, r in parts if len(r) >= 2]
    if not got:
        return []
    ll = np.concatenate([r for _f, _s, r in got])
    e, n, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
    out, k = [], 0
    for fid, sp, r in got:
        out.append((fid, sp, np.c_[np.asarray(e)[k:k + len(r)], np.asarray(n)[k:k + len(r)], np.zeros(len(r))],
                    float(np.mean(r[:, 0]))))
        k += len(r)
    out.sort(key=lambda row: (row[0], tuple(np.round(row[2][0, :2], 3))))
    return out
