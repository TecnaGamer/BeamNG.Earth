"""Mapillary traffic signs for the area being streamed. The access token stays on this computer."""
from datetime import datetime, timezone
from functools import lru_cache
from mapillaryinputs import build_inputs, state, token
import getpass
from itertools import islice
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.parse import urlencode

DATA = Path(__file__).with_name("data") / "pl_signs"
log = logging.getLogger("earthd.plmapillary")
_locks = [threading.Lock() for _ in range(31)]
_retry_after = 0.
TILE_MAX_REQUESTS = 12
TILE_MAX_ROWS = 8_000
TILE_MAX_SECONDS = 8.
CELL_SOURCE = "pl-mapillary-v2"  # v1 rows had no observation date or image count.
MAX_CELL_BYTES = 8 << 20
MAX_LABEL_BYTES = 1 << 20
MIN_IMAGES = 3
MAX_YEARS = 2


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def configure(user_dir=None):
    if not user_dir:
        raise SystemExit("Nie znaleziono profilu gry. Zapisz token w ustawieniach BeamNG.Earth w grze.")
    value = getpass.getpass("Wklej token dostepu Mapillary i nacisnij Enter: ").strip()
    if not re.fullmatch(r"[!-~]{1,4096}", value):
        raise SystemExit("Nie zapisano tokenu. Potrzebny jest token dostepu klienta Mapillary.")
    profile = {"token": value, "enabled": False}
    atomic_write(Path(user_dir) / "settings" / "beamngearth-mapillary.json", json.dumps(profile).encode())
    print("Token zapisany. Aby pobierac dane, wlacz pobieranie w ustawieniach gry i zrestartuj serwer swiata.")


@lru_cache(maxsize=1)
def classes():
    return json.loads((DATA / "mapillary-classes.json").read_bytes())


def mapillary_code(value):
    # Keep the complete class, including the pictogram group and any limit.
    return classes().get(value) if isinstance(value, str) else None


@lru_cache(maxsize=1)
def _designs():
    return frozenset(json.loads((DATA / "commons.json").read_bytes()))


def _reviewed_labels():
    """Local labels for individual detections, never positions or new observations."""
    user = os.environ.get("BNGE_USER_DIR")
    if not user:
        return {}
    path = Path(user) / "settings" / "beamngearth-mapillary-signs.json"
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_LABEL_BYTES + 1)
        if len(raw) > MAX_LABEL_BYTES:
            raise ValueError
        labels = json.loads(raw)
        if not isinstance(labels, dict):
            raise ValueError
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        log.warning("Ignoring unreadable or oversized local Mapillary sign labels")
        return {}
    result = {}
    for ident, label in labels.items():
        if not isinstance(label, dict) or not re.fullmatch(r"[1-9][0-9]{0,19}", ident):
            continue
        value = label.get("object_value")
        sign = label.get("traffic_sign")
        if (isinstance(value, str) and value and isinstance(sign, str)
                and sign.startswith("PL:") and sign[3:] in _designs()):
            result[ident, value] = sign[3:]
    return result


def read_pages(bounds, read, depth=0, *, sample_size=None):
    args = {"bbox": ",".join(f"{v:.8f}" for v in bounds),
            "fields": "id,geometry,object_type,object_value,last_seen_at,images",
            "object_values": "regulatory--*,warning--*,information--*,complementary--*", "limit": sample_size or 1000}
    seen = set()
    while True:
        page = read("https://graph.mapillary.com/map_features?" + urlencode(args))
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise ValueError("Invalid Mapillary response")
        for f in islice(page["data"], sample_size):
            if isinstance(f, dict) and f.get("object_type") in ("trafficsign", "traffic_sign"):
                yield f
        if sample_size is not None:
            return
        paging = page.get("paging") or {}
        if not isinstance(paging, dict):
            raise ValueError("Invalid Mapillary paging")
        if not paging.get("next"):
            if not seen and len(page["data"]) >= args["limit"]:
                if depth >= 6:
                    raise ValueError("Mapillary truncated this area")
                west, south, east, north = bounds
                midx, midy = (west + east) / 2, (south + north) / 2
                for left, right in ((west, midx), (midx, east)):
                    for bottom, top in ((south, midy), (midy, north)):
                        yield from read_pages((left, bottom, right, top), read, depth + 1)
            return
        cursors = paging.get("cursors")
        cursor = cursors.get("after") if isinstance(cursors, dict) else None
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("Invalid Mapillary page cursor")
        seen.add(cursor)
        args["after"] = cursor


def _now():
    return datetime.now(timezone.utc)


def _image_count(images):
    # Graph collections can wrap image IDs in {"data": [{"id": ...}]}.
    # The feature API exposes contributing photos, not a classifier score.
    if isinstance(images, dict):
        images = images.get("data")
    if not isinstance(images, list):
        return 0
    ids = set()
    for image in images:
        ident = image.get("id") if isinstance(image, dict) else image
        if type(ident) in (str, int) and re.fullmatch(r"[1-9][0-9]{0,19}", str(ident)):
            ids.add(str(ident))
    return len(ids)


def _recent(value, now):
    """Most recent contributing observation, in UTC. Never use the download date."""
    try:
        if isinstance(value, str):
            # Also accept Graph's compact UTC offset on Python 3.10.
            if value.endswith("Z"):
                value = value[:-1] + "+00:00"
            elif re.search(r"[+-][0-9]{4}$", value):
                value = value[:-2] + ":" + value[-2:]
            seen = datetime.fromisoformat(value)
            if seen.tzinfo is None:
                return False
        elif type(value) is int:
            seconds, millis = divmod(value, 1000)
            seen = datetime.fromtimestamp(seconds, timezone.utc).replace(microsecond=millis * 1000)
        else:
            return False
    except (ValueError, OverflowError, OSError):
        return False
    try:
        cutoff = now.replace(year=now.year - MAX_YEARS)
    except ValueError:  # 29 February
        cutoff = now.replace(year=now.year - MAX_YEARS, day=28)
    return cutoff <= seen <= now


class _BudgetExhausted(Exception):
    pass


class _FetchBudget:
    def __init__(self):
        self.deadline = time.monotonic() + TILE_MAX_SECONDS
        self.cancel = threading.Event()
        self.requests = TILE_MAX_REQUESTS
        self.rows = TILE_MAX_ROWS

    def check(self):
        if self.requests <= 0 or self.rows <= 0 or time.monotonic() >= self.deadline:
            raise _BudgetExhausted

    def take_rows(self, count):
        if count > self.rows:
            self.rows = 0
            raise _BudgetExhausted
        self.rows -= count


class _TileInputs:
    def __init__(self):
        self.cells = {}
        self.budget = None
        self.now = _now()



def snapshot(key, cache_dir, fetcher):
    import revisit
    pinned = state("signs", _TileInputs)
    cache_key = (cache_dir, key)
    if pinned is not None and cache_key in pinned.cells:
        rows, short = pinned.cells[cache_key]
        if short:
            # A prebuild or skin lookup can resolve this fallback before the content scope opens.
            revisit.fault(here=True)
        return rows
    faults = revisit.thread_faults()
    rows = fetch_cell(key, cache_dir, fetcher)
    frozen = None if rows is None else tuple(sorted(tuple(row) for row in rows))
    if pinned is not None:
        pinned.cells[cache_key] = frozen, revisit.thread_faults() != faults
    return frozen


def sign_rows(key, cache_dir, fetcher):
    """Resolve the same filtered rows for the tile key and for road placement."""
    rows = snapshot(key, cache_dir, fetcher)
    if not rows:
        return rows
    labels = state("sign-labels", _reviewed_labels)
    if labels is None:
        labels = _reviewed_labels()
    return tuple((ident, lon, lat, labels.get((ident, value), mapillary_code(value)))
                 for ident, lon, lat, value in rows)


def _saved_cell(path, now):
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_CELL_BYTES + 1)
        if len(raw) > MAX_CELL_BYTES:
            return None, []
        stored = json.loads(raw)
        rows = stored["rows"]
        if isinstance(stored["epoch"], str) and isinstance(rows, list) and len(rows) <= TILE_MAX_ROWS and all(
                isinstance(row, list) and len(row) == 6 and isinstance(row[0], str) and isinstance(row[3], str)
                and all(type(v) in (int, float) and math.isfinite(v) for v in row[1:3]) for row in rows):
            return stored["epoch"], [r[:4] for r in rows if type(r[5]) is int and r[5] >= MIN_IMAGES and _recent(r[4], now)]
    except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        pass
    return None, []


def fetch_cell(key, cache_dir, fetcher):
    global _retry_after
    import netfetch
    import revisit
    if not token():
        return []
    path = Path(cache_dir) / CELL_SOURCE / str(key.z) / str(key.x) / f"{key.y}.json"
    pinned = state("signs", _TileInputs)
    now = pinned.now if pinned is not None else _now()
    month = now.strftime("%Y-%m")
    stamp, old = _saved_cell(path, now)
    if stamp == month:
        return old
    if fetcher is None:
        return None  # disk-only probe: a worker resolves a missing or expired cell
    if fetcher.offline_flag or time.monotonic() < _retry_after:
        revisit.fault(here=True)
        return old

    budget = pinned.budget if pinned is not None else None
    if budget is None:
        budget = _FetchBudget()
        if pinned is not None:
            pinned.budget = budget

    try:
        budget.check()
        with (netfetch.request_window(budget.deadline, budget.cancel) as window,
              netfetch.request_lock(_locks[hash(key) % len(_locks)])):
            stamp, old = _saved_cell(path, now)
            if stamp == month:
                return old
            if time.monotonic() < _retry_after:
                revisit.fault(here=True)
                return old

            def read(url):
                budget.check()
                budget.requests -= 1
                result = fetcher.get(url, headers={"Authorization": "OAuth " + token()}, max_bytes=4*1024*1024)
                page = json.loads(result.body)
                window.remaining()
                if isinstance(page, dict) and isinstance(page.get("data"), list):
                    budget.take_rows(len(page["data"]))
                return page

            rows = {}
            for f in read_pages(key.bounds(), read):
                geom = f.get("geometry") or {}
                if not isinstance(geom, dict):
                    continue
                value = f.get("object_value")
                coords = geom.get("coordinates")
                if not isinstance(value, str) or not f.get("id") or geom.get("type") != "Point" or not isinstance(coords, list) or len(coords) < 2:
                    continue
                lon, lat = coords[:2]
                if not all(type(v) in (int, float) and math.isfinite(v) for v in (lon, lat)):
                    continue
                seen = f.get("last_seen_at")
                count = _image_count(f.get("images"))
                if count < MIN_IMAGES or not _recent(seen, now):
                    continue
                ident = str(f["id"])
                rows[ident] = [ident, lon, lat, value, seen, count]
            result = [rows[k] for k in sorted(rows)]
            # Concurrent workers may finish different pages. Use the first complete
            # snapshot published for this refresh period in every layer.
            import xproc
            with xproc._guard(path, wait_s=min(xproc.GUARD_WAIT_S, window.remaining())) as guard:
                window.remaining()
                if not guard.ok:
                    raise OSError("Mapillary cell publication busy")
                stamp, winner = _saved_cell(path, now)
                if stamp is not None and stamp >= month:
                    return winner
                data = json.dumps({"epoch": month, "rows": result}, separators=(",", ":")).encode()
                if len(data) > MAX_CELL_BYTES:
                    raise _BudgetExhausted
                atomic_write(path, data)
            return [r[:4] for r in result]
    except (_BudgetExhausted, netfetch.RequestCancelled):
        revisit.fault(here=True)
        return _saved_cell(path, now)[1]
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        revisit.fault(here=True)
        delay = max(30., float(getattr(exc, "retry_after", 0.) or 0.))
        _retry_after = time.monotonic() + delay
        log.warning("Mapillary unavailable for %s (HTTP %s); using saved signs", key, getattr(exc, "status", None))
        return old
