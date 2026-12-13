"""The storefront index tools' QLever requests go through netfetch: fixed host, response cap, no network here."""
import gzip
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "server"))
sys.path.insert(0, str(HERE))
import index_entrances  # noqa: E402
import index_totems  # noqa: E402
import netfetch  # noqa: E402
import qlever_fetch  # noqa: E402

ANSWER = {"results": {"bindings": [{"way": {"value": "https://www.openstreetmap.org/way/42"},
                                    "point": {"value": "POINT(-86.5 36.1)"}}]}}


class Transport:
    """Answers every request with one scripted (status, headers, body); keeps the requests."""

    def __init__(self, status=200, headers=None, body=b""):
        self.answer = (status, headers or {}, body)
        self.calls = []
        self.lock = threading.Lock()

    def request(self, url, headers, timeout):
        with self.lock:
            self.calls.append((url, dict(headers), timeout))
        return self.answer


def fetcher_for(transport):
    return qlever_fetch.make_fetcher(transport=transport)


class QleverFetchTest(unittest.TestCase):
    def test_policy_is_set_for_the_host(self):
        policy = fetcher_for(Transport()).policy(qlever_fetch.HOST)
        self.assertEqual((policy.max_conc, policy.max_bytes, policy.timeout), (1, qlever_fetch.MAX_BYTES, 180.0))

    def test_answer_is_parsed_after_one_request_to_the_fixed_host(self):
        transport = Transport(body=json.dumps(ANSWER).encode())
        self.assertEqual(qlever_fetch.query("SELECT * WHERE {}", fetcher_for(transport)), ANSWER)
        (url, headers, _), = transport.calls
        self.assertTrue(url.startswith("https://qlever.dev/api/osm-planet?"))
        self.assertIn("action=sparql_json_export", url)
        self.assertTrue(headers["User-Agent"].startswith("BeamNG.Earth/"))

    def test_oversized_body_is_refused_before_parsing_and_not_retried(self):
        transport = Transport(body=b'{"results": {"bindings": []}}' + b" " * 64)
        with mock.patch.dict(qlever_fetch.POLICY, max_bytes=32), \
                mock.patch.object(qlever_fetch, "MAX_BYTES", 32), \
                mock.patch.object(json, "loads", side_effect=AssertionError("parsed")):
            with self.assertRaises(netfetch.TooLarge):
                qlever_fetch.query("SELECT * WHERE {}", fetcher_for(transport))
        self.assertEqual(len(transport.calls), 1)

    def test_gzip_body_that_decodes_past_the_cap_is_refused(self):
        body = gzip.compress(b" " * 4096 + b"{}")
        transport = Transport(headers={"content-encoding": "gzip"}, body=body)
        self.assertLess(len(body), 64)
        with mock.patch.dict(qlever_fetch.POLICY, max_bytes=1024), mock.patch.object(qlever_fetch, "MAX_BYTES", 1024):
            with self.assertRaises(netfetch.TooLarge):
                qlever_fetch.query("SELECT * WHERE {}", fetcher_for(transport))

    def test_answer_that_is_not_json_is_a_value_error(self):
        with self.assertRaisesRegex(ValueError, "not JSON"):
            qlever_fetch.query("SELECT * WHERE {}", fetcher_for(Transport(body=b"<html>busy</html>")))

    def test_redirect_is_not_followed(self):
        transport = Transport(status=302, headers={"location": "https://example.org/"})
        with self.assertRaises(netfetch.FetchError):
            qlever_fetch.query("SELECT * WHERE {}", fetcher_for(transport))
        self.assertEqual({call[0].split("/")[2] for call in transport.calls}, {"qlever.dev"})

    def test_another_host_is_refused_without_a_request(self):
        transport = Transport(body=b"{}")
        for endpoint in ("https://example.org/api/osm-planet", "http://qlever.dev/api/osm-planet",
                         "https://qlever.dev.example.org/api/osm-planet"):
            with self.subTest(endpoint=endpoint), mock.patch.object(qlever_fetch, "ENDPOINT", endpoint):
                with self.assertRaises(ValueError):
                    qlever_fetch.query("SELECT * WHERE {}", fetcher_for(transport))
        self.assertEqual(transport.calls, [])


class IndexToolsTest(unittest.TestCase):
    def test_entrance_index_reads_rows_through_the_helper(self):
        transport = Transport(body=json.dumps(ANSWER).encode())
        with mock.patch.object(qlever_fetch, "_shared", fetcher_for(transport)):
            rows = list(index_entrances.fetch(["Target"], False))
        self.assertEqual(rows, [(42, -86.5, 36.1, 1)])
        self.assertEqual(len(transport.calls), 1)

    def test_tools_have_no_direct_urllib_requests(self):
        for name in ("index_entrances.py", "index_totems.py"):
            with self.subTest(tool=name):
                source = (HERE / name).read_text(encoding="utf8")
                self.assertNotIn("urllib.request", source)
                self.assertNotIn("urlopen", source)
                self.assertNotIn("json.load(", source)


if __name__ == "__main__":
    unittest.main()
