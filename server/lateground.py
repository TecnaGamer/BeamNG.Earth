"""The ground and streets a game was sent before a cell's lidar came, replaced once its plans are complete (2026-12-29).

latework.py plans such a cell again and keeps the complete plans, but the processes had the short ones in memory, so
the game kept what it was sent for the whole session (Washington I-395: a 4 m hill on the highway). Once the late work
round the kept cells is through, earthd.Server.late_publish names them in the run's late file; every process drops what
it planned short before its next job (blockworker.late_refresh) and reads the complete plans, so the bytes are those of
a run that had all data from the start. The block in use is then built again and compared with the one the game has: up
to SAME_M apart, nothing is sent; else it waits until the car is NEAR_CLEAR_M from all of the road geotiles on the
changed ground, and goes with them in one step (Connection.late_refresh). Nothing here runs while no data was late."""
import math

import numpy as np

import geotiles
import heightmap

SAME_M = 0.10           # m: a block whose heights moved no more than this is not sent again
NEAR_CLEAR_M = 400.0    # m from the car to the changed area before it is replaced (as rockheal's)
NEAR_S = 2.0            # s between two replacements (one block, or one road geotile outside it)
SETTLE_S = 3.0          # s after the last kept cell before they are taken together
PENDING_MAX_S = 180.0   # s the kept cells wait at most for the late work beside them
POOL = 8                # samples a side of the squares the changed ground is looked at in


def cell_box(frame, cell, pad=0.0):
    """(x0, y0, x1, y1) of map cell (z, x, y) in the frame, pad m round it."""
    import mapcells
    w, s, e, n = mapcells.CellKey(*cell).bounds()
    x, y, _ = frame.geodetic_to_enu(np.array([s, s, n, n]), np.array([w, e, w, e]), 0.0)
    return float(np.min(x)) - pad, float(np.min(y)) - pad, float(np.max(x)) + pad, float(np.max(y)) + pad


def overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def block_box(key, size):
    half = size * heightmap.SQUARE / 2
    return key[1] - half, key[2] - half, key[1] + half, key[2] + half


def tile_box(frame, t):
    q = np.asarray(geotiles.quad(frame, *t), np.float64).reshape(-1, 2)
    return float(q[:, 0].min()), float(q[:, 1].min()), float(q[:, 0].max()), float(q[:, 1].max())


def box_dist(b, x, y):
    return math.hypot(max(b[0] - x, 0.0, x - b[2]), max(b[1] - y, 0.0, y - b[3]))


BINS = 16               # squares a side of a cell the changed roads and decks are put in (~120 m)
STEP_M = 40.0           # m between the points of a changed stretch put in them


def cell_degrees(cell):
    """Map cell (z, x, y) as a (south, west, north, east) box."""
    import mapcells
    w, s, e, n = mapcells.CellKey(*cell).bounds()
    return s, w, n, e


def _stretches(xy, moved):
    """Points at most STEP_M apart along the segments of line xy (n, 2) with an end that moved (n,)."""
    xy = np.asarray(xy, np.float64)
    if len(xy) < 2:
        return xy[moved]
    seg = moved[:-1] | moved[1:]
    a, b = xy[:-1][seg], xy[1:][seg]
    if not len(a):
        return a
    n = int(np.max(np.hypot(*(b - a).T)) // STEP_M) + 2
    t = np.linspace(0.0, 1.0, n)[None, :, None]
    return (a[:, None] * (1.0 - t) + b[:, None] * t).reshape(-1, 2)


def _off(a, b, tol):
    """(n,) where two (n, ...) arrays differ by more than tol (NaN: only from a number); None when their shapes do."""
    if a is None and b is None:
        return False
    if a is None or b is None or np.shape(a) != np.shape(b):
        return None
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    d = (np.abs(a - b) > tol) | (np.isnan(a) != np.isnan(b))
    return d.reshape(len(a), -1).any(axis=1)


def _plan_moved(p, q):
    """(n,) the stations where plan q's road stands or is cut otherwise than p's, on the same line."""
    all_ = np.ones(len(p.xy), bool)
    out = np.zeros(len(p.xy), bool)
    if (p.half, p.road_half, p.max_wall) != (q.half, q.road_half, q.max_wall):
        return all_
    for a, b, tol in ((p.z, q.z, SAME_M), (p.widen, q.widen, SAME_M), (p.cut, q.cut, SAME_M),
                      (p.bank, q.bank, SAME_M / max(p.half, 1.0))):
        d = _off(a, b, tol)
        if d is None:
            return all_
        if d is not False:          # (a cutting's rows are the segments': station i's is the one after it)
            out[:len(d)] |= d
    return out


def changed_boxes(old, new, frame, cell):
    """[(south, west, north, east) degrees] of the ground where two plans of map cell cell (plancache.read_file; frame:
    their planning frame) differ by more than SAME_M: a road's heights, cuttings or a corrected deck's rows, a road or
    deck only one of them has. []: the same."""
    pts = []

    def pair(xs, ys, key, line, moved):
        left = {}
        for x in xs:
            left.setdefault(key(x), []).append(x)
        for y in ys:
            was = left.get(key(y))
            if was:
                m = moved(was.pop(0), y)
                if m.any():
                    pts.append(_stretches(line(y), m))
            else:
                pts.append(_stretches(line(y), np.ones(len(line(y)), bool)))
        for x in (x for was in left.values() for x in was):
            pts.append(_stretches(line(x), np.ones(len(line(x)), bool)))

    def deck_moved(a, b):
        d = _off(a[3], b[3], SAME_M)
        return np.full(len(b[1]), d is None or bool(np.any(d)))
    pair(old[0], new[0], lambda fp: (fp[0], np.asarray(fp[1].xy).tobytes()), lambda fp: fp[1].xy,
         lambda a, b: _plan_moved(a[1], b[1]))
    pair(old[4] or (), new[4] or (), lambda d: (d[0], np.asarray(d[1]).tobytes()), lambda d: d[1], deck_moved)
    pts = [p for p in pts if len(p)]
    if not pts:
        return []
    p = np.concatenate(pts)
    la, lo, _ = frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
    s, w, n, e = cell_degrees(cell)
    dy, dx = (n - s) / BINS, (e - w) / BINS
    rows = {}
    for j, i in set(zip(np.floor((np.asarray(la) - s) / dy).astype(int).tolist(),
                        np.floor((np.asarray(lo) - w) / dx).astype(int).tolist())):
        rows.setdefault(j, []).append(i)
    out = []
    for j in sorted(rows):          # (the squares side by side in a row as one box)
        run = sorted(rows[j])
        a = b = run[0]
        for i in run[1:] + [None]:
            if i is not None and i == b + 1:
                b = i
                continue
            out.append((s + j * dy, w + a * dx, s + (j + 1) * dy, w + (b + 1) * dx))
            a = b = i
    return out


def frame_boxes(frame, boxes, pad=0.0):
    """(n, 4) (x0, y0, x1, y1) of degree boxes in the frame, pad m round each."""
    if not len(boxes):
        return np.zeros((0, 4))
    b = np.asarray(boxes, np.float64)
    x, y, _ = frame.geodetic_to_enu(b[:, [0, 0, 2, 2]].ravel(), b[:, [1, 3, 1, 3]].ravel(), 0.0)
    x, y = np.asarray(x).reshape(-1, 4), np.asarray(y).reshape(-1, 4)
    return np.stack([x.min(1) - pad, y.min(1) - pad, x.max(1) + pad, y.max(1) + pad], axis=1)


def read_heights(path, info):
    """The block's heights (row 0 = south) from its .ter, or None."""
    from l0roads import read_ter
    try:
        return heightmap.heights(read_ter(path)[0], info["zBase"], info["maxHeight"])
    except Exception:       # (gone, or no whole file: compared as changed)
        return None


def changed_tiles(old, new, key, frame):
    """The road geotiles {(gx, gy)} on the ground that moved more than SAME_M between a block's two builds; None when
    they cannot be compared."""
    if old is None or new is None or old.shape != new.shape:
        return None
    moved = np.abs(new - old) > SAME_M
    if not moved.any():
        return set()
    n = moved.shape[0]
    pad = -n % POOL
    sq = np.pad(moved, ((0, pad), (0, pad))).reshape((n + pad) // POOL, POOL, (n + pad) // POOL, POOL).any(axis=(1, 3))
    j, i = np.nonzero(sq)
    x0, y0, _x1, _y1 = block_box(key, n)
    out = set()
    for a in (0, POOL):         # (each square's four corners: a geotile it only touches is taken too)
        for b in (0, POOL):
            la, lo, _ = frame.enu_to_geodetic(x0 + (i * POOL + a) * heightmap.SQUARE,
                                              y0 + (j * POOL + b) * heightmap.SQUARE, 0.0)
            out |= {tuple(int(v) for v in geotiles.tile_of(p, q)) for p, q in zip(np.atleast_1d(la), np.atleast_1d(lo))}
    return out
