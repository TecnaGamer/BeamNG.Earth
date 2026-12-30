"""Start places on a road (the level select's "Random location", 2026-10-20: "a random option that places you in a
random part of the world"; the default places list, some of which started the player in a building or on a hill).

    road_spot(md, lat, lon, radius_m)   -> (lat, lon, class) on the nearest public road (on the ground: no bridge or
                                           tunnel) within radius_m, or None
    pick(md, rng)                       -> (lat, lon, name): a road near a random town (Natural Earth's 1:10m
                                           populated places, the world map's place names: maplayers.js), or None

Both read the roads layer of the map cells around the point (md.cell, kind "demand": downloaded when not at hand), so
they run in a worker thread.
"""
import json
import logging
import os
import sys

import numpy as np
import fast

import mapcells
import roads as roadsmod

log = logging.getLogger("earthd.randomplace")

ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOWNS_JS = os.path.join(ROOT, "mod", "beamng_earth", "ui", "ui-vue", "mods", "beamngEarth", "maplayers.js")

ROAD_CLASSES = ("trunk", "primary", "secondary", "tertiary", "unclassified", "residential")
OFFSET_M = 4000.0           # a random start is up to this far from its town's centre ...
SEARCH_M = 1500.0           # ... on the nearest road within this
END_CLEAR_M = 25.0          # m from a road piece's ends (its junctions) where a start is not put, when it is that long
TRIES = 10                  # towns tried before giving up (no road near: a remote point, the sea)

_towns = None


def towns():
    """[(lat, lon, name)] of the populated places, read once (an empty list when the file is missing)."""
    global _towns
    if _towns is None:
        try:
            with open(TOWNS_JS, encoding="utf-8") as fh:
                text = fh.read()
            data = json.loads(text[text.index("export default ") + len("export default "):].rstrip().rstrip(";"))
            _towns = [(float(p[2]), float(p[1]), " ".join(str(p[0]).split())) for p in data.get("places", [])]
        except (OSError, ValueError, KeyError, IndexError) as e:
            log.warning("random place: no towns (%s: %s)", type(e).__name__, e)
            _towns = []
    return _towns


def _native():
    fast.require(739, "random road starts")
    fast.require_abi("RANDOM_ROAD_ABI", 1, "random road starts")
    return fast._ef


def road_spot(md, lat, lon, radius_m=SEARCH_M, classes=ROAD_CLASSES):
    """(lat, lon, class) of the nearest point within radius_m on a public road on the ground, kept END_CLEAR_M off the
    ends of its piece (a junction's middle is no place to start), or None."""
    search = _native().RandomRoadSearch(lat, lon, radius_m, END_CLEAR_M)
    best = None
    for key in mapcells.cells_for_bbox(*search.bounds()):
        f = md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
        if f is None or not len(f):
            continue
        cls = f.attrs.get("class")
        for i in range(len(f)):
            c = str(cls[i]) if cls is not None else ""
            if c not in classes:
                continue
            for ring in roadsmod.ground_parts(f, i):
                spot = search.consider(np.asarray(ring, np.float64))
                if spot is not None:
                    best = (*spot, c)
    return best


def pick(md, rng=None):
    """(lat, lon, name) on a road near a random town, or None after TRIES towns."""
    rng = rng or np.random.default_rng()
    ts = towns()
    if not ts:
        return None
    for _ in range(TRIES):
        lat, lon, name = ts[int(rng.integers(len(ts)))]
        radius_draw, bearing_draw = float(rng.random()), float(rng.random())
        la, lo = _native().random_town_offset(lat, lon, OFFSET_M, radius_draw, bearing_draw)
        try:
            spot = road_spot(md, la, lo)
        except Exception as e:          # a cell that will not load (offline): another town
            log.debug("random place near %s: %s: %s", name, type(e).__name__, e)
            continue
        if spot is not None:
            return spot[0], spot[1], f"Near {name}"
    return None
