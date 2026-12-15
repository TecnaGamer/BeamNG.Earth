"""Draws the generated Spanish houses and traditional buildings outside BeamNG (CPU z-buffer), with their own textures:

    python3 tools/preview_spain.py HOUSES.png [TRADITIONAL.png [TOWNS.png [ZONES.png]]]

A check of geometry, colours and textures; not a screenshot of the game.
"""
import os
import sys
from pathlib import Path

os.environ["BNE_ES_HOUSES"] = "on"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools")]
import numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

import buildings as b  # noqa: E402

SOURCES = ROOT / "mod/texture_sources/levels/beamng_earth/art/shapes/beamngEarth"
TEX = {f"bne_{k}_house_{p.name.split('.')[0]}": np.asarray(Image.open(p).convert("RGBA"), np.float32) / 255
       for k in ("fr", "es") for p in sorted((SOURCES / f"{k}_houses").glob("*.color.webp"))}


def _window_sheet(wall, brick=None):
    """A stand-in for the game's window sheets (its own files, not here): four bands of plain windows, the last brick."""
    t = np.ones((512, 512, 4), np.float32)
    t[..., :3] = wall
    t[384:, :, :3] = brick or wall
    for k, n in enumerate((3, 4, 5, 5)):
        for j in range(n):
            x, w = (j + .5) * 512 / n, 512 / n * .24
            t[128 * k + 34:128 * k + 98, int(x - w):int(x + w), :3] = .95
            t[128 * k + 38:128 * k + 94, int(x - w) + 4:int(x + w) - 4, :3] = (.34, .39, .42)
    return t


TEX.update({"bne_bld_facade": _window_sheet(.93, (.72, .40, .28)), "bne_bld_shop": _window_sheet(.55),
            "bne_bld_roof_tiles": TEX["bne_fr_house_canal"] * np.array([.80, .50, .36, 1.], np.float32)})


def _mips(t):
    out = [t]
    while out[-1].shape[0] > 4:
        a = out[-1]
        out.append((a[::2, ::2] + a[1::2, ::2] + a[::2, 1::2] + a[1::2, 1::2]) / 4)
    return out


TEX = {k: _mips(v) for k, v in TEX.items()}
CUT_OUT = ("bne_es_house_forja", "bne_es_house_barrote", "bne_es_house_balaustre")


def render(mesh, size=(640, 470), view=(.50, -.92, .40), pad=1.08):
    """One mesh (buildings.build's) on a pale ground, orthographic, lit from the south-west."""
    P, UV, T, M, mats, C = (np.asarray(x) if i != 4 else x for i, x in enumerate(mesh[:6]))
    P, C = P.astype(float), C.astype(float)[:, :3] / 255
    cam = np.array(view) / np.linalg.norm(view)
    right = np.cross([0, 0, 1.], cam)
    right /= np.linalg.norm(right)
    up = np.cross(cam, right)
    seen = np.c_[P[:, :2], np.maximum(P[:, 2], 0.)]
    q = np.c_[seen @ right, seen @ up]
    lo, hi = q.min(0), q.max(0)
    W, H = size
    scale = min(W / ((hi[0] - lo[0]) * pad + 1.5), H / ((hi[1] - lo[1]) * pad + 1.5))
    mid = (lo + hi) / 2
    light = np.array([-.45, -.62, .95]) / np.linalg.norm([-.45, -.62, .95])
    g = max(60., float(np.ptp(P[:, :2], axis=0).max()))
    c0 = (P.min(0) + P.max(0)) / 2
    n = len(P)
    P = np.vstack([P, [[c0[0] - g, c0[1] - g, 0], [c0[0] + g, c0[1] - g, 0], [c0[0] + g, c0[1] + g, 0],
                       [c0[0] - g, c0[1] + g, 0]]])
    UV = np.vstack([UV, np.zeros((4, 2))])
    C = np.vstack([C, np.tile([.80, .77, .68], (4, 1))])
    T = np.vstack([T, [[n, n + 1, n + 2], [n, n + 2, n + 3]]])
    M = np.concatenate([M, [-1, -1]])

    def project(X, r, u, centre, s):
        return np.c_[W / 2 + (X @ r - centre[0]) * s, H / 2 - (X @ u - centre[1]) * s]
    S, Z = project(P, right, up, mid, scale), P @ cam
    img = np.full((H, W, 3), .97)
    depth = np.full((H, W), -1e9)
    world = np.zeros((H, W, 3))
    # (the sun's own depth map: cast shadows)
    lr = np.cross([0, 0, 1.], light)
    lr /= np.linalg.norm(lr)
    lu = np.cross(light, lr)
    ext = max(np.ptp(seen @ lr), np.ptp(seen @ lu)) * 1.15
    sm = int(np.clip(ext * 12, 700, 3000))
    bias = .16 + 1.5 * ext / sm
    smap = np.full((sm, sm), -1e9)
    lc = ((seen @ lr).min() + (seen @ lr).max()) / 2, ((seen @ lu).min() + (seen @ lu).max()) / 2

    def raster(ss, shape, fn):
        lo_ = np.maximum(np.floor(ss.min(0)).astype(int), 0)
        hi_ = np.minimum(np.ceil(ss.max(0)).astype(int), [shape[1] - 1, shape[0] - 1])
        if (hi_ < lo_).any():
            return
        a, e, f = ss
        den = (e[1] - f[1]) * (a[0] - f[0]) + (f[0] - e[0]) * (a[1] - f[1])
        if abs(den) < 1e-9:
            return
        yy, xx = np.mgrid[lo_[1]:hi_[1] + 1, lo_[0]:hi_[0] + 1]
        w0 = ((e[1] - f[1]) * (xx + .5 - f[0]) + (f[0] - e[0]) * (yy + .5 - f[1])) / den
        w1 = ((f[1] - a[1]) * (xx + .5 - f[0]) + (a[0] - f[0]) * (yy + .5 - f[1])) / den
        w = np.stack([w0, w1, 1 - w0 - w1], -1)
        ok = (w >= -1e-7).all(-1)
        if ok.any():
            fn(yy[ok], xx[ok], w[ok])
    LS = np.c_[sm / 2 + (P @ lr - lc[0]) * sm / ext, sm / 2 - (P @ lu - lc[1]) * sm / ext]
    LZ = P @ light
    for tri, mid_ in zip(T, M):
        if mid_ >= 0 and mats[int(mid_)] not in CUT_OUT:
            def put(yy, xx, w, tri=tri):
                z = w @ LZ[tri]
                np.maximum.at(smap, (yy, xx), z)
            raster(LS[tri], smap.shape, put)
    for tri, mid_ in zip(T, M):
        pp = P[tri]
        nrm = np.cross(pp[1] - pp[0], pp[2] - pp[0])
        ln = np.linalg.norm(nrm)
        if ln < 1e-9:
            continue
        if nrm @ cam <= 0:
            if mid_ < 0 or mats[int(mid_)] not in CUT_OUT + ("bne_es_house_toldo",):
                continue
            nrm = -nrm                          # (a doubleSided material)
        nrm /= ln

        def put(yy, xx, w, tri=tri, mid_=mid_, nrm=nrm):
            z = w @ Z[tri]
            near = z > depth[yy, xx] + 1e-6
            if not near.any():
                return
            yy, xx, w, z = yy[near], xx[near], w[near], z[near]
            col = w @ C[tri]
            tex = TEX.get(mats[int(mid_)] if mid_ >= 0 else "")
            if tex is not None:
                uv = w @ UV[tri]
                (a, e, f), (ta, te, tf) = S[tri], UV[tri] * tex[0].shape[0]     # (the texels under a pixel: its mip)
                area = abs((e[0] - a[0]) * (f[1] - a[1]) - (f[0] - a[0]) * (e[1] - a[1]))
                texels = abs((te[0] - ta[0]) * (tf[1] - ta[1]) - (tf[0] - ta[0]) * (te[1] - ta[1]))
                level = int(np.clip(round(.5 * np.log2(max(texels, 1e-9) / max(area, 1e-9))), 0, len(tex) - 1))
                tx = tex[level]
                side = tx.shape[0]
                texel = tx[(np.floor((1 - uv[:, 1]) * side).astype(int)) % side, (np.floor(uv[:, 0] * side).astype(int)) % side]
                col = col * texel[:, :3]
                solid = texel[:, 3] > .35       # (a railing, cut out by its alpha)
                if not solid.all():
                    yy, xx, w, z, col = yy[solid], xx[solid], w[solid], z[solid], col[solid]
                    if not len(yy):
                        return
            X = w @ P[tri]
            sx = np.clip((sm / 2 + (X @ lr - lc[0]) * sm / ext).astype(int), 0, sm - 1)
            sy = np.clip((sm / 2 - (X @ lu - lc[1]) * sm / ext).astype(int), 0, sm - 1)
            lit = np.where(X @ light < smap[sy, sx] - bias, 0., 1.) * max(0., nrm @ light)
            shade = .50 + .10 * nrm[2] + .50 * lit
            img[yy, xx] = col * shade[:, None]
            depth[yy, xx] = z
        raster(S[tri], img.shape, put)
    return Image.fromarray((np.clip(img, 0, 1) ** (1 / 1.12) * 255).astype(np.uint8))


# (label, lat, lon, altitude, footprint w x d, storeys, neighbours, what its fr_house must have)
HOUSES = [
    ("Galicia · granito y galería", 42.88, -8.54, 260, 9, 10, 2, 1, dict(family="granite", front="gallery", shutters="")),
    ("Asturias · solana y revoco", 43.36, -5.85, 230, 11, 8, 2, 0, dict(family="render", front="solana")),
    ("País Vasco · caserío", 43.17, -2.40, 200, 14, 13, 2, 0, dict(family="frame")),
    ("Pirineo · piedra y pizarra", 42.63, .55, 1300, 10, 9, 2, 0, dict(family="stone", round_chimney=True, roof="slate")),
    ("Tierra de Campos · adobe", 42.01, -4.75, 780, 12, 8, 1, 0, dict(family="adobe", shutters="")),
    ("Salamanca · sillería dorada", 40.96, -5.66, 800, 9, 11, 2, 1, dict(family="ashlar", front="iron", shutters="")),
    ("Guadalajara · arquitectura negra", 41.12, -3.35, 1150, 10, 8, 2, 0, dict(family="slatewall", shutters="", roof="slate")),
    ("Madrid · ladrillo y persiana", 40.33, -3.77, 690, 11, 9, 2, 0, dict(family="brick", shutters="roller")),
    ("La Mancha · cal y zócalo añil", 39.45, -3.61, 750, 13, 9, 1, 1, dict(family="lime", plinth="0.239")),
    ("La Vera · entramado", 40.12, -5.55, 600, 8, 11, 3, 1, dict(family="frame", front="solana")),
    ("Cataluña · masía", 41.93, 2.25, 520, 15, 11, 2, 0, dict(family="stone", arch=True)),
    ("Levante · zócalo de azulejo", 39.47, -.33, 55, 7, 12, 2, 1, dict(front="iron", plinth="azulejo")),
    ("Andalucía · cal, albero y reja", 37.38, -5.5, 80, 8, 12, 2, 1, dict(family="lime", front="iron", grille=True, plinth="0.843", surround=True)),
    ("Alpujarra · launa y chimenea", 36.95, -3.35, 1400, 9, 9, 2, 1, dict(family="lime", round_chimney=True)),
    ("Mallorca · marés y persianas", 39.75, 2.72, 120, 12, 10, 2, 0, dict(family="ashlar", shutters="wood")),
    ("Canarias · balcón de tea", 28.49, -16.32, 560, 10, 11, 2, 1, dict(family="render", front="canary", shutters="")),
]


def house(lat, lon, alt, w, d, floors, neighbours, want):
    ring = np.array([[0, 0], [w, 0], [w, d], [0, d]], float)
    for seed in range(4000):
        spec = b.plan(ring, {"class": "house", "num_floors": floors, "seed_id": f"p{seed}", "_fr_altitude": alt,
                             "_fr_neighbours": neighbours}, neighbours=neighbours, lat=lat, lon=lon)
        st = spec.fr_house
        if st and all(v in str(spec.roof_mat if k == "roof" else st[k]) if k in ("plinth", "roof") else st[k] == v
                      for k, v in want.items()) \
                and (spec.roof == "flat") == (st["region"] in {"alpujarra", "pitiusas"}):
            r = b.drawn_ring(spec)      # (the street to the south)
            e = [r[(i + 1) % 4] - r[i] for i in range(4)]
            i = min(range(4), key=lambda i: -e[i][0] / np.hypot(*e[i]))
            spec.door = (i, float(np.hypot(*e[i])) * (.25 if w < 9 else .5))
            return spec
    raise SystemExit(f"no such house: {lat} {lon} {want}")


# A street front a city: (type, year, width, storeys), the same plots in each; Zaragoza has no profile of its own
STREET = (("casco", 1890, 6.5, 5), ("casco", 1900, 7, 4), ("ensanche", 1905, 14, 7), ("ensanche", 1915, 12, 6),
          ("ensanche", 1925, 16, 7), ("popular", 1925, 7, 2), ("popular", 1930, 6.5, 3), ("bloque", 1965, 14, 8),
          ("bloque", 1972, 18, 7), ("pau", 2005, 22, 6))
TOWNS = [("Barcelona", 41.3935, 2.1650, 45, 1), ("Madrid", 40.4270, -3.6830, 690, 5), ("València", 39.4640, -.3680, 15, 2),
         ("Zaragoza, fuera del casco (sin perfil: tipos nacionales y el aspecto de su zona)", 41.6430, -.8900, 210, 4)]

# The zones' town looks where no city has a profile (es_typology.json's zones), in an old town (old_towns) or an
# ensanche: (label, lat, lon, altitude, first seed, plots)
CASCO = (("casco", 1880, 7, 4), ("casco", 1890, 9, 5), ("casco", 1900, 6.5, 3), ("casco", 1910, 10, 5),
         ("casco", 1925, 8, 4), ("bloque", 1968, 14, 7))
ENSANCHE = (("ensanche", 1905, 14, 7), ("ensanche", 1915, 12, 6), ("ensanche", 1925, 16, 7), ("posguerra", 1950, 13, 6),
            ("bloque", 1968, 18, 8))
ZONE_TOWNS = [("Sevilla · casco: cal, albero, forja", 37.3900, -5.9930, 10, 11, CASCO),
              ("A Coruña · casco: galerías, granito", 43.3693, -8.3990, 10, 12, CASCO),
              ("Bilbao · ensanche: miradores, sillería", 43.2630, -2.9350, 20, 13, ENSANCHE),
              ("Las Palmas · Vegueta: color, balcón de madera", 28.1000, -15.4140, 10, 14, CASCO),
              ("Palma · casco: marés, persiana verde", 39.5705, 2.6495, 20, 15, CASCO),
              ("Zaragoza · casco: ladrillo", 41.6520, -.8800, 210, 16, CASCO),
              ("Melilla · ensanche modernista", 35.2930, -2.9410, 20, 17, ENSANCHE),
              ("Benidorm · costa turística: terrazas, vidrio, toldos", 38.5370, -.1240, 10, 18,
               (("bloque", 1968, 18, 8), ("pau", 1985, 22, 9), ("torre", 1975, 20, 18), ("bloque", 1972, 16, 10)))]


def street(lat, lon, alt, first, plots=STREET, depth=15.):
    """[(Spec, 0, 0)] of a row of town buildings on a street to the south: the first seeds that give each type."""
    out, x = [], 0.
    for k, (kind, year, w, floors) in enumerate(plots):
        ring = np.array([[x, 0], [x + w, 0], [x + w, depth], [x, depth]], float)
        for seed in range(500):
            spec = b.plan(ring, {"class": "apartments", "num_floors": floors, "seed_id": f"s{first}-{k}-{seed}",
                                 "_fr_neighbours": 2, "_fr_altitude": alt, "_osm_year": year,
                                 "_es_party": {1: True, 3: True}}, neighbours=2, lat=lat, lon=lon)
            if (spec.fr_house or {}).get("town") == kind:
                break
        else:
            raise SystemExit(f"no such building: {lat} {lon} {kind}")
        spec.street, spec.door = (0,), (0, w * (.5 if w >= 9 else .24))
        out.append((spec, 0., 0.))
        x += w
    return out


def sheet(cells, title, path, cols=4, size=(640, 470)):
    font = ROOT / "tools/fonts/DejaVuSans-Bold.ttf"
    big, small = ImageFont.truetype(str(font), 38), ImageFont.truetype(str(font), 23)
    rows = -(-len(cells) // cols)
    im = Image.new("RGB", (cols * size[0], 90 + rows * (size[1] + 46)), "#f7f7f7")
    d = ImageDraw.Draw(im)
    d.text((24, 22), title, font=big, fill="#20303a")
    for i, (label, pic) in enumerate(cells):
        x, y = i % cols * size[0], 90 + i // cols * (size[1] + 46)
        im.paste(pic, (x, y))
        d.text((x + 18, y + size[1] + 8), label, font=small, fill="#20303a")
    im.save(path)


# (label, model, outline)
def _round(r, n=14):
    return [(r * np.cos(2 * np.pi * k / n), r * np.sin(2 * np.pi * k / n)) for k in range(n)]


def _rect(w, d):
    return [(-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, d / 2), (-w / 2, d / 2)]


TRADITIONAL = [
    ("Molino de viento · La Mancha", "es_molino", _round(3.6)),
    ("Hórreo asturiano", "es_horreo", _rect(5.8, 5.4)),
    ("Hórreo gallego", "es_horreo_gallego", _rect(7.5, 1.9)),
    ("Palomar · Tierra de Campos", "es_palomar", _round(6.2)),
    ("Silo de la Red Nacional", "es_silo", _rect(27, 13)),
    ("Torre vigía", "es_torre", _round(4.)),
    ("Faro", "es_faro", _round(3.4)),
    ("Plaza de toros", "es_plaza_toros", _round(34., 40)),
]


def model(name, ring, lite=False):
    return b.build([(b.landmark_spec(np.array(ring, float), name), 0., 0.)], lite)


if __name__ == "__main__":
    if len(sys.argv) > 4:
        sheet([(label, render(b.build(street(*at)), (2300, 640), (.16, -.95, .12))) for label, *at in ZONE_TOWNS],
              "Cascos y ensanches por zona, sin perfil de ciudad (render fuera del juego)", sys.argv[4], cols=1,
              size=(2300, 640))
    if len(sys.argv) > 3:
        sheet([(label, render(b.build(street(*at)), (2300, 640), (.16, -.95, .12))) for label, *at in TOWNS],
              "Frentes de calle por tipología y ciudad (render fuera del juego)", sys.argv[3], cols=1, size=(2300, 640))
    if len(sys.argv) > 2:
        sheet([(label, render(model(name, ring), view=(.50, -.92, .75 if "toros" in name else .30)))
               for label, name, ring in TRADITIONAL],
              "Construcciones tradicionales localizadas (render fuera del juego)", sys.argv[2])
    cells = [(label, render(b.build([(house(*rest), 0., 0.)]))) for label, *rest in HOUSES]
    sheet(cells, "Casas por zona · geometría y texturas generadas (render fuera del juego)", sys.argv[1])
