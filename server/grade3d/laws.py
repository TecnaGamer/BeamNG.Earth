"""Step 5 of the 3D solve: what each path may do and what moving it off the terrain costs.

    lay(network, samples, ground) -> Laws

Per sample, the grading law of the member it lies on, which no answer goes past: the steepest grade and the tightest
vertical curve of its class and speed (gradeshapes.max_grade, curve_radius: AASHTO's grades plus the game's, v^2 / a).
A major road is also driven over as the drivability measure reads it (drive): at its class's driving speed (DRIVE_MS,
drivability's SPEED_MS) the vertical acceleration v^2 |z(s - C) - 2 z(s) + z(s + C)| / C^2 at most DRIVE_LIFT_G, over
DRIVE_CHORD_M = C (drivability's LIFT_HALF) at every point s of the line the solve's heights make (straight between its
samples, as the ground is built): solve.chords. Read at its samples as a curve law, change of grade at most the step
over R, the line between them measured up to 7 x 4 / 25 = 1.12 times the limit (Vienna's Suedtiroler Platz primary,
solved to the law, measured 0.216 g, #321). Each member keeps
its own along a path of several: a link going on into its motorway is a link up to where it joins it (Pregerson's HOV
connector, chained into the Century Freeway, climbed under the freeway's 844 m curves, its block with no answer). A
road on the ground may follow its own terrain (the user, 2026-12-04, AGENTS.md 3): its grade and vertical curve no
stricter than its terrain's own, read over the measure's chord (DRIVE_CHORD_M): the grade over a chord C centred on
each segment, the radius C^2 / |t(s - C) - 2 t(s) + t(s + C)| at each sample. The real road is drivable as built: held to
its class's 11.2 % and 193 m, Plymouth's Normandy Hill, climbing 14.5 % over the railway, sank 3.7 m into its hill
with the side streets joining it (#321). Where both its samples lie on the terrain: on a deck, in a tunnel, or stacked
over or under another line (STACK_M) its class's laws hold. A major road keeps its drive law whatever its terrain.
Every line also holds the measure's step law, whatever its class and terrain (Laws.chain): its change of grade at a
sample at most STEP_LAW (drivability's step_m: on a line straight between its samples the change of grade at a sample is
the measure's |z(s - 1) - 2 z(s) + z(s + 1)| there), its curve's radius at least its mean step over STEP_LAW. A service
road's 60 m curve at 4 m samples let it turn 0.13 at one sample, -4 % to its class's -17 %, over a smooth -12 % hillside
(Riva del Garda, Pontera, #500).

Per sample, its earthwork: the terrain it lies on (its smoothed ground) and what a metre off it costs, its length times
its carriageway's width times (its speed / REF_KMH)^2, so the faster line moves least. A deck, a rail deck and a tunnel
cost nothing: they span or bore. Nor does a sample where two lines are stacked (a crossing at two layers, STACK_M along
each either side): the heightmap has one height there and does not say whose, the square over a tunnel's trough or the
trough under the square.

Per sample, its floor: a road or a track on the ground by the sea is never under it. The sea's WaterBlock tiles flood
their whole square, and the tiles keep a square whole where it is mostly sea: seatiles splits the tiles away from a road
dug under the sea elsewhere (low_points), but not within seatiles.LOW_ROAD_SHORE_M of the sea (seatiles.near_sea, the
shore: the samples lay's shore marks). There, where its terrain stands at grading.UNDER_POLDER_M or higher, it stays at
the sea's surface plus grading.UNDER_SEA_M or its terrain, the lower (a road on a bank under that is not lowered); a
polder's, behind its dikes, has none. Its stacked samples too: the dip under a deck is where it went under. Away from
the sea there is no floor: a cutting, a basin behind a dam (Boston's Charles: its Storrow Drive links 1.3 to 2.6 m over
the sea), a polder's road.

- Tracks: OSM has no speed for a track. In a city (URBAN_ROADS_M of road within URBAN_R_M) a train runs at RAIL_CITY_KMH,
  its line bending as one that slow may (the curve's radius by that speed, RAIL_CITY_GRADE). Outside a city it runs at
  RAIL_KMH with RAIL_GRADE. A track's city is read where it is (cities: its places every CITY_STEP_M along it), not
  once for its whole path: Shanghai South's flyover track and the track it leaves, read at their paths' middles (one in
  the city, one in an empty yard 1.8 km off), were held to 3.5 % and 2.5 % under the same streets, and their 14.2 m
  over and under the Humin elevated 214 m from their switch had no answer (#267). layers.Reach reads the same grades:
  what the laws let two places part by decides whether the map's joins hold them together."""
from dataclasses import dataclass

import numpy as np

import grading as _grading
import gradeshapes as _gsh
import seatiles as _seatiles
from . import network as _network
from . import problem as _problem

REF_KMH = 50.0              # km/h at which a metre of road a metre wide a metre off its terrain costs 1
STACK_M = 8.0               # m along each line either side of a crossing at two layers where the terrain is neither's
RAIL_KMH = 120.0            # a track's speed outside a city
RAIL_CITY_KMH = 50.0        # ... and in one
RAIL_CITY_R_MIN_M = 300.0   # m: the tightest vertical curve of a track in a city (outside: gradeshapes.R_MIN_RAIL_M)
RAIL_GRADE = 0.025          # a track's grade outside a city (the survey's 99th percentile over 100 m)
RAIL_CITY_GRADE = 0.035     # ... and in one
URBAN_R_M = 250.0           # a track's place is in a city with URBAN_ROADS_M of road within this of it
URBAN_ROADS_M = 3000.0      # (streets 100 m apart: ~5000 m within 250 m; open country a few hundred)
CITY_STEP_M = 50.0          # m between a track's places where its city is read (a sample's: its nearest place's)
DRIVE_LIFT_G = 0.20         # the vertical acceleration a crest or a dip gives at the class's speed, at most (lift_g)
DRIVE_MS = {"motorway": 36.0, "trunk": 28.0, "primary": 25.0, "secondary": 22.0}   # m/s (drivability.SPEED_MS)
DRIVE_CHORD_M = 5.0         # m: half the chord the vertical acceleration is read over (drivability.LIFT_HALF)
MIN_CHORD_M = DRIVE_CHORD_M / 2.0   # m: a path's terrain curve is read over half a chord this long at least (a path
                            # of 5 m: shorter, the terrain's own noise; the class's curve holds)
DRIVE_G = 9.81              # m/s^2 (drivability.G)
STEP_LAW = 0.10             # the change of grade a line may make at one sample, at most (drivability's step_m limit)
EARTH_KINDS = ("ground", "rail")


@dataclass
class Laws:
    """Per sample (N,): urban (a track's sample in a city, cities; False for roads); by the member it lies on (and its
    city): grade (its steepest), R (its vertical curve's least radius, m), kmh; t (its terrain), w (what a metre off it
    costs; 0: nothing), glim (the grade allowed from it to the next sample of its path; 0 at a path's last); drive (the
    radius, m, its drive law reads a chord's change of grade at, drive_radius; 0: none), lo (the least height it may
    have, the sea's floor; -inf: none); tube (in a tunnel: its terrain is the hill over it, not its ground,
    solve._tube_line)."""
    grade: np.ndarray
    R: np.ndarray
    kmh: np.ndarray
    urban: np.ndarray
    t: np.ndarray
    w: np.ndarray
    glim: np.ndarray
    drive: np.ndarray
    lo: np.ndarray
    tube: np.ndarray = None

    def chain(self, samples, p):
        """Path p's law as the solve reads it: t, w, xy (its samples' places), ds (m between its samples), glim (per
        segment), R, drive, lo and tube (per sample), step."""
        sl = samples.of(p)
        ds = np.maximum(np.diff(samples.s[sl]), 1e-3)
        tube = np.zeros(sl.stop - sl.start, bool) if self.tube is None else self.tube[sl]
        R = self.R[sl].copy()
        if len(R) >= 3:             # (the step law: an inner sample's curve at least its mean step over STEP_LAW)
            inner = R[1:-1]
            R[1:-1] = np.where(inner > 0, np.maximum(inner, (ds[:-1] + ds[1:]) / 2.0 / STEP_LAW), inner)
        return dict(t=self.t[sl], w=self.w[sl], xy=samples.xy[sl], ds=ds, glim=self.glim[sl][:len(ds)],
                    R=R, drive=self.drive[sl].copy(), lo=self.lo[sl], tube=tube,
                    step=float(samples.h[p]))


def road_length_near(network, xy, r=URBAN_R_M):
    """m of road (ground, decks and tunnels; not tracks, not footpaths) within r of each point xy (k, 2): the members'
    segments by their midpoints, binned on a grid of r."""
    mids, lens = [], []
    for i, m in enumerate(network.members):
        line = network.net.lines[i]
        if _network.family(m.kind) != "road" or (m.cls or "") in _gsh.PATHS or len(line) < 2:
            continue
        mids.append((line[1:] + line[:-1]) / 2.0)
        lens.append(np.hypot(*np.diff(line, axis=0).T))
    xy = np.asarray(xy, np.float64).reshape(-1, 2)
    out = np.zeros(len(xy))
    if not mids:
        return out
    mid, ln = np.concatenate(mids), np.concatenate(lens)
    bins = {}
    for k, key in enumerate(map(tuple, np.floor(mid / r).astype(np.int64).tolist())):
        bins.setdefault(key, []).append(k)
    bins = {k: np.asarray(v) for k, v in bins.items()}
    for q, (a, b) in enumerate(np.floor(xy / r).astype(np.int64).tolist()):
        for da in (-1, 0, 1):
            for db in (-1, 0, 1):
                ks = bins.get((a + da, b + db))
                if ks is not None:
                    out[q] += float(ln[ks][np.hypot(*(mid[ks] - xy[q]).T) <= r].sum())
    return out


def cities(network):
    """{path: city (k + 1,) bool} of each path with a track on it: its places at k even intervals of CITY_STEP_M at
    most along it, its two ends included, each in a city or not (URBAN_ROADS_M of road within URBAN_R_M of it). Read
    once per network (network.cities): the laws and layers' Reach read one answer."""
    if network.cities is not None:
        return network.cities
    from . import samples as _samples
    marks = {}
    for p, path in enumerate(network.paths):
        if any(_network.family(network.members[i].kind) == "rail" for i in path.members()):
            k = max(1, int(np.ceil(float(path.length) / CITY_STEP_M)))
            marks[p] = _samples._along(network.net, path, np.linspace(0.0, float(path.length), k + 1))[0]
    out = {}
    if marks:
        near = road_length_near(network, np.concatenate(list(marks.values()))) >= URBAN_ROADS_M
        at = np.cumsum([0] + [len(v) for v in marks.values()])
        out = {p: near[a:b] for p, a, b in zip(marks, at[:-1], at[1:])}
    network.cities = out
    return out


def _place(network, p, s, k):
    """The index of the nearest of path p's k + 1 places (cities') to each arc length s."""
    L, s = float(network.paths[p].length), np.asarray(s, np.float64)
    return np.clip(np.rint(s / L * k) if L > 0 else np.zeros(s.shape), 0, k).astype(np.int64)


def city_at(network, p, s):
    """bool per arc length s (m) of path p: whether its track is in a city there (its nearest place of cities')."""
    s = np.atleast_1d(np.asarray(s, np.float64))
    c = cities(network).get(p)
    return np.zeros(len(s), bool) if c is None else c[_place(network, p, s, len(c) - 1)]


def city_in(network, p, lo, hi):
    """Whether path p's track is in a city anywhere between arc lengths lo and hi (city_at of any sample there)."""
    c = cities(network).get(p)
    if c is None:
        return False
    i0, i1 = _place(network, p, [lo, hi], len(c) - 1)
    return bool(c[i0:i1 + 1].any())


def member_law(m, urban=False):
    """(grade, vertical curve radius m, km/h) of member m (a track's by urban)."""
    if _network.family(m.kind) == "rail":
        kmh = float(m.kmh) if m.kmh else (RAIL_CITY_KMH if urban else RAIL_KMH)
        v = kmh / 3.6
        r_min = RAIL_CITY_R_MIN_M if urban else _gsh.R_MIN_RAIL_M
        return (RAIL_CITY_GRADE if urban else RAIL_GRADE), max(r_min, v * v / _gsh.A_VERT_RAIL), kmh
    return float(_gsh.max_grade(m)), float(_gsh.curve_radius(m)), float(_gsh.speed(m))


def drive_radius(m):
    """The radius (m) whose curve a major road's member m is driven over at DRIVE_LIFT_G at its class's driving speed
    (DRIVE_MS, not its limit: a car drives a city's 50 km/h secondary at 80; a link as its road: Suedtiroler Platz's
    secondary links, 9 m decks, rose 2 m to a crest at 22 %): v^2 / (DRIVE_LIFT_G g), the drive law's (solve.chords);
    None for others (a street, a track)."""
    if _network.family(m.kind) != "road":
        return None
    v = DRIVE_MS.get(str(m.cls or "").replace("_link", ""))     # (a link driven as its road: drivability's)
    if v is None:
        return None
    return v * v / (DRIVE_LIFT_G * DRIVE_G)


def law_of(m, urban=False):
    """(grade, vertical curve radius m, km/h, drive radius m or 0) member m is held to: member_law's and drive_radius."""
    grade, rad, kmh = member_law(m, urban)
    dr = drive_radius(m)
    return grade, rad, kmh, (0.0 if dr is None else dr)


def stacked(network, samples):
    """bool (N,): the samples of a crossing at two layers, those its clearance holds (under or over the other's
    carriageway: problem._reach) and STACK_M along their path past them."""
    out = np.zeros(len(samples), bool)
    for pa, ia, pb, ib, lay in samples.crossings:
        if lay.upper is None:
            continue
        for (p, i, m), (o, j, mo) in (((pa, ia, lay.a), (pb, ib, lay.b)), ((pb, ib, lay.b), (pa, ia, lay.a))):
            sl = samples.of(p)
            s = samples.s[sl]
            k = _problem._reach(samples, p, i, o, j, float(network.members[mo].half) + _problem.CLEAR_PAD_M)
            out[sl.start + np.flatnonzero((s >= s[k[0]] - STACK_M) & (s <= s[k[-1]] + STACK_M))] = True
    return out


def yields(network, samples, grade, R):
    """(keep, free) bool (N,) each: where a road on the ground crosses under or over a deck or a railway at two layers,
    the structure takes the clearance and the road keeps its ground (AGENTS.md 3: "a road that is neither an overpass
    nor a tunnel stays at ground level ... it is not dug under its ground, nor lifted off it, to make room for another
    structure"; AGENTS.md 5: the bridge lands where the map says, the road meeting it rises or falls back from it within
    its grade limits until it meets the ground, the earth filled or cut under it; the coordinator, #487). keep: the
    road's samples of the crossing (those stacked() frees), which keep their earthwork; free: the structure's path
    within the reach its grade law needs to make the clearance (the clearance over its grade, eased in and out on its
    vertical curve, along it either side), which rises or sinks at no cost, on fill or in a cut. Perth's Ellenbrook Line
    crosses the Tonkin Hwy roundabouts on two 24 m decks, on the ground on the island between, and Tonkin Hwy passes
    over them on its own decks: the ring, cheaper to move than the railway's track or the motorway's approaches, was dug
    2.9 m under them (its stacked samples cost nothing), its grade carrying the dip round the loop to its slip lane."""
    keep, free = np.zeros(len(samples), bool), np.zeros(len(samples), bool)
    kind = [m.kind for m in network.members]
    for pa, ia, pb, ib, lay in samples.crossings:
        if lay.upper is None:
            continue
        ends = ((pa, ia, lay.a), (pb, ib, lay.b))
        road = [kind[m] == "ground" for _p, _i, m in ends]
        built = [kind[m] in ("deck", "rail_deck", "rail") for _p, _i, m in ends]     # (a deck, or a railway)
        if road[0] and built[1]:
            (pr, ir, mr), (pl, il, ml) = ends
        elif road[1] and built[0]:
            (pr, ir, mr), (pl, il, ml) = ends[::-1]
        else:
            continue
        sl = samples.of(pr)
        s = samples.s[sl]
        k = _problem._reach(samples, pr, ir, pl, il, float(network.members[ml].half) + _problem.CLEAR_PAD_M)
        keep[sl.start + np.flatnonzero((s >= s[k[0]] - STACK_M) & (s <= s[k[-1]] + STACK_M))] = True
        sl = samples.of(pl)
        s = samples.s[sl]
        g, r = float(grade[sl.start + il]), float(R[sl.start + il])
        reach = float(lay.need) / g + g * max(r, 0.0) if g > 0 else np.inf     # (its grade, eased in and out at its curve)
        free[sl.start + np.flatnonzero(np.abs(s - s[il]) <= reach + STACK_M)] = True
    return keep, free

FILL_REACH_M = 40.0        # m: how far from a deck's mapped end its approach may still be on its embankment's slope (#510)


def fill_up(network, samples, t):
    """t (N,) raised in place where a deck's map line ends down its embankment: its approach stands on the fill, at the
    embankment's top, from the deck's end to the crest its terrain rises to within FILL_REACH_M (AGENTS.md 5: the bridge
    lands where the map says, the road meeting it rises from it to the ground, filled under). Tartu mnt's decks over the
    Juri roundabout (Estonia) end part-way down their embankments: priced against the slope, the approach pulled the
    deck down 1.5 m over the street under it, dug to clear it (#510, grading's fill_abutment, #684)."""
    if not getattr(_grading, "ABUT_FILL_ON", True):     # (BNE_ABUT_FILL=off: grading's switch for the fill, #684)
        return
    kind = np.array([m.kind for m in network.members], dtype=object)
    for p in range(len(network.paths)):
        sl = samples.of(p)
        dk = np.isin(kind[samples.member[sl]], ("deck", "rail_deck"))
        if not dk.any() or dk.all():
            continue
        s, tp = samples.s[sl], t[sl]
        n = len(s)
        for i in np.flatnonzero(dk):
            for step in (-1, 1):
                j = i + step
                if not 0 <= j < n or dk[j]:
                    continue
                k, top = j, False       # (up its slope to the top: where its terrain stops rising, within reach)
                while 0 <= k + step < n and not dk[k + step]:
                    if tp[k + step] <= tp[k] + 1e-3:
                        top = True
                        break
                    if abs(s[k + step] - s[j]) > FILL_REACH_M:
                        break
                    k += step
                if top and tp[k] > tp[j] + 0.1:
                    lo, hi = min(j, k), max(j, k)
                    tp[lo:hi + 1] = np.maximum(tp[lo:hi + 1], tp[k])

def lay(network, samples, ground, shore=None):
    """The Laws of the network's paths (step 1) over their samples (step 3) and smoothed ground (step 4); shore (N,)
    bool: the samples by the sea (region.shore; None: none)."""
    N = len(samples)
    urban = np.zeros(N, bool)
    grade, R, kmh, drive = np.zeros(N), np.zeros(N), np.zeros(N), np.zeros(N)
    t = np.asarray(ground, np.float64).copy()
    w, wall, glim = np.zeros(N), np.zeros(N), np.zeros(N)
    kind = np.array([m.kind for m in network.members], dtype=object)
    half = np.array([float(m.half) for m in network.members])
    for p in cities(network):           # (a track's city: where each of its samples is)
        urban[samples.of(p)] = city_at(network, p, samples.s[samples.of(p)])
    earth = np.isin(kind[samples.member], EARTH_KINDS) & ~stacked(network, samples)
    fill_up(network, samples, t)
    for p, path in enumerate(network.paths):
        sl = samples.of(p)
        key = list(zip(samples.member[sl].tolist(), urban[sl].tolist()))
        law = {k: law_of(network.members[k[0]], k[1]) for k in set(key)}
        grade[sl], R[sl], kmh[sl], drive[sl] = (np.array([law[k][j] for k in key]) for j in range(4))
        mem = samples.member[sl]
        ds = np.diff(samples.s[sl])
        span = np.r_[ds, 0.0] / 2 + np.r_[0.0, ds] / 2 if len(ds) else np.ones(1)   # (m of the path each sample stands for)
        on = earth[sl]
        wall[sl] = span * 2.0 * half[mem] * (kmh[sl] / REF_KMH) ** 2
        w[sl] = np.where(on, wall[sl], 0.0)
        n = sl.stop - sl.start
        if n < 2:
            continue
        # (its own terrain, read over the measure's chord C, where the samples lie on the terrain: the grade over a
        # chord centred on each segment, the radius at each sample; a segment across a joint of two members, the joint
        # inside it, the grade of either)
        # (a chord on the path: shortened alike either side where the path ends nearer than C)
        s, g = samples.s[sl], t[sl]
        mid = (s[:-1] + s[1:]) / 2.0
        h = np.maximum(np.minimum(DRIVE_CHORD_M / 2.0, np.minimum(mid - s[0], s[-1] - mid)), 1e-3)
        own = np.abs(np.interp(mid + h, s, g) - np.interp(mid - h, s, g)) / (2.0 * h)
        seg = np.maximum(grade[sl][:-1], grade[sl][1:])
        glim[sl.start:sl.stop - 1] = np.maximum(seg, np.where(on[:-1] & on[1:], own, 0.0))
        # (its curve over the whole chord centred on a sample, every sample of it on its ground; a sample nearer the
        # path's end than half a chord reads the nearest sample's whose chord is the path's longest, not one cut short:
        # cut to a metre it read the terrain's own noise, a 0.48 m radius by Vienna's Suedtiroler Platz, not the
        # measure's chord)
        hk = np.minimum(DRIVE_CHORD_M, np.minimum(s - s[0], s[-1] - s))
        bend = np.abs(np.interp(s - hk, s, g) - 2.0 * g + np.interp(s + hk, s, g))
        off_c = np.r_[0, np.cumsum(~on)]
        lo_k = np.searchsorted(s, s - hk - 1e-9, "left")
        hi_k = np.searchsorted(s, s + hk + 1e-9, "right")
        whole = on & (off_c[hi_k] - off_c[lo_k] == 0)
        own_k = np.where(whole & (bend > 1e-9), hk * hk / np.maximum(bend, 1e-9), np.inf)
        ck = np.flatnonzero(hk >= hk.max() - 1e-9)     # (the samples whose chord is the path's longest: one run of them)
        near = np.clip(np.arange(n), ck[0], ck[-1])
        inner = on & (hk.max() > MIN_CHORD_M) & whole[near]
        own_r = own_k[near]
        R[sl] = np.where(inner & (R[sl] > 0), np.minimum(R[sl], own_r), R[sl])
    # (a road on the ground crossed by a deck or a railway keeps its ground; the structure takes the clearance, #487)
    keep, free = yields(network, samples, grade, R)
    keep &= np.isin(kind[samples.member], EARTH_KINDS)
    w[keep] = wall[keep]
    w[free & ~keep] = 0.0
    # (the sea's floor: every sample by the sea of a line on the ground, stacked or not, whose terrain is no polder's)
    lo = np.full(N, -np.inf)
    dry = np.isin(kind[samples.member], EARTH_KINDS) & (t >= _grading.UNDER_POLDER_M)
    dry &= np.zeros(N, bool) if shore is None else np.asarray(shore, bool)
    lo[dry] = np.minimum(t[dry], _seatiles.SEA_E + _grading.UNDER_SEA_M)
    return Laws(grade, R, kmh, urban, t, w, glim, drive, lo, kind[samples.member] == "tunnel")


def summary(laws):
    """Counts of what the laws hold."""
    return dict(city_track_samples=int(laws.urban.sum()), on_terrain=int((laws.w > 0).sum()),
                free=int((laws.w == 0).sum()))
