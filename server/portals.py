"""Tunnel entrances: the glue round earthfast's portal kernels (native/earthfast/src/portal.rs; 2026-11-12, the user:
"focus on tunnel entrances ... Many entrances are broken or ugly and look nothing like the real version").

fit(): per tunnel chunk of a road tile (roads._tunnel_chunks) the ground the entrance is built from: over the tube's
rows ("ground": where it does not cover the tube, roadmesh.tunnel builds the tube's outside), and at each end that is
a portal ("fit"): the ground along the mouth's plane (the headwall's top), beside the approach (the wing walls), the
approach's own heights, how far the headwall may reach either side before another road, and the mouth's look
(earthfast.portal_style: a mountain bore, a cut-and-cover mouth, a lesser road's shorter hood).
structure(): the mesh pieces of one mouth for roadmesh.tunnel.

The ground is the tile's own (the graded ground the terrain shows); nothing here changes a tunnel's floor, sections
or holes. BNE_PORTALS=0: the old portal face (one frame round the opening).
"""
import os

import numpy as np

import dmath
import fast
import dnp
import heightmap

ON = os.environ.get("BNE_PORTALS", "1") != "0"
# BNE_TUNNEL_ROAD_OVER (the Revamped roads setting, off by default): a road crossing over a mouth keeps its surface:
# the headwall's top under each column a crossing road covers no higher than that road (fit's "cap", capped()), not a
# parapet standing across its lanes (the user's report 72, 2026-11-17: Atlanta Motor Speedway's infield tunnel, the
# service road passing over its south mouth half blocked by the headwall and its soil top, 0.5-1 m over the road)
ROAD_OVER_ON = os.environ.get("BNE_TUNNEL_ROAD_OVER", "off") == "on"
WALL_IN = (0.3,)            # (ROAD_OVER_ON) m inside the mouth's plane the headwall's own footprint is read for roads
LINTEL_MIN = 0.3            # m of headwall over the crown at least under a crossing road (a road nearer the crown than
                            # this: the lintel stands this over it, capped()'s short; the tube's own height is the
                            # tunnel solve's, roads.TunnelProfiles' bore fit)
VERSION = 259               # earthfast's portal kernels
FACE_IN = (1.0, 3.0, 5.0)   # m inside the mouth's plane the ground behind the headwall is read (the highest of them:
                            # the grading flattens the approach a few metres into the mapped mouth, the hill's face
                            # stands 3 - 5 m in; the headwall holds that face, 2026-11-12)
FACE_SIDE = 3.0             # m of headwall beside the opening (over the terrain hole's ragged edge) ...
FACE_SIDE_MIN = 0.7         # ... at least, where another road runs beside the mouth
FACE_STEP = 0.5             # m between the tries of a shorter side
FACE_X = (0.5, 1.5, 3.0)    # m beyond the tube's wall where the ground along the mouth's plane is read ...
ROAD_GAP = 0.4              # m the headwall and the wings keep from another road's carriageway
WING_S = (2.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0, 16.0)   # m out of the mouth: a wing wall's stations
WING_BACK = 1.2             # m behind a wing wall's face its ground is read
RISE_IN = 12.0              # m inside the mouth where the hill over the tube is read (portal_style's rise)
SIDES_OUT = (5.0, 10.0)     # m out of the mouth where the approach's sides are read (portal_style's sides) ...
SIDES_OFF = 3.0             # ... this far beside the tube's wall
COVER_NEED = 1.0            # m of ground over the crown that covers a tube (less: its outside is built; the terrain's
                            # holes reach TUNNEL_HOLE_MARGIN over the vault, and a square's rise)
COVER_OVER = 0.3            # m the cover's top lies over the crown
COVER_OVER_BOX = 0.05       # (UNDERWATER_BOX, t1k) ... over a solved underwater part's tube (its chunks' "uw_cover"):
                            # its top 0.3 m over the crown stood 14-15 cm over the sidewalk's ground beside Holland's
                            # New Jersey mouths (ground 0.13 m over the crown), 30 lips there; the ground over it 5 cm
                            # or more now hides it
HOLE_REACH = dmath.sqrt(2.0) * heightmap.SQUARE    # m outside a tube's wall, and in front of a mouth's line, the terrain
                            # can be cut (roads.tunnel_hole_mask): the farthest corner of a square that touches the
                            # tube, a diagonal of the block's square. What the tile builds reaches as far: the cover's
                            # sides, the footings beside the walls and the floor in front of a mouth (roadmesh.tunnel).
                            # Until 2026-12-02 the terrain was cut 0.5 m further sideways than the 1.5 m of the
                            # cover's sides, and nothing was built in front of a mouth: open pits beside Galleria
                            # Casagranda's north portal, 5.9 m2 of them (GitHub fork #244)
COVER_SIDE = 1.5 * heightmap.SQUARE     # m the cover's sides stand outside the tube's wall (past HOLE_REACH)
COVER_FOOT = 1.0            # m its sides reach under the floor
COVER_EDGE_M = 0.5          # (T1) m past a record's cover's sides the ground its top follows is read (fit)
FOLLOW_DIP = 0.2           # (T1) m a record's cover's top lies under the ground it follows (cover(); over 15 cm: no
                            # second surface under the terrain or a road on it, no hand-over lip against it)
COVER_REACH = 1.0           # the ground over the tube: the lowest of its axis and this far beyond its walls either side
                            # (the terrain's holes reach a square past the wall)
TWIN_GAP = 0.5              # m a headwall keeps from another tube's wall (a twin bore's collar)
MAJOR = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"}

# per look: collar_out, rake, collar_t, wall_t, parapet, top_min, top_max, foot, end_min, wing_t, wing_flare, wing_low
# 0 a mountain bore on a major road: a raked concrete hood (the E39's and the A2's bores, Mapillary 2026-11-12)
# 1 a cut-and-cover mouth: a square-set collar, a lintel with a parapet over the ground, walls straight along the road
# 2 a lesser road's portal in a hillside: a shorter raked concrete hood in a low wall (Rv83 Kilbotn, GitHub #1066: the
#   entrance survey of 2026-11-12 found raked concrete hoods at 5 of its 8 mountain mouths whatever the road, Loibl,
#   Laerdal, Kilbotn, Lantos, Damsgard; masonry only at old ones, Malibu Canyon, the N85, Central Park's arches)
# 3 a low arch (an underpass, a park's transverse): a ring a hand deep in a wall with a parapet, its foot at the floor
# (the hoods: the structure one sees is the hood standing 2 - 4 m out of the slope, the headwall behind it a low ring;
# the first cut, a 0.9 m hood in a headwall 1.8 m over the crown and 3 m beside the opening, read as a flat slab next
# to the Kilbotn / Laerdal photos, 2026-11-12)
LOOKS = {
    0: (2.0, 2.5, 0.55, 0.6, 0.3, 0.6, 1.2, 1.0, 0.8, 0.5, 0.35, 0.5),
    1: (0.25, 0.0, 0.5, 0.6, 1.0, 0.9, 2.5, 1.0, 1.0, 0.5, 0.0, 0.6),
    2: (1.5, 2.0, 0.45, 0.6, 0.3, 0.5, 1.0, 1.0, 0.7, 0.5, 0.3, 0.5),
    3: (0.15, 0.0, 0.4, 0.5, 0.9, 0.6, 2.5, 0.3, 0.9, 0.45, 0.0, 0.6),
}
HOOD_FACE = 0.6             # the hill's face: the ground over the floor this share of the opening's height
LOOK_SIDE = {0: 2.2, 1: FACE_SIDE, 2: 2.0, 3: FACE_SIDE}    # m of headwall beside the opening at most, per look


def _others(roads, cells, frame, parts):
    """fast.Others of the roads a mouth's walls keep off: the ground roads and the tunnel parts round the tile."""
    import mapgeom
    lines = []
    for feats in cells:
        if feats is None or len(feats) == 0:
            continue
        rs = roads.road_specs(feats)
        for i, sp in enumerate(rs):
            if sp is None or sp.kind not in roads.BUILT:
                continue
            for ring in roads.ground_parts(feats, i):
                e, n = mapgeom.enu_xy(feats, frame, ring)
                xy = np.c_[e, n]
                if len(xy) >= 2:
                    lines.append((len(lines), sp.width / 2, xy))
    import roadmesh
    for _fid, spec, xy, _z, _lon in parts:
        xy = np.asarray(xy, np.float64)[:, :2]
        if len(xy) >= 2:
            # (a twin bore's tube and its collar, not only its carriageway: the two headwalls stopped on each other's
            # roads and overlapped by the shoulders between)
            lines.append((len(lines), spec.width / 2 + roadmesh.TUNNEL_SHOULDER + TWIN_GAP, xy))
    return lines


def _crossing(xy, p, t):
    """Does the line xy cross the tube's axis t (unit) at more than 45 degrees where it passes nearest p?"""
    a, b = xy[:-1], xy[1:]
    d = b - a
    tt = np.clip(((p - a) * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0.0, 1.0)
    j = int(np.argmin(dnp.hypot(*(a + tt[:, None] * d - p).T)))
    u = d[j] / max(float(dnp.hypot(*d[j])), 1e-9)
    return abs(float(u[0] * t[0] + u[1] * t[1])) < 0.7071


def _through(lines, p, reach):
    """The indices of the lines passing within reach of p: the mouth's own carriageways (the tunnel's parts, its
    approach, a twin's two roads): not kept off."""
    own = set()
    for k, _hw, xy in lines:
        a, b = xy[:-1], xy[1:]
        d = b - a
        t = np.clip(((p - a) * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0.0, 1.0)
        if float(dnp.hypot(*(a + t[:, None] * d - p).T).min()) < reach:
            own.add(k)
    return own


def fit(roads, tunnels, cells, chunks, parts):
    """chunks with "ground" and "fit" on the tunnel tubes' (the module's head). roads: the roads module."""
    import roadmesh
    if not ON or getattr(tunnels, "_ground", None) is None:
        return chunks
    todo = [c for c in chunks if c.get("tunnel") and not c.get("no_tube") and len(c["n"]) >= 2]
    if not todo:
        return chunks
    fast.require(VERSION, "portal_style")
    others = None
    wing_roads = None
    for c in todo:
        n = np.asarray(c["n"], np.float64)
        xy, z = n[:, :2], n[:, 2]
        hw = float(c["w"]) / 2 + roadmesh.TUNNEL_SHOULDER
        th = float(c.get("tunnel_h") or roadmesh.TUNNEL_H)
        d = np.gradient(xy, axis=0)
        d /= np.maximum(dnp.hypot(*d.T), 1e-9)[:, None]
        left = np.c_[-d[:, 1], d[:, 0]]
        # (T1: a record's tube, whose cover's top follows this ground (cover()), reads it past the cover's own sides: read
        # at COVER_REACH the top stood over the ground falling away beside it, a hand-over lip at its edge (Malta))
        cr = COVER_SIDE + COVER_EDGE_M if c.get("rec") and _follow() else COVER_REACH
        pts = [xy, xy + left * (hw + cr), xy - left * (hw + cr)]
        ends = []
        for e, at in enumerate((0, len(xy) - 1)):
            if not (c.get("portal") or (False, False))[e]:
                ends.append(None)
                continue
            t = xy[1] - xy[0] if e == 0 else xy[-1] - xy[-2]
            t = t / max(float(dnp.hypot(*t)), 1e-9)
            ul = np.array([-t[1], t[0]])
            out = -t if e == 0 else t
            p = xy[at]
            if others is None:
                others = _others(roads, cells, tunnels.frame, parts)
            own = _through(others, p, hw)
            oth = fast.Others([ln for ln in others if ln[0] not in own])
            sides = []
            for sg in (1.0, -1.0):          # how far the headwall reaches before another road
                reach = FACE_SIDE
                for dd in np.arange(FACE_STEP, FACE_SIDE + 1e-9, FACE_STEP):
                    if not oth.clear(p + ul * sg * (hw + dd), None, ROAD_GAP):
                        reach = max(float(dd) - FACE_STEP, FACE_SIDE_MIN)
                        break
                sides.append(reach)
            fx = np.array([-(hw + v) for v in FACE_X[::-1]] + [-0.5 * hw, 0.0, 0.5 * hw] + [hw + v for v in FACE_X])
            look = None
            ws = np.asarray(WING_S, np.float64)
            # A lane through the portal can turn into the wing further along
            # the approach. Check both edges of a boxed mouth's wing against
            # the complete road set, including the lanes passing the portal.
            wet = c.get("uw_cover") and th < roadmesh.TUNNEL_H - 0.05
            if wet and wing_roads is None:
                wing_roads = fast.Others(others)
            wing_ok = []
            for sg, reach in zip((1.0, -1.0), sides):
                ok = reach >= FACE_SIDE - 1e-9
                if ok:
                    lp = [p + ul * sg * (hw + reach + 0.5) + out * s for s in ws]
                    ok = all(oth.clear(q, None, ROAD_GAP) for q in lp)
                    if ok and wet:
                        ok = all(wing_roads.clear(p + ul * sg * (hw + reach + offset) + out * s, None, ROAD_GAP)
                                 for s in ws for offset in (0.0, LOOKS[1][9]))
                wing_ok.append(ok)
            # (ROAD_OVER_ON: which of the headwall's ground samples lie on another road's carriageway, a road crossing
            # over the mouth among them: one through it at more than 45 degrees to the tube, not its own approach)
            over = None
            if ROAD_OVER_ON:
                cross = fast.Others([ln for ln in others if ln[0] not in own or _crossing(ln[2], p, t)])
                over = np.array([[not cross.clear(p + ul * x - out * s_in, None, 0.0) for x in fx]
                                 for s_in in WALL_IN + FACE_IN], bool)
            ends.append({"p": p, "ul": ul, "out": out, "fx": fx, "sides": sides, "wing_ok": wing_ok, "at": at,
                         "i0": sum(len(q) for q in pts), "look": look, "over": over})
            for s_in in FACE_IN:
                pts.append(p[None] + ul[None] * fx[:, None] - out[None] * s_in)
            for sg, reach in zip((1.0, -1.0), sides):
                pts.append(p[None] + ul[None] * sg * (hw + reach + WING_BACK) + out[None] * ws[:, None])
            pts.append(p[None] + out[None] * ws[:, None])
            pts.append((p - out * RISE_IN)[None])
            pts.append(np.array([p + ul * sg * (hw + SIDES_OFF) + out * s for sg in (1.0, -1.0) for s in SIDES_OUT]))
            if over is not None:    # (the wall's footprint rows, last: the default build's samples as they were)
                ends[-1]["iw"] = sum(len(q) for q in pts)
                for s_in in WALL_IN:
                    pts.append(p[None] + ul[None] * fx[:, None] - out[None] * s_in)
        try:
            g = np.asarray(tunnels._ground(np.vstack(pts)), np.float64)
        except Exception:               # (no ground at hand: the plain structure, the tube as it was)
            continue
        k = len(xy)
        c["ground"] = [round(float(v), 2) for v in np.minimum(np.minimum(g[:k], g[k:2 * k]), g[2 * k:3 * k])]
        fits = []
        for en in ends:
            if en is None:
                fits.append(None)
                continue
            i, nx, nw = en["i0"], len(en["fx"]), len(WING_S)
            zf = float(z[en["at"]])
            rows = [g[i + q * nx:i + (q + 1) * nx] for q in range(len(FACE_IN))]
            face = np.max(rows, axis=0) - zf
            # (ROAD_OVER_ON: per column the lowest of a crossing road's samples over the floor: the wall's top there no
            # higher, whatever higher bank stands behind it; Codex review of 80e9b3da)
            cap = None
            if en["over"] is not None and en["over"].any():
                iw = en["iw"]
                wall = [g[iw + q * nx:iw + (q + 1) * nx] for q in range(len(WALL_IN))]
                rd = np.where(en["over"], np.asarray(wall + rows), np.inf).min(axis=0) - zf
                cap = [round(float(v), 2) if np.isfinite(v) else None for v in rd]
            lid = (c.get("portal_lid") or (None, None))[0 if en["at"] == 0 else 1]
            if lid is not None:
                # (the deck or track the 3D solve holds over the mouth, TunnelProfiles.portal_lids: the headwall's top
                # no higher than its underside across the whole face, the deck the box's lid (#269). Its top at the
                # look's least over the crown, the A25's a5c3a6d2 headwall at the Bussi exit stood 1.1 m through the
                # deck of 43017a86 over its mouth, a truck on the deck 0.5 m into it (#363))
                cap = [round(float(lid), 2) if v is None else min(float(v), round(float(lid), 2))
                       for v in (cap or [None] * nx)]
            # the hill's face over the axis: how far in the graded approach goes on before it (a hood reaches out of
            # the face to the mouth: Laerdal's stands ~5 m out of its slope)
            setback = 0.0
            for q, s_in in enumerate(FACE_IN):
                if float(g[i + q * nx + nx // 2] - zf) >= HOOD_FACE * th:
                    break
                setback = s_in
            i += len(FACE_IN) * nx
            wl, wr, rz = g[i:i + nw] - zf, g[i + nw:i + 2 * nw] - zf, g[i + 2 * nw:i + 3 * nw] - zf
            i += 3 * nw
            sd = g[i + 1:i + 5] - zf
            # (the approach's sides over the road out there: the lower side's, the deeper of its two stations)
            rz_s = dnp.interp(SIDES_OUT, WING_S, rz)
            sides_h = min(float((sd[:2] - rz_s).max()), float((sd[2:] - rz_s).max()))
            # how far the hill over the tube climbs over the approach's sides (a bore into a slope: metres; a box under
            # a street level with its trough's walls: none). Over the mouth's own face ground it read nothing once
            # the face is read 5 m in, at the hill's face (Kilbotn, Laerdal: flat lintels, 2026-11-12)
            rise = float(g[i] - zf) - max(sides_h, 0.0)
            args = ()
            if cap is not None and roads.roadsys.SURFACE and not c.get("uw_cover") and th >= roadmesh.TUNNEL_H - 0.05:
                # (dev's BNE_ROADSYS=surface only, as dev ships it: the default build's portal frames as they were)
                fast.require(669, "portal_style crossing clearance")
                args = ((np.asarray(cap, np.float64), roads.TUNNEL_LOW_H, LINTEL_MIN),)
            st = int(fast._ef.portal_style(c.get("cls") in MAJOR or bool(c.get("concrete")), th, rise, sides_h, *args))
            r2 = lambda v: [round(float(x), 2) for x in v]      # noqa: E731
            fits.append({"st": st, "fx": r2(en["fx"]), "fg": r2(face), "ws": list(WING_S),
                         "wl": r2(wl) if en["wing_ok"][0] else None, "wr": r2(wr) if en["wing_ok"][1] else None,
                         "rz": r2(rz), "sl": round(en["sides"][0], 2), "sr": round(en["sides"][1], 2),
                         "sb": round(setback, 2) if st in (0, 2) else 0.0})
            if cap is not None:         # (only then: the default build's fits as they were)
                fits[-1]["cap"] = cap
        if any(f is not None for f in fits):
            c["fit"] = fits
    return chunks


def _look(fitd, low):
    return 3 if low else int(fitd["st"])


def capped(fitd, th, low=False):
    """(face ground (fx,), top_min, short): fitd's headwall ground and its look's top_min with a crossing road's cap
    (fit's "cap", BNE_TUNNEL_ROAD_OVER) taken in: the ground under each capped column the road's less the parapet, so
    the wall's top there is the road's, and top_min no more than the road's height over the crown at the opening's
    columns, LINTEL_MIN at least (short: a road nearer the crown than that, the lintel standing over it)."""
    lk = LOOKS[_look(fitd, low)]
    fg = np.asarray(fitd["fg"], np.float64)
    tmin = float(lk[5])
    cap = fitd.get("cap")
    if not cap:
        return fg, tmin, False
    cv = np.array([np.inf if v is None else float(v) for v in cap], np.float64)
    # (one column further each way: the mesh kernel's top takes its breakpoints between the samples and drops a sample
    # near one, interpolating past a lone capped column; Codex review of b68ade87)
    cv = np.minimum(cv, np.minimum(np.r_[cv[1:], np.inf], np.r_[np.inf, cv[:-1]]))
    fg = np.minimum(fg, cv - float(lk[4]))
    on = np.isfinite(cv)
    if not on.any():
        return fg, tmin, False
    room = float(cv[on].min()) - th
    return fg, max(LINTEL_MIN, min(tmin, room)), room < LINTEL_MIN


def parapet(fitd, low=False):
    return LOOKS[_look(fitd, low)][4]


def crown_top(fitd, th, low=False):
    """The headwall's top over the floor at the opening's middle (earthfast.portal's headwall_top there)."""
    lk = LOOKS[_look(fitd, low)]
    fg, tmin, _short = capped(fitd, th, low)
    g = float(dnp.interp(0.0, fitd["fx"], fg))
    return min(max(g + lk[4], th + tmin), th + lk[6])


def prm(st, th, hw, side_l, side_r, uv_m):
    """earthfast.portal's Prm for look st."""
    co, rake, ct, wt, par, tmin, tmax, foot, emin, wgt, flare, wlow = LOOKS[st]
    side_l, side_r = min(side_l, LOOK_SIDE[st]), min(side_r, LOOK_SIDE[st])
    return np.array([th, hw, co, rake, ct, wt, par, side_l, tmin, tmax, foot, emin, wgt, flare, wlow, uv_m, side_r,
                     COVER_SIDE + 0.1], np.float64)


def setback(fitd, low=False):
    """m the mouth's headwall stands back from its mouth (a hood's, at the hill's face)."""
    return 0.0 if low or fitd is None else float(fitd.get("sb") or 0.0)


def inset(fitd, low=False):
    """(BNE_ROADSYS_TUNNELS, tunnel plan T1) m the whole structure stands back so that nothing of it reaches out past
    the mouth (the record's portal: the map's tag end, nothing moved inward or outward): a hood's collar and its raked
    feet ended at the mouth, not over the approach's lanes. 0 otherwise (the structure as before)."""
    import roadsys
    if not roadsys.TUNNELS or fitd is None:
        return 0.0
    lk = LOOKS[_look(fitd, low)]
    return float(lk[0] + lk[1])


def structure(fitd, p, ul, out, sec, th, hw, uv_m, walls_near=(False, False), low=False):
    """The mouth's structure for roadmesh.tunnel: (positions (n, 3), triangles (m, 3), uvs (n, 2), codes (m,): 0 the
    structure, 1 soil). p: the mouth's floor centre in the mesh's coordinates; walls_near: (left, right) a cutting's
    retaining wall already stands there (no wing wall on that side)."""
    fast.require(VERSION, "portal_mesh")
    st = _look(fitd, low)
    none = np.zeros(0)
    # a hood: its headwall back at the hill's face, the hood reaching out from there to the mouth
    sb = setback(fitd, low)
    ins = inset(fitd, low)
    p = np.asarray(p, np.float64) - np.r_[np.asarray(out, np.float64) * (sb + ins), 0.0]
    ws = np.asarray(fitd["ws"], np.float64) + sb + ins
    wl = np.asarray(fitd["wl"], np.float64) if fitd.get("wl") is not None and not walls_near[0] else none
    wr = np.asarray(fitd["wr"], np.float64) if fitd.get("wr") is not None and not walls_near[1] else none
    pr = prm(st, th, hw, float(fitd["sl"]), float(fitd["sr"]), uv_m)
    fg, pr[8], _short = capped(fitd, th, low)       # (a crossing road's cap: BNE_TUNNEL_ROAD_OVER)
    pr[2] += sb
    pr = np.r_[pr, sb]          # (inner_from: the tube's own walls are the hood's inside up to the mouth)
    return fast._ef.portal_mesh([float(v) for v in p], [float(v) for v in ul], [float(v) for v in out], pr,
                                np.ascontiguousarray(sec, np.float64), np.asarray(fitd["fx"], np.float64),
                                np.ascontiguousarray(fg, np.float64), ws, wl, wr, np.asarray(fitd["rz"], np.float64))


def cover(mid, left, z, ground, hw, th, caps, uv_m, soil_uv_m, sec=None, rec=True, over=COVER_OVER):
    """The tube's outside over its bare rows for roadmesh.tunnel (earthfast.tunnel_cover_mesh); sec: the tube's section
    (roadmesh._tunnel_section), the opening its end caps inside the hill leave clear; rec: a tube of the road system's
    record (its top follows the ground only then: a network on the legacy solve keeps its cover as before)."""
    fast.require(VERSION, "tunnel_cover_mesh")
    follow = rec and _follow()
    # (T1: a followed top lies FOLLOW_DIP under the ground, the need lowered with it so the same rows are bare: at the
    # ground it was a second surface under the terrain where that is kept, two owners under a road crossing over the
    # tube (Seal Beach's I-405 over its connector, 2026-11-25); a hole's edge stands FOLLOW_DIP over it, within the
    # seam rule's tolerance)
    dip = FOLLOW_DIP if follow else 0.0
    return fast._ef.tunnel_cover_mesh(np.ascontiguousarray(mid, np.float64), np.ascontiguousarray(left, np.float64),
                                      np.ascontiguousarray(z, np.float64),
                                      np.ascontiguousarray(np.asarray(ground, np.float64) - dip),
                                      float(hw + COVER_SIDE), float(th), float(over), COVER_NEED - dip, COVER_FOOT,
                                      bool(caps[0]), bool(caps[1]), float(uv_m), float(soil_uv_m),
                                      np.ascontiguousarray(np.zeros((0, 2)) if sec is None else sec, np.float64),
                                      *((True,) if follow else ()))


def _follow():
    """(BNE_ROADSYS_TUNNELS, 629) the tube's cover's top rises to the ground over its rows (earthfast cover_follow): the
    record's holes' edges meet it (the seam rule)."""
    import roadsys
    return roadsys.TUNNELS
