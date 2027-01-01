"""Street furniture (the user, 2026-10-13: "make the world look alive"): street lights along the sidewalks
of town streets and wooden utility poles along country roads, placed per road tile with the road tile's
geometry (roads.build_tile) and shown by the mod as Forest items (trees.lua groups "streetlight", "pole").

Spacing from the stock maps and US practice: West Coast USA's lamps stand ~17 m from their nearest
neighbour (often across the street; ~30-40 m along one side), residential streets in US towns light one
side every ~35-45 m, arterials both sides staggered every ~30 m; utility poles every ~40-50 m on one side.
Each road's lamps sit at fixed distances along the road from its first vertex with a phase hashed from the
road's id, so every tile (and every anchor) puts them in the same places (ROADMAP "deterministic
generation"). Pure.
"""
import functools
import hashlib
import math
import os

import numpy as np
import dmath
import dnp

import citylamps
import designsigns
import localpoi
import poleprofiles

# class: (spacing m along one side, both sides staggered: a lamp every half that along the road). Measured (the user,
# 2026-10-27: "check that they are realistically spaced apart") from OpenStreetMap's mapped street lamps (Overture
# infrastructure street_lamp, matched to the nearest street, gaps along it): Prague, Warsaw, Szeged and Utrecht's main
# roads ~30 m, their residential streets 25-30 m, nearly all on one side (the wide ones: both, or the median).
LAMP_SPACING = {"trunk": (60.0, True), "primary": (60.0, True), "secondary": (30.0, False), "tertiary": (30.0, False),
                "residential": (28.0, False), "unclassified": (32.0, False), "living_street": (25.0, False)}
# North America (LAMP_REGIONS "na"): the cities' design standards, sparser: arterials 200-250 ft along a side,
# staggered (Phoenix; San Antonio 150-200 ft), collectors 250 ft staggered (Queen Creek AZ), local streets 250-300 ft
# (Liberty MO, Moorhead MN; Queen Creek up to 500 ft); on utility poles every other pole (TOWN_POLE_SPACING x 2)
LAMP_SPACING_NA = {"trunk": (70.0, True), "primary": (70.0, True), "secondary": (76.0, True), "tertiary": (76.0, False),
                   "residential": (76.0, False), "unclassified": (90.0, False), "living_street": (45.0, False)}
# ... and their dense cores (a tile not `town`: building coverage POLES_COVERAGE or more) closer on the side streets:
# Washington DC 60-150 ft (DDOT), Columbus' post tops 150-170 ft, Chicago's davits opposite or staggered
LAMP_SPACING_NA_DENSE = dict(LAMP_SPACING_NA, residential=(46.0, False), unclassified=(50.0, False),
                             living_street=(40.0, False))
LAMP_REGIONS = {"US": "na", "CA": "na"}
# US states' own practice (the state DOTs' lighting policies and their largest cities' design manuals, researched
# 2026-10-27: .claude/work/street_lighting_research.md):
# - the Mountain West and Oklahoma light single-family local streets at their intersections, mid-block only past
#   300-600 ft (Salt Lake City, Denver, Boise, Oklahoma City; Elko 350-500 ft, Las Cruces 250-400 ft): "na:sparse"
# - California, Oregon, Washington and Virginia light their freeways at the interchanges only (ramp gores, merges and
#   terminals; "nodes, not roads": VDOT), never the urban mainline as the Midwest's, Texas' and Florida's metros do:
#   "na:ramps"
US_SPARSE_LOCAL = {"UT", "CO", "ID", "NV", "OK", "MT", "WY", "NM"}
US_RAMPS_ONLY = {"CA", "OR", "WA", "VA"}
LAMP_SPACING_NA_SPARSE = dict(LAMP_SPACING_NA, residential=(130.0, False), unclassified=(150.0, False),
                              living_street=(60.0, False))
LAMP_SPACING_NA_SPARSE_DENSE = dict(LAMP_SPACING_NA_DENSE, residential=(60.0, False), unclassified=(66.0, False))




def _owns(box, x, y):
    """Is (x, y) the tile's own point (geotiles.box_owns: a geotile's exactly, an anchor tile's half-open box)?"""
    import geotiles
    return geotiles.box_owns(box, x, y)

def lamp_region(country, region=None):
    """The street lamp rules of a country (ISO 3166 alpha-2) and region (ISO 3166-2, e.g. "US-CA"): "na",
    "na:sparse" or "na:ramps" (LAMP_SPACING_NA and the states' practice) or None (LAMP_SPACING)."""
    r = LAMP_REGIONS.get(str(country or "").upper())
    state = str(region or "").upper().partition("-")[2]
    if r == "na" and str(country or "").upper() == "US":
        if state in US_SPARSE_LOCAL:
            return "na:sparse"
        if state in US_RAMPS_ONLY:
            return "na:ramps"
    return r


def _na(region):
    return str(region or "").startswith("na")


def lamp_spacing(region, dense=False):
    """The class -> (spacing, both) table of a lamp region (dense: a city's core)."""
    if region == "na:sparse":
        return LAMP_SPACING_NA_SPARSE_DENSE if dense else LAMP_SPACING_NA_SPARSE
    if _na(region):
        return LAMP_SPACING_NA_DENSE if dense else LAMP_SPACING_NA
    return LAMP_SPACING


def highway_lit(region, link, urban):
    """Is a highway (HIGHWAY_CLASSES) lit: every ramp in built-up land, and in the country only at its ends
    (PARTIAL_END_M) except in sparse regions (na:sparse), where a rural ramp needs mapped lighting as the rural mainline
    does (wyo-backroads' PR #1117: I-25's unlit ramps from Carr to Cheyenne); the mainline in built-up land, except
    where the state lights its interchanges only. Mapped lit=* wins over all of this (place)."""
    return (bool(link) and (bool(urban) or region != "na:sparse")) or (bool(urban) and region != "na:ramps")
LAMP_CURB_M = 0.5           # m from the curb onto the sidewalk
POLE_SPACING = 45.0
POLE_CLASSES = {"secondary", "tertiary", "residential", "unclassified"}
POLE_OFF_M = 2.4            # m beyond the carriageway's edge
# A road with mapped utility poles along it (mappedpoles.road_points: this many within this far of its edge) guesses
# none of its own: the mapped ones stand there (the user, 2026-11-07, of a village with its poles in OpenStreetMap)
MAPPED_ALONG_MIN = 2
MAPPED_ALONG_M = 15.0
END_CLEAR_M = 4.0           # m kept clear of a run's ends (corners, crosswalk ramps)
CLEAR_OTHER_M = 1.5         # m kept off another road's carriageway
G_LAMP, G_POLE = "streetlight", "pole"


def _h01(*vals):
    h = hashlib.blake2b(repr(vals).encode(), digest_size=8).digest()
    return int.from_bytes(h, "little") / 2.0 ** 64


def _arclen(p):
    d = dnp.hypot(*np.diff(p[:, :2], axis=0).T)
    return np.concatenate([[0.0], np.cumsum(d)])


def _project(line, q):
    """Arc length along polyline line (k, 2+) of the nearest point to each q (m, 2)."""
    a, b = line[:-1, :2], line[1:, :2]
    d = b - a
    L2 = np.maximum((d * d).sum(1), 1e-12)
    t = np.clip(((q[:, None, :] - a[None]) * d[None]).sum(2) / L2[None], 0, 1)
    p = a[None] + t[..., None] * d[None]
    dist = dnp.hypot(*(q[:, None, :] - p).transpose(2, 0, 1))
    k = dist.argmin(1)
    s = _arclen(line)
    return s[k] + t[np.arange(len(q)), k] * np.sqrt(L2[k])


def _at(line, s):
    """Points (and unit directions) at arc lengths s along line (k, 3)."""
    ss = _arclen(line)
    s = np.clip(s, 0, ss[-1])
    k = np.clip(np.searchsorted(ss, s, side="right") - 1, 0, len(line) - 2)
    seg = line[k + 1] - line[k]
    L = np.maximum(ss[k + 1] - ss[k], 1e-9)
    t = (s - ss[k]) / L
    p = line[k] + seg * t[:, None]
    d = seg[:, :2] / L[:, None]
    return p, d


def _yaw(dx, dy):
    """Degrees of a Forest item's rotation that turns its local +x toward (dx, dy) (trees.lua: setFromEuler
    with -yaw about z, the engine's clockwise headings)."""
    return math.degrees(dmath.atan2(dy, dx)) % 360.0


def _road_arm_lines(roads):
    """{fid: [centreline (k, 2 or 3)]} of roads (build_tile's, one per ground part) for arm_line_for."""
    out = {}
    for fid, _spec, pts, _lon in roads:
        if len(pts) >= 2:
            out.setdefault(fid, []).append(np.asarray(pts, np.float64))
    return out


def arm_line_for(arm, arm_lines):
    """The centreline (k, 2 or 3) of arm's road from its junction outward: the piece that ends at the junction."""
    pieces = arm_lines.get(arm[0]) if arm_lines else None
    if not pieces:
        return None
    pts = min(pieces, key=lambda q: float(dnp.hypot(*(q[0 if arm[4] else -1, :2] - arm[3][:2]))))
    return pts if arm[4] else pts[::-1]


def arm_station_pose(line, station, u, anchor=None):
    """(point xy, unit tangent away from the junction) at `station` m along arm centreline `line`, or None.

    line: centreline ordered from the junction outward. u: the arm's unit vector at the junction. anchor: the
    junction point the station is measured from (default line[0]). A straight arm (the line itself, not its vertices
    alone, within 0.05 m of the junction ray up to station + 12 m) returns anchor + u * station with tangent u, so straight approaches keep the
    old exact result. A curved arm walks the polyline by arc length from anchor's projection and takes the local
    segment's tangent; past the line's end it continues along the last segment."""
    if line is None:
        return None
    p = np.asarray(line, np.float64)
    if p.ndim != 2 or len(p) < 2:
        return None
    p = p[:, :2]
    keep = np.concatenate([[True], dnp.hypot(*np.diff(p, axis=0).T) > 1e-9])
    p = p[keep]
    if len(p) < 2:
        return None
    u = np.asarray(u, np.float64)[:2]
    nu = float(dnp.hypot(*u))
    if nu < 1e-9:
        return None
    u = u / nu
    station = float(station)
    a = p[0] if anchor is None else np.asarray(anchor, np.float64)[:2]
    if min(float(dnp.hypot(*(p[0] - a))), float(dnp.hypot(*(p[-1] - a)))) > 1.0:
        return None                     # (no ground centreline piece at this junction: keep the old ray)
    seg = p[1:] - p[:-1]
    L = dnp.hypot(seg[:, 0], seg[:, 1])
    L = np.maximum(L, 1e-12)
    ss = np.concatenate([[0.0], np.cumsum(L)])
    dirs = seg / L[:, None]
    v = a - p[:-1]
    t = np.clip((v * seg).sum(1) / (L * L), 0.0, 1.0)
    proj = p[:-1] + t[:, None] * seg
    k0 = int(dnp.hypot(*(proj - a).T).argmin())
    s0 = float(ss[k0] + t[k0] * L[k0])
    target = s0 + station
    # straight so far? The vertices up to station + 12 m and the point at that distance: a long segment leaving the ray
    # has its next vertex far past it
    end = s0 + max(station, 0.0) + 12.0
    q = p[(ss >= s0 - 0.5) & (ss <= end)]
    if end < float(ss[-1]):
        k = int(np.clip(np.searchsorted(ss, end, side="right") - 1, 0, len(p) - 2))
        q = np.concatenate([q, (p[k] + seg[k] * ((end - float(ss[k])) / float(L[k])))[None]])
    v = q - p[0]
    if float(np.abs(v[:, 0] * u[1] - v[:, 1] * u[0]).max()) <= 0.05 and \
            float(((q - a) * u).sum(1).min()) >= -0.5:
        return a + u * station, u
    if target <= 0.0:
        return p[0] + dirs[0] * target, dirs[0]
    if target >= float(ss[-1]):
        return p[-1] + dirs[-1] * (target - float(ss[-1])), dirs[-1]
    k = int(np.clip(np.searchsorted(ss, target, side="right") - 1, 0, len(p) - 2))
    frac = (target - float(ss[k])) / float(L[k])
    return p[k] + seg[k] * frac, dirs[k]


def _clear(p, others, own):
    """Parking's point-clearance helper; collidable furniture uses RoadClearance instead."""
    import fast
    if not isinstance(others, fast.Others):
        others = fast.Others(others)
    return bool(others.clear(p, own, CLEAR_OTHER_M))



WIRE_ARMS = (-0.8, 0.0, 0.8)    # m along the cross-arm (the pole's local x) of the three wires
WIRE_Z = 7.9                    # m above the pole's base (s_powerpole_3wire: 8.2 m tall above its origin)
WIRE_SAG = 0.012                # sag per metre of span
WIRE_SEG_M = 5.0
WIRE_R = 0.012                  # m half width of a wire's ribbons
WIRE_VERTS_MAX = 60000          # a tile's wire mesh at most (the engine's 16-bit index buffers; railways.VERTS_MAX)


def wire_lines(poles, anchors=None, radius=None, max_span=80.0):
    """Polylines (k, 3) of the wires between consecutive poles [(x, y, z, yaw_deg)] of one road side."""
    out = []
    for (x0, y0, z0, w0), (x1, y1, z1, w1) in zip(poles[:-1], poles[1:]):
        span = math.hypot(x1 - x0, y1 - y0)
        if span < 5.0 or span > max_span:
            continue
        k = max(2, int(math.ceil(span / WIRE_SEG_M)))
        t = np.linspace(0.0, 1.0, k + 1)
        for ax, ay, az in (anchors if anchors is not None else [(off, 0.0, WIRE_Z) for off in WIRE_ARMS]):
            c0, s0 = dmath.cos(math.radians(w0)), dmath.sin(math.radians(w0))
            c1, s1 = dmath.cos(math.radians(w1)), dmath.sin(math.radians(w1))
            a = np.array([x0 + c0 * ax - s0 * ay, y0 + s0 * ax + c0 * ay, z0 + az])
            b = np.array([x1 + c1 * ax - s1 * ay, y1 + s1 * ax + c1 * ay, z1 + az])
            p = a[None] + (b - a)[None] * t[:, None]
            p[:, 2] -= 4.0 * WIRE_SAG * span * t * (1.0 - t)
            out.append(p if radius is None else (p, radius))
    return out


def wire_mesh(lines, origin, material_of=None, solid_of=None):
    """A mesh of the wires (each its points, or (points, half width): WIRE_R when not given): two crossed ribbons per
    segment (seen from any side): (positions, tris, uvs). material_of(half width) -> a material name: then
    (positions, tris, uvs, [names], per-triangle index into them), the triangles grouped by material. solid_of(half
    width) -> True: that wire is a four-sided bar (8 vertices a segment, as the ribbons, 8 triangles, lit as a solid;
    its UVs: round the bar / metres along it over 2) instead of two crossed ribbons."""
    P, T, TM, UV = [], [], [], []
    names = []
    ox, oy, oz = origin
    for line in lines:
        line, r = line if isinstance(line, tuple) else (line, WIRE_R)
        mi = 0
        if material_of is not None:
            nm = material_of(r)
            if nm not in names:
                names.append(nm)
            mi = names.index(nm)
        if len(P) + 8 * (len(line) - 1) > WIRE_VERTS_MAX:       # (8 vertices a segment; the rest left out)
            break
        solid = solid_of is not None and solid_of(r)
        run = 0.0
        for a, b in zip(line[:-1], line[1:]):
            d = b - a
            L = float(dnp.norm(d))
            if L < 1e-6:
                continue
            d /= L
            if solid:
                ref = np.array([0.0, 0.0, 1.0]) if abs(d[2]) < 0.95 else np.array([1.0, 0.0, 0.0])
                sd = np.cross(d, ref)
                sd = sd / (dnp.norm(sd) or 1.0) * r
                up = np.cross(sd, d)
                up = up / (dnp.norm(up) or 1.0) * r
                i = len(P)
                corners = (-sd - up, sd - up, sd + up, -sd + up)
                P += [a + c for c in corners] + [b + c for c in corners]
                UV += [(k / 4.0, run / 2.0) for k in range(4)] + [(k / 4.0, (run + L) / 2.0) for k in range(4)]
                for k in range(4):
                    k1 = (k + 1) % 4
                    T += [(i + k, i + 4 + k1, i + k1), (i + k, i + 4 + k, i + 4 + k1)]
                TM += [mi] * 8
                run += L
                continue
            # (np.cross written out: the same products and differences, without its per-call cost)
            side = np.array([d[1] * 1.0 - d[2] * 0.0, d[2] * 0.0 - d[0] * 1.0, d[0] * 0.0 - d[1] * 0.0])
            if abs(d[0]) + abs(d[1]) < 1e-6:        # (a vertical wire: d x z is zero, the ribbons had no width and a
                side = np.array([0.0, 1.0, 0.0])    # catenary's droppers were never drawn)
            side = side / (dnp.norm(side) or 1.0) * r
            up = np.array([side[1] * d[2] - side[2] * d[1], side[2] * d[0] - side[0] * d[2],
                           side[0] * d[1] - side[1] * d[0]])
            up = up / (dnp.norm(up) or 1.0) * r
            for v in (side, up):
                i = len(P)
                P += [a - v, b - v, b + v, a + v]
                UV += [(0.0, 0.0)] * 4
                T += [(i, i + 1, i + 2), (i, i + 2, i + 3), (i, i + 2, i + 1), (i, i + 3, i + 2)]
                TM += [mi] * 4
    if not P:
        return None
    P = np.array(P) - np.array([ox, oy, oz])
    if material_of is not None:
        return P, np.array(T, np.int64), np.array(UV, np.float64), names, np.array(TM, np.int64)
    return P, np.array(T, np.int64), np.array(UV, np.float64)


MAJOR = {"primary", "secondary", "tertiary", "trunk"}
MINOR = {"residential", "unclassified", "living_street"}
G_SIGNAL, G_STOP, G_YIELD = "signal", "stop", "giveway"
G_SIGNAL_LEFT = "signal_left"
G_B1, B1_TOP = "giveway_b1", 2.30       # Sweden's yellow give-way sign (tools/build_median_props.py: its height)
_SE_RANK = {"trunk": 4, "primary": 3, "secondary": 2, "tertiary": 1, "unclassified": 0, "residential": 0,
            "living_street": 0}         # which arm gives way at a Swedish junction
# The Nordic countries' junctions (Sweden's rule, junction_controls, the same in its neighbours): a lower road gives way
# to the road through (a give-way triangle), roads of one class meet by the right-hand rule (no sign), a stop sign only
# where the map has one. Norway: trafikkreglene §7 (vikeplikt for kjørende fra høyre; skilt 202 where a road joins a
# main road), a stop sign (206) only where the view is poor (GitHub #1064: Harstad's minor junctions had STOP signs,
# two back to back on one island); Finland's, Denmark's and Iceland's road traffic acts the same.
# Belgium the same: priority to the right (koninklijk besluit of 1 December 1975, art. 12.3.1), B1 where drivers must
# give way, and B5 (stop) "may only be placed" where the view is so limited that they could not without stopping
# (ministerieel besluit of 11 October 1976, art. 8.1 and 8.3)
# Spain the same: priority to the right where no sign says otherwise (Reglamento General de Circulacion, Real Decreto
# 1428/2003, art. 57.1), a give-way sign (R-1) on the lower road, a stop sign (R-2) only where the map has one
GIVE_WAY_COUNTRIES = {"SE", "NO", "FI", "DK", "IS", "AX", "FO", "BE", "ES"}
YELLOW_B1_COUNTRIES = {"SE", "FI", "AX"}       # (their give-way triangle is yellow inside: G_B1; Norway's white)
# The United States' junctions: OpenStreetMap's own stop and give-way nodes stand on their approaches (mapped_priority_arms,
# the priority rows secrossings.nodes reads), as the map's signs are the country's rule there (MUTCD). Additive: only a
# signed approach changes, one sign an approach, and the class rule's other signs stand as before. US only; the Nordics
# and Germany keep their own rules.
MAPPED_PRIORITY_COUNTRIES = {"US"}
JUNCTION_SNAP_M = 1.0       # road ends this close are one junction
ARM_JOIN_M = 3.0            # m: a road end alone this close to a junction of others belongs to it (_arms)


def _arms(roads):
    """Junctions: {(x, y) rounded: [(fid, spec, unit vector away from the junction, point, at its start, road
    length), ...]} of road ends that meet (Overture splits segments at their connectors)."""
    ends = {}
    for fid, spec, pts, _ in roads:
        if len(pts) < 2:
            continue
        length = float(np.sum(dnp.hypot(*np.diff(pts[:, :2], axis=0).T)))
        for p, q, start in ((pts[0], pts[1], True), (pts[-1], pts[-2], False)):
            d = q[:2] - p[:2]
            L = float(dnp.hypot(*d))
            if L < 1e-3:
                continue
            k = (round(float(p[0]) / JUNCTION_SNAP_M), round(float(p[1]) / JUNCTION_SNAP_M))
            ends.setdefault(k, []).append((fid, spec, d / L, p, start, length))
    # an end left alone within ARM_JOIN_M of a junction of two or more ends joins it (GitHub #1062: Harstad's roundabout
    # entries ended 1-2.5 m off the ring's nodes, each a junction of one, and got no give-way sign)
    multi = [k for k, v in ends.items() if len(v) >= 2]
    if multi:
        mp = np.array([np.asarray(ends[k][0][3][:2], np.float64) for k in multi])
        for k in [k for k, v in ends.items() if len(v) == 1]:
            p = np.asarray(ends[k][0][3][:2], np.float64)
            d = dnp.hypot(*(mp - p).T)
            j = int(np.argmin(d))
            if d[j] <= ARM_JOIN_M:
                ends[multi[j]].append(ends.pop(k)[0])
    return ends


LINK_M = 30.0           # a road this short joining two signalled junctions is a link inside one intersection (the
                        # crossing of a divided road's median): no signal on it
SHORT_APPROACH_M = 15.0  # m: a minor road shorter than this between two junctions is a short link (navgraph's value)


def _outbound(a):
    """Does traffic on arm a (fid, spec, u, p[, at its start[, length]]) only leave the junction (one-way away)?"""
    if len(a) < 5 or not a[1].oneway or not getattr(a[1], "dir", 0):
        return False
    return (a[1].dir > 0) == bool(a[4])


# Road-class right of way at unsignalised junctions (PR #728 / #773, ProxyFirewall202; BNE_PRIORITY_STOPS=on, off by
# default: it puts stop signs, stop lines and AI stops at many more junctions everywhere, in the country too, and is
# not checked in game yet). Where the roads of a junction rank differently (PRIORITY_RANK), the road through it is its
# two highest arms (as Sweden's _SE_RANK) and every lower arm coming in stops; the AI's approaches carry the same order
# in their drivability (navgraph._priority_way). Mapped signals still win, the hierarchy wins over guessed ones (no
# infrastructure data); Sweden keeps its own rules, Germany's kernel its own junctions (de_on). Left as before: a
# junction with a link (ramps and merges: a stop there halted the AI on an on-ramp's merge), a motorway, or fewer than
# three ranked arms (service roads, driveways, tracks are neither the road through nor stopped: no stop sign at
# every driveway).
PRIORITY_STOPS = os.environ.get("BNE_PRIORITY_STOPS", "off") == "on"
# Racetracks get no street furniture along them (BNE_RACEWAY_PROPS=on, the Revamped roads setting; the user's reports
# 56, 59, 66, 70 at Daytona and Atlanta, 2026-11-17): a raceway mapped lit=yes got a town street's wooden utility poles,
# wires and cobra-head lamps 2.4 m off its edge, at its centreline's height on the banking (1-4 m of pole buried there),
# where the aerials show the tracks' own tall floodlight masts behind the outer wall and in the car parks.
RACEWAY_PROPS = os.environ.get("BNE_RACEWAY_PROPS", "off") == "on"
PRIORITY_RANK = {"trunk": 9, "primary": 8, "secondary": 7, "tertiary": 6, "unclassified": 5, "residential": 4,
                 "living_street": 3}
PRIORITY_DRIVABILITY = {3: 0.50, 4: 0.79, 5: 0.80, 6: 0.90, 7: 0.96, 8: 0.97, 9: 0.98}


def priority_rank(spec):
    """The road's rank in the right-of-way hierarchy (PRIORITY_RANK), None outside it (links, motorways, service)."""
    if getattr(spec, "link", False):
        return None
    return PRIORITY_RANK.get(str(getattr(spec, "cls", "")))


def priority_stop_arms(arms, ring=None):
    """The arms (fid, spec, u, point, at its start, length) that stop by road-class right of way (PRIORITY_STOPS)."""
    if not PRIORITY_STOPS or len(arms) < 3:
        return []
    if ring and sum(1 for a in arms if a[0] in ring) >= 2:
        return []
    if any(getattr(a[1], "link", False) or a[1].cls == "motorway" for a in arms):
        return []
    ranked = [(a, r) for a in arms for r in (priority_rank(a[1]),) if r is not None]
    if len(ranked) < 3:
        return []
    through = sorted((r for _, r in ranked), reverse=True)[1]
    return [a for a, r in ranked if r < through and not _outbound(a)]


def priority_controls(arms, ring=None, signals=None, country=None):
    """priority_stop_arms where the hierarchy decides the junction: not in Sweden, not at a mapped signal."""
    if str(country or "").upper() in GIVE_WAY_COUNTRIES:
        return []
    stops = priority_stop_arms(arms, ring)
    if stops and signals is not None and _is_signalled(arms, signals):
        return []
    return stops


SIGNAL_NEAR_M = 25.0        # m past the junction's widest arm a mapped traffic signal may stand (OSM maps them at the
                            # junction's node or at each approach's stop line)


def mapped_signals(frame, infra_list):
    """(n, 2) frame xy of OpenStreetMap's traffic signals (Overture infrastructure transportation/traffic_signals) in
    infra_list (infrastructure Features of map cells, duplicates taken once); None when no layer could be read (the
    junctions then fall back to _guess_signalled)."""
    if not infra_list or all(f is None for f in infra_list):
        return None
    seen, ll = set(), []
    for f in infra_list:
        if f is None or len(f) == 0:
            continue
        cls, sub = f.attrs.get("class"), f.attrs.get("subtype")
        if cls is None:
            continue
        # (whole arrays: a city cell has thousands of infrastructure features and a road tile reads ~9 cells)
        hit = np.asarray(cls).astype(str) == "traffic_signals"
        if sub is not None:
            hit &= np.asarray(sub).astype(str) == "transportation"
        for i in np.flatnonzero(hit):
            fid = str(f.ids[i])
            if fid in seen:
                continue
            seen.add(fid)
            a = f.coord_off[f.ring_off[f.part_off[i]]]
            b = f.coord_off[f.ring_off[f.part_off[i + 1]]]
            ll.append(f.lonlat[a:b].mean(axis=0))
    if not ll:
        return np.zeros((0, 2))
    ll = np.asarray(ll, np.float64)
    e, n, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
    return np.column_stack([np.asarray(e), np.asarray(n)])


def signals_for(md, frame, keys):
    """mapped_signals of the map cells keys (md: mapdata.MapData), None when their infrastructure cannot be read."""
    try:
        return mapped_signals(frame, [md.cell(k, layers=("infrastructure",), kind="demand").layers.get("infrastructure")
                                      for k in keys])
    except Exception as e:      # guessed signals rather than no road tile
        import logging
        logging.getLogger("earthd.furniture").debug("traffic signals: %s: %s", type(e).__name__, e)
        return None


def _guess_signalled(arms):
    major = [a for a in arms if a[1].cls in MAJOR]
    return len(major) >= 3 or (len(major) >= 2 and len(arms) >= 4)


def _is_signalled(arms, signals=None):
    """Traffic lights at this junction: a mapped signal (signals: mapped_signals' points) within SIGNAL_NEAR_M of its
    widest arm's edge; with no map data (None), where two or more major roads meet (the user, 2026-10-25: lights where
    there are none)."""
    if signals is None:
        return _guess_signalled(arms)
    if not len(signals):
        return False
    c = np.array([sum(float(a[3][0]) for a in arms), sum(float(a[3][1]) for a in arms)]) / len(arms)
    reach = max(a[1].width for a in arms) / 2 + SIGNAL_NEAR_M
    return bool((dnp.hypot(signals[:, 0] - c[0], signals[:, 1] - c[1]) <= reach).any())


MAPPED_ARM_M = 30.0         # m from its junction a mapped give-way or stop node is that junction's, and within half the arm
MAPPED_SIDE_M = 4.0         # m beside an arm a mapped node may stand and still be that arm's (a freeway's width does not reach a side street's sign)
MAPPED_TOWARD_M = 60.0      # m along the road a two-arm vertex looks for the junction its untagged mapped sign is for (_toward_check)
MAPPED_TOWARD_TIE_M = 1.0   # m: two junctions this alike in distance: which one it is for cannot be told
MAPPED_JUNCTION_M = 1.0     # m from the junction a lone mapped node there is the junction's own, not one arm's


def _mapped_priority(a, priority):
    """G_YIELD or G_STOP where the map has that sign on arm a (priority: secrossings.nodes'), else None."""
    if priority is None or not len(priority):
        return None
    v = priority[:, :2] - np.asarray(a[3][:2], np.float64)
    along = dnp.matmul(v, a[2])
    reach = min(MAPPED_ARM_M, a[5] / 2) if len(a) > 5 else MAPPED_ARM_M
    hit = (along > 0.0) & (along <= reach) & (np.abs(v[:, 0] * a[2][1] - v[:, 1] * a[2][0]) <= a[1].width / 2 + 1.0)
    if not hit.any():
        return None
    return G_STOP if priority[hit, 2].any() else G_YIELD


def _mapped_along(a, p):
    """m the mapped node p is along arm a from its junction and beside it, or None: is p on this arm's approach?

    The same box _mapped_priority reads: along > 0 and within MAPPED_ARM_M (or half a short arm's length), and no
    farther than half the arm's width + 1 m beside it, capped at MAPPED_SIDE_M: a node 6.5 m off a 16 m freeway's
    centre is a side street's, not the freeway's."""
    v = np.asarray(p, np.float64)[:2] - np.asarray(a[3][:2], np.float64)
    along = float(dnp.matmul(v, a[2]))
    reach = min(MAPPED_ARM_M, a[5] / 2) if len(a) > 5 else MAPPED_ARM_M
    if along <= 0.0 or along > reach:
        return None
    if abs(v[0] * a[2][1] - v[1] * a[2][0]) > min(a[1].width / 2 + 1.0, MAPPED_SIDE_M):
        return None
    return along


def _mapped_side(a, p):
    """m the mapped node p lies to the side of arm a's centreline (its perpendicular distance)."""
    v = np.asarray(p, np.float64)[:2] - np.asarray(a[3][:2], np.float64)
    return abs(float(v[0] * a[2][1] - v[1] * a[2][0]))


def _mapped_opposite(arms, a):
    """The arm b that is arm a's continuation through the junction (its own direction the reverse), incoming, or None."""
    best = None
    for b in arms:
        if b is a or _outbound(b):
            continue
        d = float(dnp.matmul(a[2], b[2]))
        if d < -0.9 and (best is None or d < best[0]):
            best = (d, b)
    return None if best is None else best[1]


def _mapped_node_controls(arms, row, stop_link=None, toward=None):
    """[(arm, G_STOP | G_YIELD)] the one mapped node (row: a secrossings.nodes priority row, x, y, stop?, direction
    code, stop code) stands on a junction's arms (arms: _arms' list).

    A node within MAPPED_JUNCTION_M of the junction is the junction's own and its tags decide the arms: a give-way
    yields on every incoming arm, stop=all (or a stop with no stop tag) stops every one of them, stop=minor the
    minor-class arms and stop=major the major-class ones, the direction tag keeping only forward / backward there
    (secrossings.DIRECTION_CODE; both is ignored, so the stop tag alone picks the arms), and no pick is a short link
    (stop_link: a divided road's median, whose sign belongs at the junction the link runs to, GitHub #1756). At a vertex
    of two arms (a way split at the sign) no direction tag is not every arm: the sign is for the traffic on its way to
    the nearest junction (toward, _toward_check), and stands nowhere when that cannot be told. A node
    farther out belongs to the one arm it is closest to sideways and stands there alone, its direction tag read as for
    a node on one arm: forward / backward keep only that approach, both the arm and its collinear opposite. An arm that
    only leaves the junction (one-way out) is never an approach, so none there. Empty where the node names no arm."""
    if len(arms) == 0:
        return []
    what = G_STOP if float(row[2]) >= 0.5 else G_YIELD
    direction = int(row[3]) if len(row) > 3 else 0
    stop = int(row[4]) if len(row) > 4 else 0
    p = np.asarray(row, np.float64)[:2]
    pts = np.asarray([np.asarray(a[3][:2], np.float64) for a in arms], np.float64)
    near = len(pts) > 0 and float(dnp.hypot(pts[:, 0] - p[0], pts[:, 1] - p[1]).min()) <= MAPPED_JUNCTION_M
    if near:
        incoming = [a for a in arms if not _outbound(a)]
        if what == G_YIELD:
            picks = incoming                                  # a mapped give-way: every incoming arm yields
        elif stop == 1 or stop == 0:                          # stop=all, or a stop with no stop tag: every arm
            picks = incoming
        elif stop == 3:                                       # stop=major
            picks = [a for a in incoming if a[1].cls in MAJOR]
        else:                                                 # stop=minor: the minor-class arms
            picks = [a for a in incoming if a[1].cls in MINOR]
        if direction == 1:                                    # forward: the arm whose own way comes in with forward
            picks = [a for a in picks if not a[4]]
        elif direction == 2:                                  # backward
            picks = [a for a in picks if a[4]]
        # (direction == 3, both: ignored at a junction node - the stop tag alone picks the arms)
        if len(arms) == 2 and direction == 0 and len(incoming) == 2:
            to = toward(arms) if toward is not None else None
            picks = [a for a in picks if a is to]             # (never the traffic that leaves the junction behind)
        if stop_link is not None:                             # not the short median link of a divided road
            picks = [a for a in picks if not stop_link(a)]
        return [(a, what) for a in picks]
    held = [(a, _mapped_along(a, row)) for a in arms]
    held = [(a, along) for a, along in held if along is not None]
    if not held:
        return []
    a = min(held, key=lambda t: _mapped_side(t[0], p))[0]     # the arm it is closest to sideways
    if direction == 1 and a[4]:
        return []                                             # forward names the arm's other end
    if direction == 2 and not a[4]:
        return []
    out = [(a, what)]
    if direction == 3:                                        # both: each approach of that way
        opp = _mapped_opposite(arms, a)
        if opp is not None:
            out.append((opp, what))
    return out


def mapped_priority_arms(arms, priority, country=None, stop_link=None, toward=None):
    """[(arm, G_STOP | G_YIELD)] of the incoming approaches the map signs: the stop and give-way nodes
    (secrossings.nodes' priority rows) that lie on or at a junction, in MAPPED_PRIORITY_COUNTRIES (the US). A node on
    one arm stands there; a node at the junction is the junction's, and its tags decide the arms (_mapped_node_controls);
    one entry an arm, a stop winning where the map has both. The same list decides the props (junction_props' gate) and
    the AI (navgraph._signals), so a mapped junction is not dropped for being rural or small and both outputs agree.
    Empty where the map's points were not read (priority None) or the country has its own rule. The rows are first cut
    to an axis-aligned box round the junctions (MAPPED_ARM_M plus the widest arm's half width and 2 m, the outer reach
    of any node _mapped_node_controls can pick), so a junction is not compared with every mapped node in the area; the
    box holds every node that would be picked, so the answer is not changed."""
    if priority is None or not len(priority) or str(country or "").upper() not in MAPPED_PRIORITY_COUNTRIES:
        return []
    rows = np.asarray(priority, np.float64)
    pts = np.asarray([np.asarray(a[3][:2], np.float64) for a in arms], np.float64)
    if not len(pts):
        return []
    reach = MAPPED_ARM_M + max(a[1].width for a in arms) / 2 + 2.0
    rows = rows[((rows[:, :2] >= pts.min(axis=0) - reach) & (rows[:, :2] <= pts.max(axis=0) + reach)).all(axis=1)]
    what_by = {}
    for row in rows:
        for a, what in _mapped_node_controls(arms, row, stop_link, toward):
            if _outbound(a):
                continue
            what_by[id(a)] = G_STOP if what == G_STOP or what_by.get(id(a)) == G_STOP else G_YIELD
    return [(a, what_by[id(a)]) for a in arms if id(a) in what_by]


US_STOP_EDGE_MIN_M = 1.2        # MUTCD 3B.19: the line at least 4 ft from the crossed road's edge
US_STOP_EDGE_MAX_M = 9.1        # ... and at most 30 ft without a marked crosswalk
US_STOP_SIGN_MAX_M = 15.2       # ... the sign at most 50 ft from that edge
US_STOP_DEFAULT_M = 4.5         # no mapped stop (or mapped closer than 2.5 m to the edge) and no crosswalk
US_STOP_CLOSE_M = 2.5           # a mapped stop closer than this to the edge takes the default (never nearer than today)
US_STOP_SIGN_BACK_M = 0.5       # the sign stands this far behind the line, on the driver's side
US_STOP_AI_EXTRA_M = 2.2        # observed stock-AI front overrun past the stop point
US_STOP_AI_OFFSET_M = US_STOP_SIGN_BACK_M + US_STOP_AI_EXTRA_M   # AI stop point = S + 2.7 m
US_STOP_AI_MAX_M = 19.5         # stock signStop getControlledBranches walks 20 m from the junction; 0.5 m margin
US_STOP_REACH_M = 40.0          # a crosswalk or stop line farther out on an arm is not this junction's
US_STOP_END_M = 1.0             # the line stays this far inside its road piece (the sign 0.5 m), ...
US_STOP_AI_END_M = 3.0          # ... the AI stop point this far, off the next junction's middle (never before the line)


def us_stop_station(wide, mapped_s=None, crosswalk_edge=None, length=math.inf):
    """MUTCD 3B.19 station S (m along the approach from the junction centre) of one US stop approach.

    wide: half the widest crossed arm's width (the crossed road's edge). mapped_s: the mapped highway=stop node's
    distance along the arm (furniture._mapped_along), or None. crosswalk_edge: the driver-side edge of a marked
    crosswalk across the approach, or None. No crosswalk: a mapped node 2.5-9.1 m from the edge is used; a mapped
    node closer than 2.5 m and no mapped node keep the 4.5 m default. With a crosswalk: the line is at least 1.2 m
    before its driver-side edge, and a mapped node farther back wins until the 50 ft sign cap (0.5 m behind the line)
    applies. The legal edge minimum always wins over the 20 m AI coordination cap (us_stop_ai_station). length: m of the
    arm's road piece: on a short one the line comes nearer, to 1 m before its end, but never nearer than 2.5 m from the
    edge or 1.2 m before the crosswalk. Pure."""
    edge = float(wide)
    cap = edge + US_STOP_SIGN_MAX_M - US_STOP_SIGN_BACK_M
    floor = edge + US_STOP_CLOSE_M                   # no sign nearer the corner than today's edge + 2.5 m
    if crosswalk_edge is not None:
        base = max(float(crosswalk_edge) + US_STOP_EDGE_MIN_M, floor)
        cand = max(float(mapped_s), base) if mapped_s is not None else base
        return min(max(base, min(cand, cap)), max(base, float(length) - US_STOP_END_M))
    if mapped_s is None or float(mapped_s) - edge < US_STOP_CLOSE_M:
        S = edge + US_STOP_DEFAULT_M
    else:
        S = min(float(mapped_s), edge + US_STOP_EDGE_MAX_M)
    return min(S, max(floor, float(length) - US_STOP_END_M))


def us_stop_ai_station(S, crosswalk_edge=None, length=math.inf):
    """AI stop point station for line station S: S + 2.7 m, held under the stock signStop 20 m search when the
    front bumper can still stay behind the line (and crosswalk); otherwise S + 2.7 is kept behind the line and the
    stop point is past 20 m (uncapped). length: m of the arm's road piece: on a short block the point stays 3 m before
    its end, or at the line, instead of past the next junction. Pure."""
    ai = float(S) + US_STOP_AI_OFFSET_M
    if ai > US_STOP_AI_MAX_M and float(S) + US_STOP_AI_EXTRA_M <= US_STOP_AI_MAX_M:
        ai = US_STOP_AI_MAX_M
    return min(ai, max(float(S), float(length) - US_STOP_AI_END_M))


def us_stop_arm_key(arm):
    """Stable key of an arm for passing its US stop station from the tile props to the sign and the AI."""
    return (round(float(arm[3][0]), 3), round(float(arm[3][1]), 3), str(arm[0]),
            bool(arm[4]) if len(arm) > 4 else False)


def us_mapped_stop_s(arms, arm, priority, line=None):
    """m along arm (along its centreline line, us_arm_line's, where given) of the mapped highway=stop node that signs
    this approach, the nearest the junction of several, or None.

    Junction-only all-way stop nodes (within MAPPED_JUNCTION_M of an arm point) are not an approach station: those
    arms fall to the crosswalk/default rule, as the plan says. The same _mapped_node_controls picks the arm."""
    if priority is None or not len(priority):
        return None
    rows = np.asarray(priority, np.float64)
    if not len(rows):
        return None
    pts = np.asarray([np.asarray(a[3][:2], np.float64) for a in arms], np.float64)
    reach = MAPPED_ARM_M + max(a[1].width for a in arms) / 2 + 2.0
    rows = rows[((rows[:, :2] >= pts.min(axis=0) - reach) & (rows[:, :2] <= pts.max(axis=0) + reach)).all(axis=1)]
    best = None
    for row in rows:
        p = np.asarray(row, np.float64)[:2]
        if float(dnp.hypot(pts[:, 0] - p[0], pts[:, 1] - p[1]).min()) <= MAPPED_JUNCTION_M:
            continue
        s = _mapped_along(arm, row)
        if s is None:
            continue
        if any(a is arm and what == G_STOP for a, what in _mapped_node_controls(arms, row)):
            if line is not None:
                s = _along_path(_arm_path(arm, line)[0], p[None])[0][0]
            best = float(s) if best is None else min(best, float(s))
    return best


class StopPaint:
    """Crosswalk and stop-line rows (dicts a, b, w, stop) as arrays, and the junction each was painted for.

    out: per row the unit vector out of its junction, (0, 0) where that cannot be told. junctions.find paints an arm's
    stop line just past its crosswalk as seen from the junction, so a pair says whose both are, also on a block so
    short that they lie nearer the junction at its other end."""

    def __init__(self, rows):
        self.rows = list(rows or ())
        n = len(self.rows)
        a = np.array([np.asarray(r["a"], np.float64)[:2] for r in self.rows]).reshape(n, 2)
        b = np.array([np.asarray(r["b"], np.float64)[:2] for r in self.rows]).reshape(n, 2)
        self.mid, span = 0.5 * (a + b), b - a
        self.len = dnp.hypot(span[:, 0], span[:, 1])
        self.along = span / np.maximum(self.len, 1e-9)[:, None]
        self.w = np.array([float(r.get("w", 0.0)) for r in self.rows], np.float64)
        self.stop = np.array([bool(r.get("stop")) for r in self.rows], bool)
        self.out = np.zeros((n, 2))
        self._pair()

    def _pair(self):
        walk = np.flatnonzero(~self.stop & (self.len >= 0.5))
        if not len(walk):
            return
        walk = walk[np.argsort(self.mid[walk, 0], kind="stable")]
        xs = self.mid[walk, 0]
        reach = float(self.len[walk].max() + self.w[walk].max()) / 2 + 3.0
        clash = set()
        for i in np.flatnonzero(self.stop & (self.len >= 0.5)).tolist():
            x = float(self.mid[i, 0])
            c = np.sort(walk[np.searchsorted(xs, x - reach):np.searchsorted(xs, x + reach, side="right")])
            d, t = self.mid[i] - self.mid[c], self.along[c]
            off = d[:, 1] * t[:, 0] - d[:, 0] * t[:, 1]                 # across the crosswalk, along the road
            past = np.abs(off) - self.w[c] / 2
            ok = (np.abs((t * self.along[i]).sum(1)) > 0.95) & (past > 0.5) & (past < 2.0) & \
                (np.abs((d * t).sum(1)) <= self.len[c] / 2 + 0.5)
            if not ok.any():
                continue
            k = int(np.argmin(np.where(ok, past, np.inf)))
            j, sign = int(c[k]), 1.0 if off[k] > 0 else -1.0
            out = np.array([-t[k, 1], t[k, 0]]) * sign
            if float((self.out[j] * out).sum()) < 0.0:
                clash.add(j)                    # (a line on both sides of it: no one's alone)
            self.out[i] = self.out[j] = out
        for j in clash:
            self.out[j] = 0.0


def us_arm_line(arm, arm_lines):
    """arm_line_for's centreline where it begins at the arm's own point, else None (the road starts on a deck there)."""
    line = arm_line_for(arm, arm_lines)
    if line is None or float(dnp.hypot(*(np.asarray(line[0], np.float64)[:2] -
                                         np.asarray(arm[3], np.float64)[:2]))) > 1.0:
        return None
    return line


def _arm_path(arm, line=None):
    """(the arm's path (k, 2) from its junction outward, its length m): its centreline, or its ray without one."""
    if line is not None:
        p = np.asarray(line, np.float64)[:, :2]
        p = p[np.concatenate([[True], dnp.hypot(*np.diff(p, axis=0).T) > 1e-9])]
        if len(p) >= 2:
            return p, float(_arclen(p)[-1])
    p, u = np.asarray(arm[3], np.float64)[:2], np.asarray(arm[2], np.float64)[:2]
    return np.stack([p, p + u * (US_STOP_REACH_M + 20.0)]), float(arm[5]) if len(arm) > 5 else math.inf


def _along_path(path, q):
    """(m along path, m beside it, the path's unit direction there) of each point q (m, 2)."""
    a, d = path[:-1], path[1:] - path[:-1]
    L = dnp.hypot(d[:, 0], d[:, 1])
    v = q[:, None, :] - a[None]
    t = np.clip((v * d[None]).sum(2) / (L * L)[None], 0.0, 1.0)
    off = v - t[..., None] * d[None]
    dist = dnp.hypot(off[..., 0], off[..., 1])
    k, i = dist.argmin(1), np.arange(len(q))
    return _arclen(path)[k] + t[i, k] * L[k], dist[i, k], d[k] / L[k][:, None]


def _paint_across(arm, paint, path, length, stop):
    """[(row, m along the arm, m beside it)] of the crosswalks (stop: the stop lines) across arm that are its junction's.

    Each is measured along the road, not along its first metres' direction: junctions.find paints on the chord to 10 m
    out. One painted for this junction (StopPaint.out) counts wherever it lies on the piece; of the others those on
    this half of it, but no stop line painted for the junction at the other end."""
    p = np.asarray(arm[3], np.float64)[:2]
    d = paint.mid - p
    idx = np.flatnonzero((paint.stop == stop) & (paint.len >= 0.5) &
                         (dnp.hypot(d[:, 0], d[:, 1]) <= US_STOP_REACH_M))
    if not len(idx):
        return []
    s, lat, t = _along_path(path, paint.mid[idx])
    own = (paint.out[idx] * t).sum(1)
    side = arm[1].width / 2 + 2.0 if stop else max(arm[1].width / 2 + 1.5, 2.0)
    ok = (np.abs((paint.along[idx] * t).sum(1)) <= 0.6) & (s > 0.0) & (s <= US_STOP_REACH_M) & (lat <= side) & \
        ((own > 0.5) | (s * 2.0 <= length))
    if stop:
        ok &= own >= -0.5
    return [(int(i), float(a), float(b)) for i, a, b in zip(idx[ok], s[ok], lat[ok])]


def us_crosswalk_edge(arm, crosswalks, line=None):
    """Driver-side edge distance (m along the arm from the junction) of the marked crosswalk across arm, or None: its
    far corner, so that the stop line clears it on a bend too. crosswalks: the rows or their StopPaint; line: the arm's
    centreline (us_arm_line)."""
    paint = crosswalks if isinstance(crosswalks, StopPaint) else StopPaint(crosswalks)
    if not paint.rows:
        return None
    path, length = _arm_path(arm, line)
    best = None
    for i, along, _lat in _paint_across(arm, paint, path, length, False):
        t, half, w = paint.along[i], paint.len[i] / 2, paint.w[i] / 2
        n = np.array([-t[1], t[0]])
        corners = np.stack([paint.mid[i] + t * (half * e) + n * (w * f) for e in (-1.0, 1.0) for f in (-1.0, 1.0)])
        edge = min(max(float(_along_path(path, corners)[0].max()), along + float(w)), along + float(w + half))
        if best is None or edge < best:
            best = edge
    return best


def us_stop_station_for(arm, arms, wide, priority, crosswalks=None, line=None):
    """The shared US station S of arm from its mapped node / crosswalk / default rule. line: us_arm_line's."""
    return us_stop_station(wide, us_mapped_stop_s(arms, arm, priority, line), us_crosswalk_edge(arm, crosswalks, line),
                           _arm_path(arm, line)[1])


def painted_crosswalks(roads, country=None, left_hand=False):
    """The painted crosswalks junctions.find makes across these roads (the one shared geometry for line, sign and
    AI stop: roads.build_tile's own junctions.find call and navgraph.build both read the same calculation)."""
    import junctions
    import roads as _roads
    if not roads:
        return []
    return junctions.find(roads, _roads.has_sidewalks, None, left_hand=left_hand,
                          single_lane=_roads._single_lane_fn(country, roads[0][3]))[2]


def us_stop_stations(roads, signals=None, country=None, priority=None, crosswalks=None, box=None):
    """{us_stop_arm_key: S} of every US stop-controlled arm of the tile (the same controls its signs and AI use).

    box: the tile's road-near box (x0, y0, x1, y1); junctions outside it are left out. A tile's roads list holds
    every road of a junction whose centre lies inside its near box, but can hold one long road passing near while
    missing the other arms of a junction outside it: its partial station would differ from the owning tile's and
    navgraph's (seen on real tiles as 7.5 m vs 9.6 m at a partial edge junction)."""
    if str(country or "").upper() != "US":
        return {}
    import islands
    junctions = _arms(roads)
    ring = islands.ring_fids(roads)
    link_ok = _link_check(junctions, signals)
    stop_link = _stop_link_check(junctions)
    toward = _toward_check(junctions)
    paint, arm_lines = StopPaint(crosswalks), _road_arm_lines(roads)
    out = {}
    for k, arms in junctions.items():
        p = arms[0][3]
        if box is not None and not (box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]):
            continue
        wide = max(a[1].width for a in arms) / 2
        for arm, what in junction_controls(arms, k, link_ok, ring, signals, country, priority, stop_link, toward):
            if what != G_STOP:
                continue
            out[us_stop_arm_key(arm)] = us_stop_station_for(arm, arms, wide, priority, paint,
                                                            us_arm_line(arm, arm_lines))
    return out


def _line_on_bend(a, b, width, u, pose, left_hand=False):
    """(a, b) xy of a stop line on a bending arm at pose (arm_station_pose at its station): square to the street there,
    its own length, the outer end 0.3 m inside the edge on the side coming in, as junctions.find draws it on a straight
    arm (a line across the whole road stays in the middle). a -> b keeps its direction across the arm."""
    at, t = pose
    span = b - a
    h = float(dnp.hypot(*span)) / 2
    side = np.array([-t[1], t[0]]) * (-1 if left_hand else 1)           # the incoming side: right of -t
    mid = at + side * max(0.0, width / 2 - 0.3 - h)
    flip = 1.0 if float(span[0] * -u[1] + span[1] * u[0]) * (-1 if left_hand else 1) >= 0 else -1.0
    return mid - side * (h * flip), mid + side * (h * flip)


def us_align_stop_lines(crosswalks, roads, stations, left_hand=False):
    """(crosswalks, stats): move the existing stop-line rows (cw['stop']) on US stop arms to their station S.

    Phase 1 moves lines only: no line is added where none exists. A second line on the same US stop arm is dropped
    (BNE_NODE_MARKINGS on and off must leave at most one). Other rows and other countries are untouched. On an arm
    that bends near the junction the line follows the street's centreline, as the sign and the AI stop do."""
    stats = {"moved": 0, "unchanged": 0, "dropped": 0}
    if not stations:
        return list(crosswalks), stats
    arms = []
    for arms_k in _arms(roads).values():
        for arm in arms_k:
            k = us_stop_arm_key(arm)
            if k in stations:
                arms.append((k, arm, float(stations[k])))
    if not arms:
        return list(crosswalks), stats
    arm_lines = _road_arm_lines(roads)
    paint, nearest = StopPaint(crosswalks), {}      # the line's row -> (m beside the arm, its arm's row in arms)
    for n, (_k, arm, _S) in enumerate(arms):
        path, length = _arm_path(arm, us_arm_line(arm, arm_lines))
        for i, _along, lat in _paint_across(arm, paint, path, length, True):
            if i not in nearest or lat < nearest[i][0]:
                nearest[i] = (lat, n)
    seen, out = set(), []
    for i, cw in enumerate(paint.rows):
        if i not in nearest:
            out.append(cw)
            continue
        k, arm, S = arms[nearest[i][1]]
        if k in seen:
            stats["dropped"] += 1
            continue
        seen.add(k)
        a = np.asarray(cw["a"], np.float64).copy()
        b = np.asarray(cw["b"], np.float64).copy()
        u = np.asarray(arm[2], np.float64)[:2]
        p = np.asarray(arm[3], np.float64)[:2]
        mid = paint.mid[i]
        delta = S - float(((mid - p) * u).sum())
        line = us_arm_line(arm, arm_lines)
        pose = arm_station_pose(line, S, u, p)
        if pose is None or float(dnp.hypot(*(pose[0] - (p + u * S)))) < 1e-6:       # (a straight arm: along its ray)
            a[:2] += u * delta
            b[:2] += u * delta
        else:
            a0 = a[:2].copy()
            a[:2], b[:2] = _line_on_bend(a[:2], b[:2], arm[1].width, u, pose, left_hand)
            delta = float(dnp.hypot(*(a[:2] - a0)))
        if line is not None and line.shape[1] > 2 and len(a) > 2 and len(b) > 2:        # (its height there too)
            z = _at(line, _project(line, np.stack([mid, 0.5 * (a[:2] + b[:2])])))[0][:, 2]
            a[2] += z[1] - z[0]
            b[2] += z[1] - z[0]
        if abs(delta) > 1e-6:
            stats["moved"] += 1
        else:
            stats["unchanged"] += 1
        row = dict(cw)
        row["a"], row["b"] = a, b
        out.append(row)
    return out, stats


def _class_controls(arms, stops, major, minor, stop_link=None):
    """The road-class answer for a non-Nordic junction (junction_controls' ordinary rules, without the map's signs):
    the priority stops (PRIORITY_STOPS), else a stop on every minor arm where a major one meets, else the stem of a
    minor T, else half the all-way junctions (hashed by the roads meeting there). stop_link (built by
    _stop_link_check) keeps a sign off a short link: a side street meeting a divided road again a few metres on keeps
    its only sign (GitHub #1756)."""
    def stopped(a):
        """The arm's stop survives the stop_link guard."""
        return not (stop_link is not None and stop_link(a))
    if stops:
        return [(a, G_STOP) for a in stops if stopped(a)]
    if major:
        return [(a, G_STOP) for a in minor if stopped(a)]
    if len(arms) == 3:
        # the stem: the arm least in line with another
        def straightest(a):
            return max(-float(dnp.matmul(a[2], b[2])) for b in arms if b is not a)
        incoming = [a for a in arms if not _outbound(a)]
        stem = min(incoming, key=straightest) if incoming else None
        return [(stem, G_STOP)] if all(a[1].cls in MINOR for a in arms) and stem is not None and stopped(stem) else []
    # the all-way coin flip: keyed on the roads that meet there (their map ids, sorted: the arms' order differs between
    # the road tiles and the road graph), the same from both and from every anchor (an 8 m cell of the junction in
    # the anchor's frame flipped junctions at a rebase: geotiles, 2026-10-29)
    key = tuple(sorted(str(a[0]) for a in arms))
    return [(a, G_STOP) for a in minor if stopped(a)] if _h01("allway", key) < 0.5 else []


def junction_controls(arms, k, link_ok=None, ring=None, signals=None, country=None, priority=None, stop_link=None,
                      toward=None):
    """[(arm, G_SIGNAL | G_STOP | G_YIELD)] of a junction's arms (fid, spec, unit vector away, point): signals on
    every arm where two or more major roads meet, stop signs on the minor arms meeting a major road, on the
    stem of a minor T and on half the minor four-ways (hashed by the roads meeting there; k is unused). Shared with
    navgraph.py, so the AI's signals and stop signs are where the props stand. ring: the fids of roundabout rings
    (islands.ring_fids): a junction on a ring (two of its arms) has give-way signs on incoming external arms.
    The AI graph handles their priority, without installing stop controllers on the ring. signals: the mapped
    traffic signals near (mapped_signals; None: guessed by the roads' classes). Sweden (country): give-way on the
    arms lower than the road through and nothing between roads of a class, as trafikförordningen (1998:1276): the
    right-hand rule is 3 kap. 18 §, give-way entering a main road 21 §, and a stop sign is a local exception "där väjningsplikt
    inte fungerar" (Transportstyrelsen's decision TSV 2011-1541, 2012-01-09); priority: the signs the map has
    (secrossings.nodes), on top of those, as a stop sign is only ever the map's.
    stop_link: an optional arm -> bool predicate (built by _stop_link_check); toward: which arm of a two-arm vertex
    an untagged mapped sign there is for (built by _toward_check).
    The United States (country US): a mapped stop or give-way node (mapped_priority_arms) decides the arms, the class
    rule's own signs stand only at a junction it admits by itself (no sign OSM does not have at a mapped-only
    junction), one sign an approach, a mapped signal still wins. A ring's entries keep their give-way, except that in
    the US a mapped stop on an incoming arm that is not part of the ring stops there (the map's own sign; no sign ever
    stands on the ring's own arms)."""
    on_ring = bool(ring) and sum(1 for a in arms if a[0] in ring) >= 2
    if on_ring:
        # the ring's entries give way; in the US a mapped stop on an incoming arm that is not part of the ring stops
        # there instead (mapped_priority_arms, the map's own sign), and none is ever on the ring's own arms
        stopped = {id(a) for a, what in mapped_priority_arms(arms, priority, country, stop_link) if what == G_STOP}
        return [(a, G_STOP if id(a) in stopped else G_YIELD)
                for a in arms if a[0] not in ring and not _outbound(a)]
    if len(arms) < 3 and str(country or "").upper() in MAPPED_PRIORITY_COUNTRIES:
        # (the map's sign alone: a vertex of two arms is no junction, so no lights of a crossing near it)
        return mapped_priority_arms(arms, priority, country, stop_link, toward)
    major = [a for a in arms if a[1].cls in MAJOR]
    minor = [a for a in arms if a[1].cls in MINOR and not _outbound(a)]    # (no stop sign on a one-way out of it)
    stops = priority_controls(arms, ring, signals, country)
    if not stops and _is_signalled(arms, signals):
        # one head per way in: none on a one-way arm leaving it, none on a short link to the next signalled
        # junction (a divided road crossing a street is two junctions 20 m apart: the user's report 2026-10-14,
        # Boston St, "way too many traffic lights"); link_ok(arm) says whether that link's far end is signalled
        return [(a, G_SIGNAL) for a in arms if a[1].cls in MAJOR | MINOR and not _outbound(a)
                and not (link_ok is not None and len(a) >= 6 and a[5] < LINK_M and link_ok(a))]
    if str(country or "").upper() in GIVE_WAY_COUNTRIES:
        # the two highest arms are the main road through; a lower one gives way, a road of its own class does not
        ranks = sorted((_SE_RANK.get(a[1].cls, 0) for a in arms), reverse=True)
        put = []
        for a in arms:
            what = _mapped_priority(a, priority)
            if what is None and a[1].cls in _SE_RANK and _SE_RANK[a[1].cls] < ranks[1]:
                what = G_YIELD
            if what is not None and not _outbound(a):
                put.append((a, what))
        return put
    base = _class_controls(arms, stops, major, minor, stop_link)
    mapped = mapped_priority_arms(arms, priority, country, stop_link)
    if not mapped:
        return base
    # A mapped sign that is the junction's only reason to be controlled stands alone: the class rule's own signs stand
    # only where the class rule admits the junction by itself (three or more arms and in town, a mapped signal, a ring,
    # or the road-class right of way), so no sign OpenStreetMap does not have appears at a mapped-only junction.
    if not (len(arms) >= 3 and (on_ring or _controlled_here(arms, signals) or stops or priority_stop_arms(arms, ring))):
        return mapped
    # the map's sign stands on its arm; the class rule adds no second one there (one sign an approach, cf. GitHub
    # #1760's duplicate rule) and keeps its own signs on the other arms
    signed = {id(a) for a, _ in mapped}
    return mapped + [(a, what) for a, what in base if id(a) not in signed]


def _junction_by_road(junctions):
    """(fid, at start) -> the junction's arms, so a link check can look up an arm's far end."""
    where = {}
    for arms in junctions.values():
        for a in arms:
            where[(a[0], a[4])] = arms
    return where


def _link_check(junctions, signals=None):
    """link_ok(arm) for junction_controls: is the junction at the other end of arm's road a signalled urban one?"""
    where = _junction_by_road(junctions)
    def link_ok(a):
        other = where.get((a[0], not a[4]))
        return other is not None and len(other) >= 3 and _controlled_here(other, signals) and \
            _is_signalled(other, signals)
    return link_ok


def _stop_link_check(junctions):
    """stop_link(arm) for junction_controls: is the arm a short link (SHORT_APPROACH_M) whose far end is a junction of
    three or more arms carrying a higher-ranked MAJOR road? Then the minor road meets the major one again a few metres
    on (a divided road's two carriageways at a split junction) and this arm's stop belongs at that junction: no second
    sign a car meets behind the first (GitHub #1756). A driveway, a two-arm class change, or a road of the same or a
    lower rank or of a minor class at the far end is not the main road again, so the arm keeps its only sign. The signs
    and the AI share this check (navgraph._signals passes it to junction_controls); the AI also skips approaches that
    come from another connector under SHORT_APPROACH_M, so props and AI can still differ at a driveway."""
    where = _junction_by_road(junctions)
    def short_link(a):
        other = where.get((a[0], not a[4]))
        rank = priority_rank(a[1])
        return (other is not None and len(other) >= 3 and len(a) >= 6 and a[5] < SHORT_APPROACH_M
                and rank is not None and any(b[1].cls in MAJOR and priority_rank(b[1]) is not None
                                             and priority_rank(b[1]) > rank for b in other))
    return short_link


def _toward_check(junctions):
    """toward(arms) for a vertex of two arms (junction_controls, navgraph._signals): the arm whose traffic drives through
    it towards the nearest real junction along the road, or None when that cannot be told (none within MAPPED_TOWARD_M, one
    as near each way, or the roads the other way end sooner: a road tile has its own map cells' roads alone, so the
    junction may lie just past them, and a sign is better left out than turned to the wrong traffic). A real junction: three arms or more of streets; a driveway or service road joining is passed
    by. From a service road: one of three arms or more with a street among them."""
    where, streets = _junction_by_road(junctions), MAJOR | MINOR | {"motorway"}

    def ahead(a, service):
        """(m from the vertex out along arm a to the nearest real junction, True), or (m there is none for, False)."""
        far = 0.0
        while True:
            far += float(a[5]) if len(a) >= 6 else math.inf
            if not far <= MAPPED_TOWARD_M:
                return MAPPED_TOWARD_M, False
            there = where.get((a[0], not a[4])) or ()
            street = [b for b in there if b[1].cls in streets]
            if len(there) >= 3 and (len(street) >= 3 or (service and street)):
                return far, True
            on = [b for b in (there if service else street) if (b[0], b[4]) != (a[0], not a[4])]
            if len(on) != 1:
                return far, False
            a = on[0]

    def toward(arms):
        if len(arms) != 2:
            return None
        service = all(a[1].cls not in streets for a in arms)
        (d0, found0), (d1, found1) = (ahead(a, service) for a in arms)
        if found0 and d0 <= d1 - MAPPED_TOWARD_TIE_M:
            return arms[1]
        return arms[0] if found1 and d1 <= d0 - MAPPED_TOWARD_TIE_M else None
    return toward


def _controlled_here(arms, signals=None):
    """Does a junction get signals or signs at all: in town (every arm urban), or anywhere a signal is mapped at it."""
    return all(a[1].urban for a in arms) or (signals is not None and _is_signalled(arms, signals))


SIGN_CLEAR_M = 0.6          # m a junction sign stands clear of every carriageway's edge


def _off_carriageways(c, u, right, along, out, lines, group=G_SIGNAL, base_z=0.0, ground=None, clearance=None,
                      yaw=None, extra_out=0.0):
    """First deterministic spot whose full stock collider clears every carriageway (None if none fits).

    ground(x, y) -> base z at the candidate, when supplied; otherwise base_z is the junction's support height. The
    collider is the group's at its catalog height (COLLISION_BOXES: scale 1, as the rows are placed), 3.0 for a group
    without one.
    """
    clearance = clearance if clearance is not None else RoadClearance(lines)
    yaw = round(_yaw(right[0], right[1]), 1) if yaw is None else yaw
    height = COLLISION_BOXES[group][0] if group in COLLISION_BOXES else 3.0
    tries = (0.0, 1.0, 2.0, 3.0) + tuple(3.0 + k for k in range(1, int(extra_out) + 1))
    for da in (0.0, 2.0, 4.0, 6.0, 8.0, 10.0):
        for do in tries:
            q = np.round(c + u * (along + da) + right * (out + do), 2)
            z = float(ground(q[0], q[1])) if ground is not None else float(base_z)
            row = [group, q[0], q[1], round(z, 2), yaw, 1.0, height, 0.0]
            if clearance.clear(row, SIGN_CLEAR_M):
                return q
    return None


def _seg_dist_min(p, line):
    a, b = line[:-1], line[1:]
    d = b - a
    L2 = np.maximum((d * d).sum(1), 1e-12)
    t = np.clip(((p - a) * d).sum(1) / L2, 0, 1)
    return float(dnp.hypot(*(a + t[:, None] * d - p).T).min())


def approach_pose(u, what, left_hand=False):
    """(side, yaw) of the signal or sign for the approach into a junction along -u (u: the arm's unit vector away from
    it): side, the unit vector from the road toward where it stands (signal_spot's right), and yaw (_yaw), the turn
    that faces it toward the drivers coming in. Pure.

    The yaw is the same on either side of the road: it is the turn that faces the model's front toward the drivers,
    and turning it the other way for left-hand traffic stood every head and sign with its back to them (GitHub #595,
    the UK). A sign stands on the kerb side traffic keeps to (the left where it drives on the left). The signal is the
    stock boom (s_trafficlight_boom_sn): its arm reaches to the drivers' left from its pole. Left-hand traffic uses
    a reflected copy (signalshape.lua), so its pole can stand on the left kerb with its arm over the road too."""
    inc = -np.asarray(u, np.float64)[:2]
    right = np.array([inc[1], -inc[0]])         # the right of travel (along inc)
    side = -right if left_hand else right
    return side, round(_yaw(right[0], right[1]), 1)


def signal_spot(c, u, right, wide, half, lines, group=G_SIGNAL, base_z=0.0, ground=None, clearance=None, yaw=None,
                along=None, extra_out=0.0):
    """The shared static/switchable junction spot, off every full segment, not merely nearby vertices.

    lines: [(half width, centreline (k, 2 or 3))]. A supplied RoadClearance reuses the tile/graph's index and
    includes structural deck clearance; ground returns the planted origin's height at each candidate. yaw: the
    model's (approach_pose; None: facing along right). along: m from the junction (default wide + 2.5).
    """
    c = np.asarray(c, np.float64)[:2]
    return _off_carriageways(c, u, right, (wide + 2.5) if along is None else along, half + 1.0, lines, group,
                             base_z, ground, clearance, yaw, extra_out=extra_out)


def junction_arms(roads):
    """[(fid, spec, centreline from the junction, half the widest arm's width)] of every paved arm of the junctions of
    three arms or more, whatever controls it (give_way_arms' form; markings.belgian_lines)."""
    lines = {fid: pts for fid, _, pts, _ in roads}
    return [(a[0], a[1], np.asarray(lines[a[0]] if a[4] else lines[a[0]][::-1], np.float64),
             max(b[1].width for b in arms) / 2)
            for arms in _arms(roads).values() if len(arms) >= 3 for a in arms if a[1].kind == "paved"]


def give_way_arms(roads, signals=None, country=None, priority=None, stops=False, rings=True):
    """[(fid, spec, centreline from the junction, half the widest arm's width)] of the paved arms that give way
    (junction_controls), for their line on the road (markings.give_way_lines); stops: instead the arms that stop,
    with what there as a fifth item (markings.stop_lines); rings: a roundabout's entries too."""
    import islands
    ring, lines, out = islands.ring_fids(roads), {fid: pts for fid, _, pts, _ in roads}, []
    junctions = _arms(roads)
    link_ok = _link_check(junctions, signals)
    stop_link = _stop_link_check(junctions)
    for k, arms in junctions.items():
        if len(arms) >= 3 and (rings or sum(1 for a in arms if a[0] in ring) < 2):
            wide = max(a[1].width for a in arms) / 2
            for a, what in junction_controls(arms, k, link_ok if stops else None, ring, signals, country, priority,
                                             stop_link=stop_link):
                if a[1].kind != "paved" or (what != G_YIELD) != stops:
                    continue
                arm = (a[0], a[1], np.asarray(lines[a[0]] if a[4] else lines[a[0]][::-1], np.float64), wide)
                out.append(arm + (what,) if stops else arm)
    return out


def _vertex_half(half, k):
    """A deck's half width for the pavement outline: a scalar as a float, k-1 segment widths (RoadClearance's
    other form) as k vertex widths, the wider of the segments at a vertex (never narrower than the ribbon)."""
    h = np.asarray(half, np.float64)
    if h.ndim == 0:
        return float(h)
    h = np.broadcast_to(h, (max(k - 1, 1),))
    return np.maximum(np.append(h, h[-1]), np.insert(h, 0, h[0]))[:k]


def junction_props(roads, box, curb_h=0.15, left_hand=False, decks=(), signals=None, country=None, priority=None,
                   ground=None, clearance=None, sign_obstacles=None, de_on=False, de_ctx=None, de_ctl=None,
                   driveways=(), turning_circles=(), stop_stations=None):
    """Signals at the junctions with a mapped traffic signal (signals: mapped_signals'; None: at urban junctions of
    two or more major roads), stop signs at urban junctions
    of minor roads (the minor arms meeting a major road; the stem of a T; half the four-way ones, hashed).
    Each on the approach's kerb side (left where traffic drives on the left), at the junction's edge, facing the
    drivers who come in. decks: [(centreline (k, 3),
    half width)] of the bridge decks near (signal_spot).
    Sweden: junction_controls' rules, and the give-way signs in the country too.
    Germany (de_on, de_ctx: the tile's designs.context, and the junction's point inside Germany: designs.inside): the
    kernel's signs (designs.controls, designs.junction_rows) in town and out of town, and none where it decides none
    (right before left, a driveway, a ramp, a carriageway split, no junction); a 205 at a roundabout's entries,
    signals as elsewhere. A junction's rows are the tile's whose box holds its point, wherever they stand. de_ctl:
    designs.decide's decisions of the tile's junctions (made once for the signs and the paint, roads.build_tile); a
    junction of three arms or more it has not is decided here."""
    x0, y0, x1, y1 = box
    sweden = str(country or "").upper() in GIVE_WAY_COUNTRIES      # (the rules of Sweden and the others there)
    yellow_b1 = str(country or "").upper() in YELLOW_B1_COUNTRIES   # (Sweden's and Finland's yellow give-way sign)
    rows = []
    junctions = _arms([row for row in roads if row[0] not in driveways]) if driveways else _arms(roads)
    if driveways and signals is not None and len(signals):
        junctions.update((key, arms) for key, arms in _arms(roads).items() if _is_signalled(arms, signals))
    link_ok = _link_check(junctions, signals)
    stop_link = _stop_link_check(junctions)
    toward = _toward_check(junctions)
    import islands
    ring = islands.ring_fids(roads)
    lines = [(spec.width / 2, np.asarray(pts, np.float64)) for _, spec, pts, _ in roads if len(pts) >= 2]
    own_lines = {}
    for fid, _sp, pts, _lon in roads:
        own_lines.setdefault(fid, []).append(pts)
    clearance = clearance if clearance is not None else RoadClearance(lines, decks, bounds=box)
    paved = arm_lines = None
    german = de_on and de_ctx is not None
    if german:
        import designs
        exits = designs.ring_exits(junctions, ring) if ring else {}

    def get_arm_lines():
        nonlocal arm_lines
        if arm_lines is None:
            arm_lines = _road_arm_lines(roads)
        return arm_lines

    def in_circle(point):
        return any(dnp.hypot(point[0] - xy[0], point[1] - xy[1]) <= radius
                   for xy, radius in turning_circles)

    def spot(arm, group, side, yaw, back=0.0, wide=0.0, along=None, extra_out=0.0, with_yaw=False):
        """(x, y, z) of a sign of group on arm at the junction's edge (signal_spot; wide: half the junction's widest
        arm, back: m farther out), its foot on the ground there; None where nothing is clear. with_yaw: return
        ((x, y, z), yaw) too (a curved US stop moves the yaw to the local street direction)."""
        fid, spec, u, c = arm[:4]
        # Relocation along a slope uses that spot's height, not the junction node's (PR #629)
        own_line = min(own_lines[fid], key=lambda pts: _seg_dist_min(c[:2], pts[:, :2]))

        last = []                   # ((x, y), its height): the spot taken is the last one asked

        def support(x, y):
            if ground is not None:
                if not last or last[0] != (x, y):
                    last[:] = [(x, y), float(np.asarray(ground(np.asarray([x]), np.asarray([y]))).reshape(-1)[0]) + curb_h]
                return last[1]
            at = _project(own_line, np.array([[x, y]]))
            return float(_at(own_line, at)[0][0, 2]) + curb_h
        if along is not None and what == G_STOP and str(country or "").upper() == "US":
            line = arm_line_for(arm, get_arm_lines())
            if line is not None:
                height = COLLISION_BOXES[group][0] if group in COLLISION_BOXES else 3.0
                tries = (0.0, 1.0, 2.0, 3.0) + tuple(3.0 + k for k in range(1, int(extra_out) + 1))
                station = float(along) + back
                poses = []
                for da in (0.0, 2.0, 4.0, 6.0, 8.0, 10.0):
                    pose = arm_station_pose(line, station + da, u, c[:2])
                    if pose is None:
                        break
                    poses.append(pose)
                if poses:
                    for pt, u_loc in poses:
                        side_loc, yaw_loc = approach_pose(u_loc, what, left_hand)
                        for do in tries:
                            q = np.round(pt + side_loc * (spec.width / 2 + 1.0 + do), 2)
                            z = round(float(support(q[0], q[1])), 2)
                            row = [group, q[0], q[1], z, yaw_loc, 1.0, height, 0.0]
                            if clearance.clear(row, SIGN_CLEAR_M):
                                at = (round(float(q[0]), 2), round(float(q[1]), 2), z)
                                return (at, yaw_loc) if with_yaw else at
        q = signal_spot(c, u, side, wide + back, spec.width / 2, lines, group, float(c[2] + curb_h), support,
                        clearance, yaw, along=None if along is None else along + back, extra_out=extra_out)
        if q is None and along is not None:     # (nothing clear behind the line: the search from the edge, not no sign)
            q = signal_spot(c, u, side, wide + back, spec.width / 2, lines, group, float(c[2] + curb_h), support,
                            clearance, yaw)
        if q is not None and group.startswith(("de_z205", "de_z206")) and in_circle(q):
            return (None, None) if with_yaw else None
        at = (None if q is None else
              (round(float(q[0]), 2), round(float(q[1]), 2), round(float(support(q[0], q[1])), 2)))
        return (at, yaw) if with_yaw else at

    def decided(k, arms, p):
        """(arms, controls' answer) of a junction inside Germany (de_ctl's where the tile decided it), else None."""
        if de_ctl is not None and k in de_ctl:
            return de_ctl[k] if de_ctl[k][1] is not None else None
        if not designs.inside(de_ctx, p[0], p[1]):
            return None
        return arms, (designs.controls(arms, k, link_ok, ring, signals, country, priority, de_ctx) if len(arms) >= 3
                      else [(a, 0, -1) for a in arms])      # (a node of two ways: only a priority_road=end's 307)
    for k, arms in junctions.items():
        p = arms[0][3]
        put = None
        got = decided(k, arms, p) if german and (len(arms) >= 3 or designs.end_way_starts(arms, de_ctx)) \
            and _owns(box, p[0], p[1]) else None
        if got is not None:
            arms_k, ctl = got                               # (de_ctl's arms: the ones its answer names)
            ring_fid = next((a[0] for a in arms_k if a[0] in ring), None)
            rows.extend(designs.junction_rows(arms_k, ctl, de_ctx, designs.in_town(arms_k, de_ctx), left_hand,
                                              functools.partial(spot, wide=max(a[1].width for a in arms_k) / 2),
                                              exits.get(ring_fid, ())))
            put = [(a, what) for a, what, _ in ctl if what == G_SIGNAL]     # (signals: today's, below)
            if not put:
                continue
        on_ring = sum(1 for a in arms if a[0] in ring) >= 2
        here = _controlled_here(arms, signals)
        if not (_owns(box, p[0], p[1])):
            continue
        # (a mapped sign is reason enough: it stands at a rural or small junction the class gate would skip and at a
        # two-arm junction - a split/divided approach, a mapped vertex with no cross street; mapped_priority_arms is
        # the same list the AI reads)
        mapped_here = mapped_priority_arms(arms, priority, country, stop_link, toward)
        if not mapped_here and (len(arms) < 3 or not (on_ring or here or sweden
                                                      or priority_stop_arms(arms, ring))):
            continue
        if put is None:
            put = junction_controls(arms, k, link_ok, ring, signals, country, priority, stop_link, toward)
        if sweden and not here:
            put = [c for c in put if c[1] != G_SIGNAL]      # (no signals guessed out here)
        if not put:
            continue
        wide = max(a[1].width for a in arms) / 2
        for arm, what in put:
            side, yaw = approach_pose(arm[2], what, left_hand)
            b1 = yellow_b1 and what == G_YIELD
            group = G_B1 if b1 else G_SIGNAL_LEFT if left_hand and what == G_SIGNAL else what
            sign_along = None
            if what == G_STOP and str(country or "").upper() == "US":
                S = stop_stations.get(us_stop_arm_key(arm)) if stop_stations is not None else None
                if S is None:
                    S = us_stop_station_for(arm, arms, wide, priority, None, us_arm_line(arm, get_arm_lines()))
                sign_along = float(S) + US_STOP_SIGN_BACK_M
            if sign_obstacles is not None and what in (G_STOP, G_YIELD) and not b1:
                # (PR #505: the sign where an approaching driver sees it, clear of the mapped obstacles)
                import signplacement
                if paved is None:
                    paved = signplacement.pavement([(w, ln[:, :2]) for w, ln in lines] +
                                                   [(_vertex_half(h, len(pts)), np.asarray(pts, np.float64)[:, :2]) for pts, h in decks
                                                    if len(pts) >= 2])
                line = signplacement.arm_line(get_arm_lines(), arm)
                if line is None and sign_along is not None and what == G_STOP and \
                        str(country or "").upper() == "US":
                    line = arm_line_for(arm, get_arm_lines())
                q, yaw, z = _visible_sign_spot(line, arm[1], wide, what, left_hand, paved, sign_obstacles, curb_h,
                                               start=sign_along)
                at = None if q is None else (round(float(q[0]), 2), round(float(q[1]), 2), round(float(z), 2))
            else:
                if sign_along is not None and what == G_STOP and str(country or "").upper() == "US":
                    at, yaw = spot(arm, group, side, yaw, wide=wide, along=sign_along,
                                   extra_out=3.0, with_yaw=True)
                else:
                    at = spot(arm, group, side, yaw, wide=wide, along=sign_along,
                              extra_out=3.0 if sign_along is not None else 0.0)
            if at is None or not (x0 - 20 <= at[0] < x1 + 20 and y0 - 20 <= at[1] < y1 + 20):
                continue
            if what in (G_STOP, G_YIELD) and in_circle(at):
                continue
            rows.append([group, *at, yaw, 1.0, B1_TOP if b1 else 9.4 if what == G_SIGNAL else 3.0, 0.0])
    return rows


def _visible_sign_spot(line, spec, wide, what, left_hand, paved, obstacles, curb_h, start=None):
    """Look farther along the same approach, keeping the sign on its kerb side."""
    from signplacement import span
    if line is None:return None,0.,0.
    length = _arclen(line)[-1]
    width = .94 if what == G_STOP else .82  # includes the European sign's metal rim
    tries = (wide+2.5,wide+4.5,wide+6.5,wide+8.5,wide+10.5)
    extras, end = (1., 1.8, 2.6, 3.5), length
    if start is not None:
        # from the line's station (start) outward; on a short piece, or with nothing clear there, from the edge as before:
        # a stop never loses its sign to the line's place
        tries = tuple(float(start) + k for k in (0.0, 2.0, 4.0, 6.0, 8.0)) + tries
        extras, end = extras + (4.5, 5.5), length + 1e-6
    for distance in tries:
        if distance+.5>end:continue
        points, tangents = _at(line,np.array([distance,distance+12.,distance+25.]))
        u = tangents[0]
        side, yaw = approach_pose(u,what,left_hand)
        for extra in extras:
            q = points[0,:2]+side*(spec.width/2+extra)
            a,_,b = span(q,u,width)
            if not paved.visible(a,b,SIGN_CLEAR_M):continue
            if obstacles.post(q,u,width,points[1:,:2]):
                return q,yaw,obstacles.z(q,points[0,2]+curb_h)
    return None,0.,0.


# The mod's round km/h sign models (trees.lua's speedk<n>, tools/generate_kmh_speed_signs.py; PR #195). Not placed since
# 2026-10-28: the speed-limit signs are the sign tiles' (speedsigns.py: where the limit changes, past major junctions,
# drawn in each region's style), which replaced the props that stood 30 m after both ends of every long segment.
SIGN_KMH = (30, 40, 50, 60, 70, 80, 90, 100, 110, 120, 130, 140, 150)


G_HYDRANT, G_BENCH, G_BIN = "hydrant", "bench", "bin"
G_HYDRANT_NZ = "hydrant_nz"         # New Zealand's: a flat yellow plate in the road (tools/build_nz_hydrant.py)
G_STREET_TREE = "deciduous"     # trees.lua's broadleaf group (the variant nearest each tree's height)
STREET_TREE_CLASSES = {"residential", "tertiary", "secondary", "living_street"}
STREET_TREE_SHARE = 0.5         # streets with a row of trees (hashed per street)
STREET_TREE_SPACING = 11.0
STREET_TREE_CURB_M = 0.9
# no street tree with its trunk in a building's footprint or this near its wall: the map's sidewalk runs a metre or two
# into a rowhouse row where its street's line is off (Baltimore's Canton, 2026-10-31: a tree's crown through the roofs,
# "floating trees" from the street; .claude/devtools/floattrees.py counts them)
STREET_TREE_WALL_M = 1.0
G_POLELAMP = "polelamp"     # a cobra-head arm on a utility pole (East Coast USA's electrical_pole_lamp)
# The share of a country's low-voltage lines that are underground (the user, 2026-10-26: "Currently we've been placing
# them almost everywhere"): the European Commission's "Overview of the Potential for Undergrounding the Electricity
# Networks in Europe" (ICF Consulting, 2003; Europacable / Sycabel km of overhead and underground LV line, ~2000), the
# underground share of each country's low-voltage km. Countries not listed: mostly overhead (the US, Canada, Japan,
# Australia, most of the world). Old figures: the shares have only grown since.
# Switzerland (not in that study; GitHub #911: poles along rural Swiss roads that have none): ElCom's line inventory at
# 2009-12-31, 78,837 km of low-voltage cable (network level 7) to 12,720 km of low-voltage overhead line, 0.86; ElCom's
# "ElCom in 2024, a brief overview": 90 % of the distribution network underground.
# Hong Kong (not in that study; its two utilities publish no low-voltage split): the Lands Department's 1:1000 map
# (iB1000) maps the electricity poles and pole transformers. On every 4th of its 3,333 sheets (2026-11-19: 9,332 poles,
# 2,120 pole transformers) 87 km of the 1,090 km of street centre line have one within 25 m, 0.08; the sample's two
# halves give 0.080 and 0.081.
BURIED_LV = {"NL": 1.0, "HK": 0.92, "CH": 0.86, "GB": 0.81, "DE": 0.75, "DK": 0.65, "BE": 0.44, "NO": 0.38, "IT": 0.30,
             "FR": 0.27, "PT": 0.19, "AT": 0.15, "ES": 0.14}


def buried_share(country):
    """The share of the country's (ISO 3166 alpha-2) low-voltage lines underground (BURIED_LV), else 0."""
    return BURIED_LV.get(str(country or "").upper(), 0.0)
# The lamps' lenses (night lighting: nightlights.lua lights their material after dusk and puts its lights at them;
# tools/build_lamp_lens.py): the stock heads' glass is a material every building's windows share. At each lamp's glass
# (the centroid of its transparent vertices in the stock mesh, its local frame: x along the row's yaw; measured by
# MihneaTeodorStoica for PR #340), LENS_DROP_M under it.
G_LENS = "lamplens"
# and a glow at each (tools/build_lamp_glow.py: a ball growing with distance, drawn at night only, so lamps show far off)
G_GLOW = "lampglow"
LAMP_HEADS = {G_LAMP: (2.71130, -0.00032, 7.95393), G_POLELAMP: (-2.67592, 0.00012, 0.43511), "fr_lantern": (0.0, 0.0, 4.67)}
for _g in citylamps.GROUPS:         # the local lamp posts (citylamps.py): the lens under their luminaire
    LAMP_HEADS[_g] = citylamps.HEAD
LAMP_HEADS.update(citylamps.AU_LAMP_HEADS)
# The mapped OpenStreetMap lamps' own stock posts (worldprops._street_lamps, by lamp_mount; PR #981 by wyo-backroads):
# each head (x, y, z in the model's frame, the lens's yaw relative to the post's), two for a double arm.
MAPPED_LAMP_HEADS = {
    "streetlight_straight_mast": ((-.00029, -.41864, 12.0477, -90.),),
    "streetlight_double_arm": ((4.9, 0., 12.65, 0.), (-4.9, 0., 12.65, 180.)),
    "streetlight_high_mast": ((0., 0., 17.9326, 0.),),
    "streetlight_pedestrian": ((0., 0., 3.36, 0.),),     # (the stock si_lampost's glow ring: z 3.36 .. 3.43)
}
G_HIGH_MAST_LENS = "high_mast_light"      # (nightlights.lua: a broader, brighter downward light)
LENS_DROP_M = 0.03
TOWN_POLE_CLASSES = {"residential", "tertiary", "unclassified", "secondary", "living_street", "primary", "trunk"}
TOWN_POLE_SPACING = 40.0
# the main roads' poles carry a lamp each; the others every other pole in North America (~260 ft: its local streets'
# 250-300 ft), every pole elsewhere (OpenStreetMap's mapped lamps: 25-30 m on residential streets)
POLE_LAMP_EVERY = {"trunk", "primary", "secondary"}


def pole_lamp(cls, k, region):
    """Does the k-th utility pole along a road of class cls carry a lamp? (the sparse states: every third)"""
    if cls in POLE_LAMP_EVERY or not _na(region):
        return True
    return k % (3 if region == "na:sparse" else 2) == 0
# a town street without a mapped sidewalk: its lamps at the carriageway's edge (on its poles, or posts where the lines
# are buried) LAMP_EDGE_M beyond it (the user, 2026-10-27: lamps only near the camera; Potee Street's streets had
# lamps on a quarter of their length: only where a sidewalk was mapped)
LAMP_EDGE_M = 1.2
# highways (the user, 2026-10-27: "make sure highways have street lights"): in built-up land, and every ramp, lamp posts
# along each carriageway's outer edge (a divided road's two one-way ways: both sides lit, nothing in the median)
# (US freeways: 40-50 ft poles 220-270 ft apart, TxDOT's lighting manual; elsewhere closer and lower; the stock post
# scaled to HIGHWAY_LAMP_H)
HIGHWAY_CLASSES = {"motorway", "trunk"}
HIGHWAY_LAMP_SPACING = {"na": 70.0, None: 45.0}
LINK_LAMP_SPACING = {"na": 60.0, None: 40.0}
PARTIAL_END_M = 15.0        # m from a rural ramp's ends its two lamps stand (partial interchange lighting, FHWA Lighting
                            # Handbook 2012 / AASHTO: luminaires at the gores and the ramp terminals only; every rural
                            # ramp lit end to end put 27 lamps on a Wyoming interchange of I-80, Discord 2026-10-28)
HIGHWAY_LAMP_H = {"na": 13.5, None: 11.0}         # (ramps: the street post, NJDOT's 26 ft on ramps)
LAMP_H = {G_LAMP: 9.0, "polelamp": 1.1, "fr_lantern": 5.4, **{g: citylamps.HEIGHT for g in citylamps.GROUPS},
         **citylamps.AU_LAMP_H,
         "streetlight_straight_mast": 12.25, "streetlight_double_arm": 13.76, "streetlight_high_mast": 18.03,
         "streetlight_pedestrian": 3.48}    # the catalog's heights (trees.lua CATALOG): a row's height over it, its scale
POLE_LAMP_Z = 7.0           # m above the pole's base
HYDRANT_SPACING = 120.0
# New Zealand's hydrants are underground, under a plate in the carriageway about a metre in from the kerb
# (thrashcardiom, PR #2212), at about 100 m along a street: 200 m a side, the sides half a spacing apart
NZ_HYDRANT_SPACING = 200.0
NZ_PLATE_IN_M = 1.0             # m of the carriageway between the kerb and the plate's middle
NZ_PLATE_H = 0.014              # m (the shape's own height, trees.lua's catalogue: scale 1)
BENCH_SPACING = 140.0
BIN_SPACING = 90.0
BENCH_YAW = 90.0            # the bench model's front is its local +y (the yaw puts +x toward the road)

# Conservative local boxes of the stock collision meshes, in metres at trees.lua's catalog height.
# Measured offline from the stock DAEs: transforms of every Colmesh node included, bounds rounded
# outwards to 1 mm. Lamps/poles split at the first overhead member, not at an invented vehicle-height cut:
# the complete collider is covered while their legal high arms can overhang a carriageway.
# STOP/give-way/polelamp have no Colmesh: use all transformed visual bounds (matching the native ObjectBox).
# Germany's junction signs (the mod's own meshes): designsigns.BOXES, one each, its widest panel from the face's
# front to the post's back, the post's foot to its top.
COLLISION_BOXES = {
    G_LAMP: (9.0, ((-0.203, -0.200, -0.420, 0.144, 0.201, 7.124),
                   (-0.203, -0.200, 7.124, 1.775, 0.201, 8.271))),
    G_POLE: (9.2, ((-0.260, -0.300, -1.000, 0.260, 0.300, 7.772),
                   (-0.900, -0.348, 7.772, 0.901, 0.300, 8.000))),
    G_POLELAMP: (1.1, ((-2.891, -0.110, -0.365, 0.039, 0.110, 0.699),)),
    G_SIGNAL: (9.4, ((-0.277, -0.327, -0.397, 0.263, 0.296, 9.365),)),
    G_SIGNAL_LEFT: (9.4, ((-0.263, -0.327, -0.397, 0.277, 0.296, 9.365),)),
    G_STOP: (3.0, ((-0.460, -0.028, -0.987, 0.436, 0.029, 3.004),)),
    G_YIELD: (3.0, ((-0.356, -0.042, -0.075, 0.357, 0.032, 3.336),)),
    G_HYDRANT: (1.5, ((-0.327, -0.377, -0.145, 0.327, 0.377, 1.324),)),
    G_BENCH: (0.9, ((-1.000, -0.329, 0.000, 1.000, 0.205, 0.850),)),
    # Both catalog variants: each is scaled against its own catalog height (both 1.1 m).
    G_BIN: (1.1, ((-0.264, -0.264, -0.003, 0.264, 0.264, 1.111),)),
    # the pedestrian lamp (si_lampost's Colmesh, 3.48 m; worldprops.PED_LAMP)
    "streetlight_pedestrian": (3.48, ((-0.42, -0.42, -0.05, 0.42, 0.42, 3.48),)),
    "pylon": (35.8, ((-3.893, -4.152, -5.873, 3.893, 4.152, 29.818),)),
    # West Coast USA's tower crane (areaprops.G_TC, s_crane_tower, 38.98 m: read from its LODs 2026-11-16): the 3.6 m
    # lattice mast, then the jib and counter-jib turned with it (a crane on a construction site under the A7's
    # Kalbach viaduct stood through the deck, a car hit its mast at 116 km/h, 2026-11-15)
    "towercrane": (38.98, ((-1.81, -0.51, -0.5, 1.81, 3.11, 33.0), (-49.55, -2.02, 33.0, 14.42, 2.02, 38.98))),
    # the classic lantern on its post (bne_fr_lantern, 5.4 m): its lantern head's footprint over the post's height (the
    # Colmesh alone is the 0.12 m post to 4.65 m); the France kit's lamp (place: "fr_lantern")
    "fr_lantern": (5.4, ((-0.30, -0.30, -0.01, 0.30, 0.30, 5.41),)),
    # the game's wooden power pole (powerlines.G_POLE): its Colmesh, the trunk and the cross-arm's head
    "hvpole": (9.96, ((-0.162, -0.162, -0.083, 0.162, 0.162, 5.803),
                      (-0.731, -0.189, 5.803, 0.769, 0.162, 9.948))),
}
COLLISION_BOXES.update(citylamps.COLLISION_BOXES)
COLLISION_BOXES.update(poleprofiles.COLLISION_BOXES)     # (the regional poles: every group a pole style names)
COLLISION_BOXES.update(designsigns.BOXES)
COLLISION_BOXES.update(localpoi.COLLISION_BOXES)    # (the forest tables, picnic huts and fire rings)
# The stock fence panels (s_chainlink_old: origin at its forward end, body along local -x; s_concrete_noiseblocker: along
# local +y), for the panels kept out of a tunnel's lanes (areaprops.clear_of_tubes).
COLLISION_BOXES.update({"chainlink": (1.76, ((-2.02, -0.05, -0.16, 0.02, 0.05, 1.60),)),
                        "noisewall": (2.4, ((0.0, 0.0, 0.0, 2.5, 4.0, 2.4),))})
ROAD_PROP_GAP_M = 0.15


def _box_distance2(a, b, low, high):
    """Squared distance of each 2D segment a..b to the closed axis-aligned rectangle low..high."""
    d = b - a
    d2 = np.maximum((d * d).sum(1), 1e-20)
    best = np.minimum((dnp.sq(np.maximum(np.maximum(low - a, a - high), 0.0))).sum(1),
                      (dnp.sq(np.maximum(np.maximum(low - b, b - high), 0.0))).sum(1))
    enter, leave = np.zeros(len(a)), np.ones(len(a))
    for axis in (0, 1):
        parallel = np.abs(d[:, axis]) < 1e-12
        div = np.where(parallel, 1.0, d[:, axis])
        t0, t1 = (low[axis] - a[:, axis]) / div, (high[axis] - a[:, axis]) / div
        enter = np.maximum(enter, np.where(parallel, -np.inf, np.minimum(t0, t1)))
        leave = np.minimum(leave, np.where(parallel, np.inf, np.maximum(t0, t1)))
        leave[parallel & ((a[:, axis] < low[axis]) | (a[:, axis] > high[axis]))] = -np.inf
    best[enter <= leave] = 0.0
    for corner in ((low[0], low[1]), (low[0], high[1]), (high[0], low[1]), (high[0], high[1])):
        v = np.asarray(corner) - a
        t = np.clip((v * d).sum(1) / d2, 0.0, 1.0)
        best = np.minimum(best, (dnp.sq(v - t[:, None] * d)).sum(1))
    return best


class RoadClearance:
    """Reusable segment index for complete, yawed furniture colliders against carriageways at every level.

    lines: [(half width, points (k, 2 or 3))]; decks: [(points (k, 3), half width, structural depth)]. A half width
    is a scalar or an array of k-1 segment widths. Existing two-item deck contexts without known depth use the full
    default slab and girder depth. Unknown heights (2D lines) conservatively block at every level. The existing
    roadwidth.Walls bucket index supplies nearby segments, including the interiors of long segments; there is no
    per-object scan of all roads, nor an own-road exemption. bounds limits construction, not placement/ownership.
    """

    def __init__(self, lines, decks=(), bounds=None):
        import roadmesh
        import roadwidth
        aa, bb, widths, bottoms = [], [], [], []
        for half, points, bottom in [(h, p, 0.0) for h, p in lines] + [
                (d[1], d[0], float(d[2]) if len(d) > 2 else roadmesh.DECK_DEPTH + roadmesh.GIRDER_D) for d in decks]:
            p = np.asarray(points, np.float64)
            if len(p) < 2:
                continue
            if p.shape[1] == 2:
                p = np.column_stack([p, np.full(len(p), np.nan)])
            a, b = p[:-1], p[1:]
            hw = np.broadcast_to(np.asarray(half, np.float64), (len(a),))
            if bounds is not None:
                # Clip segments, not the whole polyline: each segment keeps its own tapered width even where a
                # tile boundary cuts it. A whole-feature maximum would erase clear props beside narrow sections.
                # Include the next pole beyond an owned span's start, not just relocated junction supports.
                reach = float(hw.max()) + max(POLE_SPACING, TOWN_POLE_SPACING) + 32.0
                low, high = np.asarray(bounds[:2]) - reach, np.asarray(bounds[2:]) + reach
                delta = b - a
                enter, leave = np.zeros(len(a)), np.ones(len(a))
                for axis in (0, 1):
                    parallel = np.abs(delta[:, axis]) < 1e-12
                    div = np.where(parallel, 1.0, delta[:, axis])
                    t0, t1 = (low[axis] - a[:, axis]) / div, (high[axis] - a[:, axis]) / div
                    enter = np.maximum(enter, np.where(parallel, -np.inf, np.minimum(t0, t1)))
                    leave = np.minimum(leave, np.where(parallel, np.inf, np.maximum(t0, t1)))
                    leave[parallel & ((a[:, axis] < low[axis]) | (a[:, axis] > high[axis]))] = -np.inf
                keep = enter <= leave
                b = a[keep] + leave[keep, None] * delta[keep]
                a = a[keep] + enter[keep, None] * delta[keep]
                hw = hw[keep]
            aa.extend(a)
            bb.extend(b)
            widths.extend(hw)
            bottoms.extend([float(bottom)] * len(a))
        self.a = np.asarray(aa, np.float64).reshape(-1, 3)
        self.b = np.asarray(bb, np.float64).reshape(-1, 3)
        self.half = np.asarray(widths, np.float64)
        self.bottom = np.asarray(bottoms, np.float64)
        self.max_half = float(self.half.max()) if len(self.half) else 0.0
        # (the checks in Rust: earthfast.Clearance, the same rules; numpy per call cost ~2 s per 36 LA road tiles)
        import fast
        fast.require(147, "RoadClearance")
        self._fast = fast._ef.Clearance(np.ascontiguousarray(self.a), np.ascontiguousarray(self.b),
                                        np.ascontiguousarray(self.half), np.ascontiguousarray(self.bottom),
                                        float(roadwidth.BUCKET))
        self._boxes = {}
        self._index = None

    def candidates(self, low, high):
        """The segments in the grid cells round low..high (tests: the index finds a long segment's middle)."""
        import roadwidth
        if self._index is None:
            self._index = roadwidth.Walls(np.column_stack([self.a[:, :2], self.b[:, :2]]))
        lo = np.floor(np.asarray(low) / roadwidth.BUCKET).astype(np.int64)
        hi = np.floor(np.asarray(high) / roadwidth.BUCKET).astype(np.int64)
        bx, by = np.meshgrid(np.arange(lo[0], hi[0] + 1), np.arange(lo[1], hi[1] + 1))
        keys = roadwidth.Walls._key(bx.ravel(), by.ravel())
        idx = self._index
        slots = [int(k) for key, k in zip(keys, np.searchsorted(idx.keys, keys))
                 if k < len(idx.keys) and idx.keys[k] == key]
        if not slots:
            return np.zeros(0, np.int64)
        return np.unique(np.concatenate([idx.seg_of[idx.first[k]:idx.first[k] + idx.counts[k]] for k in slots]))

    def clear(self, row, margin=ROAD_PROP_GAP_M):
        """Whether every scaled collider box clears the traffic envelope and a deck's structural underside: each road
        segment clipped to the object's vertical collision interval first (a second hairpin branch or a rising road
        beside an overhead arm), then the box's distance to it in the object's frame (earthfast.Clearance)."""
        shape = COLLISION_BOXES.get(row[0])
        if shape is None:
            return True
        import roads
        headroom = roads.MIN_BRIDGE_HEADROOM_M + roads.BRIDGE_HEADROOM_MARGIN_M
        scale = max(0.3, min(2.5, float(row[6]) / shape[0]))  # trees.lua:M.pick (row[5] is unused)
        k = (row[0], scale)
        boxes = self._boxes.get(k)
        if boxes is None:
            boxes = self._boxes[k] = np.ascontiguousarray(np.asarray(shape[1], np.float64) * scale)
        return bool(self._fast.clear(float(row[1]), float(row[2]), float(row[3]), math.radians(float(row[4])), boxes,
                                     float(margin), float(headroom)))
        import roads
        headroom = roads.MIN_BRIDGE_HEADROOM_M + roads.BRIDGE_HEADROOM_MARGIN_M
        scale = max(0.3, min(2.5, float(row[6]) / shape[0]))  # trees.lua:M.pick (row[5] is unused)
        yaw = math.radians(float(row[4]))
        c, s = dmath.cos(yaw), dmath.sin(yaw)
        rotation = np.array([[c, -s], [s, c]])
        origin = np.asarray(row[1:3], np.float64)
        for box in shape[1]:
            low, high = np.asarray(box[:3]) * scale, np.asarray(box[3:]) * scale
            corners = dnp.matmul(np.array([[low[0], low[1]], [low[0], high[1]],
                                [high[0], low[1]], [high[0], high[1]]]), rotation.T) + origin
            reach = self.max_half + margin
            pick = self.candidates(corners.min(0) - reach, corners.max(0) + reach)
            if not len(pick):
                continue
            a, b = self.a[pick], self.b[pick]
            # Clip EACH road segment to the object's vertical collision interval first. Checking only the
            # nearest segment/point loses a second hairpin branch or a rising road beside an overhead arm.
            za, zb = a[:, 2], b[:, 2]
            known = np.isfinite(za) & np.isfinite(zb)
            dz = np.where(known, zb - za, 0.0)
            zlow = float(row[3]) + low[2] - headroom
            zhigh = float(row[3]) + high[2] + self.bottom[pick]
            flat = np.abs(dz) < 1e-12
            div = np.where(flat, 1.0, dz)
            t0, t1 = (zlow - za) / div, (zhigh - za) / div
            enter = np.where(flat | ~known, 0.0, np.maximum(0.0, np.minimum(t0, t1)))
            leave = np.where(flat | ~known, 1.0, np.minimum(1.0, np.maximum(t0, t1)))
            valid = (~known | ~flat | ((za >= zlow) & (za <= zhigh))) & (enter <= leave)
            if not valid.any():
                continue
            delta = b[:, :2] - a[:, :2]
            p = dnp.matmul(a[:, :2] + enter[:, None] * delta - origin, rotation)
            q = dnp.matmul(a[:, :2] + leave[:, None] * delta - origin, rotation)
            distance2 = _box_distance2(p[valid], q[valid], low[:2], high[:2])
            if (distance2 < dnp.sq(self.half[pick[valid]] + margin)).any():
                return False
        return True


# a mapped lamp's light:colour (BNE_LAMP_TAGS) -> its lens group (nightlights.lua's profile of that colour)
LENS_COLOURS = {"white": "lamplens_white", "yellow": "lamplens_yellow"}


def lamp_lenses(rows):
    """A lens row [G_LENS, x, y, z, yaw, 1, 1, 0] under each head of every lamp row (LAMP_HEADS, MAPPED_LAMP_HEADS: a
    double arm has two; its scale: the row's height over the catalog's, 1 for both), and a G_GLOW row at the same
    place. A lantern's lens is its own group (fr_lantern_light), a high mast's G_HIGH_MAST_LENS."""
    out = []
    for r in rows:
        heads = MAPPED_LAMP_HEADS.get(r[0])
        if heads is None:
            head = LAMP_HEADS.get(r[0])
            if head is None:
                continue
            heads = (head,)
        a = math.radians(r[4])
        c, s_ = dmath.cos(a), dmath.sin(a)
        k = r[6] / LAMP_H.get(r[0], r[6]) if r[6] else 1.0     # (a scaled lamp: its head scaled alike)
        group = ("fr_lantern_light" if r[0] == "fr_lantern" else G_HIGH_MAST_LENS if r[0] == "streetlight_high_mast"
                 else G_LENS)
        if len(r) > 8 and group == G_LENS and r[8] in LENS_COLOURS:
            group = LENS_COLOURS[r[8]]     # (a mapped lamp's light:colour, BNE_LAMP_TAGS: worldprops)
        for head in heads:
            hx, hy, hz = head[0] * k, head[1] * k, head[2] * k
            yaw = (r[4] + head[3]) % 360. if len(head) > 3 and head[3] else r[4]
            lens = [group, round(r[1] + c * hx - s_ * hy, 2), round(r[2] + s_ * hx + c * hy, 2),
                    round(r[3] + hz - LENS_DROP_M, 2), yaw, 1.0, 1.0, r[7]]
            out += [lens, [G_GLOW] + lens[1:]]
    return out


# Assemblies (the user's reports 56, 59, 66, 70 at Daytona and Atlanta, 2026-11-17: a utility pole culled, its
# cobra-head arm 7 m up and the wire ending 0.8 m farther out left in the air): a row mounted on another goes or stays
# with that row, never by its own place or height (racedig.clear_props, under_decks), and a culled support takes the
# wires ending within its reach, and a span goes with the supports at its ends wherever they are (Span). The rules in
# Rust (earthfast propassembly: assembly_cull, wire_cull); here the rows' arrays and their lamps' heads (lamp_lenses).
ASSEMBLY_KERNEL = 431


def _assembly_arrays(rows):
    """(names, group, xy, keys, heads) of rows for the assembly kernels: the groups' names and each row's index into
    them, the rows' x, y, their x, y, z rounded to 1 cm, and their lamps' heads [row, group, x, y, z (1 cm)]
    (lamp_lenses)."""
    names, index = [], {}

    def gi(g):
        g = str(g)
        k = index.get(g)
        if k is None:
            k = index[g] = len(names)
            names.append(g)
        return k
    group = np.array([gi(r[0]) for r in rows], np.int64)
    xy = np.array([[float(r[1]), float(r[2])] for r in rows], np.float64).reshape(-1, 2)
    keys = np.array([[round(float(v), 2) for v in r[1:4]] for r in rows], np.float64).reshape(-1, 3)
    heads = [[i, gi(lens[0])] + [round(float(v), 2) for v in lens[1:4]]
             for i, r in enumerate(rows) if len(r) >= 8 for lens in lamp_lenses([r])]
    heads = np.array(heads, np.float64).reshape(-1, 5)
    return names, group, np.ascontiguousarray(xy), np.ascontiguousarray(keys), np.ascontiguousarray(heads)


def assembly_drop(hit, rows):
    """(n,) bool: rows culled, from hit (each row judged alone): an assembly as one when any structural member is hit
    (its support or post, a pole lamp on it), its lenses and glows following (earthfast assembly_cull)."""
    import fast
    fast.require(ASSEMBLY_KERNEL, "furniture assemblies")
    names, group, xy, keys, heads = _assembly_arrays(rows)
    return np.asarray(fast._ef.assembly_cull(names, group, xy, keys, heads, np.ascontiguousarray(hit, bool)), bool)


class Span(np.ndarray):
    """A wire's points (k, 3) that know the support rows at their two ends (ends: (row at the first point, row at the
    last)): a span is drawn by the tile of its first pole only, so the pole at its other end may be no row of this tile,
    yet the wire must go when that pole is culled (Codex's review of 1bc9f8cb). Used as the points themselves."""
    ends = None
    mounted = None
    support_ids = None
    span_id = None


def with_ends(wires, a, b, la=None, lb=None, support_ids=None, span_id=None):
    """wires (points, or (points, radius)) of one span tagged with its support rows a (at the first point) and b (None:
    no support row there), and the rows mounted on them la, lb (a pole's arm, None for none): the whole assembly at
    each end, whose verdict is the support's (assembly_cull; Codex's review of 0cf9fd9b: a far pole culled for its
    arm under a deck left the span). support_ids identifies the two sites across tiles. span_id groups all
    conductors of a physical span, including spans whose arms terminate on different gantries."""
    out = []
    for w in wires:
        pts, r = w if isinstance(w, tuple) else (w, None)
        span = np.asarray(pts).view(Span)
        span.ends = (None if a is None else list(a), None if b is None else list(b))
        span.support_ids = support_ids
        span.span_id = support_ids if span_id is None else span_id
        span.mounted = (None if la is None else list(la), None if lb is None else list(lb))
        out.append(span if r is None else (span, r))
    return out


def wire_mounted(w):
    """The rows mounted on the supports at a wire's two ends (with_ends), or (None, None)."""
    return getattr(w[0] if isinstance(w, tuple) else w, "mounted", None) or (None, None)


def wire_ends(w):
    """The support rows (a, b) at a wire's two ends (with_ends), or None."""
    return getattr(w[0] if isinstance(w, tuple) else w, "ends", None)


def wire_cull(ends, cut, culled):
    """(m,) bool: wire ends (m, 2) that go: their own support culled (cut (m,)), or within the reach of a wire support
    among the culled rows (earthfast wire_cull)."""
    import fast
    fast.require(ASSEMBLY_KERNEL, "furniture assemblies")
    ends = np.ascontiguousarray(np.asarray(ends, np.float64).reshape(-1, 2))
    names = sorted({str(r[0]) for r in culled})
    group = np.array([names.index(str(r[0])) for r in culled], np.int64)
    xy = np.array([[float(r[1]), float(r[2])] for r in culled], np.float64).reshape(-1, 2)
    return np.asarray(fast._ef.wire_cull(ends, np.ascontiguousarray(cut, bool), names, group,
                                         np.ascontiguousarray(xy)), bool)


def roads_with_points(roads, points, extra_m, least=MAPPED_ALONG_MIN):
    """The ids of the roads (build_tile's (fid, spec, centreline (k, 3), lon)) with at least `least` of points (n, 2)
    within their half width + extra_m of their centreline (earthfast points_along): mapped poles or lamps along them."""
    points = np.asarray(points if points is not None else (), np.float64).reshape(-1, 2)
    if len(points) < max(least, 1) or not roads:
        return set()
    lines = [np.asarray(pts, np.float64)[:, :2] for _, _, pts, _ in roads]
    off = np.zeros(len(lines) + 1, np.int64)
    off[1:] = np.cumsum([len(ln) for ln in lines])
    import fast
    fast.require(199, "mapped points along roads")
    count = fast._ef.points_along(np.ascontiguousarray(points), np.ascontiguousarray(np.concatenate(lines)), off,
                                  np.array([sp.width / 2 + extra_m for _, sp, _, _ in roads], np.float64))
    return {roads[i][0] for i in np.flatnonzero(count >= least)}


def _stations(run, line, spacing, phase, clear, side):
    """[(point (3,), away-from-the-road unit (2,), arc length (the point's _project on the road line))] on a sidewalk
    run at the road's stations phase + k spacing (arc length along the road line, so every tile and anchor gets the
    same ones), END_CLEAR_M from the run's ends (earthfast furniture_stations: one call per run)."""
    import fast
    fast.require(188, "furniture stations")
    P, O, S = fast._ef.furniture_stations(np.ascontiguousarray(run, np.float64),
                                          np.ascontiguousarray(line, np.float64), float(spacing), float(phase),
                                          float(clear), float(side))
    return list(zip(P, O, S.tolist()))


DECK_HEADROOM_M = 0.5      # m a prop's top stays below a bridge deck over it
DECK_SIDE_M = 1.0          # m beside a deck's edge that still counts as under it
DECK_WIRE_M = 1.5          # m a wire stays below a deck over it


def under_decks(rows, decks, wires=None):
    """rows without the props that would reach up into a bridge deck above them (a road's lamps and poles
    under a motorway bridge stood 9 m tall through its deck: a car hit one at 75 mph on I-80, 2026-10-15).
    decks: [(points (k, 3) of the deck's centreline, half width)]. wires: removed in place where one passes
    under a deck closer than the headroom."""
    if not decks:
        return rows
    aa, bb, rr = [], [], []
    for pts, half in decks:
        p = np.asarray(pts, np.float64)
        if len(p) >= 2:
            aa.append(p[:-1, :3])
            bb.append(p[1:, :3])
            rr.append(np.broadcast_to(np.asarray(half, np.float64) + DECK_SIDE_M, (len(p) - 1,)))
    if not aa:
        return rows
    import fast
    import roadwidth
    fast.require(147, "under_decks")
    # every overlapping deck surface over a spot, not just the lowest of a stacked interchange (PR #629), in Rust
    # (earthfast.DeckLevels: per prop / wire point in numpy it was ~1 s per 36 LA road tiles)
    levels = fast._ef.DeckLevels(np.ascontiguousarray(np.concatenate(aa)), np.ascontiguousarray(np.concatenate(bb)),
                                 np.ascontiguousarray(np.concatenate(rr)), float(roadwidth.BUCKET))
    out = rows
    if rows:
        r = np.asarray([[q[1], q[2], q[3], q[3] + q[6]] for q in rows], np.float64)
        hit = np.asarray(levels.blocked(np.ascontiguousarray(r[:, 0]), np.ascontiguousarray(r[:, 1]),
                                        np.ascontiguousarray(r[:, 2]), np.ascontiguousarray(r[:, 3]),
                                        float(DECK_HEADROOM_M)), bool)
        if hit.any():               # (an assembly as one: a pole's arm, a post's lens go or stay with it)
            hit = assembly_drop(hit, rows)
        gone = [q for q, h in zip(rows, hit) if h]
        out = [q for q, h in zip(rows, hit) if not h]
    else:
        gone = []
    if wires is not None:
        pts = [np.asarray(w[0] if isinstance(w, tuple) else w, np.float64) for w in wires]  # (PR #505: (points, style))
        at = np.zeros(2 * len(pts), bool)
        # (each span's own supports judged alike, the next tile's pole too: with_ends)
        # (and the rows mounted on them: an arm into a deck culls its pole: assembly_cull)
        sup = [(2 * n_ + k, q) for n_, w in enumerate(wires) for e in (wire_ends(w),) if e for k, q in enumerate(e)
               if q is not None]
        sup += [(2 * n_ + k, q) for n_, w in enumerate(wires) if wire_ends(w) for k, q in enumerate(wire_mounted(w))
                if q is not None]
        cut = np.zeros(2 * len(pts), bool)
        if sup:
            q = np.asarray([[r[1], r[2], r[3], r[3] + r[6]] for _, r in sup], np.float64)
            hit = np.asarray(levels.blocked(np.ascontiguousarray(q[:, 0]), np.ascontiguousarray(q[:, 1]),
                                            np.ascontiguousarray(q[:, 2]), np.ascontiguousarray(q[:, 3]),
                                            float(DECK_HEADROOM_M)), bool)
            for (j, _), h in zip(sup, hit):
                cut[j] |= bool(h)
        if (gone or cut.any()) and pts:
            ends = [[p[k, 0], p[k, 1]] if len(p) else [np.inf, np.inf] for p in pts for k in (0, -1)]
            at = wire_cull(ends, cut, gone)
        keep = []
        for n_, (entry, w) in enumerate(zip(wires, pts)):
            if not levels.wire_hit(np.ascontiguousarray(w[:, 0]), np.ascontiguousarray(w[:, 1]),
                                   np.ascontiguousarray(w[:, 2]), float(DECK_WIRE_M), float(DECK_HEADROOM_M)) \
                    and not (len(w) and (at[2 * n_] or at[2 * n_ + 1])):
                keep.append(entry)
        wires[:] = keep
    return out


def off_buildings(rows, rings, groups=(G_STREET_TREE,), clear=STREET_TREE_WALL_M):
    """rows (place's) without the ones of groups whose spot is in a building's footprint or within clear m of its
    wall. rings: footprints (k, 2) in the rows' frame (buildings.near_rings: every building near the tile, its own
    and its neighbours': a tree by the tile's edge in a house the next tile owns)."""
    if not rows or not rings:
        return rows
    import fast
    fast.require(0, "polyline_dist")
    pick = [i for i, r in enumerate(rows) if r[0] in groups]
    if not pick:
        return rows
    pts = np.array([rows[i][1:3] for i in pick], np.float64)
    bad = np.zeros(len(pick), bool)
    for ring in rings:
        ring = np.asarray(ring, np.float64)[:, :2]
        if len(ring) < 3:
            continue
        lo, hi = ring.min(0) - clear, ring.max(0) + clear
        m = ~bad & (pts[:, 0] >= lo[0]) & (pts[:, 0] <= hi[0]) & (pts[:, 1] >= lo[1]) & (pts[:, 1] <= hi[1])
        if not m.any():
            continue
        q = np.ascontiguousarray(pts[m])
        closed = np.ascontiguousarray(np.vstack([ring, ring[:1]]))
        hit = np.asarray(fast._ef.points_inside(closed, q)) | (np.asarray(fast._ef.polyline_dist(closed, q)) < clear)
        bad[np.flatnonzero(m)[hit]] = True
    if not bad.any():
        return rows
    drop = {pick[j] for j in np.flatnonzero(bad)}
    return [r for i, r in enumerate(rows) if i not in drop]


def place(roads, walks, box, curb_h=0.15, wires=None, town=False, left_hand=False, decks=(),
          signals=None, buried=0.0, region=None, lighting=None, country=None, priority=None, ground=None,
          clearance=None, development=None, pole_profile=None, pole_frame=None,
          sign_obstacles=None, defer_gore=False, obstacles=(), mapped_poles=None, de_on=False, de_ctx=None,
          de_ctl=None, mapped_lamps=None, bands=None, driveways=(), turning_circles=(), stop_stations=None):
    """Rows [group, x, y, z, yaw, scale, height, rank] (trees.lua's tile rows) of the lamps and poles of a
    tile box (x0, y0, x1, y1). roads: build_tile's (fid, spec, centreline (k, 3), lon); walks: its sidewalk
    runs (dicts with fid, pts, side, w); decks: the bridge decks over the tile [(centreline (k, 3), half
    width)]: nothing tall under them (under_decks). buried: the share of the country's low-voltage lines that are
    underground (buried_share): that share of the roads (hashed) get no utility poles (a town's street its lamps
    instead). region: lamp_region's (the lamps' spacing). clearance: the tile's shared RoadClearance, including
    sampled tapers and the generated decks' shifts / sidewalks; None builds one from these roads and decks.
    development: local built-environment samples (development.py) for the street trees, hydrants, benches and bins;
    None: none of those. Lighting and mapped infrastructure stay independent. pole_profile: optional
    poleprofiles profile (PR #505); changes the pole shape and its wire attachment geometry, never its placement or
    lamp spacing. pole_frame: ENU frame for the position-based country profiles. mapped_poles: (n, 2) ENU points of
    the mapped poles mappedpoles.py draws (road_points): a road with MAPPED_ALONG_MIN of them along it guesses no
    utility poles (its lamps on posts in town, as where the lines are buried); None: none mapped. de_on, de_ctx,
    de_ctl: Germany's junction signs (junction_props). mapped_lamps: the rows of the mapped street lamps on and near the
    tile (worldprops.tile_props' lamps): the tile's own drawn as mapped (where the local posts stand, the default ones
    become those), and a road with MAPPED_ALONG_MIN of them along it guesses no lamps (lit=no)."""
    pole_at = poleprofiles.selector(pole_profile, pole_frame)
    kit_at = poleprofiles.kit_selector(pole_profile, pole_frame)
    spacing_of = lamp_spacing(region, dense=not town)
    lighting = lighting or {}  # OSM way lighting; absent/unknown keeps the inferred rule
    mapped_lamps = list(mapped_lamps or ())
    # (the mapped lamps stand instead of guessed ones along their road, which keeps its utility poles, without their
    # lamps; the other roads keep their rules)
    lamps_mapped = roads_with_points(roads, [r[1:3] for r in mapped_lamps], MAPPED_ALONG_M)

    def lamp_ok(fid):           # may this road get guessed lamps (posts or on its poles)?
        return lighting.get(fid) != "no" and fid not in lamps_mapped
    x0, y0, x1, y1 = box
    by_fid = {fid: (spec, pts) for fid, spec, pts, _ in roads}
    poles_along = roads_with_points(roads, mapped_poles, MAPPED_ALONG_M)

    def mapped_along(fid):      # are there mapped poles along this road (mappedpoles.py draws those instead)?
        return fid in poles_along

    def overhead(fid):          # may this road get guessed utility poles?
        import franceroads
        import mappedpoles
        sp = by_fid.get(fid, (None, None))[0]
        if mappedpoles.mapped_only(country, sp is not None and sp.urban):
            return False
        if sp is not None and franceroads.enabled(sp) and not sp.urban:
            return False
        if mapped_along(fid):
            return False
        return _h01(fid, "buried") >= buried
    clearance = clearance if clearance is not None else RoadClearance(
        [(spec.width / 2, pts) for _, spec, pts, _ in roads], decks, bounds=box)
    import fast
    bed = fast.Others(list(obstacles)) if obstacles else None

    def on_bed(q):              # is q on (or by) an obstacle's ground?
        return bed is not None and not bed.clear(np.array([q[0], q[1]]), None, CLEAR_OTHER_M)
    rows = []
    lit = set()
    for wk in walks:
        fid = wk.get("fid")
        if fid is None or "pts" not in wk or fid not in by_fid:
            continue
        if wk.get("median"):        # a divided road's median: no lamps, poles, benches or bins on it (Boston
            continue                # Street's is a bare curb, Mapillary 2026-10-17)
        if wk.get("kerb_only"):     # a bare kerb, no footpath behind it (PR #1595): nothing stands on it, and the road
            continue                # is not lit by it: its lamps and poles come from its edge, below
        spec, line = by_fid[fid]
        run = np.asarray(wk["pts"], np.float64)
        if len(run) < 2:
            continue
        side = wk["side"]
        w = wk.get("w", 2.5)

        def decorated(group, p, out, k):
            if development is None:             # (no context given: the old rule, town streets only)
                return bool(spec.urban)
            # Runs follow the sidewalk's middle; frontage offsets are measured from the road centreline.
            centre = p[:2] - out * (spec.width / 2 + w / 2)
            context = development.sample(centre, out, spec.width / 2)
            if context is None:                 # (no map data for the context: the old rule)
                return bool(spec.urban)
            if context.tier == 0:
                return False
            if group == G_STREET_TREE:
                weight = .25 * context.limited + .75 * context.urban
            elif group in (G_HYDRANT, G_HYDRANT_NZ):
                weight = .5 * context.limited + .5 * context.urban
            else:  # residential streets get benches/bins only with local pedestrian commercial evidence
                weight = .25 * context.limited * context.commercial + .75 * context.urban
            return _h01(fid, side, k, group, "development") < weight

        def put(group, spacing, phase, curb_off, height, yaw_fn, clear=END_CLEAR_M, optional=False, lift=None):
            for p, out, s_line in _stations(run, line, spacing, phase, clear, side):
                q = p[:2] - out * (w / 2 - curb_off)
                if _owns(box, q[0], q[1]) and not on_bed(q):
                    if optional:
                        k = int(round((s_line - phase) / spacing))
                        if not decorated(group, p, out, k):
                            continue
                    chosen, height_ = group, height
                    if group == G_LAMP and country == "AU":
                        chosen, height_ = citylamps.for_australian_road(
                            spec.cls, highway=spec.cls in HIGHWAY_CLASSES, link=spec.link)
                    elif group == G_LAMP and town and spec.cls in {"residential", "tertiary", "unclassified", "living_street"} and _h01(fid, "lantern") < .7 and kit_at(*q, p[2]):
                        chosen, height_ = "fr_lantern", 5.4
                    rows.append([chosen, round(float(q[0]), 2), round(float(q[1]), 2),
                                 round(float(p[2] + (curb_h if lift is None else lift)), 2),
                                 round(yaw_fn(out), 1), 1.0, height_, 0.0])
        rule = spacing_of.get(spec.cls)
        # (none along a mountain pass road: no line follows the Stelvio's hairpins, Mapillary 2026-10-31; nor the
        # country roads' below)
        if town and spec.cls in TOWN_POLE_CLASSES and overhead(fid) and not getattr(spec, "mountain", False):
            # towns and suburbs: wooden utility poles along one side, wired, a cobra-head lamp on every other
            pole_side = 1 if _h01(fid, "side") < 0.5 else -1
            if side == pole_side:
                lit.add(fid)
                run_poles = []
                ph = _h01(fid, "tphase") * TOWN_POLE_SPACING
                for p, out, _ in _stations(run, line, TOWN_POLE_SPACING, ph, END_CLEAR_M, side):
                    q = p[:2] - out * (w / 2 - 0.6)
                    if on_bed(q):
                        continue
                    yaw = _yaw(out[0], out[1])
                    pole_style = pole_at(fid, float(q[0]), float(q[1]), float(p[2]))
                    pole = [pole_style.group, round(float(q[0]), 2), round(float(q[1]), 2), round(float(p[2]), 2),
                            round(yaw, 1), 1.0, pole_style.height, 0.0]
                    if not clearance.clear(pole):
                        if wires is not None and len(run_poles) > 1:
                            wires.extend(_own_spans(run_poles, box, bands, rows))
                        run_poles = []
                        continue
                    k = int(round((float(_project(line, q[None])[0]) - ph) / TOWN_POLE_SPACING))
                    lamp = ([G_POLELAMP, round(float(q[0]), 2), round(float(q[1]), 2),
                             round(float(p[2]) + POLE_LAMP_Z, 2), round(yaw, 1), 1.0, 1.1, 0.0]
                            if lamp_ok(fid) and pole_lamp(spec.cls, k, region) else None)
                    # (with its arm: the next tile's span to it goes when the arm culls the pole there)
                    run_poles.append((pole[1], pole[2], pole[3], pole[4], pole_style, lamp, (fid, side, k)))
                    if _owns(box, q[0], q[1]):
                        rows.append(pole)
                        if lamp is not None:
                            rows.append(lamp)
                if wires is not None and len(run_poles) > 1:
                    wires.extend(_own_spans(run_poles, box, bands, rows))
            rule = None
        if rule is not None and lighting.get(fid) != "no":
            spacing, both = rule
            lamp_side = 1 if _h01(fid, "side") < 0.5 else -1
            if both or side == lamp_side:
                lit.add(fid)            # (a mapped-lamp road too: lit by its own, nothing at its edge)
                phase = _h01(fid, "phase") * spacing + (spacing / 2 if (both and side < 0) else 0.0)
                if fid not in lamps_mapped:
                    put(G_LAMP, spacing, phase, LAMP_CURB_M, 9.0, lambda out: _yaw(-out[0], -out[1]))
        if (development is not None or spec.urban) and spec.cls in STREET_TREE_CLASSES \
                and _h01(fid, "trees") < STREET_TREE_SHARE:
            # street trees in pits along the curb (the photos' dense streets have rows of them; the canopy
            # model has few there): small broadleaves, both sides, clear of the junctions
            tph = _h01(fid, side, "tph") * STREET_TREE_SPACING
            for p, out, s_line in _stations(run, line, STREET_TREE_SPACING, tph, END_CLEAR_M + 4.0, side):
                q = p[:2] - out * (w / 2 - STREET_TREE_CURB_M)
                if _owns(box, q[0], q[1]) and not on_bed(q):
                    # (each tree's size, turn and rank keyed on its station along the road, not on where the anchor's
                    # frame puts it: the same tree from every anchor, geotiles 2026-10-29)
                    k = int(round((s_line - tph) / STREET_TREE_SPACING))
                    if not decorated(G_STREET_TREE, p, out, k):
                        continue
                    h = 6.5 + 3.5 * _h01(fid, side, k, "th")
                    rows.append([G_STREET_TREE, round(float(q[0]), 2), round(float(q[1]), 2), round(float(p[2] + curb_h), 2),
                                 round(_h01(fid, side, k, "ty") * 360.0, 1), 1.0, round(h, 1),
                                 round(_h01(fid, side, k, "tr"), 3)])
        if development is not None or spec.urban:
            if str(country or "").upper() == "NZ":
                # New Zealand: no standing hydrant; the plate over an underground one, in the road, turned to it
                put(G_HYDRANT_NZ, NZ_HYDRANT_SPACING,
                    _h01(fid, "hyd") * NZ_HYDRANT_SPACING + (NZ_HYDRANT_SPACING / 2 if side < 0 else 0),
                    -NZ_PLATE_IN_M, NZ_PLATE_H, lambda out: _yaw(out[0], out[1]), optional=True, lift=0.0)
            else:
                # fire hydrants at the curb (US practice ~90-150 m apart), alternating sides
                put(G_HYDRANT, HYDRANT_SPACING,
                    _h01(fid, "hyd") * HYDRANT_SPACING + (HYDRANT_SPACING / 2 if side < 0 else 0),
                    0.45, 0.9, lambda out: _h01(fid, "hy") * 360.0, optional=True)
        if (development is not None or spec.urban) and spec.cls in MAJOR:
            # benches at the back of the sidewalk facing the street, bins at the curb
            put(G_BENCH, BENCH_SPACING, _h01(fid, side, "bench") * BENCH_SPACING, w - 0.45, 0.9,
                lambda out: _yaw(-out[0], -out[1]) + BENCH_YAW, optional=True)
            put(G_BIN, BIN_SPACING, _h01(fid, side, "bin") * BIN_SPACING, 0.7, 1.1,
                lambda out: _yaw(-out[0], -out[1]), optional=True)
    rows.extend(junction_props(roads, box, curb_h, left_hand, decks, signals, country, priority, ground, clearance,
                                sign_obstacles=sign_obstacles, de_on=de_on, de_ctx=de_ctx, de_ctl=de_ctl,
                                driveways=driveways, turning_circles=turning_circles, stop_stations=stop_stations))
    for fid, spec, line, _ in roads:
        if fid in lit or len(line) < 2:
            continue
        if RACEWAY_PROPS and str(getattr(spec, "cls", "")) == "raceway":
            continue            # (a racetrack's lit=yes is its floodlights: no street's poles, wires or lamps)
        # a street in built-up land (spec.urban: the land cover; the tile's `town` is only "not a dense core", true in
        # the countryside too) with no sidewalk run: lit from its edge; a country road: utility poles alone
        highway = spec.cls in HIGHWAY_CLASSES and (lighting.get(fid) == "yes"
                                                   or highway_lit(region, spec.link, spec.urban))
        lamps = lighting.get(fid) != "no" and (highway or lighting.get(fid) == "yes"
                                                or (spec.urban and spec.cls in TOWN_POLE_CLASSES))
        highway = highway and lamps
        poles = not highway and overhead(fid) and (lamps or (not spec.urban and spec.cls in POLE_CLASSES)) \
            and not getattr(spec, "mountain", False)        # (a pass road's: none, as in town above)
        drawn = lamps and fid not in lamps_mapped     # (its guessed lamps; a mapped-lamp road keeps its poles' places)
        if not (drawn or poles):
            continue
        side = 1 if _h01(fid, "pside") < 0.5 else -1
        if highway and spec.dir:            # a one-way carriageway: its outer edge (the drivers' right, left-hand: left)
            side = int(spec.dir) if left_hand else -int(spec.dir)
        if highway:
            spacing = (LINK_LAMP_SPACING if spec.link else HIGHWAY_LAMP_SPACING)["na" if _na(region) else None]
        else:
            spacing = ((TOWN_POLE_SPACING if lamps else POLE_SPACING) if poles
                       else spacing_of.get(spec.cls, (HIGHWAY_LAMP_SPACING[None], False))[0])
        phase = _h01(fid, "pphase") * spacing
        L = _arclen(line)[-1]
        s = phase + spacing * np.arange(0, int((L - phase) // spacing) + 1)
        if highway and spec.link and not spec.urban:    # a rural ramp: partial interchange lighting, at its ends
            s = (np.array([PARTIAL_END_M, L - PARTIAL_END_M]) if L > 2 * PARTIAL_END_M + spacing / 2
                 else np.array([L / 2]))
        if not len(s):
            continue
        P, D = _at(line, s)
        run = []
        for k, (p, d) in enumerate(zip(P, D)):
            n = np.array([-d[1], d[0]]) * side
            q = p[:2] + n * (spec.width / 2 + (POLE_OFF_M if poles else LAMP_EDGE_M))
            inside = _owns(box, q[0], q[1])
            if on_bed(q):
                if len(run) > 1 and wires is not None:
                    wires.extend(_own_spans(run, box, bands, rows))
                run = []
                continue
            if not poles:                   # buried lines: lamp posts, their arms over the road
                if inside and drawn:
                    h = (HIGHWAY_LAMP_H["na" if _na(region) else None] if highway and not spec.link
                         else LAMP_H[G_LAMP])
                    group = G_LAMP
                    if country == "AU":
                        group, h = citylamps.for_australian_road(
                            spec.cls, highway=spec.cls in HIGHWAY_CLASSES, link=spec.link)
                    elif town and spec.cls in {"residential", "tertiary", "unclassified", "living_street"} and _h01(fid, "lantern") < .7 and kit_at(*q, p[2]):
                        group, h = "fr_lantern", 5.4
                    rows.append([group, round(float(q[0]), 2), round(float(q[1]), 2), round(float(p[2]), 2),
                                 round(_yaw(-n[0], -n[1]), 1), 1.0, h, 0.0])
                continue
            # the cross-arm (local x) across the road, the wires (local y) along it
            yaw = _yaw(n[0], n[1])
            pole_style = pole_at(fid, float(q[0]), float(q[1]), float(p[2]))
            pole = [pole_style.group, round(float(q[0]), 2), round(float(q[1]), 2), round(float(p[2]), 2),
                    round(yaw, 1), 1.0, pole_style.height, 0.0]
            if not clearance.clear(pole):
                if len(run) > 1 and wires is not None:
                    wires.extend(_own_spans(run, box, bands, rows))
                run = []
                continue
            lamp = ([G_POLELAMP, round(float(q[0]), 2), round(float(q[1]), 2),
                     round(float(p[2]) + POLE_LAMP_Z, 2), round(yaw, 1), 1.0, 1.1, 0.0]
                    if drawn and pole_lamp(spec.cls, k, region) else None)
            run.append((pole[1], pole[2], pole[3], pole[4], pole_style, lamp, (fid, side, k)))
            if inside:
                rows.append(pole)
                if lamp is not None:
                    rows.append(lamp)
        if len(run) > 1 and wires is not None:
            wires.extend(_own_spans(run, box, bands, rows))
    # Poles were checked before joining their wire runs; signs before selecting their relocated spot.
    rows = [r for r in rows if r[0] in (G_POLE, G_SIGNAL, G_SIGNAL_LEFT, G_STOP, G_YIELD) or clearance.clear(r)]
    if poleprofiles.kit_enabled(pole_profile):
        import regionalmarkers
        country_at=poleprofiles.country_selector(pole_profile,pole_frame)
        rows.extend(regionalmarkers.place(roads, box, country_at, lighting=lighting, bands=bands))
        import regionalstops
        rows=regionalstops.localize(rows,pole_profile,pole_frame,country_at)
        import regionaltraffic
        rows=regionaltraffic.localize(rows,country_at)
        rows.extend(regionaltraffic.place(roads,box,country_at))
        import euguardrails
        if euguardrails.enabled() and not defer_gore:
            import frgore
            rows.extend(frgore.place(pole_frame,roads,box,country_at,
                                    ground=sign_obstacles.ground if sign_obstacles is not None else None,decks=decks))
    if bed is not None:     # (nothing guessed on a track's bed: the junctions' signs, the regional kit's markers and
        # signs too; the poles were kept off it above, before their wires; Codex's review)
        rows = [r for r in rows if not on_bed((float(r[1]), float(r[2])))]
    # (the tile's own, at their mapped points: not moved off the clearance like a guessed one)
    rows += [list(r) for r in mapped_lamps if _owns(box, r[1], r[2])]
    rows = citylamps.localize(rows, poleprofiles.lamp_country_selector(pole_profile, pole_frame))
    lenses = lamp_lenses(rows)
    rows = [r[:8] if len(r) == 9 else r for r in rows]     # (a mapped lamp's colour: its lens's, not the row's)
    return under_decks(rows + lenses, list(decks), wires)


def off_rail_beds(rows, obstacles):
    """rows (props rows) but those on or by a track's bed (obstacles: railxing.rail_obstacles', CLEAR_OTHER_M more): the
    roadside rows placed after furniture.place (roads.build_tile's deferred gore markers and verge posts)."""
    rows = list(rows)
    if not obstacles or not rows:
        return rows
    import fast
    bed = fast.Others(list(obstacles))
    return [r for r in rows if bed.clear(np.array([float(r[1]), float(r[2])]), None, CLEAR_OTHER_M)]


def _support_row(p):
    """The props row of a run's pole (x, y, z, yaw, style): its pole's row as placed."""
    return [p[4].group, p[0], p[1], p[2], p[3], 1.0, p[4].height, 0.0]


def _own_spans(run, box, bands=None, rows=None):
    """The wires of the spans of a run of poles that start in the tile (each span drawn by one tile)."""
    out, context = [], []
    for a, b in zip(run[:-1], run[1:]):
        owned = _owns(box, a[0], a[1])
        if not owned and (bands is None or not _owns(box, b[0], b[1])):
            continue
        sa, sb = a[4], b[4]
        if (sa.wire_anchors, sa.wire_radius) != (sb.wire_anchors, sb.wire_radius):
            continue  # Different electrical layouts terminate here.
        pair = (a[6], b[6]) if bands is not None else None
        span = with_ends(wire_lines([a[:4], b[:4]], sa.wire_anchors, sa.wire_radius),
                         _support_row(a), _support_row(b), a[5] if len(a) > 5 else None, b[5] if len(b) > 5 else None, pair)
        if bands is not None:
            context.extend(span)
        if owned:
            out.extend(span)
    if bands is not None:
        bands.clear_wires(rows, out, context)
    return out
