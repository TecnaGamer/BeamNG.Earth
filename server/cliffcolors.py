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
ROCK_TINT_MAX = 230.0   # (room for the mineral bands above it)
NEAR_TEXEL_M = 1.0    # the block photo's texel (areas.IMG_TEXEL_M): which zoom of a source the near ground shows


def photo_chain():
    """The sources this server fetches photos from (the default ground takes Sentinel-2 alone: genground.SOURCES)."""
    import imagery
    text = os.environ.get(PHOTO_CHAIN_ENV)
    if text is None:
        return tuple(imagery.DEFAULT_CHAIN)
    return tuple(n for n in text.split(",") if n in imagery.SOURCES)


@lru_cache(maxsize=96)
def _tile(path, stamp):
    with Image.open(path) as im:
        return np.asarray(im.convert('RGB')).copy()


def _worldwide(src):
    """Is this photo source asked for everywhere (no area, coverage file or probes, not only round the player)?"""
    return not any(getattr(src, k, None) for k in ("bounds", "coverage", "probe_zooms", "lazy"))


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


def _outside(src, im):
    """The texels of a regional photo's tile outside its data, or None: imagery's black squares, and white ones where
    the source fills with white. A lone dark or bright pixel is the photo's own."""
    import imagery
    out = imagery.nodata_mask(im)
    if getattr(src, "nodata", "black") == "white":
        white = imagery._box_any(im.min(axis=2) >= imagery.NODATA_WHITE_MIN, imagery.NODATA_BLOCK)
        if white.any():
            white = imagery._dilate(white, imagery.NODATA_EDGE)
            out = white if out is None else out | white
    return out


def _near_sources(chain, lat, texel=NEAR_TEXEL_M):
    """(source, its folder's name, the one zoom) of chain's photos as the ground near the car takes them
    (imagery._render at NEAR_TEXEL_M; texel: a far tile's own), at the middle of the latitudes lat. The view first, then one place per store:
    bngs2 does not draw this near, bngs2fine (the same tiles, after USGS) does."""
    import imagery
    clat = (float(lat.min()) + float(lat.max())) * .5
    zw = imagery.zoom_for(clat, texel)
    out, stores = [], set()
    for name in chain:
        src = imagery.SOURCES[name]
        mz, mv = imagery.zoom_caps(src, clat)
        store = imagery.store_of(src)
        if store in stores or not imagery.view_ok(src, zw, mz, mv):
            continue
        stores.add(store)
        out.append((src, store, max(min(zw, mz), src.min_zoom)))
    return out


def _settle(cache_dir, lat, lon, chain, result, seen, texel=NEAR_TEXEL_M):
    """Fill result and set seen where the near ground's own photo is on disk, whatever else is: a coarser zoom, or a
    later source than one still to come, settles nothing. A worldwide source's tile is the answer also where its pixel
    is a void; a regional one's outside its data is the next source's to fill."""
    import missindex
    root = os.path.join(cache_dir, 'imagery')
    going = np.ones(lat.size, bool)         # (points whose answer a further source may still hold)
    for src, store, zoom in _near_sources(chain, lat, texel):
        indices = np.flatnonzero(going)
        if not len(indices):
            return
        if src.bounds:
            south, west, north, east = src.bounds
            if lat.max() < south or lat.min() > north or lon.max() < west or lon.min() > east:
                continue
        folder = os.path.join(root, store, str(zoom))
        worldwide = _worldwide(src)
        if not worldwide and not os.path.isdir(folder):
            continue
        for (ix, iy), take, im, py, px in _looked_up(folder, lat, lon, indices, zoom):
            points = indices[take]
            if im is None:
                if worldwide and not missindex.known(os.path.join(folder, str(ix), f'{iy}.404')):
                    going[points] = False   # (still to come)
                continue
            rgb = im[py, px]
            outside = None if worldwide else _outside(src, im)
            if outside is not None:
                inside = ~outside[py, px]
                points, rgb = points[inside], rgb[inside]
            going[points] = False
            seen.flat[points] = True
            valid = _usable(rgb)
            result.reshape(-1, 3)[points[valid]] = rgb[valid]


def _samples(cache_dir, lat, lon, chain=None, seen=None, texel=NEAR_TEXEL_M):
    """First available cached photo in the normal source order (chain: only these sources), RGB or zero. seen (a bool
    array, optional, with chain): set where the photo the near ground shows is on disk (_settle); the other points
    take what there is meanwhile."""
    import imagery
    result = np.zeros((*lat.shape, 3), float)
    remaining = np.ones(lat.shape, bool)
    if not lat.size:
        return result
    if seen is not None:
        _settle(cache_dir, lat, lon, chain, result, seen, texel)
        remaining = ~seen
        if not remaining.any():
            return result
    bottom, top = lat.min(), lat.max()
    left, right = lon.min(), lon.max()
    root = Path(cache_dir)/'imagery'
    stores = set()
    for name in imagery.DEFAULT_CHAIN if chain is None else chain:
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


def photo_expected(cache_dir, lat, lon, seen, chain, texel=NEAR_TEXEL_M):
    """Is the near ground's photo still to come for some of these points, those not seen (_settle)? Yes while a
    worldwide source of chain has no remembered "nothing there" over one, at the zoom that ground takes. Sources with
    an area, a coverage file or probes, and the ones fetched only round the player, may never be asked there: they
    promise nothing."""
    import imagery
    import missindex
    root = os.path.join(cache_dir, 'imagery')
    la, lo = lat[~seen], lon[~seen]
    if not len(la):
        return False
    for src, store, zoom in _near_sources(chain, lat, texel):
        if not _worldwide(src):
            continue
        x, y = imagery.mercator_px(la, lo, zoom)
        tiles = set(zip((x // 256).astype(int).tolist(), (y // 256).astype(int).tolist()))
        if not all(missindex.known(os.path.join(root, store, str(zoom), str(tx), f'{ty}.404')) for tx, ty in tiles):
            return True
    return False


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
    """(share, light) per lattice node of probes (nodes, 81, 3): how much of the photo is _shade, and that part's
    median light (0: none)."""
    light, dark = _shade(rgb)
    n = dark.sum(axis=1)
    order = np.sort(np.where(dark, light, np.inf), axis=1)
    median = order[np.arange(len(order)), np.maximum(n - 1, 0) // 2]
    return n / np.maximum((light > 0).sum(axis=1), 1), np.where(n > 0, median, 0.)


def _stone_nodes(rgb, regional):
    """The native mineral median per lattice node, (colour, confidence 0..1). Leaves out what the photo clipped (its
    hue is not the rock's), snow and grey shade, which the kernel's own limits (green, blue, shadow, white) let
    through. The kernel trusts a region from 3 bright pixels on: a few dry fields in a green valley are not its rock,
    so a region's confidence grows with the pixels left."""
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
        part = np.minimum(warm.sum(axis=1) / REGIONAL_FULL, 1.)
        sure = sure * (part * part * (3. - 2. * part))
    return colour, sure


def _between(nodes, indices, weights):
    """Bilinear, summed in a fixed order."""
    a, b, c, d = (nodes[indices[:, k]] * weights[:, k:k+1] for k in range(4))
    return a + b + c + d


def _probe(cache_dir, lat, lon, grid_m, radius_m, chain, texel):
    """(probes' RGB, their centres, node indices, weights, what is missing: 0 nothing, 1 a photo no source promises,
    2 one still to come)."""
    import fast
    probes, indices, weights = fast._ef.cliff_photo_queries(
        np.ascontiguousarray(lat, np.float64), np.ascontiguousarray(lon, np.float64), grid_m, radius_m)
    la, lo = np.ascontiguousarray(probes[:, :, 0]), np.ascontiguousarray(probes[:, :, 1])
    seen = np.zeros(la.shape, bool)
    rgb = _samples(cache_dir, la, lo, chain, seen, texel)
    missing = 0
    if not seen.all():
        # The probes reach past the tile. The ground there is certain to get its photo only from a source asked for
        # everywhere; behind a regional one (aerial photos) that source may never be asked, and nothing would be kept.
        first = next((src for src, _, _ in _near_sources(chain, la, texel)
                      if not src.bounds or _reaches(src.bounds, la, lo)), None)
        missing = 2 if first is not None and _worldwide(first) and photo_expected(
            cache_dir, la, lo, seen, chain, texel) else 1
    return rgb, probes[:, probes.shape[1]//2], indices, weights, missing


def _reaches(bounds, lat, lon):
    south, west, north, east = bounds
    return not (lat.max() < south or lat.min() > north or lon.max() < west or lon.min() > east)


def rock_field(cache_dir, lat, lon, texel=NEAR_TEXEL_M):
    """The rock's own colour at flat lat/lon, the same field for the near wall and the far one: (RGB (N, 3), what is
    missing of its photos (_probe)). Medians of the exposed ground on a geographic lattice, so two tiles agree on
    their shared edge. Where the ground close by shows little rock (trees, snow, shadow), the wider region's; no
    photo or no rock in it: neutral stone. Ground that is dark all over is dark rock, not shadow, and gets a dark
    neutral. Never downloads."""
    lat, lon = np.asarray(lat, float), np.asarray(lon, float)
    chain = photo_chain() if cache_dir else ()
    if not chain or not len(lat):
        return np.tile(ROCK_NEUTRAL, (len(lat), 1)), 0
    import fast
    fast.require(CLIFF_KERNEL, "continuous cliff mineral colour field")
    rgb, centers, indices, weights, missing = _probe(cache_dir, lat, lon, GRID_M, RADIUS_M, chain, texel)
    nodes, sure = _stone_nodes(rgb, False)
    # A mostly dark neighbourhood may be a shadow with a few bright specks: ask the region.
    sure = sure * (1. - _ramp(_dark_stone(rgb)[0]))
    short = np.flatnonzero(sure < 1. - 1e-9)
    if len(short):
        wide, _, ri, rw, far = _probe(cache_dir, centers[short, 0], centers[short, 1], REGIONAL_GRID_M,
                                      REGIONAL_RADIUS_M, chain, texel)
        missing = max(missing, far)
        base, found = _stone_nodes(wide, True)
        base = ROCK_NEUTRAL + found[:, None] * (base - ROCK_NEUTRAL)
        share, light = _dark_stone(wide)
        base = base + _ramp(share)[:, None] * (light[:, None] - base)
        base = _between(base, ri, rw)
        nodes[short] = base + sure[short, None] * (nodes[short] - base)
    return _between(nodes, indices, weights), missing


def rock_tint(rgb):
    """The rock texture's tint (0..255, float) for the rock's colour: the photo's hue as it is, its light evened out
    (a wall is lit from the side, the photo from above). Neutral stone gives the 207 of an untinted wall."""
    light = np.maximum((rgb[:, 0] + rgb[:, 1] + rgb[:, 2]) / 3., 1.)
    tint = rgb * (207. * np.sqrt(light / ROCK_NEUTRAL[0]) / light)[:, None]
    return hold_hue(tint, ROCK_TINT_MAX)


def hold_hue(rgb, most=255.):
    """RGB brought under most by one factor per point: a clip per channel turns red rock yellow."""
    peak = np.maximum(np.maximum(rgb[:, 0], rgb[:, 1]), rgb[:, 2])
    return rgb * (most / np.maximum(peak, most))[:, None]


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
