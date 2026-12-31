"""Makes the winter road details' masks and rut textures (mod/beamng_earth/art/beamngEarth/wintergrip/*.png): procedural, nothing copied from the game.

The decals take their colour and normal maps from the game's install (stock decal textures, referenced by path); only
these masks and the ruts' colour are ours. A DecalRoad maps U across the road (x here) and V along it (y here), V repeating every
textureLength metres:
  spot_*.png   one spot each (textureLength = the spot's length): an irregular patch fading out at every border, so a
               spot has no hard rectangular ends
  deck_snow_b.png, deck_snow_r.png  packed snow for Earth's snowy road decks (no streaks), seamless both ways
  rut_N_c.png, _a, _n, _r, _o  colour, opacity, normals, roughness and occlusion of a snowy road of N lanes: packed
               snow with two dark sunk wheel tracks per lane, seamless along V (they repeat along the road)

Run: python tools/make_textures.py   (numpy, Pillow)
"""
import os
import numpy as np
from PIL import Image

OUT = os.path.join(os.path.dirname(__file__), '..', 'mod', 'beamng_earth', 'art', 'beamngEarth', 'wintergrip')
rng = np.random.default_rng(20261213)


def smooth(t):
    return t * t * (3 - 2 * t)


def value_noise(h, w, cy, cx, wrap_y=False):
    """Value noise h x w from a cy x cx grid (cy cells along y; wrap_y: seamless top to bottom)."""
    g = rng.random((cy + 1, cx + 1))
    if wrap_y:
        g[cy, :] = g[0, :]
    ys = np.linspace(0, cy, h, endpoint=not wrap_y)
    xs = np.linspace(0, cx, w)
    y0 = np.minimum(np.floor(ys).astype(int), cy - 1)
    x0 = np.minimum(np.floor(xs).astype(int), cx - 1)
    ty = smooth(ys - y0)[:, None]
    tx = smooth(xs - x0)[None, :]
    a = g[y0][:, x0]
    b = g[y0][:, x0 + 1]
    c = g[y0 + 1][:, x0]
    d = g[y0 + 1][:, x0 + 1]
    return (a * (1 - tx) + b * tx) * (1 - ty) + (c * (1 - tx) + d * tx) * ty


def fbm(h, w, cy, cx, octaves=4, wrap_y=False):
    out = np.zeros((h, w))
    amp, tot = 1.0, 0.0
    for o in range(octaves):
        out += amp * value_noise(h, w, cy * 2 ** o, cx * 2 ** o, wrap_y)
        tot += amp
        amp *= 0.5
    return out / tot


def envelope(h, w, edge=0.18, wobble=0.35):
    """1 inside, falling to 0 at every border, the border itself wobbling (an irregular patch)."""
    y = np.linspace(0, 1, h)[:, None]
    x = np.linspace(0, 1, w)[None, :]
    d = np.minimum(np.minimum(x, 1 - x) * 1.0, np.minimum(y, 1 - y))
    n = fbm(h, w, 3, 2, 3)
    d = d - wobble * edge * (n - 0.5) * 2
    hard = np.clip(np.minimum(np.minimum(x, 1 - x), np.minimum(y, 1 - y)) / 0.05, 0, 1)   # (0 at the very border)
    return np.clip(d / edge, 0, 1) ** 1.5 * hard


def contrast(a, lo, hi):
    return np.clip((a - lo) / (hi - lo), 0, 1)


def save(name, a):
    a = np.clip(a, 0, 1)
    Image.fromarray((a * 255 + 0.5).astype(np.uint8), 'L').save(os.path.join(OUT, name))
    print(name, a.shape, round(float(a.mean()), 3))


def main():
    os.makedirs(OUT, exist_ok=True)
    H, W = 512, 256
    # drift: wisps of snow blown across the road (streaks along x), broken up
    streak = fbm(H, W, 40, 2, 3)                   # (fine along y, long along x: across the road)
    breakup = fbm(H, W, 6, 4, 4)
    drift = contrast(streak * 0.6 + breakup * 0.7, 0.45, 0.85) * envelope(H, W, 0.22)
    save('spot_drift_o.png', drift)
    # ice: a smooth sheet with a few holes, soft edge
    ice = contrast(fbm(H, W, 4, 3, 4), 0.25, 0.55) * envelope(H, W, 0.25)
    save('spot_ice_o.png', ice)
    # slush: blotches
    slush = contrast(fbm(H, W, 10, 6, 4), 0.38, 0.7) * envelope(H, W, 0.2)
    save('spot_slush_o.png', slush)
    # bare tracks: streaks along the road (y), darker in the middle
    along = fbm(H, W, 3, 24, 3)
    bare = contrast(along * 0.7 + fbm(H, W, 6, 4, 3) * 0.5, 0.4, 0.75) * envelope(H, W, 0.2)
    save('spot_bare_o.png', bare)
    # sand: grains, denser in the middle
    grains = rng.random((H, W))
    sand = (grains < 0.35 + 0.5 * fbm(H, W, 8, 6, 3)).astype(float) * 0.8
    sand = np.maximum(sand, contrast(fbm(H, W, 12, 8, 3), 0.5, 0.8) * 0.6) * envelope(H, W, 0.25)
    save('spot_sand_o.png', sand)

    # deck snow: a packed snow layer for Earth's snowy road decks in place of the stock snow road texture (whose baked
    # streaks, made for a one lane decal, run across the lanes on Earth's road meshes): even, seamless both ways
    H3 = 512
    def tile(cells, octaves):
        a = np.zeros((H3, H3))
        amp, tot = 1.0, 0.0
        for o in range(octaves):
            c = cells * 2 ** o
            g = rng.random((c, c))
            g = np.pad(g, ((0, 1), (0, 1)), mode='wrap')
            t = np.linspace(0, c, H3, endpoint=False)
            i0 = np.floor(t).astype(int)
            f = smooth(t - i0)
            gy = g[i0] * (1 - f)[:, None] + g[i0 + 1] * f[:, None]
            a += amp * (gy[:, i0] * (1 - f)[None, :] + gy[:, i0 + 1] * f[None, :])
            tot += amp
            amp *= 0.5
        return a / tot
    fine = tile(32, 4)
    broad = tile(4, 3)
    v = 0.74 + 0.12 * contrast(fine, 0.3, 0.7) + 0.08 * (broad - 0.5) * 2
    rgb = np.stack([v * 0.97, v * 0.98, v * 1.0], -1)
    Image.fromarray((np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8), 'RGB').save(os.path.join(OUT, 'deck_snow_b.png'))
    rough = 0.62 + 0.25 * contrast(fine * 0.6 + broad * 0.6, 0.3, 0.9)
    save('deck_snow_r.png', rough)
    print('deck_snow_b.png', rgb.shape)

    # ruts: the whole road width: packed snow (white, broken) with two dark wet wheel tracks per lane at 27 % and 73 %
    # of the lane (where the grip's ruts are), ~0.5 m wide, wandering a little; seamless along y (they repeat along the
    # road). Shaped as the ruts of the game's Snowy Mountain (0.41): sunk tracks with crumbled edges, snow pushed up
    # beside them, worn through to the road in places, smooth and shiny where the wheels run.
    for lanes in (1, 2, 3, 4):
        rut(lanes)
    bed()
    # a cleared road's plain asphalt under Earth's stand-in photos (asphalt.lua), one per ground photo size
    for n in (1024, 2048, 4096):
        Image.new('RGB', (n, n), (118, 115, 108)).save(os.path.join(OUT, 'asphalt_%d.png' % n), optimize=True)


def periodic(h, w, sy, sx):
    """Smooth noise 0..1, seamless both ways: features about sy x sx pixels."""
    n = np.fft.rfft2(rng.standard_normal((h, w)))
    fy = np.fft.fftfreq(h)[:, None]
    fx = np.fft.rfftfreq(w)[None, :]
    a = np.fft.irfft2(n * np.exp(-2 * (np.pi ** 2) * ((fy * sy / 2) ** 2 + (fx * sx / 2) ** 2)), s=(h, w))
    return np.clip(0.5 + (a - a.mean()) / (a.std() * 5), 0, 1)


RUT_LEN_M, LANE_M = 24.0, 3.4       # decals.lua RUT_TEX_LEN, patches.lua LANE_M


def rut(lanes):
    h, w = 1024, 512 if lanes < 3 else 1024
    my, mx = RUT_LEN_M / h, LANE_M * lanes / w                          # m a pixel
    x = (np.arange(w) + 0.5) * mx                                       # m across
    noise = lambda sy, sx: periodic(h, w, sy / my, sx / mx)             # (sizes in m)
    grit = noise(0.06, 0.05)
    crumb = noise(0.22, 0.12)
    streak = noise(3.0, 0.07)
    broad = noise(3.5, 1.2)
    depth = np.zeros((h, w))            # 1 at a track's bottom
    ridge = np.zeros((h, w))            # snow pushed up beside it
    worn = np.zeros((h, w))             # the road showing through
    for lane in range(lanes):
        for centre in (0.27, 0.73):
            along = lambda s: periodic(h, 1, s / my, 1)[:, :1]
            mid = (lane + centre) * LANE_M + (along(7.0) - 0.5) * 0.16
            half = 0.23 + 0.07 * (along(5.0) - 0.5) * 2 + (crumb - 0.5) * 0.10 + (noise(0.7, 0.3) - 0.5) * 0.12
            d = np.abs(x[None, :] - mid) - half                         # m from the track's edge, < 0 inside
            t = smooth(np.clip(0.5 - d / 0.14, 0, 1))
            depth = np.maximum(depth, t)
            ridge = np.maximum(ridge, np.exp(-((d - 0.09) / 0.07) ** 2) * (0.4 + 1.2 * crumb))
            wear = contrast(along(6.0) * 0.8 + streak * 0.35, 0.45, 0.85)
            worn = np.maximum(worn, smooth(np.clip(-d / 0.16, 0, 1)) * wear)
    ridge = ridge * (1 - depth)
    # opacity: thicker on the ridges between the tracks, thinner elsewhere, nothing at the road's ragged edges
    snowA = 0.80 + 0.20 * contrast(broad * 0.7 + crumb * 0.4, 0.35, 0.75)
    edge = np.minimum(x, x[::-1])[None, :] / LANE_M
    side = contrast(edge - 0.10 * (noise(1.6, 0.8) - 0.5) - 0.05 * (crumb - 0.5), 0.0, 0.10)
    trackA = 0.98 - 0.08 * worn          # (nearly closed: the snow bed lies under it, not the road)
    alpha = (snowA * (1 - depth) + trackA * depth) * side
    save('rut_%d_a.png' % lanes, alpha)
    # colour: off-white snow (neutral: the materials tint it like Earth's), grey-brown wet tracks darker where worn
    snow = 0.82 + 0.10 * (grit - 0.5) + 0.10 * (broad - 0.5) + 0.05 * ridge
    wet = 0.50 + 0.16 * (grit - 0.5) + 0.22 * (streak - 0.5) - 0.13 * worn
    t = smooth(np.clip(depth * 1.15, 0, 1))[..., None]
    rgb = np.stack([snow] * 3, -1) * (1 - t) + np.stack([wet * 1.04, wet * 0.98, wet * 0.88], -1) * t
    rgb8(lanes, 'c', rgb)
    # normals (R against the slope across, G with it down the picture, as the game's own snow decals), from the height
    height = -0.045 * depth + 0.022 * ridge + 0.008 * (crumb - 0.5) * (1 - 0.6 * depth) + 0.003 * (grit - 0.5)   # m
    gx = np.gradient(height, axis=1) / mx
    gy = (np.roll(height, -1, 0) - np.roll(height, 1, 0)) / (2 * my)
    n = np.stack([-gx, gy, np.ones_like(gx)], -1)
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    rgb8(lanes, 'n', n * 0.5 + 0.5)
    # roughness: matt snow, shiny tracks (the map's 0.49 and 0.14), a little less so with crumbs in them
    save('rut_%d_r.png' % lanes, (0.50 + 0.14 * (crumb - 0.5)) * (1 - depth) + (0.24 - 0.09 * worn + 0.16 * (streak - 0.5)) * depth)
    save('rut_%d_o.png' % lanes, 1 - 0.24 * depth * (1 - 0.4 * worn) - 0.06 * crumb)


BED_W_M = 14.2                      # a two lane road's 7 m and decals.lua's BED_M on both sides


def bed():
    """The snow under the ruts and past them to the verge: even, crumbled, a low bank along its ragged outer edges."""
    h, w = 1024, 1024
    my, mx = RUT_LEN_M / h, BED_W_M / w
    x = (np.arange(w) + 0.5) * mx
    noise = lambda sy, sx: periodic(h, w, sy / my, sx / mx)
    grit, crumb, lump, broad = noise(0.06, 0.05), noise(0.22, 0.14), noise(0.7, 0.4), noise(3.5, 1.2)
    edge = np.minimum(x, x[::-1])[None, :] - 0.9 * noise(3.0, 1.0) - 0.45 * (lump - 0.5) - 0.2 * (crumb - 0.5)     # m in from the ragged edge
    save('bed_a.png', smooth(np.clip(edge / 0.35, 0, 1)) * (0.93 + 0.07 * broad))
    bank = np.exp(-((edge - 0.75) / 0.45) ** 2) * (0.45 + 1.1 * lump)
    snow = 0.82 + 0.10 * (grit - 0.5) + 0.10 * (broad - 0.5) + 0.05 * bank
    rgb8(0, 'c', np.stack([snow] * 3, -1), 'bed')
    height = 0.07 * bank + 0.012 * (crumb - 0.5) + 0.003 * (grit - 0.5)
    gx = np.gradient(height, axis=1) / mx
    gy = (np.roll(height, -1, 0) - np.roll(height, 1, 0)) / (2 * my)
    n = np.stack([-gx, gy, np.ones_like(gx)], -1)
    rgb8(0, 'n', n / np.linalg.norm(n, axis=-1, keepdims=True) * 0.5 + 0.5, 'bed')
    save('bed_r.png', 0.50 + 0.14 * (crumb - 0.5))


def rgb8(lanes, kind, a, stem=None):
    name = '%s_%s.png' % (stem or 'rut_%d' % lanes, kind)
    Image.fromarray((np.clip(a, 0, 1) * 255 + 0.5).astype(np.uint8), 'RGB').save(os.path.join(OUT, name))
    print(name, a.shape)


if __name__ == '__main__':
    main()
