"""build_leaftype_cci.py TIF [RES [OUT]]: server/leaftype_cci_2015.png from ESA's CCI Land Cover map of 2015, v2.0.7
(300 m), CEDA's one global GeoTIFF:

    https://dap.ceda.ac.uk/neodc/esacci/land_cover/data/land_cover_maps/v2.0.7/
        ESACCI-LC-L4-LCCS-Map-300m-P1Y-2015-v2.0.7.tif
    (312727481 bytes; 129600 x 64800 uint8 LCCS classes, 1/360 degree pixels from 180 W, 90 N; 0 no data)

downloaded by hand (this script fetches nothing). Licence: CEDA's Land Cover CCI terms and conditions, "may be used by
any user for any purpose", acknowledging the ESA Climate Change Initiative and the Land Cover CCI project and citing
the dataset: "ESA Land Cover CCI project team; Defourny, P. (2019): ESA Land Cover Climate Change Initiative
(Land_Cover_cci): Global Land Cover Maps, Version 2.0.7. Centre for Environmental Data Analysis,
https://catalogue.ceda.ac.uk/uuid/b382ebe6679d44b8b0e68ea4ef4b701c" (CREDITS.md; the record lists no DOI). PR #1545
built the same map from the C3S v2.1.1 map of 2020, whose licence does not clearly allow shipping a derived map; v2.0.7
has the same LCCS classes.

Classes counted: 50 tree broadleaved evergreen, 60-62 broadleaved deciduous, 70-72 needleleaved evergreen, 80-82
needleleaved deciduous, 90 mixed (half a conifer), 160 flooded fresh (broadleaved), 170 flooded saline (mangroves,
broadleaved evergreen); every other class (and 0, no data) is not a tree pixel.

The output, build_leaftype.py's layout (leaftype.py): RES degree pixels (default 0.05: 7200 x 3600 from 180 W, 90 N),
an 8-bit LA PNG, band 0 the conifers' share of the tree pixels, band 1 the evergreen broadleaves', both 0-250 for 0-1;
255 where fewer than MIN_TREE tree pixels. The file is read one segment (strip or tile) at a time: the whole map is
8.4 GB as an array. Needs tifffile (and imagecodecs if the file is compressed). Not built or shipped yet: the map joins
leaftype.PATHS, tools/build_app.py and SOURCES.md's table once it is."""
import os
import sys

try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:     # (loaded by its path into another process, a test: that process's entry point guards)
    pass
import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "server", "leaftype_cci_2015.png")
MIN_TREE = 3                # tree pixels (300 m, 9 ha each) an output pixel needs for a share
NEEDLE = (70, 71, 72, 80, 81, 82)
BROAD = (60, 61, 62, 160)
EVB = (50, 170)
MIXED = 90


def _lut(classes, value=1):
    t = np.zeros(256, np.uint32)
    t[list(classes)] = value
    return t


NEEDLE2_LUT = _lut(NEEDLE, 2)       # twice the conifers: a mixed pixel counts 1
NEEDLE2_LUT[MIXED] = 1
EVB_LUT = _lut(EVB)
TREE_LUT = _lut(NEEDLE + BROAD + EVB + (MIXED,))


def check_grid(w, h, px, py, x0, y0, res):
    """(k, output width, output height) for a source of w x h pixels of px x py degrees from (x0, y0), or a ValueError:
    the source must be the whole globe from 180 W, 90 N in square pixels, and RES a whole number k of them that
    divides both sides (an output pixel never straddles two partial blocks)."""
    def near(a, b):
        return abs(a - b) <= 1e-9 * max(1.0, abs(b))
    if not near(x0, -180.0) or not near(y0, 90.0):
        raise ValueError(f"build_leaftype_cci: the grid starts at ({x0}, {y0}), not (-180, 90)")
    if not near(px, py):
        raise ValueError(f"build_leaftype_cci: pixels {px} x {py} degrees, not square")
    if not near(w * px, 360.0) or not near(h * py, 180.0):
        raise ValueError(f"build_leaftype_cci: {w} x {h} pixels of {px} degrees, not the whole globe")
    k = int(round(res / px))
    if k < 1 or not near(k * px, res) or w % k or h % k:
        raise ValueError(f"build_leaftype_cci: {res} degrees is not a whole number of {px} degree pixels "
                         f"dividing {w} x {h}")
    return k, w // k, h // k


def grid(w, h, scale, tie, res):
    """check_grid's (k, output width, output height) from the GeoTIFF's ModelPixelScaleTag and ModelTiepointTag: one
    tiepoint (6 values: raster i, j, k, model x, y, z), the origin taken from both halves (x - i * sx, y + j * sy: a
    tiepoint anchored elsewhere than pixel (0, 0) moves the grid; Codex r1 P2 on slice A), else a ValueError."""
    if len(tie) != 6:
        raise ValueError(f"build_leaftype_cci: {len(tie)} tiepoint values, not one tiepoint (6)")
    sx, sy = float(scale[0]), float(scale[1])
    i, j, x, y = float(tie[0]), float(tie[1]), float(tie[3]), float(tie[4])
    return check_grid(w, h, sx, sy, x - i * sx, y + j * sy, res)


def _cuts(start, n, k):
    """The local offsets where a run of n source pixels from start begins each output pixel's part (np.add.reduceat's
    indices), and the first output pixel."""
    first = start // k
    return np.r_[0, np.arange((first + 1) * k - start, n, k)], first


class Counts:
    """Per output pixel: twice the conifer pixels (a mixed one once), the evergreen broadleaf pixels, the tree
    pixels."""

    def __init__(self, ow, oh):
        self.needle2 = np.zeros((oh, ow), np.uint32)
        self.evb = np.zeros((oh, ow), np.uint32)
        self.trees = np.zeros((oh, ow), np.uint32)

    def add(self, a, r0, c0, k):
        """The classes a (rows, columns: a segment) at source pixel (r0, c0), k source pixels an output pixel;
        any cut (strips, tiles, not on k's boundaries) gives the same sums."""
        a = np.asarray(a)
        if a.size == 0:
            return
        rc, j0 = _cuts(r0, a.shape[0], k)
        cc, i0 = _cuts(c0, a.shape[1], k)
        for acc, lut in ((self.needle2, NEEDLE2_LUT), (self.evb, EVB_LUT), (self.trees, TREE_LUT)):
            s = np.add.reduceat(np.add.reduceat(lut[a], rc, axis=0), cc, axis=1)
            acc[j0:j0 + s.shape[0], i0:i0 + s.shape[1]] += s.astype(np.uint32)


def shares(c):
    """The LA array (oh, ow, 2) uint8 of the counts: the conifers' and the evergreen broadleaves' shares 0-250, 255
    where fewer than MIN_TREE tree pixels."""
    ok = c.trees >= MIN_TREE
    tt = np.maximum(c.trees, 1)
    con = np.where(ok, np.round(250.0 * c.needle2 / (2.0 * tt)), 255).astype(np.uint8)
    ev = np.where(ok, np.round(250.0 * c.evb / tt), 255).astype(np.uint8)
    return np.dstack([con, ev])


def write(la, out=OUT):
    Image.fromarray(la, "LA").save(out, optimize=True)


def main(path, res=0.05, out=OUT):
    import tifffile
    res = float(res)
    with tifffile.TiffFile(path) as tif:
        page = tif.pages[0]
        h, w = page.shape[:2]
        if page.dtype != np.uint8 or len(page.shape) != 2:
            raise ValueError(f"build_leaftype_cci: {page.dtype} {page.shape}, not one band of uint8 classes")
        scale = page.tags["ModelPixelScaleTag"].value
        tie = page.tags["ModelTiepointTag"].value
        k, ow, oh = grid(w, h, scale, tie, res)
        print(f"{w} x {h} px, {k} per output pixel; tiled: {page.is_tiled}", flush=True)
        c = Counts(ow, oh)
        n = 0
        for data, idx, shape in page.segments():
            if data is None:
                continue
            a = np.asarray(data).reshape(shape[1], shape[2])
            r0, c0 = idx[2], idx[3]         # (tifffile's segment indices: sample, depth, row, column (pixels), ...)
            a = a[:max(min(a.shape[0], h - r0), 0), :max(min(a.shape[1], w - c0), 0)]     # (edge tiles' padding)
            c.add(a, r0, c0, k)
            n += 1
            if n % 2000 == 0:
                print(f"{n} segments", flush=True)
    la = shares(c)
    write(la, out)
    print(f"{out}: {ow} x {oh}, {os.path.getsize(out) / 1e6:.2f} MB, {int((la[..., 0] != 255).sum())} tree pixels")


if __name__ == "__main__":
    main(*sys.argv[1:])
