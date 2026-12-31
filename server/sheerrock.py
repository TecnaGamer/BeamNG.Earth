"""A single draw-only rock face per geotile for nearly vertical DEM walls.

The ordinary top-down photo has little information here (a single pixel can
span most of a wall). Give only sustained steep faces a sideways UV chart,
shared across terrain swaps. No road grading or collision. Built in the road
geotile's worker: it asks for no photo, and for elevation only where a wall
stands and the cache holds just the source's own tile.
"""
import logging
import time

import numpy as np

import dnp

MATERIAL = 'bne_sheer_rock'
# One grid covers the wall and its foot. Keep an integral number of
# cells per colour sample. The wider apron still fits in 1,152 triangles.
CELLS = 24
PROBE = CELLS + 2
PROBE_INSET = .008
PROBE_GRADE = 1.7
RAW_PROBE_GRADE = 1.2   # the probe on heights as the source sent them: from here the terrain's own decide
MAX_CELLS = CELLS * CELLS
MIN_GRADE = 1.15
APRON_GRADE = .58
CORE_GRADE = 1.35
MAX_OFFSET = 6.0
SHOULDER = 1
APRON = 6
FEATHER = 4
GAP = 1
BORDER = 2 + SHOULDER + APRON + 2 * GAP + FEATHER
GROUNDED = .28             # metres over the terrain up to which the skin may be see-through
SHELF = .014               # the up over which the skin fades towards a level shelf: _offset reaches GROUNDED there
SOLID = .97                # the up from which on it is opaque
RIDGE = .3, .3             # fall to both sides, as rise over run: from the first on a ridge, the second more: wholly
DIVE = .3                  # metres below the terrain of the skin's border vertices, and
DIVE_SAG = 2.              # the most more where the ground bends between them
FOOT = .05, .30            # rise over run (_foot): up to the first the skin's border is a crest or a side and dives,
                           # from the second on it is a foot and fades
NEAR = 1., .5, .12         # weight of a border vertex 0 to 2 cells away along each axis, for the kind of border
FOOT_LIFT = .7             # share of the clearance one cell in from a foot
REPEAT = 168.0
NO_PHOTO_KEEP_S = 86400.0   # a wall where the sources hold no photo is kept this long at most
log = logging.getLogger('earthd.sheerrock')


def _rise_squared(h):
    """Steepest corner of each grid cell, in squared metres per cell.

    The largest east-west and north-south rises meet at one corner.
    Averaging opposite edges instead can erase a ridge or saddle.
    """
    x = np.abs(h[:, 1:] - h[:, :-1])
    y = np.abs(h[1:] - h[:-1])
    dx = np.maximum(x[:-1], x[1:])
    dy = np.maximum(y[:, :-1], y[:, 1:])
    return dx * dx + dy * dy


def _photo_wait(missing, waiting, until):
    """A wall coloured before its photo was on disk is not kept, else it stays grey beside coloured neighbours (its
    fault also goes on the list waiting: the wall alone is short). Where there is no photo the grey is the answer
    for NO_PHOTO_KEEP_S: that time goes on the list until, not to the open builds (revisit.expires), whose road skin
    does not read the rock. missing: cliffcolors.rock_field's."""
    import revisit
    if missing == 2:
        revisit.fault(here=True)
        if waiting is not None:
            waiting.append(1)
    elif missing and until is not None:
        until.append(time.time() + NO_PHOTO_KEEP_S)


def _tint(cache_dir, lat, lon):
    """(RGB tint as floats, what is missing of its photo: cliffcolors.rock_field) of the vertices: a coarse,
    geographically continuous colour field, never the high-frequency tree/road detail that would streak down the
    wall. The same on steep and gentle faces."""
    import cliffcolors
    rgb, missing = cliffcolors.rock_field(cache_dir, lat, lon)
    return cliffcolors.rock_tint(rgb), missing


def _apron(keep, grade):
    """Extend an established wall over connected slopes, before exclusions."""
    import colormatch
    sloped = (grade >= APRON_GRADE * APRON_GRADE) & np.isfinite(grade)
    for k in range(APRON):
        # Start over shared edges. Let the outer fade follow diagonal
        # contours too, without increasing its reach along either axis.
        if k < APRON // 2:
            adjacent = (keep[1:-1, 1:-1] | keep[2:, 1:-1] | keep[:-2, 1:-1]
                        | keep[1:-1, 2:] | keep[1:-1, :-2])
        else:
            adjacent = colormatch.dilate(keep)[1:-1, 1:-1]
        sloped = sloped[1:-1, 1:-1]
        keep = adjacent & sloped

    # One shallow cell otherwise zeros four vertices and restarts the
    # full feather around each. Close narrow gaps, then discard the
    # filter halo. Roads and excluded land are cut out after this step.
    near = colormatch.dilate(keep, GAP)
    closed = ~colormatch.dilate(~near, GAP)
    pad = 2 * GAP
    trim = APRON + pad
    return closed[pad:-pad, pad:-pad] & np.isfinite(grade[trim:-trim, trim:-trim])


def _edge_field(mask):
    """Vertex distance to uncovered ground, including holes and across tile
    borders. The extra cells are discarded only after measuring the fade."""
    size = len(mask) - 2 * FEATHER + 1
    steps = np.zeros((size, size), np.uint8)
    # Erode by a half-cell each pass. Odd passes lie on grid vertices.
    for radius in range(1, 2 * FEATHER):
        mask = (mask[:-1, :-1] & mask[1:, :-1] & mask[:-1, 1:] & mask[1:, 1:])
        if radius % 2:
            pad = (len(mask) - size) // 2
            steps += mask[pad:pad+size, pad:pad+size]
    return steps


def _coverage(steps, up):
    """Opacity of the skin: whole on every slope that lifts it off the ground, to its outer border. The skin stands
    1.75 to 6 m over the terrain (_offset): let through there, on a skyline it is a glassy strip before the sky.
    It fades only over nearly level ground, where it lies within GROUNDED of the terrain: flat shelves stay clear,
    even inside a gap. A hollow at the foot is not evidence of flat ground: feeding the overhead photo back into
    a tall triangle stretches it vertically. steps: kept in the signature for the border rule (_skin)."""
    apron = np.clip((.985 - up) / SHELF, 0., 1.)
    apron *= apron * (3. - 2. * apron)
    # One-cell-wide vertical jumps can span hundreds of metres and have
    # no interior vertices. Preserve their cover even at the last vertex.
    vertical = np.clip((.17 - up) / .10, 0., 1.)
    return np.maximum(apron, vertical)


def _skin(steps, up, slope, full, sag, foot):
    """(opacity, metres along the normal) of the skin's vertices: the face apart from its outer border.

    On the face (steps > 0: every cell round the vertex is the skin's) the skin stands at its full clearance
    and is opaque; where it fades (nearly level, _coverage) it lies within GROUNDED of the terrain. Its border
    vertices (steps 0: crest, sides, holes) go below the terrain as opaque as the face, so the skin ends where
    rock and ground intersect and nothing see-through stands before the sky. They go as deep as the terrain can
    sag between two of them (sag: the larger second difference, metres), else a gap shows under the edge.
    At a wall's foot (foot: _foot, 0 to 1) the border is clear and on the ground instead, and the vertices
    one cell in stand at FOOT_LIFT of the clearance: the rock fades out over the last cell. Opaque and diving there,
    a border in stairs shows as teeth of rock. A fade over more cells is see-through where the skin stands high.
    A wall one cell wide has only border vertices: it keeps its clearance. slope: the up that the clearance
    was taken with (lower at a sharp bend)."""
    weight = _coverage(steps, slope)
    face = np.where(weight < 1., np.minimum(full, GROUNDED * up), full)
    vertical = np.clip((.17 - up) / .10, 0., 1.)
    border = steps == 0
    lift = np.where(border, vertical * face - (1. - vertical) * (DIVE + np.minimum(.125 * sag, DIVE_SAG)), face)
    clear = np.where(border, np.minimum(vertical, weight), weight)
    low = np.maximum(np.where(border, 0., np.where(steps == 1, FOOT_LIFT, 1.)), vertical) * face
    return weight + foot * (clear - weight), lift + foot * (low - lift)


def _foot(mask, h, step):
    """How far the skin's border near each vertex is a lower one: 0 (a crest, a side, no border within two cells)
    to 1 (a wall's foot, or rock cut out by a road on the slope above it). Seen from below, solid ground lies behind
    the skin there, not the sky. Two signs added up: the ground is steeper above the border than below it, and it
    falls out of the skin. The mean over the border vertices near by: no step where the kinds meet.

    mask: the skin's cells, 3 more than the tile's on each side; h: the heights of their corners and one more all
    round; step: metres of a cell in each row of the corners inside the mask's edge. All of it is ground that both
    tiles at a shared edge sample alike, so they find the same value on it."""
    cells = mask.view(np.uint8)
    count = cells[:-1, :-1] + cells[1:, :-1] + cells[:-1, 1:] + cells[1:, 1:]
    border = ((count > 0) & (count < 4)).astype(float)
    # Two cells each way: a border runs in stairs, and its corners must not take turns.
    bend = h[2:-2, 4:] + h[2:-2, :-4] + h[4:, 2:-2] + h[:-4, 2:-2] - 4. * h[2:-2, 2:-2]
    # The fall towards the bare side of the four cells.
    signed = cells.view(np.int8)
    east = signed[:-1, 1:] + signed[1:, 1:] - signed[:-1, :-1] - signed[1:, :-1]
    north = signed[1:, :-1] + signed[1:, 1:] - signed[:-1, :-1] - signed[:-1, 1:]
    fall = east * (h[2:-2, 3:-1] - h[2:-2, 1:-3]) + north * (h[3:-1, 2:-2] - h[1:-3, 2:-2])
    # Bounded alike both ways, so that the stairs of a side cancel out in the mean.
    foot = border * np.minimum(np.maximum((bend + .5 * fall) / (2. * step[:, None]), -1.), 1.)
    if not np.isfinite(foot).all():
        np.nan_to_num(foot, copy=False)
    near, side, far = NEAR
    for _ in range(2):
        foot, border = ((near * a[2:-2] + side * (a[1:-3] + a[3:-1]) + far * (a[:-4] + a[4:])).T
                        for a in (foot, border))
    foot /= np.maximum(border, 1e-9)
    return np.minimum(np.maximum((foot - FOOT[0]) / (FOOT[1] - FOOT[0]), 0.), 1.)


def _offset(up, step):
    """Bound the visual skin's clearance in metres. Only steep
    terrain needs the extra half-cell to clear coarser terrain triangles."""
    # Let the skin clear the finer ground at convex shoulders. Retain
    # the same 1.75 m cap and return to zero clearance on level ground.
    base = 1.75 * np.clip((1. - up) / .18, 0., 1.)
    # A near-vertical fold can lose almost half a cell to the terrain
    # between samples. Only those folds need the extra clearance.
    limit = MAX_OFFSET - 1.75 - 1.1 * np.clip((up - .10) / .10, 0., 1.)
    return base + np.clip((.62 - up) / .19, 0., 1.) * np.minimum(.5 * step, limit)


def _compact(indices):
    """Equivalent to unique with inverse for bounded grid and chart IDs.
    No sorting. Largest possible ID is below four times the vertex count."""
    used = np.flatnonzero(np.bincount(indices))
    lut = np.empty(used[-1] + 1, dtype=np.int32)
    lut[used] = np.arange(len(used))
    return used, lut[indices]


def chart(pos, tris, normals, lat, lon, z, offset):
    """Map both the near rock skin and existing terrain to the same bedding."""
    import farcliffs
    # Elevation alone collapses the texture at the foot. Tilt each wall
    # projection uphill so V includes horizontal run as the slope eases.
    # Choose one sign per triangle. Opposite faces need separate UVs, but
    # both use geographic coordinates so a tile boundary adds no phase.
    axes = farcliffs.projection_axes(pos, tris, np.zeros(len(tris), np.int8))
    downhill = normals[tris, (~axes).astype(np.intp)[:, None]]
    charts = axes + 2 * (downhill.sum(axis=1) > 0)
    keys, out = _compact((4 * tris + charts[:, None]).ravel())
    vtx = keys // 4
    chart = keys % 4
    along = np.where(chart % 2, lat[vtx], lon[vtx]) * 111320.
    u = (along + 0.14 * z[vtx]) / REPEAT
    # Project the displaced surface, too. At the bend the shift can
    # change the length of a single apron edge by several metres.
    across = np.where(chart % 2, lon[vtx], lat[vtx]) * 111320.
    # Approximate longitude scale at mid latitudes. A fixed scale
    # keeps phase continuous along north/south tile joins.
    across *= np.where(chart % 2, .34, .47)
    across += .47 * np.where(chart % 2, offset[vtx, 0], offset[vtx, 1])
    v = (.94 * (z[vtx] + offset[vtx, 2]) + np.where(chart < 2, across, -across) - .09 * along) / REPEAT
    # Vary bed thickness and lateral scale over several repeats. Smooth
    # long waves avoid kinks on triangles spanning a large height change.
    a = along / REPEAT
    uv = np.column_stack((u + .23 * dnp.sin(1.63*a) + .048 * dnp.sin(3.2*a + .47*v),
                          v + .064 * dnp.sin(1.53*a + .63*v) + .032 * dnp.sin(4.3*a - .21*v)))

    # Remove whole repeats per chart before converting to float32.
    origins = np.full((4, 2), np.inf)
    np.minimum.at(origins, chart, uv)
    uv -= np.floor(origins)[chart]
    return vtx, out.reshape(-1, 3), uv


def _mesh(tile, lat, lon, h, keep, cache_dir, halo, steps, rise, foot, waiting=None, until=None):
    import cliffcolors
    if np.count_nonzero(keep) < 24:
        return None
    j, i = np.nonzero(keep)
    width = h.shape[1]
    ids = j * width + i
    used, idx = _compact((ids[:, None] + [0, 1, width + 1, width]).ravel())
    # On a saddle, take the higher diagonal. The lower one cuts through
    # the terrain and can expose a long sliver of the underlying photo.
    q = idx.reshape(-1, 4)
    vals = h.ravel()[used][q]
    high = vals[:, 0] + vals[:, 2] >= vals[:, 1] + vals[:, 3]
    tris = np.where(high[:, None], q[:, [0, 1, 2, 0, 2, 3]], q[:, [0, 1, 3, 1, 2, 3]]).reshape(-1, 3)
    grid_lat, grid_lon = lat, lon
    lat, lon, z = lat.ravel()[used], lon.ravel()[used], h.ravel()[used]
    pos = np.column_stack(tile.frame.geodetic_to_enu(lat, lon, z))
    # Central differences from a shared border (halo: two samples). An edge vertex
    # gets the same offset on both tiles even if one chart ends at the join.
    # Evaluate the Mercator scale at each vertex. Using tile.box here
    # gives the same border two slightly different normals and opacities.
    step = (2 * np.pi * 6378137. / (1 << tile.z)) * dnp.cos(np.radians(lat)) / (width - 1)
    j, i = np.divmod(used, width)
    east, west, north, south = halo[j+2, i+3], halo[j+2, i+1], halo[j+3, i+2], halo[j+1, i+2]
    dx = (east - west) / (2 * step)
    dy = (north - south) / (2 * step)
    normals = np.column_stack((-dx, -dy, np.ones_like(dx)))
    if not np.isfinite(normals).all():
        np.nan_to_num(normals, copy=False)
    normals /= dnp.norm(normals, axis=1, keepdims=True)
    tint, missing = _tint(cache_dir, grid_lat.ravel()[used], grid_lon.ravel()[used])
    # The smoothed normal is for shading. At a sharp bend it can
    # underestimate the clearance needed by the finer terrain. Use
    # the four incident cells, including those across the tile edge.
    peak = np.fmax.reduce((rise[j, i], rise[j+1, i], rise[j, i+1], rise[j+1, i+1]))
    up = normals[:, 2]
    corner = step / np.sqrt(step * step + peak)
    clearance = up + np.clip((1. - up) * 5., 0., .8) * (corner - up)
    across, along = east + west - 2. * z, north + south - 2. * z
    # On a sharp ridge the slopes either side cancel out in the central difference: it reads as a level shelf, and
    # a clear vertex on the ground between lifted rock is a see-through notch before the sky. There the skin takes
    # at least the slope from which on it is opaque. Two cells each way as well: a crest can be level for a cell
    # either side. A shelf in a face has ground behind it, its bends cancel out, and it stays clear.
    level = np.flatnonzero(clearance > SOLID)
    if len(level):
        j, i = j[level], i[level]
        wide = halo[j+2, i+4] + halo[j+2, i] + halo[j+4, i+2] + halo[j, i+2] - 4. * z[level]
        bend = np.minimum((across + along)[level], .5 * wide) / step[level]
        ridge = np.nan_to_num(np.minimum(np.maximum((-RIDGE[0] - bend) / RIDGE[1], 0.), 1.))
        clearance[level] = np.minimum(clearance[level], 1. - ridge * (1. - SOLID))
    weight, lift = _skin(steps.ravel()[used], up, clearance, _offset(clearance, step),
                         np.nan_to_num(np.maximum(np.abs(across), np.abs(along))), foot.ravel()[used])
    # Invisible primitives can still write depth on the translucent path,
    # and a triangle between border vertices alone lies under the ground.
    tris = tris[np.any((weight[tris] > 0.) & (lift[tris] > 0.), axis=1)]
    if not len(tris):
        return None
    _photo_wait(missing, waiting, until)
    # Bake the same geographic bands before splitting vertices across UV charts.
    colors, weight = _bands_native().rock_paint(lat, lon, z, np.require(tint, float, "CA"),
                                               np.require(weight, float, "CA"))
    offset = normals * lift[:, None]
    pos += offset
    pos -= [*tile.box[:2], 0]
    vtx, out, uv = chart(pos, tris, normals, lat, lon, z, offset)
    # The shared road fade map's U goes from clear (0) to solid (.5).
    # Vertex alpha alone tints BeamNG's base colour.
    # The centre rows of the ramp are identical. Store the unshifted grid address in
    # its low bits, within .001 of the centre row. Float32 stores this
    # exactly even after the CDAE V flip. UV chart splits share an address.
    fade = np.column_stack((.5 * weight, .5 - used / 1048576.))
    return dict(positions=pos[vtx], tris=out, normals=normals[vtx],
                uvs=uv, uvs2=fade[vtx], colors=colors[vtx], material=MATERIAL, close=False)


def stream_shape(mesh):
    """Expose just the opacity vector of a projected wall to the client.

    One small plain shape allows a local fade at the stream frontier without
    prebuilding edge combinations. Interior-only faces keep normal compression.
    """
    import cdae
    # Use the writer's exact offsets. Re-decoding every finished wall
    # and searching its bytes can also pick UV0 if both vectors match.
    spans = []
    raw = cdae.encode(**mesh, packed=False, uv2_spans=spans)
    if len(spans) != 1:
        return cdae.pack(raw), None
    at, count = spans[0]
    if not 0 < count <= 4 * (CELLS + 1) * (CELLS + 1):
        return cdae.pack(raw), None
    uv = np.frombuffer(raw, "<f4", count=2 * count, offset=at).reshape(count, 2)
    j, i = np.divmod(((uv[uv[:, 0] > 0, 1] - .5) * 1048576).astype(np.int32), CELLS + 1)
    # Only request updates on sides and corners within the blend band.
    # Bit order matches cliffedge.lua. Grid j grows north, tile y south.
    band = 6
    w, e, s, n = i < band, i > CELLS - band, j < band, j > CELLS - band
    # A wall ending naturally short of the border already fades. The
    # corners can still meet the exposed side of an adjacent wall.
    sides = (i == 0, i == CELLS, j == 0, j == CELLS, w & s, e & s, w & n, e & n)
    mask = sum(1 << k for k, side in enumerate(sides) if side.any())
    if not mask:
        return cdae.pack(raw), None
    return raw, [at, count, CELLS, band, mask]


def build(tile, dem, zoom, surface, cells, widths, cache_dir=None, waiting=None, until=None):
    """waiting, until: lists that take what the wall's photo holds back (_photo_wait)."""
    import dem as demmod
    import geotiles
    if surface is None or tile.z != geotiles.Z or abs(tile.frame.lat0) >= 75:
        return None
    south, west, north, east = geotiles.info(tile.gx, tile.gy, tile.z)[2:]
    x0, y0, x1, y1 = tile.box

    # The detailed grid usually reads the same elevation tiles as the
    # probe. Keep their raw decodes only through this pair of samples.
    decoded = demmod.ProbeTiles()

    def sample(n, border=0, inset=0., rise=0.):
        steps = np.arange(-border, n + 1 + border) / n
        if inset:
            steps = inset + (1. - 2. * inset) * steps
        # Dense row-major arrays pass directly to the DEM sampler.
        lat = np.empty((len(steps), len(steps)))
        lon = np.empty_like(lat)
        lat[:] = (south + (north - south) * steps)[:, None]
        lon[:] = west + (east - west) * steps
        decoded.raw = False
        h = dem.sample(lat, lon, zoom, cached_only=True, decoded=decoded)
        if decoded.raw and np.isfinite(h).all() and (not rise or (_rise_squared(h) > rise * rise).any()):
            # A tile as its source sent it: the terrain's own copy can differ
            # (Canadian and Hong Kong lidar). Stand on the terrain's heights.
            # They can be a download: not for ground rising less than rise.
            h = dem.sample(lat, lon, zoom)
        if not np.isfinite(h).all():
            import revisit
            revisit.fault(here=True)
        return lat, lon, h

    # Use slightly finer spacing than the mesh to catch ledges
    # straddling a cell. The inset keeps probe taps inside this tile.
    width = .5 * ((x1 - x0) + (y1 - y0))
    span = width * (1. - 2. * PROBE_INSET) / PROBE
    probe = _rise_squared(sample(PROBE, inset=PROBE_INSET, rise=RAW_PROBE_GRADE * span)[2])
    if not (probe > dnp.sq(PROBE_GRADE * span)).any():
        return None
    # Include the entire stencil on both sides of a geotile edge. A wall
    # just outside this tile can still seed the shoulder inside it.
    la, lo, heights = sample(CELLS, border=BORDER)
    decoded.clear()
    lat, lon, h = (a[BORDER:-BORDER, BORDER:-BORDER] for a in (la, lo, heights))
    halo = heights[BORDER-2:2-BORDER, BORDER-2:2-BORDER]
    rise = _rise_squared(heights)
    g = rise / dnp.sq(width / CELLS)
    steep = (g >= MIN_GRADE * MIN_GRADE) & np.isfinite(g)
    # Within a confirmed cliff tile a short ledge may have just
    # one steep cell. Require a second sloping cell within two steps.
    core = (g >= CORE_GRADE * CORE_GRADE) & steep
    n = len(g) - 4
    # The same 5x5 support count in two passes. At most 25 votes.
    votes = steep.astype(np.uint8)
    rows = sum(votes[:, i:i+n] for i in range(5))
    support = sum(rows[j:j+n] for j in range(5))
    keep = core[2:-2, 2:-2] & (support >= 2)
    for k in range(SHOULDER):
        n -= 2
        edge = k + 3
        keep = steep[edge:-edge, edge:-edge] & np.logical_or.reduce(
            [keep[j:j+n, i:i+n] for j in range(3) for i in range(3)])
    trim = 2 + SHOULDER
    keep = _apron(keep, g[trim:-trim, trim:-trim])
    j, i = np.nonzero(keep)
    if len(i) < 24:
        return None
    south_north = la[:, 0]
    row, col = j + BORDER - FEATHER, i + BORDER - FEATHER
    la = (la[row, col] + la[row + 1, col]) * .5
    lo = (lo[row, col] + lo[row, col + 1]) * .5
    classes, complete = surface.classes(la, lo, fetch=False)
    if not complete:
        import revisit
        revisit.fault(here=True)
    # Forest-labelled pixels include tree crowns above a vertical face.
    # Reject water, urban, crops, permanent ice and unclassified land.
    allowed = (classes == 10) | (classes == 20) | (classes == 30) | (classes == 60)
    if not allowed.any():
        return None
    import roads
    import surface as surfacemod
    lines = surfacemod._roads_list_enu(tile.frame, cells, surface.urban, widths, bounds=tile.box)
    if lines:
        xy = np.column_stack(tile.frame.geodetic_to_enu(la, lo, np.zeros_like(la))[:2])
        segs = roads._Segs({k: (pts[:, :2], spec.width / 2) for k, (_, spec, pts, _) in enumerate(lines)})
        # Reserve the old road clearance even for a shifted corner of
        # a larger cell. The road check measures from cell centres.
        radius = .5 * dnp.hypot(x1 - x0, y1 - y0) / CELLS
        allowed &= ~segs.near(xy, 10. + radius + MAX_OFFSET)
    keep[j, i] = allowed
    steps = _edge_field(keep)
    ring = BORDER - 4       # three more cells than the tile's, and one more
    metres = 2 * np.pi * 6378137. / (1 << tile.z) * dnp.cos(np.radians(south_north[ring+2:-ring-2])) / CELLS
    foot = _foot(keep[FEATHER-3:3-FEATHER, FEATHER-3:3-FEATHER], heights[ring:-ring, ring:-ring], metres)
    keep = keep[FEATHER:-FEATHER, FEATHER:-FEATHER]
    return _mesh(tile, lat, lon, h, keep, cache_dir, halo, steps, rise[BORDER-1:1-BORDER, BORDER-1:1-BORDER],
                 foot, waiting, until)


def tile_mesh(*args):
    try:
        return build(*args)
    except Exception:
        import revisit
        revisit.fault(here=True)
        log.exception('Skipping optional projected rock')
        return None


def _bands_native():
    import fast
    fast.require(742, "rock mineral bands")
    fast.require_abi("ROCK_BANDS_ABI", 1, "rock mineral bands")
    return fast._ef


def mineral(lat, lon, z):
    """The same mineral bands across near and distant projections."""
    if all(type(a) is np.ndarray and a.ndim == 1 and a.dtype == np.float64 and a.flags.carray
           for a in (lat, lon, z)) and len(lat) == len(lon) == len(z):
        return _bands_native().rock_mineral(lat, lon, z)
    coords = np.broadcast_arrays(lat, lon, z)
    shape = coords[0].shape
    arrays = [np.require(a, np.float32 if a.dtype == np.float32 else np.float64, "CA").ravel()
              for a in coords]
    result = _bands_native().rock_mineral(*arrays)
    return tuple(a.reshape(shape) if shape else a[0] for a in result)
