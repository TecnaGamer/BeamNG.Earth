"""The road faults of two captures of one place (drive.py's), one against the other: which are new, worse, better, fixed or
the same.

A fault of the one is looked for in the other at its own place: on the same lane, for the same vehicle, at the same height,
within MATCH_M along it, of the same kind and as large. Nearness alone is not enough: a bank across the lane next to an old
kerb is a new fault. Where the other capture did not drive (no road there, its tile not loaded, no floor), nothing is said to
be new or fixed."""
import collections
import math
import re

import numpy as np

import checks
import drive

MATCH_M = 8.0               # along the lane: a fault this near can be the same one
LANE_M = 2.0                # across it: further off it is another lane's
TURN = math.cos(math.radians(45))       # a lane that runs in another direction than this is another road's
SPOT_M = 4.0                # a long fault is looked at in pieces of this length
GAP_M = 1.0                 # a lane's samples further apart than this are two faults
SAME = 0.1                  # a size is another one if it differs by this share of it and by more than its least below
SIZES = {                   # {kind: (what the size is called, the least difference that counts)}
    "hole": ("missing_m", 2.0), "drop": ("drop_m", 0.25), "blocked": ("height_m", 0.25), "low": ("height_m", 0.1),
    "item": ("height_m", 0.5), "step": ("step_m", 0.05), "scrape": ("into_m", 0.05), "grade": ("slope", 0.05),
    "lean": ("slope", 0.05), "crest": ("g", 0.25), "graph": ("off_m", 0.5)}
NO_ROAD, NOT_LOADED, NO_FLOOR, DRIVEN = range(4)
WHY = {NO_ROAD: "no road for it there, at this height", NO_FLOOR: "no floor there",
       NOT_LOADED: "not judged there (tile not loaded, or outside the block or --near)"}
STATES = ("new", "worse", "only_b", "only_a", "better", "fixed", "same")
SAYS = {"new": "new in b", "worse": "worse in b", "only_b": "in b, where a did not drive", "only_a": "in a, where b did not drive",
        "better": "better in b", "fixed": "fixed in b", "same": "the same"}


def thing(on):
    """What stands in the way, whichever tile it is of and whether its own shape or its collision mesh was hit."""
    return re.sub(r"(?i)(col)?\d*$", "", str(on).rpartition(":")[2])


class Side:
    """What one capture's vehicles met, by place."""

    def __init__(self, cap, vehicles, near, name, frame=None):
        import geodesy
        try:
            self.sc, runs, self.drove, self.notes = drive.drives(cap, None, vehicles, near)
        except SystemExit as e:
            raise SystemExit(f"{name}: {e}") from None
        self.frame = own = geodesy.EnuFrame(*self.sc.origin)
        self.faults, self.lanes = [], collections.defaultdict(list)         # [event]; {(vehicle, square): [(lane, first, end)]}
        self.cells = collections.defaultdict(list)                          # {(vehicle, square): [event]}

        def world(x, y, z):                                                 # (in the other capture's world, to compare the places)
            if frame is None or self.sc.origin == frame[0]:
                return x, y, z
            known = np.isfinite(z)
            x, y, up = frame[1].geodetic_to_enu(*own.enu_to_geodetic(x, y, np.where(known, z, 0.0)))
            return x, y, np.where(known, up, np.nan)
        for r in runs:
            v = r.v.name
            judged = {id(ln) for ln in r.lanes}
            for ln in r.every:
                if id(ln) in judged:
                    z = np.where(np.isfinite(ln["mid"]), ln["mid"], ln["graph_z"])
                    state = np.where(~ln["ok"], NOT_LOADED, np.where(np.isfinite(ln["mid"]) & ~ln["hill"], DRIVEN, NO_FLOOR))
                else:
                    z, state = ln["graph_z"], np.full(len(ln["x"]), NOT_LOADED)
                x, y, z = world(ln["x"], ln["y"], z)
                ln["at"] = x, y, z, state
                cx, cy = (np.floor(q / MATCH_M).astype(int) for q in (x, y))
                cut = np.r_[0, np.nonzero(np.diff(cx) | np.diff(cy))[0] + 1, len(x)]
                for a, b in zip(cut[:-1], cut[1:]):
                    self.lanes[v, int(cx[a]), int(cy[a])].append((ln, a, b))
            worst = {}
            for e in r.events:
                e = {**e, "size": e["value"], "thing": thing(e.get("on", ""))}
                at = e["i"]
                if e["kind"] == "hole":                                     # (one fault, wherever along it was told)
                    e["size"], at = self._missing(e)
                key = (id(e["lane"]), e["kind"], e["thing"] if e["kind"] in ("blocked", "low") else "", at)
                if key not in worst or graver(e["kind"], e["size"], worst[key]["size"]):
                    worst[key] = e
            for e in worst.values():
                x, y, z, _ = e["lane"]["at"]
                e["at"] = float(x[e["i"]]), float(y[e["i"]]), float(z[e["i"]])
                self.faults.append(e)
                self.cells[v, int(e["at"][0] // MATCH_M), int(e["at"][1] // MATCH_M)].append(e)
            r.events = None

    @staticmethod
    def _missing(e):
        """(how far the floor is missing from hole e on, m; the sample where it is there again). Of a road that is only
        drawn, over the wheels, that is not known."""
        ln, i = e["lane"], e["i"]
        there = np.nonzero(np.isfinite(ln["mid"][i:]) | ~ln["ok"][i:])[0]
        n = int(there[0]) if len(there) else len(ln["mid"]) - i
        return max(n * drive.DS, e["value"]), i + n

    def _beside(self, table, e):
        """What a table has in the squares around fault e."""
        x, y, _ = e["at"]
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                yield from table.get((e["vehicle"], int(x // MATCH_M) + i, int(y // MATCH_M) + j), ())

    def state(self, e):
        """Was the place of the other capture's fault e driven here? (NO_ROAD ... DRIVEN)"""
        (x, y, z), ln, best = e["at"], e["lane"], NO_ROAD
        tx, ty = float(ln["tx"][e["i"]]), float(ln["ty"][e["i"]])
        for other, a, b in self._beside(self.lanes, e):
            ox, oy, oz, state = (q[a:b] for q in other["at"])
            dx, dy = ox - x, oy - y
            on = (np.abs(dx * tx + dy * ty) <= 1.0) & (np.abs(dy * tx - dx * ty) <= LANE_M) & \
                (np.abs(other["tx"][a:b] * tx + other["ty"][a:b] * ty) >= TURN) & ~(np.abs(oz - z) > drive.LOST_M)
            if on.any():
                best = max(best, int(state[on].max()))
        return best

    def around(self, e):
        """This capture's faults on the lane of the other's fault e, within MATCH_M."""
        (x, y, z), ln = e["at"], e["lane"]
        tx, ty = float(ln["tx"][e["i"]]), float(ln["ty"][e["i"]])
        for o in self._beside(self.cells, e):
            dx, dy = o["at"][0] - x, o["at"][1] - y
            if abs(dx * tx + dy * ty) <= MATCH_M and abs(dy * tx - dx * ty) <= LANE_M and not abs(o["at"][2] - z) > drive.LOST_M \
                    and abs(o["lane"]["tx"][o["i"]] * tx + o["lane"]["ty"][o["i"]] * ty) >= TURN:
                yield o


def graver(kind, x, y):
    return x < y if kind == "low" else x > y


def alike(kind, x, y):
    return abs(x - y) <= max(SIZES[kind][1], SAME * max(abs(x), abs(y)))


def spots(faults):
    """The worst of every SPOT_M of a lane, for each kind and thing in the way."""
    groups = collections.defaultdict(list)
    for e in faults:
        groups[id(e["lane"]), e["kind"], e["thing"] if e["kind"] in ("blocked", "low") else ""].append(e)
    for (_, kind, _), es in groups.items():
        es.sort(key=lambda e: e["i"])
        first = 0
        for k in range(1, len(es) + 1):
            if k == len(es) or (es[k]["i"] - es[k - 1]["i"]) * drive.DS > GAP_M or (es[k]["i"] - es[first]["i"]) * drive.DS >= SPOT_M:
                piece = es[first:k]
                size = (min if kind == "low" else max)(e["size"] for e in piece)
                most = [e for e in piece if e["size"] == size]
                yield most[len(most) // 2]
                first = k


def judge(e, other):
    """(what became of fault e, in the eyes of the capture that has it; the size it has in the other; the other's faults
    around it): "same", "more" (graver than in the other), "none" (the other has no such fault) or why the other cannot say."""
    kind, near = e["kind"], list(other.around(e))
    had = {}
    for o in near:
        k = o["kind"]
        if k not in had or graver(k, o["size"], had[k]):
            had[k] = o["size"]
    like = [o["size"] for o in near if o["kind"] == kind and (kind not in ("blocked", "low") or o["thing"] == e["thing"]
                                                              or alike(kind, o["size"], e["size"]))]
    if like:
        worst = (min if kind == "low" else max)(like)
        return "more" if graver(kind, e["size"], worst) and not alike(kind, e["size"], worst) else "same", worst, had
    state = other.state(e)
    if state == NO_FLOOR and kind in ("hole", "graph"):         # (it is missing there too, from further back on)
        return "same", None, had
    return ("none" if state == DRIVEN else WHY[state]), None, had


def _grave(e):
    return e["kind"] in drive.ERRORS and e["drivability"] >= drive.MAJOR


def compare(a, b, vehicles=("car", "truck"), near=None):
    """{"vehicles": {"a": what each drove, "b"}, "notes", "counts": {state: {"error", "warning"}}, "faults": {state: [place]}}
    of two captures. "only_b" and "only_a": the other did not drive there, so nobody knows if it is new or fixed."""
    a = Side(a, vehicles, near, "a")
    b = Side(b, vehicles, near, "b", (a.sc.origin, a.frame))
    found = {s: collections.defaultdict(list) for s in STATES}
    for mine, other, names in ((b, a, {"none": "new", "more": "worse", "same": "same"}), (a, b, {"none": "fixed", "more": "better"})):
        for e in spots(mine.faults):
            what, was, had = judge(e, other)
            state = names.get(what)
            if state is None and what in WHY.values():
                state = "only_b" if mine is b else "only_a"
                if mine is b and what == WHY[NO_ROAD]:          # (a road that was not there: its faults are new)
                    state = "new"
                e["why"] = what
            if state:
                found[state][e["kind"]].append({**e, "value": e["size"], "other": was, "had": had, "x": e["at"][0], "y": e["at"][1],
                                                "side": mine})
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
        L.append(f"{v}: " + "; ".join(f"{n} drove {d['vehicles'][n][v]['driven_km']} km of lanes, {d['vehicles'][n][v]['not_there_km']} km not judged"
                                      for n in "ab"))
    L += [f"note: {n}" for n in d["notes"]]
    L.append("road faults (errors + warnings): " + ", ".join(f"{d['counts'][s]['error']}+{d['counts'][s]['warning']} {SAYS[s]}" for s in STATES))
    for s in STATES[:-1]:
        for p in d["faults"][s][:MOST]:
            L.append(f"  [{p['severity']}] {SAYS[s]}: {p['check']}  " + "  ".join(f"{k}={v}" for k, v in p.items() if k not in ("check", "severity")))
        if len(d["faults"][s]) > MOST:
            L.append(f"  ... and {len(d['faults'][s]) - MOST} more {SAYS[s]} (--json has all)")
    return "\n".join(L)


MOST = 12                   # places of each state in the text
