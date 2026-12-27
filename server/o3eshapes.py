"""Building shapes measured from lidar, from a building pack made by open3dEarth (experimental, off by default).

open3dEarth (github.com/TecnaGamer/open3dEarth, compiler/adapters/beamng/bne_pack.py) fits each building's roof planes
to an airborne lidar survey, checks them against points it held back, and exports the buildings it could correct as
stacked parts: a hole-free outline, a bottom, a top, and a flat roof or one sloping a measured way by a measured rise.
A map building without parts of its own that a record's point stands in, of about its area, is drawn as those parts,
as New York's setbacks are (nycmassing.py, whose join this uses). Everything else stays the map's.

    BNE_O3E_SHAPES_DIR=<folder>   the pack: manifest.json and 14/<x>/<y>.npz. Unset: off, nothing read, every key as
                                  before. Nothing is ever downloaded: no pack is published.

Positions are WGS 84 lat / lon and heights are above the building's own base (this server's ground is at sea-level
elevations, open3dEarth's at ellipsoidal heights: no absolute height is exchanged).

The manifest is read once a process; its identity (its sha256) is in the keys of the tiles near its cells
(blockworker._nyc_key), and a shard that is not the one it lists is not used. A pack changed in place: restart the
server.
"""
import io
import json
import logging
import os
import threading
import zipfile
import zlib

import numpy as np

import nycmassing
import nycshards

log = logging.getLogger("earthd.o3eshapes")

KIND, FORMAT = "o3e-bne-shapes@1", 1
ZOOM = 14                       # the shards' cells (mapcells.ZOOM)
PAD_M = nycmassing.PAD_M        # a tile reads the records this far round it
DEG = 1e-7                      # degrees a coordinate step
MAX_SHARD_BYTES = 32 << 20      # a shard larger than this (packed or unpacked) is not read
SHARD_KEYS = ("pt", "area", "nparts", "bot", "top", "rise", "dir", "pnv", "xy")
# Roofs the map gives that a flat or sloped plane is no better than: the map's is kept
KEEP_ROOFS = ("dome", "onion", "cone", "round", "spherical", "pyramidal")


def local_dir():
    return os.environ.get("BNE_O3E_SHAPES_DIR") or None


def decode(body):
    """The arrays of a shard's bytes: pt (B, 2) lat, lon in degrees, area (B,) m2, first (B + 1,) its parts' range, bot,
    top, rise (P,) m, dir (P,) compass degrees its slope faces, vfirst (P + 1,) each part's corners' range in ll (V, 2)
    lat, lon (open rings). {} for an unreadable or malformed shard."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_SHARD_BYTES:
                raise ValueError("too large")
        with np.load(io.BytesIO(body), allow_pickle=False) as z:
            a = {k: z[k] for k in SHARD_KEYS}
        if any(v.dtype.kind not in ("f" if k == "area" else "iu") for k, v in a.items()):
            raise ValueError("array types")
        B, P, V = len(a["pt"]), len(a["top"]), len(a["xy"])
        nparts, pnv = a["nparts"].astype(np.int64), a["pnv"].astype(np.int64)
        if (a["pt"].shape != (B, 2) or a["xy"].shape != (V, 2) or a["area"].shape != (B,) or nparts.shape != (B,)
                or any(a[k].shape != (P,) for k in ("bot", "top", "rise", "dir", "pnv"))
                or int(nparts.sum()) != P or int(pnv.sum()) != V or (P and pnv.min() < 3)):
            raise ValueError("array sizes")
        bot, top, rise = (a[k].astype(np.float64) / 100.0 for k in ("bot", "top", "rise"))
        if not (np.isfinite(a["area"]).all() and (a["area"] > 0).all() and (bot >= 0).all() and (top > bot).all()
                and (rise >= 0).all() and (rise <= top - bot).all() and (top < 1000.0).all()):
            raise ValueError("heights")
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile, zlib.error) as e:
        log.warning("building pack: shard unreadable: %s", e)
        return {}
    pt = a["pt"].astype(np.int64)
    owner = np.repeat(np.repeat(np.arange(B), nparts), pnv)
    return {"pt": pt * DEG, "area": a["area"].astype(np.float64), "first": np.concatenate([[0], np.cumsum(nparts)]),
            "bot": bot, "top": top, "rise": rise, "dir": a["dir"].astype(np.float64) / 100.0,
            "vfirst": np.concatenate([[0], np.cumsum(pnv)]), "ll": (pt[owner] + a["xy"].astype(np.int64)) * DEG}


class Pack(nycshards.Shards):
    """A pack folder (nycshards.Shards' local folder; without a readable manifest of this format: no pack)."""

    NAME = "o3eshapes"

    def __init__(self, folder):
        super().__init__(None, local=folder)

    @staticmethod
    def _decode(body):
        return decode(body)

    def _read_pin(self):
        path = os.path.join(self.local, "manifest.json")
        try:
            with open(path, "rb") as fh:
                body = fh.read()
            j = json.loads(body)
            if j.get("kind") != KIND or j.get("format") != FORMAT:
                raise ValueError(f"not a {KIND} manifest")
            got = self._parse(body, local=True)
            if got is None or not all(isinstance(c, dict) and isinstance(c.get("sha256"), str)
                                      for c in got["cells"].values()):
                raise ValueError("bad cells")
            keys = [_cell(k) for k in got["cells"]]
        except (OSError, ValueError, AttributeError) as e:
            log.warning("building pack %s not used: %s", path, e)
            return None, None
        got["keys"] = frozenset(keys)
        log.info("building pack: %d cells, %s; credit: %s", len(keys), got["id"], str(j.get("credit"))[:300])
        return got, 0.0

    def body(self, key):
        b = super().body(key)
        got = self.current()
        if not b or got is None:
            # (a listed shard that is not there: not had, not "none there")
            return None if got is not None and key in got["keys"] else b
        if len(b) > MAX_SHARD_BYTES or not nycshards.matches(got["cells"][str(key)], b):
            log.warning("building pack: shard %s is not the one its manifest lists", key)
            return None
        return b

    def cells_near(self, lat0, lon0, lat1, lon1):
        """The pack's cells over a lat / lon box, in order."""
        import mapcells
        got = self.frozen()
        if got is None:
            return []
        return [k for k in mapcells.cells_for_bbox(lat0, lon0, lat1, lon1, z=ZOOM) if k in got["keys"]]


def _cell(text):
    """The cell a manifest names "z/x/y" (written exactly so: it is a path in the folder)."""
    import mapcells
    key = mapcells.parse(text)
    if key.z != ZOOM or str(key) != text:
        raise ValueError(f"bad cell {text!r}")
    return key


_PACKS = {}
_LOCK = threading.Lock()


def pack():
    """This process's pack, or None (off)."""
    d = local_dir()
    if d is None:
        return None
    with _LOCK:
        got = _PACKS.get(d)
        if got is None:
            got = _PACKS[d] = Pack(d)
        return got


def _box(frame, box, pad):
    x0, y0, x1, y1 = (float(v) for v in tuple(box)[:4])
    la, lo, _ = frame.enu_to_geodetic(np.array([x0 - pad, x1 + pad, x0 - pad, x1 + pad], np.float64),
                                      np.array([y0 - pad, y0 - pad, y1 + pad, y1 + pad], np.float64), 0.0)
    return float(np.min(la)), float(np.min(lo)), float(np.max(la)), float(np.max(lo))


def key_part(frame, box):
    """What the key of a tile over ENU box in frame names of the pack: its identity where the tile reads one of its
    cells, else None (off, or none here: the key as before)."""
    p = pack()
    return p.identity() if p is not None and p.cells_near(*_box(frame, box, PAD_M)) else None


def records(frame, x0, y0, x1, y1):
    """The records of a tile's cells, or None (off, none here; a shard not had faults the tile)."""
    p = pack()
    keys = p.cells_near(*_box(frame, (x0, y0, x1, y1), PAD_M)) if p is not None else []
    if not keys:
        return None
    got = [p.decoded(k) for k in keys]
    if any(s is None for s in got):
        import revisit
        revisit.fault()                 # (built again later)
    got = [s for s in got if s]
    return Records(frame, got, (x0 - PAD_M, y0 - PAD_M, x1 + PAD_M, y1 + PAD_M)) if got else None


class Records(nycmassing.Records):
    """A tile's records in its anchor frame (the join and parts() are nycmassing.Records')."""

    def __init__(self, frame, shards, box):
        x0, y0, x1, y1 = box
        pts, areas, parts = [], [], []
        for s in shards:
            e, n, _ = frame.geodetic_to_enu(s["pt"][:, 0], s["pt"][:, 1], 0.0)
            keep = np.flatnonzero((e >= x0) & (e <= x1) & (n >= y0) & (n <= y1))
            if not len(keep):
                continue
            ve, vn, _ = frame.geodetic_to_enu(s["ll"][:, 0], s["ll"][:, 1], 0.0)
            xy = np.stack([ve, vn], 1)
            for b in keep.tolist():
                bp = []
                for p in range(int(s["first"][b]), int(s["first"][b + 1])):
                    ring = xy[s["vfirst"][p]:s["vfirst"][p + 1]]
                    bot, top, rise = float(s["bot"][p]), float(s["top"][p]), float(s["rise"][p])
                    at = {"roof_shape": "skillion", "roof_height": rise, "roof_direction": float(s["dir"][p]),
                          "_measured_roof": True} if rise > 0 else {"roof_shape": "flat"}
                    bp.append((np.vstack([ring, ring[:1]]), (top - bot, bot), at))
                pts.append((float(e[b]), float(n[b])))
                areas.append(float(s["area"][b]))
                parts.append(bp)
        self.pt = np.ascontiguousarray(np.array(pts, np.float64).reshape(-1, 2))
        self.area = np.ascontiguousarray(np.array(areas, np.float64))
        self._parts = parts
        self.claimed = {}

    def top(self, j):
        """The highest point of record j, m above the building's base."""
        return max(p[1][0] + p[1][1] for p in self._parts[j])


def takes(a, i):
    """May map building row i (attrs a) take a record's parts: on the ground, no mapped dome, cone or the like."""
    mh = a["min_height"][i] if a.get("min_height") is not None else None
    if mh is not None and np.isfinite(mh) and mh > nycmassing.GROUND_M:
        return False
    rs = a["roof_shape"][i] if a.get("roof_shape") is not None else None
    return str(rs).strip().lower() not in KEEP_ROOFS
