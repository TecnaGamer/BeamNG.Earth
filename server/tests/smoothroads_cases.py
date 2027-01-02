"""Rules 2 to 4, 8 to 18, 20 and 21 of smoothroads.py on stand-ins for the modules they change (test_smoothroads.py runs this file in
a process of its own: the stand-ins take those modules' names)."""
import itertools
import math
import os
import sys
import time
import threading
import types
import weakref
from collections import OrderedDict

import numpy as np

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(here))
import smoothroads as fx  # noqa: E402

bad = 0


def check(name, ok):
    global bad
    bad += not ok
    print("ok  " if ok else "FAIL", name)


# 8. the solver: this one gives up unless the heights are ten times larger, and where a floor is over 50 m
cw = types.ModuleType("carriageways")
cw.TOUCH_M, cw.STEP_M, cw.REGION_WORK_LIMIT = 0.75, 4.0, 100


class SolveFailure(RuntimeError):
    pass


def climb(chains, couplings, diagnostics):
    """the lowest line over what each chain must clear, no steeper than its grade; no answer where that takes it over its fixed ends"""
    out = []
    for c in chains:
        n, lo = np.arange(len(c["t"])), np.maximum(c["t"], np.where(np.isfinite(c["lo"]), c["lo"], -np.inf))
        z = (lo[:, None] - c["grade"] * cw.STEP_M * np.abs(n[:, None] - n)).max(0)
        if (z > np.asarray(c["hi"]) + 1e-6).any():
            diagnostics.update(status="PrimalInfeasible", infeasible=True)
            raise SolveFailure("infeasible")
        out.append(z)
    if sum(z.max() > 5.0 for z in out) > together:
        diagnostics.update(status="PrimalInfeasible", infeasible=True)
        raise SolveFailure("infeasible")
    diagnostics.update(status="Solved", rounds=1)
    return out


def fork(chains, couplings, diagnostics):
    """roads from one point: at 6 % each they are no further apart in height than twice that"""
    if any(kind == "ge" and v > 2 * 0.06 * cw.STEP_M * min(i, j) + 1e-9 for _a, i, _b, j, kind, v in couplings):
        diagnostics.update(status="PrimalInfeasible", infeasible=True)
        raise SolveFailure("infeasible")
    diagnostics.update(status="Solved", rounds=1)
    seen.append(list(couplings))
    return [np.array(c["t"], float) for c in chains]


together, given = 99, []


no_ties, tied = [], []


def solve(chains, couplings=(), diagnostics=None, **k):
    given.extend(chains)
    if no_ties and any(c[4] == "eq" for c in couplings):
        diagnostics.update(status="PrimalInfeasible", infeasible=True)
        raise SolveFailure("infeasible")
    tied.append(sum(c[4] == "eq" for c in couplings))
    if chains[0].get("climbs"):
        return climb(chains, couplings, diagnostics)
    if chains[0].get("forks"):
        return fork(chains, couplings, diagnostics)
    unit = chains[0]["K"]
    for c in chains:
        if np.isfinite(c["lo"]).any() and np.nanmax(np.where(np.isfinite(c["lo"]), c["lo"], 0.0)) / (25.0 / c["K"]) > 50:
            diagnostics.update(status="PrimalInfeasible", infeasible=True)
            raise SolveFailure("infeasible")
    if sum(c.get("both", 0) for c in chains if np.isfinite(c["lo"]).any()) > 2:         # (a region that has no answer with all of these)
        diagnostics.update(status="PrimalInfeasible", infeasible=True)
        raise SolveFailure("infeasible")
    if hard and unit > 3:
        diagnostics.update(status="InsufficientProgress", infeasible=False)
        raise SolveFailure("rounding")
    diagnostics.update(status="Solved", rounds=1)
    seen.append(list(couplings))
    return [np.array(c["t"], float) for c in chains]


cw.SolveFailure, cw.solve, cw.chains, cw.sample, cw.weights = SolveFailure, solve, None, lambda *a: SAMPLE, lambda br, fe: np.where(br, 0.0, 1.0)
cw.branch_ties = lambda xys, brs, tol=2.5: [(1, 0, 0, 5)]
sys.modules["carriageways"] = cw
fx._solver()


class Weight(np.ndarray):
    pass


def weight(n, **own):
    """the weights of a chain of n samples as Earth's, with what the fixes keep on them"""
    w = np.ones(n).view(Weight)
    w.__dict__.update(own)
    return w


tags = itertools.count()


def chain(z, floor=None, n=5):
    lo = np.full(n, -np.inf)
    if floor is not None:
        lo[2] = floor
    return dict(t=np.full(n, z), w=np.ones(n), grade=0.06, K=25.0, lo=lo, hi=np.full(n, np.inf), tag=next(tags))


seen, hard = [], True
z = cw.solve([chain(61.0), chain(149.0)], [(0, 0, 1, 0, "ge", 6.0)], diagnostics={})
check("solved in other units, answer in metres", np.allclose(z[0], 61) and np.allclose(z[1], 149))
check("the clearance is in the same units", seen[-1][0][5] == 60.0)
hard = False
# the next cell's region has the same roads in it: the same question is not asked twice
two, told_, again_ = [chain(5.0), chain(7.0)], {}, {}
one_ = cw.solve(two, [(0, 0, 1, 0, "ge", 6.0)], diagnostics=told_)
one_[0][:], n_ = -1.0, len(seen)
same_ = cw.solve([dict(c, t=c["t"].copy()) for c in two], [(0, 0, 1, 0, "ge", 6.0)], diagnostics=again_)
check("the same question about a region is asked once, the answer the same and nobody's to spoil", len(seen) == n_ and np.allclose(same_[0], 5) and told_ == again_)
cw.solve(two, [(0, 0, 1, 0, "ge", 6.5)], diagnostics={})
cw.solve([dict(two[0], lo=np.r_[1.0, two[0]["lo"][1:]]), two[1]], [(0, 0, 1, 0, "ge", 6.0)], diagnostics={})
check("another height or another bound is another question", len(seen) == n_ + 2)
hard, no_, twice_ = True, chain(3.0, floor=900.0), []
for _ in range(2):
    del given[:]
    try:
        cw.solve([no_], diagnostics=(why_ := {}))
    except SolveFailure:
        twice_.append((why_.get("status"), len(given)))
check("so is one that has no answer", twice_[0][0] == twice_[1][0] == "PrimalInfeasible" and twice_[0][1] > 0 == twice_[1][1])
hard = False
fx._who.ordinary = []
z = cw.solve([chain(20.0), chain(30.0, floor=80.0)], [(0, 0, 1, 0, "ge", 6.0)], diagnostics={})
check("an impossible ramp leaves the rest solved", np.allclose(z[0], 20) and len(fx._who.ordinary) == 1)
check("and goes by the ordinary rules itself", fx._who.ordinary[0] is z[1])
fx._who.ordinary = []
z = cw.solve([chain(20.0), chain(50.0, floor=52.0)], [(0, 0, 1, 0, "ge", 6.0)], diagnostics={})
check("one that lacks a metre or two of what it must clear stays with the rest", not fx._who.ordinary and np.allclose(z[0], 20))
z = cw.solve([dict(chain(1.0), climbs=True)] + [dict(chain(1.0), climbs=True, lo=np.r_[9.0, 1.0, 1.0, 1.0, 1.0], hi=np.r_[9.0, np.inf, np.inf, np.inf, 1.0])], diagnostics={})
check("one whose two ends are too far apart in height leaves the rest solved too", len(fx._who.ordinary) == 1 and np.allclose(z[0], 1))
check("and it goes by the ordinary rules", fx._who.ordinary[0] is z[1])
fx._who.ordinary, ramps = [], [dict(chain(z_, floor=1.0), both=b, t=np.full(m, z_)) for z_, b, m in ((1.0, 2, 90), (2.0, 1, 7), (3.0, 0, 6), (4.0, 1, 5))]
z = cw.solve([dict(c, lo=np.r_[1.0, np.full(len(c["t"]) - 1, -np.inf)], hi=np.r_[1.0, np.full(len(c["t"]) - 1, np.inf)], w=np.ones(len(c["t"]))) for c in ramps],
             [(0, 0, n, 0, "eq", 0.0) for n in (1, 2, 3)], diagnostics={})
check("of ramps that cannot all fit the shortest give way, no more than it takes", sorted(q[0] for q in fx._who.ordinary) == [2.0, 4.0])
fx._who.ordinary = []
z = cw.solve([dict(chain(0.0, n=41), forks=True) for _ in range(3)],
             [(0, 0, 1, 0, "eq", 0.0), (0, 5, 1, 5, "ge", 6.0), (0, 40, 2, 40, "ge", 6.0)], diagnostics={})
left = {c[2]: c[5] for c in seen[-1] if c[4] == "ge"}
check("a road over another right past their fork parts from it as far as it can, the others keep their height", 2.0 < left[1] <= 2.4 and left[2] == 6.0)

# bridges in each other's way are built lower alike, before one gives up all of it
def beside_(y, n=41):
    w = weight(n, streets=None, floor=None, br=np.ones(n, bool), xy=np.stack([np.arange(n) * 4.0, np.full(n, y)], axis=1))
    return dict(chain(0.0, n=n), forks=True, w=w)


for seven, want in ((8.5, 6.1), (6.9, 6.1), (6.2, 6.2)):
    fx._who.ordinary = []
    z = cw.solve([beside_(0.0), beside_(90.0), beside_(8.0), beside_(200.0)],
                 [(0, 0, 1, 0, "eq", 0.0), (0, 13, 1, 13, "ge", seven), (2, 0, 3, 0, "eq", 0.0), (0, 0, 2, 0, "eq", 0.0), (2, 40, 3, 40, "ge", 6.6),
                  (3, 40, 1, 40, "ge", 6.6)], diagnostics={})
    left = {(c[0], c[2]): round(c[5], 2) for c in seen[-1] if c[4] == "ge"}
    check({8.5: "of bridges in each other's way both are lower, down to what a truck needs", 6.9: "by as little as it takes",
           6.2: "where there is room they keep it all"}[seven], left[0, 1] == want and left[3, 1] == 6.6)
    check("and the bridge beside with it", left[2, 3] == round(6.6 - (seven - want), 2))
fx._who.ordinary = []

# each group of roads that hang together by itself, and each question once
fx._who.ordinary = []
two_ = [chain(20.0), chain(30.0, floor=80.0), chain(40.0), chain(50.0)]
real_seen = len(seen)
info = {}
z = cw.solve(two_, [(2, 0, 3, 0, "eq", 1.0)], diagnostics=info)
check("roads that have nothing to do with each other are solved apart", all(len(c) < 2 for c in seen[real_seen:]) and [float(v[0]) for v in z] == [20.0, 30.0, 40.0, 50.0])
check("each such group once, however often it is asked", sum(c == [(0, 0, 1, 0, "eq", 1.0)] for c in seen[real_seen:]) == 1 and info["rounds"] == 1)
z[0][:] = 0.0
check("and what came of it is nobody's to change", float(cw.solve(two_[:1], diagnostics={})[0][0]) == 20.0)
fx._who.ordinary = None
try:
    cw.solve([chain(30.0, floor=80.0)], diagnostics={})
    check("outside a region a failure stays a failure", False)
except SolveFailure:
    check("outside a region a failure stays a failure", True)

# 9. a 4 km bridge: roads 100 m long at both its ends, the region sees only what lies near its own place
R = 6371000.0


class Frame:
    def enu_to_geodetic(self, e, n, u):
        return np.degrees(np.asarray(n) / R), np.degrees(np.asarray(e) / R), u


road = lambda a, b, br: (("b" if br else "g", a, b), np.array([[a, 0.0], [b, 0.0]]), br, "trunk", f"{a}", float(br), 5.0)
WORLD = [road(-100.0, 0.0, False), road(0.0, 4000.0, True), road(4000.0, 4100.0, False)]
CELL = 1500.0
cells = types.ModuleType("mapcells")
cells.cell_of = lambda la, lo: int(math.floor(math.radians(lo) * R / CELL))
cells.cells_for_bbox = lambda la0, lo0, la1, lo1: range(cells.cell_of(0, lo0), cells.cell_of(0, lo1) + 1)
grading = types.ModuleType("grading")
grading.CW_MARGIN_M = 1200.0


def seg_dist(ln, p):
    a, ab = ln[:-1], np.diff(ln, axis=0)
    t = np.clip(((p - a) * ab).sum(1) / (ab * ab).sum(1), 0, 1)
    return np.hypot(*(a + t[:, None] * ab - p).T).min()


grading._seg_dist = seg_dist
asked = []
HEIGHT = {}             # road id -> its height by its own region; None: its region could not be read
scopes = []


class Scope:
    n = lidar = 0
    until = None

    def __enter__(self):
        scopes.append(self)
        return self

    def __exit__(self, *exc):
        scopes.remove(self)


def fault(lidar=False, here=False):
    for b in scopes:
        b.n, b.lidar = b.n + (not lidar), b.lidar + lidar


def carry(n):
    for b in scopes:
        b.n += n


sys.modules["revisit"] = types.SimpleNamespace(scope=Scope, fault=fault, carry=carry)
sys.modules["roads"] = types.SimpleNamespace(FACTS_SHORT_S=10.0)

# what was made short of something
made, clock, real_clock = [], [100.0], time.monotonic


def make_short():
    made.append(clock[0])
    fault()
    return len(made)


def read(pl):
    with Scope() as b:
        return fx._kept(pl, "memo", "k", make_short), b.n


time.monotonic = lambda: clock[0]
pl = types.SimpleNamespace()
soon = [read(pl), read(pl)]
clock[0] += 11.0
later = read(pl)
check("what was read short is kept for some seconds, and each reader hears of it", soon == [(1, 1), (1, 1)])
check("then it is made again", later == (2, 1))


def make_slow():
    clock[0] += 5.0
    return make_short()


slow, n_made, had = types.SimpleNamespace(), len(made), []
for wait in [0.0] + [1.0] * 500:
    clock[0] += wait
    with Scope():
        fx._kept(slow, "memo", "k", make_slow)
    had.append(len(made) - n_made)
at = [n for n in range(1, len(had)) if had[n] > had[n - 1]]
check("each time it is short again it waits twice as long, up to a point", at == [11, 22, 43, 84, 165, 326, 487])

# the map a process keeps decoded while it solves interchanges
md, bud = types.ModuleType("mapdata"), types.ModuleType("budget")
md.MEM_MB, bud.SHED_MB = 300, 3000


class Layers:
    def __init__(self):
        self.mem = OrderedDict()

    def _remember(self, k, entry):
        self.mem[k] = entry
        while sum(e[2] for e in self.mem.values()) > md.MEM_MB * 1e6 and len(self.mem) > 1:
            self.mem.popitem(last=False)


were, md.MapData = {n: sys.modules.get(n) for n in ("mapdata", "budget", "pools")}, Layers
sys.modules.update(mapdata=md, budget=bud, pools=types.SimpleNamespace(HUNG_DUMP_S=240.0))
fx._wide()
layers, held = Layers(), []
for k, (wait, solves) in enumerate([(0.0, False)] * 5 + [(1.0, True)] * 10 + [(fx.WIDE_S + 1.0, False)] + [(1.0, False)] * 4):
    clock[0] += wait
    if solves:
        fx.SOLVED_AT[0] = clock[0]
    layers._remember(k, (None, None, 100e6))
    held.append(len(layers.mem))
check("Earth's own size of the map in memory, more while interchanges are solved, then its own again",
      (max(held[:5]), max(held[5:15]), held[15], held[-1]) == (3, 8, 3, 3))
fx.SOLVED_AT[0], held = clock[0], []
for bud.SHED_MB in (1900, 700, 0):
    for k in range(9):
        layers._remember((bud.SHED_MB, k), (None, None, 100e6))
    held.append(len(layers.mem))
check("no more than a PC has room for", held == [5, 3, 8])
fx._dumps()
check("a long job's process is not looked into while it runs", sys.modules["pools"].HUNG_DUMP_S == 0)
for n, m in were.items():
    sys.modules.pop(n) if m is None else sys.modules.update({n: m})


class Planner:
    frame = Frame()

    def _z_raw(self, p):
        return np.where(np.abs(p[:, 0] - 40.0) < 11, 1.5, 0.0)

    def _cw_cell_parts(self, k):
        return [q for q in WORLD if q[1][:, 0].min() < (k + 1) * CELL and q[1][:, 0].max() > k * CELL]

    def _cell_enu(self, k):
        return dict(ends=[])

    def _cw_region_calc(self, home):
        parts = [q for q in self._cw_cell_parts(home)]
        own = len(parts)
        cw.chains(parts)
        if len(parts) - own > LIES.get("room for", 99):
            raise cw.SolveFailure("region work limit")
        return {"parts": parts, "prof": {}}

    def _cw_region(self, home):
        return {"parts": WORLD, "prof": {}}

    def _cw_cluster_solve(self, chains):
        """(each road at the height it has in LIES, where nothing ties two of them; tied ones at the mean of theirs)"""
        xys = [np.asarray(ch[0][0][1], float) for ch in chains]
        ties = [t for t in cw.branch_ties(xys, [np.full(len(xy), bool(ch[0][0][2])) for xy, ch in zip(xys, chains)]) if t is not None]
        solved.append(ties)
        if ties and LIES.get("fails"):
            raise cw.SolveFailure("no room")
        z = [np.full(len(xy), LIES[ch[0][0][0]]) for xy, ch in zip(xys, chains)]
        for a, _i, b, _j in ties:
            z[a][:] = z[b][:] = (z[a][0] + z[b][0]) / 2
        return {ch[0][0][0]: (xy, v) for xy, ch, v in zip(xys, chains, z)}

    def _cw_z_at(self, line, pts, fid=None):
        asked.append(line[len(line) // 2])
        if pts is not None and any(seg_dist(np.asarray(line), p) > 3.0 for p in pts):
            return None
        if fid is not None and not any(q[4] == fid and seg_dist(q[1], line[len(line) // 2]) <= 1.0 for q in WORLD):
            return None
        if fid in HEIGHT and HEIGHT[fid] is None:
            fault()
            return None
        return None if pts is None else np.full(len(pts), HEIGHT.get(fid, 0.0))


Planner.__module__ = "grading"
grading._Planner = Planner
cw.chains = lambda parts: [[(i, False) for i in sorted(range(len(parts)), key=lambda i: parts[i][1][0, 0])]]
sys.modules.update(mapcells=cells, grading=grading)
solved, LIES = [], {}
none_yet, cw.branch_ties = [True], lambda xys, brs, tol=2.5, was=cw.branch_ties: [] if none_yet else was(xys, brs)


def crossings_by(lines, others):
    """[[(line, m along it, where)] for each of others] (as Earth's, straight lines here)"""
    out = [[] for _ in others]
    for n, o in enumerate(others):
        for m, ln in enumerate(lines):
            (p, r), (q, s) = ((np.asarray(x[0], float), np.asarray(x[-1], float) - x[0]) for x in (ln, o))
            d = r[0] * s[1] - r[1] * s[0]
            if ln is not o and abs(d) > 1e-9:
                t, u = ((q - p)[0] * s[1] - (q - p)[1] * s[0]) / d, ((q - p)[0] * r[1] - (q - p)[1] * r[0]) / d
                if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
                    out[n].append((m, t * float(np.hypot(*r)), p + t * r))
    return out


sys.modules["roads"]._crossings_by, cw.COUPLE_M = crossings_by, 2.5
fx._banks()

# two roads of one interchange that cross on the ground: at one height there
line_ = lambda a, b, n: np.linspace(a, b, n)
def crossing(za, zb, deck=False, b=((50.0, -40.0), (50.0, 40.0)), fails=False):
    chains_ = [([("a", line_((0.0, 0.0), (100.0, 0.0), 26), False, "trunk_link", "a", 0.0)], [(0, False)]),
               ([("b", line_(*b, 21), deck, "trunk_link", "b", float(deck))], [(0, False)])]
    LIES.clear()
    LIES.update(a=za, b=zb, fails=fails)
    del solved[:]
    fx._who.region, fx._who.table, fx._who.ordinary = (Planner(), 1), {}, ["first"]
    got_ = Planner()._cw_cluster_solve(chains_)
    out = [float(got_[k][1][0]) for k in "ab"], len(solved), fx._who.ordinary
    fx._who.region = fx._who.table = fx._who.ordinary = fx._who.solved = fx._who.chains = fx._who.pts = None
    return out


check("two slip roads that cross on the ground at two heights are solved again, at one", crossing(166.7, 168.4)[0] == [167.55] * 2)
check("they are tied where they cross", solved[1] == [(0, 12, 1, 10)] or solved[1] == [(0, 13, 1, 10)])
check("at one height already: solved once", crossing(166.7, 166.9)[1] == 1)
check("a bridge over the road is no crossing", crossing(166.7, 173.0, deck=True)[1] == 1)
check("nor are two roads that meet at an end", crossing(166.7, 168.4, b=((50.0, -1.0), (50.0, 40.0)))[1] == 1)
check("with no room for that all stays as it was", crossing(166.7, 168.4, fails=True) == ([166.7, 168.4], 2, ["first"]))
# the street right under a crossing: the far ones are not measured, the same one is found
dice_ = np.random.default_rng(7)
ways_ = [(np.cumsum(np.r_[dice_.uniform(-400, 400, (1, 2)), dice_.normal(0, 25, (int(dice_.integers(1, 9)), 2))], 0), n) for n in range(300)]
spots_ = [w[0][0] * 0.3 + w[0][1] * 0.7 for w in ways_]
first_ = [min(ways_, key=lambda w: seg_dist(w[0], q))[1] for q in spots_]
fx._who.table = {}
check("the street under a crossing is found the same with only those near it measured",
      [min(ways_, key=lambda w: grading._seg_dist(w[0], q))[1] for q in spots_] == first_ == list(range(300)))
check("and whoever else asks how far a street is gets the real distance", all(
    grading._seg_dist(w[0], q) == seg_dist(w[0], q) for w in ways_[:20] for q in spots_[:20]) and fx._who.table["streets at"])
fx._who.table = None
check("outside of an interchange too", (lambda: grading._seg_dist(ways_[0][0], spots_[9]))() == seg_dist(ways_[0][0], spots_[9]))
del none_yet[:]
two = lambda *q: cw.chains([("a", np.array([[0.0, 0.0], [100.0, 0.0]])), ("b", np.array([[100.0, 0.0], q], float))])
check("two roads that meet and both lead back are two, no road over a peak", two(10.0, 30.0) == [[(0, False)], [(1, False)]])
check("one that goes on, or round a corner, is one", two(200.0, 10.0) == two(100.0, 90.0) == [[(0, False), (1, False)]])
got = Planner()._cw_region_calc(1)["parts"]
check("both banks are in the region of a long bridge", sorted(q[4] for q in got) == ["-100.0", "0.0", "4000.0"])
LIES["room for"] = 0
check("one with no answer with them has its own roads alone", [q[4] for q in Planner()._cw_region_calc(1)["parts"]] == ["0.0"])
LIES["room for"] = -1
check("and one with none even then goes by the ordinary rules, for good", Planner()._cw_region_calc(1) == {"parts": [], "prof": {}})
LIES.clear()
check("a long straight has points along it", max(np.diff(next(q for q in got if q[2])[1][:, 0])) <= fx.LONG_STEP_M)
ON = np.array([[100.0, 0.0]])
Planner()._cw_z_at(np.array([[0.0, 0.0], [10.0, 0.0], [20.0, 0.0], [4000.0, 0.0]]), ON)
Planner()._cw_z_at(np.array([[200.0, 0.0], [900.0, 0.0]]), ON)
check("the whole part answers, whichever piece is asked", len(asked) > 1 and all(abs(a[0] - 2000) < 1 for a in asked[:2]))
at = lambda y: Planner()._cw_z_at(np.array([[0.0, 0.0], [4000.0, 0.0]]), np.array([[0.0, y], [2000.0, 0.0]]))
check("an end a lane aside keeps the deck's heights", at(4.0) is not None)
check("a point of another road does not", at(20.0) is None)
drawn = lambda y, fid: Planner()._cw_z_at(np.array([[0.0, y], [4000.0, y]]), np.array([[0.0, y], [2000.0, y], [4000.0, y]]), fid)
check("a deck drawn a lane or two beside its road has its road's height", drawn(4.0, "0.0") is not None and len(drawn(4.0, "0.0")) == 3)
check("not one further off, nor another road's", drawn(12.0, "0.0") is None and drawn(4.0, "none") is None)

# the two parts at a joint, each by its own region
pl = Planner()
WORLD[:] = [road(0.0, 4000.0, True), road(4000.0, 4200.0, False)]
deck, ramp = WORLD[0][4], WORLD[1][4]
ends = lambda: [float(v) for v in pl._cw_z_at(WORLD[1][1], WORLD[1][1][[0, -1]], ramp)]
HEIGHT.update({deck: None, ramp: 7.0})
check("a road keeps its own height where the deck's is not known", ends() == [7.0, 7.0])
HEIGHT[deck] = 5.0
clock[0] += 11.0
check("and takes it once it is", ends() == [5.0, 7.0])
time.monotonic = real_clock
check("the deck stays as it is", [float(v) for v in pl._cw_z_at(WORLD[0][1], WORLD[0][1][[-1]], deck)] == [5.0])
HEIGHT.clear()

# a deck whose lanes change is one deck in every cell
part = lambda a, b, fid: (("b", a, 0.0, b, 0.0), np.array([[a, 0.0], [b, 0.0]]), True, "motorway", fid, 1.0, 5.0)
whole = part(0.0, 900.0, "r")
pieces = [part(500.0, 900.0, "r~lanes2"), part(0.0, 200.0, "r~lanes0"), part(200.0, 500.0, "r~lanes1")]
seen_as = []
for world in ([whole], pieces, [whole] + pieces):
    WORLD[:] = world
    seen_as.append([(q[0], q[4], float(np.hypot(*np.diff(q[1], axis=0).T).sum())) for q in Planner()._cw_cell_parts(0)])
check("one deck however its lanes cut it", seen_as[0] == seen_as[1] == seen_as[2] == [(whole[0], "r", 900.0)])

# a deck between two low banks
br = np.r_[np.zeros(5, bool), np.ones(500, bool), np.zeros(5, bool)]
SAMPLE = np.stack([np.arange(510) * 4.0, np.zeros(510)], axis=1), None, np.zeros(510, int), br, None
grading._cw_level = lambda q: q[5]
fx._who.region, fx._who.table = (Planner(), 1), {}
sys.modules["crossings"] = types.SimpleNamespace(PATHS=("footway",), dir_at=lambda ln, q: (ln[1] - ln[0]) / np.hypot(*(ln[1] - ln[0])),
                                                 trusted_under=lambda q, way, half, z: float(z(q[None])[0]))
cw.sample([part(0.0, 2036.0, "r")], [])
w = (cw.weights(br, None) * 0.2).copy()
fx._who.region = None
seen, hard = [], False
real_solve = {}
check("the floor goes with the weights", w.floor is not None and not np.isfinite(w.floor[~br]).any())
check("over the bank's mound and over the sea", w.floor[10] > 2.0 and abs(w.floor[250] - fx.OVER_M) < 1e-6)
check("and so do the chain's place and its level", w.xy is SAMPLE[0] and w.br.sum() == 500 and (w.level == 1.0).all())

# 11. the streets under a motorway's bridges
def bridge(n, *streets, x0=0.0, at=None):
    """a chain of n samples 4 m apart, on the ground at both its ends, with streets under it: (their sample, their ends)"""
    w = weight(n, streets=[dict(at=np.array([i]), z=0.0, clear=6.4, ends=ends) for i, ends in streets],
               xy=np.stack([x0 + 4.0 * np.arange(n), np.zeros(n)], axis=1), br=np.ones(n, bool))
    lo, hi = np.full(n, -np.inf), np.full(n, np.inf)
    lo[[0, -1]] = hi[[0, -1]] = 0.0
    if at is not None:
        lo[0] = hi[0] = at
    return dict(climbs=True, t=np.zeros(n), w=w, grade=0.06, K=25.0, lo=lo, hi=hi, tag=next(tags))


g_was, sys.modules["grading"] = sys.modules["grading"], types.SimpleNamespace(
    APPROACH_MIN_LIFT=0.5, APPROACH_GRADE=0.05, APPROACH_MAX_RUN=320.0, JUNCTION_TAPER_M=40.0)
fx._who.solved = {}
z = cw.solve([bridge(61, (30, []))], diagnostics={})
check("a motorway's bridge rises over the street under it", abs(z[0][30] - 6.4) < 1e-6 and z[0][0] == z[0][-1] == 0)
fx._who.solved = {}
z = cw.solve([bridge(25, (12, [])), bridge(61, (30, []))], diagnostics={})
check("a short one as far as its length lets it, the others all the way", 2.7 < z[0][12] <= 2.88 and abs(z[1][30] - 6.4) < 1e-6)
fx._who.solved = {}
z = cw.solve([bridge(61, (30, []), (57, []))], diagnostics={})
check("and one with a street by its end too high for it still clears the other", abs(z[0][30] - 6.4) < 1e-6 and z[0][57] < 1.0)
together, fx._who.solved = 1, {}
z = cw.solve([bridge(61, (30, [])), bridge(65, (30, []), x0=1000.0)], [(0, 0, 1, 0, "eq", 0.0)], diagnostics={})
check("of bridges that cannot all rise the shortest stays lower, as high as the others leave it room", 4.6 < z[0].max() <= 5.0 and abs(z[1][30] - 6.4) < 1e-6)
# (with a ramp in the region that has no answer at all)
over_ = lambda n, z: dict(climbs=True, t=np.zeros(n), w=np.ones(n), grade=0.06, K=25.0, hi=np.r_[0.0, np.full(n - 2, np.inf), 0.0],
                          lo=np.r_[0.0, np.where(np.arange(1, n - 1) == n // 2, z, -np.inf), 0.0])
no_way = dict(over_(5, 0.0), lo=np.r_[9.0, np.zeros(4)], hi=np.r_[9.0, np.full(3, np.inf), 0.0])
fx._who.solved, fx._who.ordinary = {}, []
z = cw.solve([no_way, over_(61, 6.4), over_(65, 6.4)], [(1, 0, 2, 0, "eq", 0.0)], diagnostics={})
check("what a bridge has to clear gives way before the bridge itself is given up", 4.6 < z[1].max() <= 5.0 and abs(z[2].max() - 6.4) < 1e-6
      and len(fx._who.ordinary) == 1 and fx._who.ordinary[0] is z[0])
fx._who.ordinary = None
together, fx._who.solved = 99, {}
own = bridge(81, (40, [(np.array([1000.0, 0.0]), 100.0, 0.0)]))
z = cw.solve([own, bridge(61, x0=1000.0, at=6.0)], diagnostics={})


def onto(ends, xy, z, br):
    """how much higher a street with these ends [((x, y), m to there, its ground)] lies for a road at height z along xy"""
    on = [(n, 0, j) for n, _m, j in fx._lie_on(np.array([e for e, _m, _g in ends]), [xy], 3.0)]
    return fx._street_up(dict(ends=ends), on, {0: (xy, [(z, br)])})


rise = onto(own["w"].streets[0]["ends"], np.array([[1000.0, 0.0]]), np.array([6.0]), np.array([True]))
check("a street that climbs to its own bridge near by is as much higher", 2.0 < rise < 3.0 and abs(z[0][40] - 6.4 - rise) < 0.01)
up = lambda m, h=6.0, br=True: onto([(np.array([0.0, 0.0]), m, 0.0)], np.array([[0.0, 0.0]]), np.array([h]), np.array([br]))
check("the whole height at the end of its ramp, less further on, none past it", up(0.0) == 6.0 and 2.0 < up(100.0) < 4.0 and up(250.0) == 0.0)
check("nothing by an end on the ground", up(0.0, h=0.3) == 0.0)
over_node = np.stack([np.arange(-8.0, 9.0, 4.0), np.zeros(5)], axis=1), np.full(5, 6.0), np.ones(5, bool)
node = lambda br: onto([(np.array([0.0, 0.0]), 30.0, 0.0)], *over_node[:2], br)
check("streets that meet under a bridge do not lead onto it", node(over_node[2]) == 0.0)
check("they do where the bridge ends", node(np.array([True, True, True, False, False])) > 4.0)
rng = np.random.default_rng(3)
some, roads_ = rng.uniform(-60.0, 60.0, (900, 2)), [np.cumsum(rng.uniform(-3.0, 3.0, (n, 2)), axis=0) + rng.uniform(-50.0, 50.0, 2) for n in (1, 9, 40, 200)]
far = [[np.hypot(*(ln - p).T) for ln in roads_] for p in some]
check("the points of the roads near an end are those of all of them looked at one by one", fx._lie_on(some, roads_, 3.0) == [
    (n, m, int(np.argmin(d))) for n, by in enumerate(far) for m, d in enumerate(by) if d.min() <= 3.0]
    and len(fx._lie_on(some, roads_, 3.0)) > 50 and fx._lie_on(some[:0], roads_, 3.0) == fx._lie_on(some, [], 3.0) == [])
# (on whole metres: points at exactly the reach, several of a line equally near, the same point twice, boxes that only touch)
roads_ = [rng.integers(-12, 13, (n, 2)) * 1.0 for n in (1, 2, 7, 30, 60, 90)]
some = rng.integers(-14, 15, (400, 2)) * 1.0
far = [[np.hypot(*(ln - p).T) for ln in roads_] for p in some]
check("also where two are equally near and at exactly the reach", any(d.min() == 3.0 for by in far for d in by)
      and any((d == d.min()).sum() > 1 and d.min() <= 3.0 for by in far for d in by) and fx._lie_on(some, roads_, 3.0) == [
          (n, m, int(np.argmin(d))) for n, by in enumerate(far) for m, d in enumerate(by) if d.min() <= 3.0])
check("whether another point is near one", all(fx._meets(some[:n], r).tolist() == [
    bool((np.hypot(*(some[:n] - p).T) <= r).sum() > 1) for p in some[:n]] for n in (0, 1, 2, 60, 400) for r in (0.0, 1.0, 5.0)))
check("the lines whose box touches a box", all(fx._by(fx._corners(roads_), p, p + w) == [
    m for m, ln in enumerate(roads_) if (ln.min(0) <= p + w).all() and (ln.max(0) >= p).all()] for p in some[:60] for w in (0.0, 1.0, 9.0))
    and fx._by(fx._corners([]), some[0], some[1]) == [])
a, b = roads_[2], roads_[3]
keys = [fx._digest(*q) for q in ((a, [b]), ([a], b), ([a, b],), (a, b), (a[:, ::-1], [b]), (a, [b], None), (a, [b], 0), (a, [b], False), (a[:-1], [b]))]
check("a key tells what it is made of apart, and is the same for a copy", len(set(keys)) == len(keys) and fx._digest(a.copy(), [b[:, :]]) == keys[0])

# an interchange is solved level by level: what lies under a bridge and what goes on from it may be solved after it
class Bare:
    frame, coarse = types.SimpleNamespace(enu_to_geodetic=lambda e, n, u: (np.asarray(n), np.asarray(e), u)), False

    def _z_raw(self, p):
        return np.zeros(len(p))

    def _coarse_ll(self, lonlat):
        return self.coarse


def way(xy, br, level, streets=()):
    """a chain as Earth's carriageways make it, with what the parts before know of it"""
    global SAMPLE
    SAMPLE, had = (xy, None, np.zeros(len(xy), int), br, None), fx._streets_under
    fx._streets_under = lambda *a: list(streets)
    cw.sample([("k", xy, bool(br.any()), "trunk", "r", level, 5.0)], [])
    fx._streets_under = had
    w_, n = cw.weights(br, None), len(xy)
    return dict(climbs=True, t=np.zeros(n), w=w_, grade=0.06, K=25.0, lo=np.full(n, -np.inf), hi=np.full(n, np.inf), tag=next(tags))


r_was, sys.modules["roads"] = sys.modules["roads"], types.SimpleNamespace(
    deck_depth=lambda span: 1.0, geom_span=lambda lines: 30.0, FACTS_SHORT_S=10.0,
    _crossings_by=lambda tun, lines: [[(0, 120.0, np.array([120.0, 0.0]))] if abs(ln[0, 0] - 120.0) < 1 else [] for ln in lines])
sys.modules["grading"].CW_HEADROOM_M, sys.modules["grading"].ROAD_LIFT, cw.COUPLE_M = 6.0, 0.0, 1.0
sys.modules["grading"]._cw_level = lambda q: q[5]
along_x, on_deck = np.stack([np.arange(61) * 4.0, np.zeros(61)], axis=1), np.ones(61, bool)
along_y = np.stack([np.full(61, 120.0), np.arange(-30, 31) * 4.0], axis=1)


def region(*rows):
    fx._who.region, fx._who.table, fx._who.chains, fx._who.solved = (Bare(), 1), {}, [], {}
    return [way(*q) for q in rows]


bores, bores_of = [], fx._bores
fx._bores = lambda pl, lo, hi: bores
first, later_ = region((along_x, on_deck, 1.0), (along_y, ~on_deck, 0.0))
z = cw.solve([first], diagnostics={})
check("a bridge rises over a motorway that is solved after it", abs(z[0][30] - 7.0) < 1e-6)
first, later_ = region((along_x, on_deck, 1.0), (along_y, ~on_deck, 0.0))
z = cw.solve([first, later_], diagnostics={})
check("one solved with it is Earth's to clear", z[0].max() == 0.0)
# two that cross on the ground: at one height, if the bridges have their room with that
for blocked, want in ((), 1), ((1,), 0):
    first, later_ = region((along_x, ~on_deck & on_deck, 0.0), (along_y, ~on_deck & on_deck, 0.0))
    fx._who.table["flats"] = [(along_x, 30, along_y, 30)]
    no_ties[:] = blocked
    del tied[:]
    cw.solve([first, later_], [(0, 30, 1, 30, "eq", 0.0)], diagnostics={})
    check("two roads that cross on the ground are asked to be at one height" if want else "but not where a bridge would lose its room by it",
          max(tied) == want)
del no_ties[:]
far_street = dict(at=np.array([50]), z=0.0, clear=6.0, ends=[])
first, later_ = region((along_x, on_deck, 2.0), (along_y, on_deck, 1.0, [far_street]))
z = cw.solve([first], diagnostics={})
check("over a lower bridge as high as that one comes to from what it crosses near by", abs(z[0][30] - (6.0 - fx.JOINT_RUN * (80.0 - fx.UNDER_RUN_M) + 7.0)) < 1e-6)
first, later_ = region((along_x, on_deck, 2.0), (along_y, np.arange(61) != 40, 1.0, [far_street]))
z = cw.solve([first], diagnostics={})
check("not from what the next bridge of that road crosses", abs(z[0][30] - 7.0) < 1e-6)
going_on = np.stack([240.0 + np.arange(41) * 4.0, np.zeros(41)], axis=1)
under_it = dict(at=np.array([10]), z=0.0, clear=6.0, ends=[])
first, later_ = region((along_x, on_deck, 1.0), (going_on, np.ones(41, bool), 1.0, [under_it]))
z = cw.solve([first], diagnostics={})
check("where one goes on from it that is solved later it is as high as that one needs", abs(z[0][60] - (6.0 - 40.0 * fx.JOINT_RUN)) < 1e-6)
z = cw.solve([later_], diagnostics={})
check("which then clears its own street", z[0][10] >= 6.0 - 1e-6)
# a road on the ground from whose end another one goes up to a bridge
for bridge_from, asks, want in ((8, 6.0, 6.0 - 40.0 * fx.GROUND_RUN - 1.6), (8, 4.0, 4.0 - 40.0 * fx.GROUND_RUN), (30, 6.0, None)):
    first, later_ = region((along_x, ~on_deck, 0.0), (going_on, np.arange(41) >= bridge_from, 1.0,
                                                      [dict(at=np.array([bridge_from + 2]), z=0.0, clear=asks, ends=[])]))
    z = cw.solve([first], diagnostics={})
    want = min(4.0 - 40.0 * fx.GROUND_RUN + (asks - 4.0), fx.GROUND_UP_M) if want is not None else 0.0
    check({6.0: "a road's end on the ground rises for the bridge soon after it, so far", 4.0: "no more than that needs"}[asks] if bridge_from == 8
          else "for one far off it stays", abs(z[0][60] - want) < 1e-6)
# where a trunk road ends among the streets the ground holds it: what flattens its line lifted or dug its end 2.5 m on a slope of 6 %
on_ground, half_way = np.zeros(61, bool), np.arange(61) > 40
for what, br, others, want in (("a trunk road's two ends among the streets are held to the ground", on_ground, (), (True, True)),
                               ("not one from which another goes on", on_ground, (going_on,), (True, False)),
                               ("one where another leads back the same way is", on_ground, (going_on * [-1.0, 1.0] + [480.0, 0.0],), (True, True)),
                               ("not one that meets another on its way", on_ground, (np.stack([np.full(41, 240.0), np.arange(-20, 21) * 4.0], axis=1),), (True, False)),
                               ("nor one on a bridge", half_way, (), (True, False))):
    first, *more_ = region((along_x, br, 0.0), *((o, np.zeros(len(o), bool), 0.0) for o in others))
    del given[:]
    cw.solve([first, *more_], diagnostics={})
    w_ = np.asarray(next(c["w"] for c in given if c["w"].xy is along_x))
    check(what, (w_[0] == fx.OPEN_END_W, w_[-1] == fx.OPEN_END_W) == want and w_[1:-1].max() == 1.0)
# a viaduct that begins at a tunnel's mouth
bores[:] = [(np.array([[-300.0, 0.0], [0.0, 1.0]]), [])]
first, = region((along_x, on_deck, 1.0))
del given[:]
cw.solve([dict(first, t=np.full(61, 9.0))], diagnostics={})
check("a viaduct is held to the ground at a tunnel's mouth, not at its other end", (given[0]["w"][0], given[0]["t"][0]) == (fx.OPEN_END_W, 0.0)
      and given[0]["w"][-1] == 0 and given[0]["t"][-1] == 9.0)
bores[:] = []


# a motorway that climbs a hill steeper than its class allows
def grade_(t, own=0.06):
    c, = region((np.stack([np.arange(200) * 4.0, np.zeros(200)], axis=1), np.zeros(200, bool), 0.0))
    del given[:]
    cw.solve([dict(c, t=np.asarray(t, float), grade=own)], diagnostics={})
    return round(given[0]["grade"], 6)


cw.LIMITS = {"motorway": (0.05, 30.0)}
hill = np.arange(200) * 0.28
check("a motorway may be as steep as the hill it climbs", grade_(hill) == grade_(hill, 0.05) == 0.077)
check("within what there is in life", grade_(hill * 3) == 0.14 and grade_(hill * 3, 0.05) == 0.085)
check("a hump of the elevation data gives it no more than its class's", grade_(np.where(np.abs(np.arange(200) - 100) < 12, 6.0, 0.0)) == 0.06)
Bare.coarse = True
check("nor does a hill of the coarse data, which a new road cuts through", grade_(hill, 0.05) == 0.05)
Bare.coarse = False
# a joint, a bridge solved with it, and the next storey's bridge, which goes on from the joint over that one
to_it = np.stack([np.arange(-40, 1) * 4.0, np.zeros(41)], axis=1)
for upper, room_, want in ((3.0, 6.0, 7.0 - 120.0 * fx.JOINT_RUN), (1.0, 6.0, None), (3.0, 30.0, None)):
    first, low_, late_ = region((to_it, np.ones(41, bool), 2.0), (along_y, on_deck, 2.0), (along_x, on_deck, upper))
    sys.modules["grading"].CW_HEADROOM_M = room_
    del seen[:]
    z = cw.solve([dict(first, climbs=False, forks=True), dict(low_, climbs=False)], diagnostics={})
    got = [c[5] for c in seen[-1] if c[:5] == (0, 40, 1, 30, "ge")]
    check("a joint is as high over a bridge solved with it as the next storey's needs" if want is not None else "not for one that passes under it"
          if upper < 2 else "where that has no answer the region is solved as before", got == [] if want is None else len(got) == 1 and abs(got[0] - want) < 1e-6)
sys.modules["grading"].CW_HEADROOM_M = 6.0
first, = region((along_x, on_deck, 1.0, [dict(under_it, at=np.array([30]))]))
z = cw.solve([dict(first, w=np.ones(61))], diagnostics={})
check("a chain that is all bridge, to which Earth gives new weights, keeps its streets", abs(z[0][30] - 6.0) < 1e-6)
# the elevation has the upper bridge, not the ground: a lower one is as high as its road before and past it
class Seen(Bare):
    def _z_raw(self, p):
        return np.where(np.hypot(*np.asarray(p).T - 0.0) > 1e9, 0.0, np.where(np.abs(np.asarray(p)[:, 1]) < 20.0, 9.0, 0.0))


first, later_ = region((along_x, on_deck, 2.0), (along_y, np.abs(np.arange(61) - 30) < 15, 1.0))
fx._who.region = (Seen(), 1)
z = cw.solve([first], diagnostics={})
check("over a lower bridge the elevation does not show", abs(z[0][30] - 7.0) < 1e-6)
# what is solved in a region with a ramp that has no answer is known to what is solved after it
first, later_ = region((along_x, on_deck, 1.0), (along_y, ~on_deck, 0.0))
fx._who.ordinary = []
cw.solve([no_way, later_], diagnostics={})
check("the rest of such a region is known to those after it", id(along_y) in fx._who.solved and len(fx._who.ordinary) == 1)
# bridges that meet over a motorway meet nothing on it
fork_ = [np.stack([240.0 + np.arange(20) * 4.0 * a, np.arange(20) * 4.0 * b], axis=1) for a, b in ((1.0, 0.0), (0.6, 0.8))]
low_y = np.stack([np.full(61, 240.8), np.arange(-20, 41) * 4.0 + 1.0], axis=1)
cw.branch_ties, real_ties = cw.branch_ties, None
for nodes, brs, want in ((low_y, (0, 1, 1), 0), (np.r_[low_y, [[240.0, 0.0]]], (0, 1, 1), 1), (low_y, (0, 1, 0), 1), (low_y, (1, 1, 1), 1)):
    under_w, one_w, two_w = region((low_y, np.full(61, bool(brs[0])), 0.0), (fork_[0], np.full(20, bool(brs[1])), 1.0), (fork_[1], np.full(20, bool(brs[2])), 1.0))
    fx._who.table["nodes"] = {id(low_y): (low_y, nodes)}
    got = cw.branch_ties([low_y, *fork_], [np.full(len(x), bool(b)) for x, b in zip((low_y, *fork_), brs)])
    check(("bridges that meet over a motorway are not joined to it", "but where that has a point there", "nor one bridge's end by it on the ground",
           "nor over a bridge")[[(0, 1, 1), (0, 1, 1), (0, 1, 0), (1, 1, 1)].index(brs) + (want and brs == (0, 1, 1))], len(got) == want)
under_w, one_w, two_w = region((low_y, np.zeros(61, bool), 0.0), (fork_[0], np.ones(20, bool), 1.0), (fork_[1], np.ones(20, bool), 1.0))
fx._who.table["nodes"] = {id(low_y): (low_y, low_y)}
cw.branch_ties([low_y, *fork_], [np.zeros(61, bool), np.ones(20, bool), np.ones(20, bool)])
z = cw.solve([one_w], diagnostics={})
check("they are kept over it", abs(z[0][0] - 7.0) < 1e-6)
fx._who.region = fx._who.table = fx._who.chains = None
fx._who.ordinary = None
fx._bores = bores_of
sys.modules["roads"] = r_was
fx._who.solved = None
sys.modules["grading"] = g_was

# 1. the same road is long in every cell or in none
import collections  # noqa: E402
Key = collections.namedtuple("Key", "z x y")
n = 1 << 14
lon = lambda x: x / n * 360.0 - 180.0


def table(x0, x1):
    return {"ids": np.array(["r"]), "lonlat": np.array([[lon(x0), 0.0], [lon((x0 + x1) / 2), 0.0], [lon(x1), 0.0]]),
            "coord_off": np.array([0, 3]), "ring_off": np.array([0, 1]), "part_off": np.array([0, 1])}


same = {bool(fx._long(table(100.0, 107.0), Key(14, x, n // 2))) for x in range(100, 108)}
check("a road of 7 tiles is long from its middle too", same == {True})
check("one of 4 tiles is not", not fx._long(table(100.0, 104.0), Key(14, 100, n // 2)))


# 10. the streets that go down to a tunnel
sys.modules["grading"] = types.SimpleNamespace(UNDER_FLAT_M=4.0)
rm = types.ModuleType("roads")


def crossings_by(tun, lines):
    """as Earth's: per line [(tun line, m along it, the point)]"""
    out = []
    for b in lines:
        hits = []
        for n_, a in enumerate(tun):
            m = 0.0
            for u, v in zip(a[:-1], a[1:]):
                for p, q in zip(b[:-1], b[1:]):
                    d, e = v - u, q - p
                    k = d[0] * e[1] - d[1] * e[0]
                    if a is not b and abs(k) > 1e-9:
                        t, w_ = ((p - u)[0] * e[1] - (p - u)[1] * e[0]) / k, ((p - u)[0] * d[1] - (p - u)[1] * d[0]) / k
                        if 0 <= t < 1 and 0 <= w_ < 1:
                            hits.append((n_, m + t * np.hypot(*d), u + t * d))
                m += np.hypot(*(v - u))
        out.append(hits)
    return out


rm._crossings_by = crossings_by
sys.modules["roads"] = rm
line = lambda *q: np.array(q, float)

# 11. which streets a motorway's bridge crosses, and where they lead
rm.deck_depth, rm.geom_span = lambda span: 1.2, lambda lines: 30.0
g_was, sys.modules["grading"] = sys.modules["grading"], types.SimpleNamespace(UNGRADED=("steps",), ROAD_LIFT=0.04, APPROACH_TOUCH_M=2.5, APPROACH_MAX_RUN=320.0)
cw.family = lambda c: c if c in ("motorway", "trunk", "trunk_link") else None


class Streets:
    ground = [(line((120, -100), (120, 100)), 3.5, "secondary"), (line((120, 100), (120, 250)), 3.5, "secondary"),
              (line((120, 250), (120, 900)), 3.5, "secondary"), (line((1.5, -50), (1.5, 50)), 3.5, "tertiary"),
              (line((60, -50), (60, 50)), 1.5, "footway"), (line((80, -50), (80, 50)), 8.0, "trunk")]

    frame = types.SimpleNamespace(enu_to_geodetic=lambda e, n, u: (np.asarray(n), np.asarray(e), u))
    begins = None

    def _cell_enu(self, k):
        return dict(ground=self.ground, ends=np.array([[0.0, 0.0], [240.0, 0.0]] if self.begins is None else [[0.0, 0.0], [240.0, 0.5]]),
                    end_of=[0, 0 if self.begins is None else 1], bridge_cls=["trunk_link", self.begins], bridges=[None, None])

    def _z_raw(self, p):
        return np.asarray(p)[:, 1] / 100.0

    def _end_lift_raw_calc(self, e):
        return (5.0, [], []) if fx._who.asks else None


cells_at, fx._cells_at, fx._who.table = fx._cells_at, lambda pl, lo, hi: [0], {}
sys.modules["grading"]._cw_level = lambda q: 1.0
air_joint, fx._air_joint = fx._air_joint, lambda pl_, e: None
levels_of, fx._levels = fx._levels, lambda pl_, lines, bs: []
tubes, tunnels_of = [], fx._tunnels
fx._tunnels = lambda pl_, lo, hi: tubes
xy = np.stack([np.arange(61) * 4.0, np.zeros(61)], axis=1)
rows = fx._streets_under(Streets(), [("k", line((0, 0), (240, 0)), True, "trunk_link", "r")], [(0, False)], (xy, None, np.zeros(61, int), np.ones(61, bool), None))
check("a motorway's bridge knows the street under it, not one by its end, a path or its own kind", len(rows) == 1 and rows[0]["at"].tolist() == [29, 30, 31])
check("the room it needs over it", rows[0]["z"] == 0.0 and abs(rows[0]["clear"] - (fx.ROOM_M + 1.24)) < 1e-9)
check("and where the street leads, through its next piece", sorted((round(m), g) for _e, m, g in rows[0]["ends"]) == [(100, -1.0), (100, 1.0), (250, 2.5)])
Streets.begins = "primary"
rows = [r for r in fx._streets_under(Streets(), [("k", line((0, 0), (240, 0)), False, "trunk", "r")], [(0, False)], (xy, None, np.zeros(61, int), np.zeros(61, bool), None))]
check("a motorway that goes on as a street with a bridge right there rises to it", [(r["at"].tolist(), r["z"], r["clear"], r["ends"]) for r in rows] == [([60], 0.0, 5.0, [])]
      and not getattr(fx._who, "asks", False))
Streets.begins = "motorway"
rows = fx._streets_under(Streets(), [("k", line((0, 0), (240, 0)), False, "trunk", "r")], [(0, False)], (xy, None, np.zeros(61, int), np.zeros(61, bool), None))
check("not to its own bridge", rows == [])


# a road the map has in a tunnel under the bridge
class Bore(Streets):
    ground, begins = [], None


def under_it(*lines):
    tubes[:], fx._who.table = [(("t%d" % n, "0"), ln, None, []) for n, ln in enumerate(lines)], {}
    return [(r["at"].tolist(), round(r["z"], 6), round(r["clear"], 2)) for r in
            fx._streets_under(Bore(), [("k", line((0, 0), (240, 0)), True, "trunk_link", "r")], [(0, False)], (xy, None, np.zeros(61, int), np.ones(61, bool), None))]


passage = line((160, -10), (160, 30))
check("a street in a short tunnel under a bridge has its room there, over the line between its mouths", under_it(passage) == [([39, 40, 41], 0.0, 6.24)])
Bore.ground = [(line((150, 15), (170, 15)), 3.5, "residential")]
check("over one that goes under the ground's roads too the bridge keeps off the ground", under_it(passage) == [([39, 40, 41], 0.0, 0.0)])
Bore.ground = []
check("and so over one the map has in pieces", under_it(passage, line((160, 30), (160, 130))) == [([39, 40, 41], 0.0, 0.0)])
check("a tunnel that begins under the bridge or by its end is none of those", under_it(line((160, -2), (160, 30)), line((1.5, -20), (1.5, 30))) == [])
tubes[:], fx._who.table = [], {}

fx._air_joint, fx._levels = air_joint, levels_of


# where a motorway's bridge goes on as a street's in the air
class Fork:
    kind = "primary_link"

    def _cell_enu(self, k):
        return dict(ends=[[0.0, 0.0], [90.0, 0.0]], end_of=[0, 0], bridge_cls=[self.kind], bridges=["its bridge"])


had = fx._levels, fx._bridge_z
fx._levels, fx._bridge_z = (lambda pl_, lines, bs: [(ln, "primary_link", 2.0) for ln in lines]), (lambda pl_, b, e, least=False: 8.5 if least and fx._who.asks else 0.0)
check("a motorway's bridge from which a street's goes on in the air is as high as that one needs", fx._air_joint(Fork(), np.zeros(2)) == 8.5
      and not getattr(fx._who, "asks", False))
check("not where nothing goes on", fx._air_joint(Fork(), np.array([40.0, 0.0])) is None)
Fork.kind = "trunk_link"
check("nor where its own kind does", fx._air_joint(Fork(), np.zeros(2)) is None)


class Stack(Streets):
    """a street's bridge along x = 160 under the motorway's"""
    ground, begins = [], None

    def _cell_enu(self, k):
        return dict(super()._cell_enu(k), bridges=[line((160, -60), (160, 60))])


fx._levels = lambda pl_, lines, bs: [(ln, "secondary", 1.0) for ln in lines]
fx._bridge_z, fx._air_joint = (lambda pl_, b, e, least=False: 6.0), lambda pl_, e: None
sys.modules["grading"]._cw_level = lambda q: q[5]
top_, fx._who.table = [("k", line((0, 0), (240, 0)), True, "trunk_link", "r", 2.0)], {}
rows = [r for r in fx._streets_under(Stack(), top_, [(0, False)], (xy, None, np.zeros(61, int), np.ones(61, bool), None)) if r["clear"]]
check("a street's bridge of a lower level under it counts like a street", [(r["at"].tolist(), r["z"], round(r["clear"], 2)) for r in rows] == [([39, 40, 41], 6.0, 6.24)])
rows = fx._streets_under(Stack(), [top_[0][:5] + (1.0,)], [(0, False)], (xy, None, np.zeros(61, int), np.ones(61, bool), None))
check("not one of its own level", [r for r in rows if r["clear"]] == [])
fx._levels, fx._bridge_z = had
fx._air_joint = air_joint
fx._tunnels = tunnels_of
fx._cells_at, fx._who.table, sys.modules["grading"] = cells_at, None, g_was


# 4. the open pieces of tunnels at a motorway
class Sections:
    frame = types.SimpleNamespace(geodetic_to_enu=lambda la, lo, u: (np.asarray(lo), np.asarray(la), u))

    def _tunnel_sections(self, feats):
        return [("street:0", 0, line((100, -20), (100, 20)), None, False), ("m1:0", 0, line((-20, -1.2), (10, 0.3)), None, False),
                ("m2:0", 0, line((50, -30), (50, 0.3)), None, False), ("deep:0", 0, line((200, -20), (200, 20)), None, True)]


class Feats:
    attrs, ids = {"class": ["motorway"]}, ["m1"]

    def __len__(self):
        return 1


rm.quick_ground_parts = lambda feats, i: [[(0, 0), (300, 0)]]
sys.modules["grading"].Sections = Sections
fx._trenches()
left = [t[0] for t in Sections()._tunnel_sections(Feats())]
check("a street's open tunnel is no trench across the motorway", "street:0" not in left and "deep:0" in left)
check("the motorway keeps its own way into its tunnel, and so does a slip road that starts there", left[:2] == ["m1:0", "m2:0"])
del sys.modules["grading"].Sections
tube, west, east = line((-20, 0), (20, 0)), line((-300, 0), (-20, 0)), line((20, 0), (300, 0))
side, high = line((60, 0), (60, 200)), line((0, -200), (0, 200))
net = fx._Net([(west, True), (east, True), (side, False)], [tube], [high], 1.0)
prof = {}
for n_, (r, a, ln, m) in enumerate(net.pieces[:net.first]):
    s_ = np.linspace(0.0, m, int(m) + 1)
    prof.setdefault(r, []).append((a, s_, net.drop(n_, s_, 5.0)))
flat = {r: (np.concatenate([a + s_ for a, s_, _d in sorted(q, key=lambda v: v[0])]), np.concatenate([d for _a, _s, d in sorted(q, key=lambda v: v[0])])) for r, q in prof.items()}
steep = lambda r: np.abs(np.diff(flat[r][1])[np.diff(flat[r][0]) > 0]).max()
check("both ends of the street are at the tunnel's floor", abs(flat[0][1][-1] + 5) < 1e-6 and abs(flat[1][1][0] + 5) < 1e-6)
check("and it climbs out no steeper than its ramps may be", steep(0) <= fx.DIVE_GRADE + 1e-3 and steep(1) <= fx.DIVE_GRADE + 1e-3)
check("to the ground, and not below it again", flat[1][1][-1] == 0 and flat[0][1][0] == 0 and flat[1][1].max() <= 0)
at = lambda r, m: float(np.interp(m, *flat[r]))
check("a street that ends in the middle of it goes down with it", abs(at(2, 0) - at(1, 40)) < 1e-6 and at(2, 0) < -1)
check("and climbs back, steeper", fx.DIVE_GRADE < steep(2) <= fx.DIVE_SIDE + 1e-3 and flat[2][1][-1] == 0)
net = fx._Net([(west, True), (east, True), (side, False)], [tube], [high, line((80, -200), (80, 200))], 1.0)
low = [net.drop(n_, np.linspace(0, p[3], 99), 5.0) for n_, p in enumerate(net.pieces[:net.first]) if p[0] == 1]
check("a bigger road across it stays where it is", abs(low[0][0] + 5) > 1 or low[-1][-1] == 0)
check("and so does the street beyond it", max(-d.min() for d in low[-1:]) == 0)

# a tunnel in two pieces: its floor runs straight from mouth to mouth
rm.CHAIN_JOIN_M = 1.5


class Tunnels:
    raw, ends = True, None

    def _chain_pins(self, comp, pool, ground):
        return {"a": (math.nan, 9.0), "b": (9.0, math.nan)}

    def _ends_ground(self, xy):
        return np.where(np.asarray(xy)[:, 0] < 50, GRADED[0], GRADED[1])

    def _raw_ground(self, xy):
        return np.full(len(xy), 10.0)


rm.TunnelProfiles = Tunnels
fx._floors()
pool = {"a": (None, line((0, 0), (40, 0))), "b": (None, line((40.5, 0), (100.5, 0)))}
GRADED = (4.0, 6.0)
pins = Tunnels()._chain_pins(["b", "a"], pool, {})
check("a tunnel in two pieces has no hump at their joint", abs(pins["a"][1] - 4.8) < 1e-9 and abs(pins["b"][0] - 4.8) < 1e-9)
check("its mouths are the street's", math.isnan(pins["a"][0]) and math.isnan(pins["b"][1]))
GRADED = (10.0, 9.8)
check("one its street does not go down to stays Earth's", Tunnels()._chain_pins(["b", "a"], pool, {})["a"][1] == 9.0)


# ... and a mouth that opens on a motorway's bridge is as high as that bridge
class Viaduct:
    frame = types.SimpleNamespace(geodetic_to_enu=lambda la, lo, h: (np.asarray(lo), np.asarray(la), np.asarray(h)))
    _cw_cell_parts = lambda self, k: [("v", line((0, 0), (0, -200)), True, "motorway", "v", 1.0, 5.0), ("g", line((100, 0), (300, 0)), False, "motorway", "g", 0.0, 5.0)]
    _cw_z_at = lambda self, ln, pts, fid: np.full(len(pts), 7.5)


Tunnels.frame = types.SimpleNamespace(enu_to_geodetic=lambda e, n, h: (n, e, h), geodetic_to_enu=Viaduct.frame.geodetic_to_enu)
g_floors, cells_at = sys.modules["grading"], fx._cells_at
sys.modules["grading"] = types.SimpleNamespace(CW_ON=True, _ACTIVE_STORE=types.SimpleNamespace(planners_of=lambda la, lo: [(Viaduct(), [0])]))
fx._cells_at = lambda pl, lo, hi: [0]
cw.COUPLE_M = 2.5
bored = Tunnels()
bored.ends = lambda la, lo: None
check("a tunnel's mouth that opens on a motorway's bridge is as high as that", bored._ends_ground(line((0, 1), (100, 0))).tolist() == [7.5, 9.8])
sys.modules["grading"], fx._cells_at = g_floors, cells_at

# an underpass mapped from edge to edge of the road above
M = 111320.0
rm._STEP_SKEW, rm.PORTAL_EXTEND_MAX_M, rm.PORTAL_JOIN_M, rm.PORTAL_CLEAR_M, rm.PORTAL_CLASSES = 1, 25.0, 1.5, 1.0, {"primary"}
sys.modules["roadmesh"] = types.SimpleNamespace(TUNNEL_SHOULDER=0.5, PORTAL_FRAME=0.6)
sys.modules["grading"].T_MAX, sys.modules["grading"].SHOULDER_M = 12.0, 1.0


class Layer:
    """a street along x, 200 m, and the roads across it at the given x"""

    def __init__(self, *across):
        self.lines = [line((0, 0), (200, 0)) / M] + [line((x, -50), (x, 50)) / M for x in across]
        self.ids = ["street"] + ["over%d" % x for x in across]

    def parts(self, i):
        return [[self.lines[i]]]


spec = types.SimpleNamespace(cls="primary", width=20.0)
sys.modules["grading"].shoulder = lambda sp: 1.0
rm._level_steps, rm._clear_end = lambda feats, idx, inputs, steps, lidar=None: [list(r) for r in inputs], None
rm._single_ring = lambda f, i: f.lines[i]
rm.tunnel_specs = lambda f: [types.SimpleNamespace(cls="secondary", width=7.0)] + [None] * (len(f.ids) - 1)
rm._feature_boxes = lambda f: np.array([np.r_[ln.min(0), ln.max(0)] for ln in f.lines])
rm._road_specs_kept = lambda f: rm.tunnel_specs(f)[:1] + [spec] * (len(f.ids) - 1)
rm.raw_level_ranges, rm.ground_ranges, rm.sub_polylines = lambda f, j: [], lambda r: r, lambda rings, ranges: rings
rm._crosses = lambda a, b: bool(crossings_by([a], [b])[0])
sys.modules["gradesep"] = types.SimpleNamespace(DEM_ZOOM=15, _dem=lambda md: md)     # (not loaded to its end: it loads roads first)
rm.TUNNEL_OPEN_COVER = 4.0
fx._mouths()
check("the parts of roads go in while gradesep is still loading", rm._level_steps.__module__ == fx.__name__)
sys.modules["gradesep"].neighbours_hook = lambda md, key, joins=None: types.SimpleNamespace(key=key)
fx._asks()
check("a cell's look around knows the map data it asks", sys.modules["gradesep"].neighbours_hook("the map", "cell").md == "the map")
longer = lambda f, *r: [tuple(round(v * 200) for v in q[:2]) for q in rm._level_steps(f, [0], [[(a, b, "tunnel") for a, b in r]], 1)[0]]
check("a tunnel starts where there is room for its portal", longer(Layer(100), (0.45, 0.55)) == [(78, 122)])
check("one with nothing over it is as mapped", longer(Layer(150), (0.2, 0.3)) == [(40, 60)])
check("two with no street left between them are one", longer(Layer(66, 106), (0.3, 0.36), (0.5, 0.56)) == [(44, 128)])
check("two well apart stay two", longer(Layer(40, 160), (0.17, 0.23), (0.77, 0.83)) == [(18, 62), (138, 182)])


# one whose mouth lies under a road that crosses it at a sharp angle and runs on beside it, on flat ground and in a hill
def beside(hill, away=8.0, md=True):
    """what is left of the tunnel at 95..105 m under such a road, away m from the street 25 m on; hill: m of ground over it"""
    f = Layer(100)
    f.lines[1] = line((80, -40), (100, 0), (125, away), (200, away + 1)) / M
    ground = lambda la, lo, zoom: 100.0 + hill * np.clip(1.0 - np.abs(np.asarray(lo) * M - 90.0) / 15.0, 0.0, 1.0)
    f._bnge_neighbours = sys.modules["gradesep"].neighbours_hook(types.SimpleNamespace(sample=ground) if md else None, "cell")
    return longer(f, (0.475, 0.525))


check("one with a road over its mouth wherever that is, on flat ground, is a crossing on the ground", beside(0.0) == beside(3.0) == [])
check("one in a hill stays a tunnel", len(beside(12.0)) == 1)
check("so does one whose mouth comes clear of the road", len(beside(0.0, 50.0)) == 1)
check("and one where the ground is not known", len(beside(0.0, md=False)) == 1)


# the ground over a curved tunnel, and the road over it
class Part:
    def __init__(self, xy, z, half=3.0, rank=1):
        self.xy, self.z, self.road_half, self.widen, self.rank = np.array(xy, float), np.array(z, float), half, None, rank
        self.bbox = tuple(np.r_[self.xy.min(0) - 9, self.xy.max(0) + 9])


class Planner:
    covers = {"c": [(line((0, 0), (40, 0), (40, 40)), 5.0)]}
    cells = {"c": [("f~tunnel1m0", Part([(0, 0), (4, 0)], [90, 90])), ("f~tunnel1m1", Part([(40, 36), (40, 40)], [92, 92]))]}
    lock, quad, bare = __import__("threading").RLock(), None, 99.0

    def _clip_quad(self, k):
        return self.quad

    def _z_raw(self, p):
        return np.full(len(p), self.bare)

    def _over_tunnels(self, e, n_, keys=None):
        return (np.abs(np.asarray(n_)) < 5.0) & (np.asarray(e) > 1.0) & (np.asarray(e) < 39.0)

    def _zones_of(self, covers, keys):
        return [z for v in covers.values() for z in v]

    def apply(self, lat, lon, base, lift=0.0, roads_only=False, planned_only=False, pinned=False):
        return self._apply_cells(None, lat, lon, base, lift, roads_only, planned_only, pinned)

    def _apply_cells(self, keys, lat, lon, base, lift, roads_only, planned_only, pinned):
        own = np.where(np.abs(np.asarray(lat, float) - 20.0) < 3.0, 97.0, 91.0)     # (a road across at 97, the street's bed at 91)
        keep = self._over_tunnels(lat, lon)
        return own if keep is None else np.where(keep, base, own)


g_ = sys.modules["grading"]
g_._Planner, g_.TUNNEL_KEEP_IN_M, g_.TUNNEL_TAG = Planner, 1.0, "~tunnel"
fx._covers()
kept = Planner()._over_tunnels(np.array([42.0, 47.0, 37.0]), np.array([-2.0, -7.0, 9.0]))
check("the ground outside a tunnel's bend is kept, no more of it", kept.tolist() == [True, False, False])
got = Planner().apply(np.array([20.0, 10.0, 20.0]), np.array([0.0, 0.0, 9.0]), np.array([101.0, 101.0, 101.0]))
check("a road over a tunnel keeps its own bed, not the hill's top", got.tolist() == [97.0, 101.0, 97.0])
got = Planner().apply(np.array([20.0]), np.array([0.0]), np.array([95.0]))
check("a road over it above the bare ground is as Earth has it", got.tolist() == [95.0])
Planner.cells["c"][0][1].z += 6
got = Planner().apply(np.array([20.0]), np.array([0.0]), np.array([101.0]))
check("one too low for the tunnel does not cut into it", got.tolist() == [101.0])
Planner.cells["c"] += [("g#0", Part([(-30, 4.5), (30, 4.5)], [91, 91], 2.0)), ("h#0", Part([(10, -30), (10, 30)], [91, 91], 2.0))]
got = Planner().apply(np.array([30.0, 30.0, 10.0]), np.array([4.0, 1.0, 0.0]), np.array([101.0] * 3))
check("a street beside a longer tunnel keeps its own bed too", got[:2].tolist() == [91.0, 101.0])
check("one across it that lies too low rises as much as the tunnel needs, not to the bare ground", abs(got[2] - (96.0 - 4.0 * 10 / 80 + 5.2)) < 0.01)
Planner.cells["c"].append(("k#0", Part([(20, -30), (20, 30)], [97.3, 97.3], 2.0)))
Planner.cells["c"][0][1].z -= 6
got = Planner().apply(np.array([20.0, 22.5]), np.array([0.0, 0.0]), np.array([97.4, 97.4]))
check("the lanes over a mouth do not sag towards it", got.tolist() == [97.3, 97.0])
Planner.cells["c"].append(("m#0", Part([(19, -30), (19, 30)], [96.0, 96.0], 1.5, 2)))
got = Planner().apply(np.array([20.0, 21.0]), np.array([0.0, 0.0]), np.array([97.4, 97.4]))
check("nor does a small road stand on a bigger one's lanes there", got.tolist() == [97.0, 97.3])
Planner.covers = {"c": [(line((0, 0), (40, 0)), 5.0), (line((-30, 4.5), (10, 4.5)), 3.0)]}
Planner.cells = {"c": [("f~tunnel1m0", Part([(0, 0), (4, 0)], [90, 90])), ("f~tunnel1m1", Part([(36, 0), (40, 0)], [92, 92])),
                       ("g#0", Part([(9.8, 4.4), (10, 4.6), (35, 4.6)], [91, 91, 91], 2.0))]}
got = Planner().apply(np.array([12.0, 30.0]), np.array([4.2, 1.0]), np.array([101.0, 101.0]))
check("nor does the hill lie on a street that comes out of its own tunnel beside a longer one", got.tolist() == [91.0, 101.0])
Planner.cells["c"][2:] = [("g~tunnel1m1", Part([(6, 4.5), (10, 4.5)], [91, 91], 2.0))]
got = Planner().apply(np.array([9.5, 7.5]), np.array([4.5, 4.5]), np.array([101.0, 101.0]))
check("nor in its mouth, the ground over the tunnel stays", got.tolist() == [91.0, 101.0])
Planner.covers = {"c": [(line((0, 0), (40, 0)), 5.0)]}
mouths_ = [("f~tunnel1m0", Part([(0, 0), (4, 0)], [90, 90])), ("f~tunnel1m1", Part([(36, 0), (40, 0)], [92, 92]))]
Planner.cells = {"c": [*mouths_, ("r#0", Part([(20, -30), (20, -3)], [98.0, 98.0], 2.0))]}
Planner.quad = line((-50, -50), (50, -50), (50, -3), (-50, -3))
got = Planner().apply(np.array([20.0]), np.array([-3.5]), np.array([101.0]))
check("a road cut at its cell's border, the tunnel under it past that, has its bed there", got.tolist() == [98.0])
Planner.quad = None
got = Planner().apply(np.array([20.0]), np.array([-3.5]), np.array([101.0]))
check("one that ends there does not run over it", got.tolist() == [97.0])
Planner.cells = {"c": [mouths_[0], ("r#0", Part([(20, -30), (20, 30)], [97.3, 97.3], 2.0))]}
over_ = lambda: float(Planner().apply(np.array([20.0]), np.array([0.0]), np.array([101.0]))[0])
check("a road over a tunnel whose other mouth is not planned yet is judged by the ground there", abs(over_() - 99.7) < 0.1)
Planner.bare = 91.0
check("and keeps its bed where that is low enough", over_() == 97.3)
beside_ = lambda z: Planner.cells.update(c=[*mouths_, ("g#0", Part([(-30, 4.5), (30, 4.5)], [z, z], 2.0))]) or float(
    Planner().apply(np.array([30.0]), np.array([4.0]), np.array([101.0]))[0])
check("a street beside a tunnel keeps its bed where two cells' plans of it are 0.4 m apart", beside_(91.4) == 91.0 and beside_(92.0) == 101.0)


# the street's way down, in the planner's order: its heights, the rails beside it, each road's room, the plans cut in two
class Plan:
    def __init__(self, xy, z, half, abut=(False, False), cut=None, road_half=None):
        self.xy, self.z, self.half, self.road_half = np.array(xy, float), np.array(z, float), half, road_half
        self.abut, self.cut, self.widen, self.bank, self.rank, self.rid = tuple(abut), cut, None, None, 1, 1
        pad = half + 12.0
        self.bbox = tuple(np.r_[self.xy.min(0) - pad, self.xy.max(0) + pad])


def replan(p, xy, z, abut=None, cut=False):
    q = Plan(xy, z, p.half, p.abut if abut is None else abut, p.cut if cut else None, p.road_half)
    q.rank, q.rid, q.bank, q.widen = p.rank, p.rid, p.bank, p.widen
    return q


class Town:
    """streets {id: (line, class, half, rank)} on level ground at 100 m, the tunnels among them"""
    md, frame = None, Frame()

    def __init__(self, streets, *tubes, rails=()):
        self.streets, self.rails = streets, rails
        self.tubes = [((fid, "0"), ln, types.SimpleNamespace(cls=streets[fid + "w"][1]), [ln]) for fid, ln in tubes]
        self.plans = []
        for fid, (ln, _c, half, rank) in streets.items():
            s_ = np.linspace(0.0, fx._run(ln), 2 + int(fx._run(ln) / 4))
            p = Plan([fx._at(ln, v) for v in s_], np.full(len(s_), 100.0), half + 1.0, road_half=half)
            p.rank = rank
            self.plans.append((fid, p))

    def _clip_box(self, key, pad=0.0):
        return -400.0 - pad, -400.0 - pad, 400.0 + pad, 400.0 + pad

    def _cell_enu(self, k):
        return dict(ground=[(ln, half, c) for ln, c, half, _r in self.streets.values()], rail_ground=self.rails, ends=[],
                    ground_ids=[(fid, "0", (None, None)) for fid in self.streets])

    def _z_raw(self, p):
        return np.full(len(p), 100.0)

    def _under_ground(self, lines, smooth, at):
        return [100.0]

    def _cell_road_plans(self, k):
        return []

    def _lower_underpasses(self, key, plans):
        pass

    def _near_cell(self, ring, box):
        return [ring]

    def _make_cell_roads(self, key):
        self._lower_underpasses(key, self.plans)
        g_.hairpin_cores(self.plans, None, None)
        return "specs", self.plans, "ends"

    def _make_cell(self, key):
        plans = list(self._make_cell_roads(key)[1])
        for (fid, _j), ln, _spec, _mapped in self.tubes:
            p = Plan(ln, [95.0, 95.0], 4.5, road_half=4.5)
            p.rank, p.open_tunnel = 4, True
            plans.append((fid + g_.TUNNEL_TAG + "0", p))
        return plans, [], [], [], None

    def go(self):
        got = self._make_cell("cell")
        return {fid: [p for f, p in got[0] if f == fid] for fid, _p in got[0]}


g_.Town, g_._caught, g_.hairpin_cores = Town, lambda e: print("     raised", repr(e)), lambda plans, specs, frame: plans
g_.JUNCTION_RANK = {"service": 1, "residential": 2, "tertiary": 3, "secondary": 4, "primary": 5, "trunk": 6}
g_.UNGRADED, g_.UNDER_NODE_M, g_.UNDER_NEAR_M, g_.SHOULDER_M, g_.UNDER_SEA_ON = (), 1.0, 60.0, 1.0, False
g_.GRADE_RANK_NONE, g_.RANK_SIDE_FADE_M, g_._replan = -1, 8.0, replan
g_.set_widen = lambda p, w: setattr(p, "widen", w)
rm.MAJOR_LOW_H, rm.CONCRETE_WALL_CLASSES = 5.0, {"trunk", "primary", "secondary"}
sys.modules["railroadseam"] = types.SimpleNamespace(couple=lambda xy, z, half, roads_, *a, **k: roads_)
sys.modules["seatiles"] = types.SimpleNamespace(SEA_E=0.0)
sys.modules["revisit"], rm.FACTS_SHORT_S = types.SimpleNamespace(scope=Scope, fault=fault, carry=carry), 10.0
fx._cells_at, fx._tunnels, fx._joint_z = lambda pl, lo, hi: [0], lambda pl, lo, hi: pl.tubes, lambda pl, pt: None
fx._dives()
deep = lambda q, x: min(float(np.interp(x, p.xy[:, 0], p.z)) for p in q if p.xy[0, 0] <= x <= p.xy[-1, 0]) - 100.0
sec, prim = ("secondary", 3.5, 4), ("primary", 5.5, 5)
town = lambda **more: {"aw": (line((-300, 0), (-20, 0)),) + sec, "ae": (line((20, 0), (300, 0)),) + sec,
                       "top": (line((0, -200), (0, 200)), "trunk", 8.0, 6), **more}
hole = ("a", line((-20, 0), (20, 0)))
got = Town(town(), hole).go()
check("a street goes down to its tunnel, the road over it stays", abs(deep(got["ae"], 20) + 6) < 0.1 and got["top"][0].z.min() == 100)
check("in its cutting it is a plan without a rank, before it one with", [p.rank for p in got["ae"]] == [-1, 4]
      and got["ae"][0].z.max() > 99.0 and got["ae"][1].z.min() > 99.0 and np.allclose(got["ae"][0].xy[-1], got["ae"][1].xy[0]))
check("and its tunnel's own floor too", [p.rank for p in got["a~tunnel0"]] == [-1])
steepest = lambda q: max(float(np.abs(np.diff(p.z) / np.hypot(*np.diff(p.xy, axis=0).T)).max()) for p in q)
trunk = ("trunk", 5.5, 6)
fast = town(aw=(line((-300, 0), (-20, 0)),) + trunk, ae=(line((20, 0), (300, 0)),) + trunk)
low = Town(fast, hole).go()
check("so does a highway, on gentler ramps", abs(deep(low["ae"], 20) + 6) < 0.1 and low["top"][0].z.min() == 100
      and steepest(low["ae"]) <= fx.DIVE_FAST + 1e-3 < steepest(got["ae"]))
near_, far_ = (line((x0, 0), (x0 + 60, 0)) / 111320.0 for x0 in (300.0, 900.0))
place, box_ = Town(fast, hole), (-400.0, -400.0, 400.0, 400.0)
keep = lambda only: (setattr(fx._who, "only", only), [len(place._near_cell(r, box_)) for r in (near_, far_)], setattr(fx._who, "only", None))[1]
round_ = (-420.0 / 111320.0, -400.0 / 111320.0, 420.0 / 111320.0, 400.0 / 111320.0)
check("a draft of a cell is only of the roads round its highways' tunnels", keep((box_, [round_])) == [1, 0])
check("the cell itself of them all", keep(None) == [1, 1] and keep(((0, 0, 0, 0), [round_])) == [1, 1])
place = Town(fast, hole)
next(p for fid, p in place.plans if fid == "top").z[:] = 103.0
check("and no deeper than the road over it, as it is built, asks for", abs(deep(place.go()["ae"], 20) + 3) < 0.1)
got = Town(town(lane=(line((30, 4), (100, 4), (140, 60)), "service", 1.5, 1)), hole).go()
check("a lane close beside it goes down with it", abs(deep(got["lane"], 60) - deep(got["ae"], 60)) < 0.3 and deep(got["lane"], 60) < -3)
check("and is back up where it has left it", got["lane"][-1].z[-1] == 100)
got = Town(town(big=(line((70, 4), (300, 4)),) + prim), hole).go()
check("beside a bigger road that stays the street is level too", deep(got["ae"], 75) > -0.2 and got["big"][0].z.min() == 100)
got = Town(town(big=(line((-300, 10), (300, 10)),) + prim), hole).go()
half = [min(float((p.road_half + (0 if p.widen is None else np.asarray(p.widen)[[np.abs(p.xy[:, 0] - x).argmin()]]).min()) if p.widen is not None else p.road_half)
            for p in got[k] if p.xy[0, 0] <= x <= p.xy[-1, 0]) for k, x in (("ae", 30.0), ("big", 30.0), ("ae", 280.0), ("big", 280.0))]
check("two at different heights each get their own room", half[0] + half[1] <= 10.0 - 2 * fx.WALL_M + 0.01 and min(half[:2]) >= fx.LANE_M)
check("two at one height stay as wide as they are", half[2:] == [3.5, 5.5])
two = dict(bw=(line((-300, 16), (-20, 16)),) + sec, be=(line((20, 16), (300, 16)),) + sec)
got = Town(town(**two), hole, ("b", line((-20, 16), (20, 16)))).go()
check("both carriageways go down", deep(got["ae"], 20) < -5 and deep(got["be"], 20) < -5)
got = Town(town(**two, up=(line((-20, 10), (-20, 200)),) + prim), hole, ("b", line((-20, 16), (20, 16)))).go()
check("or none, where one of them cannot", got["ae"][0].z.min() == 100 and got["be"][0].z.min() == 100)
level = Town({**town(), "top": (line((0, -200), (0, 200)),) + sec}, hole)      # (no road leads to it: it stays level, on the ground)
level.streets = {k: v for k, v in level.streets.items() if k != "aw"}
level.plans = [r for r in level.plans if r[0] != "aw"]
tube = lambda got: [p.rank for f, p in got[0] if g_.TUNNEL_TAG in f]
got = level._make_cell("cell")
check("a road over a tunnel left on the ground holds its lanes, the street gives way", tube(got) == [3] and got[0][-1][1].z.min() == 95.0)
level.plans[1][1].z[:] = 95.2
check("not where the two are at one height", tube(level._make_cell("cell")) == [4])
place = Town(town(), hole, rails=[line((-300, 30), (300, 30))])
place.go()
roads_ = [(q.xy, q.z, q.half) for _f, q in place.plans]
was = sys.modules["railroadseam"].couple(None, None, None, roads_)
check("a track beside the cutting is asked to follow the street as it was", min(float(np.min(q[1])) for q in was) == 100.0
      and min(float(np.min(q[1])) for q in roads_) < 95)

# an end at a tunnel's mouth is no junction with the lanes above it
g_.JUNCTION_REACH_M = 3.0


g_.JUNCTION_END_M, g_.GUARD_REACH_M = 10.0, 3.0


class Ends:
    def __init__(self, plans):
        self.abut = np.array([p.abut for p in plans], int)
        self.xy, self.off = np.concatenate([p.xy for p in plans]), np.r_[0, np.cumsum([len(p.xy) for p in plans])]


def guards(plans, specs, bases, skip=()):
    guarded.append([p.xy.copy() for p in plans])
    for p in plans:
        p.z = np.asarray(p.z) + 1.0
    return bases


guarded = []
g_._Junctions, g_.grade_guard = Ends, guards


class Gate(Town):
    def _make_cell_roads(self, key):
        p = [q for _f, q in self.plans]
        return g_._Junctions(p).abut.tolist(), g_.grade_guard(p, [None] * len(p), [np.full(len(q.xy), 100.0) for q in p])


g_.__dict__.pop("Town")
g_.Gate = Gate
fx._gates()
place = Gate(town(lane=(line((10, 5), (60, 5)),) + sec), hole)
abut, bases = place._make_cell_roads("cell")
check("at one height the lanes beside a mouth still meet the street", not np.any(abut) and not any(np.isnan(b).any() for b in bases))
place.plans[1][1].z[:3] = 95.0
abut, bases = place._make_cell_roads("cell")
check("four metres over it they do not", abut == [[0, 0], [1, 0], [0, 0], [0, 0]] and np.isnan(bases[1][0]) and sum(np.isnan(b).sum() for b in bases) == 1)

# a ramp cut at its cell's border: the roads that meet it at its end in the next cell
class Cut:
    frame, elev, tops = Frame(), None, []

    def _coarse(self, key):
        return False

    def _cell_enu(self, k):
        return {"ends": self.tops}

    def _apply_carriageways(self, plans, specs):
        raised_.append(([p for _f, p in plans], list(specs)))

    def _chain_cands(self, k):
        asked_.append(k)
        at_, off_ = line((1600, 0), (1600, 80)), line((1700, 0), (1700, 80))
        return [(ln, 0, 0, "ring%d" % n, "spec%d" % n, "id%d" % n, 0) for n, ln in enumerate((at_, off_))]


raised_, asked_, g_.plan_roads = [], [], lambda frame, parts, *a, **k: ["plan of " + r for r, _s in parts]
over_border = lambda up, abut=(False, False): [Plan([(1400, 0), (1500, 0), (1600, 0)], [100.0, 100.0 + up / 2, 100.0 + up], 5.0, abut=abut)]
flat_, street_sp, slip_sp = [np.full(3, 100.0)], [types.SimpleNamespace(cls="secondary")], [types.SimpleNamespace(cls="trunk", link=True)]
cw_was, g_.CW_ON = getattr(g_, "CW_ON", None), True
check("of a ramp still raised past its cell's border the roads that meet its end are planned too",
      fx._beyond(Cut(), 0, over_border(4.0), street_sp, flat_) == [("plan of ring0", "spec0")])
check("at the heights the joint solve gives them", raised_ == [(["plan of ring0"], ["spec0"])])
asked_.clear()
Cut.tops = [np.array([1610.0, 5.0])]
check("not at the ramp's top, a few metres from its bridge", fx._beyond(Cut(), 0, over_border(4.0), street_sp, flat_) == [] and not asked_)
Cut.tops = [np.array([1650.0, 5.0])]
check("with the bridge further off they are", fx._beyond(Cut(), 0, over_border(4.0), street_sp, flat_) == [("plan of ring0", "spec0")])
Cut.tops = []
asked_.clear()
check("not those of one that is down, nor at a bridge",
      fx._beyond(Cut(), 0, over_border(0.5), street_sp, flat_) == fx._beyond(Cut(), 0, over_border(4.0, (False, True)), street_sp, flat_) == [] and not asked_)
check("nor of a motorway's slip road, solved with all it meets", fx._beyond(Cut(), 0, over_border(4.0), slip_sp, flat_) == [] and not asked_)
g_.CW_ON = False
check("without the joint solve it is a ramp as any", fx._beyond(Cut(), 0, over_border(4.0), slip_sp, flat_) == [("plan of ring0", "spec0")])
g_.CW_ON = cw_was
check("nor where it ends in its own cell", fx._beyond(Cut(), 1, over_border(4.0), street_sp, flat_) == [])

# a street that passes under a bridge a few metres past the end of its ramp
def ramp_and(*street, half=5.5):
    s_ = np.arange(0.0, 101.0, 4.0)
    ramp = Plan(np.stack([s_ - 100.0, np.zeros(26)], axis=1), 100.0 + s_ * 0.05, 6.5, abut=(False, True), road_half=half)
    m = np.linspace(0.0, fx._run(line(*street)), 31)
    return ramp, Plan(fx._at(line(*street), m), np.full(31, 100.0), 4.0, road_half=3.0)


def past(plans):
    """m from the street to the ramp as the junctions see it, and as the guard does; how much both rose there"""
    js = g_._Junctions(plans)
    guarded.clear()
    g_.grade_guard(plans, [None] * len(plans), [np.zeros(len(p.xy)) for p in plans])
    return (float(fx._foot(js.xy[:26], js.xy[26:])[0].min()), float(np.hypot(*(guarded[0][0][-1] - guarded[0][1]).T).min()),
            [float(p.z[0]) for p in plans], js.xy[:26], guarded[0][0])


a, b, z, seen_, held = past(ramp_and((5, -60), (5, 60)))
check("a street under a bridge right past its ramp is no crossing with the ramp", a > 5.5 and b > 3.0 + 3.0)
check("its heights come back to the plans themselves", z == [101.0, 101.0])
check("only the ramp's last metres are drawn together", np.allclose(seen_[:18], ramp_and((5, -60), (5, 60))[0].xy[:18]) and np.diff(held[:, 0]).min() > 3.0)
check("one that crosses the ramp itself is", past(ramp_and((-20, -60), (-20, 60)))[0] < 0.1)
check("so is one through the end of the bridge", abs(past(ramp_and((0, -60), (0, 60)))[1]) < 0.1)
check("and one that ends there", abs(past(ramp_and((5, 0), (5, 60)))[0] - 5.0) < 0.1)

# 12. a road beside a bridge's ramp
g_.approach_add, g_.APPROACH_GRADE, g_.APPROACH_MAX_RUN, g_.SLOPE_RUN = None, 0.05, 320.0, 2.0


def approach_add(ln, last, lift, half, others, side):
    s_ = np.r_[0.0, np.cumsum(np.hypot(*np.diff(ln[:, :2], axis=0).T))]
    m = s_[-1] - s_ if last else s_
    top = lift / 2 * (1 + np.cos(np.pi * np.clip(m / (lift * math.pi / 2 / 0.05), 0, 1)))
    for o, oh in others:
        top = np.minimum(top, np.maximum(fx._foot(o, ln[:, :2])[0] - half - oh, 0.0) / side)
    return (top[None] + 0.08 * np.abs(s_[:, None] - s_)).min(1)      # (a cap lowers the ramp on both sides of it)


g_.approach_add = approach_add
ramp = line(*[(-x, 0) for x in range(200, -1, -10)])


class Lifts:
    def _end_lift_calc(self, xy):
        return self.got

    def _lift_approaches(self, key, plans, specs):
        plans[0][1].z = plans[0][1].z + np.linspace(0.0, 5.0, len(plans[0][1].z))


def lifts(*others, got=None):
    pl_ = Lifts()
    pl_.got = got or (7.0, [(o, 4.0) for o in others], [(ramp, 5.0)], False)
    out = pl_._end_lift_calc(np.array([0.0, 0.0]))
    return out is pl_.got, [len(o) for o, _h in out[1]]


g_.Lifts = Lifts
fx._rises()
check("a road along a ramp does not hold the bridge down", lifts(line((-150, 9), (0, 9), (90, 30))) == (False, []))
check("nor does a crossing before the bridge", lifts(line((-40, 0), (-40, 80)), line((-43, -90), (-43, 90)), line((-60, -90), (-60, 0), (-60, 90))) == (False, []))
check("one within the ramp's own lanes does", lifts(line((-300, 40), (-150, 3), (-50, 3), (90, 40))) == (False, [4]))
check("a ramp that has room is left to Earth", lifts(line((-150, 60), (0, 60)))[0])
check("so is a bridge whose height is measured", lifts(got=(7.0, [(line((-150, 9), (0, 9)), 4.0)], [(ramp, 5.0)], False, 107.0))[0])
plans = [("a", ramp_and((5, -60), (5, 60))[0]), ("b", ramp_and((5, -60), (5, 60))[1])]
Lifts()._lift_approaches("k", plans, None)
check("what rose is remembered, for its walls", fx._who.risen.pop(id(plans)) == [0])

# 2. an end two bridges share, and the roads its table takes for one
def joined(bridges, own, ends, tol, cols2=True):
    return [any(np.hypot(*(np.asarray(b)[k, :2] - e)).min() < tol for b in bridges if b is not own for k in (0, -1)) for e in np.asarray(ends)]


sys.modules["fast"] = types.SimpleNamespace(_ef=types.SimpleNamespace(plan_bridges_joined=joined))
rm.PIN_M, rm.PIN_ROAD_M = 1.0, 20.0
rm._crossings_by = crossings_by
g_.bridge_chain, g_.bridge_chain_ends_free, g_.bridge_lifts = (lambda ln, bs: []), (lambda ln, bs, xy: True), (lambda ln, bs, *a, **k: [])


class Tables:
    asked, lock, roads, frame = None, threading.Lock(), None, Frame()

    def _cell_enu_calc(self, k, ground):
        """a cell's first road is a bridge, the others lie on the ground"""
        rows = self.roads(k) if self.roads else []
        deck, low = rows[:1], rows[1:]
        return dict(ground=[(q, 4.0, "residential") for q in low], ground_ids=[("g%d.%d" % (k, m), 0) for m in range(len(low))], ground_link=[False] * len(low),
                    bridges=deck, bridge_ids=["b%d" % k] * len(deck), bridge_parts=[0] * len(deck), bridge_cls=["primary"] * len(deck), bridge_levels=[1.0] * len(deck),
                    end_of=[0, 0] * len(deck), ends=[q[e] for q in deck for e in (0, -1)])

    def _ground_table(self, keys, cs):
        """as Earth's: a line that begins where another did and has as many points is that one again"""
        seen, got = set(), []
        for c in cs:
            for line, half, _cl in c["ground"]:
                k = round(float(line[0, 0]), 1), round(float(line[0, 1]), 1), len(line)
                if k not in seen:
                    seen.add(k)
                    got.append((line, half))
        ls = [g[0] for g in got]
        return (ls, [g[1] for g in got], np.array([q.min(0) for q in ls]), np.array([q.max(0) for q in ls]),
                np.array([q[0] for q in ls]), np.array([q[-1] for q in ls]))

    def _end_lift_raw_calc(self, bridge, bridges, cs):
        tab = self._ground_table([0], cs)
        return len(tab[0]), sys.modules["fast"]._ef.plan_bridges_joined(bridges, bridge, bridge[[0, -1]], 0.75)


g_.Tables, earths_ = Tables, Tables._cell_enu_calc
fx._copies()
one, two, short_ = line((0, 0), (0, 50)), line((0, 0), (50, 0)), line((0, 0), (0, 9))
cs = [dict(ground=[(one, 4.0, "tertiary"), (two, 5.0, "tertiary")]), dict(ground=[(one.copy(), 4.0, "tertiary")])]
fork = [line((0, 0), (-30, 5)), line((0.3, 0), (-30, -5)), line((-30, 5), (-60, 5))]
n, ends = Tables()._end_lift_raw_calc(fork[0], fork, cs)
check("two roads from one crossing are two, a copy of one is not", n == 2)
check("where two bridges begin at a road on the ground is an abutment, their joint in the air is none", ends == [False, True])
check("nor where only a scrap of road begins", Tables()._end_lift_raw_calc(fork[0], fork, [dict(ground=[(short_, 4.0, "tertiary")])])[1] == [True, True])
check("and elsewhere Earth's own answer stands", sys.modules["fast"]._ef.plan_bridges_joined(fork, fork[0], fork[0][[0, -1]], 0.75) == [True, True])

# what a line is (whose, of what class, at what level) is known as long as its cell is there, however many cells were read
many, most_, fx.WHOSE_MOST = Tables(), fx.WHOSE_MOST, 8
many.roads = lambda k: [line((0, 100 * k + y), (50, 100 * k + y)) for y in (0, 10, 20)]
known = lambda: all(many._smoothroads_whose.get(id(q), [lambda: None])[0]() is q for c in read_.values() for q in [*c["bridges"], *(g[0] for g in c["ground"])])
read_ = {k: many._cell_enu_calc(k, True) for k in range(6)}
check("what a line is stays known as long as its cell is there", known() and len(many._smoothroads_whose) == 18)
for k in range(4):
    del read_[k]
read_.update((k, many._cell_enu_calc(k, True)) for k in range(6, 12))
check("and is forgotten with it", known() and len(many._smoothroads_whose) <= 8 * 3 + 1)      # (+ the one its home keeps)
fx.WHOSE_MOST = most_


# a bridge that two cells hold, 0.1 mm apart: the copy of the cell its middle lies in, whichever cell is read first
class Twins(Tables):
    """cells of CELL m along x; a bridge 50 m either side of the border at CELL, its copy in each cell a little off"""
    broken = False

    def _cell_enu_calc(self, k, ground):
        if self.broken and k == self.broken:
            raise OSError("no such cell")
        out = earths_(self, k, ground)
        deck = [line((CELL + self.at - 50 + 1e-4 * k, 0), (CELL + self.at, 0), (CELL + self.at + 50, 0))]
        return dict(out, bridges=deck, bridge_ids=["shared"], bridge_parts=["0"], bridge_cls=["trunk"], bridge_levels=[1.0], end_of=[0, 0],
                    ends=np.array([deck[0][0], deck[0][-1]]))


def twins(order, at=5.0, broken=False):
    t = Twins()
    t.at, t.broken, got = at, broken, {}
    for k in order:
        got[k] = t._cell_enu_calc(k, True)
    return [got[k]["bridges"][0][0, 0] for k in sorted(got)], [got[k]["ends"][0][0] for k in sorted(got)]


g_.Tables = Twins
Twins._ground_table = Tables._ground_table
Twins._end_lift_raw_calc = Tables._end_lift_raw_calc
fx._copies()
by_home = CELL + 5.0 - 50 + 1e-4
check("two cells' copies of a bridge are its home cell's, in either order", twins([0, 1]) == twins([1, 0]) == ([by_home] * 2, [by_home] * 2))
check("so is a bridge whose home is the first cell", twins([1, 0], -5.0) == twins([0, 1], -5.0) == ([CELL - 55.0] * 2, [CELL - 55.0] * 2))
check("a cell read alone has the home's copy too", twins([0]) == ([by_home], [by_home]))
told_, g_._caught = [], lambda e: told_.append(type(e).__name__)
check("a home that cannot be read: the cell's own copy, and the error is told", twins([0], broken=1) == ([by_home - 1e-4], [by_home - 1e-4]) and
      told_ == ["OSError"])
g_.Tables = Tables

# 11. a bridge over the first metres of another one: Earth asks only for the roads and the rails on the ground
class Cells:
    frame = Frame()

    def __init__(self, ground, *bridges):
        self.ground, self.bridges = [(g, 4.0, "tertiary") for g in ground], [b for b, _l in bridges]
        self._smoothroads_whose = {id(b): (weakref.ref(b), "b%d" % n, "secondary", lv) for n, (b, lv) in enumerate(bridges)}

    def _cell_enu(self, k):
        return dict(ground=self.ground, rail_ground=[], bridges=self.bridges)

    def _z_raw(self, p):
        return np.zeros(len(p))


rm.DECK_Z_HOOK = None
rm.deck_road_clear, rm.DECK_GRADE, rm.deck_depth, rm.geom_span = lambda d: 6.0 + d, 0.05, lambda span: 1.0, lambda lines: 30.0
g_.APPROACH_MARGIN_M, g_.APPROACH_FLAT_M, g_.APPROACH_MIN_CROSS_M, g_.APPROACH_MAX_LIFT = 0.0, 20.0, 6.0, 12.0
g_.APPROACH_MIN_LIFT, g_.ROAD_LIFT, g_.CW_ON, g_._f64_lines = 0.5, 0.04, False, lambda ls: ls
lifts_was, g_.ground_under_deck = getattr(g_, "ground_under_deck", None), lambda part_, half, hits, z_at: np.zeros(len(hits))
sys.modules["fast"]._ef.plan_bridges_joined = lambda bs, ln, ends, tol, cols2=True: [False, False]
upper, lower, street_ = line((0, 0), (60, 0)), line((30, -100), (30, 100)), line((0, 50), (60, 50))
over_two = Cells([street_], (upper, 2.0), (lower, 1.0))
where = lambda pt, **k: fx._bridge_z(over_two, (lower, "secondary", 1.0), np.array(pt, float), **k)
check("how high a bridge will be over what it crosses", where((30, 50)) == 7.0)
check("and on its way down from there", abs(where((30, 0)) - (7.0 - 0.05 * 30.0)) < 1e-9 and abs(where((30, -100)) - 0.5) < 1e-9)
check("at the least, as steep as it may climb there", abs(where((30, 0), least=True) - (7.0 - fx.UP_GRADE * (50.0 - fx.UP_FROM_M))) < 1e-9)
bare_ = Cells([], (upper, 2.0), (lower, 1.0))
under_ = lambda hill: (setattr(bare_, "_z_raw", lambda p: np.array([hill(float(q[1])) for q in np.asarray(p)])),
                       bare_.__dict__.pop("_smooth_bridge_needs", None),
                       fx._bridge_z(bare_, (lower, "secondary", 1.0), np.array((30.0, 0.0))))[2]
# (what a bridge is over is found by itself: a street under the piece it goes on in counts, whichever part of the interchange asks)
near_, on_ = line((30, 0), (30, 40)), line((30, 40), (30, 100))
g_.bridge_chain = lambda ln, bs: [b for b in bs if b is not ln and joined([b], None, ln[[0, -1]], 0.75) != [False, False]]
goes_on = Cells([street_], (near_, 1.0), (on_, 1.0))
alone_ = fx._bridge_z(goes_on, (near_, "secondary", 1.0), np.array((30.0, 40.0)))
g_.bridge_chain = lambda ln, bs: []
check("a bridge that goes on in another piece is as high as what that one is over asks", abs(alone_ - 7.0) < 1e-9)
check("nor is a bridge ever under the ground it stands on", abs(under_(lambda y: 9.0 if abs(y) < 60 else 0.0) - 9.0) < 1e-9)
check("but another bridge in the elevation data is no ground", abs(under_(lambda y: 9.0 if abs(y) < 8 else 0.0)) < 1e-9)
low_z = lambda p: np.zeros(len(p))
got = dict((float(e[0]), m) for e, m in fx._over_bridges(over_two, upper, over_two.bridges, [], low_z, []))
want = 5.5 + fx.ROOM_M + 1.0 - fx.UP_GRADE * (30.0 - fx.UP_FROM_M)
check("a bridge over another one asks its ends for what it cannot climb on the way", sorted(got) == [0.0, 60.0] and all(abs(m - want) < 1e-9 for m in got.values()))
got = fx._over_bridges(over_two, upper, over_two.bridges, [], low_z, [(upper[0], 11.9)])
check("no less than the roads under it ask", dict((float(e[0]), m) for e, m in got)[0.0] == 11.9)
own_ = [(lower[0], 3.0)]
check("the lower of the two asks nothing for the upper", fx._over_bridges(over_two, lower, over_two.bridges, [], low_z, own_) is own_)
level_ = Cells([street_], (upper, 1.0), (lower, 1.0))
check("nor do two of one level", fx._over_bridges(level_, upper, level_.bridges, [], low_z, []) == [])
long_ = line((-600, 0), (600, 0))
far_ = Cells([street_], (long_, 2.0), (lower, 1.0))
check("a long one climbs to it by itself", fx._over_bridges(far_, long_, far_.bridges, [], low_z, []) == [])
g_.ground_under_deck = lifts_was

# 14. the last look at a bridge's heights
rm.bridge_profile_mode, rm.DECK_FULL_DEPTH, rm.MIN_BRIDGE_HEADROOM_M = lambda: "flat", 1.0, 6.15
rm._crossings = lambda lines, gl: [(h[0], h[1], h[2]) for hits in crossings_by(lines, gl) for h in hits]
rm._deck_crossings = lambda lines: [(i, j, h[1], fx._arc(lines[j], h[2])) for i in range(len(lines)) for j in range(i + 1, len(lines))
                                    for h in crossings_by([lines[i]], [lines[j]])[0]]
rm._tie_beside = lambda lines, zs, specs, measured=None, levelled=None: [np.minimum(z, t) for z, t in zip(zs, tied)]


class Decks:
    def _landing_ground(self):
        pass

    def _ground(self, pts):
        return np.zeros(len(pts))

    def _solve(self, comp, pool, ground):
        return [pool[q][4] for q in comp]

    def heights(self, comp, pool, ground):
        """as Earth's: solved, then tied to what lies beside"""
        zs = self._solve(comp, pool, ground)
        return rm._tie_beside([pool[q][1] for q in comp], zs, [pool[q][0] for q in comp])


rm.Decks = Decks
rm.AT_GRADE_REACH_M, g_.APPROACH_MIN_CROSS_M, g_.APPROACH_TOUCH_M = 12.0, 6.0, 2.5
rm.fast_crossing_ground = lambda lines, gl: [n for n, hits in enumerate(crossings_by(lines, gl)) for h in hits]
fx._keeps()
x = np.arange(0.0, 401.0, 4.0)
deck = lambda y0, y1, z, level=1.0, half=4.0: (types.SimpleNamespace(width=2 * half), np.stack([x, np.linspace(y0, y1, 101)], axis=1), None, level, z)
bow = np.minimum(8.0, np.minimum(x, 400 - x) * 0.06)
tied = [np.minimum(bow, 2.0)]
got = Decks().heights([0], {0: deck(0, 0, bow)}, {("c", "g"): [line((200, -50), (200, 50))]})[0]
check("a bridge tied down onto a street rises over it again", got[50] > 7.1 and got[0] == 0 and got[-1] == 0 and np.abs(np.diff(got)).max() / 4 < 0.1)
got = Decks().heights([0], {0: deck(0, 0, bow)}, {("c", "g"): [line((16, -50), (16, 50)), line((-90, 0), (0, 0))]})[0]
check("with a street too near its end it does what it can, no wall", np.abs(np.diff(got)).max() / 4 < 0.1 and got.max() < 3.0)
got = Decks().heights([0], {0: deck(0, 0, bow)}, {("c", "g"): [line((16, -50), (16, 50))]})[0]
check("an end no road leads to rises with it", got[4] > 5.6 and got[0] > 5.0 and got[-1] == 0 and np.abs(np.diff(got)).max() / 4 < 0.11)
got = Decks().heights([0], {0: deck(0, 0, bow)}, {("c", "g"): [line((10, -50), (10, 0), (10, 50)), line((300, -50), (300, 50))]})[0]
check("not over a street that meets it at its end", got[0] == 0 and got[2] < 1.0 and got[75] > 5.6)
tied = [np.minimum(bow, 2.0), np.minimum(bow, 5.0)]
got = Decks().heights([0, 1], {0: deck(-100, 100, bow, 2.0), 1: deck(100, -100, bow, 1.0)}, {})
check("over a lower bridge too, which stays", got[0][50] - got[1][50] > fx.LEAST_M and np.allclose(got[1], tied[1]))
tied = [np.minimum(bow, 2.4), np.minimum(bow, 2.0)]
got = Decks().heights([0, 1], {0: deck(-100, 100, bow, 2.0), 1: deck(100, -100, bow, 1.0)}, {})
check("and over one it lay on", got[0][50] - got[1][50] > fx.LEAST_M and np.allclose(got[1], tied[1]))
tied = [np.minimum(bow, 5.0), np.minimum(bow, 2.0)]
got = Decks().heights([0, 1], {0: deck(-100, 100, bow, 1.0), 1: deck(100, -100, bow, 2.0)}, {})
check("the map's upper one that lies under the other goes over it where it has the way up", got[1][50] - got[0][50] > fx.LEAST_M and np.allclose(got[0], tied[0]))
tied, sh = [np.minimum(bow, 5.0), np.full(31, 2.0)], np.linspace(-24.0, 96.0, 31)
short_up = (types.SimpleNamespace(width=8.0), np.stack([np.full(31, 201.3), sh], axis=1), None, 2.0, np.full(31, 2.0))
got = Decks().heights([0, 1], {0: deck(0, 0, bow), 1: short_up}, {("c", "g"): [line((201.3, -90), (201.3, -24)), line((201.3, 96), (201.3, 190))]})
check("one with its joint right before the crossing stays, and the other rises over it", got[0][50] - 2.0 > fx.LEAST_M and np.allclose(got[1], tied[1]))
tied, sh = [np.minimum(bow, 2.0), np.full(36, 2.0)], np.linspace(-50.0, 50.0, 36)
across = lambda x0: (types.SimpleNamespace(width=8.0), np.stack([x0 + sh, sh], axis=1), None, 1.0, np.full(36, 2.0))
got = Decks().heights([0, 1], {0: deck(0, 0, bow), 1: across(201.3)}, {})
check("of two of one level that do not meet the longer goes over the other", got[0][50] - got[1][18] > fx.LEAST_M and np.allclose(got[1], tied[1]))
tied, sh = [np.minimum(bow, 2.0), np.full(37, 2.0)], np.linspace(-50.0, 50.0, 37)
across = lambda x0: (types.SimpleNamespace(width=8.0), np.stack([x0 + sh, sh], axis=1), None, 1.0, np.full(37, 2.0))
got = Decks().heights([0, 1], {0: deck(0, 0, bow), 1: across(200.0)}, {})
check("two that meet in a point of the map stay a crossing", all(np.allclose(a, b) for a, b in zip(got, tied)))
tied = [np.minimum(bow, 2.0), np.minimum(bow, 2.0)]
got = Decks().heights([0, 1], {0: deck(0, 0, bow), 1: deck(6, 6, bow)}, {("c", "g"): [line((200, -50), (200, 3))]})
check("two side by side at one height are not torn apart", np.abs(got[0] - got[1]).max() < 0.1)
check("they rise together, a road's two halves", got[0][50] > 5.6 and got[1][50] > 5.6)
tied = [np.minimum(bow, 2.0), np.minimum(bow, 2.0)[::-1]]
back = deck(6, 6, bow)
back[1][:] = back[1][::-1]
got = Decks().heights([0, 1], {0: deck(0, 0, bow), 1: back}, {("c", "g"): [line((120, -50), (120, 3))]})
check("also when the map draws one the other way", np.abs(got[0] - got[1][::-1]).max() < 0.1 and got[0][30] > 5.6)
half = lambda a, b, y: (types.SimpleNamespace(width=8.0), np.stack([x[a:b], np.full(b - a, y)], axis=1), None, 1.0, bow[a:b])
tied = [np.minimum(bow, 2.0), np.minimum(bow, 2.0)[48:]]
got = Decks().heights([0, 1], {0: deck(0, 0, bow), 1: half(48, 101, 6.0)}, {("c", "g"): [line((200, -50), (200, 3)), line((192, 6), (100, 60))]})
check("a neighbour that ends on the ground there keeps no bridge down", got[0][50] > 5.6 and got[1][0] == 2.0)
got = Decks().heights([0, 1], {0: deck(0, 0, bow), 1: half(48, 101, 4.0)}, {("c", "g"): [line((200, -50), (200, 3)), line((192, 9), (100, 60))]})
check("a slip road that begins on the bridge there goes up with it", got[0][50] > 5.6 and np.abs(got[0][48:] - got[1]).max() < 0.1)
tied = [np.minimum(bow, 2.0), np.minimum(bow, 2.0)]
swing = deck(0, 0, bow)
swing[1][:, 1] = np.maximum(x - 240.0, 0.0) * 0.5
got = Decks().heights([0, 1], {0: deck(0, 0, bow), 1: swing}, {("c", "g"): [line((300, -50), (300, 3))]})
check("past where a slip road leaves it a bridge rises alone, the joint stays", got[0][75] > 4.0 and np.abs(got[0] - got[1])[:61].max() < 0.1 and np.allclose(got[1], tied[1]))

tied = [np.minimum(bow, 2.0)[:51], np.minimum(bow, 2.0)[50:]]
two_of = lambda: {0: half(0, 51, 0.0), 1: half(50, 101, 0.0)}
got = Decks().heights([0, 1], two_of(), {("c", "g"): [line((180, -50), (180, 50))]})
check("a bridge the map has in pieces rises as one", got[0][45] > 6.8 and got[1][5] > 4.0 and abs(got[0][-1] - got[1][0]) < 1e-9
      and np.abs(np.diff(got[1])).max() / 4 < 0.1)
got = Decks().heights([0, 1], two_of(), {("c", "g"): [line((180, -50), (180, 50)), line((200, 0), (200, 90))]})
check("not over a joint a road leads to", abs(got[1][0] - 2.0) < 1e-6 and abs(got[0][-1] - 2.0) < 1e-6)
tied, joint_ = [np.full(51, 20.0), np.full(51, 20.0)], {0: half(0, 51, 0.0), 1: half(50, 101, 0.0)}
rm.DECK_Z_HOOK, Decks.frame = lambda frame, lines, fids: [np.full(51, 9.0), None], None
joint_[0], joint_[1] = (*joint_[0][:4], np.full(51, 9.0)), (*joint_[1][:4], np.full(51, 3.0))
got = Decks()._solve([("m", 0), ("s", 0)], {("m", 0): joint_[0], ("s", 0): joint_[1]}, {})
check("a street's bridge begins as high as the motorway's it goes on from", (got[0] == 9.0).all() and got[1][0] == 9.0 and got[1][-1] == 3.0)
check("and comes down to its own height from there", 0 < -np.diff(got[1]).min() / 4 < 0.07 and np.diff(got[1]).max() <= 1e-9)
aside = np.stack([np.full(51, joint_[0][1][20, 0]), np.arange(51) * 4.0], axis=1)
got = Decks()._solve([("m", 0), ("s", 0)], {("m", 0): joint_[0], ("s", 0): (joint_[1][0], aside, *joint_[1][2:])}, {})
check("and so does one that leaves it on the way", (got[0] == 9.0).all() and got[1][0] == 9.0 and got[1][-1] == 3.0)
got = Decks()._solve([("m", 0), ("s", 0)], {("m", 0): joint_[0], ("s", 0): (joint_[1][0], aside + [2.0, 0.0], *joint_[1][2:])}, {})
check("one that only passes there keeps its own", (got[1] == 3.0).all())
rm.DECK_Z_HOOK = None

# 13. a street under a bridge's first metres
short = line((0, 0), (20, 0))
road = line((-80, 0), (0, 0))
under = lambda *others, cars=True: set(fx._passed(short, [road, *others], [False] + [cars] * len(others)))
check("a street under the middle of a short bridge is under it", under(line((9, -50), (9, 50))) == {1})
check("so is one the map draws with a point there, beside the bridge's line", under(line((9, -50), (9, 3), (9, 50))) == {1})
check("one that meets its road is a crossing", under(line((9, -50), (9, 0), (9, 50))) == set())
check("so is one that meets the road before the bridge", under(line((9, -50), (9, -5), (-6, 0), (7, 5), (8, -9))) == set())
check("one at its very end stays Earth's", under(line((3, -50), (3, 50))) == set())
check("and so does a footway", under(line((9, -50), (9, 50)), cars=False) == set())


def asked(line_, bridges, ground_lines, z_at, chain=None, rail_lines=(), under_z=None, half=None, classes=None):
    seen_.append((len(ground_lines), len(rail_lines), None if not len(rail_lines) else float(z_at(np.array([[9.0, 0.0]]))[0]), classes))
    if getattr(fx._who, "higher", None) is not None:
        fx._who.higher.append(len(rail_lines))
    return []


street, seen_ = line((9, -50), (9, 50)), []
g_.bridge_lifts, g_.ground_under_deck = asked, lambda deck, half, hits, z_at: np.full(len(hits), 1.5)
fx._nears()
whose = {id(g): (weakref.ref(g), "x", c) for g, c in ((road, "tertiary"), (street, "secondary"))}
fx._who.pl = types.SimpleNamespace(_smoothroads_whose=whose)
g_.bridge_lifts(short, [], [road, street], lambda p: np.full(len(p), 9.0), classes=["a", "b"])
check("its height is asked for as over a railway, from the street's own ground", seen_ == [(2, 1, 1.5, ["a", "b"])])
seen_.clear()
g_.bridge_lifts(short, [], [road, line((9, -50), (9, 0), (9, 50))], lambda p: np.full(len(p), 9.0))
check("nothing changes where there is none", seen_ == [(2, 0, None, None)])
seen_.clear()
fx._who.higher = []
for _n in range(2):
    g_.bridge_lifts(short, [], [road, street], lambda p: np.full(len(p), 9.0), classes=["a", "b"])
check("asked again for the same roads it is not worked out again, and the motorways raised over them are told again", seen_ == []
      and fx._who.higher == [1, 1])
g_.bridge_lifts(short, [], [road, street], lambda p: np.full(len(p), 9.0), classes=["a", "c"])
check("it is for a road of another class", seen_ == [(2, 1, 1.5, ["a", "c"])] and fx._who.higher == [1, 1, 1])
fx._who.pl = fx._who.higher = None


class Bridges:
    def __init__(self):
        self._gcls = {("s", "g"): "secondary", ("r", "g"): "tertiary"}

    def _landing_ground(self):
        pass

    def _solve(self, comp, pool, ground):
        return {q: [round(fx._run(g)) for g in v] for q, v in ground.items()}


del rm.Decks
rm.Bridges = Bridges
fx._passes()
got = Bridges()._solve([0], {0: (None, short)}, {("s", "g"): [street, line((300, 0), (300, 9))], ("r", "g"): [road]})
check("the bridge's own heights take its few metres under it for one too", got == {("s", "g"): [47, 47, 9], ("r", "g"): [80], ("s", "r"): [6]})
check("a street is cut so at each bridge over it", [round(fx._run(g)) for g in fx._under_out(street, [np.array([9., 0.]), np.array([9., 48.])])[1]] == [47, 42]
      and len(fx._under_out(street, [np.array([9., 0.]), np.array([9., 48.])])[0]) == 2)


# 14. a surveyed bridge rises only by what the motorway under it was raised
bare_at, rm.DECK_Z_HOOK, tied = fx._bare_at, None, [np.minimum(bow, 2.0)]
key = ("b", 0)
own = {key: deck(0, 0, bow)}


def surveyed(bare, hook=None):
    fx._bare_at, rm.DECK_Z_HOOK = (lambda frame, pt: bare), hook
    zs = Decks()._solve([key], own, {})
    fx._who.crossed = Decks(), [key], own, {("c", "g"): [line((200, -50), (200, 50))]}
    fx._who.crossed[0].frame = None
    return rm._tie_beside([own[key][1]], zs, [own[key][0]], [True])[0]


check("a surveyed bridge stays where the road under it lies as in life", np.allclose(surveyed(0.0), tied[0]))
got = surveyed(-3.0)
check("it rises by as much as that was raised", 4.6 < got[50] < 5.1 and got[0] == 0 and got[-1] == 0)
check("one solved with its motorway is no survey's", surveyed(0.0, lambda *a: [tied[0]])[50] > 7.1)
fx._bare_at, rm.DECK_Z_HOOK = bare_at, None

# 14. bridges that end at one point have one height there
half_, tied = np.arange(0.0, 201.0, 4.0), [np.full(51, 90.0)] * 3
part_ = lambda x0, dy, z: (types.SimpleNamespace(width=8.0), np.stack([x0 + half_, dy * half_], axis=1), None, 1.0, np.asarray(z, float))
three_ = dict(zip([("a", 0), ("b", 0), ("c", 0)], [part_(-200.0, 0.0, np.linspace(0, 11.0, 51)), part_(0.0, 0.0, np.linspace(12.2, 3.0, 51)),
                                                   part_(0.0, 0.7, np.linspace(11.6, 5.0, 51))]))


def joined_(measured=None, hook=None):
    rm.DECK_Z_HOOK = None                       # (the others as Earth solved them)
    zs = Decks()._solve(list(three_), three_, {})
    fx._who.crossed, rm.DECK_Z_HOOK = (Decks(), list(three_), three_, {}), hook
    fx._who.crossed[0].frame = None
    return rm._tie_beside([v[1] for v in three_.values()], zs, [v[0] for v in three_.values()], measured)


got = joined_()
check("bridges that end at one point have one height there, the highest", [float(got[0][-1]), float(got[1][0]), float(got[2][0])] == [12.2] * 3)
check("their other ends stay", [got[0][0], got[1][-1], got[2][-1]] == [0.0, 3.0, 5.0] and np.abs(np.diff(got[0])).max() / 4 < 0.12)
got = joined_([False, False, True])
check("a surveyed one keeps its own, the others come to it", [round(float(v), 9) for v in (got[0][-1], got[1][0], got[2][0])] == [11.6] * 3)
got = joined_(None, lambda frame, lines, ids: [three_["a", 0][4], None, None])
check("so does a motorway's", [round(float(v), 9) for v in (got[0][-1], got[1][0], got[2][0])] == [11.0] * 3)
rm.DECK_Z_HOOK = None


# 15. a railway over a road where the heights are coarse: Earth's own profile asks the ground at the road's two ends
rw = types.ModuleType("railways")
rw.UNDERPASS_CLEAR_M = 3.6
rw.coarse_underpasses = lambda *a: [(np.array([[-25., 0.], [0., 0.], [25., 0.]]), 4.0)]
asked = []


def _bed(rails, ground, underpasses=()):
    asked.append(list(underpasses))
    own = ground(np.concatenate([xy for *_, xy in rails]))
    return [own] + [float(np.mean(ground(np.asarray(u[0])[[0, -1]]))) + rw.UNDERPASS_CLEAR_M + 1.1 for u in underpasses]


rw.profile = _bed
rw.FLAT_SEP_ON, rw.FLAT_SEP_M, g_.RAIL_UNDER_LIDAR_DROP_M, g_.RAIL_UNDER_SIGNED_DROP_M, g_.UNDER_ANY_ON = False, 3.0, 1.0, 2.5, False
sys.modules["railways"] = rw


def _tried(a, b):               # (as Earth's: each segment of a with each one of b)
    p, r, q, t = a[:-1], np.diff(a, axis=0), b[:-1], np.diff(b, axis=0)
    den = r[:, None, 0] * t[None, :, 1] - r[:, None, 1] * t[None, :, 0]
    d0, d1 = q[None, :, 0] - p[:, None, 0], q[None, :, 1] - p[:, None, 1]
    with np.errstate(divide="ignore", invalid="ignore"):
        u, v = (d0 * t[None, :, 1] - d1 * t[None, :, 0]) / den, (d0 * r[:, None, 1] - d1 * r[:, None, 0]) / den
    i, j = np.nonzero((np.abs(den) >= 1e-12) & (u >= 0.0) & (u <= 1.0) & (v >= 0.0) & (v <= 1.0))
    run = rw._arc(a)
    return [float(x) for x in run[i] + u[i, j] * (run[i + 1] - run[i])]


rw.crossings = lambda *a, **k: []
rw._seg_hits, rw._arc = _tried, lambda p: np.r_[0.0, np.cumsum(np.hypot(*np.diff(p, axis=0).T))]
fx._rails()
check("where the heights are fine a railway lying on a street is lifted too", rw.FLAT_SEP_ON and rw.FLAT_SEP_M > 4.0 + 1.1)
dice, same_, met_ = np.random.default_rng(4), True, 0
for _ in range(12):
    way_ = [np.cumsum(np.c_[dice.normal(0, 1, 700).cumsum(), dice.normal(0, 1, 700).cumsum()] * 0.1, 0) + dice.uniform(-60, 60, 2) for _i in "ab"]
    was_ = _tried(*way_)
    same_, met_ = same_ and rw._seg_hits(*way_) == was_, met_ + len(was_)
check("where a road and a railway cross comes out the same with only the near pieces tried", same_ and met_ > 5 and rw._seg_hits is not _tried)
roads_ = [(np.cumsum(np.r_[dice.uniform(-900, 900, (1, 2)), dice.normal(0, 30, (int(dice.integers(1, 40)), 2))], 0), 3.0) for _ in range(150)]
decks_ = [np.cumsum(np.r_[dice.uniform(-600, 600, (1, 2)), dice.normal(3, 4, (300, 2))], 0) for _ in range(4)]
rw_, hits_ = types.ModuleType("railways"), []
rw_.UNDERPASS_CLEAR_M, rw_.profile, rw_.crossings, rw_._seg_hits, rw_._arc = 3.6, _bed, lambda: roads_, _tried, rw._arc
def pieces_():
    hits_.append([[rw_._seg_hits(a, b) for a, _h in rw_.crossings() if len(a) > 1] for b in decks_])
    return []


rw_.coarse_underpasses = pieces_
pieces_()
sys.modules["railways"] = rw_
fx._rails()
rw_.coarse_underpasses()
sys.modules["railways"] = rw
check("of all the roads round a railway's bridges those that cross them are the same, the far ones not tried", hits_[0] == hits_[1]
      and sum(map(bool, hits_[0][0])) + sum(map(bool, hits_[0][1])) > 3 and fx._who.look is None)
far_, all_ = np.array([[0., 0.], [40., 0.], [80., 30.]]), dice.uniform(-60, 140, (200, 2))
(off_, at_), (o2_, a2_) = fx._foot(far_, all_), fx._foot_near(far_, all_, 25.0)
on_ = off_ <= 25.0
check("the points near a line are found the same with only them looked at", on_.any() and (~on_).any() and (o2_[on_] == off_[on_]).all()
      and (a2_[on_] == at_[on_]).all() and (o2_[~on_] > 25.0).all())


class Digs:
    def _lower_underpasses(self, cls_):
        return "dug" if cls_.endswith("_link") else "kept"


g_.Digs_ = Digs
fx._digs()
check("no street is dug under it, nor one under a slip road's bridge", g_.RAIL_UNDER_LIDAR_DROP_M == g_.RAIL_UNDER_SIGNED_DROP_M == 0.0
      and Digs()._lower_underpasses("trunk_link") == "kept")
track = [("t", "standard_gauge", "bridge", np.c_[np.zeros(9), np.linspace(-20., 20., 9)])]
flat = lambda xy: np.full(len(xy), 100.0)       # noqa: E731
tunnel = (np.array([[-30., 5.], [30., 5.]]), 4.0)
got = rw.profile(track, flat, [tunnel] + rw.coarse_underpasses())
check("a railway Earth lifts over a road leaves room for a truck", abs(got[2] - 106.1) < 1e-9)
check("one over a road's tunnel keeps Earth's own room", abs(got[1] - 104.7) < 1e-9)
check("the ground under the track is read as it is", (got[0] == 100.0).all())
check("Earth gets its own pieces of the road", asked[-1][1][1] == 4.0 and len(asked[-1][1][0]) == 3)
rw.profile(track, flat)
check("no road under it: Earth's own profile", asked[-1] == [])


# 3. a surveyed bridge over a motorway solved higher than it lies in life; a street under a motorway's bridge
xs_ = sys.modules["crossings"]
xs_.solve, rm.deck_depth, rm.geom_span = None, lambda span: 1.0, lambda lines: 30.0
g_.bridge_lifts, g_.CW_ON = None, True
g_.ground_under_deck = lambda deck_, half, cr, z_at: np.full(len(cr), 99.0)
over_ = line((0, 0), (100, 0))


class Lifts:
    def _xsolve_calc(self, bridge):
        pass

    def _observed_lift(self, bridge, xy, z_at):
        return SURVEY

    def _measured_corridor(self, bridge, run):
        return 106.0 if run == (44.0, 56.0) else None

    def _end_lift_raw_calc(self, xy):
        g_.ground_under_deck(over_, 4.0, [(np.array([50.0, 3.0]), None)], None)
        return self._observed_lift(over_, xy, None)

    def _lower_underpasses(self):
        return xs_.trusted_under(np.array([[0.0, 0.0]])[0], None, 8.0, lambda p: np.array([5.0]))


g_.Lifts, SURVEY, joint_z = Lifts, (0.5, 105.0), fx._joint_z
fx._joint()
fx._joint_z = lambda pl_, pt: 102.0
check("a surveyed bridge over a motorway solved 3 m higher gets a truck's room back", Lifts()._end_lift_raw_calc(over_[0]) == (2.5, 107.0))
fx._joint_z = lambda pl_, pt: 99.8
check("with that room left it stays", Lifts()._end_lift_raw_calc(over_[0]) == SURVEY)
fx._joint_z = lambda pl_, pt: None
check("and over any other road", Lifts()._end_lift_raw_calc(over_[0]) == SURVEY)
SURVEY = None
check("where nobody surveyed it Earth's rules stand", Lifts()._end_lift_raw_calc(over_[0]) is None)
fx._joint_z = joint_z
check("a street under a motorway's bridge is not dug to the ground beside it", Lifts()._lower_underpasses() is None)
check("that ground is read as before elsewhere", xs_.trusted_under(np.zeros(2), None, 8.0, lambda p: np.array([5.0])) == 5.0)

# 16. a passage under a ramp
rm.TUNNEL_ROAD_CLEAR_M, rm.SECTION_MIN_M = 2.0, 8.0
rm.tunnel_side_ground = lambda xy, s, g, spec, gfn, ground=None: gfn(xy)


def sections(s, g, open_cover=None, full_cover=None, min_m=8.0, cover_g=None, **k):
    floor = np.interp(s, s[[0, -1]], g[[0, -1]])
    floor = np.where((s > 0) & (s < s[-1]), np.minimum(floor, g[1:-1].min()), floor)
    return floor, (((g if cover_g is None else cover_g) - floor) >= 4.0).astype(int)


rm.tunnel_sections = sections


class Passages:
    raw = stage = True
    _hw = {("ramp", "g"): 3.0}

    def _raw_ground(self, xy):
        return np.where(np.abs(np.asarray(xy)[:, 0]) <= 1.0, HUMP, 100.0)

    def _stage_ground(self, xy):
        return np.full(len(xy), RAMP)

    def _chain_pins(self, comp, pool, ground):
        return self._raw_ground(pool[0][1])

    def _solve(self, comp, pool, ground):
        xy = pool[0][1]
        pins_, g = self._chain_pins(comp, pool, ground), self._raw_ground(xy)
        sides = rm.tunnel_side_ground(xy, None, g, None, self._raw_ground)
        return (pins_, sides) + rm.tunnel_sections(np.hypot(*(xy - xy[0]).T), g)


rm.TunnelProfiles = Passages
fx._roofs()
passage = {0: (None, np.stack([np.arange(-30.0, 31.0, 2.0), np.zeros(31)], axis=1))}
RAMP, HUMP = 107.0, 100.0
pins_, sides, floor, kinds = Passages()._solve([0], passage, {("ramp", "g"): [line((0, -50), (0, 50))]})
check("a passage under a raised ramp is a tunnel there, its mouths far enough out for their cutting", (np.flatnonzero(kinds) == np.arange(10, 22)).all())
check("its floor lies as it did, and the ground beside it", (floor == 100.0).all() and (sides == 100.0).all() and (pins_ == 100.0).all())
HUMP = 106.6
check("also where only the ground under the middle of the road over it is as high as that road",
      (np.flatnonzero(Passages()._solve([0], passage, {("ramp", "g"): [line((0, -50), (0, 50))]})[3]) == np.arange(10, 22)).all())
RAMP, HUMP = 107.0, 100.0
short_ = {0: (None, np.stack([np.arange(-20.0, 15.0, 2.0), np.zeros(18)], axis=1))}
tube_to = lambda road_: 2.0 * np.flatnonzero(
    Passages()._solve([0], short_, {("ramp", "g"): [line((0, -50), (0, 50))], ("side", "g"): [road_]})[3]).max() - 20.0
check("before a road beside the ramp that it comes out on it is open", tube_to(line((14, -50), (14, 50))) == 4.0)
check("where its street just goes on it is not", tube_to(line((14, 0), (50, 1))) == 12.0)
RAMP, HUMP = 101.0, 100.0
check("under a road at the ground it stays open", not Passages()._solve([0], passage, {("ramp", "g"): [line((0, -50), (0, 50))]})[3].any())
RAMP = 107.0
check("and so does one no ramp crosses", not Passages()._solve([0], passage, {("ramp", "g"): [line((90, -50), (90, 50))]})[3].any())


# 17. three lanes side by side at a ramp
def level(plans, specs, decks=()):
    """as Earth's: each to the height the one before it had"""
    was_, n = [p.z for _f, p in plans], 0
    for i in range(1, len(plans)):
        if was_[i] != was_[i - 1]:
            plans[i], n = (plans[i][0], types.SimpleNamespace(z=was_[i - 1], key=plans[i][1].key, xy=np.zeros((1, 2)), bbox=(0.0,) * 4)), n + 1
    return n


g_.share_corridors, g_._corridor_key = level, lambda p, spec, fid: p.key
g_._wall_vertices, g_.CORRIDOR_THROUGH, g_.CORRIDOR_GAP_M, g_.CORRIDOR_MAX_DIFF_M = lambda p: np.zeros(len(p.xy), bool), 1000, 6.0, 3.0
fx._abreast()
lanes = [("abc"[i], types.SimpleNamespace(z=np.array([z_]), key=8 - i, xy=np.zeros((1, 2)), bbox=(0.0,) * 4)) for i, z_ in enumerate((3.0, 1.0, 2.0))]
n_ = g_.share_corridors(lanes, [None] * 3)
check("three lanes side by side come to one height", [p.z for _f, p in lanes] == [3.0, 3.0, 3.0] and n_ == 2)
lanes = [("abc"[i], types.SimpleNamespace(z=np.array([z_]), key=8 - i, xy=np.zeros((1, 2)), bbox=(0.0,) * 4)) for i, z_ in enumerate((3.0, 3.0, 2.0))]
check("two as Earth has them", g_.share_corridors(lanes, [None] * 3) == 1 and [p.z for _f, p in lanes] == [3.0, 3.0, 3.0])


# 18. a loop beside a ramp that climbs to its bridge
class Side:
    def __init__(self, *plans):
        self.plans = [("%s#0" % name, p) for name, p in plans]

    def _make_cell_roads(self, key):
        return "specs", list(self.plans), "ends"


for name in [n for n, c in vars(g_).items() if isinstance(c, type) and "_make_cell_roads" in vars(c)]:
    g_.__dict__.pop(name)
g_.Side, g_.GRADE_RANK_BUILT = Side, 100
fx._leans()


def climb(line_, up, rank, half=4.0):
    """a road along line_, its points 4 m apart, up(m along it) over 100 m"""
    s_ = np.linspace(0.0, fx._run(line_), 1 + int(fx._run(line_) / 4))
    p = Plan([fx._at(line_, v) for v in s_], [100.0 + up(v) for v in s_], half + 1.0, road_half=half)
    p.rank = rank
    return p


def beside_ramp(loop, up=lambda v: v * 0.05, rank=114, high=116):
    """[(rank, first and last x)] of the pieces of a road beside a ramp along y = 0"""
    got = Side(("ramp", climb(line((0, 0), (120, 0)), up, high)), ("loop", climb(loop, lambda v: 0.0, rank)))._make_cell_roads("cell")
    assert got[0] == "specs" and got[2] == "ends" and [p.rank for f, p in got[1] if f == "ramp#0"] == [high]
    return [(p.rank, float(p.xy[0, 0]), float(p.xy[-1, 0])) for f, p in got[1] if f == "loop#0"]


by_ = line((0, 11), (120, 11))


def parted(loop, up=lambda v: v * 0.05, key=114, high=1112):
    """x of the points of a road beside a ramp along y = 0 that Earth is told to leave where they are"""
    ramp, own = climb(line((0, 0), (120, 0)), up, 112), climb(loop, lambda v: 0.0, 114)
    ramp.key, own.key = high, key
    left = []
    ends_ = g_.share_corridors
    was_ = [c.cell_contents for c in ends_.__closure__ if callable(c.cell_contents) and c.cell_contents is level]
    assert was_
    asked = lambda plans, specs, decks=(): left.extend(g_._wall_vertices(p) for _f, p in plans) or 0
    cell = next(c for c in ends_.__closure__ if c.cell_contents is level)
    cell.cell_contents = asked
    g_.share_corridors([("ramp#0", ramp), ("loop#0", own)], [None, None])
    cell.cell_contents = level
    assert not left[0].any() or high < key
    return own.xy[left[1], 0].tolist()


check("a road beside a ramp does not rise with it once their lanes are clear of each other", parted(by_) == list(np.arange(8.0, 121.0, 4.0)))
check("where the ramp stays within reach the two agree as Earth has them", parted(by_, lambda v: min(v * 0.05, 2.9)) == [])
check("and where their lanes lie over each other", parted(line((0, 5), (116, 5))) == [])
check("a road the other follows keeps to itself", parted(by_, key=1114) == [])
check("a loop beside a ramp keeps its own ground from where the ramp leaves it", beside_ramp(by_) == [(114, 0.0, 4.0), (-1, 4.0, 120.0)])
check("one the ramp hardly rises over is as Earth has it", beside_ramp(by_, lambda v: min(v * 0.05, 0.7)) == [(114, 0.0, 120.0)])
check("so is one that comes together with the ramp at another height", beside_ramp(line((0, 30), (120, 5))) == [(114, 0.0, 120.0)])
check("one further off", beside_ramp(line((0, 19), (120, 19))) == [(114, 0.0, 120.0)])
check("a side road that leaves it", beside_ramp(line((60, 6), (60, 80)), lambda v: 3.0) == [(114, 60.0, 60.0)])
check("a lane too small to be eased", beside_ramp(by_, rank=106) == [(106, 0.0, 120.0)])
check("of two of one class the lower one keeps its own ground", beside_ramp(by_, rank=116) == [(116, 0.0, 4.0), (-1, 4.0, 120.0)])
check("and the higher one stays as Earth has it", [p.rank for f, p in Side(("ramp", climb(line((0, 0), (120, 0)), lambda v: -v * 0.05, 116)), (
    "loop", climb(by_, lambda v: 0.0, 116)))._make_cell_roads("cell")[1] if f == "loop#0"] == [116])
fork, slow = line((0, 0), (120, 30)), lambda v: max(v - 40.0, 0.0) * 0.08
got_ = beside_ramp(fork, lambda v: v * 0.04, rank=116)
check("two branches of a fork part from where their lanes are clear of each other",
      [r for r, _a, _b in got_] == [116, -1, 116] and 31.0 < got_[1][1] < 36.0 and 70.0 < got_[1][2] < 78.0)
check("not where one is high over the other by then", beside_ramp(fork, lambda v: v * 0.08, rank=116) == [(116, 0.0, 120.0)])
check("a smaller branch does so if they are still at one height there", [r for r, _a, _b in beside_ramp(fork, slow)] == [114, -1, 114] and
      beside_ramp(fork, lambda v: v * 0.04) == [(114, 0.0, 120.0)])
check("a street on the edge of a cutting does not hang into it", beside_ramp(by_, lambda v: -v * 0.05)[-1] == (-1, 4.0, 120.0))

# 20. the ground under a bridge
class Level:
    """a frame at the equator, metres as they are"""
    geodetic_to_enu = staticmethod(lambda la, lo, h: (np.asarray(lo) * 111320.0, np.asarray(la) * 111320.0, h))
    enu_to_geodetic = staticmethod(lambda x, y, z: (np.asarray(y) / 111320.0, np.asarray(x) / 111320.0, z))


class Spans:
    """one store of bridges, [(number, line, heights)]; a road's "ground": [((number, "g" or "r"), lines)]"""
    frame, _ghw = Level, {("by", "g"): 3.0, ("on", "g"): 4.0}

    def __init__(self, decks, ground=()):
        self.decks, self.ground, self.asked = decks, list(ground), 0

    def store_at(self, la, lo):
        return self

    def parts_todo(self, todo, part_ids, retry):
        self.asked += 1
        n, ln, z = self.decks[todo[0][2]]
        return [((n, 0), "spec", ln, z, 0.0)] if z is not None else []

    def _cell_entries(self, cell):
        return [((n, 0), ("spec", ln)) for n, ln, _z in self.decks], self.ground, ({}, {})


def ground_under(decks, z=101.0, ground=(), tubes=(), at=None, elev=lambda la, lo: np.full(np.shape(la), 100.0), fails=None):
    """the ground at the points at (x, y), by default every 2 m of -20..60 by -30..30, that was z there; and the store it was asked of"""
    st, faults = Spans([(n, line(*pts), h if h is None else np.asarray(h, float)) for n, pts, h in decks], ground), []
    feats = type("Feats", (list,), {})(decks)
    feats.ids = [d[0] for d in decks]
    rm_ = types.ModuleType("roads")
    rm_.SIDEWALK, rm_.SIDEWALK_CLASSES, rm_.DECK_CLEAR = {"w": 2.5}, {"tertiary"}, 0.05
    rm_.BridgeProfiles = types.SimpleNamespace(specs_of=lambda f: [types.SimpleNamespace(cls="trunk", width=8.0)] * len(f), keys_of=None, parts_of=None)
    rm_._keyed = lambda keys_of, parts_of, f, i: [(0, line(*decks[i][1]) / 111320.0)]
    rm_._layer_memo_keyed = lambda f, name, key, make: f.__dict__.setdefault(name, make())
    rm_._block_ground_cut = lambda tunnels, cell_fn, frame, la, lo, z, box, elev=None: z
    parts_ = {"roads": rm_, "roadsys": types.SimpleNamespace(STRUCTURES=False), "roadmesh": types.SimpleNamespace(TUNNEL_SHOULDER=1.0),
              "heightmap": types.SimpleNamespace(SQUARE=2.0), "revisit": types.SimpleNamespace(fault=lambda: faults.append(1)),
              "mapcells": types.SimpleNamespace(cells_for_frame_box=lambda *a: ["cell"], cells_for_points=lambda *a: ["cell"]),
              "blockworker": types.SimpleNamespace(_st=lambda: st, _bridge_setup=None, _chain_store=lambda *a: st)}
    was_ = {n: sys.modules.get(n) for n in parts_}
    sys.modules.update(parts_)
    try:
        fx._unders()
        if at is None:
            at = np.stack([v.ravel() for v in np.meshgrid(np.arange(-20.0, 61.0, 2.0), np.arange(-30.0, 31.0, 2.0))], axis=1)
        z_ = np.full(len(at), z) if np.isscalar(z) else z(at)

        def cell_fn(cell):
            if fails is not None:
                raise fails
            return feats
        tun = types.SimpleNamespace(parts=lambda cells, box: [("tube", types.SimpleNamespace(width=6.0), line(*pts), None, 0.0) for pts in tubes])
        got = rm_._block_ground_cut(tun, cell_fn, Level, at[:, 1] / 111320.0, at[:, 0] / 111320.0, z_, (-20, -30, 60, 30), elev)
        return at, z_, got, st, faults
    finally:
        for n, m in was_.items():
            sys.modules.pop(n) if m is None else sys.modules.__setitem__(n, m)


span = ("a", ((0, 0), (40, 0)), (100.0, 100.0))
at, z_, got, st, _f = ground_under([span])
under, half_ = (at[:, 0] > 0) & (at[:, 0] < 40), 4.0 + 0.5 + 8.0 ** 0.5
near_ = under & (np.abs(at[:, 1]) <= half_)
first = (at[:, 0] <= 8.0 ** 0.5) | (at[:, 0] >= 40 - 8.0 ** 0.5)         # (the ground's first square under either end)
top_ = np.where(first, 99.98, 99.95)
check("no earth stands through a bridge, nor beside it as far as a triangle of the ground reaches", np.allclose(got[near_], top_[near_]))
bank = under & ~near_ & (np.abs(at[:, 1]) <= half_ + 1.05)
check("past that it rises as a cutting's bank does", bank.any() and np.allclose(got[bank], 99.95 + np.abs(at[bank, 1]) - half_))
check("and further off, and before and behind the bridge, it is as it was", (got[~near_ & ~bank] == 101.0).all())
at, z_, got, st, _f = ground_under([span], z=99.9)
check("ground that is under the bridge already stays, but for its two ends", (got[~(near_ & first)] == 99.9).all() and np.allclose(got[near_ & first], 99.98))
at, z_, got, st, _f = ground_under([span], z=98.9)
check("where it is far under them it stays there too", got is z_)
at, z_, got, st, _f = ground_under([span], z=lambda p: 100.0 - 0.08 * np.maximum(p[:, 0], 0.0))
check("a road's ground that falls away under a bridge from its very end is level with it for one square, so no wheel hits its edge",
      np.allclose(got[near_ & (at[:, 0] == 2)], 99.98) and np.allclose(got[near_ & (at[:, 0] == 4)], 99.68) and (got[at[:, 0] <= 0] == 100.0).all())
down = ground_under([span], z=99.6, elev=lambda la, lo: 100.0 - 0.1 * np.minimum(np.asarray(lo) * 111320.0, 0.0))[2]
check("where the road runs down to it the ground goes on down, so it stands over the bridge nowhere", np.allclose(down[near_ & (at[:, 0] == 2)], 99.78) and
      np.allclose(down[near_ & (at[:, 0] == 38)], 99.98))
hump = ground_under([("a", ((0, 0), (40, 0)), (100.0, 108.0))], z=99.6)[2]
check("nor does it climb with a bridge that is steeper than its road", np.allclose(hump[near_ & (at[:, 0] == 2)], 99.98) and (hump[at[:, 0] > 3] == 99.6).all())
at, z_, got, st, _f = ground_under([span], z=99.9, ground=[(("by", "g"), [line((1, -30), (1, 30))])])
check("a street under a bridge's first metres is not buried for that", got[(at[:, 0] <= 6)].max() == 99.9 and np.allclose(got[near_ & (at[:, 0] == 38)], 99.98))
def twins(low, z=99.3):
    """the ground at two bridges side by side, 2 m from edge to edge, the other one that much lower: the same whichever is looked at first"""
    two = [("a", ((0, 0), (40, 0)), (100.0, 100.0)), ("b", ((0, 11), (40, 11)), (100.0 - low, 100.0 - low))]
    a, b = (ground_under(t, z=z)[2] for t in (two, two[::-1]))
    return a if (a == b).all() else None


seat, by_b = at[:, 0] == 2, np.abs(at[:, 1] - 11) <= half_
mine = np.abs(at[:, 1]) <= 4.5
check("nor does it stand through a lower bridge beside it", np.allclose(twins(0.4)[seat & by_b & ~mine], 99.58) and np.allclose(twins(0.4)[seat & (np.abs(at[:, 1] - 11) <= 4.5)], 99.58))
check("but the ground a car is driven onto the higher one from is not dug away for the other's edge", np.allclose(twins(0.4)[seat & mine], 99.98))
check("nor where it stood over both of them", np.allclose(twins(0.4, 101.0)[seat & mine], 99.98) and np.allclose(twins(0.4, 101.0)[seat & by_b & ~mine], 99.58))
check("only where that is far lower it ends at its edge", np.allclose(twins(0.9, 99.05)[seat & mine & by_b], 99.08) and np.allclose(twins(0.9, 99.05)[seat & mine & ~by_b], 99.98))
check("and further on under them each ends right under its own and beside the other", np.allclose(twins(0.4, 101.0)[(at[:, 0] == 20) & by_b], 99.55))
at, z_, got, st, _f = ground_under([("a", ((0, 0), (40, 0)), (100.0, 104.0))], z=101.0)
check("a bridge that rises is cut free only where it is low", (got[near_ & (at[:, 0] < 10)] < 101.0).all() and (got[near_ & (at[:, 0] > 11)] == 101.0).all())
at, z_, got, st, _f = ground_under([span], ground=[(("on", "g"), [line((-30, 0), (0, 0))]), (("by", "g"), [line((-30, 11), (60, 11))])])
check("a road beside it keeps its ground, the triangles that reach onto its lanes too", (got[np.abs(at[:, 1] - 11) <= 3.0 + 0.5 + 8.0 ** 0.5] == 101.0).all())
check("the road that goes onto it keeps none past its end", np.allclose(got[near_ & (at[:, 1] < 4)], top_[near_ & (at[:, 1] < 4)]) and (got[at[:, 0] <= 0] == 101.0).all())
at, z_, got, st, _f = ground_under([span], ground=[(("rail", "r"), [line((20, -30), (20, 30))])])
check("nor does the ground under rails move", (got[np.abs(at[:, 0] - 20) <= 4.0 + 8.0 ** 0.5] == 101.0).all() and (got[near_ & (at[:, 0] < 12)] < 100.0).all())
at, z_, got, st, _f = ground_under([span], tubes=[((-20, 10), (60, 10))])
check("nor what lies over a tunnel beside it", (got[np.abs(at[:, 1] - 10) <= 3.0 + 1.0 + 0.5 + 8.0 ** 0.5] == 101.0).all() and (got[near_ & (at[:, 1] < 0)] < 100.0).all())
bent = [("a", ((0, 0), (20, 0)), (100.0, 100.0)), ("b", ((20, 0), (36, 12)), (100.0, 100.0))]
at, z_, got, st, _f = ground_under(bent, at=np.array([[20.5, -3.0], [21.0, -2.0], [-0.5, 0.0], [37.0, 12.5]]))
check("two bridges in a row leave nothing standing in the bend between them, and take nothing past their ends", got.tolist() == [99.95, 99.95, 101.0, 101.0])
at, z_, got, st, _f = ground_under(bent, z=99.8, at=np.array([[19.0, 0.0], [21.0, 1.0], [1.0, 0.0], [35.0, 11.0]]))
check("and nothing is filled up where one goes on from the other", np.allclose(got, [99.8, 99.8, 99.98, 99.98]))
some = np.array([[3.0, 1.0], [15.0, -6.9], [39.0, 8.0], [-3.0, 1.0]])
whole = dict(zip(map(tuple, ground_under([span], at=np.concatenate([some, some + 0.25, some * 1.7]))[0].tolist()),
                 ground_under([span], at=np.concatenate([some, some + 0.25, some * 1.7]))[2]))
check("a point's ground is the same whoever asks for it and with what others", all(whole[tuple(p)] == ground_under([span], at=p[None])[2][0] for p in some))
check("a bridge that is not built takes nothing", ground_under([("a", ((0, 0), (40, 0)), None)])[2].min() == 101.0)
at, z_, got, st, faults = ground_under([span], fails=OSError("no cell"))
check("where the map cannot be read the ground is as it was, and made again later", got is z_ and faults == [1])
try:
    ground_under([span], fails=type("Abandoned", (Exception,), {})())
    check("a job nobody wants any more ends", False)
except Exception as e:
    check("a job nobody wants any more ends", type(e).__name__ == "Abandoned")
check("who does not say what ground he means gets it as it was", ground_under([span], elev=None)[2].min() == 101.0)

# 21. a motorway's bridge as high as its road
def chain_graph(lines):
    """Earth's: the ends of the bridges, those within 0.5 m one, and (its start, its end, m along it) of each"""
    nodes, edges = [], []
    for ln in lines:
        two = []
        for p_ in (ln[0], ln[-1]):
            near_n = [i for i, q_ in enumerate(nodes) if np.hypot(*(p_ - q_)) < 0.5]
            two.append(near_n[0] if near_n else len(nodes))
            nodes += [] if near_n else [p_]
        edges.append((*two, np.r_[0.0, np.cumsum(np.hypot(*np.diff(ln, axis=0).T))]))
    return nodes, edges, None


class Bridges:
    """Earth's bridges: each as high as the hook has it, else as the ground at its ends"""
    def __init__(self, ground):
        self._ground = ground

    def _solve(self, comp, pool, ground):
        lines_ = [pool[k][1] for k in comp]
        got = flushed.DECK_Z_HOOK("frame", lines_, comp) or [None] * len(comp)
        return [self._ground(ln) if z is None else z for z, ln in zip(got, lines_)]

    def _end_ons_of(self, lines_, halves, levels, ground):
        """the ends in the middle of another bridge: Earth's"""
        ends_ = [(k, i, ln[i]) for k, ln in enumerate(lines_) for i in (0, -1)]
        return [(k, i, j, 0.0) for k, i, p_ in ends_ for j, ln in enumerate(lines_)
                if k != j and levels[k] == levels[j] and np.hypot(*(ln[1:-1] - p_).T).min() < halves[j]]


def flush(hook):
    """the hook for a bridge's own heights after the rule, for one that was there before"""
    global flushed
    flushed = types.SimpleNamespace(DECK_Z_HOOK=hook, BridgeProfiles=type("Bridges", (Bridges,), {}), _chain_graph=chain_graph,
                                    _pin=lambda nodes, deg, pins: np.where([any(np.hypot(*(n - q_)) < 1.0 for q_ in pins) for n in nodes], 1, deg),
                                    _ground_pins=lambda lines_, roads_: [r[0] for r in roads_])
    parts_ = {"grading": types.SimpleNamespace(ROAD_LIFT=0.04, _caught=lambda e: None), "roads": flushed}
    was_ = {n: sys.modules.get(n) for n in parts_}
    sys.modules.update(parts_)
    try:
        fx._flush()
        return flushed.DECK_Z_HOOK
    finally:
        for n, m in was_.items():
            sys.modules.pop(n) if m is None else sys.modules.__setitem__(n, m)


def solved(ground, ends, z=10.0, roads_=()):
    """the heights of bridges of (x, y) ends that were solved at z, those of an id "own" by Earth itself"""
    wide = types.SimpleNamespace(width=8.0)
    pool_ = {f"{'own' if e is None else 'd'}{n}": (wide, np.linspace(ln[0], ln[-1], 5).astype(float), 0.0, 1) for n, (ln, e) in enumerate(ends)}
    flush(lambda frame, lines_, fids=None: [None if f[:3] == "own" else np.full(len(ln), z) for ln, f in zip(lines_, fids)])
    return flushed.BridgeProfiles(ground)._solve(list(pool_), pool_, {("r", "g"): [line(*r) for r in roads_], ("t", "r"): [line((40, 0), (90, 0))]})


hook = flush(lambda frame, lines, fids=None: [np.array([9.0, 9.5]), None] if fids else None)
one = [np.array([[0.0, 0.0], [40.0, 0.0]]), np.array([[0.0, 9.0], [40.0, 9.0]])]
got = hook("frame", one, ["a", "b"])
check("a motorway's bridge is as high as the road that goes onto it, a street's as it was", np.allclose(got[0], [9.04, 9.54]) and got[1] is None)
check("where no bridge has a height of its own there is still none", hook("frame", one) is None and flush(None) is None)
slope = lambda p: 9.59 + np.asarray(p)[:, 0] * 0.69 / 40.0          # noqa: E731 (the road's ground: 41 cm under the start, 28 cm over the end)
got = solved(slope, [(((0, 0), (40, 0)), 1)])[0]
check("a road beside another at another height is pulled off its height: its bridge starts and ends on it, and goes evenly from one to the other",
      np.allclose(got, [9.59, 9.7625, 9.935, 10.1075, 10.28]))
got = solved(slope, [(((0, 0), (40, 0)), 1), (((40, 0), (80, 0)), 1)])
check("where the next bridge goes on from it both stay at one height", np.allclose([got[0][0], got[0][-1], got[1][0]], [9.59, 10.04, 10.04]))
got = solved(slope, [(((0, 0), (40, 0)), 1), (((40, 0), (80, 0)), 1)], roads_=[((40, 0), (40, 60))])
check("but where a road goes on from there too, that is as high as the road", np.allclose([got[0][-1], got[1][0]], [10.28, 10.28]))
got = solved(slope, [(((0, 0), (40, 0)), 1), (((0, 9), (40, 9)), None)])
check("a street's bridge is as it was beside it too", np.allclose(got[1], slope(np.linspace((0, 9), (40, 9), 5))) and np.allclose(got[0][0], 9.59))
got = solved(slope, [(((0, 0), (40, 0)), 1), (((21, 2), (60, 20)), 1)])
check("a ramp's end on another bridge is not laid on the ground below", np.allclose(got[1][[0, -1]], [10.04, slope(np.array([[60, 20]]))[0]]) and np.allclose(got[0][0], 9.59))
got = solved(lambda p: np.where(np.asarray(p)[:, 0] < 20, 8.5, 10.1), [(((0, 0), (40, 0)), 1)])[0]
check("ground too far under a bridge's end is not the road that goes onto it", np.allclose(got[[0, -1]], [10.04, 10.1]))


def fails(p):
    raise OSError("the map is short")


check("and if it cannot be read the bridge is as high as its road should be", np.allclose(solved(fails, [(((0, 0), (40, 0)), 1)])[0], 10.04))

# a module of HOOKS asks for its parts itself, and gets none while the switch is off
got, fx.HOOKS = [], {"some": [("part", lambda: got.append(1)), ("broken", lambda: 1 / 0), ("next", lambda: got.append(2))]}
os.environ.pop(fx.ENV, None)
fx.attach("some")
check("off: nothing is touched", not got and "some" in fx.HOOKS)
os.environ[fx.ENV] = "on"
fx.attach("some")
fx.attach("some")
check("on: each part once, one that fails is left out", got == [1, 2] and [how for _w, how in fx.REPORT[-3:]][::2] == ["on", "on"]
      and "ZeroDivisionError" in fx.REPORT[-2][1])

print("failed:", bad)
sys.exit(bad > 0)
