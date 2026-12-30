"""server/roads.py's tunnel portals carried clear of the roads over them, unchanged from 55183a9a4, before the Rust
ports (PR #2381): the reference of test_portalclear_port.py. Never imported by the server."""
import math

import numpy as np

import dmath
import dnp
import racedig
from roads import (PORTAL_CLASSES, PORTAL_CLEAR_M, PORTAL_EXTEND_MAX_M, PORTAL_JOIN_M, UNDERPASS_MAX_M, _layer_memo,
                   _parts_by_level, _tunnel_part_goes_on, road_specs, tunnel_specs)


def _clear_portals(feats, i, parts):
    """parts (lon/lat polylines of feature i's tunnel ranges) with each end near a road the tube passes under (a road
    on the ground the part crosses, not joined at that end) carried on straight until the portal face (roadmesh: the
    tube's half width and its frame either side) is PORTAL_CLEAR_M clear of its carriageway and the mouth past the
    ground graded with it (grading.T_MAX beyond its edge: the floor at a mouth is that ground's height, and a mouth on
    the road's level put the tube's end over the road); an end that does not clear within PORTAL_EXTEND_MAX_M stays.
    Pure."""
    if not parts:
        return parts
    ts = tunnel_specs(feats)
    if ts[i] is None:
        return parts
    import roadmesh
    half = ts[i].width / 2 + roadmesh.TUNNEL_SHOULDER + roadmesh.PORTAL_FRAME
    out = []
    for ring in parts:
        ring = np.asarray(ring, np.float64)
        kx = 111320.0 * dmath.cos(math.radians(float(ring[0, 1])))
        L = float(dnp.hypot(*(np.diff(ring, axis=0) * [kx, 111320.0]).T).sum())
        if L <= UNDERPASS_MAX_M:
            for at_start in (True, False):
                ring = _clear_end(feats, i, ring, at_start, half)
        elif racedig.ON and L <= racedig.MAX_PART_M:
            # (a longer tube under a racetrack: its portals off the track's band, racedig; the other roads as before)
            for at_start in (True, False):
                ring = _clear_end(feats, i, ring, at_start, half, race_only=True)
        out.append(ring)
    return out


def _crosses(a, b):
    """Do the polylines a and b (k, 2) cross? (Every segment pair at once.)"""
    if len(a) < 2 or len(b) < 2:
        return False
    p, r = a[:-1, None, :], (a[1:] - a[:-1])[:, None, :]
    c, s_ = b[None, :-1, :], (b[1:] - b[:-1])[None, :, :]
    den = r[..., 0] * s_[..., 1] - r[..., 1] * s_[..., 0]
    ok = np.abs(den) > 1e-12
    w = c - p
    dn = np.where(ok, den, 1.0)
    t = np.where(ok, (w[..., 0] * s_[..., 1] - w[..., 1] * s_[..., 0]) / dn, -1.0)
    u = np.where(ok, (w[..., 0] * r[..., 1] - w[..., 1] * r[..., 0]) / dn, -1.0)
    return bool(np.any(ok & (t >= 0) & (t <= 1) & (u >= 0) & (u <= 1)))


def _portal_roads(feats):
    """The ground parts of feats' PORTAL_CLASSES roads (road_specs(feats)) as float arrays with their bounds, in feature
    order, and their half widths: made once per layer for _clear_end (each tunnel end looked over every feature: 0.85 s
    of 8 Midtown tiles). Kept through _layer_memo (tq480: made short, e.g. on the layer's lidar rule, it replays)."""
    got = feats.__dict__.get("_portal_roads")
    if got is not None:
        return got

    def make():
        rs = road_specs(feats)
        js, parts, hws, race = [], [], [], []
        for j in range(len(feats)):
            if rs[j] is None:
                continue
            is_race = racedig.ON and rs[j].cls == "raceway"       # (a portal off a racetrack's band: racedig)
            if rs[j].cls not in PORTAL_CLASSES and not is_race:
                continue
            for g in _parts_by_level(feats, j, "ground"):
                js.append(j)
                parts.append(np.asarray(g, np.float64))
                hws.append(rs[j].width / 2 + (racedig.BAND_MARGIN_M if is_race else 0.0))
                race.append(is_race)
        bb = np.array([(g[:, 0].min(), g[:, 0].max(), g[:, 1].min(), g[:, 1].max()) for g in parts]).reshape(-1, 4)
        return {"j": np.asarray(js, np.int64), "parts": parts, "minx": bb[:, 0], "maxx": bb[:, 1], "miny": bb[:, 2],
                "maxy": bb[:, 3], "hw": hws, "race": race}
    return _layer_memo(feats, "_portal_roads", make)


def _clear_end(feats, i, ring, at_start, half, race_only=False):
    import grading
    p0 = ring[0] if at_start else ring[-1]
    if _tunnel_part_goes_on(feats, p0, ring[1] if at_start else ring[-2]):
        return ring
    kx, ky = 111320.0 * dmath.cos(math.radians(p0[1])), 111320.0      # m per degree there
    m = (ring - p0) * [kx, ky]
    tail = m if at_start else m[::-1]                                  # from the end inwards
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(tail, axis=0).T))]
    if s[-1] < 1.0:
        return ring
    q = tail[min(np.searchsorted(s, 3.0), len(tail) - 1)]
    d = -q / max(float(dnp.hypot(*q)), 1e-9)                            # out of the tunnel
    nrm = np.array([-d[1], d[0]])
    reach = (half + PORTAL_EXTEND_MAX_M + 40.0) / ky                   # roads that could matter, in degrees
    roads_m = []
    idx = _portal_roads(feats)
    near = np.flatnonzero((idx["miny"] <= p0[1] + reach) & (idx["maxy"] >= p0[1] - reach) &
                          ((idx["minx"] - p0[0]) * kx / ky <= reach) & ((p0[0] - idx["maxx"]) * kx / ky <= reach) &
                          (idx["j"] != i)) if len(idx["j"]) else ()
    for n_ in near:
        if race_only and not idx["race"][n_]:
            continue
        g = idx["parts"][n_]
        gm = (g - p0) * [kx, ky]
        a_, d_ = gm[:-1], np.diff(gm, axis=0)
        t_ = np.clip(-(a_ * d_).sum(1) / np.maximum((d_ * d_).sum(1), 1e-9), 0.0, 1.0)
        if float(dnp.hypot(*(a_ + t_[:, None] * d_).T).min()) < PORTAL_JOIN_M or not _crosses(m, gm):
            continue                        # joined here (an end at it or a T junction) / not over the tunnel
        hw = idx["hw"][n_]
        roads_m.append((gm, ((0, hw + grading.T_MAX), (1, hw + PORTAL_CLEAR_M), (2, hw + PORTAL_CLEAR_M))))

    def clear(c):
        pts = np.array([c, c + nrm * half, c - nrm * half])
        for gm, needs in roads_m:
            a, b = gm[:-1], gm[1:]
            dd = b - a
            L2 = np.maximum((dd * dd).sum(1), 1e-9)
            for k, need in needs:
                t = np.clip(((pts[k] - a) * dd).sum(1) / L2, 0.0, 1.0)
                if dnp.hypot(*(a + t[:, None] * dd - pts[k]).T).min() < need:
                    return False
        return True
    if not roads_m or clear(np.zeros(2)):
        return ring
    for ext in np.arange(1.0, PORTAL_EXTEND_MAX_M + 1e-6, 1.0):
        if clear(d * ext):
            k = max(1, int(math.ceil(ext / 4.0)))
            add = np.array([d * ext * (t / k) for t in range(1, k + 1)]) / [kx, ky] + p0
            return np.vstack([add[::-1], ring]) if at_start else np.vstack([ring, add])
    return ring
