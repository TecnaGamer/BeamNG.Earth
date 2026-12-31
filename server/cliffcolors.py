"""Low-frequency mineral colour from cached regional imagery, without downloads.

Sampling is on a shared geographic lattice so neighbouring cliff tiles receive
the same tint. Near cliffs infer mineral hue and reject photo shadows; distant
cliffs use the blurred terrain photo including its broad baked shading. Neither
path changes surface geometry or initiates imagery downloads.
"""
from cliffsettings import CLIFF_KERNEL
from functools import lru_cache
import os
from pathlib import Path

import numpy as np
from PIL import Image

GRID_M = 64.0
RADIUS_M = 64.0
REGIONAL_GRID_M = 512.0
REGIONAL_RADIUS_M = 512.0
# With no usable imagery anywhere, use neutral stone rather than a blue climate tint.
NEUTRAL_STONE = (180.0, 180.0, 180.0)
METRES_PER_DEGREE = 111320.0
# Shadow rejection already establishes mineral brightness; do not pull it back
# toward the darker authored texture when matching distant cliffs.
CANYON_LIGHT_BLEND = 1.0
CANYON_HUE_BLEND = .85
# The server's photo sources in order (earthd's main, before its workers start; "" = imagery off). Not a BNGE_ name:
# those key every terrain block (blockcache.env_key), and only the rock face's colour reads this.
PHOTO_CHAIN_ENV = "BNGEARTH_PHOTO_CHAIN"
# rock_field: stone without a photo, and what counts as dark rock (light; its share of the ground, from .. to)
ROCK_NEUTRAL = (151.0, 151.0, 151.0)
DARK_LIGHT = 56.0
DIM_LIGHT = 110.0       # (a grey this dim)
REGIONAL_FULL = 24.0    # of a region's 81 probes: this many of rock settle its colour
DARK_SHARE = (.5, .8)
BARE_SHARE = (.3, .7)   # the bare pixels' share beside the green ones in a region: dry grass, .. rock
DARK_HUE = (16.0, 36.0)  # (from this light on a dark pixel has a hue, .. all of it: below it is the photo's noise)
YELLOW_OVER = .04       # how much more saturated than its region a yellowish spot may be (dry grass by grey rock)
ROCK_TINT_MAX = 230.0   # (room for the mineral bands above it)
# The rock's photo: Sentinel-2 at one zoom, near and far, whatever ground the player chose. The project's packs, else
# EOX's mosaic; earthd fetches it round the player (Imagery.warm).
ROCK_STORES = ("bngs2", "eox2016")
ROCK_ZOOM = 13          # ~15 m a pixel at 37 degrees, the probes' own spacing


def photo_chain():
    """The sources this server fetches photos from (the default ground takes Sentinel-2 alone: genground.SOURCES)."""
    import imagery
    text = os.environ.get(PHOTO_CHAIN_ENV)
    if text is None:
        return tuple(imagery.DEFAULT_CHAIN)
    return tuple(n for n in text.split(",") if n in imagery.SOURCES)


def rock_source():
    """(folder, zoom) of the one photo the rock's colour comes from, () without one: in the keys of what is kept."""
    import imagery
    sources = {}
    for name in photo_chain():
        sources.setdefault(imagery.store_of(imagery.SOURCES[name]), imagery.SOURCES[name])
    for store in ROCK_STORES:
        if store in sources:
            zoom = min(ROCK_ZOOM, sources[store].max_zoom)
            limits = dict(sources[store].zoom_max_lat)
            while zoom in limits:       # (packs that end at a latitude: the coarser zoom everywhere, no edge there)
                zoom -= 1
            return store, zoom
    return ()


def rock_tiles(south, west, north, east):
    """The photo tiles (x, y) at rock_source's zoom that rock_field may read for points inside a box, sorted."""
    import math
    import dmath
    import imagery
    source = rock_source()
    if not source:
        return []
    pad = (GRID_M + RADIUS_M + REGIONAL_GRID_M + REGIONAL_RADIUS_M) / 111000.
    wide = pad / max(.05, dmath.cos(math.radians(max(abs(south), abs(north)))))
    x0, y0 = imagery.mercator_px(north + pad, west - wide, source[1])
    x1, y1 = imagery.mercator_px(south - pad, east + wide, source[1])
    return [(x, y) for y in range(int(y0 // 256), int(y1 // 256) + 1) for x in range(int(x0 // 256), int(x1 // 256) + 1)]


@lru_cache(maxsize=96)
def _tile(path, stamp):
    with Image.open(path) as im:
        return np.asarray(im.convert('RGB')).copy()


def _looked_up(folder, lat, lon, indices, zoom):
    """The tiles of a zoom's folder under the points indices (flat): per tile ((x, y), which of indices, the tile's RGB
    or None when it is not on disk, their pixel rows, columns)."""
    import imagery
    x, y = imagery.mercator_px(lat.flat[indices], lon.flat[indices], zoom)
    tx, ty = np.floor(x/256).astype(int), np.floor(y/256).astype(int)
    # Group a photo lattice by scalar tile ID. Avoid building
    # and sorting structured rows at every source and zoom.
    first_y = int(ty.min())
    stride = int(ty.max()) - first_y + 1
    keys, inverse = np.unique(tx.astype(np.int64) * stride + (ty - first_y), return_inverse=True)
    for k, key in enumerate(keys):
        ix, dy = divmod(int(key), stride)
        iy = first_y + dy
        path = os.path.join(folder, str(ix), f'{iy}.jpg')
        take = inverse == k
        try:
            im = _tile(path, os.stat(path).st_mtime_ns)
        except (OSError, ValueError):
            yield (ix, iy), take, None, None, None
            continue
        px = np.clip(((x[take]/256-ix)*im.shape[1]).astype(int), 0, im.shape[1]-1)
        py = np.clip(((y[take]/256-iy)*im.shape[0]).astype(int), 0, im.shape[0]-1)
        yield (ix, iy), take, im, py, px


def _usable(rgb):
    """Pixels with a colour to take: not a void's or a shadow's black, nor white."""
    return (rgb.max(axis=1) > 8) & (rgb.min(axis=1) < 245)


def _rock_photo(cache_dir, lat, lon, source):
    """(RGB or zero of the rock's photo at the points, what is missing: 0 nothing, 1 there is none there, 2 it is
    still to come)."""
    import missindex
    store, zoom = source
    folder = os.path.join(cache_dir, 'imagery', store, str(zoom))
    result, missing = np.zeros((lat.size, 3)), 0
    for (ix, iy), take, im, py, px in _looked_up(folder, lat, lon, np.arange(lat.size), zoom):
        if im is None:
            known = missindex.known(os.path.join(folder, str(ix), f'{iy}.404'))
            missing = max(missing, 1 if known else 2)
            continue
        rgb = im[py, px]
        result[take] = np.where(_usable(rgb)[:, None], rgb, 0)
    return result.reshape(*lat.shape, 3), missing


def _samples(cache_dir, lat, lon):
    """First available cached photo in the normal source order, RGB or zero."""
    import imagery
    result = np.zeros((*lat.shape, 3), float)
    remaining = np.ones(lat.shape, bool)
    if not lat.size:
        return result
    bottom, top = lat.min(), lat.max()
    left, right = lon.min(), lon.max()
    root = Path(cache_dir)/'imagery'
    stores = set()
    for name in imagery.DEFAULT_CHAIN:
        src = imagery.SOURCES[name]
        store = getattr(src, "store", "") or name
        if store in stores:         # (bngs2fine: bngs2's own tiles)
            continue
        stores.add(store)
        if src.bounds:
            south, west, north, east = src.bounds
            if top < south or bottom > north or right < west or left > east:
                continue
        # Near photos first, then cached coarser coverage. Never initiate a fetch.
        for zoom in range(src.max_zoom, max(src.min_zoom, src.max_zoom-3)-1, -1):
            # Most regional providers and zooms are absent. Check once
            # before projecting and grouping samples. Never cache a miss
            # across builds, since the next tile can finish downloading.
            folder = os.path.join(root, store, str(zoom))
            if not os.path.isdir(folder):
                continue
            indices = np.flatnonzero(remaining)
            for _, take, im, py, px in _looked_up(folder, lat, lon, indices, zoom):
                if im is None:
                    continue
                rgb = im[py, px]
                # Source coverage voids must fall through to the next source.
                valid = _usable(rgb)
                target = indices[take][valid]
                result.reshape(-1, 3)[target] = rgb[valid]
                remaining.flat[target] = False
            if not remaining.any():
                return result
    return result


def sample(cache_dir, lat, lon, *, grid_m=GRID_M, radius_m=RADIUS_M):
    """Bilinear regional colour field from exposed-ground neighbourhood medians.

    Evaluate a few hundred lattice nodes, not hundreds of thousands of mesh
    vertices. Reject canopy/water chromaticity and deep shadows before averaging.
    Wider regional evidence fills rejected nodes before interpolation. Both scales
    use geographic lattices, so adjoining tiles resolve the same boundary colour.
    """
    import fast
    fast.require(CLIFF_KERNEL, "continuous cliff mineral colour field")
    lat, lon = np.broadcast_arrays(lat, lon)
    if not lat.size:
        return np.empty((*lat.shape, 3))
    probes, indices, weights = fast._ef.cliff_photo_queries(
        np.ascontiguousarray(lat.ravel(), np.float64), np.ascontiguousarray(lon.ravel(), np.float64),
        grid_m, radius_m)
    # Probe centres identify the local lattice nodes independently of query order.
    centers = probes[:, probes.shape[1]//2, :]
    regional, ri, rw = fast._ef.cliff_photo_queries(
        np.ascontiguousarray(centers[:, 0]), np.ascontiguousarray(centers[:, 1]),
        REGIONAL_GRID_M, REGIONAL_RADIUS_M)
    regional_rgb = _samples(cache_dir, regional[:, :, 0], regional[:, :, 1])
    fallback = fast._ef.cliff_photo_tints(np.ascontiguousarray(regional_rgb, np.float64), ri, rw,
        np.tile(NEUTRAL_STONE, (len(regional), 1)), regional=True)
    rgb = _samples(cache_dir, probes[:, :, 0], probes[:, :, 1])
    return fast._ef.cliff_photo_tints(np.ascontiguousarray(rgb, np.float64), indices, weights,
        fallback).reshape(*lat.shape, 3)


def _ramp(share):
    return np.clip((share - DARK_SHARE[0]) / (DARK_SHARE[1] - DARK_SHARE[0]), 0., 1.)


def _shade(rgb):
    """Pixels that are a shadow or dark rock, which one the ground around tells: black without the blue of the sky
    or the green of trees, or a dim grey (open shade on red rock is grey)."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    light = (r + g + b) / 3.
    return light, (light > 0) & (b < 1.08 * r) & (g <= 1.05 * r) & (
        (light <= DARK_LIGHT) | ((light <= DIM_LIGHT) & (b > .8 * r)))


def _dark_stone(rgb):
    """(share, colour) per lattice node of probes (nodes, 81, 3): how much of the photo is _shade, and that part's
    median (0: none). Its hue counts as far as the photo is light enough to have one."""
    light, dark = _shade(rgb)
    n = dark.sum(axis=1)
    order = np.sort(np.where(dark[..., None], rgb, np.inf), axis=1)
    median = np.where((n > 0)[:, None], order[np.arange(len(order)), np.maximum(n - 1, 0) // 2], 0.)
    grey = ((median[:, 0] + median[:, 1] + median[:, 2]) / 3.)[:, None]
    hue = np.clip((grey - DARK_HUE[0]) / (DARK_HUE[1] - DARK_HUE[0]), 0., 1.)
    return n / np.maximum((light > 0).sum(axis=1), 1), grey + hue * (median - grey)


def _saturation(rgb):
    peak = np.maximum(np.maximum(rgb[:, 0], rgb[:, 1]), rgb[:, 2])
    return (peak - np.minimum(np.minimum(rgb[:, 0], rgb[:, 1]), rgb[:, 2])) / np.maximum(peak, 1.)


def _like_region(nodes, base):
    """The nodes with a yellowish one brought down to its region's saturation, and YELLOW_OVER: dry grass is as yellow
    as cream sandstone, but only the grass stands in a region of grey rock. Red is no grass and stays."""
    r, g, b = nodes[:, 0], nodes[:, 1], nodes[:, 2]
    own = _saturation(nodes)
    yellow = np.clip((g - b - .35 * (r - b)) / np.maximum(.2 * (r - b), 1e-6), 0., 1.)
    over = np.maximum(own - (_saturation(base) + YELLOW_OVER), 0.) * yellow
    light = ((r + g + b) / 3.)[:, None]
    return light + (1. - over / np.maximum(own, 1e-6))[:, None] * (nodes - light)


def _stone_nodes(rgb, regional):
    """The native mineral median per lattice node, (colour, confidence 0..1). Leaves out what the photo clipped (its
    hue is not the rock's), snow and grey shade, which the kernel's own limits (green, blue, shadow, white) let
    through. The kernel trusts a region from 3 bright pixels on: a few dry fields in a green valley are not its rock,
    so a region's confidence grows with the pixels left, and with their share beside the green ones."""
    import fast
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    clean = np.where(((r >= 250) | (g >= 250) | ((b >= r) & (r + g + b >= 600)) | _shade(rgb)[1])[..., None], 0., rgb)
    n = len(clean)
    each = np.repeat(np.arange(n)[:, None], 4, axis=1)
    alone = np.tile([1., 0., 0., 0.], (n, 1))
    colour = fast._ef.cliff_photo_tints(clean, each, alone, regional=regional)
    held = fast._ef.cliff_photo_tints(clean, each, alone, np.zeros((n, 3)), regional=regional)
    sure = held[:, 0] / np.maximum(colour[:, 0], 1.)
    if regional:
        r, g, b = clean[..., 0], clean[..., 1], clean[..., 2]
        warm = (r > 0) & (g <= r - .2 * np.maximum(r - b, 0.)) & (b < 1.08 * r)
        green = (g > r) & (g >= b) & (r + g + b > 3. * DARK_LIGHT)
        n = warm.sum(axis=1)
        bare = np.clip((n / np.maximum(n + green.sum(axis=1), 1) - BARE_SHARE[0]) / (BARE_SHARE[1] - BARE_SHARE[0]),
                       0., 1.)
        part = np.minimum(n / REGIONAL_FULL, 1.) * bare
        sure = sure * (part * part * (3. - 2. * part))
    return colour, sure


def _between(nodes, indices, weights):
    """Bilinear, summed in a fixed order."""
    a, b, c, d = (nodes[indices[:, k]] * weights[:, k:k+1] for k in range(4))
    return a + b + c + d


def _probe(cache_dir, lat, lon, grid_m, radius_m, source):
    """(probes' RGB, their centres, node indices, weights, what is missing: _rock_photo)."""
    import fast
    probes, indices, weights = fast._ef.cliff_photo_queries(
        np.ascontiguousarray(lat, np.float64), np.ascontiguousarray(lon, np.float64), grid_m, radius_m)
    rgb, missing = _rock_photo(cache_dir, probes[:, :, 0], probes[:, :, 1], source)
    return np.ascontiguousarray(rgb), probes[:, probes.shape[1]//2], indices, weights, missing


def rock_field(cache_dir, lat, lon):
    """The rock's own colour at flat lat/lon, the same field for the near wall and the far one: (RGB (N, 3), what is
    missing of its photo (_rock_photo)). Medians of the exposed ground on a geographic lattice, so two tiles agree on
    their shared edge. Where the ground close by shows little rock (trees, snow, shadow), the wider region's; no
    photo or no rock in it: neutral stone. Ground that is dark all over is dark rock, not shadow. Never downloads."""
    lat, lon = np.asarray(lat, float), np.asarray(lon, float)
    source = rock_source() if cache_dir else ()
    if not source or not len(lat):
        return np.tile(ROCK_NEUTRAL, (len(lat), 1)), 0
    import fast
    fast.require(CLIFF_KERNEL, "continuous cliff mineral colour field")
    rgb, centers, indices, weights, missing = _probe(cache_dir, lat, lon, GRID_M, RADIUS_M, source)
    wide, _, ri, rw, far = _probe(cache_dir, centers[:, 0], centers[:, 1], REGIONAL_GRID_M, REGIONAL_RADIUS_M, source)
    if max(missing, far) == 2:      # (one tile of it: neutral all over, no edge between coloured and grey)
        return np.tile(ROCK_NEUTRAL, (len(lat), 1)), 2
    nodes, sure = _stone_nodes(rgb, False)
    # A mostly dark neighbourhood may be a shadow with a few bright specks: ask the region.
    sure = sure * (1. - _ramp(_dark_stone(rgb)[0]))
    base, found = _stone_nodes(wide, True)
    base = ROCK_NEUTRAL + found[:, None] * (base - ROCK_NEUTRAL)
    share, dark = _dark_stone(wide)
    base = base + _ramp(share)[:, None] * (dark - base)
    base = _between(base, ri, rw)
    nodes = base + sure[:, None] * (_like_region(nodes, base) - base)
    return _between(nodes, indices, weights), max(missing, far)


def _balance(rgb, limit, neutral):
    import fast
    fast.require(CLIFF_KERNEL, "cliff mineral tint")
    fast.require_abi("CLIFF_TONE_ABI", 1, "cliff mineral tint")
    rgb = np.asarray(rgb)
    dtype = rgb.dtype if rgb.dtype in (np.float64, np.float32, np.uint8) else float
    return fast._ef.cliff_balance(np.require(rgb, dtype, "CA"), limit, neutral)


def rock_tint(rgb):
    """The rock texture's tint (0..255, float) for the rock's colour: the photo's hue as it is, its light evened out
    (a wall is lit from the side, the photo from above). Neutral stone gives the 207 of an untinted wall."""
    return _balance(rgb, ROCK_TINT_MAX, ROCK_NEUTRAL[0])


def hold_hue(rgb, most=255.):
    """RGB brought under most by one factor per point: a clip per channel turns red rock yellow."""
    return _balance(rgb, most, None)


def _transfer(rgb, encode):
    import fast
    fast.require(CLIFF_KERNEL, "cliff colour transfer")
    rgb = np.asarray(rgb, float)
    return fast._ef.cliff_color_transfer(np.ascontiguousarray(rgb.ravel()), encode).reshape(rgb.shape)


def linear(rgb):
    """sRGB to linear light; preserve material-factor headroom."""
    return _transfer(rgb, False)


def srgb(rgb):
    """Linear light to sRGB, retaining HDR values."""
    return _transfer(rgb, True)


def material_tint(rgb_linear, reference, amount, count=None, *, hue_amount=None, exposure=1.0):
    """Native satellite-to-material balance, encoded for the engine's vertex input."""
    import fast
    import cliffmaterial as cm
    fast.require(CLIFF_KERNEL, "cliff material tint")
    rgb = np.zeros((count, 3)) if rgb_linear is None else np.asarray(rgb_linear, float)
    if rgb.shape[-1:] != (3,):
        raise ValueError("one RGB colour per point required")
    colors = fast._ef.cliff_material_tints(np.ascontiguousarray(rgb.reshape(-1, 3)),
        np.asarray(reference, float).tolist(), amount, cm.SATELLITE_HEADROOM, exposure,
        rgb_linear is not None, hue_amount)
    return colors.reshape(*rgb.shape[:-1], 4)


def canyon_tint(biomes, rgb=None):
    """Near canyon mineral hue without satellite shadow patterns."""
    import fast
    import cliffmaterial as cm
    fast.require(CLIFF_KERNEL, "canyon mineral tint")
    shape = np.shape(biomes)
    photo = np.zeros((*shape, 3)) if rgb is None else np.asarray(rgb, float)
    if photo.shape != (*shape, 3):
        raise ValueError("terrain colours must be finite RGB, one per point")
    reference = linear(cm.CANYON_MEDIAN_SRGB) * cm.CANYON_COLOR_FACTOR
    colors = fast._ef.cliff_material_tints(np.ascontiguousarray(photo.reshape(-1, 3)),
        reference.tolist(), 1.0, cm.SATELLITE_HEADROOM, 1.0, True,
        CANYON_HUE_BLEND, CANYON_LIGHT_BLEND)
    return colors.reshape(*shape, 4)
