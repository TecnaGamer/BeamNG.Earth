"""update_cameras.py CC: one country's speed cameras (OpenStreetMap highway=speed_camera) as the traffic driver styles'
bundled data, mod/beamng_earth/lua/ge/extensions/beamngEarth/trafficstyles/data/cameras_<cc>.csv (tab-separated, no
header: lat, lon, maxspeed, direction; the tags as mapped, empty where not mapped).

A manual maintainer tool, run by hand from a checkout now and then to refresh a snapshot (or for another country), and
committed with its NOTICE update. The game and the mod never run it and request nothing from OpenStreetMap or Overpass
(docs/ARCHITECTURE.md: never the public Overpass API at runtime); they read the bundled file offline.

Its network use follows the project's rules for Overpass (docs/research/2026-10-10-rate-limits.md, as
tools/build_powerplants.py): the Overpass API's main instance only (no mirrors: one operator's usage policy), one
request at a time, at most TRIES attempts with a growing pause (BACKOFF_S), Retry-After honoured on 429 / 503 / 504
(capped at RETRY_AFTER_MAX_S), any other 4xx stops at once, no redirects followed, a generic project User-Agent (no
personal data). Only the query below (the country code in it) is sent. The answer is capped at the mod's own limits
(cameras.lua MAX_FILE_BYTES, MAX_ROWS) and checked line by line before it replaces the file (written to .part first).
The query ends in `out count;`, and an answer replaces the snapshot only with that count record as its last line and
the count equal to the cameras in it (review of PR #1620): Overpass can end a 200 answer early (a timeout, a memory
limit) with no error line, and a cut answer read as a whole one would replace the snapshot with part of it.

  python3 tools/update_cameras.py RU

After a refresh, update the snapshot date and count in trafficstyles/data/NOTICE.md and CREDITS.md. Licence: the output
is a derived database of OpenStreetMap, (c) OpenStreetMap contributors, ODbL 1.0
(https://opendatacommons.org/licenses/odbl/1-0/, https://www.openstreetmap.org/copyright).
"""
import argparse
import os
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "mod", "beamng_earth", "lua", "ge", "extensions", "beamngEarth", "trafficstyles", "data")

OVERPASS = "https://overpass-api.de/api/interpreter"
OVERPASS_HOST = "overpass-api.de"
USER_AGENT = "BeamNG.Earth-data-build"
QUERY = ('[out:csv(::lat,::lon,maxspeed,direction,::count;false)][timeout:300];'
         'area["ISO3166-1"="{cc}"][admin_level=2]->.a;node[highway=speed_camera](area.a);out;out count;')
TIMEOUT_S = 330                 # the query's own [timeout:300] and some
TRIES = 4
BACKOFF_S = (60, 120, 240)      # s before the 2nd, 3rd, 4th try (the rate-limit notes: at least 30 s after a 429)
RETRY_AFTER_MAX_S = 900
RETRY_CODES = (429, 503, 504)
# The mod's own caps (trafficstyles/cameras.lua): a file over them would be left out in game.
MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 200000
LINE = re.compile(r"^(-?\d{1,2}(?:\.\d+)?)\t(-?\d{1,3}(?:\.\d+)?)(?:\t[^\t\r\n]*){0,2}$")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused: " + str(newurl), headers, fp)


def _open(req, timeout):
    return urllib.request.build_opener(NoRedirect).open(req, timeout=timeout)


def rows_of(body):
    """The answer (bytes) -> its camera lines, checked: every non-empty line a camera (lat, lon in range, at most two
    more fields), at least one, at most MAX_ROWS. Raises ValueError on anything else (an error page, a remark, a cut)."""
    if len(body) > MAX_BYTES:
        raise ValueError(f"answer over {MAX_BYTES} bytes")
    text = body.decode("utf-8")
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = LINE.match(line)
        if not m or abs(float(m.group(1))) > 90 or abs(float(m.group(2))) > 180:
            raise ValueError(f"line {n} is not a camera: {line[:80]!r}")
        out.append(line)
        if len(out) > MAX_ROWS:
            raise ValueError(f"over {MAX_ROWS} cameras")
    if not out:
        raise ValueError("no cameras came back (a wrong country code?)")
    return out


def answer_rows(body):
    """An Overpass answer to QUERY (bytes) -> its camera lines in the file's form (lat, lon, maxspeed, direction).
    Every line has the query's five fields: a camera (the count field empty) or, as the last line and only there, the
    out-count record (only the count field, a whole number) equal to the cameras before it. Raises ValueError with no
    count record, a count that does not match, or anything else rows_of refuses."""
    if len(body) > MAX_BYTES:
        raise ValueError(f"answer over {MAX_BYTES} bytes")
    lines = [ln for ln in body.decode("utf-8").splitlines() if ln.strip()]
    if not lines:
        raise ValueError("no cameras came back (a wrong country code?)")
    *cams, last = lines
    f = last.split("\t")
    if len(f) != 5 or any(f[:4]) or not f[4].isdigit():
        raise ValueError(f"no out count record at the end (the answer may be cut short): {last[:80]!r}")
    out = []
    for n, line in enumerate(cams, 1):
        g = line.split("\t")
        if len(g) != 5 or g[4] != "":
            raise ValueError(f"line {n} is not a camera of the query's form: {line[:80]!r}")
        out.append("\t".join(g[:4]))
    if int(f[4]) != len(out):
        raise ValueError(f"out count {f[4]} but {len(out)} cameras: the answer was cut short")
    return rows_of("\n".join(out).encode("utf-8"))


def fetch(cc, opener=None, sleep=None, tries=TRIES):
    """The country's camera lines from the main Overpass instance, one request at a time (see the module's notes)."""
    opener = opener or _open
    sleep = sleep or time.sleep
    assert urlparse(OVERPASS).hostname == OVERPASS_HOST
    data = urlencode({"data": QUERY.format(cc=cc)}).encode()
    for k in range(tries):
        wait = None
        try:
            req = urllib.request.Request(OVERPASS, data=data, headers={"User-Agent": USER_AGENT})
            with opener(req, timeout=TIMEOUT_S) as r:
                body = r.read(MAX_BYTES + 1)
            return answer_rows(body)
        except urllib.error.HTTPError as e:
            if e.code not in RETRY_CODES:
                raise SystemExit(f"HTTP {e.code} from {OVERPASS_HOST}: not retried")
            ra = e.headers.get("Retry-After") if e.headers else None
            if ra and str(ra).strip().isdigit():
                wait = min(int(str(ra).strip()), RETRY_AFTER_MAX_S)
            print(f"try {k + 1}: HTTP {e.code}" + (f", Retry-After {ra}" if ra else ""), flush=True)
        except (urllib.error.URLError, OSError, ValueError, UnicodeDecodeError) as e:
            # (busy, cut off, or an answer that did not check: asked again later, never kept)
            print(f"try {k + 1}: {type(e).__name__}: {str(e)[:200]}", flush=True)
        if k + 1 < tries:
            sleep(wait if wait is not None else BACKOFF_S[min(k, len(BACKOFF_S) - 1)])
    raise SystemExit(f"no good answer from {OVERPASS_HOST} after {tries} tries; try again later")


def write(lines, out):
    tmp = out + ".part"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("country", help="ISO 3166-1 alpha-2 code, e.g. RU")
    ap.add_argument("--out-dir", default=DATA_DIR)
    a = ap.parse_args(argv)
    cc = a.country.upper()
    if not re.fullmatch(r"[A-Z]{2}", cc):
        ap.error("a two-letter country code, e.g. RU")
    lines = fetch(cc)
    os.makedirs(a.out_dir, exist_ok=True)
    out = os.path.join(a.out_dir, f"cameras_{cc.lower()}.csv")
    write(lines, out)
    print(f"{len(lines)} cameras for {cc} written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
