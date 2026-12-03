"""Fetch Norwegian paved-width surveys. The native index matches them to the road layer."""
from functools import lru_cache
from itertools import islice
import logging
import os
from pathlib import Path
import time
from urllib.parse import urlencode
import zipfile

import numpy as np

import countrybounds
import fast
import mapcells
import revisit
import staging


ON = os.environ.get("BNE_NVDB_WIDTHS", "off").lower() in {"on", "1", "true", "yes"}
VERSION = "nvdb-widths-v1"
NATIVE = 683
API = "https://nvdbapiles.atlas.vegvesen.no/vegobjekter/api/v4/vegobjekter/"
HEADERS = {"X-Client": "BeamNG.Earth", "Accept": "application/json"}
WIDTH_TYPES = (838, 583)
TUNNEL_TYPES = (67, 69, 581)
MAX_PAGES = 12
MAX_BYTES = 4 * 1024 * 1024
TTL_S = 14 * 86400
EPOCH = int(time.time() // TTL_S)
log = logging.getLogger("earthd.nvdb_widths")


def identity():
    return VERSION, EPOCH, countrybounds.signature()


def fetch_pages(fetcher, kind, bounds, decode):
    """Yield validated API pages, advancing only on the opaque same-endpoint cursor."""
    params = {"kartutsnitt": ",".join(f"{v:.7f}" for v in bounds), "srid": 4326,
              "inkluder": "egenskaper,geometri,lokasjon", "antall": 250}
    seen = set()
    for _ in range(MAX_PAGES):
        url = API + str(kind) + "?" + urlencode(params)
        body = fetcher.get(url, headers=HEADERS, lane="nvdb-geometry", max_bytes=MAX_BYTES).body
        cursor = decode(body)
        yield body
        if cursor is None:
            return
        if cursor in seen:
            raise ValueError("repeated NVDB pagination cursor")
        seen.add(cursor)
        params["start"] = cursor
    raise ValueError("NVDB request exceeded the cell page budget")


def write_pages(path, pages):
    path.parent.mkdir(parents=True, exist_ok=True)
    with staging.staged_write(str(path)) as tmp:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for i, body in enumerate(pages):
                archive.writestr(zipfile.ZipInfo(f"{i}.json"), body, compress_type=zipfile.ZIP_DEFLATED)


def _read_pages(path):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if not entries or len(entries) > MAX_PAGES or any(row.file_size > MAX_BYTES for row in entries):
            raise ValueError("invalid NVDB width cache")
        return tuple(archive.read(row) for row in entries)


class Source:
    def __init__(self, md):
        self.cache = Path(md.cache_dir)
        self.fetcher = md.fetcher
        self.index = lru_cache(maxsize=48)(self._index)

    def _index(self, key):
        fast.require(NATIVE, "NVDB paved road widths")
        lat, lon = key.center()
        west, south, east, north = key.bounds()
        bounds = west - .0004, south - .00012, east + .0004, north + .00012
        index = fast._ef.NvdbWidthIndex(lon, lat)
        root = self.cache / "nvdb_widths" / VERSION
        for kind in WIDTH_TYPES:
            path = root / f"{key.z}_{key.x}_{key.y}_{kind}.zip"
            historical = kind == 583

            def decode(body):
                return index.add_page(body, historical)

            pages = ()
            try:
                if int(path.stat().st_mtime // TTL_S) >= EPOCH:
                    pages = _read_pages(path)
            except (OSError, ValueError, zipfile.BadZipFile):
                pass
            if pages:
                for page in pages:
                    decode(page)
                continue
            pages = tuple(fetch_pages(self.fetcher, kind, bounds, decode))
            try:
                write_pages(path, pages)
            except OSError as exc:
                log.debug("NVDB width cache %s: %s", path, exc)
        return index

    def widths(self, key, lines):
        try:
            return self.index(key).widths(lines)
        except (OSError, ValueError) as exc:
            log.debug("NVDB widths %s: %s", key, exc)
            revisit.fault(here=True)
            return [None] * len(lines)


def adjust_specs(feats, specs):
    if not ON or not len(feats) or not (source := getattr(feats, "_nvdb_width_source", None)):
        return specs
    ll = feats.lonlat
    if not ((ll[:, 1] >= 57) & (ll[:, 1] <= 72) & (ll[:, 0] >= 3) & (ll[:, 0] <= 33)).any():
        return specs

    import roads
    entries = []
    for i, spec in enumerate(specs):
        if (spec is None or spec.kind not in roads.BUILT or spec.street or spec.link or spec.oneway
                or spec.median or spec.cls in roads.MEASURE_SKIP or roads.is_ring(feats, i)):
            continue
        if roads.mapped_rule_width(feats, i) is not None or roads.mapped_osm_width(feats, i, *roads.OSM_WIDTH_M) is not None:
            continue
        # Only an unbroken line can share a width with its above-ground approaches.
        p, q = feats.part_off[i : i + 2]
        a, b = feats.ring_off[[p, q]]
        if q - p != 1 or b - a != 1:
            continue
        points = ll[feats.coord_off[a] : feats.coord_off[b]]
        if len(points) >= 2:
            entries.append((i, points))
    if not entries:
        return specs

    latlon = np.concatenate([points[:, ::-1] for _, points in entries])
    border = countrybounds.bundled()
    if isinstance(border, countrybounds.Absent):
        revisit.fault(here=True)
        return specs
    countries = iter(border.codes_at(latlon))
    entries = [(i, points) for i, points in entries
               if set(islice(countries, len(points))) == {"NO"}]
    if not entries:
        return specs

    key = mapcells.CellKey(*(int(v) for v in feats._bnge_cell[0].split("/")))
    out = list(specs)
    for (i, _), width in zip(entries, source.widths(key, [points.tolist() for _, points in entries])):
        if width is not None and width >= 2.4 * (out[i].lanes or 1):
            out[i] = out[i]._replace(width=width)
    return out
