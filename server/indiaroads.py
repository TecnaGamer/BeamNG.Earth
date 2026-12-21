"""India's road profile (BNE_IN_ROADS, on by default; off: the stock rules).

Where the map gives a road no width, lane count or sidewalk tag, Indian roads get what the Indian Roads Congress
codes draw instead of the European and US measurements the general rules fall back to:

- Rural widths (RURAL_WIDTH): IRC:73-1980 "Geometric Design Standards for Rural (Non-Urban) Highways", table 6: a
  two-lane carriageway 7.0 m (national and state highways, major district roads), an intermediate lane 5.5 m
  (other district roads), a single lane 3.75 m (village roads). A mapped width or lane count wins, as in
  franceroads.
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
- Walled streets (measured_width, cap_floor): roadwidth.py measures a street lined by buildings on both sides
  and splits the wall-to-wall width into a carriageway and two WALK_SHARE footpaths; in India a gali or colony road
  without a footpath (sides == ()) is paved wall to wall but for the drain and threshold strip along each wall, so
  its carriageway is the wall-to-wall width less WALL_MARGIN_M a side (IRC:86-2018 has no footpath on an access
  street; the strip is an estimate from the code). roads._wall_capped (the nearer wall's room where only one side is
  built) may take such a street down to a single lane (CAP_FLOOR_M, IRC:86's 3.0-3.5 m access street) instead of
  the two-lane floor other countries keep.
- Footpaths: a raised footpath only along the main streets. Residential, unclassified and living streets and
  service ways the map says nothing about (no OpenStreetMap sidewalk tag) get none: the carriageway meets the
  plots' walls and gates at grade (NO_WALK_CLASSES). Where a footpath is drawn it is WALK_M wide: IRC:103-2022
  "Guidelines for Pedestrian Facilities", the 1.8 m minimum clear width of a residential area's footpath (a
  width measured between the buildings, roadwidth.py, stays).

Markings are markings.STYLES["IN"] (IRC:35-2015) and speed humps calming.TALL["IN"] (IRC:99-2018): both apply by
the anchor's country, not through this module. The flag is read at process start and is in every cache key
(revisit.code_key); VERSION is in the specs' facts key while the flag is on. Scenery estimates from the codes, not
surveyed roads.
"""
import os

import numpy as np

ON = os.environ.get("BNE_IN_ROADS", "on").lower() not in ("off", "0", "false")
VERSION = "in-roads-v3"
# (lat0, lon0, lat1, lon1): India and its waters; the country test (countrybounds) decides inside it
BOX = (6.0, 68.0, 37.5, 97.5)
RURAL_WIDTH = {"trunk": 7.0, "primary": 7.0, "secondary": 7.0, "tertiary": 5.5, "unclassified": 3.75,
               "residential": 3.75}
# (two-way, one-way) m. Two-way residential / unclassified: IRC:86-2018's local street, 5.5 m. The rest an estimate
# from the code: a one-way street one lane and room to pass a parked two-wheeler (4.5 m), a living street (a lane, a
# shared surface) 4.5 m two-way and 4.0 m one-way. Service ways keep the stock 4.0 / 3.5 m (roads.STYLE).
URBAN_WIDTH = {"residential": (5.5, 4.5), "unclassified": (5.5, 4.5), "living_street": (4.5, 4.0)}
WALL_MARGIN_M = 0.5         # m of drain / threshold strip along each wall of a footpath-less walled street
CAP_FLOOR_M = 3.0           # m a footpath-less Indian street keeps at least under roads._wall_capped (one lane)
NO_WALK_CLASSES = frozenset({"residential", "unclassified", "living_street", "service"})
WALK_M = 1.8
DEFAULT_WALK_M = 2.5        # roads.SIDEWALK["w"]: the width a spec has when nothing measured it


def indian_feature(feats, i):
    """Whether feature i lies wholly in India: every vertex and segment midpoint inside BOX and in "IN" by the
    country borders (countrybounds; a road crossing a border or on unknown ground keeps the stock rules)."""
    import countrybounds
    a = feats.coord_off[feats.ring_off[feats.part_off[i]]]
    b = feats.coord_off[feats.ring_off[feats.part_off[i + 1]]]
    ll = np.asarray(feats.lonlat[a:b])
    if len(ll) < 2 or not np.isfinite(ll).all():
        return False
    lat0, lon0, lat1, lon1 = BOX
    if not ((ll[:, 0] >= lon0) & (ll[:, 0] <= lon1) & (ll[:, 1] >= lat0) & (ll[:, 1] <= lat1)).all():
        return False
    pts = np.vstack([ll, (ll[:-1] + ll[1:]) / 2])       # (vertices and segment midpoints)
    codes = countrybounds.bundled().codes_at([(float(lat), float(lon)) for lon, lat in pts])   # (one batched call)
    return all(c == "IN" for c in codes)


def _unmapped_width(feats, i, sp):
    """The width India's codes give feature i (spec sp) where the map gives it none, else None: URBAN_WIDTH in a
    town (one-way: its second column), RURAL_WIDTH outside one (two-way only)."""
    import roads
    if sp.median or getattr(sp, "mountain", False) or sp.lanes:
        return None
    if sp.urban:
        w = URBAN_WIDTH.get(sp.cls)
        w = None if w is None else w[1] if sp.oneway else w[0]
    else:
        w = None if sp.oneway else RURAL_WIDTH.get(sp.cls)
    if w is None or roads.mapped_rule_width(feats, i) is not None \
            or roads.mapped_osm_width(feats, i, *roads.OSM_WIDTH_M) is not None:
        return None
    return w


def adjust_specs(feats, specs):
    """specs (road_specs' list) with India's rural and town widths and footpaths on the Indian features (module
    docstring); the list itself when the flag is off."""
    import roads
    if not ON or not any(sp is not None for sp in specs):
        return specs
    out = list(specs)
    for i, sp in enumerate(out):
        if sp is None or sp.kind not in roads.BUILT or sp.link or roads.is_ring(feats, i) or not indian_feature(feats, i):
            continue
        if sp.sides is None and sp.cls in NO_WALK_CLASSES:
            sp = sp._replace(sides=())
        elif sp.walk == DEFAULT_WALK_M:
            sp = sp._replace(walk=WALK_M)
        w = _unmapped_width(feats, i, sp)
        if w is not None:
            sp = sp._replace(width=w)
        out[i] = sp
    return out


def measured_width(feats, i, sp, m):
    """(carriageway m, footpath m) feature i's spec sp takes from roadwidth's measurement m = (carriageway, footpath)
    of the street between its walls: the wall-to-wall width less WALL_MARGIN_M a side where an Indian street has no
    footpath (sides == ()), else m (module docstring). m when the flag is off."""
    if not ON or sp.sides != () or not indian_feature(feats, i):
        return m
    row = m[0] + 2.0 * m[1]                 # (roadwidth.split: carriageway + both footpaths = wall to wall)
    return (max(m[0], row - 2.0 * WALL_MARGIN_M), m[1])


def cap_floor(feats, i, sp):
    """The least carriageway (m) roads._wall_capped leaves feature i's spec sp, or None for the stock floors: CAP_FLOOR_M
    on an Indian street without a footpath (its nearer wall's room is a one-lane gali's), else None."""
    if not ON or sp.sides != () or sp.lanes or sp.cls not in URBAN_WIDTH or not indian_feature(feats, i):
        return None
    return CAP_FLOOR_M
