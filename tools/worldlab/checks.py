"""Look over a captured world for what usually goes wrong, and say where: files that never came, broken shapes, holes
and doubled ground, roads and trees off the ground, tiles that never loaded, downloads that failed.

Every finding is measured on what the server sent, placed as the mod places it (scene.py), and names a place, an object
and a `render` camera to look at it with. A finding is a place to look, not a verdict: the numbers behind each check are
constants below, and what a check leaves out is said in its text."""
import collections
import glob
import math
import os
import re

import numpy as np

import report
import scene as scenemod

ORDER = {"error": 0, "warning": 1, "info": 2}
HOLE_R_M = 1500.0           # the ground is sampled this far round the player ...
HOLE_STEP_M = 12.0          # ... on this grid
OPENING_M2 = 4.0            # of a tunnel's hole with nothing in it, before it is a finding
SEAM_M = 0.75               # a step of the ground at the terrain block's edge
ROAD_UNDER_M = 0.10         # a road surface this far under the ground is hidden by it
ROAD_OVER_M = 0.60          # ... and this far over it, with no deck there, floats
ROAD_SHARE = 0.02           # of a tile's surface before it is a finding
ITEM_M = 1.0                # a tree or a post this far off the ground
ITEM_SHARE = 0.02
ON_DECK_M = 1.0             # something this near a deck's surface stands on it (a kerb, a parapet's foot)
NEAR_M = 300.0              # "near the car"
GROUNDED = re.compile(r"^(bench|bin|hydrant|streetlight|pole|stop|giveway|speed\w*|signal|rrcross\w*|rrflash\w*)$")
LOG_LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")       # (an entry's first line; a traceback's others have no time)
FAILED_LOG = re.compile(r"(Traceback \(most recent call last\)|\bERROR\b|\bCRITICAL\b)")
POORER = re.compile(r"manifest: none for this run|no switch file|the source meanwhile|endpoint meanwhile|using the live list|"
                    r"not used \(this process|no runway grading|no border data reachable|built by other code")      # (the server's words)
CALLED_OFF = re.compile(r"\b(CancelledError|cancelled|Abandoned|abandoned)\b")      # work a teleport or the end made needless


def _where(scene, x, y):
    lat, lon = scene.latlon_of(x, y)
    return {"lat": round(lat, 6), "lon": round(lon, 6), "camera": f"orbit:80,200,40@{lat:.6f},{lon:.6f}"}


def finding(check, severity, title, count=None, examples=(), hint=""):
    out = {"check": check, "severity": severity, "title": title}
    if count is not None:
        out["count"] = int(count)
    if examples:
        out["examples"] = list(examples)
    if hint:
        out["hint"] = hint
    return out


def run(cap, t=None, only=None, whole=False):
    """All findings, the worst first, with eight examples each (whole: all there are)."""
    sc = scenemod.Scene(cap, t)
    out = []
    for fn in CHECKS:
        name = fn.__name__.replace("check_", "").replace("_", "-")
        if only and name not in only or sc.origin is None and fn not in WITHOUT_A_WORLD:
            continue
        out += fn(cap, sc) or []
    for f in out if not whole else ():
        if "examples" in f:                             # ("about" is for a comparison)
            f["examples"] = [{k: v for k, v in e.items() if k != "about"} if isinstance(e, dict) else e for e in f["examples"][:8]]
    return sorted(out, key=lambda f: ORDER[f["severity"]])


def names():
    return [fn.__name__.replace("check_", "").replace("_", "-") for fn in CHECKS]


def _progress(cap, sc):
    """The server's last count of what is done and wanted, up to the scene's time and for its origin; None: none yet
    (just after an origin move the last one is still the old origin's)."""
    return next((r["m"] for r in reversed(cap.records) if r["t"] <= sc.t and r["m"].get("type") == "load_progress"
                 and r["m"].get("anchorId") == sc.aid), None)


def _still_loading(cap, sc):
    """What the server still had to send at the scene's time, when that is before the capture's end; None: nothing, or
    it is the end."""
    if sc.t >= cap.end:
        return None
    p = _progress(cap, sc)
    if p is None:
        return "nothing counted yet"
    return {k: p[k] for k in ("ground", "roads", "trees", "far") if isinstance(p.get(k), list) and p[k][0] < p[k][1]} or None


def check_session(cap, sc):
    """Did the run end with the world loaded?"""
    m, out = cap.meta, []
    if m.get("error"):
        out.append(finding("session", "error", f"the session failed: {m['error']}", hint="server.log in the capture"))
    if sc.origin is None:
        return out + [finding("session", "error", "no anchor was ever committed: nothing can be placed")]
    if not m.get("settled") and not m.get("error"):
        p = m.get("progress") or next((r["m"] for r in reversed(cap.records) if r["m"].get("type") == "load_progress"), {})
        left = {k: p[k] for k in ("ground", "roads", "trees", "far") if isinstance(p.get(k), list) and p[k][0] < p[k][1]}
        why = f"done / wanted: {left}" if left else "all the server counts had come, but files still did" if p else \
            "the server had not said how much it wants"
        out.append(finding("session", "warning", f"the world had not finished loading when the capture ended ({why})",
                           hint="other findings may only be tiles still on their way; raise --timeout"))
    left = _still_loading(cap, sc)
    if left is not None:
        out.append(finding("session", "warning", f"at {sc.t:.1f} s the world was still loading (done / wanted: {left})",
                           hint="other findings may only be tiles still on their way; without --at-time it is the end that is checked"))
    if sc.swaps_waiting:
        out.append(finding("session", "warning", "a generation swap was begun and never ended: its tiles are not shown",
                           len(sc.swaps_waiting)))
    errs = [r for r in cap.records if str(r["m"].get("type", "")).endswith("_error")]
    if errs:
        out.append(finding("session", "error", "the server answered with errors", len(errs),
                           [{"message": r["m"]["type"], "error": str(r["m"].get("error"))[:200], "t": r["t"]} for r in errs]))
    return out


def check_data_sources(cap, sc):
    """Downloads that failed: what is missing in the world for want of data is not a bug of the code."""
    s = report.server(cap)
    bad = {h: v for h, v in (s.get("hosts") or {}).items() if v["failed"] and v["failed"] >= 0.2 * v["requests"]}
    out = []
    if bad:
        out.append(finding("data-sources", "warning", "map data hosts that failed: the world was built without what they serve",
                           len(bad), [{"host": h, "failed": v["failed"], "requests": v["requests"]} for h, v in
                                      sorted(bad.items(), key=lambda kv: -kv[1]["failed"])],
                           "a blocked host in a sandbox does this; do not read missing content as a code bug before ruling it out"))
    p = s.get("plans") or {}
    if p.get("short"):
        out.append(finding("data-sources", "warning", f"{p['short']} of {p['made']} road plans were made short of data "
                           "(a source had not answered): they are provisional and not kept", p["short"],
                           hint="tools/jobtrace_report.py CAPTURE/jobtrace names the fault sites"))
    return out


def trace(cap):
    """The records of the server's job trace, every process's."""
    return (r for p in sorted(glob.glob(os.path.join(glob.escape(cap.path), "jobtrace", "jt-*.jsonl"))) for r in report._lines(p))


def trace_lost(cap):
    """Why the job trace does not say everything (None: it does)."""
    n, lost, full = 0, 0, False
    for r in trace(cap):
        n += 1
        ev = r.get("ev")
        lost += int(r.get("n") or 0) if ev == "dropped" else int(r.get("trace_dropped") or 0) if ev == "mem" else 0
        full |= ev == "cap"
    return "there is none" if not n else "a process's file was full" if full else "lines were lost" if lost else None


def short_of_data(cap):
    """Findings: road plans and road tiles whose last build had not all it asked for."""
    plans, tiles = {}, {}
    for r in sorted((r for r in trace(cap) if r.get("ev") in ("plan", "roadgeo")), key=lambda r: r.get("t") or 0):
        if r["ev"] == "plan":
            plans[r.get("cell")] = bool(r.get("whole"))
        elif r.get("got"):
            tiles[r.get("gx"), r.get("gy")] = not r.get("short")
    out = []
    for what, got in (("road plans", plans), ("road tiles", tiles)):
        bad = [k for k, whole in got.items() if not whole]
        if bad:
            out.append(finding("pack", "error", f"{what} made short of data", len(bad), [{"key": str(k)} for k in bad]))
    return out


def check_pack(cap, sc):
    """A capture from a map data pack (capture --pack): was everything in it, and did nothing ask the network?"""
    p = cap.meta.get("pack")
    if not p:
        return []
    out, wanted, other, jobs = [], collections.Counter(), collections.Counter(), collections.Counter()
    for r in trace(cap):
        ev = r.get("ev")
        if ev == "netfault" and r.get("err") == "Offline":
            wanted[r.get("host")] += 1
        elif ev in ("net", "netfault"):
            other[r.get("host")] += 1
        elif ev in ("dispatch", "finish"):          # (not "queue": a job called off before its turn has no end)
            jobs[ev] += 1
    if not cap.meta.get("settled"):
        out.append(finding("pack", "error", f"the world did not settle ({cap.meta.get('error') or 'raise --timeout'})"))
    if lost := trace_lost(cap):
        out.append(finding("pack", "error", f"the server's job trace is not whole ({lost}): nobody knows whether anything was missing"))
    if wanted:
        out.append(finding("pack", "error", "downloads the server wanted: the pack does not hold them", sum(wanted.values()),
                           [{"host": h, "wanted": n} for h, n in wanted.most_common()],
                           "a setting the pack was not made with, or code that reads more: then make the pack again"))
    if other or p.get("asked_total"):
        out.append(finding("pack", "error", "requests that went out all the same (and were refused)", max(sum(other.values()), p.get("asked_total") or 0),
                           [{"host": h, "requests": n} for h, n in other.most_common()] + [{"request": q} for q in p.get("asked") or []],
                           "code that does not go by --offline"))
    if jobs["dispatch"] > jobs["finish"] and not (cap.meta.get("drive") or {}).get("seconds"):       # (a drive ends on the way)
        out.append(finding("pack", "error", "the server was still at work when the capture ended", jobs["dispatch"] - jobs["finish"]))
    if sc.missing:
        out.append(finding("pack", "error", "messages named files that did not exist", len(sc.missing)))
    out += short_of_data(cap)
    said = [ln.split(" INFO ", 1)[-1].split(" WARNING ", 1)[-1][:200] for ln in _log(cap) if POORER.search(ln)]
    if said:
        out.append(finding("pack", "error", "the server went on with a poorer source", len(said), [{"log": s} for s in dict.fromkeys(said)]))
    return out


def _log(cap):
    try:
        with open(os.path.join(cap.path, "server.log"), encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return []


def check_missing_files(cap, sc):
    if not sc.missing:
        return []
    ex = [{"message": i, "type": cap.records[i]["m"]["type"], "t": cap.records[i]["t"], "path": p} for i, p in sc.missing]
    return [finding("missing-files", "error", "messages named files that did not exist when they arrived (the game would draw nothing)",
                    len(sc.missing), ex)]


def check_left_out(cap, sc):
    """What was sent to be shown and this tool does not draw: nothing else here says anything about it."""
    other = collections.Counter(o.what for o in sc.objs if o.kind == "other")
    out = []
    if sc.left_out:
        out.append(finding("left-out", "info", "sent for the game to show, not drawn or checked by this tool", sum(sc.left_out.values()),
                           [{"what": w, "count": n} for w, n in sc.left_out.most_common()]))
    if other:
        out.append(finding("left-out", "warning", "parts of road tiles this tool does not know: drawn as \"other\", not checked",
                           sum(other.values()), [{"part": w, "count": n} for w, n in other.most_common()],
                           "name them in scene.py KIND_OF"))
    return out


def check_shapes(cap, sc):
    """Shapes the engine could not draw properly."""
    out, broken, bad, empty = [], [], [], []
    for o in sc.objs:
        s = cap.shape(o.blob)
        if isinstance(s, str):
            broken.append({"id": o.id, "error": s, "blob": o.blob})
        elif s.bad_index or s.bad_pos:
            bad.append({"id": o.id, "indices_past_the_end": s.bad_index, "non_finite_vertices": s.bad_pos})
        elif not len(s.tris):
            empty.append({"id": o.id})
    if broken:
        out.append(finding("shapes", "error", "shapes that cannot be decoded", len(broken), broken))
    if bad:
        out.append(finding("shapes", "error", "shapes with invalid vertices or triangles", len(bad), bad))
    if empty:
        out.append(finding("shapes", "info", "shapes with no triangles", len(empty), empty))
    plain = [o for o in sc.objs if o.kind == "ground" and not o.texture]
    if plain:
        out.append(finding("shapes", "warning", "ground tiles without a photo: drawn in the plain palette", len(plain),
                           [{"id": o.id, "level": o.level} for o in plain], "no imagery came for them (data-sources?)"))
    if sc.unplaced:
        out.append(finding("shapes", "warning", "tiles the mod cannot place", len(sc.unplaced),
                           [{"message": i, "why": w} for i, w in sc.unplaced]))
    return out


def _grid(sc):
    p = sc.pose or {}
    cx, cy = float(p.get("x") or 0), float(p.get("y") or 0)
    a = np.arange(-HOLE_R_M, HOLE_R_M + 1, HOLE_STEP_M) + 0.37     # (off the tiles' own lattices)
    x, y = np.meshgrid(cx + a, cy + a)
    ok = np.hypot(x - cx, y - cy) <= HOLE_R_M
    return x[ok], y[ok], cx, cy


def check_ground(cap, sc):
    """Holes in the drawn ground, ground tiles drawn twice, and a step at the terrain block's edge. The gap of one square
    round the block is always there (its outermost ring is holes) and is no finding."""
    out = []
    x, y, cx, cy = _grid(sc)
    b = sc.block
    if b is not None and b.holes is not None and b.src == sc.origin:
        i, j = np.floor((x - b.x0) / b.s).astype(int), np.floor((y - b.y0) / b.s).astype(int)
        known = (i >= 0) & (j >= 0) & (i < b.n) & (j < b.n)
        known[known] = b.holes[j[known], i[known]]      # (the ring's; the others are _openings')
        x, y = x[~known], y[~known]
    block_z = sc.block.height(x, y) if sc.block is not None and sc.block.src == sc.origin else np.full(len(x), np.nan)
    count, hit = np.zeros(len(x), int), {}
    for o in sc.objs:
        if o.kind != "ground":
            continue
        b = o.box(sc)
        if b is None:
            continue
        q = np.nonzero((x >= b[0][0]) & (x <= b[1][0]) & (y >= b[0][1]) & (y <= b[1][1]))[0]
        if len(q):
            z = scenemod.drop_heights(o.world(sc), cap.shape(o.blob).tris, x[q], y[q])
            q, z = q[np.isfinite(z)], z[np.isfinite(z)]
            count[q] += 1
            for i, h in zip(q, z):
                hit.setdefault(int(i), []).append((o.id, float(h)))
    hole = np.isnan(block_z) & (count == 0)
    if hole.any():
        d = np.hypot(x - cx, y - cy)
        k = np.nonzero(hole)[0][np.argsort(d[hole])]
        sev = "error" if cap.meta.get("settled") and _still_loading(cap, sc) is None else "warning"
        out.append(finding("ground", sev, f"no ground is drawn at {hole.sum()} of {len(x)} sampled points within {HOLE_R_M:.0f} m "
                           f"({100 * hole.mean():.1f} %, {HOLE_STEP_M:.0f} m grid)", hole.sum(),
                           [{**_where(sc, x[i], y[i]), "distance_m": round(float(d[i]))} for i in _spread(k, x, y, n=64)]))
    twice = np.nonzero((count > 1) & np.isnan(block_z))[0]
    if len(twice) > 0.002 * len(x):
        pairs = collections.Counter(tuple(sorted(o for o, _ in hit[int(i)])) for i in twice)
        first = {tuple(sorted(o for o, _ in hit[int(i)])): int(i) for i in twice[::-1]}
        out.append(finding("ground", "warning", f"two ground tiles drawn over each other at {len(twice)} sampled points: "
                           "they fight or hide each other",
                           len(pairs), [{**_where(sc, x[first[p]], y[first[p]]), "objects": list(p), "samples": n,
                                         "heights_m": [round(h, 2) for _, h in hit[first[p]]]} for p, n in pairs.most_common(8)]))
    return out + _openings(sc) + _block_edge(sc)


def _openings(sc):
    """The holes made in the terrain block for tunnels and underpasses, where nothing is to be seen in them."""
    b = sc.block
    if b is None or b.src != sc.origin or not len(b.opened[0]):
        return []
    j, i = b.opened
    x, y = b.x0 + (i + 0.5) * b.s, b.y0 + (j + 0.5) * b.s
    empty = np.ones(len(x), bool)
    for o in sc.objs:
        box = o.box(sc) if o.kind not in ("ground", "collision", "puddle", "wire") and empty.any() else None
        if box is None:
            continue
        q = np.nonzero(empty & (x >= box[0][0]) & (x <= box[1][0]) & (y >= box[0][1]) & (y <= box[1][1]))[0]
        if len(q):
            empty[q] = np.isnan(scenemod.drop_heights(o.world(sc), sc.cap.shape(o.blob).tris, x[q], y[q]))
    if empty.sum() * b.s ** 2 < OPENING_M2:
        return []
    k = np.nonzero(empty)[0]
    return [finding("ground", "warning", f"the ground is cut away for a tunnel or an underpass, and nothing is drawn in "
                    f"{len(k)} of the {len(x)} squares", len(k),
                    [_where(sc, x[n], y[n]) for n in _spread(k, x, y, 30.0)],
                    "one looks through the world there: is the tunnel's or the underpass's own shape missing?")]


def _spread(idx, x, y, apart=100.0, n=8):
    """Up to n of idx, at least `apart` m from each other, in order."""
    got = []
    for i in idx:
        if all(math.hypot(x[i] - x[j], y[i] - y[j]) >= apart for j in got):
            got.append(int(i))
            if len(got) == n:
                break
    return got


def _block_edge(sc):
    b = sc.block
    if b is None or b.z is None or b.src != sc.origin or sc.near_visual == "mesh":
        return []
    # Match Scene._cover's full footprint. Comparing ground three metres
    # away to a slope from six metres inland measured curvature on hills,
    # including inside a single continuous surface. South and west share
    # samples. North and east need just one final lattice interval.
    if b.n < 3:
        return []
    stride = max(1, round(8.0 / b.s))
    i = np.arange(stride, b.n - 1 - stride, stride)
    a = i * b.s
    x0, y0 = b.x0, b.y0
    x1, y1 = x0 + b.n * b.s, y0 + b.n * b.s
    off = min(.002, b.s * .01)
    ix = np.r_[x0 + a, x0 + a, np.full(len(a), x0 - off), np.full(len(a), x1 + off)]
    iy = np.r_[np.full(len(a), y0 - off), np.full(len(a), y1 + off), y0 + a, y0 + a]
    z = b.z
    edge = np.r_[z[0, i], 2 * z[-1, i] - z[-2, i], z[i, 0], 2 * z[i, -1] - z[i, -2]]
    step = sc.ground(ix, iy) - edge
    valid = np.isfinite(step)
    if b.holes is not None:
        h = b.holes
        valid &= ~np.r_[h[1, i], h[-2, i], h[i, 1], h[i, -2]]
    step, ix, iy = step[valid], ix[valid], iy[valid]
    bad = np.nonzero(np.abs(step) > SEAM_M)[0]
    if len(bad) <= 0.01 * len(step):
        return []
    bad = bad[np.argsort(-np.abs(step[bad]))]
    return [finding("ground", "warning", f"the ground steps by over {SEAM_M} m at the edge of the terrain block, at {len(bad)} of "
                    f"{len(step)} points along it", len(bad),
                    [{**_where(sc, ix[i], iy[i]), "step_m": round(float(step[i]), 2)} for i in _spread(bad, ix, iy)],
                    "the tiles beyond it are coarser than the block (still loading?), or made from other elevation data")]


def _decks(sc):
    return [o for o in sc.objs if o.kind in ("deck", "far bridge", "tunnel")]


def _supported(sc, x, y, z):
    """Which points stand on a deck's surface (within ON_DECK_M of it), or are inside a tunnel?"""
    ok = np.zeros(len(x), bool)
    for o in _decks(sc):
        b = o.box(sc)
        if b is None:
            continue
        q = np.nonzero((x >= b[0][0] - 1) & (x <= b[1][0] + 1) & (y >= b[0][1] - 1) & (y <= b[1][1] + 1))[0]
        if not len(q):
            continue
        w, tris = o.world(sc), sc.cap.shape(o.blob).tris
        if o.kind == "tunnel":
            low, high = (scenemod.drop_heights(w, tris, x[q], y[q], best) for best in ("min", "max"))
            ok[q] |= (z[q] >= low - ON_DECK_M) & (z[q] <= high + ON_DECK_M)
        else:
            ok[q] |= np.abs(scenemod.drop_heights(w, tris, x[q], y[q], z[q]) - z[q]) <= ON_DECK_M
    return ok


def check_roads(cap, sc):
    """Road surfaces against the ground under them (inside the terrain block, off the decks and tunnels)."""
    if sc.block is None or sc.block.z is None or sc.block.src != sc.origin:
        return []
    under, over = [], []
    for o in sc.objs:
        if o.kind not in ("road", "sidewalk"):
            continue
        s = cap.shape(o.blob)
        if isinstance(s, str) or not len(s.tris):
            continue
        w = o.world(sc)
        c = w[s.tris].mean(1)
        up = np.cross(w[s.tris[:, 1]] - w[s.tris[:, 0]], w[s.tris[:, 2]] - w[s.tris[:, 0]])
        area = np.linalg.norm(up, axis=1) / 2
        flat = up[:, 2] > 1.4 * area            # (its faces that look up, not the kerbs' sides or undersides)
        c, area = c[flat], area[flat]
        d = c[:, 2] - sc.block.height(c[:, 0], c[:, 1])
        ok = np.isfinite(d)
        c, d, area = c[ok], d[ok], area[ok]
        if not len(d) or area.sum() < 20:
            continue
        for list_, sel in ((under, d < -ROAD_UNDER_M), (over, d > ROAD_OVER_M)):
            if not sel.any() or area[sel].sum() < ROAD_SHARE * area.sum():
                continue
            k = np.nonzero(sel)[0]
            k = k[~_supported(sc, c[k, 0], c[k, 1], c[k, 2])]
            if not len(k) or area[k].sum() < ROAD_SHARE * area.sum():
                continue
            worst = k[np.argmax(np.abs(d[k]))]
            list_.append({**_where(sc, c[worst, 0], c[worst, 1]), "object": o.id, "worst_m": round(float(d[worst]), 2),
                          "area_m2": round(float(area[k].sum()), 1), "share": round(float(area[k].sum() / area.sum()), 3)})
    out = []
    for got, what in ((under, f"road surfaces over {ROAD_UNDER_M} m under the ground"),
                      (over, f"road surfaces over {ROAD_OVER_M} m above the ground with no deck there")):
        if got:
            got.sort(key=lambda e: -e["area_m2"])
            out.append(finding("roads", "warning", what, len(got), got,
                               "the skin was made for another version of the block, or an embankment is missing" if got is over else
                               "the ground rises over it (a bank along a walk's back, a coarser block), "
                               "or was graded after the skin was made"))
    return out


def check_items(cap, sc):
    """Trees and posts that stand in the air or in the ground (inside the terrain block, off the decks)."""
    if sc.block is None or sc.block.z is None or sc.block.src != sc.origin:
        return []
    out, stats, skipped = [], {}, collections.Counter()
    inside, trees = [], 0
    roofs = [o for o in sc.objs if o.kind == "building"]
    for r in sc.rows:
        names = [r.groups[g] if 0 <= g < len(r.groups) else "?" for g in r.group]
        keep = np.array([r.kind == "vegetation" or bool(GROUNDED.match(n)) for n in names], bool)
        skipped.update(n for n, k in zip(names, keep) if not k)
        if not keep.any():
            continue
        p = r.world(sc)[keep]
        k = np.nonzero(keep)[0]
        d = p[:, 2] - sc.block.height(p[:, 0], p[:, 1])
        ok = np.isfinite(d)
        far = ok & (np.abs(d) > ITEM_M)
        far[far] = ~_supported(sc, p[far, 0], p[far, 1], p[far, 2])
        for j in np.nonzero(ok)[0]:
            s = stats.setdefault((r.kind, names[k[j]]), [0, []])
            s[0] += 1
            if far[j]:
                s[1].append((abs(d[j]), d[j], p[j], r.id, int(k[j])))
        if r.kind == "vegetation" and ok.any():
            trees += int(ok.sum())
            for o in roofs:
                b = o.box(sc)
                q = np.nonzero(ok & (p[:, 0] > b[0][0]) & (p[:, 0] < b[1][0]) & (p[:, 1] > b[0][1]) & (p[:, 1] < b[1][1]))[0] if b else []
                if len(q):
                    top = scenemod.drop_heights(o.world(sc), cap.shape(o.blob).tris, p[q, 0], p[q, 1])
                    for j in np.nonzero(top > p[q, 2] + 2.5)[0]:
                        i = q[j]
                        inside.append({**_where(sc, p[i, 0], p[i, 1]), "row": int(k[i]), "object": r.id, "in": o.id,
                                       "group": names[k[i]], "roof_over_it_m": round(float(top[j] - p[i, 2]), 1)})
    bad = []
    for (kind, name), (n, off) in stats.items():
        if len(off) > max(2, ITEM_SHARE * n):
            a, d, p, oid, row = max(off, key=lambda e: e[0])
            bad.append({**_where(sc, p[0], p[1]), "group": name, "kind": kind, "off_the_ground": len(off), "of": n,
                        "worst_m": round(float(d), 2), "object": oid, "row": row})
    if bad:
        bad.sort(key=lambda e: -e["off_the_ground"])
        out.append(finding("items", "warning", f"trees or street furniture over {ITEM_M} m off the ground",
                           sum(b["off_the_ground"] for b in bad), bad, "rows sit at the height of the ground they were made on"))
    if len(inside) > 0.01 * max(trees, 1):
        out.append(finding("items", "info", f"trees that stand inside a building's walls or under its roof "
                           f"(of {trees} in the terrain block)",
                           len(inside), inside))
    if skipped:
        out.append(finding("items", "info", "street furniture whose height was not checked (it may hang, lie or stand on something)",
                           sum(skipped.values()), [{"groups": ", ".join(f"{g} {n}" for g, n in skipped.most_common())}],
                           "GROUNDED in checks.py has the groups that are"))
    return out


def check_near_detail(cap, sc):
    """Road geotiles near the car that never came, by the server's own count of what it wants (it sends a tile for every
    square, one without roads too, so a place with no road at all has them as well)."""
    import geotiles
    p = sc.pose or {}
    x, y = float(p.get("x") or 0), float(p.get("y") or 0)
    if not cap.meta.get("settled") or _still_loading(cap, sc) is not None:
        return []
    if not sc.road:
        last = _progress(cap, sc) or {}
        want = last["roads"][1] if isinstance(last.get("roads"), list) and len(last["roads"]) == 2 else None
        if want == 0:
            return [finding("near-detail", "warning", "the server wanted no road tiles here: no roads, buildings or street "
                            "furniture are in this world", hint="--roads off, or a place past the map's edge?")]
        return [finding("near-detail", "error", "no road tile is there" + (f", and the server wanted {want}" if want else "")
                        + ": no roads, buildings or street furniture", want)]
    lat, lon = sc.latlon_of(x, y)
    import geodesy
    f = geodesy.EnuFrame(*sc.origin)
    cx, cy = geotiles.tile_of(lat, lon)
    gone = []
    for j in range(-1, 2):
        for i in range(-1, 2):
            key = geotiles.key(cx + i, cy + j)
            r = sc.road.get(key)
            if r is None or not r["skin"]:
                q = geotiles.quad(f, cx + i, cy + j).mean(0)
                gone.append({**_where(sc, q[0], q[1]), "key": key, "missing": "all of it" if r is None else "its road surface"})
    return [finding("near-detail", "error" if any(g["key"] == geotiles.key(cx, cy) for g in gone) else "warning",
                    "road tiles around the car are missing though the world says it has loaded", len(gone), gone)] if gone else []


def check_resends(cap, sc):
    """Work done twice: tiles sent again with nothing new in them."""
    load, _ = report.loading(cap)
    out = []
    for what, v in load.items():
        a = v.get("sent_again")
        if a and a["unchanged"] >= max(5, 0.2 * v["tiles"]):
            out.append(finding("resends", "info", f"{what}: {a['unchanged']} tiles sent again with the same shapes "
                               "(the mod loads each again)",
                               a["unchanged"]))
    return out


def plain(s, paths=False):
    """A message without what differs from run to run: its numbers and ids, and (paths) the folders of its files."""
    if paths:
        s = re.sub(r"(?<![\w:/\\.])(?:[A-Za-z]:)?[/\\](?:[^\s'\":,;()<>/\\]+[/\\])+", "", s)
        s = re.sub(r"\b(wl-|worldlab-user-)\w+", r"\1#", s)
    s = re.sub(r"\b(?=[0-9a-f]*\d)(?=[0-9]*[a-f])[0-9a-f]{6,}\b", "#", s)
    return re.sub(r"[-+]?\d+(\.\d+)?(e[-+]?\d+)?", "#", s)


def check_log(cap, sc):
    """Errors and tracebacks in the server's log, and its commonest warnings."""
    try:
        with open(os.path.join(cap.path, "server.log"), encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []

    def shape(s):
        return plain(re.sub(r"^[\d\-:, ]+", "", s), paths=True)[:160]
    out, errs, off, warns = [], collections.OrderedDict(), collections.OrderedDict(), collections.Counter()
    reserve, stalled = [], []
    i = 0
    while i < len(lines):
        first, i = i, i + 1
        while i < len(lines) and not LOG_LINE.match(lines[i]) and "Traceback" not in lines[i]:
            i += 1
        if i < len(lines) and "Traceback" in lines[i] and FAILED_LOG.search(lines[first]) and "Traceback" not in lines[first]:
            i += 1              # (the traceback of the error just named: one entry)
            while i < len(lines) and not LOG_LINE.match(lines[i]):
                i += 1
        entry = lines[first:i]
        if FAILED_LOG.search(entry[0]):
            last = next((ln for ln in reversed(entry) if ln.strip() and not ln.startswith((" ", "\t"))), entry[0])
            said = [last] if "Traceback" in entry[0] or last is entry[0] else [entry[0], last]
            about, said = " | ".join(map(shape, said)), " | ".join([s[:160] for s in said[:-1]] + said[-1:])
            e = (off if CALLED_OFF.search(said) else errs).setdefault(about, {"line": first + 1, "text": said[:240], "times": 0, "about": about})
            e["times"] += 1
        elif " WARNING " in entry[0]:
            warns[shape(entry[0])] += 1
            # A single cache cutback can invalidate a whole offline comparison.
            # Count the road tracker's warning once, excluding its stack dumps.
            if " WARNING earthd.cache: cache: the disk has " in entry[0] and "under its reserve" in entry[0]:
                reserve.append({"line": first + 1, "text": entry[0][:200]})
            elif " WARNING earthd.roads: " in entry[0] and ": not ready after " in entry[0]:
                stalled.append({"line": first + 1, "text": entry[0][:160]})
    if reserve:
        out.append(finding("log", "warning", "low disk space triggered a cache cutback", len(reserve), reserve,
                           "restore the original inputs with enough free space before comparing repeat drives"))
    if stalled:
        out.append(finding("log", "warning", "road tiles exceeded the server's wait threshold", len(stalled),
                           stalled, "check the corresponding worker traces and map availability in server.log"))
    if errs:
        out.append(finding("log", "error", "errors in server.log", sum(e["times"] for e in errs.values()), errs.values()))
    if off:
        out.append(finding("log", "info", "work called off (a teleport, the end of the run) that server.log has as errors",
                           sum(e["times"] for e in off.values()), off.values()))
    if warns:
        out.append(finding("log", "info", "the commonest warnings in server.log", sum(warns.values()),
                           [{"times": n, "text": w} for w, n in warns.most_common(8)]))
    return out


CHECKS = [check_session, check_pack, check_data_sources, check_missing_files, check_left_out, check_shapes, check_ground, check_roads,
          check_items, check_near_detail, check_resends, check_log]
WITHOUT_A_WORLD = (check_session, check_pack, check_data_sources, check_missing_files, check_log)


def text(found):
    L = []
    for f in found:
        L.append(f"[{f['severity']}] {f['check']}: {f['title']}" + (f"  (x{f['count']})" if "count" in f else ""))
        for e in f.get("examples", [])[:4]:
            L.append("    " + "  ".join(f"{k}={v}" for k, v in e.items()))
        if f.get("hint"):
            L.append(f"    -> {f['hint']}")
    return "\n".join(L) if L else "nothing found"
