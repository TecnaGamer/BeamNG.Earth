"""The host bundle must contain verified upstream binary, source, notices and no AuthKey."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import build_host


class ContainerFilesTest(unittest.TestCase):
    """docker/Dockerfile's build sees only what .dockerignore lets through. A module modtextures.py came to import
    (apppaths, with Rust wave 4) was not listed: the release of ad344383a had no container, and no check had said so."""

    @unittest.skipUnless(sys.platform == "linux", "the container's build runs on Linux")
    def test_the_listed_files_pack_the_client_mod(self):
        import os
        import shutil
        import subprocess
        root = Path(__file__).resolve().parents[2]
        listed = [line[1:].strip() for line in (root / ".dockerignore").read_text(encoding="utf-8").splitlines()
                  if line.startswith("!")]
        self.assertIn("tools/build_host.py", listed)
        code = ("import sys; sys.path[:0] = [sys.argv[1], sys.argv[1] + '/tools']\n"
                "import build_host, package, modtextures\n"
                "assert package.version() and package.client_files()\n"
                "todo = modtextures.plan()\n"
                "first = sorted(todo)[0]\n"
                "print('made', modtextures.build(sys.argv[2], {first: todo[first]}, cache_dir=sys.argv[2] + '/keep')[0])\n")
        with tempfile.TemporaryDirectory() as tmp:
            ctx, out = Path(tmp, "ctx"), Path(tmp, "out")
            out.mkdir()
            for rel in listed:
                src, dst = root / rel, ctx / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.is_dir():
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)
            env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
            r = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(ctx), str(out)], cwd=ctx, env=env,
                               capture_output=True, text=True, timeout=300)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "made 1"), r.stderr[-2000:])


class FetchRetryTest(unittest.TestCase):
    """A release download is tried again after a server error (GitHub's 504s failed the 1.9.0 build twice), not after a
    4xx or a refused redirect."""

    def _once(self, seq):
        it = iter(seq)

        def once(url):
            x = next(it)
            if isinstance(x, Exception):
                raise x
            return x
        return once

    def test_server_errors_tried_again(self):
        import urllib.error
        e504 = urllib.error.HTTPError("u", 504, "Gateway Time-out", {}, io.BytesIO())
        slept = []
        with mock.patch.object(build_host, "_fetch_once", self._once([e504, e504, b"ok"])):
            self.assertEqual(build_host.fetch("u", sleep=slept.append), b"ok")
        self.assertEqual(slept, [build_host.FETCH_WAIT_S, build_host.FETCH_WAIT_S * 2])

    def test_client_errors_and_refusals_not_tried_again(self):
        import urllib.error
        e404 = urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO())
        with mock.patch.object(build_host, "_fetch_once", self._once([e404])), self.assertRaises(urllib.error.HTTPError):
            build_host.fetch("u", sleep=lambda s: None)
        with mock.patch.object(build_host, "_fetch_once", self._once([ValueError("Refused insecure download redirect")])), \
                self.assertRaises(ValueError):
            build_host.fetch("u", sleep=lambda s: None)

    def test_gives_up_after_its_tries(self):
        import urllib.error
        e504 = urllib.error.HTTPError("u", 504, "Gateway Time-out", {}, io.BytesIO())
        with mock.patch.object(build_host, "_fetch_once", self._once([e504] * 3)), self.assertRaises(urllib.error.HTTPError):
            build_host.fetch("u", tries=3, sleep=lambda s: None)


class HostPackageTest(unittest.TestCase):
    def test_wrong_binary_is_rejected_before_packaging(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "digest"):
                build_host.build(d, lambda url: b"wrong binary")
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_wrong_linux_binary_is_rejected_before_packaging(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "digest"):
                build_host.build(d, lambda url: b"wrong ELF", platform="linux")
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_linux_has_executable_modes_and_same_source_payload(self):
        binary = b"\x7fELF test fixture"
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("upstream/CMakeLists.txt", "fixture build source")
        def download(url):
            if url == build_host.LINUX_URL:
                return binary
            if url.endswith("/LICENSE"):
                return b"GNU AFFERO GENERAL PUBLIC LICENSE fixture"
            return archive.getvalue()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(build_host, "LINUX_SIZE", len(binary)), \
                mock.patch.object(build_host, "LINUX_SHA256", build_host.sha256(binary)):
            host, source = build_host.build(d, download, platform="linux")
            source_bytes = source.read_bytes()
            with zipfile.ZipFile(host) as z:
                self.assertEqual(len(z.namelist()), len(set(z.namelist())), "host members must be unique")
                self.assertEqual(z.read("BeamMP-Server"), binary)
                for name in ("BeamMP-Server", "run_host.sh"):
                    self.assertEqual(z.getinfo(name).external_attr >> 16, 0o100755)
                self.assertIn(b'exec ./BeamMP-Server "$@"', z.read("run_host.sh"))
                self.assertEqual(json.loads(z.read("UPSTREAM-PROVENANCE.json"))["platform"], "Linux-x86_64")
            build_host.build(d, download, platform="linux")
            self.assertEqual(source.read_bytes(), source_bytes, "source archive is reproducible across host builds")

    def test_bundle_keeps_verified_binary_source_and_notices(self):
        binary = b"MZ test fixture"
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("upstream/LICENSE", "fixture license")
            z.writestr("upstream/CMakeLists.txt", "fixture build source")
        def download(url):
            if url == build_host.EXE_URL:
                return binary
            if url.endswith("/LICENSE"):
                return b"GNU AFFERO GENERAL PUBLIC LICENSE fixture"
            return archive.getvalue()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(build_host, "EXE_SIZE", len(binary)), \
                mock.patch.object(build_host, "EXE_SHA256", build_host.sha256(binary)):
            host, source = build_host.build(d, download)
            with zipfile.ZipFile(host) as z:
                self.assertEqual(len(z.namelist()), len(set(z.namelist())), "host members must be unique")
                self.assertEqual(z.read("BeamMP-Server.exe"), binary)
                self.assertIn('AuthKey = ""', z.read("ServerConfig.toml").decode())
                self.assertIn('Private = true', z.read("ServerConfig.toml").decode())
                self.assertIn("Resources/Client/beamng_earth.zip", z.namelist())
                self.assertIn("Resources/Server/BeamNGEarth/main.lua", z.namelist())
                self.assertEqual(z.read("LICENSE-Earth.txt"), (build_host.ROOT / "LICENSE").read_bytes())
                self.assertEqual(z.read("CREDITS-Earth.md"), (build_host.ROOT / "CREDITS.md").read_bytes())
                self.assertEqual(z.read(source.name), source.read_bytes())
                provenance = json.loads(z.read("UPSTREAM-PROVENANCE.json"))
                self.assertFalse(provenance["locally_compiled"])
                self.assertEqual(len(provenance["sources"]), 4)
                self.assertIsNone(z.testzip())
            with zipfile.ZipFile(source) as z:
                self.assertEqual(len(json.loads(z.read("sources.json"))), 4)
                self.assertIn("BUILD-SOURCE.txt", z.namelist())


if __name__ == "__main__":
    unittest.main()
