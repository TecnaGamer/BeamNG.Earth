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
LIFT_GRADE = 0.10           # m per m of ramp at most that higher ground beside it lifts it: the outer part no steeper than that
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


def _ground_2m_env(frame, elev, xy, z0=None):
    """Return max(exact ground, 4-point +/-1 m cardinal average) with 1e-6 deadband for linear-plane parity."""
    xy = np.asarray(xy, np.float64).reshape(-1, 2)
    if not len(xy):
        return np.zeros(0, np.float64)
    z0 = np.asarray(bm.ground(frame, elev, xy) if z0 is None else z0, np.float64)
    off = np.vstack([
        np.c_[xy[:, 0] - 1.0, xy[:, 1]],
        np.c_[xy[:, 0] + 1.0, xy[:, 1]],
        np.c_[xy[:, 0], xy[:, 1] - 1.0],
        np.c_[xy[:, 0], xy[:, 1] + 1.0],
    ])
    zn = np.asarray(bm.ground(frame, elev, off), np.float64).reshape(4, len(xy))
    fin_n = np.isfinite(zn)
    cnt_n = fin_n.sum(axis=0)
    z_avg = np.where(cnt_n > 0, np.where(fin_n, zn, 0.0).sum(axis=0) / np.maximum(cnt_n, 1), np.nan)
    return np.where(np.isfinite(z_avg) & ((~np.isfinite(z0)) | ((z_avg - z0) > 1e-6)), z_avg, z0)


def add(mesh, frame, elev, st, link, collide=False):
    """The level crossings of the link (kind "level") into mesh."""
    path = np.asarray(link.xy, float)
    arcs = sorted(a for _k, a in link.crosses)
    if not arcs or len(path) < 2 or not np.isfinite(path).all():
        return
    s = rb._arc(path)
    w = width_of(link)
    hw = 0.5 * w
    for a0, a1 in _runs(arcs):
        lo, hi = max(0.0, a0 - REACH_M - RAMP_M), min(float(s[-1]), a1 + REACH_M + RAMP_M)
        if hi - lo < 4.0 or (a1 - a0) > SPAN_MAX_M:
            continue
        ts = np.unique(np.concatenate((np.arange(lo, hi, 1.0), [hi])))
        line = np.c_[dnp.interp(ts, s, path[:, 0]), dnp.interp(ts, s, path[:, 1])]
        t, n = rb._normals(line)
        g0 = np.asarray(bm.ground(frame, elev, line), np.float64)
        g_env = _ground_2m_env(frame, elev, line, z0=g0)
        gp = _ground_2m_env(frame, elev, line + n * hw)
        gm = _ground_2m_env(frame, elev, line - n * hw)
        g_lat = np.maximum(
            np.where(np.isfinite(g_env), g_env, -np.inf),
            np.maximum(
                np.where(np.isfinite(gp), gp, -np.inf),
                np.where(np.isfinite(gm), gm, -np.inf),
            ),
        )
        # the slab's level: the rail head - proud, from the first rail to the last; sloping to the ground past them
        g_ends = np.asarray(bm.ground(frame, elev, np.c_[
            dnp.interp([a0, a1], s, path[:, 0]), dnp.interp([a0, a1], s, path[:, 1])]), np.float64)
        g_ends_fin = g_ends[np.isfinite(g_ends)]
        if not len(g_ends_fin):
            g_ends_fin = g0[np.isfinite(g0)]
        if not len(g_ends_fin):
            g_ends_fin = g_env[np.isfinite(g_env)]
        if not len(g_ends_fin):
            continue
        z_c = float(np.median(g_ends_fin)) + RAIL_TOP_M - CROSS_PROUD_M
        fin_g = np.isfinite(g0)
        if fin_g.any():
            g_safe = dnp.interp(ts, ts[fin_g], g0[fin_g])
        elif np.isfinite(g_env).any():
            fin_e = np.isfinite(g_env)
            g_safe = dnp.interp(ts, ts[fin_e], g_env[fin_e])
        else:
            g_safe = np.full_like(ts, z_c)
        inside = (ts >= a0 - REACH_M) & (ts <= a1 + REACH_M)
        up = np.clip(1.0 - np.maximum(0.0, np.where(ts < a0, a0 - REACH_M - ts, ts - a1 - REACH_M)) / RAMP_M, 0.0, 1.0)
        lat_extra = np.where(np.isfinite(g_lat), np.maximum(0.0, g_lat - g_safe), 0.0) * up
        g_eff = np.minimum(g_safe + lat_extra, np.maximum(g_safe, z_c))
        z_ramp = g_eff + (z_c - g_eff) * up
        z_ramp = np.maximum(z_ramp, np.minimum(z_c, g_eff + 0.02))
        plain = g_safe + (z_c - g_safe) * up            # (the ramp over the ground on the way's middle alone)
        z_ramp = np.minimum(z_ramp, plain + LIFT_GRADE * RAMP_M * up)
        z = np.where(inside, z_c, z_ramp)
        z = np.maximum(z, g_safe + 0.02)
        gaps = _flange_gaps(path, s, st.tracks, link.crosses, w) if collide else []
        for i, j in _outside(gaps, lo, hi):
            q = np.unique(np.concatenate(([i, j], ts[(ts > i) & (ts < j)])))
            part = np.c_[dnp.interp(q, s, path[:, 0]), dnp.interp(q, s, path[:, 1])] if gaps else line
            rb._strip(mesh, part, dnp.interp(q, ts, z) if gaps else z, w, THICK_M, CONCRETE, bm.KERB)
        if not collide:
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
