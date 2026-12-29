"""Draw-only detail on sharp banks absent from the coarser, ungraded wall DEM.

Use the completed block's quantised heights and final material indices. No
second terrain sample, land-cover lookup or full-resolution float height grid.
"""
import logging
import os
import threading

import numpy as np

log = logging.getLogger('earthd.cutbanks')
# A single optional shape, bounded even in very rough terrain.
REPEAT_M = 48.
MAX_CELLS = 5120
MAX_BYTES = 320 * 1024
_ADDING = tuple(threading.Lock() for _ in range(16))    # add(): one at a time a block (two may share a lock: a wait)


def _seeds(q, scale):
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
    rise = np.maximum(hi[:, 1:], hi[:, :-1]) - np.minimum(lo[:, 1:], lo[:, :-1])
    if rise.max() < 1.2 / scale:
        return None
    steep = np.zeros((size*8, size*8), bool)
    # Four cells of alignment padding, then one for the hidden block rim.
    steep[5:n+2, 5:n+2] = rise[1:-1, 1:-1] >= 1.2 / scale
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
    import sheerrock
    import surface
    n = len(qgrid)
    if n < 32 or idx is None:
        return None
    seeds = _seeds(qgrid, quantum / square)
    if seeds is None:
        return None
    j, i, grade = seeds
    # Prefer isolated sharp breaks over the shoulders of a sustained cliff.
    strong = grade >= 4.
    if not strong.any():
        return None
    # Follow the jump into its shallower ends, without growing a new skin
    # across isolated roughness. Adjacent samples can cross an 8 m cell.
    # Count supporting cells inside a 7x7 neighbourhood in two sparse passes.
    near = np.zeros((n+6, n+6), np.uint8)
    off = np.arange(-3, 4)
    np.add.at(near, (j[strong, None]+3, i[strong, None]+3+off), 1)
    votes = near[j[:, None]+3+off, i[:, None]+3].sum(axis=1)
    keep = (grade >= 2.8) & (votes >= 3)
    j, i, grade = j[keep], i[keep], grade[keep]
    if not 4 <= len(j) <= MAX_CELLS:
        return None
    cells = j*n + i
    corners = np.array([0, 1, n+1, n])
    vertices = cells[:, None] + corners
    used, ids = np.unique(vertices.ravel(), return_inverse=True)
    weights = np.zeros(len(used))
    np.maximum.at(weights, ids, np.repeat(np.clip((grade-1.8)/4., .35, 1.), 4))
    # Only vertices surrounded by eligible cells can carry opacity. Every
    # adjacent quad then reaches zero at the boundary, including tunnel holes.
    allowed = np.zeros(256, bool)
    allowed[[surface.ROCK, surface.FOREST, surface.GRASS, surface.DRYGRASS, surface.BUSH]] = True
    adjacent = used[:, None] - corners
    weights[~allowed[idx.ravel()[adjacent]].all(axis=1)] = 0.
    y, x = np.divmod(used, n)
    weights[(x <= 1) | (y <= 1) | (x >= n-2) | (y >= n-2)] = 0.
    cells = np.unique(adjacent[weights > 0])
    if not len(cells) or len(cells) > MAX_CELLS:
        return None
    verts, lut = np.unique((cells[:, None] + corners).ravel(), return_inverse=True)
    fade = np.zeros(len(verts))
    active = weights > 0
    fade[np.searchsorted(verts, used[active])] = weights[active]
    z = qgrid.ravel()[verts] * quantum
    y, x = np.divmod(verts, n)
    x, y = x*square, y*square
    # Pick the upper diagonal so a saddle cannot bury the visual surface.
    quads = lut.reshape(-1, 4)
    a, b, c, d = z[quads].T
    tris = np.where((a+c >= b+d)[:, None], quads[:, [0, 1, 2, 0, 2, 3]],
                    quads[:, [0, 1, 3, 1, 2, 3]]).reshape(-1, 3)
    tris = tris[(fade[tris] > 0).any(axis=1)]
    # Clearance tapers to zero along the outer boundary of the patch.
    pos = np.column_stack((x, y, z + .13*square*fade))
    # Use the strongest projection per face. On gentler shelves, where a
    # vertical chart would itself stretch, keep a horizontal projection.
    p, r, s = pos[tris].transpose(1, 0, 2)
    axis = np.argmax(np.abs(np.cross(r-p, s-p)), axis=1)
    keys, remap = sheerrock._compact((3*tris + axis[:, None]).ravel())
    v, axis = np.divmod(keys, 3)
    u = np.where(axis == 0, y[v]+origin[1], x[v]+origin[0])
    w = np.where(axis == 2, y[v]+origin[1], z[v]+origin[2])
    uv = np.column_stack((u, w)) / REPEAT_M
    uv -= np.floor(uv.min(axis=0))
    # Less green in bare stone, more on grass and forest shoulders.
    tint = np.full((len(v), 4), [149, 168, 152, 255], np.uint8)
    tint[idx.ravel()[verts[v]] == surface.ROCK, :3] = [167, 171, 161]
    return dict(positions=pos[v], tris=remap.reshape(-1, 3), uvs=uv,
                uvs2=np.column_stack((.5*fade[v], np.full(len(v), .5))),
                colors=tint, material=sheerrock.MATERIAL, close=False)


def add(info, out_dir):
    """The rock on a finished block's short banks, once: info["cutBanks"], None when it has none. Only for a player
    with "Fill terrain gaps" on (rimskirt.lua draws it), so not part of the block's build: the heights and materials
    are read back from its .ter (never on the event loop). Asked twice at once, the second waits for the first's."""
    import cliffsettings
    if "cutBanks" in info or info.get("provisional") or not cliffsettings.SETTINGS.projected:
        return
    with _ADDING[hash(info.get("ter")) % len(_ADDING)]:
        if "cutBanks" not in info:
            _add(info, out_dir)


def _add(info, out_dir):
    if info.get("ter") and info.get("mats"):
        try:
            with open(os.path.join(out_dir, info["ter"]), 'rb') as f:
                n = int.from_bytes(f.read(5)[1:], 'little')
                q = np.fromfile(f, '<u2', n*n).reshape(n, n)
                local = np.fromfile(f, np.uint8, n*n).reshape(n, n)
        except (OSError, ValueError) as err:
            log.warning('Cut bank detail unavailable: %s', err)
            return
        ids = np.full(256, 255, np.uint8)       # (255: a hole)
        ids[:len(info["mats"])] = info["mats"]
        write(info, out_dir, q, ids[local])
    info.setdefault("cutBanks", None)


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
