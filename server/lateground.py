"""The ground and streets built before a cell's lidar came, made the session's once its plans are complete (2026-12-29).

latework.py plans such a cell again and keeps the complete plans, but the processes had the short ones in memory, so
the game kept what it was sent for the whole session (Washington I-395: a 4 m hill on the highway). The kept plans are
read by no process of the session at first: the late pool answers where they differ from the short ones (changed_boxes),
and once no block in use of any game is LATE_PAD_M from that ground (earthd.Server.late_switch) the blocks cached on it
go and the cells are named in the run's late file (late_publish): every process drops what it planned short before its
next job (blockworker.late_refresh) and reads the complete plans, so the bytes are those of a run that had all data from
the start. The road geotiles there are built again at once and sent where they differ (roads.GeoTracker.compare); until
they are out no block there is started. A block in use is never built again for late data: a car that stays within about
3.5 to 5.6 km (2.2 to 3.5 miles, by the direction) of the changed ground keeps the ground it has. Nothing here runs
while no data was late.
Off by default, experimental: BNGE_LATE_GROUND=on turns it on (ON). It is not reliable yet: on a small computer the road
processes may never be idle enough for it to start. Off, the complete plans are made and kept for the next visit all the
same (latework.py), and nothing is compared, noted or published. ON is read in blockworker.init and _late_boxes (the
processes' look, the comparison), plancache.PlanCache.load (a kept copy waits for its publishing) and earthd.py
(late_build, late_look, late_waits, late_under, late_builds: noting, publishing, what waits for it, a small computer's
own process)."""

import os

import numpy as np

import fast
import geotiles
import heightmap

ON = os.environ.get("BNGE_LATE_GROUND", "off").strip().lower() == "on"
SAME_M = 0.10           # m: plans that moved no more than this stand the same
LOOK_S = 2.0            # s between two looks whether the blocks in use are clear of the cells planned again
SWITCH_S = 30.0         # s a block on the published ground waits at most for its road tiles (earthd.Server.late_wait)
POLL_S = 0.1            # s between two looks whether they are out
BUILD_S = 5.0           # s a block takes: a car nearer to its block's edge than it drives in that ...
EDGE_M = 150.0          # ... and this many metres has no block wait
FAILED_S = 30.0         # s before cells whose publishing failed are looked at again
BOX_PAD_M = 100.0       # m round a changed box whose blocks read it (a road's graded sides: BATTER_R_MAX 40 m past the
#                         road's edge at most, grading.py)
LATE_PAD_M = 700.0      # m round a changed box with no block in use, or its cells are not published: those BOX_PAD_M, and
#                         600 m for the blocks a fast car asks for meanwhile (13 s at 45 m/s), so few have to wait
TOUCH_DEG = 1e-4        # degrees (~10 m): changed boxes of two cells this close are one area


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


def on_block(boxes, box):
    """Does any of (n, 4) frame boxes (frame_boxes) meet a block's (block_box)?"""
    x0, y0, x1, y1 = box
    return bool(((boxes[:, 0] < x1) & (x0 < boxes[:, 2]) & (boxes[:, 1] < y1) & (y0 < boxes[:, 3])).any())


def block_box(key, size):
    half = size * heightmap.SQUARE / 2
    return key[1] - half, key[2] - half, key[1] + half, key[2] + half


BINS = 16               # squares a side of a cell the changed roads and decks are put in (~120 m); the outer ones' are
#                         cut to the changed stretches
STEP_M = 40.0           # m between the points of a changed stretch put in them


def cell_degrees(cell):
    """Map cell (z, x, y) as a (south, west, north, east) box."""
    import mapcells
    w, s, e, n = mapcells.CellKey(*cell).bounds()
    return s, w, n, e


def _line_records(old, new):
    """Intern the Python source IDs and original coordinate bytes before converting to doubles."""
    keys = {}

    def line(fid, xy, widths, fields):
        key = keys.setdefault((fid, np.asarray(xy).tobytes()), len(keys))
        return (key, np.ascontiguousarray(xy, np.float64), widths,
                tuple(None if a is None else np.ascontiguousarray(a, np.float64) for a in fields))

    def roads(data):
        return [line(fid, p.xy, (p.half, p.road_half, p.max_wall), (p.z, p.widen, p.cut, p.bank))
                for fid, p in data[0]]

    def decks(data):
        return [line(d[0], d[1], None, (d[3], None, None, None)) for d in data[4] or ()]

    return (roads(old), roads(new)), (decks(old), decks(new))


def changed_boxes(old, new, frame, cell):
    """[(south, west, north, east) degrees] of the ground where two plans of map cell cell (plancache.read_file; frame:
    their planning frame) differ by more than SAME_M: a road's heights, cuttings or a corrected deck's rows, a road or
    deck only one of them has. []: the same."""
    fast.require(743, "late ground changes")
    fast.require_abi("LATE_CHANGE_ABI", 1, "late ground changes")
    roads, decks = _line_records(old, new)
    p = fast._ef.late_samples(roads, decks, SAME_M, STEP_M)
    if not len(p):
        return []
    la, lo, _ = frame.enu_to_geodetic(p[:, 0], p[:, 1], 0.0)
    return fast._ef.late_changed_boxes(np.ascontiguousarray(la, np.float64), np.ascontiguousarray(lo, np.float64),
                                       cell_degrees(cell), BINS, STEP_M)


def frame_boxes(frame, boxes, pad=0.0):
    """(n, 4) (x0, y0, x1, y1) of degree boxes in the frame, pad m round each."""
    if not len(boxes):
        return np.zeros((0, 4))
    b = np.asarray(boxes, np.float64)
    x, y, _ = frame.geodetic_to_enu(b[:, [0, 0, 2, 2]].ravel(), b[:, [1, 3, 1, 3]].ravel(), 0.0)
    x, y = np.asarray(x).reshape(-1, 4), np.asarray(y).reshape(-1, 4)
    return np.stack([x.min(1) - pad, y.min(1) - pad, x.max(1) + pad, y.max(1) + pad], axis=1)
