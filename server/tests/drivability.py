"""Drivability of the roads round reported places: the heights a car's wheels meet, measured offline on the replays
(fixtures/drive_*.npz and fixtures/interchange_*.npz, tools/capture_interchange_fixture.py; interchanges.load).

    python server/tests/drivability.py [NAME ...]             # each site's score against the baseline's
    python server/tests/drivability.py --baseline [NAME ...]  # the baseline's scores, without measuring
    python server/tests/drivability.py --json [NAME ...]      # one JSON line per site
    python server/tests/drivability.py --update [NAME ...]    # write those sites' measurements to the baseline
    (--jobs N or BNE_DRIVE_JOBS: sites measured at once, each in its own process; default: one per CPU)

measure(name) reports, for the roads within RADIUS_M of the place:
  steps   metres of wheel track with a step over its limit
  parts   {"<surface>:<feature id>": {metric: value, metric_at: [x, y], "class"}} of every part with a metric over its
          limit (METRICS); x / y: m east / north of the place where that metric is largest
Metrics (1 m samples z):
  step_m  |z(s - 1) - 2 z(s) + z(s + 1)| on every wheel track: a ledge or a kink, not a hill (a steady 30 % grade has
          none, a 1 m ledge is a 1 m step)
  grade   |z(s + 4) - z(s)| / 4 on a major road's centre line: a ramp no car climbs
  lift_g  v^2 |z(s - 5) - 2 z(s) + z(s + 5)| / 25 / g on a major road's centre line, v its class's speed (SPEED_MS):
          the vertical acceleration of a car at that speed, a crest that throws it or a dip that bottoms it out
Surfaces: a road on the ground on the graded physics ground (Grader.apply with ROAD_LIFT, as the terrain blocks) along
three wheel tracks; a bridge deck or a tunnel floor on its profile (centre line) with LEAD_M of what joins it before
and after: the deck or tunnel that meets it there, else the road on the ground; a deck where the ground is higher on
that ground (the car meets the higher surface).

score(): how far a site's roads are from drivable, one number: per bad part and metric log2(value / limit), so halving
a defect takes a point off and fixing it takes all of its points; 0 when every road is within the limits.

test_drivability.py holds every site to fixtures/drivability_baseline.json (steps and each part's metrics): no part may
get worse and no part may become bad, and an improvement must be written back (--update) so that it cannot get worse
again. The fixtures never change, so a part's id names the same road in every run.
"""
import argparse
import hashlib
import json
import math
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import interchanges  # noqa: E402
import dmath  # noqa: E402
import dnp  # noqa: E402
import mapgeom  # noqa: E402

BASELINE = Path(__file__).parent / "fixtures" / "drivability_baseline.json"
SITES = {       # name: (fixture prefix, what was reported)
    "torbole_adige_tunnel": ("drive", "Torbole: the mountainside reaching onto the street over the Adige-Garda tunnel"),
    "riva_pontera_tunnel": ("drive", "Riva del Garda, Pontera nuova: a steep hill after a small tunnel"),
    "riva_gardesana": ("drive", "Riva del Garda, Via Gardesana: something on top of the road"),
    "casagranda_bridge": ("drive", "Galleria Casagranda: a large incline between the tunnels"),
    "casagranda_portal": ("drive", "Galleria Casagranda: a large incline before the tunnel"),
    "a5_underpass": ("drive", "A5 near Heidelberg: a gap in the autobahn over an underpass"),
    "compiegne_roundabout": ("drive", "Compiègne: a roundabout the railway crosses twice on bridges; every version a different mess"),
    "perth_mount_henry_520": ("drive", "GitHub #520, Perth: Mount Henry Bridge's crests launch the car"),
    "tamar_bridge_1112": ("drive", "GitHub #1112, Tamar Bridge: the ends droop, a drop and a bump onto the deck"),
    "vienna_suedtiroler_1083": ("drive", "GitHub #1083, Vienna: Südtiroler Platz falls into the trench of its lid"),
    "vienna_s1_rautenweg_1083": ("drive", "GitHub #1083, Vienna: Rautenweg over the S1's cover section"),
    "vienna_s1_breitenleer_1083": ("drive", "GitHub #1083, Vienna: Breitenleer Straße over the S1's cover section"),
    "vienna_a23_1083": ("drive", "GitHub #1083, Vienna: the A23 mapped on the ground over Erzherzog-Karl-Straße"),
    "vienna_kennedy_1083": ("drive", "GitHub #1083, Vienna: Kennedybrücke mapped on the ground over its underpass"),
    "vienna_mooslacken_1083": ("drive", "GitHub #1083, Vienna: Alois-Mock-Gasse over the Mooslackengasse lid"),
    "paris_maillot_1083": ("drive", "GitHub #1083, Paris: Avenue de Neuilly over the Périphérique at Porte Maillot"),
    "paris_maillot_ax_1083": ("drive", "GitHub #1083, Paris: Rue du Général Anselin over Voie AX at Porte Maillot"),
    "dc_capitol_crossing_1083": ("drive", "GitHub #1083, Washington DC: F Street over I-395 at Capitol Crossing"),
    "boston_bowker": ("drive", "Boston: the Bowker Overpass over Storrow Drive under its 3.2-3.35 m height limits"),
    "boston_storrow_massave": ("drive", "Boston: Storrow and Memorial Drives under Mass Ave, 2.74-3.66 m height limits"),
    "harbor_tunnel_lid": ("drive", "Baltimore: the street over the Harbor Tunnel's lid sags toward I-895's cut"),
    **{name: ("interchange", what) for name, (_issue, what) in interchanges.SITES.items()},
    "pitesti_a1_1496": ("drive", "GitHub #1496, Pitesti: the A1's slip roads run into the side of its viaduct, 1.3 m under it"),
}
RADIUS_M = 200.0
KEEP_M = 600.0          # m of roads round a place the replay plans (interchanges.load keep_m): the planner plans whole
                        # cells (1.6 km and more), most of the time a site took; every site but these measured the same
                        # with only these roads as with all of them (within the tolerances), at a third of the time
KEEP_M_SITE = {         # ... these differed (2026-11-11, against the whole capture):
    "m1_ireland_960": 800.0,        # (691x the tolerance at 600 m, the same at 800 m)
    "tamar_bridge_1112": 1600.0,    # (12x at 600 m, 2.2x at 800 m, 1.2x at 1200 m)
    "a61_928": None,                # (144x even at 1600 m: a road there depends on map data farther off)
}
SPEED_MS = {"motorway": 36.0, "trunk": 28.0, "primary": 25.0, "secondary": 22.0}   # 130, 100, 90, 80 km/h
G = 9.81
GRADE_RUN = 4           # m
LIFT_HALF = 5           # m: half the chord of lift_g (shorter: the DEM's metre noise, not the road's shape)
TRACK_IN_M = 0.8        # m from the carriageway's edge to the outer wheel tracks
LEAD_M = 10             # m of the road measured before and after a deck or a tunnel
JOIN_M = 5.0            # m: a deck or tunnel end this near another's end goes on onto it (a deck runs ~3 m past its map end)
JOIN_SAME_M = 10.0      # ... this near for the same road's next part (Casagranda's tunnel ends 5.5 m from its bridge; a
                        # parallel carriageway's twin structure is another feature, 10 m or more off)
JOIN_MIDDLE_M = 0.5     # m from its end to the line of another tunnel whose middle it joins (not a deck: decks cross in levels)


def _step(z, cls):
    return np.abs(z[:-2] - 2 * z[1:-1] + z[2:]), 1


def _grade(z, cls):
    return np.abs(z[GRADE_RUN:] - z[:-GRADE_RUN]) / GRADE_RUN, 0


def _lift(z, cls):
    h = LIFT_HALF
    return (SPEED_MS[cls] * SPEED_MS[cls]) * np.abs(z[:-2 * h] - 2 * z[h:-h] + z[2 * h:]) / (h * h) / G, h


# name: (limit, tolerance, f(z, class) -> (values, index of the first value's sample), on wheel tracks / centre only)
METRICS = {
    "step_m": (0.10, 0.02, _step, "tracks"),    # m: a smooth road's vertical curve bends a few mm per metre
    "grade": (0.15, 0.005, _grade, "centre"),   # steeper than any but the rarest real major road
    "lift_g": (0.20, 0.01, _lift, "centre"),    # a motorway crest built to the design rules: about 0.01 g
}


@contextmanager
def replay(name, threads=1):
    """(the site's replay, a fresh Grader on it). threads: cells planned at once (grading.PLAN_THREADS)."""
    import grading
    import revisit
    import roadsurf
    prefix = SITES[name][0]
    # One planning thread by default. On main (1.9.1-beta) cells planned at once gave Silistra's bridge a 1.9 m step in
    # some runs only; dev gave the same result with 1 and 4 threads, but a race coming back must not make the ratchet
    # flaky: test_drivability checks threads and approach on their own.
    # The photo road-surface verdicts off: they live in the machine's own cache (~/.cache/beamng-earth/roadsurf, written by
    # whatever session last drove there), so with them the replay planned other roads on a machine that had visited a
    # site (2026-11-12: Vienna's and DC's cells got verdicts from a game session; the gate's test_drivability failed on
    # every commit, its steps 0.26 -> 0.34 m at S1 Rautenweg, while BNE_ROADSURF=off runs passed).
    with mock.patch.object(revisit, "ON", False), mock.patch.object(grading, "PLAN_THREADS", threads), \
            mock.patch.object(roadsurf, "ON", False):
        site = interchanges.load(name, prefix, keep_m=KEEP_M_SITE.get(name, KEEP_M))
        md = SimpleNamespace(cell=lambda key, **kw: SimpleNamespace(layers={"roads": site.cells.get(str(key))}),
                             dem=SimpleNamespace(sample=site.sample))
        _hook_cells(site, md, name)
        store = grading.PlanStore(md, site.sample)
        store.frame_of = lambda region: site.frame
        yield site, grading.Grader(site.frame, md, site.sample, store=store)


def _tunnels(site, grader, elev):
    """The replay's TunnelProfiles on its graded ground elev, as the game's (its portals on the roads alone)."""
    import grading
    import roads
    tunnels = roads.TunnelProfiles(site.frame, lambda k: site.cells.get(str(k)), elev)
    tunnels.raw = site.sample
    tunnels.ends = lambda la, lo: grader.apply(la, lo, site.sample(la, lo), grading.ROAD_LIFT, roads_only=True)
    return tunnels


def measure(name, threads=1, approach=None):
    """The site's drivability (the module's docstring). threads: cells planned at once (grading.PLAN_THREADS); approach:
    (east, north) m of a place graded first, as a session arriving from there would (test_drivability: neither may
    change the result)."""
    import grading
    import roads
    with replay(name, threads) as (site, grader):
        if approach is not None:
            _grade_around(grader, site.frame, approach)

        def elev(la, lo):
            return grader.apply(la, lo, site.sample(la, lo), grading.ROAD_LIFT)

        def ground(xy):
            la, lo, _ = site.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            return np.asarray(elev(la, lo), np.float64)
        cells = list(site.cells.values())
        box = (-RADIUS_M, -RADIUS_M, RADIUS_M, RADIUS_M)
        tunnels = _tunnels(site, grader, elev)
        report = Report()
        _measure_ground(report, cells, site.frame, ground, roads)
        structures = [s for surface, profiles in
                      (("bridge", roads.BridgeProfiles(site.frame, lambda k: site.cells.get(str(k)), elev)), ("tunnel", tunnels))
                      for fid, spec, xy, z, _lon in profiles.parts(cells, box)
                      for s in [_structure(surface, fid, spec, np.asarray(xy, np.float64)[:, :2], np.asarray(z, np.float64), ground)]
                      if s is not None]
        for st in structures:
            _measure_structure(report, st, structures, ground)
    return {"site": name, **report.result()}


BATCH_POINTS = 2400     # points a site's replay is asked at by batch_faults: a third each round its tunnels, round its roads
BATCH_BESIDE_M = 14.0   # ... (this far beside their lines at most) and anywhere within RADIUS_M
BATCH_TUNNEL_POINTS = 8000      # ... and round its tunnels alone for the ground raised over them


def _batch_points(site, rng):
    """(BATCH_POINTS, 2) east, north (its tunnels and roads are where the ground's rules meet), then BATCH_TUNNEL_POINTS
    round its tunnels (none without one)."""
    import roads
    lines = {"tunnel": [], "ground": []}
    for feats in site.cells.values():
        for kind, specs, parts in (("tunnel", roads.tunnel_specs(feats), roads.tunnel_parts),
                                   ("ground", roads.road_specs(feats), roads.ground_parts)):
            for i, spec in enumerate(specs):
                for ring in parts(feats, i) if spec is not None else ():
                    xy = _resample(np.c_[mapgeom.enu_xy(feats, site.frame, ring)])
                    if xy is not None and _inside(xy).any():
                        lines[kind].append(xy[_inside(xy)])
    k = BATCH_POINTS // 3
    out = [rng.uniform(-RADIUS_M, RADIUS_M, (BATCH_POINTS - 2 * k, 2))]

    def beside(on, k):
        on = np.concatenate(on)
        return on[rng.integers(0, len(on), k)] + rng.uniform(-BATCH_BESIDE_M, BATCH_BESIDE_M, (k, 2))
    for kind in ("tunnel", "ground"):
        out.append(beside(lines[kind] or lines["ground"] or [np.zeros((1, 2))], k))
    more = beside(lines["tunnel"], BATCH_TUNNEL_POINTS) if lines["tunnel"] else np.zeros((0, 2))
    return tuple(np.clip(v, -RADIUS_M, RADIUS_M) for v in (np.concatenate(out), more))


def batch_faults(name):
    """[what differs] of a site's ground asked in one call and the same points asked in others, to the bit: a tile holds
    its own points alone, and its neighbour's must stand at the same heights. The graded ground, the roads' alone (what
    the tunnels' portals stand on), the ground raised over the tunnels (a block's own box) and their openings."""
    import grading
    import roads
    rng = np.random.default_rng(1227)
    out = []

    def check(what, xy, one, ask, sets):
        got = np.full(len(one), np.nan)
        for idx in sets:
            got[idx] = ask(idx)
        bad = np.flatnonzero(one.view(np.uint64) != got.view(np.uint64))
        if len(bad):
            k = bad[np.argmax(np.abs(one[bad] - got[bad]))]
            out.append(f"{what}: {len(bad)} of {len(one)} points differ, most at {np.round(xy[k], 2).tolist()}: "
                       f"{one[k]:.3f} in one call, {got[k]:.3f}")

    def boxes(xy, size):
        c = np.floor(xy / size).astype(int)
        return [(np.flatnonzero((c == b).all(axis=1)), (*(b * size).tolist(), *((b + 1) * size).tolist()))
                for b in np.unique(c, axis=0)]
    with replay(name) as (site, grader):
        def ground(xy, roads_only=False):
            la, lo, _ = site.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
            la, lo = np.asarray(la), np.asarray(lo)
            raw = np.asarray(site.sample(la, lo), np.float64)

            def ask(idx):
                return np.asarray(grader.apply(la[idx], lo[idx], raw[idx], grading.ROAD_LIFT, roads_only=roads_only), np.float64)
            return la, lo, ask
        xy, beside = _batch_points(site, rng)
        n, every = len(xy), np.arange(len(xy))
        ways = {"in small chunks": np.array_split(rng.permutation(n), n // 12), "shuffled": [rng.permutation(n)],
                "in halves": [every[: n // 2], every[n // 2:]], "west and east": [every[xy[:, 0] < 0], every[xy[:, 0] >= 0]],
                "in 50 m tiles": [idx for idx, _box in boxes(xy, 50.0)]}
        for what, roads_only in (("ground", False), ("the roads' ground", True)):
            ask = ground(xy, roads_only)[2]
            one = ask(every)
            for way, sets in ways.items():
                check(f"{what} {way}", xy, one, ask, sets)
        if not len(beside):
            return out
        la, lo, ask = ground(beside)
        graded = ask(np.arange(len(beside)))
        tunnels = _tunnels(site, grader, lambda a, o: grader.apply(a, o, site.sample(a, o), grading.ROAD_LIFT))

        def raised(idx, box):
            return np.array(roads._block_arch_raise(tunnels, lambda k: site.cells.get(str(k)), site.frame, la[idx], lo[idx],
                                                    graded[idx], box), np.float64)
        one = raised(np.arange(len(beside)), (-RADIUS_M, -RADIUS_M, RADIUS_M, RADIUS_M))
        for size in (100.0, 16.0):
            tiles = boxes(beside, size)
            of = {int(idx[0]): box for idx, box in tiles}
            check(f"ground over tunnels in {size:.0f} m boxes", beside, one, lambda idx, of=of: raised(idx, of[int(idx[0])]),
                  [idx for idx, _box in tiles])
        return out + _tunnel_seam_faults(site, grader, tunnels)


TUNNEL_SEAM_TILE_M = 128        # m: _tunnel_seam_faults' tiles ...
TUNNEL_SEAM_TILES = 8           # ... and how many a side its block has (Harbor Tunnel's fault was 226 m from the middle)
TUNNEL_SEAM_NEAR_M = 30.0       # ... only those this near a tunnel are asked


def _tunnel_seam_faults(site, grader, tunnels):
    """[what differs] between a terrain block and its 128 m tiles, sample by sample round the tunnels: the ground raised
    over them (roads._block_arch_raise) and their openings (roads.block_tunnel_holes). A tile's last row and column have
    no terrain square of their own (heightmap.py), so no hole is compared there."""
    import grading
    import heightmap
    import roads
    sq, size, k = float(heightmap.SQUARE), float(TUNNEL_SEAM_TILE_M), TUNNEL_SEAM_TILES
    half, m = size * k / 2, int(size / sq)
    n = m * k
    big = (-half, -half, half, half)

    def cell(key):
        return site.cells.get(str(key))
    parts = tunnels.parts([cell(c) for c in roads.mapcells.cells_for_frame_box(site.frame, big)], big)
    lines = [np.asarray(p[2], np.float64)[:, :2] for p in parts if len(p[2]) > 1 and np.isfinite(np.asarray(p[3])).all()]
    if not lines:
        return []
    near = np.zeros((k, k), bool)
    for xy in np.concatenate([_resample(line) for line in lines]):
        a = np.floor((xy - TUNNEL_SEAM_NEAR_M + half) / size).astype(int)
        b = np.floor((xy + TUNNEL_SEAM_NEAR_M + half) / size).astype(int)
        if (b >= 0).all() and (a < k).all():
            near[max(a[1], 0):b[1] + 1, max(a[0], 0):b[0] + 1] = True
    at = -half + np.arange(n) * sq
    x, y = np.meshgrid(at, at)
    la, lo, _ = site.frame.enu_to_geodetic(x.ravel(), y.ravel(), 0.0)
    la, lo = np.asarray(la).reshape(n, n), np.asarray(lo).reshape(n, n)
    z = np.array(site.sample(la.ravel(), lo.ravel()), np.float64).reshape(n, n)
    tiles = [((slice(iy * m, iy * m + m), slice(ix * m, ix * m + m)),
              (-half + ix * size, -half + iy * size, -half + (ix + 1) * size, -half + (iy + 1) * size))
             for iy, ix in np.argwhere(near)]
    for s, _box in tiles:
        z[s] = np.reshape(grader.apply(la[s].ravel(), lo[s].ravel(), z[s].ravel(), grading.ROAD_LIFT), (m, m))

    def raised(s, box):
        return np.array(roads._block_arch_raise(tunnels, cell, site.frame, la[s], lo[s], z[s], box), np.float64)

    def holes(s, box, u):
        got = roads.block_tunnel_holes(tunnels, cell, site.frame, {"lat": la[s], "lon": lo[s], "u": u},
                                       (box[0] + box[2]) / 2, (box[1] + box[3]) / 2, sq)
        return np.zeros(u.shape, bool) if got is None else np.asarray(got)
    every = (slice(None), slice(None))
    block = raised(every, big)
    tiled = block.copy()
    for s, box in tiles:
        tiled[s] = raised(s, box)
    cut = holes(every, big, block)
    cut_tiled = cut.copy()
    for s, box in tiles:
        cut_tiled[s] = holes(s, box, block[s])
        cut_tiled[s][-1], cut_tiled[s][:, -1] = cut[s][-1], cut[s][:, -1]
    out = []
    for what, bad in (("ground over tunnels", block.view(np.uint64) != tiled.view(np.uint64)),
                      ("tunnel openings", cut != cut_tiled)):
        if bad.any():
            off = np.where(bad, np.abs(block - tiled), -1.0)
            iy, ix = np.unravel_index(int(np.argmax(off)), off.shape)
            out.append(f"{what} in {size:.0f} m tiles: {int(bad.sum())} samples differ from the block's, by "
                       f"{off[iy, ix]:.2f} m of ground at [{at[ix]:.0f}, {at[iy]:.0f}]")
    return out


def _hook_cells(site, md, name):
    """Each replayed roads cell as MapData.cell hands it to the game (mapdata._decoded_layer): its grade separations
    (gradesep.hook: the bridges the map leaves out, at BNE_GRADESEP's mode, the DEM read from the replay's ground) and
    its eight neighbours (gradesep.neighbours_hook: lane flow, a road's home cell, regional classes, the other cells'
    separations). Without them a replay planned other roads than the game builds (2026-11-12: S1 Rautenweg 176.9
    against the game's 212.6). The cell id (_bnge_cell: roads._FACTS_MEM keeps a cell's facts by it) names the site and
    its kept radius: a pool process measures one site after another."""
    import gradesep
    import mapcells
    tag = f"drivability:{name}:{KEEP_M_SITE.get(name, KEEP_M)}"
    for key, f in site.cells.items():
        k = mapcells.CellKey(*(int(v) for v in key.split("/")))
        f.__dict__.update(_bnge_cell=(key, "roads", tag), _bnge_gradesep=gradesep.hook(md, k),
                          _bnge_neighbours=gradesep.neighbours_hook(md, k))


APPROACH_HALF_M = 150.0  # m: the square graded first round an approach point


def _grade_around(grader, frame, at):
    """Grades a square round `at` (east, north m) first, so its cells are planned before the place's."""
    axis = np.arange(-APPROACH_HALF_M, APPROACH_HALF_M + 1, 25.0)
    x, y = np.meshgrid(axis + at[0], axis + at[1])
    la, lo, _ = frame.enu_to_geodetic(x.ravel(), y.ravel(), 0.0)
    grader.apply(la, lo, np.zeros(la.shape))


def measure_all(names, jobs=None):
    """measure() of each site, yielded in order; up to `jobs` sites at once, each in its own process (a site plans on
    one thread, so the results are the same at any number of jobs)."""
    names = list(names)
    jobs = min(len(names), jobs or int(os.environ.get("BNE_DRIVE_JOBS") or 0) or os.cpu_count() or 1)
    if jobs <= 1:
        yield from map(measure, names)
        return
    with ProcessPoolExecutor(jobs) as pool:
        yield from pool.map(measure, names)


class Report:
    """Per part the largest value of each metric and where; the metres of wheel track over the step limit."""

    def __init__(self):
        self.steps, self.parts = 0, {}
        self.tracks = []

    def add(self, where, xy, z, inside, centre):
        """A profile: z at xy (1 m apart) along a wheel track (centre: the centre line), inside: which samples lie
        within RADIUS_M."""
        if np.any(inside):
            if not np.isfinite(z[inside]).all():
                raise ValueError(f"non-finite wheel track on {where}")
            samples = np.column_stack((xy[inside], z[inside])).astype("<f8", copy=False)
            self.tracks.append((where["surface"], where["part"], where["class"], bool(centre),
                                hashlib.sha256(samples.tobytes()).hexdigest()))
        for name, (limit, _tol, fn, on) in METRICS.items():
            if (on == "centre" and not centre) or (fn is not _step and where["class"] not in SPEED_MS):
                continue
            values, first = fn(z, where["class"])       # (empty when the profile is shorter than the metric's window)
            sampled = inside[first:first + len(values)]
            if not np.isfinite(values[sampled]).all():
                raise ValueError(f"non-finite {name} on {where}")
            values = np.where(sampled, values, 0.0)
            if not len(values):
                continue
            if fn is _step:
                self.steps += int((values > limit).sum())
            k = int(np.argmax(values))
            part = self.parts.setdefault(f"{where['surface']}:{where['part']}", {"class": where["class"]})
            if values[k] > part.get(name, 0.0):
                part[name] = float(values[k])
                part[name + "_at"] = [round(float(xy[first + k][0]), 1), round(float(xy[first + k][1]), 1)]

    def result(self):
        bad = {}
        for key, part in sorted(self.parts.items()):
            if any(part.get(m, 0.0) > limit for m, (limit, *_r) in METRICS.items()):
                bad[key] = {k: round(v, 4) if isinstance(v, float) else v for k, v in part.items()}
        if not self.tracks:
            raise ValueError("site had no sampled wheel tracks")
        signature = hashlib.sha256(json.dumps(sorted(self.tracks)).encode()).hexdigest()
        return {"steps": self.steps, "parts": bad, "tracks": signature}


def _resample(xy):
    """Polyline xy every metre ((k, 2)), None when shorter than 3 m."""
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    if s[-1] < 3.0:
        return None
    ss = np.arange(0.0, s[-1], 1.0)
    return np.c_[dnp.interp(ss, s, xy[:, 0]), dnp.interp(ss, s, xy[:, 1])]


def _inside(xy):
    return dnp.hypot(xy[:, 0], xy[:, 1]) <= RADIUS_M


def _measure_ground(report, cells, frame, ground, roads):
    """Every road on the ground near the place along three wheel tracks."""
    seen = set()
    for feats in cells:
        for i, spec in enumerate(roads.road_specs(feats)):
            if spec is None:
                continue
            fid = str(feats.ids[i])
            for j, ring in enumerate(roads.ground_parts(feats, i)):
                if (fid, j) in seen:
                    continue
                seen.add((fid, j))
                e, n = mapgeom.enu_xy(feats, frame, ring)
                centre = _resample(np.c_[e, n])
                if centre is None or dnp.hypot(centre[:, 0], centre[:, 1]).min() > RADIUS_M + spec.width:
                    continue
                inside = _inside(centre)
                d = np.gradient(centre, axis=0)
                normal = np.c_[-d[:, 1], d[:, 0]] / np.maximum(dnp.hypot(d[:, 0], d[:, 1]), 1e-9)[:, None]
                side = max(spec.width / 2 - TRACK_IN_M, 0.0)
                where = {"part": fid, "class": spec.cls, "surface": "ground"}
                for off in (-side, 0.0, side) if side else (0.0,):
                    p = centre + off * normal
                    report.add(where, p, ground(p), inside, centre=off == 0.0)


def _structure(surface, fid, spec, xy, z, ground):
    """A bridge deck or a tunnel floor every metre: SimpleNamespace(surface, fid, spec, xy, z), z the surface a car meets
    (a deck where the ground is higher: that ground). None when shorter than 3 m."""
    centre = _resample(xy)
    if centre is None:
        return None
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(centre, axis=0).T))]
    zz = dnp.interp(arc, s, z)
    if surface == "bridge":
        zz = np.maximum(zz, ground(centre))
    return SimpleNamespace(surface=surface, fid=fid, spec=spec, xy=centre, z=zz)


def _feature(fid):
    """The map feature of a part id: a tunnel's sections are "<feature>.<chain>#<k>"."""
    return re.split(r"[.#]", fid, maxsplit=1)[0]


def _lead(st, start, structures, ground):
    """(xy, z) of LEAD_M before (start) or after st, ordered along the drive: on the nearest deck or tunnel that joins st
    there and goes on outwards, else on the one whose middle st ends on (a tunnel's branch: along it, the way nearer to
    straight on), else on the ground straight on."""
    end = st.xy[0] if start else st.xy[-1]
    d = st.xy[0] - st.xy[1] if start else st.xy[-1] - st.xy[-2]
    out = d / dnp.hypot(*d)                                  # (outwards from st's end)
    feature = _feature(st.fid)
    best = None
    for other in structures:
        if other is st:
            continue
        reach = JOIN_SAME_M if _feature(other.fid) == feature else JOIN_M
        for oxy, oz in ((other.xy, other.z), (other.xy[::-1], other.z[::-1])):     # (from its start, from its end)
            gap = float(dnp.hypot(*(oxy[0] - end)))
            ahead = dnp.matmul(oxy - end, out) > 0       # (not back over st: a fork's other deck, a deck past its map end)
            if gap <= reach and ahead.any() and (best is None or gap < best[0]):
                best = (gap, oxy[ahead][:LEAD_M], oz[ahead][:LEAD_M])
    if best is None and st.surface == "tunnel":
        best = _middle(st, end, out, structures)
    if best is not None:
        xy, z = best[1], best[2]
    else:
        xy = end + np.arange(1, LEAD_M + 1)[:, None] * out
        z = ground(xy)
    return (xy[::-1], z[::-1]) if start else (xy, z)        # (from the joined end outwards: reversed before st)


def _middle(st, end, out, structures):
    """(gap, xy, z) of LEAD_M along the tunnel whose line st's end lies on away from its ends (JOIN_MIDDLE_M), or
    None. Straight on from there the drive went through the wall and up onto the hill over it, so a branch that met its
    tunnel was a 34 m step and one that ended on the hilltop over it was none (Galleria Casagranda)."""
    best = None
    for other in structures:
        if other.surface != "tunnel" or _feature(other.fid) == _feature(st.fid):
            continue
        a, d = other.xy[:-1], np.diff(other.xy, axis=0)
        t = np.clip(((end - a) * d).sum(1) / np.maximum((d * d).sum(1), 1e-9), 0.0, 1.0)
        gap = dnp.hypot(*(a + t[:, None] * d - end).T)
        k = int(gap.argmin())
        if gap[k] > JOIN_MIDDLE_M or (best is not None and gap[k] >= best[0]):
            continue
        on = dnp.matmul(d[k], out) >= 0
        rest = slice(k + 1, k + 1 + LEAD_M) if on else slice(k, k - LEAD_M if k >= LEAD_M else None, -1)
        at = a[k] + t[k] * d[k]
        zat = other.z[k] + t[k] * (other.z[k + 1] - other.z[k])
        best = (float(gap[k]), np.concatenate([[at], other.xy[rest]]), np.r_[zat, other.z[rest]])
    return best


def _every_metre(xy, z):
    """xy and z again every metre along the path: a joined structure's end can be several metres from st's (the gap
    between them is a slope over its length, not a ledge over one metre)."""
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    ss = np.arange(0.0, s[-1] + 1e-9, 1.0)
    return np.c_[dnp.interp(ss, s, xy[:, 0]), dnp.interp(ss, s, xy[:, 1])], dnp.interp(ss, s, z)


def _measure_structure(report, st, structures, ground):
    """A bridge deck or a tunnel floor on its profile, with LEAD_M of what joins it before and after."""
    (bxy, bz), (axy, az) = _lead(st, True, structures, ground), _lead(st, False, structures, ground)
    path, profile = _every_metre(np.concatenate([bxy, st.xy, axy]), np.concatenate([bz, st.z, az]))
    report.add({"part": st.fid, "class": st.spec.cls, "surface": st.surface}, path, profile, _inside(path), centre=True)


def score(entry):
    """The module's docstring; entry: a measurement or a baseline entry."""
    return sum(dmath.log2(part[m] / limit) for part in entry["parts"].values()
               for m, (limit, *_r) in METRICS.items() if part.get(m, 0.0) > limit)


def _bad(entry):
    return sum(part.get(m, 0.0) > limit for part in entry["parts"].values() for m, (limit, *_r) in METRICS.items())


def score_table(rows):
    """Lines of a table of (site, entry, baseline entry or None) and their total."""
    lines = [f"{'site':28} {'score':>7} {'baseline':>9} {'change':>7} {'steps':>6} {'bad':>4}"]
    total, total_was = 0.0, 0.0
    for name, entry, was in rows:
        now = score(entry)
        total += now
        if was is None:
            lines.append(f"{name:28} {now:7.1f} {'':>9} {'':>7} {entry['steps']:6} {_bad(entry):4}")
            continue
        total_was += score(was)
        lines.append(f"{name:28} {now:7.1f} {score(was):9.1f} {now - score(was):+7.1f} {entry['steps']:6} {_bad(entry):4}")
    lines.append(f"{'total':28} {total:7.1f}" + (f" {total_was:9.1f} {total - total_was:+7.1f}" if total_was else ""))
    return lines


def load_baseline():
    return json.loads(BASELINE.read_text()) if BASELINE.exists() else {}


def baseline_entry(result):
    """What the baseline keeps of a measurement: the steps and each bad part's metrics."""
    return {"steps": result["steps"],
            "parts": {k: {m: p.get(m, 0.0) for m in METRICS} for k, p in result["parts"].items()}}


def write_baseline(results):
    base = load_baseline()
    for r in results:
        base[r["site"]] = baseline_entry(r)
    BASELINE.write_text(json.dumps(dict(sorted(base.items())), indent=1) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", help="sites (default: all)")
    ap.add_argument("--update", action="store_true", help="write the measurements to the baseline")
    ap.add_argument("--baseline", action="store_true", help="the baseline's scores, without measuring")
    ap.add_argument("--json", action="store_true", help="one JSON line per site instead of the scores")
    ap.add_argument("--jobs", type=int, help="sites measured at once (default: BNE_DRIVE_JOBS, else one per CPU)")
    a = ap.parse_args()
    unknown = sorted(set(a.names) - set(SITES))
    if unknown:
        ap.error(f"unknown sites: {', '.join(unknown)} (known: {', '.join(SITES)})")
    names, baseline = a.names or list(SITES), load_baseline()
    if a.baseline:
        print("\n".join(score_table((n, baseline[n], None) for n in names if n in baseline)))
        return
    results = []
    for result in measure_all(names, a.jobs):
        results.append(result)
        if a.json:
            print(json.dumps(result), flush=True)
    if not a.json:
        print("\n".join(score_table((r["site"], r, baseline.get(r["site"])) for r in results)))
    if a.update:
        write_baseline(results)


if __name__ == "__main__":
    main()
