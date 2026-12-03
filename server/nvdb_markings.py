"""Optional NVDB type 99 input. Matching and marking geometry live in earthfast."""
from functools import lru_cache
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


ON = os.environ.get("BNE_NVDB_MARKINGS", "off").lower() in ("on", "1", "true")
NATIVE = 682
TTL_S = 14 * 86400
API = "https://nvdbapiles.atlas.vegvesen.no/vegobjekter/api/v4/vegobjekter/99"
HEADERS = {"X-Client": "BeamNG.Earth", "Accept": "application/json"}
MAX_PAGES = 24
MAX_PAGE_BYTES = 3 * 1024 * 1024
log = logging.getLogger("earthd.nvdb_markings")


def enabled(country):
    return ON and country == "NO"


def cache_parts(country):
    return ("nvdb99-v1", int(time.time() // TTL_S)) if enabled(country) else ()


@lru_cache(maxsize=32)
def _read_pages(path, stamp):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_PAGES or any(item.file_size > MAX_PAGE_BYTES for item in entries):
            raise ValueError("Oversized NVDB marking cache")
        return tuple(archive.read(item) for item in entries)


def _fetch_pages(key, net):
    parameters = {
        "kartutsnitt": ",".join(f"{value:.7f}" for value in key.bounds()),
        "srid": 4326, "inkluder": "egenskaper,lokasjon,geometri", "antall": 500,
    }
    pages, seen = [], set()
    for _ in range(MAX_PAGES):
        body = net.get(API + "?" + urlencode(parameters), headers=HEADERS, lane="markings",
                       max_bytes=MAX_PAGE_BYTES).body
        pages.append(body)
        cursor = fast._ef.nvdb99_next(body)
        if cursor is None:
            return tuple(pages)
        if cursor in seen:
            raise ValueError("Repeated NVDB marking cursor")
        seen.add(cursor)
        parameters["start"] = cursor
    raise ValueError("Too many NVDB marking pages")


def _cell(key, md):
    path = Path(md.cache_dir) / "nvdb_markings" / "v1" / f"{key.z}_{key.x}_{key.y}.zip"
    fallback = ()
    try:
        modified = path.stat()
        fallback = _read_pages(path, modified.st_mtime_ns)
        if time.time() - modified.st_mtime < TTL_S:
            return fallback
    except (OSError, ValueError, zipfile.BadZipFile):
        pass
    try:
        pages = _fetch_pages(key, md.fetcher)
    except (OSError, ValueError) as exc:
        if not fallback:
            revisit.fault(here=True)
        log.debug("NVDB markings %s: %s", key, exc)
        return fallback
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with staging.staged_write(str(path)) as tmp:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for i, page in enumerate(pages):
                    archive.writestr(f"{i}.json", page)
    except OSError as exc:
        log.debug("NVDB marking cache %s: %s", key, exc)
    return pages


@lru_cache(maxsize=8)
def _index(pages):
    return fast._ef.nvdb99_index(pages)


class Source:
    """One tile build's inputs. Reuse fetched cells across its road pieces."""

    def __init__(self, md):
        fast.require(NATIVE, "NVDB type 99 markings")
        self.md = md
        self.cells = {}

    def lines(self, frame, points, width, left_inset, right_inset):
        if len(points) < 2:
            return ()
        lat, lon, _ = frame.enu_to_geodetic(points[:, 0], points[:, 1], 0.0)
        if any(code != "NO" for code in countrybounds.bundled().codes_at(list(zip(lat, lon)))):
            return ()
        try:
            keys = mapcells.cells_for_points(lat, lon, pad_lat=.00004, pad_lon=.00014, max_cells=8)
        except mapcells.CellBudgetExceeded:
            return ()
        for key in keys:
            if key not in self.cells:
                self.cells[key] = _cell(key, self.md)
        pages = tuple(body for key in keys for body in self.cells[key])
        if not pages:
            return ()
        return fast._ef.nvdb99_match(_index(pages), np.asarray(points, np.float64),
                                    np.c_[lon, lat], np.atleast_1d(np.asarray(width, np.float64)),
                                    left_inset, right_inset)


def overlay(items, measured):
    """Adapt emitted Rust lines to the renderer's usual paint descriptions."""
    sides = {line[0] for line in measured}
    if not sides:
        return items
    kept = [item for item in items if not (
        item[0].get("kind") == "centre" and 0 in sides or
        item[0].get("kind") == "edge" and item[0].get("side") in sides
    )]
    for side, width, dash, gap, phase, points in measured:
        look = {"m": "line_white" if side else "line_yellow",
                "kind": "edge" if side else "centre", "p": 6, "tl": max(1.0, dash)}
        if side:
            look["side"] = side
        if dash:
            look.update(dash=(dash, gap), _source=points, _phase0=phase)
        kept.append((look, width, points))
    return kept
