"""The grid of LINZ's aerial photo tiles, and the index of which flight has which tile (nzortho.py, and the roofs build
tool tools/build_lidar_roofs.py, which runs without the server's native modules: this file imports numpy only).

LINZ cuts New Zealand into map sheets of 24 km x 36 km (the Topo50 grid, named BL38: two letters for the row of sheets, I
and O left out, two digits for the column), and every survey is tiled in 1:500 .. 1:10000 tiles of 100 / 50 / 25 / 10 / 5
per side (<sheet>_<scale>_<row><column>: 480 x 720 m at scale 1000, as the scale says). The photos' and the elevation
models' tiles use the same names. Verified against 8 tiles of 7 flights (tests/test_nzortho.py).
"""
import math

import numpy as np

# tile scale -> tiles per side of a sheet (a tile is scale / 1000 x 480 m wide, x 720 m high)
SCALES = {500: 100, 1000: 50, 2000: 25, 5000: 10, 10000: 5}
SHEET_W, SHEET_H = 24000.0, 36000.0
ORIGIN_E, ORIGIN_N = 988000.0, 6810000.0       # the sheet grid's: sheet column n starts at ORIGIN_E + n * SHEET_W,
#                                                sheet row number L (below) has its top at ORIGIN_N - L * SHEET_H
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"            # the sheet row's letters skip I and O: "BL" is row 24 + 10 = 34

def tile_box(sheet, scale, row, col):
    """(xmin, ymin, xmax, ymax) in NZTM of tile (row, column) (1-based, row 1 north) of a scale's tiling of a sheet
    ("BL38")."""
    side = SCALES[scale]
    tw, th = SHEET_W / side, SHEET_H / side
    letters = len(LETTERS) * LETTERS.index(sheet[0]) + LETTERS.index(sheet[1])
    west = ORIGIN_E + int(sheet[2:]) * SHEET_W
    top = ORIGIN_N - letters * SHEET_H
    xmin, ymax = west + (col - 1) * tw, top - (row - 1) * th
    return xmin, ymax - th, xmin + tw, ymax


def sheet_box(sheet):
    """(xmin, ymin, xmax, ymax) in NZTM of a whole map sheet ("AS21"): LINZ's national 1 m surface model is cut in them."""
    letters = len(LETTERS) * LETTERS.index(sheet[0]) + LETTERS.index(sheet[1])
    west, top = ORIGIN_E + int(sheet[2:]) * SHEET_W, ORIGIN_N - letters * SHEET_H
    return west, top - SHEET_H, west + SHEET_W, top


def tile_at(scale, e, n):
    """(sheet, row, column) of the scale's tile holding NZTM point (e, n): sheet "BL38", 1-based row / column."""
    side = SCALES[scale]
    gx = int(math.floor((e - ORIGIN_E) / (SHEET_W / side)))
    gy = int(math.floor((ORIGIN_N - n) / (SHEET_H / side)))
    sc, sr = gx // side, gy // side
    if sc < 0 or sr < 0 or sr >= len(LETTERS) * len(LETTERS):
        return None
    return f"{LETTERS[sr // len(LETTERS)]}{LETTERS[sr % len(LETTERS)]}{sc:02d}", gy % side + 1, gx % side + 1


def tile_name(sheet, scale, row, col):
    digits = max(2, len(str(SCALES[scale])))       # (row and column: two digits, three at scale 500)
    return f"{sheet}_{scale}_{row:0{digits}d}{col:0{digits}d}"


class Flight:
    __slots__ = ("path", "year", "gsd", "levels", "bands", "sheets", "title")

    def __init__(self, d):
        self.path, self.year, self.gsd, self.levels, self.bands = d["p"], d["y"], d["r"], d["o"], d["b"]
        self.title = d.get("t")
        # "BL38_1000" -> the tiles' bitmap, row-major (row - 1) * side + column - 1
        self.sheets = {k: np.frombuffer(bytes.fromhex(v), np.uint8) for k, v in d["s"].items()}

    def has(self, sheet, scale, row, col):
        bits = self.sheets.get(f"{sheet}_{scale}")
        if bits is None:
            return False
        k = (row - 1) * SCALES[scale] + (col - 1)
        return bool(bits[k >> 3] >> (k & 7) & 1)
