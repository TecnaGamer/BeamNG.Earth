"""How a captured world loaded: when each part came and how near the car was, what it weighs, what the server spent its
time on, which downloads failed. Numbers from the recording only: a server's work and the wire, not game frames."""
import collections
import glob
import json
import math
import os
import re

import numpy as np

import scene as scenemod

GROUPS = {"roads_tile": "road tiles", "roads_skin": "road surfaces", "veg_tile": "vegetation", "bldfar_tile": "far buildings",
          "bldpack_tile": "building packs", "bldsky_tile": "skyline", "bldhz_tile": "horizon towers",
          "brfar_tile": "far bridges", "far_tile": "ground tiles", "turbines_tile": "wind turbines"}
MOST_CHANGED = 40           # compare's list of changed objects
# (how the loading went; far tiles are compared as they are drawn: their files name the session's materials)
NOT_THE_WORLD = {"hello", "status", "load_progress", "anchor_progress", "far_tile", "far_retex", "far_swap"}
SESSION_KEYS = {"skinReceipt", "slots", "slotSerial", "material", "swap", "sid", "id", "requestId", "path"}
RINGS_M = (0, 150, 300, 1000)


def _pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(math.ceil(p * len(v))) - 1)] if v else None


def _r(v, n=2):
    return None if v is None else round(float(v), n)


class Track:
    """Where the car was at each moment, in the frame of the first anchor."""

    def __init__(self, cap):
        import geodesy
        self.t, ll = [], []
        for r in cap.records:
            if r["d"] == "out" and r["m"]["type"] == "pose":
                self.t.append(r["t"])
                ll.append((r["m"]["lat"], r["m"]["lon"]))
        first = ll[0] if ll else (cap.meta["lat"], cap.meta["lon"])
        self.frame = geodesy.EnuFrame(*first)
        a = np.asarray(ll or [first], np.float64)
        e, n, _ = self.frame.geodetic_to_enu(a[:, 0], a[:, 1], 0.0)
        self.xy = np.c_[e, n]

    def at(self, t):
        i = max(0, int(np.searchsorted(self.t, t, "right")) - 1) if self.t else 0
        return self.xy[i]

    def distance(self, key, t):
        """m from the car at time t to a geotile's square (None: not a geotile)."""
        import geotiles
        k = scenemod.parse_key(key)
        if not k:
            return None
        return float(geotiles.quad_dist(geotiles.quad(self.frame, k[1], k[2], k[0]), *self.at(t)))


def weights(cap, scene):
    """Per kind on screen at the scene's time: objects, triangles, vertices, draw materials, MB on disk; and the
    heaviest objects."""
    kinds, heavy = {}, []
    for o in scene.objs:
        s = cap.shape(o.blob)
        if isinstance(s, str):
            continue
        size = cap.size(o.blob) + (cap.size(o.texture) if o.texture else 0)
        k = kinds.setdefault(o.kind, {"objects": 0, "triangles": 0, "vertices": 0, "materials": 0, "mb": 0.0})
        k["objects"] += 1
        k["triangles"] += len(s.tris)
        k["vertices"] += len(s.pos)
        k["materials"] += len(np.unique(s.tri_mat))
        k["mb"] += size / 1e6
        heavy.append((len(s.tris), o.id, round(size / 1e6, 2)))
    for r in scene.rows:
        k = kinds.setdefault(r.kind, {"objects": 0, "items": 0})
        k["objects"] += 1
        k["items"] = k.get("items", 0) + len(r.pos)
    for k in kinds.values():
        if "mb" in k:
            k["mb"] = round(k["mb"], 2)
    heavy.sort(reverse=True)
    return dict(sorted(kinds.items())), [{"id": i, "triangles": n, "mb": mb} for n, i, mb in heavy[:12]]


def loading(cap):
    """Per kind of tile: how many, when, how near; and the tiles sent again."""
    track, first, times, passed = Track(cap), {}, collections.defaultdict(list), collections.defaultdict(int)
    content = collections.defaultdict(list)
    for r in cap.records:
        m = r["m"]
        g = GROUPS.get(m.get("type"))
        if r["d"] != "in" or g is None:
            continue
        ident = (m["type"], m["key"])
        times[ident].append(r["t"])
        f = r.get("f") or {}
        content[ident].append(json.dumps(_named(m, f, cap.json_of(r)), sort_keys=True))
        if ident not in first:
            d = track.distance(m["key"], r["t"])
            first[ident] = (r["t"], d)
            if d is not None and g == "road tiles" and d <= 0:
                passed["under"] += 1
    out = {}
    for typ, g in GROUPS.items():
        got = [v for k, v in first.items() if k[0] == typ]
        if not got:
            continue
        ts = [t for t, _ in got]
        row = {"tiles": len(got), "first_s": _r(min(ts)), "median_s": _r(_pct(ts, 0.5)), "last_s": _r(max(ts))}
        rings = {}
        for a in RINGS_M:
            inside = [t for t, d in got if d is not None and d <= a]
            if inside:
                rings[str(a)] = _r(max(inside))
        if rings:
            row["complete_within_m"] = rings
        again = [k for k in times if k[0] == typ and len(times[k]) > 1]
        if again:
            same = sum(1 for k in again for a, b in zip(content[k], content[k][1:]) if a == b)
            row["sent_again"] = {"tiles": len(again), "messages": sum(len(times[k]) - 1 for k in again), "unchanged": same}
        out[g] = row
    return out, track


def _named(m, files, data=None):
    """What a tile message shows: its data and its files' contents, without the names a session gives them (paths, slots,
    the pooled materials, the message's own numbers)."""
    def plain(v):
        if isinstance(v, str):
            return "file" if v in files else v
        if isinstance(v, dict):
            return {k: plain(x) for k, x in v.items() if k not in SESSION_KEYS}
        return [plain(x) for x in v] if isinstance(v, list) else v
    return [plain({k: v for k, v in m.items() if k != "data"}), plain(data),
            sorted(v or "" for v in files.values() if not str(v).endswith(".json"))]


def _motion_samples(samples, drive):
    start, seconds = drive.get("started_s"), drive.get("seconds")
    if samples and start is not None and seconds:
        end = start + seconds
        a, b = (min(samples, key=lambda s: abs(s["t"] - t)) for t in (start, end))
        if abs(a["t"] - start) <= 1.5 and abs(b["t"] - end) <= 1.5 and a["t"] < b["t"]:
            return a, b


def _motion_cpu(usage, drive):
    # CPU is sampled even on systems without /proc/PID/io.
    pair = _motion_samples([s for s in usage if "cpu_s" in s], drive)
    if pair:
        a, b = pair
        if b["cpu_s"] >= a["cpu_s"]:
            return dict(from_s=a["t"], to_s=b["t"], cpu_s=_r(b["cpu_s"] - a["cpu_s"]))


def write_counts(usage, drive):
    """Cumulative Linux counters and approximate deltas over the actual motion
    interval. A missing boundary sample or backwards counter is not a zero."""
    keys = ("write_bytes", "cancelled_write_bytes", "syscw", "wchar")
    valid = [s for s in usage if all(k in s for k in keys)]
    if not valid:
        return {}
    last = valid[-1]
    stats = {"time_s": last["t"], **{k: last[k] for k in keys}}
    pair = _motion_samples(valid, drive)
    if pair:
        a, b = pair
        if all(b[k] >= a[k] for k in keys):
            stats["drive"] = {"from_s": a["t"], "to_s": b["t"], **{k: b[k] - a[k] for k in keys}}
            if "cpu_s" in a and "cpu_s" in b and b["cpu_s"] >= a["cpu_s"]:
                stats["drive"]["cpu_s"] = _r(b["cpu_s"] - a["cpu_s"])
    return stats


def _coverage_gaps(path):
    """Logged misses can include retries. An archive miss may have a working fallback."""
    pattern = re.compile(r"(?:DemUnavailable.*?DEM tile |offline elevation input )(\d{1,2})/(\d{1,8})/(\d{1,8})(?=:|$)")
    outside = re.compile(r"cip 14/\d+/\d+: Unavailable: (14)/(\d{1,5})/(\d{1,5}): outside the build's coverage")
    missing = collections.Counter()
    uncovered = collections.Counter()
    try:
        with open(os.path.join(path, "server.log"), encoding="utf-8", errors="replace") as f:
            for line in f:
                if "outside the build's coverage" in line:
                    match, counts = outside.search(line), uncovered
                else:
                    match, counts = pattern.search(line), missing
                if match:
                    z, x, y = map(int, match.groups())
                    if z <= 24 and max(x, y) < (1 << z):
                        counts[f"{z}/{x}/{y}"] += 1
    except OSError:
        pass
    return dict(missing.most_common()), dict(uncovered.most_common())


def missing_elevation(path):
    return _coverage_gaps(path)[0]


def server(cap):
    """The server's side: CPU, memory, its jobs by kind, waits and downloads (usage.jsonl, jobtrace/)."""
    out = {}
    missing, uncovered = _coverage_gaps(cap.path)
    if uncovered:
        out["outside_cip"] = uncovered
    if missing:
        out["missing_elevation"] = missing
    usage = _lines(os.path.join(cap.path, "usage.jsonl"))
    if usage:
        drive = cap.meta.get("drive", {})
        motion = _motion_cpu(usage, drive)
        if motion:
            out["motion"] = motion
        writes = write_counts(usage, drive)
        if writes:
            out["writes"] = writes
        out["cpu_s"] = usage[-1]["cpu_s"]
        out["mean_cores"] = _r(usage[-1]["cpu_s"] / max(usage[-1]["t"], 1e-6))
        shared = [u["pss_mb"] for u in usage if u.get("pss_mb")]        # (memory the processes share counted once)
        out["peak_mb"] = max(shared or [u["rss_mb"] for u in usage])
        out["peak_processes"] = max(u["procs"] for u in usage)
    jobs, waits, hosts, plans, slow = collections.defaultdict(list), collections.Counter(), {}, [], []
    for p in sorted(glob.glob(os.path.join(glob.escape(cap.path), "jobtrace", "jt-*.jsonl"))):
        for r in _lines(p):
            ev = r.get("ev")
            if ev == "job":
                wall = float(r.get("wall") or 0)
                jobs[r.get("kind")].append((wall, float(r.get("cpu") or 0), float(r.get("plan_wait") or 0), r.get("outcome")))
                slow.append((wall, r.get("kind"), r.get("key"), float(r.get("cpu") or 0), float(r.get("plan_wait") or 0)))
            elif ev == "wait":
                waits[r.get("kind")] += float(r.get("s") or 0)
            elif ev == "net":
                h = hosts.setdefault(r.get("host"), {"requests": 0, "failed": 0, "s": 0.0, "mb": 0.0})
                h["requests"] += 1
                h["failed"] += not r.get("ok")
                h["s"] += float(r.get("s") or 0)
                h["mb"] += float(r.get("bytes") or 0) / 1e6
            elif ev == "plan":
                plans.append(r)
    if jobs:
        out["jobs"] = {str(k): {"n": len(v), "median_s": _r(_pct([x[0] for x in v], 0.5)), "p95_s": _r(_pct([x[0] for x in v], 0.95)),
                                "wall_s": _r(sum(x[0] for x in v), 1), "cpu_s": _r(sum(x[1] for x in v), 1),
                                "waiting_for_plans_s": _r(sum(x[2] for x in v), 1), "not_ok": sum(x[3] != "ok" for x in v)}
                       for k, v in sorted(jobs.items(), key=lambda kv: -sum(x[0] for x in kv[1])) if k != "getpid"}
        slow.sort(key=lambda x: -x[0])
        out["slowest"] = [{"kind": k, "key": key, "wall_s": _r(w), "cpu_s": _r(c), "waiting_for_plans_s": _r(pw)}
                          for w, k, key, c, pw in slow[:8]]
    if waits:
        out["waits_s"] = {k: _r(v, 1) for k, v in waits.most_common(8)}
    if hosts:
        out["hosts"] = {k: {"requests": v["requests"], "failed": v["failed"], "s": _r(v["s"], 1), "mb": _r(v["mb"], 2)}
                        for k, v in sorted(hosts.items(), key=lambda kv: -kv[1]["s"])}
    if plans:
        out["plans"] = {"made": len(plans), "short": sum(not p.get("whole") for p in plans),
                        "slowest_s": _r(max(float(p.get("wall") or 0) for p in plans))}
        cells = set()
        for plan in plans:
            if not plan.get("whole") and isinstance(plan.get("cell"), str):
                cell = plan["cell"].replace("_", "/")
                if re.fullmatch(r"14/\d{1,5}/\d{1,5}", cell) and max(map(int, cell.split("/")[1:])) < 1 << 14:
                    cells.add(cell)
        if cells:
            out["plans"]["provisional_cells"] = sorted(cells)
        built = [p for p in plans if p.get("mine")]
        if built and all(p.get("cpu") is not None for p in built):
            out["plans"]["builder_cpu_s"] = _r(sum(float(p["cpu"]) for p in built))
            out["plans"]["built"] = len(built)
    return out


def _lines(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:          # (a killed writer's last line)
                    pass
    except OSError:
        pass
    return out


def build(cap):
    sc = scenemod.Scene(cap)
    kinds, heavy = weights(cap, sc)
    load, track = loading(cap)
    m = cap.meta
    anchor = next((r["t"] for r in cap.records if r["m"].get("type") == "anchor_ready"), None)
    out = {"capture": cap.path, "place": [m["lat"], m["lon"]], "settled": m.get("settled"), "error": m.get("error"),
           "seconds": m.get("seconds", cap.end), "server_commit": (m.get("server") or {}).get("commit", "")[:12],
           "env": m.get("env"), "settings": m.get("settings"), "graphics": m.get("graphics"),
           "experimental": m.get("experimental"), "switches": m.get("switches"), "map_release": m.get("map_release"), "milestones_s": {"anchor": _r(anchor), "graded_ground": m.get("graded_s"),
                                                 "far_field_done": m.get("far_done_s")},
           "loading": load, "on_screen": kinds, "heaviest": heavy, "server": server(cap)}
    drive = m.get("drive") or {}
    if drive.get("seconds"):
        late = []
        moving = len(track.xy) > 1 and float(np.abs(np.diff(track.xy, axis=0)).sum()) > 1.0
        seen = set()
        for r in cap.records:
            if r["m"].get("type") == "roads_tile" and r["m"]["key"] not in seen and moving:
                seen.add(r["m"]["key"])
                d = track.distance(r["m"]["key"], r["t"])
                if d is not None and float(np.hypot(*(track.at(r["t"]) - track.xy[0]))) > 1.0:
                    late.append(d)
        out["drive"] = {**drive, "road_tiles_while_driving": len(late), "arrived_under_the_car": sum(d <= 0 for d in late),
                        "median_lead_m": _r(_pct(late, 0.5), 0)}
    return out


def text(r):
    """The report as short plain text."""
    L = [f"{r['place'][0]}, {r['place'][1]}  server {r['server_commit']}  "
         f"{'settled' if r['settled'] else 'NOT SETTLED'} after {r['seconds']} s" + (f"  ({r['error']})" if r["error"] else "")]
    if r.get("graphics"):
        g = r["graphics"]
        L.append(f"view {'the horizon' if not g['viewM'] else str(round(g['viewM'] / 1000)) + ' km'}; settings changed: "
                 + (", ".join(f"{k}={v}" for k, v in (r["settings"] or {}).items()) or "none") + "; switches on: "
                 + (", ".join(r["experimental"] or []) or "none")
                 + (f"; map data: Overture {r['map_release']}" if r.get("map_release") else ""))
    L.append("milestones (s): " + "  ".join(f"{k} {v if v is not None else '-'}" for k, v in r["milestones_s"].items()))
    L += ["", f"{'loading':<16}{'tiles':>6}{'first':>8}{'median':>8}{'last':>8}   all in within 0 / 150 / 300 / 1000 m; sent again"]
    for k, v in r["loading"].items():
        rings = v.get("complete_within_m") or {}
        again = v.get("sent_again")
        L.append(f"{k:<16}{v['tiles']:>6}{v['first_s']:>8}{v['median_s']:>8}{v['last_s']:>8}   "
                 + " / ".join(str(rings.get(str(a), "-")) for a in RINGS_M)
                 + (f"; {again['messages']} ({again['unchanged']} unchanged)" if again else ""))
    L += ["", f"{'on screen':<16}{'objects':>8}{'triangles':>11}{'materials':>11}{'MB':>8}"]
    for k, v in r["on_screen"].items():
        L.append(f"{k:<16}{v['objects']:>8}" + (f"{v['items']:>11} items" if "items" in v else
                                                f"{v['triangles']:>11}{v['materials']:>11}{v['mb']:>8}"))
    L += ["", "heaviest: " + ", ".join(f"{h['id']} {h['triangles']} tris" for h in r["heaviest"][:5])]
    s = r["server"]
    if s.get("cpu_s") is not None:
        L += ["", f"server: {s['cpu_s']} CPU s ({s['mean_cores']} cores on average), peak {s['peak_mb']} MB in "
                  f"{s['peak_processes']} processes" + (f"; road plans {s['plans']['made']}, short of data {s['plans']['short']}"
                                                        if s.get("plans") else "")]
    if "writes" in s:
        w = s["writes"]
        for scope, counts in (("server", w), ("while driving", w.get("drive"))):
            if counts:
                L.append(f"writes {scope}  {counts['write_bytes'] / 1e6:.2f} MB charged, "
                         f"{counts['cancelled_write_bytes'] / 1e6:.2f} MB cancelled, {counts['syscw']} write calls")
    if s.get("motion"):
        L.append(f"server CPU while driving  {s['motion']['cpu_s']} s")
    if s.get("missing_elevation"):
        missing = s["missing_elevation"]
        L.append(f"missing elevation: {len(missing)} tiles (log mentions including retries): "
                 + ", ".join(f"{k} ({n})" for k, n in list(missing.items())[:10]))
    if s.get("outside_cip"):
        L.append(f"Cells outside CIP coverage ({len(s['outside_cip'])})  " + ", ".join(list(s["outside_cip"])[:10]))
    provisional = s.get("plans", {}).get("provisional_cells")
    if provisional:
        L.append("Provisional road cells  " + ", ".join(provisional[:10]))
    if s.get("jobs"):
        L.append(f"{'job':<22}{'n':>5}{'median':>8}{'p95':>8}{'wall s':>9}{'cpu s':>8}{'plan wait':>10}")
        for k, v in list(s["jobs"].items())[:10]:
            L.append(f"{k:<22}{v['n']:>5}{v['median_s']:>8}{v['p95_s']:>8}{v['wall_s']:>9}{v['cpu_s']:>8}{v['waiting_for_plans_s']:>10}")
    if s.get("waits_s"):
        L.append("waits (s, all threads): " + ", ".join(f"{k} {v}" for k, v in s["waits_s"].items()))
    if s.get("hosts"):
        L.append("downloads: " + ", ".join(f"{k} {v['requests']}" + (f" ({v['failed']} failed)" if v["failed"] else "")
                                           + f" {v['s']} s" for k, v in list(s["hosts"].items())[:10]))
    if r.get("drive"):
        d = r["drive"]
        L.append(f"drive: {d['seconds']} s at {d['speed']} m/s: {d['road_tiles_while_driving']} road tiles came on the way, "
                 f"{d['arrived_under_the_car']} of them only once the car was in them, median lead {d['median_lead_m']} m")
    return "\n".join(L)


# --- two captures ---------------------------------------------------------------------------------------------------------
def objects(scene):
    """{id: (blob, triangles, box)} of what is on screen, and {id: items} of the placed rows."""
    objs = {}
    for o in scene.objs:
        s = scene.cap.shape(o.blob)
        if not isinstance(s, str):
            objs[o.id] = (o, s, o.box(scene))
    return objs, {r.id: r for r in scene.rows}


def material_delta(a, b):
    """Match material names, since a block's local palette can change order.
    Holes and invalid IDs have no ground to compare."""
    x, y = a.ground, b.ground
    if (x is None or y is None or x.shape != y.shape or not a.materials or not b.materials
            or x.dtype != np.uint8 or y.dtype != np.uint8):
        return None
    # Histogram of the pairs of local byte IDs. Do not expand names per sample.
    counts = np.bincount((x.astype(np.uint16) * 256 + y).ravel(), minlength=65536).reshape(256, 256)
    total = changed = 0
    for i, j in zip(*np.nonzero(counts)):
        if i >= len(a.materials) or j >= len(b.materials) or scenemod.TER_HOLE in (i, j):
            continue
        n = int(counts[i, j])
        total += n
        if a.materials[i] != b.materials[j]:
            changed += n
    return {"compared": total, "changed": changed}


def compare(a, b, scenes=None):
    """What differs on screen between two captures of one place (their ends): objects by id, moved or changed, and in
    what (_differs); placed items; the ground's height and holes; load times; the settings they were made with. Shapes
    are compared by what they draw, not their files' bytes. scenes: the two at their ends, where they are at hand."""
    sa, sb = scenes or (scenemod.Scene(a), scenemod.Scene(b))
    (oa, ra), (ob, rb) = objects(sa), objects(sb)
    kinds = collections.defaultdict(lambda: {"only_a": 0, "only_b": 0, "changed": 0, "same": 0, "triangles_a": 0, "triangles_b": 0,
                                             "changed_in": collections.Counter()})
    changed = []
    for i in sorted(set(oa) | set(ob)):
        o = (ob.get(i) or oa.get(i))[0]
        k = kinds[o.kind]
        if i in oa:
            k["triangles_a"] += len(oa[i][1].tris)
        if i in ob:
            k["triangles_b"] += len(ob[i][1].tris)
        if i not in ob:
            k["only_a"] += 1
        elif i not in oa:
            k["only_b"] += 1
        elif not (what := _differs(a, oa[i], b, ob[i])):
            k["same"] += 1
        else:
            k["changed"] += 1
            k["changed_in"].update(what)
            box = oa[i][2]
            c = (box[0] + box[1]) / 2
            la, lo = sa.latlon_of(c[0], c[1])
            changed.append({"id": i, "in": what, "triangles": [len(oa[i][1].tris), len(ob[i][1].tris)], "lat": round(la, 6), "lon": round(lo, 6),
                            "max_move_m": _r(np.abs(np.array(oa[i][2]) - np.array(ob[i][2])).max(), 3)
                            if sa.origin == sb.origin else None})
    rows = {}
    for i in sorted(set(ra) | set(rb)):
        x, y = ra.get(i), rb.get(i)
        k = rows.setdefault((x or y).kind, {"items_a": 0, "items_b": 0, "tiles_changed": 0})
        k["items_a"] += len(x.pos) if x else 0
        k["items_b"] += len(y.pos) if y else 0
        k["tiles_changed"] += x is None or y is None or not _same_rows(x, y)
    out = {"a": a.path, "b": b.path, "objects": {k: dict(v) for k, v in sorted(kinds.items())}, "items": rows,
           "changed_total": len(changed),        # (the list below: the MOST_CHANGED with the most triangles changed)
           "changed": sorted(changed, key=lambda c: -abs(c["triangles"][1] - c["triangles"][0]))[:MOST_CHANGED]}
    za, zb = (s.block.z if s.block is not None else None for s in (sa, sb))
    if za is not None and zb is not None and za.shape == zb.shape and (sa.block.cx, sa.block.cy) == (sb.block.cx, sb.block.cy) \
            and sa.block.src == sb.block.src:
        d = zb - za
        j, i = np.unravel_index(np.argmax(np.abs(d)), d.shape)
        la, lo = sa.latlon_of(sa.block.x0 + i * sa.block.s, sa.block.y0 + j * sa.block.s)
        out["terrain"] = {"changed_samples": int((np.abs(d) > 1e-6).sum()), "max_m": _r(d[j, i], 3), "at": [round(la, 6), round(lo, 6)],
                          "mean_abs_m": _r(np.abs(d).mean(), 4)}
        ha, hb = (set(zip(*(v.tolist() for v in s.block.opened))) for s in (sa, sb))
        out["terrain"]["changed_holes"] = len(ha ^ hb)
        if sa.block.s == sb.block.s:
            materials = material_delta(sa.block, sb.block)
            if materials is not None:
                out["terrain"]["materials"] = materials
    out["unsettled"] = [n for n, c in (("a", a), ("b", b)) if not c.meta.get("settled")]
    out["settings"], out["experimental"] = ([c.meta.get(k) for c in (a, b)] for k in ("settings", "experimental"))
    out["map_release"] = [c.meta.get("map_release") for c in (a, b)]
    out["made_with"] = {k: [a.meta.get(k), b.meta.get(k)] for k in ("settings", "switches", "map_release", "graphics", "extra", "offline", "rebuild")
                        if a.meta.get(k) != b.meta.get(k)}
    days = [str(c.meta.get("started") or "")[:10] for c in (a, b)]
    out["other_days"] = days if all(days) and days[0] != days[1] and not (_steady(a) and _steady(b)) else None
    la_, lb_ = loading(a)[0], loading(b)[0]
    out["last_s"] = {k: [la_.get(k, {}).get("last_s"), lb_.get(k, {}).get("last_s")] for k in GROUPS.values()
                     if k in la_ or k in lb_}
    servers = [server(a), server(b)]
    if all("cpu_s" in s for s in servers):
        out["server_cpu_s"] = [s["cpu_s"] for s in servers]
    out["performance"] = [
        {"duration_s": cap.meta.get("seconds"),
         "drive": {k: cap.meta.get("drive", {}).get(k) for k in ("heading", "speed", "seconds")},
         "tiles": {k: row["tiles"] for k, row in loaded.items()},
         **{k: s[k] for k in ("writes", "motion", "plans", "outside_cip") if k in s}}
        for cap, s, loaded in zip((a, b), servers, (la_, lb_))]
    return out


def differences(a, b):
    """What is not the same in the worlds two captures ended with, in words ([]: nothing). Times, the messages' order and
    what was sent twice do not count."""
    d = compare(a, b)
    out = [f"{n} {k} objects" for k, v in d["objects"].items() if (n := v["changed"] + v["only_a"] + v["only_b"])]
    out += [f"{v['tiles_changed']} tiles of {k} items" for k, v in d["items"].items() if v["tiles_changed"]]
    t = d.get("terrain")
    if t is None:
        out.append("the terrain block")
    elif t["changed_samples"] or t["changed_holes"]:
        out.append(f"{t['changed_samples']} heights and {t['changed_holes']} holes of the terrain block")
    if t and t.get("materials", {}).get("changed"):
        out.append(f"{t['materials']['changed']} ground materials")
    # and the last message of every kind and tile, with its files: the ground's photo and paint, water, the road graph, deck
    # spans, turbines, whatever else a later server sends
    la, lb = ({(r["m"].get("type"), str(r["m"].get("key"))): r for r in c.records if r["d"] == "in"} for c in (a, b))
    other = collections.Counter(k[0] for k in set(la) | set(lb) if k[0] not in NOT_THE_WORLD and _content(a, la.get(k)) != _content(b, lb.get(k)))
    return out + [f"{n} {k} message{'s' * (n > 1)}" for k, n in sorted(other.items(), key=str)]


def _content(cap, r):
    return r and _named(r["m"], r.get("f") or {}, cap.json_of(r))


def _steady(cap):
    """Does nothing in it go by the date or the weather: a fixed season (the setting, or --season, which wins), and in
    the server's environment no real winter (a preset is fixed) and no wet roads?"""
    import experimental
    m = cap.meta
    if m.get("switches") is None:           # (an older capture does not say)
        return False
    season = (m.get("settings") or {}).get("seasonDate", "real")
    words = [w for t in m.get("extra") or [] for w in t.split("=", 1)]
    for k, v in zip(words, words[1:]):
        if k == "--season" and v != "auto":
            season = v
    winter = experimental.env_value(m["switches"], "expWinter") \
        and m["switches"].get("BNE_WINTER", "").strip().lower() not in ("light", "heavy", "ice")
    return season != "real" and not winter and not experimental.env_value(m["switches"], "expWetRoads")


def _differs(a, x, b, y):
    """In what an object of capture a differs from its fellow in b: any of "place", "shape", "materials", "texture
    coordinates", "colours", "photo"."""
    (oa, sa, _), (ob, sb, _) = x, y
    out = [] if np.array_equal(oa.pos, ob.pos) and oa.pivot == ob.pivot and oa.dz == ob.dz else ["place"]
    if oa.blob != ob.blob:
        if not (np.array_equal(sa.pos, sb.pos) and np.array_equal(sa.tris, sb.tris)):
            out.append("shape")
        if _materials(sa) != _materials(sb) or not np.array_equal(sa.tri_mat, sb.tri_mat):
            out.append("materials")
        out += [w for w, p, q in (("texture coordinates", sa.uv, sb.uv), ("colours", sa.colors, sb.colors))
                if (p is None) != (q is None) or p is not None and not np.array_equal(p, q)]
    return out + (["photo"] if oa.texture != ob.texture else [])


def _same_rows(x, y):
    if len(x.pos) != len(y.pos) or x.more.shape != y.more.shape:
        return False
    names = [[r.groups[g] if 0 <= g < len(r.groups) else None for g in r.group] for r in (x, y)]
    return names[0] == names[1] and all(np.array_equal(getattr(x, k), getattr(y, k)) for k in ("pos", "yaw", "height", "more"))


def _materials(s):
    return ["far" if m.startswith("bngEarthFar") else m for m in s.materials]


def _performance_text(pair):
    """Only display measurements that exist. Keep missing values distinct from a measured zero."""
    a, b = pair
    if a["drive"] != b["drive"]:
        yield "WARNING: drive heading, speed or duration differs"
    for label, path, unit in (
            ("capture length", ("duration_s",), "s"),
            ("gross server writes", ("writes", "write_bytes"), "MB"),
            ("writes while driving", ("writes", "drive", "write_bytes"), "MB"),
            ("CPU while driving", ("motion", "cpu_s"), "s"),
            ("road plan builder CPU", ("plans", "builder_cpu_s"), "s"),
            ("provisional road plans", ("plans", "short"), "")):
        values = []
        for record in pair:
            for key in path:
                record = record.get(key, {})
            value = record if isinstance(record, (float, int)) else None
            values.append("n/a" if value is None else f"{value / 1e6:.2f}" if unit == "MB" else str(value))
        if values != ["n/a", "n/a"]:
            yield f"{label}  {values[0]} -> {values[1]} {unit}".rstrip()
    for kind in ("road surfaces", "ground tiles", "far buildings"):
        if any(kind in x["tiles"] for x in pair):
            yield f"distinct {kind}  {a['tiles'].get(kind, 0)} -> {b['tiles'].get(kind, 0)}"


def compare_text(d):
    L = [f"{n}: {d[n]}  settings changed: {', '.join(f'{x}={v}' for x, v in (d['settings'][k] or {}).items()) or 'none'}; switches on: "
         + (", ".join(d["experimental"][k] or []) or "none") for k, n in enumerate("ab")]
    if d["unsettled"]:
        L.append(f"WARNING: {' and '.join(d['unsettled'])} had not finished loading: a difference may only be tiles still on their way")
    if d["other_days"]:
        L.append(f"WARNING: made on different days ({' / '.join(d['other_days'])}) and not both steady (--steady): the season, snow and "
                 "wet roads go by the date and the weather, so a difference may only be that")
    if d["map_release"][0] or d["map_release"][1]:
        L.append("map data: " + (f"Overture {d['map_release'][0]}" if d["map_release"][0] == d["map_release"][1] else
                                 f"Overture {d['map_release'][0] or 'not said'} / {d['map_release'][1] or 'not said'}"))
    L += ["",
         f"{'on screen':<16}{'same':>6}{'changed':>9}{'only a':>8}{'only b':>8}{'triangles a':>13}{'b':>10}"]
    for k, v in d["objects"].items():
        L.append(f"{k:<16}{v['same']:>6}{v['changed']:>9}{v['only_a']:>8}{v['only_b']:>8}{v['triangles_a']:>13}{v['triangles_b']:>10}"
                 + (f"   changed in {', '.join(f'{w} {n}' for w, n in v['changed_in'].items())}" if v["changed_in"] else ""))
    for k, v in d["items"].items():
        L.append(f"{k:<16}{v['tiles_changed']:>15} tiles changed; items {v['items_a']} -> {v['items_b']}")
    if d.get("terrain"):
        t = d["terrain"]
        L.append(f"terrain block: {t['changed_samples']} samples changed, the most {t['max_m']} m at {t['at'][0]}, {t['at'][1]}; "
                 f"{t['changed_holes']} squares opened or closed")
        if "materials" in t:
            m = t["materials"]
            L.append(f"ground materials: {m['changed']} changed of {m['compared']} comparable samples")
    for k, (x, y) in d["made_with"].items():
        if isinstance(x, dict) and isinstance(y, dict):
            x, y = ({n: v for n, v in p.items() if q.get(n) != v} for p, q in ((x, y), (y, x)))
        L.append(f"not made alike, {k}: {x} / {y}")
    L.append("last tile (s): " + ", ".join(f"{k} {v[0]} -> {v[1]}" for k, v in d["last_s"].items()))
    if d.get("server_cpu_s"):
        L.append(f"server CPU: {d['server_cpu_s'][0]} -> {d['server_cpu_s'][1]} s (one run each: not a benchmark)")
    if d.get("performance"):
        L.extend(_performance_text(d["performance"]))
    if d["changed_total"] > 12:
        L.append(f"{d['changed_total']} objects changed, the 12 with the most triangles changed:")
    for c in d["changed"][:12]:
        L.append(f"  {c['id']} ({', '.join(c['in'])}): {c['triangles'][0]} -> {c['triangles'][1]} triangles at {c['lat']}, {c['lon']}")
    return "\n".join(L)
