"""Footbridges (GitHub #905: a footbridge over a river in Gunma, 36.3581 N 138.6982 E, was not there; its path ran on
the ground). The walkways are not drawn as roads (roads.STYLE leaves them out), so their bridges had no deck at all.

A walkway's bridge pieces (the classes grading.WALK_SPAN_CLASSES, OSM bridge=*) get a deck, edge protection and
piers, in the road tile's railway mesh (railways.tile_mesh: drawn, and colliding through its lean collider). The deck
runs straight between the ground at its ends (on a bank it may rest on the ground). Only where that line clears what
it crosses: a carriageway under it by CLEAR_ROAD_M, the ground by CLEAR_GROUND_M somewhere, never buried more than
BURIED_M (inside END_M of its ends it may meet anything). A footbridge
over a street at grade in the elevation data (an overpass whose stairs or ramps the map has as other ways) would
need those climbs, and a slab at the street's level would block it: those are left out, as before.
Walkway tunnels stay as they are (the walkway is not drawn on the ground either).
"""
from dataclasses import dataclass

import numpy as np
import dnp

WALK_CLASSES = ("footway", "path", "pedestrian", "cycleway", "bridleway", "steps")   # (grading.WALK_SPAN_CLASSES)
STEP_M = 2.0                # m between cross-sections (railways.STEP_M)
WIDTH_M = {"cycleway": 3.0, "pedestrian": 3.0, "bridleway": 2.5}    # m, a deck's width by class (OSM width first)
WIDTH_DEFAULT_M = 2.0
WIDTH_RANGE_M = (1.0, 8.0)  # an OSM width outside this is ignored
DECK_D = 0.45               # m of slab under the walking surface
PARAPET_H, PARAPET_T = 1.1, 0.15    # m
RAIL_WIDTH_M = 0.05                # open handrails and posts
RAIL_POST_M = 1.5
RAIL_MATERIAL = "bne_rr_metal"
LIGHT_SPAN_M = 35.0                # a short pedestrian span can use a shallow slab and open edge
LIGHT_WIDTH_M = 3.0
LIGHT_DEPTH_M = 0.22
LANDING_MAX_GRADE = 0.10           # the path-bridge solver's inferred approach-grade limit
END_M = 3.0                 # m from either end where the deck may meet the ground (its abutments)
CLEAR_GROUND_M = 1.0        # m the deck's underside stands over the ground somewhere between those, at least
BURIED_M = 0.5              # m: the ground standing higher over the walking surface than this between them: no deck
CLEAR_ROAD_M = 4.5          # m its underside stands over a carriageway under it, at least
LEN_RANGE_M = (4.0, 400.0)  # a bridge piece's length (shorter: a culvert's boardwalk; longer: bad data)
PIER_EVERY = 20.0           # m between piers
PIER_ALONG = 0.6            # m
PIER_MIN_H = 2.0            # m: a lower deck stands on its ends alone
REACH_M = 30.0              # m round the tile the walkway bridges are taken


WALK_SURFACES = {"concrete": "bne_bridge_concrete", "asphalt": "bne_bridge_asphalt", "wood": "bne_bld_siding",
                 "metal": RAIL_MATERIAL, "paving_stones": "bne_eu_walk_pavers", "sett": "italy_cobblestone"}


@dataclass(frozen=True)
class Footbridge:
    material: str | None
    light: bool


def _box_hit(b, box):
    return b[0] <= box[2] and b[2] >= box[0] and b[1] <= box[3] and b[3] >= box[1]


def _width(feats, i, cls):
    import roads
    w = roads._rule_value(feats.rules.get("width"), i)
    if w is None:
        w = roads._osm(feats, "width", i, *WIDTH_RANGE_M)
    try:
        w = float(w) if w is not None else None
    except (TypeError, ValueError):
        w = None
    if w is not None and WIDTH_RANGE_M[0] <= w <= WIDTH_RANGE_M[1]:
        return w
    return WIDTH_M.get(cls, WIDTH_DEFAULT_M)


def parts(frame, cells, box, reach=REACH_M):
    """[(fid, xy (k, 2) every STEP_M, width m, style)]: the walkways' bridge pieces near box (x0, y0, x1, y1), each feature
    once (by id), in id order."""
    import mapgeom
    import railways
    import roads
    near = (box[0] - reach, box[1] - reach, box[2] + reach, box[3] + reach)
    seen, out = set(), []
    for feats in cells:
        if feats is None or len(feats) == 0 or "class" not in feats.attrs:
            continue
        sub = feats.attrs.get("subtype")
        cls = np.asarray(feats.attrs["class"]).astype(str)
        hit = np.isin(cls, WALK_CLASSES)
        if sub is not None:
            hit &= np.asarray(sub).astype(str) == "road"
        if hit.any():                   # (a street closed to cars is a road, its bridge the roads': roads.cycle_streets)
            hit &= ~roads.cycle_streets(feats)
        fb = None
        for i in np.flatnonzero(hit):
            c = str(cls[i])
            fid = str(feats.ids[i])
            if fid in seen:
                continue
            fb = feats.boxes(frame) if fb is None else fb
            if not _box_hit(fb[i], near):
                continue
            seen.add(fid)
            for kind, rings in railways._pieces(feats, i):
                if kind != "bridge":
                    continue
                for ring in rings:
                    e, n = mapgeom.enu_xy(feats, frame, ring)
                    xy = np.c_[e, n]
                    if len(xy) < 2 or not _box_hit((xy[:, 0].min(), xy[:, 1].min(), xy[:, 0].max(), xy[:, 1].max()),
                                                   near):
                        continue
                    xy = railways._resample(xy, STEP_M)
                    L = float(railways._arc(xy)[-1]) if len(xy) >= 2 else 0.0
                    if LEN_RANGE_M[0] <= L <= LEN_RANGE_M[1]:
                        w = _width(feats, i, c)
                        surface = roads.surface_token(roads._map_surface_value(feats, i))
                        if surface == "paved":
                            surface = "asphalt"
                        tag = feats.attrs.get("osm_bridge")
                        simple = tag is None or str(tag[i]).strip().lower() in ("", "yes", "true", "1")
                        style = Footbridge(WALK_SURFACES.get(surface), simple and w <= LIGHT_WIDTH_M and L <= LIGHT_SPAN_M)
                        out.append((fid, xy, w, style))
    out.sort(key=lambda p: (p[0], float(p[1][0, 0]), float(p[1][0, 1])))
    return out


def _over_roads(xy, crossers):
    """Per point of xy: on a carriageway (crossers: [(centreline, half width, z)])."""
    on = np.zeros(len(xy), bool)
    for line, hw, _z in crossers:
        line = np.asarray(line, np.float64)[:, :2]
        if len(line) < 2:
            continue
        a, b = line[:-1], line[1:]
        d = b - a
        L2 = np.maximum((d * d).sum(1), 1e-12)
        t = np.clip(((xy[:, None, :] - a[None]) * d[None]).sum(2) / L2[None], 0.0, 1.0)
        dist = dnp.hypot(*(xy[:, None, :] - (a[None] + t[..., None] * d[None])).transpose(2, 0, 1)).min(1)
        on |= dist <= hw
    return on


def deck(xy, zg, crossers):
    """The walking surface's heights (k,) of a bridge piece xy (k, 2) over the ground zg (k,) there (the drawn ground:
    a road under it is its surface), or None where the straight line between its ends does not clear what it crosses
    (CLEAR_*). Pure."""
    import railways
    s = railways._arc(xy)
    L = float(s[-1])
    if L <= 0.0 or not np.isfinite(zg).all():
        return None
    z = zg[0] + (zg[-1] - zg[0]) * s / L
    mid = (s >= END_M) & (s <= L - END_M)
    if not mid.any():
        return None
    room = z - DECK_D - zg
    road = _over_roads(xy, crossers)
    if (room[mid & road] < CLEAR_ROAD_M).any():
        return None                 # (a slab across a carriageway at its level)
    if (z[mid] < zg[mid] - BURIED_M).any() or room[mid].max() < CLEAR_GROUND_M:
        return None                 # (in the ground: the elevation's own bridge, a hill; or nothing under it)
    return z


def _landings(xy, left, right, s, z, ground, crossers):
    """Join the drawn bank at the true span ends without moving its clearance-critical middle."""
    length = min(END_M, s[-1] / 4)
    z = z.copy()
    left_z, right_z = z.copy(), z.copy()
    if length <= 0:
        return left_z, right_z
    for start in (True, False):
        end, next_row = (0, 1) if start else (-1, -2)
        distance = s if start else s[-1] - s
        rows = np.flatnonzero(distance < length)
        step = xy[end] - xy[next_row]
        step *= length / max(float(dnp.norm(step)), 1e-9)
        approach = xy[end] + step
        if _over_roads(np.vstack((xy[rows], left[rows], right[rows], approach)), crossers).any():
            continue
        a, b, back = ground(np.vstack((left[end], right[end], approach)))
        if not np.isfinite((a, b, back)).all():
            continue
        t = distance[rows] / length
        bank_grade = (z[end] - back) / length
        deck_grade = (z[next_row] - z[end]) / abs(s[next_row] - s[end])
        grade = np.clip(bank_grade - deck_grade, -LANDING_MAX_GRADE, LANDING_MAX_GRADE)
        centre = z[rows] + distance[rows] * (1. - t) ** 2 * grade
        # Ease the two approaches' crossfall into the deck. Bound noisy shoulder heights.
        fade = (1. - t) ** 2 * (1. + 2. * t)
        crossfall = float(dnp.norm(right[end] - left[end])) * LANDING_MAX_GRADE / 2
        left_z[rows] = centre + fade * np.clip(a - z[end], -crossfall, crossfall)
        right_z[rows] = centre + fade * np.clip(b - z[end], -crossfall, crossfall)
    return left_z, right_z


def _open_railing(mesh, edge, height, outer, stations, posts, material):
    """Continuous rails and equally spaced posts anchored on the span, independent of tile cuts."""
    r = RAIL_WIDTH_M / 2
    inside, outside = edge - outer * r, edge + outer * r
    normal = np.c_[outer, np.zeros(len(outer))]
    up = np.array([0., 0., 1.])
    v = stations / 3.
    for level in (PARAPET_H / 2, PARAPET_H):
        bottom = height + level - RAIL_WIDTH_M
        top = height + level
        a, b, c, d = np.c_[inside, bottom], np.c_[outside, bottom], np.c_[inside, top], np.c_[outside, top]
        mesh.strip(a, c, 0., .05, v, material, -normal)
        mesh.strip(b, d, 0., .05, v, material, normal)
        mesh.strip(c, d, 0., .05, v, material, up)
        mesh.strip(a, b, 0., .05, v, material, -up)
    if len(posts):
        centres = np.column_stack([np.interp(posts, stations, edge[:, i]) for i in range(2)])
        sideways = np.column_stack([np.interp(posts, stations, outer[:, i]) for i in range(2)])
        sideways /= np.maximum(dnp.norm(sideways, axis=1), 1e-9)[:, None]
        base = np.interp(posts, stations, height)
        mesh.boxes(centres, np.c_[sideways[:, 1], -sideways[:, 0]], sideways, r, r, base, base + PARAPET_H, material)


def add(mesh, bridges, ground, crossers, ex, concrete, small, obstacles=None):
    """The decks of bridges (parts') into railways' _Mesh mesh: the slab and its parapets over the points within ex (the
    tile's box with its overlap), the piers into small (railways.tile_mesh draws them with the sleepers, as room
    allows). ground(xy (n, 2)) -> z (one call for all of them)."""
    import railways
    if not bridges:
        return
    allxy = np.concatenate([xy for _, xy, _, _ in bridges])
    zg_all = np.asarray(ground(allxy), np.float64)
    up = np.array([0., 0., 1.])
    k = 0
    for _, xy, w, style in bridges:
        zg = zg_all[k:k + len(xy)]
        k += len(xy)
        open_rails = style.light
        z = deck(xy, zg, crossers)
        depth = LIGHT_DEPTH_M if open_rails else DECK_D
        reach = STEP_M
        if z is None:
            continue
        inside = (xy[:, 0] >= ex[0] - reach) & (xy[:, 0] <= ex[2] + reach) & \
                 (xy[:, 1] >= ex[1] - reach) & (xy[:, 1] <= ex[3] + reach)
        if not inside.any():
            continue
        material = mesh.mat(style.material) if style.material is not None else concrete
        u = railways._left(xy)
        s = railways._arc(xy)
        half = w / 2.0
        all_left, all_right = xy + u * half, xy - u * half
        zl, zr = _landings(xy, all_left, all_right, s, z, ground, crossers)
        posts = np.linspace(0., s[-1], 1 + int(np.ceil(s[-1] / RAIL_POST_M))) if open_rails else np.empty(0)
        for i, j in railways._runs(~inside):
            sl = slice(i, j + 1)
            uu, v = u[sl], s[sl] / 3.0
            out_l = np.c_[uu, np.zeros(len(uu))]
            left, right = all_left[sl], all_right[sl]
            mesh.strip(np.c_[left, zl[sl]], np.c_[right, zr[sl]], 0.0, w / 3.0, v, material, up)
            mesh.strip(np.c_[left, zl[sl] - depth], np.c_[right, zr[sl] - depth], 0.0, w / 3.0, v, concrete, -up)
            for sg in (1, -1):
                o = out_l * sg
                edge, side_z = (left, zl[sl]) if sg == 1 else (right, zr[sl])
                if open_rails:
                    mesh.strip(np.c_[edge, side_z], np.c_[edge, side_z - depth], 0.0, depth / 3.0, v, concrete, o)
                    near_posts = posts[(posts >= s[i]) & (posts <= s[j])]
                    _open_railing(mesh, edge, side_z, uu * sg, s[sl], near_posts, mesh.mat(RAIL_MATERIAL))
                    continue
                e_out = edge + uu * sg * PARAPET_T
                hi = side_z + PARAPET_H
                mesh.strip(np.c_[edge, side_z], np.c_[edge, hi], 0.0, 0.3, v, concrete, -o)
                mesh.strip(np.c_[edge, hi], np.c_[e_out, hi], 0.0, 0.05, v, concrete, up)
                mesh.strip(np.c_[e_out, hi], np.c_[e_out, side_z - depth], 0.0, 0.5, v, concrete, o)
            if obstacles is None:
                obstacles = (np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0))
            pr = railways.pier_sites(s, xy, u, z, zg, i, j, obstacles, ground, PIER_EVERY, depth, PIER_MIN_H,
                                     np.array([PIER_ALONG / 2, max(half - 0.2, 0.4)]))
            if pr is not None:
                small.append((pr, PIER_ALONG / 2, max(half - 0.2, 0.4), concrete))


