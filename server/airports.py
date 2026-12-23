"""Airports and runways from OurAirports (docs/research/2026-10-11-airports.md; ROADMAP quick win 4).

    store = airports.Store(cache_dir, fetcher)          # the server's netfetch.Fetcher
    db = store.load()                                   # AirportDB: refreshed weekly, last good copy offline
    for d, rw in db.near(39.1754, -76.6683, 5000):      # runways within 5 km, nearest first
        rw.le.ident, rw.length_m, rw.width_m, rw.ground_model
    db.in_cell(mapcells.cell_of(lat, lon))              # runways whose graded footprint touches a z14 cell
    db.helipads_near(lat, lon, 2000)

Source: OurAirports' nightly CSV dump (public domain: "All data is released to the Public Domain, and
comes with no guarantee of accuracy or fitness for use.", https://ourairports.com/data/, read
2026-10-11 through the Internet Archive because ourairports.com's TLS certificate had expired that
day). Since 2021-11-03 the files live on GitHub Pages (DATA_URL; the repository davidmegginson/
ourairports-data is under The Unlicense); only airports.csv and runways.csv are used. Columns: the
data dictionary https://ourairports.com/help/data-dictionary.html (REQUIRED_* below).

Cache (<cache>/airports/, cache.py KEPT: counted, never evicted or cleared):
  ourairports/current.json           pointer: the generation in use, its download time, hashes, rows,
                                     the last refresh attempt and its error
  ourairports/<gen>/airports.csv     one generation (gen = UTC time + content hash); a new one is
  ourairports/<gen>/runways.csv      written to a temp dir, checked (columns, parse, at least
                                     MIN_ROWS_SHARE of the previous rows), renamed into place, then
                                     the pointer is replaced; older generations are deleted after
Refresh: a copy older than REFRESH_S (7 days) is downloaded again (kind "background" when a copy
exists: the limiter may drop it; "demand" for the first copy), at most once per RETRY_S (6 h) after
a failure; whatever fails, the last good copy is used (offline too). Same content: only the pointer's
check time moves. Requests go through netfetch (POLICIES["davidmegginson.github.io"]: 1 request at a
time, a hard daily cap) with Accept-Encoding: gzip (12.7 + 4.0 MB -> ~3 MB on the wire).

Model (deterministic: a pure function of the two CSV files; sorted by OurAirports' persistent integer
ids; Runway.key = "oa:<id>"): every runway has both ends (lat/lon, elevation m, true heading,
displaced threshold m), its length / width in m (width_source "data" or "default", by class),
surface (raw, class, FAA condition), BeamNG ground model (art/groundmodels.json names), lighted,
closed, and a `quality`:
  surveyed   both end coordinates given and consistent with the length (the normal case)
  derived    one end + its true heading + the length (the other end computed)
  arp        no end at all, but a true heading, a length, and the only runway of its airport: centred
             on the airport reference point (an estimate: excluded unless asked for)
Rows that cannot be placed are skipped and counted (AirportDB.stats). Helipads (le_ident H1, H2...,
or any surface at a heliport) are kept apart (AirportDB.helipads).

CLI (development):
    python3 server/airports.py --near 39.1754,-76.6683 --radius 5
    python3 server/airports.py --airport KBWI --json
    python3 server/airports.py --preview KBWI kbwi.png
"""
import argparse
import csv
import gzip
import hashlib
import io
import json
import logging
import math
import operator
import os
import re
import secrets
import shutil
import sys
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import dmath
import dnp

import geodesy
import airportsmooth
import mapcells
import netfetch
import runwaygeom

log = logging.getLogger("earthd.airports")

VERSION = 1                     # parser version: bump when what a Runway holds changes
DATA_URL = "https://davidmegginson.github.io/ourairports-data/"
FILES = ("airports.csv", "runways.csv")
DEFAULT_CACHE = os.path.expanduser("~/.cache/beamng-earth")
REFRESH_S = 7 * 86400.0         # a copy older than this is downloaded again
RETRY_S = 6 * 3600.0            # after a failed refresh, the next attempt waits this long
MIN_ROWS_SHARE = 0.5            # a new copy with fewer rows than this share of the old one is refused
FT = 0.3048                     # m per international foot (exact)
EARTH_R = 6371008.8             # m, mean radius (great-circle prefilter only)
CREDIT = "Airports: OurAirports (public domain)"
# groups_in_cell: a group whose smoothed ground meets a cell is that cell's too (#1588 Codex r1 F1). REACH_PAD_M: the
# reach's rectangle grown a little (tangent planes of the cell and of the runway differ by cm: a group found where its
# weight is 0 changes no bit); SMOOTH_FIND_M: the runways asked (in_cell's margin: the widest reach plus shoulder).
REACH_PAD_M = 5.0
# A row longer than this is neither graded nor smoothed nor counted in the searches' radius (AirportDB._half_max, which
# widens every query in the world): Edwards' 11.9 km lakebed runway (KEDW 04R/22L) is the longest real one; a surveyed
# row (0, 0) to (6, 6) without length_ft is ~940 km (#1588 Codex r1 #10).
MAX_LENGTH_M = 12000.0
MAX_WIDTH_M = 120.0             # a wider row takes its code's default width (build_runway: width_implausible)
# A runway's grading group (AirportDB.group) is its connected component of runwaygeom.groups' relation E (the lat/lon
# boxes of the strips grown by B_MAX + PROTECT_M overlap), found by a symmetric pair test P that holds for every E pair:
# P(a, b) = the midpoints within GROUP_K x (rho(a) + rho(b)), rho = length / 2 + GROUP_C (every corner of a runway's
# box is within rho of its midpoint: hypot(a, b) <= a + b; sqrt 2 for a box round a circle, 6 % for the meridians'
# convergence below POLAR_LAT), or both runways past POLAR_LAT (the lon boxes degenerate there). P is measured from the
# smaller id, so either side gives the same bit (#1588 unit G, Codex r1 #1 and review F2): the P-component is the same
# from any of its runways, and runwaygeom.groups of it gives each member the same group (dev's E-component).
GROUP_K = 1.5
POLAR_LAT = 84.0
GROUP_C = (max(lim.strip_end for lim in runwaygeom.LIMITS.values())
           + max(max(lim.strip_half for lim in runwaygeom.LIMITS.values()),
                 MAX_WIDTH_M / 2 + runwaygeom.shoulder_width(MAX_WIDTH_M, True) + 10.0)
           + 2.0 * (runwaygeom.B_MAX + runwaygeom.PROTECT_M))
# The candidate cap (Codex r6 P2: a chain of strips led a query into dense clusters, every member's band holding the
# other cluster: 25,000,000 pair tests before any crowd or group limit). A P-component of more than GROUP_CAP runways,
# or one with a member whose band (the selected runways group() pair-tests it against, counted before any pair test)
# holds more, is CAPPED: group() stops its search there and returns the runway alone, capped() says so, and
# airportgrade grades it by nothing (its crowded path; the crowded bit is in the area tag's digest). A property of the
# component, not of the search: a search from any member either visits every member (and finds the one over the cap)
# or stops sooner on the cap, so the same runways are capped whichever member asks first, in any thread. At most
# GROUP_CAP members x GROUP_CAP candidates = 102,400 pair tests a search. Measured on the real file (oa-597c17a9b2e6,
# 2026-12-06: 19,635 runways): the most a band holds is 11 (KORD, arp and closed included; 9 at PANC by default), 22
# (KNSE / KNDZ) with the band of the longest runway any snapshot can grade (MAX_LENGTH_M); the largest P-component 11
# (KORD; 8 at KNRQ by default); the most within 2,326 m 9, within 20 km 28 (CROWD_M). GROUP_CAP is over 10x every one of them.
GROUP_CAP = 320
CAPPED = "capped"               # (group()'s memo value for a capped runway)
SMOOTH_FIND_M = airportsmooth.FLAT_MAX_M + airportsmooth.RAMP_M + runwaygeom.shoulder_width(1e9, True) + REACH_PAD_M
# groups_in_box: past the longest half runway, how far a runway's ground can reach from its midpoint (the smoothing's
# rectangle, reach past the ends and the pavement's half width: hypot <= the sum; the strip footprint inside GROUP_C).
BOX_GROW_M = 2.0 * (airportsmooth.FLAT_MAX_M + airportsmooth.RAMP_M + REACH_PAD_M) + GROUP_C
# influence_box: each rectangle's edges sampled this often, the box then grown by this; every longitude past this latitude
INFLUENCE_EDGE_N = 33
INFLUENCE_PAD_M = 50.0
INFLUENCE_POLE_LAT = 89.0
LICENCE = "Public Domain (OurAirports: \"All data is released to the Public Domain, and comes with no " \
          "guarantee of accuracy or fitness for use.\")"

REQUIRED_AIRPORT = ("id", "ident", "type", "name", "latitude_deg", "longitude_deg", "elevation_ft",
                    "iso_country", "municipality")
REQUIRED_RUNWAY = ("id", "airport_ref", "airport_ident", "length_ft", "width_ft", "surface", "lighted",
                   "closed", "le_ident", "le_latitude_deg", "le_longitude_deg", "le_elevation_ft",
                   "le_heading_degT", "le_displaced_threshold_ft", "he_ident", "he_latitude_deg",
                   "he_longitude_deg", "he_elevation_ft", "he_heading_degT", "he_displaced_threshold_ft")

QUALITIES = ("surveyed", "derived", "arp")      # best first
MIN_LENGTH_M = 60.0             # shorter "runways" are data errors (or helipads under a runway ident)
COINCIDENT_M = 10.0             # ends closer than this: no ends
LENGTH_RATIO = (0.5, 1.5)       # end distance / length_ft outside this (and > 100 m off): inconsistent

# --- surfaces -----------------------------------------------------------------------------------
# OurAirports' surface is free text (668 distinct values on 2026-10-11): FAA 5010 codes (ASPH-G, TURF-F,
# GRVL-DIRT, PEM, TRTD...), ICAO-style abbreviations (ASP, CON, GRS, GRE), words in several languages
# and single letters from the Australian import (G, X, N, C, S, B, L) whose meaning is not documented
# (G is also used in Italy and the UK, where it reads as grass): those count as unknown.
SURFACE_TOKENS = {
    "asphalt": ("ASP", "ASPH", "ASPHALT", "ASPHALTIC", "ASFALT", "ASFALTO", "ASPHALTE", "BIT", "BITU",
                "BITUMEN", "BITUMINOUS", "BITUMINOSO", "TAR", "TARMAC", "MACADAM", "PEM", "BLACKTOP",
                "SEALED", "PAVED", "PAV", "PAVEMENT", "PER", "PERMANENT", "HARD", "COP", "COM",
                "COMPOSITE", "MAC", "BITUM", "TARRED"),
    "concrete": ("CON", "CONC", "CONCRETE", "CEMENT", "BETON", "HORMIGON", "CONCRETO"),
    "grass": ("TURF", "GRS", "GRASS", "GRASSED", "SOD", "GRAS", "GRAMA", "CESPED", "HERBE", "GAZON",
              "PASTO", "ERBA", "TRAWA", "GRAMADO"),
    "gravel": ("GRE", "GRVL", "GVL", "GRV", "GRAVEL", "GRAVA", "CASCALHO", "CRUSHED", "CORAL", "PICARRA",
               "LATERITE", "LAT", "COR", "CALICHE", "CALCRETE", "CINDER", "CINDERS", "SHALE", "ROCK", "STONE",
               "SCORIA", "RIPIO", "OILGRAVEL"),
    "dirt": ("DIRT", "EARTH", "SOIL", "GROUND", "CLAY", "CLA", "LOAM", "SILT", "TER", "TERRA", "TIERRA",
             "TERRE", "TERRENO", "BARRO", "UNPAVED", "NATURAL", "MUD", "LAKEBED", "SALT"),
    "sand": ("SAND", "SAN", "ARENA", "AREIA", "BEACH"),
    "water": ("WATER", "WAT", "H2O"),
    "brick": ("BRICK", "BRI", "COBBLESTONE", "PAVERS"),
    "snow": ("SNOW", "SNO", "NEIGE"),
    "ice": ("ICE",),
    "mats": ("MATS", "MAT", "PSP", "MARSTON", "PIERCED", "STEEL", "MET", "METAL", "ALUMINUM", "ALUM"),
    "wood": ("WOOD", "WOODEN", "DECK"),
    "rooftop": ("ROOF", "ROOFTOP", "ROOF-TOP"),
}
SURFACE_OF = {tok: cls for cls, toks in SURFACE_TOKENS.items() for tok in toks}
CONDITIONS = {"E": "excellent", "G": "good", "F": "fair", "P": "poor", "L": "failed"}
PAVED = ("asphalt", "concrete", "brick")
# BeamNG ground models (gameengine.zip art/groundmodels.json, 0.39.4; docs/research/
# 2026-10-10-world-data-sources.md §4.3). There is no CONCRETE model ("concrete" is an alias of ASPHALT)
# and no WATER model (a water runway is not ground: None).
GROUND_MODEL = {"asphalt": "ASPHALT", "concrete": "ASPHALT", "brick": "COBBLESTONE", "grass": "GRASS", "gravel": "GRAVEL",
                "dirt": "DIRT", "sand": "SAND", "water": None, "snow": "SNOW", "ice": "ICE",
                "mats": "METAL", "wood": "WOOD", "rooftop": None}
RUNWAY_IDENT = re.compile(r"^(0?[1-9]|[12][0-9]|3[0-6])([LCR]?)$")


def surface_class(raw, lighted=False):
    """(class, condition, ground model, paved, known) of an OurAirports surface text. The first
    recognised word is the main surface (FAA lists the dominant one first: ASPH-TURF is mostly
    asphalt); a trailing one-letter FAA condition (E/G/F/P/L) after it is the condition. An unknown
    or empty surface is asphalt when the runway is lighted (lit runways are paved in practice), dirt
    otherwise (known = False)."""
    txt = unicodedata.normalize("NFKD", raw or "").encode("ascii", "ignore").decode().upper()
    toks = [t for t in re.split(r"[^A-Z0-9]+", txt) if t]
    cls = cond = None
    for i, t in enumerate(toks):
        if cls is None:
            if t in SURFACE_OF:
                cls = SURFACE_OF[t]
            elif len(t) > 3 and t[:4] in ("ASPH", "CONC", "GRAS", "GRAV", "TURF", "DIRT"):
                cls = SURFACE_OF.get(t[:4], {"GRAS": "grass", "GRAV": "gravel"}.get(t[:4]))
        elif len(t) == 1 and t in CONDITIONS and cond is None:
            cond = CONDITIONS[t]
    known = cls is not None
    if cls is None:
        cls = "asphalt" if lighted else "dirt"
    gm = GROUND_MODEL[cls]
    if cls == "asphalt" and cond in ("poor", "failed"):
        gm = "ASPHALT_OLD"
    return cls, cond, gm, cls in PAVED, known


# --- the model ----------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class RunwayEnd:
    ident: str                      # "10", "28L", "N", "" ...
    lat: float
    lon: float
    elev_m: float | None            # MSL (data, else the airport's elevation, else None: the DEM decides)
    elev_source: str                # "data" / "airport" / "none"
    heading: float                  # true degrees: the direction of a landing on this end
    displaced_m: float              # displaced threshold length (0 = none)
    position: str                   # "data" / "computed"


@dataclass(frozen=True, slots=True)
class Runway:
    id: int                         # OurAirports runway id (persistent)
    airport_id: int
    airport_ident: str
    airport_type: str
    airport_name: str
    country: str
    le: RunwayEnd                   # low-numbered end ("from")
    he: RunwayEnd                   # high-numbered end
    length_m: float                 # le -> he (surveyed: the ends' distance)
    width_m: float
    width_source: str               # "data" / "default"
    surface_raw: str
    surface: str                    # class (SURFACE_TOKENS keys)
    condition: str | None           # FAA condition word, if given
    ground_model: str | None        # BeamNG ground model name (None: water / rooftop)
    paved: bool
    surface_known: bool
    lighted: bool
    closed: bool
    quality: str                    # QUALITIES
    length_data_m: float | None     # length_ft as given (m)
    flags: tuple = ()               # data-quality notes ("length_mismatch", "elev_from_airport", ...)

    @property
    def key(self):
        return f"oa:{self.id}"

    @property
    def name(self):
        return f"{self.airport_ident} {self.le.ident or '?'}/{self.he.ident or '?'}"

    @property
    def center(self):
        """(lat, lon) of the midpoint (the ECEF chord's midpoint, dropped onto the ellipsoid)."""
        lat, lon = midpoints(np.array([[self.le.lat, self.le.lon]]), np.array([[self.he.lat, self.he.lon]]))
        return float(lat[0]), float(lon[0])

    @property
    def bearing(self):
        """True bearing le -> he in degrees [0, 360)."""
        return self.le.heading

    @property
    def water(self):
        return self.surface == "water"


@dataclass(frozen=True, slots=True)
class Helipad:
    id: int
    airport_ident: str
    airport_type: str
    ident: str
    lat: float
    lon: float
    position: str                   # "data" / "airport"
    length_m: float | None
    width_m: float | None
    surface: str
    ground_model: str | None
    lighted: bool
    closed: bool
    elev_m: float | None

    @property
    def key(self):
        return f"oa:{self.id}"


@dataclass(frozen=True, slots=True)
class Airport:
    id: int
    ident: str
    type: str
    name: str
    lat: float
    lon: float
    elev_m: float | None
    country: str
    municipality: str
    region: str = ""                # ISO 3166-2 (OurAirports iso_region, e.g. "US-CA"): furniture.lamp_region's state


def _pack_column(values):
    """values (a list, one per runway) in a form that pickles and loads as a whole: (kind, data...). _unpack_value gives
    each one back as it was, its type too (the ground keys hash the rows' repr: airportgrade._digest)."""
    kinds = {type(v) for v in values}
    if kinds == {bool}:
        return ("b", np.array(values, bool))
    if kinds == {float}:
        return ("f", np.array(values, np.float64))
    if kinds == {float, type(None)}:
        there = np.array([v is not None for v in values], bool)
        return ("n", np.array([0.0 if v is None else v for v in values], np.float64), there)
    if kinds == {int} and max(map(abs, values)) < 2 ** 63:
        return ("i", np.array(values, np.int64))
    if kinds <= {str, type(None)} or (kinds == {tuple} and all(type(x) is str for v in values for x in v)):
        at = {}                         # (each distinct value once, and which one each row has)
        rows = [at.setdefault(v, len(at)) for v in values]
        return ("s", list(at), np.array(rows, np.int32))
    return ("o", list(values))


def _unpack_value(col, i):
    kind, data = col[0], col[1]
    if kind == "s":
        return data[col[2][i]]
    if kind == "n":
        return data[i].item() if col[2][i] else None
    return data[i] if kind == "o" else data[i].item()


_END_FIELDS = tuple(RunwayEnd.__dataclass_fields__)
_ROW_FIELDS = tuple(f for f in Runway.__dataclass_fields__ if f not in ("le", "he"))


class RunwayTable(Sequence):
    """AirportDB.runways as columns: a Runway is made when its row is first asked for, then kept (the same object each
    time, as in a list). For the run file (write_run): each worker process read 19,635 Runway and 39,270 RunwayEnd
    objects back (about 0.23 s and 30 MB a process, now 0.01 s) and graded by a few of them."""

    def __init__(self, n, rows, le, he):
        self.n, self._rows, self._le, self._he = n, rows, le, he
        self._made = {}

    @classmethod
    def of(cls, runways):
        return cls(len(runways), [_pack_column([getattr(r, f) for r in runways]) for f in _ROW_FIELDS],
                   *([_pack_column([getattr(getattr(r, e), f) for r in runways]) for f in _END_FIELDS]
                     for e in ("le", "he")))

    def ids(self):
        """(n,) int64: every runway's id, without making one."""
        col = self._rows[_ROW_FIELDS.index("id")]
        return col[1].copy() if col[0] == "i" else np.array([_unpack_value(col, i) for i in range(self.n)], np.int64)

    def __reduce__(self):
        return RunwayTable, (self.n, self._rows, self._le, self._he)

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(self.n))]
        i = operator.index(i)
        if i < 0:
            i += self.n
        if not 0 <= i < self.n:
            raise IndexError("runway index out of range")
        got = self._made.get(i)
        if got is None:
            le, he = (RunwayEnd(*[_unpack_value(c, i) for c in cols]) for cols in (self._le, self._he))
            rw = Runway(le=le, he=he, **{f: _unpack_value(c, i) for f, c in zip(_ROW_FIELDS, self._rows)})
            got = self._made.setdefault(i, rw)      # (two threads at once: the first one's, for both)
        return got

    def __eq__(self, other):
        if not isinstance(other, (list, RunwayTable)):
            return NotImplemented
        return len(self) == len(other) and all(a == b for a, b in zip(self, other))

    __hash__ = None


def _num(v):
    v = (v or "").strip()
    if not v:
        return None
    try:
        x = float(v)
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def _int(v, default=0):
    x = _num(v)
    return int(x) if x is not None else default


MAX_ROW_ID = 2 ** 53             # a runway row's id at most (an int64 index, and _int's float round trip exact)


def _row_id(v):
    """A runway row's id: a whole number 0..MAX_ROW_ID, else None (missing, not whole, or too large: the row is left
    out, Codex r2 #9)."""
    x = _num(v)
    if x is None or x != math.floor(x) or not 0 <= x <= MAX_ROW_ID:
        return None
    try:
        n = int((v or "").strip())
    except ValueError:
        n = int(x)                      # ("101.0": the whole number _int reads)
    return n if 0 <= n <= MAX_ROW_ID else None


def _flag(v):
    return (v or "").strip().lower() in ("1", "yes", "true")


def _bearing(lat0, lon0, lat1, lon1):
    """True bearing (deg) and distance (m) from point 0 to point 1 (in 0's tangent plane)."""
    f = geodesy.EnuFrame(lat0, lon0, 0.0)
    e, n, _ = f.geodetic_to_enu(lat1, lon1, 0.0)
    return math.degrees(dmath.atan2(e, n)) % 360.0, math.hypot(e, n)


def _offset(lat, lon, heading, dist):
    """The point dist m from (lat, lon) along the true heading (tangent plane: mm-exact at runway lengths)."""
    f = geodesy.EnuFrame(lat, lon, 0.0)
    h = math.radians(heading)
    la, lo, _ = f.enu_to_geodetic(dist * dmath.sin(h), dist * dmath.cos(h), 0.0)
    return float(la), float(lo)


runway_code = runwaygeom.runway_code
midpoints = runwaygeom.midpoints


DEFAULT_WIDTH = {True: {1: 18.0, 2: 23.0, 3: 30.0, 4: 45.0}, False: {1: 15.0, 2: 18.0, 3: 23.0, 4: 30.0}}


def default_width(length_m, paved):
    """Width (m) when the data has none: ICAO Annex 14 3.1.10's minimum per code number for paved
    runways (18 / 23 / 30 / 45 m), a little narrower for unpaved strips."""
    return DEFAULT_WIDTH[bool(paved)][runway_code(length_m)]


def is_helipad(row, airport_type):
    le = (row.get("le_ident") or "").strip().upper()
    return bool(re.match(r"^H\d*$", le)) or (airport_type == "heliport" and not RUNWAY_IDENT.match(le))


def designator(ident, heading):
    """(number 1..36, side '', 'L', 'C' or 'R', from_heading) of a runway end: the data's ident when it
    is a valid designator, else the true heading / 10 (real designators use the magnetic heading; the
    difference is the local declination, so this guess is flagged)."""
    m = RUNWAY_IDENT.match((ident or "").strip().upper())
    if m:
        return int(m.group(1)), m.group(2), False
    n = int(math.floor(heading / 10.0 + 0.5)) % 36
    return (36 if n == 0 else n), "", True


# --- parsing ------------------------------------------------------------------------------------
class DataError(ValueError):
    """A CSV that is not the OurAirports file (missing columns, no rows)."""


def _rows(data, required, name):
    text = data.decode("utf-8-sig") if isinstance(data, (bytes, bytearray)) else data
    rd = csv.DictReader(io.StringIO(text, newline=""))
    missing = [c for c in required if c not in (rd.fieldnames or ())]
    if missing:
        raise DataError(f"{name}: columns missing: {', '.join(missing)}")
    return list(rd)


def _end(row, p, lat, lon, heading, position, airport_elev):
    e = _num(row.get(f"{p}_elevation_ft"))
    if e is not None:
        elev, src = e * FT, "data"
    elif airport_elev is not None:
        elev, src = airport_elev, "airport"
    else:
        elev, src = None, "none"
    d = _num(row.get(f"{p}_displaced_threshold_ft"))
    return RunwayEnd(ident=(row.get(f"{p}_ident") or "").strip(), lat=float(lat), lon=float(lon),
                     elev_m=elev, elev_source=src, heading=float(heading) % 360.0,
                     displaced_m=max(0.0, d * FT) if d else 0.0, position=position)


def build_runway(row, ap, single):
    """A Runway from one runways.csv row (ap: its Airport; single: the airport has only this runway),
    or (None, skip reason)."""
    flags = []
    length_data = _num(row.get("length_ft"))
    length_data = length_data * FT if length_data and length_data > 0 else None
    lighted, closed = _flag(row.get("lighted")), _flag(row.get("closed"))
    raw = (row.get("surface") or "").strip()
    cls, cond, gm, paved, known = surface_class(raw, lighted)
    if not known:
        flags.append("surface_unknown")
    le_lat, le_lon = _num(row.get("le_latitude_deg")), _num(row.get("le_longitude_deg"))
    he_lat, he_lon = _num(row.get("he_latitude_deg")), _num(row.get("he_longitude_deg"))
    le_h, he_h = _num(row.get("le_heading_degT")), _num(row.get("he_heading_degT"))
    has_le = le_lat is not None and le_lon is not None and abs(le_lat) <= 90 and abs(le_lon) <= 180
    has_he = he_lat is not None and he_lon is not None and abs(he_lat) <= 90 and abs(he_lon) <= 180
    if has_le and has_he:
        brg, dist = _bearing(le_lat, le_lon, he_lat, he_lon)
        if dist < COINCIDENT_M:
            has_he = False              # one point given twice: treat as one end
            flags.append("ends_coincide")
    quality = None
    if has_le and has_he:
        if length_data:
            r = dist / length_data
            if not (LENGTH_RATIO[0] <= r <= LENGTH_RATIO[1]) and abs(dist - length_data) > 100.0:
                return None, "inconsistent_ends"
            if abs(dist - length_data) > max(30.0, 0.05 * length_data):
                flags.append("length_mismatch")
        quality, length = "surveyed", dist
        if le_h is not None and abs((le_h - brg + 180) % 360 - 180) > 5:
            flags.append("heading_mismatch")
        le_pos = he_pos = "data"
        hdg = brg
    elif (has_le or has_he) and length_data:
        if has_le and le_h is not None:
            hdg = le_h
        elif has_he and he_h is not None:
            hdg = (he_h + 180.0) % 360.0
        elif le_h is not None:
            hdg = le_h
        elif he_h is not None:
            hdg = (he_h + 180.0) % 360.0
        else:
            return None, "no_heading"
        length = length_data
        if has_le:
            he_lat, he_lon = _offset(le_lat, le_lon, hdg, length)
            le_pos, he_pos = "data", "computed"
        else:
            le_lat, le_lon = _offset(he_lat, he_lon, (hdg + 180.0) % 360.0, length)
            le_pos, he_pos = "computed", "data"
        quality = "derived"
    elif single and length_data and (le_h is not None or he_h is not None):
        hdg = le_h if le_h is not None else (he_h + 180.0) % 360.0
        length = length_data
        le_lat, le_lon = _offset(ap.lat, ap.lon, (hdg + 180.0) % 360.0, length / 2)
        he_lat, he_lon = _offset(ap.lat, ap.lon, hdg, length / 2)
        le_pos = he_pos = "computed"
        quality = "arp"
    else:
        if not (has_le or has_he):
            return None, "no_position"
        return None, "no_length" if not length_data else "no_heading"
    if length < MIN_LENGTH_M:
        return None, "too_short"
    w = _num(row.get("width_ft"))
    if w and w > 0:
        width, wsrc = w * FT, "data"
        if width > 0.5 * length or width > MAX_WIDTH_M:
            width, wsrc = default_width(length, paved), "default"
            flags.append("width_implausible")
    else:
        width, wsrc = default_width(length, paved), "default"
        flags.append("width_default")
    le = _end(row, "le", le_lat, le_lon, hdg, le_pos, ap.elev_m)
    he = _end(row, "he", he_lat, he_lon, (hdg + 180.0) % 360.0, he_pos, ap.elev_m)
    for e in (le, he):
        if e.elev_source != "data":
            flags.append(f"{'le' if e is le else 'he'}_elev_{e.elev_source}")
        if e.displaced_m > 0.5 * length:
            flags.append("displaced_implausible")
    return Runway(id=_int(row.get("id")), airport_id=ap.id, airport_ident=ap.ident, airport_type=ap.type,
                  airport_name=ap.name, country=ap.country, le=le, he=he, length_m=float(length),
                  width_m=float(width), width_source=wsrc, surface_raw=raw, surface=cls, condition=cond,
                  ground_model=gm, paved=paved, surface_known=known, lighted=lighted, closed=closed,
                  quality=quality, length_data_m=length_data, flags=tuple(flags)), None


def build_helipad(row, ap):
    lat, lon = _num(row.get("le_latitude_deg")), _num(row.get("le_longitude_deg"))
    pos = "data"
    if lat is None or lon is None:
        lat, lon, pos = ap.lat, ap.lon, "airport"
    lighted = _flag(row.get("lighted"))
    cls, _, gm, _, _ = surface_class(row.get("surface"), lighted)
    ln, w = _num(row.get("length_ft")), _num(row.get("width_ft"))
    e = _num(row.get("le_elevation_ft"))
    return Helipad(id=_int(row.get("id")), airport_ident=ap.ident, airport_type=ap.type,
                   ident=(row.get("le_ident") or "").strip(), lat=float(lat), lon=float(lon), position=pos,
                   length_m=ln * FT if ln else None, width_m=w * FT if w else None, surface=cls,
                   ground_model=gm, lighted=lighted, closed=_flag(row.get("closed")),
                   elev_m=e * FT if e is not None else ap.elev_m)


# --- the index ----------------------------------------------------------------------------------
def _chord(a, b):
    """Great-circle distance (m) between the rows of (n, 2) lat/lon arrays a and b (spherical; NaN where not finite)."""
    pa, pb = np.radians(a[:, 0]), np.radians(b[:, 0])
    dl = np.radians(b[:, 1]) - np.radians(a[:, 1])
    h = dnp.sq(dnp.sin((pb - pa) / 2)) + dnp.cos(pa) * dnp.cos(pb) * dnp.sq(dnp.sin(dl / 2))
    return 2 * EARTH_R * dnp.arcsin(np.sqrt(np.clip(h, 0.0, 1.0)))


def _hav(lat0, lon0, lat, lon):
    """Great-circle distance (m) from one point to arrays of points (spherical: a prefilter)."""
    p0, p = math.radians(lat0), np.radians(lat)
    dp, dl = p - p0, np.radians(lon) - math.radians(lon0)
    a = dnp.sq(dnp.sin(dp / 2)) + dmath.cos(p0) * dnp.cos(p) * dnp.sq(dnp.sin(dl / 2))
    return 2 * EARTH_R * dnp.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def _band(lat_sorted, order, lat, lon, lons, r_m):
    """Indices (ascending) of the points within a lat/lon box sure to hold every point within r_m (great circle) of
    (lat, lon): a prefilter before _hav (the same points pass, ~47k runways otherwise each query). lat_sorted / order:
    the points' latitudes sorted and their argsort; lons the points' longitudes. The latitude band always holds (a
    great circle's latitude changes no faster than its length); the longitude test compares modulo 360 (a band across
    the antimeridian keeps it, Codex r5 #2: None there made every runway a candidate of every query, quadratic over a
    chain of strips on 180 degrees); a pole within reach (or a longitude reach of half the world) keeps the latitude
    band only. None: a non-finite query (test them all, as before)."""
    if not (math.isfinite(lat) and math.isfinite(lon) and math.isfinite(r_m)):
        return None
    dlat = math.degrees(r_m / EARTH_R) * 1.001 + 1e-9
    i0 = int(np.searchsorted(lat_sorted, lat - dlat, side="left"))
    i1 = int(np.searchsorted(lat_sorted, lat + dlat, side="right"))
    cand = order[i0:i1]
    if abs(lat) + dlat < 89.0:
        dlon = dlat / dmath.cos(math.radians(abs(lat) + dlat))
        if dlon < 180.0:
            cand = cand[np.abs((lons[cand] - lon + 180.0) % 360.0 - 180.0) <= dlon]
    return np.sort(cand)


def in_box(box, lat, lon):
    """Which points (lat/lon arrays) lie in an AirportDB.influence_box."""
    la0, la1, west, width = box
    lat = np.asarray(lat, np.float64)
    lon = np.asarray(lon, np.float64)
    ok = (lat >= la0) & (lat <= la1)
    if width >= 360.0:
        return ok
    return ok & (((lon - west) % 360.0) <= width)


def _seg_dist(e0, n0, e1, n1):
    """Distance from the origin to the segment (e0, n0)-(e1, n1), arrays."""
    de, dn = e1 - e0, n1 - n0
    ll = de * de + dn * dn
    t = np.where(ll > 0, np.clip(-(e0 * de + n0 * dn) / np.where(ll > 0, ll, 1.0), 0.0, 1.0), 0.0)
    return dnp.hypot(e0 + t * de, n0 + t * dn)


class AirportDB:
    """Every airport, runway and helipad of one OurAirports snapshot, with spatial queries. A pure
    function of the two files: rows sorted by their integer ids, so results never depend on the
    file's row order."""

    def __init__(self, airports, runways, helipads, stats, snapshot):
        self.airports = airports                        # ident -> Airport
        self.runways = runways                          # list (a run file's: RunwayTable), sorted by id
        self.helipads = helipads                        # list, sorted by id
        self.stats = stats                              # Counter: parsed / skipped by reason / flags
        self.snapshot = snapshot                        # "oa-<12 hex>" (content hash of both files)
        self._by_airport = {}
        for i, r in enumerate(runways):
            self._by_airport.setdefault(r.airport_ident, []).append(i)
        n = len(runways)
        self._le = np.array([(r.le.lat, r.le.lon) for r in runways], np.float64).reshape(n, 2)
        self._he = np.array([(r.he.lat, r.he.lon) for r in runways], np.float64).reshape(n, 2)
        self._mid = np.stack(midpoints(self._le, self._he), axis=1) if n else np.zeros((0, 2))
        self._half = np.array([r.length_m / 2 for r in runways], np.float64)
        self._qual = np.array([QUALITIES.index(r.quality) for r in runways], np.int8)
        self._closed = np.array([r.closed or r.airport_type == "closed" for r in runways], bool)
        self._hp = np.array([(h.lat, h.lon) for h in helipads], np.float64).reshape(len(helipads), 2)
        self._mid_order = np.argsort(self._mid[:, 0], kind="stable")
        self._mid_lat = self._mid[self._mid_order, 0]
        self._hp_order = np.argsort(self._hp[:, 0], kind="stable")
        self._hp_lat = self._hp[self._hp_order, 0]
        self._derive()

    def _derive(self):
        """The state computed from the rows and the memos, set by __init__ and again by __setstate__: unpickling (the
        parsed copy an earlier version kept, Store._parsed) runs no __init__ (#1588 unit G review F1)."""
        # graded at all: a length within MAX_LENGTH_M, by the row and by the ends' great-circle chord too (surveyed ends
        # half the world apart measured ~1,113 m in the le end's tangent plane, 12,756 km in the midpoint's, Codex r2 #8)
        ends = np.concatenate([self._le, self._he, self._mid], axis=1)
        self._ok = (np.isfinite(ends).all(axis=1) & np.isfinite(self._half) & (self._half <= MAX_LENGTH_M / 2)
                    & (_chord(self._le, self._he) <= MAX_LENGTH_M))
        self._half_max = float(self._half[self._ok].max()) if self._ok.any() else 0.0
        self._cells = {}                                # in_cell memo: (key, margin, quality, closed) -> runways
        self._group_of = {}                             # group memo: (quality, closed) -> {runway id: its group}
        self._infl = {}                                 # influence_box memo: frozenset of runway ids -> box
        self._sel = {}                                  # _select memo: (quality, closed) -> read-only mask
        self._ids = (self.runways.ids() if isinstance(self.runways, RunwayTable)
                     else np.array([r.id for r in self.runways], np.int64))         # ascending (runways sorted by id)
        if len(self._ids) > 1 and not (np.diff(self._ids) > 0).all():
            # (an older parsed copy kept every row of a repeated id: Store._parsed refuses it, Codex r2 #10)
            raise ValueError("airports: runway ids not unique and ascending")
        self._polar = np.flatnonzero(np.abs(self._mid[:, 0]) > POLAR_LAT)          # (the pair test's polar rule)

    def __setstate__(self, state):
        self.__dict__.update(state)
        self._derive()

    def _near_mid(self, lat, lon, r_m):
        """Indices of the runways whose midpoint may be within r_m (all of them when no box helps)."""
        c = _band(self._mid_lat, self._mid_order, lat, lon, self._mid[:, 1], r_m)
        return np.arange(len(self.runways)) if c is None else c

    @classmethod
    def from_csv(cls, airports_csv, runways_csv, snapshot=None):
        if snapshot is None:
            snapshot = snapshot_id(airports_csv, runways_csv)
        arows = _rows(airports_csv, REQUIRED_AIRPORT, "airports.csv")
        rrows = _rows(runways_csv, REQUIRED_RUNWAY, "runways.csv")
        if not arows or not rrows:
            raise DataError("airports.csv / runways.csv without rows")
        stats = Counter()
        airports = {}
        for a in sorted(arows, key=lambda a: _int(a.get("id"))):
            lat, lon = _num(a.get("latitude_deg")), _num(a.get("longitude_deg"))
            ident = (a.get("ident") or "").strip()
            if lat is None or lon is None or not ident or ident in airports:
                stats["airport_skipped"] += 1
                continue
            e = _num(a.get("elevation_ft"))
            airports[ident] = Airport(id=_int(a.get("id")), ident=ident, type=(a.get("type") or "").strip(),
                                      name=(a.get("name") or "").strip(), lat=lat, lon=lon,
                                      elev_m=e * FT if e is not None else None,
                                      country=(a.get("iso_country") or "").strip(),
                                      municipality=(a.get("municipality") or "").strip(),
                                      region=(a.get("iso_region") or "").strip())
        stats["airports"] = len(airports)
        bad = [r for r in rrows if _row_id(r.get("id")) is None]
        if bad:                         # (Codex r2 #9: an id past int64 aborted the parse, the refresh, the startup)
            stats["skip_bad_id"] += len(bad)
            log.warning("airports: %d runway row(s) without a usable id left out (first: %r)", len(bad),
                        (bad[0].get("id") or "")[:40])
            rrows = [r for r in rrows if _row_id(r.get("id")) is not None]
        # one row per id: the first by (id, the row's every field as text), whatever the file's order; two runways
        # sharing an id made the id index and the group memo order-dependent (Codex r2 #10)
        rrows.sort(key=lambda r: (_row_id(r.get("id")), sorted((str(k), str(v)) for k, v in r.items())))
        dup = [i for i in range(1, len(rrows)) if _row_id(rrows[i].get("id")) == _row_id(rrows[i - 1].get("id"))]
        if dup:
            stats["skip_duplicate_id"] += len(dup)
            log.warning("airports: %d runway row(s) repeating an id left out (first id: %d)", len(dup),
                        _row_id(rrows[dup[0]].get("id")))
            drop = set(dup)
            rrows = [r for i, r in enumerate(rrows) if i not in drop]
        count = Counter()
        for r in rrows:
            ap = airports.get((r.get("airport_ident") or "").strip())
            if ap is not None and not is_helipad(r, ap.type):
                count[ap.ident] += 1
        runways, helipads = [], []
        for r in rrows:
            ap = airports.get((r.get("airport_ident") or "").strip())
            if ap is None:
                stats["skip_no_airport"] += 1
                continue
            if is_helipad(r, ap.type):
                helipads.append(build_helipad(r, ap))
                continue
            rw, why = build_runway(r, ap, count[ap.ident] == 1)
            if rw is None:
                stats[f"skip_{why}"] += 1
                continue
            runways.append(rw)
            stats[f"quality_{rw.quality}"] += 1
            for f in rw.flags:
                stats[f"flag_{f}"] += 1
        stats["runways"] = len(runways)
        stats["helipads"] = len(helipads)
        stats["runway_rows"] = len(rrows)
        # only the airports with a runway or helipad kept (every lookup goes through those; the rest, ~70k strips
        # and heliports without one, cost ~50 MB of strings in every server process, a Steam Deck 2026-10-20)
        used = {r.airport_ident for r in runways} | {h.airport_ident for h in helipads}
        airports = {k: a for k, a in airports.items() if k in used}
        return cls(airports, runways, helipads, stats, snapshot)

    # --- lookups ----------------------------------------------------------------------------
    def airport(self, ident):
        return self.airports.get(ident)

    def runways_of(self, ident, min_quality="arp", include_closed=True):
        q = QUALITIES.index(min_quality)
        return [self.runways[i] for i in self._by_airport.get(ident, ())
                if self._qual[i] <= q and (include_closed or not self._closed[i])]

    def _select(self, min_quality, include_closed):
        """The selection mask (read only), memoised per (quality, closed): a pure function of the rows, so of this
        copy (every group() miss rebuilt it, O(N) a search: quadratic on a dense capped cluster, tq1588-g fix read 3).
        Threads: a racing miss computes the same mask; the dict write is atomic."""
        key = (min_quality, include_closed)
        m = self._sel.get(key)
        if m is None:
            m = self._select_mask(min_quality, include_closed)
            m.flags.writeable = False
            self._sel[key] = m
        return m

    def _select_mask(self, min_quality, include_closed):
        m = (self._qual <= QUALITIES.index(min_quality)) & self._ok
        if not include_closed:
            m &= ~self._closed
        return m

    def near(self, lat, lon, radius_m, min_quality="derived", include_closed=False):
        """[(distance m, Runway)] of the runways whose centreline comes within radius_m of the point,
        nearest first (ties by id). Closed runways (or runways of closed airports) only on request;
        `arp` (estimated) runways only with min_quality="arp"."""
        if not self.runways:
            return []
        c = self._near_mid(lat, lon, radius_m + self._half_max)
        m = self._select(min_quality, include_closed)[c]
        d0 = _hav(lat, lon, self._mid[c, 0], self._mid[c, 1]) - self._half[c]
        idx = c[np.flatnonzero(m & (d0 <= radius_m))]
        if not len(idx):
            return []
        f = geodesy.EnuFrame(lat, lon, 0.0)
        e0, n0, _ = f.geodetic_to_enu(self._le[idx, 0], self._le[idx, 1], 0.0)
        e1, n1, _ = f.geodetic_to_enu(self._he[idx, 0], self._he[idx, 1], 0.0)
        d = _seg_dist(np.asarray(e0), np.asarray(n0), np.asarray(e1), np.asarray(n1))
        out = [(float(dd), self.runways[i]) for dd, i in zip(d, idx) if dd <= radius_m]
        out.sort(key=lambda x: (round(x[0], 3), x[1].id))
        return out

    def helipads_near(self, lat, lon, radius_m, include_closed=False):
        if not self.helipads:
            return []
        c = _band(self._hp_lat, self._hp_order, lat, lon, self._hp[:, 1], radius_m)
        c = np.arange(len(self.helipads)) if c is None else c
        d = _hav(lat, lon, self._hp[c, 0], self._hp[c, 1])
        out = [(float(d[j]), self.helipads[i]) for j, i in zip(np.flatnonzero(d <= radius_m), c[d <= radius_m])
               if include_closed or not (self.helipads[i].closed or self.helipads[i].airport_type == "closed")]
        out.sort(key=lambda x: (round(x[0], 3), x[1].id))
        return out

    def in_cell(self, key, margin_m=None, min_quality="derived", include_closed=False):
        """Runways whose influence footprint (runwaygeom.footprint: the graded strip plus the largest
        blend, or the runway rectangle grown by margin_m) touches the z14 cell `key` (any z), sorted by
        id. Exact rectangle-against-cell test in the cell's tangent plane."""
        key = mapcells.check(mapcells.CellKey(*key))
        memo = (tuple(key), margin_m, min_quality, include_closed)
        hit = self._cells.get(memo)
        if hit is not None:
            return list(hit)
        out = self._in_cell(key, margin_m, min_quality, include_closed)
        if len(self._cells) >= 4096:
            self._cells.clear()
        self._cells[memo] = tuple(out)
        return out

    def _in_cell(self, key, margin_m, min_quality, include_closed):
        lon0, lat0, lon1, lat1 = key.bounds()
        clat, clon = key.center()
        half_diag = _hav(lat0, lon0, np.array([lat1]), np.array([lon1]))[0] / 2
        extra = (runwaygeom.MAX_REACH if margin_m is None else margin_m) + 200.0
        c = self._near_mid(clat, clon, half_diag + self._half_max + extra)
        m = self._select(min_quality, include_closed)[c]
        reach = self._half[c] + extra
        idx = c[np.flatnonzero(m & (_hav(clat, clon, self._mid[c, 0], self._mid[c, 1]) <= half_diag + reach))]
        if not len(idx):
            return []
        f = geodesy.EnuFrame(clat, clon, 0.0)
        cx, cy, _ = f.geodetic_to_enu(np.array([lat0, lat0, lat1, lat1]), np.array([lon0, lon1, lon1, lon0]), 0.0)
        cell_poly = np.stack([cx, cy], axis=1)
        out = []
        for i in idx:
            rw = self.runways[i]
            poly = runwaygeom.footprint_polygon(rw, f, margin_m)
            if _convex_overlap(poly, cell_poly):
                out.append(rw)
        return out

    def _related(self, i, j):
        """The pair test P of runways i and j (indices; see GROUP_K): measured from the smaller id, so P(i, j) is
        P(j, i) to the last bit whatever the platform's maths does with its arguments' order (review F2)."""
        if j < i:
            i, j = j, i
        (la0, lo0), (la1, lo1) = self._mid[i], self._mid[j]
        if abs(la0) > POLAR_LAT and abs(la1) > POLAR_LAT:
            return True
        d = float(_hav(float(la0), float(lo0), self._mid[j:j + 1, 0], self._mid[j:j + 1, 1])[0])
        return d <= GROUP_K * ((float(self._half[i]) + GROUP_C) + (float(self._half[j]) + GROUP_C))

    def group(self, rw, min_quality="derived", include_closed=False):
        """The runways graded together with rw (runwaygeom.groups: influence rectangles that overlap,
        transitively), in grading order: rw's connected component of that relation over the whole selection, the same
        from any of its runways (GROUP_K), so a cell or block that touches any of them grades the same set in the same
        order. Memoised for every runway the search met. A capped component (GROUP_CAP): [rw] alone, and capped() says
        so (airportgrade grades it by nothing); the search stops there, whichever member it started from."""
        memo = self._group_of.setdefault((min_quality, include_closed), {})
        hit = memo.get(rw.id)
        if hit is not None:
            return [rw] if hit == CAPPED else list(hit)
        k = int(np.searchsorted(self._ids, rw.id))
        sel = self._select(min_quality, include_closed)
        if k >= len(self._ids) or self._ids[k] != rw.id or not sel[k]:
            return [rw]                 # (not in the selection: graded with nothing)
        rho_max = self._half_max + GROUP_C
        found, todo = {k}, [k]
        capped = False
        while todo and not capped:      # the P-component of rw (breadth order is immaterial: a set)
            i = todo.pop()
            lat, lon = float(self._mid[i, 0]), float(self._mid[i, 1])
            c = self._near_mid(lat, lon, GROUP_K * (float(self._half[i]) + GROUP_C + rho_max))
            if abs(lat) > POLAR_LAT:
                c = np.union1d(c, self._polar)
            c = c[sel[c]]
            if len(c) > GROUP_CAP:      # (a band over the cap: counted before any pair test)
                capped = True
                break
            for j in c.tolist():
                if j in found or not self._related(i, j):
                    continue
                if len(found) >= GROUP_CAP or memo.get(int(self._ids[j])) == CAPPED:
                    capped = True       # (over the cap, or joined to a component found capped: the same one)
                    break
                found.add(j)
                todo.append(j)
        if capped:                      # every runway found is in the capped component: graded with nothing
            for i in found:
                memo[int(self._ids[i])] = CAPPED
            return [rw]
        out = None
        for g in runwaygeom.groups([self.runways[i] for i in sorted(found)]):
            t = tuple(g)
            for o in g:
                memo[o.id] = t
            if out is None and any(o.id == rw.id for o in g):
                out = g
        return list(out)

    def capped(self, rw, min_quality="derived", include_closed=False):
        """Is rw in a capped component (GROUP_CAP; group() searches it if not yet memoised)? False outside the
        selection."""
        memo = self._group_of.get((min_quality, include_closed))
        if memo is None or rw.id not in memo:
            self.group(rw, min_quality, include_closed)
            memo = self._group_of[(min_quality, include_closed)]
        return memo.get(rw.id) == CAPPED

    def groups_in_cell(self, key, min_quality="derived", include_closed=False):
        """The grading groups (lists of runways) whose ground reaches cell `key`, each whole, ordered by their first
        runway's id: a group's graded strip (in_cell's footprint) or the ground its smoothing changes (airportsmooth.
        reach_m past any of its runways' pavement, + REACH_PAD_M) meets the cell. Every reader of airport ground goes
        through here (airportgrade._groups), so a point's height is the same alone, in any batch and from either side of
        a cell boundary (#1588 Codex r1 F1: the smoothing reached 950 m, the strip footprint 250 m). Memoised."""
        key = mapcells.check(mapcells.CellKey(*key))
        memo = ("groups", tuple(key), min_quality, include_closed)
        hit = self._cells.get(memo)
        if hit is not None:
            return [list(g) for g in hit]
        strip = {rw.id: rw for rw in self.in_cell(key, None, min_quality, include_closed)}
        cand = dict(strip)
        for rw in self.in_cell(key, SMOOTH_FIND_M, min_quality, include_closed):
            cand.setdefault(rw.id, rw)
        seen, out = set(), []
        for rid in sorted(cand):
            if rid in seen:
                continue
            g = self.group(cand[rid], min_quality, include_closed)
            ids = frozenset(o.id for o in g)
            seen |= ids
            if ids & strip.keys() or self._reach_meets(key, g):
                out.append(g)
        out.sort(key=lambda g: min(o.id for o in g))
        if len(self._cells) >= 4096:
            self._cells.clear()
        self._cells[memo] = tuple(tuple(g) for g in out)
        return out

    def groups_in_box(self, la0, lo0, la1, lo1, min_quality="derived", include_closed=False):
        """The grading groups whose ground can reach the lat/lon box (west lo0 to east lo1; lo1 < lo0 crosses the
        antimeridian), each whole, ordered by their first runway's id: the groups of every selected runway whose
        midpoint lies in the box grown by its half length + BOX_GROW_M (a latitude band by the longest, then each
        runway's own latitude and longitude reach; every longitude near a pole). A superset of what the box's cells
        give (groups_in_cell): a group found where its ground does not reach changes no bit (airportgrade). For a
        batch over too many map cells (a far tile, #1588 Codex r1 #3; airportgrade keeps of these only the groups whose
        influence_box holds one of its points) and the far items' area tag (airportgrade.area_tags)."""
        la0, la1 = sorted((float(la0), float(la1)))
        deg = math.degrees(1.0 / EARTH_R) * 1.001                   # degrees of latitude per metre, with a margin
        dlat = (self._half_max + BOX_GROW_M) * deg + 1e-9
        i0 = int(np.searchsorted(self._mid_lat, la0 - dlat, side="left"))
        i1 = int(np.searchsorted(self._mid_lat, la1 + dlat, side="right"))
        c = np.sort(self._mid_order[i0:i1])
        c = c[self._select(min_quality, include_closed)[c]]           # (finite lengths only past here)
        dl = (self._half[c] + BOX_GROW_M) * deg + 1e-9              # (each runway's own reach)
        lat = self._mid[c, 0]
        keep = (lat >= la0 - dl) & (lat <= la1 + dl)
        top = max(abs(la0), abs(la1)) + dl
        width = (float(lo1) - float(lo0)) % 360.0
        polar = top >= 89.0
        dlon = dl / dnp.cos(np.radians(np.where(polar, 0.0, top)))
        lon_ok = ((self._mid[c, 1] - (float(lo0) - dlon)) % 360.0) <= width + 2 * dlon
        keep &= polar | (width + 2 * dlon >= 360.0) | lon_ok
        seen, out = set(), []
        for i in c[keep].tolist():
            rw = self.runways[i]
            if rw.id in seen:
                continue
            g = self.group(rw, min_quality, include_closed)
            seen |= {o.id for o in g}
            out.append(g)
        out.sort(key=lambda g: min(o.id for o in g))
        return out

    def influence_box(self, group):
        """(lat0, lat1, west, width): a lat/lon box holding every point the group's ground changes (its strips'
        footprint, runwaygeom.reach_rect(B_MAX), and its smoothing's rectangle, airportsmooth.reach_m past the pavement;
        both + REACH_PAD_M), the points west .. west + width (degrees east, mod 360: across 180 too; width 360 every
        longitude, past INFLUENCE_POLE_LAT). Each rectangle's edges sampled INFLUENCE_EDGE_N times in the runway's own
        frame (a tangent-plane line bulges cm in lat/lon between them), then grown by INFLUENCE_PAD_M: a point near the
        box's edge has weight 0 there, so a platform's last bit there changes no height (#1588 Codex r2 #1). A pure
        function of the rows; memoised."""
        key = frozenset(r.id for r in group)
        hit = self._infl.get(key)
        if hit is not None:
            return hit
        geoms = [runwaygeom.geometry(r) for r in sorted(group, key=lambda r: r.id)]
        reach = airportsmooth.reach_m(geoms) + REACH_PAD_M
        n = INFLUENCE_EDGE_N
        u = np.linspace(0.0, 1.0, n)
        las, los = [], []
        for g in geoms:
            s0, s1, th = g.reach_rect(runwaygeom.B_MAX + REACH_PAD_M)
            for a0, a1, h in ((s0, s1, th), (-reach, g.length + reach, g.paved_half + reach)):
                along = a0 + (a1 - a0) * u
                across = -h + 2.0 * h * u
                la, lo = g.latlon(np.concatenate([along, along, np.full(n, a0), np.full(n, a1)]),
                                  np.concatenate([np.full(n, -h), np.full(n, h), across, across]))
                las.append(la)
                los.append(lo)
        la, lo = np.concatenate(las), np.concatenate(los)
        ref = geoms[0].lon_c
        off = (lo - ref + 180.0) % 360.0 - 180.0
        dla = INFLUENCE_PAD_M * math.degrees(1.0 / EARTH_R) * 1.001
        la0, la1 = float(la.min()) - dla, float(la.max()) + dla
        top = max(abs(la0), abs(la1))
        if not (np.isfinite(la).all() and np.isfinite(off).all()):
            box = (-90.0, 90.0, -180.0, 360.0)              # (not finite: everywhere, a superset)
        elif top >= INFLUENCE_POLE_LAT:
            pole = self._pole_in_reach(geoms, reach)
            # (a pole inside a runway's reach: the box reaches it; its sampled edges can miss it, Codex r3 #11)
            box = (-90.0 if pole < 0 else la0, 90.0 if pole > 0 else la1, -180.0, 360.0)
        else:
            dlo = dla / dmath.cos(math.radians(top))
            width = float(off.max() - off.min()) + 2.0 * dlo
            box = (la0, la1, ref + float(off.min()) - dlo, width) if width < 360.0 else (la0, la1, -180.0, 360.0)
        self._infl[key] = box
        return box

    @staticmethod
    def _pole_in_reach(geoms, reach):
        """+1 / -1 when the North / South Pole lies within a circle about some runway's midpoint holding both
        rectangles influence_box samples (grown by INFLUENCE_PAD_M), else 0 (Codex r3 #11)."""
        m = 1.001 * math.degrees(1.0 / EARTH_R)
        for g in geoms:
            s0, s1, th = g.reach_rect(runwaygeom.B_MAX + REACH_PAD_M)
            r = INFLUENCE_PAD_M + max(math.hypot(max(abs(a0 - g.length / 2.0), abs(a1 - g.length / 2.0)), h)
                                      for a0, a1, h in ((s0, s1, th), (-reach, g.length + reach, g.paved_half + reach)))
            if 90.0 - abs(g.lat_c) <= r * m:
                return 1 if g.lat_c > 0 else -1
        return 0

    def count_near(self, rw, r_m, min_quality="derived", include_closed=False):
        """How many selected runways (rw too, if selected) have their midpoint within r_m (great circle) of rw's."""
        k = int(np.searchsorted(self._ids, rw.id))
        if k >= len(self._ids) or self._ids[k] != rw.id:
            return 0
        lat, lon = float(self._mid[k, 0]), float(self._mid[k, 1])
        c = self._near_mid(lat, lon, r_m)
        c = c[self._select(min_quality, include_closed)[c]]
        return int(np.count_nonzero(_hav(lat, lon, self._mid[c, 0], self._mid[c, 1]) <= r_m))

    def _reach_meets(self, key, group):
        """Does the ground group's smoothing changes (each runway's pavement grown by airportsmooth.reach_m +
        REACH_PAD_M) meet cell key? Exact rectangle-against-cell test in the cell's tangent plane (as _in_cell)."""
        geoms = [runwaygeom.geometry(r) for r in sorted(group, key=lambda r: r.id)]
        reach = airportsmooth.reach_m(geoms) + REACH_PAD_M
        lon0, lat0, lon1, lat1 = key.bounds()
        clat, clon = key.center()
        f = geodesy.EnuFrame(clat, clon, 0.0)
        cx, cy, _ = f.geodetic_to_enu(np.array([lat0, lat0, lat1, lat1]), np.array([lon0, lon1, lon1, lon0]), 0.0)
        cell_poly = np.stack([cx, cy], axis=1)
        for g in geoms:
            th = g.paved_half + reach
            la, lo = g.latlon(np.array([-reach, g.length + reach, g.length + reach, -reach]), np.array([-th, -th, th, th]))
            e, n, _ = f.geodetic_to_enu(la, lo, 0.0)
            if _convex_overlap(np.stack([np.asarray(e), np.asarray(n)], axis=1), cell_poly):
                return True
        return False

    def summary(self):
        return {"snapshot": self.snapshot, **dict(sorted(self.stats.items()))}

    def lean(self):
        """A copy for the worker processes' runway grading (airportgrade: groups_in_cell -> in_cell / group / near, the
        runways alone): without the airports' records and the helipads. ~14 of the ~31 MB the parsed snapshot held in
        every one of the server's processes, the biggest Python object in most workers (a Steam Deck's trace,
        2026-11-04: 33 MB of 36-45 MB traced in each)."""
        import copy
        c = copy.copy(self)
        c.airports, c.helipads, c._by_airport, c._cells, c._group_of, c._infl, c._sel = {}, [], {}, {}, {}, {}, {}
        c._hp = np.zeros((0, 2))
        c._hp_order = np.zeros(0, np.int64)
        c._hp_lat = np.zeros(0)
        return c


def _convex_overlap(a, b):
    """Separating-axis test for two convex polygons ((k, 2) arrays)."""
    for poly in (a, b):
        k = len(poly)
        for i in range(k):
            ex, ey = poly[(i + 1) % k] - poly[i]
            nx, ny = -ey, ex
            pa = dnp.matmul(a, np.array([nx, ny]))
            pb = dnp.matmul(b, np.array([nx, ny]))
            if pa.max() < pb.min() or pb.max() < pa.min():
                return False
    return True


def snapshot_id(airports_csv, runways_csv):
    h = hashlib.sha256()
    for d in (airports_csv, runways_csv):
        h.update(hashlib.sha256(d).digest())
    return "oa-" + h.hexdigest()[:12]


# --- download, cache, refresh -------------------------------------------------------------------
class AirportsUnavailable(IOError):
    """No copy on disk and the download failed (or --offline)."""


class Store:
    """The OurAirports files under <cache>/airports/ourairports/ (see the module docstring)."""

    def __init__(self, cache_dir=DEFAULT_CACHE, fetcher=None, wall=time.time, base_url=DATA_URL):
        self.root = os.path.join(cache_dir, "airports", "ourairports")
        self.fetcher = fetcher if fetcher is not None else netfetch.Fetcher()
        self.wall = wall
        self.base_url = base_url
        self._lock = threading.Lock()
        self._db = None                 # (generation, AirportDB)

    @property
    def pointer_path(self):
        return os.path.join(self.root, "current.json")

    def pointer(self):
        try:
            with open(self.pointer_path, encoding="utf-8") as f:
                p = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(p, dict) or not isinstance(p.get("gen"), str) or "/" in p["gen"] or \
                not all(os.path.exists(os.path.join(self.root, p["gen"], n)) for n in FILES):
            return None
        return p

    def _write_pointer(self, p):
        os.makedirs(self.root, exist_ok=True)
        tmp = f"{self.pointer_path}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(p, f, indent=1, sort_keys=True)
        os.replace(tmp, self.pointer_path)

    def _download(self, name, kind):
        import cip
        r = cip.any_reader()
        got = r.airports(kind or "demand") if r is not None else None
        if got is not None:             # (the CIP build's snapshot, from the tile host: the same for every player)
            body = got[FILES.index(name)]
            return body, len(body), None
        r = self.fetcher.get(self.base_url + name, kind=kind, headers={"Accept-Encoding": "gzip"})
        body = r.body
        if (r.headers.get("content-encoding") or "").lower() == "gzip" or body[:2] == b"\x1f\x8b":
            body = gzip.decompress(body)
        return body, len(r.body), r.headers.get("last-modified")

    def refresh(self, kind="background", force=False):
        """Download both files now (unless the copy is fresh and not force). Returns the pointer of the
        copy in use afterwards; raises netfetch.FetchError / DataError when it failed (the old copy,
        if any, stays in use)."""
        with self._lock:
            old = self.pointer()
            now = self.wall()
            if old and not force and now - old.get("checked", old.get("downloaded", 0)) < REFRESH_S:
                return old
            try:
                bodies, wire, modified = {}, 0, {}
                for n in FILES:
                    bodies[n], w, modified[n] = self._download(n, kind)
                    wire += w
                db = AirportDB.from_csv(bodies["airports.csv"], bodies["runways.csv"])
                rows = {"airports": db.stats["airports"], "runway_rows": db.stats["runway_rows"]}
                if old:
                    for k, v in (old.get("rows") or {}).items():
                        if rows.get(k, 0) < MIN_ROWS_SHARE * v:
                            raise DataError(f"{k}: {rows.get(k, 0)} rows, the copy in use has {v}: refused")
            except (netfetch.FetchError, DataError, OSError, EOFError) as e:
                if old is not None:
                    old["attempt"], old["error"] = now, f"{type(e).__name__}: {e}"
                    self._write_pointer(old)
                raise
            if old and old.get("snapshot") == db.snapshot:
                old.update(checked=now, attempt=now, error=None)
                self._write_pointer(old)
                return old
            gen = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now)) + "-" + db.snapshot[3:]
            tmpdir = os.path.join(self.root, f".{gen}.{threading.get_ident()}.tmp")
            os.makedirs(tmpdir, exist_ok=True)
            for n in FILES:
                with open(os.path.join(tmpdir, n), "wb") as f:
                    f.write(bodies[n])
            final = os.path.join(self.root, gen)
            if os.path.exists(final):
                shutil.rmtree(final)
            os.replace(tmpdir, final)
            p = {"gen": gen, "snapshot": db.snapshot, "downloaded": now, "checked": now, "attempt": now,
                 "error": None, "source": self.base_url, "last_modified": modified, "rows": rows,
                 "bytes": {n: len(bodies[n]) for n in FILES}, "wire_bytes": wire, "version": VERSION}
            self._write_pointer(p)
            for d in os.listdir(self.root):         # older generations and stale temp dirs
                full = os.path.join(self.root, d)
                if d != gen and os.path.isdir(full):
                    shutil.rmtree(full, ignore_errors=True)
            self._db = (gen, db)
            log.info("airports: OurAirports %s: %d airports, %d runways, %d helipads (%.1f MB on the wire)",
                     db.snapshot, db.stats["airports"], db.stats["runways"], db.stats["helipads"], wire / 1e6)
            return p

    def load(self, max_age=REFRESH_S, kind=None):
        """The AirportDB of the copy on disk, refreshed first when it is older than max_age (and the
        last failed attempt is older than RETRY_S). Any refresh failure falls back to the copy on
        disk; with no copy at all, AirportsUnavailable."""
        p = self.pointer()
        now = self.wall()
        stale = p is None or now - p.get("checked", p.get("downloaded", 0)) >= max_age
        recent_fail = p is not None and p.get("error") and now - p.get("attempt", 0) < RETRY_S
        if stale and not recent_fail:
            try:        # (a copy in hand: its refresh failing is no build's, stale-if-error, netfetch.stale_ok)
                with netfetch.stale_ok(p is not None):
                    p = self.refresh(kind=kind or ("background" if p else "demand"), force=True)
            except (netfetch.FetchError, DataError, OSError, EOFError) as e:
                if p is None:
                    raise AirportsUnavailable(f"OurAirports: no copy on disk and the download failed: {e}") from e
                log.warning("airports: refresh failed (%s); using the copy from %s", e,
                            time.strftime("%Y-%m-%d", time.gmtime(p.get("downloaded", 0))))
                p = self.pointer() or p
        with self._lock:
            if self._db is not None and self._db[0] == p["gen"]:
                return self._db[1]
            d = os.path.join(self.root, p["gen"])
            db = self._parsed(d)
            if db is None:
                with open(os.path.join(d, "airports.csv"), "rb") as f:
                    a = f.read()
                with open(os.path.join(d, "runways.csv"), "rb") as f:
                    r = f.read()
                db = AirportDB.from_csv(a, r)
                self._keep_parsed(d, db)
            self._db = (p["gen"], db)
            return db

    # The parsed snapshot, pickled next to its CSV files: the server's main process and every worker parsed the
    # 86k airports themselves, ~257 MB a process for ~50 MB kept (a Steam Deck, 2026-10-20). PARSED_V: raise it when
    # the classes change.
    PARSED_V = 5        # 5: G's parser drops rows dev's v4 kept (an id past MAX_ROW_ID, a missing id; Codex r3 #12)

    def _parsed(self, d):
        import pickle
        path = os.path.join(d, f"parsed.v{self.PARSED_V}.pickle")
        try:
            with open(path, "rb") as f:
                db = pickle.load(f)
            return db if isinstance(db, AirportDB) else None
        except (OSError, EOFError, pickle.UnpicklingError, AttributeError, ImportError, TypeError, ValueError,
                OverflowError):         # (OverflowError: a row id past int64 in an older copy, Codex r2 #9)
            return None

    def _keep_parsed(self, d, db):
        import pickle
        path = os.path.join(d, f"parsed.v{self.PARSED_V}.pickle")
        for old in os.listdir(d):           # an older version's copy
            if old.startswith("parsed.v") and old.endswith(".pickle") and old != os.path.basename(path):
                try:
                    os.remove(os.path.join(d, old))
                except OSError:
                    pass
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "wb") as f:
                pickle.dump(db, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, path)
        except OSError as e:
            log.debug("airports: parsed copy not kept: %s", e)
            try:
                os.remove(tmp)
            except OSError:
                pass


# --- one snapshot per run (#1588 unit G design3) -----------------------------------------------------------------
# Airport availability is a per-RUN constant. The server's main process loads the snapshot before any worker pool
# exists (load_for_run, at most RUN_LOAD_S: past it, or on any failure, the run has no airports, dev's airports-off
# keys; a cold download goes on in its thread for the next run) and writes the runways it loaded ONCE to a file of its
# own run (write_run); every pool's init args carry its path and sha256, and a worker grades on exactly those rows or
# does not start (blockworker.load_airports). No other process writes or prunes the file: the weekly refresh
# (start_refresh, a background thread) changes only the copy the NEXT run loads.
RUN_LOAD_S = 20.0               # s: the longest a start waits for the snapshot (the user, 2026-12-14)
RUN_READ_TRIES = 3              # a worker's read of the run file (a Windows sharing violation: tried again)
RUN_READ_WAIT_S = 0.5
# Ownership (Codex r4 #5): the server holds an OS lock on its run file for the run's life (_lock_run on an fd of its own
# that stays open: fcntl.flock on POSIX, msvcrt.locking on Windows of a byte past any run file's end, as a byte-range
# lock there is mandatory and the workers read [0, size)). sweep_runs removes a run file only when it can take that lock
# and the file is RUN_SWEEP_AGE_S old (the gap between the O_EXCL create and the lock): no PID test, a PID
# means nothing to a server in another PID namespace sharing the cache. A name is only matched, never made a number.
# Lifecycle (Codex r5 #1; ~/bnge-aiops/handoffs/tq1588-g-runfile-design.md): the name is <pid>-<start s>-<token>.pickle,
# 64 random bits in the token (two servers in separate PID namespaces, both PID 1, in the same second, get two files),
# created O_EXCL (never replaces anyone's file), locked on the creating fd before its first byte, written through that
# fd, which stays open (_RUN_FDS) until release_run; release removes only a path this process created and only while it
# still names the same inode. The old names (<pid>-<start>.pickle[.tmp], earlier builds of this unit) are swept too.
RUN_SWEEP_AGE_S = 600.0
_RUN_LOCK_AT = 1 << 30
_RUN_NAME = re.compile(r"^\d+-\d+(-[0-9a-f]{16}\.pickle|\.pickle(\.tmp)?)$")
_RUN_FDS = {}                   # run file path -> the open fd holding its lock (this process's run files)
_now = time.monotonic           # load_for_run's deadline clock (a name of its own: tests move it)


def run_dir(cache_dir):
    return os.path.join(cache_dir, "airports", "run")


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _lock_run(fd):
    """One non-blocking try at a run file's OS lock through fd: True when held now (until fd is closed)."""
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, _RUN_LOCK_AT, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _close(fd):
    try:
        os.close(fd)
    except OSError:
        pass


def _same_file(fd, path):
    try:
        a, b = os.fstat(fd), os.stat(path)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def release_run(path):
    """This process's run file: the file removed and its lock let go (atexit; a load_for_run past its deadline). Only a
    path write_run made here, and only while it still names that file (the same inode): anyone else's file at any
    path is left alone."""
    fd = _RUN_FDS.pop(path, None)
    if fd is None:
        return
    mine = _same_file(fd, path)
    if mine and sys.platform != "win32":
        _remove(path)       # (POSIX: unlinked while the lock is still held, then the lock goes with the fd)
    _close(fd)
    if mine and sys.platform == "win32":
        _remove(path)       # (Windows: an open file cannot be removed)


def write_run(cache_dir, db):
    """db (the lean AirportDB the workers grade on, its runways as columns: RunwayTable) pickled to
    <cache>/airports/run/<pid>-<start>-<token>.pickle: a new file (O_EXCL), locked by this process from before its
    first byte until release_run (at exit). Its path is handed out only once it is whole. Returns (path, sha256 hex);
    raises OSError when it cannot be made, locked or written (nothing of it left then)."""
    import atexit
    import pickle
    d = run_dir(cache_dir)
    os.makedirs(d, exist_ok=True)
    run = AirportDB.__new__(AirportDB)
    run.__dict__.update(db.__dict__)
    if not isinstance(db.runways, RunwayTable):
        run.runways = RunwayTable.of(db.runways)
    body = pickle.dumps(run, protocol=pickle.HIGHEST_PROTOCOL)
    path = os.path.join(d, f"{os.getpid()}-{int(time.time())}-{secrets.token_hex(8)}.pickle")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o644)
    _RUN_FDS[path] = fd             # (ours from here: release_run removes it on any failure below)
    try:
        if not _lock_run(fd):
            raise OSError(f"{path}: its lock is not had")
        os.lseek(fd, 0, os.SEEK_SET)    # (msvcrt's lock moved the offset)
        view = memoryview(body)
        while view:
            view = view[os.write(fd, view):]
    except OSError:
        release_run(path)
        raise
    atexit.register(release_run, path)
    return path, hashlib.sha256(body).hexdigest()


def read_run(path, sha):
    """The AirportDB write_run wrote to path. Raises OSError (unreadable), ValueError (its sha256 is not sha) or
    TypeError (not an AirportDB)."""
    import pickle
    for i in range(RUN_READ_TRIES):
        try:
            with open(path, "rb") as f:
                body = f.read()
            break
        except OSError:
            if i + 1 == RUN_READ_TRIES:
                raise
            time.sleep(RUN_READ_WAIT_S)
    if hashlib.sha256(body).hexdigest() != sha:
        raise ValueError(f"{path}: not the run's file (sha256 differs)")
    db = pickle.loads(body)
    if not isinstance(db, AirportDB):
        raise TypeError(f"{path}: {type(db).__name__}, not an AirportDB")
    return db


def sweep_runs(cache_dir):
    """Run files (and their temp files) no server holds: RUN_SWEEP_AGE_S old and their lock had here (a server that
    ended without its atexit). Never this process's own (its lock is held on another fd)."""
    d = run_dir(cache_dir)
    try:
        names = os.listdir(d)
    except OSError:
        return
    now = time.time()
    for n in names:
        if not _RUN_NAME.match(n):
            continue
        path = os.path.join(d, n)
        try:
            if now - os.stat(path).st_mtime < RUN_SWEEP_AGE_S:
                continue
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        except OSError:
            continue
        try:
            free = _lock_run(fd)
        finally:
            _close(fd)              # (the lock, when had, goes with it)
        if free:
            _remove(path)


def start_refresh(store):
    """The weekly refresh, in a background thread (never at start-up: a bad network held the start for minutes):
    when the pointer's copy is REFRESH_S old and no attempt failed in the last RETRY_S. The new copy is the NEXT run's;
    a failure is logged and kept in the pointer (Store.refresh). Returns the thread, or None when none is due."""
    p = store.pointer()
    now = store.wall()
    if p is None or now - p.get("checked", p.get("downloaded", 0)) < REFRESH_S or (
            p.get("error") and now - p.get("attempt", 0) < RETRY_S):
        return None

    def work():
        try:
            with netfetch.stale_ok(True):
                store.refresh(kind="background", force=True)
        except Exception as e:
            log.warning("airports: refresh failed (%s); the copy in use stays (the next run tries again)", e)
    t = threading.Thread(target=work, daemon=True, name="airports-refresh")
    t.start()
    return t


def load_for_run(cache_dir, fetcher, deadline_s=RUN_LOAD_S):
    """The server's main process, before any worker pool: (the snapshot's AirportDB, (run file path, sha256)), or
    (None, False): no airports for this run (the workers' snapshot not ready within deadline_s, any load failure, the
    run file not written). The workers' init args take the second item. One deadline covers the whole preparation
    (Codex r4 #4): the sweep, the load, the lean copy, its run file (pickle, create, lock, write, sha256) and the
    refresh check, all in one daemon thread; its result is taken only when it is done in time. A thread past the
    monotonic deadline is late (main marks it when join gives up; the thread checks the clock itself, under the lock,
    before it writes the run file and again at publication, Codex r5 P3): it writes no run file (none after the
    deadline, at shutdown or after a test), starts no refresh and publishes nothing; one it wrote just before is
    released (the run has no airports; the download it finished is the next run's)."""
    box = {}
    lock = threading.Lock()
    deadline = _now() + deadline_s

    def due():
        """(under lock) True when this thread is late: marked by main, or past the deadline by the clock."""
        if not box.get("late") and _now() > deadline:
            box["late"] = True
        return box.get("late", False)

    def work():
        run = None
        try:        # (no refresh here: an existing copy is used whatever its age, start_refresh renews it)
            sweep_runs(cache_dir)
            store = Store(cache_dir, fetcher)
            db = store.load(max_age=float("inf"))
            with lock:
                if due():
                    return
            try:
                run = write_run(cache_dir, db.lean())
            except OSError as e:
                raise _RunFileError(e) from e
            with lock:
                late = due()
            if not late:
                start_refresh(store)
        except Exception as e:
            with lock:
                box["error"] = e
            if run is not None:
                release_run(run[0])
            return
        with lock:
            late = due()
            if not late:
                box["got"] = (db, run)
        if late:
            release_run(run[0])
    t = threading.Thread(target=work, daemon=True, name="airports-load")
    t.start()
    t.join(deadline_s)
    with lock:
        got, err = box.get("got"), box.get("error")
        if got is None and err is None:
            box["late"] = True
    if got is not None:
        return got
    if err is None:
        log.warning("airports: the runway table was not ready in %.0f s: no runway grading this run (its download "
                    "goes on for the next run)", deadline_s)
    elif isinstance(err, _RunFileError):
        log.warning("airports: no runway grading this run (the run's file: %s)", err.__cause__)
    else:
        log.warning("airports: no runway grading this run (%s: %s)", type(err).__name__, err)
    return None, False


class _RunFileError(Exception):
    """load_for_run: write_run's OSError (its own warning)."""


# --- CLI ----------------------------------------------------------------------------------------
def runway_row(rw, dist=None):
    return {"key": rw.key, "airport": rw.airport_ident, "name": rw.airport_name, "type": rw.airport_type,
            "runway": f"{rw.le.ident or '?'}/{rw.he.ident or '?'}",
            "dist_m": None if dist is None else round(dist, 1),
            "length_m": round(rw.length_m, 1), "width_m": round(rw.width_m, 1), "width_source": rw.width_source,
            "surface": rw.surface_raw, "class": rw.surface, "ground_model": rw.ground_model,
            "lighted": rw.lighted, "closed": rw.closed, "quality": rw.quality,
            "le": {"ident": rw.le.ident, "lat": round(rw.le.lat, 7), "lon": round(rw.le.lon, 7),
                   "elev_m": None if rw.le.elev_m is None else round(rw.le.elev_m, 1), "elev_source": rw.le.elev_source,
                   "heading": round(rw.le.heading, 2), "displaced_m": round(rw.le.displaced_m, 1),
                   "position": rw.le.position},
            "he": {"ident": rw.he.ident, "lat": round(rw.he.lat, 7), "lon": round(rw.he.lon, 7),
                   "elev_m": None if rw.he.elev_m is None else round(rw.he.elev_m, 1), "elev_source": rw.he.elev_source,
                   "heading": round(rw.he.heading, 2), "displaced_m": round(rw.he.displaced_m, 1),
                   "position": rw.he.position},
            "flags": list(rw.flags)}


def _latlon(text):
    lat, lon = (float(v) for v in text.split(","))
    return lat, lon


def main(argv=None):
    ap = argparse.ArgumentParser(description="BeamNG.Earth airports and runways from OurAirports (development tool)")
    ap.add_argument("--near", type=_latlon, help="lat,lon: list the runways around this point")
    ap.add_argument("--radius", type=float, default=5.0, help="km (with --near; default 5)")
    ap.add_argument("--airport", help="list one airport's runways (its ident, e.g. KBWI)")
    ap.add_argument("--preview", nargs=2, metavar=("IDENT", "PNG"),
                    help="top-down render of an airport's (or one runway key's, oa:<id>) graded height field "
                         "and markings")
    ap.add_argument("--px", type=float, default=2.0, help="preview: metres per pixel (default 2)")
    ap.add_argument("--all", action="store_true", help="include closed runways and estimated (arp) placements")
    ap.add_argument("--json", action="store_true", help="JSON output")
    ap.add_argument("--stats", action="store_true", help="print the data-quality counts of the whole file")
    ap.add_argument("--refresh", action="store_true", help="download now, whatever the copy's age")
    ap.add_argument("--cache-dir", default=DEFAULT_CACHE)
    ap.add_argument("--offline", action="store_true", help="disk cache only (elevation too)")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.v else logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    fetcher = netfetch.Fetcher(offline=a.offline, stats_dir=os.path.join(a.cache_dir, "netstats"))
    try:
        store = Store(a.cache_dir, fetcher)
        t0 = time.perf_counter()
        if a.refresh:
            store.refresh(kind="demand", force=True)
        db = store.load()
        t_load = time.perf_counter() - t0
        mq, ic = ("arp", True) if a.all else ("derived", False)
        if a.stats:
            print(json.dumps({"load_s": round(t_load, 2), **db.summary()}, indent=1))
        if a.near:
            t1 = time.perf_counter()
            res = db.near(a.near[0], a.near[1], a.radius * 1000.0, min_quality=mq, include_closed=ic)
            dt = time.perf_counter() - t1
            if a.json:
                print(json.dumps({"query_ms": round(dt * 1000, 2), "runways": [runway_row(r, d) for d, r in res]},
                                 indent=1, ensure_ascii=False))
            else:
                print(f"{len(res)} runways within {a.radius:g} km of {a.near[0]:.5f},{a.near[1]:.5f} "
                      f"(OurAirports {db.snapshot}; load {t_load:.2f} s, query {dt * 1000:.1f} ms)")
                for d, r in res:
                    print(f"{d:8.0f} m  {r.airport_ident:8} {r.le.ident or '?':>3}/{r.he.ident or '?':<3} "
                          f"{r.length_m:6.0f} x {r.width_m:4.0f} m{'*' if r.width_source != 'data' else ' '} "
                          f"{r.surface_raw[:14]:14} {str(r.ground_model):12} {r.quality:8} "
                          f"{'lit ' if r.lighted else '    '}{'CLOSED ' if r.closed else ''}{r.airport_name}")
        if a.airport:
            rows = db.runways_of(a.airport)
            if a.json:
                print(json.dumps([runway_row(r) for r in rows], indent=1, ensure_ascii=False))
            else:
                apt = db.airport(a.airport)
                print(apt)
                for r in rows:
                    print(json.dumps(runway_row(r), ensure_ascii=False))
        if a.preview:
            import airportpreview
            rep = airportpreview.preview(db, a.preview[0], a.preview[1], a.cache_dir, fetcher, px=a.px,
                                         include_closed=True)
            print(json.dumps(rep, indent=1, ensure_ascii=False))
        return 0
    except (AirportsUnavailable, netfetch.FetchError, DataError, KeyError) as e:
        print(f"airports: {e}", file=sys.stderr)
        return 1
    finally:
        fetcher.close()


if __name__ == "__main__":
    sys.exit(main())
