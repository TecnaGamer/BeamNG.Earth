"""The road faults of two captures of one place (drive.py's), one against the other: which are new, worse, better, fixed or
the same.

A fault of the one is looked for in the other at its own place: on the same lane, for the same vehicle, at the same height,
within MATCH_M along it, of the same kind and as large. Nearness alone is not enough: a bank across the lane next to an old
kerb is a new fault. A floor that is missing is compared metre by metre, for each wheel. Where the other capture did not
drive (no road there, its tile not loaded, no floor), nothing is said to be new or fixed."""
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
CELL = 2.0                  # m: the squares in which the lanes of two captures are asked for their direction


def thing(on):
    """What stands in the way, whichever tile it is of and whether its own shape or its collision mesh was hit."""
    return re.sub(r"(?i)(col)?\d*$", "", str(on).rpartition(":")[2])


def _what(e):
    return e["thing"] if e["kind"] in ("blocked", "low") else ""


class Side:
    """What one capture's vehicles met, by place. first: the other one, in whose world the places are given."""

    def __init__(self, cap, vehicles, near, name, first=None):
        import geodesy
        self.first, self.lanes = first, collections.defaultdict(list)       # {(vehicle, square): [(lane, first sample, end)]}
        try:
            self.sc, runs, self.drove, self.notes = drive.drives(cap, None, vehicles, near, first and self._turned)
        except SystemExit as e:
            raise SystemExit(f"{name}: {e}") from None
        self.frame = geodesy.EnuFrame(*self.sc.origin)
        for r in runs:
            judged = {id(ln) for ln in r.lanes}
            for ln in r.every:
                self._lane(r.v.name, ln, id(ln) in judged)
            twice = sum(float(ln["ok"].sum()) for ln in r.lanes if ln.get("back")) * drive.DS / 1000
            self.drove[r.v.name]["driven_km"] = round(self.drove[r.v.name]["driven_km"] - twice, 2)
            self._faults(r.events)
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

    def _lane(self, vehicle, ln, judged):
        n = len(ln["x"])
        ln["gone"], ln["gap"], ln["faults"] = np.zeros(n, int), np.zeros(n), []     # wheels without a floor; how long that goes on, m
        if judged:
            known = np.isfinite(ln["mid"])
            for z in ln["z"]:
                for a, b in drive._runs(~np.isfinite(z) & ln["ok"] & ~ln["hill"]):
                    if (b - a) * drive.DS >= drive.HOLE_M:
                        ln["gone"][a:b] += 1
            for a, b in drive._runs(ln["gone"] > 0):
                ln["gap"][a:b] = (b - a) * drive.DS
            state = np.where(~ln["ok"], NOT_LOADED, np.where(ln["hill"], NOT_BUILT, np.where(known, DRIVEN, NO_FLOOR)))
            z = np.where(known, ln["mid"], ln["graph_z"])
        else:
            state, z = np.full(n, NOT_LOADED), ln["graph_z"]
        ln["state"] = np.where(ln["fits"], state, NO_ROAD)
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
                a = next((j for j in range(i, min(i + 3, len(ln["gone"]))) if ln["gone"][j]), None)
                if a is not None:
                    while a > 0 and ln["gone"][a - 1]:
                        a -= 1
                    if e["kind"] == "hole" or i - a <= 2:       # (a drop or a ledge at its beginning)
                        e["run"] = a, a + int(ln["gap"][a] / drive.DS)
            if e["kind"] == "hole" and e["run"]:
                e["size"] = float(ln["gap"][e["run"][0]])
            key = id(ln), e["kind"], _what(e), e["run"] if e["kind"] == "hole" and e["run"] else i
            if key not in worst or graver(e["kind"], e["size"], worst[key]["size"]):
                worst[key] = e
        for e in worst.values():
            x, y, _ = e["lane"]["at"]
            e["at"] = float(x[e["i"]]), float(y[e["i"]])
            e["lane"]["faults"].append(e)
        for ln in {id(e["lane"]): e["lane"] for e in worst.values()}.values():
            ln["faults"].sort(key=lambda e: e["i"])

    def ways(self, vehicle):
        """(squares that have a lane of the vehicle, for each a bit for every eighth of a turn its lanes head to)."""
        lanes = {id(ln): ln for (v, _, _), some in self.lanes.items() if v == vehicle for ln, _, _ in some}.values()
        if not lanes:
            return np.zeros(0, np.int64), np.zeros(0, int)
        x, y = (np.concatenate([ln["at"][k] for ln in lanes]) for k in (0, 1))
        way = 1 << _eighth(*(np.concatenate([ln[k] for ln in lanes]) for k in ("tx", "ty")))
        code = _square(x, y)
        order = np.argsort(code, kind="stable")
        squares, at = np.unique(code[order], return_index=True)
        return squares, np.bitwise_or.reduceat(way[order], at)

    def _turned(self, sc, graph, v, lanes):
        """The roads that the first capture drove the other way somewhere, once more, that way round: which way a road is
        told depends on the names of its nodes, and a drop from the one side is a ledge from the other."""
        squares, ways = self.first.ways(v.name)
        turned = set()
        for ln in lanes:
            k = np.arange(0, len(ln["x"]), 4)
            x, y, _ = self._world(sc, ln["x"][k], ln["y"][k], np.zeros(len(k)))
            seen = np.zeros(len(k), int)
            for i in (-1, 0, 1):
                for j in (-1, 0, 1):
                    code = _square(x + i * CELL, y + j * CELL)
                    at = np.searchsorted(squares, code).clip(max=max(len(squares) - 1, 0))
                    if len(squares):
                        seen |= np.where(squares[at] == code, ways[at], 0)
            way = _eighth(ln["tx"][k], ln["ty"][k])
            along, against = (sum(seen >> (way + d + half) % 8 & 1 for d in (-1, 0, 1)) > 0 for half in (0, 4))
            if (against & ~along).any():
                turned.add(ln["chain"])
        for ln in lanes:
            ln["twice"] = ln["chain"] in turned
        return [{**ln, "twice": True, "back": True} for ln in drive.lanes(sc, graph, v, turned)[0]] if turned else []

    def look(self, ln, i, vehicle):
        """([(lane, sample)] of this capture beside sample i of a lane of the other's, do they all run the other way?)."""
        x, y, z = (float(q[i]) for q in ln["at"])
        tx, ty, got = float(ln["tx"][i]), float(ln["ty"][i]), {}
        cx, cy = int(x // MATCH_M), int(y // MATCH_M)
        for dx in {int((x + d) // MATCH_M) for d in (-3, 3)} | {cx}:
            for dy in {int((y + d) // MATCH_M) for d in (-3, 3)} | {cy}:
                for other, a, b in self.lanes.get((vehicle, dx, dy), ()):
                    ox, oy, oz = (q[a:b] for q in other["at"])
                    along, across = np.abs((ox - x) * tx + (oy - y) * ty), np.abs((oy - y) * tx - (ox - x) * ty)
                    way = other["tx"][a:b] * tx + other["ty"][a:b] * ty
                    on = np.nonzero((along <= 1.0) & (across <= LANE_M) & (np.abs(way) >= TURN) & ~(np.abs(oz - z) > drive.LOST_M))[0]
                    if len(on):
                        k = on[np.argmin(along[on])]
                        if id(other) not in got or along[k] < got[id(other)][0]:
                            got[id(other)] = float(along[k]), float(across[k]), way[k] > 0, other, a + int(k)
        least = min((g[1] for g in got.values()), default=0.0)
        beside = [g for g in got.values() if g[1] <= least + BESIDE_M]
        same = [g for g in beside if g[2]]
        return [(g[3], g[4]) for g in same or beside], bool(beside) and not same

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
            if not drive._judged(self.sc, x, y)[0]:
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
        too, how long it is here)."""
        a, b = e["run"]
        step = 4 if b - a > 16 else 1
        more = both = 0
        longest = 0.0
        for j in range(a, b, step):
            known = [(ln, k) for ln, k in self.look(e["lane"], j, e["vehicle"])[0] if ln["state"][k] >= NO_FLOOR]
            if known:
                as_bad = [(ln, k) for ln, k in known if ln["gone"][k] >= e["lane"]["gone"][j]]
                longest = max([longest] + [float(ln["gap"][k]) for ln, k in known])
                more, both = more + (not as_bad), both + bool(as_bad)
        return more * step * drive.DS, both * step * drive.DS, longest


def _square(x, y):
    return np.floor(x / CELL).astype(np.int64) * (1 << 32) + np.floor(y / CELL).astype(np.int64)


def _eighth(tx, ty):
    return np.round(np.arctan2(ty, tx) / (math.pi / 4)).astype(int) % 8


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
    other has no such fault; or why the other cannot say), and more to tell. None: it is told from the lane's other way."""
    kind = e["kind"]
    places, turned = other.look(e["lane"], e["i"], e["vehicle"])
    if turned and e["lane"].get("twice"):
        return None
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
    a = Side(a, vehicles, near, "a")
    b = Side(b, vehicles, near, "b", a)
    found = {s: collections.defaultdict(list) for s in STATES}
    for mine, other, names in ((b, a, {"none": "new", "more": "worse", "same": "same"}), (a, b, {"none": "fixed", "more": "better"})):
        for e in spots(mine.faults):
            got = judge(e, other)
            if got is None:
                continue
            what, told = got
            state = names.get(what)
            if mine is a and what == "more" and e["run"] and told["missing"][0] <= told["missing"][1]:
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
        e.update({f"missing_m_{n}": round(m, 2) for n, m in zip((mine, theirs), p["missing"])})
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
