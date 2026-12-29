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
