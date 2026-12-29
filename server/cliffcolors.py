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


def _near_sources(chain, lat):
    """(source, its folder's name, the one zoom) of chain's photos as the ground near the car takes them
    (imagery._render at NEAR_TEXEL_M), at the middle of the latitudes lat. The view first, then one place per store:
    bngs2 does not draw this near, bngs2fine (the same tiles, after USGS) does."""
    import imagery
    clat = (float(lat.min()) + float(lat.max())) * .5
    zw = imagery.zoom_for(clat, NEAR_TEXEL_M)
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


def _settle(cache_dir, lat, lon, chain, result, seen):
    """Fill result and set seen where the near ground's own photo is on disk, whatever else is: a coarser zoom, or a
    later source than one still to come, settles nothing. A worldwide source's tile is the answer also where its pixel
    is a void; a regional one's outside its data is the next source's to fill."""
    import missindex
    root = os.path.join(cache_dir, 'imagery')
    going = np.ones(lat.size, bool)         # (points whose answer a further source may still hold)
    for src, store, zoom in _near_sources(chain, lat):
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


def _samples(cache_dir, lat, lon, chain=None, seen=None):
    """First available cached photo in the normal source order (chain: only these sources), RGB or zero. seen (a bool
    array, optional, with chain): set where the photo the near ground shows is on disk (_settle); the other points
    take what there is meanwhile."""
    import imagery
    result = np.zeros((*lat.shape, 3), float)
    remaining = np.ones(lat.shape, bool)
    if not lat.size:
        return result
    if seen is not None:
        _settle(cache_dir, lat, lon, chain, result, seen)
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


def photo_expected(cache_dir, lat, lon, seen, chain):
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
    for src, store, zoom in _near_sources(chain, lat):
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
