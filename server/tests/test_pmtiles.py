"""Overture's PMTiles as the map cells' source (pmtiles.py + earthfast pmtiles.rs): the archive format (header,
Hilbert tile ids, directories with runs and leaves), the MVT decode, a cell's features whole from the tiles they cross
(lines and polygons stitched at tile edges, junction vertices put back), the columns and rule tables the parquet path
gives, the fetch rounds, the mirrors' order and failover, an archive that changed, and MapData's use of it (its own
cache folder and key, the parquet fallback).

No network: small archives written here (an MVT and PMTiles v3 writer of a few lines) behind a fake fetcher."""
import gzip
import itertools
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast  # noqa: E402
import mapcells  # noqa: E402
import mapdata  # noqa: E402
import mapgeom as mg  # noqa: E402
import netfetch  # noqa: E402
import pmtiles  # noqa: E402
import revisit  # noqa: E402

EXT = 4096
CELL = mapcells.CellKey(14, 4706, 6245)        # Fells Point, Baltimore
EAST = (14, 4707, 6245)


# ------------------------------------------------------------------------------------------- writers
def _varint(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _field(num, wire, payload):
    key = _varint((num << 3) | wire)
    if wire == 0:
        return key + _varint(payload)
    if wire == 2:
        return key + _varint(len(payload)) + payload
    raise ValueError(wire)


def _zz(v):
    return (v << 1) ^ (v >> 31)


def _geom(kind, parts):
    """MVT geometry commands of parts (tile pixel rings / lines / points)."""
    out, cx, cy = [], 0, 0
    for ring in parts:
        x, y = ring[0]
        out += [(1 & 7) | (1 << 3), _zz(x - cx), _zz(y - cy)]
        cx, cy = x, y
        if len(ring) > 1:
            out.append((2 & 7) | ((len(ring) - 1) << 3))
            for x, y in ring[1:]:
                out += [_zz(x - cx), _zz(y - cy)]
                cx, cy = x, y
        if kind == 3:
            out.append(7 | (1 << 3))
    return out


def _value(v):
    if isinstance(v, bool):
        return _field(7, 0, int(v))
    if isinstance(v, int):
        return _field(6, 0, (v << 1) ^ (v >> 63))
    if isinstance(v, float):
        return b"\x19" + struct.pack("<d", v)        # field 3, fixed64
    return _field(1, 2, v.encode())


def mvt(layers):
    """layers: {name: [(kind, parts, props)]} -> MVT bytes (extent 4096)."""
    out = b""
    for name, feats in layers.items():
        keys, vals, body = [], [], _field(15, 0, 2) + _field(1, 2, name.encode())
        for n, (kind, parts, props) in enumerate(feats):
            tags = []
            for k, v in props.items():
                if v is None:
                    continue
                if k not in keys:
                    keys.append(k)
                vv = _value(json.dumps(v, separators=(",", ":")) if isinstance(v, (list, dict)) else v)
                if vv not in vals:
                    vals.append(vv)
                tags += [keys.index(k), vals.index(vv)]
            fb = _field(1, 0, n + 1) + _field(2, 2, b"".join(_varint(t) for t in tags)) + _field(3, 0, kind)
            fb += _field(4, 2, b"".join(_varint(c) for c in _geom(kind, parts)))
            body += _field(2, 2, fb)
        body += b"".join(_field(3, 2, k.encode()) for k in keys) + b"".join(_field(4, 2, v) for v in vals)
        body += _field(5, 0, EXT)
        out += _field(3, 2, body)
    return out


def tile_id(z, x, y):
    """The PMTiles spec's zxy -> tile id (an independent reference for the native one)."""
    acc = sum(4 ** t for t in range(z))
    n = 1 << z
    d, s = 0, n // 2
    while s > 0:
        rx = 1 if x & s else 0
        ry = 1 if y & s else 0
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x, y = s - 1 - x, s - 1 - y
            x, y = y, x
        s //= 2
    return acc + d


def directory(entries):
    """entries: [(tile_id, offset, length, run)] sorted -> directory bytes (gzip)."""
    b = _varint(len(entries))
    last = 0
    for t, *_ in entries:
        b += _varint(t - last)
        last = t
    b += b"".join(_varint(e[3]) for e in entries)
    b += b"".join(_varint(e[2]) for e in entries)
    for k, e in enumerate(entries):
        contiguous = k > 0 and e[1] == entries[k - 1][1] + entries[k - 1][2]
        b += _varint(0 if contiguous else e[1] + 1)
    return gzip.compress(b, mtime=0)


def archive(tiles, leaf=False, maxz=14):
    """tiles: {(z, x, y): mvt bytes} -> a PMTiles v3 archive (gzip tiles; leaf: the entries in a leaf directory)."""
    data, entries = b"", []
    for (z, x, y), t in sorted(tiles.items(), key=lambda kv: tile_id(*kv[0])):
        g = gzip.compress(t, mtime=0)
        entries.append((tile_id(z, x, y), len(data), len(g), 1))
        data += g
    meta = gzip.compress(b"{}", mtime=0)
    if leaf:
        leaf_dir = directory(entries)
        root = directory([(entries[0][0], 0, len(leaf_dir), 0)])
    else:
        leaf_dir, root = b"", directory(entries)
    root_off = 127
    meta_off = root_off + len(root)
    leaf_off = meta_off + len(meta)
    data_off = leaf_off + len(leaf_dir)
    h = b"PMTiles" + bytes([3])
    h += struct.pack("<QQQQQQQQ", root_off, len(root), meta_off, len(meta), leaf_off, len(leaf_dir), data_off,
                     len(data))
    h += struct.pack("<QQQ", len(tiles), len(entries), len(entries))
    h += bytes([1, 2, 2, 1, 0, maxz])
    h += struct.pack("<iiiiiiiiB", 0, 0, 0, 0, 0, 0, 0, 0, 0)  # bounds, centre (unused)
    h = h[:127].ljust(127, b"\0")
    return h + root + meta + leaf_dir + data


_ETAGS = itertools.count(1)


class FakeFetcher:
    """Range reads of in-memory archives by URL; per host: errors to raise, the requests seen."""

    def __init__(self, files, etag=None):
        # (an ETag of its own per archive: the native side keeps decompressed tiles by release, theme and ETag)
        self.files, self.etag = files, etag or f'"v{next(_ETAGS)}"'
        self.down = set()
        self.seen = []
        self.lock = threading.Lock()

    def get(self, url, *, kind="demand", headers=None, lane=None):
        host = netfetch.host_of(url)
        with self.lock:
            self.seen.append((host, url.rsplit("/", 1)[-1], headers.get("Range")))
        if host in self.down:
            raise netfetch.HostUnavailable(f"{host} down", url, host)
        body = self.files.get(url.rsplit("/", 1)[-1])
        if body is None:
            raise netfetch.NotFound(f"{url}: 404", url, host, status=404)
        a, b = headers["Range"].split("=")[1].split("-")
        a, b = int(a), min(int(b), len(body) - 1)
        return netfetch.Response(206, body[a:b + 1], {"etag": self.etag}, 0.05 if "tiles." in host else 0.2)


def world(t, px, py):
    return t[1] * EXT + px, t[2] * EXT + py


def lonlat(wx, wy, z=14):
    n = (1 << z) * EXT
    return wx / n * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * wy / n))))


# The cell's tile A and its east neighbour B. A road W0 -> W1 -> W2 across their edge, W1 a junction straight on the
# line (Planetiler's simplification drops it: A's piece has none); a building across the edge; its connectors.
A = (14, CELL.x, CELL.y)
W = [world(A, 3000, 2000), world(A, 4000, 2050), world(EAST, 904, 2100)]
SRC_REL = {"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "r1@1", "property": "/routes"}


def world_of(p):
    """lonlat's inverse: (wx, wy) in the tile grid's units of (lon, lat) p."""
    n = EXT * 2 ** 14
    s = math.sin(math.radians(float(p[1])))
    return (float(p[0]) + 180.0) / 360.0 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


def road_props():
    return {"id": "seg-a", "subtype": "road", "class": "motorway", "names": {"primary": "Harbor Rd"}, "version": 2,
            "connectors": [{"connector_id": "c0", "at": 0.0}, {"connector_id": "c1", "at": 0.5},
                           {"connector_id": "c2", "at": 1.0}],
            "road_flags": [{"values": ["is_bridge", "is_link"], "between": [0.25, 0.5]}],
            "rail_flags": [{"values": ["is_tunnel"]}],
            "road_surface": [{"value": "paved"}], "width_rules": [{"value": 7.5, "between": [0.0, 0.5]}],
            "level_rules": [{"value": 1, "between": [0.25, 0.5]}], "subclass_rules": [{"value": "link"}],
            "speed_limits": [{"max_speed": {"value": 55, "unit": "mph"}},
                             {"max_speed": {"value": 40, "unit": "km/h"}, "when": {"heading": "forward"}}],
            "access_restrictions": [{"access_type": "denied", "when": {"heading": "backward"}},
                                    {"access_type": "denied", "when": {"heading": "forward", "mode": ["foot"]}},
                                    {"access_type": "denied", "between": [0.25, 0.5], "when": {"vehicle": [
                                        {"dimension": "height", "comparison": "greater_than", "value": 3.3,
                                         "unit": "m"}]}},
                                    {"access_type": "denied", "between": [0.6, 0.7], "when": {"vehicle": [
                                        {"dimension": "weight", "comparison": "greater_than", "value": 7.5,
                                         "unit": "t"}, {"dimension": "height", "comparison": "greater_than",
                                                        "value": 12, "unit": "ft"}]}}],
            "routes": [{"network": "US:I", "ref": "95", "between": [0.0, 0.75]}, {"network": "x"}],
            "sources": [SRC_REL,
                        {"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "w10@3", "property": "",
                         "between": [0.0, 0.3]},
                        {"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "w11@1", "property": "",
                         "between": [0.3, 1.0]}]}


def local(t, w):
    return int(round(w[0] - t[1] * EXT)), int(round(w[1] - t[2] * EXT))


def transportation():
    p = road_props()
    other = {"id": "seg-b", "subtype": "road", "class": "residential", "sources": [
        {"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "w12@1", "property": ""}],
        "routes": [{"network": "US:I", "ref": "95"}]}
    # A: W0 .. its buffer cut (x = 4096 + 64), W1 left out; B: from its buffer cut (x = -64) to W2
    cut_a = (4160, 2058)
    cut_b = (-64, 2052)
    a = mvt({"segment": [(2, [[local(A, W[0]), cut_a]], p),
                         (2, [[(100, 100), (200, 300)]], other)],
             "connector": [(1, [[local(A, W[0])]], {"id": "c0", "sources": [{"dataset": "OpenStreetMap"}]}),
                           (1, [[local(A, W[1])]], {"id": "c1", "sources": [{"dataset": "OpenStreetMap"}]})]})
    b = mvt({"segment": [(2, [[cut_b, local(EAST, W[2])]], p)],
             "connector": [(1, [[local(EAST, W[2])]], {"id": "c2", "sources": [{"dataset": "OpenStreetMap"}]})]})
    return {A: a, EAST: b}


BUILDING = [world(A, 4000, 100), world(EAST, 100, 100), world(EAST, 100, 200), world(A, 4000, 200)]


def buildings():
    # MVT: exterior clockwise on screen (positive area, y down); A's piece cut at x = 4160, B's at x = -64
    props = {"id": "bld-1", "height": 12.5, "num_floors": 3, "roof_shape": "gabled", "has_parts": False,
             "is_underground": False, "names": {"primary": "Pier"}, "sources": [
                 {"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "w5@1"},
                 {"dataset": "USGS", "license": "PD", "property": "/properties/height"}]}
    a = mvt({"building": [(3, [[(4000, 100), (4160, 100), (4160, 200), (4000, 200)]], props),
                          (3, [[(10, 10), (60, 10), (60, 60), (10, 60)], [(20, 20), (20, 50), (50, 50), (50, 20)]],
                           {"id": "bld-0", "sources": [{"dataset": "Microsoft", "license": "ODbL"}]})]})
    b = mvt({"building": [(3, [[(-64, 100), (100, 100), (100, 200), (-64, 200)]], props)]})
    return {A: a, EAST: b}


class Base(unittest.TestCase):
    def setUp(self):
        fast.require(pmtiles.NATIVE, "pmtiles tests")
        self.tmp = tempfile.mkdtemp(prefix="pmt-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def reader(self, files, **kw):
        f = FakeFetcher(files, **kw)
        return pmtiles.Reader(os.path.join(self.tmp, "raw"), f), f


class ArchiveFormatTest(Base):
    def test_tile_ids(self):
        self.assertEqual([fast._ef.pmt_tile_id(1, x, y) for x, y in ((0, 0), (0, 1), (1, 1), (1, 0))], [1, 2, 3, 4])
        for z, x, y in ((0, 0, 0), (14, 4706, 6245), (14, 4824, 6157), (13, 2353, 3122), (5, 31, 0)):
            self.assertEqual(fast._ef.pmt_tile_id(z, x, y), tile_id(z, x, y))

    def test_directory_runs_and_leaves(self):
        d = directory([(10, 0, 5, 1), (11, 5, 7, 3), (20, 100, 4, 0)])
        self.assertEqual(fast._ef.pmt_find(d, 10), (0, 5, False))
        self.assertEqual(fast._ef.pmt_find(d, 13), (5, 7, False))      # a run of three tiles with the same bytes
        self.assertIsNone(fast._ef.pmt_find(d, 14))
        self.assertIsNone(fast._ef.pmt_find(d, 9))
        self.assertEqual(fast._ef.pmt_find(d, 25), (100, 4, True))     # past a leaf pointer: look in the leaf

    def test_header(self):
        a = archive({A: b"x"})
        h = fast._ef.pmt_header(a)
        self.assertEqual((h["root_offset"], h["tile_compression"], h["max_zoom"]), (127, 2, 14))
        with self.assertRaises(ValueError):
            fast._ef.pmt_header(b"not an archive" * 20)

    def test_leaf_directories_are_followed(self):
        r, f = self.reader({"transportation.pmtiles": archive(transportation(), leaf=True)})
        feats, _ = r.query("roads", CELL)
        self.assertEqual(list(feats.ids), ["seg-a", "seg-b"])


class RoadsTest(Base):
    def setUp(self):
        super().setUp()
        self.r, self.f = self.reader({"transportation.pmtiles": archive(transportation())})
        self.feats, self.sources = self.r.query("roads", CELL)

    def test_whole_line_from_both_tiles_with_its_junction(self):
        f = self.feats
        i = f.index("seg-a")
        pts = f.parts(i)
        self.assertEqual(len(pts), 1)
        line = pts[0][0]
        want = [lonlat(*W[0]), lonlat(*W[1]), None, lonlat(*W[2])]
        self.assertEqual(len(line), 4)      # W0, the junction W1 put back, the joint at the tile edge, W2
        for k in (0, 1, 3):
            np.testing.assert_allclose(line[k], want[k], atol=1e-9)
        # the joint: on the tile edge, within half a tile unit of the true line
        ex, ey = lonlat(*world(EAST, 0, 2054.8))
        self.assertAlmostEqual(line[2][0], ex, places=9)
        self.assertLess(abs(line[2][1] - ey) * 110540, 0.15)
        self.assertEqual(f.kind[i], mg.LINE)

    def test_columns_as_the_parquet_path(self):
        f, i = self.feats, self.feats.index("seg-a")
        a = f.attrs
        self.assertEqual((a["subtype"][i], a["class"][i], a["name"][i]), ("road", "motorway", "Harbor Rd"))
        # src_*: the feature's own source (not the route relation listed first), its record the way covering most
        self.assertEqual((a["src_dataset"][i], a["src_record"][i]), ("OpenStreetMap", "w11@1"))
        self.assertEqual(f.rules["src_ways"].for_feature(i), [("w10@3", 0.0, np.float32(0.3)),
                                                              ("w11@1", np.float32(0.3), 1.0)])
        self.assertEqual(f.rules["flags"].for_feature(i), [("is_bridge", 0.25, 0.5), ("is_link", 0.25, 0.5),
                                                           ("is_tunnel", 0.0, 1.0)])
        self.assertEqual(f.rules["surface"].for_feature(i), [("paved", 0.0, 1.0)])
        self.assertEqual(f.rules["width"].for_feature(i), [(7.5, 0.0, 0.5)])
        self.assertEqual(f.rules["level"].for_feature(i), [(1.0, 0.25, 0.5)])
        self.assertEqual(f.rules["subclass"].for_feature(i), [("link", 0.0, 1.0)])
        (v, s, e), = f.rules["max_speed_kmh"].for_feature(i)       # the unconditional limit only, mph to km/h
        self.assertAlmostEqual(v, 55 * 1.609344, places=4)
        self.assertEqual(f.rules["oneway"].for_feature(i), [(1.0, 0.0, 1.0)])     # backward denied; foot only: not
        (v1, s1, e1), (v2, s2, e2) = f.rules["max_height_m"].for_feature(i)        # a maxheight sign: the height limits
        self.assertAlmostEqual(v1, 3.3, places=5)
        self.assertEqual((s1, e1), (0.25, 0.5))
        self.assertAlmostEqual(v2, 12 * 0.3048, places=5)                           # (feet)
        self.assertEqual([c for c, _, _ in f.rules["connectors"].for_feature(i)], ["c0", "c1", "c2"])
        self.assertEqual(f.rules["connectors"].for_feature(i)[1][1:], (0.5, 0.5))
        self.assertEqual(self.sources[("OpenStreetMap", "ODbL-1.0")], 4)
        # a line is owned where its first vertex lies (every cell that lists it agrees, even one that cuts it short)
        np.testing.assert_allclose([a["cx"][i], a["cy"][i]], lonlat(*W[0]), atol=1e-9)
        # the same schema as the parquet path's empty layer
        import overture
        e = overture.empty("roads")
        self.assertEqual(sorted(e.attrs), sorted(f.attrs))
        self.assertEqual(sorted(e.rules), sorted(f.rules))
        for k in e.attrs:
            self.assertEqual(e.attrs[k].dtype.kind, f.attrs[k].dtype.kind, k)

    def test_fetch_rounds(self):
        # the cell's tile first, then the neighbour the road leaves it for; each once (on disk after)
        tiles = [rng for host, name, rng in self.f.seen if name == "transportation.pmtiles"]
        self.assertGreaterEqual(len(tiles), 3)
        n = len(self.f.seen)
        r2 = pmtiles.Reader(os.path.join(self.tmp, "raw"), self.f)
        f2, _ = r2.query("roads", CELL)
        self.assertEqual(len(self.f.seen), n)       # all from disk
        self.assertEqual(mapdata.digest_arrays(f2.to_arrays("")), mapdata.digest_arrays(self.feats.to_arrays("")))

    def test_connectors_and_routes(self):
        c, _ = self.r.query("connectors", CELL)
        self.assertEqual(list(c.ids), ["c0", "c1"])       # c2 lies in the east cell
        self.assertEqual(c.kind.tolist(), [mg.POINT, mg.POINT])
        rr, _ = self.r.query("road_routes", CELL)
        self.assertEqual(list(rr.ids), ["seg-a"])         # seg-b: residential, not a route the signs name
        self.assertEqual(rr.attrs["routes_txt"][0], "us:i|95|0.0|0.75")

    def test_the_east_cell_has_the_same_road(self):
        east, _ = self.r.query("roads", mapcells.CellKey(*EAST))
        i, j = east.index("seg-a"), self.feats.index("seg-a")
        np.testing.assert_array_equal(east.parts(i)[0][0], self.feats.parts(j)[0][0])
        own = mapcells.owner(np.r_[east.attrs["cx"][i]], np.r_[east.attrs["cy"][i]])
        self.assertIn((int(own[0][0]), int(own[1][0])), ((CELL.x, CELL.y), EAST[1:]))


class LongLineTest(Base):
    def test_owner_agrees_where_the_line_is_cut(self):
        # a rail across four tiles A B C D (west to east), each cell reading only its own 3x3 (cap 0): A sees it cut at
        # the B/C edge, D at the same edge from the other side; only A (its first vertex) owns it
        props = {"id": "rail-1", "subtype": "rail", "class": "standard_gauge",
                 "sources": [{"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "w9@1"}]}
        xs = [CELL.x + k for k in range(4)]
        tiles = {}
        for k, x in enumerate(xs):
            a = (100 if k == 0 else -64, 2000)
            b = (4000 if k == 3 else 4160, 2000)
            tiles[(14, x, CELL.y)] = mvt({"segment": [(2, [[a, b]], props)]})
        r, _ = self.reader({"transportation.pmtiles": archive(tiles)})
        with mock.patch.dict(pmtiles.CAP, {14: 0}):
            fa, _ = r.query("roads", CELL)
            fd, _ = r.query("roads", mapcells.CellKey(14, xs[3], CELL.y))
        owners = []
        for f, x in ((fa, xs[0]), (fd, xs[3])):
            i = f.index("rail-1")
            ox, oy = mapcells.owner(f.attrs["cx"][i:i + 1], f.attrs["cy"][i:i + 1])
            owners.append(int(ox[0]) == x and int(oy[0]) == CELL.y)
        self.assertEqual(owners, [True, False])

    def cut_rail(self, cap):
        """A rail across five tiles (T0..T4, west to east, one horizontal line) read from the middle one's cell with
        the given cap, so that it comes cut: a bridge at 0.70-0.72 of the WHOLE line, a tunnel at 0.30-0.35, another
        bridge in T0 at 0.05-0.08, a connector at the middle of each tile (its `at` the arc fraction there).
        Returns (features, index of the line, (x of its start, x of its end) in world units)."""
        xs = [CELL.x + k for k in range(5)]
        x0, x1 = xs[0] * EXT + 100, xs[4] * EXT + 3996
        props = {"id": "rail-long", "subtype": "rail", "class": "standard_gauge",
                 "connectors": [{"connector_id": f"k{k}", "at": (xs[k] * EXT + 2048 - x0) / (x1 - x0)}
                                for k in range(5)],
                 "rail_flags": [{"values": ["is_bridge"], "between": [0.05, 0.08]},
                                {"values": ["is_tunnel"], "between": [0.30, 0.35]},
                                {"values": ["is_bridge"], "between": [0.70, 0.72]}],
                 "level_rules": [{"value": 1, "between": [0.05, 0.08]}, {"value": -1, "between": [0.30, 0.35]},
                                 {"value": 1, "between": [0.70, 0.72]}],
                 "sources": [{"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "w9@1"}]}
        tiles = {}
        for k, x in enumerate(xs):
            a = (100 if k == 0 else -64, 2048)
            b = (3996 if k == 4 else 4160, 2048)
            tiles[(14, x, CELL.y)] = mvt({
                "segment": [(2, [[a, b]], props)],
                "connector": [(1, [[(2048, 2048)]], {"id": f"k{k}", "sources": [{"dataset": "OpenStreetMap"}]})]})
        r, _ = self.reader({"transportation.pmtiles": archive(tiles)})
        with mock.patch.dict(pmtiles.CAP, {14: cap}):
            f, _ = r.query("roads", mapcells.CellKey(14, xs[2], CELL.y))
        return f, f.index("rail-long"), (x0, x1)

    @staticmethod
    def span(f, i):
        """x (world units) of the first and last vertex of the line as the cell has it."""
        ring = f.parts(i)[0][0]
        n = (1 << 14) * EXT
        return [(lon + 180) / 360 * n for lon, _ in (ring[0], ring[-1])]

    def test_a_cut_lines_ranges_are_put_on_the_line_we_have(self):
        f, i, (x0, x1) = self.cut_rail(1)
        a, b = self.span(f, i)
        self.assertAlmostEqual(b - a, 3 * EXT, delta=2.0)           # (cut: three of the five tiles)
        for name in ("level", "flags"):
            rows = f.rules[name].for_feature(i)
            # the T0 bridge (0.05-0.08) is off the line we have: dropped; the tunnel and the T3 bridge are where they
            # are along it (the fraction of OUR line at the true x of the range's ends)
            self.assertEqual(len(rows), 2, (name, rows))
            for (_, s, e), (u, v) in zip(rows, ((0.30, 0.35), (0.70, 0.72))):
                for got, frac in ((s, u), (e, v)):
                    self.assertAlmostEqual(float(got), (x0 + frac * (x1 - x0) - a) / (b - a), delta=1e-3, msg=name)
        c = f.rules["connectors"].for_feature(i)
        self.assertEqual([x[0] for x in c], ["k1", "k2", "k3"])       # the connectors on the line we have
        self.assertAlmostEqual(float(c[1][1]), (EXT + 2048) / (3 * EXT), delta=1e-3)

    def test_a_line_that_comes_whole_keeps_its_ranges(self):
        f, i, (x0, x1) = self.cut_rail(6)
        a, b = self.span(f, i)
        self.assertAlmostEqual(b - a, x1 - x0, delta=2.0)
        self.assertEqual([(float(s), float(e)) for _, s, e in f.rules["level"].for_feature(i)],
                         [(float(np.float32(s)), float(np.float32(e))) for s, e in ((.05, .08), (.30, .35), (.70, .72))])
        self.assertEqual(len(f.rules["connectors"].for_feature(i)), 5)


class LongRoadTest(Base):
    """A motorway of 21 tiles between two junctions, its only connectors its two ends' (GitHub #1768, the Ohio Turnpike):
    read from a cell in its middle it comes cut at CAP, and its bridge, a share of the whole segment, stood off its
    place, another one in each cell. The roads layer has it whole."""
    N, AT = 21, (0.52, 0.53)

    def setUp(self):
        super().setUp()
        if not hasattr(fast._ef, "pmt_cut_lines"):
            self.skipTest("an earthfast without pmt_cut_lines (cut lines stay as before)")
        self.enterContext(mock.patch.object(mapdata, "MAP_SOURCE", "pmtiles"))
        xs = [CELL.x + k for k in range(self.N)]
        self.x0, self.x1 = xs[0] * EXT + 100, xs[-1] * EXT + 3996
        props = {"id": "road-long", "subtype": "road", "class": "motorway",
                 "connectors": [{"connector_id": "k0", "at": 0.0}, {"connector_id": "k1", "at": 1.0}],
                 "road_flags": [{"values": ["is_bridge"], "between": list(self.AT)}],
                 "level_rules": [{"value": 1, "between": list(self.AT)}],
                 "sources": [{"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "w9@1"}]}
        short = {"id": "road-short", "subtype": "road", "class": "residential",
                 "sources": [{"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "w8@1"}]}
        tiles = {}
        for k, x in enumerate(xs):
            a, b = 100 if k == 0 else -64, 3996 if k == self.N - 1 else 4160
            seg = [(2, [[(a, 2048), (b, 2048)]], props), (2, [[(500, 500), (900, 700)]], dict(short, id=f"road-short-{k}"))]
            tiles[(14, x, CELL.y)] = mvt({"segment": seg})
        self.files = {"transportation.pmtiles": archive(tiles)}
        self.keys = [mapcells.CellKey(14, xs[k], CELL.y) for k in (0, 9, 11)]

    def md(self):
        f = FakeFetcher(self.files)
        md = mapdata.MapData(cache_dir=self.tmp, fetcher=f)
        self.addCleanup(md.close)
        md._osm_read = lambda key, kind: ({}, [], lambda need: {}, "layercake")
        md._osm_warm = lambda key, kind: None
        md.osmtags = mock.Mock()
        return md, f

    def bridge_x(self, arrays):
        """x (world units) of the bridge's two ends as the layer puts them."""
        f = mg.Features.from_arrays("roads", {k: v for k, v in arrays.items() if k != "provenance"}, "")
        i = f.index("road-long")
        a, b = LongLineTest.span(f, i)
        (_, s, e), = f.rules["level"].for_feature(i)
        return a + float(s) * (b - a), a + float(e) * (b - a)

    def test_every_cell_has_the_bridge_in_its_place(self):
        want = [self.x0 + v * (self.x1 - self.x0) for v in self.AT]
        r, _ = self.reader(self.files)
        f, _ = r.query("roads", self.keys[2])
        a, b = LongLineTest.span(f, f.index("road-long"))
        self.assertLess(b - a, self.x1 - self.x0 - EXT, "the case: the cell's own tiles give it cut")
        self.assertEqual(r.cut_lines(self.keys[2], f), [f.index("road-long")])
        md, _ = self.md()
        for key in self.keys:
            arrays, _hit = md.layer_arrays(key, "roads")
            self.assertNotIsInstance(arrays, mapdata.StandIn)
            for got, w in zip(self.bridge_x(arrays), want):
                self.assertAlmostEqual(got, w, delta=EXT * 0.01, msg=str(key))

    def test_kept_and_not_asked_again(self):
        md, f = self.md()
        first, _ = md.layer_arrays(self.keys[1], "roads")
        n = len(f.seen)
        again, hit = md.layer_arrays(self.keys[1], "roads")
        self.assertTrue(hit)
        self.assertEqual(len(f.seen), n)
        self.assertEqual(self.bridge_x(first), self.bridge_x(again))
        self.assertEqual(sorted(map(str, first["ids"])), ["road-long"] + [f"road-short-{k}" for k in (9,)])

    def test_a_saved_area_has_it_whole(self):
        md, _ = self.md()
        self.assertIs(md.predownload(self.keys[2], "roads"), True)
        self.assertIn("whole", np.load(md.path(self.keys[2], "roads")))

    def test_an_area_saved_before_is_made_whole_when_downloaded_again(self):
        """A roads file of an earlier version, its long road cut: not whole, and predownload follows it. Once whole it is
        left alone, as is a cell without such a road."""
        key = self.keys[2]
        md, _ = self.md()
        with mock.patch.object(md, "_made_whole", return_value=None):
            self.assertIs(md.predownload(key, "roads"), True)
        self.assertNotIn("whole", np.load(md.path(key, "roads")), "the case: saved cut")
        self.assertIs(md.roads_whole(key), False)
        self.assertIs(md.predownload(key, "roads"), True)
        self.assertIs(md.roads_whole(key), True)
        self.assertIn("whole", np.load(md.path(key, "roads")))
        self.assertIs(md.predownload(key, "roads"), False)
        again, _ = self.md()            # (played offline then: an ordinary layer, no tile asked for)
        with mock.patch.object(again.pmtiles, "whole_lines", side_effect=netfetch.HostUnavailable("down", "u", "h")):
            arrays, hit = again.layer_arrays(key, "roads")
        self.assertTrue(hit)
        self.assertNotIsInstance(arrays, mapdata.StandIn)

    @staticmethod
    def winding(way, nx, ny):
        """The tiles (nx by ny from CELL's) of one road along way ([(x, y)] in tiles, along an axis each step), its only
        connectors its ends', and its length in tiles."""
        props = {"id": "road-winds", "subtype": "road", "class": "primary",
                 "connectors": [{"connector_id": "k0", "at": 0.0}, {"connector_id": "k1", "at": 1.0}],
                 "road_flags": [{"values": ["is_bridge"], "between": [0.6, 0.62]}],
                 "sources": [{"dataset": "OpenStreetMap", "license": "ODbL-1.0", "record_id": "w7@1"}]}
        lo, hi, tiles = -64 / EXT, 1 + 64 / EXT, {}         # (clipped to each tile's buffer)
        clip = lambda v: min(max(v, lo), hi)                # noqa: E731
        for tx in range(nx):
            for ty in range(ny):
                lines = []
                for (x0, y0), (x1, y1) in zip(way, way[1:]):
                    a, b = [clip(x0 - tx), clip(x1 - tx)], [clip(y0 - ty), clip(y1 - ty)]
                    if (x0 == x1 and a[0] != x0 - tx) or (y0 == y1 and b[0] != y0 - ty) or (a[0] == a[1] and b[0] == b[1]):
                        continue
                    pts = [(round(u * EXT), round(v * EXT)) for u, v in zip(a, b)]
                    if lines and lines[-1][-1] == pts[0]:
                        lines[-1].append(pts[1])
                    else:
                        lines.append(pts)
                if lines:
                    tiles[(14, CELL.x + tx, CELL.y + ty)] = mvt({"segment": [(2, lines, props)]})
        return tiles, sum(math.dist(a, b) for a, b in zip(way, way[1:]))

    def length(self, f):
        """The length in tiles of road-winds in Features f, one piece."""
        parts = f.parts(f.index("road-winds"), f.lonlat)
        self.assertEqual(len(parts), 1, "one piece")
        line = [world_of(p) for p in np.concatenate(parts[0]).reshape(-1, 2)]
        return sum(math.dist(a, b) for a, b in zip(line, line[1:])) / EXT

    def test_a_winding_road_is_followed_to_its_end(self):
        """Its way on from an open end is over the tile edge the end lies on, not on its heading, which here points back
        into a tile already read: from the first cell it stayed cut there, whole from the others."""
        tiles, length = self.winding([(.5, .5), (8.4, .5), (8.4, .9), (7.9, .9), (7.9, 1.1), (16.5, 1.1)], 17, 2)
        r, _ = self.reader({"transportation.pmtiles": archive(tiles)})
        for k in (0, 3, 9, 12):
            key = mapcells.CellKey(14, CELL.x + k, CELL.y + (k > 8))
            f, _ = r.query("roads", key)
            self.assertEqual(r.cut_lines(key, f), [f.index("road-winds")], str(key))
            self.assertAlmostEqual(self.length(r.whole_lines(key, ["road-winds"])), length, delta=0.01, msg=str(key))

    def test_a_road_that_spends_the_rounds_inside_the_ring_is_found(self):
        """Up and down through a block of tiles: the query's MAX_ROUNDS end on an edge inside CAP's ring, no outer one."""
        way = [(.5, .5)]
        for x in range(9):          # (nine columns of nine tiles, the cell in their middle)
            way += [(x + .5, 8.5 if x % 2 == 0 else .5), (x + 1.5, 8.5 if x % 2 == 0 else .5)][:2 if x < 8 else 1]
        tiles, length = self.winding(way, 9, 9)
        self.files = {"transportation.pmtiles": archive(tiles)}
        key = mapcells.CellKey(14, CELL.x + 4, CELL.y + 4)
        r, _ = self.reader(self.files)
        f, _ = r.query("roads", key)
        self.assertLess(self.length(f), length - 1, "the case: cut")
        ends = [world_of(p) for p in np.concatenate(f.parts(f.index("road-winds"), f.lonlat)[0]).reshape(-1, 2)[[0, -1]]]
        self.assertTrue(all(max(abs(e[0] / EXT - key.x), abs(e[1] / EXT - key.y)) < pmtiles.CAP[14] for e in ends), "inside the ring")
        self.assertEqual(r.cut_lines(key, f), [f.index("road-winds")])
        md, _ = self.md()
        arrays, _hit = md.layer_arrays(key, "roads")
        self.assertIn("whole", arrays)
        self.assertAlmostEqual(self.length(mapdata._roads_of(arrays)), length, delta=0.01)

    def test_tiles_down_the_cut_one_stands_in(self):
        md, _ = self.md()
        import revisit
        before = revisit.faults()
        with mock.patch.object(md.pmtiles, "whole_lines", side_effect=netfetch.HostUnavailable("down", "u", "h")):
            arrays, _hit = md.layer_arrays(self.keys[2], "roads")
        self.assertIsInstance(arrays, mapdata.StandIn)
        self.assertGreater(revisit.faults(), before)
        self.assertNotIn("whole", np.load(md.path(self.keys[2], "roads")), "the cell's file stays to be made whole")


class BuildingsTest(Base):
    def test_polygon_across_the_edge_is_whole(self):
        r, _ = self.reader({"buildings.pmtiles": archive(buildings())})
        f, src = r.query("buildings", CELL)
        self.assertEqual(list(f.ids), ["bld-0", "bld-1"])
        i = f.index("bld-1")
        parts = f.parts(i)
        self.assertEqual((len(parts), len(parts[0])), (1, 1))
        ring = parts[0][0]
        np.testing.assert_array_equal(ring[0], ring[-1])
        lo, hi = ring.min(0), ring.max(0)
        want = np.array([lonlat(*p) for p in BUILDING])
        np.testing.assert_allclose(lo, want.min(0), atol=1e-9)
        np.testing.assert_allclose(hi, want.max(0), atol=1e-9)
        x, y = ring[:, 0], ring[:, 1]
        self.assertGreater(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1]), 0)      # counter-clockwise (the parquet cells')
        a = f.attrs
        self.assertEqual((a["height"][i], a["num_floors"][i], a["roof_shape"][i], a["name"][i]),
                         (np.float32(12.5), np.float32(3), "gabled", "Pier"))
        self.assertEqual(a["height_src"][i], "USGS")
        self.assertTrue(np.isnan(a["min_height"][i]))
        # a hole stays a hole, clockwise
        k = f.index("bld-0")
        outer, hole = f.parts(k)[0]
        self.assertLess(np.sum(hole[:-1, 0] * hole[1:, 1] - hole[1:, 0] * hole[:-1, 1]), 0)
        self.assertEqual(src[("Microsoft", "ODbL")], 1)


class BaseThemeTest(Base):
    def test_clipped_layer_at_z13(self):
        t13 = (13, CELL.x >> 1, CELL.y >> 1)
        # a lake over the cell's tile quarter edge (the cell is the z13 tile's quarter at qx, qy)
        qx, qy = CELL.x & 1, CELL.y & 1
        x0, y0 = qx * 2048, qy * 2048
        lake = [(x0 + 1000, y0 + 1000), (x0 + 3000, y0 + 1000), (x0 + 3000, y0 + 1500), (x0 + 1000, y0 + 1500)]
        t = mvt({"water": [(3, [lake], {"id": "lake", "subtype": "lake", "class": "lake", "is_salt": False,
                                        "source_tags": {"natural": "water"},
                                        "sources": [{"dataset": "OpenStreetMap", "license": "ODbL-1.0"}]})]})
        with mock.patch.object(pmtiles, "LAYERS", pmtiles.LAYERS + pmtiles.BASE_LAYERS):
            r, _ = self.reader({"base.pmtiles": archive({t13: t}, maxz=13)})
            f, _ = r.query("water", CELL)
        self.assertEqual(list(f.ids), ["lake"])
        self.assertTrue(f.clipped[0])
        ring = f.parts(0)[0][0]
        self.assertLessEqual(ring[:, 0].max(), CELL.bounds()[2] + 1e-12)       # cut at the cell's east edge
        self.assertEqual(f.attrs["tags"][0], '{"natural":"water"}')


class MirrorsTest(Base):
    def test_fastest_first_and_failover(self):
        files = {"transportation.pmtiles": archive(transportation())}
        r, f = self.reader(files)
        r.query("roads", CELL)
        hosts = [h for h, _, _ in f.seen]
        self.assertEqual(set(hosts[:3]), set(pmtiles.HOSTS))      # each measured once, at once
        self.assertTrue(all(h == "tiles.overturemaps.org" for h in hosts[3:]))     # then the fastest only
        with open(os.path.join(self.tmp, "raw", "overture-pmtiles", "mirrors.json")) as fh:
            self.assertEqual(json.load(fh)["order"][0], 0)
        # the CDN down: the next mirror answers, a fresh cell's tiles still come
        shutil.rmtree(os.path.join(self.tmp, "raw", "overture-pmtiles", pmtiles.overture.RELEASE))
        f.down.add("tiles.overturemaps.org")
        r2 = pmtiles.Reader(os.path.join(self.tmp, "raw"), f)
        feats, _ = r2.query("roads", CELL)
        self.assertIn("seg-a", list(feats.ids))

    def test_a_changed_archive_drops_its_directories(self):
        files = {"transportation.pmtiles": archive(transportation())}
        r, f = self.reader(files)
        r.query("connectors", CELL)
        f.etag = '"changed"'
        with self.assertRaises(pmtiles.Changed):
            r.query("roads", mapcells.CellKey(*EAST))
        self.assertFalse(os.path.exists(os.path.join(r.archive("transportation").dir, "head.json")))


class MapDataTest(Base):
    def md(self, fetcher):
        md = mapdata.MapData(cache_dir=self.tmp, fetcher=fetcher)
        self.addCleanup(md.close)
        md._osm_read = lambda key, kind: ({}, [], lambda need: {}, "layercake")
        md.osmtags = mock.Mock()
        return md

    def test_own_folder_key_and_fallback(self):
        self.enterContext(mock.patch.object(mapdata, "MAP_SOURCE", "pmtiles"))
        far = (14, CELL.x + 3, CELL.y)
        f = FakeFetcher({"transportation.pmtiles": archive({**transportation(), far: mvt({"segment": []})})})
        md = self.md(f)
        self.assertTrue(md.versions()["mapsrc"].startswith("pmtiles"))
        p = md.path(CELL, "roads")
        self.assertIn(f"overture-pmt{pmtiles.FORMAT}", p)
        self.assertNotIn(f"overture-pmt{pmtiles.FORMAT}", md.path(CELL, "roads", parquet=True))
        self.assertNotIn("overture-pmt", md.path(CELL, "water"))       # (base: parquet)
        cd = md.cell(CELL, ("roads",))
        self.assertTrue(os.path.exists(p))
        self.assertIn("seg-a", list(cd.layers["roads"].ids))
        self.assertEqual(cd.provenance[0]["format"], "pmtiles")
        # the tiles fail: the parquet path's layer, stored with the parquet cells, a revisit fault
        f.down.update(pmtiles.HOSTS)
        key = mapcells.CellKey(*far)
        import overture
        before = revisit.faults()
        with mock.patch.object(md.overture, "query", return_value=(overture.empty("roads"), {})) as q:
            md.cell(key, ("roads",))
        self.assertEqual(q.call_count, 1)
        self.assertGreater(revisit.faults(), before)
        self.assertFalse(os.path.exists(md.path(key, "roads")))
        self.assertTrue(os.path.exists(md.path(key, "roads", parquet=True)))

    def test_a_predownload_falls_back_as_live_play_does(self):
        """GitHub #1573: a saved area's pre-download with Overture's tiles down (every mirror unavailable, a circuit
        open) raised instead of reading the parquet files, so the area failed every cell, pass after pass, while live
        play loaded the same cells from them. Now the fallback's cell is stored with the parquet ones ("fallback": the
        area asks for the tiles' cell again later), no revisit fault (a pre-download builds nothing, and in its
        thread a fault would be the process's); a refusal that passes (the limiter) is still raised, for the area to
        wait and ask the tiles again; a prefetch still never falls back."""
        import overture
        self.enterContext(mock.patch.object(mapdata, "MAP_SOURCE", "pmtiles"))
        f = FakeFetcher({"transportation.pmtiles": archive(transportation())})
        md = self.md(f)
        md._osm_warm = lambda key, kind: None       # (the tag shards' warm-up, on a pool thread: not this test's)
        f.down.update(pmtiles.HOSTS)
        key = mapcells.CellKey(*A)
        q = self.enterContext(mock.patch.object(md.overture, "query", return_value=(overture.empty("roads"), {})))
        before = revisit.faults()
        with netfetch.stale_ok(True):   # (as netfetch.get's own quiet for a "predownload": the fake's errors no fault)
            self.assertEqual(md.predownload(key, "roads"), "fallback")
        self.assertEqual(q.call_count, 1)
        self.assertEqual(q.call_args[0][2], "predownload")
        self.assertTrue(os.path.exists(md.path(key, "roads", parquet=True)))
        self.assertFalse(os.path.exists(md.path(key, "roads")), "never under the tiles' key")
        self.assertFalse(md.has(key, "roads"), "the tiles' cell still to come")
        self.assertEqual(revisit.faults(), before, "no fault: nothing was built")
        self.assertEqual(md.predownload(key, "roads"), "fallback", "stored already: not read from the files again")
        self.assertEqual(q.call_count, 1)
        # live play, the same moment: the stored fallback's cell (no parquet read)
        arrays, _ = md.layer_arrays(key, "roads")
        self.assertIsInstance(arrays, mapdata.StandIn)
        self.assertEqual(q.call_count, 1)
        # a refusal that passes: raised (the area waits and asks again), the parquet files not read
        other = mapcells.CellKey(14, CELL.x + 7, CELL.y)
        f.down.clear()
        with mock.patch.object(md.pmtiles, "query", side_effect=netfetch.Deferred("no spare tokens", "u", "h")):
            with self.assertRaises(netfetch.Deferred):
                md.predownload(other, "roads")
            with self.assertRaises(netfetch.HostUnavailable):       # (a prefetch: as before)
                with mock.patch.object(md.pmtiles, "query", side_effect=netfetch.HostUnavailable("down", "u", "h")):
                    md.layer_arrays(other, "roads", kind="prefetch")
        self.assertEqual(q.call_count, 1)
        # the tiles back: the tiles' own cell, True
        self.assertIs(md.predownload(key, "roads"), True)
        self.assertTrue(md.has(key, "roads"))

    def test_stand_in_buildings_measure_nothing_kept(self):
        """A parquet-only cached buildings cell (no provenance format, empty) stands in when the tiles fail: the road
        widths and clearances measured on it are neither stored nor remembered (walls, sets, memos) and the build is
        not kept; once the tiles are back (and the stand-in's STAND_IN_S past), the same RoadWidths and MapData measure
        the tiles' buildings (Codex, 2026-11-18)."""
        import gc
        import overture
        import roadwidth
        self.enterContext(mock.patch.object(mapdata, "MAP_SOURCE", "pmtiles"))
        with mock.patch.object(mapdata, "MAP_SOURCE", "parquet"):
            mdp = self.md(FakeFetcher({}))
        with mock.patch.object(mdp.overture, "query", return_value=(overture.empty("buildings"), {})):
            mdp.layer_arrays(CELL, "buildings")
        f = FakeFetcher({"buildings.pmtiles": archive(buildings())})
        md = self.md(f)
        self.assertEqual(md.path(CELL, "buildings", parquet=True), mdp.path(CELL, "buildings"))
        self.assertTrue(os.path.exists(md.path(CELL, "buildings", parquet=True)))
        store = roadwidth.store_dir(os.path.join(self.tmp, "w"), md)
        rw = roadwidth.RoadWidths(lambda k: md.cell(k, ("buildings",)).layers.get("buildings"), store)
        # a street along the building across the tiles' edge, ~9 m north of its wall
        ll = np.array([lonlat(*world(A, 3900, 80)), lonlat(*world(EAST, 60, 80))])
        f.down.update(pmtiles.HOSTS)
        with mock.patch.object(md.overture, "query", return_value=(overture.empty("buildings"), {})):
            with revisit.scope() as b:
                rw.measure_many([("r", ll, 3)])
                got = (rw.get("r", ll), rw.cap("r", ll))
        self.assertEqual(got, (None, None))                 # (the stand-in cells have no buildings)
        self.assertFalse(b.complete)
        self.assertEqual((rw.memo, rw.caps, len(rw.walls), len(rw.combos), len(rw.reframed)), ({}, {}, 0, 0, 0))
        self.assertFalse(os.path.exists(store) and any(fs for _, _, fs in os.walk(store)))
        self.assertFalse(os.path.exists(md.path(CELL, "buildings")))
        # the tiles back: the stand-in cells served from memory for STAND_IN_S (still not kept), then the tiles asked
        # again on the same MapData: the tiles' building measured, kept
        f.down.clear()
        with revisit.scope() as b:
            self.assertIsNone(rw.cap("r", ll))
        self.assertFalse(b.complete)
        self.assertEqual(rw.caps, {})
        self.enterContext(mock.patch.object(mapdata, "STAND_IN_S", -1.0))
        with revisit.scope() as b:
            rw.measure_many([("r", ll, 3)])
            cap = rw.cap("r", ll)
        self.assertTrue(b.complete)
        self.assertIsNotNone(cap)
        self.assertIsNotNone(cap[0])
        ref = roadwidth.RoadWidths(lambda k: md.cell(k, ("buildings",)).layers.get("buildings"))
        self.assertEqual(cap, ref.cap("r", ll))
        self.assertEqual(rw.get("r", ll), ref.get("r", ll))
        self.assertTrue(os.path.exists(md.path(CELL, "buildings")))
        self.assertTrue(any(fs for _, _, fs in os.walk(store)))
        del rw, ref
        gc.collect()

    def test_a_fallback_is_kept_short_and_the_tiles_replace_it(self):
        """The tiles failed: the parquet fallback's outcome (its cell, or the error when it failed too) is had once and
        served again from memory for STAND_IN_S, a stand-in every time (a revisit fault, the decoded layer marked, the
        tiles' file never written), each caller its own copy; one fallback for many threads at once; the tiles' file,
        once there (another process's), read at once instead; after STAND_IN_S (>=) the tiles asked again and their
        layer replaces it (study-express: 73,096 failed fallbacks of 18 building cells, BNE_ROADSYS=surface)."""
        import overture
        self.enterContext(mock.patch.object(mapdata, "MAP_SOURCE", "pmtiles"))
        f = FakeFetcher({"buildings.pmtiles": archive(buildings())})
        md = self.md(f)
        f.down.update(pmtiles.HOSTS)
        builds = []
        real = mapdata.MapData._build

        def counted(self_, key, layer, kind):
            builds.append((str(key), layer))
            return real(self_, key, layer, kind)
        self.enterContext(mock.patch.object(mapdata.MapData, "_build", counted))
        q = self.enterContext(mock.patch.object(md.overture, "query", return_value=(overture.empty("buildings"), {})))
        # many threads at once: one fallback
        out, gate = [], threading.Barrier(6)

        def read():
            gate.wait()
            out.append(md.layer_arrays(CELL, "buildings"))
        ts = [threading.Thread(target=read) for _ in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual((len(builds), q.call_count), (1, 1))
        self.assertTrue(all(isinstance(a, mapdata.StandIn) and not hit for a, hit in out))
        seen = len(f.seen)
        for _ in range(3):
            before = revisit.faults()
            arrays, hit = md.layer_arrays(CELL, "buildings")
            self.assertIsInstance(arrays, mapdata.StandIn)
            self.assertFalse(hit)
            self.assertGreater(revisit.faults(), before, "short every time it is served")
            for v in arrays.values():                   # (a caller changing its copy never changes the kept one)
                if v.flags.writeable and v.size:
                    v.fill(0) if v.dtype.kind in "biuf" else None
        self.assertEqual((len(builds), q.call_count, len(f.seen)), (1, 1, seen), "the tiles not asked again")
        self.assertEqual(md.cell_stats()["stand_in_hits"], 8)
        ref = mapdata.digest_arrays({k: v for k, v in out[0][0].items() if k != "provenance"})
        self.assertEqual(mapdata.digest_arrays({k: v for k, v in md.layer_arrays(CELL, "buildings")[0].items()
                                                if k != "provenance"}), ref)
        # decoded from it (memory dropped: decoded again from the kept arrays): marked a stand-in, from when the
        # fallback ended, the build that takes it not kept
        with md._mem_lock:
            md._mem.clear()
            md._mem_bytes = 0
        with revisit.scope() as b:
            lay = md.cell(CELL, ("buildings",)).layers["buildings"]
        self.assertFalse(b.complete)
        self.assertLessEqual(lay.__dict__["_bnge_fallback"], md._stand_ins[md.path(CELL, "buildings")][0])
        self.assertEqual(len(builds), 1)
        self.assertFalse(os.path.exists(md.path(CELL, "buildings")), "never kept under the tiles' key")
        # the fallback failing too (no parquet cell offline): the error kept the same way, a fault each time
        other = mapcells.CellKey(*EAST)
        q.side_effect = netfetch.Offline("offline: parquet", "u", "h")
        for _ in range(3):
            before = revisit.faults()
            with self.assertRaises(netfetch.Offline):
                md.layer_arrays(other, "buildings")
            self.assertGreater(revisit.faults(), before)
        self.assertEqual(builds.count((str(other), "buildings")), 1)
        with self.assertRaises(netfetch.Offline) as raised:
            md.cell(other, ("buildings",))
        kept = md._stand_ins[md.path(other, "buildings")][2]
        self.assertIsNot(raised.exception, kept)
        self.assertEqual((str(kept), kept.url, kept.host), ("offline: parquet", "u", "h"))
        # (no traceback kept: it held the last reader's frames, and through them its whole stack's locals)
        self.assertEqual((kept.__traceback__, kept.__context__, kept.__cause__), (None, None, None))
        self.assertEqual(builds.count((str(other), "buildings")), 1)
        # a kind that never falls back is not served the fallback's outcome (its own answer, the tiles' refusal)
        with self.assertRaises(mapdata.DEFERRED):
            md.layer_arrays(other, "buildings", kind="prefetch")
        # the tiles back, their file written by another process: read at once, never the kept fallback again
        f.down.clear()
        q.side_effect = None
        self.assertIsInstance(md.layer_arrays(CELL, "buildings")[0], mapdata.StandIn, "STAND_IN_S not past yet")
        md2 = self.md(f)
        clean, hit = md2.layer_arrays(CELL, "buildings")
        self.assertNotIsInstance(clean, mapdata.StandIn)
        got, hit = md.layer_arrays(CELL, "buildings")
        self.assertNotIsInstance(got, mapdata.StandIn)
        self.assertTrue(hit)
        # STAND_IN_S past (>=: at once when 0): the tiles asked again, their layer replaces the kept error
        self.assertIn(md.path(other, "buildings"), md._stand_ins)
        with mock.patch.object(mapdata, "STAND_IN_S", 0.0):
            got, hit = md.layer_arrays(other, "buildings")
        self.assertNotIsInstance(got, mapdata.StandIn)
        self.assertFalse(hit)
        self.assertTrue(os.path.exists(md.path(other, "buildings")))
        self.assertNotIn(md.path(other, "buildings"), md._stand_ins)
        lay = md.cell(other, ("buildings",)).layers["buildings"]
        self.assertIsNone(lay.__dict__.get("_bnge_fallback"))

    def test_only_lasting_fallback_errors_are_kept_and_never_for_a_more_urgent_read(self):
        """The fallback's passing refusals (the limiter, a rate limit, a circuit open, a timeout: DEFERRED and the other
        fetch errors) and errors of no fetch at all are never kept: the next read asks the sources again. A lasting one
        (offline, not found) is kept for reads as urgent as the one that had it or less; a more urgent read tries the
        sources itself, and its own answer is then kept for both (Gemini review of a82c9ae8e)."""
        import overture
        self.enterContext(mock.patch.object(mapdata, "MAP_SOURCE", "pmtiles"))
        md = self.md(FakeFetcher({}))
        md.fetcher.down.update(pmtiles.HOSTS)
        builds = []
        real = mapdata.MapData._build

        def counted(self_, key, layer, kind):
            builds.append(kind)
            return real(self_, key, layer, kind)
        self.enterContext(mock.patch.object(mapdata.MapData, "_build", counted))
        q = self.enterContext(mock.patch.object(md.overture, "query", return_value=(overture.empty("buildings"), {})))
        passing = [netfetch.Deferred("busy, demand dropped", "u", "h"),
                   netfetch.RateLimited("rate limited for 3 s", "u", "h", retry_after=3.0),
                   netfetch.HostUnavailable("h unavailable for 9 s (circuit open)", "u", "h"),
                   netfetch.FetchError("timed out", "u", "h"), ValueError("bad row group")]
        for i, err in enumerate(passing):
            key = mapcells.CellKey(14, CELL.x, CELL.y + 10 + i)
            q.side_effect = err
            n = len(builds)
            for _ in range(2):
                with self.assertRaises(type(err)):
                    md.layer_arrays(key, "buildings")
            self.assertEqual(len(builds) - n, 2, f"{type(err).__name__} asked again, not kept")
            self.assertNotIn(md.path(key, "buildings"), md._stand_ins)
        # a lasting one, had by a demand read: kept for demand reads, not for an urgent one
        key = mapcells.CellKey(14, CELL.x, CELL.y + 20)
        q.side_effect = netfetch.Offline("offline: parquet", "u", "h")
        n = len(builds)
        for _ in range(2):
            with self.assertRaises(netfetch.Offline):
                md.layer_arrays(key, "buildings", kind="demand")
        self.assertEqual(builds[n:], ["demand"])
        with self.assertRaises(netfetch.Offline):
            md.layer_arrays(key, "buildings", kind="urgent")
        self.assertEqual(builds[n:], ["demand", "urgent"], "the urgent read tried the sources itself")
        for kind in ("urgent", "demand"):          # (the urgent read's own answer: kept for both)
            with self.assertRaises(netfetch.Offline):
                md.layer_arrays(key, "buildings", kind=kind)
        self.assertEqual(builds[n:], ["demand", "urgent"])
        # not found: kept too
        key = mapcells.CellKey(14, CELL.x, CELL.y + 21)
        q.side_effect = netfetch.NotFound("404", "u", "h", status=404)
        for _ in range(2):
            with self.assertRaises(netfetch.NotFound):
                md.layer_arrays(key, "buildings")
        self.assertEqual(builds.count("demand"), len(passing) * 2 + 2)

    def test_bare_error_copies(self):
        """_bare_error: the class, message, args and attributes, OSError's filename / filename2 (outside __dict__),
        no traceback; None for an exception it cannot make alike (its __new__ refuses the args), which is then not
        kept: the read raises its own error, never a TypeError of the copy (Gemini review of a82c9ae8e)."""
        e = FileNotFoundError(2, "No such file or directory", "/data/x.parquet")
        c = mapdata._bare_error(e)
        self.assertEqual((type(c), str(c), c.errno, c.strerror, c.filename), (type(e), str(e), 2, e.strerror,
                                                                                "/data/x.parquet"))
        e2 = OSError(18, "Invalid cross-device link", "/a", None, "/b")
        c2 = mapdata._bare_error(e2)
        self.assertEqual((type(c2), str(c2), c2.filename, c2.filename2), (type(e2), str(e2), "/a", "/b"))
        try:
            raise netfetch.Offline("offline: u", "u", "h")
        except netfetch.Offline as raised:
            c3 = mapdata._bare_error(raised)
        self.assertEqual((type(c3), str(c3), c3.url, c3.host, c3.__traceback__), (netfetch.Offline, "offline: u", "u",
                                                                                   "h", None))

        class Odd(netfetch.NotFound):
            def __new__(cls, code, where):
                return super().__new__(cls)

            def __init__(self, code, where):
                super().__init__(f"{code} at {where}", where, "h")
        self.assertIsNone(mapdata._bare_error(Odd(404, "u")))
        self.enterContext(mock.patch.object(mapdata, "MAP_SOURCE", "pmtiles"))
        md = self.md(FakeFetcher({}))
        md.fetcher.down.update(pmtiles.HOSTS)

        def odd(*a, **k):
            raise Odd(404, "u")
        self.enterContext(mock.patch.object(md.overture, "query", side_effect=odd))
        for _ in range(2):
            with self.assertRaises(Odd):
                md.layer_arrays(CELL, "buildings")
        self.assertNotIn(md.path(CELL, "buildings"), md._stand_ins)

    def test_kept_fallbacks_are_bounded(self):
        """The kept fallbacks: at most STAND_IN_N layers and STAND_IN_MB of arrays in memory (the mirror's mapped
        views not counted), the least recently used out; one larger than STAND_IN_MB alone not kept; dropped by
        clear_memory."""
        md = self.md(FakeFetcher({}))
        big = mapdata.StandIn(a=np.zeros(300_000))      # 2.4 MB in memory
        mapped = np.zeros(10**6)
        mapped.flags.writeable = False
        with mock.patch.object(mapdata, "STAND_IN_N", 3), mock.patch.object(mapdata, "STAND_IN_MB", 5):
            for i in range(4):
                self.assertIsNotNone(md._stand_in_put(f"p{i}", None, ValueError(i)))
            self.assertEqual(list(md._stand_ins), ["p1", "p2", "p3"])
            with self.assertRaises(ValueError):
                md._stand_in_get("p1", "demand")        # (used: the last to go)
            self.assertIsNotNone(md._stand_in_put("m", mapdata.StandIn(a=mapped), None))
            self.assertEqual(list(md._stand_ins), ["p3", "p1", "m"])
            self.assertEqual(md._stand_ins_bytes, 0, "mapped views: shared pages")
            md._stand_in_put("b1", big, None)
            md._stand_in_put("b2", big, None)
            self.assertEqual(list(md._stand_ins), ["m", "b1", "b2"])
            md._stand_in_put("b3", big, None)
            self.assertEqual(list(md._stand_ins), ["b2", "b3"], "past STAND_IN_MB: the least recently used out")
            self.assertEqual(md._stand_ins_bytes, 2 * 2_400_000)
            self.assertIsNone(md._stand_in_put("huge", mapdata.StandIn(a=np.zeros(10**6)), None))
            self.assertNotIn("huge", md._stand_ins)
        md.clear_memory()
        self.assertEqual((len(md._stand_ins), md._stand_ins_bytes), (0, 0))

    def test_parquet_source_keeps_the_old_keys(self):
        with mock.patch.object(mapdata, "MAP_SOURCE", "parquet"):
            md = self.md(FakeFetcher({}))
        self.assertNotIn("mapsrc", md.versions())
        self.assertNotIn("overture-pmt", md.path(CELL, "roads"))


if __name__ == "__main__":
    unittest.main()
