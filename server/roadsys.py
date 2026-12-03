"""BNE_ROADSYS: the road surface + bridge rewrite (bridgerewrite/DESIGN.md, approved 2026-11-21), its kernels in Rust
(native/roadsys, through earthfast's roadsys_* functions). This module is thin glue: it reads the map cells a tile's
product declares and hands them over.

  off (the default, or the variable absent): nothing here runs; the server is byte-identical to before.
  shadow (M1): every road geotile the server builds is built again as the new product in one background thread, off
      the delivery path: its read list (earthfast.roadsys_reads, asked again until no cell is missing: a function of
      the map data alone, never of the visit order; M2: its own lane graph only), then the product
      (earthfast.roadsys_build: the lane graph, the profiles from the profile squares round it (M2: square(), each
      from its own window's cells), the planar partition, markings, the tile's canonical bytes, checks and keys). One log line per tile and <cache>/roadsys/shadow-<format>/<frame>/<tile>.json; nothing the
      player sees reads them (revisit.UNKEYED_VALUES: no key holds the switch at off or shadow).

  heights (M2, M3): today's deck builder and grading take the one profile per carriageway, solved per profile square
      (native/roadsys square.rs: a fixed 2 km grid of the region frame; each square from the map cells of its own
      window, the square + 1.1 km, and the ground there alone; the squares blended by a smoothstep partition of
      unity): every whole bridge chain the road tiles' stores solve (roads.BridgeProfiles._chain_solve) takes its
      decks' heights per vertex from the blend on each deck's own map feature (chain_heights; in place of
      deck_profile + _tie_beside, as BNE_ROADSHAPE=profile's P3b), and grading's second stage takes the squares' terrain
      targets over its first (pins_near, grading.PROFILE_PINS through blockworker._profile_pins: by square, no chain
      asked, so a point's target is the same whichever query asks). A deck vertex on no structure of its feature, or a
      square read short: today's heights, the build not kept. Squares are memoised when read complete and kept in the
      revisit cache (kind "rssq", DISK). It changes what is built: a build switch (revisit.keyed_env, UNKEYED_VALUES;
      the plans' format suffix, plancache.plans_format).
      M3: the floors take today's headroom and each structure's own drawn depth (_deck_depth; the deck builder draws
      that depth, chain_heights' "depth"); a chain is brought onto its abutments' approach fills, lifted or dropped,
      a drop held back by the floors the part holds (native/roadsys endmatch.rs); the terrain targets change the plans'
      ground only where a floor digs the road under a structure (pins_near), fading back to the plans' own.

  structures (M3 structures): heights, and the deck ends' hand-over (native/roadsys handover.rs; bridgerewrite/DESIGN.md
      6.2): at every ground end of a deck (a deck part's end no other deck part nor tunnel goes on from, where a ground
      part of a road begins: the map's own topology) the physics ground under the deck's first metres is lowered
      (handover_drop: from 1.5 lattice squares past the end, DROP_M, within the deck's width, never on another ground
      road's surface), by every evaluator of the physics ground (roads.block_arch_raise: the terrain blocks, the skins,
      the content's drawn ground), each point by the ends read from the 3 x 3 map cells round its own cell (a declared
      read: the same ends whoever asks); and the deck's exact variant for each anchor (always made: content parts "ho",
      earthfast road_exact) is rebuilt round those ends on that anchor's lattice (handover_deck: the deck's top meets
      the terrain on the terrain's own quantised nodes, 0 mm; its parts at ground level over the approach cleared; the
      end's mismatch faded out over 6 m). Keyed as heights is (its own value, revisit.keyed_value; plans ".rss").

  surface (M4): structures, and every deck drawn from the road system's own surface faces (native/roadsys deck.rs;
      deck_faces): the planar partition of each road geotile's strokes, built in the geotile's own frame from a
      complete read, its faces on a structure the deck's top (the drawn road and the collider from the same faces),
      their heights today's chain solve's on each map feature's deck (the profile the terrain and the hand-over were
      made for), flat across; the slab under them the slab's share of the structure's drawn depth
      (BridgeProfiles.depth_of: the floors'; its girders and other substructure are M5's kits);
      parapets on the free edges only (an edge no other drivable face shares, never across a deck end or a joint), on a
      PARAPET_W base strip; the markings the partition's own. Today's deck chunks of the features so drawn stay for the
      tile's other users (clearances, signs, sound, furniture) but are drawn by neither the road mesh nor the deck mesh
      ("rs_hide"); no junction pads. A structure the faces cannot take (no deck heights for a knot near the tile, a
      short read) keeps today's deck, recorded (STATS["deck_fallback"]).

  M5 (the user's decisions 2026-11-24, every mode from heights up): the mapped bridge end is the truth (the structure
      and tunnel ranges and the hand-over ends from the map's tags, roads.tag_level_ranges; a deck of the deck builder
      lengthened past them takes the profile there; under surface the deck builder and the grading take the map's
      ranges too, roads.MAPPED_RANGES: a bridge stops at its mapped end, the road goes on onto its graded approach); a
      railway line under a structure holds a floor (rail_clearance), as a road does; a floor is the lower road's clearance (its maxheight sign, else its class's: main roads by
      country, other public roads, service roads and tracks, foot and cycle ways; net.rs clearance_of) + the
      structure's own depth (structure_depth: its design and span), the road under cut up to 5 m where that is gentler
      than lifting (one solve); twin decks one height; surface decks drawn their whole depth until the girder kits.
      Round 4 (surface, earthfast 630): the ground under a deck at most at its soffit less 0.3 m (DESIGN.md G5; native/
      roadsys ceil.rs): every evaluator of the physics ground (ground_cut, through roads.block_arch_raise) caps it by
      the decks the bridge chains publish round its map cell (ceil_of_cell: the 3 x 3 cells, as the hand-over's ends;
      each deck's top heights less its structure's drawn depth), eased in from a free end past the hand-over's metres
      at 1:2, a ground road's or railway's surface and the lattice square round it kept, eased off them at 1:2; the
      hand-over's lattice takes a node so lowered as the deck's (ground_lowering).
      Round 5 (surface 7): each ceiling reads the decks near the points asked (the caller's box, snapped out, + 120 m),
      so only their chains are solved (the whole cell's chains, their approaches' cells planned, cost the corpus' first
      visits x5-20 CPU at four places); ceil.rs counts the ground roads beside a deck within its own need, so a node's
      value is the same whichever box asked.

  BNE_ROADSYS_AREAS (osmareas.py; with shadow or surface): audit: the products read OSM's mapped road areas
      (area:highway=*) of their read's cells and report how their faces meet them (the shadow record's "areas": edge
      distance, IoU, width error, splits; native/roadsys areas.rs); on: the areas are also the carriageway edges' soft
      targets (lane widths, outer shoulders, a shift; the lane rules keep the lanes), for the shadow tiles and M4's
      decks alike; keyed (a BNE_ switch; MapData.versions()["osmareas"]; the pieces' keys hold every area they read).

  BNE_ROADSYS_XSEC=on (with any of the modes above; off by default): the road system's cross-sections (native/roadsys
      xsec.rs): each segment's OSM street tags (railtags.XSEC_ATTR, the lane shards' "xsec" table: parking, cycle lanes,
      bus lanes, shoulders, sidewalks, width:carriageway / est_width, with OSM width and sidewalk) handed to the kernels
      as one text per segment (_xsec_text); every stroke gets strips for parking, cycle lanes and their buffers, its
      lanes from a mapped carriageway width where that is plausible. Keyed as every BNE_ setting is (revisit.keyed_env,
      SWITCH_VERSIONS); the segments' digests (the read lists' keys) hold the texts.

  Both on (BNE_ROADSYS_AREAS=on and BNE_ROADSYS_XSEC=on, earthfast 617): the areas fit acts as a mapped width, setting
      the carriageway's whole width and its edges where an area gives them; the cross-section's strips divide it: the
      lanes take the rest within the fit's bounds, then the outer shoulders down to their least, then the strips are
      squeezed (native/roadsys areas.rs fit_stroke, the knots' strip factor). Where no area applies (no polygon, a
      junction mouth, a fork's window, a structure under surface) the cross-section stands as it does alone. With one
      switch on, each is exactly as alone; with both off, nothing changes.

Frames: every product is built in the ENU frame of its region (the z8 Web-Mercator tile holding the geotile's
centre; ~120-160 km), so a component built for two neighbouring tiles is built in one frame, from one read list.
The frame's identity is in every key."""
import json
import logging
import math
import os
import queue
import threading
import time

import numpy as np
import structures

log = logging.getLogger("earthd.roadsys")

MODE = os.environ.get("BNE_ROADSYS", "off").strip().lower()
SHADOW = MODE == "shadow"
SURFACE = MODE == "surface"             # (M4 surface: structures, and the decks from the road system's own faces)
STRUCTURES = MODE in ("structures", "surface")      # (M3 structures: heights and the deck ends' hand-over, below)
HEIGHTS = MODE in ("heights", "structures", "surface")
FORMAT = 2                  # the shadow records' JSON (their folder name; 2: M2's profiles, whole components read)
HEIGHTS_KERNEL = 694        # earthfast.roadsys_heights_reads / roadsys_heights (694: QP_FORMAT 11, the landing's knot bounds whatever the centre's credit, tq255; 690: QP_FORMAT 10, no dig credited at a deck's landing, tq252 R1; 687: the pins' hand 0 where a low digs; 688: but round a deck end at a tunnel's mouth (square.rs keep, SQ_FORMAT 3), chain_heights' end dig gone; 689: keep_ends after the solve, dig_w = max(kept base, mouth), SQ_FORMAT 4; 685: the crossing floor over the crossed face; 686: QP_FORMAT 9, at matching points; the faces' edges in roadsys_floor_points)
STRUCTURES_KERNEL = 603     # earthfast.RoadsysEnds / roadsys_handover_zone, road_exact's "ho" parts
SURFACE_KERNEL = 694        # earthfast.roadsys_decks (685: decks over the face floors; 686: QP_FORMAT 9; 690: QP_FORMAT 10; 694: QP_FORMAT 11)
# (627, the deck-end skew audit 2026-11-25) BNE_ROADSYS=surface's deck ends cut along the line they cross where the rule
# (native/roadsys skew.rs, roadshape's: a structure of 100 m or less, a crossing 5 degrees or more off square, the US
# bridge inventory's skew first) says so: the hand-over's ends (RoadsysEnds' crossed / nbi) and the deck faces' end rows
SKEW = SURFACE
SKEW_KERNEL = 627
# (630, M5 round 4; 632, round 5: a ground road counted within each deck's own need) BNE_ROADSYS=surface: the ground
# under a deck at most at its soffit less 0.3 m (bridgerewrite/DESIGN.md G5; native/roadsys ceil.rs), every evaluator of
# the physics ground (ground_cut through roads.block_arch_raise)
CEIL = SURFACE
CEIL_KERNEL = 670          # (670: the abutment's seat as the hand-over decides it: roadsys_seat_plan, the zone's zpre and tops)
DECKS_FN = None             # (frame) -> the road bridges' ChainView in frame (blockworker: its bridge chain store), or None
WATER_FN = None             # water_fn(cell key) -> the water Features (set_water_fn: mapdata.MapData), None: none read


def set_water_fn(fn):
    """The process's water layer reader (mapdata.MapData, at its start): the waterways a deck end may cross."""
    global WATER_FN
    WATER_FN = fn
# (629, T1) BNE_ROADSYS_TUNNELS=on with surface: the tunnels from the road system's record (native/roadsys tunnel.rs,
# server/tunnelrec.py): the profile squares make it with their profiles; roads.TunnelProfiles hands it on to every
# consumer (floors, sections, portals, holes), its own solve left to the networks under water (T3)
# (on: 1 / true / yes / on, revisit.switch_on; any other value off with a warning, keyed as the switch unset)
import revisit as _revisit  # noqa: E402
TUNNELS = _revisit.switch_on("BNE_ROADSYS_TUNNELS", log) and SURFACE
TUNNELS_KERNEL = 689        # (659, 654 on its branch: RoadsysSquare.tunnel_lines, roadsys_pins_legacy: legacy per tunnel; 689: both take the keep weight kw)
XSEC = os.environ.get("BNE_ROADSYS_XSEC", "off").strip().lower() == "on"
XSEC_KERNEL = 617           # earthfast.RoadsysSegments(xsec=...), native/roadsys xsec.rs (617: with areas=, fit= in one binary; trunk 616 has no xsec)

FRAME_Z = 8                 # the region frames' Web-Mercator zoom
CUT = (4000.0, 2000.0)       # strokes cut at a joint past every line of this grid (m, offset): net.rs Opts
MAX_ROUNDS = 16             # read-list rounds before a tile's read counts as short (provisional)
MAX_CELLS = 160             # map cells a tile's read may reach (beyond: provisional, recorded)
QUEUE_MAX = 64              # tiles waiting for the shadow thread (beyond: skipped, counted)
DEM_PIXEL_M = 2.0           # the profiles' ground: the DEM zoom of a 2 m pixel (PT3's exporter)


def region(lat, lon):
    """(frame id, WorldFrame) of the region holding (lat, lon)."""
    import geotiles
    import mapcells
    k = mapcells.cell_of(lat, lon, FRAME_Z)
    la, lo = k.center()
    return (FRAME_Z << 48) | (k.x << 24) | k.y, geotiles.WorldFrame(la, lo)


# ------------------------------------------------------------------------------------------ the cells' segments

def road_layer(cell_fn, key):
    """(tq259 r13, Codex r259f P2 I2) THE read of one map cell's road layer: cell_fn(key) as ONE record, never None.
    complete: the layer as read. short: the read faulted (incomplete inputs) or handed a stand-in (_bnge_fallback):
    the layer (a stand-in copy), revisit.fault(here=True). unavailable: cell_fn answered None or raised
    dem.DemUnavailable / netfetch.FetchError: an empty roads layer marked _bnge_fallback and _bnge_unavailable,
    revisit.fault(here=True). None and the two raises give the same answer and the same status, so a memo keyed on its
    scope's completeness never keeps a short or unavailable answer. Any other exception is not data: raised. A complete
    read: the object cell_fn returned (the same bits)."""
    import dem
    import mapgeom
    import netfetch
    import revisit
    with revisit.scope() as reads:
        try:
            feats = cell_fn(key)
        except (dem.DemUnavailable, netfetch.FetchError):
            feats = None
    if feats is None:
        feats = mapgeom.empty("roads")
        feats._bnge_fallback = time.monotonic()
        feats._bnge_unavailable = True
    elif not reads.inputs_complete and "_bnge_fallback" not in getattr(feats, "__dict__", {}):
        import copy
        feats = copy.copy(feats) if hasattr(feats, "__dict__") else mapgeom.empty("roads")
        feats._bnge_fallback = time.monotonic()
    if "_bnge_fallback" in getattr(feats, "__dict__", {}):
        revisit.fault(here=True)
    return feats


def layer_unavailable(feats):
    """road_layer's unavailable record (None or a raised read: an empty stand-in), or None itself."""
    return feats is None or bool(getattr(feats, "__dict__", {}).get("_bnge_unavailable"))


def _road_layer(cell_fn, key, snapshot):
    """Read once per job (road_layer's record, snapshot per key). Keep provenance when a later callback uses the same
    layer: a short or unavailable layer faults again at every use."""
    import revisit
    if key not in snapshot:
        snapshot[key] = road_layer(cell_fn, key)
    feats = snapshot[key]
    if feats is None or "_bnge_fallback" in getattr(feats, "__dict__", {}):
        revisit.fault()
    return feats


class _Cells:
    """Each map cell's lane rows as the v3 lane graph reads them (lanegraph._cell_lane_segments: lane counts, widths,
    turn lanes, placement, regions exactly as the server's), with their bridge / tunnel / level ranges and spec
    widths, as lon / lat columns. Memoised per cell and road revision (a pure function of the cell's layer)."""

    def __init__(self, md=None, cell_fn=None):
        self.md = md
        self._fn = cell_fn
        self.memo = {}
        self.rows = {}
        self.short = {}         # (str(key) -> monotonic time: tables built short (a fault while reading), SHORT_TTL_S)
        self.xext = {}          # (_xsec_extents per cell: a pure function of its table, by the table's stamp)
        self.lock = threading.Lock()

    def cell_fn(self, key):
        if self._fn is not None:
            return self._fn(key)
        return self.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")

    def table(self, key, snapshot=None):
        import lanegraph
        import revisit
        with revisit.scope() as layer:
            feats = _road_layer(self.cell_fn, key, {} if snapshot is None else snapshot)
            if layer_unavailable(feats):
                return None
        stamp = (str(key), getattr(feats, "_road_revision", 0))
        with self.lock:
            got = self.rows.get(str(key))
            if layer.complete and got is not None and got[0] == stamp:
                t0 = self.short.get(str(key))
                if t0 is None:
                    return got[1]
                if time.monotonic() - t0 < SHORT_TTL_S:
                    # (a table built while a read failed: the same table for SHORT_TTL_S, each use faulted so what is
                    # built on it is never kept; then read again)
                    revisit.fault(here=True)
                    return got[1]
        tab = None
        with revisit.scope() as b:
            if len(feats):
                rows, _idx = lanegraph._cell_lane_segments(key, lambda _: feats, self.memo)
                tab = _table(str(key), feats, rows)
        if not layer.complete or (b.inputs_complete and not b.complete):
            return tab  # A stand-in layer can have the same revision as the real one.
        with self.lock:
            if not b.complete and str(key) not in self.short and self.rows.get(str(key), (None,))[0] == stamp:
                return tab
            self.rows[str(key)] = (stamp, tab)
            if b.complete:
                self.short.pop(str(key), None)
            else:
                self.short[str(key)] = time.monotonic()
            while len(self.rows) > 512:
                self.short.pop(next(iter(self.rows)), None)
                self.rows.pop(next(iter(self.rows)))
        return tab


_XSEP = "\x1f"


def _xsec_text(feats, i):
    """(BNE_ROADSYS_XSEC) feature i's cross-section tags as the kernels read them (native/roadsys xsec.rs parse):
    "key=value" pairs sorted by key, joined by U+001F; the lane shards' street tags (railtags.XSEC_ATTR) with OSM's
    width and sidewalk (osmtags) beside them; "" for a road without street tags."""
    import railtags
    col = feats.attrs.get(railtags.XSEC_ATTR)
    t = col[i] if col is not None else None
    if not t:
        return ""
    got = {str(k): str(v) for k, v in t.items()}
    w = feats.attrs.get("osm_width")
    if w is not None and w[i] is not None:
        try:
            v = float(w[i])
            if np.isfinite(v) and v > 0:
                got.setdefault("width", repr(v))
        except (TypeError, ValueError):
            pass
    sw = feats.attrs.get("osm_sidewalk")
    if sw is not None and sw[i] not in (None, ""):
        got.setdefault("sidewalk", str(sw[i]))
    return _XSEP.join(f"{k}={v}".replace(_XSEP, " ") for k, v in sorted(got.items()))


def _ranges(rule, i, vals=False):
    if rule is None:
        return []
    sel = np.nonzero(rule.feature == i)[0]
    return [(float(rule.start[j]), float(rule.end[j]), rule.value[j] if vals else str(rule.value[j])) for j in sel]


# (M5) A railway line's clearance under a structure, rail top to the structure's underside, by country: an electrified
# line its catenary's (US / Canada AREMA 23 ft = 7.0 m, Britain 5.1 m, Germany 5.7 m, France 6.0 m, the Netherlands and
# Switzerland 5.5 m, Japan 5.7 m, elsewhere 6.0 m), any other line its loading gauge's (US / Canada 7.0 m, Britain
# 4.8 m, elsewhere 5.0 m); light rail 5.0 m and metro lines 4.5 m; trams (in the street), funiculars, monorails and
# lines not built (Overture's "unknown") hold no floor.
RAIL_CLASSES = ("standard_gauge", "narrow_gauge", "light_rail", "subway")
RAIL_CLEAR_ELECTRIC = {"US": 7.0, "CA": 7.0, "GB": 5.1, "DE": 5.7, "FR": 6.0, "NL": 5.5, "CH": 5.5, "JP": 5.7}
RAIL_CLEAR_GAUGE = {"US": 7.0, "CA": 7.0, "GB": 4.8}


def rail_clearance(code, cls, electric):
    if cls == "light_rail":
        return 5.0
    if cls == "subway":
        return 4.5
    code = str(code or "").upper()
    if electric:
        return RAIL_CLEAR_ELECTRIC.get(code, 6.0)
    return RAIL_CLEAR_GAUGE.get(code, 5.0)


def _rails(feats):
    """[(fid, lon / lat (n, 2), clearance m)]: the cell's railway lines at ground level (their mapped ground parts,
    roads.tag_level_ranges) that hold a floor (RAIL_CLASSES), each with its clearance (rail_clearance)."""
    import countrybounds
    import roads
    a = feats.attrs
    sub_, cls_ = a.get("subtype"), a.get("class")
    if sub_ is None or cls_ is None:
        return []
    idx = [i for i in range(len(feats)) if str(sub_[i]) == "rail" and str(cls_[i]) in RAIL_CLASSES]
    if not idx:
        return []
    try:
        import catenary
        electric = catenary.electrified([feats])
    except Exception as ex:             # (no contact line known: the loading gauge's)
        log.debug("roadsys rails: electrified: %s: %s", type(ex).__name__, ex)
        electric = {}
    out = []
    for i in idx:
        fid = str(feats.ids[i])
        for ring in roads._parts_by_level_new(feats, i, "ground", rngs=roads.tag_level_ranges(feats, i)):
            ll = np.asarray(ring, np.float64)[:, :2]
            if len(ll) < 2:
                continue
            code = countrybounds.bundled().codes_at([(float(ll[0, 1]), float(ll[0, 0]))])[0]
            out.append((fid, ll, rail_clearance(code, str(cls_[i]), bool(electric.get(fid)))))
    return out


def _table(cell, feats, rows):
    """One cell's segment columns (lon / lat points), PT3's exporter's fields; the structure and tunnel ranges as the
    map tags them (roads.tag_level_ranges, M5), the levels the map's."""
    import countrybounds
    import roads
    ground = roads.road_specs(feats)
    bridges = (roads.bridge_specs(feats) if "_bridge_specs" in feats.__dict__ else
               roads._bridge_specs(feats, ground_fallback=ground))
    by_fid = {}
    for i, fid in enumerate(feats.ids.tolist()):
        by_fid.setdefault(str(fid), []).append(i)
    keys = sorted(rows)
    lls = [np.asarray(rows[k]["ll"], np.float64) for k in keys]
    codes = countrybounds.bundled().codes_at([(ll[0, 1], ll[0, 0]) for ll in lls]) if keys else []
    out = dict(ids=[], texts=[], nums=[], ints=[], ll=[], cons=[], rng=[], cell=cell, xsec=[], rails=_rails(feats))
    for k, ll, code in zip(keys, lls, codes):
        r = rows[k]
        fid = k.split("|", 1)[0]
        idx = None
        x0, y0 = float(ll[0, 0]), float(ll[0, 1])
        for i in by_fid.get(fid, []):
            a = feats.coord_off[feats.ring_off[feats.part_off[i]]]
            # (np.allclose(atol=1e-9, rtol=0) as two float compares: 29,000 calls a place, 1.2 s)
            q = feats.lonlat[a]
            if abs(float(q[0]) - x0) <= 1e-9 and abs(float(q[1]) - y0) <= 1e-9:
                idx = i
                break
        sp = None if idx is None else (ground[idx] or bridges[idx])
        if sp is not None:
            drive, inferred = roads.lane_layout(sp)
            spec = (float(sp.width), float(drive), int(inferred), str(sp.cls), 1 if getattr(sp, "urban", False) else 0)
        else:
            spec = (0.0, 0.0, 0, "", 0)
        out["ids"].append(k)
        out["xsec"].append(_xsec_text(feats, idx) if XSEC and idx is not None else "")
        out["texts"].append((str(code or ""), spec[3], str(r["turn"] or ""), str(r["turn_bw"] or ""), str(r["place"] or "")))
        out["nums"].append((spec[0], spec[1], float(r["kmh"]), float(r["lane_w"])))
        out["ints"].append((spec[2], spec[4], int(r["cls"]), 1 if r["link"] else 0, int(r["dir"]), int(r["lanes"]),
                            int(r["lfw"]), int(r["lbw"]), int(r["region"])))
        out["ll"].append(ll[:, :2])
        out["cons"].append([(str(c), int(v)) for c, v in r["cons"]])
        rg = []
        if idx is not None:
            # (M5, the user 2026-11-24: "the mapped bridge end is the truth": the structure and tunnel ranges as the
            # map tags them, roads.tag_level_ranges, never the deck builder's lengthened or inferred ones; a deck of the
            # deck builder reaching past them takes the profile there, square.rs DECK_PAST_M. Also the cheap read: the
            # deck builder's level ranges were 5.5 s of a place's 6.4 s of cell conversion, Seal Beach)
            depth = 0.0
            for a, b, v in roads.tag_level_ranges(feats, idx):
                if v in ("bridge", "tunnel"):
                    rg.append((float(a), float(b), 0.0 if v == "bridge" else 1.0, 0.0))
                if v == "bridge":
                    depth = max(depth, _deck_depth(ll[:, :2], float(a), float(b)))
            if depth > 0.0:     # (M3: the drawn depth of its decks, the floors' and the deck builder's: _deck_depth)
                rg.append((0.0, 1.0, 3.0, round(depth, 4)))
            for a, b, v in _ranges(feats.rules.get("level"), idx, vals=True):
                rg.append((a, b, 2.0, float(v)))
            # (M5: its height limits, maxheight signs: the clearance a structure keeps over it, net.rs clearance_of)
            for a, b, v in _ranges(feats.rules.get("max_height_m"), idx, vals=True):
                try:
                    h = float(v)
                except (TypeError, ValueError):
                    continue
                if np.isfinite(h) and b - a > 1e-4:
                    rg.append((float(a), float(b), 4.0, h))
        out["rng"].append(rg)
    return out


def _deck_depth(ll, a, b):
    """m of slab and girders the deck builder draws under the bridge range [a, b] (fractions of its length) of a
    segment (lon / lat points), by roads.BridgeProfiles._depth's rule on that part alone: the inventory's main span where
    a record matches, else its geometry's (roads.geom_span), roads.deck_depth of it; 0 with the legacy profile mode
    (the full depth). The floors take it and the deck builder draws it (chain_heights' depth) (M3)."""
    import geotiles
    import roads
    if roads.bridge_profile_mode() != "curve" or len(ll) < 2:
        return 0.0
    fr = geotiles.WorldFrame(float(ll[0, 1]), float(ll[0, 0]))
    e, n, _u = fr.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
    xy = np.column_stack((e, n))
    import dnp
    d = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))]
    if d[-1] <= 0:
        return 0.0
    s0, s1 = a * d[-1], b * d[-1]
    keep = (d > s0) & (d < s1)
    part = np.vstack([[dnp.interp(s0, d, xy[:, 0]), dnp.interp(s0, d, xy[:, 1])], xy[keep],
                      [dnp.interp(s1, d, xy[:, 0]), dnp.interp(s1, d, xy[:, 1])]])
    span, kind = 0.0, None
    try:
        import bridgetypes
        got = bridgetypes.matches(fr, [part])
        if got:
            rec = bridgetypes.record(got[0][1])
            span, kind = float(rec["span"]), int(rec["type"])
    except Exception as ex:
        log.debug("roadsys deck span: %s: %s", type(ex).__name__, ex)
    return structure_depth(span if span > 0 else roads.geom_span([part]), kind)


# (M5, the user 2026-11-24: "some bridges are thicker than others": a floor is the lower road's clearance + THIS
# structure's own depth, drawn so too.) m of structure under the road by the inventory's main-span design (NBI item
# 43B; None: not matched) and the main span: a through truss, through arch, suspension, cable-stayed or movable span
# carries its road on a floor system with the structure overhead; a deck truss stands under its road at about a tenth
# of its span; a deck arch's crown and spandrel deck a thirtieth; girders, slabs and boxes their span / 22 (AASHTO's
# 0.045 L), a short slab thin, a long-span flyover's girders up to 4 m.
DEPTH_FLOOR_SYSTEM_M = 1.2
DEPTH_DECK_TRUSS = (12.0, 2.0, 8.0)     # span / this, within these
DEPTH_DECK_ARCH = (30.0, 1.0, 3.0)
DEPTH_GIRDER = (22.0, 0.6, 4.0)


def structure_depth(span, kind=None):
    import bridgetypes as bt
    span = float(span) if span and np.isfinite(span) else 0.0
    if kind in (bt.NBI_THROUGH_TRUSS, bt.NBI_THROUGH_ARCH, bt.NBI_SUSPENSION, bt.NBI_STAYED, bt.NBI_LIFT,
                bt.NBI_BASCULE, bt.NBI_SWING):
        return DEPTH_FLOOR_SYSTEM_M
    r, lo, hi = (DEPTH_DECK_TRUSS if kind == bt.NBI_DECK_TRUSS else DEPTH_DECK_ARCH if kind == bt.NBI_DECK_ARCH
                 else DEPTH_GIRDER)
    return round(float(min(hi, max(lo, span / r))), 4)


def _areas(md, cells, frame):
    """(areas, fit) for a read of cells in frame: earthfast.RoadsysAreas of their mapped road areas (osmareas.py,
    BNE_ROADSYS_AREAS audit / on) and whether they are the carriageways' targets (on); (None, False) when off or none."""
    import osmareas
    if not osmareas.ON or md is None:
        return None, False
    try:
        a = osmareas.areas_for(md, cells, frame)
    except Exception as ex:         # (no areas rather than no road: the build faults to be made again)
        log.warning("roadsys areas: %s: %s", type(ex).__name__, ex)
        import revisit
        revisit.fault()
        a = None
    return a, osmareas.FIT and a is not None


AREAS_MD_FN = None          # () -> MapData for the decks' areas (blockworker: its process's own), or None


def _segments(tables, frame, style, areas=None, fit=False, row_ids=None):
    """earthfast.RoadsysSegments of the tables' segments in frame (every copy: the kernel keeps one); areas
    (RoadsysAreas) and fit: the mapped road areas round them (_areas)."""
    import fast
    ids, cells, texts, nums, ints, lls, off, xs = [], [], [], [], [], [], [0], []
    con_seg, con_id, con_v, rng_seg, rng = [], [], [], [], []
    for tab in tables:
        if tab is None:
            continue
        for j, k in enumerate(tab["ids"]):
            if row_ids is not None and k not in row_ids:
                continue
            g = len(ids)
            ids.append(k)
            cells.append(tab["cell"])
            texts.append(tab["texts"][j])
            xs.append(tab["xsec"][j] if XSEC and "xsec" in tab else "")
            nums.append(tab["nums"][j])
            ints.append(tab["ints"][j])
            lls.append(tab["ll"][j])
            off.append(off[-1] + len(tab["ll"][j]))
            for c, v in tab["cons"][j]:
                con_seg.append(g)
                con_id.append(c)
                con_v.append(v)
            for x in tab["rng"][j]:
                rng_seg.append(g)
                rng.append(x)
    ll = np.concatenate(lls) if lls else np.zeros((0, 2))
    e, n, _u = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
    pts = np.ascontiguousarray(np.column_stack((e, n)), np.float64)
    kw = {}
    # (M5) the railway lines at ground level round the read (one copy per line and part: the copy with the most points)
    best = {}
    for tab in tables:
        if tab is None:
            continue
        for j, (fid, rl, clear) in enumerate(tab.get("rails") or ()):
            k = (fid, round(float(rl[0, 0]), 7), round(float(rl[0, 1]), 7))
            if k not in best or len(rl) > len(best[k][0]):
                best[k] = (rl, clear)
    if best:
        rails = []
        for k in sorted(best):
            rl, clear = best[k]
            re_, rn_, _ru = frame.geodetic_to_enu(rl[:, 1], rl[:, 0], 0.0)
            rails.append(([(float(x), float(y)) for x, y in zip(re_, rn_)], float(clear)))
        kw["rails"] = rails
    if XSEC:                # (the cross-section model on: every stroke's strips; the texts in the segments' digests)
        fast.require(XSEC_KERNEL, "RoadsysSegments xsec")
        kw["xsec"] = xs
    return fast._ef.RoadsysSegments(
        ids, cells, texts, np.asarray(nums, np.float64).reshape(-1, 4), np.asarray(ints, np.int64).reshape(-1, 9), pts,
        np.asarray(off, np.int64), np.asarray(con_seg, np.int64), con_id, np.asarray(con_v, np.int64),
        np.asarray(rng_seg, np.int64), np.asarray(rng, np.float64).reshape(-1, 4), style, areas=areas, fit=bool(fit), **kw)


def _cells_of_boxes(frame, boxes):
    import mapcells
    out = set()
    for box in boxes:
        out.update(mapcells.cells_for_frame_box(frame, box))
    return out


def _copy_cells(tables, fids):
    """The cells every copy of these segments may lie in (each copy's own extent), as roadshape.SegmentWindow
    discovers them: the kernel chooses among all of them."""
    import mapcells
    want = {f.split("|", 1)[0] for f in fids}     # (a copy's row id ends in its own first point: by segment)
    out = set()
    for tab in tables:
        if tab is None:
            continue
        for k, ll in zip(tab["ids"], tab["ll"]):
            if k.split("|", 1)[0] in want:
                out.update(mapcells.cells_for_coords(ll[:, 1], ll[:, 0]))
    return out


# ----------------------------------------------------------------------------------------------------- a tile

def build_tile(gx, gy, md, dem, cells_cache=None, country=None, dump=None):
    """Geotile (gx, gy)'s shadow product: (record dict, canonical bytes). Reads through md (MapData) and dem (Dem)."""
    import fast
    import geotiles
    import mapcells
    import markings
    fast.require(HEIGHTS_KERNEL, "roadsys_build")
    t0 = time.perf_counter()
    lat, lon = geotiles.centre(gx, gy)
    fid, frame = region(lat, lon)
    quad = np.asarray(geotiles.quad(frame, gx, gy), np.float64)[:, :2]
    box = [float(quad[:, 0].min()), float(quad[:, 1].min()), float(quad[:, 0].max()), float(quad[:, 1].max())]
    st = markings.style(country, lon)
    style = (st.centre, st.left_edge or "", float(st.w), float(st.w_motorway), float(st.edge), float(st.edge_motorway),
             tuple(map(float, st.centre_urban)), tuple(map(float, st.lane_urban)), tuple(map(float, st.lane_motorway)),
             bool(st.double_centre_urban))
    cc = cells_cache or _Cells(md)
    cells = _cells_of_boxes(frame, [[box[0] - 60, box[1] - 60, box[2] + 60, box[3] + 60]])
    rounds, complete, segs, reads_cpu = 0, False, None, 0.0
    t_read = 0.0
    while rounds < MAX_ROUNDS:
        rounds += 1
        tr = time.perf_counter()
        tables = [cc.table(k) for k in sorted(cells, key=str)]
        areas, fit = _areas(md, cells, frame)
        segs = _segments(tables, frame, style, areas, fit)
        t_read += time.perf_counter() - tr
        boxes, fids, counts, cpu = fast._ef.roadsys_reads(segs, box, CUT, True)
        reads_cpu += cpu
        need = _cells_of_boxes(frame, boxes) | _copy_cells(tables, fids)
        missing = need - cells
        if not missing:
            complete = True
            break
        if len(cells | need) > MAX_CELLS:
            cells |= set(sorted(missing, key=str)[:max(0, MAX_CELLS - len(cells))])
            break
        cells |= need
    zoom = None
    try:
        import dem as demmod
        zoom = demmod.zoom_for(lat, DEM_PIXEL_M)
    except Exception:       # (a test's stand-in)
        zoom = 16

    def ground(e, n):
        la, lo, _u = frame.enu_to_geodetic(np.asarray(e, np.float64), np.asarray(n, np.float64))
        return np.asarray(dem.sample(np.asarray(la), np.asarray(lo), zoom), np.float64)

    def ground_ll(la, lo):
        return np.asarray(dem.sample(np.asarray(la, np.float64), np.asarray(lo, np.float64), zoom), np.float64)
    ground_ll.tag = f"dem{zoom}"
    # (M2: the profiles from the profile squares round the tile's read, no vertical component read; their own cells)
    ts = time.perf_counter()
    s0 = dict(STATS)
    rbox = [box[0] - FIELD_REACH_M, box[1] - FIELD_REACH_M, box[2] + FIELD_REACH_M, box[3] + FIELD_REACH_M]
    sqs = _squares_for(fid, frame, rbox, cc, ground_ll)
    if any(q is None for q in sqs):
        raise RuntimeError("a profile square not at hand")
    import hashlib
    fkey = int(hashlib.sha256(repr(sorted((q.info()[2], q.info()[1]) for q in sqs)).encode()).hexdigest()[:15], 16)

    def z_of(pts, tans, feats):
        return fast._ef.roadsys_blend(sqs, np.ascontiguousarray(pts, np.float64), np.ascontiguousarray(tans, np.float64),
                                      list(feats), False)
    t_sq = time.perf_counter() - ts

    tb = time.perf_counter()
    text, data = fast._ef.roadsys_build(segs, [tuple(map(float, q)) for q in quad], (int(gx), int(gy)), fid, ground, CUT,
                                        dump, [list(map(float, b)) for b in boxes], (z_of, fkey))
    rec = json.loads(text)
    kept, copies, parents, sections = segs.counts()
    rec.update(tile=geotiles.key(gx, gy), frame=f"{FRAME_Z}/{(fid >> 24) & 0xffffff}/{fid & 0xffffff}",
               complete=complete, rounds=rounds, cells=len(cells),
               segments={"kept": kept, "copies": copies, "roads_for_sections": parents, "sections_for_road": sections},
               squares={"used": len(sqs), "solved": STATS["squares"] - s0["squares"],
                        "cells": STATS["square_cells"] - s0["square_cells"],
                        "cells_max": STATS["square_cells_max"], "cpu_ms": round(STATS["square_cpu_ms"] - s0["square_cpu_ms"], 1),
                        "wall_ms": round(t_sq * 1e3, 1)},
               wall_ms={"read": round(t_read * 1e3, 1), "reads_cpu": round(reads_cpu * 1e3, 1),
                        "build": round((time.perf_counter() - tb) * 1e3, 1),
                        "total": round((time.perf_counter() - t0) * 1e3, 1)})
    return rec, data


# ----------------------------------------------------------------------------------------- the shadow thread

_q = None
_skipped = 0
_lock = threading.Lock()


def _out_dir(cache_dir, rec):
    return os.path.join(cache_dir, "roadsys", f"shadow-{FORMAT}", rec["frame"].replace("/", "_"))


def _worker(md, dem, cache_dir):
    cc = _Cells(md)
    while True:
        item = _q.get()
        if item is None:
            return
        gx, gy, country = item
        try:
            rec, data = build_tile(gx, gy, md, dem, cc, country)
            d = _out_dir(cache_dir, rec)
            os.makedirs(d, exist_ok=True)
            tmp = os.path.join(d, f".{rec['tile']}.{os.getpid()}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(rec, f, sort_keys=True)
            os.replace(tmp, os.path.join(d, rec["tile"] + ".json"))
            c, p = rec["checks"], rec["profile"]
            log.info("roadsys shadow %s: %.0f ms (read %.0f, kernels %.1f cpu), %d cells in %d rounds%s; overlap %.1f m2, "
                     "holes %d/%d, T %d, folds %d; floors %d/%d; hash %s", rec["tile"], rec["wall_ms"]["total"],
                     rec["wall_ms"]["read"], rec["cpu_ms"]["total"], rec["cells"], rec["rounds"],
                     "" if rec["complete"] else " (short)", c["overlap_m2"], c["hole_uncovered"], c["hole_samples"],
                     c["tjunctions"], c["folded"], p["floors_met"], p["floors"], rec["tile_hash"])
        except Exception as e:         # (shadow only: never in the way of the delivered tile)
            log.warning("roadsys shadow %s_%s failed: %s", gx, gy, e, exc_info=log.isEnabledFor(logging.DEBUG))


def enqueue(gx, gy, md, dem, cache_dir, country=None):
    """BNE_ROADSYS=shadow: geotile (gx, gy) to the shadow thread (started at the first call). Never blocks."""
    global _q, _skipped
    if not SHADOW or md is None or dem is None or cache_dir is None:
        return
    with _lock:
        if _q is None:
            _q = queue.Queue(QUEUE_MAX)
            threading.Thread(target=_worker, args=(md, dem, cache_dir), name="roadsys-shadow", daemon=True).start()
    try:
        _q.put_nowait((int(gx), int(gy), country))
    except queue.Full:
        _skipped += 1
        if _skipped in (1, 10, 100) or _skipped % 1000 == 0:
            log.info("roadsys shadow: %d tiles skipped (queue full)", _skipped)


# ------------------------------------------------------------------------------ M2: profile squares, heights, targets

GROUND = None               # (lat, lon) -> geodetic heights: the profiles' ground (blockworker: the plans' own DEM)
DISK = None                 # (load(name) -> bytes or None, save(name, bytes)): squares kept between processes
DUMP_DIR = os.environ.get("ROADSYS_SQUARE_DUMP") or None   # (tools only: each square's whole input written there)
DISK_FN = None              # () -> DISK or None, asked once a process has its cache (blockworker._square_disk)
STATS = {"chains": 0, "solved": 0, "unmatched": 0, "short": 0, "short_memo": 0, "error": 0, "squares": 0, "square_memo": 0,
         "square_disk": 0, "square_cells": 0, "square_cells_max": 0, "square_read_s": 0.0, "square_kernel_s": 0.0,
         "square_cpu_ms": 0.0, "pins_squares": 0, "obs_runs": 0, "obs_measured": 0, "total_s": 0.0}
SQ_MEMO_MAX = 96            # squares kept per process (by region, square and their cells' road revisions)
PIN_MEMO_MAX = 48
_squares = {}
_short_sq = {}              # (M5) squares read short: (monotonic time, square), SHORT_TTL_S
SHORT_TTL_S = 30.0
_pins = {}
_memo_lock = threading.Lock()
_sq_locks = {}
_cells_of = {}              # (one _Cells per cell function: a store's roads layer reads)
# (markings play no part in the heights: any style)
_STYLE = ("white", "", 0.12, 0.15, 0.15, 0.2, (3.0, 9.0), (3.0, 9.0), (3.0, 9.0), False)
SQUARE_M = 2000.0           # native/roadsys square.rs SQUARE_M
PIN_OUT_M = 250.0           # m (tq259 adversarial pass): square.rs pins keeps a square's stations inside it and the first
                            # one out either side (<= PIN_STEP_M 2.5 m out); one farther out is no station of it: a missing
                            # knot (_square_pins_in), which bounds the squares a line's box enumerates (a finite 1e12 x
                            # asked ~5e8 squares (8 GB) of roadsys_squares_of_box; an infinite one OOM-killed 63231f7cc)
FIELD_REACH_M = 300.0       # m round a shadow tile its knots take the squares' heights (product.rs FIELD_REACH_M)
CLIP_PAD_M = 5.0            # m past a query's reach its targets' lines are kept (pins_near)
DIG_TAPER_GRADE = 0.08     # (690, tq252 R2) a dig pin's wall at most this across (its own taper |dz| / this)
DIG_TAPER_MIN_M = 12.0      # m: never under the plans' own fade (grading.PIN_TAPER_M)
DIG_TAPER_MAX_M = 62.5      # m: prof.rs DIG_MAX (5 m) / DIG_TAPER_GRADE (grading.pin_pad: every query sees these pins)
MISSING_MARK = float("nan")  # (tq259) a missing pin knot's every value (dz, height, fade, share, taper): one canonical NaN


def finite(*a):
    """(tq255 r3, Codex r252r2) True where EVERY operand is finite (numpy broadcast): the one rule for the inputs of a
    pin knot (pins_near, _ramp_pins, roadshape._built). Round 694 masked np.isfinite(dz) alone: today = -inf gives
    z - today = +inf, min(., 0) = 0, a finite dz with h = -inf. A knot that fails it is MISSING (tq259, Codex r252r3):
    its dz, height, fade, share and taper np.nan (MISSING_MARK), and the native field (earthfast pins.rs present)
    takes its two segments out of its member and nothing else: no fill from a neighbour (round 3's fill read a knot the
    query might not have clipped in: the field depended on the box)."""
    ok = np.isfinite(np.asarray(a[0], np.float64))
    for x in a[1:]:
        ok = ok & np.isfinite(np.asarray(x, np.float64))
    return ok


def could_dig(hand, low, w):
    """(tq259, Codex r252r3 / r259 P2) Per knot, its vote for its line's membership in pins_near (a line is a member iff
    some knot votes yes): (1 - hand) low w > 0, the knot's own MEMBERSHIP inputs only (694's rule, the same bits), and a
    knot lacking one of them (non-finite) votes no, whichever it is. Its value inputs (today, z, share, x/y) make it a
    missing knot (its segments out) but never touch its vote: today is read only at the kept knots, so a vote that read
    it would differ by the box (a box without the knot sees its factors' vote). So a knot missing today votes by its
    factors and one missing low cannot: the one distinction left, the price of box independence. Round 1 ("an unknown
    factor never rules out") let a missing knot ADD a member (Codex: -4.999 vs -2.967 m); P3b's rule is the same
    (roadshape._built: a missing station adds no movement)."""
    hand, low, w = (np.asarray(v, np.float64) for v in (hand, low, w))
    with np.errstate(invalid="ignore", over="ignore"):
        prod = (1.0 - hand) * low * w > 0.0
    return finite(hand, low, w) & prod


def half_ok(half):
    """(tq259, Codex r259 P2) A line's half width places segments: finite and >= 0 (profile_pin_field raises for any
    other: configuration). The one rule for every producer (pins_near, _ramp_pins, roadshape._built, embankfield): a line
    failing it is no line (every knot missing), where P3b made NaN 15 m and a negative one aborted the native call."""
    try:
        h = float(half)
    except (TypeError, ValueError):
        return False
    return math.isfinite(h) and h >= 0.0


def knots(ok, *cols):
    """(tq259, Codex r259 P2) The one packer of pin knot values: cols [(values (n,), decimals or None: as they are)] rounded FIRST, then a
    knot is present iff ok and every rounded value finite (rounding a finite 1e308 to 4 decimals overflows to inf: it
    was packed as a height inf with a live dz and fade), then MISSING_MARK in every value of a missing knot. Returns
    (ok, [values]). Finite inputs: the same bits (np.round elementwise, the mask all true)."""
    ok = np.asarray(ok, bool)
    with np.errstate(invalid="ignore", over="ignore"):
        got = [np.asarray(v, np.float64) if d is None else np.round(np.asarray(v, np.float64), d) for v, d in cols]
    for v in got:
        ok = ok & np.isfinite(v)
    return ok, [np.where(ok, v, MISSING_MARK) for v in got]


def station_reads(read, cols, offs):
    """(tq259 r259d, Codex P2 1) THE rule for every read of pin stations' heights (pins_near's today at square lines'
    kept stations, _ramp_pins' today along the kept ramps, roadshape._station_ground's ground under P3b's approaches):
    read(*cols) once (cols: arrays of one length n, sliced together; offs: the runs' offsets 0 .. n, one run per line,
    ramp or approach). A read that is not at hand (dem.DemUnavailable, netfetch.FetchError) takes out only the stations
    it fails at: revisit.fault(here=True) (the build not kept, asked again), read again per run, then per station in a
    run that fails, a failing station NaN (a missing knot: its two segments out, its vote by its own membership inputs
    kept). Round 4 recovered so at P3b alone: one failing station in the square or ramp batch raised to
    blockworker._profile_pins, which dropped every pin of the query (an unrelated -5 m cut became 0 m). Any other
    exception is not data: raised. Every read at hand: the one call, the same bits (the providers are per point).
    (tq259 r13, Codex r259f P2 I2) A read that returns a non-finite height (NaN / inf) is the same record as one that
    raised there: the value stays as read (knots(): a non-finite knot is missing, as the raise's NaN) and
    revisit.fault(here=True), so the build is short (never kept) either way."""
    import dem
    import netfetch
    import revisit
    miss = (dem.DemUnavailable, netfetch.FetchError)
    n = int(offs[-1])
    try:
        got = np.asarray(read(*cols), np.float64).reshape(n)
    except miss:
        got = None
    if got is not None:
        if not np.isfinite(got).all():
            revisit.fault(here=True)        # (r13 I2: a non-finite station is the raised station's record)
        return got
    revisit.fault(here=True)
    out = np.full(n, np.nan)
    for a, b in zip(offs[:-1], offs[1:]):
        a, b = int(a), int(b)
        if b <= a:
            continue
        try:
            out[a:b] = np.asarray(read(*(np.ascontiguousarray(c[a:b]) for c in cols)), np.float64).reshape(b - a)
            continue
        except miss:
            pass
        for k in range(a, b):
            try:
                out[k] = np.asarray(read(*(np.ascontiguousarray(c[k:k + 1]) for c in cols)), np.float64).reshape(1)[0]
            except miss:
                pass
    return out


def lon_in(lo, h0, h1):
    """(tq259 r259c, Codex P2 3) Per value, longitude lo (degrees) within [h0, h1] as it is or shifted a turn either way
    (+-360): a query box grown past +-180 (h0 < -180 or h1 > 180) meets the knots across the antimeridian, which the
    region lookup and the cells already wrap (round 4 compared raw longitude: a square line 3.42 m across +-180 from a
    point was clipped out, the point unpinned, until the query asked a point on the line too: -5 m). Away from +-180
    (every operand within it, the box not touching it) the shifted compares are false: the raw compare's bits."""
    lo = np.asarray(lo, np.float64)
    with np.errstate(invalid="ignore"):
        return (((lo >= h0) & (lo <= h1)) | ((lo + 360.0 >= h0) & (lo + 360.0 <= h1))
                | ((lo - 360.0 >= h0) & (lo - 360.0 <= h1)))


def lon_overlap(a, b, h0, h1):
    """(tq259 r259c) The longitude range [a, b] meets [h0, h1] as it is or shifted a turn either way (lon_in's rule):
    not outside at every shift (a NaN bound is never outside, as the raw compares had it)."""
    return not all(a + s > h1 or b + s < h0 for s in (0.0, 360.0, -360.0))


def finite_box(la, lo):
    """(tq259) (min lat, max lat, min lon, max lon) over a pin line's knots with finite coordinates (a missing knot's
    lat/lon may be MISSING_MARK: np.max would be NaN and every comparison false), None when none is finite."""
    la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
    m = np.isfinite(la) & np.isfinite(lo)
    if not m.any():
        return None
    import mapcells
    w, e = mapcells.lon_span(lo[m])     # (tq259 r13 own pass: a line across +-180 is its arc, not the world; off: raw)
    return float(la[m].min()), float(la[m].max()), w, e


def dig_taper(dz):
    """(690, tq252 R2) a dig pin's own taper per knot (earthfast.profile_pin_field qtaper): |dz| / DIG_TAPER_GRADE
    clamped to DIG_TAPER_MIN_M .. DIG_TAPER_MAX_M, rounded as the pins are (one IEEE division per knot). The fade's
    smoothstep peaks at 1.5x the mean slope: walls at most 12 %, under the plans' 12 m fade's 0.125 * |dz| per metre."""
    return np.round(np.clip(np.abs(np.asarray(dz, np.float64)) / DIG_TAPER_GRADE, DIG_TAPER_MIN_M, DIG_TAPER_MAX_M), 4)


LEGACY_REACH_M = 250.0      # (636, T1) m along its stroke a line's nearest tunnel decides its legacy weights (pins_near:
                            # past HAND_MAX_M and TUNNEL_FADE_M, the reach of a mouth's dig and of the old fade)


def clear_memory():
    """This process's road system memos let go (budget.register_shed): the cells' tables, the ceilings, the deck ends,
    the profile squares (read again from DISK) and their pins. None was dropped by a shed before: a Baltimore road
    process held ~230 MB of them after 80 geotiles (the ceilings 146 MB, the tables 47, the ends 25; 2026-11-26)."""
    with _memo_lock:
        _cells_of.clear()
        _squares.clear()
        _short_sq.clear()
        _pins.clear()
    with _ends_lock:
        _ceil_memo.clear()
        _ends_memo.clear()


def _reads_of(cell_fn):
    """(key, what it holds) of what cell_fn reads: the same lambda made again (each road tile, block and skin makes its
    own `lambda key: md.cell(...)`) is the same code over the same globals and closed-over values, so it reads the same
    store and shares its tables: before, each tile's new lambda had a _Cells of its own and converted every map cell
    of its reads again (roadsys._table: 27 cells a road geotile, 2.7 s of its ~6 s under BNE_ROADSYS=surface,
    Baltimore 2026-11-26). The values it closes over are held with the key (no id taken again by another object)."""
    code = getattr(cell_fn, "__code__", None)
    if code is None:
        return ("id", id(cell_fn)), (cell_fn,)
    held = tuple(c.cell_contents for c in (cell_fn.__closure__ or ()))
    return ("fn", code, id(cell_fn.__globals__), tuple(id(v) for v in held),
            id(cell_fn.__defaults__) if cell_fn.__defaults__ else None), (cell_fn.__globals__, cell_fn.__defaults__) + held


def _cells_for(cell_fn):
    if isinstance(cell_fn, _Cells):         # (the shadow thread's own tables)
        return cell_fn
    key, held = _reads_of(cell_fn)
    with _memo_lock:
        got = _cells_of.get(key)
        if got is None:
            got = _cells_of[key] = (held, _Cells(cell_fn=cell_fn))
            while len(_cells_of) > 8:
                _cells_of.pop(next(iter(_cells_of)))
        return got[1]


def _obs(frame):
    """The measured deck heights the deck builder reads (roads.BridgeProfiles._observed: roadz.PROVIDER's lidar, BD
    TOPO, NVDB) as the profile squares' obs callback, or None without a provider."""
    import roadz
    prov = roadz.PROVIDER
    if prov is None or not getattr(prov, "enabled", False):
        return None

    def obs(runs):
        out = []
        for pts, half, level in runs:
            z = None
            try:
                z = prov.observed(frame, np.asarray(pts, np.float64), float(half), max(1, int(round(level))), "")
            except Exception as e:          # (the inference rather than no deck, as the deck builder does)
                log.debug("roadsys observed: %s: %s", type(e).__name__, e)
            out.append(np.full(len(pts), np.nan) if z is None else np.asarray(z, np.float64).reshape(-1))
            with _memo_lock:
                STATS["obs_runs"] += 1
                STATS["obs_measured"] += int(z is not None and np.isfinite(out[-1]).any())
        return out
    return obs


def _g(ground_ll, frame):
    def ground(e, n):
        la, lo, _ = frame.enu_to_geodetic(np.asarray(e, np.float64), np.asarray(n, np.float64), 0.0)
        return np.asarray(ground_ll(np.asarray(la, np.float64), np.asarray(lo, np.float64)), np.float64)
    return ground


def square(fid, frame, sq, cell_fn, ground_ll=None):
    """Square sq of region fid (frame): earthfast.RoadsysSquare, solved from the map cells covering its window (every
    one read through cell_fn: a short read faults the caller's revisit scope), memoised per process by those cells'
    road revisions, kept on disk (DISK) when read complete; None when its ground could not be read (the caller's
    scope faulted: what it builds without the square is not kept)."""
    import fast
    import revisit
    fast.require(HEIGHTS_KERNEL, "roadsys_square")
    sq = (int(sq[0]), int(sq[1]))
    cc = _cells_for(cell_fn)
    tr = time.perf_counter()
    win = fast._ef.roadsys_square_window(sq)
    cells = sorted(_cells_of_boxes(frame, [win]), key=str)
    with revisit.scope() as b:
        tables = [cc.table(k) for k in cells]
    if not b.complete:
        revisit.fault(here=True)        # (the caller's scope too: what is made from this square is not kept)
    stamps = tuple(cc.rows.get(str(k), (None,))[0] for k in cells)
    gfn = ground_ll or GROUND
    mk = (fid, sq, stamps, getattr(gfn, "tag", getattr(gfn, "__name__", ""))) + (("tun1",) if TUNNELS else ())
    with _memo_lock:
        got = _squares.get(mk)
        lk = _sq_locks.setdefault((fid, sq), threading.Lock())
        short = _short_sq.get(mk)
    if got is not None:
        with _memo_lock:
            STATS["square_memo"] += 1
        return got
    if short is not None and time.monotonic() - short[0] < SHORT_TTL_S:
        # (M5: a square read short is the same square while its cells' revisions are: kept a short while for this
        # process's other askers (each of them faulted, never kept), not solved again on every grading query: 628 short
        # solves over 36 corpus places)
        revisit.fault(here=True)
        with _memo_lock:
            STATS["short_memo"] += 1
        return short[1]
    with lk:                            # (one solve per square at a time: a second asker waits for the first's)
        with _memo_lock:
            got = _squares.get(mk)
        if got is not None:
            return got
        name = None
        disk = DISK
        if disk is None and DISK_FN is not None:
            disk = DISK_FN()
        if disk is not None and b.complete:
            import hashlib
            name = "sq%d.%d_%d_%d_%s" % (FORMAT, int(getattr(fast._ef, "VERSION", 0)), sq[0], sq[1],
                                          hashlib.sha256(repr((fid, stamps, mk[3]) if not TUNNELS else (fid, stamps, mk[3:])).encode()).hexdigest()[:24])
            try:
                data = disk[0](name)
                if data is not None:
                    got = fast._ef.RoadsysSquare.from_bytes(data)
                    with _memo_lock:
                        STATS["square_disk"] += 1
            except Exception as e:      # (a bad file: solved again)
                log.debug("roadsys square %s: %s", name, e)
                got = None
        t_read = time.perf_counter() - tr
        if got is None:
            segs = _segments(tables, frame, _STYLE)
            tk = time.perf_counter()
            dump = None
            if DUMP_DIR:
                os.makedirs(DUMP_DIR, exist_ok=True)
                dump = os.path.join(DUMP_DIR, "%d_%d.rssq" % sq)
            try:
                with revisit.scope() as sb:     # (what it reads: its ground, the measured decks)
                    if TUNNELS:     # (T1: with the tunnel record; its bytes and key apart, mk and the disk name too)
                        fast.require(TUNNELS_KERNEL, "roadsys_tunnel_kinds")
                        got = fast._ef.roadsys_square(segs, sq, _g(gfn, frame), CUT, dump, _obs(frame), True)
                    else:
                        got = fast._ef.roadsys_square(segs, sq, _g(gfn, frame), CUT, dump, _obs(frame))
            except Exception as e:      # (its ground not at hand, a DEM tile missing: no square, the asker not kept)
                revisit.fault(here=True)
                with _memo_lock:
                    STATS["short"] += 1
                log.debug("roadsys square %s %s: %s: %s", fid, sq, type(e).__name__, e)
                return None
            if not (b.complete and sb.complete):
                # (read short: used by its askers alone, which are not kept; never memoised as complete nor kept on disk,
                # so no later build takes it as complete; SHORT_TTL_S in this process: _short_sq)
                revisit.fault(here=True)
                with _memo_lock:
                    STATS["short"] += 1
                    _short_sq[mk] = (time.monotonic(), got)
                    while len(_short_sq) > SQ_MEMO_MAX:
                        _short_sq.pop(next(iter(_short_sq)))
                return got
            rec = json.loads(got.info()[0])
            with _memo_lock:
                STATS["squares"] += 1
                STATS["square_cells"] += len(cells)
                STATS["square_cells_max"] = max(STATS["square_cells_max"], len(cells))
                STATS["square_read_s"] += t_read
                STATS["square_kernel_s"] += time.perf_counter() - tk
                inf = got.info()
                STATS["square_cpu_ms"] += (json.loads(inf[3]) if len(inf) > 3 and inf[3] else
                                           json.loads(inf[0]).get("cpu_ms", {})).get("total", 0.0)
            log.debug("roadsys square %s %s: %d cells, read %.2f s: %s", fid, sq, len(cells), t_read, got.info()[0])
            if name is not None:
                try:
                    disk[1](name, got.to_bytes())
                except Exception as e:
                    log.debug("roadsys square %s: not kept: %s", name, e)
        with _memo_lock:
            _squares[mk] = got
            while len(_squares) > SQ_MEMO_MAX:
                _squares.pop(next(iter(_squares)))
        return got


def _squares_for(fid, frame, box, cell_fn, ground_ll):
    import fast
    return [square(fid, frame, sq, cell_fn, ground_ll) for sq in fast._ef.roadsys_squares_of_box(list(map(float, box)))]


def _tangents(xy):
    n = len(xy)
    a = xy[np.maximum(np.arange(n) - 1, 0)]
    b = xy[np.minimum(np.arange(n) + 1, n - 1)]
    d = b - a
    ln = np.sqrt(d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1])
    out = np.zeros_like(d)
    ok = ln > 1e-9
    out[ok] = d[ok] / ln[ok, None]
    return np.ascontiguousarray(out, np.float64)


def feature(fid):
    """A map feature's id as the deck builder and the lane graph share it (a lane section's suffix left off)."""
    return str(fid).split("|", 1)[0].split("~lanes", 1)[0]


HOLD_M = 3.0                # m a floor's point may lie off a deck part's line to hold it (chain_heights)


def _stations_near(line, pts, reach):
    """Arc stations along line (n, 2) of the points within reach of it (their feet), sorted."""
    if not pts or len(line) < 2:
        return []
    a, b = line[:-1], line[1:]
    ab = b - a
    l2 = ab[:, 0] * ab[:, 0] + ab[:, 1] * ab[:, 1]
    seg = np.sqrt(l2)
    s0 = np.r_[0.0, np.cumsum(seg)][:-1]
    out = []
    for x, y in pts:
        t = np.where(l2 > 1e-12, ((x - a[:, 0]) * ab[:, 0] + (y - a[:, 1]) * ab[:, 1]) / np.where(l2 > 1e-12, l2, 1.0), 0.0)
        t = np.clip(t, 0.0, 1.0)
        fx, fy = a[:, 0] + t * ab[:, 0] - x, a[:, 1] + t * ab[:, 1] - y
        d = np.sqrt(fx * fx + fy * fy)
        j = int(np.argmin(d))
        if float(d[j]) <= reach:
            out.append(float(s0[j] + t[j] * seg[j]))
    return sorted(out)


END_PAST_M = 0.5            # m past a deck's free end its approach's ground is read (chain_heights' lift)
DECK_HALF_MIN_M = 2.0       # m: a deck part's half width at least, for the ends on another deck (_ends_on_decks)
# (M5 round 8, BNE_ROADSYS=surface 12, earthfast 643; road shape first) A short chain keeps its profile's deck end where
# the plans' ground past it lies in a hollow of the elevation, and its approach is ramped to the deck instead (native/
# roadsys endmatch.rs kept_ends / approach_run / ramp_dz; pins_near's ramps). The profile squares solve each deck within
# its class's grades; endmatch then lifted or dropped every free end onto the plans' first stage, and over a surface
# model's filtered embankment (0bff: a 7-9 m trench at the bridge's north end) or a scree cone over a covered section
# (Stelvio's SS38) a 32 m deck climbed 18-20 % and a 33 m one fell 45 %. Kept: a free end alone at its node of a chain
# KEEP_SHORT_M long at most, its ground more than KEEP_DZ_M off, with room on its approach (to the first junction or
# structure, RAMP_MAX_M + RAMP_CLEAR_M read at most) for a ramp of |dz| / its class grade (RAMP_MIN_M at least) and
# RAMP_CLEAR_M more: the ramp ends that far short of a junction, so the roads there (and their own pins) keep theirs.
KEEP_ON = SURFACE
KEPT_KERNEL = 649
PIN_READS_KERNEL = 694      # earthfast.roadsys_blend_squares (tq259 r259d): renumbered with grading.PIN_TAPER_KERNEL at the merge (697)
# (the roads built to a design grade, not their links: a track's or a path's profile follows its ground, and a 12 m
# track deck kept at its profile over a gully stood 15 m off it, Stelvio; a motorway link's kept end at Vancouver's
# interchange left its 4 m end 0.1 m off the ramped ground at its corners: lips over 20 mm 156 -> 176)
KEEP_CLASSES = ("motorway", "trunk", "primary", "secondary", "tertiary")
KEEP_SHORT_M = 60.0
KEEP_DZ_M = 0.75
RAMP_MIN_M = 20.0
RAMP_CLEAR_M = 20.0         # (the pin field's reach past a road's half width: grading.PIN_TAPER_M + a lane)
RAMP_MAX_M = 100.0         # (with RAMP_CLEAR_M: the decks the ramps are read from lie within the ceiling's own read, so
                            # its solves serve them: at 150 m they asked chains no one else did, Springfield +53 % CPU)
RAMP_STEP_M = 2.0
RAMP_RIDE_A = 0.2 * 9.81    # m/s^2: a ramp's curve at its road's design speed (_class_speed) takes at most this (0.3 g: 0bff
                            # one sample over 0.5 g at 70 mph more than dev)


def _class_speed(spec):
    """m/s: a ramp's design speed by its road's class (70 mph a motorway, 60 a trunk, 50 a primary, 40 a secondary or
    tertiary, 30 the rest and links)."""
    cls = getattr(spec, "cls", None)
    if bool(getattr(spec, "link", False)):
        return 13.4
    return {"motorway": 31.3, "trunk": 26.8, "primary": 22.4, "secondary": 17.9, "tertiary": 17.9}.get(cls, 13.4)


def _class_grade(spec):
    """The class grade limit the profile squares hold a stroke to (native/roadsys prof.rs grade_limit)."""
    cls = getattr(spec, "cls", None)
    link = bool(getattr(spec, "link", False))
    if link:
        return 0.07
    return 0.05 if cls == "motorway" else 0.06 if cls == "trunk" else 0.10


_run_memo = {}


def _node_id(s):
    import hashlib
    return int.from_bytes(hashlib.blake2b(str(s).encode(), digest_size=8).digest(), "little")


def _run_lines(cell_fn, home, frame):
    """approach_run's neighbourhood of map cell home: (lines [(points (n, 2) in frame, [(arc m, connector id)], [arc m
    of each tagged structure or tunnel range's ends])], {feature: line index}) of every road line in the 3 x 3 cells
    round it (each feature once: home's copy first, then the cells as str() sorts them; single-part lines only).
    Memoised per frame and cell only when complete (tq259 r12, Codex r259e P2 2, I2: a read that faulted, or a cell's
    stand-in layer (_bnge_fallback), is answered this once, revisit.fault(here=True), and read again by the next call:
    never cached as a complete result). r13 (Codex r259f I2): every cell through road_layer: a None or raised cell is
    its empty unavailable record (the same answer and status as a stand-in empty layer), no longer None / a raise."""
    import dnp
    import mapcells
    import roads
    import revisit
    mk = (_frame_key(frame), str(home))
    with _memo_lock:
        got = _run_memo.get(mk)
    if got is not None:
        return got
    n = 1 << home.z
    keys = [mapcells.CellKey(home.z, (home.x + dx) % n, home.y + dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
            if 0 <= home.y + dy < n]
    keys = [home] + sorted((k for k in keys if str(k) != str(home)), key=str)
    with revisit.scope() as rd:
        feats_of = [road_layer(cell_fn, k) for k in keys]     # (r13 I2: None / a raise / a stand-in: one record)
    stand = any("_bnge_fallback" in getattr(f, "__dict__", {}) for f in feats_of)
    if stand:
        revisit.fault(here=True)
    lines, index = [], {}
    for feats in feats_of:
        if not len(feats):
            continue
        table = feats.rules.get("connectors")
        rngs = None
        for i in range(len(feats)):
            fid = feature(str(feats.ids[i]))
            if fid in index or int(feats.part_off[i + 1] - feats.part_off[i]) != 1:
                continue
            ring = feats.parts(i)[0]
            if len(ring) != 1 or len(ring[0]) < 2:
                continue
            ll = np.asarray(ring[0], np.float64)
            e, nn, _u = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
            xy = np.ascontiguousarray(np.column_stack((np.asarray(e, np.float64), np.asarray(nn, np.float64))))
            seg = dnp.hypot(*np.diff(xy, axis=0).T)
            L = float(np.sum(seg))
            if not L > 0.0:
                continue
            nodes = []
            if table is not None:
                for r in table.rows(i):
                    nodes.append((float(table.start[r]) * L, _node_id(table.value[r])))
            stops = sorted({float(u) * L for u0, u1, _kind in roads.tag_level_ranges(feats, i) for u in (u0, u1)})
            index[fid] = len(lines)
            lines.append((xy, sorted(nodes), stops))
    got = (lines, index)
    if rd.complete and not stand:
        with _memo_lock:
            if len(_run_memo) > 64:
                _run_memo.clear()
            _run_memo[mk] = got
    return got


def _approach_of(cell_fn, frame, fid, end_xy, past_xy):
    """(m free, points (k, 2) in frame) of the approach of a deck end at end_xy read at past_xy (approach_run on the
    deck's own map feature, from past_xy's projection, walking away from the deck), or None."""
    import dnp
    import fast
    import mapcells
    la, lo, _u = frame.enu_to_geodetic(np.array([float(past_xy[0])]), np.array([float(past_xy[1])]), 0.0)
    home = mapcells.cell_of(float(np.asarray(la)[0]), float(np.asarray(lo)[0]))
    got = _run_lines(cell_fn, home, frame)
    if got is None:
        return None
    lines, index = got
    li = index.get(feature(fid))
    if li is None:
        return None
    xy = lines[li][0]
    s_past, s_end = _arc_of(xy, past_xy), _arc_of(xy, end_xy)
    if abs(s_past - s_end) < 1e-6:
        # (the deck ends at its line's end: the walk starts there, outward, onto the line going on past it)
        L = float(np.sum(dnp.hypot(*np.diff(xy, axis=0).T)))
        if s_end <= 0.05:
            return fast._ef.roadsys_approach_run(lines, li, 0.0, False, RAMP_MAX_M + RAMP_CLEAR_M)
        if s_end >= L - 0.05:
            return fast._ef.roadsys_approach_run(lines, li, L, True, RAMP_MAX_M + RAMP_CLEAR_M)
        return None
    return fast._ef.roadsys_approach_run(lines, li, s_past, s_past > s_end, RAMP_MAX_M + RAMP_CLEAR_M)


def _arc_of(xy, p):
    """Arc m along polyline xy (k, 2) of the point nearest p (the first segment of equals)."""
    import dnp
    a, ab = xy[:-1], np.diff(xy, axis=0)
    L = dnp.hypot(ab[:, 0], ab[:, 1])
    t = np.clip(((p[0] - a[:, 0]) * ab[:, 0] + (p[1] - a[:, 1]) * ab[:, 1]) / np.maximum(L * L, 1e-12), 0.0, 1.0)
    d = dnp.hypot(a[:, 0] + t * ab[:, 0] - p[0], a[:, 1] + t * ab[:, 1] - p[1])
    k = int(np.argmin(d))
    return float(np.r_[0.0, np.cumsum(L)][k] + t[k] * L[k])


def _keep_ends(store, sf, ks, parts_in, plist, ep, gu):
    """chain_heights' kept ends (KEEP_*): (the ends' ground with each kept end's set to NaN, so endmatch leaves it at the
    profile's height; {part key: [(end 0 / 1, its approach's ramp line [(lat, lon)] from its read point, the line's arc
    m, the deck end's height less the ground there, ramp m, the deck's half width)]}). Only a chain KEEP_SHORT_M long at most reads its
    ends' approaches (_approach_of); the rule itself is native/roadsys endmatch.rs kept_ends."""
    import dnp
    import fast
    kept = {}
    total = sum(float(np.sum(dnp.hypot(*np.diff(xy, axis=0).T))) for xy, _z in plist)
    if not total <= KEEP_SHORT_M:
        return gu, kept
    zend = np.array([v for _xy, z in plist for v in (float(z[0]), float(z[-1]))], np.float64)
    runs, appr = [], {}
    for i, k in enumerate(ks):
        r = [float("nan"), float("nan")]
        if getattr(parts_in[k][0], "cls", None) not in KEEP_CLASSES or bool(getattr(parts_in[k][0], "link", False)):
            runs.append((r[0], r[1]))
            continue
        for e in (0, 1):
            g = float(gu[2 * i + e])
            if np.isfinite(g) and abs(g - zend[2 * i + e]) > KEEP_DZ_M:
                xy = plist[i][0]
                got = _approach_of(store.cell_fn, sf, k[0] if isinstance(k, tuple) else k, xy[0] if e == 0 else xy[-1],
                                   ep[2 * i + e])
                if got is not None:
                    r[e] = float(got[0])
                    appr[(i, e)] = np.asarray(got[1], np.float64)
        runs.append((r[0], r[1]))
    if not appr:
        return gu, kept
    fast.require(KEPT_KERNEL, "roadsys_kept_ends")
    ramps = fast._ef.roadsys_kept_ends(plist, [(float(gu[2 * i]), float(gu[2 * i + 1])) for i in range(len(ks))], runs,
                                       [_class_grade(parts_in[k][0]) for k in ks],
                                       [_class_speed(parts_in[k][0]) for k in ks],
                                       (KEEP_SHORT_M, KEEP_DZ_M, RAMP_MIN_M, RAMP_CLEAR_M, RAMP_RIDE_A))
    gu = np.array(gu, np.float64, copy=True)
    for i, k in enumerate(ks):
        for e in (0, 1):
            ramp, lift = float(ramps[i][2 * e]), float(ramps[i][2 * e + 1])
            if not finite(ramp, lift) or (i, e) not in appr:      # (tq255 r3: the lift too, it sets the end's height)
                continue
            pts = appr[(i, e)]
            arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(pts, axis=0).T))]
            cut = arc <= ramp + RAMP_STEP_M + 1e-9
            pts, arc = pts[cut], np.ascontiguousarray(arc[cut])
            if len(pts) < 2:
                continue
            la, lo, _u = sf.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            ll = np.ascontiguousarray(np.column_stack((np.asarray(la, np.float64), np.asarray(lo, np.float64))))
            # (the end brought by the lift alone, endmatch's ground there its height so moved; the ramp the rest)
            to = round(float(zend[2 * i + e]) + lift, 4)
            kept.setdefault(k, []).append((e, ll, arc, round(to - float(gu[2 * i + e]), 4), ramp,
                                           _half_width(parts_in[k])))
            gu[2 * i + e] = to
    with _memo_lock:
        STATS["kept_ends"] = STATS.get("kept_ends", 0) + sum(len(v) for v in kept.values())
    return gu, kept


def _half_width(part):
    """A published deck part's half width (its spec's width; DECK_HALF_MIN_M at least)."""
    try:
        w = float(getattr(part[0], "width", 0.0) or 0.0)
    except (TypeError, ValueError, IndexError):
        w = 0.0
    return max(DECK_HALF_MIN_M, 0.5 * w)


def _ends_on_decks(pts, owner, decks):
    """(n,) bool: each point (n, 2) within the half width of a deck line of decks [(key, line (m, 2), half)] other
    than its owner's (owner: n keys) and of the same chain: an end there goes on onto that deck."""
    out = np.zeros(len(pts), bool)
    for i, (x, y) in enumerate(np.asarray(pts, np.float64)):
        for k, line, half in decks:
            if k == owner[i] or len(line) < 2:
                continue
            a, b = line[:-1], line[1:]
            ab = b - a
            l2 = ab[:, 0] * ab[:, 0] + ab[:, 1] * ab[:, 1]
            t = np.clip(np.where(l2 > 1e-12, ((x - a[:, 0]) * ab[:, 0] + (y - a[:, 1]) * ab[:, 1])
                                 / np.where(l2 > 1e-12, l2, 1.0), 0.0), 0.0, 1.0)
            fx, fy = a[:, 0] + t * ab[:, 0] - x, a[:, 1] + t * ab[:, 1] - y
            if float(np.min(fx * fx + fy * fy)) <= half * half:
                out[i] = True
                break
    return out


def chain_heights(store, comp, parts, ground_ll=None):
    """BNE_ROADSYS=heights: a whole bridge chain's deck heights from the one profile per carriageway (the blended
    profile squares round its decks), as roadshape._built's record: {"deck_z": {part key: heights per vertex of its
    line, the store's frame (ENU up)}, "pins": [] (the terrain targets come by square: pins_near), "digest",
    "knots": []}, or None: a deck vertex on no structure of its own map feature (today's heights for the whole chain,
    counted). parts: {key (fid, j): (spec, xy, z, lon)} as published (xy in store.frame)."""
    import fast
    fast.require(HEIGHTS_KERNEL, "roadsys_blend")
    t0 = time.perf_counter()
    parts_in = parts
    keys, seen = [], set()
    for k in sorted(comp, key=str):     # (one deck kept twice under two part keys: once, the first key's)
        v = parts.get(k)
        if v is None or len(v[1]) < 2:
            continue
        xy = np.asarray(v[1], np.float64)[:, :2]
        sig, rsig = np.round(xy, 2).tobytes(), np.round(xy[::-1], 2).tobytes()
        if sig in seen or rsig in seen:
            continue
        seen.add(sig)
        keys.append(k)
    with _memo_lock:
        STATS["chains"] += 1
    if not keys:
        return None
    sf = store.frame
    lls = []
    for k in keys:
        xy = np.asarray(parts[k][1], np.float64)[:, :2]
        la, lo, _ = sf.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        lls.append((np.asarray(la, np.float64), np.asarray(lo, np.float64)))
    fid, frame = region(float(lls[0][0][0]), float(lls[0][1][0]))
    decks = []
    for la, lo in lls:
        e, n, _u = frame.geodetic_to_enu(la, lo, 0.0)
        decks.append(np.ascontiguousarray(np.column_stack((e, n)), np.float64))
    allp = np.concatenate(decks)
    box = [float(allp[:, 0].min()), float(allp[:, 1].min()), float(allp[:, 0].max()), float(allp[:, 1].max())]
    sqs = _squares_for(fid, frame, box, store.cell_fn, ground_ll)
    if any(q is None for q in sqs):
        return None                     # (a square not at hand: today's heights, the build not kept)
    out = {}
    depth = {}
    bad = 0
    for k, (la, lo), d in zip(keys, lls, decks):
        feat = feature(k[0] if isinstance(k, tuple) else k)
        tg = _tangents(d)
        z = np.asarray(fast._ef.roadsys_blend(sqs, d, tg, [feat] * len(d), True), np.float64)
        # (M3: the depth the floors were solved with, its structure's: the deck builder draws it)
        dp = np.asarray(fast._ef.roadsys_deck_depth(sqs, d, tg, [feat] * len(d)), np.float64)
        dp = dp[np.isfinite(dp) & (dp > 0)]
        if len(dp):
            depth[k] = float(dp.max())
        if not np.isfinite(z).all():
            bad += int((~np.isfinite(z)).sum())
            continue
        out[k] = np.asarray(sf.geodetic_to_enu(la, lo, z)[2], np.float64)
    kept_ends = {}
    if not bad and out:
        # (M3: the chain brought onto its abutments' ground, the plans' first stage just past each free end (their
        # approach fills), lifted or dropped; a drop reaches no further than the part's nearest floor over another road
        # (its holds), so the floors the profile met stay met; native/roadsys endmatch.rs. The terrain targets leave the
        # approaches to the plans, pins_near)
        ks = [k for k in keys if k in out]
        plist, ends_ll = [], []
        for k in ks:
            xy = np.asarray(parts_in[k][1], np.float64)[:, :2]
            plist.append((np.ascontiguousarray(xy), np.ascontiguousarray(out[k], np.float64)))
            for a, b in ((xy[0], xy[1]), (xy[-1], xy[-2])):
                d = a - b
                n = float(np.sqrt(d[0] * d[0] + d[1] * d[1]))
                ends_ll.append(a + (d / n if n > 1e-9 else 0.0) * END_PAST_M)
        ep = np.asarray(ends_ll, np.float64)
        la, lo, _ = sf.enu_to_geodetic(ep[:, 0], ep[:, 1], 0.0)
        la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
        # (tq259 r12, Codex r259e P2 2, I2: by station_reads, one run per end: an end whose ground is not at hand is
        # NaN, as an elev returning NaN there (that end kept on its profile), the build not kept; 8802dd9cf's raise
        # discarded the whole chain's profile)
        g = station_reads(store.elev, (la, lo), np.arange(len(la) + 1))
        gu = np.asarray(sf.geodetic_to_enu(la, lo, g)[2], np.float64)
        gu = np.where(np.isfinite(gu), gu, np.nan)
        # (M5: an end whose approach point lies on another deck of the chain is no abutment: the deck goes on there
        # (two parts of one viaduct a metre or two apart, past endmatch's JOIN_M), so no ground is read for it. The
        # ground under the next deck brought a viaduct's joint down to the floor of the valley: an 8 m V, railramp)
        others = [(k, np.asarray(parts_in[k][1], np.float64)[:, :2], _half_width(parts_in[k]))
                  for k in keys]
        on_deck = _ends_on_decks(ep, [k for k in ks for _ in (0, 1)], others)
        gu = np.where(on_deck, np.nan, gu)
        # (688, tq240: a free end's abutment ground is the plans', undug. 687 took off it the dig the profile gives a
        # floor's lower road there (square.rs dig_at; the binding roadsys_end_digs, removed in 689); a partial dig brought whole decks 0.4-0.6 m
        # down onto the lanes of other decks under them (seal: envelope 82 -> 227 m2). The end's dug ground waits for a
        # level-aware on-deck test, APPROACH-GROUND-DESIGN.md S2)
        # (M5 round 8: the ends a short chain keeps at its profile's heights, their approaches ramped to them: KEEP_*)
        if KEEP_ON:
            gu, kept_ends = _keep_ends(store, sf, ks, parts_in, plist, ep, gu)
        # (the floors each part holds over other roads, its holds: a dropped end comes back to the profile by its nearest)
        fp = fast._ef.roadsys_floor_points(sqs, [box[0] - 5.0, box[1] - 5.0, box[2] + 5.0, box[3] + 5.0])
        holds = []
        for k in ks:
            d = decks[keys.index(k)]
            feat = feature(k[0] if isinstance(k, tuple) else k)
            holds.append(_stations_near(d, [(x, y) for x, y, f in fp if f == feat], HOLD_M))
        lifts = fast._ef.roadsys_end_lifts(plist, [(float(gu[2 * i]), float(gu[2 * i + 1])) for i in range(len(ks))],
                                           float("inf"), float("inf"), holds)
        for k, lf in zip(ks, lifts):
            out[k] = np.asarray(out[k], np.float64) + np.round(np.asarray(lf, np.float64), 4)
    if bad:
        with _memo_lock:
            STATS["unmatched"] += 1
        log.debug("roadsys heights: chain %s: %d deck vertices on no structure of their feature: today's heights",
                  min(comp, key=str), bad)
        return None
    kept = {}
    for k in keys:
        xy = np.asarray(parts[k][1], np.float64)[:, :2]
        kept.setdefault(np.round(xy, 2).tobytes(), (k, False))
        kept.setdefault(np.round(xy[::-1], 2).tobytes(), (k, True))
    for k in comp:          # (a deck kept twice under two part keys: the first key's heights, its way round)
        v = parts.get(k)
        if k in out or v is None or len(v[1]) < 2:
            continue
        got2 = kept.get(np.round(np.asarray(v[1], np.float64)[:, :2], 2).tobytes())
        if got2 is not None:
            z = out[got2[0]]
            out[k] = z[::-1].copy() if got2[1] else z.copy()
            if got2[0] in depth:
                depth[k] = depth[got2[0]]
    import hashlib
    h = hashlib.sha256()
    for k in sorted(out, key=str):
        h.update(str(k).encode() + np.ascontiguousarray(out[k], np.float64).tobytes())
    with _memo_lock:
        STATS["solved"] += 1
        STATS["total_s"] += time.perf_counter() - t0
    for k in sorted(depth, key=str):
        h.update(str(k).encode() + np.float64(depth[k]).tobytes())
    for k in sorted(kept_ends, key=str):
        for e, ll, arc, dz0, ramp, half in kept_ends[k]:
            h.update(str(k).encode() + np.array([e, dz0, ramp, half], np.float64).tobytes() + ll.tobytes()
                     + arc.tobytes())
    return {"deck_z": out, "depth": depth, "pins": [], "digest": h.hexdigest()[:16], "knots": [],
            "squares": [s.info()[2] for s in sqs], "kept": kept_ends}


def _regions_of(la, lo):
    """Each point's region frame id (FRAME_Z Web-Mercator tile: mapcells.cells_of's exact edge rules)."""
    import mapcells
    xs, ys = mapcells.cells_xy(np.asarray(la, np.float64), np.asarray(lo, np.float64), FRAME_Z)
    return (np.int64(FRAME_Z) << 48) | (xs << 24) | ys


def _square_pins(fid, frame, sq, cell_fn, ground_ll):
    """Square sq's terrain target lines: [(xy (n, 2) in the frame, lat (n,), lon (n,), height (n,), half width, fade
    (n,), share (n,))], heights blended over it and the neighbours its lines' bands reach, the points of its own
    region only; None when a square is not at hand (the asker's scope faulted)."""
    import revisit
    with revisit.scope() as ps:
        got = _square_pins_in(fid, frame, sq, cell_fn, ground_ll)
    if not ps.complete:
        revisit.fault(here=True)
    return got[0]


def _square_pins_in(fid, frame, sq, cell_fn, ground_ll):
    """_square_pins' work, in its own revisit scope: (lines or None, memo entry or None)."""
    import fast
    import revisit
    mk = (fid, tuple(sq), getattr(ground_ll or GROUND, "tag", getattr(ground_ll or GROUND, "__name__", "")))
    with _memo_lock:
        got = _pins.get(mk)
    if got is not None:
        # (M5: kept only when every square it blended was read complete, and a square is a pure function of its
        # window's map cells: taken as it is. Looking every square up again read each one's window of map cells on
        # every grading query, 15,000 cell reads at the JFX: a quarter of the heights mode's build time)
        return got[1], None
    me = square(fid, frame, sq, cell_fn, ground_ll)
    if me is None:
        return None, None
    out = []
    cache = {tuple(sq): me}
    # (636, T1) each line as tunnels left off the record have it (pins_near's legacy), only with the record; (640) each
    # tunnel range on its stroke on its own
    if TUNNELS:
        fast.require(TUNNELS_KERNEL, "RoadsysSquare.tunnel_lines")
    legacy = me.tunnel_lines() if TUNNELS else None
    for li, (feat, pts, tans, w, share, half, hand, low) in enumerate(me.pins()):
        # (tq259 r259b, Codex P2: ONE packet per line, every station of it in place, whatever is missing. A station
        # PRESENT here has finite x/y within PIN_OUT_M of the square (square.rs keeps one 2.5 m step past it: the box
        # below spans at most 3 x 3 squares; a 1e12 x asked ~5e8 squares) and lies in this region (its z from its own
        # region's squares). Every other station is a missing knot (lat/lon, z MISSING_MARK): one whose x/y is missing,
        # far out, or in another region, alike, since a missing x cannot tell which it is. It stays in the packet and
        # VOTES by its own factors (pins_near could_dig, the whole line): round 3 trimmed a missing-x end station
        # (its yes-vote lost: -4.985 vs -1.612 m with a missing today) and joined two region runs across a missing-x
        # station (-5.000 vs -4.015 m). So the region, like the query's box, only clips which knots are present: never
        # a member's boundary (one member per line: 694's rule for the box) nor a vote)
        pts = np.asarray(pts, np.float64)
        x0, y0 = float(sq[0]) * SQUARE_M - PIN_OUT_M, float(sq[1]) * SQUARE_M - PIN_OUT_M
        x1, y1 = x0 + SQUARE_M + 2.0 * PIN_OUT_M, y0 + SQUARE_M + 2.0 * PIN_OUT_M
        fin = (pts[:, 0] >= x0) & (pts[:, 0] <= x1) & (pts[:, 1] >= y0) & (pts[:, 1] <= y1)
        if not (fin[1:] & fin[:-1]).any():
            continue                        # (no segment can be present: an inert member, field_core skips it)
        # (tq259 r259d, Codex P2 1: a station's blended height depends on exactly the squares square.rs weights(q)
        # gives it (roadsys_blend_squares: the function blend itself loops over), so those are the squares read (their
        # union over the present stations; blend skips any other: the same bits) and an unavailable one takes out
        # exactly its consumers. Round 4 took roadsys_squares_of_box of each point, a superset: at a band's edge
        # (x = 1750 m) it named a square of weight 0, whose fault removed a station that never reads it (0 vs -5 m))
        fast.require(PIN_READS_KERNEL, "roadsys_blend_squares")
        idx = np.flatnonzero(fin)
        reads = fast._ef.roadsys_blend_squares(np.ascontiguousarray(pts[idx]))
        nb, gone = [], set()
        for q in sorted({tuple(q) for r in reads for q in r}):
            if q not in cache:
                cache[q] = square(fid, frame, q, cell_fn, ground_ll)
            if cache[q] is None:
                gone.add(q)             # (square() faulted the scope: not kept, asked again)
            else:
                nb.append(cache[q])
        if gone:
            # (tq259 r259c, Codex P2 1: an unavailable square takes out only the stations that read it, never the
            # square's every line: round 4 returned None for the whole square when one station's band reached a
            # neighbour not at hand (another line's -5 m cut lost). A station reading a square not at hand is not
            # present (a missing knot, its vote kept), the rest blended over the squares at hand: blend is per point,
            # so their heights are the same bits)
            for k, r in zip(idx, reads):
                if any(tuple(q) in gone for q in r):
                    fin[k] = False
            if not (fin[1:] & fin[:-1]).any():
                continue
        fp = pts[fin]
        allf = bool(fin.all())
        if allf:
            z = np.asarray(fast._ef.roadsys_blend(nb, pts, tans, [feat] * len(pts), False), np.float64)
            la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
            la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
            # (tq259 r259c, Codex P2 1: a station whose converted lat/lon is non-finite is not present; _regions_of
            # raised on it and the grader dropped every pin of the query. All finite: the same call, the same bits)
            own = finite(la, lo)
            if own.all():
                own = _regions_of(la, lo) == fid
            elif own.any():
                own[own] = _regions_of(la[own], lo[own]) == fid
        else:                               # (the blend and the conversion are per point: roadsysbind.rs roadsys_blend)
            z, la, lo = (np.full(len(pts), MISSING_MARK) for _ in range(3))
            tf = np.ascontiguousarray(np.asarray(tans, np.float64)[fin])
            z[fin] = np.asarray(fast._ef.roadsys_blend(nb, np.ascontiguousarray(fp), tf, [feat] * len(fp), False), np.float64)
            fa, fo, _ = frame.enu_to_geodetic(fp[:, 0], fp[:, 1], 0.0)
            la[fin], lo[fin] = np.asarray(fa, np.float64), np.asarray(fo, np.float64)
            own = fin & finite(la, lo)
            if own.any():
                own[own] = _regions_of(la[own], lo[own]) == fid
        # (tq259, Codex r252r3 P2: a station without a blended height (roadsys_blend NaN: no square answers) stays, a
        # missing knot downstream; round 3 split the line there)
        if not (own[1:] & own[:-1]).any():
            continue                        # (no two adjacent stations of this region: inert here, the other region's)
        if not own.all():
            z, la, lo = (np.where(own, v, MISSING_MARK) for v in (z, la, lo))
        tuns = []
        if legacy is not None:
            wf, dbase, kw, hand_m, rngs = legacy[li]
            for tfeat, tdist, tp, dt, dm in rngs:
                if tfeat and np.isfinite(tdist):
                    tla, tlo, _ = frame.enu_to_geodetic(np.array([tp[0]]), np.array([tp[1]]), 0.0)
                    tuns.append((tfeat, round(float(tdist), 2), round(float(np.asarray(tla)[0]), 9),
                                 round(float(np.asarray(tlo)[0]), 9), np.asarray(dt, np.float64), np.asarray(dm, np.float64)))
        # (640: each tunnel range's distances, unrounded: roadsys_pins_legacy composes them; the whole line, as above)
        extra = ((np.ascontiguousarray(np.asarray(wf, np.float64)), np.ascontiguousarray(np.asarray(dbase, np.float64)),
                  np.ascontiguousarray(np.asarray(kw, np.float64)), float(hand_m),
                  tuple((t[0], t[1], t[2], t[3], np.ascontiguousarray(t[4]), np.ascontiguousarray(t[5])) for t in tuns)),) if tuns else ()
        out.append((np.ascontiguousarray(pts), np.round(la, 9), np.round(lo, 9), np.asarray(z, np.float64),
                    round(float(half), 3), np.round(np.asarray(w, np.float64), 4), np.round(np.asarray(share, np.float64), 4),
                    np.round(np.asarray(hand, np.float64), 4), np.round(np.asarray(low, np.float64), 4)) + extra)
    entry = (tuple(sorted((q, v.info()[1]) for q, v in cache.items() if v is not None)), out)
    with _memo_lock:
        STATS["pins_squares"] += 1
        if not revisit.scope_short():           # (every square it read complete: kept for the next query)
            _pins[mk] = entry
            while len(_pins) > PIN_MEMO_MAX:
                _pins.pop(next(iter(_pins)))
    return out, entry


def pins_near(la0, lo0, la1, lo1, pad_m, cell_fn, today_ll, ground_ll=None, legacy=None):
    """grading.PROFILE_PINS under BNE_ROADSYS=heights: the terrain targets of the profile squares within pad_m of the box
    (degrees), as roadshape._built's pins [(lat, lon, dz against today_ll, height today, half width, fade, share[, taper])]
    (tq259: a missing knot's dz, height, fade, share and taper MISSING_MARK, its two segments out natively):
    each line cut to the box grown by pad_m + CLIP_PAD_M (one point past each cut: every segment within pad_m of a
    point in the box is whole, so a point's change is the same whichever query asks), each point's from its own
    region's squares. (694, Codex r252r P1) A line that can dig anywhere along it is a member whatever part of it the box
    shows (one per line, its knots between the box's runs of it missing: their segments out), the members in the order
    of their lines' identities (region, square, line), then the kept ends' ramps in the order of their kept ends
    (roadshape.pins_near by _ramp_pins' ids, tq259 r259c: never by a hole's bytes):
    membership and the field's sums the same in every box. today_ll is read only at the kept points.
    legacy(feature, lat, lon) -> bool (636, T1, BNE_ROADSYS_TUNNELS): round a tunnel range on a line's stroke (within
    LEGACY_REACH_M along it; asked at the range's end nearest the line) that the record does not build (under water, or a
    record fallback: TunnelProfiles.feature_legacy) the line takes the weights and lows it had without the record (that
    tunnel's fade, no digs at its record mouths): its floor is the old solve's. (640) Each tunnel on its own: round
    round 4 the line's nearest tunnel decided for all, and I-395 N's mouth lost its dig to another range."""
    import math
    import dmath
    import fast
    import revisit
    import roadshape
    reach = pad_m + CLIP_PAD_M
    dla = reach / 110574.0
    dlo = reach / (111320.0 * max(0.05, dmath.cos(math.radians(max(abs(la0), abs(la1))))))
    g0, g1, h0, h1 = la0 - dla, la1 + dla, lo0 - dlo, lo1 + dlo
    corners = [(g0, h0), (g0, h1), (g1, h0), (g1, h1)]
    regs = {}
    for a, b in corners:
        f, fr = region(a, b)
        regs.setdefault(f, fr)
    lines = []
    for fid, frame in sorted(regs.items()):
        la = np.array([c[0] for c in corners])
        lo = np.array([c[1] for c in corners])
        e, n, _ = frame.geodetic_to_enu(la, lo, 0.0)
        i0, i1 = int(math.floor(float(np.min(e)) / SQUARE_M)), int(math.floor(float(np.max(e)) / SQUARE_M))
        j0, j1 = int(math.floor(float(np.min(n)) / SQUARE_M)), int(math.floor(float(np.max(n)) / SQUARE_M))
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                got = _square_pins(fid, frame, (i, j), cell_fn, ground_ll)
                if got is None:
                    revisit.fault(here=True)
                    continue
                for li, (xy, pla, plo, z, half, w, share, hand, low, *extra) in enumerate(got):
                    if extra and legacy is not None:
                        # (640: each tunnel range on the line's stroke on its own: a tunnel the record does not build as
                        # without the record, the record's own round the rest)
                        wf, dbase, kw, hand_m, tuns = extra[0]
                        # (tq259 r259b, Codex note: a range whose mouth point did not convert (non-finite) is not
                        # asked, the record's own, as a range past LEGACY_REACH_M: a NaN latitude faulted the query)
                        flags = [t[1] <= LEGACY_REACH_M and math.isfinite(t[2]) and math.isfinite(t[3])
                                 and _legacy_asked(legacy, t[0], t[2], t[3]) for t in tuns]
                        if any(flags):
                            w2, low2 = fast._ef.roadsys_pins_legacy(wf, dbase, kw, hand_m, [t[4] for t in tuns],
                                                                    [t[5] for t in tuns], flags)
                            w, low = np.round(np.asarray(w2, np.float64), 4), np.round(np.asarray(low2, np.float64), 4)
                    # (694, Codex r252r P1: a line is a member or not by what it is, not by what the box shows of it: one
                    # that can dig anywhere along it (its zero change where it does not dig holds its own ground against
                    # a neighbour's dig taper); round 690 a line was dropped where the box's part of it had no dig, so a
                    # point beside it moved 4.27 m in a small query and 0.0025 m in a larger one that saw its dig)
                    # (tq259, Codex r259 P2: could_dig: each knot votes by its own membership inputs (hand, low, w), a
                    # knot lacking one votes no whichever it is; its value inputs never touch the vote. A half width
                    # that places no segment (half_ok) is no line)
                    if not (half_ok(half) and could_dig(hand, low, w).any()):
                        continue
                    inn = (pla >= g0) & (pla <= g1) & lon_in(plo, h0, h1)
                    if not inn.any():
                        continue
                    keep = inn.copy()
                    keep[1:] |= inn[:-1]
                    keep[:-1] |= inn[1:]
                    # (694: one member per line, from its first kept knot to its last: a knot between two of the box's
                    # runs of it, beyond every point's reach, is a missing knot (no today read: tq259, its two segments
                    # out, nothing filled from it), so a line leaving the box and coming back is still one member, its
                    # nearest segment once; its identity
                    # (region, square, line) orders the members: the field's sums run in the same order in every box)
                    idx = np.flatnonzero(keep)
                    a, b = int(idx[0]), int(idx[-1]) + 1
                    lines.append(((fid, i, j, li), pla[a:b], plo[a:b], z[a:b], half, w[a:b], share[a:b], hand[a:b],
                                  low[a:b], keep[a:b]))
    rid = []
    pins = _ramp_pins(g0, h0, g1, h1, cell_fn, today_ll, rid) if KEEP_ON else []
    # (tq259 r259c, Codex P2 2: each ramp a member by its kept end (rid), never by its packet: a hole keeps its order)
    ramps = roadshape.pins_near([{"pins": pins, "pin_ids": rid}], la0, lo0, la1, lo1, pad_m) if pins else []
    if not lines:
        return ramps
    # (tq259, Codex r259 P2: today read only at the kept knots with finite coordinates: a missing station's NaN lat/lon
    # is never a provider's input, its today stays unread)
    reads = [x[9] & finite(x[1], x[2]) for x in lines]
    # (tq259 r259d, Codex P2 1: station_reads, the one rule: a read not at hand takes out only its own stations)
    today = station_reads(today_ll, (np.concatenate([x[1][r] for x, r in zip(lines, reads)]),
                                     np.concatenate([x[2][r] for x, r in zip(lines, reads)])),
                          np.r_[0, np.cumsum([int(r.sum()) for r in reads])])
    k = 0
    own = []
    for (key, pla, plo, z, half, w, share, hand, low, keep), rd in zip(lines, reads):
        t = np.full(len(pla), np.nan)
        nk = int(rd.sum())
        t[rd] = today[k:k + nk]
        k += nk
        # (M3: the plans' ground stays the plans' (their approach fills: the chains meet them, chain_heights) but round a
        # floor under a structure, where the profile digs the road under (low), fading back over the approach reach; not
        # round its own structures' ends (hand). M2 laid the whole section's profile over the plans' ground: the two
        # smoothings fought everywhere, the buried and the bumps; raising the approaches to the profile's deck ends
        # buried the roads beside them and steepened their ramps)
        # (687, tq240 S1: hand is 0 wherever a low digs (square.rs pins: the dig is the low's own, dig_w), so a floor's
        # lower road is dug also inside the reach of its own structure's end; 688/689: hand is 0 and low is the dig weight
        # dig_w wherever a low digs: a kept deck end (at its own tunnel's mouth or a deck-tunnel joint, square.rs keep_ends)
        # takes (1 - keep_w) of the base dig there, a record mouth its whole dig (dig_w = max(kept base, mouth)))
        # (694: a knot without today's height (or between the box's runs: today is read only at the kept knots) is
        # each knot's own, where 690 dropped the whole run the box showed; tq255 r3, Codex r252r2: missing by EVERY input
        # (finite), not by dz alone)
        # (tq259, Codex r252r3: the derived dz too: finite operands can overflow to inf or NaN, which then reached
        # dig_taper and raised 'bad qtaper' natively; a missing knot is MISSING_MARK in every value: its taper is
        # never read, its segments are out (earthfast pins.rs present))
        with np.errstate(invalid="ignore", over="ignore"):
            dz = (1.0 - hand) * low * np.minimum(z - t, 0.0)
        # (tq259, Codex r259 P2: one packer, roadsys.knots: rounded first, then the mask over the rounded values)
        ok, (pdz, pt, pw, psh) = knots(finite(pla, plo, t, z, hand, low, w, share, dz), (dz, 4), (t, 4), (w, None),
                                      (share, None))
        # (690, tq252 R2: a dig's own taper, its wall drivable; the kept ends' ramps above take the plans' 12 m)
        with np.errstate(invalid="ignore"):
            tp = np.where(ok, dig_taper(pdz), MISSING_MARK)
        own.append((key, (pla, plo, pdz, pt, half, pw, psh, tp)))
    dla = pad_m / 110574.0
    dlo = pad_m / (111320.0 * max(0.05, dmath.cos(math.radians(max(abs(la0), abs(la1))))))
    near = [p for key, p in sorted(own, key=lambda x: x[0]) if not _box_out(p[0], p[1], la0 - dla, la1 + dla, lo0 - dlo,
                                                                             lo1 + dlo)]
    return near + ramps


def _legacy_asked(legacy, feat, la, lo):
    """(tq259 r259d sweep, Codex P2 1's scope) pins_near's legacy(feat, la, lo) for one tunnel range: a read not at
    hand there (dem.DemUnavailable, netfetch.FetchError: the tunnel store's cells or solve) is answered legacy (True),
    the build faulted (here: not kept, asked again). (tq259 r12, Codex r259e P2 2, I2: ONE answer for an unavailable
    record, whether its read raised or returned an unavailable square: roads.feature_legacy's None square (tunnelrec
    builds nothing) is legacy, and so is the solver's fallback without a record: the floor the build draws. r259d
    answered a raise False, the record's own, which the build did not draw.) It raised to blockworker._profile_pins
    before r259d and every pin of the query was lost. Any other exception is not data: raised."""
    import dem
    import netfetch
    import revisit
    try:
        return bool(legacy(feat, la, lo))
    except (dem.DemUnavailable, netfetch.FetchError):
        revisit.fault(here=True)
        return True


def _box_out(la, lo, g0, g1, h0, h1):
    """(tq259) A pin line wholly outside the box (degrees) by its finite knots (finite_box); one without any: outside.
    Longitude by lon_overlap (r259c: across +-180 too)."""
    b = finite_box(la, lo)
    return b is None or b[1] < g0 or b[0] > g1 or not lon_overlap(b[2], b[3], h0, h1)


_kept_memo = {}
RAMP_SNAP_M = 64.0          # m: the grid a query's box is snapped out to for its kept ends' read (_kept_near's memo)


def _ramp_pins(g0, h0, g1, h1, cell_fn, today_ll, ids=None):
    """(M5 round 8) The kept deck ends' approach ramps (KEEP_*) whose lines come into the box (degrees, grown by the
    caller's reach) as pins_near's pins: each whole (the same whichever query asks), its change native/roadsys
    endmatch.rs ramp_dz along its arc (the deck end's height at its read point, back to the plans' own at its ramp's
    length), its height today the plans' first stage there, the deck's half width, fade and share 1 (_kept_near: the
    kept ends of the chains near the box). ids (a list): each returned ramp's source identity appended, parallel
    (tq259 r259d: its kept end, _kept_near's (part key, end), the bytes of roadshape.pin_id's form; roadshape.pins_near)."""
    import fast
    # (tq259, Codex r259 P2: a ramp whose half width places nothing is no line (half_ok); the box test by its finite
    # knots; today read only at finite coordinates)
    found = [f for f in _kept_near(g0, h0, g1, h1, cell_fn) if half_ok(f[4]) and not _box_out(f[0][:, 0], f[0][:, 1], g0, g1, h0, h1)]
    if not found:
        return []
    fast.require(KEPT_KERNEL, "roadsys_ramp_dz")
    reads = [finite(f[0][:, 0], f[0][:, 1]) for f in found]
    # (tq259 r259d, Codex P2 1: station_reads: one ramp station not at hand is that station missing, never every ramp's
    # and square line's pin of the query)
    t = station_reads(today_ll, (np.concatenate([f[0][r, 0] for f, r in zip(found, reads)]),
                                 np.concatenate([f[0][r, 1] for f, r in zip(found, reads)])),
                      np.r_[0, np.cumsum([int(r.sum()) for r in reads])])
    out, k = [], 0
    for (ll, arc, dz0, ramp, half, pkey, pend), rd in zip(found, reads):
        tt = np.full(len(ll), np.nan)
        nk = int(rd.sum())
        tt[rd] = t[k:k + nk]
        k += nk
        dz = np.asarray(fast._ef.roadsys_ramp_dz(arc, float(dz0), float(ramp)), np.float64)
        # (a ramp is whole, the same in every query; tq259, Codex r252r3 P2: a knot without today's height or a change
        # is a missing knot (MISSING_MARK), its two segments out, the rest of the ramp kept: round 3 dropped the whole
        # ramp for one missing sample, a deck end kept at its height with no approach to it; r259: knots() rounds first,
        # a 1e308 height is missing, never h = inf with a live dz)
        ok, (pdz, pt) = knots(finite(ll[:, 0], ll[:, 1], tt, dz), (dz, 4), (tt, 4))
        if not ok.any():
            continue
        one = np.where(ok, 1.0, MISSING_MARK)
        out.append((np.ascontiguousarray(ll[:, 0]), np.ascontiguousarray(ll[:, 1]), pdz, pt, float(half), one, one))
        if ids is not None:
            ids.append(repr(((str(pkey), int(pend)),)).encode())
    return out


def _kept_near(g0, h0, g1, h1, cell_fn):
    """[(ramp line [(lat, lon)], its arc m, dz at its read point, ramp m, half width, part key, end)] of the kept deck ends of the
    bridge chains whose decks come within a ramp's reach of the box (degrees): every one whose ramp can reach into it,
    whatever the box (a kept end is its chain's alone), from the decks published round it (ChainView.kept_of_part, the
    box's region's view; its box snapped out to RAMP_SNAP_M and grown by the ramps' reach: only the chains there are
    solved, as the ceiling reads only the decks near its points; the whole cell's chains read per cell cost the wide
    corpus +133 % CPU), one per kept end (part key, end) sorted by it (tq259 r259d, Codex P2 2: its SOURCE; round 4
    deduplicated by content, so two kept ends alike were one ramp and the order was a hole's: chain_heights keys a
    deck's kept ends by the least key of its copies, so a copy is never a second end). Kept per snapped box when read
    complete; [] without a view."""
    import dmath
    import mapcells
    import math
    import revisit
    _fid, fr = region((g0 + g1) / 2, (h0 + h1) / 2)
    view = _decks_view(fr)
    if view is None:
        return []
    bx, by, _u = fr.geodetic_to_enu(np.array([g0, g0, g1, g1]), np.array([h0, h1, h0, h1]), np.zeros(4))
    sn = RAMP_SNAP_M
    box = (float(np.floor(np.min(bx) / sn) * sn), float(np.floor(np.min(by) / sn) * sn),
           float(np.ceil(np.max(bx) / sn) * sn), float(np.ceil(np.max(by) / sn) * sn))
    mk = (_frame_key(fr), box)
    with _memo_lock:
        got = _kept_memo.get(mk)
    if got is not None:
        return got
    r = RAMP_MAX_M + RAMP_CLEAR_M + RAMP_STEP_M
    reg = (box[0] - r, box[1] - r, box[2] + r, box[3] + r)
    la, lo, _u = fr.enu_to_geodetic(np.array([reg[0], reg[2], reg[0], reg[2]]), np.array([reg[1], reg[1], reg[3], reg[3]]),
                                    0.0)
    la, lo = np.asarray(la, np.float64), np.asarray(lo, np.float64)
    pad = (roads_near_m() + 1.0) / 110574.0
    padlo = pad / max(0.05, dmath.cos(math.radians(float(np.max(np.abs(la))))))
    # (tq259 r259d, Codex P2 3: the corners' longitudes unwrapped round the frame's origin (cells_for_coords, padded):
    # a box across +-180 was the world's cells; off the seam cells_for_points' same first call)
    keys = sorted(set(_cells_round(fr, la, lo, pad, padlo)), key=str)
    out = {}
    with revisit.scope() as rd:
        try:
            cells = [road_layer(cell_fn, k) for k in keys]     # (r13 I2: one record; a short one faults)
            for key, _spec, _xy, _z, _lon in view.parts_published_short(cells, reg, KEEP_SHORT_M + 10.0):
                for e, ll, arc, dz0, ramp, half in view.kept_of_part(key):
                    out.setdefault((str(key), int(e)), (ll, arc, float(dz0), float(ramp), float(half), str(key), int(e)))
        except Exception as ex:             # (no ramps rather than no ground: not kept)
            (log.debug if isinstance(ex, OSError) else log.warning)("roadsys ramps: %s: %s", type(ex).__name__, ex)
            revisit.fault()
            return []
    got = [out[k] for k in sorted(out)]
    if rd.complete:
        with _memo_lock:
            if len(_kept_memo) > 512:
                _kept_memo.clear()
            _kept_memo[mk] = got
    return got


def _cells_round(fr, la, lo, pad, padlo):
    """(tq259 r259d) mapcells.cells_for_points of a local footprint (la, lo, padded) with its longitudes measured round
    the frame's origin (cells_for_coords): across +-180 its few cells; elsewhere the same cells_for_bbox call, and
    cells_near_points beyond the cell budget as cells_for_points."""
    import mapcells
    # (tq259 r12: cells_for_points takes its box by mapcells.lon_span now, the one unwrap; fr is unused)
    return mapcells.cells_for_points(la, lo, pad, padlo)


def roads_near_m():
    """m: a bridge part within this of a read's box is read (roads.NEAR_M, ChainView._todo's)."""
    import roads
    return float(roads.NEAR_M)


# ------------------------------------------------------------------------- M3 structures: the deck ends' hand-over

HANDOVER_CELLS_KEPT = 64        # RoadsysEnds kept per process (per frame and centre cell)
_ends_memo = {}
_ends_lock = threading.Lock()
HANDOVER_STATS = {"ends_built": 0, "ends_hits": 0, "points": 0, "dropped": 0, "zones": 0, "zone_errors": 0}


def _end_rows(feats):
    """One cell's road parts for the hand-over (memoised on the cell's features): [(kind, fid, part no., lon / lat
    (n, 2), half width)] by the map's own tags (roads.tag_level_ranges: the structure ends as mapped, never the deck
    builder's lengthened or inferred ranges, which the map calls ground): kind "b" a tagged bridge part that a deck of
    the deck builder's covers (roads.bridge_parts; its half width roads.bridge_specs': the deck builder's), "g" a
    tagged ground part (its half width road_specs' plain one: no urban or measured widths, the same in every process),
    "t" a tunnel part (M5: a deck end's approach too, _ends_from)."""
    got = feats.__dict__.get("_roadsys_end_rows")
    if got is not None:
        return got
    import revisit
    with revisit.scope() as reads:
        out = _make_end_rows(feats)
    if reads.complete and "_bnge_fallback" not in feats.__dict__:
        feats._roadsys_end_rows = out
    return out


def _make_end_rows(feats):
    import roads
    import roadsurf3
    v3 = SKEW and roadsurf3.ON
    out = []
    if feats is not None and len(feats):
        bs = roads.bridge_specs(feats)
        gs = roads.road_specs(feats)
        for i in range(len(feats)):
            fid = str(feats.ids[i])
            sp = gs[i] if gs[i] is not None else bs[i]
            if sp is None:
                continue
            # (M5: the mapped ends in every mode: the decks' faces end there too, _table)
            tags = roads.tag_level_ranges(feats, i)
            if bs[i] is not None:
                decks = [np.asarray(r, np.float64)[:, :2] for r in roads.bridge_parts(feats, i)]
                for j, ring in enumerate(roads._parts_by_level_new(feats, i, "bridge", rngs=tags)):
                    ll = np.asarray(ring, np.float64)[:, :2]
                    if decks and _overlaps(ll, decks):
                        out.append(("b", fid, j, ll, float(bs[i].width) / 2))
            # (627: "G" a ground part the road surface v3 draws (roadsurf3: its pieces end square at structures,
            # never cut along a skewed end line): a deck end onto it stays square)
            gk = "G" if (v3 and gs[i] is not None and roadsurf3.replaces_ground_paint(gs[i])) else "g"
            for j, ring in enumerate(roads._parts_by_level_new(feats, i, "ground", rngs=tags)):
                out.append((gk, fid, j, np.asarray(ring, np.float64)[:, :2], float(sp.width) / 2))
            for j, ring in enumerate(roads.tunnel_parts(feats, i)):
                out.append(("t", fid, j, np.asarray(ring, np.float64)[:, :2], float(sp.width) / 2))
    return out


def _overlaps(ll, parts):
    """Does lon / lat polyline ll share a stretch with one of parts (a vertex of either within ~1 m of the other's
    line, in degrees scaled to metres)?"""
    import dmath
    import math
    k = dmath.cos(math.radians(float(ll[0, 1])))

    def near(a, b):
        ax, ay = a[:, 0] * k * 111320.0, a[:, 1] * 111320.0
        bx, by = b[:, 0] * k * 111320.0, b[:, 1] * 111320.0
        for x, y in zip(ax, ay):
            dx, dy = bx[1:] - bx[:-1], by[1:] - by[:-1]
            l2 = dx * dx + dy * dy
            u = np.clip(np.where(l2 > 0, ((x - bx[:-1]) * dx + (y - by[:-1]) * dy) / np.where(l2 > 0, l2, 1.0), 0.0), 0.0, 1.0)
            ex, ey = bx[:-1] + u * dx - x, by[:-1] + u * dy - y
            d2 = ex * ex + ey * ey
            if len(d2) and float(d2.min()) < 1.0:
                return True
        return False
    return any(len(p) >= 2 and len(ll) >= 2 and (near(p, ll) or near(ll, p)) for p in parts)


def _frame_key(frame):
    return (type(frame).__name__, float(frame.lat0), float(frame.lon0))


def _to_frame_many(frame, lls):
    """[(n, 2) x / y in frame] of lon / lat polylines lls: one projection for all of them (the kernel works point by
    point, so the numbers are each line's own projection's; one call a line was 280,000 calls and ~9 s of a Baltimore
    drive's hand-over reads, 2026-11-26)."""
    if not lls:
        return []
    arr = [np.asarray(ll, np.float64)[:, :2] for ll in lls]
    allll = np.concatenate(arr) if len(arr) > 1 else arr[0]
    e, nn, _u = frame.geodetic_to_enu(np.ascontiguousarray(allll[:, 1]), np.ascontiguousarray(allll[:, 0]),
                                      np.zeros(len(allll)))
    e, nn = np.asarray(e, np.float64), np.asarray(nn, np.float64)
    out, a = [], 0
    for ll in arr:
        b = a + len(ll)
        out.append(np.ascontiguousarray(np.column_stack((e[a:b], nn[a:b])), np.float64))
        a = b
    return out


def _ends_from(frame, cell_fn, keys, reg, sources=None, snapshot=None):
    """earthfast.RoadsysEnds of the road parts of map cells keys (in frame) coming within the frame box reg; None when
    a cell cannot be read."""
    import fast
    import heightmap
    fast.require(STRUCTURES_KERNEL, "the deck ends' hand-over")
    import pools
    layers = {} if snapshot is None else snapshot
    rows = {}
    for k in keys:
        try:
            feats = _road_layer(cell_fn, k, layers)
        except pools.Abandoned:
            raise
        except Exception as ex:             # (no ends rather than no ground: nothing built with it kept)
            log.debug("roadsys hand-over: cell %s: %s: %s", k, type(ex).__name__, ex)
            import revisit
            revisit.fault()
            return None
        if layer_unavailable(feats):
            return None             # (road_layer faulted it)
        if not len(feats):
            continue
        try:
            xs = _xsec_extents(cell_fn, k, layers) if XSEC else {}
        except OSError:
            import revisit
            revisit.fault()
            return None
        for kind, fid, j, ll, hw in _end_rows(feats):
            if kind == "b" and feature(fid) in xs:      # (a deck drawn from its cross-section: its own half extent)
                hw = max(hw, xs[feature(fid)])
            rows.setdefault((kind, fid, j), (ll, hw))     # (a feature in several cells: once)
    br, gr, tu = [], [], []
    noskew = []                 # (627) per ground part: its surface cannot be cut along a skewed end line ("G")
    crossed = []                # (627, SKEW) the railways and waterways that may pass under a structure
    if SKEW:
        for k in keys:
            try:
                feats = layers[k]
                rails = _rails(feats) if len(feats) else []
                waters = _waterways_ll(k)
            except pools.Abandoned:
                raise
            except Exception as ex:             # (no ends rather than ends skewed short: nothing built with it kept)
                log.debug("roadsys hand-over: cell %s: %s: %s", k, type(ex).__name__, ex)
                import revisit
                revisit.fault()
                return None
            for kind, lines in ((1, [r[1] for r in rails]), (3, waters)):
                for xy in _to_frame_many(frame, [ll for ll in lines if len(ll)]):
                    if len(xy) >= 2 and not (xy[:, 0].max() < reg[0] or xy[:, 0].min() > reg[2] or xy[:, 1].max() < reg[1]
                                             or xy[:, 1].min() > reg[3]):
                        crossed.append((kind, xy))
        crossed.sort(key=lambda c: (c[0], c[1].tobytes()))       # (one order whatever the cells' order)
    order = [k for k in sorted(rows) if len(rows[k][0]) >= 2]
    for (kind, fid, j), xy in zip(order, _to_frame_many(frame, [rows[k][0] for k in order])):
        hw = rows[(kind, fid, j)][1]
        if xy[:, 0].max() < reg[0] or xy[:, 0].min() > reg[2] or xy[:, 1].max() < reg[1] or xy[:, 1].min() > reg[3]:
            continue
        if kind == "b":
            br.append((xy, hw))
            if sources is not None:
                for point in (xy[0], xy[-1]):
                    sources.setdefault(tuple(point), set()).add(feature(fid))
        else:
            # (M5: a tunnel's part is a deck end's approach as a ground road is: the deck meets the terrain on its own
            # nodes before the portal, as at a ground end; deck ends onto tunnels had no hand-over, 65-145 mm lips at
            # Fort Pitt's portals)
            gr.append((xy, hw))
            noskew.append(kind == "G")
    if SKEW:
        fast.require(SKEW_KERNEL, "the deck ends' skew")
        import roadshape
        nbi = [roadshape.nbi_record(xy, frame) for xy, _hw in br]
        return fast._ef.RoadsysEnds(br, gr, tu, float(heightmap.SQUARE), [(xy, kind) for kind, xy in crossed],
                                    [None if r is None else tuple(float(v) for v in r) for r in nbi], noskew)
    return fast._ef.RoadsysEnds(br, gr, tu, float(heightmap.SQUARE))


# skew::SPAN_MAX_M plus the possible join gaps along skew::HOPS. This also covers
# the crossing search (80 m). Cells beyond it cannot turn a short span into a viaduct.
END_CONTEXT_M = 166.0


def tile_skews(frame, cell_fn, box, match_boxes=None, inputs=None, layers=None):
    """Resolve the kernel's end matches directly from their bounded road and crossing data."""
    import mapcells
    out = set()
    snapshots = {}
    layers = {} if layers is None else layers
    for match in sorted(set(map(tuple, [box] if match_boxes is None else match_boxes))):
        keys = tuple(sorted(mapcells.cells_for_frame_box(frame, match, END_CONTEXT_M)))
        if keys not in snapshots:
            regions = np.asarray([end_region(frame, k) for k in keys])
            if not len(regions):
                continue
            region = (*regions[:, :2].min(axis=0), *regions[:, 2:].max(axis=0))
            ends = _ends_from(frame, cell_fn, keys, region, snapshot=layers)
            if ends is None:
                return None
            if inputs is not None:
                inputs.append((tuple(map(str, keys)), ends.input_digest()))
            snapshots[keys] = ends.skews()
        for x, y, dx, dy in snapshots[keys]:
            if match[0] <= x <= match[2] and match[1] <= y <= match[3]:
                out.add((round(float(x), 6), round(float(y), 6), float(dx), float(dy)))
    return sorted(out)


def _waterways_ll(key):
    """(627) [lon / lat (n, 2)] of map cell key's mapped waterways (roadshape.WATERWAYS, not in a tunnel or culvert),
    read through WATER_FN (none without one), memoised on the cell's water Features."""
    if WATER_FN is None:
        return []
    f = WATER_FN(key)
    if f is None or not len(f):
        return []
    got = f.__dict__.get("_roadsys_waterways")
    if got is not None:
        return got
    import genground
    import roadshape
    out = []
    for i in np.flatnonzero(np.asarray(f.kind) == 2):
        tags = genground._tags(f, i)
        if tags.get("tunnel") or str(tags.get("location") or "") == "underground":
            continue
        way = str(tags.get("waterway") or genground._attr(f, "class", i) or "")
        if way not in roadshape.WATERWAYS:
            continue
        for ring in (r for part in f.parts(i) for r in part):
            ll = np.asarray(ring, np.float64)[:, :2]
            if len(ll) >= 2:
                out.append(ll)
    f.__dict__["_roadsys_waterways"] = out
    return out


def _xsec_extents(cell_fn, key, snapshot=None):
    """(BNE_ROADSYS_XSEC) {map feature: half extent of its carriageway with its cross-section} of cell key's segments
    whose cross-section shapes them (earthfast.roadsys_xsec_half_extent: the deck faces' own width), the widest copy."""
    import fast
    fast.require(XSEC_KERNEL, "roadsys_xsec_half_extent")
    cc = _cells_for(cell_fn)
    tab = cc.table(key, snapshot)
    if tab is None:
        return {}
    stamp = cc.rows.get(str(key), (None,))[0]
    with cc.lock:
        got = cc.xext.get(str(key))
    if got is not None and got[0] == stamp and got[1] is tab:
        return dict(got[2])
    out = {}
    for k, texts, nums, ints, x in zip(tab["ids"], tab["texts"], tab["nums"], tab["ints"], tab["xsec"]):
        if not x:
            continue
        e = fast._ef.roadsys_xsec_half_extent(tuple(texts), list(map(float, nums)), list(map(int, ints)), x)
        if e is not None:
            f = feature(k.split("|", 1)[0])
            out[f] = max(out.get(f, 0.0), float(e))
    with cc.lock:
        if cc.rows.get(str(key), (None, None))[1] is not tab:
            return out
        cc.xext[str(key)] = (stamp, tab, dict(out))
        while len(cc.xext) > 512:
            cc.xext.pop(next(iter(cc.xext)))
    return out


def end_region(frame, key):
    """The cell bounds padded by the 60 m deck-end discovery reach, in frame."""
    la0, lo0, la1, lo1 = _cell_bounds(key)
    bx, by, _ = frame.geodetic_to_enu(np.array([la0, la0, la1, la1]), np.array([lo0, lo1, lo0, lo1]), np.zeros(4))
    return (float(np.min(bx)) - 60.0, float(np.min(by)) - 60.0, float(np.max(bx)) + 60.0, float(np.max(by)) + 60.0)


def ends_of_cell(frame, cell_fn, key):
    """earthfast.RoadsysEnds of the deck ends that may lower the ground in map cell key (in frame): read from the 3 x 3
    cells round it (an end reaches handover.REACH_M + its half width, well inside one cell's neighbours), so a point's
    drop is the same whichever caller asks. None when a cell cannot be read (no drop: nothing kept, revisit.fault)."""
    import heightmap
    import mapcells
    mk = (_frame_key(frame), str(key), float(heightmap.SQUARE))
    with _ends_lock:
        got = _ends_memo.get(mk)
        if got is not None:
            HANDOVER_STATS["ends_hits"] += 1
            return got
    n = 1 << key.z
    keys = [mapcells.CellKey(key.z, (key.x + dx) % n, key.y + dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
            if 0 <= key.y + dy < n]
    reg = end_region(frame, key)
    import revisit
    with revisit.scope() as reads:
        got = _ends_from(frame, cell_fn, keys, reg)
    if got is None or reads.n or reads.lidar:
        return got  # A stand-in is usable by provisional callers only, and must be read again.
    with _ends_lock:
        HANDOVER_STATS["ends_built"] += 1
        _ends_memo[mk] = got
        while len(_ends_memo) > HANDOVER_CELLS_KEPT:
            _ends_memo.pop(next(iter(_ends_memo)))
    return got


HANDOVER_BACK_M = 40.0          # m round a deck shape's box its hand-over's lattice may reach (handover.rs BACK_M + some)


def ends_for_box(frame, cell_fn, box, sources=None):
    """earthfast.RoadsysEnds of the deck ends round a frame box (a deck shape's hand-over: the zone's geometry; the
    drops themselves always from handover_drop), from the cells within 60 m of it. If supplied, sources receives
    the map feature IDs at each bridge endpoint in this frame. None for an oversized search or a short read
    (the latter faults the caller)."""
    import mapcells
    x0, y0, x1, y1 = box
    reg = (x0 - 60.0, y0 - 60.0, x1 + 60.0, y1 + 60.0)
    try:
        keys = mapcells.cells_for_frame_box(frame, reg)
    except mapcells.CellBudgetExceeded:
        return None
    return _ends_from(frame, cell_fn, keys, reg, sources)


def _cell_bounds(key):
    """(lat0, lon0, lat1, lon1) of a map cell (mapcells.CellKey.bounds)."""
    lon0, lat0, lon1, lat1 = key.bounds()
    return lat0, lon0, lat1, lon1


def handover_drop(frame, cell_fn, la, lo):
    """m the physics ground at the points (la, lo) is lowered by under the first metres of the decks' ground ends
    (BNE_ROADSYS=structures; 0 elsewhere, and everywhere in any other mode), the points in frame (each by the ends of
    its own map cell's neighbourhood: ends_of_cell)."""
    la = np.asarray(la, np.float64)
    shape = la.shape
    out = np.zeros(la.size)
    if not STRUCTURES or not la.size:
        return out.reshape(shape)
    import mapcells
    la = la.ravel()
    lo = np.asarray(lo, np.float64).ravel()
    e, n, _u = frame.geodetic_to_enu(la, lo, 0.0)
    e = np.ascontiguousarray(np.asarray(e, np.float64).ravel())
    n = np.ascontiguousarray(np.asarray(n, np.float64).ravel())
    ok = np.isfinite(la) & np.isfinite(lo)
    keys = mapcells.cells_of(np.where(ok, la, 0.0), np.where(ok, lo, 0.0))
    groups = {}
    for i, k in enumerate(keys):
        if ok[i]:
            groups.setdefault(k, []).append(i)
    for k in sorted(groups, key=str):
        ends = ends_of_cell(frame, cell_fn, k)
        if ends is None or not ends.count():
            continue
        idx = np.asarray(groups[k], np.int64)
        out[idx] = ends.drops(np.ascontiguousarray(e[idx]), np.ascontiguousarray(n[idx]))
    HANDOVER_STATS["points"] += int(la.size)
    HANDOVER_STATS["dropped"] += int((out > 0).sum())
    return out.reshape(shape)


# ------------------------------------------------------------------------- M5: the ground under the decks

CEIL_CELLS_KEPT = 256           # RoadsysCeil kept per process (per frame, centre cell and box)
# (M5 r5) a ceiling reads the decks near the points asked, not the whole cell's: the chains of every deck within a cell
# (+ 60 m) were solved for it, most of them far from any point a caller built (their approaches' cells planned: the
# corpus' first visits x5-20 CPU at four places, RU20). The points' box is snapped out to CEIL_SNAP_M (one ceiling for a
# block's calls) and grown by ceil_reach: a node's value takes the decks over it (within their half width hw) and whether
# their ends within the eased metres (handover.rs FULL_M + (ceil.rs ALLOW_CAP_M - DROP_M) / RAMP = 21 m; a skewed end's
# line (skew.rs: at most 60 degrees, tan 1.73) moves that up to 1.73 hw) go on onto another deck (its half width + 0.5):
# every deck that counts comes within CEIL_EASE_M + 3.73 hw + CEIL_XY_TOL_M of the box, hw the widest structure round the
# cell (its hand-over rows), less ChainView's NEAR_M (its parts' boxes come that near). ceil.rs counts the ground roads
# within each deck's own need (allow), so the value is the same whichever box asked (test_roadsys, ceil.rs
# a_nodes_value_is_its_own_decks_whatever_other_decks_were_read).
CEIL_SNAP_M = 64.0
CEIL_EASE_M = 21.5          # handover.rs FULL_M + (8.3 - DROP_M) / RAMP, + COVER_M
CEIL_XY_TOL_M = 10.0        # m a part's solved line may lie off its mapped ring (the deck builder's own ends)


def _ceil_map_reach(half_width):
    """Full centreline discovery distance, including the margin that ChainView adds to its query."""
    return CEIL_EASE_M + 3.74 * half_width + CEIL_XY_TOL_M


CEIL_DISCOVERY_PAD_M = _ceil_map_reach(structures.HALF_MAX_M)
CEIL_SHORT_TTL_S = SHORT_TTL_S  # s a ceiling made from a short read answers again (each use faulted: never kept) before
                                # it is read again (rebuilt on every query, the corpus' first visits took 18 s -> 35 min)
_ceil_memo = {}
_views = {}
CEIL_STATS = {"built": 0, "hits": 0, "decks": 0, "short": 0, "cut": 0}
CEIL_DUMP = os.environ.get("ROADSYS_CEIL_DUMP") or None     # (tools only: each ceiling's whole input, `roadsys ceil`)


def _decks_view(frame):
    """The road bridges' ChainView in frame (DECKS_FN's, one per frame), or None."""
    if DECKS_FN is None:
        return None
    fk = _frame_key(frame)
    with _ends_lock:
        v = _views.get(fk)
    if v is None:
        v = DECKS_FN(frame)
        if v is None:
            return None
        with _ends_lock:
            _views[fk] = v
            while len(_views) > 16:
                _views.pop(next(iter(_views)))
    return v


def _ceil_inputs(frame, cell_fn, keys, reg, view):
    """(decks [(x, y, top height (n, 3), half width, depth)], rails [(n, 2)]) round the frame box reg from map cells
    keys: every road deck part the bridge chains publish there (each solved with its chain: the heights the deck faces
    are drawn at, as geodetic heights, the evaluators' own), its half width the deck builder's (or its cross-section's)
    and its structure's drawn depth; the railways at ground level there. None when a cell cannot be read."""
    import roads
    cells = []
    for k in keys:
        try:
            cell = road_layer(cell_fn, k)
            if layer_unavailable(cell):
                return None         # (road_layer faulted it)
            cells.append(cell)
        except Exception as ex:             # (no ceiling rather than no ground: nothing built with it kept)
            log.debug("roadsys ceiling: cell %s: %s: %s", k, type(ex).__name__, ex)
            import revisit
            revisit.fault()
            return None
    xs = {}
    if XSEC:
        for k in keys:
            for f, e in _xsec_extents(cell_fn, k).items():
                xs[f] = max(xs.get(f, 0.0), e)
    decks = []
    for key, spec, xy, z, _lon in view.parts_published(cells, reg):
        xy, z = np.asarray(xy, np.float64), np.asarray(z, np.float64)
        if len(xy) < 2 or len(z) != len(xy) or not np.isfinite(z).all() or spec is None:
            continue
        _la, _lo, h = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], z)
        hw = _ceil_half_width(spec, xs.get(feature(key[0]), 0.0))
        depth = view.depth_of_part(key)
        decks.append((np.ascontiguousarray(np.c_[xy[:, :2], np.asarray(h, np.float64)], np.float64), hw,
                      float(roads.DECK_FULL_DEPTH if depth is None else depth)))
    rails = []
    for feats in cells:
        if feats is None or not len(feats):
            continue
        for xy in _rails_in(feats, frame):
            if not (xy[:, 0].max() < reg[0] - 10 or xy[:, 0].min() > reg[2] + 10
                    or xy[:, 1].max() < reg[1] - 10 or xy[:, 1].min() > reg[3] + 10):
                rails.append(xy)
    return decks, rails


def _ceil_rails(feats):
    """[lon / lat (n, 2)] the railways whose ground a ceiling keeps: the floors' (_rails) and every railway the rail
    tiles draw on the ground (railways.drawn's lines, their "ground" pieces: a short tunnel mapped under a road
    bridge too, which railways draws on the ground with its collider while tag_level_ranges calls it a tunnel: the
    ceiling cut the ground under 0bff's rail colliders, 19 lips up to 14 cm; M5 r5)."""
    import railways
    import roads
    out = [ll for _fid, ll, _clear in _rails(feats)]
    for i in range(len(feats)):
        if not roads._rail_drawn(feats, i):
            continue
        for kind, rings in railways._pieces(feats, i):
            if kind == "ground":
                out += [np.asarray(r, np.float64)[:, :2] for r in rings if len(r) >= 2]
    return out


def _rails_in(feats, frame):
    """[(n, 2)] a cell's railways at ground level (_ceil_rails) in frame, memoised on the cell's features per frame
    (each ceiling's box reads its 3 x 3 cells again)."""
    memo = feats.__dict__.setdefault("_roadsys_rails_xy", {})
    fk = _frame_key(frame)
    got = memo.get(fk)
    if got is None:
        got = []
        for ll in _ceil_rails(feats):
            e, nn, _u = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(len(ll)))
            xy = np.ascontiguousarray(np.column_stack((np.asarray(e, np.float64), np.asarray(nn, np.float64))))
            if len(xy) >= 2:
                got.append(xy)
        if len(memo) > 8:
            memo.clear()
        memo[fk] = got
    return got


def _ceil_half_width(spec, cross_section):
    """Use the structure width limit for both the ceiling footprint and its discovery bound."""
    return min(structures.HALF_MAX_M, max(float(spec.width) / 2, cross_section))


def _ceil_discovery(frame, cell_fn, box):
    """Read widths out to the maximum reach. When that would open extra cells, first locate the ground that
    mapped decks can cover. Each part whose solved deck can cover a point is within HALF_MAX_M + XY_TOL of it."""
    import fast
    import mapcells
    import mapgeom
    import roads
    keys = mapcells.cells_for_frame_box(frame, box, CEIL_DISCOVERY_PAD_M)
    pad = structures.HALF_MAX_M + CEIL_XY_TOL_M
    direct = mapcells.cells_for_frame_box(frame, box, pad)
    if keys == direct:
        return keys, box
    bounds = []
    for k in direct:
        feats = road_layer(cell_fn, k)
        if layer_unavailable(feats):
            raise OSError(f"ceiling footprint inputs unavailable for {k}")
        if len(feats):
            rings = [ring for i, spec in enumerate(roads.bridge_specs(feats)) if spec is not None
                     for ring in roads.bridge_parts(feats, i)]
            if rings:
                bounds.extend(mapgeom.enu_bounds(feats, frame, rings).tolist())
    covered = fast._ef.roadsys_ceil_covered_box(box, bounds, pad)
    if covered is None:
        return keys, box
    return mapcells.cells_for_frame_box(frame, covered, CEIL_DISCOVERY_PAD_M), covered


def ceil_reach(cell_fn, keys):
    """m round a ceiling's box its decks are read (CEIL_EASE_M + 3.74 x the widest bridge's half width in cells keys
    as _ceil_inputs takes it: its spec's or its cross-section's; + CEIL_XY_TOL_M, less roads.NEAR_M), a function of the
    map round the cell alone."""
    import roads
    hw = 0.0
    for k in keys:
        feats = road_layer(cell_fn, k)
        if layer_unavailable(feats):
            raise OSError(f"ceiling width inputs unavailable for {k}")
        if not len(feats):
            continue
        xs = _xsec_extents(cell_fn, k) if XSEC else {}
        for i, sp in enumerate(roads.bridge_specs(feats)):
            if sp is not None:
                hw = max(hw, _ceil_half_width(sp, xs.get(feature(str(feats.ids[i])), 0.0)))
    return max(0.0, _ceil_map_reach(hw) - float(roads.NEAR_M))


def _snap_box(e, n):
    """The box (x0, y0, x1, y1) of the points (e, n) snapped out to CEIL_SNAP_M (ceil_of_cell's box)."""
    s = CEIL_SNAP_M
    return (float(np.floor(np.min(e) / s) * s), float(np.floor(np.min(n) / s) * s),
            float((np.floor(np.max(e) / s) + 1.0) * s), float((np.floor(np.max(n) / s) + 1.0) * s))


def ceil_of_cell(frame, cell_fn, key, box=None):
    """earthfast.RoadsysCeil of map cell key (in frame) for its points in box (x0, y0, x1, y1; None: the whole cell):
    its hand-over's ends and the decks that can reach the requested points. A bounded job reads cells around its
    box, expanded by the local deck widths. A whole-cell request reads its 3 x 3 neighbourhood (a point's
    ceiling is the same whichever caller asks, whatever its box), each deck's heights its chain's published solve. None
    when a cell cannot be read; the ends alone (their drop) when no bridge chains are at hand (DECKS_FN unset) or their
    read failed. Kept for good only when every read was complete; one made from a short read (a short chain's stand-in
    heights) answers for CEIL_SHORT_TTL_S, each use faulted (not kept), then is read again."""
    import heightmap
    import mapcells
    import revisit
    box = None if box is None else tuple(float(v) for v in box)
    mk = (_frame_key(frame), str(key), float(heightmap.SQUARE), box)
    with _ends_lock:
        got = _ceil_memo.get(mk)
        if got is not None and (got[1] or time.monotonic() - got[2] < CEIL_SHORT_TTL_S):
            CEIL_STATS["hits"] += 1
            if not got[1]:
                revisit.fault()             # (made from a short read: whoever builds on it is short too)
            return got[0]
    with revisit.scope() as read:
        if box is None:
            ends = ends_of_cell(frame, cell_fn, key)
            keys = [key, *key.neighbours()]
        else:
            # Only the job's ground and the ends that reach it. The rest of this cell's
            # neighbours can be cold even when every road serving the job is resident.
            ends = ends_for_box(frame, cell_fn, box)
        if ends is None:
            return None
        view = _decks_view(frame)
        if view is None:
            return ends.ceil([], [])
        import fast
        fast.require(CEIL_KERNEL, "roadsys_ceil_covered_box" if box is not None else "the ground under the decks")
        la0, lo0, la1, lo1 = _cell_bounds(key)
        bx, by, _ = frame.geodetic_to_enu(np.array([la0, la0, la1, la1]), np.array([lo0, lo1, lo0, lo1]), np.zeros(4))
        bounds = (float(np.min(bx)), float(np.min(by)), float(np.max(bx)), float(np.max(by)))
        try:
            if box is not None:
                inside = (max(bounds[0], box[0]), max(bounds[1], box[1]), min(bounds[2], box[2]), min(bounds[3], box[3]))
                keys, box = _ceil_discovery(frame, cell_fn, inside)
            r = ceil_reach(cell_fn, keys)
            pad = max(60., r)
            reg = (bounds[0] - pad, bounds[1] - pad, bounds[2] + pad, bounds[3] + pad)
            if box is not None:
                reg = (max(reg[0], box[0] - r), max(reg[1], box[1] - r), min(reg[2], box[2] + r), min(reg[3], box[3] + r))
            if reg[0] > reg[2] or reg[1] > reg[3]:
                got = ([], [])
            else:
                if box is not None:
                    import roads
                    keys = mapcells.cells_for_frame_box(frame, reg, roads.NEAR_M)
                got = _ceil_inputs(frame, cell_fn, keys, reg, view)
        except Exception as ex:             # (no ceiling rather than no ground: not kept)
            (log.debug if isinstance(ex, OSError) else log.warning)("roadsys ceiling: %s: %s", type(ex).__name__, ex)
            revisit.fault()
            got = None
    if got is None:             # (the drop alone, as structures has it: not kept)
        c = ends.ceil([], [])
        with _ends_lock:
            CEIL_STATS["short"] += 1
            _ceil_memo[mk] = (c, False, time.monotonic())
        return c
    c = ends.ceil(*got)
    if CEIL_DUMP and c.count():
        with open(os.path.join(CEIL_DUMP, f"ceil_{float(frame.lat0):.6f}_{float(frame.lon0):.6f}_{key.z}_{key.x}_{key.y}"
                           + ("" if box is None else "_%d_%d" % (int(box[0]), int(box[1]))) + ".rsce"),
                  "wb") as f:
            f.write(c.input())
    with _ends_lock:
        CEIL_STATS["built"] += 1
        CEIL_STATS["decks"] += int(c.count())
        if not read.complete:
            CEIL_STATS["short"] += 1
        _ceil_memo.pop(mk, None)
        _ceil_memo[mk] = (c, bool(read.complete), time.monotonic())
        while len(_ceil_memo) > CEIL_CELLS_KEPT:
            _ceil_memo.pop(next(iter(_ceil_memo)))
    return c


def ground_cut(frame, cell_fn, la, lo, z, box=None, pre=None):
    """The physics ground at the points (la, lo) from its ground z there (geodetic m), in frame: lowered under the first
    metres of the decks' ground ends (BNE_ROADSYS=structures: handover_drop) and, under surface, nowhere over a deck's
    soffit less 0.3 m (ceil_of_cell); z itself in any other mode. Each point by its own map cell's neighbourhood.
    box (frame x0, y0, x1, y1): the extent every query of the caller's job lies in (a block's, a road tile's), the
    ceilings' read box with the points': one ceiling per cell for the whole job instead of one per query's points
    (a road geotile's ~25 ground queries built ~7 ceilings, each its own read of the bridge chains: 0.5 s apiece,
    Baltimore 2026-11-26). A ceiling's value at a point is the same whichever box read it (ceil_of_cell), so the
    ground is too (shown byte for byte with whole-cell boxes, wg1126). pre(la, lo) (666): the ground before the cut, from
    and whose .seat (deckseat.Seat) raises the ground the hand-over's plan seats; None: no seat."""
    z = np.asarray(z, np.float64)
    if not STRUCTURES or not z.size:
        return z
    if not CEIL:
        return z - handover_drop(frame, cell_fn, la, lo)
    import mapcells
    shape = z.shape
    la = np.asarray(la, np.float64).ravel()
    lo = np.asarray(lo, np.float64).ravel()
    zf = z.ravel().copy()
    e, n, _u = frame.geodetic_to_enu(la, lo, 0.0)
    e = np.ascontiguousarray(np.asarray(e, np.float64).ravel())
    n = np.ascontiguousarray(np.asarray(n, np.float64).ravel())
    ok = np.isfinite(la) & np.isfinite(lo)
    xs, ys = mapcells.cells_xy(np.where(ok, la, 0.0), np.where(ok, lo, 0.0))
    code = (xs << 32) | ys
    groups = {}
    for c in np.unique(code[ok]).tolist():      # (each cell's points in their order, the cells as str() sorts them)
        groups[mapcells.CellKey(mapcells.ZOOM, c >> 32, c & 0xFFFFFFFF)] = np.flatnonzero(ok & (code == c))
    cut = 0
    for k in sorted(groups, key=str):
        idx = groups[k]
        if box is None:
            c = ceil_of_cell(frame, cell_fn, k, _snap_box(e[idx], n[idx]))
        else:
            c = ceil_of_cell(frame, cell_fn, k, _snap_box(
                np.array([float(np.min(e[idx])), float(np.max(e[idx])), float(box[0]), float(box[2])]),
                np.array([float(np.min(n[idx])), float(np.max(n[idx])), float(box[1]), float(box[3])])))
        if c is None:
            continue
        before = zf[idx]
        after = c.ground(np.ascontiguousarray(e[idx]), np.ascontiguousarray(n[idx]), np.ascontiguousarray(before))
        zf[idx] = after
        cut += int((after < before).sum())
    # (666: the abutment's seat, the hand-over's own plan, deckseat.Seat: pre.seat, the caller's; the terrain block's
    # applies it over its whole lattice after its calls are in, so its gen's pre has none)
    seat = getattr(pre, "seat", None) if pre is not None else None
    if seat is not None:
        zf = zf + np.where(ok, seat.raise_at(e, n), 0.0)
    HANDOVER_STATS["points"] += int(la.size)
    CEIL_STATS["cut"] += cut
    return zf.reshape(shape)


def ground_lowering(frame, cell_fn, la, lo, z, box=None, pre=None):
    """m ground_cut lowers the ground z at the points (la, lo) by (the hand-over's lattice: a node lowered by the drop
    or the ceiling is the deck's there, roadsys handover.rs zone). box: ground_cut's."""
    z = np.asarray(z, np.float64)
    if not CEIL:
        return handover_drop(frame, cell_fn, la, lo).reshape(z.shape) if z.size else z * 0.0
    return z - ground_cut(frame, cell_fn, la, lo, z, box, pre)


# ------------------------------------------------------------------------- M4 surface: decks from the road faces

DECK_WINDOW_M = 600.0       # m round the tile's box its decks' read reaches (their lane programs: taper reads 400 m)
DECK_STATS = {"tiles": 0, "built": 0, "faces": 0, "runs": 0, "fallback": 0, "short": 0, "short_cell": 0, "short_max": 0,
              "errors": 0, "cells": 0,
              "kernel_s": 0.0, "read_s": 0.0}
DECK_DUMP = os.environ.get("ROADSYS_DECK_DUMP") or None     # (tools only: each tile's decks written there)
DECK_INPUTS = os.environ.get("ROADSYS_DECK_INPUTS") or None  # (tools only: each tile's decks' whole input, `roadsys decks`)
DECK_KEEP_M = 30.0          # m round the tile's box its decks' faces are built (native/roadsys deck.rs KEEP_M)
DECK_LINES_M = 50.0         # m round the box today's deck heights are read (KEEP_M + EXT_M + some)
K_STRIP = 9                 # deck.rs K_STRIP: a parapet's base, the slab's top only
K_MEDIAN = 10               # deck.rs K_MEDIAN: the filled gap to a twin deck, the slab's top only, thin
MEDIAN_DEPTH_M = 0.04       # m of drawn depth a twin gap's fill takes (its slab ~2 cm: below the envelope's own band)
DECK_GROUND_M = 300.0       # m round the tile's box the decks' build reads the ground (farther: that box's edge)


def _style_of(country, lon):
    """The marking style tuple RoadsysSegments takes (build_tile's)."""
    import markings
    st = markings.style(country, lon)
    return (st.centre, st.left_edge or "", float(st.w), float(st.w_motorway), float(st.edge), float(st.edge_motorway),
            tuple(map(float, st.centre_urban)), tuple(map(float, st.lane_urban)), tuple(map(float, st.lane_motorway)),
            bool(st.double_centre_urban))


def _clip_boxes(boxes, w):
    out = []
    for b in boxes:
        c = [max(b[0], w[0]), max(b[1], w[1]), min(b[2], w[2]), min(b[3], w[3])]
        if c[0] <= c[2] and c[1] <= c[3]:
            out.append(c)
    return out


def _deck_read(frame, cell_fn, box, style, tile_box=None, features=None, layers=None):
    """Return segments, topology boxes, cell keys and profile feature IDs for a complete deck read.
    Seed it with the roads in box, optionally restricted to selected features. Its outer limit is
    the drawing tile's normal window. Return None on a short read, raise CellBudgetExceeded at a fixed limit."""
    import fast
    import mapcells
    import revisit
    cc = _cells_for(cell_fn)
    layers = {} if layers is None else layers
    tile = box if tile_box is None else tile_box
    w = [tile[0] - DECK_WINDOW_M, tile[1] - DECK_WINDOW_M, tile[2] + DECK_WINDOW_M, tile[3] + DECK_WINDOW_M]
    wcells = _cells_of_boxes(frame, [w])
    cells = _cells_of_boxes(frame, [[box[0] - 60, box[1] - 60, box[2] + 60, box[3] + 60]])
    seen = set()
    for _r in range(MAX_ROUNDS):
        for k in sorted(cells - seen, key=str):
            if layer_unavailable(_road_layer(cell_fn, k, layers)):
                revisit.fault()
                with _memo_lock:
                    DECK_STATS["short_cell"] += 1
                return None
        seen |= cells
        tables = [cc.table(k, layers) for k in sorted(cells, key=str)]
        areas, fit = _areas(AREAS_MD_FN() if AREAS_MD_FN is not None else None, cells, frame)
        segs = _segments(tables, frame, style, areas, fit)
        select = {} if features is None else {"features": features}
        boxes, fids, _counts, _cpu = fast._ef.roadsys_reads(segs, list(map(float, box)), CUT, True, **select)
        boxes = _clip_boxes(boxes, w)
        need = (_cells_of_boxes(frame, boxes) | _copy_cells(tables, fids)) & wcells
        missing = need - cells
        if not missing:
            if features is not None:
                segs = _segments(tables, frame, style, areas, fit, set(fids))
            return segs, boxes, sorted(cells, key=str), {feature(fid) for fid in fids}
        if len(cells | need) > MAX_CELLS:
            with _memo_lock:
                DECK_STATS["short_max"] += 1
            raise mapcells.CellBudgetExceeded("deck topology exceeds its cell limit")
        cells |= need
    raise mapcells.CellBudgetExceeded("deck topology exceeds its read-round limit")


def deck_faces(frame, exact, bridges, cells, country=None):
    """The road system's deck faces of a tile (_deck_faces)."""
    return _deck_faces(frame, exact, bridges, cells, country, None)


def deck_tops(frame, exact, bridges, country, end_box, features):
    """Clipped drawn tops and their bridge profile signature for the calling build."""
    import fast
    raw = {}
    _deck_faces(frame, exact, bridges, None, country, raw, end_box, features)
    r = raw.get("raw", "short")
    if r is None:
        out = ("none",)
    elif isinstance(r, str):
        out = (r,)
    else:
        V, T, K, bounds = r
        quad = getattr(exact, "quad", bounds)
        sel = ~np.isin(K, (K_STRIP, K_MEDIAN))
        if not sel.any():
            out = ("none",)
        else:
            uv = np.zeros((len(V), 2), np.float64)
            xyz, _uv, clipped, _src = fast._ef.clip_tris_convex(np.ascontiguousarray(V), uv, np.ascontiguousarray(T[sel]),
                                                                np.ascontiguousarray(quad), True)
            out = ("ok", np.asarray(xyz, np.float64), np.asarray(clipped, np.int64))
    return (*out, raw.get("chains", ""))


def _deck_faces(frame, exact, bridges, cells, country, raw_out, end_box=None, features=None):
    """BNE_ROADSYS=surface: the decks of the tile box exact (x0, y0, x1, y1, in frame) from the road system's own
    faces (native/roadsys deck.rs) as roads.build_tile chunks: ([chunk], {map features drawn so}), or None (no deck
    here, or today's decks: a read short, the kernel failing). Chunks: per material the deck's top ("tri" chunks,
    "deck_z" today's heights flat across, "deck_depth" the structure's drawn depth: its slab's share, roadmesh.deck's
    faces; the first carries the parapet runs, "deck_runs"), the parapets' base strips ("rs_slab": the slab's top only) and the
    markings ("rs_mark")."""
    if raw_out is not None:
        raw_out["raw"] = "short"         # (666: deck_tops' until the kernel's faces are in)
    import fast
    import mapcells
    import pools
    import roadmesh
    import roads
    import dnp
    import roadsurf3
    fast.require(SURFACE_KERNEL, "roadsys_decks")
    cell_fn = getattr(bridges, "cell_fn", None)
    if cell_fn is None:
        return None
    x0, y0, x1, y1 = map(float, exact)
    m = DECK_LINES_M
    profile_box = (x0 - m, y0 - m, x1 + m, y1 + m)

    def profiles(cells, **selection):
        return [(fid, sp, np.asarray(xy, np.float64), np.asarray(z, np.float64))
                for fid, sp, xy, z, _lon in bridges.parts(cells, profile_box, **selection)
                if len(xy) >= 2 and np.isfinite(z).all()]

    # A regular road tile may return early without reading its topology.
    if end_box is None:
        got = profiles(cells)
        if not got:
            if raw_out is not None:
                raw_out["raw"] = None
            return None
    with _memo_lock:
        DECK_STATS["tiles"] += 1
    t0 = time.perf_counter()
    layers = {}
    if features is not None:
        fast.require(670, "roadsys_reads(features=)")
    try:
        _la, _lo, _u = frame.enu_to_geodetic(np.array([(x0 + x1) / 2]), np.array([(y0 + y1) / 2]), 0.0)
        read = _deck_read(frame, cell_fn, exact if end_box is None else end_box,
                          _style_of(country, float(np.asarray(_lo).reshape(-1)[0])), exact, features, layers)
    except mapcells.CellBudgetExceeded:
        if raw_out is not None:
            raw_out["raw"] = "budget"
        read = None
    except pools.Abandoned:
        raise
    except Exception as ex:
        log.warning("roadsys decks: read: %s: %s", type(ex).__name__, ex)
        read = None
    t1 = time.perf_counter()
    if read is None:
        with _memo_lock:
            DECK_STATS["short"] += 1
        return None
    segs, boxes, keys, dependencies = read
    ncells = len(keys)
    if end_box is not None:
        cells = [layers[k] for k in keys]
        if any(f is None for f in cells):
            return None
        got = profiles(cells, features=dependencies)
        if not got:
            raw_out["raw"] = None
            return None
    lines = [(feature(fid), np.ascontiguousarray(np.c_[xy[:, :2], z], np.float64)) for fid, _sp, xy, z in got]
    skew_inputs = [] if raw_out is not None else None
    skews = []         # (the skewed ends the build matched: the ground roads' ends are cut along them too)
    region = (x0 - DECK_KEEP_M, y0 - DECK_KEEP_M, x1 + DECK_KEEP_M, y1 + DECK_KEEP_M)
    quad = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    gb = (x0 - DECK_GROUND_M, y0 - DECK_GROUND_M, x1 + DECK_GROUND_M, y1 + DECK_GROUND_M)

    def ground(e, n):
        # (the ground near the tile only: a point farther out takes the ground at its nearest point of that box; only
        # the decks' faces near the tile are kept, their heights today's decks')
        e = np.clip(np.asarray(e, np.float64), gb[0], gb[2])
        n = np.clip(np.asarray(n, np.float64), gb[1], gb[3])
        return np.asarray(bridges._ground(np.column_stack((e, n))), np.float64)
    if SKEW:
        fast.require(670, "roadsys_decks(skew_query=)")
    try:
        kw = {"dump": os.path.join(DECK_INPUTS, f"decks_{float(frame.lat0):.6f}_{float(frame.lon0):.6f}.rsdk")} if DECK_INPUTS else {}
        if SKEW:
            def skew_query(boxes):
                got = tile_skews(frame, cell_fn, region, boxes, skew_inputs, layers)
                skews[:] = got or []
                return got
            kw["skew_query"] = skew_query
        (V, T, K, F, D, feats, runs, MV, MT, MC, fallback, js) = fast._ef.roadsys_decks(
            segs, quad, ground, lines, CUT, [list(map(float, b)) for b in boxes], **kw)
    except OSError as ex:
        import revisit
        revisit.fault()
        log.debug("roadsys decks: %s", ex)
        with _memo_lock:
            DECK_STATS["short"] += 1
        return None
    except pools.Abandoned:
        raise
    except Exception as ex:
        with _memo_lock:
            DECK_STATS["errors"] += 1
        log.warning("roadsys decks: %s: %s", type(ex).__name__, ex)
        return None
    t2 = time.perf_counter()
    if raw_out is not None:
        import hashlib
        chains = hashlib.sha256(repr((tuple(map(str, keys)), sorted(dependencies), skew_inputs)).encode())
        for fid, shape, digest in sorted((fid, line.shape, hashlib.sha256(line).digest()) for fid, line in lines):
            chains.update(repr((fid, shape)).encode())
            chains.update(digest)
        raw_out["chains"] = chains.hexdigest()
        raw_out["raw"] = (np.asarray(V, np.float64), np.asarray(T, np.int64), np.asarray(K, np.int64),
                          np.asarray(quad, np.float64))
    with _memo_lock:
        DECK_STATS["built"] += 1
        DECK_STATS["cells"] += ncells
        DECK_STATS["read_s"] += t1 - t0
        DECK_STATS["kernel_s"] += t2 - t1
        DECK_STATS["fallback"] += len(fallback)
    if raw_out is not None:
        return None  # The seat consumes only the native top faces, without assembling the road mesh.
    spec_of, depth_of = {}, {}
    dd = getattr(bridges, "depth_of", None)
    for fid, sp, _xy, _z in sorted(got, key=lambda g: str(g[0])):
        f = feature(fid)
        spec_of.setdefault(f, sp)
        if dd is not None:
            depth_of[f] = max(depth_of.get(f, 0.0), float(dd(fid)))
    if len(fallback):
        log.debug("roadsys decks: today's decks for %s (no deck heights near the tile)", fallback)
    covered = sorted({feats[i] for i in set(np.asarray(F, np.int64).tolist()) if i >= 0} - set(fallback))
    if not len(T) or not covered:
        return None
    V, T = np.asarray(V, np.float64), np.asarray(T, np.int64)
    K, F, D = np.asarray(K, np.int64), np.asarray(F, np.int64), np.asarray(D, np.float64)
    box_poly = np.asarray(quad, np.float64)
    uv_all = np.column_stack((V[:, 0] / roadmesh.DECK_TOP_TILE_M, V[:, 1]))
    default_depth = max(depth_of.values()) if depth_of else roads.DECK_FULL_DEPTH
    out = []
    groups = {}
    for i in range(len(T)):
        f = feats[F[i]] if F[i] >= 0 else None
        sp = spec_of.get(f) if f is not None else None
        if sp is None:
            sp = spec_of[min(spec_of)]
        depth = depth_of.get(f, 0.0) if f is not None else 0.0
        if not depth > 0.0:
            depth = float(D[i]) if D[i] > 0 else default_depth
        look = roads._deck_look(sp)
        if K[i] == K_MEDIAN:        # (a twin's filled gap: a thin slab, no walls between the twins' slabs)
            depth = MEDIAN_DEPTH_M
        key = ("strip" if K[i] in (K_STRIP, K_MEDIAN) else "top", look["m"], look["tl"], look["p"], round(depth, 3))
        groups.setdefault(key, []).append(i)
    for key in sorted(groups):
        kind, mat, tl, prio, depth = key
        sel = np.asarray(groups[key], np.int64)
        xyz, uv, clipped, _src = fast._ef.clip_tris_convex(np.ascontiguousarray(V), np.ascontiguousarray(uv_all),
                                                           np.ascontiguousarray(T[sel]), box_poly, True)
        xyz, clipped = np.asarray(xyz, np.float64), np.asarray(clipped, np.int64)
        if not len(clipped):
            continue
        if kind == "strip":
            ch = roadsurf3._tri_chunk(xyz[:, :2], np.asarray(uv, np.float64), clipped, roadmesh.DECK_SIDE, 10.0, prio,
                                      "base")
            ch["rs_slab"] = True
        else:
            ch = roadsurf3._tri_chunk(xyz[:, :2], np.asarray(uv, np.float64), clipped, mat, tl, prio, "base")
        ch.update(fixed=True, deck_z=xyz[np.unique(clipped), 2], deck_depth=float(depth), rs_face=True)
        out.append(ch)
    if not out:
        return None
    # the parapets: on the free edges' base strips (their outer lines), clipped to the box after the whole run
    runs_out = []
    for pts, nrm, closed, _fi in runs:
        pts, nrm = np.asarray(pts, np.float64), np.asarray(nrm, np.float64)
        if len(pts) < 2:
            continue
        full = np.column_stack((pts[:, :2], pts[:, 2], nrm))
        if closed:
            full = np.vstack((full, full[:1]))
        ends = [] if closed else [tuple(map(float, full[0, :2])), tuple(map(float, full[-1, :2]))]
        for r in roads.clip_polyline(full, x0, y0, x1, y1):
            r = np.asarray(r, np.float64)
            if len(r) < 2:
                continue
            o = r[:, 3:5] / np.maximum(dnp.hypot(r[:, 3], r[:, 4]), 1e-9)[:, None]
            runs_out.append(dict(edge=r[:, :2], z=r[:, 2], out=o, mid=r[:, :2],
                                 inner=r[:, :2] - o * roadmesh.PARAPET_W,
                                 line=r[:, :2] - o * (roadmesh.PARAPET_W * 0.5), ends=list(ends), nose=False, v=None))
    out[0]["deck_runs"] = runs_out
    out[0]["rs_skews"] = list(skews)       # (627: the ground roads' ends there cut along them too, roads.py)
    # the markings on the decks' faces
    MV, MT, MC = np.asarray(MV, np.float64), np.asarray(MT, np.int64), np.asarray(MC, np.int64)
    for colour in sorted(set(MC.tolist())):
        sel = MT[MC == colour]
        mat = "line_yellow" if colour == 1 else "line_white"
        xyz, uv, clipped, _src = fast._ef.clip_tris_convex(
            np.ascontiguousarray(MV), np.ascontiguousarray(np.column_stack((MV[:, 0], MV[:, 1]))),
            np.ascontiguousarray(sel), box_poly, True)
        xyz, clipped = np.asarray(xyz, np.float64), np.asarray(clipped, np.int64)
        if not len(clipped):
            continue
        ch = roadsurf3._tri_chunk(xyz[:, :2], np.zeros((len(xyz), 2)), clipped, mat, 10.0, 30, "mark")
        ch.update(fixed=True, deck_z=xyz[np.unique(clipped), 2], rs_mark=True)
        out.append(ch)
    st_ = json.loads(js)
    with _memo_lock:
        DECK_STATS["faces"] += int(st_.get("faces", 0))
        DECK_STATS["runs"] += len(runs_out)
    if DECK_DUMP:               # (probes: what each tile's decks took)
        with open(os.path.join(DECK_DUMP, f"decks_{float(frame.lat0):.6f}_{float(frame.lon0):.6f}.json"), "w", encoding="utf-8") as f:
            json.dump({"stats": st_, "covered": sorted(covered), "fallback": list(fallback), "feats": list(feats),
                       "lines": [(fid, xy.round(2).tolist(), z.round(3).tolist()) for fid, _sp, xy, z in got],
                       "runs": [np.asarray(p, np.float64).round(3).tolist() for p, _n, _c, _f in runs],
                       "faces": {"v": V.round(3).tolist(), "t": T.tolist(), "k": K.tolist(), "f": F.tolist()}}, f)
    log.debug("roadsys decks: %s, %d chunks, read %.0f ms (%d cells), kernel %.0f ms", js, len(out),
              (t1 - t0) * 1e3, ncells, (t2 - t1) * 1e3)
    return out, set(covered)
