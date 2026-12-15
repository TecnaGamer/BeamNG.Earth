"""The meshes of Spain's regional houses (spainhouses.py's spec.fr_house) on their real footprints, and the bell gable
("espadana") of its small churches. The primitives, the glass and the shared textures are francehouse_mesh's."""
from collections import Counter
import logging
import math

import numpy as np

import dmath
import dnp
from francehouse_mesh import LIT_GLASS_CELLS, LIT_SHARE, beam, box, face, panel

WINDOW_M = 3.1              # m of wall a window
FAILED = Counter()          # buildings drawn plain since the server started, by "<kind>: <exception type>" (guarded())
FAILED_LOG_MAX = 20         # the first ones logged as warnings (the server's log: the in-game check names them)
REJA_M = .17                # m between a grille's bars


def axes(spec, ring):
    """(centre, ridge axis, its normal, half length along the ridge, half span under the slopes). A row house's ridge
    runs along its street once doors() found it (its eaves there, its gables against the neighbours)."""
    import buildings as b
    c, u, hl, hw = b.oriented_box(ring)
    if abs(u[0]) < 1e-6 and u[1] < 0 or u[0] < -1e-6:
        u = -u
    v = np.array([-u[1], u[0]])
    across = spec.fr_house["across"]
    if spec.door and spec.fr_house["attached"] and spec.roof == "gabled":
        i = spec.door[0] % len(ring)
        e = ring[(i + 1) % len(ring)] - ring[i]
        across = abs(float(dnp.dot(e, v))) > abs(float(dnp.dot(e, u)))
    return (c, v, -u, hw, hl) if across else (c, u, v, hl, hw)


def slope(spec, ring):
    """The roof's tangent: the rise its house was planned with, over the half span it is drawn on."""
    return spec.fr_house["rise"] / max(axes(spec, ring)[4], .1) if spec.roof != "flat" else 0.


def front_edge(spec, ring):
    """The wall on the street (doors()), else the most likely one: a row house's short side, others' longest."""
    if spec.door:
        return spec.door[0]
    n = len(ring)
    length = [float(dnp.norm(ring[(i + 1) % n] - ring[i])) for i in range(n)]
    if spec.fr_house["attached"]:
        wide = [i for i in range(n) if length[i] >= 3.]
        if wide:
            return min(wide, key=lambda i: (round(length[i], 2), i))
    return max(range(n), key=lambda i: (round(length[i], 2), -i))


def opening(m, a, d, out, s, z0, width, height, mats, st, seed, lite, ground=False, door=False, leaves=True):
    """A window (or a balcony's door): frame, glass, then what its zone hangs on it (leaves: open wooden shutters)."""
    import buildings as b
    lit = b._hash01(seed, round(s, 4), "lit")
    glass = mats[b.custom_look("bne_fr_house_glass_lit" if lit < LIT_SHARE else "bne_fr_house_glass", (.30, .36, .38))]
    cell = ((int(lit / LIT_SHARE * LIT_GLASS_CELLS) + .5) / LIT_GLASS_CELLS, .5) if lit < LIT_SHARE else None
    wood, trim = mats[st["carpentry"]], mats[st["trim"]]
    half = width / 2
    edge = .17 if st["surround"] else .09
    panel(m, a, d, out, s - half - edge, s + half + edge, z0 - (0. if door else edge), z0 + height + edge, trim, .02)
    panel(m, a, d, out, s - half, s + half, z0, z0 + height, wood, .03)
    inner = half - .07
    panel(m, a, d, out, s - inner, s + inner, z0 + .07, z0 + height - .07, glass, .04, uv=cell)
    drop = b._hash01(seed, round(s, 4), "blind")
    if st["shutters"] == "roller":
        low = height * (1. if drop < .22 else .55 if drop < .45 else .22 if drop < .7 else 0.)
        if low:
            roller = mats[b.custom_look("bne_fr_house_roller", (.90, .89, .84))]
            panel(m, a, d, out, s - inner - .03, s + inner + .03, z0 + height - low, z0 + height, roller, .05)
    elif st["shutters"] == "wood" and leaves:
        for sign in (-1, 1):
            at = s + sign * (half * 1.5 + .08)
            panel(m, a, d, out, at - half / 2, at + half / 2, z0, z0 + height, wood, .055)
    if lite:
        return
    if not (st["shutters"] == "roller" and drop < .22):
        panel(m, a, d, out, s - .025, s + .025, z0 + .07, z0 + height - .07, wood, .05)
    if not door:
        box(m, a + d * s + out * .07, d, half + .10, .10, z0 - .09, z0 - .02, trim)
    if ground and st["grille"]:
        iron = mats[b.custom_look("bne_fr_house_metal", (.10, .11, .12))]
        n = max(3, int(round(width / REJA_M)))
        for j in range(n + 1):
            x = s - half - .03 + (width + .06) * j / n
            panel(m, a, d, out, x - .011, x + .011, z0 - .06, z0 + height + .06, iron, .16)
        for z in (z0 - .05, z0 + height * .5, z0 + height + .03):
            box(m, a + d * s + out * .10, d, half + .05, .07, z, z + .025, iron)


def rail(m, a, d, out, s0, s1, depth, z, mats, look, step, bar):
    """A balustrade round a balcony: its handrail, posts and two sides."""
    mat = mats[look]
    c = a + d * (s0 + s1) / 2
    box(m, c + out * depth, d, (s1 - s0) / 2, .03, z + .92, z + .98, mat)
    n = max(2, int(round((s1 - s0) / step)))
    for j in range(n + 1):
        x = s0 + (s1 - s0) * j / n
        panel(m, a, d, out, x - bar, x + bar, z, z + .94, mat, depth)
    for s in (s0, s1):
        box(m, a + d * s + out * depth / 2, out, depth / 2, .02, z + .92, z + .98, mat)


def facade_piece(m, a, d, out, length, base, spec, windows, mats, lite):
    """What hangs over the street, from the first floor up: spec.fr_house["front"]."""
    import buildings as b
    st, kind = spec.fr_house, spec.fr_house["front"]
    z = base + spec.floor_h * (spec.floors - 1)         # (the top floor's: a gallery or a solana under the eaves)
    wood = mats[st["carpentry"]]
    if kind == "iron":
        iron = b.custom_look("bne_fr_house_metal", (.11, .12, .13))
        for floor in range(1, spec.floors):
            zf = base + floor * spec.floor_h
            for s, w in windows:
                box(m, a + d * s + out * .24, d, w / 2 + .28, .24, zf - .10, zf, mats[st["trim"]])
                if not lite:
                    rail(m, a, d, out, s - w / 2 - .26, s + w / 2 + .26, .46, zf, mats, iron, .15, .012)
        return
    half = min(length / 2 - .25, 5.5 if kind != "canary" else 1.9)
    if half < 1.:
        return
    mid = length / 2
    c = a + d * mid
    if kind == "gallery":                   # Galicia's glazed gallery: a white frame of small panes, out .75 m
        deep, top = .75, z + spec.floor_h - .12 - .75 * slope(spec, np.asarray(b.drawn_ring(spec), np.float64))
        white = mats[b.custom_look("bne_fr_house_trim", (.95, .95, .93))]
        glass = mats[b.custom_look("bne_fr_house_glass", (.42, .50, .52))]
        box(m, c + out * deep / 2, d, half, deep / 2, z - .12, top, white)
        n = max(3, int(round(2 * half / .62)))
        pane = 2 * half / n
        rows = ((z + .78, z + 1.42), (z + 1.47, z + 2.02), (z + 2.07, top - .14)) if not lite else ((z + .78, top - .14),)
        for j in range(n) if not lite else range(0):
            x = mid - half + pane * j
            panel(m, a, d, out, x + .07, x + pane - .07, z + .08, z + .68, wood if j % 2 else white, deep + .015)
            for lo, hi in rows:
                if hi - lo > .15:
                    panel(m, a, d, out, x + .05, x + pane - .05, lo, hi, glass, deep + .02)
        if lite:
            panel(m, a, d, out, mid - half + .1, mid + half - .1, rows[0][0], rows[0][1], glass, deep + .02)
        for sign in (-1, 1):
            e = c + d * sign * half
            panel(m, e, out, d * sign, .08, deep - .08, rows[0][0], top - .14, glass, .02)
        return
    deep = {"solana": .9, "wood": .75, "canary": .95}[kind]
    timber = mats[st["carpentry"] if kind == "canary" else st["timber"]]
    box(m, c + out * deep / 2, d, half, deep / 2, z - .14, z, timber)
    if kind == "canary":                    # a closed balcony of tea pine: boards below, lattice over, its own roof
        box(m, c + out * deep, d, half, .03, z, z + .85, timber)
        for sign in (-1, 1):
            box(m, c + d * sign * half + out * deep / 2, out, deep / 2, .03, z, z + .85, timber)
        tile = mats[b.custom_look("bne_fr_house_canal", (.72, .46, .33))]
        zt = z + 2.25
        p = [a + d * (mid - half - .12) + out * (deep + .22), a + d * (mid + half + .12) + out * (deep + .22),
             a + d * (mid + half + .12), a + d * (mid - half - .12)]
        face(m, [(*p[0], zt - .30), (*p[1], zt - .30), (*p[2], zt), (*p[3], zt)], tile, (0, 0, 1),
             [(0, 0), (half, 0), (half, .5), (0, .5)])
        face(m, [(*p[0], zt - .34), (*p[1], zt - .34), (*p[2], zt - .04), (*p[3], zt - .04)], timber, (0, 0, -1))
    elif not lite:
        rail(m, a, d, out, mid - half, mid + half, deep, z, mats, st["timber"], .13, .022)
    posts = max(1, int(round(2 * half / 1.9)))
    drop = deep * slope(spec, np.asarray(b.drawn_ring(spec), np.float64))       # (the roof comes down there)
    for j in range(posts + 1):              # the posts up to the eaves (the canary's: its own roof)
        x = mid - half + 2 * half * j / posts
        box(m, a + d * x + out * (deep - .05), d, .06, .06, z, z + (1.95 if kind == "canary" else max(1.8, spec.floor_h - drop - .1)),
            timber)


def roof(m, spec, ring, ze, mats, collision=False):
    """Two slopes or four with their eaves; a flat one: a terrace behind its parapet. Returns the ridge's height."""
    st = spec.fr_house
    wall, rm = mats[st["wall"]], mats[spec.roof_mat]
    if spec.roof == "flat":
        m.poly([(*p, ze) for p in ring], [(p[0] / 2.4, p[1] / 2.4) for p in ring], rm)
        if not collision:
            up = st["parapet"]
            for i, a in enumerate(ring):
                q = ring[(i + 1) % len(ring)]
                length = float(dnp.norm(q - a))
                if length < .05:            # (a doubled corner: no wall, as draw() skips it; not a division by 0)
                    continue
                d = (q - a) / length
                out = np.array([d[1], -d[0]])
                panel(m, a, d, out, 0, length, ze, ze + up, wall, 0.)
                panel(m, a, d, -out, 0, length, ze, ze + up, wall, .22)
                i0, i1 = a - out * .22, q - out * .22
                face(m, [(*a, ze + up), (*q, ze + up), (*i1, ze + up), (*i0, ze + up)], wall, (0, 0, 1))
        return ze
    c, u, v, L0, W0 = axes(spec, ring)
    t, e = slope(spec, ring), st["eave"]
    L, W = L0 + (e if not st["attached"] else 0.), W0 + e
    lo, top = ze - e * t, ze + W0 * t
    run = math.sqrt(1. + t * t) / 2.4           # (the texture's repeat down the slope)

    def p(s, q, z):
        return (*(c + u * s + v * q), z)

    def facet(pts, along):
        face(m, [p(*r) for r in pts], rm, (0, 0, 1), [((r[0] if along else r[1]) / 2.4, (top - r[2]) / max(t, .05) * run)
                                                     for r in pts])
    if spec.roof == "hipped":
        r = max(0., L - W)
        for k in (-1, 1):
            facet([(-L, k * W, lo), (L, k * W, lo), (r, 0, top), (-r, 0, top)], True)
            facet([(k * L, -W, lo), (k * L, W, lo), (k * r, 0, top)], False)
        return top
    for k in (-1, 1):
        facet([(-L, k * W, lo), (L, k * W, lo), (L, 0, top), (-L, 0, top)], True)
        face(m, [p(k * L0, -W0, ze), p(k * L0, W0, ze), p(k * L0, 0, top)], wall, (*(u * k), 0.),
             [(0, 0), (2 * W0 / 2.4, 0), (W0 / 2.4, (top - ze) / 2.4)])
    return top


def chimney(m, spec, ring, ze, mats):
    import buildings as b
    st = spec.fr_house
    c, u, v, L, W = axes(spec, ring)
    t = slope(spec, ring)
    x, y = L * (.55 if b._hash01(spec.seed, "chimney side") < .5 else -.55), W * .22
    z = ze + (min(W - abs(y), L - abs(x)) if spec.roof == "hipped" else W - abs(y)) * t
    at = c + u * x + v * y
    white = mats[st["wall"] if st["family"] != "frame" else st["trim"]]
    if st["round_chimney"]:                 # the Alpujarra's and the Pyrenees': a truncated cone under a slab
        n = 8
        ring_ = [(dmath.cos(2 * math.pi * k / n), dmath.sin(2 * math.pi * k / n)) for k in range(n)]
        for k in range(n):
            p, q = ring_[k], ring_[(k + 1) % n]
            face(m, [(at[0] + p[0] * .42, at[1] + p[1] * .42, z - .3), (at[0] + q[0] * .42, at[1] + q[1] * .42, z - .3),
                     (at[0] + q[0] * .28, at[1] + q[1] * .28, z + 1.1), (at[0] + p[0] * .28, at[1] + p[1] * .28, z + 1.1)],
                 white, (p[0] + q[0], p[1] + q[1], .1))
        box(m, at, u, .40, .40, z + 1.22, z + 1.30, mats[b.custom_look("bne_es_house_slatewall", (.80, .80, .80))])
        return
    box(m, at, u, .30, .26, z - .2, z + .95, white)
    box(m, at, u, .37, .33, z + .95, z + 1.03, mats[st["trim"]])


def door(m, a, d, out, s, base, mats, st, lite):
    """The front door; an arched stone one on old masonry farmhouses (a masia's)."""
    import buildings as b
    wood, trim = mats[st["carpentry"]], mats[st["trim"]]
    if not st["arch"]:
        panel(m, a, d, out, s - .66, s + .66, base, base + 2.28, trim, .03)
        panel(m, a, d, out, s - .54, s + .54, base + .02, base + 2.16, wood, .05)
        if not lite:
            for z in (.35, 1.25):
                for k in (-1, 1):
                    panel(m, a, d, out, s + k * .27 - .18, s + k * .27 + .18, base + z, base + z + .62, trim, .054)
                    panel(m, a, d, out, s + k * .27 - .155, s + k * .27 + .155, base + z + .025, base + z + .595, wood, .058)
        return
    stone = mats[b.custom_look("bne_es_house_ashlar", (.80, .72, .56))]
    for radius, mat, off in ((1.22, stone, .03), (.86, wood, .05)):
        panel(m, a, d, out, s - radius, s + radius, base, base + 1.55, mat, off)
        n = 4 if lite else 8
        pts = [(s - radius * dmath.cos(math.pi * k / n), base + 1.55 + radius * dmath.sin(math.pi * k / n))
               for k in range(n + 1)]
        face(m, [(*(a + d * x + out * off), z) for x, z in pts], mat, (*out, 0.), [(x / 2.4, z / 2.4) for x, z in pts])


def kind_of(spec):
    st = spec.fr_house or {}
    return st.get("town") or st.get("region") or "house"


def note(what, ex, seed, outcome):
    """A fault in Spain's look counted in FAILED ("<what>: <exception type>") and logged (the first FAILED_LOG_MAX)."""
    key = f"{what}: {type(ex).__name__}"
    FAILED[key] += 1
    if sum(FAILED.values()) <= FAILED_LOG_MAX:
        logging.getLogger("earthd.buildings").warning("es-houses: %s %s (%s: %s, seed %s)", key, outcome,
                                                      type(ex).__name__, str(ex)[:200], seed)


def guarded(fn, specs_and_ground, lite):
    """fn(items, lite) (buildings.build_ / collision_mesh_), and when it raises, each of Spain's buildings tried alone:
    one that raises again is drawn plain from now on (st["broken"]: near, far and solid alike), counted in FAILED and
    logged, and fn runs again. A fault elsewhere raises as before. Nothing is tried twice when nothing raises."""
    items = specs_and_ground if isinstance(specs_and_ground, (list, tuple)) else list(specs_and_ground)
    try:
        return fn(items, lite)
    except Exception:
        bad = 0
        for item in items:
            st = item[0].fr_house
            if not st or st.get("kit") != "es" or st.get("broken"):
                continue
            try:
                fn([item], lite)
            except Exception as ex:
                st["broken"] = f"{type(ex).__name__}: {ex}"[:200]
                note(kind_of(item[0]), ex, item[0].seed, "drawn plain")
                bad += 1
        if not bad:
            raise
        return fn(items, lite)


def plain(m, spec, gmin, gmax, mats, lite=False, collision=False):
    """A building whose model failed (guarded): its walls in its own colour and a flat lid, no detail."""
    import buildings as b
    st = spec.fr_house
    ring = np.asarray(b.drawn_ring(spec), np.float64)
    base = b.base_z(spec, gmin, gmax)
    bottom = gmin - (b.FOUNDATION_M if collision else b.SKIRT_LITE_M if lite else b.SKIRT_M)
    top = base + spec.height
    wall = mats[st.get("wall") or b.FACADE]
    for i, a in enumerate(ring):
        e = ring[(i + 1) % len(ring)] - a
        length = float(dnp.norm(e))
        if length < .05:
            continue
        d = e / length
        panel(m, a, d, np.array([d[1], -d[0]]), 0, length, bottom, top, wall, 0.)
    m.poly([(*p, top) for p in ring], [(p[0] / 2.4, p[1] / 2.4) for p in ring], mats[spec.roof_mat] if spec.roof_mat
           else wall)


def draw(m, spec, gmin, gmax, mats, lite=False, collision=False):
    import buildings as b
    st = spec.fr_house
    if st.get("broken"):
        plain(m, spec, gmin, gmax, mats, lite, collision)
        return
    if st.get("town"):                          # (a block of flats, not a house)
        import spaintown_mesh
        spaintown_mesh.draw(m, spec, gmin, gmax, mats, lite, collision)
        return
    ring = np.asarray(b.drawn_ring(spec), np.float64)
    base = b.base_z(spec, gmin, gmax)
    bottom = gmin - (b.FOUNDATION_M if collision else b.SKIRT_LITE_M if lite else b.SKIRT_M)
    top = base + spec.height
    front = front_edge(spec, ring) % len(ring)
    wall, frame = mats[st["wall"]], st["family"] == "frame"
    for i, a in enumerate(ring):
        e = ring[(i + 1) % len(ring)] - a
        length = float(dnp.norm(e))
        if length < .05:
            continue
        d = e / length
        out = np.array([d[1], -d[0]])
        panel(m, a, d, out, 0, length, bottom, top, wall, 0.)
        if collision:
            continue
        if frame:                               # (the ground floor's masonry under the timber)
            stone = mats[b.custom_look("bne_fr_house_stone", (.74, .69, .58))]
            panel(m, a, d, out, 0, length, bottom, base + spec.floor_h, stone, .012)
        elif st["plinth"]:
            panel(m, a, d, out, 0, length, bottom, base + st["plinth_h"], mats[st["plinth"]], .010)
        n = max(1, min(7, int(round(length / WINDOW_M))))
        ds = (spec.door[1] if spec.door and i == front else length * (.25 if length < 8 else .5)) if i == front else None
        balcony = i == front and st["front"] == "iron"
        covered = i == front and st["front"] in {"gallery", "solana", "wood", "canary"}
        wins = []
        for j in range(n) if length >= 2. else ():
            s = length * (j + .5) / n
            w = min(1.05, length / n * .40)
            wins.append((s, w))
            for floor in range(spec.floors):
                if floor == 0 and ds is not None and abs(s - ds) < (1.9 if st["arch"] else 1.3):
                    continue
                last = covered and floor == spec.floors - 1
                if last and st["front"] == "gallery":
                    continue
                full = (balcony and floor) or last      # (a door onto the balcony)
                z0 = base + floor * spec.floor_h
                opening(m, a, d, out, s, z0 + (.02 if full else .95), w, min(2.1 if full else 1.25, spec.floor_h - .5
                        if full else spec.floor_h - 1.25), mats, st, (spec.seed, i, floor), lite, floor == 0, bool(full), not last)
        if i == front:
            door(m, a, d, out, min(max(ds, .8), max(length - .8, .8)), base, mats, st, lite)
            if st["front"]:
                facade_piece(m, a, d, out, length, base, spec, wins, mats, lite)
        if frame:
            timber = mats[st["timber"]]
            for floor in range(1, spec.floors + 1):
                z = base + min(spec.height - .22, floor * spec.floor_h)
                beam(m, a, d, out, 0, z, length, z, timber, .18, coarse=lite)
            k = max(2, int(round(length / 1.5)))
            for j in range(k + 1):
                beam(m, a, d, out, length * j / k, base + spec.floor_h, length * j / k, top, timber, .13, coarse=lite)
    roof(m, spec, ring, top, mats, collision)
    if collision or lite:
        return
    if st["chimney"]:
        chimney(m, spec, ring, top, mats)


def espadana(m, spec, z_eave, mat_idx):
    """A bell gable on a small church's front: a wall over the gable, one to three arches with their bells."""
    import buildings as b
    c, u, hl, hw = b.oriented_box(spec.ring)
    if b._hash01(spec.seed, "steeple") < .5:
        u = -u
    v = np.array([-u[1], u[0]])
    wall = mat_idx[spec.facade]
    bronze = mat_idx[b.custom_look("bne_fr_house_metal", (.36, .28, .16))]
    rise = (min(hw, 12.) + b.EAVE_M) * dmath.tan(math.radians(spec.pitch or b.PITCH["gabled"]))
    n = 1 if hw < 3.2 else 2 if hw < 6. else 3
    pier, gap = .55, .95
    half = (n * gap + (n + 1) * pier) / 2
    at = c + u * (hl - .40)
    for k in range(1, 12):                      # (on the footprint)
        if b._inside(spec.ring, at):
            break
        at = c + u * (hl - .40) * (1 - k / 12)
    z0, sill = z_eave - .5, z_eave + rise * .72
    top = sill + 2.3
    uv = ((0, 0), (1, 0), (1, 1), (0, 1))

    def slab(s0, s1, lo, hi, mat=wall, thick=.36):
        b._box(m, at + v * (s0 + s1) / 2, v, (s1 - s0) / 2, thick, lo, hi, mat)
    slab(-half, half, z0, sill)
    for j in range(n + 1):
        s = -half + j * (gap + pier)
        slab(s, s + pier, sill, top)
    slab(-half, half, top - .30, top)
    for j in range(n):
        s = -half + pier + j * (gap + pier) + gap / 2
        slab(s - .24, s + .24, top - 1.15, top - .55, bronze, .22)
    peak = top + half * .62
    for k in (-1, 1):                           # (the pediment)
        q = at + u * .36 * k
        tri = [(*(q - v * (half + .12)), top), (*(q + v * (half + .12)), top), (*q, peak)]
        face(m, tri, wall, (*(u * k), 0.), uv[:3])
        e = v * (half + .12) * k
        face(m, [(*(at - u * .36 + e), top), (*(at + u * .36 + e), top), (*(at + u * .36), peak), (*(at - u * .36), peak)],
             wall, (*(v * k), 1.), uv)
