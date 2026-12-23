"""Road markings by country (the user, 2026-10-28: "revamp the road markings system ... as accurate and detailed as
possible ... official government resources on how they mark lanes"): line colours, widths and dash patterns from the
national manuals, summed up in docs/research/2026-10-28-road-markings-standards.md (MUTCD 11th ed., TSRGD / Traffic Signs
Manual ch. 5, RMS, IISR, MLIT, AS 1742.2), and the broken lines cut into real dashes (earthfast.dash_pieces) instead of
the stock dashed decal (3 m of paint and 9 m of a grey smear, its cycle restarting at every tile's edge).

style(country, lon) -> a Style; roads.extras draws the lines with it. Pure.
"""
from collections import namedtuple

import numpy as np  # noqa: F401  (used by markrules.rs)

import fast
import dnp  # noqa: F401  (used by markrules.rs)

# colour: the centre line's material; widths in m; patterns (dash, gap) in m. centre_rural / centre_urban: the centre
# line of a two-way road (None: solid); lane_* the lines between lanes of one direction; edge: the edge line's width;
# left_edge: the material of a one-way carriageway's left edge (the Americas' yellow) or None (white like the right);
# double_centre_urban: a town's two-way road gets a double solid centre line (the US practice on arterials) instead of
# a broken one; double_gap: the space between the two lines of a double line; edge_pattern: a broken edge line (dash,
# gap) off the main roads; warning: the broken line in place of a double solid one on a narrow road; w_urban: a line's
# width in town (else w).
Style = namedtuple("Style", "centre w w_motorway edge edge_motorway centre_rural centre_urban lane_rural lane_urban "
                            "lane_motorway left_edge double_centre_urban double_gap min_centre_m edge_classes ladder "
                            "edge_pattern warning w_urban", defaults=(None, False, None, None, None))

_US = Style(centre="line_yellow", w=0.12, w_motorway=0.15, edge=0.12, edge_motorway=0.15,
            centre_rural=(3.05, 9.14), centre_urban=(3.05, 9.14), lane_rural=(3.05, 9.14), lane_urban=(3.05, 9.14),
            lane_motorway=(3.05, 9.14), left_edge="line_yellow", double_centre_urban=True, double_gap=0.12,
            min_centre_m=4.9,
            # edge lines on arterials (MUTCD 3B.10: rural arterials 20 ft and wider); local and collector roads mostly
            # have none (PEMA 6-inch aerials, Lancaster County, 2026-10-28: tertiary roads with a centre line only)
            edge_classes=frozenset({"motorway", "trunk", "primary", "secondary"}), ladder=True)
# Canada: centre lines 3 / 6 m; lane lines 3 / 9 m (Ontario's Hwy 417 measured 2.7 / 9.7 m on the aerials, the
# real-lane-changes-exits study 2026-11-19; was 3 / 6)
_CA = _US._replace(centre_rural=(3.0, 6.0), centre_urban=(3.0, 6.0), lane_rural=(3.0, 9.0), lane_urban=(3.0, 9.0),
                   lane_motorway=(3.0, 9.0))
_GB = Style(centre="line_white", w=0.10, w_motorway=0.15, edge=0.15, edge_motorway=0.20,
            centre_rural=(3.0, 6.0), centre_urban=(2.0, 4.0), lane_rural=(2.0, 7.0), lane_urban=(1.0, 5.0),
            lane_motorway=(2.0, 7.0), left_edge=None, double_centre_urban=False, double_gap=0.175, min_centre_m=5.5)
# Hong Kong: the Transport Department's Transport Planning and Design Manual, Volume 3 chapter 5 (August 2026 edition),
# section 5.4.2. Lane lines as Britain's: RM 1101 1 / 5 m under 70 km/h, RM 1102 2 / 7 m at 70 km/h or more (table
# 5.4.2.1). One centre line, RM 1103 3 / 5 m (table 5.4.2.2). Every line 100 mm, the continuous edge line too (RM 1109,
# table 5.4.2.7). The double white lines' sizes are in its figures only: Britain's gap stays.
_HK = _GB._replace(w_motorway=0.10, edge=0.10, edge_motorway=0.10, centre_rural=(3.0, 5.0), centre_urban=(3.0, 5.0))
_DE = Style(centre="line_white", w=0.12, w_motorway=0.15, edge=0.12, edge_motorway=0.30,
            centre_rural=(6.0, 12.0), centre_urban=(3.0, 6.0), lane_rural=(6.0, 12.0), lane_urban=(3.0, 6.0),
            lane_motorway=(6.0, 12.0), left_edge=None, double_centre_urban=False, double_gap=0.12, min_centre_m=5.5)
_FR = Style(centre="line_white", w=0.12, w_motorway=0.15, edge=0.15, edge_motorway=0.225,
            centre_rural=(3.0, 10.0), centre_urban=(1.5, 5.0), lane_rural=(3.0, 10.0), lane_urban=(1.5, 5.0),
            lane_motorway=(3.0, 10.0), left_edge=None, double_centre_urban=False, double_gap=0.12, min_centre_m=5.5)
# Sweden. Lengths: TSFS 2010:171 2 kap. 3, 6, 8 §§ (M1 3 m, M2 1 m, M3 9 m); gaps: Vägmärkesförordningen 2007:90 4 kap.
# (M1 1:3, in town 1:1; M2 1:2; M3 3:1); double lines: their gap the line's width (18, 21 §§). Widths and where: VGU 2024
# 12.2.1, tables 12.4-12.9 (TRVINFRA-00396, remiss version 0.9, 2024-07-01): rural 0.15, town 0.10, motorway edge solid
# 0.30. Its 0.10 on rural roads under 2000 vehicles a day is not here: no traffic counts. Below 5.5 m no centre line.
_SE = Style(centre="line_white", w=0.15, w_motorway=0.15, edge=0.15, edge_motorway=0.30,
            centre_rural=(3.0, 9.0), centre_urban=(3.0, 3.0), lane_rural=(3.0, 9.0), lane_urban=(3.0, 3.0),
            lane_motorway=(3.0, 9.0), left_edge=None, double_centre_urban=False, double_gap=0.15, min_centre_m=5.5,
            edge_pattern=(1.0, 2.0), warning=(9.0, 3.0), w_urban=0.10)
# M6, the line between a bus lane and the others (TSFS 2010:171 2 kap. 11 §: 3.0 m dashes, 0.20, 0.30 or 0.40 m wide and
# at least the width of the stretch's M1; its gaps 3.0 m, VGU 2024 figure 12.2.1.3.6-1)
M6_W, M6_PATTERN = 0.20, (3.0, 3.0)
MIN_LANE_M = 2.75           # no line leaving a lane narrower than the least VGU 2024 allows (K233046; K233040: under 5.5 m none)
WARNING_BELOW_M = 6.5       # a narrower road has a warning line, not a double solid one (TSFS 2010:171 2 kap. 7 §)
# a 2+1 road (VGU 2024 table 12.5, K237686): no centre line, a solid left edge line each side of the barrier, its outer
# edge at least 0.20 m from it (the model's posts are 0.04 m a side), and a solid right edge line
BARRIER_LINE_W, BARRIER_LINE_M, MOTESFRI_EDGE_W = 0.30, 0.04 + 0.20 + 0.15, 0.20
# Poland. Rozporządzenie MI z 3.07.2003 w sprawie szczegółowych warunków technicznych dla znaków i sygnałów drogowych oraz
# urządzeń bezpieczeństwa ruchu drogowego i warunków ich umieszczania na drogach (t.j. Dz.U. 2019 poz. 2311), załącznik
# nr 2: pt 1 permanent markings are white (yellow only for temporary ones); P-1/P-2a 0.12 m; P-1a 4 + 8 m where the
# limit is over 70 km/h (2.2.1.1), P-1b 2 + 4 m up to 70 km/h (2.2.1.2): Poland picks by the speed limit, approximated
# here as rural / urban; no lane-separation line on a two-way carriageway narrower than 5.80 m (2.2.1); P-4 is two
# 0.12 m lines; P-7d edge line 0.12 m (2.2.2.2), P-7b 0.24 m on motorways, expressways and dual carriageways.
_PL = Style(centre="line_white", w=0.12, w_motorway=0.12, edge=0.12, edge_motorway=0.24,
            centre_rural=(4.0, 8.0), centre_urban=(2.0, 4.0), lane_rural=(4.0, 8.0), lane_urban=(2.0, 4.0),
            lane_motorway=(4.0, 8.0), left_edge=None, double_centre_urban=False, double_gap=0.12, min_centre_m=5.8)
_NL = _DE._replace(centre_rural=(3.0, 9.0), lane_rural=(3.0, 9.0), lane_motorway=(3.0, 9.0), edge_motorway=0.20)
_JP = Style(centre="line_white", w=0.15, w_motorway=0.15, edge=0.15, edge_motorway=0.20,
            centre_rural=(5.0, 5.0), centre_urban=(5.0, 5.0), lane_rural=(6.0, 9.0), lane_urban=(5.0, 5.0),
            lane_motorway=(8.0, 12.0), left_edge=None, double_centre_urban=False, double_gap=0.12, min_centre_m=5.5)
_AU = Style(centre="line_white", w=0.10, w_motorway=0.15, edge=0.12, edge_motorway=0.15,
            centre_rural=(3.0, 9.0), centre_urban=(3.0, 9.0), lane_rural=(3.0, 9.0), lane_urban=(3.0, 9.0),
            lane_motorway=(3.0, 9.0), left_edge=None, double_centre_urban=False, double_gap=0.12, min_centre_m=5.5)
# the manuals' fallback: white centre lines 3 / 6 in towns and 6 / 12 out of them (or yellow where the country paints
# them yellow), lanes 3 / 9
_WHITE = Style(centre="line_white", w=0.12, w_motorway=0.15, edge=0.15, edge_motorway=0.20,
               centre_rural=(6.0, 12.0), centre_urban=(3.0, 6.0), lane_rural=(3.0, 9.0), lane_urban=(3.0, 9.0),
               lane_motorway=(3.0, 9.0), left_edge=None, double_centre_urban=False, double_gap=0.12, min_centre_m=5.5)
_YELLOW = _WHITE._replace(centre="line_yellow")
# Norway: the line next to oncoming traffic is yellow on a divided road too (the left edge of each carriageway, both
# sides of a median barrier: E6 at Vist, Mapillary 871850046696980; the user's report, 2026-11-17)
_NO = _YELLOW._replace(left_edge="line_yellow")

STYLES = {"US": _US, "CA": _CA, "GB": _GB, "IE": _GB, "IM": _GB, "JE": _GB, "GG": _GB, "DE": _DE, "AT": _DE,
          "CH": _DE, "LI": _DE, "LU": _DE, "FR": _FR, "MC": _FR, "BE": _FR, "NL": _NL, "JP": _JP, "AU": _AU, "NZ": _AU,
          "SE": _SE, "NO": _NO, "HK": _HK, "PL": _PL}
# where centre lines are yellow (outside the US and Canada): the Americas, Norway, Finland, South Korea, China, Taiwan,
# Thailand (research table 4.4)
YELLOW_CENTRE = {"MX", "GT", "BZ", "HN", "SV", "NI", "CR", "PA", "CU", "DO", "HT", "PR", "JM", "BS", "TT", "CO", "VE",
                 "EC", "PE", "BO", "CL", "AR", "UY", "PY", "BR", "GY", "SR", "NO", "FI", "KR", "CN", "TW", "TH"}


_mk_api = None
_mk_ctx = None


def _mk_native():
    global _mk_api, _mk_ctx
    import sys
    fast.require(703, "road marking rules")
    if getattr(fast._ef, "MARK_RULES_ABI", None) != 1:
        raise RuntimeError("Rebuild earthfast for road marking rules")
    _mk_ctx = sys.modules[__name__]
    _mk_api = fast._ef
    return _mk_api


def style(country=None, lon=None):
    """The marking Style of a country (ISO 3166-1 alpha-2); unknown: by longitude (the Americas yellow, else white)."""
    return (_mk_api or _mk_native()).mk_style(_mk_ctx, country, lon)


def dashes(pts, pattern, phase=0.0):
    """The dashes of a broken line along pts (k, 3): [(m, 3) arrays], pattern (dash, gap) m, its cycle starting phase
    m before pts[0] (earthfast.dash_pieces)."""
    return (_mk_api or _mk_native()).mk_dashes(_mk_ctx, pts, pattern, phase)


def _count(v):
    return (_mk_api or _mk_native()).mk_count(_mk_ctx, v)


def _vals(v):
    return (_mk_api or _mk_native()).mk_vals(_mk_ctx, v)


def _no_change(a, b):
    """change:lanes values of two neighbouring lanes (a left of b, in their travel direction): is crossing between
    them not allowed? (only_left / not_right on a, only_right / not_left on b, or no)"""
    return (_mk_api or _mk_native()).mk_no_change(_mk_ctx, a, b)


_BUS_LANE = {"designated", "yes"}


def _bus_flags(osm, n, *keys):
    """Which of n lanes (left to right in their travel direction) are bus lanes, from the first of keys whose value
    has n entries (bus:lanes / psv:lanes, designated or yes), else None."""
    return (_mk_api or _mk_native()).mk_bus_flags(_mk_ctx, osm, n, keys)


def _bus_boundary(flags, a, b):
    """"bus" (a solid line, but Sweden's M6) where a bus lane meets a general lane (the two flags differ), else False."""
    return (_mk_api or _mk_native()).mk_bus_boundary(_mk_ctx, flags, a, b)


def lane_plan(osm, two_way, drive, lanes, left_hand=False):
    """The lines across a carriageway from OpenStreetMap's lane tags (osm: {key: value} of railtags.LANE_COLUMNS, may
    be empty): [(offset m, left of the line's direction, positive left; role, solid)]. role: "centre" (between the
    directions), "twltl" (a two-way turn lane's edge: solid outside, broken inside), "lane" (between lanes of one
    direction). solid: for "lane" True / False; for "centre" None (broken), "double", "solid_right" / "solid_left" (the
    side that may not pass); for "twltl" the through lanes' side (+1 left, -1 right). Without lane tags: None
    (roads.extras' own count). Pure."""
    return (_mk_api or _mk_native()).mk_lane_plan(_mk_ctx, osm, two_way, drive, lanes, left_hand)


GORE_MAJOR = {"motorway", "trunk"}
GORE_MIN_M, GORE_MAX_M = 0.4, 9.0       # the gap between the two edges where the gore is painted (beyond: the nose)
GORE_STEP_M = 12.0                      # m between stripes (MUTCD practice on freeways: 20-50 ft)
GORE_REACH_M = 300.0                    # m of the ramp looked along from the shared end
GORE_W = 0.30                           # stripe width (MUTCD 3B.25: at least 12 in at 45 mph and over)
GORE_CHANNEL_W = 0.20                   # the channelizing line (wide: 8 in)


def _nearest(poly, p):
    return (_mk_api or _mk_native()).mk_nearest(_mk_ctx, poly, p)


def _resample(pts, step):
    return (_mk_api or _mk_native()).mk_resample(_mk_ctx, pts, step)


def gores(roads_):
    """The painted gores where a one-way ramp (spec.link) leaves or joins a motorway / trunk carriageway at a shared
    end: [(kind, width, line (2+, 3))] with kind "stripe" (an arm of a chevron across the wedge between the two edges,
    every GORE_STEP_M where the gap is GORE_MIN_M .. GORE_MAX_M), "channel" (the ramp's edge along it, wide) and "fill"
    (width: half widths per point of the wedge's middle line: it is paved) and "channel" (the ramp's edge along it, wide). roads_:
    build_tile's (fid, spec, centreline (k, 3), lon). Pure."""
    return (_mk_api or _mk_native()).mk_gores(_mk_ctx, roads_)


# Sweden's give-way line M14: "ska utföras där märke B1, väjningsplikt, är uppsatt", triangles 0.70 m high on a base of
# 0.50 m, 0.50 m apart (TSFS 2010:171 4 kap. 5, 7 §§), at least 1.0 m from the crossing road's edge (VGU 2024 12.2.1.4.2)
M14_H, M14_BASE, M14_GAP, M14_KERB_M = 0.70, 0.50, 0.50, 1.0
M14_LOOK_M = 40.0       # m along an arm a crosswalk moves the line
M14_CROSSWALK_M = 1.0   # m it stands before a crosswalk (junctions.STOP_GAP, the stop line's)
CAR_ROOM_M = 5.0        # m from the line to a crossing behind it, for a car between them: with less the line goes before
                        # the crossing (VGU 2024 12.2.1.4.1, 12.2.1.4.2 råd, both lines)
# M13: 0.40 m wide (TSFS 2010:171 4 kap. 4 §), at signals at least 2.0 m before a crossing (VGU 2024 K237740)
M13_W, M13_SIGNAL_CROSSWALK_M = 0.40, 2.0
# Germany (docs/research/2026-10-28-road-markings-standards.md 3.1): the Haltlinie Z 294 0.50 m wide (RMS 4.6), at a 206
# (VwV-StVO zu Zeichen 206 Rn. 4); the Wartelinie Z 341 a Breitstrich 0.50 m wide, its dashes 0.50 m with 0.25 m gaps
# (RMS 4.7.2), where a 205 stands (VwV-StVO zu Zeichen 341 Rn. 1)
Z294_W = 0.50
Z341_W, Z341_DASH, Z341_GAP = 0.50, 0.50, 0.25


def _way_in(line, s, at, spec, left_hand):
    """(point on the centreline, unit vector of the way in, unit vector to its kerb, (lo, hi) m along that from the
    centreline of the half of the road coming in) at m along an arm's centreline line (s: its stations)."""
    return (_mk_api or _mk_native()).mk_way_in(_mk_ctx, line, s, at, spec, left_hand)


def _past_crossing(along, st, crosswalks, spec, at, gap, room):
    """at moved past the crosswalks on an arm (along, st: its points and stations up to M14_LOOK_M) that have less than
    room m between them and the line, to gap m past them."""
    return (_mk_api or _mk_native()).mk_past_crossing(_mk_ctx, along, st, crosswalks, spec, at, gap, room)


def stop_lines(arms, crosswalks, mapped=None, left_hand=False, w=M13_W):
    """(stop lines [{"a", "b", "w", "stop": True}], line cuts {fid: [(junction point, u, m along)]}) of arms [(fid, spec,
    centreline from the junction, half the crossing road's width, what)] (furniture.give_way_arms): M13 across the lanes
    coming in, where the map has it (mapped: (n, 2), secrossings.nodes) or else at least 1.0 m from the crossing road's
    edge (VGU 2024 12.2.1.4.1), and at signals before any crossing. The road's lines end at it. w: the line's width
    (Germany's Haltlinie: Z294_W)."""
    return (_mk_api or _mk_native()).mk_stop_lines(_mk_ctx, arms, crosswalks, mapped, left_hand, w)


def wait_lines(arms, crosswalks, left_hand=False):
    """(dashes [(4, 3) quads], line cuts {fid: [(junction point, u, m along)]}) of Germany's Wartelinie Z 341 on arms
    [(fid, spec, centreline from the junction, half the crossing road's width)] (designs.line_arms: the 205 arms and a
    roundabout's entries): where stop_lines stands a line (at least 1.0 m from the crossing road's edge, past a
    crosswalk with no room for a car before it; a stub none), across the half coming in, whole 0.50 m dashes 0.25 m
    apart (markings.dashes) in the middle of it, each Z341_W wide. The road's lines end at it, as at a stop line."""
    return (_mk_api or _mk_native()).mk_wait_lines(_mk_ctx, arms, crosswalks, left_hand)


def give_way_lines(arms, crosswalks, left_hand=False):
    """(triangles [(3, 3) array], indices of the crosswalks rows that go) of arms [(fid, spec, centreline from the
    junction, half the crossing road's width)] (furniture.give_way_arms): across the lanes coming in, points to the
    drivers; past a crosswalk on the arm, and in place of its stop line (M13 is for B2 and signals: 4 kap. 1, 3 §§)."""
    return (_mk_api or _mk_native()).mk_give_way_lines(_mk_ctx, arms, crosswalks, left_hand)


# M20 at 7.5 m long, a road above 60 km/h (TSFS 2010:171 5 kap. 4 §; VGU 2024 figure 12.2.1.5.3-2, whose dimensions give
# its tail 2.4 m straight, 0.30 m wide and 1.05 m off the tip's line, and a head 1.5 m wide, 2.0 m long; its arc, R 7.5,
# as three straights): m along from the tail, m to the left, the tip at (7.5, 0)
M20_SHAFT = ((0.0, 1.20), (2.40, 1.20), (3.40, 1.13), (4.20, 0.98), (4.83, 0.78))
M20_HEAD = ((5.50, 1.16), (4.16, 0.39), (7.50, 0.0))
M20_LANE_M = 0.6            # m to the left of the tip's line the arrow's middle is: on the middle of its lane


def m20(tip, t):
    """Polygons [(k, 3)] of an M20 arrow with its tip at tip (x, y) on the lane's middle, travel direction t, turning
    right (the lane on the right goes on: VGU's figure 12.2.1.5.3-1)."""
    return (_mk_api or _mk_native()).mk_m20(_mk_ctx, tip, t)


# Turn arrows (MUTCD 3B.20: two per turn lane, near the start of the full lane and before the stop line) from
# OpenStreetMap's turn:lanes, drawn with West Coast USA's road-marking decal sheet (roadmarkings1, 4 x 4 cells:
# row 0 left, right and straight arrows; cell rows from the top: arrow_quad turns them into the shape's V)
ARROW_MATERIAL = "roadmarkings1"
ARROW_CELLS = {"left": (0.0, 0.0), "right": (0.25, 0.0), "through": (0.5, 0.0)}
ARROW_CELL_M = (4.0, 3.0)           # the cell's quad: m along, across (the arrow ~2.8 m by 0.8 m in it)
ARROW_AT_M = (12.0, 45.0)           # m before the lane's end (the stop line, then one further back)


def _arrow_kind(token):
    return (_mk_api or _mk_native()).mk_arrow_kind(_mk_ctx, token)


def _point_back(line, d):
    """(point (3,), unit direction (2,) of travel) d m before the end of line (k, 3), or None (shorter)."""
    return (_mk_api or _mk_native()).mk_point_back(_mk_ctx, line, d)


def arrows(osm, pts, two_way, drive, lanes, left_hand=False):
    """[(centre (3,), travel direction (2,), "left" | "right" | "through")] of the turn arrows of a road (pts its
    centreline (k, 3)) from its turn:lanes tags (osm); none without a turn lane. Pure."""
    return (_mk_api or _mk_native()).mk_arrows(_mk_ctx, osm, pts, two_way, drive, lanes, left_hand)


def arrow_quad(centre, t, kind_):
    """(corners (4, 3), uvs (4, 2)) of an arrow's quad: tip ahead (travel direction t)."""
    return (_mk_api or _mk_native()).mk_arrow_quad(_mk_ctx, centre, t, kind_)
