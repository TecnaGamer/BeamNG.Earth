"""The ground and streets a game was sent before a cell's lidar came, replaced once its plans are complete (2026-12-29).

latework.py plans such a cell again and keeps the complete plans, but the processes had the short ones in memory, so
the game kept what it was sent for the whole session (Washington I-395: a 4 m hill on the highway). The kept plans are
read by no process of the session at first: the late pool answers where they differ from the short ones (changed_boxes),
and once every car is NEAR_CLEAR_M from that ground (earthd.Server.late_look) the cells are named in the run's late file
(late_publish): every process drops what it planned short before its next job (blockworker.late_refresh) and reads the
complete plans, so the bytes are those of a run that had all data from the start. The block in use is then built again
and compared with the one the game has: up to SAME_M apart, nothing is sent; else it waits until the car is NEAR_CLEAR_M
from all of the road geotiles on the changed ground, and goes with them in one step (Connection.late_refresh). The other
road geotiles on the changed boxes (a bridge deck's: the ground under it stays) are built again one by one after it, and
sent where they differ (roads.GeoTracker.compare). Nothing here runs while no data was late."""
import math

import numpy as np

import geotiles
import heightmap

SAME_M = 0.10           # m: a block whose heights moved no more than this is not sent again
NEAR_CLEAR_M = 400.0    # m from the car to the changed area before it is replaced (as rockheal's)
NEAR_S = 2.0            # s between two replacements (one block, or one road geotile outside it)
LOOK_S = 2.0            # s between two looks whether the cars are clear of the cells planned again
REBUILDS = 3            # late builds of one block a session: then no cell under it is published while a game is on it
REBUILD_S = 60.0        # s (times its late builds so far) before cells under a block a game is on are published again
FAILED_S = 30.0         # s before cells whose publishing failed are looked at again
BOX_PAD_M = 100.0       # m round a changed box whose blocks read it (a road's graded sides: BATTER_R_MAX 40 m past the
#                         road's edge at most, grading.py)
LATE_PAD_M = 700.0      # m round a changed box with no block in use, or its cells are not published: those BOX_PAD_M, and
#                         600 m for the blocks a fast car asks for meanwhile (13 s at 45 m/s), so few have to wait
TOUCH_DEG = 1e-4        # degrees (~10 m): changed boxes of two cells this close are one area
POOL = 8                # samples a side of the squares the changed ground is looked at in


def touch(a, b):
    """Do any of two arrays of degree boxes meet (TOUCH_DEG)?"""
    if not len(a) or not len(b):
        return False
    a, b = np.asarray(a)[:, None], np.asarray(b)[None]
    return bool(((a[..., 0] <= b[..., 2] + TOUCH_DEG) & (b[..., 0] <= a[..., 2] + TOUCH_DEG)
                 & (a[..., 1] <= b[..., 3] + TOUCH_DEG) & (b[..., 1] <= a[..., 3] + TOUCH_DEG)).any())


def entry(cell, boxes, log):
    """(cell, its changed boxes (n, 4), the cells of log's entries whose boxes they meet): one of Server.late_log."""
    cell, boxes = tuple(int(v) for v in cell), np.asarray(boxes, np.float64).reshape(-1, 4)
    return cell, boxes, frozenset(c for c, b, _l in log if c[0] == cell[0] and abs(c[1] - cell[1]) <= 2
                                  and abs(c[2] - cell[2]) <= 2 and touch(boxes, b))


def areas(log):
    """log's entries (entry) in groups whose changed ground meets: a road's change over a cell's edge comes whole."""
    at, group = {}, list(range(len(log)))
    for i, (c, _b, _l) in enumerate(log):
        at.setdefault(c, []).append(i)

    def root(i):
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i
    for i, (c, _b, links) in enumerate(log):
        for o in links | {c}:
            for j in at.get(o, ()):
                group[root(i)] = root(j)
    out = {}
    for i, e in enumerate(log):
        out.setdefault(root(i), []).append(e)
    return list(out.values())


def near(boxes, la, lo, m):
    """Is a place within m metres of any of the degree boxes?"""
    if not len(boxes):
        return False

    def lon(d):                 # (over the date line too)
        return (d + 540.0) % 360.0 - 180.0
    dy = np.maximum(np.maximum(boxes[:, 0] - la, la - boxes[:, 2]), 0.0) * 111320.0
    dx = np.maximum(np.maximum(lon(boxes[:, 1] - lo), lon(lo - boxes[:, 3])), 0.0) * 111320.0 * max(
        0.01, math.cos(math.radians(la)))
    return bool((np.hypot(dx, dy) < m).any())


def tiles_on(tiles, boxes):
    """The geotiles (gx, gy) of tiles on any of the degree boxes."""
    if not len(boxes):
        return set()
    lo, hi = boxes[:, :2].min(0), boxes[:, 2:].max(0)
    out = set()
    for t in tiles:
        s, w, n, e = geotiles.info(*t)[2:]
        if (s < hi[0] and lo[0] < n and w < hi[1] and lo[1] < e and bool(
                ((boxes[:, 0] < n) & (s < boxes[:, 2]) & (boxes[:, 1] < e) & (w < boxes[:, 3])).any())):
            out.add(t)
    return out


def overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def on_block(boxes, box):
    """Does any of (n, 4) frame boxes (frame_boxes) meet a block's (block_box)?"""
    x0, y0, x1, y1 = box
    return bool(((boxes[:, 0] < x1) & (x0 < boxes[:, 2]) & (boxes[:, 1] < y1) & (y0 < boxes[:, 3])).any())


def block_box(key, size):
    half = size * heightmap.SQUARE / 2
    return key[1] - half, key[2] - half, key[1] + half, key[2] + half


def tile_box(frame, t):
    q = np.asarray(geotiles.quad(frame, *t), np.float64).reshape(-1, 2)
    return float(q[:, 0].min()), float(q[:, 1].min()), float(q[:, 0].max()), float(q[:, 1].max())


def box_dist(b, x, y):
    return math.hypot(max(b[0] - x, 0.0, x - b[2]), max(b[1] - y, 0.0, y - b[3]))


BINS = 16               # squares a side of a cell the changed roads and decks are put in (~120 m); the outer ones' are
#                         cut to the changed stretches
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
    la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
    s, w, n, e = cell_degrees(cell)
    dy, dx = (n - s) / BINS, (e - w) / BINS
    jj, ii = np.floor((la - s) / dy).astype(int), np.floor((lo - w) / dx).astype(int)
    rim = (jj <= 0) | (jj >= BINS - 1) | (ii <= 0) | (ii >= BINS - 1)
    rows = {}
    for j, i in set(zip(jj[~rim].tolist(), ii[~rim].tolist())):
        rows.setdefault(j, []).append(i)
    out = []
    py = STEP_M / 2 / 111320.0              # (between two points of a stretch too)
    px = py / max(0.01, math.cos(math.radians(s)))
    for j, i in sorted(set(zip(jj[rim].tolist(), ii[rim].tolist()))):
        # (at the cell's edge no more than the changed stretch itself: two cells are one area only where the ground
        # at their edge moved in both, not where it moved ~100 m from it: areas would chain up over a whole city)
        m = (jj == j) & (ii == i)
        out.append((float(la[m].min()) - py, float(lo[m].min()) - px, float(la[m].max()) + py,
                    float(lo[m].max()) + px))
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
