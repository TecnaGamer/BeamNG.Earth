"""QLever requests for the offline storefront index tools.

The index tools used to open the QLever API with urllib and parse whatever came back. They now go through the
server's netfetch: a host policy for qlever.dev (rate, one request at a time, timeout, retries), a fixed https host
and a cap on the response size (on the wire and decoded), checked before the JSON is parsed.
"""
import json
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))
import netfetch  # noqa: E402

HOST = "qlever.dev"
ENDPOINT = f"https://{HOST}/api/osm-planet"
# A response past this is treated as a fault and not parsed. The value is a guess: the real size of one entrance
# batch (20 brands with their footpath lines) has not been measured. The totem index a live run produced was 149 rows, about 7 KB.
MAX_BYTES = 128 << 20
POLICY = dict(rate=0.5, burst=1.0, max_conc=1, daily_budget=None, timeout=180.0, max_attempts=2, base_delay=5.0,
              gzip=True, max_bytes=MAX_BYTES, miss_ttl=None)


def make_fetcher(**options):
    """A Fetcher whose policy table holds qlever.dev's policy (options: Fetcher arguments, for tests)."""
    return netfetch.Fetcher(policies=netfetch.with_policy(netfetch.POLICIES, HOST, **POLICY), **options)


def query(sparql, fetcher=None):
    """The parsed JSON of one SPARQL query. Raises netfetch.FetchError (TooLarge past MAX_BYTES) or ValueError."""
    url = ENDPOINT + "?" + urllib.parse.urlencode({"query": sparql, "action": "sparql_json_export"})
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname != HOST:
        raise ValueError(f"QLever requests go to https://{HOST} only")
    response = (fetcher or _default()).get(url, max_bytes=MAX_BYTES)
    try:
        return json.loads(response.body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{HOST} sent an answer that is not JSON") from error


_shared = None


def _default():
    global _shared
    if _shared is None:
        _shared = make_fetcher()
    return _shared
