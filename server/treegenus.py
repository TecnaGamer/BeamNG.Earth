"""Europe's tree genera at a point: the shares of the trees around it that are larches, spruces (and firs), pines,
beeches, oaks, other conifers and other broadleaves, from ForestPaths' European Tree Genus Map 2020 (early access,
De Keersmaecker et al. 2025, Zenodo 10.5281/zenodo.13341104, CC BY 4.0), counted per 0.05 degree cell by
tools/build_treegenus.py (treegenus_2020.npz beside the modules: uint16 counts (7, rows, columns) from its north-west
corner; its layout checked when read, a missing file raises). Nothing reads it yet (PR #1545's maps land first,
unused): the species rules are to read it for the conifers' share and Europe's species where it has a say."""
import os
import threading

import numpy as np

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "treegenus_2020.npz")
LARIX, PICEA, PINUS, FAGUS, QUERCUS, OTHER_NEEDLE, OTHER_BROAD = range(7)
NEEDLE = (LARIX, PICEA, PINUS, OTHER_NEEDLE)
SHAPE = (7, 900, 1560)  # (genera, rows, columns): 0.05 degrees from 72 N, 32 W
CORNER = (72.0, -32.0, 0.05)    # north, west, res
MIN_TREES = 60          # sampled tree pixels (40 m: ~10 ha) the four cells about a point need for a say

_data = None
_lock = threading.Lock()


def _number(z, key):
    """A 0-d real number member of the open archive z, as a float (ValueError otherwise)."""
    a = z[key]
    if a.shape != () or a.dtype.kind not in "iuf":
        raise ValueError(f"treegenus: {key} is {a.dtype} {a.shape}, not a number")
    return float(a)


def _headers(path):
    """Each needed member's .npy header read from the archive without its data (Codex r1 P2 on slice A: np.load
    allocates what a header declares before any check): counts uint16 SHAPE, north / west / res 0-d numbers, no object
    arrays; else a ValueError. A missing file raises FileNotFoundError."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            missing = sorted(k for k in ("counts", "north", "west", "res") if k + ".npy" not in names)
            if missing:
                raise ValueError(f"treegenus: {os.path.basename(path)} has no {missing}")
            for key in ("counts", "north", "west", "res"):
                with zf.open(key + ".npy") as f:
                    version = np.lib.format.read_magic(f)
                    if version == (1, 0):
                        shape, _, dtype = np.lib.format.read_array_header_1_0(f)
                    elif version == (2, 0):
                        shape, _, dtype = np.lib.format.read_array_header_2_0(f)
                    else:
                        raise ValueError(f"treegenus: {key} is .npy version {version}")
                if dtype.hasobject:
                    raise ValueError(f"treegenus: {key} is an object array")
                if key == "counts":
                    if dtype != np.dtype(np.uint16) or tuple(shape) != SHAPE:
                        raise ValueError(f"treegenus: counts are {dtype} {shape}, not uint16 {SHAPE}")
                elif tuple(shape) != () or dtype.kind not in "iuf":
                    raise ValueError(f"treegenus: {key} is {dtype} {shape}, not a number")
    except zipfile.BadZipFile as e:
        raise ValueError(f"treegenus: {os.path.basename(path)} is not an npz archive ({e})") from None


def _read_layout(path):
    """(north, west, res) of the archive, checked (Codex r1 P3 and P2 on #1545): the members' headers first
    (_headers), then the three numbers read with allow_pickle=False (the counts are not decoded here: only by the
    cache's decode) and the corner must be CORNER; else a ValueError. A missing file raises FileNotFoundError (never
    a silent "no say" over Europe)."""
    _headers(path)
    with np.load(path, allow_pickle=False) as z:
        corner = tuple(_number(z, k) for k in ("north", "west", "res"))
    if corner != CORNER:
        raise ValueError(f"treegenus: north, west, res {corner}, not {CORNER}")
    return corner


def _load():
    global _data
    with _lock:
        if _data is None:
            import staticmaps
            north, west, res = _read_layout(PATH)

            def decode():
                with np.load(PATH, allow_pickle=False) as z:
                    return np.asarray(z["counts"], np.uint16)
            # (the counts as stored, uint16, shared with the worker processes; shares() takes them to float64 at the
            # four cells it reads: the same values as the whole array in float64 before, a quarter of its 79 MB)
            c = staticmaps.mapped(PATH, decode)
            staticmaps.expect(c, SHAPE, np.uint16, os.path.basename(PATH))
            _data = (c, north, west, res)
        return _data


def shares(lat, lon):
    """Per point: (n, 7) the genera's shares of the trees about it (bilinear in the cells' counts); NaN rows where the
    map has no say (outside Europe, too few trees)."""
    import staticmaps
    lat, lon = staticmaps.points(lat, lon)
    lat, lon = np.atleast_1d(lat).ravel(), np.atleast_1d(lon).ravel()
    out = np.full((len(lat), 7), np.nan)
    c, north, west, res = _load()
    _, rows, cols = c.shape
    fy = (north - lat) / res - 0.5
    fx = (lon - west) / res - 0.5
    y0, x0 = np.floor(fy).astype(np.int64), np.floor(fx).astype(np.int64)
    inside = (y0 >= -1) & (y0 < rows) & (x0 >= -1) & (x0 < cols)
    if not inside.any():
        return out
    ty, tx = fy - y0, fx - x0
    acc = np.zeros((len(lat), 7))
    for dy, wy in ((0, 1.0 - ty), (1, ty)):
        j = np.clip(y0 + dy, 0, rows - 1)
        for dx, wx in ((0, 1.0 - tx), (1, tx)):
            i = np.clip(x0 + dx, 0, cols - 1)
            acc += (wy * wx)[:, None] * c[:, j, i].T
    tot = acc.sum(axis=1)
    ok = inside & (tot >= MIN_TREES / 4.0)
    out[ok] = acc[ok] / tot[ok, None]
    return out


def conifer_share(lat, lon):
    """Per point: the conifers' share of the trees (NaN: no say)."""
    s = shares(lat, lon)
    return s[:, list(NEEDLE)].sum(axis=1)
