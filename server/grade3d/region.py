"""Step 9 of the 3D solve: the solve in the build, what _Planner._shape_region gives a map cell.

    cell_profiles(planner, home) -> {fid: [(xy, z, mode, narrow[, deck, on])]}  a cell's heights (outputs' form), from the
                                                                    blocks, and what its sides are narrowed by (shoulders)
    block(planner, bx, by) -> Block                             one block of the planning frame's grid, solved once

The planning frame is cut into square cores of BLOCK_M on a grid fixed in the frame (block (bx, by): bx * BLOCK_M ..), so
a block is the same whichever cell asks for it. A block reads every member over its core and RAMP_M + MARGIN_M round it
(and READ_PAD_M more, so the lines it solves are whole past its reach), solves that alone (steps 1 to 7 on its own line
network; its paths cut free MARGIN_M past where its heights are used) and keeps its heights as outputs' pieces.

A cell's heights: its members (over the cell and CELL_PAD_M round it) as pieces (outputs.pieces of its own sampling),
each point's height the blend of the blocks whose core it is within RAMP_M of (blend_weight: weights summing to 1),
each block's height there read off that block's piece of the same feature and mode running the same way (DIR_COS) within
NEAR_M. Two cells, and two blocks across a seam, give a point one height. Each piece then has what each side's band is
narrowed by (narrow (k, 2): left, right of its own direction), the band less what fits there at those heights
(shoulders.narrowing, #161)."""
from dataclasses import dataclass, field
import itertools
import logging
import threading
import time

import numpy as np

import gradeshapes as _gsh
import linenet as _linenet
from . import decks, ground, laws, layers, network, outputs, plan, problem, samples, shoulders, solve

log = logging.getLogger("earthd.grading")

BLOCK_M = 1500.0            # m: a block's core
RAMP_M = 100.0              # m either side of a core's edge over which two blocks' heights are blended
MARGIN_M = 300.0            # m past the blend each block's heights are kept (its network's paths are cut free that far)
WORKERS = 6                 # blocks solved at once at most
READ_PAD_M = 300.0          # m of members read past a block's reach
CELL_PAD_M = 150.0          # m round a cell whose members are its pieces (a plan reaches past its cell's edge)
NEAR_M = 3.0                # m: a block's piece this near a point gives its height there (grading.SHAPES_NEAR_M)
DIR_COS = 0.5               # ... running within 60 deg of the point's line (a road over itself is not its own height)
KEPT = 128                  # blocks a planner keeps
BLOCK_SLOW_S = 60.0         # s: a block solve this long is logged as a warning, its stacks dumped while it still runs
BUILD_SLOW_S = 20.0         # s: a block's network build this long is logged as a warning


def blend_weight(xy, core, ramp_m=RAMP_M):
    """A block's weight at the points xy: 1 inside its core past ramp_m from the edge, falling linearly to 0 ramp_m
    outside it (two neighbours' weights sum to 1 across their shared edge; four at a corner)."""
    c0, c1 = core
    w = np.ones(len(xy))
    r = 2.0 * ramp_m
    for k in (0, 1):
        w *= np.clip((xy[:, k] - (c0[k] - ramp_m)) / r, 0.0, 1.0) * np.clip(((c1[k] + ramp_m) - xy[:, k]) / r, 0.0, 1.0)
    return w


@dataclass
class Block:
    """A solved block: core (lo, hi); prof {(fid, mode): (a (m, 2), b (m, 2), za (m,), zb (m,))} the segments of its
    pieces where it solved them; seconds; diagnostics (the solve's); decks [(fid, xy_a, xy_b)] the roads on the ground
    it makes decks over the tubes under them (decks.find), of the crossings in its core; moves {(fid, mode): (a, b,
    va (m, 2), vb (m, 2))} the segments of the pieces it pushes aside in plan, each end's move (plan.moves, #319; the
    build reads them, grading.planned_roads)."""
    core: tuple
    prof: dict
    seconds: float
    diagnostics: dict
    decks: list = ()
    moves: dict = field(default_factory=dict)
    index: dict = field(default_factory=dict, repr=False, compare=False)     # (fid, mode): _Segments, made once (z_at)


def touches(line, lo, hi):
    """Whether a segment of line (k, 2) has its box over the box lo..hi."""
    line = np.asarray(line, np.float64)[:, :2]
    if len(line) == 1:
        return bool(((line[0] >= lo) & (line[0] <= hi)).all())
    a, b = line[:-1], line[1:]
    return bool(((np.minimum(a, b) <= hi) & (np.maximum(a, b) >= lo)).all(1).any())


def members_in(planner, lo, hi):
    """The members over the box lo..hi (frame m): the map cells' there, each key's longest line (ix.s1_paths.load), those
    with a segment over the box, a road's lane sections in place of its unsplit copy (gradeshapes.one_road)."""
    from ix import s1_paths
    lo, hi = np.asarray(lo, np.float64), np.asarray(hi, np.float64)
    byk, loaded = {}, set()
    s1_paths.load(planner, lo, hi, byk, loaded)
    return _gsh.one_road([byk[q] for q in sorted(byk, key=str) if touches(byk[q].line, lo, hi)])


def _segments(pcs_prof):
    """{(fid, mode): (a, b, za, zb)} of {fid: [(xy, z, mode)]}, the segments of the finite points only (z (k,), or
    (k, n): a value of n per point, a move's)."""
    acc = {}
    for fid, lst in pcs_prof.items():
        for xy, z, mode in lst:
            ok = np.isfinite(z) if z.ndim == 1 else np.isfinite(z).all(1)
            seg = ok[:-1] & ok[1:]
            if not seg.any():
                continue
            k = np.flatnonzero(seg)
            acc.setdefault((fid, mode), []).append((xy[k], xy[k + 1], z[k], z[k + 1]))
    return {key: tuple(np.concatenate(c) for c in zip(*v)) for key, v in acc.items()}


def _moves(net, sm, pr, z, where_):
    """Block.moves of a solved block: plan.moves of its pieces at their heights (the room's program, posed before the
    heights too: plan.laws), the pieces with a move kept whole."""
    pcs = outputs.pieces_on_paths(net, sm, z)
    mv = plan.moves(net, sm, pr, pcs, z, where_)
    got = {}
    for (i, xy, _z, _p, _s), v in zip(pcs, mv):
        if np.abs(v).max(initial=0.0) > 0.0:
            m = net.members[i]
            got.setdefault(outputs.fid_of(m), []).append((xy, v, outputs.MODE[m.kind]))
    return _segments(got)


def solve_block(planner, bx, by):
    """Block (bx, by) of the planner's frame, solved (not kept: block() keeps it). The solve reads the map's own
    ranges (roads.map_only): the decks it finds are the build's, never its own input."""
    import roads as _roads
    with _roads.map_only():
        return _solve_block(planner, bx, by)


def _posed(planner, bx, by):
    """(core lo, core hi, members, network, samples, problem) of block (bx, by): its network is every member over its
    core and the reach round it (and READ_PAD_M more); members [] (and the rest None) where there are none."""
    c0 = np.array([bx, by], np.float64) * BLOCK_M
    c1 = c0 + BLOCK_M
    reach = RAMP_M + MARGIN_M
    box = (c0 - reach - READ_PAD_M, c1 + reach + READ_PAD_M)
    ms = members_in(planner, *box)
    if not ms:
        return c0, c1, ms, None, None, None
    t1 = time.perf_counter()
    net = network.build(ms, _linenet.Network(), box)
    if time.perf_counter() - t1 > BUILD_SLOW_S:
        log.warning("grading: 3D block (%d, %d) of region %s: its network of %d members took %.1f s to build",
                    bx, by, planner.region, len(ms), time.perf_counter() - t1)
    sm = samples.sample(net, layers.order(net))
    g = ground.smooth(sm, ground.under_decks(net, sm, ground.read(ground.planner_elev(planner), sm)))
    pr = problem.pose(net, sm, laws.lay(net, sm, g, shore(planner, net, sm, g)))
    plan.laws(net, sm, pr)                  # (the room's one program: moves in plan, one level where none gives room, #764)
    return c0, c1, ms, net, sm, pr


def _used(sm, c0, c1):
    """(N,) bool: the samples within RAMP_M + MARGIN_M of the core: where the block's heights are used."""
    r = RAMP_M + MARGIN_M
    return ((sm.xy >= c0 - r) & (sm.xy <= c1 + r)).all(1)


def shore(planner, net, sm, g):
    """(N,) bool: the samples of lines on the ground that lie by the sea (seatiles.near_sea, the sea read as the sea
    tiles read it: the planner's water, seacarve.SeaCarver.water), of those whose ground is under the sea's surface
    plus seatiles.LOW_ROAD_RAW_M (the points seatiles looks at); None where the planner reads no water."""
    water = getattr(planner, "water", None)
    if water is None or not len(sm):
        return None
    import seacarve
    import seatiles
    kind = np.array([m.kind for m in net.members], dtype=object)[sm.member]
    look = np.flatnonzero(np.isin(kind, laws.EARTH_KINDS)
                          & (np.asarray(g, np.float64) < seatiles.SEA_E + seatiles.LOW_ROAD_RAW_M))
    out = np.zeros(len(sm), bool)
    if len(look):
        out[look] = seatiles.near_sea(planner.frame, sm.xy[look], lambda la, lo: seacarve.sea_of(*water(la, lo)))
    return out


def where(planner, bx, by):
    """Block (bx, by) as a NotSolved names it: the block, its region and the place of its core's centre (lat, lon), the
    general area a player is in for the test and eval side to search (conflict, server/evals/block_conflict.py)."""
    c = (np.array([bx, by], np.float64) + 0.5) * BLOCK_M
    la, lo, _ = planner.frame.enu_to_geodetic(np.array([c[0]]), np.array([c[1]]), 0.0)
    return "block (%d, %d) of region (%d, %d) at %.5f, %.5f" % (bx, by, int(planner.region[0]), int(planner.region[1]),
                                                                float(np.ravel(la)[0]), float(np.ravel(lo)[0]))


_WHERE_RE = None


def where_of(text):
    """[(region (rx, ry), block (bx, by), (lat, lon))] of every block a text (a NotSolved, a log) names as where() does,
    each once, in order."""
    global _WHERE_RE
    import re
    if _WHERE_RE is None:
        _WHERE_RE = re.compile(r"block \((-?\d+), (-?\d+)\) of region \((-?\d+), (-?\d+)\) at (-?[\d.]+), (-?[\d.]+)")
    out = []
    for m in _WHERE_RE.finditer(text):
        got = ((int(m[3]), int(m[4])), (int(m[1]), int(m[2])), (float(m[5]), float(m[6])))
        if got not in out:
            out.append(got)
    return out


def conflict(planner, bx, by):
    """What contradicts in block (bx, by) when it has no answer (solve.conflict: each law and clearance by its place and
    its paths; [] when it has one). The test and eval side's search: it solves the block many times, minutes on a city's
    block, so no player waits for it (#210)."""
    import roads as _roads
    with _roads.map_only():
        _c0, _c1, _ms, _net, _sm, pr = _posed(planner, bx, by)
    return [] if pr is None else solve.conflict(pr)


def _solve_block(planner, bx, by):
    t0 = time.perf_counter()
    c0, c1, ms, net, sm, pr = _posed(planner, bx, by)
    if not ms:
        return Block((c0, c1), {}, time.perf_counter() - t0, {"members": 0})
    used = _used(sm, c0, c1)
    z = np.full(len(sm), np.nan)
    d = {}
    if used.any():
        sol = solve.solve(pr, where(planner, bx, by))
        d = sol.diagnostics
        z[used] = sol.z[used]
    prof = outputs.profiles(net, sm, z)
    for fid, lst in (outputs.ceilings(net, sm, pr, z) if used.any() else {}).items():
        prof.setdefault(fid, []).extend(lst)
    dk = decks.find(net, sm, pr, z, c0, c1) if used.any() else []
    mv = _moves(net, sm, pr, z, where(planner, bx, by)) if used.any() else {}
    diag = {"status": d.get("status"), "rows": d.get("rows"), "unknowns": d.get("unknowns"), "controls": d.get("controls"),
            "members": len(ms), "samples": len(sm), "lp": d.get("lp")}
    return Block((c0, c1), _segments(prof), time.perf_counter() - t0, diag, dk, mv)


def block(planner, bx, by):
    """Block (bx, by), solved once a run: the first asking thread of the first asking process solves it, the others
    wait for it and read it (the shared plan cache's blocks, plancache.block_*; a process without one: once per
    planner). A block with no answer is solved once too: its NotSolved is kept (plancache.block_none) and raised to
    every later asker."""
    from .solve import NotSolved
    with planner.lock:
        memo = planner.__dict__.setdefault("_grade3d_blocks", {})
        locks = planner.__dict__.setdefault("_grade3d_block_locks", {})
        got = memo.get((bx, by))
        if got is not None:
            return _kept(got)
        lk = locks.setdefault((bx, by), threading.RLock())
    with lk:
        with planner.lock:
            got = memo.get((bx, by))
        if got is not None:
            return _kept(got)
        import xproc
        xproc.check_cancel()    # (a block of a place a teleport left is not solved for it: given up before it is claimed)
        shared = planner.shared
        tag = None if shared is None else "%d_%d" % tuple(planner.region)
        got, mine = shared.block_claim(tag, bx, by) if shared is not None else (None, False)
        try:
            if got is None:
                import stackdump    # (a block still solving after BLOCK_SLOW_S: which one, and where it is, while it is)
                what = "3D block (%d, %d) of region %s still solving after %.0f s" % (bx, by, planner.region,
                                                                                    BLOCK_SLOW_S)
                watch = stackdump.watch(BLOCK_SLOW_S, what)
                try:
                    got = solve_block(planner, bx, by)
                except NotSolved as e:
                    log.error("grading: 3D block (%d, %d) of region %s: %s: %s", bx, by, planner.region,
                              type(e).__name__, e)
                    if mine:
                        shared.block_none(tag, bx, by, e)
                    with planner.lock:
                        if len(memo) >= KEPT:
                            memo.clear()
                        memo[(bx, by)] = e
                    raise
                except Exception as e:
                    log.error("grading: 3D block (%d, %d) of region %s: %s: %s", bx, by, planner.region,
                              type(e).__name__, e)
                    raise
                finally:
                    watch.cancel()
                dg = got.diagnostics
                log.log(logging.WARNING if got.seconds > BLOCK_SLOW_S else logging.INFO,
                        "grading: 3D solve block (%d, %d) of region %s: %.1f s, %s (%s members, %s samples, %s rows, "
                        "%d decks; %s controls, %s unknowns; LP %s)", bx, by, planner.region, got.seconds,
                        dg.get("status"), dg.get("members"), dg.get("samples"), dg.get("rows"), len(got.decks),
                        dg.get("controls"), dg.get("unknowns"), dg.get("lp"))
                if dg.get("members") and dg.get("status") != "Solved":
                    log.warning("grading: 3D block (%d, %d) of region %s: its core has no solved heights (%s)",
                                bx, by, planner.region, dg)
                if mine and not shared.block_store(tag, bx, by, got):
                    log.warning("grading: 3D block (%d, %d) of region %s not written to the shared cache: the run's "
                                "other processes solve it again", bx, by, planner.region)
        finally:
            if mine:
                shared.block_release(tag, bx, by)
        with planner.lock:
            if len(memo) >= KEPT:
                memo.clear()
            memo[(bx, by)] = got
        return _kept(got)


def _kept(got):
    """A kept block, or its kept NotSolved raised again (a new one of its message: one exception object raised from
    several threads would chain their tracebacks)."""
    from .solve import NotSolved
    if isinstance(got, NotSolved):
        raise NotSolved(str(got))
    return got


class _Segments:
    """A block's piece of one feature and mode, indexed once (z_at): its segments a (m, 2), ab, za, zb (m,), each one's
    direction, and a tree of their midpoints. A cell's every point was measured against every segment of its road's
    piece in every block it reaches: 12.8 million distances for one cell at Compiègne, 0.9 s each time a process asked,
    the far tiles' largest cost (#206). Searched within NEAR_M plus the longest half segment of their midpoints, a point
    meets only the segments that can lie within NEAR_M of it."""

    def __init__(self, a, b, za, zb):
        from scipy.spatial import cKDTree
        self.a, self.za, self.zb = a, za, zb
        self.ab = b - a
        self.L2 = np.maximum((self.ab * self.ab).sum(1), 1e-12)
        self.u = self.ab / np.sqrt(self.L2)[:, None]
        self.tree = cKDTree(0.5 * (a + b))
        self.r = NEAR_M + 0.5 * float(np.sqrt(self.L2).max())


def _segments_of(blk, key, store="prof"):
    got = blk.index.get((store,) + key)
    if got is None:
        got = blk.index.setdefault((store,) + key, _Segments(*getattr(blk, store)[key]))
    return got


def z_at(blk, fid, mode, pts, tan):
    """The height of block blk's piece of road fid's (mode) at the points pts (n, 2) whose line runs along tan (n, 2):
    its segment nearest each within NEAR_M running the same way (of those as near, the first; fid's own id first);
    NaN where none is. The road's family, as the build reads it (grading._shape_pick): a block keeps whichever copy
    one_road kept of the cells it reads, the road's lane section "<road>~lanes<a>-<b>" or the road itself, and a cell's
    region another where it reads other cells. Read by its own id alone, the A25's ground west of its viaduct at Popoli,
    solved by its block under the road's own id and asked for as its lane section, had no height in the cell, and the
    cell's plans could not be made (SolveMissing)."""
    return _value_at(blk, "prof", fid, mode, pts, tan, np.full(len(pts), np.nan))


def move_at(blk, fid, mode, pts, tan):
    """(n, 2): block blk's move in plan (Block.moves) of road fid's piece (mode) at the points pts (n, 2) whose line
    runs along tan (n, 2), read as z_at reads a height (the road's family); 0 where it moves none."""
    return _value_at(blk, "moves", fid, mode, pts, tan, np.zeros((len(pts), 2)))


def _value_at(blk, store, fid, mode, pts, tan, out):
    """z_at's reading of block blk's store ("prof": heights, "moves": moves in plan) into out, where it gives one."""
    have = getattr(blk, store)
    road = str(fid).partition("~lanes")[0]
    keys = sorted((k for k in have if k[1] == mode and str(k[0]).partition("~lanes")[0] == road),
                  key=lambda k: (k[0] != fid, str(k[0])))
    if not keys or not len(pts):
        return out
    best = np.full(len(pts), np.inf)
    for key in keys:
        v, d = _z_near(_segments_of(blk, key, store), pts, tan)
        take = d < best
        out[take], best[take] = v[take], d[take]
    return out


def _z_near(sg, pts, tan):
    """(value, d) of z_at on one piece's segments sg: per point the value (a height, or a move (2,)) on its nearest
    segment within NEAR_M running its way and that distance; NaN and inf where none is."""
    z_out, d_out = np.full((len(pts),) + sg.za.shape[1:], np.nan), np.full(len(pts), np.inf)
    near = sg.tree.query_ball_point(pts, sg.r)
    cnt = np.fromiter(map(len, near), np.int64, len(near))
    if not cnt.any():
        return z_out, d_out
    qi = np.repeat(np.arange(len(pts)), cnt)
    j = np.fromiter(itertools.chain.from_iterable(near), np.int64, int(cnt.sum()))
    q, a, ab = pts[qi], sg.a[j], sg.ab[j]
    t = np.clip(((q - a) * ab).sum(1) / sg.L2[j], 0.0, 1.0)
    d = np.hypot(*(a + t[:, None] * ab - q).T)
    ok = (np.abs((tan[qi] * sg.u[j]).sum(1)) >= DIR_COS) & (d <= NEAR_M)
    qi, j, t, d = qi[ok], j[ok], t[ok], d[ok]
    if not len(qi):
        return z_out, d_out
    order = np.lexsort((j, d, qi))
    first = order[np.r_[True, qi[order][1:] != qi[order][:-1]]]
    jj = j[first]
    tt = t[first] if sg.za.ndim == 1 else t[first][:, None]
    z_out[qi[first]] = sg.za[jj] + (sg.zb[jj] - sg.za[jj]) * tt
    d_out[qi[first]] = d[first]
    return z_out, d_out


def _tangents(xy):
    if len(xy) < 2:
        return np.zeros_like(xy)
    d = np.gradient(xy, axis=0)
    n = np.hypot(*d.T)
    return d / np.where(n > 0, n, 1.0)[:, None]


def decks_at(planner, fid, pts):
    """[(xy_a, xy_b)] of road fid's decks (decks.find) the blocks hold around the points pts (n, 2: where it crosses a
    tube), each block solved if it is not yet; each crossing's from the block whose core holds it."""
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    if not len(pts):
        return []
    need = blocks_round(pts)
    out = []
    for bx, by in need:
        for f, a, b in block(planner, bx, by).decks:
            if f == fid and not any(np.allclose(a, a2) and np.allclose(b, b2) for a2, b2 in out):
                out.append((a, b))
    return out


def blended(blks, fid, mode, xy):
    """(z (k,), move (k, 2)) of a road's points xy (k, 2) of feature fid and mode: each point's the blend of the blocks
    blks whose core it is within RAMP_M of (blend_weight), each block's read off its piece of the same feature and
    mode running the same way within NEAR_M (z_at, move_at). z NaN where no block gives one; a block that solved the
    point (its height there) and moves it none moves it 0. One blend for the heights and the moves: cell_profiles'
    pieces and the build's roads layer (grading's plan hook) put a road's every point in one place."""
    xy = np.asarray(xy, np.float64)
    tan = _tangents(xy)
    num, den = np.zeros(len(xy)), np.zeros(len(xy))
    vnum = np.zeros((len(xy), 2))
    if not len(xy):
        return num, vnum
    lo, hi = xy.min(0), xy.max(0)
    for blk in blks:
        if (hi <= np.asarray(blk.core[0]) - RAMP_M).any() or (lo >= np.asarray(blk.core[1]) + RAMP_M).any():
            continue            # (its weight is 0 at every point: blend_weight)
        w = blend_weight(xy, blk.core, RAMP_M)
        if not (w > 0).any():
            continue
        zb = z_at(blk, fid, mode, xy, tan)
        ok = (w > 0) & np.isfinite(zb)
        num[ok] += w[ok] * zb[ok]
        den[ok] += w[ok]
        if blk.moves:
            vnum[ok] += w[ok, None] * move_at(blk, fid, mode, xy[ok], tan[ok])
    z = np.where(den > 0, num / np.where(den > 0, den, 1.0), np.nan)
    v = vnum / np.where(den > 0, den, 1.0)[:, None]
    return z, v


def blocks_over(lo, hi):
    """[(bx, by)] of the blocks whose core is within RAMP_M of the box lo..hi."""
    a = np.floor((np.asarray(lo) - RAMP_M) / BLOCK_M).astype(int)
    b = np.floor((np.asarray(hi) + RAMP_M) / BLOCK_M).astype(int)
    return [(x, y) for x in range(a[0], b[0] + 1) for y in range(a[1], b[1] + 1)]


def blocks_round(pts):
    """[(bx, by)] of the blocks whose core is within RAMP_M of any of the points pts (n, 2): every block a height or a
    move there is blended from."""
    pts = np.unique(np.floor(np.concatenate([np.asarray(pts, np.float64).reshape(-1, 2) + (sx * RAMP_M, sy * RAMP_M)
                                             for sx in (-1, 1) for sy in (-1, 1)]) / BLOCK_M).astype(int), axis=0)
    return [(int(x), int(y)) for x, y in pts]


def cell_box(planner, home):
    """(lo, hi) of map cell home in the planner's frame."""
    import mapcells
    w, s, e, n = (home if isinstance(home, mapcells.CellKey) else mapcells.parse(str(home))).bounds()
    x, y, _ = planner.frame.geodetic_to_enu(np.array([s, s, n, n], np.float64), np.array([w, e, w, e], np.float64), 0.0)
    xy = np.stack([np.asarray(x, np.float64), np.asarray(y, np.float64)], axis=1)
    return xy.min(0), xy.max(0)


DECK_ON_LINE_M = 3.0        # m: a deck's end lies on its road's line (decks.find puts it there); farther, the line's end


def _span_arcs(xy, spans):
    """(s (k,), [(lo, hi)]): the arc length of a road's line xy (k, 2) at each point, and of each deck of spans [(xy_a,
    xy_b)] (decks.find's ends) the arcs along the line between its two ends' places on it. An end off the line (the
    line cut short of it) is the line's end that way; both off it, the deck is not on this line."""
    xy = np.asarray(xy, np.float64)
    if len(xy) < 2:
        return np.zeros(len(xy)), []
    d = np.diff(xy, axis=0)
    L = np.hypot(d[:, 0], d[:, 1])
    s = np.r_[0.0, np.cumsum(L)]
    out = []
    for a, b in spans or ():
        at = []
        for q in (a, b):
            w = np.asarray(q, np.float64) - xy[:-1]
            t = np.clip((w * d).sum(1) / np.maximum(L * L, 1e-12), 0.0, 1.0)
            gap = np.hypot(*(w - t[:, None] * d).T)
            j = int(np.argmin(gap))
            at.append((float(s[j] + t[j] * L[j]), float(gap[j])))
        if min(at[0][1], at[1][1]) > DECK_ON_LINE_M:
            continue
        lo, hi = sorted((at[0][0], at[1][0]))
        if hi - lo > 0.0:
            out.append((lo, hi))
    return s, out


def _on_decks(xy, spans):
    """(k,) bool: the points of a road's line xy (k, 2) on one of its decks spans [(xy_a, xy_b)] (decks.find's ends):
    between the two ends' places along the line (_span_arcs)."""
    s, arcs = _span_arcs(xy, spans)
    on = np.zeros(len(s), bool)
    for lo, hi in arcs:
        on |= (s >= lo) & (s <= hi)
    return on


def deck_lines(xy, z, spans):
    """[(xy (k, 2), z (k,))] of the decks spans [(xy_a, xy_b)] (decks.find's ends) along a road's line xy (k, 2) with
    its heights z (k,): each from its one end to its other (_span_arcs: their places on the line, interpolated with
    their heights), the line's own points between. The deck as the build draws it (grading's _solved_decks: the same
    ends), not the line's points on it alone: those start up to a step inside its ends, and the ground there was held
    to nothing (Porte Maillot's lid deck 3f87a954 began 3.8 m after the road it comes off ended, that road's ground
    over the deck there, #439)."""
    xy = np.asarray(xy, np.float64)
    z = np.asarray(z, np.float64)
    s, arcs = _span_arcs(xy, spans)
    out = []
    for lo, hi in arcs:
        ss = np.r_[lo, s[(s > lo) & (s < hi)], hi]
        out.append((np.c_[np.interp(ss, s, xy[:, 0]), np.interp(ss, s, xy[:, 1])], np.interp(ss, s, z)))
    return out
    d = np.diff(xy, axis=0)
    L = np.hypot(d[:, 0], d[:, 1])
    s = np.r_[0.0, np.cumsum(L)]
    for a, b in spans:
        at = []
        for q in (a, b):
            w = np.asarray(q, np.float64) - xy[:-1]
            t = np.clip((w * d).sum(1) / np.maximum(L * L, 1e-12), 0.0, 1.0)
            gap = np.hypot(*(w - t[:, None] * d).T)
            j = int(np.argmin(gap))
            at.append((float(s[j] + t[j] * L[j]), float(gap[j])))
        if min(at[0][1], at[1][1]) > DECK_ON_LINE_M:
            continue
        lo, hi = sorted((at[0][0], at[1][0]))
        if hi - lo > 0.0:
            on |= (s >= lo) & (s <= hi)
    return on


def cell_prepare(planner, home):
    """(net, pcs, need) of map cell home: its members' network, its pieces and the blocks their lines need; None where
    it has no members or no pieces. Does not solve any block (the solve stage orders its blocks before solving)."""
    import roads as _roads
    lo, hi = cell_box(planner, home)
    with _roads.map_only():
        ms = members_in(planner, lo - CELL_PAD_M, hi + CELL_PAD_M)
    if not ms:
        return None
    net = network.build(ms, _linenet.Network())
    sm = samples.sample(net)
    pcs = outputs.pieces_on_paths(net, sm, np.zeros(len(sm)))
    if not pcs:
        return None
    allxy = np.concatenate([xy for _i, xy, _z, _p, _s in pcs])
    return net, pcs, blocks_over(allxy.min(0), allxy.max(0))


def cell_profiles(planner, home, prepared=None):
    """{fid: [(xy, z, mode, narrow[, deck, on])]} of map cell home: its members' pieces, their heights the blocks'
    blended, and what the band on its left and right is narrowed by there (shoulders.narrowing); a road on the ground the
    blocks make a deck of also what that deck's is (deck (k, 2): its deck's points', each other point its nearest's along
    the piece), its narrow then the road's on the ground all along, and which of its points are on the deck (on (k,)
    bool, _on_decks of the blocks' decks: the one answer to where the solve made a deck of it). The members as the solve has them, the
    map's own ranges (a deck the solve made is still its road's "set" piece: grading's deck heights read it there).
    prepared: cell_prepare(planner, home) already made, not made again."""
    if prepared is None:
        prepared = cell_prepare(planner, home)
    if prepared is None:
        return {}
    net, pcs, need = prepared
    if len(need) > 1:           # (the blocks no cell has asked for yet, side by side: the kernel releases the GIL)
        from concurrent.futures import ThreadPoolExecutor
        import xproc
        check = xproc.thread_cancel()

        def one(k):             # (the asking thread's cancel check: a place a teleport left gives up its blocks here too)
            xproc.set_thread_cancel(check)
            return block(planner, *k)
        with ThreadPoolExecutor(min(len(need), WORKERS)) as ex:
            got = dict(zip(need, ex.map(one, need)))
    else:
        got = {k: block(planner, *k) for k in need}
    solved, moved = [], []
    for i, xy, _z, p, ss in pcs:
        m = net.members[i]
        z, v = blended(got.values(), outputs.fid_of(m), outputs.MODE[m.kind], xy)
        ok = np.isfinite(z)
        if ok.any() and not ok.all():   # (a point no block gave a height: its piece's neighbours', along it)
            s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
            z = np.interp(s, s[ok], z[ok])
        solved.append((i, xy, z, p, ss))
        moved.append((i, xy + v, z, p, ss))
    # (step 10: what each side's band is narrowed by, at the heights: the shoulders that fit, #161; a road's points
    # the blocks make a deck of over a tube, step 8, are that deck there. Each road where the blocks put it in plan,
    # step 11: the band and the wall between two roads pushed apart fit outside both, #319)
    spans = [(f, a, b) for blk in got.values() for f, a, b in blk.decks]
    lids = [_on_decks(xy, [(a, b) for f, a, b in spans if f == outputs.fid_of(net.members[i])])
            if net.members[i].kind == "ground" else np.zeros(len(xy), bool) for i, xy, _z, _p, _s in solved]
    solved = moved
    fitted = shoulders.narrowing(net, solved, lids)
    # (such a road is built twice at its deck's ends: the deck, and the road on the ground that leads onto it, its
    # abutment's. Each reads its own there, never the two blended along the line: the deck its deck's all along it,
    # the road on the ground what it is fitted as on the ground at the deck's points too. Blended, the deck's ends
    # tapered to the road's wall, and the road's asphalt at the abutment went 0.5 m out onto the trench's wall: Paris,
    # Rue du General Anselin over Voie AX, a 7.3 m step under its left wheels)
    grounded = shoulders.narrowing(net, solved) if any(v.any() for v in lids) else fitted
    prof = {}
    for n, ((i, xy, z, _p, s), (left, right)) in enumerate(zip(solved, fitted)):
        if not np.isfinite(z).any():
            continue
        m = net.members[i]
        narrow = np.stack([left, right], axis=1)
        item = (xy, z, outputs.MODE[m.kind], narrow)
        if lids[n].any():
            on = np.flatnonzero(lids[n])
            s = np.asarray(s, np.float64)
            near = on[np.abs(s[:, None] - s[on][None]).argmin(1)]
            item = (xy, z, outputs.MODE[m.kind], np.where(lids[n][:, None], np.stack(grounded[n], axis=1), narrow),
                    narrow[near], lids[n].copy())
        prof.setdefault(outputs.fid_of(m), []).append(item)
    for fid in sorted({outputs.fid_of(net.members[i]) for i, *_r in solved if net.members[i].kind == "tunnel"}):
        if fid in prof:         # (its ceiling and the tracks it carries, outputs.ceilings: none where no block has one)
            for mode in ("ceil", "carry"):
                prof[fid].extend(_ceilings_held(got, fid, mode))
    return prof


def _ceilings_held(got, fid, mode="ceil"):
    """[(xy (2, 2), z (2,), mode, narrow)] of tunnel fid's ceiling (outputs.ceilings' mode "ceil", or "carry"): each
    block's segments as it has them, each from the block whose core holds its middle (a crossing's, as decks_at takes a
    deck from the block whose core holds the crossing). Never resampled at other points: a run of the ceiling read at
    the cell's points and again at the tube's lost its ends at each, and the footprint of a track at a run's end with
    them (#269)."""
    out = []
    for blk in got.values():
        seg = blk.prof.get((fid, mode))
        if seg is None:
            continue
        a, b, za, zb = seg
        mid = 0.5 * (a + b)
        own = ((mid >= blk.core[0]) & (mid < blk.core[1])).all(axis=1)
        for k in np.flatnonzero(own):
            out.append((np.stack([a[k], b[k]]), np.array([za[k], zb[k]]), mode, np.zeros((2, 2))))
    return out
