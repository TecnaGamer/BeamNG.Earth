"""India's road profile (BNE_IN_ROADS, on by default; off: the stock rules).

Where the map gives a road no width, lane count or sidewalk tag, Indian roads get what the Indian Roads Congress
codes draw instead of the European and US measurements the general rules fall back to:

- Rural widths (RURAL_WIDTH): IRC:73-1980 "Geometric Design Standards for Rural (Non-Urban) Highways", table 6: a
  two-lane carriageway 7.0 m (state highways and major district roads: primary, secondary), an intermediate lane
  5.5 m (other district roads: tertiary), a single lane 3.75 m (village roads: unclassified, residential). The
  spec's width is the carriageway plus the rural edge strips roads.lane_layout takes back off (roads.edge_margin),
  so the AI drives IRC's lanes. A mapped width or lane count wins, as in franceroads; a trunk road (a national
  highway) always has the default two lanes and keeps the stock rule; a dual carriageway's side the map tags lanes=1
  takes its twin's count (twin_lanes: the common slip of tagging one carriageway of a national highway with a lane).
- Town streets (URBAN_WIDTH): the residential, unclassified and living streets of a built-up area (the land cover's
  town test) the map gives no width or lane count. IRC:86-2018 "Geometric Design Standards for Urban Roads and
  Streets": a local street's carriageway 5.5 m two-way, an access street of one lane 3.0-3.5 m; colony roads and
  galis are 4.5-6 m. The stock defaults (roads.WIDTH_TABLE, Europe's aerial measurements, and the class formula's
  parking lanes both sides: 8.4-10.6 m) drew a village lane as a 10 m sheet of asphalt. A one-way street takes the
  narrower column. A mapped width or lane count wins; a link, a roundabout's ring, a divided carriageway and a pass
  road keep the stock rule. After this pass road_specs' widths measured between the buildings (roadwidth.py,
  roads._measured_widths: a walled street's own carriageway, measured) replace it where a street is walled, and
  roads._wall_capped only narrows it. The European street pass (europewalks, BNE_EU_ROAD_DETAILS) runs only in
  europewalks.country_for's countries, never in India.
- Walled streets (measured_width): roadwidth.py measures a street lined by buildings on both sides and splits
  the wall-to-wall width into a carriageway and two WALK_SHARE footpaths; in India a gali or colony road without a
  footpath (sides == ()) is paved wall to wall but for the drain and threshold strip along each wall, so its
  carriageway is the wall-to-wall width less WALL_MARGIN_M a side, at most GALI_MAX_M (IRC:86-2018 has no footpath
  on an access street and a local street's carriageway is 5.5-7.5 m; the strip and the cap are estimates from the
  code: between compound walls 15 m apart the street is a lane with earth verges, not a 14 m sheet). The nearer
  wall's cap (roads._wall_capped) keeps its stock floors.
- Footpaths: a raised footpath only along the main streets. Residential, unclassified and living streets and
  service ways the map says nothing about (no OpenStreetMap sidewalk tag) get none: the carriageway meets the
  plots' walls and gates at grade (NO_WALK_CLASSES). Where a footpath is drawn it is WALK_M wide: IRC:103-2022
  "Guidelines for Pedestrian Facilities", the 1.8 m minimum clear width of a residential area's footpath (a
  width measured between the buildings, roadwidth.py, stays).

Markings are markings.STYLES["IN"] (IRC:35-2015) and speed humps calming.TALL["IN"] (IRC:99-2018): both apply by
the anchor's country, not through this module, and are left out with the flag off. The flag is read at process start and is in every cache key
(revisit.code_key); VERSION is in the specs' facts key and the vegetation ident while the flag is on (bump
FACTS_FORMAT with it: the plans and packs hold that, not VERSION). Without the border data (countrybounds Absent:
offline, a first start) the features in BOX are a revisit fault each time they are asked for, so nothing made then is
kept as the Indian result, and the borders are asked again.
Scenery estimates from the codes, not surveyed roads.
"""
import os

import numpy as np

ON = os.environ.get("BNE_IN_ROADS", "on").lower() not in ("off", "0", "false")
VERSION = "in-roads-v5"    # v5: the twin carriageway measured at half the length; wall-to-wall paving on minor streets only
# (lat0, lon0, lat1, lon1): India and its waters; the country test (countrybounds) decides inside it
BOX = (6.0, 68.0, 37.5, 97.5)
RURAL_WIDTH = {"primary": 7.0, "secondary": 7.0, "tertiary": 5.5, "unclassified": 3.75, "residential": 3.75}
# (two-way, one-way) m. Two-way residential / unclassified: IRC:86-2018's local street, 5.5 m. The rest an estimate
# from the code: a one-way street one lane and room to pass a parked two-wheeler (4.5 m), a living street (a lane, a
# shared surface) 4.5 m two-way and 4.0 m one-way. Service ways keep the stock 4.0 / 3.5 m (roads.STYLE).
URBAN_WIDTH = {"residential": (5.5, 4.5), "unclassified": (5.5, 4.5), "living_street": (4.5, 4.0)}
WALL_MARGIN_M = 0.5         # m of drain / threshold strip along each wall of a footpath-less walled street
GALI_MAX_M = 7.5            # m a footpath-less walled street's carriageway at most (IRC:86's widest local street)
NO_WALK_CLASSES = frozenset({"residential", "unclassified", "living_street", "service"})
WALK_M = 1.8


def indian_features(feats):
    """Per feature of the layer: whether it lies wholly in India, every vertex and segment midpoint inside BOX and in
    "IN" by the country borders (countrybounds; a road crossing a border or on unknown ground keeps the stock rules).
    One batched border lookup a layer, remembered on it. Without the border data (Absent) the features in BOX are a
    revisit fault (module docstring) and none is Indian: that answer is never remembered as the layer's, only that it
    was short, so every later ask is a fault too until the borders are there."""
    got = feats.__dict__.get("_indian")
    if got is not None:
        return got
    import countrybounds
    import revisit
    short = feats.__dict__.get("_indian_short")
    if short is not None and isinstance(countrybounds.bundled(), countrybounds.Absent):
        revisit.fault(here=True)
        return short
    n = len(feats)
    out = np.zeros(n, bool)
    ll = np.asarray(feats.lonlat, np.float64).reshape(-1, 2)
    lat0, lon0, lat1, lon1 = BOX
    if len(ll) and np.nanmax(ll[:, 0]) >= lon0 and np.nanmin(ll[:, 0]) <= lon1 \
            and np.nanmax(ll[:, 1]) >= lat0 and np.nanmin(ll[:, 1]) <= lat1:
        starts, ends, pts = [], [], []
        for i in range(n):
            a = feats.coord_off[feats.ring_off[feats.part_off[i]]]
            b = feats.coord_off[feats.ring_off[feats.part_off[i + 1]]]
            p = ll[a:b]
            starts.append(len(pts))
            if len(p) >= 2 and np.isfinite(p).all() and ((p[:, 0] >= lon0) & (p[:, 0] <= lon1) & (p[:, 1] >= lat0)
                                                        & (p[:, 1] <= lat1)).all():
                pts.extend((float(la), float(lo)) for lo, la in np.vstack([p, (p[:-1] + p[1:]) / 2]))
            ends.append(len(pts))
        if pts:
            idx = countrybounds.bundled()
            if isinstance(idx, countrybounds.Absent):
                revisit.fault(here=True)
                feats.__dict__["_indian_short"] = out
                return out
            else:
                codes = idx.codes_at(pts)
                for i in range(n):
                    a, b = starts[i], ends[i]
                    out[i] = b > a and all(c == "IN" for c in codes[a:b])
    feats.__dict__["_indian"] = out
    return out


def indian_feature(feats, i):
    """Whether feature i lies wholly in India (indian_features)."""
    return bool(indian_features(feats)[i])


def _unmapped_width(feats, i, sp):
    """The width India's codes give feature i (spec sp) where the map gives it none, else None: URBAN_WIDTH in a
    town (one-way: its second column), RURAL_WIDTH outside one (two-way only)."""
    import roads
    if sp.median or sp.mountain or sp.lanes:
        return None
    if sp.urban:
        w = URBAN_WIDTH.get(sp.cls)
        w = None if w is None else w[1] if sp.oneway else w[0]
    else:
        w = None if sp.oneway else RURAL_WIDTH.get(sp.cls)
        if w is not None:
            w += 2.0 * roads.edge_margin(sp)        # (the edge strips lane_layout takes back off: IRC's lanes driven)
    if w is None or roads.mapped_rule_width(feats, i) is not None \
            or roads.mapped_osm_width(feats, i, *roads.OSM_WIDTH_M) is not None:
        return None
    return w


TWIN_CLASSES = ("motorway", "trunk", "primary")
TWIN_GAP_M = (5.0, 45.0)        # the other carriageway's centre line: a median of a lane up to IRC:SP:84's wide ones
TWIN_LANES_MIN = 2


def _travel_lines(feats, idx):
    """{i: (metres (n, 2), travel unit vector (2,)) } of the features idx (their first part): east/north metres about
    the layer's mean latitude, the line's end-to-end direction turned by the spec's dir (-1: driven against it)."""
    import dnp
    import geodesy
    lonlat = feats.lonlat
    if not len(lonlat) or not idx:
        return {}
    frame = geodesy.EnuFrame(float(lonlat[:, 1].mean()), float(lonlat[:, 0].mean()))      # (dmath inside: deterministic)
    out = {}
    for i, sign in idx:
        a = feats.coord_off[feats.ring_off[feats.part_off[i]]]
        b = feats.coord_off[feats.ring_off[feats.part_off[i]] + 1]
        if b - a < 2:
            continue
        e, n_, _ = frame.geodetic_to_enu(lonlat[a:b, 1], lonlat[a:b, 0], np.zeros(b - a))
        xy = np.c_[e, n_]
        d = (xy[-1] - xy[0]) * sign
        n = float(dnp.hypot(d[0], d[1]))
        if n < 20.:
            continue
        out[i] = (xy, d / n)
    return out


def _midpoint(xy):
    """The point at half the length of the line xy (n, 2) (n >= 2, longer than nothing)."""
    import dnp
    seg = xy[1:] - xy[:-1]
    run = [0.0]
    for d in dnp.hypot(seg[:, 0], seg[:, 1]).tolist():       # (summed in order: the same on every machine)
        run.append(run[-1] + d)
    half = run[-1] / 2.0
    k = 0
    while k < len(seg) - 1 and run[k + 1] < half:
        k += 1
    return xy[k] + seg[k] * ((half - run[k]) / max(run[k + 1] - run[k], 1e-9))


def twin_lanes(feats, specs, indian):
    """{i: lanes} for the Indian one-way highway carriageways whose map lane count is one, from the parallel carriageway
    of the same class driven the other way TWIN_GAP_M off (the dual carriageway's twin: lanes:forward on one way of a
    national highway tagged lanes=1 on the other, a common OpenStreetMap slip where the twin is right). Nothing for an
    unmapped count (the kernel's two lanes stand) or where no twin has TWIN_LANES_MIN lanes. Deterministic: the first
    twin in feature order."""
    import dnp
    import roads
    cands = [(i, sp) for i, sp in enumerate(specs)
             if sp is not None and indian[i] and sp.oneway and not sp.link and sp.cls in TWIN_CLASSES
             and sp.kind in roads.BUILT and sp.lanes]
    ones = [(i, sp) for i, sp in cands if int(sp.lanes) == 1]
    if not ones:
        return {}
    lines = _travel_lines(feats, [(i, (sp.dir or 1)) for i, sp in cands])
    out = {}
    for i, sp in ones:
        if i not in lines:
            continue
        xy, u = lines[i]
        mid = _midpoint(xy)
        for j, tw in cands:
            if j == i or tw.cls != sp.cls or int(tw.lanes) < TWIN_LANES_MIN or j not in lines:
                continue
            txy, tu = lines[j]
            if float(dnp.dot(u, tu)) > -0.7:
                continue                        # (not driven the other way: a parallel one-way of the same sense)
            seg = txy[1:] - txy[:-1]
            L2 = np.maximum(dnp.sq(seg).sum(1), 1e-9)
            t = np.clip(((mid - txy[:-1]) * seg).sum(1) / L2, 0., 1.)
            off = txy[:-1] + t[:, None] * seg - mid
            gap = float(np.min(dnp.hypot(off[:, 0], off[:, 1])))
            if TWIN_GAP_M[0] <= gap <= TWIN_GAP_M[1]:
                out[i] = (int(tw.lanes), tw.width)
                break
    return out


def adjust_specs(feats, specs):
    """specs (road_specs' list) with India's rural and town widths and footpaths on the Indian features (module
    docstring), and a dual carriageway's lanes=1 side repaired from its twin (twin_lanes); the list itself when the
    flag is off."""
    import roads
    if not ON or not any(sp is not None for sp in specs):
        return specs
    out = list(specs)
    indian = indian_features(feats)
    for i, (lanes, width) in twin_lanes(feats, out, indian).items():
        out[i] = out[i]._replace(lanes=lanes, width=width)
    for i, sp in enumerate(out):
        if sp is None or not indian[i] or sp.kind not in roads.BUILT or sp.link or roads.is_ring(feats, i):
            continue
        if sp.sides is None and sp.cls in NO_WALK_CLASSES:
            sp = sp._replace(sides=())
        elif sp.walk == roads.SIDEWALK["w"]:          # (the width a spec has when nothing measured it)
            sp = sp._replace(walk=WALK_M)
        w = _unmapped_width(feats, i, sp)
        if w is not None:
            sp = sp._replace(width=w)
        out[i] = sp
    return out


def measured_width(feats, i, sp, m):
    """(carriageway m, footpath m) feature i's spec sp takes from roadwidth's measurement m = (carriageway, footpath)
    of the street between its walls: the wall-to-wall width less WALL_MARGIN_M a side, at most GALI_MAX_M, where an
    Indian minor street (NO_WALK_CLASSES) has no footpath (sides == ()), else m (module docstring). m when the flag is
    off, and on a main street tagged sidewalk=no."""
    if not ON or sp.sides != () or sp.cls not in NO_WALK_CLASSES or not indian_feature(feats, i):
        return m
    row = m[0] + 2.0 * m[1]                 # (roadwidth.split: carriageway + both footpaths = wall to wall)
    return (min(row - 2.0 * WALL_MARGIN_M, GALI_MAX_M), m[1])
