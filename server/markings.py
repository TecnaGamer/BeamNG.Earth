"""Road markings by country (the user, 2026-10-28: "revamp the road markings system ... as accurate and detailed as
possible ... official government resources on how they mark lanes"): line colours, widths and dash patterns from the
national manuals, summed up in docs/research/2026-10-28-road-markings-standards.md (MUTCD 11th ed., TSRGD / Traffic Signs
Manual ch. 5, RMS, IISR, MLIT, AS 1742.2), and the broken lines cut into real dashes (earthfast.dash_pieces) instead of
the stock dashed decal (3 m of paint and 9 m of a grey smear, its cycle restarting at every tile's edge).

style(country, lon) -> a Style; roads.extras draws the lines with it. Pure.
"""
import math
import types
from collections import namedtuple

import numpy as np  # noqa: F401  (used by markrules.rs)

import fast
import dnp  # noqa: F401  (used by markrules.rs)
import indiaroads

# colour: the centre line's material; widths in m; patterns (dash, gap) in m. centre_rural / centre_urban: the centre
# line of a two-way road (None: solid); lane_* the lines between lanes of one direction; edge: the edge line's width;
# left_edge: the material of a one-way carriageway's left edge (the Americas' yellow) or None (white like the right);
# double_centre_urban: a town's two-way road gets a double solid centre line (the US practice on arterials) instead of
# a broken one; double_gap: the space between the two lines of a double line; edge_pattern: a broken edge line (dash,
# gap) off the main roads; warning: the broken line in place of a double solid one on a narrow road; w_urban: a line's
# width in town (else w); solid_centre: the material of a solid centre line where it is not the broken one's (New
# Zealand's yellow no-passing lines; a double one then two lines); bus: the broken line beside a bus lane (width, dash,
# gap), None: a solid line of the lanes' width; bar: a zebra crossing's bars and the gaps between them (m), None: the
# texture's own 0.60 (crosswalk_look); double_multi: a two-way road of four lanes or more has a double solid centre
# line, not a single one; edge_wide_lanes: a road of this many lanes or more (both directions) has the motorway's edge
# line width; wide_double: the material of the double solid centre line of an undivided road of four lanes or more
# where the country paints that one in another colour than its single centre line (India: yellow), None elsewhere.
Style = namedtuple("Style", "centre w w_motorway edge edge_motorway centre_rural centre_urban lane_rural lane_urban "
                            "lane_motorway left_edge double_centre_urban double_gap min_centre_m edge_classes ladder "
                            "edge_pattern warning w_urban solid_centre bus bar "
                            "double_multi edge_wide_lanes wide_double",
                   defaults=(None, False, None, None, None, None, None, None, False, None, None))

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
# Belgium. Ministerieel besluit van 11 oktober 1976 (minimum dimensions and placement of road signs), consolidated on
# codex.vlaanderen.be: art. 14.2-14.3 solid and broken lines 0.20 m on motorways, 0.15 m elsewhere, the dashes 2.50 m
# and 10 m apart on every road, in town too; art. 14.1 no lane under 2.75 m (so no centre line under 5.5 m); art. 14.4
# a solid line beside a broken one 0.10 m apart (0.20 m on motorways, not told apart here); art. 14.5 a bus lane's
# line 0.30 m, 2.50 / 1.00 m; art. 17.1 the line on the carriageway's real edge 0.15 m, 0.30 m on motorways (17.2's
# 0.25 m line, with parking beyond it, is not either); art. 18.3 a zebra's bars about 0.50 m wide and apart. The same
# figures in the Flemish circular "Deel III Wegmarkeringen" (MOW/AWV/2022/8) 1.1, 2.2-2.7.
_BE = Style(centre="line_white", w=0.15, w_motorway=0.20, edge=0.15, edge_motorway=0.30,
            centre_rural=(2.5, 10.0), centre_urban=(2.5, 10.0), lane_rural=(2.5, 10.0), lane_urban=(2.5, 10.0),
            lane_motorway=(2.5, 10.0), left_edge=None, double_centre_urban=False, double_gap=0.10, min_centre_m=5.5,
            bus=(0.30, 2.5, 1.0), bar=0.50)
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
ZEBRA_BARS = 4              # bars in one repeat of the stock crossing's texture (junctions.CROSSWALK)


def crosswalk_look(look, st):
    """The zebra crossings' look (junctions.CROSSWALK's form) with style st's bars (Style.bar), or look itself."""
    return look if st.bar is None else dict(look, tl=2 * ZEBRA_BARS * st.bar)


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
# India: IRC:35-2015 (Code of Practice for Road Markings, second revision), section 4. Centre line and traffic lane
# lines 3 m mark + 6 m gap in normal sections, 100 mm in open country and 150 mm in urban sections (4.6.1, 4.6.2, 4.6.9,
# 4.7.1, 4.7.2: 150 mm also over 100 km/h and on expressways); no centre line under 5.5 m of carriageway (4.1.1, table
# 4.3); edge lines a single continuous white line, 150 mm on roads of two or more lanes and on divided roads, 200 mm on
# expressways (4.5.2, 4.5.3; 100 mm where a two-way road is under 7 m, 4.5.5: not modelled, one width a class); the
# double centre line of a three- or four-lane undivided road yellow (4.6.7, 4.6.8). Not modelled: the 1.5 m + 3 m lane
# lines of ramps and one-way streets (4.8.1), warning lines (6 m + 3 m, 4.4), ladder hatching (4.3.3).
_IN = Style(centre="line_white", w=0.10, w_motorway=0.15, edge=0.15, edge_motorway=0.20,
            centre_rural=(3.0, 6.0), centre_urban=(3.0, 6.0), lane_rural=(3.0, 6.0), lane_urban=(3.0, 6.0),
            lane_motorway=(3.0, 6.0), left_edge=None, double_centre_urban=False, double_gap=0.10, min_centre_m=5.5,
            w_urban=0.15, wide_double="line_yellow")
# Norway: the line next to oncoming traffic is yellow on a divided road too (the left edge of each carriageway, both
# sides of a median barrier: E6 at Vist, Mapillary 871850046696980; the user's report, 2026-11-17)
_NO = _YELLOW._replace(left_edge="line_yellow")
# Sweden: a two-way road of four lanes or more has a double solid centre line (TSFS 2010:171 2 kap. 17 §)
_SE = _SE._replace(double_multi=True)
# Bulgaria: Наредба № 2 от 17.01.2001 (as amended to ДВ 32/2019). Lines 0.10 m, 0.15 on motorways and expressways (чл. 11
# (4), 12 (2)); a double line's gap its line's width (чл. 12 (2)); broken lines (annex 3): two-lane roads and town streets
# 3 / 6, between the lanes of a road of more than three lanes 3 / 9, motorways 4 / 12; more than three lanes without a
# median: a double solid centre line M2 (чл. 12 (1) 1, чл. 45 (1)); edge lines solid, 0.15, on motorways, expressways and
# roads of more than three lanes 0.25 (чл. 18 (3)). Town magistrals' 3 / 9 is not here (no street class says which).
_BG = Style(centre="line_white", w=0.10, w_motorway=0.15, edge=0.15, edge_motorway=0.25,
            centre_rural=(3.0, 6.0), centre_urban=(3.0, 6.0), lane_rural=(3.0, 9.0), lane_urban=(3.0, 6.0),
            lane_motorway=(4.0, 12.0), left_edge=None, double_centre_urban=False, double_gap=0.10, min_centre_m=5.5,
            double_multi=True, edge_wide_lanes=4)
# Spain: Norma 8.2-IC "Marcas viales" (Orden de 16 de julio de 1987; its text and drawings: BOE 233, 29 September 1987,
# pages 28956-28996). Lines 0.10 m; broken ones by the limit: M-1.3 2 / 5.5 m up to 60 km/h, M-1.2 3.5 / 9 up to 100, M-1.1
# 5 / 12 over it, approximated here as town / open road / motorway; two-way roads of four lanes or more a double solid
# line, 0.10 apart (M-2.3); edge lines solid, 0.15 (M-2.6 with a shoulder of 1.5 m or more; its 0.10 beside a narrower one
# is not here: no shoulder widths) and 0.20 over 100 km/h (M-2.5; the right-hand one's 20 / 4 m, M-1.11, is not here); a
# lane kept for buses 1 / 1 m, 0.30 (M-1.7); a zebra's bars 0.50 m wide and apart (M-4.3).
_ES = Style(centre="line_white", w=0.10, w_motorway=0.10, edge=0.15, edge_motorway=0.20,
            centre_rural=(3.5, 9.0), centre_urban=(2.0, 5.5), lane_rural=(3.5, 9.0), lane_urban=(2.0, 5.5),
            lane_motorway=(5.0, 12.0), left_edge=None, double_centre_urban=False, double_gap=0.10, min_centre_m=5.5,
            bus=(0.30, 1.0, 1.0), bar=0.50, double_multi=True)

# New Zealand: Australia's, with a solid centre line where nobody (or one direction) may pass painted yellow, the
# broken ones white
_NZ = _AU._replace(solid_centre="line_yellow")
STYLES = {"US": _US, "CA": _CA, "GB": _GB, "IE": _GB, "IM": _GB, "JE": _GB, "GG": _GB, "DE": _DE, "AT": _DE,
          "CH": _DE, "LI": _DE, "LU": _DE, "FR": _FR, "MC": _FR, "BE": _BE, "NL": _NL, "JP": _JP, "AU": _AU, "NZ": _NZ,
          "SE": _SE, "NO": _NO, "HK": _HK, "PL": _PL, "BG": _BG, "ES": _ES}
if indiaroads.ON:                # (BNE_IN_ROADS=off: the stock style)
    STYLES["IN"] = _IN
# where centre lines are yellow (outside the US and Canada): the Americas, Norway, Finland, South Korea, China, Taiwan,
# Thailand (research table 4.4)
YELLOW_CENTRE = {"MX", "GT", "BZ", "HN", "SV", "NI", "CR", "PA", "CU", "DO", "HT", "PR", "JM", "BS", "TT", "CO", "VE",
                 "EC", "PE", "BO", "CL", "AR", "UY", "PY", "BR", "GY", "SR", "NO", "FI", "KR", "CN", "TW", "TH"}


_mk_api = None
_mk_ctx = None


def _mk_native():
    global _mk_api, _mk_ctx
    import sys
    fast.require(714, "road marking rules")
    if getattr(fast._ef, "MARK_RULES_ABI", None) != 1:
        raise fast.NativeMissing("Rebuild earthfast for road marking rules. " + fast.REBUILD)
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
    """"bus" (a solid line, but Sweden's M6 and a Style's bus) where a bus lane meets a general lane (the two flags
    differ), else False."""
    return (_mk_api or _mk_native()).mk_bus_boundary(_mk_ctx, flags, a, b)


def lane_plan(osm, two_way, drive, lanes, left_hand=False):
    """The lines across a carriageway from OpenStreetMap's lane tags (osm: {key: value} of railtags.LANE_COLUMNS, may
    be empty): [(offset m, left of the line's direction, positive left; role, solid)]. role: "centre" (between the
    directions), "twltl" (a two-way turn lane's edge: solid outside, broken inside), "lane" (between lanes of one
    direction). solid: for "lane" True / False; for "centre" None (broken), "double", "solid_right" / "solid_left" (the
    side that may not pass); for "twltl" the through lanes' side (+1 left, -1 right). Without lane tags: None
    (roads.extras' own count). Pure."""
    return (_mk_api or _mk_native()).mk_lane_plan(_mk_ctx, osm, two_way, drive, lanes, left_hand)


# No-passing zones where the map has no overtaking tag (GitHub #1152): the United States and Canada, on two-lane roads out
# of town. MUTCD table 3B-1's passing sight distance at 45 mph (700 ft), the view beside the road clear for
# NO_PASS_CLEAR_M from its centre (the lane and a shoulder). Both fitted to the centre lines of 97 Kentucky state roads
# read from KyFromAbove's 3 in photos (2026-12-22): 274 m and 12 m closed too little of them.
NO_PASS_SIGHT_M = 213.0
NO_PASS_CLEAR_M = 6.0


def no_passing(line):
    """[(piece of line (k, 3), "double" / "solid_right" / "solid_left" / None, m of line before it)]: a two-lane road's
    centre line in lane_plan's kinds, solid on the side of the traffic that sees too little road ahead to pass,
    on both where that stretch is short (right-hand traffic; earthfast roadnet::nopass)."""
    pts, starts, bits, before = fast._ef.no_passing(np.ascontiguousarray(np.asarray(line, np.float64)[:, :3]),
                                                    NO_PASS_SIGHT_M, NO_PASS_CLEAR_M)
    how = (None, "solid_right", "solid_left", "double")
    return [(pts[a:b], how[k], s) for a, b, k, s in zip(starts[:-1], starts[1:], bits, before)]


GORE_MAJOR = {"motorway", "trunk"}
GORE_MIN_M, GORE_MAX_M = 0.4, 9.0       # the gap between the two edges where the gore is painted (beyond: the nose)
GORE_STEP_M = 12.0                      # m between stripes (MUTCD practice on freeways: 20-50 ft)
GORE_REACH_M = 300.0                    # m of the ramp looked along from the shared end
GORE_W = 0.30                           # stripe width (MUTCD 3B.25: at least 12 in at 45 mph and over)
GORE_CHANNEL_W = 0.20                   # the channelizing line (wide: 8 in)
# A country's own gore: (channelizing line, stripes of a short gore, of a long one, long over m), stripes (width, gap)
# across them. Belgium: the Flemish circular "Deel III Wegmarkeringen" (MOW/AWV/2022/8) 8.4, on motorways a 0.30 m line
# round 0.40 / 0.60 m stripes at 45 degrees, 1.00 / 2.00 m in one over 50 m; 9.1.2 and 9.1.5 draw them as chevrons
# pointing at the traffic, at entries and exits alike
GORE_STYLES = {"BE": (0.30, (0.40, 0.60), (1.00, 2.00), 50.0)}


def _nearest(poly, p):
    return (_mk_api or _mk_native()).mk_nearest(_mk_ctx, poly, p)


def _resample(pts, step):
    return (_mk_api or _mk_native()).mk_resample(_mk_ctx, pts, step)


def _paint_edge(spec, side):
    """m from a road's centreline to its edge line on side (+1 left / -1 right of its geometry), as roads.extras and
    franceroads.paint draw it: a one-way highway's shoulders differ, so it is not half the driving width."""
    import franceroads
    import roads
    if franceroads.enabled(spec):
        return roads.lane_layout(spec)[0] / 2
    return spec.width / 2 - roads.edge_inset(spec, side)


def _side_of(line, p, to):
    """+1 where the vector to points left of polyline line at its point nearest p, else -1."""
    a, b = line[:-1, :2], line[1:, :2]
    ab = b - a
    t = np.clip(((p[:2] - a) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0, 1)
    k = int(np.argmin(dnp.hypot(*(a + t[:, None] * ab - p[:2]).T)))
    return 1 if ab[k][0] * to[1] - ab[k][1] * to[0] > 0 else -1


def gore_style(country):
    """GORE_STYLES' row of a country code, or None (the MUTCD's stripes)."""
    return GORE_STYLES.get(str(country or "").upper())


def gore_chevron(a, apex, b, ahead, w, edges=None):
    """A gore stripe w wide as its two arms, filled quads (4, 3), from its feet a and b (on the edge lines) to apex:
    cut along the road at the apex (ahead: a unit vector) and along the edge lines at the feet (edges: their two unit
    vectors; None: ahead). A wide ribbon's square ends would stand out over the edge line into the lane."""
    a, apex, b = (np.asarray(p, np.float64) for p in (a, apex, b))

    def half(foot, t):          # (the cut's half: as long along t as makes the arm w wide)
        run = (apex - foot)[:2]
        run = run / max(float(dnp.hypot(*run)), 1e-9)
        return w / 2 / max(abs(float(run[0] * t[1] - run[1] * t[0])), 0.2)
    top = np.zeros(3)           # (one cut for both arms: they meet without a step)
    top[:2] = np.asarray(ahead, np.float64)[:2] * (half(a, ahead) + half(b, ahead)) / 2
    out = []
    for foot, t in zip((a, b), edges if edges is not None else (ahead, ahead)):
        f = np.zeros(3)
        f[:2] = np.asarray(t, np.float64)[:2] * half(foot, t)
        quad = np.stack([foot - f, apex - top, apex + top, foot + f])
        x, y = quad[:, 0], quad[:, 1]
        turn = (x[1] - x[0]) * (y[2] - y[0]) - (y[1] - y[0]) * (x[2] - x[0])
        out.append(quad if turn > 0 else quad[::-1].copy())             # (counterclockwise)
    return out


def gores(roads_, country=None):
    """The painted gores where a one-way ramp (spec.link) leaves or joins a motorway / trunk carriageway at a shared
    end: [(kind, width, line (2+, 3))] with kind "stripe" (an arm of a chevron across the wedge between the two edges,
    every GORE_STEP_M where the gap is GORE_MIN_M .. GORE_MAX_M), "channel" (the ramp's edge along it, wide) and "fill"
    (width: half widths per point of the wedge's middle line: it is paved) and "channel" (the ramp's edge along it, wide). roads_:
    build_tile's (fid, spec, centreline (k, 3), lon). In a country with a gore_style the stripes are "arm"s: (width,
    filled quad (4, 3)). Pure."""
    own = gore_style(country)
    majors = [(fid, sp, np.asarray(p, np.float64)) for fid, sp, p, _ in roads_
              if sp.cls in GORE_MAJOR and sp.oneway and not getattr(sp, "link", False) and len(p) >= 2]
    out = []
    if not majors:
        return out
    # (each major's box out to where an end still lies on it: only those are measured, a city's every link end was
    # measured against every motorway of its cells)
    room = np.array([ms.width / 2 + 1.5 + 1e-3 for _f, ms, _p in majors], np.float64)[:, None]
    lows = np.array([mp[:, :2].min(0) for _f, _s, mp in majors], np.float64) - room
    highs = np.array([mp[:, :2].max(0) for _f, _s, mp in majors], np.float64) + room
    for fid, sp, p, _ in roads_:
        if not getattr(sp, "link", False) or not sp.oneway or len(p) < 2:
            continue
        p = np.asarray(p, np.float64)
        for end in (0, -1):
            e = p[end]
            hit = None
            near = np.flatnonzero(~((e[:2] < lows) | (e[:2] > highs)).any(1)).tolist()
            if not near:
                continue
            sample, _station = _resample(p if end == 0 else p[::-1], 1.0)
            look = sample[min(30, len(sample) - 1)]
            for mf, ms, mp in (majors[i] for i in near):
                if mf == fid:
                    continue
                _, d = _nearest(mp, e)
                # A placement-aware slip lane starts outside the reference
                # line. Choose the through continuation, not a section ending
                # at the fork or the opposite carriageway across the median.
                dz = abs(float(mp[np.argmin(dnp.norm(mp[:, :2] - e[:2], axis=1)), 2] - e[2]))
                score = d + _nearest(mp, look)[1]
                if d <= ms.width / 2 + 1.5 and dz < 2. and (hit is None or score < hit[2]):
                    hit = (ms, mp, score)
            if hit is None:
                continue
            ms, mp, _ = hit
            # Gores meet the painted driving edges; shoulders remain outside
            # the channelizing lines and must not swallow the painted wedge.
            q, s = _resample(p if end == 0 else p[::-1], 1.0)
            q = q[s <= GORE_REACH_M]
            gaps, sides, mh, rh = [], [], [], []        # (mh, rh: the carriageway's and the ramp's edge lines)
            for x in q:
                m, d = _nearest(mp, x)
                to = (x[:2] - m) / max(d, 1e-9)
                mh.append(_paint_edge(ms, _side_of(mp, x, to)))
                rh.append(_paint_edge(sp, _side_of(p, x, -to)))
                gaps.append(d - mh[-1] - rh[-1])
                sides.append(to)
            gaps = np.asarray(gaps)
            inside = np.flatnonzero((gaps >= GORE_MIN_M) & (gaps <= GORE_MAX_M))
            if len(inside) < 3:
                continue
            k0 = int(inside[0])
            k1 = k0
            while k1 + 1 < len(q) and GORE_MIN_M <= gaps[k1 + 1] <= GORE_MAX_M:
                k1 += 1
            eL = np.array([np.r_[q[k][:2] - sides[k] * rh[k], q[k][2]] for k in range(k0, k1 + 1)])
            out.append(("channel", own[0] if own else GORE_CHANNEL_W, eL))
            # the wedge itself, paved (surface.photo_roads / paint_roads): its middle line and half width per point
            mids = np.array([np.r_[q[k][:2] - sides[k] * (rh[k] + gaps[k] / 2), q[k][2]]
                             for k in range(max(k0 - 3, 0), k1 + 1)])
            out.append(("fill", np.array([gaps[k] / 2 + 0.5 for k in range(max(k0 - 3, 0), k1 + 1)]), mids))
            # chevrons (MUTCD 3B.25): a V across the wedge, its point toward the traffic coming at it: at an exit
            # (the ramp starts at the shared end) toward that end, at an entrance away from it
            exit_ = (end == 0) == (getattr(sp, "dir", 0) >= 0)
            up = -1.0 if exit_ else 1.0
            if own:
                sw, gap = own[2] if k1 - k0 > own[3] else own[1]
                step = (sw + gap) * math.sqrt(2.0)      # (across 45 degree stripes: m along the road)
                span = np.arange(k0, k1 + 1, dtype=np.float64)
                feet = np.array([np.r_[q[k][:2] - sides[k] * rh[k], q[k][2]] for k in range(k0, k1 + 1)])
                far = np.array([np.r_[q[k][:2] - sides[k] * (rh[k] + gaps[k]), q[k][2]] for k in range(k0, k1 + 1)])
                for u in np.arange(k0 + step / 2, k1, step):
                    a, b = (np.array([dnp.interp(u, span, e[:, c]) for c in range(3)]) for e in (feet, far))
                    i = min(int(u) - k0, len(span) - 2)
                    if float(dnp.hypot(*(a - b)[:2])) < sw:
                        continue                        # (the tip, narrower than the stripe: a blot)
                    ta, tb = (e[i + 1][:2] - e[i][:2] for e in (feet, far))
                    ta, tb = (d / max(float(dnp.hypot(*d)), 1e-9) for d in (ta, tb))
                    t = (ta + tb) / max(float(dnp.hypot(*(ta + tb))), 1e-9)
                    apex = 0.5 * (a + b)
                    apex[:2] += up * t * float(dnp.hypot(*(a - b)[:2])) / 2
                    out += [("arm", sw, quad) for quad in gore_chevron(a, apex, b, t, sw, (ta, tb))]
                continue
            for k in range(k0, k1 + 1, int(GORE_STEP_M)):
                a = np.r_[q[k][:2] - sides[k] * rh[k], q[k][2]]
                m, _ = _nearest(mp, q[k])
                b = np.r_[m + sides[k] * mh[k], q[k][2]]
                kk = min(k + 1, len(q) - 1)
                t = q[kk][:2] - q[max(kk - 1, 0)][:2]
                t = t / max(float(dnp.hypot(*t)), 1e-9)
                apex = 0.5 * (a + b)
                apex[:2] += up * t * float(dnp.hypot(*(a - b)[:2])) / 2      # (45 degrees each arm)
                out.append(("stripe", GORE_W, np.stack([a, apex])))
                out.append(("stripe", GORE_W, np.stack([apex, b])))
    return out


# Sweden's give-way line M14: "ska utföras där märke B1, väjningsplikt, är uppsatt", triangles 0.70 m high on a base of
# 0.50 m, 0.50 m apart (TSFS 2010:171 4 kap. 5, 7 §§), at least 1.0 m from the crossing road's edge (VGU 2024 12.2.1.4.2)
M14_H, M14_BASE, M14_GAP, M14_KERB_M = 0.70, 0.50, 0.50, 1.0
BE_TEETH_GAP = 0.20     # Belgium's: the same triangle, the points 0.70 m apart (ministerieel besluit 11 October 1976, 18.2)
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
# Spain's give-way line, M-4.2 (Norma 8.2-IC, Orden de 16 de julio de 1987; BOE 233, 29 September 1987, page 28965): 0.40 m
# wide, strokes of 0.80 m, 0.40 m apart. Another country's line: (width, stroke, gap); else the Wartelinie's
WAIT_LINES = {"ES": (0.40, 0.80, 0.40)}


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


def wait_lines(arms, crosswalks, left_hand=False, country=None):
    """(dashes [(4, 3) quads], line cuts {fid: [(junction point, u, m along)]}) of Germany's Wartelinie Z 341 on arms
    [(fid, spec, centreline from the junction, half the crossing road's width)] (designs.line_arms: the 205 arms and a
    roundabout's entries): where stop_lines stands a line (at least 1.0 m from the crossing road's edge, past a
    crosswalk with no room for a car before it; a stub none), across the half coming in, whole 0.50 m dashes 0.25 m
    apart (markings.dashes) in the middle of it, each Z341_W wide. The road's lines end at it, as at a stop line.
    country: its own line's sizes instead, where it has them (WAIT_LINES)."""
    api = _mk_api or _mk_native()
    size = WAIT_LINES.get(str(country or "").upper())
    ctx = _mk_ctx
    if size is not None:        # (the kernel reads the line's sizes from the module it is given)
        ctx = types.ModuleType(__name__)
        vars(ctx).update(vars(_mk_ctx), Z341_W=size[0], Z341_DASH=size[1], Z341_GAP=size[2])
    return api.mk_wait_lines(ctx, arms, crosswalks, left_hand)


def teeth_gap(country):
    """m between two triangles of a country's give-way line."""
    return BE_TEETH_GAP if str(country or "").upper() == "BE" else M14_GAP


def give_way_lines(arms, crosswalks, left_hand=False, gap=M14_GAP):
    """(triangles [(3, 3) array], indices of the crosswalks rows that go) of arms [(fid, spec, centreline from the
    junction, half the crossing road's width)] (furniture.give_way_arms): across the lanes coming in, points to the
    drivers; past a crosswalk on the arm, and in place of its stop line (M13 is for B2 and signals: 4 kap. 1, 3 §§)."""
    return (_mk_api or _mk_native()).mk_give_way_lines(_mk_ctx, arms, crosswalks, left_hand, gap)


HALT_NEAR_M = 25.0      # m from a mapped signal or stop sign a stop line of no known junction arm is that one's


def halts(signals, priority):
    """(n, 2) xy of the mapped traffic signals (furniture.mapped_signals') and stop signs (secrossings.nodes' priority)."""
    got = [np.asarray(signals, np.float64).reshape(-1, 2)] if signals is not None else []
    if priority is not None and len(priority):
        got.append(priority[priority[:, 2] == 1.0][:, :2])
    return np.concatenate(got) if got else np.zeros((0, 2))


def _arm_lines(arms, crosswalks):
    """Indices of the crosswalks rows that are a stop line on one of arms (give_way_lines' form), on the half of it (at
    most M14_LOOK_M) that is its junction's."""
    rows = [(j, 0.5 * (cw["a"][:2] + cw["b"][:2])) for j, cw in enumerate(crosswalks) if cw.get("stop")]
    out = set()
    for _, spec, line, _wide in arms if rows else ():
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line[:, :2], axis=0).T))]
        if s[-1] < 1.0:
            continue
        st = np.arange(0.0, min(s[-1] / 2, M14_LOOK_M), 1.0)
        along = np.stack([dnp.interp(st, s, line[:, k]) for k in range(2)], 1)
        out |= {j for j, mid in rows if dnp.hypot(*(along - mid).T).min() < spec.width / 2 + 1.0}
    return out


def belgian_lines(giving, stopping, crosswalks, left_hand=False, arms=(), halts=None):
    """(triangles, crosswalks) of Belgium's junctions: giving, the arms that give way (furniture.give_way_arms), get the
    triangles; crosswalks without the stop lines where no driver must stop (MB 11 October 1976 art. 18.1; the
    crosswalks' own, junctions.find, stand before every one, also where nobody has a sign). Those of stopping (its
    stops: a mapped B5, traffic lights; None: not known, only giving's go) stay. Another one goes on an arm of a
    junction (arms, furniture.junction_arms), and anywhere else unless a mapped signal or stop sign is within
    HALT_NEAR_M (halts, (n, 2) xy: a crossing with lights between junctions, a junction on a road the map does not
    split there)."""
    teeth, gone = give_way_lines(giving, crosswalks, left_hand, teeth_gap("BE"))
    if stopping is not None:
        stays = give_way_lines([a[:4] for a in stopping], crosswalks, left_hand)[1]
        on_arm = _arm_lines(arms, crosswalks)
        halts = np.asarray(halts if halts is not None else (), np.float64).reshape(-1, 2)
        for j, cw in enumerate(crosswalks):
            if not cw.get("stop") or j in stays:
                continue
            mid = 0.5 * (cw["a"][:2] + cw["b"][:2])
            if j in on_arm or not len(halts) or float(dnp.hypot(*(halts - mid).T).min()) > HALT_NEAR_M:
                gone.add(j)
    return teeth, [cw for j, cw in enumerate(crosswalks) if j not in gone]


def spanish_lines(giving, stopping, crosswalks, left_hand=False, arms=(), halts=None):
    """(give-way dashes, crosswalks, line cuts) of Spain's junctions: belgian_lines' rule for the stop lines (none where
    no driver must stop: Norma 8.2-IC 3.4.1), and M-4.2 (WAIT_LINES) in place of the triangles."""
    _teeth, crosswalks = belgian_lines(giving, stopping, crosswalks, left_hand, arms, halts)
    dashes, cuts = wait_lines(giving, crosswalks, left_hand, "ES")
    return list(dashes), crosswalks, cuts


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
