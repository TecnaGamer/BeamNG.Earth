"""A wheelset down the tracks of a capture (made with the setting "Solid railway rails" on): the routes round every switch
and level crossing the server told the mod of, each with the rails and panels solid that railparts.lua sets for a train on
it, over everything a wheel can touch, the terrain too. Whether the game's own wheels and couplers like it is not known
here. docs/WORLDLAB.md.
"""
import numpy as np

import drive
import scene as scenemod
import wheelset

GAP_M = 3.0             # m between two faults that are one
NEAR = ("rail", "tunnel", "deck", "bldcol", "walkcol", "buscol", "barrier")     # the parts looked at, by their names' start
WORDS = {"left": "no rail under the left wheel", "right": "no rail under the right wheel",
         "hit": "something stands where the flanges run", "wall": "something stands in a truck's way",
         "turn": "the track turns too sharply", "aside": "the rails jump sideways", "gauge": "the rails are too near or too far apart",
         "step": "the track steps up or down", "tilt": "one rail is higher than the other",
         "lost": "the wheelset came off its route"}
TURN_DEG = 7.0          # in 1.5 m: a truck of 2 m wheelbase follows no more
STEP_UP, EDGE = 0.04, 0.03      # m in half a metre; of one wheel in a tenth
ASIDE = 0.04            # m (of a sample's 0.02)
TILT, SPREAD = 0.05, 0.035      # m between the rails' heights; between the gauge and what it is
# (of the solid rails: railways.gauge_of, drive.rs GAUGE; the first a wheelset sits on, so the narrowest first)
GAUGES = (0.6, 0.75, 0.76, 0.9, 0.914, 0.95, 1.0, 1.05, 1.067, 1.435)


class World(wheelset.Solids):
    """The solid shapes and, under them, the terrain."""

    def __init__(self, sc, P, T):
        self.sc = sc
        super().__init__(P, T)

    def top(self, q, below):
        z = drive.terrain_height(self.sc.block, q[:, 0], q[:, 1])
        return np.maximum(super().top(q, below), np.where(np.isfinite(z) & (z < below), z, -np.inf))


def routes(sc, origin=None):
    """[(line (n, 3): the rails' top in the world, tile)] of a scene's tiles, one of each. origin: the (lat, lon) of the
    world they are for (another capture's: a drive or a teleport ends on another), else the scene's own."""
    out, have = [], []
    for key, (told, src, pivot) in sorted(sc.rail_routes.items()):
        r, t = scenemod.placement(src, origin or sc.origin, pivot)
        at = np.array([*told.get("pos", (0, 0))[:2], 0.0])
        lines = [q[s] for q in told["junctions"] for s in ("a", "b") if s in q] + list(told.get("x", ()))
        for flat in lines:
            line = (np.reshape(flat, (-1, 3)) + at) @ r.T + t
            d = _dense(line)[:, :2]
            if any(wheelset.distance(d, h[:, :2]).max() < 0.5 for h in have):
                continue
            have.append(line)
            out.append((line, key))
    return out


def _dense(line, step=1.0):
    s = np.r_[0, np.cumsum(np.hypot(*np.diff(line[:, :2], axis=0).T))]
    a = np.linspace(0, s[-1], max(int(s[-1] / step) + 1, 2))
    return np.stack([np.interp(a, s, line[:, k]) for k in range(3)], 1)


def _pieces_on(sc, line):
    """The ids' (tile, part) of the switch rails solid for a train on line."""
    out = set()
    for key, (told, src, pivot) in sc.rail_routes.items():
        r, t = scenemod.placement(src, sc.origin, pivot)
        at = np.array([*told.get("pos", (0, 0))[:2], 0.0])

        def world(flat):
            return ((np.reshape(flat, (-1, 3)) + at) @ r.T + t).ravel()
        here = dict(told, junctions=[dict(q, a=world(q["a"]), b=world(q["b"]), c=world(q["c"])) if "a" in q else q
                                     for q in told["junctions"]])
        on = wheelset.on_route(here, _dense(line))
        out |= {(key, f"railcolS{k + 1}") for k, s in enumerate(on) if s}
    return out


def _posts(sc):
    """[x, y, foot, top] of the placed things that are solid (gates, signs, masts, trees; not the buffer stops, which stand
    at a track's end)."""
    out = [np.zeros((0, 4))]
    for rows in getattr(sc, "rows", ()):
        names = [rows.groups[g] if 0 <= g < len(rows.groups) else "?" for g in rows.group]
        keep = np.array([n not in drive.NO_COLLIDE and not n.startswith("rrbuffer") for n in names], bool)
        if keep.any():
            p = rows.world(sc)[keep]
            out.append(np.c_[p, p[:, 2] + np.asarray(rows.height)[keep]])
    return np.concatenate(out)


def _ride(sc, w, d, out, seen, told, posts):
    """One wheelset down the dense line d; what it met into out (a place counts once: seen; so does a fault: told)."""
    u = d[4, :2] - d[1, :2]
    length = np.hypot(*np.diff(d[:, :2], axis=0).T).sum() - 4

    def run(gauge, m):
        return wheelset.run(w, d[1:2, :2], (u / np.hypot(*u))[None], d[1:2, 2], np.array([m]), gauge)
    gauge = next((g for g in GAUGES if run(g, 1.0)["seated"][0]), GAUGES[-1])
    r = run(gauge, length)
    on = ~r["gone"][:, 0]
    p, z = r["p"][on, 0], r["z"][on, 0]
    # (the line told is a few points of the track, 0.12 m off it at most)
    lost = wheelset.distance(p, d[:, :2]) > 0.9
    left, right = r["left"][on, 0], r["right"][on, 0]
    both = ~(left | right | lost)
    wall = r["wall"][on, 0].copy()
    if len(posts) and len(p):
        for x, y, foot, top in posts[wheelset.distance(posts[:, :2], d[:, :2]) < wheelset.WIDE]:
            k = int(np.argmin(np.hypot(*(p - (x, y)).T)))
            wall[k] |= np.hypot(*(p[k] - (x, y))) < wheelset.WIDE and foot < z[k] + wheelset.TALL and top > z[k] + wheelset.LOW
    dz = np.r_[0.0, np.abs(np.diff(z)) * (both[1:] & both[:-1])]
    with np.errstate(invalid="ignore"):
        bad = {"lost": lost, "left": left & ~lost, "right": right & ~lost, "hit": r["hit"][on, 0] & ~lost,
               "wall": wall & ~lost, "turn": (np.degrees(r["turn"][on, 0]) > TURN_DEG) & ~lost,
               "gauge": both & (np.abs(r["gauge"][on, 0] - gauge) > SPREAD), "step": (dz > STEP_UP) | ((r["edge"][on, 0] > EDGE) & both),
               "aside": both & (r["aside"][on, 0] > ASIDE),
               "tilt": both & (np.abs(r["tilt"][on, 0]) > TILT)}
    out["step_m"] = max(out["step_m"], float(dz.max(initial=0.0)))
    # (what two routes share counts once; a place one of them passes and the other does not is still a fault)
    cells = [(int(np.floor(x / 2)), int(np.floor(y / 2)), int(np.floor(h / 2))) for (x, y), h in zip(p, z)]

    def fresh(name, mask):
        have = seen.setdefault(name, set())
        new = np.array([c not in have for c in cells], bool) & mask
        have |= {c for c, m in zip(cells, mask) if m}
        return float(new.sum()) * wheelset.STEP
    out["track_m"] += fresh("track", np.ones(len(p), bool))
    out["missing_m"] += fresh("missing", bad["left"] | bad["right"])
    out["blocked_m"] += fresh("blocked", bad["hit"] | bad["wall"])
    out["lost_m"] += fresh("lost", lost)
    for kind, b in bad.items():
        i = np.flatnonzero(b)
        for run in np.split(i, np.flatnonzero(np.diff(i) * wheelset.STEP > GAP_M) + 1) if len(i) else ():
            m = p[run[len(run) // 2]]
            if any(np.hypot(*(m - o)) < GAP_M for o in told.setdefault(kind, [])):
                continue
            told[kind].append(m)
            la, lo_ = sc.latlon_of(*p[run[0]])
            out["faults"].append({"kind": kind, "what": WORDS[kind], "length_m": round(len(run) * wheelset.STEP, 1),
                                  "lat": round(la, 6), "lon": round(lo_, 6),
                                  "xyz": [round(float(v), 2) for v in (*p[run[0]], z[run[0]])]})


def check(sc, lines=None, near=None):
    """{"track_m", "missing_m", "blocked_m", "faults": [...]} of a wheelset down each line (default: the scene's routes)."""
    lines = lines if lines is not None else routes(sc)
    if near is not None:
        x, y = sc.world_of(near[0], near[1])
        lines = [r for r in lines if wheelset.distance(np.array([[x, y]]), r[0][:, :2])[0] < near[2]]
    out = {"routes": len(lines), "track_m": 0.0, "missing_m": 0.0, "blocked_m": 0.0, "lost_m": 0.0, "unjudged_m": 0.0, "step_m": 0.0,
           "faults": []}
    if not lines:
        return out
    shapes = {}
    for o in sc.objs:
        if o.id.startswith(("roads:", "skin:")) and o.what.startswith(NEAR):
            s = sc.cap.shape(o.blob)
            if not isinstance(s, str) and len(s.tris):
                shapes[(o.key, o.what)] = o
    parts = {}
    for key, what in shapes:
        parts.setdefault(key, set()).add(what)
    solid = {k: o for k, o in shapes.items() if drive.solid_part(k[1], parts[k[0]])}
    seen, told, posts = {}, {}, _posts(sc)
    for line, _key in lines:
        lo, hi = line[:, :2].min(0) - 5, line[:, :2].max(0) + 5
        d = _dense(line)
        set_ = _pieces_on(sc, d)
        P, T, n = [np.zeros((0, 3))], [np.zeros((0, 3), int)], 0
        for (key, what), o in solid.items():
            box = o.box(sc)
            if box is None or box[1][0] < lo[0] or box[0][0] > hi[0] or box[1][1] < lo[1] or box[0][1] > hi[1]:
                continue
            # (a panel between the rails is off for a train; a switch's rails are the route's)
            if what == "railcolX" or what.startswith("railcolS") and (key, what) not in set_:
                continue
            p, t = o.world(sc), sc.cap.shape(o.blob).tris
            P.append(p)
            T.append(t + n)
            n += len(p)
        w = World(sc, np.concatenate(P), np.concatenate(T))
        # (a line told reaches past the last tile that is here: there is nothing to judge)
        ok = drive._judged(sc, d[:, 0], d[:, 1])[0]
        k = np.flatnonzero(ok)
        out["unjudged_m"] += float(len(d) - len(k))
        for part in np.split(k, np.flatnonzero(np.diff(k) > 1) + 1) if len(k) else ():
            if len(part) >= 10:
                _ride(sc, w, d[part], out, seen, told, posts)
    out["faults"].sort(key=lambda f: -f["length_m"])
    for k in ("track_m", "missing_m", "blocked_m", "lost_m", "unjudged_m"):
        out[k] = round(out[k], 1)
    out["step_m"] = round(out["step_m"], 3)
    return out


def text(r):
    if not r["routes"]:
        return "no switch and no level crossing with solid rails here (capture with --setting expRailCollide=true)"
    if not r["track_m"]:
        return (f"{r['routes']} routes, and not one metre of them on ground and tiles that had come: nothing was judged "
                "(is this the same place?)")
    head = (f"{r['routes']} routes, {r['track_m']:.0f} m of track: a wheel has no rail on {r['missing_m']:.1f} m, something stands "
            f"in the way on {r['blocked_m']:.1f} m, off its route {r['lost_m']:.1f} m, "
            f"largest step up or down in {wheelset.STEP} m {r['step_m']:.3f} m; "
            f"{r['unjudged_m']:.0f} m of the routes lie past what had come")
    return "\n".join([head] + [f"  {f['length_m']:6.1f} m  {f['what']}  at {f['lat']}, {f['lon']}  {f['xyz']}" for f in r["faults"][:40]])
