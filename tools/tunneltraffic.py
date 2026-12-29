"""Can the AI drive the tunnels round a place? Builds the AI's road graph as "Traffic through tunnels" does and the
tunnels as drawn, drives a car's two sides along every lane of the graph through the tunnels and the last 60 m before
them, and lists where concrete stands in the way and which tunnels the graph leaves out.

    python tools/tunneltraffic.py LAT,LON RADIUS_M [--cache DIR] [--json OUT]

The tunnels alone (their portals on the bare ground): a place takes about a minute."""
import argparse
import json
import logging
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

EYE_M = 1.2         # m over the road
STEP_M = 1.0        # m driven between two looks
BIN_M = 8.0         # the triangles' grid
CAR_HALF_M = 1.0    # half a car's width
STEP_UP_M = 0.5     # m between two looks: more is the lane read on two floors (a step in one is tools/tunnelscan.py's)
LEAD_M = 60.0       # m of the roads before a portal driven too (navgraph.PORTAL_LEAD_M)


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


def lanes_of(edge):
    """[lane centre as a share of the half width, -1 left .. 1 right of the edge] of an edge's lanes."""
    n = max(1, int(edge[3]) + int(edge[4]))
    return [(2 * k + 1) / n - 1.0 for k in range(n)]


def scan(cache, lat, lon, radius):
    """{"driven": m of tunnel lane, "hits": [...], "left_out": [...]}."""
    import blockworker
    import geodesy
    import grading
    import navgraph
    import roadmesh
    import roads
    from scipy.spatial import cKDTree
    navgraph.AI_TUNNELS = True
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
    closed, opened = navgraph.tunnel_floors(tun, cells, box)
    elev = lambda la, lo: np.asarray(raw(np.asarray(la, float), np.asarray(lo, float)), float)      # noqa: E731
    graph = navgraph.build(frame, cells, elev, (0.0, 0.0), window=radius, tunnels=closed, open_tunnels=opened)
    mesh = roadmesh.tunnel(roads._tunnel_chunks(tun, cells, box), np.zeros(3), ())
    at = lambda x, y: "%.6f,%.6f" % tuple(float(v) for v in frame.enu_to_geodetic(x, y, 0.0)[:2])       # noqa: E731
    left = [[round(math.hypot(v[2] - v[0], v[3] - v[1])), at(v[0], v[1])] for v in graph.get("lines", ())
            if max(map(abs, v[:4])) < radius]
    out = {"driven": 0, "steps": 0, "hits": [], "left_out": sorted(left, reverse=True)}
    if mesh is None or not closed:
        return out
    tris = mesh[0][mesh[1]]
    lo, hi = (tris.min(1)[:, :2] // BIN_M).astype(int), (tris.max(1)[:, :2] // BIN_M).astype(int)
    grid = defaultdict(list)
    for i in range(len(tris)):
        for x in range(lo[i, 0], hi[i, 0] + 1):
            for y in range(lo[i, 1], hi[i, 1] + 1):
                grid[x, y].append(i)
    # the floors, a point every half metre: a lane's height where it runs over one
    pts, shut = [], []
    for store, is_shut in ((closed, True), (opened, False)):
        for parts in store.values():
            for xy, z in parts:
                d = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
                a = np.arange(0.0, d[-1], 0.5)
                pts.append(np.c_[np.interp(a, d, xy[:, 0]), np.interp(a, d, xy[:, 1]), np.interp(a, d, z)])
                shut.append(np.full(len(a), is_shut))
    pts, shut = np.concatenate(pts), np.concatenate(shut)
    flat = cKDTree(pts * (1.0, 1.0, 0.5))
    mouths = cKDTree(pts[shut][:, :2])
    nodes = graph["nodes"]
    for e in graph["edges"]:
        a, b = np.asarray(nodes[e[0]][:3], float), np.asarray(nodes[e[1]][:3], float)
        length = float(np.hypot(*(b - a)[:2]))
        if length < 1.0 or max(np.abs(np.r_[a[:2], b[:2]])) >= radius:
            continue
        t = np.linspace(0.0, 1.0, max(3, int(length / STEP_M) + 1))
        way = a + t[:, None] * (b - a)
        dist, k = flat.query(way * (1.0, 1.0, 0.5))
        near = dist < 3.0
        # (a road before a tunnel, not one passing over or under it: it can come down to the floor at 12 %)
        flat_d, m = mouths.query(way[:, :2])
        leads = (flat_d < LEAD_M) & (np.abs(way[:, 2] - pts[shut][m, 2]) < 1.0 + 0.12 * flat_d)
        if not (near & shut[k]).any() and not leads.any():
            continue
        way[near, 2] = pts[k[near], 2]
        way[:, 2] += EYE_M
        half = e[7] + t * ((e[8] if len(e) > 8 and e[8] is not None else e[7]) - e[7])
        u = (b - a)[:2] / length
        side = np.array([u[1], -u[0], 0.0])         # (to the right)
        inside = float((near & shut[k]).mean()) * length
        for lane in lanes_of(e):
            out["driven"] += inside
            bad = []
            for body in (-CAR_HALF_M, 0.0, CAR_HALF_M):
                line = way + side * (half * lane + body)[:, None]
                for j, (p, q) in enumerate(zip(line[:-1], line[1:])):
                    out["steps"] += 1
                    cand = grid.get((int(p[0] // BIN_M), int(p[1] // BIN_M)))
                    if cand and (near[j] or leads[j]) and abs(q[2] - p[2]) < STEP_UP_M and crossed(tris[cand], p, q - p):
                        bad.append((j, p))
            if bad:
                j, p = min(bad, key=lambda v: v[0])
                out["hits"].append([len(bad), at(p[0], p[1]), "in" if (near & shut[k])[j] else "before",
                                    round(float(half[j]), 1), round(lane, 2), e[0]])
    out["hits"].sort(key=lambda v: (-v[0], v[1]))
    out["driven"] = round(out["driven"])
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("place")
    ap.add_argument("radius", type=float)
    ap.add_argument("--cache", default="cache")
    ap.add_argument("--json")
    a = ap.parse_args()
    r = scan(a.cache, *map(float, a.place.split(",")), a.radius)
    print(f"{r['driven']} m of tunnel lane, {sum(h[0] for h in r['hits'])} of {r['steps']} steps blocked on "
          f"{len(r['hits'])} lanes; {len(r['left_out'])} stretches ({sum(v[0] for v in r['left_out'])} m) left out")
    for h in r["hits"][:20]:
        print("  hit ", *h)
    for v in r["left_out"][:12]:
        print("  out ", *v)
    if a.json:
        Path(a.json).write_text(json.dumps(r))


if __name__ == "__main__":
    main()
