"""server/seatiles.py's points of the roads under the sea, unchanged from 55183a9a4, before the Rust ports (PR #2381):
the reference of test_lowroads_port.py. Never imported by the server."""
import numpy as np

import dnp
from seatiles import (LOW_ROAD_M, LOW_ROAD_RADIUS_M, LOW_ROAD_RAW_M, LOW_ROAD_SHORE_M, LOW_ROAD_STEP_M,
                      LOW_TUNNEL_HALF_M, LOW_TUNNEL_RAW_M, SEA_E)


def road_points(frame, lines, step=LOW_ROAD_STEP_M):
    """(n, 2) frame xy every step m along road lines (lon/lat polylines), each line from its start, all lines in one
    pass (a cell set's 15,000 lines in lower Manhattan: ~1 s one line at a time)."""
    ok = [np.asarray(ll, np.float64) for ll in lines]
    ok = [ll for ll in ok if ll.ndim == 2 and len(ll) >= 2]
    if not ok:
        return np.zeros((0, 2))
    n = np.array([len(ll) for ll in ok])
    ll = np.concatenate(ok)
    e, nn, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
    q = np.c_[np.asarray(e, np.float64).reshape(-1), np.asarray(nn, np.float64).reshape(-1)]
    first = np.r_[0, np.cumsum(n)[:-1]]
    seg = np.r_[0.0, dnp.hypot(*np.diff(q, axis=0).T)]
    seg[first] = 0.0                        # (a line starts afresh)
    arc = np.cumsum(seg)
    length = arc[first + n - 1] - arc[first]
    # the lines laid end to end on one arc with a gap of 2 * step between them: one interpolation for them all
    base = np.r_[0.0, np.cumsum(length + 2.0 * step)[:-1]]
    g = arc - np.repeat(arc[first] - base, n)
    k = np.floor(length / step).astype(np.int64) + 1          # (samples per line: 0, step, ... <= length)
    off = np.r_[0, np.cumsum(k)[:-1]]
    at = (np.arange(int(k.sum())) - np.repeat(off, k)) * step + np.repeat(base, k)
    return np.c_[dnp.interp(at, g, q[:, 0]), dnp.interp(at, g, q[:, 1])]


def low_points(frame, x, y, pts, ground_at, sea_at, raw=None, radius=LOW_ROAD_RADIUS_M, tunnel=None):
    """The road points pts ((n, 2) frame xy: road_points) within radius of (x, y) whose ground (ground_at(lat, lon): as
    graded, a cutting's road) lies more than LOW_ROAD_M under the sea and that have no sea within LOW_ROAD_SHORE_M
    (sea_at(lat, lon) -> bool; a road on a pier the DEM has as water is sea). raw ((n,): the raw DEM at pts, cheaper
    than ground_at; optional): only the points under SEA_E + LOW_ROAD_RAW_M there are graded. tunnel ((n,) bool, with
    raw): the points of a tunnel, taken where the ground over it is under SEA_E + LOW_TUNNEL_RAW_M (its road lies under
    that, not on it), with points LOW_TUNNEL_HALF_M beside them."""
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    keep = dnp.hypot(pts[:, 0] - x, pts[:, 1] - y) <= radius
    under = np.zeros(len(pts), bool)
    if raw is not None:
        raw = np.asarray(raw, np.float64).reshape(-1)
        if tunnel is not None:
            under = keep & np.asarray(tunnel, bool).reshape(-1) & (raw < SEA_E + LOW_TUNNEL_RAW_M)
        keep &= (raw < SEA_E + LOW_ROAD_RAW_M) | under
    q, under = pts[keep], under[keep]
    if not len(q):
        return q
    la, lo, _ = frame.enu_to_geodetic(q[:, 0], q[:, 1], np.zeros(len(q)))
    la, lo = np.asarray(la, np.float64).reshape(-1), np.asarray(lo, np.float64).reshape(-1)
    low = under.copy()
    if not under.all():
        low[~under] = np.asarray(ground_at(la[~under], lo[~under]), np.float64).reshape(-1) < SEA_E - LOW_ROAD_M
    q, under = q[low], under[low]
    d = LOW_ROAD_SHORE_M
    for dx, dy in ((0.0, 0.0), (d, 0.0), (-d, 0.0), (0.0, d), (0.0, -d), (.7 * d, .7 * d), (-.7 * d, .7 * d),
                   (.7 * d, -.7 * d), (-.7 * d, -.7 * d)):
        if not len(q):
            break
        a, b, _ = frame.enu_to_geodetic(q[:, 0] + dx, q[:, 1] + dy, np.zeros(len(q)))
        dry = ~np.asarray(sea_at(np.asarray(a, np.float64).reshape(-1), np.asarray(b, np.float64).reshape(-1)),
                          bool).reshape(-1)
        q, under = q[dry], under[dry]
    if under.any():
        h = LOW_TUNNEL_HALF_M
        q = np.concatenate([q] + [q[under] + np.array(o) for o in ((h, 0.0), (-h, 0.0), (0.0, h), (0.0, -h))])
    return q


def low_roads(frame, x, y, lines, ground_at, sea_at, raw_at=None, radius=LOW_ROAD_RADIUS_M, step=LOW_ROAD_STEP_M):
    """low_points of road lines (lon/lat polylines: their ground and tunnel parts) every step m (road_points); raw_at
    (lat, lon) -> the raw DEM there, optional."""
    pts = road_points(frame, lines, step)
    raw = None
    if raw_at is not None and len(pts):
        la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
        raw = raw_at(np.asarray(la, np.float64).reshape(-1), np.asarray(lo, np.float64).reshape(-1))
    return low_points(frame, x, y, pts, ground_at, sea_at, raw, radius)
