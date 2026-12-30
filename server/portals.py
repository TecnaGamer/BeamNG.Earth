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
import functools
import logging
import os

import numpy as np

import fast
import dnp
import revisit

ON = os.environ.get("BNE_PORTALS", "1") != "0"
NORWAY_ROCK_ON = revisit.switch_on("BNE_NORWAY_ROCK_PORTALS")     # (off by default; PR #1622)
NORWAY_ROCK_VERSION = 1     # (in the keys while on, rock_identity: bumped when its rule or look changes)
NORWAY_ROCK_ABI = 1         # portal.rs' portal_style_no
BARE_ROCK = 4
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
COVER_SIDE = 1.5            # m the cover's sides stand outside the tube's wall (past the terrain hole's edge)
COVER_FOOT = 1.0            # m its sides reach under the floor
COVER_REACH = 1.0           # the ground over the tube: the lowest of its axis and this far beyond its walls either side
                            # (the terrain's holes reach TUNNEL_HOLE_MARGIN and a square past the wall)
TWIN_GAP = 0.5              # m a headwall keeps from another tube's wall (a twin bore's collar)
# A road or lane on the ground over a mouth keeps its driven width, with every road setting (the service lane over
# the Harbor Tunnel's north mouth, 39.262575,-76.565443, 2026-12-27: the headwall's parapet 0.79 m high across all of
# it; the lane runs along over the tube, so BNE_TUNNEL_ROAD_OVER's crossing test took it for the mouth's own road, and
# its columns stand up to 6 m apart). The wall's own footprint is read every LANE_STEP along the mouth's plane for the
# ground roads of every class and surface but the foot ways; where one lies on it with its ground well over the
# floor on both sides of the wall, the wall gets columns of its own at the lane's edges and its top there is the lane's
# ground (fit's "cap"), LANE_EDGE beside it too, at its full height again a further LANE_EDGE on: the wall stays whole
# beside the lane. A road along the wall whose edge reaches out over the cutting keeps the wall as its parapet (the
# street over the Harbor Tunnel's lid, 39.26374,-76.56407), and a wing wall stays along a lane's edge and ends before
# a lane that crosses its line. BNE_PORTAL_LANES=off: the mouths as before.
LANES_ON = os.environ.get("BNE_PORTAL_LANES", "on") != "off"
LANE_STEP = 0.25            # m between the footprint's samples along the mouth's plane
LANE_ROWS = (0.0, 0.3, 0.6)  # m inside the wall's face: its front, middle and back (wall_t): where a lane lies on it
LANE_SIDES = (0.3, 0.6, -0.4, -1.0)     # ... and where the lane's ground is read: on the wall and before its face
LANE_BACK = (0.0, 1.0, 3.0, 5.0)        # m inside the mouth's plane a wall's face may stand: at it, or a hood's (FACE_IN)
LANE_EDGE = 0.3             # m beside the lane the wall's top stays at the lane's ground
LANE_COL = 1.0              # m between the wall's columns across a lane at most (its cross slope)
LANE_UP = 0.5               # of the tube's height: a lane's ground this far over the floor is a lane over the mouth
                            # (the mouth's own approach and a twin's lie at the floor's level)
WING_END = -1000.0          # a wing station's ground with a lane on the wing's line: the wall ends a station before
                            # (earthfast.portal ends a wing where its top comes down to the road; a number, so the
                            # fit stays plain JSON)
LANE_KERB = 0.75            # m of a lane's width, at its edge, a wing wall may stand in along it
LANE_NEAR = 25.0            # m round the mouth (past the tube's wall) a lane is looked for: the wall and its wings
LANE_END_SIDE = 1.0         # a line ending this near the tube's walls, sideways ...
LANE_END_OUT = 3.0          # ... and this near the mouth's plane ends in the opening: the mouth's own road, no lane
LANE_FOOT = {"footway", "path", "pedestrian", "steps", "bridleway", "corridor", "cycleway"}
MAJOR = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"}

# per look: collar_out, rake, collar_t, wall_t, parapet, top_min, top_max, foot, end_min, wing_t, wing_flare, wing_low
# 0 a mountain bore on a major road: a raked concrete hood (the E39's and the A2's bores, Mapillary 2026-11-12)
# 1 a cut-and-cover mouth: a square-set collar, a lintel with a parapet over the ground, walls straight along the road
# 2 a lesser road's portal in a hillside: a shorter raked concrete hood in a low wall (Rv83 Kilbotn, GitHub #1066: the
#   entrance survey of 2026-11-12 found raked concrete hoods at 5 of its 8 mountain mouths whatever the road, Loibl,
#   Laerdal, Kilbotn, Lantos, Damsgard; masonry only at old ones, Malibu Canyon, the N85, Central Park's arches)
# 3 a low arch (an underpass, a park's transverse): a ring a hand deep in a wall with a parapet, its foot at the floor
# 4 a compact bare-rock headwall with no projecting collar or parapet
# (the hoods: the structure one sees is the hood standing 2 - 4 m out of the slope, the headwall behind it a low ring;
# the first cut, a 0.9 m hood in a headwall 1.8 m over the crown and 3 m beside the opening, read as a flat slab next
# to the Kilbotn / Laerdal photos, 2026-11-12)
LOOKS = {
    0: (2.0, 2.5, 0.55, 0.6, 0.3, 0.6, 1.2, 1.0, 0.8, 0.5, 0.35, 0.5),
    1: (0.25, 0.0, 0.5, 0.6, 1.0, 0.9, 2.5, 1.0, 1.0, 0.5, 0.0, 0.6),
    2: (1.5, 2.0, 0.45, 0.6, 0.3, 0.5, 1.0, 1.0, 0.7, 0.5, 0.3, 0.5),
    3: (0.15, 0.0, 0.4, 0.5, 0.9, 0.6, 2.5, 0.3, 0.9, 0.45, 0.0, 0.6),
    BARE_ROCK: (0.0, 0.0, 0.0, 0.6, 0.0, 0.5, 0.8, 1.0, 0.7, 0.5, 0.3, 0.5),
}
HOOD_FACE = 0.6             # the hill's face: the ground over the floor this share of the opening's height
LOOK_SIDE = {0: 2.2, 1: FACE_SIDE, 2: 2.0, 3: FACE_SIDE, BARE_ROCK: 2.0}    # m beside the opening at most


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


class _Lanes:
    """Every road and lane on the ground round the tile, whatever its surface (a farm track too) but the foot ways:
    what a mouth's walls never stand across (LANES_ON). lines: fast.Others' (id, half width, polyline)."""

    def __init__(self, roads, cells, frame):
        import mapgeom
        self.lines = []
        for feats in cells:
            if feats is None or len(feats) == 0:
                continue
            for i, sp in enumerate(roads.road_specs(feats)):
                if sp is None or sp.cls in LANE_FOOT:
                    continue
                for ring in roads.ground_parts(feats, i):
                    e, n = mapgeom.enu_xy(feats, frame, ring)
                    xy = np.c_[e, n]
                    if len(xy) >= 2:
                        self.lines.append((len(self.lines), sp.width / 2, xy))
        n = len(self.lines)
        self.half = np.array([ln[1] for ln in self.lines], np.float64)
        self.lo = np.array([ln[2].min(0) for ln in self.lines], np.float64).reshape(n, 2)
        self.hi = np.array([ln[2].max(0) for ln in self.lines], np.float64).reshape(n, 2)
        self.ends = np.array([ln[2][[0, -1]] for ln in self.lines], np.float64).reshape(n, 2, 2)

    def over(self, p, ul, out, hw):
        """fast.Others of the lanes that may pass over the mouth at p (None: none near): those within LANE_NEAR of
        it, without the ones that end in its opening (within LANE_END_SIDE of the tube's walls and LANE_END_OUT of the
        mouth's plane): the mouth's own approach, a twin's, a road that joins them there. Their round ends lie on the
        wall's footprint, and where the hill's face stands at the mouth the ground under them is the hill's."""
        if not len(self.lines):
            return None
        r = hw + LANE_NEAR + self.half
        near = ((self.lo[:, 0] <= p[0] + r) & (self.hi[:, 0] >= p[0] - r)
                & (self.lo[:, 1] <= p[1] + r) & (self.hi[:, 1] >= p[1] - r))
        d = self.ends - np.asarray(p, np.float64)
        side = d[:, :, 0] * ul[0] + d[:, :, 1] * ul[1]
        along = d[:, :, 0] * out[0] + d[:, :, 1] * out[1]
        own = ((np.abs(side) <= hw + LANE_END_SIDE) & (np.abs(along) <= LANE_END_OUT)).any(axis=1)
        keep = np.flatnonzero(near & ~own)
        return fast.Others([self.lines[k] for k in keep]) if len(keep) else None


def lane_columns(fx, face, cap, lx, h):
    """A headwall's columns with the lanes over it taken in: (fx, face, cap) with columns added. fx ascending, face the
    ground behind the wall over the floor, cap per column a road's height over the floor or None (cap itself None:
    none); lx ascending, LANE_STEP apart: the footprint's stations, h the lane's ground over the floor there (NaN: no
    lane). Each run of lane stations gets columns at its edges (a step outside its outermost stations: the lane's
    edge lies between), every LANE_COL across it, and LANE_EDGE and twice LANE_EDGE beside it; a column within the
    run is capped at the lane's lowest ground within LANE_COL of it. (capped() takes a cap one column further each
    way: the first column beside the lane is at the lane's ground, the second at the wall's full height.)"""
    fx, face = np.asarray(fx, np.float64), np.asarray(face, np.float64)
    lx, h = np.asarray(lx, np.float64), np.asarray(h, np.float64)
    idx = np.flatnonzero(np.isfinite(h))
    if not len(idx) or len(fx) < 2:
        return fx, face, cap
    step = float(lx[1] - lx[0]) if len(lx) > 1 else LANE_STEP
    runs = [(r, float(lx[r[0]]) - step, float(lx[r[-1]]) + step)
            for r in np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1)]
    cols = [float(x) for x in fx]
    for _r, a, b in runs:
        n = max(1, int(np.ceil((b - a) / LANE_COL)))
        for x in [a - 2 * LANE_EDGE, a - LANE_EDGE, *np.linspace(a, b, n + 1), b + LANE_EDGE, b + 2 * LANE_EDGE]:
            x = round(float(x), 2)
            if fx[0] < x < fx[-1] and all(abs(x - c) >= 0.05 for c in cols):
                cols.append(x)
    cols = np.array(sorted(cols))
    was = dict(zip((float(x) for x in fx), cap)) if cap is not None else {}
    out = []
    for x in cols:
        c = was.get(float(x))
        for r, a, b in runs:
            if a - 1e-9 <= x <= b + 1e-9:
                near = r[np.abs(lx[r] - x) <= LANE_COL + step]
                v = float(h[near].min()) if len(near) else float(h[r].min())
                c = v if c is None else min(float(c), v)
        out.append(c)
    return cols, dnp.interp(cols, fx, face), out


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


@functools.lru_cache(maxsize=1)
def _rock_kernel():
    """Has the native module portal_style_no? Without it the option is left off, said once."""
    try:
        fast.require(0, "Norway's bare-rock tunnel mouths")
        fast.require_abi("NORWAY_ROCK_ABI", NORWAY_ROCK_ABI, "Norway's bare-rock tunnel mouths")
    except fast.NativeMissing as exc:
        logging.getLogger("earthd.portals").error("BNE_NORWAY_ROCK_PORTALS is left off: %s", exc)
        return False
    return True


def rock_identity():
    """MapData.versions()' entry while Norway's bare-rock mouths are built (their rule and the border data that says
    where Norway is), else None."""
    if not NORWAY_ROCK_ON or not _rock_kernel():
        return None
    import countrybounds
    return NORWAY_ROCK_VERSION, countrybounds.signature()


def _norway_style(st, frame, chunk, end, cap, th, rise, near_cover):
    e = int(end["at"] != 0)
    if (st != 2 or frame is None or cap is not None
            or (chunk.get("cap_m") or (None, None))[e] is not None or chunk.get("uw_cover")
            or chunk.get("tube_only") or min(end["sides"]) < LOOK_SIDE[BARE_ROCK]):
        return st
    lat, lon, _ = frame.enu_to_geodetic(*end["p"], 0.0)
    if 57 <= lat <= 72 and 3 <= lon <= 33:
        import countrybounds
        border = countrybounds.bundled()
        if isinstance(border, countrybounds.Absent):    # (not there yet: the usual mouth, in a build not kept)
            revisit.fault(here=True)
        elif border.at(lat, lon) == "NO" and _rock_kernel():
            return int(fast._ef.portal_style_no(st, th, rise, near_cover, float(chunk.get("tunnel_len", 0.0))))
    return st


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
    lanes = None
    for c in todo:
        n = np.asarray(c["n"], np.float64)
        xy, z = n[:, :2], n[:, 2]
        hw = float(c["w"]) / 2 + roadmesh.TUNNEL_SHOULDER
        th = float(c.get("tunnel_h") or roadmesh.TUNNEL_H)
        d = np.gradient(xy, axis=0)
        d /= np.maximum(dnp.hypot(*d.T), 1e-9)[:, None]
        left = np.c_[-d[:, 1], d[:, 0]]
        cr = COVER_REACH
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
            # (LANES_ON: the wall's footprint on a ground road or lane, per station along the mouth's plane, for the wall
            # at the mouth and at each place a hood's stands back to, LANE_BACK)
            lane = {}
            wing_end = []
            lx = None
            if LANES_ON:
                if lanes is None:
                    lanes = _Lanes(roads, cells, tunnels.frame)
                near = lanes.over(p, ul, out, hw)
                if near is not None:
                    nl = int(np.ceil((hw + FACE_X[-1]) / LANE_STEP))
                    lx = np.arange(-nl, nl + 1) * LANE_STEP
                    for back in LANE_BACK:
                        on = np.array([[not near.clear(p + ul * x - out * (back + s_in), None, 0.0) for x in lx]
                                       for s_in in LANE_ROWS], bool).any(axis=0)
                        if on.any():
                            lane[back] = np.flatnonzero(on)
                    # (a wing wall ends before the first of its stations with a lane across its line, there or half
                    # way from the station before: wing_end, the stations it keeps. Along a lane's outer LANE_KERB it
                    # stays, the kerb between the lane and the cutting)
                    for sg, reach in zip((1.0, -1.0), sides):
                        on = [not all(near.clear(p + ul * sg * (hw + reach + offset) + out * (s - back), None, -LANE_KERB)
                                      for offset in (0.0, LOOKS[1][9]) for back in (0.0, 0.5 * (ws[1] - ws[0])))
                              for s in ws]
                        wing_end.append(on.index(True) if True in on else len(ws))
            # (ROAD_OVER_ON: which of the headwall's ground samples lie on another road's carriageway, a road crossing
            # over the mouth among them: one through it at more than 45 degrees to the tube, not its own approach)
            over = None
            if ROAD_OVER_ON:
                cross = fast.Others([ln for ln in others if ln[0] not in own or _crossing(ln[2], p, t)])
                over = np.array([[not cross.clear(p + ul * x - out * s_in, None, 0.0) for x in fx]
                                 for s_in in WALL_IN + FACE_IN], bool)
            ends.append({"p": p, "ul": ul, "out": out, "fx": fx, "sides": sides, "wing_ok": wing_ok, "at": at,
                         "i0": sum(len(q) for q in pts), "look": look, "over": over, "lane": lane, "lx": lx, "wing_end": wing_end, "il": {}})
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
            for back, idx in lane.items():      # (the lane stations' ground either side of the wall, after everything else)
                ends[-1]["il"][back] = sum(len(q) for q in pts)
                for s_in in LANE_SIDES:
                    pts.append(p[None] + ul[None] * lx[idx][:, None] - out[None] * (back + s_in))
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
            # the hill's face over the axis: how far in the graded approach goes on before it (a hood reaches out of
            # the face to the mouth: Laerdal's stands ~5 m out of its slope)
            setback = 0.0
            for q, s_in in enumerate(FACE_IN):
                if float(g[i + q * nx + nx // 2] - zf) >= HOOD_FACE * th:
                    break
                setback = s_in
            i += len(FACE_IN) * nx
            wl, wr, rz = g[i:i + nw] - zf, g[i + nw:i + 2 * nw] - zf, g[i + 2 * nw:i + 3 * nw] - zf
            for wg, k in zip((wl, wr), en["wing_end"]):     # (a lane on the wing's line: no ground for it from there)
                wg[k:] = WING_END
            i += 3 * nw
            sd = g[i + 1:i + 5] - zf
            # (the approach's sides over the road out there: the lower side's, the deeper of its two stations)
            rz_s = dnp.interp(SIDES_OUT, WING_S, rz)
            sides_h = min(float((sd[:2] - rz_s).max()), float((sd[2:] - rz_s).max()))
            # how far the hill over the tube climbs over the approach's sides (a bore into a slope: metres; a box under
            # a street level with its trough's walls: none). Over the mouth's own face ground it read nothing once
            # the face is read 5 m in, at the hill's face (Kilbotn, Laerdal: flat lintels, 2026-11-12)
            rise = float(g[i] - zf) - max(sides_h, 0.0)

            def style(cap):
                args = ()
                if cap is not None and roads.MAPPED_RANGES() and not c.get("uw_cover") and th >= roadmesh.TUNNEL_H - 0.05:
                    fast.require(669, "portal_style crossing clearance")
                    args = ((np.array([np.nan if v is None else v for v in cap], np.float64), roads.TUNNEL_LOW_H,
                             LINTEL_MIN),)
                return int(fast._ef.portal_style(c.get("cls") in MAJOR or bool(c.get("concrete")), th, rise, sides_h, *args))

            def with_lanes(st):
                """(fx, face, cap) with the lanes over the wall where look st's stands (a hood's: back at the hill's
                face): the stations on a lane whose ground lies well over the floor on both sides of the wall, the
                lane's lowest there (a road along the wall with its edge out over the cutting is no lane over it: the
                wall is its parapet)."""
                back = setback if st in (0, 2) and th >= roadmesh.TUNNEL_H - 0.05 else 0.0
                idx = en["lane"].get(back)
                if idx is None:
                    return en["fx"], face, cap
                i0, n = en["il"][back], len(idx)
                h = np.min([g[i0 + q * n:i0 + (q + 1) * n] for q in range(len(LANE_SIDES))], axis=0) - zf
                hl = np.full(len(en["lx"]), np.nan)
                hl[idx] = np.where(h >= LANE_UP * th, h, np.nan)
                if not np.isfinite(hl).any():
                    return en["fx"], face, cap
                x, f, cp = lane_columns(en["fx"], face, cap, en["lx"], hl)
                return x, f, [None if v is None else round(float(v), 2) for v in cp]

            # (the look from the roads over the mouth, the lanes among them; a hood's wall stands back, so the lanes on
            # it are read again where the look changes with them, once: a compact mouth then, with its own lanes)
            st = style(cap)
            fxs, lface, lcap = en["fx"], face, cap
            if en["lane"]:
                fxs, lface, lcap = with_lanes(st)
                st2 = style(lcap)
                if st2 != st:
                    st = st2
                    fxs, lface, lcap = with_lanes(st)
            if NORWAY_ROCK_ON and th >= roadmesh.TUNNEL_H - 0.05:
                rock = _norway_style(st, getattr(tunnels, "frame", None), c, en, lcap, th, rise,
                                     float(rows[0][nx // 2] - zf))
                if rock != st:      # (its wall stands at the mouth, not back at the hill's face: the lanes over it there)
                    at_mouth = with_lanes(rock) if en["lane"] else (fxs, lface, lcap)
                    if at_mouth[2] is None:     # (a lane over the mouth keeps the usual look, as a road's cap does)
                        st, (fxs, lface, lcap) = rock, at_mouth
            face, cap = lface, lcap
            r2 = lambda v: [round(float(x), 2) for x in v]      # noqa: E731
            fits.append({"st": st, "fx": r2(fxs), "fg": r2(face), "ws": list(WING_S),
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


def bare_rock(fitd, low=False):
    return _look(fitd, low) == BARE_ROCK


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


def structure(fitd, p, ul, out, sec, th, hw, uv_m, walls_near=(False, False), low=False):
    """The mouth's structure for roadmesh.tunnel: (positions (n, 3), triangles (m, 3), uvs (n, 2), codes (m,): 0 the
    structure, 1 soil). p: the mouth's floor centre in the mesh's coordinates; walls_near: (left, right) a cutting's
    retaining wall already stands there (no wing wall on that side)."""
    fast.require(VERSION, "portal_mesh")
    st = _look(fitd, low)
    none = np.zeros(0)
    # a hood: its headwall back at the hill's face, the hood reaching out from there to the mouth
    sb = setback(fitd, low)
    p = np.asarray(p, np.float64) - np.r_[np.asarray(out, np.float64) * sb, 0.0]
    ws = np.asarray(fitd["ws"], np.float64) + sb
    wl = np.asarray(fitd["wl"], np.float64) if fitd.get("wl") is not None and not walls_near[0] else none
    wr = np.asarray(fitd["wr"], np.float64) if fitd.get("wr") is not None and not walls_near[1] else none
    pr = prm(st, th, hw, float(fitd["sl"]), float(fitd["sr"]), uv_m)
    fg, pr[8], _short = capped(fitd, th, low)       # (a crossing road's cap: BNE_TUNNEL_ROAD_OVER)
    pr[2] += sb
    pr = np.r_[pr, sb]          # (inner_from: the tube's own walls are the hood's inside up to the mouth)
    return fast._ef.portal_mesh([float(v) for v in p], [float(v) for v in ul], [float(v) for v in out], pr,
                                np.ascontiguousarray(sec, np.float64), np.asarray(fitd["fx"], np.float64),
                                np.ascontiguousarray(fg, np.float64), ws, wl, wr, np.asarray(fitd["rz"], np.float64))


def cover(mid, left, z, ground, hw, th, caps, uv_m, soil_uv_m, sec=None, over=COVER_OVER):
    """The tube's outside over its bare rows for roadmesh.tunnel (earthfast.tunnel_cover_mesh); sec: the tube's section
    (roadmesh._tunnel_section), the opening its end caps inside the hill leave clear."""
    fast.require(VERSION, "tunnel_cover_mesh")
    return fast._ef.tunnel_cover_mesh(np.ascontiguousarray(mid, np.float64), np.ascontiguousarray(left, np.float64),
                                      np.ascontiguousarray(z, np.float64),
                                      np.ascontiguousarray(np.asarray(ground, np.float64)),
                                      float(hw + COVER_SIDE), float(th), float(over), COVER_NEED, COVER_FOOT,
                                      bool(caps[0]), bool(caps[1]), float(uv_m), float(soil_uv_m),
                                      np.ascontiguousarray(np.zeros((0, 2)) if sec is None else sec, np.float64))
