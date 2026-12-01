"""Mapillary traffic signs for the area being streamed. The access token stays on this computer."""
from functools import lru_cache
from contextlib import contextmanager
from contextvars import ContextVar
import getpass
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


def token_path():
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) if os.name == "nt" else Path.home() / ".config"
    return root / "beamng-earth" / "mapillary.token"


@lru_cache(maxsize=1)
def token():
    user = os.environ.get("BNGE_USER_DIR")
    if user:
        try:
            value = json.loads((Path(user) / "settings" / "beamngearth-mapillary.json").read_bytes())["token"]
            return value if isinstance(value, str) and re.fullmatch(r"[!-~]{1,4096}", value) else ""
        except FileNotFoundError:
            pass  # Existing installations may have configured the launcher or environment.
        except (OSError, ValueError, TypeError, KeyError):
            return ""
    if value := os.environ.get("MAPILLARY_ACCESS_TOKEN", "").strip():
        return value
    try:
        return token_path().read_text(encoding="utf8").strip()
    except OSError:
        return ""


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
    value = getpass.getpass("Wklej token dostepu Mapillary i nacisnij Enter: ").strip()
    if not re.fullmatch(r"[!-~]{1,4096}", value):
        raise SystemExit("Nie zapisano tokenu. Potrzebny jest token dostepu klienta Mapillary.")
    if user_dir:
        atomic_write(Path(user_dir) / "settings" / "beamngearth-mapillary.json", json.dumps({"token": value}).encode())
    else:
        atomic_write(token_path(), value.encode("utf8"))
    token.cache_clear()
    print("Token zapisany dla tego konta. Uruchom ponownie BeamNG.Earth.")


@lru_cache(maxsize=1)
def classes():
    return json.loads((DATA / "mapillary-classes.json").read_bytes())


def mapillary_code(value):
    speed = re.fullmatch(r"regulatory--maximum-speed-limit-(\d+)--g1", str(value))
    return "B-33-" + speed[1] if speed else classes().get(value)


def read_pages(bounds, read, depth=0):
    args = {"bbox": ",".join(f"{v:.8f}" for v in bounds), "fields": "id,geometry,object_type,object_value",
            "object_values": "regulatory--*,warning--*,information--*,complementary--*", "limit": 1000}
    seen = set()
    while True:
        page = read("https://graph.mapillary.com/map_features?" + urlencode(args))
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise ValueError("Invalid Mapillary response")
        for f in page["data"]:
            if isinstance(f, dict) and f.get("object_type") in ("trafficsign", "traffic_sign"):
                yield f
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


def epoch():
    return time.strftime("%Y-%m", time.gmtime())


_pinned = ContextVar("pl_sign_cells", default=None)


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


@contextmanager
def build_inputs():
    """Share a tile's snapshots and fetch budget across key calculation and placement."""
    if _pinned.get() is not None:
        yield
        return
    reset = _pinned.set(_TileInputs())
    try:
        yield
    finally:
        _pinned.reset(reset)


def snapshot(key, cache_dir, fetcher):
    import revisit
    pinned = _pinned.get()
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


def _saved_cell(path):
    try:
        stored = json.loads(path.read_bytes())
        rows = stored["rows"]
        if isinstance(stored["epoch"], str) and isinstance(rows, list) and all(isinstance(row, list) and len(row) == 4 and
                isinstance(row[0], str) and isinstance(row[3], str) and
                all(isinstance(v, (int, float)) and math.isfinite(v) for v in row[1:3]) for row in rows):
            return stored["epoch"], rows
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None, []


def fetch_cell(key, cache_dir, fetcher):
    global _retry_after
    import netfetch
    import revisit
    path = Path(cache_dir) / "pl-mapillary-v1" / str(key.z) / str(key.x) / f"{key.y}.json"
    month = epoch()
    stamp, old = _saved_cell(path)
    if stamp == month:
        return old
    if fetcher is None:
        return None  # disk-only probe: a worker resolves a missing or expired cell
    if fetcher.offline_flag or time.monotonic() < _retry_after:
        revisit.fault(here=True)
        return old

    pinned = _pinned.get()
    budget = pinned.budget if pinned is not None else None
    if budget is None:
        budget = _FetchBudget()
        if pinned is not None:
            pinned.budget = budget

    try:
        budget.check()
        with (netfetch.request_window(budget.deadline, budget.cancel) as window,
              netfetch.request_lock(_locks[hash(key) % len(_locks)])):
            stamp, old = _saved_cell(path)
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
                if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (lon, lat)):
                    continue
                ident = str(f["id"])
                rows[ident] = [ident, lon, lat, value]
            result = list(rows.values())
            # Concurrent workers may finish different pages. Use the first complete
            # snapshot published for this refresh period in every layer.
            import xproc
            with xproc._guard(path, wait_s=min(xproc.GUARD_WAIT_S, window.remaining())) as guard:
                window.remaining()
                if not guard.ok:
                    raise OSError("Mapillary cell publication busy")
                stamp, winner = _saved_cell(path)
                if stamp is not None and stamp >= month:
                    return winner
                atomic_write(path, json.dumps({"epoch": month, "rows": result}, separators=(",", ":")).encode())
            return result
    except (_BudgetExhausted, netfetch.RequestCancelled):
        revisit.fault(here=True)
        return _saved_cell(path)[1]
    except (OSError, ValueError) as exc:
        revisit.fault(here=True)
        delay = max(30., float(getattr(exc, "retry_after", 0.) or 0.))
        _retry_after = time.monotonic() + delay
        log.warning("Mapillary unavailable for %s (HTTP %s); using saved signs", key, getattr(exc, "status", None))
        return old
