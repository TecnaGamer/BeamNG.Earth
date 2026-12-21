"""Footprint-fitted Indian house models: RCC frame, painted walls, flat roof with parapet, mumty and tank.

Real geometry on the shared native tile/LOD path (like francehouse_mesh, whose face/panel/box helpers it reuses).
spec.in_house (server/indiahouses.py) holds every decision; nothing here draws a random number.
"""
import math

import numpy as np
import dmath
import dnp

from francehouse_mesh import face, panel, box, model_box
from indiahouses import YARD_T0_M as T0

LAWN_OVER_M = .05                   # a yard's lawn over uneven ground (the drawn terrain is not the samples' plane)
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
    n = 6 if lite else 10
    r, h = TANK_R, TANK_H
    _frustum(m, x, y, z, z + .96, r, r, n, mat, 0., .96 / h)
    _frustum(m, x, y, z + .96, z + 1.10, r, .30, n, mat, .96 / h, 1.10 / h)
    if lite:
        _disc(m, x, y, z + 1.10, .30, n, mat)
        return
    _frustum(m, x, y, z + 1.10, z + 1.22, .30, .20, n, mat, 1.10 / h, 1.22 / h)
    _disc(m, x, y, z + 1.22, .20, n, mat)
    for zb in (.32, .66):               # raised bands: the rib rings
        _frustum(m, x, y, z + zb, z + zb + .07, r + .025, r + .025, n, mat, 0., .06)


def ledge(m, a, d, out, s0, s1, z0, z1, depth, mat):
    """A projecting slab drawn as its three visible faces (front, top, underside): no ends."""
    panel(m, a, d, out, s0, s1, z0, z1, mat, depth)
    for z, up in ((z0, -1.),):          # (the underside is what the street sees; the top is left out)
        ax, ay, dx, dy, ox, oy = float(a[0]), float(a[1]), float(d[0]), float(d[1]), float(out[0]), float(out[1])
        pts = [(ax + dx * s0, ay + dy * s0, z), (ax + dx * s1, ay + dy * s1, z),
               (ax + dx * s1 + ox * depth, ay + dy * s1 + oy * depth, z), (ax + dx * s0 + ox * depth, ay + dy * s0 + oy * depth, z)]
        face(m, pts, mat, (0., 0., up), [(s0 / 2.4, 0.), (s1 / 2.4, 0.), (s1 / 2.4, depth / 2.4), (s0 / 2.4, depth / 2.4)])


_CELL = ((0, 0), (1, 0), (0, 1), (1, 1))        # the window atlas: (column, row from the top) of bars, arch, sliding, wood


def window(m, a, d, out, s, z0, w, h, st, mats, lite, front=2, arch=False):
    """A window: ONE quad of the window atlas (tools/build_india_houses.py: dark glass, MS bars about 13 cm apart,
    flats, painted over it), a chhajja over it. front: 2 the street wall: hi adds the four thin sides of the
    projecting frame and the sill; 1 a side wall; 0 the back (no chhajja in lite: the vertex budget).
    arch: this storey's windows take the atlas's arched cell (bars windows only)."""
    kind = st["win_kind"]
    if arch and kind == 0:
        kind = 1
    cx, cy = _CELL[kind]
    u0, u1 = cx * .5 + .004, cx * .5 + .496
    v0, v1 = 1. - cy * .5 - .496, 1. - cy * .5 - .004          # (the image's top row is v = 1)
    off = .06 if front == 2 and not lite else .03
    s0, s1, z1 = s - w / 2, s + w / 2, z0 + h
    _quad_uv(m, a, d, out, s0, s1, z0, z1, mats[st["window"]], off, [(u0, v0), (u1, v0), (u1, v1), (u0, v1)])
    concrete = mats[st["concrete"]]
    if lite:
        if front == 2 and st["chhajja"]:
            panel(m, a, d, out, s0 - .22, s1 + .22, z1 + .07, z1 + .13, concrete, .48)
        return
    if front == 2:
        ax, ay, dx, dy, ox, oy = float(a[0]), float(a[1]), float(d[0]), float(d[1]), float(out[0]), float(out[1])
        frame = mats[st["frame"]]
        for sv, nrm in ((s0, (-dx, -dy, 0.)), (s1, (dx, dy, 0.))):         # the sides of the projecting frame
            face(m, [(ax + dx * sv, ay + dy * sv, z0), (ax + dx * sv + ox * off, ay + dy * sv + oy * off, z0),
                     (ax + dx * sv + ox * off, ay + dy * sv + oy * off, z1), (ax + dx * sv, ay + dy * sv, z1)], frame, nrm)
        panel(m, a, d, out, s0 - .07, s1 + .07, z0 - .09, z0 - .03, concrete, .10)
    if st["chhajja"]:
        ledge(m, a, d, out, s0 - .22, s1 + .22, z1 + .07, z1 + .13, .48, concrete)
    else:           # (modern: a slim projecting lintel instead of the slab)
        ledge(m, a, d, out, s0 - .06, s1 + .06, z1 + .04, z1 + .10, .16, mats[st.get("accent") or st["trim"]])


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
    if lite:
        return
    for sign in (-1, 1):
        box(m, c + d * sign * (width / 2 - .03) + out * depth / 2, out, depth / 2, .03, level + .96, level + 1.01, grill)
    bars = max(4, int(width / .24))
    for k in range(bars + 1):
        t = -width / 2 + width * k / bars
        panel(m, c + d * t, d, out, -.008, .008, level + .02, level + .96, grill, depth - .03)
    for sign in (-1, 1):
        side = 2
        for k in range(1, side):
            panel(m, c + d * sign * (width / 2 - .03), out, d * sign, depth * k / side - .008, depth * k / side + .008,
                  level + .02, level + .96, grill, 0.)
    panel(m, c - d * width / 2, d, out, 0, width, level + .40, level + .43, grill, depth - .015)
    if st.get("balcony_box"):                           # a coloured box frame round the balcony
        top = level + 2.55
        for sign in (-1, 1):
            box(m, c + d * sign * (width / 2 + .02) + out * (depth - .06), d, .07, .07, level + .02, top, slab)
        box(m, c + out * (depth - .06), d, width / 2 + .09, .07, top - .02, top + .12, slab)


def pier_look(st, mats):
    """The shop piers' material and metres per repeat: the wall's own (plaster tinted like the house, or cement), on
    a brick house plain cement; the same world scale as the wall, never a decor texture or the bare-RCC trim."""
    if st["kind"] in ("plaster", "cement"):
        return mats[st["wall"]], UV_M[st["kind"]]
    return mats[st["plinth"]], UV_M["cement"]


def shutters(m, a, d, out, length, z0, gh, st, mats, lite):
    """A shop's ground floor (gh high): two or three bays between RCC piers, each a rolling shutter, now and then a
    glass showroom bay, a painted fascia band over them and a slab over that."""
    usable = length - .8
    nb = max(1, min(3, int(round(usable / 3.0))))
    bay = usable / nb
    if bay < 1.4:
        return
    shutter, concrete = mats[st["shutter"]], mats[st["concrete"]]
    pier, pier_tile = pier_look(st, mats)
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
        panel(m, a, d, out, s - .15, s + .15, z0, z1, pier, .05, tile=pier_tile)   # (stops under the fascia: no overlap)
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
        for sy in ((-1, 1) if not lite else (1,)):
            box(m, (x + sx * .62, y + sy * .62), (1., 0.), .035, .035, z, z + 1.0, steel)
    box(m, (x, y), (1., 0.), .72, .72, z + 1.0, z + 1.05, steel)
    if lite:
        return
    if True:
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


def _yard_height(grid, length, s, t):
    """indiahouses.yard_ground's grid at s along the front wall and t out from it (bilinear, over the house's base)."""
    depth, rows = grid
    nr, nc = len(rows) - 1, len(rows[0]) - 1
    u = min(max(s / length * nc, 0.), float(nc))
    v = min(max((t - T0) / (depth - T0) * nr, 0.), float(nr))
    k, j = min(int(u), nc - 1), min(int(v), nr - 1)
    u, v = u - k, v - j
    return ((rows[j][k] * (1. - u) + rows[j][k + 1] * u) * (1. - v)
            + (rows[j + 1][k] * (1. - u) + rows[j + 1][k + 1] * u) * v)


def yard(m, a, d, out, length, door_s, depth, base, st, mats):
    """The yard between a setback house and the road: a lawn over the front's width, a paved path to the gate, two
    gate pillars (the compound wall itself is not drawn). A yard the scenery's compound wall stands in front of
    (st["walled"], set after doors(): indiascenery draws the wall and its own gate) has no pillars, and ends at its
    st["yard"]. On uneven ground (st["yard_z"], indiahouses.yard_ground) lawn and path follow it, LAWN_OVER_M above, and
    the pillars stand on it; else a flat slab at the house's base."""
    lawn, path = mats[st["lawn"]], mats[st["path"]]
    z = base + .03
    grid = st.get("yard_z")
    ax, ay, dx, dy, ox, oy = float(a[0]), float(a[1]), float(d[0]), float(d[1]), float(out[0]), float(out[1])

    def quad(s0, s1, t0, t1, zz, mat, tile):
        pts = [(ax + dx * s + ox * t, ay + dy * s + oy * t, zz) for s, t in ((s0, t0), (s1, t0), (s1, t1), (s0, t1))]
        face(m, pts, mat, (0., 0., 1.), [(p[0] / tile, p[1] / tile) for p in pts])
    if grid is None:
        quad(0., length, .35, depth, z, lawn, 3.)     # (the front's own width: a neighbour's lawn never overlaps it)
        quad(door_s - .7, door_s + .7, .35, depth, z + .02, path, 2.4)
        over = lambda s, t: 0.
    else:
        over = lambda s, t: _yard_height(grid, length, s, t)
        rows = grid[1]
        nr, nc = len(rows) - 1, len(rows[0]) - 1
        s0, s1 = max(door_s - .7, 0.), min(door_s + .7, length)
        cols = sorted({0., length, s0, s1, *(c for c in (length * k / nc for k in range(1, nc))
                                             if min(abs(c - s0), abs(c - s1)) > .25 and .25 < c < length - .25)})
        outs = [t for t in (T0 + (grid[0] - T0) * j / nr for j in range(nr)) if t < depth - .25] + [depth]
        top = st["plinth_h"] - .05                    # (never up to the door's sill)
        zs = [[base + min(over(s, t) + LAWN_OVER_M, top) for s in cols] for t in outs]
        for j in range(len(outs) - 1):
            for k in range(len(cols) - 1):
                on_path = s0 <= (cols[k] + cols[k + 1]) / 2 <= s1       # (the path in the lawn's place: they never overlap)
                tile = 2.4 if on_path else 3.
                pts = [(ax + dx * cols[c] + ox * outs[r], ay + dy * cols[c] + oy * outs[r], zs[r][c])
                       for r, c in ((j, k), (j, k + 1), (j + 1, k + 1), (j + 1, k))]
                face(m, pts, path if on_path else lawn, (0., 0., 1.), [(p[0] / tile, p[1] / tile) for p in pts])
    for sg in (() if st.get("walled") else (-1, 1)):
        c = a + d * (door_s + sg * 1.05) + out * depth
        foot = base + over(door_s + sg * 1.05, depth)
        box(m, c, d, .22, .22, foot if grid is None else foot - .15, foot + 1.55, mats[st["trim"]])
        box(m, c, d, .27, .27, foot + 1.55, foot + 1.68, mats[st["stone"]])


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
            k = max(2, int(length / .45))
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
                    window(m, a, d, out, s, lv(floor) + .95, ww, 1.3, st, mats, True,
                           2 if i == front else 0 if dot < -.5 else 1)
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
            panel(m, a, d, out, -.035, length + .035, z - .17, min(z + .10, height) if shared else z + .10, trim, .03)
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
