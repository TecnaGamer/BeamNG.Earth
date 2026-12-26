"""Concrete across the lanes inside tunnels: drives every tunnel lane round a place through the tubes as built and lists
where a wall, its foot, a vault or a floor of another tube stands in the way, 0.3 to 3.5 m over the road.

    python tools/tunnelwalls.py LAT,LON RADIUS_M [--cache DIR]

The tunnels alone: their portals on the bare ground (no road is planned), so a place takes under a minute. A hit where
two tubes' floors differ by metres is the solver's (two levels that meet), not the mesh's."""
import argparse
import logging
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

UP_M = (0.3, 1.2, 3.5)      # m over the road (at 1.2 alone, a wall's foot 0.3 m high across the lanes went unseen)
STEP_M = 1.0        # m driven between two looks
ACROSS = (-0.9, 0.0, 0.9)       # of the half carriageway
BIN_M = 8.0         # the triangles' grid


def crossed(tri, p, r):
    """Does the step r from p pass through any of the triangles tri (k, 3, 3)?"""
    e1, e2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    h = np.cross(r, e2)
    det = (e1 * h).sum(1)
    ok = np.abs(det) > 1e-9
    inv = 1.0 / np.where(ok, det, 1.0)
    s = p - tri[:, 0]
    q = np.cross(s, e1)
    u, v, w = (s * h).sum(1) * inv, (q @ r) * inv, (e2 * q).sum(1) * inv
    return bool((ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (w >= 0) & (w <= 1)).any())


def scan(cache, lat, lon, radius):
    """[(steps blocked, part, class, is it in the open, lat, lon of the first)], the steps driven."""
    import blockworker
    import geodesy
    import grading
    import roadmesh
    import roads
    blockworker.init(cache, False, True, True, True, False, None, logging.ERROR, False, True)
    s = blockworker._s
    frame = geodesy.EnuFrame(lat, lon)

    def raw(la, lo):
        return blockworker.ground(None, la, lo, s.dem.sample(la, lo, grading.PROFILE_ZOOM))

    def cell(key):
        return s.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
    tun = roads.TunnelProfiles(frame, cell, raw)
    sea = getattr(s, "sea", None)
    tun.wet, tun.water = (sea.depth, sea.water) if sea is not None else (None, None)
    tun.raw = tun.ends = raw
    keys = {str(k): k for tx, ty in roads.tiles_near(0.0, 0.0, radius) for k in roads.cells_of_tile(frame, tx, ty)}
    cells = [cell(k) for k in keys.values()]
    box = (-radius, -radius, radius, radius)
    parts = [(False, p) for p in tun.parts(cells, box)] + [(True, p) for p in tun.open_parts(cells, box)]
    mesh = roadmesh.tunnel(roads._tunnel_chunks(tun, cells, box), np.zeros(3), ())
    if mesh is None:
        return [], 0
    tris = mesh[0][mesh[1]]
    lo, hi = (tris.min(1)[:, :2] // BIN_M).astype(int), (tris.max(1)[:, :2] // BIN_M).astype(int)
    grid = defaultdict(list)
    for i in range(len(tris)):
        for x in range(lo[i, 0], hi[i, 0] + 1):
            for y in range(lo[i, 1], hi[i, 1] + 1):
                grid[x, y].append(i)
    out, steps = {}, 0
    for is_open, (fid, spec, xy, z, *_rest) in parts:
        xy, z = np.asarray(xy, np.float64)[:, :2], np.asarray(z, np.float64)
        if len(xy) < 2 or not np.isfinite(z).all():
            continue
        d = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        at = np.arange(0.3, d[-1] - 0.3, STEP_M)
        if len(at) < 2:
            continue
        way = np.c_[np.interp(at, d, xy[:, 0]), np.interp(at, d, xy[:, 1]), np.interp(at, d, z)]
        t = np.gradient(way[:, :2], axis=0)
        t /= np.maximum(np.hypot(*t.T), 1e-9)[:, None]
        left = np.c_[-t[:, 1], t[:, 0], np.zeros(len(t))]
        for off in ACROSS:
            lane = way + left * off * spec.width / 2
            for p, q in zip(lane[:-1], lane[1:]):
                if max(abs(p[0]), abs(p[1])) >= radius:
                    continue
                steps += 1
                near = grid.get((int(p[0] // BIN_M), int(p[1] // BIN_M)))
                if near and any(crossed(tris[near], p + [0.0, 0.0, up], q - p) for up in UP_M):
                    la, lo_, _ = frame.enu_to_geodetic(p[0], p[1], 0.0)
                    row = out.setdefault(str(fid), [0, str(fid), spec.cls, is_open, round(float(la), 6), round(float(lo_), 6)])
                    row[0] += 1
    return sorted((tuple(v) for v in out.values()), key=lambda v: (-v[0], v[1])), steps


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("place")
    ap.add_argument("radius", type=float)
    ap.add_argument("--cache", default="cache")
    a = ap.parse_args()
    rows, steps = scan(a.cache, *map(float, a.place.split(",")), a.radius)
    print(f"{sum(r[0] for r in rows)} of {steps} steps blocked, in {len(rows)} tunnel parts")
    for n, fid, cls, is_open, la, lo in rows:
        print(f"  {n:4d}  {cls}{' (open)' if is_open else ''}  {la:.6f},{lo:.6f}  {fid}")


if __name__ == "__main__":
    main()
