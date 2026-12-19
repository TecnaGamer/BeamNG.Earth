"""Which build stage moves a road off the 3D solve's curve: every drivability site measured as drivability measures it,
each centre profile (ground road, bridge deck, tunnel floor, with their leads) read again against the solve's own
heights at the same points (grade3d.region.cell_profiles, as the planner hands them to the build).

    python tools/build_stage_attribution.py measure OUT [SITE ...]   # one JSON per site in OUT (heavy: the run's lock)
    python tools/build_stage_attribution.py sum OUT [TOP]            # the stages' totals and their TOP worst places

Per point: the stage (ground = the grading's surface; bridge = the decks; tunnel_mouth = a tunnel floor within MOUTH_M
of its chain's ends; tunnel = the rest of the floor; lead = the LEAD_M before / after a structure), dz = built - solve,
and lift_g (drivability's) of each. sum: per stage the points matched, |dz| mean and max, and the lift the build adds
(points over 0.20 g built where the solve's is not, and by how much).
"""
import glob
import json
import os
import sys

try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:     # (loaded by its path into another process, a test: that process's entry point guards)
    pass
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "server", "tests"))
sys.path.insert(0, os.path.join(HERE, "..", "server"))
import drivability as D  # noqa: E402
from grade3d import region as R  # noqa: E402

MOUTH_M = 30.0      # m of a tunnel's floor from its chain's ends that is its mouth
NEAR_M = 2.5        # m: the solve's piece this near a built point gives its height there
LIFT_G = 0.20       # drivability's lift limit
PIECES = {}         # fid: [(xy, z)] the solve's pieces, as cell_profiles gave them
ROWS = []           # (part, class, xy, z, stage) the built profiles
_cell_profiles = R.cell_profiles
_add = D.Report.add


def cell_profiles(planner, home):
    got = _cell_profiles(planner, home)
    for fid, lst in (got or {}).items():
        for item in lst:
            xy, z = np.asarray(item[0], np.float64)[:, :2], np.asarray(item[1], np.float64)
            if len(xy) >= 2:
                PIECES.setdefault(str(fid), []).append((xy, z))
    return got


def _solve_z(fid, xy):
    """The solve's height at each point of xy on road fid: its pieces' nearest point within NEAR_M, NaN elsewhere."""
    from scipy.spatial import cKDTree
    pts, zs = [], []
    for pxy, pz in PIECES.get(fid, ()):
        s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(pxy, axis=0).T))]
        ss = np.arange(0.0, s[-1] + 1e-9, 0.5)
        pts.append(np.c_[np.interp(ss, s, pxy[:, 0]), np.interp(ss, s, pxy[:, 1])])
        zs.append(np.interp(ss, s, pz))
    out = np.full(len(xy), np.nan)
    if pts:
        d, k = cKDTree(np.concatenate(pts)).query(xy, distance_upper_bound=NEAR_M)
        ok = np.isfinite(d)
        out[ok] = np.concatenate(zs)[k[ok]]
    return out


def _measure_structure(report, st, structures, ground, nodes):
    """drivability's, and each metre's stage recorded: on st's own line or a lead; a tunnel's floor near its ends its
    mouth."""
    (bxy, bz), (axy, az) = D._lead(st, True, structures, ground, nodes), D._lead(st, False, structures, ground, nodes)
    path, profile = D._every_metre(np.concatenate([bxy, st.xy, axy]), np.concatenate([bz, st.z, az]))
    report.add({"part": st.fid, "class": st.spec.cls, "surface": st.surface}, path, profile, D._inside(path), centre=True)
    dd = np.hypot(path[:, None, 0] - st.xy[None, :, 0], path[:, None, 1] - st.xy[None, :, 1])
    s_st = np.r_[0.0, np.cumsum(np.hypot(*np.diff(st.xy, axis=0).T))]
    k = np.argmin(dd, axis=1)
    on = dd.min(axis=1) < 0.75
    stage = np.where(on, st.surface, "lead").astype(object)
    if st.surface == "tunnel":
        stage[on & ((s_st[k] < MOUTH_M) | (s_st[-1] - s_st[k] < MOUTH_M))] = "tunnel_mouth"
    ROWS.append((st.fid, st.spec.cls, path, profile, stage))


def add(self, where, xy, z, inside, centre):
    _add(self, where, xy, z, inside, centre)
    if centre and where["surface"] == "ground":
        ROWS.append((where["part"], where["class"], np.asarray(xy, np.float64), np.asarray(z, np.float64),
                     np.full(len(xy), "ground", object)))


def _lift(z, cls):
    """drivability's lift_g at each metre (NaN where its chord does not fit, or the class has no speed)."""
    v = D.SPEED_MS.get(cls)
    out = np.full(len(z), np.nan)
    h = D.LIFT_HALF
    if v is None or len(z) <= 2 * h:
        return out
    out[h:-h] = v * v * np.abs(z[:-2 * h] - 2 * z[h:-h] + z[2 * h:]) / (h * h) / D.G
    return out


def site(name, out):
    R.cell_profiles = cell_profiles
    D.Report.add = add
    D._measure_structure = _measure_structure
    PIECES.clear()
    ROWS.clear()
    D.measure(name)
    rows, unmatched = [], 0
    for part, cls, xy, z, stage in ROWS:
        zs = _solve_z(part, xy)
        if not np.isfinite(zs).any():
            zs = _solve_z(D._feature(part), xy)
        unmatched += not np.isfinite(zs).any()
        lb, ls = _lift(z, cls), _lift(zs, cls)
        for i in np.flatnonzero(D._inside(xy) & np.isfinite(zs)):
            rows.append([part, cls, str(stage[i]), round(float(xy[i, 0]), 1), round(float(xy[i, 1]), 1),
                         round(float(z[i] - zs[i]), 4),
                         None if not np.isfinite(lb[i]) else round(float(lb[i]), 4),
                         None if not np.isfinite(ls[i]) else round(float(ls[i]), 4)])
    with open(os.path.join(out, name + ".json"), "w") as f:
        json.dump({"site": name, "rows": rows, "unmatched_profiles": unmatched}, f)
    return name, len(rows)


def summary(d, top=5):
    stages, places = {}, {}
    for f in sorted(glob.glob(os.path.join(d, "*.json"))):
        with open(f) as fh:
            got = json.load(fh)
        for part, _cls, stage, x, y, dz, lb, ls in got["rows"]:
            s = stages.setdefault(stage, {"n": 0, "absdz": 0.0, "maxdz": 0.0, "lift_n": 0, "over": 0, "made": 0,
                                          "added": 0.0})
            s["n"] += 1
            s["absdz"] += abs(dz)
            s["maxdz"] = max(s["maxdz"], abs(dz))
            if lb is None or ls is None:
                continue
            s["lift_n"] += 1
            if lb > LIFT_G:
                s["over"] += 1
                if ls <= LIFT_G:
                    s["made"] += 1
                    s["added"] += lb - ls
                    key = (got["site"], part[:24], stage)
                    if lb - ls > places.get(key, (0,))[0]:
                        places[key] = (lb - ls, lb, ls, dz, x, y)
    print("%-13s %7s %9s %8s %8s %8s %8s %9s" % ("stage", "points", "mean|dz|", "max|dz|", "lift pts", ">0.20g",
                                                "by build", "g added"))
    for st, s in sorted(stages.items(), key=lambda kv: -kv[1]["added"]):
        print("%-13s %7d %9.3f %8.2f %8d %8d %8d %9.1f" % (st, s["n"], s["absdz"] / max(s["n"], 1), s["maxdz"],
                                                          s["lift_n"], s["over"], s["made"], s["added"]))
    by = {}
    for key, v in places.items():
        by.setdefault(key[2], []).append((v, key))
    for st, lst in sorted(by.items()):
        print("top %s:" % st)
        for (more, lb, ls, dz, x, y), (name, part, _s) in sorted(lst, reverse=True)[:top]:
            print("  %-26s %-24s built %.3f solve %.3f (+%.3f) dz %+.2f at (%.0f, %.0f)" % (name, part, lb, ls, more,
                                                                                          dz, x, y))


def main(argv):
    if len(argv) < 2 or argv[0] not in ("measure", "sum"):
        sys.exit(__doc__)
    out = argv[1]
    if argv[0] == "sum":
        summary(out, int(argv[2]) if len(argv) > 2 else 5)
        return
    os.makedirs(out, exist_ok=True)
    names = argv[2:] or sorted(D.SITES)
    with D.site_pool("build stage attribution: %d sites" % len(names), len(names)) as pool:
        for got in pool.map(site, names, [out] * len(names)):
            print("ATTRIB", *got, flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
