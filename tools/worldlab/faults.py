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
STEP = int(1.0 / drive.DS)    # samples a metre
GONE_M = 8.0                # a road the other capture has no driven road this near to, at its height, is not there any more
DRAWN_M = 0.5               # a road drawn this near the wheels' height is the one they are on;
HIDDEN_M = 0.005            # further than this under it, one does not see it
PAVED = ("bngEarthGroundAsphalt", "bngEarthGroundCobble", "bngEarthGroundPavers", "bngEarthGroundBrick")    # (server/surface.py MATERIALS)
# what is drawn over a road's surface or the ground's paving: paint, gutters, wear, soft edges (server/roadmesh.py layer_of, v2_rank)
OVERLAY = re.compile(r"(bne_snow_)?(line_|crossing|roadmarkings|gutter|bne_(wear|crack|spot|edge)_)|road_tramline|m_metal_grid_drain|.*road_edge_")
HERE_M = 0.7                # a wheel this near is in the same place (its other side's is twice as far away)
OVERLAY_M = 30.0            # it is a strip or a spot, which a lane's middle may just touch: it is there if there is some this near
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


def overlay(shape):
    """Which triangles of a road's shape are not its surface."""
    return np.array([bool(OVERLAY.match(str(m))) for m in shape.materials] + [False])[shape.tri_mat]           # (-1: no material)


def _near(p, q, r):
    """For each point of p: is one of q within r of it on the ground (or in the square of side 2 r round it), and within
    drive.LOST_M in height?"""
    out = np.zeros(len(p), bool)
    if not len(p) or not len(q):
        return out
    low = np.floor(np.minimum(p[:, :2].min(0), q[:, :2].min(0)) / r) - 2
    wide = int(max(p[:, 1].max(), q[:, 1].max()) / r - low[1]) + 4

    def cell(xy):
        i = (np.floor(xy[:, :2] / r) - low).astype(np.int64)
        return i[:, 0] * wide + i[:, 1]
    ids = cell(q)
    order = np.argsort(ids, kind="stable")
    ids, own = ids[order], cell(p)
    for step in (i * wide + j for i in (-1, 0, 1) for j in (-1, 0, 1)):
        k = np.nonzero(~out)[0]
        for k in np.array_split(k, len(k) // 20_000 + 1):
            lo, hi = np.searchsorted(ids, own[k] + step, "left"), np.searchsorted(ids, own[k] + step, "right")
            m = hi - lo
            if m.sum():
                i = np.repeat(k, m)
                j = order[np.repeat(lo - np.r_[0, np.cumsum(m)[:-1]], m) + np.arange(int(m.sum()))]
                out[i[(np.abs(p[i] - q[j]) <= (r, r, drive.LOST_M)).all(1)]] = True
    return out


def gone(a, b):
    """{vehicle: {"road_m": metres of lane driven in a with no road driven near by in b, "floor_m": of those where b has the
    road without a floor, "tunnel_m": of the others in a tunnel that b did not build, or has a road over the hill for, "at":
    where, in lat, lon, "undrawn_m": metres driven in both where the surface of the road that was drawn (or, of
    one without, its markings) is not there or under the ground now, "unpaved_m":
    where the ground was paved and is not now, "undrawn_at", "unpaved_at"}}: a road that is not there has no fault to tell. One
    that is only higher or lower in b is there."""
    names = {}

    def look(sc, lanes, off=0.0, wheel=None):
        """For every metre of the lanes, or for a wheel's way off m to their left: [how far over the wheels the drawn road's surface is, and what is drawn over a road (-inf: there is
        none), are they on the ground, on a paved part of it]."""
        x = np.concatenate([(ln["x"] - ln["ty"] * off)[::STEP] for ln in lanes])
        y = np.concatenate([(ln["y"] + ln["tx"] * off)[::STEP] for ln in lanes])
        z = np.concatenate([(np.full(len(ln["x"]), np.nan) if "mid" not in ln else ln["mid"] if wheel is None else ln["z"][wheel])[::STEP]
                            for ln in lanes])                                       # (none: a lane that was not judged)
        roads = [o for o in sc.objs if o.id.startswith(("roads:", "skin:")) and o.what in drive.scenemod.DRAWN_ROADS]
        drawn = np.full((len(x), 2), -np.inf)
        for n, pick in enumerate((lambda s: ~overlay(s), overlay)):
            pt, h, on, up = drive.Solid(sc, x, y, roads, pick).over(x, y)
            d = h - z[pt]
            k = (on > 0) & up & (np.abs(d) <= DRAWN_M)                              # (on 0: the terrain)
            np.maximum.at(drawn[:, n], pt[k], d[k])
        blk = sc.block
        ground = np.abs(drive.terrain_height(blk, x, y) - z) < 0.02
        paved = np.zeros(len(x), bool)
        if blk.ground is not None:
            k = np.nonzero(ground)[0]
            names = np.isin(np.array([*blk.materials] + [""] * (256 - len(blk.materials))), PAVED)
            i, j = (np.floor((q[k] - q0) / blk.s).astype(int) for q, q0 in ((x, blk.x0), (y, blk.y0)))
            paved[k] = names[blk.ground[j, i]]
        return np.c_[drawn, ground, paved]

    def points(side, vehicle):
        """(place, [state, in a tunnel, driven back, the graph's height, a number for the graph's road], look()) every metre, and
        (place, look()) of the two wheels there, the left ones first."""
        rows, half = [(np.zeros((0, 3)), np.zeros((0, 5)), np.zeros((0, 2)))], drive.VEHICLES[vehicle].track / 2
        lanes = list({id(ln): ln for (v, _, _), ps in side.lanes.items() if v == vehicle for ln, _, _ in ps}.values())
        for ln in lanes:
            x, y, z = ln["at"]
            road = np.array([names.setdefault(tuple(sorted(map(str, e[:2]))), len(names)) for e in ln["edge"]])[ln["which"]]
            rows.append((np.c_[x, y, z][::STEP], np.c_[ln["state"], ln["bore"], np.full(len(x), ln["back"]), np.where(
                np.isfinite(ln["road_z"]), ln["road_z"], z), road][::STEP], np.c_[-ln["ty"], ln["tx"]][::STEP]))
        at, had, left = map(np.concatenate, zip(*rows))
        if not lanes:
            return at, had, np.zeros((0, 4)), at, np.zeros((0, 4))
        ways = [at + np.c_[left * s * half, np.zeros(len(at))] for s in (1, -1)]
        return at, had, look(side.sc, lanes), np.concatenate(ways), np.concatenate([look(side.sc, lanes, s * half, w) for w, s in enumerate((1, -1))])

    def as_high(p, z):
        return np.c_[p[:, :2], np.broadcast_to(z, len(p))]
    out = {}
    for v in a.drove:
        (p, had, was, wp, wwas), (q, has, now, wq, wnow) = points(a, v), points(b, v)
        k = (had[:, 0] == DRIVEN) & (had[:, 2] == 0)
        p, had, was, bore, wp, wwas = p[k], had[k], was[k], had[k, 1] > 0, wp[np.tile(k, 2)], wwas[np.tile(k, 2)]
        # what is higher or lower now: the graph's same road, or one that a has none at the height of. The wheels have to be on
        # it, not on the ground under a bridge that is gone, and a tunnel has to be one still
        on = (has[:, 0] == DRIVEN) & (np.abs(q[:, 2] - has[:, 3]) <= drive.LOST_M)
        new = np.zeros(len(q), bool)
        new[on] = ~_near(q[on], p, GONE_M)

        def without(some, r_m=GONE_M):
            """The points of p with none of these samples of b for them, r_m near."""
            r = q[some & (has[:, 0] == DRIVEN)]
            # (at the graph's height too: a bridge that was missing in a, driven under, is back)
            out = ~_near(p, r, r_m) & ~_near(as_high(p, had[:, 3]), r, r_m)
            for t in (False, True):
                m, s = np.nonzero(out & (bore == t))[0], some & on & ((has[:, 1] > 0) | (not t))
                out[m] = ~_near(as_high(p[m], 1e3 * had[m, 4]), as_high(q[s], 1e3 * has[s, 4]), r_m) \
                    & ~_near(as_high(p[m], 0.0), as_high(q[s & new], 0.0), r_m)
            return out

        def here(had_it, has_it):
            """The metres where a wheel of a had it, and b has a wheel in the same place, but none there that has it: 8 m further on, or
            in the lane beside it, all may be well."""
            there = np.tile(has[:, 0] == DRIVEN, 2)
            return (had_it & _near(wp, wq[there], HERE_M) & ~_near(wp, wq[there & has_it], HERE_M)).reshape(2, -1).any(0)
        lost = without(np.ones(len(q), bool))
        surface, over = was[:, 0] >= 0, was[:, 1] >= 0
        shown = now[:, :2] >= -HIDDEN_M

        def paved(look):
            return (look[:, 3] > 0) | (look[:, 2] == 0)                             # (on a deck now: no ground)
        # (a surface by a surface: the lines of a road that is gone are no road. Where there was none, the ground's paving is the road)
        undrawn = ~lost & (surface & without(shown[:, 0]) | here(wwas[:, 0] >= 0, wnow[:, 0] >= -HIDDEN_M)
                           | over & ~surface & without(shown.any(1), OVERLAY_M))
        unpaved = ~lost & ((was[:, 3] > 0) & without(paved(now)) | here(wwas[:, 3] > 0, paved(wnow)))
        bare = (has[:, 0] == NO_FLOOR) | (has[:, 0] == DRIVEN) & ~on
        floor = lost & _near(p, as_high(q[bare], has[bare, 3]), GONE_M)
        hill = (has[:, 0] == NOT_BUILT) & (has[:, 1] > 0) | new
        tunnel = lost & ~floor & bore & _near(as_high(p, 0.0), as_high(q[hill], 0.0), GONE_M)
        out[v] = {"road_m": int(lost.sum()), "floor_m": int(floor.sum()), "tunnel_m": int(tunnel.sum()), "undrawn_m": int(undrawn.sum()),
                  "unpaved_m": int(unpaved.sum())}
        for name, k in (("at", lost), ("undrawn_at", undrawn), ("unpaved_at", unpaved)):
            if k.any():
                at = p[k][np.argmin(np.hypot(*(p[k, :2] - np.median(p[k, :2], 0)).T))]
                out[v][name] = [round(c, 6) for c in a.sc.latlon_of(at[0], at[1])]
    return out


def compare(a, b, vehicles=("car", "truck"), near=None):
    """{"vehicles": {"a": what each drove, "b"}, "gone": as gone(), "notes", "counts": {state: {"error", "warning"}}, "faults": {state: [place]}}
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
    return {"vehicles": {"a": a.drove, "b": b.drove}, "gone": gone(a, b), "notes": [f"{n}: {t}" for n, s in (("a", a), ("b", b)) for t in s.notes],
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
    L += [f"{v}: {g['road_m']} m of lanes driven in a have no road driven near by in b" + (f", {g['floor_m']} m of them because the road has no floor now"
          if g["floor_m"] else "") + (f", {g['tunnel_m']} m of them in a tunnel that is not built any more" if g["tunnel_m"] else "") + ", for one at {}, {}".format(*g["at"]) for v, g in d["gone"].items() if g["road_m"]]
    L += [f"{v}: {g['undrawn_m']} m of lanes with a drawn road in a are driven in b with none to be seen, for one at " + "{}, {}".format(*g["undrawn_at"])
          for v, g in d["gone"].items() if g["undrawn_m"]]
    L += [f"{v}: {g['unpaved_m']} m of lanes on paved ground in a are on other ground in b, for one at " + "{}, {}".format(*g["unpaved_at"])
          for v, g in d["gone"].items() if g["unpaved_m"]]
    L += [f"note: {n}" for n in d["notes"]]
    L.append("road faults (errors + warnings): " + ", ".join(f"{d['counts'][s]['error']}+{d['counts'][s]['warning']} {SAYS[s]}" for s in STATES))
    for s in STATES[:-1]:
        for p in d["faults"][s][:MOST]:
            L.append(f"  [{p['severity']}] {SAYS[s]}: {p['check']}  " + "  ".join(f"{k}={v}" for k, v in p.items() if k not in ("check", "severity")))
        if len(d["faults"][s]) > MOST:
            L.append(f"  ... and {len(d['faults'][s]) - MOST} more {SAYS[s]} (--json has all)")
    return "\n".join(L)
