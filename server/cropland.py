"""France's vineyards, olive groves and orchards the map lacks: IGN's Registre Parcellaire Graphique (Etalab Licence
Ouverte 2.0), the crop each farmer declared for each field (PR #1424, Madderose).

The parcels of a z14 map cell flow as France's measured buildings do (bdtopo.Source: the same WFS, lane, background
download, disk and memory cache); only the parcels of CROPS are asked for (17 kB gzipped for a cell with 112 vineyards by Tavel).
layer() makes them a land_use layer with the map's own classes, without the parcels the map has already, so the rows
are vegetation.py's own (vineyard_items, orchard_items) and French fields look like every other.

The register is published once a year: EDITION names one, in the request and in the cache's folder, so two years never
meet at a seam. Raising it is a new vegetation.VERSION.

Off: BNE_RPG=off. Outside France nothing is asked and nothing changes.
"""
import os

import numpy as np

import bdtopo

ON = os.environ.get("BNE_RPG", "on") != "off"
EDITION = 2024
VERSION = 1                     # the records' layout on disk and which CROPS were asked for
# the register's crop codes (its table codes_cultures): the map's class and whether olives stand there. Truffle groves
# (TRU) are oaks, not olives; VRG is "verger", an orchard
VINE, ORCHARD, OLIVE = 1, 2, 3
CROPS = {"VRC": VINE, "VRN": VINE, "VRT": VINE, "VRG": ORCHARD, "OLI": OLIVE}
CLASSES = {VINE: "vineyard", ORCHARD: "orchard", OLIVE: "orchard"}
FIELDS_NPZ = ("crop", "id", "ring_off", "coord_off", "lonlat")


def parse(features):
    """The arrays of parcel GeoJSON features (CRS:84), one row per polygon: its crop (VINE ..), id, rings (ring_off:
    the outer one first, then its holes; coord_off) and coordinates. Pure."""
    import mapgeom
    crop, ids, ring_off, coord_off, coords = [], [], [0], [0], []
    for f in features or ():
        g = f.get("geometry") if isinstance(f, dict) else None
        cs = g.get("coordinates") if isinstance(g, dict) else None
        p = f.get("properties") or {} if isinstance(f, dict) else {}
        c = CROPS.get(str(p.get("code_cultu") or "").upper())
        if c is None or not isinstance(cs, list):
            continue
        polys = [cs] if g.get("type") == "Polygon" else cs if g.get("type") == "MultiPolygon" else ()
        for k, poly in enumerate(polys):
            rings = []
            for ring in poly:
                try:
                    a = np.asarray([(float(q[0]), float(q[1])) for q in ring], np.float64)
                except (TypeError, ValueError, IndexError):
                    a = np.zeros((0, 2))
                if len(a) >= 4 and np.isfinite(a).all():
                    rings.append(a)
                elif not rings:         # (no outer ring: no parcel)
                    break
            if not rings:
                continue
            crop.append(c)
            ids.append(f"~rpg:{p.get('id_parcel')}" + (f":{k}" if k else ""))
            for a in rings:
                coords.append(a)
                coord_off.append(coord_off[-1] + len(a))
            ring_off.append(len(coords))
    return {"crop": np.asarray(crop, np.uint8), "id": mapgeom.text_column(ids) if ids else np.zeros(0, "<U1"),
            "ring_off": np.asarray(ring_off, np.int64), "coord_off": np.asarray(coord_off, np.int64),
            "lonlat": np.ascontiguousarray(np.concatenate(coords)) if coords else np.zeros((0, 2), np.float64)}


class Records:
    """A cell's parcels (FIELDS_NPZ arrays)."""

    def __init__(self, arrays):
        for f in FIELDS_NPZ:
            setattr(self, f, np.asarray(arrays[f]))
        self.n = len(self.crop)


EMPTY = Records(parse(()))


class Source(bdtopo.Source):
    NAME, FOLDER, FIELDS_NPZ, EMPTY = "rpg", ("rpg", f"{EDITION}-v{VERSION}"), FIELDS_NPZ, EMPTY
    TYPENAME, FIELDS, SORTBY = f"RPG.{EDITION}:parcelles_graphiques", "geom,code_cultu,id_parcel", "id_parcel"

    @staticmethod
    def on():
        return ON

    @staticmethod
    def parse(features):
        return parse(features)

    @staticmethod
    def records(arrays):
        return Records(arrays)

    def _where(self, key):
        # (the WFS takes a box or a filter, not both: the box is in the filter)
        import urllib.parse
        lon0, lat0, lon1, lat1 = key.bounds()
        codes = ",".join(f"'{c}'" for c in sorted(CROPS))
        return "&CQL_FILTER=" + urllib.parse.quote(
            f"BBOX(geom,{lon0:.6f},{lat0:.6f},{lon1:.6f},{lat1:.6f},'CRS:84') AND code_cultu IN ({codes})")


def credited_near(cache_dir, lat, lon, near_m):
    """bdtopo.credited_near for this layer's cells."""
    return bdtopo.credited_near(cache_dir, lat, lon, near_m, Source)


def layer(recs, land_use=None):
    """(a land_use mapgeom.Features of the parcels the map lacks: class vineyard or orchard, attribute "olive"), or
    None. A parcel is the map's already when a mapped vineyard's or orchard's middle lies in it or its own in one. land_use: the cell's own layer. Pure."""
    import fast
    import mapgeom
    if recs is None or recs.n == 0:
        return None
    first = recs.ring_off[:-1]
    start, end = recs.coord_off[first], recs.coord_off[first + 1]
    pick = np.concatenate([np.arange(a, b) for a, b in zip(start, end)])
    off = np.r_[0, np.cumsum(end - start)].astype(np.int64)
    pts, _area = fast._ef.bdtopo_points(off, np.ascontiguousarray(recs.lonlat[pick], np.float64))
    mapped = np.zeros(recs.n, bool)
    if land_use is not None and len(land_use) and land_use.attrs.get("class") is not None:
        from polygon import Path
        mids = []
        cls = np.asarray(land_use.attrs["class"]).astype(str)
        for i in np.flatnonzero((np.asarray(land_use.kind) == mapgeom.POLYGON) & np.isin(cls, ("vineyard", "orchard"))):
            for part in land_use.parts(int(i)):
                ring = np.ascontiguousarray(part[0], np.float64) if part else np.zeros((0, 2))
                if len(ring) < 4:
                    continue
                inside = np.asarray(Path(ring).contains_points(pts), bool)
                for hole in part[1:]:
                    if inside.any() and len(hole) >= 3:
                        inside &= ~np.asarray(Path(np.asarray(hole, np.float64)).contains_points(pts), bool)
                mapped |= inside
                mids.append(fast._ef.bdtopo_points(np.array([0, len(ring)], np.int64), ring)[0][0])
        if mids:
            mids = np.asarray(mids, np.float64)
            for i in range(recs.n):
                if not mapped[i]:
                    ring = recs.lonlat[start[i]:end[i]]
                    lo, hi = ring.min(0), ring.max(0)
                    near = mids[((mids >= lo) & (mids <= hi)).all(1)]
                    mapped[i] = len(near) and bool(np.any(Path(ring).contains_points(near)))
    keep = np.flatnonzero(~mapped)
    if not len(keep):
        return None
    keep = keep[np.argsort(recs.id[keep], kind="stable")]
    rings = [np.arange(recs.ring_off[i], recs.ring_off[i + 1]) for i in keep]
    rr = np.concatenate(rings)
    n_c = recs.coord_off[rr + 1] - recs.coord_off[rr]
    crop = recs.crop[keep]
    n = len(keep)
    return mapgeom.Features(
        layer="land_use", ids=mapgeom.text_column([str(v) for v in recs.id[keep]]),
        kind=np.full(n, mapgeom.POLYGON, np.uint8), part_off=np.arange(n + 1, dtype=np.int64),
        ring_off=np.r_[0, np.cumsum([len(r) for r in rings])].astype(np.int64),
        coord_off=np.r_[0, np.cumsum(n_c)].astype(np.int64),
        lonlat=np.concatenate([recs.lonlat[recs.coord_off[r]:recs.coord_off[r + 1]] for r in rr]),
        attrs={"class": mapgeom.text_column([CLASSES[int(c)] for c in crop]), "olive": crop == OLIVE})
