"""Offline replays of reported interchanges (fixtures/interchange_*.npz, tools/capture_interchange_fixture.py).

Each fixture holds the real Overture roads cells round a reported place and the raw elevation there (two grids); the
grading, the carriageway solver (BNE_INTERCHANGE) and the bridge profiles run afresh on them, with no network.

    python server/tests/interchanges.py [NAME ...]      # one JSON line per site: its decks' measurements

measure() reports, for the decks within RADIUS_M of the place:
  road_max_grade  the steepest graded grade of a motorway or trunk on the ground (per STEP_M)
  decks           how many bridge parts
  max_grade       the steepest deck grade (rise over run, per STEP_M)
  max_grade_jump  the largest grade change between two steps (a crest or a kink)
  min_gap         the least height of a deck's road over a ground road it crosses (graded ground there)
  low             the crossings whose gap is under LOW_GAP_M (a deck that blocks, or lies on, the road under it)
  min_self_gap    the least height between two turns of one road's decks over each other (a helix, a loop: _self_gap)
These are measurements, not expectations: test_interchanges.py checks what holds today and that the replay runs.
"""
import ast
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dnp  # noqa: E402
import geodesy  # noqa: E402
import mapcells  # noqa: E402
import mapdata  # noqa: E402
import mapgeom  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
SITES = {       # name: (GitHub issue, what was reported)
    "a61_928": (928, "A61 bridge near Ahrweiler: a hole in the ground where the bridge over the road under it is"),
    "bologna_929": (929, "Autostrada overpasses round Bologna: crossing roads at the same height"),
    "prague_924": (924, "Prague: a bridge not generated correctly"),
    "a20_921": (921, "A20 near Rostock: a motorway bridge far too steep for its length"),
    "castlegar_939": (939, "Castlegar BC, after the Kinnaird bridge: an underpass too low for a car"),
    "silistra_936": (936, "Aydemir, Silistra: a weird impassable bridge"),
    "italy_967": (967, "Italian freeway near Orte: an overpass at the same level as the road under it"),
    "m1_ireland_960": (960, "M1 Newry to Dublin: bridges too low, clipping into the road below"),
    "perth_915": (915, "Tonkin Highway x Morley Drive, Perth: the underpass and the overpass both at ground level"),
    "kawazu_nanadaru_148": (148, "Kawazu's Nanadaru loop: a helix's middle turn at its top turn's height"),
}
COUNTRY = {     # every replayed site (these and drivability's) -> its country (ISO alpha-2): its road rules (#341)
    "torbole_adige_tunnel": "IT", "riva_pontera_tunnel": "IT", "riva_gardesana": "IT", "casagranda_bridge": "IT",
    "casagranda_portal": "IT", "a5_underpass": "DE", "compiegne_roundabout": "FR", "perth_mount_henry_520": "AU",
    "tamar_bridge_1112": "GB", "vienna_suedtiroler_1083": "AT", "vienna_s1_rautenweg_1083": "AT",
    "vienna_s1_breitenleer_1083": "AT", "vienna_a23_1083": "AT", "vienna_kennedy_1083": "AT",
    "vienna_mooslacken_1083": "AT", "paris_maillot_1083": "FR", "paris_maillot_ax_1083": "FR",
    "dc_capitol_crossing_1083": "US", "boston_bowker": "US", "boston_storrow_massave": "US",
    "popoli_sr17_aldo_moro": "IT", "fuji_subaru_235": "JP", "marseille_vieux_port": "FR",
    "a61_928": "DE", "bologna_929": "IT", "prague_924": "CZ", "a20_921": "DE", "castlegar_939": "CA",
    "silistra_936": "BG", "italy_967": "IT", "m1_ireland_960": "IE", "perth_915": "AU", "kawazu_nanadaru_148": "JP",
}


def site_side(name, countries=None):
    """roads.DRIVING_SIDE_HOOK set to the site's country's side (countries[name], COUNTRY's by default): the side every
    replay (measure here, drivability.measure, test_plan_order) reads its roads on, as the server would there (#341)."""
    import navgraph
    import roads
    left = bool(navgraph.road_rules((COUNTRY if countries is None else countries)[name])["rightHandDrive"])
    return mock.patch.object(roads, "DRIVING_SIDE_HOOK", lambda _lat, _lon: left)


RADIUS_M = 400.0
STEP_M = 4.0
MAJOR = {"motorway", "trunk"}
END_M = 2.0             # m: a road met this near a deck's end is the junction it starts from
LOW_GAP_M = 4.5         # m of road surface over the road under it: less leaves no headroom under any real deck
SELF_D_M = 3.0          # m in plan: two places of one road's decks this near lie over each other
SELF_ALONG_M = 100.0    # m along the road between them at least: another turn of it, not the next step


def unpack_heights(first, steps):
    q = np.concatenate([np.asarray(first, np.int64)[:, None], np.asarray(steps, np.int64)], axis=1)
    return np.cumsum(q, axis=1) / 100.0


def _bilinear(axis, z, x, y):
    """z (rows y, columns x on the same axis) at x, y; inside: mask of the points within the grid."""
    a0, step, n = float(axis[0]), float(axis[1] - axis[0]), len(axis)
    fx, fy = (x - a0) / step, (y - a0) / step
    inside = (fx >= 0) & (fx <= n - 1) & (fy >= 0) & (fy <= n - 1)
    fx, fy = np.clip(fx, 0, n - 1), np.clip(fy, 0, n - 1)
    i, j = np.minimum(fx.astype(np.int64), n - 2), np.minimum(fy.astype(np.int64), n - 2)
    u, v = fx - i, fy - j
    out = (z[j, i] * (1 - u) * (1 - v) + z[j, i + 1] * u * (1 - v) + z[j + 1, i] * (1 - u) * v
           + z[j + 1, i + 1] * u * v)
    return out, inside


STRUCTURED = (".attr.osm_lane_parts", ".attr.lane_section_profile")     # object columns the capture keeps as text (Python literals: no pickles)


def _structured(key, values):
    """A fixture column as Features holds it: a STRUCTURED one's text read back ("" -> None)."""
    if not key.endswith(STRUCTURED):
        return values
    out = np.empty(len(values), object)
    out[:] = [ast.literal_eval(str(v)) if str(v) else None for v in values]
    return out


def _keep_near(data, prefix, frame, keep_m):
    """The features of one cell's arrays (prefix) within keep_m of the frame's origin (their bounding box), the rest
    left out: the planner plans whole cells, and a replay measured near its place need not plan a city 1 km away."""
    ids = data[prefix + "ids"]
    part_off, ring_off, coord_off = (np.asarray(data[prefix + k], np.int64) for k in ("part_off", "ring_off", "coord_off"))
    lonlat = np.asarray(data[prefix + "lonlat"], np.float64)
    e, n, _ = frame.geodetic_to_enu(lonlat[:, 1], lonlat[:, 0], 0.0)
    xy = np.c_[e, n]
    keep = []
    for i in range(len(ids)):
        c0, c1 = coord_off[ring_off[part_off[i]]], coord_off[ring_off[part_off[i + 1]]]
        if c1 > c0:
            lo, hi = xy[c0:c1].min(axis=0), xy[c0:c1].max(axis=0)
            if dnp.hypot(*np.maximum(np.maximum(lo, -hi), 0.0)) <= keep_m:
                keep.append(i)
    new_part, new_ring, new_coord, coords = [0], [0], [0], []
    for i in keep:
        for p in range(part_off[i], part_off[i + 1]):
            for r in range(ring_off[p], ring_off[p + 1]):
                coords.append(lonlat[coord_off[r]:coord_off[r + 1]])
                new_coord.append(new_coord[-1] + len(coords[-1]))
            new_ring.append(len(new_coord) - 1)
        new_part.append(len(new_ring) - 1)
    index = np.full(len(ids), -1, np.int64)
    index[keep] = np.arange(len(keep))
    out = dict(data)
    out.update({prefix + "part_off": np.array(new_part, np.int64), prefix + "ring_off": np.array(new_ring, np.int64),
                prefix + "coord_off": np.array(new_coord, np.int64),
                prefix + "lonlat": np.concatenate(coords) if coords else np.zeros((0, 2))})
    for k, v in data.items():
        rest = k[len(prefix):] if k.startswith(prefix) else None
        if rest in ("ids", "kind", "own", "clipped") or (rest or "").startswith("attr."):
            out[k] = v[keep]
        elif (rest or "").startswith("rule.") and rest.endswith(".feature"):
            rows = index[np.asarray(v, np.int64)] >= 0
            base = k[:-len("feature")]
            for col in ("feature", "value", "start", "end"):
                out[base + col] = data[base + col][rows]
            out[k] = index[np.asarray(v, np.int64)[rows]].astype(v.dtype)
    return out


def _stretches(xy, half):
    """[(a, b)]: where polyline xy (k, 2) runs inside the square |x|, |y| <= half, each stretch from vertex-and-share a to b
    (2.25: a quarter of the way from vertex 2 to vertex 3)."""
    got = []
    for k, (p, d) in enumerate(zip(xy[:-1], np.diff(xy, axis=0))):
        t0, t1 = 0.0, 1.0
        for x, dx in zip(p, d):
            if dx == 0.0:
                if abs(x) > half:
                    t1 = -1.0
            else:
                u, v = sorted(((-half - x) / dx, (half - x) / dx))
                t0, t1 = max(t0, u), min(t1, v)
        if t0 < t1:
            if got and got[-1][1] == k + t0:
                got[-1] = (got[-1][0], k + t1)
            else:
                got.append((k + t0, k + t1))
    return got


def _between(row, a, b):
    """A range (or a place: start = end) of a road given in fractions of it, in fractions of its stretch a..b: (start, end),
    None where it has no part of it."""
    lo, hi = max(row[0], a), min(row[1], b)
    if lo > hi or (lo == hi and row[0] < row[1]):
        return None
    return min(max((lo - a) / (b - a), 0.0), 1.0), min(max((hi - a) / (b - a), 0.0), 1.0)


def _profile_between(prof, a, b):
    """A lane section's profile (lanesections.PROFILE) of its stretch a..b."""
    at, line = np.asarray(prof["stations"], np.float64), np.asarray(prof["line"], np.float64)
    lo, hi = a * prof["length"], b * prof["length"]
    s = np.r_[lo, at[(at > lo) & (at < hi)], hi]
    cut = (a > 0.0, b < 1.0)
    return dict(prof, length=hi - lo, phase=prof["phase"] + lo, stations=(s - lo).tolist(),
                line=np.c_[dnp.interp(s, at, line[:, 0]), dnp.interp(s, at, line[:, 1])].tolist(),
                **{k: type(prof[k])(whole if c else v for c, v in zip(cut, prof[k]))
                   for k, whole in (("end_off", 0.0), ("reach", 0.0), ("ends", 1.0))})


def _cut_to_heights(data, prefix, frame, half):
    """The features of one cell's arrays (prefix), each road cut where the captured heights end (the square |x|, |y| <= half
    round the frame's origin): past it sample() has the height of the square's edge alone, and a tunnel solved on that moved
    42 m from the place (Casagranda, #995). A road's stretches inside are roads of their own, what the map says of the road
    going with them; the one nearest the place keeps its id, the others' are its id and ~2, ~3."""
    import roads
    kind, lonlat = np.asarray(data[prefix + "kind"]), np.asarray(data[prefix + "lonlat"], np.float64)
    part_off, ring_off, coord_off = (np.asarray(data[prefix + k], np.int64).tolist() for k in ("part_off", "ring_off", "coord_off"))
    e, n, _ = frame.geodetic_to_enu(lonlat[:, 1], lonlat[:, 0], 0.0)
    xy = np.c_[e, n]
    past = np.abs(xy).max(axis=1) > half
    of, at, ids, geoms = [], [], [], []         # (each new feature's: the one it is of, its fractions of it, its id, its geometry)
    for i, fid in enumerate(data[prefix + "ids"].tolist()):
        parts = [[slice(coord_off[r], coord_off[r + 1]) for r in range(ring_off[p], ring_off[p + 1])]
                 for p in range(part_off[i], part_off[i + 1])]
        if kind[i] != mapgeom.LINE or not any(past[c].any() for rings in parts for c in rings):
            of.append(i), at.append((0.0, 1.0)), ids.append(fid), geoms.append((kind[i], [[lonlat[c] for c in rings] for rings in parts]))
            continue
        got = []
        for c in (c for rings in parts for c in rings):
            ring = lonlat[c]
            # (the metric a road's fractions are read in: roads.sub_polyline)
            m = ring * [dnp.cos(np.radians(ring[:, 1].mean())), 1.0]
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(m, axis=0).T))]
            for u, v in _stretches(xy[c], half):
                a, b = (float(f) for f in dnp.interp(np.array([u, v]), np.arange(len(s), dtype=np.float64), s / s[-1]))
                if a < b:
                    line = np.asarray(roads.sub_polyline(ring, a, b))[:, :2]
                    x, y, _ = frame.geodetic_to_enu(line[:, 1], line[:, 0], 0.0)
                    got.append((float(dnp.hypot(x, y).min()), a, b, line))
        for k, (_d, a, b, line) in enumerate(sorted(got, key=lambda g: g[0])):
            of.append(i), at.append((a, b)), ids.append(fid if not k else f"{fid}~{k + 1}"), geoms.append((kind[i], [[line]]))
    if len(of) == len(kind) and all(v == (0.0, 1.0) for v in at):
        return data
    new = mapgeom.build("roads", np.array(ids), geoms)
    out = dict(data)
    out.update({prefix + k: getattr(new, k) for k in ("ids", "kind", "part_off", "ring_off", "coord_off", "lonlat")})
    row_of = np.array(of, np.int64)
    for k, v in data.items():
        rest = k[len(prefix):] if k.startswith(prefix) else ""
        if rest in ("own", "clipped") or rest.startswith("attr."):
            out[k] = v[row_of]
            for j, (a, b) in enumerate(at):
                if (a, b) != (0.0, 1.0) and k.endswith(STRUCTURED) and out[k][j]:
                    if k.endswith("profile"):
                        out[k][j] = _profile_between(out[k][j], a, b)
                    else:
                        out[k][j] = [(*g, *p[2:]) for p in out[k][j] for g in [_between(p, a, b)] if g is not None]
        elif rest.startswith("rule.") and rest.endswith(".feature"):
            base = k[:-len("feature")]
            rows = {}
            for r, f in enumerate(np.asarray(v).tolist()):
                rows.setdefault(f, []).append(r)
            start, end = data[base + "start"], data[base + "end"]
            got = [(j, r, *g) for j, (i, (a, b)) in enumerate(zip(of, at)) for r in rows.get(i, ())
                   for g in [(start[r], end[r]) if (a, b) == (0.0, 1.0) else _between((float(start[r]), float(end[r])), a, b)] if g is not None]
            out[k] = np.array([g[0] for g in got], v.dtype)
            out[base + "value"] = data[base + "value"][np.array([g[1] for g in got], np.int64)]
            out[base + "start"], out[base + "end"] = (np.array([g[c] for g in got], start.dtype) for c in (2, 3))
    return out


def load(name, prefix="interchange", keep_m=None):
    """SimpleNamespace(frame, cells {key str: Features}, water {key str: Features}, sample(lat, lon) -> raw z, origin
    (lat, lon), md: the map data as the server's MapData.cell hands it on, its roads and water layers, built(key): the
    roads cell as md hands it, where the 3D solve put them once md.plan_store_fn is set) of
    fixtures/PREFIX_NAME.npz, its roads as far as its heights go (_cut_to_heights); keep_m: only the roads within this of the
    place (_keep_near)."""
    with np.load(FIXTURES / f"{prefix}_{name}.npz", allow_pickle=False) as a:
        data = {k: _structured(k, a[k]) for k in a.files}
    lat, lon = (float(v) for v in data["origin"])
    frame = geodesy.EnuFrame(lat, lon)
    cells = {}
    for i, key in enumerate(data["cells"]):
        if f"cell{i}.ids" not in data:
            continue
        data = _cut_to_heights(data, f"cell{i}.", frame, float(data["coarse_axis"][-1]))
        if keep_m is not None:
            data = _keep_near(data, f"cell{i}.", frame, keep_m)
        k = mapcells.CellKey(*(int(v) for v in str(key).split("/")))
        clat, clon = k.center()
        cells[str(k)] = mapgeom.Features.from_arrays("roads", data, f"cell{i}.").localize(geodesy.EnuFrame(clat, clon))
    water = {}          # (the cells and those round them, as captured: a cell's sea reads its neighbours')
    for i, key in enumerate(data.get("water_cells", ())):
        if f"water{i}.ids" in data:
            k = mapcells.CellKey(*(int(v) for v in str(key).split("/")))
            clat, clon = k.center()
            water[str(k)] = mapgeom.Features.from_arrays("water", data, f"water{i}.").localize(geodesy.EnuFrame(clat, clon))
    fine = (data["fine_axis"], unpack_heights(data["fine_first"], data["fine_steps"]))
    coarse = (data["coarse_axis"], unpack_heights(data["coarse_first"], data["coarse_steps"]))

    def sample(la, lo, *_zoom):
        a, b = np.broadcast_arrays(np.asarray(la, np.float64), np.asarray(lo, np.float64))
        e, n, _ = frame.geodetic_to_enu(a.ravel(), b.ravel(), 0.0)
        e, n = np.asarray(e), np.asarray(n)
        z, _ = _bilinear(*coarse, e, n)
        zf, inside = _bilinear(*fine, e, n)
        z = np.where(inside, zf, z)
        return z.reshape(a.shape)
    # (each cell's roads as the server's map data hands them on (mapdata.MapData.cell): with the cells round it, where
    # the 3D solve put them in plan once the caller gives md its plan store (md.plan_store_fn: MapData._planned, #319;
    # the solve itself reads the map's own))
    import mapdata
    import neighbours
    # (a cell asked for as MapData.cell takes it: a CellKey, a (z, x, y) tuple (seacarve's) or 'z/x/y', mapdata._key)
    md = SimpleNamespace(dem=SimpleNamespace(sample=sample), plan_store_fn=None)

    def built(key):
        return mapdata.MapData._planned(md, key, "roads", cells.get(str(mapdata._key(key))))
    md.cell = lambda key, **kw: SimpleNamespace(layers={"roads": built(key), "water": water.get(str(mapdata._key(key)))})
    for name_, f in cells.items():
        k = mapcells.CellKey(*(int(v) for v in name_.split("/")))
        f.__dict__["_bnge_neighbours"] = neighbours.neighbours_hook(md, k)
    return SimpleNamespace(frame=frame, cells=cells, water=water, sample=sample, origin=(lat, lon), md=md, built=built)


def _crossings(a, b):
    """[(t along a's arc m, point (2,))] where polylines a and b (k, 2) cross."""
    out = []
    sa = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(a, axis=0).T))]
    for i in range(len(a) - 1):
        p, r = a[i], a[i + 1] - a[i]
        q, s = b[:-1], b[1:] - b[:-1]
        rxs = r[0] * s[:, 1] - r[1] * s[:, 0]
        ok = np.abs(rxs) > 1e-12
        qp = q - p
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (qp[:, 0] * s[:, 1] - qp[:, 1] * s[:, 0]) / rxs
            u = (qp[:, 0] * r[1] - qp[:, 1] * r[0]) / rxs
        for k in np.flatnonzero(ok & (t >= 0) & (t <= 1) & (u >= 0) & (u <= 1)):
            out.append((float(sa[i] + t[k] * dnp.hypot(*r)), p + t[k] * r))
    return out


def _self_gap(parts):
    """The least height between two places of one road's decks [(xy (k, 2), z (k,))] that lie over each other: within
    SELF_D_M in plan, SELF_ALONG_M or more apart along the road (its parts chained end to end, each part's start on the
    one before's end; a part chained to none far from them all). None where no two do."""
    order, left = [], list(range(len(parts)))
    while left:
        k = next((k for k in left if not any(dnp.hypot(*(parts[k][0][0] - parts[o][0][-1])) < 1.0 for o in left
                                             if o != k)), left[0])
        while k is not None:
            order.append(k)
            left.remove(k)
            k = next((o for o in left if dnp.hypot(*(parts[o][0][0] - parts[k][0][-1])) < 1.0), None)
    pts, at = [], 0.0
    for n, k in enumerate(order):
        xy, z = parts[k]
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
        if n and dnp.hypot(*(xy[0] - parts[order[n - 1]][0][-1])) >= 1.0:
            at += 1e6
        ss = np.arange(0.0, s[-1], STEP_M / 2)
        pts.append(np.c_[at + ss, dnp.interp(ss, s, xy[:, 0]), dnp.interp(ss, s, xy[:, 1]), dnp.interp(ss, s, z)])
        at += float(s[-1])
    p = np.concatenate(pts)
    best = None
    for k in range(len(p)):
        far = (p[:, 0] - p[k, 0] >= SELF_ALONG_M) & (dnp.hypot(p[:, 1] - p[k, 1], p[:, 2] - p[k, 2]) <= SELF_D_M)
        if far.any():
            g = float(np.abs(p[far, 3] - p[k, 3]).min())
            best = g if best is None else min(best, g)
    return best


def measure(name):
    """The site's deck measurements (the module's docstring) with this process's BNE_INTERCHANGE."""
    import grading
    import revisit
    import roads
    with mock.patch.object(revisit, "ON", False), site_side(name):
        site = load(name)
        md = site.md
        store = grading.PlanStore(md, site.sample)
        store.frame_of = lambda region: site.frame
        md.plan_store_fn = lambda: store    # (the roads where the 3D solve put them in plan: site.built, #319)
        grader = grading.Grader(site.frame, md, site.sample, store=store)

        def elev(la, lo):
            return grader.apply(la, lo, site.sample(la, lo), grading.ROAD_LIFT)
        bridges = roads.BridgeProfiles(site.frame, site.built, elev)
        home = mapcells.cell_of(*site.origin)
        near = [site.built(k) for k in sorted(site.cells)
                if k == str(home) or _cell_near(k, site, RADIUS_M)]
        R = RADIUS_M
        parts = bridges.parts(near, (-R, -R, R, R))
        ground = []                                 # ground roads near the place, in the frame
        for f in near:
            specs = roads.road_specs(f)
            for i, sp in enumerate(specs):
                if sp is None:
                    continue
                for ring in roads.ground_parts(f, i):
                    e, n = mapgeom.enu_xy(f, site.frame, ring)
                    xy = np.c_[e, n]
                    if len(xy) >= 2 and np.abs(xy).min(axis=1).min() < R + 200:
                        ground.append((str(f.ids[i]), sp.cls, xy))
        decks, grades, jumps, gaps, low, of_road = 0, [], [], [], [], {}
        for fid, spec, xy, z, _lon in parts:
            xy = np.asarray(xy, np.float64)[:, :2]
            if dnp.hypot(xy[:, 0], xy[:, 1]).min() > R:
                continue
            decks += 1
            of_road.setdefault(fid, []).append((xy, np.asarray(z, np.float64)))
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
            if s[-1] > STEP_M:
                ss = np.arange(0.0, s[-1], STEP_M)
                zz = dnp.interp(ss, s, z)
                g = np.diff(zz) / STEP_M
                if len(g):
                    grades.append(float(np.abs(g).max()))
                if len(g) > 1:
                    jumps.append(float(np.abs(np.diff(g)).max()))
            for gid, gcls, gxy in ground:
                if gid == fid:
                    continue
                for t, p in _crossings(xy, gxy):
                    if min(t, s[-1] - t) < END_M:       # the deck's end on a road: a junction, not a crossing over it
                        continue
                    zd = float(dnp.interp(t, s, z))
                    la, lo, _ = site.frame.enu_to_geodetic(np.array([p[0]]), np.array([p[1]]), 0.0)
                    zg = float(elev(la, lo)[0])
                    gap = zd - zg
                    gaps.append(gap)
                    if gap < LOW_GAP_M:
                        low.append({"deck": fid, "deck_class": spec.cls, "under": gid, "under_class": gcls,
                                    "gap_m": round(gap, 2), "at": [round(float(p[0]), 1), round(float(p[1]), 1)]})
        # the motorways' and trunks' own ground near the place: their graded profile (GitHub #921 is a ground stretch)
        road_grades = []
        for gid, gcls, gxy in ground:
            if gcls not in MAJOR:
                continue
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(gxy, axis=0).T))]
            if s[-1] < 3 * STEP_M:
                continue
            ss = np.arange(0.0, s[-1], STEP_M)
            px, py = dnp.interp(ss, s, gxy[:, 0]), dnp.interp(ss, s, gxy[:, 1])
            keep = dnp.hypot(px, py) <= R
            if keep.sum() < 3:
                continue
            la, lo, _ = site.frame.enu_to_geodetic(px, py, 0.0)
            zz = np.asarray(elev(la, lo), np.float64)
            g = np.diff(zz) / STEP_M
            g = g[keep[1:] & keep[:-1]]
            if len(g):
                road_grades.append((float(np.abs(g).max()), gid))
    worst = max(road_grades) if road_grades else None
    self_gaps = [g for g in (_self_gap(v) for v in of_road.values()) if g is not None]
    return {"site": name, "issue": SITES.get(name, (None,))[0], "interchange": _interchange_on(),
            "min_self_gap": round(min(self_gaps), 2) if self_gaps else None,
            "road_max_grade": round(worst[0], 4) if worst else None, "road_max_grade_id": worst[1] if worst else None,
            "decks": decks,
            "max_grade": round(max(grades), 4) if grades else None,
            "max_grade_jump": round(max(jumps), 4) if jumps else None,
            "min_gap": round(min(gaps), 2) if gaps else None,
            "low": [dict(t) for t in dict.fromkeys(tuple((k, tuple(v) if isinstance(v, list) else v)
                                                         for k, v in x.items()) for x in low)]}


def _cell_near(k, site, m):
    key = mapcells.CellKey(*(int(v) for v in k.split("/")))
    lo0, la0, lo1, la1 = (float(v) for v in key.bounds())      # (lon0, lat0, lon1, lat1)
    lat, lon = site.origin
    dlat = max(la0 - lat, 0.0, lat - la1)
    dlon = max(lo0 - lon, 0.0, lon - lo1)
    d = dnp.hypot(dlat * 111320.0, dlon * 111320.0 * dnp.cos(np.radians(lat)))
    return d <= m


def _interchange_on():
    import crossings
    return bool(crossings.ON)


if __name__ == "__main__":
    for nm in sys.argv[1:] or sorted(SITES):
        print(json.dumps(measure(nm)), flush=True)
