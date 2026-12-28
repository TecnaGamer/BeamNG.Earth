"""Bulgaria's roadside signs that a road's own shape and its level crossings call for (signstream.py, country BG only; drawn
into the sign tile's "speeds" mesh, render-only, under the highwaySigns switch). Rules: Наредба № РД-02-21-1 от 23
ноември 2023 г. за сигнализация на пътищата с пътни знаци (ДВ 101/2023, in force 07.08.2024; it replaced Наредба № 18
от 2001) and the Закон за транслитерацията.

    С7      "Табела с направляваща стрелка": a white square with a red chevron, on the outside of a dangerous bend
            (чл. 201 (2): obligatory there; чл. 24 (1) 3: a radius of 200 m or less turning 30° or more; the other two
            tests, sight distance and a slowdown of more than 20 km/h, need data the map has not), each post 0.50 m
            past the edge line (чл. 201 (5) 1), the first and last where the straight edge lines meet that line (2),
            spaced Sa = L / round(L / Sc) by the radius (annex 23 в); on a two-way road two boards at a right angle
            on each post, one for each direction (annex 23 а). Lower edge 1.1-1.4 m above the road (чл. 19 (10)).
            Rural roads only (in a town the bends are junctions').
    А31-33  the countdown beacons before a rural level crossing.
Towns' Д11 / Д12 boards are townentry.py's, as every country's (Settings > World > Town signs: off means none).
Tile independence: every place comes from whole map lines; a tile keeps the posts in its box.
"""
import math
import re

import numpy as np

import dmath
import dnp
import exitsigns

COUNTRIES = {"BG"}
MATERIALS = ['bne_exit_white', 'bne_guide_red', 'bne_exit_metal']
WHITE, RED, METAL = range(3)

# С7
C7_CLASSES = {"trunk", "primary", "secondary", "tertiary", "unclassified"}
C7_MAX_R = 200.0            # m (чл. 24 (1) 3)
C7_MIN_TURN = math.radians(30.0)
C7_STEP_M = 5.0             # m between the points a bend is read at
C7_WINDOW_M = 20.0          # m over which a point's radius is read
C7_SIDE_M = 0.50            # m past the edge line to the boards' line
C7_SIZE_M = 0.60            # m, the board's side
C7_BOTTOM_M = 1.2           # m above the road (1.1-1.4)
C7_SC = ((30, 6), (40, 8), (50, 10), (60, 12), (70, 14), (80, 16), (90, 18), (100, 20), (200, 30), (300, 45), (400, 60),
         (500, 75), (600, 90))  # annex 23 в: R m -> Sc m, interpolated
# А31 / А32 / А33 (чл. 46, Приложение № 1)
RAIL_CLASSES = C7_CLASSES
RAIL_BEACONS = ((240.0, 3), (160.0, 2), (80.0, 1))  # (distance m before crossing, red stripe count: А31, А32, А33)
RAIL_W_M = 0.30
RAIL_H_M = 1.00
RAIL_BOTTOM_M = 1.5
RAIL_SIDE_M = 1.0
RAIL_HIT_M = 6.0            # max distance from a rail crossing point to a road polyline to treat as an intersection

# Закон за транслитерацията чл. 4, 5 (2) (final "ия" -> "ia"), 6 (България -> Bulgaria)
_LATIN = dict(zip("абвгдежзийклмнопрстуфхцчшщъьюя",
                  ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u",
                   "f", "h", "ts", "ch", "sh", "sht", "a", "y", "yu", "ya"]))
_LATIN.update({"ѝ": "i", "ё": "yo", "ы": "y", "э": "e"})      # (not in the Act's table: foreign names' letters)
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def _word(w):
    if w.lower() == "българия":
        return "BULGARIA" if w.isupper() and len(w) > 1 else "Bulgaria"
    low = w.lower()
    end_ia = low.endswith("ия")
    out = []
    for k, c in enumerate(w):
        lc = c.lower()
        if end_ia and k >= len(w) - 2:
            latin = "ia"[k - (len(w) - 2)]
        else:
            latin = _LATIN.get(lc, c if not ("Ѐ" <= c <= "ӿ") else "")
        if c != lc:                     # capital: Zh, or ZH inside an all-capital word
            upper_word = w.isupper() and len(w) > 1
            latin = latin.upper() if upper_word else latin[:1].upper() + latin[1:]
        out.append(latin)
    return "".join(out)


def translit(name):
    """name in Latin letters by the Закон за транслитерацията (other characters kept). Pure."""
    return _WORD.sub(lambda m: _word(m.group(0)), str(name or ""))


def cyrillic(name):
    return any("Ѐ" <= c <= "ӿ" for c in str(name or ""))


# --- С7 -----------------------------------------------------------------------------------------------------------

def sc_of(radius):
    """Annex 23 в's spacing Sc (m) of С7 boards on a bend of radius m (interpolated, held at the table's ends)."""
    rs, ss = zip(*C7_SC)
    return float(dnp.interp(radius, rs, ss))


def _resample(xy, step):
    seg = dnp.hypot(*np.diff(xy, axis=0).T)
    cum = np.r_[0.0, np.cumsum(seg)]
    if cum[-1] < 2 * step:
        return None, None
    s = np.arange(0.0, cum[-1] + 1e-9, step)
    return np.column_stack([dnp.interp(s, cum, xy[:, 0]), dnp.interp(s, cum, xy[:, 1])]), s


def bends(xy):
    """The dangerous bends of polyline xy (k, 2) (чл. 24 (1) 3): [(s0, s1, radius, turn sign)], arc lengths along it
    where the bend starts and ends, its mean radius (arc / turn), +1 left / -1 right along the line. Pure."""
    xy = np.asarray(xy, np.float64)[:, :2]
    p, s = _resample(xy, C7_STEP_M)
    if p is None:
        return []
    d = np.diff(p, axis=0)
    head = np.unwrap(dnp.arctan2(d[:, 1], d[:, 0]))
    w = max(1, int(round(C7_WINDOW_M / C7_STEP_M / 2)))
    k = np.arange(len(head))
    a, b = np.clip(k - w, 0, len(head) - 1), np.clip(k + w, 0, len(head) - 1)
    rate = (head[b] - head[a]) / np.maximum((b - a) * C7_STEP_M, 1e-9)       # rad / m
    sharp = np.abs(rate) >= 1.0 / C7_MAX_R
    out = []
    j = 0
    while j < len(head):
        if not sharp[j]:
            j += 1
            continue
        sign = 1 if rate[j] > 0 else -1
        e = j
        while e + 1 < len(head) and sharp[e + 1] and (rate[e + 1] > 0) == (sign > 0):
            e += 1
        turn = abs(head[e] - head[j]) + abs(rate[j]) * C7_STEP_M          # (the first step's own turn)
        length = (e - j + 1) * C7_STEP_M
        if turn >= C7_MIN_TURN:
            out.append((float(s[j]), float(s[min(e + 1, len(s) - 1)]), length / turn, sign))
        j = e + 1
    return out


def _at(xy, s):
    """(point, unit tangent) s m along polyline xy."""
    seg = dnp.hypot(*np.diff(xy, axis=0).T)
    cum = np.r_[0.0, np.cumsum(seg)]
    k = min(max(int(np.searchsorted(cum, s, side="right")) - 1, 0), len(seg) - 1)
    t = (xy[k + 1] - xy[k]) / max(float(seg[k]), 1e-9)
    return xy[k] + t * (s - cum[k]), t


def c7_posts(xy, width, oneway=False, direction=1):
    """The С7 posts of a road along polyline xy of carriageway width m: [(point (2,), [(face normal (2,), arrow +1
    right / -1 left as its driver sees it)], the bend's outside (2,))]. direction: a one-way road's travel along xy
    (+1 / -1). Pure."""
    xy = np.asarray(xy, np.float64)[:, :2]
    out = []
    for s0, s1, radius, sign in bends(xy):
        r_line = radius + width / 2 + C7_SIDE_M         # the boards' line round the outside of the bend
        # the straight edge line meets the boards' line this far into the bend (an angle, both ends)
        lead = dmath.acos(min(1.0, (radius + width / 2) / r_line)) * radius
        a, b = s0 + lead, s1 - lead
        if b <= a:
            a = b = (s0 + s1) / 2
        n = max(1, int(round((b - a) / sc_of(radius)))) if b > a else 0
        for m in range(n + 1):
            s = a + (b - a) * m / max(n, 1)
            p, t = _at(xy, s)
            left = np.array([-t[1], t[0]])
            outside = -sign * left                        # (a left bend's outside is on the right)
            q = p + outside * (width / 2 + C7_SIDE_M + 0.05)
            boards = []
            for travel in ((direction,) if oneway else (1, -1)):
                tt = t * travel
                face = -tt - outside                       # towards the traffic and the road: two at a right angle
                face /= dnp.norm(face)
                turn = sign * travel                       # +1: the road turns left for that traffic
                boards.append((face, -turn))
            out.append((q, boards, outside))
    return out


def _polyline_crossings(xy, rail_lines):
    """Sorted arc-length stations along road polyline xy where ground rail_lines intersect it, and total length."""
    seg = dnp.hypot(*np.diff(xy, axis=0).T)
    cum = np.r_[0.0, np.cumsum(seg)]
    rx0, ry0 = xy[:, 0].min(), xy[:, 1].min()
    rx1, ry1 = xy[:, 0].max(), xy[:, 1].max()
    da = np.diff(xy, axis=0)
    stations = []
    for rxy in rail_lines:
        rxy = np.asarray(rxy, np.float64)[:, :2]
        if len(rxy) < 2:
            continue
        if (rxy[:, 0].max() < rx0 - 1e-6 or rxy[:, 0].min() > rx1 + 1e-6
                or rxy[:, 1].max() < ry0 - 1e-6 or rxy[:, 1].min() > ry1 + 1e-6):
            continue
        db = np.diff(rxy, axis=0)
        dcx = rxy[:-1, 0][None, :] - xy[:-1, 0][:, None]
        dcy = rxy[:-1, 1][None, :] - xy[:-1, 1][:, None]
        denom = da[:, 0:1] * db[None, :, 1] - da[:, 1:2] * db[None, :, 0]
        ok = np.abs(denom) > 1e-9
        if not ok.any():
            continue
        safe = np.where(ok, denom, 1.0)
        t = (dcx * db[None, :, 1] - dcy * db[None, :, 0]) / safe
        u = (dcx * da[:, 1:2] - dcy * da[:, 0:1]) / safe
        hit = ok & (t >= -1e-9) & (t <= 1.0 + 1e-9) & (u >= -1e-9) & (u <= 1.0 + 1e-9)
        if not hit.any():
            continue
        ii, _jj = np.nonzero(hit)
        tc = np.clip(t[hit], 0.0, 1.0)
        stations.extend((cum[ii] + tc * seg[ii]).tolist())
    stations.sort()
    return stations, float(cum[-1])


def _crossing_clusters(stations, gap=25.0):
    """Group sorted crossing stations within gap m into [(first_s, last_s)]."""
    if not stations:
        return []
    clusters = [[stations[0], stations[0]]]
    for s in stations[1:]:
        if s - clusters[-1][1] <= gap:
            clusters[-1][1] = s
        else:
            clusters.append([s, s])
    return [(a, b) for a, b in clusters]


def rail_crossings(frame, box, context):
    """Ground rail polylines [xy (k, 2) ENU] within NEAR_M of box, or [] if none."""
    import mapcells
    import railways
    x0, y0, x1, y1 = box
    la, lo, _ = frame.enu_to_geodetic(np.array([x0 - NEAR_M, x1 + NEAR_M]), np.array([y0 - NEAR_M, y1 + NEAR_M]), 0.0)
    cells = []
    for key in mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max())):
        feats = context.cell(key)
        if feats is not None and len(feats):
            cells.append(feats)
    if not cells:
        return []
    try:
        parts = railways.parts(frame, cells, box, reach=NEAR_M)
    except Exception:
        return []
    return [np.asarray(xy, np.float64)[:, :2] for _fid, _cls, kind, xy in parts if kind == "ground" and len(xy) >= 2]


def rail_beacons(roads_xy, rail_lines, urban=None, frame=None):
    """А31 / А32 / А33 countdown beacons at 240 / 160 / 80 m before ground rail crossings on rural roads:
    [(point (2,), face_dir (2,), stripes, side)] where side is +1 right verge, -1 left verge."""
    rail_lines = list(rail_lines) if rail_lines is not None else []
    if not rail_lines:
        return []
    out = []
    for _fid, sp, xy in roads_xy:
        if sp is None or sp.kind != "paved" or getattr(sp, "link", False) or sp.urban or sp.cls not in RAIL_CLASSES:
            continue
        xy = np.asarray(xy, np.float64)[:, :2]
        if len(xy) < 2:
            continue
        stations, total = _polyline_crossings(xy, rail_lines)
        if not stations or total <= 0.0:
            continue
        if sp.oneway:
            d = int(getattr(sp, "dir", 0) or 0)
            dirs = (-1,) if d < 0 else (1,)
        else:
            dirs = (1, -1)
        for s_first, s_last in _crossing_clusters(stations):
            for direction in dirs:
                s_x = s_first if direction > 0 else s_last
                for dist_m, stripes in RAIL_BEACONS:
                    s = s_x - direction * dist_m
                    if not (0.0 < s < total):
                        continue
                    p, t_line = _at(xy, s)
                    t = t_line * direction
                    if urban is not None and frame is not None:
                        la, lo, _ = frame.enu_to_geodetic(np.array([p[0]]), np.array([p[1]]), np.zeros(1))
                        if bool(np.asarray(urban(la, lo), bool).ravel()[0]):
                            continue
                    right = np.array([t[1], -t[0]])
                    face = -t
                    for side in (1, -1):
                        q = p + right * (side * (sp.width / 2.0 + RAIL_SIDE_M))
                        out.append((q, face, stripes, side))
    return out


# --- meshes -------------------------------------------------------------------------------------------------------

class Mesh(exitsigns.Mesh):
    def place(self, centre, face):
        """The next shape's frame: centre (3,) its ground point, face (2,) its front's normal (towards the viewer)."""
        face = np.asarray(face, float)
        self.centre = np.asarray(centre, float)
        self.face = np.r_[face, 0.0]
        self.right = np.array([-face[1], face[0], 0.0])     # the viewer's right

    def c7(self, point, boards, outside, ground_z, road_z):
        """A post's С7 boards: two hinged at the post, opening away from the road (annex 23 а), or one on it."""
        s = C7_SIZE_M
        bottom = max(ground_z, road_z) + C7_BOTTOM_M - ground_z
        self.place(np.r_[point, ground_z], boards[0][0])
        self.box((-0.03, -0.03, -0.3), (0.03, 0.03, bottom + s - 0.05), METAL)
        for face, arrow in boards:
            self.place(np.r_[point, ground_z], face)
            self.centre = self.centre + self.face * 0.035
            off = 0.0 if len(boards) == 1 else math.copysign(s / 2, float(dnp.dot(self.right[:2], outside)) or 1.0)
            self.quad([(-0.005, off + s / 2, bottom), (-0.005, off - s / 2, bottom), (-0.005, off - s / 2, bottom + s),
                       (-0.005, off + s / 2, bottom + s)], METAL)                     # (the back)
            self.rectangle(s, bottom, s, 0.0, WHITE, offset=off)
            z = bottom + s / 2
            # the chevron: tip at the side the road turns to (annex 21's drawing)
            pts = np.array([(-0.40, 0.5), (-0.10, 0.5), (0.45, 0.0), (0.15, 0.0), (-0.10, -0.5), (-0.40, -0.5)]) * s
            pts[:, 0] *= arrow
            pts[:, 0] += off
            up = [pts[0], pts[1], pts[2], pts[3]]
            down = [pts[3], pts[2], pts[4], pts[5]]
            for quad in (up, down):
                q = [(0.002, float(y), z + float(v)) for y, v in quad]
                # counter-clockwise from the front whichever way the arrow points
                (ay, az), (by, bz), (cy, cz) = (q[0][1:], q[1][1:], q[2][1:])
                if (by - ay) * (cz - az) - (bz - az) * (cy - ay) < 0:
                    q = q[::-1]
                self.quad(q, RED)

    def beacon(self, point, face_dir, stripes, side, g_road, g_post):
        """An А31 / А32 / А33 railway level-crossing countdown beacon: metal post, white panel and 3 / 2 / 1 red
        diagonal stripes sloping downward toward the carriageway (side +1 right verge, -1 left verge)."""
        w, h = RAIL_W_M, RAIL_H_M
        bottom = max(g_post, g_road) + RAIL_BOTTOM_M - g_post
        face = np.asarray(face_dir, float)
        n = float(dnp.norm(face))
        if n > 0.0:
            face = face / n
        self.place(np.r_[point, g_post], face)
        self.box((-0.06, -0.03, -0.3), (0.0, 0.03, bottom + h - 0.05), METAL)
        # Metal backing + edges (0.00 to 0.01 m), white front at 0.01 m, red stripes 2 mm proud at 0.012 m.
        self.quad([(0.0, w / 2, bottom), (0.0, -w / 2, bottom),
                   (0.0, -w / 2, bottom + h), (0.0, w / 2, bottom + h)], METAL)
        self.quad([(0.01, w / 2, bottom), (0.0, w / 2, bottom),
                   (0.0, w / 2, bottom + h), (0.01, w / 2, bottom + h)], METAL)
        self.quad([(0.0, -w / 2, bottom), (0.01, -w / 2, bottom),
                   (0.01, -w / 2, bottom + h), (0.0, -w / 2, bottom + h)], METAL)
        self.quad([(0.0, -w / 2, bottom), (0.0, w / 2, bottom),
                   (0.01, w / 2, bottom), (0.01, -w / 2, bottom)], METAL)
        self.quad([(0.0, -w / 2, bottom + h), (0.01, -w / 2, bottom + h),
                   (0.01, w / 2, bottom + h), (0.0, w / 2, bottom + h)], METAL)
        self.rectangle(w, bottom, h, 0.01, WHITE)
        rise, band_h, step_z = 0.24, 0.10, 0.22
        sgn = 1.0 if side >= 0 else -1.0
        for i in range(stripes):
            zc = bottom + h / 2.0 + (i - (stripes - 1) / 2.0) * step_z
            zl = zc - sgn * rise / 2.0
            zr = zc + sgn * rise / 2.0
            self.quad([(0.012, -w / 2, zl - band_h / 2.0), (0.012, w / 2, zr - band_h / 2.0),
                       (0.012, w / 2, zr + band_h / 2.0), (0.012, -w / 2, zl + band_h / 2.0)], RED)

    def result(self):
        if not self.t:
            return None
        return np.asarray(self.p), np.asarray(self.t), np.asarray(self.uv), list(MATERIALS), np.asarray(self.mi)


# --- a tile -------------------------------------------------------------------------------------------------------

def _ground(frame, elev, xy):
    la, lo, _ = frame.enu_to_geodetic(np.array([xy[0]]), np.array([xy[1]]), np.zeros(1))
    return float(np.asarray(frame.geodetic_to_enu(la, lo, np.asarray(elev(la, lo), np.float64))[2]).ravel()[0])


def bend_posts(roads_xy):
    """The С7 posts [(point, boards, outside)] (c7_posts') of roads_xy [(fid, spec, xy (k, 2) ENU)]."""
    posts = []
    for _fid, sp, xy in roads_xy:
        if sp is None or sp.kind != "paved" or getattr(sp, "link", False) or len(xy) < 2:
            continue
        if sp.cls in C7_CLASSES and not sp.urban:
            posts.extend(c7_posts(xy, sp.width, sp.oneway, (int(sp.dir) or 1) if sp.oneway else 1))
    return posts


NEAR_M = 400.0              # m round a tile whose roads are read (a bend's whole run)


def roads_near(frame, box, context, left_hand=False):
    """[(fid, spec, xy (k, 2) ENU)] of the ground roads within NEAR_M of box, each map line once (whole in every cell
    it crosses)."""
    import mapcells
    import mapgeom
    import roads
    import signroads
    x0, y0, x1, y1 = box
    la, lo, _ = frame.enu_to_geodetic(np.array([x0 - NEAR_M, x1 + NEAR_M]), np.array([y0 - NEAR_M, y1 + NEAR_M]), 0.0)
    out, seen = [], set()
    for key in mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max())):
        feats = context.cell(key)
        if feats is None or not len(feats):
            continue
        specs = signroads.cell_specs(feats, context.urban, context.widths, left_hand)
        for i, sp in enumerate(specs):
            fid = signroads.feature_id(feats, i)
            if sp is None or fid in seen:
                continue
            seen.add(fid)
            for ring in roads.ground_parts(feats, i):
                if len(ring) >= 2:
                    e, n = mapgeom.enu_xy(feats, frame, ring)
                    out.append((fid, sp, np.column_stack([e, n])))
    return out


def merge(a, b):
    """Two signstream meshes (p, t, uv, materials, mi) as one (None: absent), materials by name."""
    if a is None or b is None:
        return a if b is None else b
    pa, ta, ua, ma, ia = a
    pb, tb, ub, mb, ib = b
    mats = list(ma) + [m for m in mb if m not in ma]
    remap = np.array([mats.index(m) for m in mb], np.int64)
    return (np.vstack([pa, pb]), np.vstack([np.asarray(ta), np.asarray(tb) + len(pa)]), np.vstack([ua, ub]), mats,
            np.r_[np.asarray(ia, np.int64), remap[np.asarray(ib, np.int64)]])


def build_tile(frame, box, elev, roads_xy, urban, decks=(), rail_lines=(), country_at=None):
    """The mesh (signstream's) of the С7 posts and А31–А33 beacons standing in box (x0, y0, x1, y1),
    or None. country_at(lat, lon): the territory at a point (navgraph.border_country; None: unknown): a sign standing
    in another country is left out, a tile whose anchor is Bulgarian reaching over the border into Romania, Serbia,
    North Macedonia, Greece or Turkey (review of PR #1509); None (no border data there) keeps it."""
    x0, y0, x1, y1 = box
    posts = bend_posts(roads_xy)
    beacons = rail_beacons(roads_xy, rail_lines, urban=urban, frame=frame) if rail_lines else []
    mesh = Mesh((float(x0), float(y0), 0.0))

    def here(q):
        if country_at is None:
            return True
        la, lo, _ = frame.enu_to_geodetic(np.array([float(q[0])]), np.array([float(q[1])]), np.zeros(1))
        c = country_at(float(np.asarray(la).ravel()[0]), float(np.asarray(lo).ravel()[0]))
        return c is None or str(c).upper() in COUNTRIES

    def inside(q):
        return x0 <= q[0] < x1 and y0 <= q[1] < y1 and not exitsigns._on_deck(q, decks, 1.5) and here(q)
    for q, boards, outside in posts:
        if inside(q):
            g = _ground(frame, elev, q)
            mesh.c7(q, boards, outside, g, g)
    for point, face_dir, stripes, side in beacons:
        if inside(point):
            g = _ground(frame, elev, point)
            mesh.beacon(point, face_dir, stripes, side, g, g)
    return mesh.result()
