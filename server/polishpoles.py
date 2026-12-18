"""Polish PRG boundary and active BDOT10k power supports, bundled for offline tiles."""
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import dmath
import mapgeom
import mapillarypoles
from polygon import contains_points


SNAPSHOT = Path(__file__).parent / "data/polish_poles.npz"


@lru_cache(maxsize=1)
def _signature():
    # Older road tiles may contain electrical supports sourced solely from Mapillary.
    return "pl-poles-v3-" + hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest()[:16]


SOUTH, WEST, NORTH, EAST = 48.75, 14., 55.75, 24.25
LIVE_MARGIN = 2060.0  # powerlines.NEAR_M plus its 10 m matching margin


def cache_parts(frame, box, buildings=True):
    extent = bounds(frame, box, LIVE_MARGIN)
    if not extent:
        return ()
    if buildings and mapillarypoles.enabled():
        return (_signature(), *mapillarypoles.signature(extent))
    return (_signature(),)


@lru_cache(maxsize=1)
def _data():
    with np.load(SNAPSHOT) as data:
        return json.loads(str(data["cells"])), data["offsets"], data["border"] / 1e7, data["poles"], data["mapillary"]


def inside(lat, lon):
    if not (SOUTH <= lat < NORTH and WEST <= lon < EAST):
        return False
    cells, offsets, border = _data()[:3]
    cell = cells.get(f"{math.floor(lon*4)},{math.floor(lat*4)}")
    if isinstance(cell, list):
        hit = False
        for i in range(*cell):
            hit ^= bool(contains_points(border[offsets[i]:offsets[i+1]], [(lon, lat)])[0])
        return hit
    return bool(cell)


def bounds(frame, box, margin=0):
    x0, y0, x1, y1 = box[:4]
    lat, lon, _ = frame.enu_to_geodetic(
        np.array([x0-margin, x0-margin, x1+margin, x1+margin]),
        np.array([y0-margin, y1+margin, y0-margin, y1+margin]), np.zeros(4))
    if not (np.isfinite(lat).all() and np.isfinite(lon).all()):
        return None
    west, east = min(lon), max(lon)
    # A local tile straddling +/-180 has corners on both sides of the date line.
    # Its occupied arc is the short one across the Pacific, far from Poland.
    if east - west >= 180:
        return None
    south, west = max(min(lat), SOUTH), max(west, WEST)
    north, east = min(max(lat), NORTH), min(east, EAST)
    if south > north or west > east:
        return None
    cells = _data()[0]
    if any(f"{x},{y}" in cells for x in range(math.floor(4*west), math.floor(4*east)+1)
           for y in range(math.floor(4*south), math.floor(4*north)+1)):
        return south, west, north, east
    return None


def at_position(frame, x, y):
    lat, lon, _ = frame.enu_to_geodetic(x, y, 0.)
    return inside(lat, lon)


def survey_points(extent, points):
    south, west, north, east = extent
    # Even +/-90 degrees and the exclusive upper bound fit the survey's int32.
    # Python integer keys would promote and copy the entire latitude column.
    limits = np.asarray([math.floor(south*1e7), math.ceil(north*1e7)+1], dtype=points.dtype)
    a, b = np.searchsorted(points[:, 0], limits)
    band = points[a:b]
    return band[(band[:, 1] >= west*1e7) & (band[:, 1] <= east*1e7), ::-1] / 1e7


def _osm_supports(layer):
    """Keep the active OSM support coordinates on the decoded infrastructure cell."""
    cached = getattr(layer, "_pl_osm_supports", None)
    if cached is not None:
        return cached
    import mappedpoles

    classes = layer.attrs["class"]
    tags_column = layer.attrs.get("tags")
    candidates = (layer.kind == mapgeom.POINT) & np.isin(classes, ("power_pole", "utility_pole", "power_tower"))
    locations, towers = [], []
    for i in np.flatnonzero(candidates):
        cls = classes[i]
        tags = mappedpoles._tags(tags_column[i]) if tags_column is not None else {}
        if not mappedpoles._active(tags) or (cls == "utility_pole" and tags.get("utility") != "power"):
            continue
        lon, lat = layer.parts(i)[0][0][0]
        if inside(lat, lon):
            locations.append((lon, lat))
            towers.append(cls == "power_tower")
    cached = np.asarray(locations, dtype=np.float64).reshape(-1, 2), np.asarray(towers, dtype=bool)
    layer._pl_osm_supports = cached
    return cached


class Supports:
    """Tile-local evidence. OSM point geometry takes precedence in overlapping surveys.

    Projection, polygon containment and span layout already use earthfast. Keep
    source precedence and OSM feature identity here with the layer records.
    The grid checks only nine buckets per match and compares squared distances.
    """

    def __init__(self, frame, extent, layers):
        self.frame = frame
        self.survey = set()
        self.drawn = set()
        self.points = {}
        self.buckets = {}
        self.standalone = set()
        south, west, north, east = extent
        for layer in layers:
            locations, towers = _osm_supports(layer)
            lon, lat = locations.T
            selected = (south <= lat) & (lat <= north) & (west <= lon) & (lon <= east)
            if not selected.any():
                continue
            lon, lat = lon[selected], lat[selected]
            x, y, _ = frame.geodetic_to_enu(lat, lon, 0.)
            for lo, la, tower, px, py in zip(lon, lat, towers[selected], x, y):
                self.add(lo, la, bool(tower), bool(tower), xy=(px, py))
        # Admit BDOT10k only where OSM has no support. Do not merge distinct survey points.
        bdot, observations = _data()[3:]
        projected = self._projected(survey_points(extent, bdot))
        additions = [(lon, lat, x, y) for lon, lat, x, y in projected
                     if inside(lat, lon) and (not self.points or self._nearest_xy(x, y, 8.) is None)]
        for lon, lat, x, y in additions:
            self.add(lon, lat, True, True, xy=(x, y))
            self.survey.add((lon, lat))

        # A Mapillary utility-pole can carry telecom. Neither export nor live detections
        # are electrical supports. Only a mapped line vertex can use a corroboration.
        self.corroborated = set()
        if len(self.survey) > 1:
            import mappedpoles
            sources = [survey_points(extent, observations)]
            if mapillarypoles.enabled():
                sources.append(mapillarypoles.points(extent))
            for locations in sources:
                for lon, lat, x, y in self._projected(locations):
                    if inside(lat, lon):
                        key = self._nearest_xy(x, y, mappedpoles.MATCH_M)
                        if key in self.survey:
                            self.corroborated.add(key)

    def _projected(self, locations):
        """One ENU call per nonempty source, in its original order."""
        if not len(locations):
            return ()
        lon, lat = np.asarray(locations, np.float64).T
        x, y, _ = self.frame.geodetic_to_enu(lat, lon, 0.)
        return zip(lon, lat, x, y)

    def add(self, lon, lat, tower, standalone, *, xy):
        x, y = xy
        key = (float(lon), float(lat))
        self.points[key] = (x, y, tower)
        self.buckets.setdefault((math.floor(x/10), math.floor(y/10)), []).append(key)
        if standalone:
            self.standalone.add(key)

    def _nearest_xy(self, x, y, radius, *, line_vertex=False):
        radius2 = radius * radius
        col, row = math.floor(x/10), math.floor(y/10)
        best = corroborated = None
        for i in range(col-1, col+2):
            for j in range(row-1, row+2):
                for key in self.buckets.get((i, j), ()):
                    px, py, _ = self.points[key]
                    dx, dy = px - x, py - y
                    dist = dx * dx + dy * dy
                    if dist <= radius2:
                        if best is None or (dist, key) < best:
                            best = dist, key
                        if line_vertex and key in self.corroborated and (
                                corroborated is None or (dist, key) < corroborated):
                            corroborated = dist, key
        # Keep the exact nearest match unless two BDOT10k candidates tie at the emitted
        # precision (centimetres, powerlines.tower_row). Never replace an OSM point.
        if (corroborated and best[0] > 0. and best[1] in self.survey and best != corroborated
                and round(dmath.sqrt(best[0]), 2) == round(dmath.sqrt(corroborated[0]), 2)):
            return corroborated[1]
        return best[1] if best else None

    def align(self, lonlat, east, north, mapped_xy):
        """Snap supported Polish vertices. Return a per-vertex mask and the confirmed support identities."""
        keep = np.ones(len(lonlat), dtype=bool)
        confirmed = {}
        # Match the original vertices, before road and bus station clearance.
        mapped_e, mapped_n = mapped_xy
        for i, (lon, lat) in enumerate(lonlat):
            if not inside(lat, lon):
                # A clearance shift across the border must not introduce an unverified pole.
                if at_position(self.frame, east[i], north[i]):
                    keep[i] = False
                continue
            px, py = mapped_e[i], mapped_n[i]
            key = self._nearest_xy(px, py, 8., line_vertex=True)
            if key is not None:
                x, y, tower = self.points[key]
                dx, dy = px - x, py - y
                # A low-voltage pole belongs to mappedpoles unless that stage defers
                # to a high-line vertex (its MATCH_M).
                if tower or dx * dx + dy * dy <= 1.5 * 1.5:
                    east[i], north[i] = x, y
                    confirmed[x, y] = key
                    self.standalone.add(key)
                    continue
            keep[i] = False
        return keep, confirmed
