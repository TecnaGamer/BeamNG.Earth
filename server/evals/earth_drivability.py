#!/usr/bin/env python3
"""Drivability of the roads in a built Earth side: the heights a car's wheels meet, read from the tiles and terrain the
side's data/ holds (no rebuild).

The same measures as server/tests/drivability.py (step_m, grade, lift_g, three wheel tracks TRACK_IN_M inside the map's
carriageway edges, centre only for grade and lift_g on the major classes, 1 m samples, the Report's parts by
surface:feature and box score): a road on the ground on the built terrain heightmap, a bridge stretch on its deck
(max(deck level, ground)), a tunnel stretch on its floor (the lowest road/deck level), chosen by the map's bridge /
tunnel ranges (roads.level_ranges) and kept on one level along the line (earth_view._choose). On a tree whose
level_ranges adds the decks the solve makes (roads.SOLVED_DECKS_HOOK), a ground stretch crossing a tunnel piece takes
the deck the side built over it (the deck mesh): reading a built side plans and grades nothing.

  python server/evals/earth_drivability.py --tree . --side <side> --junction <name> [--out view_drivability.json]
  python server/evals/earth_drivability.py --tree . --side <side> --anchor 45.86,10.83 --at 45.86134,10.83268 \\
      --radius 60 [--out view_drivability.json]

--side is a side folder holding data/ (earth_view's output: hm_*.png and roads_*.json/.cdae), --tree the Earth source
tree whose cdae and map data read it (the side's own when comparing two trees). With --junction the entry is read from
--set (default server/evals/junctions.json); otherwise give the point with earth_view's own flags (--at/--xy,
--anchor, --aid, --q, --radius). Without --out the JSON goes to stdout, the log to stderr.
"""
import argparse
import json
import os
import sys
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import earth_view as ev  # noqa: E402
import earth_trace  # noqa: E402

TESTS = os.path.join(REPO, "server", "tests")
MARGIN_M = 12.0                     # m beyond the junction's radius a line is read: metrics look 5 m either side
CROSS_M = 40.0                      # m round the radius where a ground piece crossing a tunnel is looked for
TREE_MODULES = ("blockworker", "roads", "mapdata", "mapcells", "geodesy", "cdae", "mapgeom", "dnp")
_DV = None


def _dv():
    """server/tests/drivability.py's Report, METRICS, SPEED_MS and score: the same definitions, imported after the
    side's tree modules are loaded so they stay the tree's."""
    global _DV
    if _DV is None:
        if TESTS not in sys.path:
            sys.path.insert(0, TESTS)
        import drivability
        _DV = drivability
    return _DV


def load_tree(tree):
    """Put the side's Earth tree modules on sys.path and import the ones its tiles and map data need; returns geodesy."""
    tree = os.path.abspath(tree)
    if not os.path.isfile(os.path.join(tree, "server", "blockworker.py")):
        raise FileNotFoundError(f"no Earth server at {os.path.join(tree, 'server')}")
    earth_trace.load_earth(tree)
    mods = []
    for name in TREE_MODULES:
        mods.append(__import__(name))
    _dv()
    sys.path.insert(0, os.path.join(tree, "server"))
    return mods[TREE_MODULES.index("geodesy")]


def junction_point(j, geodesy):
    """(frame, anchor, px, py) of junction j in earth_eval.junction_args' terms."""
    at = j.get("at")
    if "anchor" in j:
        anchor = (float(j["anchor"][0]), float(j["anchor"][1]))
    elif at:
        anchor = (round(float(at[0]), 2), round(float(at[1]), 2))
    else:
        raise ValueError(f"{j.get('name', '?')}: xy needs an anchor")
    frame = geodesy.EnuFrame(*anchor)
    if at:
        e, n, _ = frame.geodetic_to_enu(float(at[0]), float(at[1]), 0.0)
        px, py = float(np.asarray(e)), float(np.asarray(n))
    else:
        px, py = float(j["xy"][0]), float(j["xy"][1])
    return frame, anchor, px, py


def _view_args(tree, anchor, aid, q, cache, server_log):
    return types.SimpleNamespace(earth=tree, cache=cache, anchor=anchor, aid=aid, q=q, server_log=server_log,
                                 no_airports=True, no_sea=True)


def _surfaces(tris, cls):
    """(decks, floors): Surfaces of the up-facing deck triangles and of the up-facing road/deck triangles."""
    if not len(tris):
        empty = np.zeros((0, 3, 3))
        return ev.Surfaces(empty), ev.Surfaces(empty)
    up = ev.face_normals(tris)[:, 2] * ev.up_sign(tris, cls) >= ev.UP_NZ
    deck = up & (cls == ev.DECK)
    floor = up & ((cls == ev.ROAD) | (cls == ev.DECK))
    return ev.Surfaces(tris[deck]), ev.Surfaces(tris[floor])


def _sample_kinds(ranges, f, length):
    """["ground" | "bridge" | "tunnel"] for each fraction f along a line (earth_view._kind)."""
    return ["ground" if (k := ev._kind(ranges, float(ff), length)) is None else k for ff in f]


def _crossings(a, b):
    """Whether any segment of (A, 2, 2) crosses a segment of (B, 2, 2)."""
    if not len(a) or not len(b):
        return False
    a0, a1 = a[:, 0], a[:, 1]
    b0, b1 = b[:, 0], b[:, 1]
    d1 = a1[:, None, :] - a0[:, None, :]
    d2 = b1[None, :, :] - b0[None, :, :]
    den = d1[..., 0] * d2[..., 1] - d1[..., 1] * d2[..., 0]
    ok = np.abs(den) > 1e-12
    den = np.where(ok, den, 1.0)
    w = b0[None, :, :] - a0[:, None, :]
    ta = (w[..., 0] * d2[..., 1] - w[..., 1] * d2[..., 0]) / den
    tb = (w[..., 0] * d1[..., 1] - w[..., 1] * d1[..., 0]) / den
    return bool((ok & (ta >= 0.0) & (ta <= 1.0) & (tb >= 0.0) & (tb <= 1.0)).any())


def _tunnel_crossers(ml, px, py, radius, dv):
    """{feature id}: road lines with a ground piece crossing a tunnel piece of the map near the radius. Those are the
    ground pieces the solve may make decks of (roads.SOLVED_DECKS_HOOK), read from the built deck meshes below."""
    lines, tunnels = [], []
    for k, (xy, ranges) in enumerate(ml.get("road", [])):
        xy = np.asarray(xy, np.float64)
        if len(xy) < 2:
            continue
        L = float(np.hypot(*np.diff(xy, axis=0).T).sum())
        if L < 3.0:
            continue
        c = dv._resample(xy)
        if c is None:
            continue
        f = np.clip(np.arange(0.0, L, 1.0) / L, 0.0, 1.0)
        near = np.hypot(c[:, 0] - px, c[:, 1] - py) <= radius + CROSS_M
        kinds = _sample_kinds(ranges, f, L)
        fid = str(ml.get("road_id", [str(k)] * len(ml["road"]))[k])
        segs = np.stack([c[:-1], c[1:]], axis=1) if len(c) >= 2 else np.zeros((0, 2, 2))
        tun = segs[near[:-1] & near[1:] & np.array([kd == "tunnel" for kd in kinds[:-1]])
                   & np.array([kd == "tunnel" for kd in kinds[1:]])] if len(segs) else np.zeros((0, 2, 2))
        if len(tun):
            tunnels.append(tun)
        lines.append((fid, segs, kinds, near))
    if not tunnels:
        return set()
    tunnels = np.concatenate(tunnels)
    out = set()
    for fid, segs, kinds, near in lines:
        if not len(segs):
            continue
        g = np.array([kd == "ground" for kd in kinds])
        gs = segs[near[:-1] & near[1:] & g[:-1] & g[1:]]
        if len(gs) and _crossings(gs, tunnels):
            out.add(fid)
    return out


def measure_lines(ml, z, x0, y0, decks, floors, px, py, radius, crossers=None):
    """Measure the map's road lines (earth_view.map_lines' out) in box radius m round (px, py): the Report's result,
    the road features sampled and the track profiles added. crossers: {feature id} of ground pieces crossing tunnels
    (None: computed from the lines)."""
    dv = _dv()
    report = dv.Report()
    measured_roads = set()
    tracks = 0
    if crossers is None:
        crossers = _tunnel_crossers(ml, px, py, radius, dv)
    for k, (xy, ranges) in enumerate(ml.get("road", [])):
        xy = np.asarray(xy, np.float64)
        if len(xy) < 2:
            continue
        L = float(np.hypot(*np.diff(xy, axis=0).T).sum())
        if L < 3.0:
            continue
        centre = dv._resample(xy)
        if centre is None:
            continue
        half = ml.get("road_half", [None] * len(ml["road"]))[k]
        side = max(float(half) - dv.TRACK_IN_M, 0.0) if half is not None else 0.0
        dist = np.hypot(centre[:, 0] - px, centre[:, 1] - py)
        if float(dist.min()) > radius + MARGIN_M + side:
            continue
        fid = str(ml.get("road_id", [str(k)] * len(ml["road"]))[k])
        cls = ml.get("road_cls", [None] * len(ml["road"]))[k]
        d = np.gradient(centre, axis=0)
        normal = np.c_[-d[:, 1], d[:, 0]] / np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
        tangent = d / np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
        ss = np.arange(0.0, L, 1.0)
        f = np.clip(ss / L, 0.0, 1.0)
        keep = dist <= radius + MARGIN_M
        i = 0
        while i < len(keep):
            if not keep[i]:
                i += 1
                continue
            j0 = i
            while i < len(keep) and keep[i]:
                i += 1
            j1 = i
            inside = dist[j0:j1] <= radius
            if not inside.any():
                continue
            c = centre[j0:j1]
            nrm = normal[j0:j1]
            tan = tangent[j0:j1]
            kinds = np.array(_sample_kinds(ranges, f[j0:j1], L))
            offsets = ((-side, False), (0.0, True), (side, False)) if side > 0 else ((0.0, True),)
            for off, is_centre in offsets:
                p = c + off * nrm
                g = ev.bilinear(z, x0, y0, p[:, 0], p[:, 1])
                cands, prefs = [], []
                for m, kind in enumerate(kinds):
                    if kind == "bridge":
                        lv = [v for v in ev.surface_levels(decks, p[m], tan[m]) if v >= g[m] - ev.DECK_UNDER_M]
                        cands.append(lv)
                        prefs.append(max(lv) if lv else None)
                    elif kind == "tunnel":
                        lv = ev.surface_levels(floors, p[m], tan[m])
                        cands.append(lv)
                        prefs.append(min(lv) if lv else None)
                    elif fid in crossers:
                        # (a ground piece crossing a tunnel piece: the solve's deck over it, where it built one)
                        lv = [v for v in ev.surface_levels(decks, p[m], tan[m]) if v >= g[m] - ev.DECK_UNDER_M]
                        if lv:
                            kinds[m] = "bridge"
                            cands.append(lv)
                            prefs.append(max(lv))
                        else:
                            cands.append([float(g[m])])
                            prefs.append(None)
                    else:
                        cands.append([float(g[m])])
                        prefs.append(None)
                chosen = ev._choose(cands, prefs)
                zz = np.full(len(c), np.nan, np.float64)
                for m, (kind, v) in enumerate(zip(kinds, chosen)):
                    if v is None:
                        continue                  # (no deck or floor drawn there: nothing a car meets)
                    zz[m] = max(v, g[m]) if kind == "bridge" else v
                added = False
                m0 = 0
                while m0 < len(c):
                    if not np.isfinite(zz[m0]):
                        m0 += 1
                        continue
                    m1 = m0
                    while m1 < len(c) and np.isfinite(zz[m1]):
                        m1 += 1
                    seg_in = inside[m0:m1]
                    if seg_in.any():
                        for surface in ("ground", "bridge", "tunnel"):
                            m = seg_in & (kinds[m0:m1] == surface)
                            if not m.any():
                                continue
                            report.add({"part": fid, "class": cls, "surface": surface}, p[m0:m1], zz[m0:m1],
                                       m, centre=is_centre)
                            tracks += 1
                            added = True
                    m0 = m1
                if added:
                    measured_roads.add(fid)
    res = report.result()
    return {"steps": res["steps"], "parts": res["parts"], "tracks": res["tracks"],
            "roads": len(measured_roads), "tracks_sampled": tracks,
            "score": round(float(dv.score(res)), 4), "bad": int(dv._bad(res))}


def measure_side(side, tree, j, cache=None, server_log=None, log=None):
    """Measure junction j on the built side folder side (its data/) with the Earth source tree tree. Runs in a process
    that loads one tree (its modules stay imported)."""
    log = log or (lambda m: None)
    side = os.path.abspath(side)
    tree = os.path.abspath(tree)
    geodesy = load_tree(tree)
    frame, anchor, px, py = junction_point(j, geodesy)
    radius = float(j.get("radius", 40.0))
    aid = int(j.get("aid", 9))
    q = j.get("q")
    q = float(q) if q else 1.0 / 32.0
    data_dir = os.path.join(side, "data")
    cx, cy = ev.block_centre(px, py)
    z, _holes, _info = ev.load_block_files(data_dir, aid, cx, cy)
    x0, y0 = cx - z.shape[1] / 2.0, cy - z.shape[0] / 2.0
    box = (px - radius, py - radius, px + radius, py + radius)
    a = _view_args(tree, anchor, aid, q, cache or os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth"),
                   server_log or os.path.join(os.environ.get("LOCALAPPDATA", ""), "beamng-earth", "logs", "server.log"))
    blockworker = sys.modules["blockworker"]
    if getattr(blockworker, "_s", None) is None:
        # (the map's own roads and ranges: no plan solving or grading while reading a built side)
        blockworker._s = blockworker._State(a.cache, False, True, False, False, False, airports=False, sea=False)
    ml, _limits = ev.map_lines(a, frame, box, log)
    if ml is None:
        raise ValueError("map lines not read")
    tiles = ev.tiles_covering(px, py, radius + MARGIN_M + 16.0)
    kinds = ("road", "deck", "walk")
    meshes = ev.read_tiles(data_dir, aid, tiles, kinds, log)
    T, C = [], []
    pad = MARGIN_M + 16.0
    read_box = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
    for kind in kinds:
        t = meshes.get(kind)
        if t is None or not len(t):
            continue
        t = ev.crop_triangles(t, read_box)
        if not len(t):
            continue
        T.append(t)
        C.append(np.full(len(t), ev.KIND_CLASS[kind], np.int8))
    tris = np.concatenate(T) if T else np.zeros((0, 3, 3))
    cls = np.concatenate(C) if C else np.zeros(0, np.int8)
    decks, floors = _surfaces(tris, cls)
    roads = sys.modules["roads"]
    crossers = _tunnel_crossers(ml, px, py, radius, _dv()) if hasattr(roads, "SOLVED_DECKS_HOOK") else set()
    res = measure_lines(ml, z, x0, y0, decks, floors, px, py, radius, crossers=crossers)
    return {"junction": j.get("name"), "side": side, "tree": tree, "point": [round(px, 3), round(py, 3)],
            "radius": radius, **res}


def _parse_pair(s):
    a, b = s.split(",")
    return float(a), float(b)


def _junction(args):
    if args.junction:
        with open(args.set, encoding="utf-8") as f:
            js = json.load(f)["junctions"]
        for j in js:
            if j["name"] == args.junction:
                return j
        raise SystemExit(f"not in {args.set}: {args.junction}")
    if not (args.at or args.xy):
        raise SystemExit("give --junction NAME (in --set) or --at / --xy with --anchor")
    j = {"name": args.name or "point", "radius": args.radius, "aid": args.aid, "q": args.q}
    if args.at:
        j["at"] = list(args.at)
    else:
        j["xy"] = list(args.xy)
    if args.anchor:
        j["anchor"] = list(args.anchor)
    return j


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tree", default=REPO, help="the Earth source tree whose cdae and map data read the side "
                                                 "(default: this repo)")
    ap.add_argument("--side", required=True, help="the built side folder holding data/")
    ap.add_argument("--out", help="write the JSON here (default: stdout)")
    ap.add_argument("--set", default=os.path.join(HERE, "junctions.json"), help="the junctions (default junctions.json)")
    ap.add_argument("--junction", help="a junction name in --set")
    ap.add_argument("--name", help="the point's name without --junction")
    ap.add_argument("--at", type=_parse_pair, help="lat,lon of the point (needs --anchor or anchors at 0.01 deg)")
    ap.add_argument("--xy", type=_parse_pair, help="x,y of the point in the anchor frame")
    ap.add_argument("--anchor", type=_parse_pair, help="lat,lon of the anchor")
    ap.add_argument("--aid", type=int, default=9)
    ap.add_argument("--q", type=float)
    ap.add_argument("--radius", type=float, default=40.0)
    ap.add_argument("--cache", default=os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth"))
    ap.add_argument("--server-log", default=os.path.join(os.environ.get("LOCALAPPDATA", ""), "beamng-earth", "logs",
                                                         "server.log"))
    args = ap.parse_args(argv)
    j = _junction(args)
    res = measure_side(args.side, args.tree, j, cache=args.cache, server_log=args.server_log,
                       log=lambda m: print(m, file=sys.stderr))
    text = json.dumps(res, indent=1, sort_keys=True)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
