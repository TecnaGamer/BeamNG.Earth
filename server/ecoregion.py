"""The ecoregion at a point: RESOLVE's Ecoregions 2017 (Dinerstein et al. 2017, An Ecoregion-Based Approach to
Protecting Half the Terrestrial Realm, BioScience 67(6): 534-545; CC BY 4.0), rasterized at 0.05 degrees by
tools/build_ecoregions.py (ecoregions_2017_0p05.png beside the modules: 7200 x 3600 from 180 W, 90 N, 16-bit ECO_ID;
0 the open sea, the ice; the coasts grown 3 pixels out) with ecoregions_2017.json ({ECO_ID: [name, biome, realm]}).
Both are checked when read (the raster's size and mode on its header before decode, the names file's layout); a
missing file raises.
Nothing reads it yet (PR #1545's maps land first, unused); the species rules (vegetation.py) are to name ecoregions
by ECO_ID where a box of coordinates stands now."""
import json
import os
import threading

import numpy as np

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ecoregions_2017_0p05.png")
META_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ecoregions_2017.json")
RES = 0.05
SIZE = (7200, 3600)     # (width, height) of the raster: 0.05 degrees over the globe
MODE = "I;16"           # 16-bit ECO_IDs
MAX_ID = 65535
# RESOLVE's biomes (BIOME_NUM)
B_TROP_MOIST, B_TROP_DRY, B_TROP_CONIFER, B_TEMP_BROAD, B_TEMP_CONIFER, B_BOREAL, B_TROP_GRASS, B_TEMP_GRASS, \
    B_FLOODED_GRASS, B_MONTANE_GRASS, B_TUNDRA, B_MEDITERRANEAN, B_DESERT, B_MANGROVE = range(1, 15)
# RESOLVE's realms (REALM), numbered 1.. in this order (0 none)
REALMS = ("Afrotropic", "Antarctica", "Australasia", "Indomalayan", "Nearctic", "Neotropic", "Oceania", "Palearctic")
R_AFROTROPIC, R_ANTARCTICA, R_AUSTRALASIA, R_INDOMALAYAN, R_NEARCTIC, R_NEOTROPIC, R_OCEANIA, R_PALEARCTIC = \
    range(1, len(REALMS) + 1)

_grid = None
_biome = None
_realm = None
_meta = None
_lock = threading.Lock()


def _read_meta(path):
    """{ECO_ID: [name, biome, realm]} from the names file, checked (Codex r1 P3 on #1545): a non-empty object whose
    keys are ECO_IDs 1..65535 and whose values are [name (text), biome 1..14, realm (one of REALMS)], else a
    ValueError (a damaged file never gives the rules a silent empty or shifted table)."""
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"ecoregion: {os.path.basename(path)} is not a non-empty object")
    meta = {}
    for k, v in raw.items():
        try:
            eco = int(k)
        except ValueError:
            raise ValueError(f"ecoregion: ECO_ID {k!r} is not a number") from None
        if not 1 <= eco <= MAX_ID or str(eco) != k:
            raise ValueError(f"ecoregion: ECO_ID {k!r} out of 1..{MAX_ID}")
        if not (isinstance(v, list) and len(v) == 3 and isinstance(v[0], str)
                and type(v[1]) is int and B_TROP_MOIST <= v[1] <= B_MANGROVE and v[2] in REALMS):
            raise ValueError(f"ecoregion: ECO_ID {eco}'s entry {v!r} is not [name, biome 1..14, realm]")
        meta[eco] = v
    return meta


def _load():
    global _grid, _biome, _realm, _meta
    with _lock:
        if _grid is None:
            import staticmaps
            meta = _read_meta(META_PATH)            # (first: a bad names file costs no decode)

            def decode():
                return staticmaps.decode_png(PATH, SIZE, MODE, np.uint16)
            g = staticmaps.mapped(PATH, decode)         # (shared with the worker processes)
            staticmaps.expect(g, (SIZE[1], SIZE[0]), np.uint16, os.path.basename(PATH))
            n = max(int(g.max()), max(meta)) + 1
            biome = np.zeros(n, np.uint8)
            realm = np.zeros(n, np.uint8)
            for k, v in meta.items():
                biome[k] = v[1]
                realm[k] = REALMS.index(v[2]) + 1
            _meta, _biome, _realm, _grid = meta, biome, realm, g
        return _grid


def _index(lat, lon, g):
    j = np.clip(((90.0 - lat) / RES).astype(np.int64), 0, g.shape[0] - 1)
    i = (((lon + 180.0) % 360.0) / RES).astype(np.int64) % g.shape[1]
    return j, i


def eco_many(lat, lon):
    """The ECO_ID of each point (arrays; 0 at sea). The raster's coasts reach 3 pixels (~16 km) into the sea
    (tools/build_ecoregions.py grow_coasts): a quay's or a small island's tree finds its land by a plain lookup."""
    import staticmaps
    lat, lon = staticmaps.points(lat, lon)
    g = _load()
    j, i = _index(lat, lon, g)
    return g[j, i].astype(np.int64)


def biome_of(eco):
    """RESOLVE's biome (B_*; 0 none) of ECO_IDs."""
    _load()
    return _biome[np.clip(np.asarray(eco, np.int64), 0, len(_biome) - 1)]


def realm_of(eco):
    """RESOLVE's realm (R_*; 0 none) of ECO_IDs."""
    _load()
    return _realm[np.clip(np.asarray(eco, np.int64), 0, len(_realm) - 1)]


def name(eco):
    """An ecoregion's name ("" for 0 or an unknown ID)."""
    _load()
    v = _meta.get(int(eco))
    return v[0] if v else ""


def ids(*names):
    """The ECO_IDs of ecoregions by exact name (a KeyError for a misspelt one): the rules name them for the reader."""
    _load()
    by = {v[0]: k for k, v in _meta.items()}
    return tuple(by[n] for n in names)
