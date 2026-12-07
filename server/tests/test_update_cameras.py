"""tools/update_cameras.py (the maintainer's offline refresh of the traffic driver styles' bundled speed cameras): the
main Overpass instance only, few tries with back-off, Retry-After honoured, other 4xx not retried, no redirects, the
answer capped and checked before it is kept, and the bundled snapshot within the mod's own caps."""
import importlib.util
import io
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from email.message import Message
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
for root in (os.path.join(HERE, "..", "..", "tools"), os.path.join(HERE, "..", "tools")):
    if os.path.exists(os.path.join(root, "update_cameras.py")):
        TOOLS = os.path.abspath(root)
        break
spec = importlib.util.spec_from_file_location("update_cameras", os.path.join(TOOLS, "update_cameras.py"))
uc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uc)

GOOD = b"55.7558260\t37.6173000\t60\t90\n59.9\t30.3\tRU:urban\t\n43.1\t131.9\t\t\n"
# the same cameras as Overpass answers QUERY: a fifth field (::count, empty on a camera) and the out-count record last
ANSWER = b"55.7558260\t37.6173000\t60\t90\t\n59.9\t30.3\tRU:urban\t\t\n43.1\t131.9\t\t\t\n\t\t\t\t3\n"


def http_error(code, retry_after=None):
    h = Message()
    if retry_after is not None:
        h["Retry-After"] = retry_after
    return urllib.error.HTTPError(uc.OVERPASS, code, "busy", h, io.BytesIO(b""))


class Opener:
    """Answers in turn: bytes (a 200 body) or an exception to raise."""
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, req, timeout=None):
        self.calls.append((req.full_url, dict(req.header_items()), timeout))
        a = self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]
        if isinstance(a, Exception):
            raise a
        return io.BytesIO(a)


class Policy(unittest.TestCase):
    def test_main_instance_only_few_tries_with_backoff(self):
        self.assertEqual(urlparse(uc.OVERPASS).hostname, "overpass-api.de")
        self.assertFalse(hasattr(uc, "OVERPASS_HOSTS") or hasattr(uc, "SERVERS"), "no mirror list")
        self.assertLessEqual(uc.TRIES, 5)
        self.assertEqual(list(uc.BACKOFF_S), sorted(uc.BACKOFF_S))
        self.assertGreaterEqual(uc.BACKOFF_S[0], 30, "at least 30 s after a 429 (the Overpass rules)")
        self.assertEqual(uc.MAX_BYTES, 8 * 1024 * 1024, "the mod's MAX_FILE_BYTES")
        self.assertEqual(uc.MAX_ROWS, 200000, "the mod's MAX_ROWS")
        self.assertNotIn("@", uc.USER_AGENT, "a generic User-Agent, no contact data")

    def test_a_good_answer(self):
        op = Opener(ANSWER)
        self.assertEqual(len(uc.fetch("RU", opener=op, sleep=lambda s: None)), 3)
        url, headers, timeout = op.calls[0]
        self.assertEqual(url, uc.OVERPASS)
        self.assertEqual(headers.get("User-agent"), uc.USER_AGENT)
        self.assertEqual(timeout, uc.TIMEOUT_S)

    def test_retry_after_honoured_and_capped(self):
        sleeps = []
        op = Opener(http_error(429, "45"), http_error(503, "99999"), ANSWER)
        self.assertEqual(len(uc.fetch("RU", opener=op, sleep=sleeps.append)), 3)
        self.assertEqual(sleeps, [45, uc.RETRY_AFTER_MAX_S])
        self.assertEqual(len(op.calls), 3)

    def test_backoff_without_retry_after_then_give_up(self):
        sleeps = []
        op = Opener(http_error(504))
        with self.assertRaises(SystemExit):
            uc.fetch("RU", opener=op, sleep=sleeps.append)
        self.assertEqual(len(op.calls), uc.TRIES)
        self.assertEqual(sleeps, list(uc.BACKOFF_S)[:uc.TRIES - 1], "no pause after the last try")

    def test_other_4xx_not_retried(self):
        op = Opener(http_error(400))
        with self.assertRaises(SystemExit):
            uc.fetch("RU", opener=op, sleep=lambda s: None)
        self.assertEqual(len(op.calls), 1)

    def test_redirects_refused(self):
        h = uc.NoRedirect()
        req = urllib.request.Request(uc.OVERPASS)
        with self.assertRaises(urllib.error.HTTPError):
            h.redirect_request(req, io.BytesIO(b""), 302, "Found", Message(), "https://elsewhere.example/")

    def test_bad_answers_retried_never_kept(self):
        sleeps = []
        op = Opener(b"<html>rate limited</html>\n", GOOD, ANSWER[:-len(b"\t\t\t\t3\n")], ANSWER)
        self.assertEqual(len(uc.fetch("RU", opener=op, sleep=sleeps.append)), 3)
        self.assertEqual(sleeps, list(uc.BACKOFF_S), "an error page, an answer with no count, a cut one: all asked again")


class Checks(unittest.TestCase):
    def test_answer_needs_its_out_count_record(self):
        self.assertEqual(uc.answer_rows(ANSWER), uc.rows_of(GOOD), "the file's form: the count field dropped")
        self.assertIn("out count;", uc.QUERY)
        cams = ANSWER[:-len(b"\t\t\t\t3\n")]
        for bad in (cams, cams + b"\t\t\t\t4\n", b"\t\t\t\t3\n" + cams, GOOD, cams + b"\t\t\t\tx\n",
                    cams + b"\t\t\t\t3\nruntime error: out of memory\n", b"55.7\t37.6\t60\t90\t1\n\t\t\t\t1\n"):
            with self.assertRaises(ValueError, msg=bad):
                uc.answer_rows(bad)

    def test_rows(self):
        self.assertEqual(len(uc.rows_of(GOOD)), 3)
        for bad in (b"", b"\n\n", b"91.0\t10.0\t\t\n", b"10.0\t181.0\t\t\n", b"10.0,20.0,60\n",
                    b"10.0\t20.0\t60\t90\textra\n", GOOD + b"runtime error: Query timed out\n"):
            with self.assertRaises(ValueError, msg=bad):
                uc.rows_of(bad)

    def test_caps(self):
        with self.assertRaises(ValueError):
            uc.rows_of(b"1.0\t1.0\t\t\n" * (uc.MAX_BYTES // 11 + 1))
        old = uc.MAX_ROWS
        try:
            uc.MAX_ROWS = 2
            with self.assertRaises(ValueError):
                uc.rows_of(GOOD)
        finally:
            uc.MAX_ROWS = old

    def test_written_whole(self):
        with tempfile.TemporaryDirectory() as t:
            out = os.path.join(t, "cameras_ru.csv")
            uc.write(uc.rows_of(GOOD), out)
            with open(out, "rb") as f:
                self.assertEqual(f.read(), GOOD)
            self.assertFalse(os.path.exists(out + ".part"))

    def test_bundled_snapshot_within_the_mods_caps(self):
        path = os.path.join(uc.DATA_DIR, "cameras_ru.csv")
        if not os.path.exists(path):
            self.skipTest("no mod checkout")
        with open(path, "rb") as f:
            body = f.read()
        self.assertGreater(len(uc.rows_of(body)), 10000)

    def test_country_code_checked(self):
        with self.assertRaises(SystemExit):
            uc.main(["RUS"])


if __name__ == "__main__":
    unittest.main()
