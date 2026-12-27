"""Walking crossings of the tracks at the rails' level (task 037, stage F): railstations.Link kind "level".

A boarded crossing along the mapped footway: a slab at the rail heads' level between and beside the rails (as the
concrete or rubber plates of a real crossing), its ends sloping down to the ground, a warning stripe along both edges.
The rails stay proud of it by CROSS_PROUD_M. Only the part of the way near the tracks is made (the first crossing - REACH_M
to the last + REACH_M); the same on every tile (the caller keeps the tile's own triangles). The lean collider has the slab
(with BNE_RAIL_COLLIDE=on not between a track's rails, where a train's flanges run).

    add(mesh, frame, elev, st, link, collide)
"""
import numpy as np
import dnp

import busstationmesh as bm
import railbridges as rb
import railways

RAIL_TOP_M = 0.58           # the rail head over the bed (railstationmesh.RAIL_TOP_M)
CROSS_PROUD_M = 0.025       # the rails' heads over the slab
REACH_M = 2.2               # the slab runs this far past the outer rails
RAMP_M = 1.6                # and slopes down to the ground over this
WIDTH_M = 2.0
WIDTH_RANGE_M = (1.0, 5.0)
SPAN_MAX_M = 60.0           # a way crossing more than this of track in a run is not one crossing: left out
STRIPE_W_M = 0.15
STRIPE_IN_M = 0.05
STRIPE_LIFT_M = 0.006
THICK_M = 0.30
FLANGES_M = 0.70            # either side of a track's middle: the space a train's flanges need
CONCRETE = bm.PLATFORM_TOP
STRIPE = ("line_white", 1.0)


def width_of(link):
    w = link.width
    return w if w and WIDTH_RANGE_M[0] <= w <= WIDTH_RANGE_M[1] else WIDTH_M


def _runs(arcs):
    """[(first arc, last arc)] the crossings of a way grouped where they lie within 2 * REACH_M + a track gap of each other."""
    runs, cur = [], [arcs[0], arcs[0]]
    for a in arcs[1:]:
        if a - cur[1] <= 2 * REACH_M + 6.0:
            cur[1] = a
        else:
            runs.append(tuple(cur))
            cur = [a, a]
    runs.append(tuple(cur))
    return runs


def _outside(gaps, lo, hi):
    """[(from, to)] what the gaps leave of lo..hi, the pieces under 0.1 m left out; without gaps lo..hi."""
    out, at = [], lo
    for a, b in sorted(gaps):
        if a > at:
            out.append((at, min(a, hi)))
        at = max(at, b)
    out.append((at, hi))
    return [(a, b) for a, b in out if b - a >= 0.1]


def _between_rails(path, s, tracks, crosses, w):
    """[(from, to)] along the path (arc lengths s), w wide: the stretches with any of it between a crossed track's rails."""
    out = []
    for k, a in crosses:
        p = np.array([dnp.interp(a, s, path[:, 0]), dnp.interp(a, s, path[:, 1])])
        i = min(int(np.searchsorted(s, a, side="right")), len(path) - 1)
        xy = np.asarray(tracks[k][1], float)
        d = np.diff(xy, axis=0)
        t = np.clip(((p - xy[:-1]) * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0.0, 1.0)
        e = d[int(dnp.sq(xy[:-1] + t[:, None] * d - p).sum(1).argmin())]
        u = path[i] - path[i - 1]
        n = max(float(np.sqrt((u * u).sum() * (e * e).sum())), 1e-9)
        across, along = abs(u[0] * e[1] - u[1] * e[0]) / n, abs(float((u * e).sum())) / n
        half = (FLANGES_M + w / 2.0 * along) / max(across, 0.3)
        out.append((a - half, a + half))
    return out


def _flange_gaps(*of):
    """_between_rails where the rails are solid, else none."""
    return _between_rails(*of) if railways.RAIL_COLLIDE else []


def add(mesh, frame, elev, st, link, collide=False):
    """The level crossings of the link (kind "level") into mesh."""
    path = np.asarray(link.xy, float)
    s = rb._arc(path)
    arcs = sorted(a for _k, a in link.crosses)
    if not arcs or len(path) < 2:
        return
    w = width_of(link)
    for a0, a1 in _runs(arcs):
        lo, hi = max(0.0, a0 - REACH_M - RAMP_M), min(float(s[-1]), a1 + REACH_M + RAMP_M)
        if hi - lo < 4.0 or (a1 - a0) > SPAN_MAX_M:
            continue
        ts = np.unique(np.concatenate((np.arange(lo, hi, 1.0), [hi])))
        line = np.c_[dnp.interp(ts, s, path[:, 0]), dnp.interp(ts, s, path[:, 1])]
        g = bm.ground(frame, elev, line)
        # the slab's level: the rail head - proud, from the first rail to the last; sloping to the ground past them
        z_c = float(np.median(bm.ground(frame, elev, np.c_[
            dnp.interp([a0, a1], s, path[:, 0]), dnp.interp([a0, a1], s, path[:, 1])]))) + RAIL_TOP_M - CROSS_PROUD_M
        d_in = np.minimum(np.abs(ts - a0), np.abs(ts - a1))
        inside = (ts >= a0 - REACH_M) & (ts <= a1 + REACH_M)
        up = np.clip(1.0 - np.maximum(0.0, np.where(ts < a0, a0 - REACH_M - ts, ts - a1 - REACH_M)) / RAMP_M, 0.0, 1.0)
        z = np.where(inside, z_c, g + (z_c - g) * up) if True else g
        z = np.maximum(z, g + 0.02)
        gaps = _flange_gaps(path, s, st.tracks, link.crosses, w) if collide else []
        for i, j in _outside(gaps, lo, hi):
            q = np.unique(np.concatenate(([i, j], ts[(ts > i) & (ts < j)])))
            part = np.c_[dnp.interp(q, s, path[:, 0]), dnp.interp(q, s, path[:, 1])] if gaps else line
            rb._strip(mesh, part, dnp.interp(q, ts, z) if gaps else z, w, THICK_M, CONCRETE, bm.KERB)
        if not collide:
            t, n = rb._normals(line)
            m = len(line)
            for side in (1.0, -1.0):
                a = line + n * side * (w / 2.0 - STRIPE_IN_M - STRIPE_W_M)
                b = line + n * side * (w / 2.0 - STRIPE_IN_M)
                P = np.vstack((np.column_stack((a, z + STRIPE_LIFT_M)), np.column_stack((b, z + STRIPE_LIFT_M))))
                T = []
                for i in range(m - 1):
                    T += [[i, i + 1, m + i + 1], [i, m + i + 1, m + i]] if side > 0 else \
                        [[i, m + i + 1, i + 1], [i, m + i, m + i + 1]]
                sa = np.concatenate(([0.0], np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))))
                UV = np.vstack((np.c_[sa, np.zeros(m)], np.c_[sa, np.ones(m)]))
                mesh.add(STRIPE[0], P, UV, T)
