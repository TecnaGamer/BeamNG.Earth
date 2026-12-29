"""The road faults of two captures of one place (drive.py's), one against the other: which are new, worse, better, fixed or
the same.

A fault of the one is looked for in the other at its own place: on the same lane, for the same vehicle, at the same height,
within MATCH_M along it, of the same kind and as large. Nearness alone is not enough: a bank across the lane next to an old
kerb is a new fault. A floor that is missing is compared metre by metre, for each wheel. Where the other capture did not
drive (no road there, its tile not loaded, no floor), nothing is said to be new or fixed.

Which way drive.py goes down a road hangs on the names of the graph's nodes and on where side roads join, and a drop from the
one side is a ledge from the other. So where the two graphs are not the same, both are driven both ways, and a lane is only
held against lanes that run its way."""
import bisect
import collections
import math
import re

import numpy as np

import checks
import drive

MATCH_M = 8.0               # along the lane: a fault this near can be the same one
LANE_M = 2.0                # across it: a lane further off is another one,
BESIDE_M = 0.75             # and so is one this much further off than the nearest
TURN = math.cos(math.radians(45))       # a lane that runs in another direction than this is another road's
EDGE = 4                    # samples: at its very end a lane says little of what is there
SPOT_M = 4.0                # a long fault is looked at in pieces of this length
GAP_M = 1.0                 # a lane's samples further apart than this are two faults
SAME = 0.1                  # a size is another one if it differs by this share of it and by more than its least below
SIZES = {                   # {kind: (what the size is called, the least difference that counts)}
    "hole": ("missing_m", 2.0), "drop": ("drop_m", 0.25), "blocked": ("height_m", 0.25), "low": ("height_m", 0.1),
    "item": ("height_m", 0.5), "step": ("step_m", 0.05), "scrape": ("into_m", 0.05), "grade": ("slope", 0.05),
    "lean": ("slope", 0.05), "crest": ("g", 0.25), "graph": ("off_m", 0.5)}
REACH = {"crest": drive.LIFT_M, "scrape": 5.0, "grade": 5.0}        # m of road each way that a kind is told from (else 1)
NO_ROAD, NOT_LOADED, NOT_BUILT, NO_FLOOR, DRIVEN = range(5)
WHY = {NO_ROAD: "no road for it there, at this height", NO_FLOOR: "no floor there", NOT_BUILT: "the tunnel was not built there",
       NOT_LOADED: "not judged there (tile not loaded, or outside the block or --near)"}
STATES = ("new", "worse", "only_b", "only_a", "better", "fixed", "same")
SAYS = {"new": "new in b", "worse": "worse in b", "only_b": "in b, where a did not drive", "only_a": "in a, where b did not drive",
        "better": "better in b", "fixed": "fixed in b", "same": "the same"}
MOST = 12                   # places of each state in the text


def thing(on):
    """What stands in the way, whichever tile it is of and whether its own shape or its collision mesh was hit."""
    return re.sub(r"(?i)(col)?\d*$", "", str(on).rpartition(":")[2])


def _what(e):
    return e["thing"] if e["kind"] in ("blocked", "low") else ""


class Side:
    """What one capture's vehicles met, by place. first: the other one, in whose world the places are given."""

    def __init__(self, sc, graph, vehicles, near, both, first=None):
        import geodesy
        self.sc, self.first, self.lanes = sc, first, collections.defaultdict(list)      # {(vehicle, square): [(lane, first sample, end)]}
        self.frame = geodesy.EnuFrame(*sc.origin)
        runs, self.drove, self.notes = drive.drives(sc, graph, vehicles, near, both)
        for r in runs:
            judged = {id(ln) for ln in r.lanes}
            for ln in r.every:
                ln["blind"] = self._blind(ln) if both and id(ln) in judged else np.zeros(len(ln["x"]), bool)
                self._lane(r.v.name, ln, id(ln) in judged)
            self._faults([e for e in r.events if not e["lane"]["blind"][e["i"]]])
            r.events = None
        self.faults = [e for r in runs for ln in r.lanes for e in ln["faults"]]

    def _world(self, sc, x, y, z, back=False):
        """Points of this capture's world in the first one's (back: the other way)."""
        import geodesy
        if self.first is None or sc.origin == self.first.sc.origin:
            return x, y, z
        own, its = geodesy.EnuFrame(*sc.origin), self.first.frame
        own, its = (its, own) if back else (own, its)
        known = np.isfinite(z)
        x, y, up = its.geodetic_to_enu(*own.enu_to_geodetic(x, y, np.where(known, z, 0.0)))
        return x, y, np.where(known, up, np.nan)

    @staticmethod
    def _blind(ln):
        """Where a lane that begins inside a tunnel has not found its floor yet. Whether that is missing or the tunnel was not
        built (then the hill is over it) is told from outside, by the lane that comes the other way."""
        out, none = np.zeros(len(ln["x"]), bool), ln["ok"] & ln["bore"] & ~np.isfinite(ln["mid"])
        for a, b in drive._runs(none):
            if (a == 0 or not ln["ok"][a - 1]) and b < len(out) and ln["ok"][b]:
                out[a:b] = True
        return out

    def _lane(self, vehicle, ln, judged):
        n = len(ln["x"])
        ln["gone"], ln["gap"], ln["faults"] = np.zeros(n, int), np.zeros(n), []     # wheels without a floor; how long that goes on, m
        if judged:
            known = np.isfinite(ln["mid"])
            for z in ln["z"]:
                for a, b in drive._runs(~np.isfinite(z) & ln["ok"] & ~ln["hill"] & ~ln["blind"]):
                    if (b - a) * drive.DS >= drive.HOLE_M:
                        ln["gone"][a:b] += 1
            for a, b in drive._runs(ln["gone"] > 0):
                ln["gap"][a:b] = (b - a) * drive.DS
            state = np.where(~ln["ok"] | ln["blind"], NOT_LOADED, np.where(ln["hill"], NOT_BUILT, np.where(known, DRIVEN, NO_FLOOR)))
            z = np.where(known, ln["mid"], ln["graph_z"])
        else:
            state, z = np.full(n, NOT_LOADED), ln["graph_z"]
        ln["state"] = np.where(ln["fits"], state, NO_ROAD)
        sure = np.nonzero(np.isfinite(z))[0]
        ln["sure"] = np.isfinite(z)
        if len(sure):                           # (a tunnel's missing floor: about as high as what is left of it beside)
            z = np.interp(np.arange(n), sure, z[sure])
        ln["road_z"] = self._world(self.sc, ln["x"], ln["y"], ln["graph_z"])[2]
        ln["at"] = x, y, z = self._world(self.sc, ln["x"], ln["y"], z)
        cx, cy = (np.floor(q / MATCH_M).astype(int) for q in (x, y))
        cut = np.r_[0, np.nonzero(np.diff(cx) | np.diff(cy))[0] + 1, n]
        for a, b in zip(cut[:-1], cut[1:]):
            self.lanes[vehicle, int(cx[a]), int(cy[a])].append((ln, a, b))

    @staticmethod
    def _faults(events):
        """Gives each lane its faults, by sample: of one kind and thing the gravest at each; a missing floor is one, however
        often it was told, with where it begins and ends as "run"."""
        worst = {}
        for e in events:
            ln, i = e["lane"], e["i"]
            e = {**e, "size": e["value"], "thing": thing(e.get("on", "")), "run": None}
            if e["kind"] in drive.ERRORS:
                if ln["gone"][i]:
                    a = i
                    while a > 0 and ln["gone"][a - 1]:
                        a -= 1
                    if e["kind"] == "hole" or i - a <= 2:       # (a drop or a ledge at its beginning)
                        e["run"] = a, a + int(ln["gap"][a] / drive.DS)
            if e["kind"] == "hole" and e["run"]:
                e["size"] = float(ln["gap"][e["run"][0]])
            if "long" in e:                                     # (a road that is only drawn)
                e["size"] = max(e["size"], e["long"])
            key = id(ln), e["kind"], _what(e), e["run"] if e["kind"] == "hole" and e["run"] else i, _grave(e)
            if key not in worst or graver(e["kind"], e["size"], worst[key]["size"]):
                worst[key] = e
        for e in worst.values():
            x, y, _ = e["lane"]["at"]
            e["at"] = float(x[e["i"]]), float(y[e["i"]])
            e["lane"]["faults"].append(e)
        for ln in {id(e["lane"]): e["lane"] for e in worst.values()}.values():
            ln["faults"].sort(key=lambda e: e["i"])

    def look(self, ln, i, vehicle):
        """[(lane, sample)] of this capture beside sample i of a lane of the other's, those that run the same way."""
        x, y, z = (float(q[i]) for q in ln["at"])
        tx, ty, got = float(ln["tx"][i]), float(ln["ty"][i]), {}
        cx, cy = int(x // MATCH_M), int(y // MATCH_M)
        for dx in {int((x + d) // MATCH_M) for d in (-3, 3)} | {cx}:
            for dy in {int((y + d) // MATCH_M) for d in (-3, 3)} | {cy}:
                for other, a, b in self.lanes.get((vehicle, dx, dy), ()):
                    ox, oy, oz = (q[a:b] for q in other["at"])
                    along, across = np.abs((ox - x) * tx + (oy - y) * ty), np.abs((oy - y) * tx - (ox - x) * ty)
                    on = (along <= 1.0) & (across <= LANE_M) & (other["tx"][a:b] * tx + other["ty"][a:b] * ty >= TURN)
                    if not on.any():
                        continue
                    # (as high as the wheels are or as the graph is: one can be put right, the other not be there)
                    level = (np.abs(oz - z) <= drive.LOST_M) | (np.abs(other["road_z"][a:b] - ln["road_z"][i]) <= drive.LOST_M)
                    on = np.nonzero(on & (level | ~(other["sure"][a:b] & ln["sure"][i])))[0]
                    if len(on):
                        k = on[np.argmin(along[on])]
                        if id(other) not in got or along[k] < got[id(other)][0]:
                            got[id(other)] = float(along[k]), float(across[k]), bool(level[k]), other, a + int(k)
        hits, inside = list(got.values()), EDGE <= i < len(ln["x"]) - EDGE
        for good in (lambda g: g[2],                                        # (else its height is only a guess)
                     lambda g: EDGE <= g[4] < len(g[3]["x"]) - EDGE or not inside):     # (else it ends before what is there)
            hits = [g for g in hits if good(g)] or hits
        least = min((g[1] for g in hits), default=0.0)
        return [(g[3], g[4]) for g in hits if g[1] <= least + BESIDE_M]

    def state(self, places, e):
        """Was the place of the other capture's fault e, which look() found here, driven here? (NO_ROAD ... DRIVEN)"""
        best, r = NO_ROAD, int(REACH.get(e["kind"], 1.0) / drive.DS)
        for ln, k in places:
            s = int(ln["state"][k])
            if s == DRIVEN and (ln["state"][max(k - r, 0):k + r + 1] == NOT_LOADED).any():      # (its edge: not known to be sound)
                s = NOT_LOADED
            best = max(best, s)
        if best == NO_ROAD and not places:
            x, y, _ = self._world(self.sc, *(np.array([q]) for q in (*e["at"], 0.0)), back=True)
            if not drive._judged(self.sc, x, y)[0][0]:
                return NOT_LOADED
        return best

    def around(self, places):
        """This capture's faults on those lanes, within MATCH_M along them."""
        r = MATCH_M / drive.DS
        for ln, k in places:
            fs = ln["faults"]
            for f in fs[bisect.bisect_left(fs, k - r, key=lambda e: e["i"]):]:
                if f["i"] > k + r:
                    break
                yield f

    def floor(self, e):
        """Of the floor missing under fault e of the other capture, m: (missing under more wheels than here, missing here
        too, how long it is here; None: nobody drove here)."""
        more, both, longest = 0, 0, None
        for j in range(*e["run"]):
            known = [(ln, k) for ln, k in self.look(e["lane"], j, e["vehicle"]) if ln["state"][k] >= NO_FLOOR]
            if known:
                as_bad = [(ln, k) for ln, k in known if ln["gone"][k] >= e["lane"]["gone"][j]]
                longest = max([longest or 0.0] + [float(ln["gap"][k]) for ln, k in known])
                more, both = more + (not as_bad), both + bool(as_bad)
        return more * drive.DS, both * drive.DS, longest


def graver(kind, x, y):
    return x < y if kind == "low" else x > y


def alike(kind, x, y):
    return abs(x - y) <= max(SIZES[kind][1], SAME * max(abs(x), abs(y)))


def spots(faults):
    """The worst of every SPOT_M of a lane, for each kind and thing in the way (on a major road and on a minor one)."""
    groups = collections.defaultdict(list)
    for e in faults:
        groups[id(e["lane"]), e["kind"], _what(e), _grave(e)].append(e)
    for (_, kind, _, _), es in groups.items():
        first = 0
        for k in range(1, len(es) + 1):
            if k == len(es) or (es[k]["i"] - es[k - 1]["i"]) * drive.DS > GAP_M or (es[k]["i"] - es[first]["i"]) * drive.DS >= SPOT_M:
                piece = es[first:k]
                size = (min if kind == "low" else max)(e["size"] for e in piece)
                most = [e for e in piece if e["size"] == size]
                yield most[len(most) // 2]
                yield from (e for e in piece if e["run"] and e is not most[len(most) // 2])
                first = k


def judge(e, other):
    """What became of fault e, in the eyes of the capture that has it: ("same", "more": graver than in the other; "none": the
    other has no such fault; or why the other cannot say), and more to tell."""
    kind = e["kind"]
    places = other.look(e["lane"], e["i"], e["vehicle"])
    near, had = list(other.around(places)), {}
    for o in near:
        k = o["kind"]
        if k not in had or graver(k, o["size"], had[k]):
            had[k] = o["size"]
    worst = (min if kind == "low" else max)((o["size"] for o in near if o["kind"] == kind and (
        o["thing"] == e["thing"] or kind not in ("blocked", "low") or alike(kind, o["size"], e["size"]))), default=None)
    told = {"other": worst, "had": had}
    if e["run"]:
        more, both, here = other.floor(e)
        length = (e["run"][1] - e["run"][0]) * drive.DS
        told["missing"] = length, here
        if kind == "hole":
            told["other"] = here or worst
        if kind == "hole" and more and not both and worst is not None and not alike(kind, e["size"], worst):
            return "none", told                                 # (a short one near a long one)
        if more > max(SIZES["hole"][1], SAME * length):
            return ("more" if both or worst is not None else "none"), told
        if both and (kind == "hole" or worst is None):
            return "same", told
    if worst is not None:
        return ("more" if graver(kind, e["size"], worst) and not alike(kind, e["size"], worst) else "same"), told
    state = other.state(places, e)
    if state == NO_FLOOR and kind == "graph":
        return "same", told
    return ("none" if state == DRIVEN else WHY[state]), told


def _grave(e):
    return e["kind"] in drive.ERRORS and e["drivability"] >= drive.MAJOR


def compare(a, b, vehicles=("car", "truck"), near=None):
    """{"vehicles": {"a": what each drove, "b"}, "notes", "counts": {state: {"error", "warning"}}, "faults": {state: [place]}}
    of two captures. "only_b" and "only_a": the other did not drive there, so nobody knows if it is new or fixed."""
    worlds = []
    for name, cap in (("a", a), ("b", b)):
        try:
            worlds.append(drive.world(cap))
        except SystemExit as e:
            raise SystemExit(f"{name}: {e}") from None
    (sa, ga), (sb, gb) = worlds
    both = sa.origin != sb.origin or any(ga[k] != gb[k] for k in ("nodes", "edges"))
    a = Side(sa, ga, vehicles, near, both)
    b = Side(sb, gb, vehicles, near, both, a)
    found = {s: collections.defaultdict(list) for s in STATES}
    for mine, other, names in ((b, a, {"none": "new", "more": "worse", "same": "same"}), (a, b, {"none": "fixed", "more": "better"})):
        for e in spots(mine.faults):
            what, told = judge(e, other)
            state = names.get(what)
            if mine is a and what == "more" and e["run"] and told["missing"][0] <= (told["missing"][1] or 0.0):
                state = None                                    # (it only begins elsewhere, and is longer: told as worse)
            if state is None and what in WHY.values():
                state = "only_b" if mine is b else "only_a"
                if mine is b and what == WHY[NO_ROAD]:          # (a road that was not there: its faults are new)
                    state = "new"
                e["why"] = what
            if state:
                found[state][e["kind"]].append({**e, **told, "value": e["size"], "x": e["at"][0], "y": e["at"][1], "side": mine})
    out = {}
    for state, events in found.items():
        places = [_told(state, p) for ps in drive._places(events).values() for p in ps]
        out[state] = sorted(places, key=lambda p: checks.ORDER[p["severity"]])
    return {"vehicles": {"a": a.drove, "b": b.drove}, "notes": [f"{n}: {t}" for n, s in (("a", a), ("b", b)) for t in s.notes],
            "counts": {s: {g: sum(p["severity"] == g for p in ps) for g in ("error", "warning")} for s, ps in out.items()}, "faults": out}


def _told(state, p):
    kind, side, i = p["kind"], p["side"], p["i"]
    p = {**p, "x": float(p["lane"]["x"][i]), "y": float(p["lane"]["y"][i])}          # (in its own world again)
    name = SIZES[kind][0]
    e = {"check": kind, "severity": "error" if _grave(p) else "warning", **checks._where(side.sc, p["x"], p["y"]),
         "camera": drive._camera(side.sc, p), "vehicle": ", ".join(sorted(p["vehicles"]))}
    mine, theirs = ("a", "b") if state in ("fixed", "better", "only_a") else ("b", "a")
    e[f"{name}_{mine}"] = round(p["size"], 2)
    if p["other"] is not None:
        e[f"{name}_{theirs}"] = round(p["other"], 2)
    if kind != "hole" and p.get("missing"):             # (the fall may be as deep, and the floor missing for longer)
        e.update({f"missing_m_{n}": round(m, 2) for n, m in zip((mine, theirs), p["missing"]) if m is not None})
    e.update({k: p[k] for k in ("on", "why") if k in p})
    e.update(heading=round(p["heading"]), road=p["road"], drivability=p["drivability"])
    if p["also"]:
        e["also"] = _sizes(p["also"])
    if state != "same" and (had := {k: v for k, v in p["had"].items() if k != kind or p["other"] is None}):
        e[f"{theirs}_has"] = _sizes(had)
    return e


def _sizes(kinds):
    return ", ".join(f"{k} {round(kinds[k], 2):g}" for k in SIZES if k in kinds)


def failed(d):
    """Is there a new or worse error, or was nothing judged in one of the two?"""
    return any(d["counts"][s]["error"] for s in ("new", "worse")) or not all(drive.judged(v) for v in d["vehicles"].values())


def text(d):
    L = []
    for v in d["vehicles"]["a"]:
        x, y = (d["vehicles"][n][v] for n in "ab")
        L.append(f"{v}, a -> b: {x['driven_km']} -> {y['driven_km']} km of lanes driven, {x['not_there_km']} -> {y['not_there_km']} km not judged"
                 + (f", {x['tunnel_km']} -> {y['tunnel_km']} km in tunnels and {x['tunnel_without_floor_km']} -> "
                    f"{y['tunnel_without_floor_km']} km of tunnel without a floor" if x["tunnel_km"] or y["tunnel_km"] else ""))
    L += [f"note: {n}" for n in d["notes"]]
    L.append("road faults (errors + warnings): " + ", ".join(f"{d['counts'][s]['error']}+{d['counts'][s]['warning']} {SAYS[s]}" for s in STATES))
    for s in STATES[:-1]:
        for p in d["faults"][s][:MOST]:
            L.append(f"  [{p['severity']}] {SAYS[s]}: {p['check']}  " + "  ".join(f"{k}={v}" for k, v in p.items() if k not in ("check", "severity")))
        if len(d["faults"][s]) > MOST:
            L.append(f"  ... and {len(d['faults'][s]) - MOST} more {SAYS[s]} (--json has all)")
    return "\n".join(L)
