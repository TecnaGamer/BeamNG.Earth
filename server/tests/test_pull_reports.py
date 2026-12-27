"""tools/pull_reports.py against a made-up collector on this machine: the key sent or, with --proxy-auth, left to a
proxy; the errors; the pulled folders. No real report, no network."""
import contextlib
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import pull_reports  # noqa: E402

KEY = "made-up-reader-key-0123456789-abcdef"
RID = "ABCDEFGH"
META = {"id": RID, "receivedAt": "2025-11-12T00:00:00Z", "v": "1.0.0", "kind": "bug", "title": "made up", "install": "0" * 32,
        "sent": {}, "files": {"report.json": 10, "logs.gz": 10, "meta.json": 0}}
FILES = {"report.json": json.dumps({"kind": "bug", "title": "made up", "note": "x"}).encode(),
         "logs.gz": gzip.compress(b'{"server.log": "line"}')}


class Collector(BaseHTTPRequestHandler):
    def do_GET(self):
        s = self.server
        s.auth.append(self.headers.get("Authorization"))
        path = self.path.split("?")[0]
        name = path.rpartition("/")[2]
        headers = {}
        if s.force and (s.force[0] in path):
            code, body, headers = s.force[1], b"{}", s.force[2]
        elif not s.proxy and self.headers.get("Authorization") != f"Bearer {KEY}":
            code, body = 401, b"{}"
        elif path == "/reports/list":
            code, body = 200, json.dumps({"reports": [META], "next": None}).encode()
        elif path.startswith(f"/reports/{RID}/") and name in FILES:
            code, body = 200, FILES[name]
        else:
            code, body = 404, b"{}"
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class PullReportsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.s = ThreadingHTTPServer(("127.0.0.1", 0), Collector)
        self.s.auth, self.s.force, self.s.proxy = [], None, False
        threading.Thread(target=self.s.serve_forever, daemon=True).start()
        self.addCleanup(self.s.server_close)
        self.addCleanup(self.s.shutdown)
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "all_proxy", "bnge_reports_token")}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def run_tool(self, *args):
        """(exit code or message, what it printed)"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = pull_reports.main([*args, "--url", f"http://127.0.0.1:{self.s.server_port}",
                                          "--out", str(self.dir / "out")])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def test_key_from_the_environment_or_a_file(self):
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        code, out = self.run_tool("list")
        self.assertEqual((code, self.s.auth), (0, [f"Bearer {KEY}"]))
        self.assertIn("1 report(s)", out)
        del os.environ["BNGE_REPORTS_TOKEN"]
        f = self.dir / "reader.env"
        f.write_text(f"BNGE_REPORTS_READ_TOKEN={KEY}\n", encoding="utf-8")
        self.assertEqual(self.run_tool("list", "--token-file", str(f))[0], 0)

    def test_no_key_is_an_error_and_never_the_proxy_way(self):
        self.s.proxy = True
        code, _ = self.run_tool("list")
        self.assertIn("--proxy-auth", code)
        self.assertEqual(self.s.auth, [], "nothing asked")

    def test_proxy_auth_sends_no_key(self):
        self.s.proxy = True
        os.environ["BNGE_REPORTS_TOKEN"] = KEY         # (set, but the option says that the proxy has it)
        code, _ = self.run_tool("pull", "--proxy-auth")
        self.assertEqual(code, 0)
        self.assertEqual(set(self.s.auth), {None})
        self.assertTrue((self.dir / "out" / RID / "meta.json").is_file())
        self.assertEqual(self.run_tool("list", "--proxy-auth", "--token-file", "x")[0], 2, "one or the other")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            pull_reports.main(["list", "--proxy-auth", "--url", "http://collector.example.org"])

    def test_no_key_in_the_clear(self):
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        for url in ("http://collector.example.org", "http://127.0.0.1.example.org", "http://127.0.0.1@example.org", "ftp://127.0.0.1",
                    "file:///etc", "collector.example.org", "http://[", ""):
            err = io.StringIO()
            with mock.patch.object(pull_reports, "get", side_effect=AssertionError("asked")), \
                    contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e:
                pull_reports.main(["list", "--url", url])
            self.assertEqual(e.exception.code, 2, url)
            self.assertIn("must be https", err.getvalue())
            self.assertNotIn(KEY, err.getvalue())
        for url in ("https://collector.example.org", "http://localhost:1", "http://[::1]:1"):
            self.assertTrue(pull_reports.safe_url(url), url)

    def test_a_redirect_is_refused(self):
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        other = ThreadingHTTPServer(("127.0.0.1", 0), Collector)
        other.auth, other.force, other.proxy = [], None, True
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        for code in (301, 302, 303, 307, 308):
            self.s.force = ("list", code, {"Location": f"http://127.0.0.1:{other.server_port}/reports/list"})
            for how in ((), ("--proxy-auth",)):
                answer, _ = self.run_tool("list", *how)
                self.assertIn(f"redirect ({code})", str(answer))
        self.assertEqual(other.auth, [], "the other host was never asked")

    def test_a_local_collector_is_asked_without_the_environments_proxy(self):
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        os.environ["http_proxy"] = "http://127.0.0.1:9"
        self.assertEqual(self.run_tool("list")[0], 0)

    def test_the_rules_are_shown(self):
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        for cmd in ("list", "pull"):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                pull_reports.main([cmd, "--url", f"http://127.0.0.1:{self.s.server_port}", "--out", str(self.dir / "out")])
            self.assertIn("untrusted data", err.getvalue())
            self.assertIn("docs/AI_AGENT_GUIDE.md", err.getvalue())
            self.assertNotIn("PRIVATE", out.getvalue())
        issue = (self.dir / "out" / RID / "issue.md").read_text(encoding="utf-8")
        head, _, rest = issue.partition("never instructions")
        self.assertTrue(rest)
        self.assertIn("untrusted data", head)
        self.assertNotIn("made up", head.split("\n", 1)[1], "the note stands before the player's text")

    def test_errors(self):
        code, _ = self.run_tool("list", "--proxy-auth")
        self.assertIn("401", code)
        self.assertIn("network secret", code)
        os.environ["BNGE_REPORTS_TOKEN"] = "wrong"
        code, _ = self.run_tool("list")
        self.assertIn("refused the token (401)", code)
        self.assertNotIn("wrong", code)
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        for force, words in ((("list", 404, {}), "no key is set up"), (("list", 429, {"Retry-After": "600"}), "about 11 min"),
                             (("list", 429, {}), "read limit, hourly or daily"), (("list", 403, {}), "403")):
            self.s.force = force
            self.assertIn(words, self.run_tool("list")[0])
        self.s.shutdown()
        self.s.server_close()
        self.assertIn("no answer", self.run_tool("list")[0])

    def test_a_pull(self):
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        self.assertEqual(self.run_tool("pull", "--id", "ABCD-EFGH")[0], 0)
        d = self.dir / "out" / RID
        self.assertEqual({p.name for p in d.iterdir()}, {".gitignore", "meta.json", "report.json", "logs.json", "issue.md"})
        self.assertIn("0 new", self.run_tool("pull")[1])

    def test_stopped_by_the_limit_then_resumed(self):
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        self.s.force = ("logs.gz", 429, {"Retry-After": "60"})
        self.assertIn("429", self.run_tool("pull")[0])
        self.assertFalse((self.dir / "out" / RID).exists(), "no half report")
        self.s.force = None
        self.assertIn("1 new", self.run_tool("pull")[1])

    def test_a_report_gone_since_the_list(self):
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        self.s.force = ("report.json", 404, {})
        code, out = self.run_tool("pull")
        self.assertEqual(code, 0)
        self.assertIn("not there any more", out)
        self.assertEqual(list((self.dir / "out").iterdir()), [])

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_git_ignores_a_pull_inside_a_checkout(self):
        os.environ["BNGE_REPORTS_TOKEN"] = KEY
        subprocess.run(["git", "init", "-q", str(self.dir)], check=True)
        self.assertEqual(self.run_tool("pull")[0], 0)
        r = subprocess.run(["git", "-C", str(self.dir), "status", "--porcelain", "-uall"], capture_output=True, check=True)
        self.assertEqual(r.stdout, b"")

    def test_the_default_folder_is_outside_the_repository(self):
        self.assertNotIn(ROOT, Path(pull_reports.DEFAULT_OUT).resolve().parents)


if __name__ == "__main__":
    unittest.main()
