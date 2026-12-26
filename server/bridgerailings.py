"""The German road bridge's edge: a concrete cap with a guard rail on it and a steel railing at its outer side
(BNE_BRIDGE_RAILINGS=on, off by default).

A road bridge's free edge gets a 0.84 m New Jersey parapet (roadmesh.deck) unless a guard rail is mapped along it
(guardrails.forest_rows: a low curb and the stock rail modules). German road bridges almost never have their rails
mapped, but nearly all have the same edge (the user, 2026-11-28, with photos of the L 125 bridge between Laufen and
Ballrechten-Dottingen, OSM way 24848686, and of the Gutachtalbruecke of the B 31 near Titisee-Neustadt, way
27018914): a raised concrete cap (Kappe) about 1.5 m wide beside the road; on it, near the road, a steel guard rail
(a W beam on spacers and posts); at its outer side a steel railing (posts, a handrail and two rails below it). The
concrete parapet looked American there. Unmapped detail, not wrong data, so a country rule stands in for it, as
euguardrails' country profiles do for the roadside rails (that module leaves bridges out).

With the switch on, every parapet run of a deck in COUNTRIES (the country at the run's middle point, countrybounds)
is drawn as that edge instead of its parapet (mesh): the cap in the deck's concrete, the rail and the railing in
galvanized steel (STEEL), all closed solids in the deck's colliding mesh. The cap reaches from the road's edge
CAP_W_M out (past the slab's own PARAPET_W: the deck reads wider by the cap, as the real ones are), its outer face
carried CORNICE_D_M down. A deck whose edge has a mapped guard rail keeps it (the map's rail wins). Nothing changes
with the switch off. The railing's posts and rails follow World-to-BeamNG's bridge railing
(world_to_beamng/bridges/bridge_mesh.py), with the guard rail and the cap added."""
import logging
import os

import numpy as np

import dnp

log = logging.getLogger("bridgerailings")
_warned = False             # the town classification's failure is logged once per process (tile_towns)

# 4: one edge for a whole bridge, the border data keyed; 5: town only when every approach is (chain_town); 6: the road
# system's runs name their bridge (all were rural under BNE_ROADSYS=surface); 7: the country at each run's own middle;
# 8: a ramp that leaves a bridge's middle is a bridge of its own (_joined)
VERSION = "bridge-railings-8"
COUNTRIES = {"DE"}          # ISO codes whose road bridges get this edge (each added with its own evidence; _country_at
                            # looks up Germany alone, a country added needs a lookup that faults alike)

# Across the edge, in metres outward from the road's edge (the parapet run's "edge" lies SLAB_W_M past it), and up
# from the road's surface there. After the user's two photos (2026-11-28) and the usual German cap (RiZ-ING Kap):
SLAB_W_M = 0.45             # roadmesh.PARAPET_W: where the run's edge (the slab's outer edge) lies past the road's edge
CAP_W_M = 1.45              # the cap's width (its outer face 1 m past the slab's edge)
CAP_H_M = 0.20              # its top over the road (its curb's height)
CORNICE_D_M = 0.40          # its outer face reaches this far below the road (a cornice over the slab's edge)
# the guard rail (a W beam, its face toward the road), heights over the cap's top
RAIL_FACE_M = 0.45          # across: the beam's face
RAIL_LOW_M, RAIL_HIGH_M = 0.30, 0.60    # up: the beam's lower and upper edge
RAIL_DEPTH_M = 0.08         # the W's depth across (its ridges at the face, its valley and edges this far back)
RAIL_SHEET_M = 0.012        # the steel's thickness
SPACER_M = 0.14             # the spacer between the beam and its post (across)
GPOST_W_M, GPOST_L_M = 0.06, 0.10       # a guard rail post's section (across, along)
GPOST_H_M = 0.58            # its height over the cap
GPOST_EVERY_M = 2.0         # m between guard rail posts
# the railing, heights over the cap's top
RAILING_AT_M = 1.30         # across: the railing's centre line (0.15 m in from the cap's outer face)
RAILING_H_M = 1.00          # the handrail's top
HANDRAIL_W_M, HANDRAIL_H_M = 0.07, 0.05
BARS_AT_M = (0.32, 0.65)    # up: the two rails' centres below the handrail (the Gutachtalbruecke's three)
BAR_M = 0.04                # their square section
POST_M = 0.06               # the railing's posts' square section
POST_EVERY_M = 2.5          # m between railing posts

# In town (the user's photo of a village bridge, 2026-11-28: the Meiergasse over the Hohlenbach in St. Ilgen, Sulzburg-
# Laufen, OSM way 268148236, 5.4 m: a narrow cap and the railing, no guard rail): the bridge's approach road (chain_town)
# is a street (TOWN_CLASSES), 50 km/h or less (spec.kmh), or built up (spec.urban). spec.urban alone is not enough:
# it means built-up land on most of the road's sides, which a village's streets between gardens do not reach (all
# of St. Ilgen's are urban=False; its streets residential at 30 km/h, the L 125's approaches 70-100 km/h).
TOWN_CLASSES = {"residential", "living_street"}
TOWN_KMH = 50.0             # km/h: an approach this fast or slower is in town (Germany's built-up limit)
TOWN_CAP_W_M = 0.75         # the cap's width in town
TOWN_RAILING_AT_M = 0.60    # the railing's centre line in town (0.15 m in from the cap's outer face)
TOWN_REACH_M = 25.0         # m round a bridge's free end its approach is looked for
TOWN_PARALLEL = 0.8         # |cos| between a road segment and the bridge's end at least (not the street crossing under it)
JOIN_M = 1.0                # m: a bridge part's end this near another bridge line goes on onto it (a shared node; a long
                            # way's copies in two cells overlap)
CHAIN_MAX_PARTS = 400       # bridge lines one bridge is followed through at most (past it: rural, chain_town)

STEEL = "bne_bridge_railing_steel"      # (bridge_railing.materials.json in art/shapes/beamngEarth/bridge_railing)


def enabled():
    return os.environ.get("BNE_BRIDGE_RAILINGS", "off").strip().lower() in {"1", "on", "true"}


def applies(frame, box):
    """Whether a tile whose reach is the frame-local box can take this edge: the switch on and the box meeting
    germany.BOX. Its key() names the edge exactly then, so only then may its parapet runs differ from the stock ones
    (roadmesh.parapet_runs' per_bridge; the automated review of PR #1587, 2026-12-22)."""
    if not enabled():
        return False
    import designs
    return designs.near(frame, box)


def key(frame, box):
    """The road tiles' revisit key part for the frame-local box (x0, y0, x1, y1) of the tile's reach (designs.tile_reach):
    VERSION and the border data the edge's country is read from (germany.signature: countrybounds' algorithm and the
    regional build's stamp, marked absent without the data) while on and the box meets germany.BOX; () otherwise (the
    switch off, or a tile away from Germany: its key exactly as before and the border data not asked, as designs.cache_parts
    does). The mesh depends on the border index: keyed by the code version alone, a tile built with the stock parapet
    while the borders were missing was kept under the same key as one built with them (the maintainer's review of PR
    #1587, 2026-12-01)."""
    if not applies(frame, box):
        return ()
    import germany
    return (VERSION, germany.signature())


def _country_at(frame, point):
    """"DE" where the point (x, y, z in frame) is in Germany (germany.de_at: countrybounds' borders), else None. A
    lookup that fails is not Germany and faults the build (revisit.fault, in germany.contains): the stock parapet built
    then is not kept."""
    import germany
    return "DE" if bool(germany.de_at(frame, np.array([float(point[0])]), np.array([float(point[1])]))[0]) else None


def railing_decks(frame, parapets, mapped=(), country_fn=None, towns=None):
    """{deck id: in town} for the parapet runs (roadmesh.parapet_runs) that take this edge: switch on, the run's middle
    point in COUNTRIES, its deck not one a mapped guard rail supports (`mapped`: guardrails' supported_decks_out).
    In town the edge has no guard rail: towns {the run's "fid" (its deck chunk's bridge): in town} (bridge_towns: the
    whole bridge classified once, the same in every tile it crosses); a fid not in it (or towns None) is rural. towns
    may be a function of the runs that take the edge giving that dict, asked only when there are any: the walk reads map
    cells, and one not at hand would fault a tile abroad whose mesh cannot change (the automated review of PR #1587,
    2026-12-22).
    country_fn(frame, (x, y, z)) -> ISO code (default _country_at); one that raises is no country there and faults the
    build (revisit.fault: its stock parapet not kept). Empty with the switch off."""
    if not enabled() or not parapets:
        return {}
    if country_fn is None:
        country_fn = _country_at
    mapped = set(mapped or ())
    took = {}                   # deck -> its run that is in COUNTRIES
    for run in parapets:
        d = run.get("deck")
        if d in mapped or d in took:
            continue
        edge = np.asarray(run["edge"], np.float64)
        if len(edge) < 2:
            continue
        mid = edge[len(edge) // 2]
        z = float(np.asarray(run["z"], np.float64)[len(edge) // 2])
        try:
            country = country_fn(frame, (float(mid[0]), float(mid[1]), z))
        except Exception:
            import revisit
            revisit.fault()
            country = None
        if country in COUNTRIES:
            took[d] = run
    if callable(towns):
        towns = towns(list(took.values())) if took else {}
    towns = towns or {}
    return {d: bool(towns.get(run.get("fid"), False)) for d, run in took.items()}


def in_town(spec):
    """Whether a road (roads.Spec) is a town's: a street class, TOWN_KMH or slower, or built up."""
    kmh = getattr(spec, "kmh", None)
    return bool(getattr(spec, "urban", False) or getattr(spec, "cls", None) in TOWN_CLASSES
                or (kmh is not None and float(kmh) <= TOWN_KMH))


def _approach(p, d, roads):
    """(distance m, spec) of the ground road nearest the point p (2,) within TOWN_REACH_M and near parallel to the unit
    direction d there (|cos| >= TOWN_PARALLEL: a bridge's approach, not a street crossing under it), or None. roads:
    [(spec, centreline (k, >= 2))]."""
    best = None
    for spec, line in roads or ():
        line = np.asarray(line, np.float64)
        if spec is None or line.ndim != 2 or len(line) < 2:
            continue
        a, v = line[:-1, :2], np.diff(line[:, :2], axis=0)
        ln = dnp.hypot(v[:, 0], v[:, 1])
        ok = ln > 1e-6
        if not ok.any():
            continue
        a, v, ln = a[ok], v[ok], ln[ok]
        u = v / ln[:, None]
        t = np.clip(((p - a) * u).sum(axis=1), 0.0, ln)
        q = a + u * t[:, None]
        dist = dnp.hypot(q[:, 0] - p[0], q[:, 1] - p[1])
        par = np.abs(u[:, 0] * d[0] + u[:, 1] * d[1]) >= TOWN_PARALLEL
        if not par.any():
            continue
        j = int(np.argmin(np.where(par, dist, np.inf)))
        if float(dist[j]) < TOWN_REACH_M and (best is None or float(dist[j]) < best[0]):
            best = (float(dist[j]), spec)
    return best


def _key(fid, line):
    """One copy of a bridge part: its id and its ends (a long way's copies in two cells: the same part where their
    ends agree)."""
    return (str(fid), tuple(np.round(np.asarray(line, np.float64)[[0, -1], :2], 2).ravel().tolist()))


def _goes_on(p, out, line):
    """Whether a bridge line goes on from the point p: a point of it within JOIN_M of p and one more than JOIN_M beyond
    p along out (unit: the way out of the part ending at p). A copy of that part ending where it ends does not."""
    line = np.asarray(line, np.float64)[:, :2]
    if len(line) < 2:
        return False
    a, v = line[:-1], np.diff(line, axis=0)
    ln2 = (v * v).sum(axis=1)
    ok = ln2 > 1e-12
    if not ok.any():
        return False
    a, v, ln2 = a[ok], v[ok], ln2[ok]
    t = np.clip(((p - a) * v).sum(axis=1) / ln2, 0.0, 1.0)
    q = a + v * t[:, None]
    if float(dnp.hypot(q[:, 0] - p[0], q[:, 1] - p[1]).min()) > JOIN_M:
        return False
    return bool((((line - p) * out).sum(axis=1) > JOIN_M).any())


def _joined(p, line, other):
    """Whether two bridge lines are one bridge at line's end p: an end of `other` within JOIN_M of p, and `line` going on
    from there as `other` does from p (_goes_on, asked by the caller). The same answer from either line: a ramp that
    leaves another bridge's middle found that bridge from its own end, but was not found from it, so the bridge's
    edge depended on which of the two a tile held (the automated review of PR #1587, 2026-12-22)."""
    other = np.asarray(other, np.float64)[:, :2]
    for e, q in ((other[0], other[1]), (other[-1], other[-2])):
        if float(dnp.hypot(e[0] - p[0], e[1] - p[1])) > JOIN_M:
            continue
        out = e - q
        if _goes_on(e, out / max(float(dnp.hypot(out[0], out[1])), 1e-9), line):
            return True
    return False


def chain_town(start, near):
    """Whether a whole bridge is in town, the same answer whichever of its parts asks (the maintainer's review of PR
    #1587, 2026-12-01: classified per tile from the tile's own roads, a long bridge took the town edge in the tile
    with its approach and the rural one in a tile in its middle, the cap 0.70 m wider across the seam).

    start: [(fid, line (k, 2))] the asking part's lines; near(p) -> (bridge lines [(fid, line)], ground roads
    [(spec, line)]) round the point p (2,) (_MapNear: the map's cells within TOWN_REACH_M). The bridge's parts are
    followed from end to end (an end where another bridge line goes on: _goes_on, _joined) to its free ends. An end on
    another bridge's middle (a ramp) is neither: the two are bridges of their own, and it has no approach; a bridge with
    no approach at all takes the approaches of those it ends on (short service ramps in Freiburg). The approach of
    each free end is the ground road nearest it and near parallel to the bridge there (_approach). In town only when
    EVERY free end that has an approach is in town (in_town); one rural end makes the bridge rural, with the guard rail
    (the user's ruling, 2026-12-02: the guard rail follows the faster road on the bridge, so a bridge from a village
    street onto a 100 km/h country road keeps it; St. Ilgen's Meiergasse has a village street at both ends). An end with
    no approach found counts for nothing; a bridge with no approach at any end keeps the previous default (rural).
    Returns (in town, the fids of the whole bridge). Rural also past CHAIN_MAX_PARTS bridge lines (every part of so
    large a structure reaches that cap alike)."""
    fids, ends, onto = _whole(start, near)
    seen, todo = {frozenset(fids)}, [] if ends else onto
    while todo and ends is not None:
        more, got, further = _whole([todo.pop()], near)
        if frozenset(more) in seen:
            continue
        seen.add(frozenset(more))
        if got is None or len(seen) > CHAIN_MAX_PARTS:
            ends = None
            break
        ends = ends + got
        if not got:
            todo.extend(further)
    return bool(ends) and all(ends), fids


def _whole(start, near):
    """One bridge followed from its lines `start` (chain_town): (the fids of its parts, in_town of each free end's
    approach or None past CHAIN_MAX_PARTS, the bridge lines [(fid, line)] whose middle an end of it is on)."""
    seen, fids, todo, done_ends = set(), set(), list(start), set()
    ends, onto = [], []
    while todo:
        fid, line = todo.pop()
        line = np.asarray(line, np.float64)[:, :2]
        if len(line) < 2:
            continue
        k = _key(fid, line)
        if k in seen:
            continue
        seen.add(k)
        fids.add(str(fid))
        if len(seen) > CHAIN_MAX_PARTS:
            return fids, None, []
        for p, q in ((line[0], line[1]), (line[-1], line[-2])):
            ek = (k, tuple(np.round(p, 2).tolist()))
            if ek in done_ends:
                continue
            done_ends.add(ek)
            out = p - q
            out = out / max(float(dnp.hypot(out[0], out[1])), 1e-9)
            bridges, ground = near(p)
            on = [(f, ln) for f, ln in bridges if _key(f, ln) != k and _goes_on(p, out, ln)]
            if on:              # (a way's own copies overlap: they end in each other's middle)
                for f, ln in on:
                    (todo if _osm_id(f) == _osm_id(fid) or _joined(p, line, ln) else onto).append((f, ln))
                continue
            got = _approach(p, out, ground)
            if got is not None:
                ends.append(in_town(got[1]))
    return fids, ends, onto


class _MapNear:
    """chain_town's near(p) from the map: the bridge parts (roads.bridge_specs, bridge_parts) and the ground parts
    (specs_fn(feats): the tile's road specs, roads.road_specs; ground_parts) of the cells (cell_fn(key) -> a cell's
    roads Features) within TOWN_REACH_M of p, in frame. A cell not at hand faults the build (revisit.fault: the bridge
    classified without it, the tile not kept)."""

    def __init__(self, frame, cell_fn, specs_fn):
        self.frame, self.cell_fn, self.specs_fn = frame, cell_fn, specs_fn
        self.cells = {}

    def _cell(self, key):
        if str(key) not in self.cells:
            feats = self.cell_fn(key)
            if feats is None:
                import revisit
                revisit.fault()
            self.cells[str(key)] = None if feats is None or len(feats) == 0 else feats
        return self.cells[str(key)]

    def __call__(self, p):
        import mapcells
        import mapgeom
        import roads
        r = TOWN_REACH_M + JOIN_M
        x0, y0, x1, y1 = float(p[0]) - r, float(p[1]) - r, float(p[0]) + r, float(p[1]) + r
        la, lo, _ = self.frame.enu_to_geodetic(np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), 0.0)
        bridges, ground = [], []
        for key in mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max())):
            feats = self._cell(key)
            if feats is None:
                continue
            bs, gs = roads.bridge_specs(feats), self.specs_fn(feats)
            boxes = feats.boxes(self.frame)
            hit = (boxes[:, 2] >= x0) & (boxes[:, 0] <= x1) & (boxes[:, 3] >= y0) & (boxes[:, 1] <= y1)
            for i in np.flatnonzero(hit).tolist():
                for spec, parts, into in ((bs[i], roads.bridge_parts, bridges), (gs[i], roads.ground_parts, ground)):
                    if spec is None:
                        continue
                    for ring in parts(feats, i):
                        e, n = mapgeom.enu_xy(feats, self.frame, ring)
                        if len(e) < 2 or e.max() < x0 or e.min() > x1 or n.max() < y0 or n.min() > y1:
                            continue
                        into.append((str(feats.ids[i]) if into is bridges else spec, np.column_stack((e, n))))
        return bridges, ground


def _osm_id(fid):
    """A deck chunk's fid as the map's feature id (a lane section's "<id>~lanesN-M": lanesections)."""
    return str(fid).split("~", 1)[0]


def bridge_towns(parapets, near):
    """{fid: in town} for the parapet runs' bridges (their "fid", the deck chunk's), each whole bridge classified once
    (chain_town) from its own lines round the run's middle (near: chain_town's). Empty with the switch off."""
    if not enabled() or not parapets:
        return {}
    out = {}
    for run in parapets:
        fid = run.get("fid")
        if fid is None or fid in out:
            continue
        edge = np.asarray(run["edge"], np.float64)
        if len(edge) < 2:
            continue
        want = _osm_id(fid)
        start = [(f, ln) for f, ln in near(edge[len(edge) // 2, :2])[0] if _osm_id(f) == want]
        town, fids = chain_town(start, near)
        out[fid] = town
        for f in fids:          # (the bridge's other parts: one answer for all of it)
            out.setdefault(f, town)
    return out


def tile_towns(frame, parapets, cell_fn, specs_fn):
    """bridge_towns from the map (_MapNear): cell_fn(key) -> a cell's roads Features, specs_fn(feats) -> its road specs
    as the tile has them (roads.road_specs with the tile's urban_fn, widths, left_hand). Empty with the switch off.
    A failure in the walk (a cell that does not load, a bug) must not take the tile's deck mesh down with it: logged
    once, the build faulted (revisit.fault: not kept) and every bridge rural, as with the switch off for its edge."""
    if not enabled() or not parapets:
        return {}
    try:
        return bridge_towns(parapets, _MapNear(frame, cell_fn, specs_fn))
    except Exception as ex:
        import pools
        if isinstance(ex, pools.Abandoned):
            raise
        import revisit
        global _warned
        if not _warned:
            _warned = True
            log.warning("bridge railings: town classification failed (%s: %s); the tile's bridges take the rural edge",
                        type(ex).__name__, ex)
        revisit.fault()
        return {}


def _unit(v):
    v = np.asarray(v, np.float64)
    return v / np.maximum(dnp.hypot(v[:, 0], v[:, 1]), 1e-9)[:, None]


def sweep(line, out, z, front, back):
    """A closed solid swept along a line (k, 2): its section given as two polylines, front and back, of the same
    length (points (across along `out` (k, 2), up from z (k,))), the outline front then back reversed; both ends
    capped (strips between front and back: any section that is a thickened polyline, a box or a W beam). Every face
    looks out of the solid. (positions (n, 3), triangles (m, 3), uv (n, 2): along by arc length, across by the
    outline's own length). Pure."""
    line, z = np.asarray(line, np.float64), np.asarray(z, np.float64)
    o3 = np.column_stack((_unit(out), np.zeros(len(line))))
    up3 = np.array([0.0, 0.0, 1.0])
    poly = list(front) + list(back)[::-1]
    area = sum(a0 * u1 - a1 * u0 for (a0, u0), (a1, u1) in zip(poly, poly[1:] + poly[:1]))
    if area < 0:            # (counter-clockwise in (across, up): each edge's outward normal is (du, -da))
        poly = poly[::-1]
    k, m = len(line), len(poly)
    base = np.column_stack((line, z))
    R = np.stack([base + o3 * a + up3 * u for a, u in poly], axis=1)        # (k, m, 3)
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
    ring = list(zip(poly, poly[1:] + poly[:1]))
    per = np.r_[0.0, np.cumsum([float(dnp.hypot(a1 - a0, u1 - u0)) for (a0, u0), (a1, u1) in ring])]
    P, UV, T, want, nv = [], [], [], [], 0
    i = np.arange(k - 1)
    for c in range(m):
        (a0, u0), (a1, u1) = poly[c], poly[(c + 1) % m]
        P.append(np.concatenate([R[:, c], R[:, (c + 1) % m]]))
        UV.append(np.column_stack((np.r_[s, s], np.r_[np.full(k, per[c]), np.full(k, per[c + 1])])))
        tri = np.concatenate([np.stack([nv + i, nv + i + 1, nv + k + i + 1], 1),
                              np.stack([nv + i, nv + k + i + 1, nv + k + i], 1)])
        T.append(tri)
        n_out = o3[:-1] * (u1 - u0) - up3 * (a1 - a0)                       # (k - 1, 3), per segment
        want.append(np.concatenate([n_out, n_out]))
        nv += 2 * k
    fr, bk = np.arange(len(front)), np.arange(len(back))
    tang = np.diff(base, axis=0)
    for e, sign, d in ((0, -1.0, tang[0]), (k - 1, 1.0, tang[-1])):
        Fp = np.stack([base[e] + o3[e] * a + up3 * u for a, u in front])
        Bp = np.stack([base[e] + o3[e] * a + up3 * u for a, u in back])
        P.append(np.concatenate([Fp, Bp]))
        UV.append(np.concatenate([np.array(front, np.float64), np.array(back, np.float64)]))
        nf = len(front)
        j = fr[:-1]
        T.append(np.concatenate([np.stack([nv + j, nv + j + 1, nv + nf + bk[1:]], 1),
                                 np.stack([nv + j, nv + nf + bk[1:], nv + nf + bk[:-1]], 1)]))
        want.append(np.tile(sign * d / max(float(dnp.norm(d)), 1e-9), (2 * (nf - 1), 1)))
        nv += 2 * nf
    P, T, UV, want = np.concatenate(P), np.concatenate(T), np.concatenate(UV), np.concatenate(want)
    nrm = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
    flip = (nrm * want).sum(axis=1) < 0
    T[flip] = T[flip][:, ::-1]
    return P, T, UV


def _box(a0, a1, u0, u1):
    """A box section from across a0 to a1, up u0 to u1: (front, back) for sweep."""
    return [(a0, u0), (a0, u1)], [(a1, u0), (a1, u1)]


def _stations(s, every, margin):
    """Arc positions of posts: every `every` m or a little less, the first and last `margin` in from the ends."""
    total = float(s[-1])
    if total <= 2 * margin:
        return np.array([total / 2])
    n = max(1, int(np.ceil((total - 2 * margin) / every)))
    return np.linspace(margin, total - margin, n + 1)


def _at(line, s, z, out, sp):
    """At arc position sp: the point, its height, the unit direction along and the unit way out (square to it)."""
    j = int(min(np.searchsorted(s, sp, side="right") - 1, len(s) - 2))
    f = 0.0 if s[j + 1] <= s[j] else (sp - s[j]) / (s[j + 1] - s[j])
    t = _unit((line[j + 1] - line[j])[None])[0]
    o = np.array([t[1], -t[0]])
    if float((o * (out[j] + out[j + 1])).sum()) < 0:
        o = -o
    return line[j] + f * (line[j + 1] - line[j]), z[j] + f * (z[j + 1] - z[j]), t, o


def mesh(edge, out, z, town=False):
    """A deck's edge as the German cap, guard rail and railing: edge (k, 2) the slab's outer edge (a parapet run's),
    out (k, 2) the way out from the road, z (k,) the road's surface there; town: the narrow cap and the railing alone
    (TOWN_CAP_W_M, TOWN_RAILING_AT_M, no guard rail). ((positions, triangles, uv) of the cap in concrete, (positions,
    triangles, uv) of the guard rail and the railing in steel). Pure."""
    edge = np.asarray(edge, np.float64)
    out = _unit(out)
    z = np.asarray(z, np.float64)
    road = edge - out * SLAB_W_M                       # the road's edge: every offset below is from it
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(road, axis=0).T))]
    cap_w, at = (TOWN_CAP_W_M, TOWN_RAILING_AT_M) if town else (CAP_W_M, RAILING_AT_M)
    cap = sweep(road, out, z, [(0.0, 0.0), (0.0, CAP_H_M)], [(cap_w, -CORNICE_D_M), (cap_w, CAP_H_M)])
    top = z + CAP_H_M
    parts = []
    if not town:
        parts += _guard_rail(road, out, top, s)
    parts += _railing(road, out, top, s, at)
    P, T, UV, nv = [], [], [], 0
    for pp, tt, uu in parts:
        P.append(pp)
        T.append(tt + nv)
        UV.append(uu / 0.3)                # (the steel's texture every 0.3 m)
        nv += len(pp)
    return (cap[0], cap[1], cap[2] / 2.0), (np.concatenate(P), np.concatenate(T), np.concatenate(UV))


def _guard_rail(road, out, top, s):
    """The guard rail on the cap: a W beam, spacers and posts (sweep parts)."""
    parts = []
    # the guard rail: a W beam (ridges at its face, the valley and the edges RAIL_DEPTH_M back), spacers, posts
    mid = (RAIL_LOW_M + RAIL_HIGH_M) / 2
    q = (RAIL_HIGH_M - RAIL_LOW_M) / 4
    face = [(RAIL_FACE_M + RAIL_DEPTH_M, RAIL_LOW_M), (RAIL_FACE_M, mid - q), (RAIL_FACE_M + RAIL_DEPTH_M, mid),
            (RAIL_FACE_M, mid + q), (RAIL_FACE_M + RAIL_DEPTH_M, RAIL_HIGH_M)]
    parts.append(sweep(road, out, top, face, [(a + RAIL_SHEET_M, u) for a, u in face]))
    behind = RAIL_FACE_M + RAIL_DEPTH_M + RAIL_SHEET_M
    for sp in _stations(s, GPOST_EVERY_M, GPOST_L_M):
        p, zz, t, o = _at(road, s, top, out, sp)
        a = np.array([p - t * GPOST_L_M / 2, p + t * GPOST_L_M / 2])
        oo, zz2 = np.array([o, o]), np.array([zz, zz])
        parts.append(sweep(a, oo, zz2, *_box(behind, behind + SPACER_M, mid - q, mid + q)))
        parts.append(sweep(a, oo, zz2, *_box(behind + SPACER_M, behind + SPACER_M + GPOST_W_M, 0.0, GPOST_H_M)))
    return parts


def _railing(road, out, top, s, at):
    """The railing with its centre line `at` m out from the road's edge: posts, the handrail and two rails."""
    parts = []
    parts.append(sweep(road, out, top, *_box(at - HANDRAIL_W_M / 2, at + HANDRAIL_W_M / 2,
                                            RAILING_H_M - HANDRAIL_H_M, RAILING_H_M)))
    for up in BARS_AT_M:
        parts.append(sweep(road, out, top, *_box(at - BAR_M / 2, at + BAR_M / 2,
                                                up - BAR_M / 2, up + BAR_M / 2)))
    for sp in _stations(s, POST_EVERY_M, POST_M / 2):
        p, zz, t, o = _at(road, s, top, out, sp)
        a = np.array([p - t * POST_M / 2, p + t * POST_M / 2])
        parts.append(sweep(a, np.array([o, o]), np.array([zz, zz]),
                           *_box(at - POST_M / 2, at + POST_M / 2, 0.0, RAILING_H_M - HANDRAIL_H_M)))
    return parts
