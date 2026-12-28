"""Footbridges (GitHub #905: a footbridge over a river in Gunma, 36.3581 N 138.6982 E, was not there; its path ran on
the ground). The walkways are not drawn as roads (roads.STYLE leaves them out), so their bridges had no deck at all.

A walkway's bridge pieces (the classes grading.WALK_SPAN_CLASSES, OSM bridge=*) get a deck, edge protection and
piers, in the road tile's railway mesh (railways.tile_mesh: drawn, and colliding through its lean collider). The deck
runs straight between the ground at its ends (on a bank it may rest on the ground). Only where that line clears what
it crosses: a carriageway under it by CLEAR_ROAD_M, the ground by CLEAR_GROUND_M somewhere, never buried more than
BURIED_M (inside END_M of its ends it may meet anything). There its edges ease into the bank's slope where no other
tile draws that end and no road lies under it (native/earthfast/src/footlanding.rs). A footbridge
over a street at grade in the elevation data (an overpass whose stairs or ramps the map has as other ways) would
need those climbs, and a slab at the street's level would block it: those are left out, as before.
Walkway tunnels stay as they are (the walkway is not drawn on the ground either).
"""
from dataclasses import dataclass

import numpy as np
import dnp
import fast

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
END_M = 3.0                 # m from either end where the deck may meet the ground (its abutments)
CLEAR_GROUND_M = 1.0        # m the deck's underside stands over the ground somewhere between those, at least
BURIED_M = 0.5              # m: the ground standing higher over the walking surface than this between them: no deck
CLEAR_ROAD_M = 4.5          # m its underside stands over a carriageway under it, at least
LEN_RANGE_M = (4.0, 400.0)  # a bridge piece's length (shorter: a culvert's boardwalk; longer: bad data)
PIER_EVERY = 20.0           # m between piers
PIER_ALONG = 0.6            # m
PIER_MIN_H = 2.0            # m: a lower deck stands on its ends alone
REACH_M = 30.0              # m round the tile the walkway bridges are taken
ALONE_M = 7.0               # m inside the box add() draws that no neighbouring tile draws: twice the tiles' overlap
                            # (roads.OVERLAP 2 m), the row drawn past it (STEP_M) and 1 m for the two frames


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


def _feat_level(feats, idx):
    """Numeric level rule value for feature idx, or None if unset."""
    import roads
    rules = getattr(feats, "rules", None) or {}
    val = roads._rule_value(rules.get("level"), idx)
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _road_bridge_decks(frame, cells, near):
    """[(xy, half width m with the sidewalks the deck draws, level, box)]: the road bridges in cells near the box near, for
    the footbridges that are such a deck's own sidewalk."""
    import mapgeom
    import roads
    m = LEN_RANGE_M[1] + 60.0       # (a piece near the tile reaches this far from it at most, and a deck's half width)
    far = (near[0] - m, near[1] - m, near[2] + m, near[3] + m)

    decks = []
    for feats in cells:
        if feats is None or len(feats) == 0 or "class" not in feats.attrs:
            continue
        cls = np.asarray(feats.attrs["class"]).astype(str)
        walkway = np.isin(cls, WALK_CLASSES)
        if walkway.any():
            walkway &= ~roads.cycle_streets(feats)
        specs = roads.bridge_specs(feats)
        bx = ground = None
        for i, sp in enumerate(specs):
            if sp is None or walkway[i]:
                continue
            bx = feats.boxes(frame) if bx is None else bx
            if not _box_hit(bx[i], far):
                continue
            ground = roads.road_specs(feats) if ground is None else ground
            dw = roads.deck_walks(feats, i, ground)     # (Spec.walk is 2.5 m on every spec, sidewalk or not)
            hw = 0.5 * float(sp.width) + (dw[0] + 1.0 if dw is not None and len(dw[1]) == 2 else 0.5)
            lvl = _feat_level(feats, i)
            for ll in roads.bridge_parts(feats, i):
                arr = np.asarray(ll, np.float64)
                if len(arr) < 2:
                    continue
                e, n = mapgeom.enu_xy(feats, frame, arr)
                r_xy = np.column_stack([np.asarray(e, np.float64), np.asarray(n, np.float64)])
                lo, hi = r_xy.min(0) - hw, r_xy.max(0) + hw
                decks.append((r_xy, hw, lvl, (lo[0], lo[1], hi[0], hi[1])))
    return decks


def _on_road_bridge_deck(xy, rdecks, fb_level=None):
    """True if footbridge xy rides parallel along a road bridge deck / sidewalk wing at the same level."""
    if not rdecks or len(xy) < 2:
        return False
    pts = [xy[0]]
    tang = []
    for a, b in zip(xy[:-1], xy[1:]):
        d = b - a
        L = float(dnp.hypot(d[0], d[1]))
        if L <= 1e-6:
            continue
        u = d / L
        n_sub = max(1, int(np.ceil(L / 1.5)))
        for k in range(1, n_sub + 1):
            pts.append(a + (k / n_sub) * d)
            tang.append(u)
    if not tang:
        return False
    s_xy = np.asarray(pts[1:], np.float64)
    s_u = np.asarray(tang, np.float64)
    on_wing = np.zeros(len(s_xy), dtype=bool)
    fb_eff = 1.0 if fb_level is None else float(fb_level)
    box = (s_xy[:, 0].min(), s_xy[:, 1].min(), s_xy[:, 0].max(), s_xy[:, 1].max())
    for r_xy, hw, r_lvl, rb in rdecks:
        if not _box_hit(rb, box):
            continue
        r_eff = 1.0 if r_lvl is None else float(r_lvl)
        if abs(fb_eff - r_eff) >= 0.9:
            continue
        seg = r_xy[1:] - r_xy[:-1]
        l2 = (seg * seg).sum(axis=1)
        ok = l2 > 1e-12
        if not ok.any():
            continue
        a = r_xy[:-1][ok]
        ab = seg[ok]
        l2o = l2[ok]
        lo = dnp.hypot(ab[:, 0], ab[:, 1])
        tu = ab / lo[:, None]
        rel = s_xy[:, None, :] - a[None, :, :]
        t = np.clip((rel * ab[None, :, :]).sum(axis=2) / l2o[None, :], 0.0, 1.0)
        proj = a[None, :, :] + t[..., None] * ab[None, :, :]
        dist = dnp.hypot(s_xy[:, None, 0] - proj[..., 0], s_xy[:, None, 1] - proj[..., 1])
        dots = np.abs(s_u[:, None, 0] * tu[None, :, 0] + s_u[:, None, 1] * tu[None, :, 1])
        hit = ((dist <= hw) & (dots >= 0.85)).any(axis=1)
        on_wing |= hit
    return float(on_wing.mean()) >= 0.85


def parts(frame, cells, box, reach=REACH_M):
    """[(fid, xy (k, 2) every STEP_M, width m, style)]: the walkways' bridge pieces near box (x0, y0, x1, y1), each feature
    once (by id), in id order."""
    import mapgeom
    import railways
    import roads
    cells = list(cells)
    near = (box[0] - reach, box[1] - reach, box[2] + reach, box[3] + reach)
    rdecks = None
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
            fb_lvl = _feat_level(feats, i)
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
                        if rdecks is None:
                            rdecks = _road_bridge_decks(frame, cells, near)
                        if _on_road_bridge_deck(xy, rdecks, fb_lvl):
                            continue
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
        centres = np.column_stack([dnp.interp(posts, stations, edge[:, i]) for i in range(2)])
        sideways = np.column_stack([dnp.interp(posts, stations, outer[:, i]) for i in range(2)])
        sideways /= np.maximum(dnp.norm(sideways, axis=1), 1e-9)[:, None]
        base = dnp.interp(posts, stations, height)
        mesh.boxes(centres, np.c_[sideways[:, 1], -sideways[:, 0]], sideways, r, r, base, base + PARAPET_H, material)


def _segments(crossers):
    """The crossers' centrelines as (a (n, 2), b (n, 2), half width (n,)): foot_landing_points' carriageways."""
    lines = [(np.asarray(line, np.float64)[:, :2], hw) for line, hw, _z in crossers if len(line) >= 2]
    if not lines:
        return np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0)
    return (np.concatenate([ln[:-1] for ln, _ in lines]), np.concatenate([ln[1:] for ln, _ in lines]),
            np.concatenate([np.full(len(ln) - 1, float(hw)) for ln, hw in lines]))


def _edges(xy, u, s, z, half, ex, roads, ground):
    """The heights of a deck's left and right edge: z, its ends landed on the bank (footlanding.rs)."""
    fast.require_far_lease("footbridge landings")     # (fast.LATE_KERNELS: a module without them says so)
    ends, pts = fast._ef.foot_landing_points(xy, u, s, half, tuple(float(v) for v in ex), ALONE_M, *roads)
    if not any(ends):
        return z, z
    return fast._ef.foot_landing(s, z, half, ends, np.asarray(ground(pts), np.float64).reshape(-1))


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
    roads = _segments(crossers)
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
        zl, zr = _edges(xy, u, s, z, half, ex, roads, ground)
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
                edge, t = (left, zl[sl]) if sg == 1 else (right, zr[sl])
                if open_rails:
                    mesh.strip(np.c_[edge, t], np.c_[edge, t - depth], 0.0, depth / 3.0, v, concrete, o)
                    near_posts = posts[(posts >= s[i]) & (posts <= s[j])]
                    _open_railing(mesh, edge, t, uu * sg, s[sl], near_posts, mesh.mat(RAIL_MATERIAL))
                    continue
                e_out = edge + uu * sg * PARAPET_T
                hi = t + PARAPET_H
                mesh.strip(np.c_[edge, t], np.c_[edge, hi], 0.0, 0.3, v, concrete, -o)
                mesh.strip(np.c_[edge, hi], np.c_[e_out, hi], 0.0, 0.05, v, concrete, up)
                mesh.strip(np.c_[e_out, hi], np.c_[e_out, t - depth], 0.0, 0.5, v, concrete, o)
            if obstacles is None:
                obstacles = (np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0))
            pr = railways.pier_sites(s, xy, u, z, zg, i, j, obstacles, ground, PIER_EVERY, depth, PIER_MIN_H,
                                     np.array([PIER_ALONG / 2, max(half - 0.2, 0.4)]))
            if pr is not None:
                small.append((pr, PIER_ALONG / 2, max(half - 0.2, 0.4), concrete))


