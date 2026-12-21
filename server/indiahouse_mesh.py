"""Footprint-fitted Indian house models: RCC frame, painted walls, flat roof with parapet, mumty and tank.

Real geometry on the shared native tile/LOD path (like francehouse_mesh, whose face/panel/box helpers it reuses).
spec.in_house (server/indiahouses.py) holds every decision; nothing here draws a random number.
"""
import math

import numpy as np
import dmath
import dnp

from francehouse_mesh import face, panel, box, model_box

TANK_R, TANK_H = .55, 1.22          # the black water tank (a 1 kL Sintex-style one: ~1.1 m across)
MUMTY = (1.5, 1.35, 2.4)            # the stair headroom's half length (along the box's long axis), half width, height
_CIRCLES = {}
# metres per texture repeat (the photo textures' real-world size; tools/build_india_houses.py docstring)
UV_M = {"plaster": 2.5, "cement": 2.5, "brick": 1.4, "shutter": 1.17, "terrace": 3.0,
        "tiles": .9, "stone": 1.5, "wood": 1.2}


def _circle(n):
    if n not in _CIRCLES:
        _CIRCLES[n] = tuple((float(dmath.cos(2 * math.pi * k / n)), float(dmath.sin(2 * math.pi * k / n)))
                            for k in range(n))
    return _CIRCLES[n]


def _quad_uv(m, a, d, out, s0, s1, z0, z1, mat, offset, uv):
    """A wall quad with its own four uvs (the door's panels)."""
    ax, ay, dx, dy, ox, oy = float(a[0]), float(a[1]), float(d[0]), float(d[1]), float(out[0]), float(out[1])
    p = ax + dx * s0 + ox * offset, ay + dy * s0 + oy * offset
    q = ax + dx * s1 + ox * offset, ay + dy * s1 + oy * offset
    face(m, [(p[0], p[1], z0), (q[0], q[1], z0), (q[0], q[1], z1), (p[0], p[1], z1)], mat, (ox, oy, 0.), uv)


def _frustum(m, cx, cy, z0, z1, r0, r1, n, mat, v0, v1):
    """The side of a round tank's body between two rings (outward faces), v from v0 to v1 up the texture."""
    ring = _circle(n)
    for k in range(n):
        (c0, s0), (c1, s1) = ring[k], ring[(k + 1) % n]
        pts = [(cx + c0 * r0, cy + s0 * r0, z0), (cx + c1 * r0, cy + s1 * r0, z0),
               (cx + c1 * r1, cy + s1 * r1, z1), (cx + c0 * r1, cy + s0 * r1, z1)]
        face(m, pts, mat, (c0 + c1, s0 + s1, (r0 - r1) / max(z1 - z0, .01) * 2),
             [(k / n, v0), ((k + 1) / n, v0), ((k + 1) / n, v1), (k / n, v1)])


def _disc(m, cx, cy, z, r, n, mat):
    ring = _circle(n)
    m.poly([(cx + c * r, cy + s * r, z) for c, s in ring], [(.5 + c * .4, .5 + s * .4) for c, s in ring], mat)


def tank(m, x, y, z, mats, st, lite):
    """A black ribbed round water tank standing at z: ribbed body, shoulder, neck, manhole lid."""
    mat = mats[st["tank_look"]]
    n = 8 if lite else 14
    r, h = TANK_R, TANK_H
    _frustum(m, x, y, z, z + .96, r, r, n, mat, 0., .96 / h)
    _frustum(m, x, y, z + .96, z + 1.10, r, .30, n, mat, .96 / h, 1.10 / h)
    _frustum(m, x, y, z + 1.10, z + 1.16, .30, .22, n, mat, 1.10 / h, 1.16 / h)
    _disc(m, x, y, z + 1.16, .22, n, mat)
    if lite:
        return
    _frustum(m, x, y, z + 1.16, z + 1.22, .17, .17, n, mat, 0., .05)
    _disc(m, x, y, z + 1.22, .17, n, mat)
    for zb in (.32, .66):               # raised bands: the rib rings
        _frustum(m, x, y, z + zb, z + zb + .07, r + .025, r + .025, n, mat, 0., .06)
        ring = _circle(n)
        for k in range(n):
            (c0, s0), (c1, s1) = ring[k], ring[(k + 1) % n]
            face(m, [(x + c0 * r, y + s0 * r, z + zb + .07), (x + c1 * r, y + s1 * r, z + zb + .07),
                     (x + c1 * (r + .025), y + s1 * (r + .025), z + zb + .07),
                     (x + c0 * (r + .025), y + s0 * (r + .025), z + zb + .07)], mat, (0., 0., 1.))


def ledge(m, a, d, out, s0, s1, z0, z1, depth, mat):
    """A projecting slab drawn as its three visible faces (front, top, underside): no ends."""
    panel(m, a, d, out, s0, s1, z0, z1, mat, depth)
    for z, up in ((z0, -1.),):          # (the underside is what the street sees; the top is left out)
        ax, ay, dx, dy, ox, oy = float(a[0]), float(a[1]), float(d[0]), float(d[1]), float(out[0]), float(out[1])
        pts = [(ax + dx * s0, ay + dy * s0, z), (ax + dx * s1, ay + dy * s1, z),
               (ax + dx * s1 + ox * depth, ay + dy * s1 + oy * depth, z), (ax + dx * s0 + ox * depth, ay + dy * s0 + oy * depth, z)]
        face(m, pts, mat, (0., 0., up), [(s0 / 2.4, 0.), (s1 / 2.4, 0.), (s1 / 2.4, depth / 2.4), (s0 / 2.4, depth / 2.4)])


def _wallpoly(m, a, d, out, pts, mat, offset, tile=2.4):
    """A convex quad in the wall's plane from (s, z) corners."""
    ax, ay, dx, dy, ox, oy = float(a[0]), float(a[1]), float(d[0]), float(d[1]), float(out[0]), float(out[1])
    face(m, [(ax + dx * s + ox * offset, ay + dy * s + oy * offset, z) for s, z in pts], mat, (ox, oy, 0.),
         [(s / tile, z / tile) for s, z in pts])


def arch_head(m, a, d, out, s, ztop, w, st, mats):
    """A segmental arch for the window's head: wall-coloured spandrels hide the glass's top corners, a trim rim
    follows the curve (3 segments a side)."""
    rise = min(.32, w * .24)
    zs, wall, trim = ztop - rise, mats[st["wall"]], mats[st["trim"]]
    n = 3

    def zz(t):
        return zs + rise * (1. - dnp.sq(2. * t - 1.))
    for k in range(2 * n):
        t0, t1 = k / (2. * n), (k + 1) / (2. * n)
        s0, s1 = s - w / 2 + w * t0, s - w / 2 + w * t1
        pts = [(s0, zz(t0)), (s1, zz(t1)), (s1, ztop), (s0, ztop)]
        pts = [q for j, q in enumerate(pts) if j == 0 or abs(q[1] - pts[j - 1][1]) > 1e-6 or abs(q[0] - pts[j - 1][0]) > 1e-6]
        if abs(pts[-1][1] - pts[0][1]) < 1e-6 and abs(pts[-1][0] - pts[0][0]) < 1e-6:
            pts.pop()
        if len(pts) >= 3:
            _wallpoly(m, a, d, out, pts, wall, .095, UV_M[st["kind"]])
        _wallpoly(m, a, d, out, [(s0, zz(t0) - .06), (s1, zz(t1) - .06), (s1, zz(t1)), (s0, zz(t0))], trim, .105)


def window(m, a, d, out, s, z0, w, h, st, mats, lite, front=2, arch=False):
    """A window: dark glass in a frame, an Indian MS grill standing proud of it (thin outer flats, thin vertical bars
    about 12 cm apart, one or two horizontal flats; each one a front-facing strip), a chhajja slab over it.
    front: 2 the street wall (all of it), 1 a side wall, 0 the back (glass, a few bars, the slab: the vertex budget)."""
    glass = mats[st["glass"]]
    back = front == 0
    front = front == 2
    if lite:
        panel(m, a, d, out, s - w / 2, s + w / 2, z0, z0 + h, glass, .04)
        return
    frame, grill = mats[st["frame"]], mats[st["grill"]]
    if front:
        panel(m, a, d, out, s - w / 2 - .04, s + w / 2 + .04, z0 - .04, z0 + h + .04, frame, .03)
    panel(m, a, d, out, s - w / 2, s + w / 2, z0, z0 + h, glass, .045)
    if st["grills"] and back:
        for k in (1, 2):
            t = s - w / 2 + w * k / 3
            panel(m, a, d, out, t - .01, t + .01, z0, z0 + h, grill, .08)
    elif st["grills"]:
        inner = .035 if front else 0.                           # (the side strips own the corners)
        for zf in (z0, z0 + h - .035):                          # the steel outer frame, flush with the opening
            panel(m, a, d, out, s - w / 2 + inner, s + w / 2 - inner, zf, zf + .035, grill, .07)
        if front:
            for sf in (s - w / 2, s + w / 2 - .035):
                panel(m, a, d, out, sf, sf + .035, z0, z0 + h, grill, .07)
        bars = max(3, int(round(w / (.135 if front else .3))))
        for k in range(1, bars):
            t = s - w / 2 + w * k / bars
            panel(m, a, d, out, t - .007, t + .007, z0, z0 + h, grill, .08)
        for zr in ((z0 + h / 3, z0 + 2 * h / 3) if front else (z0 + h * .55,)):
            panel(m, a, d, out, s - w / 2, s + w / 2, zr - .013, zr + .013, grill, .085)
    if front:
        panel(m, a, d, out, s - w / 2 - .07, s + w / 2 + .07, z0 - .09, z0 - .03, mats[st["concrete"]], .10)
    if arch:
        arch_head(m, a, d, out, s, z0 + h, w, st, mats)
    if st["chhajja"]:
        ledge(m, a, d, out, s - w / 2 - .22, s + w / 2 + .22, z0 + h + .07, z0 + h + .13, .48, mats[st["concrete"]])
    else:           # (modern: slim projecting frames instead of the slab)
        accent = mats[st.get("accent") or st["trim"]]
        ledge(m, a, d, out, s - w / 2 - .06, s + w / 2 + .06, z0 + h + .04, z0 + h + .10, .16, accent)
        if front:
            ledge(m, a, d, out, s - w / 2 - .06, s + w / 2 + .06, z0 - .10, z0 - .04, .16, accent)
            panel(m, a, d, out, s - w / 2 - .06, s - w / 2, z0 - .04, z0 + h + .04, accent, .15)
            panel(m, a, d, out, s + w / 2, s + w / 2 + .06, z0 - .04, z0 + h + .04, accent, .15)


def clear_of_door(s, door_s, w):
    """The window at s keeps 0.9 m of wall between its opening and the door's (door 1.12 m wide with its frame)."""
    return abs(s - door_s) >= .56 + .9 + w / 2


def balcony(m, a, d, out, length, level, st, mats, lite):
    """A cantilever slab with a steel grill rail on the front, over the middle of the wall."""
    width = min(3.6, length - 1.6)
    if width < 1.6:
        return
    c, depth = a + d * length / 2, 1.1
    slab = mats[st["trim"]]
    box(m, c + out * depth / 2, d, width / 2, depth / 2, level - .17, level + .02, slab)
    grill = mats[st["grill"]]
    if st.get("family") == "modern":                    # a glass rail (sides and front) between steel posts
        glass = mats[st["glass"]]
        panel(m, c - d * width / 2, d, out, 0, width, level + .06, level + 1.0, glass, depth - .03)
        box(m, c + out * (depth - .03), d, width / 2, .02, level + 1.0, level + 1.05, grill)
        for sign in (-1, 1):
            panel(m, c + d * sign * (width / 2 - .03), out, d * sign, 0, depth, level + .06, level + 1.0, glass, 0.)
        return
    box(m, c + out * (depth - .03), d, width / 2, .03, level + .96, level + 1.01, grill)
    for sign in (-1, 1):
        box(m, c + d * sign * (width / 2 - .03) + out * depth / 2, out, depth / 2, .03, level + .96, level + 1.01, grill)
    if lite:
        return
    bars = max(4, int(width / .2))
    for k in range(bars + 1):
        t = -width / 2 + width * k / bars
        panel(m, c + d * t, d, out, -.008, .008, level + .02, level + .96, grill, depth - .03)
    for sign in (-1, 1):
        side = max(2, int(depth / .3))
        for k in range(1, side):
            panel(m, c + d * sign * (width / 2 - .03), out, d * sign, depth * k / side - .008, depth * k / side + .008,
                  level + .02, level + .96, grill, 0.)
    panel(m, c - d * width / 2, d, out, 0, width, level + .40, level + .43, grill, depth - .015)
    if st.get("balcony_box"):                           # a coloured box frame round the balcony
        top = level + 2.55
        for sign in (-1, 1):
            box(m, c + d * sign * (width / 2 + .02) + out * (depth - .06), d, .07, .07, level + .02, top, slab)
        box(m, c + out * (depth - .06), d, width / 2 + .09, .07, top - .02, top + .12, slab)


def shutters(m, a, d, out, length, z0, gh, st, mats, lite):
    """A shop's ground floor (gh high): two or three bays between RCC piers, each a rolling shutter, now and then a
    glass showroom bay, a painted fascia band over them and a slab over that."""
    usable = length - .8
    nb = max(1, min(3, int(round(usable / 3.0))))
    bay = usable / nb
    if bay < 1.4:
        return
    shutter, trim, concrete = mats[st["shutter"]], mats[st["trim"]], mats[st["concrete"]]
    hg, pick = st.get("shop_glass", (1., 0.))
    glass_bay = int(pick * nb) % nb if nb >= 2 and hg < .25 else None
    z2 = z0 + gh - .15
    z1 = min(z0 + 2.5, z2 - .25)                    # (the fascia stays above the shutters on a low storey)
    for k in range(nb):
        s = .4 + bay * (k + .5)
        half = bay / 2 - .15
        if k == glass_bay:
            panel(m, a, d, out, s - half, s + half, z0 + .1, z1, mats[st["glass"]], .05)
            if not lite:
                panel(m, a, d, out, s - half - .04, s + half + .04, z1 - .05, z1 + .03, mats[st["frame"]], .055)
                panel(m, a, d, out, s - half - .04, s + half + .04, z0 + .06, z0 + .14, mats[st["frame"]], .055)
                panel(m, a, d, out, s - .02, s + .02, z0 + .1, z1, mats[st["frame"]], .06)
        else:
            panel(m, a, d, out, s - half, s + half, z0 + .04, z1, shutter, .05, tile=UV_M["shutter"])
    panel(m, a, d, out, .25, length - .25, z1, z2, mats[st.get("fascia", st["trim"])], .05)
    if lite:
        return
    for k in range(nb + 1):
        s = .4 + bay * k
        panel(m, a, d, out, s - .15, s + .15, z0, z2, trim, .06)
    box(m, a + d * length / 2 + out * .3, d, length / 2 - .2, .3, z2, z2 + .08, concrete)
    box(m, a + d * length / 2 + out * .06, d, length / 2 - .3, .06, z0 - .02, z0 + .03, concrete)


def door(m, a, d, out, s, z0, st, mats, lite):
    """The front door: frame, panelled leaf, one step and (high detail) a chhajja over it."""
    leaf = mats[st["door"]]
    uv = [(0., 0.), (1., 0.), (1., 1.), (0., 1.)]
    if lite:
        _quad_uv(m, a, d, out, s - .46, s + .46, z0, z0 + 2.1, leaf, .05, uv)
        return
    panel(m, a, d, out, s - .56, s + .56, z0, z0 + 2.2, mats[st["frame"]], .04)
    _quad_uv(m, a, d, out, s - .46, s + .46, z0, z0 + 2.1, leaf, .055, uv)
    box(m, a + d * s + out * .35, d, .75, .35, z0 - .22, z0 - .02, mats[st["plinth"]])
    box(m, a + d * s + out * .42, d, .75, .42, z0 + 2.27, z0 + 2.33, mats[st["concrete"]])


def mumty(m, st, ring, top, mats, lite):
    """Stair headroom: a plastered box with a door on the roof side and a slab cap. Returns its (x, y, z_top)."""
    c, u, hl, hw = model_box(ring)
    su, sv = st["mumty"]
    hx, hy, hz = MUMTY
    v = np.array([-u[1], u[0]])
    off_u, off_v = hl - .85 - hx, hw - .85 - hy
    ctr = c + u * su * max(off_u, 0.) + v * sv * max(off_v, 0.)
    box(m, ctr, u, hx, hy, top, top + hz, mats[st["wall"]])
    box(m, ctr, u, hx + .12, hy + .12, top + hz, top + hz + .1, mats[st["trim"]])
    n, t, half = (-u * su, v, hy) if st["mumty_door"] > 0 else (-v * sv, u, hx)
    face_c = ctr + n * (hx if st["mumty_door"] > 0 else hy)
    panel(m, face_c, t, n, -.45, .45, top, top + 2.0, mats[st["door"]], .02)
    if not lite:
        panel(m, face_c, t, n, -.53, .53, top, top + 2.08, mats[st["frame"]], .012)
        box(m, face_c + n * .25, t, .65, .25, top + 2.12, top + 2.18, mats[st["concrete"]])
    return float(ctr[0]), float(ctr[1]), top + hz + .1


def stand(m, st, x, y, z, mats, lite):
    """A steel-angle stand 1 m high with a deck for the tank (the roof's corner without a mumty)."""
    steel = mats[st["steel"]]
    for sx in (-1, 1):
        for sy in (-1, 1):
            box(m, (x + sx * .62, y + sy * .62), (1., 0.), .035, .035, z, z + 1.0, steel)
    box(m, (x, y), (1., 0.), .72, .72, z + 1.0, z + 1.05, steel)
    if not lite:
        for sx in (-1, 1):
            box(m, (x + sx * .62, y), (0., 1.), .62, .02, z + .35, z + .38, steel)
            box(m, (x, y + sx * .62), (1., 0.), .62, .02, z + .35, z + .38, steel)


def stubs(m, ring, top, mats, st):
    """Rebar stubs: short column ends and bare rods at the roof's corners (the unfinished next floor)."""
    n = len(ring)
    if n > 8:
        return
    rust, concrete = mats[st["rust"]], mats[st["concrete"]]
    for i in range(n):
        prev, p, nxt = ring[i - 1], ring[i], ring[(i + 1) % n]
        e0, e1 = p - prev, nxt - p
        l0, l1 = float(dnp.norm(e0)), float(dnp.norm(e1))
        if l0 < 1.5 or l1 < 1.5:
            continue
        # inward bisector of the corner (counter-clockwise ring: the inside is on the left of each edge)
        i0, i1 = np.array([-e0[1], e0[0]]) / l0, np.array([-e1[1], e1[0]]) / l1
        bis = i0 + i1
        norm = float(dnp.norm(bis))
        if norm < .3:
            continue
        q = p + bis / norm * .75
        box(m, q, (1., 0.), .115, .115, top, top + .45, concrete)
        for dx, dy in ((-.07, -.07), (.07, .07)):
            box(m, (q[0] + dx, q[1] + dy), (1., 0.), .009, .009, top + .4, top + 1.6, rust)


def front_decor(m, a, d, out, length, door_s, lv, ground, top, par, floors, n, st, mats):
    """The front wall's family dressing (hi only): decorated: glazed tiles and pilasters; kothi: stone dado,
    pilasters, portico and a projecting bay; modern: a dark accent band, one louvred bay, a wood-clad pier."""
    fam, trim = st["family"], mats[st["trim"]]
    shop = st["shop"]
    clear = lambda s0, s1: shop or s1 <= door_s - .65 or s0 >= door_s + .65
    if fam == "decorated":
        tiles = mats[st["tiles"]]
        if st["tiles_mode"] == "piers" and n >= 2:
            for f in range(1 if shop else 0, min(floors, 2)):         # (a panel a storey, between the slab beams)
                z0 = ground + .2 if f == 0 else lv(f) + .13
                z1 = lv(f + 1) - .20
                if z1 - z0 < .5:
                    continue
                for j in range(1, n):
                    s = length * j / n
                    panel(m, a, d, out, s - .28, s + .28, z0, z1, tiles, .03, tile=UV_M["tiles"])
        else:
            for f in range(min(floors, 2)):
                if f == 0 and shop:
                    continue
                z = lv(f)
                for s0, s1 in ((.3, door_s - .65), (door_s + .65, length - .3)) if f == 0 and not shop else ((.3, length - .3),):
                    if s1 - s0 > .4:
                        panel(m, a, d, out, s0, s1, z + .2 if f == 0 else z + .16, z + .84, tiles, .03, tile=UV_M["tiles"])
    if fam == "kothi":
        stone = mats[st["stone"]]
        for s0, s1 in ((0., door_s - .6), (door_s + .6, length)):
            if s1 > s0:
                panel(m, a, d, out, s0, s1, ground + .18, ground + 1.0, stone, .022, tile=UV_M["stone"])
    if st["pilasters"]:
        for s in (.17, length - .17):
            box(m, a + d * s + out * .05, d, .17, .10, ground, top + par, trim)
    if fam == "kothi" and length >= 7.:
        lvl = lv(1)
        half, depth = 2.0, 2.0
        c = a + d * door_s
        box(m, c + out * depth / 2, d, half + .15, depth / 2 + .1, lvl - .24, lvl + .02, trim)
        for sg in (-1, 1):
            q = c + d * sg * (half - .2) + out * (depth - .25)
            _frustum(m, float(q[0]), float(q[1]), ground, lvl - .24, .17, .17, 8, trim, 0., 2.)
            box(m, q, d, .26, .26, ground, ground + .22, trim)
        rail = c + out * (depth - .05)
        box(m, rail, d, half + .1, .05, lvl + .9, lvl + .98, trim)
        bars = int((2 * half) / .22)
        for k in range(bars + 1):
            panel(m, c - d * half, d, out, 2 * half * k / bars - .035, 2 * half * k / bars + .035, lvl + .02, lvl + .9, trim,
                  depth - .05)
        for sg in (-1, 1):
            box(m, c + d * sg * (half + .05) + out * depth / 2, out, depth / 2, .05, lvl + .9, lvl + .98, trim)
        sb = length * .2                                    # one projecting bay on the front, beside the portico
        sb = max(1.5, (door_s - half) / 2) if door_s < length / 2 else min(length - 1.5, (door_s + half + length) / 2)
        if abs(sb - door_s) >= half + 1.4 and 1.2 < sb < length - 1.2:
            wall = mats[st["wall"]]
            box(m, a + d * sb + out * .3, d, 1.2, .3, ground, top + par, wall)
            for f in range(floors):
                window(m, a + out * .6, d, out, sb, lv(f) + .95, 1.0, 1.3, st, mats, False, 2)
    if fam == "modern":
        accent = mats[st["accent"]] if st.get("accent") else trim
        z = lv(1) + .10 if floors > 1 else top
        panel(m, a, d, out, 0, length, z, z + (.55 if floors > 1 else par), accent, .032)
        side = st["louvre_side"]
        bay = n - 1 if side > 0 else 0
        sc = length * (bay + .5) / n
        ww = min(1.25, length / n * .5)
        zf = lv(floors - 1) + .8
        for k in range(10):
            ledge(m, a, d, out, sc - ww / 2 - .1, sc + ww / 2 + .1, zf + k * .15, zf + k * .15 + .035, .22, accent)
        if n >= 2:
            sw = length * (1 if bay == 0 else n - 1) / n
            panel(m, a, d, out, sw - .42, sw + .42, ground + .2, lv(floors) - .17, mats[st["wood"]], .035, tile=UV_M["wood"])


def yard(m, a, d, out, length, door_s, depth, base, st, mats):
    """The yard between a setback house and the road: a lawn over the front's width, a paved path to the gate, two
    gate pillars (the compound wall itself is not drawn)."""
    lawn, path = mats[st["lawn"]], mats[st["path"]]
    z = base + .03
    ax, ay, dx, dy, ox, oy = float(a[0]), float(a[1]), float(d[0]), float(d[1]), float(out[0]), float(out[1])

    def quad(s0, s1, t0, t1, zz, mat, tile):
        pts = [(ax + dx * s + ox * t, ay + dy * s + oy * t, zz) for s, t in ((s0, t0), (s1, t0), (s1, t1), (s0, t1))]
        face(m, pts, mat, (0., 0., 1.), [(p[0] / tile, p[1] / tile) for p in pts])
    quad(-.8, length + .8, .35, depth, z, lawn, 3.)
    quad(door_s - .7, door_s + .7, .35, depth, z + .02, path, 2.4)
    for sg in (-1, 1):
        c = a + d * (door_s + sg * 1.05) + out * depth
        box(m, c, d, .22, .22, base, base + 1.55, mats[st["trim"]])
        box(m, c, d, .27, .27, base + 1.55, base + 1.68, mats[st["stone"]])


def draw(m, spec, gmin, gmax, mats, lite=False, collision=False):
    import buildings as b
    st = spec.in_house
    ring = b.drawn_ring(spec)
    base = b.base_z(spec, gmin, gmax)
    bottom = gmin - (b.FOUNDATION_M if collision else b.SKIRT_LITE_M if lite else b.SKIRT_M)
    floors, fh, par = st["floors"], spec.floor_h, st["parapet"]
    ground = base + st["plinth_h"]              # the ground floor's level
    top = base + spec.height                    # the roof slab
    count = len(ring)
    lengths = [float(dnp.norm(ring[(i + 1) % count] - ring[i])) for i in range(count)]
    edges = st.get("shared_edges")                  # the edges neighbours touch (None: not known)
    if edges is not None and (not edges or max(edges) >= count):
        edges = () if not edges else None
    free = [i for i in range(count) if not edges or i not in edges] or list(range(count))
    if spec.door and spec.door[0] < count:
        front = spec.door[0]
    elif st.get("front") is not None and st["front"] < count:
        front = st["front"]
    elif st["shop"] and spec.street and any(i < count for i in spec.street):
        front = max((i for i in spec.street if i < count), key=lambda i: lengths[i])
    else:
        front = max(free, key=lambda i: lengths[i])     # (the longest wall no neighbour touches)
    fa, fb = ring[front], ring[(front + 1) % count]
    fd = (fb - fa) / lengths[front]
    fout = np.array([fd[1], -fd[0]])
    wall, trim = mats[st["wall"]], mats[st["trim"]]
    tile = UV_M[st["kind"]]
    wid = 1.25
    front_door = 0.
    gx = st.get("ground_extra", 0.)                 # a shop house's taller ground floor

    def lv(f):                                      # the level of floor f
        return ground + f * fh + (gx if f >= 1 else 0.)
    for i in range(count):
        a, bb, length = ring[i], ring[(i + 1) % count], lengths[i]
        if length < .05:
            continue
        d = (bb - a) / length
        out = np.array([d[1], -d[0]])
        dot = float(out[0] * fout[0] + out[1] * fout[1])
        cross = float(fout[0] * out[1] - fout[1] * out[0])
        side = "L" if cross < 0 else "R"
        if edges is not None:
            shared = i != front and i in edges
        else:
            shared = i != front and abs(dot) < .6 and side in st["shared"]
        bal = st.get("balustrade") and i == front and not lite and not collision    # (precast balusters over a kerb)
        height = top + (0. if shared else .3 if bal else par)
        panel(m, a, d, out, 0, length, bottom, height, wall, 0., tile=tile)
        if collision:
            continue
        # --- parapet: inner face and capping (a wall shared with a neighbour has none)
        if bal:
            cc = a + d * length / 2
            box(m, cc - out * .02, d, length / 2 + .05, .13, top + .28, top + .36, trim)
            k = max(2, int(length / .34))
            for j in range(k):
                t = length * (j + .5) / k
                panel(m, a, d, out, t - .04, t + .04, top + .36, top + par - .1, trim, .02)
            box(m, cc - out * .02, d, length / 2 + .05, .11, top + par - .1, top + par + .03, trim)
        elif not shared and not lite:
            panel(m, a, d, -out, 0, length, top, top + par - .07, wall, .2, tile=tile)
            box(m, a + d * length / 2 - out * .07, d, length / 2 + .05, .13, top + par - .07, top + par + .03, trim)
        door_s = spec.door[1] if spec.door else length * (.22 if length < 9 else .5)
        if i == front and st["family"] == "kothi" and not st["shop"] and length >= 7.:
            door_s = length / 2
        if i == front:
            front_door = door_s
        if lite:
            for floor in range(floors):
                if shared or length < 1.6 or (i == front and (floor == 0 and st["shop"])):
                    continue
                n = max(1, min(8, int(round(length / 2.9))))
                for j in range(n):
                    s = length * (j + .5) / n
                    ww = min(wid, length / n * .5)
                    if i == front and floor == 0 and not clear_of_door(s, door_s, ww):
                        continue
                    window(m, a, d, out, s, lv(floor) + .95, ww, 1.3, st, mats, True)
            if i == front:
                if st["shop"]:
                    shutters(m, a, d, out, length, ground, fh + gx, st, mats, True)
                else:
                    door(m, a, d, out, door_s, ground, st, mats, True)
                for floor in st["balcony"]:
                    balcony(m, a, d, out, length, lv(floor), st, mats, True)
            continue
        # --- plinth band, slab beams, columns
        panel(m, a, d, out, 0, length, max(bottom, base - .4), ground + .18, mats[st["plinth"]], .012, tile=UV_M["cement"])
        for k in range(1, floors + 1):
            z = lv(k)
            panel(m, a, d, out, -.035, length + .035, z - .17, z + .10, trim, .03)
        n = max(1, min(8, int(round(length / 2.9))))
        cols = [0., length] if st["kind"] == "plaster" else [length * j / n for j in range(n + 1)]
        for s in cols:
            s0, s1 = (s - .035, s + .20) if s < length / 2 else (s - .20, s + .035)
            panel(m, a, d, out, s0, s1, ground, top, trim, .035)
        # --- windows, door or shutters
        if length >= 1.6 and not shared:
            for floor in range(floors):
                if i == front and floor == 0 and st["shop"]:
                    continue
                for j in range(n):
                    s = length * (j + .5) / n
                    ww = min(wid, length / n * .5)
                    if i == front and floor == 0 and not clear_of_door(s, door_s, ww):
                        continue
                    if i == front and st["family"] == "kothi" and length >= 7. and abs(s - door_s) < 3.2 and floor == 0:
                        continue                        # (the portico's columns)
                    window(m, a, d, out, s, lv(floor) + .95, ww, 1.3, st, mats, False,
                           2 if i == front else 0 if dot < -.5 else 1, i == front and floor in st["arches"])
        if i == front:
            if st["shop"]:
                shutters(m, a, d, out, length, ground, fh + gx, st, mats, False)
            elif length >= 1.6:
                door(m, a, d, out, door_s, ground, st, mats, False)
            front_decor(m, a, d, out, length, door_s, lv, ground, top, par, floors, n, st, mats)
            for floor in st["balcony"]:
                if floor == 1 and st["family"] == "kothi" and length >= 7. and not st["shop"]:
                    continue                            # (the portico's roof is the balcony)
                balcony(m, a, d, out, length, lv(floor), st, mats, False)
            if st.get("yard"):
                yard(m, a, d, out, length, door_s, st["yard"], base, st, mats)
    # --- roof slab
    m.poly([(float(p[0]), float(p[1]), top) for p in ring], [(float(p[0]) / UV_M["terrace"], float(p[1]) / UV_M["terrace"]) for p in ring],
           mats[st["terrace"]])
    spot = None
    if st["mumty"] is not None:
        spot = mumty(m, st, ring, top, mats, lite or collision)
    if collision:
        return
    t = st["tank"]
    if t is not None:
        if t[0] == "mumty" and spot is not None:
            tank(m, spot[0], spot[1], spot[2], mats, st, lite)
        elif t[0] == "stand":
            c, u, hl, hw = model_box(ring)
            v = np.array([-u[1], u[0]])
            off_u, off_v = max(hl - .85 - .85, 0.), max(hw - .85 - .85, 0.)
            ctr = c + u * t[1] * off_u + v * t[2] * off_v
            stand(m, st, float(ctr[0]), float(ctr[1]), top, mats, lite)
            tank(m, float(ctr[0]), float(ctr[1]), top + 1.05, mats, st, lite)
    if st["stubs"] and not lite:
        stubs(m, ring, top, mats, st)
