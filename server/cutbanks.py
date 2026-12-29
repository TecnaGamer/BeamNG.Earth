"""Draw-only detail on sharp banks absent from the coarser, ungraded wall DEM.

Use the completed block's quantised heights and final material indices. No
second terrain sample, land-cover lookup or full-resolution float height grid.
"""
import logging
import math
import os

import numpy as np

import dnp

log = logging.getLogger('earthd.cutbanks')
# A single optional shape, bounded even in very rough terrain.
REPEAT_M = 48.
MAX_CELLS = 5120
MAX_BYTES = 320 * 1024


def _seeds(q, scale, idx):
    import surface
    # Look for a steep jump on otherwise moderate ground. Reject sustained
    # walls on an 8-square lattice before gathering individual heights.
    n = len(q)
    # Centre each 8x8 window on the same world lattice across block moves.
    # Clamp both ends to real heights, including the final partial patch.
    samples = np.clip(np.arange(-8, n+9, 8), 0, n-1)
    h = q[np.ix_(samples, samples)]
    size = len(h)-2
    taps = [h[j:j+size, i:i+size] for j in range(3) for i in range(3)]
    patch = (np.maximum.reduce(taps) - np.minimum.reduce(taps)) < 12.5 / scale
    # The unsigned range of the four corners cheaply bounds each edge
    # without overflowing at 32768. A 2x stretch needs at least one edge
    # rising sqrt(3/2) squares. Only gather the survivors at full precision.
    lo = np.minimum(q[1:], q[:-1])
    hi = np.maximum(q[1:], q[:-1])
    rise = np.maximum(hi[:, 1:], hi[:, :-1])
    rise -= np.minimum(lo[:, 1:], lo[:, :-1])
    # A dirt seed needs grade >= 1.5, so at least one edge must
    # rise by sqrt(1.5 / 2) squares. Skip the masks on flat blocks.
    if rise.max() < math.sqrt(.75) / scale:
        return None
    steep = np.zeros((size*8, size*8), bool)
    # Follow the shallower ends of a graded dirt bank. The last cell
    # still has four valid heights. Let the fade reach the outer vertex.
    # Integer thresholds avoid casting the entire grid to doubles.
    hot = rise >= math.ceil(1.2 / scale)
    hot |= (idx[:-1, :-1] == surface.DIRT) & (rise >= math.ceil(.7 / scale))
    steep[5:n+3, 5:n+3] = hot[1:, 1:]
    steep.reshape(size, 8, size, 8)[:] &= patch[:, None, :, None]
    ids = np.flatnonzero(steep)
    if not 4 <= len(ids) <= MAX_CELLS * 16:
        return None
    j, i = np.divmod(ids, size*8)
    j, i = j-4, i-4
    a, b, c, d = (q[y, x].astype(float) for y, x in
                  ((j, i), (j, i+1), (j+1, i), (j+1, i+1)))
    dx = np.maximum(np.abs(b-a), np.abs(d-c))
    dy = np.maximum(np.abs(c-a), np.abs(d-b))
    grade = (dx*dx + dy*dy) * (scale * scale)
    return j, i, grade


def mesh(qgrid, idx, square, quantum, origin):
    """One cell of feather outside narrow cuts. Never cover paved ground or holes."""
    import surface
    n = len(qgrid)
    if n < 32 or idx is None:
        return None
    seeds = _seeds(qgrid, quantum / square, idx)
    if seeds is None:
        return None
    j, i, grade = seeds
    # Grade stores squared rise per square. A grade of 3 gives 2x
    # area stretch on a plane with a horizontal photo.
    # Use the same 7x7 vote for a run of high natural steps or a cut
    # alongside dirt. A painted trail can be several squares wider than
    # the roadbed. Require an actual steep face even on that material.
    dirt = idx[j, i] == surface.DIRT
    shoulder = dirt.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                shoulder |= idx[j+dy, i+dx] == surface.DIRT
    strong = (grade >= 4.) | (shoulder & (grade >= 2.5)) | (dirt & (grade >= 1.5))
    # A rim cell lacks neighbours on the outside, so use its own
    # grade and taper to zero at the last visible grid point.
    rim = (i == n-2) | (j == n-2) | (i == 1) | (j == 1)
    if not strong.any() and not rim.any():
        return None
    near = np.zeros((n+6, n+6), np.uint8)
    off = np.arange(-3, 4)
    np.add.at(near, (j[strong, None]+3, i[strong, None]+3+off), 1)
    votes = near[j[:, None]+3+off, i[:, None]+3].sum(axis=1)
    keep = ((grade >= 3.) & ((votes >= 3) | shoulder | rim)) | (dirt & (votes > 0) & (grade >= .8))
    j, i, grade = j[keep], i[keep], grade[keep]
    if not 4 <= len(j) <= MAX_CELLS:
        return None
    cells = j*n + i
    corners = np.array([0, 1, n+1, n])
    vertices = cells[:, None] + corners
    used, ids = np.unique(vertices.ravel(), return_inverse=True)
    weights = np.zeros(len(used))
    strength = dnp.interp(grade, [.8, 1.6, 3., 5.8], [.08, .38, .55, 1.])
    np.maximum.at(weights, ids, np.repeat(strength, 4))
    # Only vertices surrounded by eligible cells can carry opacity. Every
    # adjacent quad then reaches zero at the boundary, including tunnel holes.
    allowed = np.zeros(256, bool)
    allowed[[surface.ROCK, surface.FOREST, surface.GRASS, surface.DRYGRASS, surface.BUSH, surface.DIRT]] = True
    adjacent = used[:, None] - corners
    weights[~allowed[idx.ravel()[adjacent]].all(axis=1)] = 0.
    y, x = np.divmod(used, n)
    weights[(x <= 1) | (y <= 1) | (x >= n-1) | (y >= n-1)] = 0.
    cells = np.unique(adjacent[weights > 0])
    if not len(cells) or len(cells) > MAX_CELLS:
        return None
    verts, lut = np.unique((cells[:, None] + corners).ravel(), return_inverse=True)
    fade = np.zeros(len(verts))
    active = weights > 0
    fade[np.searchsorted(verts, used[active])] = weights[active]
    return _project(qgrid, idx, square, quantum, origin, cells, verts, lut.reshape(-1, 4), fade)


def _project(qgrid, idx, square, quantum, origin, cells, verts, quads, fade):
    """Fit a continuous inclined chart wherever the local slope permits."""
    from farfield import torque_split45
    import sheerrock
    import surface

    n = len(qgrid)
    z = qgrid.ravel()[verts] * quantum
    y, x = np.divmod(verts, n)
    x, y = x*square, y*square
    # Match the game's alternating diagonals on trail cuts and gentle
    # saddles. Preserve the upper envelope on tall rock faces where
    # coarser terrain can otherwise bury the face as the camera recedes.
    row, col = np.divmod(cells, n)
    heights = z[quads]
    a, b, c, d = heights.T
    cover = idx.ravel()[verts]
    soil = cover == surface.DIRT
    cliff = (np.ptp(heights, axis=1) > 2*square) & ~soil[quads].any(axis=1)
    split = np.where(cliff, a+c >= b+d, torque_split45(col, row))
    tris = np.where(split[:, None], quads[:, [0, 1, 2, 0, 2, 3]],
                    quads[:, [0, 1, 3, 1, 2, 3]]).reshape(-1, 3)
    # Keep the overlay close to dirt surfaces and fade to zero clearance.
    z += square * fade * np.where(soil, .055, .13)
    # Use the 3-square trend to carry a tilted rock chart through a
    # bend. Reverse a chart only when it would stretch the local face.
    a, b, c, d = z[quads].T
    dx = np.column_stack((b-a, c-d))
    dy = np.column_stack((np.where(split, c-b, d-a), np.where(split, d-a, c-b)))
    left, right = np.maximum(col-1, 0), np.minimum(col+2, n-1)
    lo, hi = np.maximum(row-1, 0), np.minimum(row+2, n-1)
    h = qgrid[lo, left].astype(float) - qgrid[hi, right]
    k = qgrid[lo, right].astype(float) - qgrid[hi, left]
    east = (k >= h)[:, None]
    north = (-k >= h)[:, None]
    area = square + np.where(east, dx, -dx) + np.where(north, dy, -dy)
    # Chart area = area / sqrt(2) per unit run. Keep at least 1/sqrt(3)
    # of physical area. The local signs always satisfy that bound.
    flip = area < np.sqrt((2./3.) * (square*square + dx*dx + dy*dy))
    chart = (2*np.where(flip, dx >= 0, east) + np.where(flip, dy >= 0, north)).ravel()
    visible = (fade[tris] > 0).any(axis=1)
    chart, tris = chart[visible], tris[visible]
    pos = np.column_stack((x, y, z))
    keys, remap = sheerrock._compact((4*tris + chart[:, None]).ravel())
    v, chart = np.divmod(keys, 4)
    sx, sy = 2*(chart//2)-1, 2*(chart%2)-1
    xx, yy = x[v]+origin[0], y[v]+origin[1]
    u = (sy*xx - sx*yy) / math.sqrt(2.)
    w = (sx*xx + sy*yy + 2*(z[v]+origin[2])) / 2.
    uv = np.column_stack((u, w)) / REPEAT_M
    uv -= np.floor(uv.min(axis=0))
    # Less green in bare stone, more on grass and forest shoulders.
    tint = np.full((len(v), 4), [149, 168, 152, 255], np.uint8)
    material = cover[v]
    tint[material == surface.ROCK, :3] = [167, 171, 161]
    tint[material == surface.DIRT, :3] = [160, 150, 132]
    return dict(positions=pos[v], tris=remap.reshape(-1, 3), uvs=uv,
                uvs2=np.column_stack((.5*fade[v], np.full(len(v), .5))),
                colors=tint, material=sheerrock.MATERIAL, close=False)


def write(info, out_dir, qgrid, idx):
    """Publish a companion only for this .ter revision, leaving collision independent."""
    import cliffsettings
    if not cliffsettings.SETTINGS.projected or idx is None:
        return
    import cdae
    import heightmap
    import staging
    try:
        half = len(qgrid)*heightmap.SQUARE/2
        origin = (info['cx']-half, info['cy']-half, info['zBase'])
        shape = mesh(qgrid, idx, heightmap.SQUARE, info['maxHeight']/65536., origin)
        if shape is None:
            return
        data = cdae.encode(**shape)
        if len(data) > MAX_BYTES:
            return
        name = info['heightmap'][:-4] + '_banks.cdae'
        with staging.staged_write(os.path.join(out_dir, name)) as tmp:
            with open(tmp, 'wb') as target:
                target.write(data)
        info['cutBanks'] = name
    except Exception as err:
        log.warning('Cut bank detail unavailable: %s', err)
