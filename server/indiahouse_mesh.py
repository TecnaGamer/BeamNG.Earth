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
UV_M = {"plaster": 2.5, "cement": 2.5, "brick": 1.4, "shutter": 1.17, "terrace": 3.0}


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


def window(m, a, d, out, s, z0, w, h, st, mats, lite, front=True):
    """A window: dark glass in a frame, an Indian MS grill standing proud of it (thin outer flats, thin vertical bars
    about 12 cm apart, one or two horizontal flats; each one a front-facing strip), a chhajja slab over it."""
    glass = mats[st["glass"]]
    if lite:
        panel(m, a, d, out, s - w / 2, s + w / 2, z0, z0 + h, glass, .04)
        return
    frame, grill = mats[st["frame"]], mats[st["grill"]]
    if front:
        panel(m, a, d, out, s - w / 2 - .04, s + w / 2 + .04, z0 - .04, z0 + h + .04, frame, .03)
    panel(m, a, d, out, s - w / 2, s + w / 2, z0, z0 + h, glass, .045)
    if st["grills"]:
        for zf in (z0, z0 + h - .035):                          # the steel outer frame, flush with the opening
            panel(m, a, d, out, s - w / 2, s + w / 2, zf, zf + .035, grill, .07)
        if front:
            for sf in (s - w / 2, s + w / 2 - .035):
                panel(m, a, d, out, sf, sf + .035, z0, z0 + h, grill, .07)
        bars = max(3, int(round(w / (.12 if front else .27))))
        for k in range(1, bars):
            t = s - w / 2 + w * k / bars
            panel(m, a, d, out, t - .007, t + .007, z0, z0 + h, grill, .08)
        for zr in ((z0 + h / 3, z0 + 2 * h / 3) if front else (z0 + h * .55,)):
            panel(m, a, d, out, s - w / 2, s + w / 2, zr - .013, zr + .013, grill, .085)
    if front:
        panel(m, a, d, out, s - w / 2 - .07, s + w / 2 + .07, z0 - .09, z0 - .03, mats[st["concrete"]], .10)
    ledge(m, a, d, out, s - w / 2 - .22, s + w / 2 + .22, z0 + h + .07, z0 + h + .13, .48, mats[st["concrete"]])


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
    panel(m, c - d * width / 2, d, out, 0, width, level + .40, level + .43, grill, depth - .03)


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
    z1, z2 = z0 + 2.5, z0 + gh - .15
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
    panel(m, a, d, out, s - .56, s + .56, z0, z0 + 2.2, mats[st["frame"]], .035)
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
        height = top + (0. if shared else par)
        panel(m, a, d, out, 0, length, bottom, height, wall, 0., tile=tile)
        if collision:
            continue
        # --- parapet: inner face and capping (a wall shared with a neighbour has none)
        if not shared and not lite:
            panel(m, a, d, -out, 0, length, top, top + par - .07, wall, .2, tile=tile)
            box(m, a + d * length / 2 - out * .07, d, length / 2 + .05, .13, top + par - .07, top + par + .03, trim)
        door_s = spec.door[1] if spec.door else length * (.22 if length < 9 else .5)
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
                    window(m, a, d, out, s, lv(floor) + .95, ww, 1.3, st, mats, False, i == front)
        if i == front:
            if st["shop"]:
                shutters(m, a, d, out, length, ground, fh + gx, st, mats, False)
            elif length >= 1.6:
                door(m, a, d, out, door_s, ground, st, mats, False)
            for floor in st["balcony"]:
                balcony(m, a, d, out, length, lv(floor), st, mats, False)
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
