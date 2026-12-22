"""Spain's traditional buildings where they really stand: windmills, horreos, dovecotes, the grain silos of the national
network, watchtowers, lighthouses and bullrings, each a model of its own on its mapped footprint.

The places are data: server/data/traditional_es.npz, made by tools/build_traditional_es.py from the IGN's Base
Topografica Nacional (CC BY 4.0) and OpenStreetMap (ODbL). Without that file nothing changes. Part of the Spanish look
(BNE_ES_HOUSES=on, spainhouses.py).

A place inside a mapped building takes that building's outline (tile_buildings: it is drawn as a landmarks.py model); one
no building stands on gets an outline of its own size and heading (Sites.items). The models are ours, built from the
types' common proportions: typical examples, not surveys of each one.
"""
from functools import lru_cache
import logging
import math
import os
from pathlib import Path

import io

import numpy as np

import dmath
import dnp

log = logging.getLogger("earthd.traditional")

PATH = Path(__file__).with_name("data") / "traditional_es.npz"
ON = os.environ.get("BNE_ES_HOUSES", "off").lower() in {"on", "true", "1"}
# the index's kinds, in their code's order (append only: the codes are in the file): the model's name, the size (m) of a
# place mapped as a point (length, width), and the largest building (m2) whose outline it may take
KINDS = {
    "molino": ("es_molino", (7.2, 7.2), 160.),          # a tower windmill (La Mancha, Campo de Cartagena, Balearics)
    "horreo": ("es_horreo", (5.6, 5.4), 70.),           # the square one (Asturias, Leon, Cantabria) ...
    "horreo_gallego": ("es_horreo_gallego", (6.4, 2.0), 110.),     # ... the long narrow one (Galicia)
    "palomar": ("es_palomar", (11., 11.), 420.),        # a round or square adobe dovecote (Tierra de Campos)
    "silo": ("es_silo", (24., 12.), 1600.),             # a grain silo of the Red Nacional de Silos (SENPA)
    "torre": ("es_torre", (7.5, 7.5), 200.),            # a coast or border watchtower
    "faro": ("es_faro", (6., 6.), 500.),
    "plaza_toros": ("es_plaza_toros", (72., 72.), 12000.),
}
CODES = tuple(KINDS)
LONG = 1.7                      # a horreo's outline this much longer than wide is the Galician kind
REACH_M = 60.


def _b():
    import buildings
    return buildings


# ------------------------------------------------------------------------------------------------- the places

@lru_cache(maxsize=1)
def index():
    """The index's columns (lat ascending), or None without the file."""
    if not ON:
        return None
    try:
        import spainhouses
        raw = spainhouses.data_bytes(PATH.name)     # (the bytes the cache key hashed: spainhouses.signature)
        if raw is None:
            return None
        with np.load(io.BytesIO(raw), allow_pickle=False) as z:
            return {k: z[k] for k in ("kind", "lat", "lon", "length", "width", "yaw")}
    except Exception as e:
        log.warning("%s: %s: %s", PATH.name, type(e).__name__, e)
        return None


def near(la0, lo0, la1, lo1):
    """The index rows in a box of degrees."""
    ix = index()
    if ix is None:
        return []
    i, j = np.searchsorted(ix["lat"], [la0, la1 + 1e-12])
    return (np.flatnonzero((ix["lon"][i:j] >= lo0) & (ix["lon"][i:j] <= lo1)) + i).tolist()


class Sites:
    """The places of a tile's box (anchor frame): which building outline takes which, and the rest's own outlines."""

    def __init__(self, frame, x0, y0, x1, y1):
        self.rows = []
        self.used = set()
        if index() is None:
            return
        m = REACH_M
        la, lo, _ = frame.enu_to_geodetic(np.array([x0 - m, x1 + m, x0 - m, x1 + m]),
                                          np.array([y0 - m, y0 - m, y1 + m, y1 + m]), np.zeros(4))
        ix = index()
        for k in near(float(np.min(la)), float(np.min(lo)), float(np.max(la)), float(np.max(lo))):
            x, y, _ = frame.geodetic_to_enu(float(ix["lat"][k]), float(ix["lon"][k]), 0.)
            self.rows.append((k, CODES[int(ix["kind"][k])], float(x), float(y)))

    def __bool__(self):
        return bool(self.rows)

    def at(self, e, n):
        """(place, model's name) of the one standing in the closed outline e, n (anchor frame), or None."""
        import polygon
        b = _b()
        for k, kind, x, y in self.rows:
            if not (e.min() <= x <= e.max() and n.min() <= y <= n.max()):
                continue
            ring = np.stack([e, n], 1)
            if not polygon.contains_points(ring, np.array([[x, y]]))[0]:
                continue
            self.used.add(k)                    # (stands there whatever is drawn: never a second one over it)
            ring = b.clean_ring(ring - ring.mean(0))
            if ring is None or not 2. <= b._area2(ring) / 2 <= KINDS[kind][2]:
                return None
            return k, model_of(kind, ring)
        return None

    def items(self, frame, x0, y0, x1, y1, elev, own=None, min_height=0.):
        """[(Spec, gmin, gmax)] of the places of this tile no building stands on (min_height: a far tile's)."""
        import landmarks
        b, ix, out = _b(), index(), []
        for k, kind, x, y in self.rows:
            mine = bool(own.owns(x, y)) if own is not None else (x0 <= x < x1 and y0 <= y < y1)
            if k in self.used or not mine:
                continue
            size = [float(ix[c][k]) or d for c, d in zip(("length", "width"), KINDS[kind][1])]
            a = math.radians(90. - float(ix["yaw"][k]))         # (a compass bearing of its long side)
            u = np.array([dmath.cos(a), dmath.sin(a)])
            v = np.array([-u[1], u[0]])
            ring = np.array([[x - x0, y - y0] + u * s * size[0] / 2 + v * t * size[1] / 2
                             for s, t in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
            name = model_of(kind, ring)
            if landmarks.height(name) < min_height:
                continue
            la, lo, _ = frame.enu_to_geodetic(ring[:, 0] + x0, ring[:, 1] + y0, np.zeros(4))
            la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
            g = np.asarray(elev(la, lo), np.float64)
            if not np.isfinite(g).all():
                continue
            up = np.asarray(frame.geodetic_to_enu(la, lo, g)[2], np.float64)
            spec = b.landmark_spec(ring, name)
            spec.min_h, spec.gring = 0., up
            out.append((spec, float(up.min()), float(up.max())))
        return out


def model_of(kind, ring):
    """The model's name of a kind on an outline: a horreo's by its proportions."""
    _, _, hl, hw = _b().oriented_box(ring)
    if kind in ("horreo", "horreo_gallego") and hl > 0:
        kind = "horreo_gallego" if hl / max(hw, .1) >= LONG and hw <= 2.2 else "horreo"
    return KINDS[kind][0]


# ------------------------------------------------------------------------------------------------- the shapes

class Kit:
    """A model's frame on its outline (P: local axes to the tile's) and its materials."""

    def __init__(self, m, spec, gmin, mat, lite):
        b = _b()
        self.m, self.lite, self.mat = m, lite, mat
        ring = np.asarray(spec.ring, np.float64)[:, :2]
        self.ring = ring if b._area2(ring) > 0 else ring[::-1]
        self.c, self.u, self.hl, self.hw = b.oriented_box(self.ring)
        self.v = np.array([-self.u[1], self.u[0]])
        self.seed = (round(float(self.hl), 1), round(float(self.hw), 1))
        # (it stands on its highest ground; its foot goes down to the lowest)
        self.g = max(float(gmin), float(np.max(spec.gring)) if spec.gring is not None else float(gmin))
        self.foot = float(gmin) - (b.SKIRT_LITE_M if lite else b.SKIRT_M)

    def look(self, name, rgb):
        """A material's token: a texture of the houses' kits, tinted (the collision's: one plain token)."""
        b = _b()
        return self.mat if self.mat[0] == b.MATERIALS.index(b.PANEL) else b._Looks(.5)[b.custom_look(name, rgb)]

    def p(self, s, t, z):
        q = self.c + self.u * s + self.v * t
        return (float(q[0]), float(q[1]), float(z))

    def box(self, s0, s1, t0, t1, z0, z1, mat):
        _b()._box_tiled(self.m, self.c + self.u * (s0 + s1) / 2 + self.v * (t0 + t1) / 2, self.u, (s1 - s0) / 2,
                        (t1 - t0) / 2, z0, z1, mat, tile=2.4)

    def face(self, pts, mat, outward, uv=None):
        from francehouse_mesh import face
        o = self.u * outward[0] + self.v * outward[1]
        face(self.m, [self.p(*q) for q in pts], mat, (o[0], o[1], outward[2]), uv)

    def drum(self, r0, r1, z0, z1, mat, n=16, s=0., t=0., cap=None):
        """A (truncated) cone round (s, t): its side, smooth-sized quads; cap: its top's material."""
        n = max(6, n // 2) if self.lite else n
        ring = [(dmath.cos(2 * math.pi * k / n), dmath.sin(2 * math.pi * k / n)) for k in range(n + 1)]
        girth = 2 * math.pi * max(r0, r1) / 2.4
        for k in range(n):
            (a, b_), (c, d) = ring[k], ring[k + 1]
            pts = [(s + a * r0, t + b_ * r0, z0), (s + c * r0, t + d * r0, z0), (s + c * r1, t + d * r1, z1),
                   (s + a * r1, t + b_ * r1, z1)]
            uv = [(girth * k / n, 0.), (girth * (k + 1) / n, 0.), (girth * (k + 1) / n, (z1 - z0) / 2.4),
                  (girth * k / n, (z1 - z0) / 2.4)]
            if r1 < .02:
                pts, uv = pts[:3], uv[:3]
            self.face(pts, mat, (a + c, b_ + d, (r0 - r1) / max(z1 - z0, .01)), uv)
        if cap is not None:
            self.m.poly([self.p(s + a * r1, t + b_ * r1, z1) for a, b_ in ring[:-1]], [(0., 0.)] * n, cap)

    def gable(self, L, W, z, rise, eave, roof, wall, under=.12):
        """A gabled roof along u over +-L, +-W from z, with its eaves, underside and gable walls."""
        k = rise / W
        lo, top = z - eave * k, z + rise
        for sign in (-1, 1):
            q = [(-L - eave, sign * (W + eave), lo), (L + eave, sign * (W + eave), lo), (L + eave, 0, top),
                 (-L - eave, 0, top)]
            run = math.sqrt((W + eave) * (W + eave) + (top - lo) * (top - lo)) / 2.4
            self.face(q, roof, (0, sign * k, 1), [(0, 0), ((2 * (L + eave)) / 2.4, 0), ((2 * (L + eave)) / 2.4, run), (0, run)])
            self.face([(a, b_, c - under) for a, b_, c in q], wall, (0, -sign * k, -1))
            self.face([(sign * L, -W, z), (sign * L, W, z), (sign * L, 0, top)], wall, (sign, 0, 0),
                      [(0, 0), (2 * W / 2.4, 0), (W / 2.4, rise / 2.4)])

    def hip(self, L, W, z, rise, eave, roof, under):
        """A hipped (pyramidal when L = W) roof over +-L, +-W from z."""
        k = rise / W
        lo, top, l1, w1 = z - eave * k, z + rise, L + eave, W + eave
        r = max(0., L - W)
        run = math.sqrt(w1 * w1 + (top - lo) * (top - lo)) / 2.4
        for sign in (-1, 1):
            self.face([(-l1, sign * w1, lo), (l1, sign * w1, lo), (r, 0, top), (-r, 0, top)], roof, (0, sign * k, 1),
                      [(0, 0), (2 * l1 / 2.4, 0), ((l1 + r) / 2.4, run), ((l1 - r) / 2.4, run)])
            self.face([(sign * l1, -w1, lo), (sign * l1, w1, lo), (sign * r, 0, top)], roof, (sign * k, 0, 1),
                      [(0, 0), (2 * w1 / 2.4, 0), (w1 / 2.4, run)])
        self.face([(-l1, -w1, lo + .02), (l1, -w1, lo + .02), (l1, w1, lo + .02), (-l1, w1, lo + .02)], under, (0, 0, -1))


CAL, WOOD, STONE = (.985, .98, .95), (.42, .30, .21), (.66, .63, .56)


def molino(m, spec, gmin, mat, lite=False, tokens=None):
    """A La Mancha tower mill: a whitewashed drum, its row of small windows under the cap, a cone that turns with the
    sails (four lattice arms) and the tail pole that turns it."""
    k = Kit(m, spec, gmin, mat, lite)
    r = float(np.clip(min(k.hl, k.hw), 2.6, 4.2))
    h, cap_h = 7.4, 3.1
    cal, dark = k.look("bne_es_house_lime", CAL), k.look("bne_fr_house_wood", (.23, .20, .18))
    roof, wood = k.look("bne_fr_house_slate", (.33, .32, .31)), k.look("bne_fr_house_wood", WOOD)
    k.drum(r * 1.03, r * .97, k.foot, k.g + h, cal, 20)
    k.drum(r * 1.12, .02, k.g + h, k.g + h + cap_h, roof, 20)
    k.drum(r * .97, r * 1.12, k.g + h - .12, k.g + h, wood, 20)
    if not lite:
        for j in range(12):             # (the small windows the miller read the wind through)
            a = 2 * math.pi * (j + .5) / 12
            c, s = dmath.cos(a), dmath.sin(a)
            q, t = r * .985, .17
            k.face([(c * q - s * -t, s * q + c * -t, k.g + h - 1.0), (c * q - s * t, s * q + c * t, k.g + h - 1.0),
                    (c * q - s * t, s * q + c * t, k.g + h - .62), (c * q - s * -t, s * q + c * -t, k.g + h - .62)],
                   dark, (c, s, 0))
    k.face([(-.55, -r * 1.035, k.g), (.55, -r * 1.035, k.g), (.55, -r * 1.025, k.g + 2.), (-.55, -r * 1.025, k.g + 2.)],
           dark, (0, -1, 0))
    # the shaft out of the cap, a little up, and its four sails turned 30 degrees (parked)
    hub_s, hub_z = r * 1.12 + .95, k.g + h + .95
    k.box(-.6, hub_s + .2, -.17, .17, hub_z - .17, hub_z + .17, wood)
    arm, half = 7.6, 1.0
    from landmarks import beam
    for j in range(4):
        a = math.radians(30. + 90. * j)
        c, s = dmath.cos(a), dmath.sin(a)

        def at(along, across):
            return k.p(hub_s, along * c - across * s, hub_z + along * s + across * c)
        beam(m, at(.1, 0.), at(arm, 0.), .17, wood)
        for side in (-half, half):
            beam(m, at(1.5, side), at(arm, side), .07, wood)
        for x in np.linspace(1.5, arm, 4 if lite else 12).tolist():
            beam(m, at(x, -half), at(x, half), .06, wood)
    beam(m, k.p(-r * 1.05, 0., k.g + h + .4), k.p(-r - 5.2, 0., k.g + .3), .20, wood)


def horreo(m, spec, gmin, mat, lite=False, tokens=None):
    """The Asturian horreo (a panera when long): a chestnut chamber on stone-capped posts under a hipped tile roof."""
    k = Kit(m, spec, gmin, mat, lite)
    L, W = float(np.clip(k.hl, 2.1, 6.5)), float(np.clip(k.hw, 2.0, 4.0))
    stone, wood = k.look("bne_fr_house_stone", STONE), k.look("bne_fr_house_wood", (.40, .27, .18))
    dark, tile = k.look("bne_fr_house_wood", (.30, .21, .15)), k.look("bne_fr_house_canal", (.76, .47, .33))
    n = max(2, int(round(2 * L / 3.6)) + 1)
    for s in np.linspace(-L + .35, L - .35, n).tolist():
        for t in (-W + .35, W - .35):
            k.drum(.33, .20, k.foot if lite else k.g - 1., k.g + 1.75, stone, 8, s, t)      # the pegollo
            k.box(s - .46, s + .46, t - .46, t + .46, k.g + 1.75, k.g + 1.88, stone)        # the muela, against the mice
    z = k.g + 1.88
    for t in (-W + .30, W - .30):
        k.box(-L, L, t - .14, t + .14, z, z + .28, dark)
    for s in (-L + .30, L - .30):
        k.box(s - .14, s + .14, -W, W, z, z + .28, dark)
    z += .28
    k.box(-L + .12, L - .12, -W + .12, W - .12, z, z + 1.95, wood)
    if not lite:                                # the corridor round it, its rail, the door and the stair
        for sign in (-1, 1):
            k.box(-L - .55, L + .55, sign * (W + .2) - .36, sign * (W + .2) + .36, z - .08, z, dark)
            k.box(-L - .55, L + .55, sign * (W + .52) - .03, sign * (W + .52) + .03, z + .78, z + .85, dark)
            for s in np.linspace(-L - .5, L + .5, int(2 * L / .45) + 2).tolist():
                k.box(s - .025, s + .025, sign * (W + .52) - .02, sign * (W + .52) + .02, z, z + .80, wood)
        k.face([(-.45, -W + .10, z + .05), (.45, -W + .10, z + .05), (.45, -W + .10, z + 1.75), (-.45, -W + .10, z + 1.75)],
               dark, (0, -1, 0))
        for j in range(8):
            k.box(L + .9 + .28 * j, L + 1.18 + .28 * j, -.55, .55, k.g - .5, k.g + 1.85 - .24 * j, stone)
    k.hip(L, W, z + 1.95, W * .62, .85, tile, dark)


def horreo_gallego(m, spec, gmin, mat, lite=False, tokens=None):
    """Galicia's: a long narrow granite and slatted chamber on posts, a gable at each end with its cross and pinnacle."""
    k = Kit(m, spec, gmin, mat, lite)
    L, W = float(np.clip(k.hl, 1.6, 18.)), float(np.clip(k.hw, .75, 1.35))
    stone, wood = k.look("bne_es_house_ashlar", (.66, .65, .61)), k.look("bne_fr_house_wood", (.46, .33, .23))
    roof = k.look("bne_fr_house_canal", (.72, .46, .34))
    n = max(2, int(round(2 * L / 2.6)) + 1)
    posts = np.linspace(-L + .25, L - .25, n).tolist()
    for s in posts:
        k.box(s - .20, s + .20, -W + .08, W - .08, k.foot if lite else k.g - 1., k.g + .95, stone)
        k.box(s - .42, s + .42, -W - .18, W + .18, k.g + .95, k.g + 1.08, stone)        # the tornarratos
    z = k.g + 1.08
    k.box(-L, L, -W, W, z, z + .22, stone)
    top = z + 1.95
    for s in (-L + .13, L - .13) + (() if lite else tuple(posts[1:-1])):
        k.box(s - .13, s + .13, -W, W, z + .22, top, stone)
    k.box(-L + .2, L - .2, -W + .10, W - .10, z + .22, top, wood)
    if not lite:                                # the slats that let the maize dry
        dark = k.look("bne_fr_house_wood", (.20, .15, .11))
        for sign in (-1, 1):
            t = sign * (W - .085)
            for s in np.linspace(-L + .35, L - .35, int((2 * L - .7) / .16) + 1).tolist():
                k.face([(s - .022, t, z + .30), (s + .022, t, z + .30), (s + .022, t, top - .08), (s - .022, t, top - .08)],
                       dark, (0, sign, 0))
    k.box(-L, L, -W - .05, W + .05, top, top + .14, stone)
    rise = W * .75
    k.gable(L, W, top + .14, rise, .22, roof, stone)
    peak = top + .14 + rise
    k.box(-L + .06, -L + .24, -.06, .06, peak, peak + .62, stone)               # the cross ...
    k.box(-L + .06, -L + .24, -.22, .22, peak + .32, peak + .44, stone)
    k.drum(.13, .02, peak, peak + .62, stone, 6, L - .15, 0.)                   # ... and the pinnacle


def palomar(m, spec, gmin, mat, lite=False, tokens=None):
    """A Tierra de Campos dovecote: adobe rings stepping up to a court, each under its own tiles (round, or square on a
    square outline)."""
    k = Kit(m, spec, gmin, mat, lite)
    b = _b()
    mud, tile = k.look("bne_es_house_adobe", (.80, .64, .46)), k.look("bne_fr_house_canal", (.74, .49, .36))
    cal, dark = k.look("bne_es_house_lime", (.93, .89, .80)), k.look("bne_fr_house_wood", (.26, .19, .14))
    R = float(np.clip(min(k.hl, k.hw), 3.5, 9.5))
    round_ = len(k.ring) >= 7 or b._hash01(k.seed, "round") < .5
    n = 18 if round_ else 4
    turn = 0. if round_ else math.pi / 4
    scale = 1. if round_ else math.sqrt(2.)

    def ringwall(r0, r1, z0, z1, mat_, inward=False):
        pts = [(dmath.cos(turn + 2 * math.pi * j / n) * scale, dmath.sin(turn + 2 * math.pi * j / n) * scale)
               for j in range(n + 1)]
        for j in range(n):
            (a, c), (d, e) = pts[j], pts[j + 1]
            w = 2 * max(r0, r1) * dmath.sin(math.pi / n) * scale / 2.4
            h = math.sqrt((r1 - r0) * (r1 - r0) + (z1 - z0) * (z1 - z0)) / 2.4
            sign = -1 if inward else 1
            o = (a + d, c + e, 0.) if abs(r0 - r1) < .01 else (0., 0., 1.)
            k.face([(a * r0, c * r0, z0), (d * r0, e * r0, z0), (d * r1, e * r1, z1), (a * r1, c * r1, z1)], mat_,
                   (o[0] * sign, o[1] * sign, o[2]), [(j * w, 0), ((j + 1) * w, 0), ((j + 1) * w, h), (j * w, h)])
    mid, court = R * .60, R * .26
    ringwall(R, R, k.foot, k.g + 3.6, mud)
    ringwall(R + .28, mid, k.g + 3.5, k.g + 4.6, tile)              # the outer ring's tiles, falling outward
    ringwall(mid, mid, k.g + 4.0, k.g + 6.1, cal)
    ringwall(mid + .28, court, k.g + 6.0, k.g + 7.0, tile)          # ... the inner one's
    ringwall(court, court, k.g, k.g + 7.0, mud, True)
    r = R * (1.004 if round_ else 1.002)
    if not lite:
        k.face([(-.5, -r, k.g), (.5, -r, k.g), (.5, -r, k.g + 1.7), (-.5, -r, k.g + 1.7)], dark, (0, -1, 0))
        for s in (-.9, -.3, .3, .9):            # the doves' holes
            k.face([(s - .09, -mid * 1.006, k.g + 5.3), (s + .09, -mid * 1.006, k.g + 5.3),
                    (s + .09, -mid * 1.006, k.g + 5.5), (s - .09, -mid * 1.006, k.g + 5.5)], dark, (0, -1, 0))


def silo(m, spec, gmin, mat, lite=False, tokens=None):
    """A grain silo of the national network (1950s-80s): a tall pale block of cells with its pilasters, the gallery along
    the top, the lift tower at one end, the low reception bay."""
    k = Kit(m, spec, gmin, mat, lite)
    L, W = float(np.clip(k.hl, 5., 26.)), float(np.clip(k.hw, 4., 11.))
    body, trim = k.look("bne_fr_house_stucco", (.90, .88, .81)), k.look("bne_fr_house_stucco", (.76, .73, .66))
    tile, dark = k.look("bne_fr_house_canal", (.73, .47, .35)), k.look("bne_fr_house_glass", (.22, .25, .27))
    h = 17.5
    s1 = L - min(5.5, L * .45)                  # (the lift tower takes this end)
    k.box(-L, s1, -W, W, k.foot, k.g + h, body)
    n = max(2, int(round((s1 + L) / 3.2)))
    for j in range(n + 1):
        s = -L + (s1 + L) * j / n
        for sign in (-1, 1):
            k.box(s - .28, s + .28, sign * W - .16, sign * W + .16, k.foot, k.g + h - .4, trim)
    k.box(-L, s1, -W * .55, W * .55, k.g + h, k.g + h + 2.7, body)
    k.box(s1, L, -W * .72, W * .72, k.foot, k.g + h + 7.5, body)
    k.box(-L - .2, s1, -W - .25, W + .25, k.g + h - .35, k.g + h, trim)
    for a, b_, w, z in ((-L, s1, W * .55, h + 2.7), (s1, L, W * .72, h + 7.5)):
        c, half = (a + b_) / 2, (b_ - a) / 2
        c0, k.c = k.c, k.c + k.u * c
        k.gable(half, w, k.g + z, w * .42, .35, tile, body)
        k.c = c0
    if not lite:
        for j in range(n):                      # the gallery's windows, the lift tower's
            s = -L + (s1 + L) * (j + .5) / n
            for sign in (-1, 1):
                t = sign * (W * .55 + .02)
                k.face([(s - .5, t, k.g + h + .9), (s + .5, t, k.g + h + .9), (s + .5, t, k.g + h + 1.9),
                        (s - .5, t, k.g + h + 1.9)], dark, (0, sign, 0))
        for f in range(6):
            z = k.g + 2.2 + 3.7 * f
            k.face([(L + .02, -.45, z), (L + .02, .45, z), (L + .02, .45, z + 1.2), (L + .02, -.45, z + 1.2)], dark, (1, 0, 0))
        k.face([(s1 - 4., -W - .18, k.g), (s1 - 1., -W - .18, k.g), (s1 - 1., -W - .18, k.g + 3.6),
                (s1 - 4., -W - .18, k.g + 3.6)], k.look("bne_fr_house_metal", (.30, .42, .36)), (0, -1, 0))


def torre(m, spec, gmin, mat, lite=False, tokens=None):
    """A watchtower of the coast or the old frontier: battered masonry, its door up the wall, a parapet with a gun's gap."""
    k = Kit(m, spec, gmin, mat, lite)
    r = float(np.clip(min(k.hl, k.hw), 2.6, 6.5))
    h = 11.
    stone, dark = k.look("bne_fr_house_stone", (.80, .70, .54)), k.look("bne_fr_house_wood", (.20, .16, .13))
    square = len(k.ring) <= 6 and _b()._hash01(k.seed, "square") < .45
    if square:
        k.box(-r, r, -r, r, k.foot, k.g + h, stone)
        for s in (-1, 1):
            k.box(-r, r, s * r - .25 * (1 + s), s * r + .25 * (1 - s), k.g + h, k.g + h + 1., stone)
            k.box(s * r - .25 * (1 + s), s * r + .25 * (1 - s), -r, r, k.g + h, k.g + h + 1., stone)
        q = r + .03
    else:
        k.drum(r * 1.16, r, k.foot, k.g + h * .55, stone, 18)
        k.drum(r, r * .97, k.g + h * .55, k.g + h, stone, 18, cap=stone)
        k.drum(r * 1.06, r * 1.06, k.g + h - .25, k.g + h + .95, stone, 18)
        k.drum(r * .97, r * 1.06, k.g + h - .55, k.g + h - .25, stone, 18)
        n = 9 if lite else 18
        for j in range(n):                      # (the parapet's inner side)
            a, c = 2 * math.pi * j / n, 2 * math.pi * (j + 1) / n
            i = r * .88
            k.face([(dmath.cos(a) * i, dmath.sin(a) * i, k.g + h), (dmath.cos(c) * i, dmath.sin(c) * i, k.g + h),
                    (dmath.cos(c) * i, dmath.sin(c) * i, k.g + h + .95), (dmath.cos(a) * i, dmath.sin(a) * i, k.g + h + .95)],
                   stone, (-dmath.cos(a) - dmath.cos(c), -dmath.sin(a) - dmath.sin(c), 0))
        q = r * 1.06
    if not lite:
        for z, w, t in ((k.g + 4.6, .45, 1.8), (k.g + 8.2, .22, .8)):
            k.face([(-w, -q, z), (w, -q, z), (w, -q, z + t), (-w, -q, z + t)], dark, (0, -1, 0))


def faro(m, spec, gmin, mat, lite=False, tokens=None):
    """A lighthouse: a white tapering tower, its gallery and the lantern, lit at night."""
    k = Kit(m, spec, gmin, mat, lite)
    r = float(np.clip(min(k.hl, k.hw) * .8, 2.2, 3.6))
    h = 19.
    white, stone = k.look("bne_es_house_lime", CAL), k.look("bne_es_house_ashlar", (.72, .68, .60))
    metal, dark = k.look("bne_fr_house_metal", (.62, .65, .66)), k.look("bne_fr_house_glass", (.25, .30, .33))
    k.drum(r * 1.35, r * 1.35, k.foot, k.g + 1.4, stone, 16, cap=stone)
    k.drum(r, r * .68, k.g + 1.4, k.g + h, white, 18)
    k.drum(r * .68, r * 1.05, k.g + h - .7, k.g + h, stone, 18)
    k.drum(r * 1.05, r * 1.05, k.g + h, k.g + h + .18, stone, 18, cap=stone)
    k.drum(r * .50, r * .50, k.g + h + .18, k.g + h + 1., white, 12)
    k.drum(r * .50, r * .50, k.g + h + 1., k.g + h + 2.8, dark, 12)
    k.drum(r * .60, .02, k.g + h + 2.8, k.g + h + 4., metal, 12)
    lamp = (tokens or {}).get("lamp")
    if lamp is not None:                        # (the lens: a point of light after dusk, as the landmarks' lamps)
        import landmarks
        landmarks.lamp(m, k.p(0., 0., k.g + h + 1.9), r * .56, lamp)
    if not lite:
        n = 14
        for j in range(n):
            a = 2 * math.pi * j / n
            k.box(dmath.cos(a) * r * 1.0 - .03, dmath.cos(a) * r * 1.0 + .03, dmath.sin(a) * r * 1.0 - .03,
                  dmath.sin(a) * r * 1.0 + .03, k.g + h + .18, k.g + h + 1.1, metal)
        k.drum(r * 1.02, r * 1.02, k.g + h + 1.05, k.g + h + 1.13, metal, 18)
        for z in (3., 8., 13.):
            q = r * (1. - .32 * z / (h - 1.4)) + .03
            k.face([(-.28, -q, k.g + 1.4 + z), (.28, -q, k.g + 1.4 + z), (.28, -q + .02, k.g + 2.5 + z),
                    (-.28, -q + .02, k.g + 2.5 + z)], dark, (0, -1, 0))


def plaza_toros(m, spec, gmin, mat, lite=False, tokens=None):
    """A bullring: the whitewashed outer ring with its ochre arches, the roofed gallery, the stands down to the red
    barrier and the yellow sand."""
    k = Kit(m, spec, gmin, mat, lite)
    R = float(np.clip((k.hl + k.hw) / 2, 16., 60.))
    arena = float(np.clip(R * .62, 12., 30.)) if R > 22. else R * .68
    n = 24 if lite else 48
    h = float(np.clip(R * .24, 5.5, 11.))
    cal, ochre = k.look("bne_es_house_lime", CAL), k.look("bne_fr_house_stucco", (.84, .63, .27))
    tile, step = k.look("bne_fr_house_canal", (.76, .49, .35)), k.look("bne_fr_house_stucco", (.80, .76, .68))
    red, sand = k.look("bne_fr_house_wood", (.55, .12, .10)), k.look("bne_fr_house_stucco", (.86, .72, .42))
    dark = k.look("bne_fr_house_wood", (.24, .17, .12))
    cs = [(dmath.cos(2 * math.pi * j / n), dmath.sin(2 * math.pi * j / n)) for j in range(n + 1)]

    def band(r0, z0, r1, z1, mat_, out):
        w = 2 * math.pi * max(r0, r1) / n / 2.4
        d = math.sqrt((r1 - r0) * (r1 - r0) + (z1 - z0) * (z1 - z0)) / 2.4
        for j in range(n):
            (a, b_), (c, e) = cs[j], cs[j + 1]
            o = (0, 0, 1) if out == 0 else ((a + c) * out, (b_ + e) * out, 0)
            k.face([(a * r0, b_ * r0, z0), (c * r0, e * r0, z0), (c * r1, e * r1, z1), (a * r1, b_ * r1, z1)], mat_, o,
                   [(j * w, 0), ((j + 1) * w, 0), ((j + 1) * w, d), (j * w, d)])
    g, gal = k.g, R - 4.2
    band(R, k.foot, R, g + h, cal, 1)
    band(R + .35, g + h - .1, gal, g + h + 1.1, tile, 0)
    rows = 3 if lite else 8
    r0, z0 = gal, g + h - 2.6
    band(gal, z0, gal, g + h + 1., cal, -1)
    for j in range(rows):                       # the stands, row by row
        r1 = gal + (arena + 2.2 - gal) * (j + 1) / rows
        z1 = z0 + (g + 1.6 - (g + h - 2.6)) / rows
        band(r0, z0, r1, z0, step, 0)
        band(r1, z0, r1, z1, step, -1)
        r0, z0 = r1, z1
    band(arena + 2.2, g + 1.6, arena + 2.2, g, step, -1)
    band(arena + 2.2, g + .03, arena, g + .03, sand, 0)
    band(arena, g, arena, g + 1.45, red, -1)
    band(arena + .12, g, arena + .12, g + 1.45, red, 1)
    m.poly([k.p(a * arena, b_ * arena, g + .04) for a, b_ in cs[:-1]], [(a * arena / 2.4, b_ * arena / 2.4) for a, b_ in cs[:-1]],
           sand)
    for j in range(0, n, 2) if not lite else ():        # an arch every other bay: ochre round a dark opening
        a = 2 * math.pi * (j + .5) / n
        c, s = dmath.cos(a), dmath.sin(a)
        rr = R * dmath.cos(math.pi / n)
        for half, top_, off, mt in ((1.15, 3.6, .04, ochre), (.8, 3.1, .07, dark)):
            q = rr + off
            pts = [(-half, 0.), (half, 0.), (half, top_ - half)] + \
                [(half * dmath.cos(math.pi * i / 6), top_ - half + half * dmath.sin(math.pi * i / 6)) for i in range(1, 6)] + \
                [(-half, top_ - half)]
            k.face([(c * q - s * x, s * q + c * x, g + z) for x, z in pts], mt, (c, s, 0), [(x / 2.4, z / 2.4) for x, z in pts])
    band(R + .03, g + h - .55, R + .03, g + h - .15, ochre, 1)


def _solid(h, round_=False):
    """A model's collision: a box or drum over its outline to height h."""
    def make(m, spec, gmin, mat):
        k = Kit(m, spec, gmin, mat, True)
        if round_:
            r = float(min(k.hl, k.hw))
            k.drum(r, r, k.foot, k.g + h, mat, 16, cap=mat)
        else:
            k.box(-k.hl, k.hl, -k.hw, k.hw, k.foot, k.g + h, mat)
    return make


def _lite(build):
    """A collision made of the model's far mesh (posts to walk between, a ring to drive into)."""
    return lambda m, spec, gmin, mat: build(m, spec, gmin, mat, True)


# landmarks.BUILDERS' rows: (model, collision, height, colour, material)
BUILDERS = {
    "es_molino": (molino, _solid(10., True), 10.5, (245, 243, 236, 255), "stone"),
    "es_horreo": (horreo, _lite(horreo), 6., (110, 80, 56, 255), "stone"),
    "es_horreo_gallego": (horreo_gallego, _lite(horreo_gallego), 4.4, (168, 165, 155, 255), "stone"),
    "es_palomar": (palomar, _solid(4.5), 7., (204, 163, 117, 255), "stone"),
    "es_silo": (silo, _solid(19.), 26., (230, 224, 206, 255), "stone"),
    "es_torre": (torre, _solid(11.), 12., (204, 178, 138, 255), "stone"),
    "es_faro": (faro, _solid(19., True), 23., (245, 243, 236, 255), "stone"),
    "es_plaza_toros": (plaza_toros, _lite(plaza_toros), 11., (245, 243, 236, 255), "stone"),
}
