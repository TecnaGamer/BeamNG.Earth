"""The meshes of Spain's town buildings (spaintown.py's spec.fr_house with a "town" key) on their real footprints.

Only the walls on a street (doors()' spec.street) are modelled: openings, balconies with their railing cut out by a
texture's alpha (a quad, not bars), glazed bays, awnings, cornices. The walls round a yard and behind are the stock
window sheet, a quad a storey; the party walls that stand out over a lower neighbour are blank, as Spain's are. Far
tiles and the coarse detail are the window sheet alone. A building's quads are gathered and handed over in one call.
"""
import math

import numpy as np

import dmath
import dnp

PARAPET_M = 1.0             # a flat roof's, over its floor
RAIL_M = (1.2, 1.0)         # a repeat of the railings' texture (tools/build_spanish_houses.py)
TILE_M = 2.4                # ... of the walls'
FRONT_MIN_M = 2.4           # a street wall narrower than this is plain
LIT_SHARE, LIT_CELLS = .3, 8        # (francehouse_mesh's: the windows lit at night, the lit glass map's cells)
GLASS = (.30, .36, .38)
SIGNS = ((.16, .20, .24), (.55, .12, .10), (.10, .28, .22), (.82, .80, .74), (.72, .50, .14), (.14, .24, .42))
ATTIC_BACK_M = 2.6          # a top storey set back from the street
MASK = (1 << 64) - 1
FOLD = 0x100000001B3            # (FNV-1's 64-bit prime)
INV53 = 1. / (1 << 53)


class Quads:
    """A building's quads, and the numbers hashed from its seed."""

    def __init__(self, mats, seed, coarse=False):
        self.coarse = coarse            # (a dense tile's: slabs without ends, railings without sides, no surrounds)
        self.P, self.UV, self.mid, self.tokens, self.ix, self.mats = [], [], [], [], {}, mats
        self.key = int(float(seed) * (1 << 52)) & MASK

    def rnd(self, *k):
        """0..1 from the building's seed and some integers: the integers folded in (x * FOLD + v + 1), then one
        splitmix64 finaliser. Integers only: the same on every machine. (One mix, not one a key: the meshes' hottest
        call, ~40 a window.)"""
        x = self.key
        for v in k:
            x = (x * FOLD + int(v) + 1) & MASK
        x = (x + 0x9E3779B97F4A7C15) & MASK
        x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & MASK
        x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & MASK
        return ((x ^ (x >> 31)) >> 11) * INV53

    def add(self, p, uv, look):
        i = self.ix.get(look)
        if i is None:
            i = self.ix[look] = len(self.tokens)
            self.tokens.append(self.mats[look])
        self.P.extend(p)
        self.UV.extend(uv)
        self.mid.append(i)

    def flush(self, m):
        if self.mid:
            m.quads(np.array(self.P, np.float64), np.array(self.UV, np.float64), np.array(self.mid, np.uint8), self.tokens)


class Wall:
    """A wall's own frame: s along it, z up, o out of it."""

    def __init__(self, q, a, e, shift=0.):
        self.q, self.length = q, math.sqrt(float(dnp.dot(e, e)))
        self.dx, self.dy = float(e[0]) / self.length, float(e[1]) / self.length
        self.ox, self.oy = self.dy, -self.dx
        self.ax, self.ay = float(a[0]) + self.ox * shift, float(a[1]) + self.oy * shift

    def at(self, s, o):
        return self.ax + self.dx * s + self.ox * o, self.ay + self.dy * s + self.oy * o

    def panel(self, s0, s1, z0, z1, o, look, uv=None, tu=TILE_M, tv=TILE_M):
        """A quad flat on the wall, o (m) out of it. uv: (u0, v0, u1, v1), else tiled."""
        ax, ay, dx, dy = self.ax, self.ay, self.dx, self.dy      # (at(), inlined: the hottest path)
        ox, oy = self.ox * o, self.oy * o
        px, py, qx, qy = ax + dx * s0 + ox, ay + dy * s0 + oy, ax + dx * s1 + ox, ay + dy * s1 + oy
        u0, v0, u1, v1 = uv or (s0 / tu, 0., s1 / tu, (z1 - z0) / tv)
        self.q.add((px, py, z0, qx, qy, z0, qx, qy, z1, px, py, z1), (u0, v0, u1, v0, u1, v1, u0, v1), look)

    def side(self, s, o0, o1, z0, z1, look, left, tu=TILE_M, tv=TILE_M):
        """A quad standing out of the wall at s, seen from the wall's start (left) or its end."""
        if left:
            o0, o1 = o1, o0
        bx, by = self.ax + self.dx * s, self.ay + self.dy * s
        px, py, qx, qy = bx + self.ox * o0, by + self.oy * o0, bx + self.ox * o1, by + self.oy * o1
        u, v = abs(o1 - o0) / tu, (z1 - z0) / tv
        self.q.add((px, py, z0, qx, qy, z0, qx, qy, z1, px, py, z1), (0., 0., u, 0., u, v, 0., v), look)

    def deck(self, s0, s1, o0, o1, z, look, up=True, z1=None, tile=TILE_M):
        """A level quad from o0 to o1 out of the wall (z1: its outer edge's height), facing up or down."""
        x0, y0 = self.ax + self.dx * s0, self.ay + self.dy * s0
        x1, y1 = self.ax + self.dx * s1, self.ay + self.dy * s1
        ox0, oy0, ox1, oy1 = self.ox * o0, self.oy * o0, self.ox * o1, self.oy * o1
        ax, ay, bx, by, cx, cy, dx, dy = x0 + ox1, y0 + oy1, x1 + ox1, y1 + oy1, x1 + ox0, y1 + oy0, x0 + ox0, y0 + oy0
        zo = z if z1 is None else z1
        p = [ax, ay, zo, bx, by, zo, cx, cy, z, dx, dy, z]
        u0, u1, v = s0 / tile, s1 / tile, (o1 - o0) / tile
        uv = [u0, 0., u1, 0., u1, v, u0, v]
        if not up:
            p, uv = p[9:] + p[6:9] + p[3:6] + p[:3], uv[6:] + uv[4:6] + uv[2:4] + uv[:2]
        self.q.add(p, uv, look)

    def ledge(self, s0, s1, z0, z1, o, look, ends=True, top=True, under=True):
        """A box on the wall: a slab, a cornice, a string course."""
        self.panel(s0, s1, z0, z1, o, look)
        if ends and not self.q.coarse:
            self.side(s0, 0., o, z0, z1, look, True)
            self.side(s1, 0., o, z0, z1, look, False)
        if top:
            self.deck(s0, s1, 0., o, z1, look)
        if under:
            self.deck(s0, s1, 0., o, z0, look, False)

    def rail(self, s0, s1, z, o, look, height=1.0):
        """A balcony's railing: three cut-out quads."""
        uv = (s0 / RAIL_M[0], 0., s1 / RAIL_M[0], 1.)
        self.panel(s0, s1, z, z + height, o, look, uv)
        if self.q.coarse:
            return
        for s, left in ((s0, True), (s1, False)):
            self.side(s, 0., o, z, z + height, look, left, RAIL_M[0], height)


def looks(st):
    """The looks every front of a building shares."""
    import buildings as b
    iron = st["iron"]
    return {"glass": b.custom_look("bne_fr_house_glass", GLASS), "lit": b.custom_look("bne_fr_house_glass_lit", GLASS),
            "roller": b.custom_look("bne_fr_house_roller", st["shutter"] if st["shutters"] == "roller" else (.88, .87, .82)),
            "llibret": b.custom_look("bne_es_house_llibret", st["shutter"]),
            "metal": b.custom_look("bne_fr_house_roller", (.60, .61, .62)), "unit": b.custom_look("bne_fr_house_trim", (.86, .86, .84)),
            "rail": b.custom_look("bne_es_house_" + (st["rail"] if st["rail"] in ("forja", "barrote") else "barrote"), iron),
            "frame": b.custom_look("bne_fr_house_trim", (.90, .90, .88)),
            "pane": b.custom_look("bne_fr_house_glass", (.52, .60, .62)), "wood": st["carpentry"], "trim": st["trim"]}


def glazing(w, s0, s1, z0, z1, o, lk, *key):
    """A pane: lit at night or not, francehouse_mesh's rule."""
    r = w.q.rnd(*key)
    if r < LIT_SHARE:
        u = (int(r / LIT_SHARE * LIT_CELLS) + .5) / LIT_CELLS
        w.panel(s0, s1, z0, z1, o, lk["lit"], (u, .5, u, .5))
    else:
        w.panel(s0, s1, z0, z1, o, lk["glass"])


def window(w, s, half, z0, z1, st, lk, key, door):
    """An opening: its surround, frame, pane, and the shutter as its tenant left it."""
    q = w.q
    r = q.rnd(*key, 1)
    if st["surround"] and not q.coarse:
        e = .16
        w.panel(s - half - e, s + half + e, z0 - (0. if door else .12), z1 + e, .03, lk["trim"])
    if st["shutters"] == "llibret":
        if r < .30:                         # (closed: nothing of the window shows)
            w.panel(s - half, s + half, z0, z1, .06, lk["llibret"])
            return
        w.panel(s - half, s + half, z0, z1, .04, lk["wood"])
        glazing(w, s - half + .09, s + half - .09, z0 + .08, z1 - .08, .05, lk, *key, 2)
        if r < .52:                         # (one leaf closed)
            k = 1 if r < .41 else -1
            w.panel(min(s, s + k * half), max(s, s + k * half), z0, z1, .07, lk["llibret"])
        else:                               # (both folded open)
            for k in (-1, 1):
                a, b = s + k * (half + .02), s + k * (half * 1.62)
                w.panel(min(a, b), max(a, b), z0, z1, .07, lk["llibret"])
        return
    if st["shutters"] == "roller":
        low = (z1 - z0) * (1. if r < .16 else .62 if r < .30 else .34 if r < .52 else .12 if r < .75 else 0.)
        if r < .16:
            w.panel(s - half, s + half, z0, z1, .05, lk["roller"])
            return
        w.panel(s - half, s + half, z0, z1, .04, lk["frame"])
        glazing(w, s - half + .07, s + half - .07, z0 + .06, z1 - .06, .05, lk, *key, 2)
        if low:
            w.panel(s - half, s + half, z1 - low, z1, .07, lk["roller"])
        return
    w.panel(s - half, s + half, z0, z1, .04, lk["wood"])
    for k in (-1, 1):                       # (two leaves; inner shutters, unseen)
        glazing(w, s + (k - 1) * half / 2 + .07, s + (k + 1) * half / 2 - .07, z0 + .08, z1 - .08, .05, lk, *key, 2)


def bays(length, pitch):
    """[the middle of each bay], the bay's width."""
    n = max(1, int(round((length - .5) / pitch)))
    wide = (length - .5) / n
    return [.25 + wide * (j + .5) for j in range(n)], wide


def ground(w, st, lk, base, bottom, gh, door, i):
    """The street floor: the door, shopfronts with their signs, or windows behind grilles."""
    import buildings as b
    q = w.q
    old, grand = st["old"], st["grand"]
    w.panel(0., w.length, bottom, base + gh - .30, .03, st["base"])
    mids, wide = bays(w.length, st["bay"] * (1.12 if old else 1.))
    at = min(range(len(mids)), key=lambda j: abs(mids[j] - door)) if door is not None else -1
    top = base + gh - (1.15 if gh > 3.9 else .75)
    for j, s in enumerate(mids):
        if j == at:
            half = min(.95 if grand else .62 if old else .85, wide * .42)
            high = min(top, base + (3.2 if grand else 2.5))
            w.panel(s - half - .2, s + half + .2, base, high + .22, .06, lk["trim"])
            if old:                         # (two leaves of wood under a fanlight)
                w.panel(s - half, s + half, base, high - .55, .08, lk["wood"])
                w.panel(s - .02, s + .02, base, high - .55, .09, lk["trim"])
                glazing(w, s - half, s + half, high - .50, high, .08, lk, i, j, 90)
            else:
                w.panel(s - half, s + half, base, high, .08, b.custom_look("bne_fr_house_metal", (.30, .31, .32)))
                glazing(w, s - half + .08, s + half - .08, base + .1, high - .08, .09, lk, i, j, 90)
            continue
        r = q.rnd(i, j, 91)
        if st["shop"]:
            half = wide * (.36 if old else .42)
            if r < .20:                     # (closed, behind its metal roller)
                w.panel(s - half, s + half, base, top, .06, lk["metal"])
            else:
                w.panel(s - half, s + half, base, top, .06, b.custom_look("bne_fr_house_metal", (.22, .23, .24)))
                glazing(w, s - half + .08, s + half - .08, base + .45, top - .06, .07, lk, i, j, 92)
            if r > .12:
                sign = b.custom_look("bne_fr_house_trim", SIGNS[int(q.rnd(i, j, 93) * len(SIGNS))])
                w.ledge(s - half, s + half, top + .04, min(top + .60, base + gh - .34), .14, sign)
        elif r < .12 and wide > 2.4:        # (a garage)
            w.panel(s - 1.15, s + 1.15, base, base + 2.4, .06, lk["metal"])
        else:
            half = min(.55 if old else .7, wide * .32)
            z0, z1 = base + 1.05, min(top, base + 2.7)
            w.panel(s - half - .08, s + half + .08, z0 - .08, z1 + .08, .05, lk["trim"])
            glazing(w, s - half, s + half, z0, z1, .06, lk, i, j, 94)
            w.panel(s - half, s + half, z0, z1, .12, lk["rail"], ((s - half) / RAIL_M[0], .06, (s + half) / RAIL_M[0], .94))


def glazed_bay(w, s, half, z, fh, floors, lk, deep=.85):
    """Barcelona's tribuna, Madrid's and Valencia's mirador: a glazed bay over several storeys."""
    z1 = z + fh * floors
    w.deck(s - half, s + half, 0., deep, z - .25, lk["trim"], False)
    w.deck(s - half, s + half, 0., deep, z1, lk["trim"])
    w.panel(s - half, s + half, z - .25, z1, deep, lk["trim"])
    for k, left in ((-1, True), (1, False)):
        w.side(s + k * half, 0., deep, z - .25, z1, lk["trim"], left)
    n = max(2, int(round(2 * half / .75)))
    pane = 2 * half / n
    for f in range(floors):
        lo, hi = z + f * fh + .85, z + (f + 1) * fh - .45
        for j in range(n):
            w.panel(s - half + pane * j + .06, s - half + pane * (j + 1) - .06, lo, hi, deep + .02, lk["pane"])
        for k, left in ((-1, True), (1, False)):
            w.side(s + k * (half + .02), .08, deep - .08, lo, hi, lk["pane"], left)


def crown(w, kind, z, st, lk):
    """What ends an old front over its cornice; the plain parapet is the wall's own."""
    import buildings as b
    length = w.length
    if kind == "balustrade":
        stone = b.custom_look("bne_es_house_balaustre", (.86, .82, .73))
        w.panel(0., length, z, z + PARAPET_M, .02, stone, (0., 0., length / RAIL_M[0], 1.))
        w.ledge(0., length, z + PARAPET_M, z + PARAPET_M + .10, .10, lk["trim"], ends=False, under=False)
        n = max(1, int(round(length / 3.2)))
        for j in range(n + 1):
            s = min(max(length * j / n, .2), length - .2)
            w.ledge(s - .2, s + .2, z, z + PARAPET_M + .02, .06, lk["trim"], top=False, under=False)
        return
    if kind == "wavy":                      # (a modernista crown: one wave with a higher middle)
        n = 12

        def top(t):
            a, c = dmath.sin(math.pi * t), dmath.sin(3 * math.pi * t)
            return z + PARAPET_M + .75 * (a * a) + .22 * (c * c)
        for j in range(n):
            t0, t1 = j / n, (j + 1) / n
            z0, z1 = top(t0), top(t1)
            for o, look, lo in ((.02, st["wall"], 0.), (.07, lk["trim"], None)):
                (px, py), (qx, qy) = w.at(length * t0, o), w.at(length * t1, o)
                a, c = (z0 - .16, z1 - .16) if lo is None else (z, z)
                w.q.add([px, py, a, qx, qy, c, qx, qy, z1, px, py, z0],
                        [length * t0 / 2.4, 0., length * t1 / 2.4, 0., length * t1 / 2.4, (z1 - c) / 2.4,
                         length * t0 / 2.4, (z0 - a) / 2.4], look)
        return
    if kind == "pediment":
        half, mid = min(1.9, length * .22), length / 2
        w.panel(mid - half, mid + half, z, z + PARAPET_M + .9, .05, st["wall"])
        corners = [w.at(mid + s, .06) for s in (-half - .15, half + .15, .15, -.15)]
        zb, zt = z + PARAPET_M + .9, z + PARAPET_M + .9 + half * .55
        w.q.add([v for (x, y), zz in zip(corners, (zb, zb, zt, zt)) for v in (x, y, zz)],
                [0., 0., half / 1.2, 0., half / 2.4 + .05, .4, half / 2.4 - .05, .4], lk["trim"])
        w.ledge(mid - half - .15, mid + half + .15, zb - .14, zb, .14, lk["trim"])


def old_front(w, st, lk, base, floors, door, i):
    """A front of the old town, the ensanche or a village quarter: a storey of balconies over another."""
    q, gh, fh = w.q, st["gh"], st["fh"]
    grand = st["grand"]
    length = w.length
    mids, wide = bays(length, st["bay"])
    half, n = min(st["win"][0] / 2, wide * .30), len(mids)
    z1 = base + gh
    w.ledge(0., length, z1 - .34, z1 - .04, .16 if grand else .10, lk["trim"], ends=False)
    deep, hang = st["depth"], st["hang"]
    glazed = {}
    if st["tribuna"] and floors >= 4 and length > 7.:
        cols = [n // 2] if n % 2 else [n // 2 - 1, n // 2] if wide < 2.6 else [0, n - 1] if n >= 4 and q.rnd(i, 70) < .5 else [n // 2]
        span = max(1, min(floors - 2, 4 if q.rnd(i, 71) < .6 else 1))
        for c in cols:
            glazed[c] = span
            glazed_bay(w, mids[c], min(wide * .46, 1.5), z1, fh, span, lk)
    for f in range(1, floors):
        z = z1 + (f - 1) * fh
        top = f == floors - 1
        run = hang == "run" and not (grand and f % 2 == 0 and q.rnd(72) < .4) or f == 1 and st["principal"]
        out = hang in ("each", "run") and not (top and floors > 4 and q.rnd(73) < .35) or run
        high = min(st["win"][1] * (.86 if top and grand else 1.), fh - .62)
        busy = {c for c, span in glazed.items() if f <= span}
        for j, s in enumerate(mids):
            if j in busy:
                continue
            if out:
                window(w, s, half, z + .05, z + high, st, lk, (i, f, j), True)
            else:
                window(w, s, half, z + .75, z + max(high, 1.6), st, lk, (i, f, j), False)
                w.ledge(s - half - .14, s + half + .14, z + .62, z + .74, .10, lk["trim"], ends=False, under=False)
            if not q.coarse and q.rnd(i, f, j, 5) < st["ac"] * .5 and wide - 2 * half > 1.3:
                w.ledge(s + half + .18, s + half + .88, z + fh - 1.0, z + fh - .42, .30, lk["unit"])
        if not out:
            continue
        if run:                             # (one balcony along the front, round the glazed bays)
            cuts, spans, start = sorted(busy), [], .3
            for c in cuts:
                spans.append((start, mids[c] - wide * .5))
                start = mids[c] + wide * .5
            spans.append((start, length - .3))
            spans = [x for x in spans if x[1] - x[0] > 1.2]
        else:
            reach = min(half + .34, wide * .48)
            spans = [(mids[j] - reach, mids[j] + reach) for j in range(n) if j not in busy]
        for s0, s1 in spans:
            w.ledge(s0, s1, z - .12, z + .02, deep, lk["trim"])
            w.rail(s0 + .03, s1 - .03, z + .02, deep - .03, lk["rail"])


def new_front(w, st, lk, base, floors, door, i):
    """A block of flats of 1940 on: windows with roller shutters, terraces with a parapet, awnings."""
    q, gh, fh, length = w.q, st["gh"], st["fh"], w.length
    mids, wide = bays(length, st["bay"])
    n, half = len(mids), min(st["win"][0] / 2, wide * .34)
    z1 = base + gh
    w.ledge(0., length, z1 - .34, z1 - .10, .08, lk["trim"], ends=False, under=False)
    plan = q.rnd(i, 60)                     # which bays have a terrace, the same on every storey
    deep = st["depth"]
    if st["hang"] != "terrace":
        out = set()
    elif n == 1:
        out = {0}
    elif plan < .35:
        out = {j for j in range(n) if j % 2 == int(q.rnd(i, 61) * 2)}
    elif plan < .62:
        out = {j for j in range(n) if j % 4 in (1, 2)}
    elif plan < .82 and n <= 5:
        out = set(range(n))
    else:
        out = {j for j in range(n) if j in (0, n - 1) or n > 5 and j in (n // 2 - 1, n // 2)}
    spans, j = [], 0
    while j < n:
        if j in out:
            k = j
            while k + 1 in out:
                k += 1
            spans.append((j, k))
            j = k
        j += 1
    import buildings as b
    solid = st["wall"] if q.rnd(62) < .45 else st["trim"]
    haze = b.custom_look("bne_fr_house_glass", (.62, .70, .70))
    cloth = b.custom_look("bne_es_house_toldo", st["awning"]) if st["awning"] else None
    for f in range(1, floors):
        z = z1 + (f - 1) * fh
        for j, s in enumerate(mids):
            if j in out:
                window(w, s, min(wide * .38, 1.15), z + .05, z + 2.2, st, lk, (i, f, j), True)
                continue
            lo = z + (.95 if fh > 2.6 else .85)
            window(w, s, half, lo, min(lo + st["win"][1], z + fh - .3), st, lk, (i, f, j), False)
            if not q.coarse and q.rnd(i, f, j, 5) < st["ac"]:
                w.ledge(s - .38, s + .38, z + .20, z + .78, .32, lk["unit"])
        for a, k in spans:
            s0, s1 = mids[a] - wide * .47, mids[k] + wide * .47
            if st["rail"] == "solid":
                w.panel(s0, s1, z - .18, z + .95, deep, solid)
                w.side(s0, 0., deep, z - .18, z + .95, solid, True)
                w.side(s1, 0., deep, z - .18, z + .95, solid, False)
                w.deck(s0, s1, deep - .12, deep, z + .95, lk["trim"])
                w.deck(s0, s1, 0., deep, z - .18, lk["trim"], False)
                w.deck(s0, s1, 0., deep, z + .02, lk["trim"])
            else:
                w.ledge(s0, s1, z - .18, z + .02, deep, lk["trim"])
                if st["rail"] == "glass":
                    w.panel(s0 + .03, s1 - .03, z + .02, z + 1.0, deep - .03, haze)
                    for s, left in ((s0 + .03, True), (s1 - .03, False)):
                        w.side(s, 0., deep - .03, z + .02, z + 1.0, haze, left)
                else:
                    w.rail(s0 + .03, s1 - .03, z + .02, deep - .03, lk["rail"])
            for c in range(a, k + 1, 2):    # (a flat's own stretch of a long terrace: two bays)
                d = min(c + 1, k)
                x0, x1 = (s0 if c == a else mids[c] - wide * .5), (s1 if d == k else mids[d] + wide * .5)
                r = q.rnd(i, f, c, 6)
                if not st["private"] and r < .16:     # (closed in with aluminium and glass by its owner)
                    w.panel(x0 + .02, x1 - .02, z + .95, z + fh - .20, deep - .05, lk["frame"])
                    m_ = max(2, int(round((x1 - x0) / .95)))
                    for g in range(m_):
                        g0, g1 = x0 + (x1 - x0) * g / m_, x0 + (x1 - x0) * (g + 1) / m_
                        w.panel(g0 + .05, g1 - .05, z + 1.02, z + fh - .28, deep - .03, lk["pane"])
                    for s, left in ((x0 + .02, True), (x1 - .02, False)):
                        w.side(s, 0., deep - .05, z + .95, z + fh - .20, lk["frame"], left)
                elif cloth and r < .72:     # (the awning, rolled out more or less)
                    drop, reach = (1.15, deep + .12) if r < .50 else (.45, deep * .6)
                    w.deck(x0 + .04, x1 - .04, .04, reach, z + fh - .26, cloth, True, z + fh - .26 - drop)
                    w.panel(x0 + .04, x1 - .04, z + fh - .44 - drop, z + fh - .26 - drop, reach, cloth)


def sheet(w, spec, st, bottom, base, gh, fh, floors, top, i, shop=False):
    """A wall of the stock window sheet: a quad a storey, each starting at a window of its own (its lights at night)."""
    import buildings as b
    k, per = st["band"][:2]
    length = w.length
    bay = b.TILE_PX_M / per
    n = int(round(length / bay))
    eps = 1.5 / 1024
    v0, v1 = 1. - (k + 1) / b.BANDS + eps, 1. - k / b.BANDS - eps
    w.panel(0., length, bottom, base + .02, 0., st["blind"])
    for f in range(floors):
        z0 = base + (0. if f == 0 else gh + (f - 1) * fh)
        z1 = top if f == floors - 1 else base + gh + f * fh
        if f == 0 and shop:
            m_ = max(1, int(round(length / (b.TILE_PX_M / b.BAND_SHOP[1]))))
            s0, s1 = 1. - (b.BAND_SHOP[0] + 1) / b.BANDS + eps, 1. - b.BAND_SHOP[0] / b.BANDS - eps
            w.panel(0., length, z0, z1, 0., b.SHOP, (0., s0, m_ / b.BAND_SHOP[1], s1))
        elif n < 1:                         # (too narrow for a window: the sheet's plain strip between two)
            w.panel(0., length, z0, z1, 0., st["sheet"], (1 / per - .1 / per, v0, 1 / per + .1 / per, v1))
        else:
            u = int(w.q.rnd(i, f, 80) * per) / per
            w.panel(0., length, z0, z1, 0., st["sheet"], (u, v0, u + n / per, v1))


def inset(ring, edges, d):
    """ring (counter-clockwise) with some of its edges moved in by d (m); None where too little of it is left."""
    import buildings as b
    r = np.asarray(ring, np.float64)[:, :2]
    n = len(r)
    e = np.roll(r, -1, 0) - r
    length = dnp.hypot(e[:, 0], e[:, 1])
    if n > 12 or (length < .3).any():
        return None
    normal = np.stack([-e[:, 1], e[:, 0]], 1) / length[:, None]         # (inwards)
    off = (normal * r).sum(1) + np.array([d if i in edges else 0. for i in range(n)])
    out = []
    for i in range(n):
        a, c = normal[i - 1], normal[i]
        det = float(a[0] * c[1] - a[1] * c[0])
        if abs(det) < .12:                  # (nearly in line: the corner moves with its edge)
            out.append(r[i] + normal[i] * (d if i in edges else 0.))
            continue
        out.append(np.array([(off[i - 1] * c[1] - off[i] * a[1]) / det, (off[i] * a[0] - off[i - 1] * c[0]) / det]))
    out = np.array(out)
    if b._area2(out) < .45 * b._area2(r) or ((np.roll(out, -1, 0) - out) * e).sum(1).min() <= 0:
        return None
    return out


class _Roof:
    """What buildings._skel_roof reads of a Spec: a low tiled roof over the outline."""

    def __init__(self, holes):
        self.roof, self.pitch, self.holes, self.skel_cap = "hipped", 21., holes, 2.4
        self.eave = None        # (buildings._skel_roof: the stock overhang, EAVE_M)


def fronts(spec, ring):
    """The walls to model: the street's; with none known, the two longest free ones."""
    party = spec.fr_house["party"]
    street = [i for i in (spec.street or ()) if i < len(ring) and i not in party]
    if street:
        return set(street)
    free = []
    for i in range(len(ring)):
        e = ring[(i + 1) % len(ring)] - ring[i]
        if i not in party:
            free.append((-round(float(dnp.hypot(e[0], e[1])), 2), i))
    return {i for _, i in sorted(free)[:2]}


def draw(m, spec, gmin, gmax, mats, lite=False, collision=False):
    import buildings as b
    st = spec.fr_house
    ring = np.asarray(spec.ring, np.float64)[:, :2]
    holes = [np.asarray(h, np.float64)[:, :2] for h in spec.holes or ()]
    base = b.base_z(spec, gmin, gmax)
    bottom = gmin - (b.FOUNDATION_M if collision else b.SKIRT_LITE_M if lite else b.SKIRT_M)
    top = base + spec.height
    n = len(ring)
    q = Quads(mats, spec.seed, bool(st.get("coarse")))
    edges = [(i, ring[i], ring[(i + 1) % n] - ring[i]) for i in range(n)]
    edges = [(i, a, e) for i, a, e in edges if float(dnp.dot(e, e)) > .0025]
    if collision:
        for i, a, e in edges + [(0, h[k], h[(k + 1) % len(h)] - h[k]) for h in holes for k in range(len(h))]:
            if float(dnp.dot(e, e)) > .0025:
                w = Wall(q, a, e)
                w.panel(0., w.length, bottom, top, 0., st["wall"])
        q.flush(m)
        if holes:
            b._holed_lid(m, ring, holes, top, mats[st["wall"]], uv_on=False)
        else:
            m.poly([(*p, top) for p in ring], [(0., 0.)] * n, mats[st["wall"]])
        return
    street = fronts(spec, ring) if spec.street or not lite else set()
    known = set(spec.street or ())
    floors, gh, fh = spec.floors, st["gh"], st["fh"]
    back = None
    if st["attic"] and not holes and street:
        back = inset(ring, street, ATTIC_BACK_M)
    if back is not None:                    # (the top storey stands back: the walls end a storey lower)
        floors, top = floors - 1, top - fh
    lk = None if lite else looks(st)
    old = st["old"]
    flat = st["tiles"] is None
    up = PARAPET_M if flat else 0.
    inner = []
    for i, a, e in edges:
        w = Wall(q, a, e)
        length = w.length
        if i in st["party"]:
            w.panel(0., length, bottom, top + up, 0., st["blind"])
        elif i not in street or lite:
            sheet(w, spec, st, bottom, base, gh, fh, floors, top, i, st["shop"] and i in known)
            if up and not lite:
                w.panel(0., length, top, top + up, 0., st["blind"])
        elif length < FRONT_MIN_M:
            w.panel(0., length, bottom, top + up, 0., st["wall"])
            w.panel(0., length, bottom, base + gh - .30, .03, st["base"])
        else:
            kind = st["crown"] if flat and length > 4. else "plain"
            w.panel(0., length, bottom, top + (up if kind in ("plain", "pediment") else 0.), 0., st["wall"])
            door = spec.door[1] if spec.door and spec.door[0] == i else None if spec.door else length / 2
            ground(w, st, lk, base, bottom, gh, door, i)
            (old_front if old else new_front)(w, st, lk, base, floors, door, i)
            out = .46 if st["grand"] else .30 if old else .12
            w.ledge(0., length, top - (.34 if old else .22), top + .02, out, lk["trim"], ends=False)
            if old and kind == "plain" and flat:
                w.ledge(0., length, top + up, top + up + .08, .06, lk["trim"], ends=False, under=False)
            crown(w, kind, top, st, lk)
        if up and not lite:                 # (the parapet from the roof, and its coping)
            inner.append((a, e))
    for h in holes:
        for k in range(len(h)):
            e = h[(k + 1) % len(h)] - h[k]
            if float(dnp.dot(e, e)) > .0025:
                sheet(Wall(q, h[k], e), spec, st, bottom, base, gh, fh, floors, top, 100 + k)
    for a, e in inner:
        w = Wall(q, a + e, -e, .20)         # (its inner face, seen from the roof)
        w.panel(0., w.length, top, top + PARAPET_M, 0., st["blind"])
        Wall(q, a, e).deck(0., w.length, -.20, 0., top + PARAPET_M, st["trim"])
    if back is not None:
        for i in range(n):
            e = back[(i + 1) % n] - back[i]
            if float(dnp.dot(e, e)) <= .0025:
                continue
            w = Wall(q, back[i], e)
            w.panel(0., w.length, top, top + fh + .25, 0., st["blind"] if i in st["party"] else st["wall"])
            if i in street and not lite and w.length > 2.2:
                mids, wide = bays(w.length, 3.2)
                for j, s in enumerate(mids):
                    window(w, s, min(wide * .34, .95), top + .05, top + min(2.2, fh - .4), st, lk, (i, 99, j), True)
    q.flush(m)
    roof = mats[spec.roof_mat]
    if not flat and b._skel_roof(m, _Roof(holes or None), ring, top, mats[st["tiles"]], mats[st["wall"]]):
        return
    if holes:
        b._holed_lid(m, ring, holes, top, roof)
    else:
        m.poly([(*p, top) for p in ring], [(p[0] / TILE_M, p[1] / TILE_M) for p in ring], roof)
    if back is not None:
        m.poly([(*p, top + fh) for p in back], [(p[0] / TILE_M, p[1] / TILE_M) for p in back], roof)
    elif not lite and not holes and flat:
        b._clutter(m, spec, ring, top, mats)
