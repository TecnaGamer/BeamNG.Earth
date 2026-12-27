"""Runway markings as geometry (docs/research/2026-10-11-airports.md §4): threshold stripes,
designation numbers and letters, centreline dashes, aiming point, touchdown zone, side stripes,
displaced-threshold bar and arrows, closed-runway crosses. Pure: no engine calls.

Every mark is a list of Strokes: a segment (s0, t0) -> (s1, t1) in the runway-local frame of
runwaygeom (s from the low-numbered end along the runway, t to the left looking from le to he) with
a width; the painted area is the rectangle around the segment (butt ends). A stroke maps 1:1 to a
2-node DecalRoad (nodes = the segment's ends, width = the stroke width) or to one rectangle in a
baked texture, which is how the design doc paints them (DecalRoads on the hidden physics block:
probes P1-P3 of docs/research/2026-10-11-engine-probes.md).

Standards: FAA AC 150/5340-1M ("faa": the US and its territories, by the airport's country) or ICAO
Annex 14 Vol I §5.2 ("icao": everywhere else), dimensions in native/earthfast/src/runwaymarks/paint.rs
(from those documents as cited in the design doc; verify before relying on single values). Which
elements a runway gets (its marking class) follows the data, since OurAirports does not say whether a
runway has an instrument approach:
  closed       only the closed-runway crosses (at both ends and every <= 300 m)
  unpaved      nothing (turf, gravel, dirt strips carry cones or boards, not paint: props later)
  precision    lighted, paved, length >= 1800 m, at a large or medium airport: threshold, designation,
               centreline 0.9 m, aiming point, touchdown zone, side stripes
  nonprecision lighted and paved, length >= 1200 m: threshold, designation, centreline 0.45 m,
               aiming point
  visual       other paved runways: designation, centreline 0.3 m, threshold from 1200 m (code 3),
               aiming point from 1200 m (FAA: visual runways >= 4000 ft used by jets)
Displaced thresholds move the threshold stripes, designation, aiming point and touchdown zone; the
displaced part gets a threshold bar and centreline arrows instead of dashes.
Deterministic: a pure function of the runway's data.
"""
from dataclasses import dataclass

import fast

fast.require(703, "runway markings")
_native = fast._ef
if getattr(_native, "RUNWAY_MARKS_ABI", None) != 1:
    raise fast.NativeMissing(f"runway markings need RUNWAY_MARKS_ABI 1: {fast.REBUILD}")

CLOSED_EVERY = _native.RUNWAY_CLOSED_EVERY_M     # between the crosses of a closed runway (m)


@dataclass(frozen=True)
class Stroke:
    kind: str                   # threshold / designation / centreline / aiming / tdz / edge / bar / arrow / closed
    end: str | None             # "le" / "he" / None (both)
    color: str
    s0: float
    t0: float
    s1: float
    t1: float
    width: float

    @property
    def length(self):
        return _native.runway_length(self)

    def polygon(self):
        """The 4 corners ((4, 2) s/t) of the painted rectangle."""
        return _native.runway_polygon(self)


@dataclass(frozen=True)
class Markings:
    style: str
    mclass: str                 # closed / unpaved / precision / nonprecision / visual
    strokes: tuple
    designators: tuple          # ("10", "28") as painted (with the side letter)
    notes: tuple = ()

    def by_kind(self):
        return _native.runway_by_kind(self)


def style_for(rw):
    return _native.runway_style_for(rw)


def marking_class(rw):
    """The marking class of a runway (see the module docstring)."""
    return _native.runway_marking_class(rw)


def designation_text(ident, heading, style):
    """(text as painted, from_heading): number (with a leading zero in ICAO style) and side letter."""
    return _native.runway_designation_text(ident, heading, style)


def _designator(ident, heading):
    return _native.runway_designator(ident, heading)


def _thr_stripes(width):
    return _native.runway_thr_stripes(width)


def _glyph_strokes(ch, x0, y0, w, h, sw):
    """Strokes of one character in pilot coordinates (x right, y up); the box's lower left at (x0, y0)."""
    return _native.runway_glyph_strokes(ch, x0, y0, w, h, sw)


class _End:
    """Maps the end's pilot frame (x right, y forward from the threshold) to runway s, t."""

    def __init__(self, name, length, s_thr):
        return _native.runway_init_end(self, name, length, s_thr)

    def st(self, x, y):
        return _native.runway_st(self, x, y)

    def stroke(self, kind, color, x0, y0, x1, y1, width):
        return _native.runway_stroke(self, kind, color, x0, y0, x1, y1, width, Stroke)


def markings(rw, style=None):
    """The Markings of an airports.Runway (style: "faa" / "icao"; default from its country)."""
    return _native.runway_markings(rw, style, Markings, Stroke)


def to_world(geom, strokes):
    """[(lat0, lon0, lat1, lon1, width, kind, color)] for runwaygeom.Geometry `geom`: the DecalRoad
    form (two nodes and a width; the engine drapes them on the terrain, P1)."""
    return _native.runway_to_world(geom, strokes)
