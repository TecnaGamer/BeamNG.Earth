"""A single draw-only rock face per geotile for nearly vertical DEM walls.

The ordinary top-down photo has little information here (a single pixel can
span most of a wall). Give only sustained steep faces a sideways UV chart,
shared across terrain swaps. No road grading, collision, or online requests.
"""
import logging
import numpy as np

MATERIAL = 'bne_sheer_rock'
CELLS = 72
PROBE = 12
MAX_CELLS = 2048
MIN_GRADE = 1.65
SHOULDER = 4
BORDER = SHOULDER + 2
REPEAT = 124.0
log = logging.getLogger('earthd.sheerrock')


def _grade(h, dx, dy):
    gx = ((h[:-1, 1:] - h[:-1, :-1]) + (h[1:, 1:] - h[1:, :-1])) / (2 * dx)
    gy = ((h[1:, :-1] - h[:-1, :-1]) + (h[1:, 1:] - h[:-1, 1:])) / (2 * dy)
    return gx * gx + gy * gy


def _tint(cache_dir, lat, lon, used):
    """Use a coarse, geographically continuous colour field, never the
    high-frequency tree/road detail that would streak down the wall."""
    import cliffcolors
    from cliffmaterial import FAR_STRATA_MEDIAN_SRGB
    step = (lat.shape[1] - 1) // PROBE
    sample = np.s_[::step, ::step]
    rgb = cliffcolors._samples(cache_dir, lat[sample], lon[sample]) if cache_dir else None
    reference = FAR_STRATA_MEDIAN_SRGB * 255
    if rgb is None or not rgb.any():
        return np.full((len(used), 4), [207, 207, 207, 255], np.uint8)
    rgb[~rgb.any(axis=2)] = reference * .81
    j, i = np.divmod(used, lat.shape[1])

    def weights(k):
        base = np.minimum(k // step, PROBE - 1)
        return base, (k / step - base)[:, None]

    y, v = weights(j)
    x, u = weights(i)
    photo = ((1 - v) * ((1 - u) * rgb[y, x] + u * rgb[y, x+1])
             + v * ((1 - u) * rgb[y+1, x] + u * rgb[y+1, x+1]))
    # Retain some neutral mineral colour under canopy and in deep shadows.
    # Raw tiles precede terrain shadow removal. Recover the ambient light
    # in deep shade without painting the wall blue from indirect skylight.
    light = photo.mean(axis=1, keepdims=True)
    ambient = .64 + .29 * np.sqrt(light / reference.mean())
    gain = np.clip(ambient + .32 * (photo - light) / reference, .60, 1.)
    return np.column_stack((np.rint(255 * gain), np.full(len(used), 255))).astype(np.uint8)


def _mesh(tile, lat, lon, h, keep, cache_dir, halo):
    import farcliffs
    j, i = np.nonzero(keep)
    if len(i) < 24 or len(i) > MAX_CELLS:
        return None
    width = h.shape[1]
    ids = j * width + i
    used, idx = np.unique((ids[:, None] + [0, 1, width + 1, width]).ravel(), return_inverse=True)
    tris = idx.reshape(-1, 4)[:, [0, 1, 2, 0, 2, 3]].reshape(-1, 3)
    colors = _tint(cache_dir, lat, lon, used)
    lat, lon, z = lat.ravel()[used], lon.ravel()[used], h.ravel()[used]
    pos = np.column_stack(tile.frame.geodetic_to_enu(lat, lon, z))
    # Central differences from a shared one-sample border. An edge vertex
    # gets the same offset on both tiles even if one chart ends at the join.
    x0, y0, x1, y1 = tile.box
    j, i = np.divmod(used, width)
    dx = (halo[j+1, i+2] - halo[j+1, i]) * (.5 * (width - 1) / (x1 - x0))
    dy = (halo[j+2, i+1] - halo[j, i+1]) * (.5 * (width - 1) / (y1 - y0))
    normals = np.column_stack((-np.nan_to_num(dx), -np.nan_to_num(dy), np.ones_like(dx)))
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    axes = farcliffs.projection_axes(pos, tris, np.zeros(len(tris), np.int8))
    # Ease the offset back into the slope on shallow shoulders.
    pos += normals * np.clip(2.08 - 2.25 * normals[:, 2:], 0., 1.75)
    pos -= [*tile.box[:2], 0]
    # Split only where projection changes. Use real elevation rather than
    # horizontal distance for V, with a shallow dip in the bedding. Rebase by
    # whole repeats before converting to float32 to retain sub-texel precision.
    keys, out = np.unique((2 * tris + axes[:, None]).ravel(), return_inverse=True)
    vtx = keys // 2
    along = np.where(keys % 2, lat[vtx], lon[vtx]) * 111320.
    u = (along + 0.14 * z[vtx]) / REPEAT
    v = (z[vtx] - 0.09 * along) / REPEAT
    # Irregular bedding at two scales. Bound the gradients to avoid folds
    # and keep both charts continuous across geotiles and anchor rebases.
    uv = np.column_stack((u + .059 * np.sin(3.3*v + 1.6*u) + .021 * np.sin(6.1*u - 2.8*v),
                          v + .046 * np.sin(3.8*u - 1.3*v) + .016 * np.sin(5.3*u + 3.1*v)))
    for axis in (0, 1):
        subset = keys % 2 == axis
        if subset.any():
            uv[subset] -= np.floor(uv[subset].min(axis=0))
    return dict(positions=pos[vtx], tris=out.reshape(-1, 3), normals=normals[vtx],
                uvs=uv, colors=colors[vtx], material=MATERIAL, close=False)


def build(tile, dem, zoom, surface, cells, widths, cache_dir=None):
    import geotiles
    if surface is None or tile.z != geotiles.Z or abs(tile.frame.lat0) >= 75:
        return None
    south, west, north, east = geotiles.info(tile.gx, tile.gy, tile.z)[2:]
    x0, y0, x1, y1 = tile.box

    def sample(n, border=0):
        steps = np.arange(-border, n + 1 + border) / n
        lon, lat = np.meshgrid(west + (east - west) * steps, south + (north - south) * steps)
        h = dem.sample(lat, lon, zoom, cached_only=True)
        if not np.isfinite(h).all():
            import revisit
            revisit.fault(here=True)
        return lat, lon, h

    # Flat tiles leave after 169 cached samples, before land cover or roads.
    probe = _grade(sample(PROBE)[2], (x1 - x0) / PROBE, (y1 - y0) / PROBE)
    if not (probe > 2.0 ** 2).any():
        return None
    # Include the entire stencil on both sides of a geotile edge. A wall
    # just outside this tile can still seed the shoulder inside it.
    la, lo, heights = sample(CELLS, border=BORDER)
    lat, lon, h = (a[BORDER:-BORDER, BORDER:-BORDER] for a in (la, lo, heights))
    halo = heights[BORDER-1:1-BORDER, BORDER-1:1-BORDER]
    g = _grade(heights, (x1 - x0) / CELLS, (y1 - y0) / CELLS)
    steep = (g >= MIN_GRADE ** 2) & np.isfinite(g)
    # Require a run of very steep cells, not a single noisy DEM sample.
    core = (g >= 9.0 ** 2) & steep
    n = len(g) - 4
    support = sum(core[j:j+n, i:i+n].astype(np.uint8) for j in range(5) for i in range(5))
    keep = core[2:-2, 2:-2] & (support >= 5)
    for k in range(SHOULDER):
        n -= 2
        edge = k + 3
        keep = steep[edge:-edge, edge:-edge] & np.logical_or.reduce(
            [keep[j:j+n, i:i+n] for j in range(3) for i in range(3)])
    j, i = np.nonzero(keep)
    if len(i) < 24:
        return None
    la = (lat[j, i] + lat[j + 1, i]) * .5
    lo = (lon[j, i] + lon[j, i + 1]) * .5
    classes, complete = surface.classes(la, lo, fetch=False)
    if not complete:
        import revisit
        revisit.fault(here=True)
    # Forest-labelled pixels include tree crowns above a vertical face.
    # Reject water, urban, crops, permanent ice and unclassified land.
    allowed = np.isin(classes, (10, 20, 30, 60))
    if not allowed.any():
        return None
    import roads
    import surface as surfacemod
    lines = surfacemod._roads_list_enu(tile.frame, cells, surface.urban, widths, bounds=tile.box)
    if lines:
        xy = np.column_stack(tile.frame.geodetic_to_enu(la, lo, np.zeros_like(la))[:2])
        segs = roads._Segs({k: (pts[:, :2], spec.width / 2) for k, (_, spec, pts, _) in enumerate(lines)})
        allowed &= ~segs.near(xy, 10.)
    keep[j, i] = allowed
    # A tile full of rock can exceed the budget. Coarsen it once, keeping
    # only complete groups so exclusions for roads and water still hold.
    if np.count_nonzero(keep) > MAX_CELLS:
        half = CELLS // 2
        keep = keep.reshape(half, 2, half, 2).all(axis=(1, 3))
        lat, lon, h = (a[::2, ::2] for a in (lat, lon, h))
        halo = heights[BORDER-2:2-BORDER:2, BORDER-2:2-BORDER:2]
    return _mesh(tile, lat, lon, h, keep, cache_dir, halo)


def tile_mesh(*args):
    try:
        return build(*args)
    except Exception:
        import revisit
        revisit.fault(here=True)
        log.exception('Skipping optional projected rock')
        return None
