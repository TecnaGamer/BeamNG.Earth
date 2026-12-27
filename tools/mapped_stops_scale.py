"""Programmatic scale check for the US mapped stop/give-way signs.

Samples US map cells (urban and rural), reads the real Overture roads and infrastructure through the same pipeline the
server uses (mapdata + roads.road_specs + secrossings-style infrastructure read), and compares what
furniture.junction_controls stands against an expected answer derived here from the map's own tags and the arms'
geometry - not from the implementation's own mapped-node helper, so a defect the two share cannot hide (expected_map;
the docs page has the rules, and every junction counts, two-arm ones included).

Reports, per area and in total: distinct mapped approaches, matched (true positives), missing mapped approaches (false
negatives), extra controls (a sign the map does not map and the class rule would not stand), of those wrong-approach
placements (a node's geometry holds the arm but its direction tag does not name it), signal overrides, precision and
recall. It exits non-zero on a missing mapped approach, an extra control or an area that could not be read.

Usage (from the clone root; needs network for a cold cache):
    ../.venv/bin/python tools/mapped_stops_scale.py [--areas N] [--cache DIR] [--json]
"""
import argparse
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

import dnp  # noqa: E402
import geodesy  # noqa: E402
import islands  # noqa: E402
import mapcells  # noqa: E402
import mapgeom  # noqa: E402
import mapdata  # noqa: E402
import netfetch  # noqa: E402
import roads  # noqa: E402
import furniture  # noqa: E402
import secrossings  # noqa: E402

# Sampled US areas (name, lat, lon, kind): urban cores and out-of-town rural, several states. Overture release as
# overture.effective() (the mod's pinned release); each cell is ~2.4 km, so a cell is an "area".
AREAS = [
    ("anaheim-hills-ca", 33.8745, -117.7656, "urban"),
    ("naperville-il", 41.7629, -88.1444, "urban"),
    ("portland-or", 45.5231, -122.6765, "urban"),
    ("baltimore-md", 39.2904, -76.6122, "urban"),
    ("austin-tx", 30.2672, -97.7431, "urban"),
    ("phoenix-az", 33.4484, -112.0740, "urban"),
    ("columbus-oh", 39.9612, -82.9988, "urban"),
    ("denver-co", 39.7392, -104.9903, "urban"),
    ("rural-iowa", 41.5100, -93.5000, "rural"),
    ("rural-kansas", 38.5000, -98.0000, "rural"),
    ("rural-montana", 46.5000, -112.0000, "rural"),
    ("rural-texas", 31.0000, -100.0000, "rural"),
    ("rural-georgia", 32.5000, -83.5000, "rural"),
    ("rural-oregon", 44.0000, -123.0000, "rural"),
    ("rural-maine", 44.5000, -69.5000, "rural"),
    ("rural-nebraska", 41.0000, -100.0000, "rural"),
    ("rural-ohio", 40.3000, -83.1000, "rural"),
    ("rural-pennsylvania", 40.9000, -77.6000, "rural"),
    ("rural-north-carolina", 35.6000, -78.6000, "rural"),
    ("rural-wisconsin", 43.4000, -89.4000, "rural"),
    ("suburban-texas", 30.0000, -97.9000, "urban"),
    ("suburban-florida", 28.5000, -81.4000, "urban"),
]

# the tag codes and the junction radius (secrossings.DIRECTION_CODE / STOP_CODE, JUNCTION_M); the
# literals keep this check runnable against a server that predates them, so it can fail on the base commit too
DIRECTION = getattr(secrossings, "DIRECTION_CODE", {"forward": 1, "backward": 2, "both": 3})
STOP = getattr(secrossings, "STOP_CODE", {"all": 1, "minor": 2, "major": 3})
JUNCTION_M = getattr(furniture, "MAPPED_JUNCTION_M", 2.0)
SIDE_M = getattr(furniture, "MAPPED_SIDE_M", 4.0)
MAJOR, MINOR = furniture.MAJOR, furniture.MINOR


def priority_nodes(frame, inf):
    """[(id, x, y, is_stop, direction, stop)] of the mapped stop and give-way nodes in an infrastructure layer, once
    each (by id): is_stop 1 at a stop / 0 at a give_way, and the node's own tags (secrossings.DIRECTION_CODE /
    STOP_CODE) - the map's answer this check derives from, independent of furniture._mapped_priority."""
    if inf is None or not len(inf):
        return []
    cls = np.asarray(inf.attrs.get("class")).astype(str)
    sub = inf.attrs.get("subtype")
    sub = np.asarray(sub).astype(str) if sub is not None else None
    tags = inf.attrs.get("tags")
    hit = np.isin(cls, ["stop", "give_way"])
    if sub is not None:
        hit &= sub == "transportation"
    seen, out = set(), []
    for i in np.flatnonzero(hit):
        fid = str(inf.ids[i])
        if fid in seen:
            continue
        seen.add(fid)
        a = inf.coord_off[inf.ring_off[inf.part_off[i]]]
        b = inf.coord_off[inf.ring_off[inf.part_off[i + 1]]]
        ll = inf.lonlat[a:b].mean(axis=0)
        e, n, _ = frame.geodetic_to_enu(ll[1], ll[0], 0.0)
        try:
            tag = json.loads(str(tags[i])) if tags is not None else {}
        except ValueError:
            tag = {}
        tag = tag if isinstance(tag, dict) else {}
        direction = DIRECTION.get(str(tag.get("direction", "")).strip().lower(), 0)
        stop = STOP.get(str(tag.get("stop", "")).strip().lower(), 0)
        out.append((fid, float(e), float(n), float(cls[i] == "stop"), direction, stop))
    return out


def roads_list_of(feats, frame):
    """[(fid, spec, centreline (k, 3) ENU, lon)] of a roads layer, as roads.build_tile assembles it (ground parts)."""
    specs = roads.road_specs(feats)
    out = []
    for i in range(len(feats)):
        sp = specs[i]
        if sp is None:
            continue
        fid = str(feats.ids[i])
        for ring in roads.quick_ground_parts(feats, i):
            if len(ring) < 2:
                continue
            e, n = mapgeom.enu_xy(feats, frame, ring)
            out.append((fid, sp, np.c_[e, n, np.zeros(len(e))], float(np.mean(ring[:, 0]))))
    return out


def _out(a):
    """Does traffic on arm a only leave the junction (the same rule as furniture._outbound, written here so this check
    shares no code with the implementation under test)?"""
    return bool(len(a) >= 5 and a[1].oneway and getattr(a[1], "dir", 0) and (a[1].dir > 0) == bool(a[4]))


def _along(a, p):
    """m the point p is along arm a from the junction and beside it, or None (furniture's own mapped-node box)."""
    v = np.asarray(p, np.float64)[:2] - np.asarray(a[3][:2], np.float64)
    along = float(dnp.matmul(v, a[2]))
    reach = min(furniture.MAPPED_ARM_M, a[5] / 2) if len(a) > 5 else furniture.MAPPED_ARM_M
    if along <= 0.0 or along > reach or abs(v[0] * a[2][1] - v[1] * a[2][0]) > min(a[1].width / 2 + 1.0, SIDE_M):
        return None
    return along


def _side(a, p):
    """m the point p lies to the side of arm a's centreline (its perpendicular distance; the tool's own, sharing no
    code with the implementation under test)."""
    v = np.asarray(p, np.float64)[:2] - np.asarray(a[3][:2], np.float64)
    return abs(float(v[0] * a[2][1] - v[1] * a[2][0]))


def _opposite(arms, a):
    best = None
    for b in arms:
        if b is a or _out(b):
            continue
        d = float(dnp.matmul(a[2], b[2]))
        if d < -0.9 and (best is None or d < best[0]):
            best = (d, b)
    return None if best is None else best[1]


SHORT_APPROACH_M = getattr(furniture, "SHORT_APPROACH_M", 15.0)


def _short_link_check(junctions):
    """The tool's own copy of #1756's short-link rule (the divided road's median, written here so this check shares no
    code with the implementation under test): an arm shorter than SHORT_APPROACH_M whose far junction (three or more
    arms) carries a higher-ranked MAJOR road is a short link, and a junction node's sign belongs at that junction, not
    here."""
    where = {}
    for arms in junctions.values():
        for a in arms:
            where[(a[0], a[4])] = arms
    def short_link(a):
        other = where.get((a[0], not a[4]))
        rank = furniture.priority_rank(a[1])
        return (other is not None and len(other) >= 3 and len(a) >= 6 and a[5] < SHORT_APPROACH_M
                and rank is not None and any(b[1].cls in MAJOR and furniture.priority_rank(b[1]) is not None
                                             and furniture.priority_rank(b[1]) > rank for b in other))
    return short_link


TOWARD_M = getattr(furniture, "MAPPED_TOWARD_M", 60.0)
TOWARD_TIE_M = getattr(furniture, "MAPPED_TOWARD_TIE_M", 1.0)


def _toward_rule(junctions):
    """The tool's own copy of the split-way rule (furniture._toward_check's, sharing no code with it): toward(arms) of a
    vertex of two arms is the one whose traffic drives through it to the nearest real junction along the road, or None
    when that cannot be told. A real junction has three street arms (driveways do not count; for a service road three
    arms with a street among them), within TOWARD_M; two of them as near (TOWARD_TIE_M), or roads that end sooner the
    other way, tell nothing."""
    at = {(a[0], bool(a[4])): arms for arms in junctions.values() for a in arms}
    street = MAJOR | MINOR | {"motorway"}

    def walk(arm, service):
        """(the junction's distance, or None; how far the road is known to have none)."""
        gone, came = 0.0, arm
        while len(came) > 5 and gone + float(came[5]) <= TOWARD_M:
            gone += float(came[5])
            here = at.get((came[0], not came[4]), ())
            streets = sum(b[1].cls in street for b in here)
            if len(here) >= 3 and (streets >= 3 or (service and streets)):
                return gone, gone
            ways = [b for b in here if (service or b[1].cls in street)
                    and not (b[0] == came[0] and bool(b[4]) != bool(came[4]))]
            if len(ways) != 1:
                return None, gone
            came = ways[0]
        return None, TOWARD_M

    def toward(arms):
        if len(arms) != 2:
            return None
        service = not any(a[1].cls in street for a in arms)
        ends = [walk(a, service) for a in arms]
        for i in (0, 1):
            if ends[i][0] is not None and ends[i][0] + TOWARD_TIE_M <= ends[1 - i][1]:
                return arms[1 - i]          # (its traffic drives on along arm i)
        return None
    return toward


def expected_map(arms, nodes, short_link=None, toward=None):
    """{id(arm): G_STOP | G_YIELD} the map's own nodes stand on this junction's arms, derived here from the tags and
    the arms' geometry (independent of furniture's mapped-node helper): a node within JUNCTION_M of the junction is
    the junction's own, its tags picking the arms (the direction tag forward / backward only, both ignored there) and
    none of them a short link (short_link: the divided road's median, #1756's rule), and at a vertex of two arms (a way
    split at the sign) without a direction tag only the traffic on its way to the junction (toward, #1790); a node farther out belongs to one
    arm, the one it is closest to sideways, its direction tag read as for a node on one arm (both: the arm and its
    collinear opposite)."""
    out, geom = {}, set()
    if not arms:
        return out, geom
    pts = np.asarray([np.asarray(a[3][:2], np.float64) for a in arms], np.float64)
    for _fid, x, y, is_stop, direction, stop in nodes:
        p = np.array([x, y])
        held = [(a, _along(a, p)) for a in arms]
        held = [(a, along) for a, along in held if along is not None]
        geom |= {id(a) for a, _ in held}
        near = bool(float(dnp.hypot(pts[:, 0] - x, pts[:, 1] - y).min()) <= JUNCTION_M)
        if near:
            incoming = [a for a in arms if not _out(a)]
            if not is_stop:
                picks = incoming
            elif stop == STOP["all"] or stop == 0:     # stop=all, or a stop with no stop tag: every incoming arm
                picks = incoming
            elif stop == STOP["major"]:
                picks = [a for a in incoming if a[1].cls in MAJOR]
            else:
                picks = [a for a in incoming if a[1].cls in MINOR]
            if direction == DIRECTION["forward"]:
                picks = [a for a in picks if not a[4]]
            elif direction == DIRECTION["backward"]:
                picks = [a for a in picks if a[4]]
            # direction == both is ignored at a junction node: the stop tag alone picks the arms
            if len(arms) == 2 and len(incoming) == 2 and direction == 0:
                to = toward(arms) if toward is not None else None
                picks = [a for a in picks if a is to]
            if short_link is not None:                 # not the short median link of a divided road
                picks = [a for a in picks if not short_link(a)]
        elif held:
            a = min(held, key=lambda t: _side(t[0], p))[0]     # the arm it is closest to sideways
            if direction == DIRECTION["forward"] and a[4]:
                continue
            if direction == DIRECTION["backward"] and not a[4]:
                continue
            picks = [a]
            if direction == DIRECTION["both"]:
                opp = _opposite(arms, a)
                if opp is not None:
                    picks.append(opp)
        else:
            continue
        for a in picks:
            if _out(a):
                continue
            what = furniture.G_STOP if is_stop else furniture.G_YIELD
            out[id(a)] = furniture.G_STOP if what == furniture.G_STOP or out.get(id(a)) == furniture.G_STOP \
                else furniture.G_YIELD
    return out, geom


def run_area(name, lat, lon, kind, md):
    """(report dict) of one area: the mapped nodes' arms (expected) against the implementation's answer."""
    k = mapcells.cell_of(lat, lon)
    cell = md.cell(k, ("roads", "infrastructure"))
    feats = cell.layers.get("roads")
    inf = cell.layers.get("infrastructure")
    frame = geodesy.EnuFrame(lat, lon, 0.0)
    roads_list = roads_list_of(feats, frame)
    nodes = priority_nodes(frame, inf)
    priority = None if not nodes else np.array([[x, y, s, d, st] for _i, x, y, s, d, st in nodes], np.float64)
    signals = furniture.mapped_signals(frame, [inf])
    junctions = furniture._arms(roads_list)
    link_ok = furniture._link_check(junctions, signals)
    short_link = _short_link_check(junctions)
    # the implementation's own short-link guard, when it has one (#1756): the actual call must go through the same
    # junction_controls the road tiles' props do, or the check would count the implementation's own median signs as
    # extras. A server without the guard (before #1756) takes no stop_link argument, so the call is made without it.
    impl_guard = getattr(furniture, "_stop_link_check", None)
    impl_guard = None if impl_guard is None else impl_guard(junctions)
    impl_toward = getattr(furniture, "_toward_check", None)     # (the split-way rule, #1790: likewise)
    more = {} if impl_toward is None else {"toward": impl_toward(junctions)}
    toward = _toward_rule(junctions)
    ring = islands.ring_fids(roads_list)

    def controls(arms, jkey, priority):
        if impl_guard is None:
            return furniture.junction_controls(arms, jkey, link_ok, ring, signals, "US", priority)
        return furniture.junction_controls(arms, jkey, link_ok, ring, signals, "US", priority, impl_guard, **more)

    tp = fn = fp = wrong = signal_wins = 0
    approaches = 0
    for jkey, arms in junctions.items():
        expected, geom = expected_map(arms, nodes, short_link, toward)
        on_ring = sum(1 for a in arms if a[0] in ring) >= 2
        if on_ring:
            continue                      # the ring rule stands first by design: a mapped sign does not override it
        admitted = len(arms) >= 3 and (sum(1 for a in arms if a[0] in ring) >= 2
                                       or furniture._controlled_here(arms, signals)
                                       or furniture.priority_stop_arms(arms, ring))
        if not expected and not admitted and len(arms) != 2:    # (a vertex of two arms: any sign there is an extra one)
            continue                      # the props' gate skips this junction: its class signs do not stand either
        base = controls(arms, jkey, None)
        actual = controls(arms, jkey, priority)
        actual_by = {id(a): w for a, w in actual}
        expect = dict(expected)
        if admitted:
            for a, w in base:
                expect.setdefault(id(a), w)
        signalled = furniture._is_signalled(arms, signals)
        for kk, w in expected.items():
            approaches += 1
            if actual_by.get(kk) == w:
                tp += 1
            elif signalled:
                signal_wins += 1          # a mapped signal beats the mapped stop (by design: no STOP added)
            else:
                fn += 1
        for kk in actual_by:
            if kk in expect:
                continue
            fp += 1
            if kk in geom:
                wrong += 1
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    return {"area": name, "kind": kind, "cell": [k.z, k.x, k.y], "roads": len(roads_list),
            "junctions": len(junctions), "mapped_nodes": len(nodes),
            "eligible": approaches, "tp": tp, "fn": fn, "fp": fp, "wrong_approach": wrong,
            "signal_wins": signal_wins, "precision": round(precision, 4), "recall": round(recall, 4)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="US mapped stop/give-way scale check")
    ap.add_argument("--areas", type=int, default=len(AREAS), help="how many sampled areas to run")
    ap.add_argument("--cache", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build",
                                                    "mapped-stops-scale-cache"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args(argv)
    fetcher = netfetch.Fetcher(offline=a.offline, stats_dir=os.path.join(a.cache, "netstats"))
    md = mapdata.MapData(a.cache, fetcher)
    rows = []
    try:
        for name, lat, lon, kind in AREAS[:a.areas]:
            t0 = time.perf_counter()
            try:
                row = run_area(name, lat, lon, kind, md)
            except Exception as e:              # (a cell that would not read: report it, do not fail the run)
                row = {"area": name, "kind": kind, "error": f"{type(e).__name__}: {e}"}
            row["seconds"] = round(time.perf_counter() - t0, 1)
            rows.append(row)
            if not a.json:
                print(f"{row['area']:22s} {row.get('kind',''):6s} nodes={row.get('mapped_nodes','-')} "
                      f"eligible={row.get('eligible','-')} tp={row.get('tp','-')} fn={row.get('fn','-')} "
                      f"fp={row.get('fp','-')} wrong={row.get('wrong_approach','-')} "
                      f"sig={row.get('signal_wins','-')} P={row.get('precision','-')} R={row.get('recall','-')} "
                      f"({row['seconds']}s)", flush=True)
    finally:
        md.close()
        fetcher.close()
    ok = [r for r in rows if "error" not in r]
    tot = {key: sum(r[key] for r in ok) for key in
           ("mapped_nodes", "eligible", "tp", "fn", "fp", "wrong_approach", "signal_wins")}
    tot["precision"] = round(tot["tp"] / (tot["tp"] + tot["fp"]), 4) if (tot["tp"] + tot["fp"]) else 1.0
    tot["recall"] = round(tot["tp"] / (tot["tp"] + tot["fn"]), 4) if (tot["tp"] + tot["fn"]) else 1.0
    tot["areas"] = len(ok)
    summary = {"areas": rows, "total": tot, "release": _release()}
    if a.json:
        print(json.dumps(summary, indent=1))
    else:
        print("TOTAL", json.dumps(tot), "release", summary["release"])
    if not ok or len(ok) < len(rows):
        print(f"FAIL: {len(rows) - len(ok)} of {len(rows)} areas could not be read", file=sys.stderr)
        return 1
    # a mapped approach the implementation missed, or a new control without a mapped node, fails the check
    if tot["fn"] or tot["fp"]:
        print(f"FAIL: {tot['fn']} mapped approaches not honored, {tot['fp']} new controls without a mapped node",
              file=sys.stderr)
        return 1
    return 0


def _release():
    try:
        import overture
        return overture.effective()
    except Exception:
        return None


if __name__ == "__main__":
    sys.exit(main())
