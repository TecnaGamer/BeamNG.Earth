"""The DEM mirror's prune (demmirror.rs) against the Python it replaced: the same files left at any size, and nothing
outside the mirror's own folder touched. On temporary folders only. And the packed tiles' damaged value counts."""
import os
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dem as demmod  # noqa: E402

SUFFIXES = (".npy", ".f32z", ".npy.claim", ".f32z.1.2.tmp", ".NPY", "")


def old_prune(cache_dir, mirror_mb):
    """Dem._mirror_prune before #2013, unchanged but for its arguments."""
    files = []
    for dirpath, _, names in os.walk(os.path.join(cache_dir, "decoded")):
        for n in names:
            if n.endswith((".npy", ".f32z")):
                p = os.path.join(dirpath, n)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                files.append((st.st_mtime, st.st_size, p))
    total = sum(f[1] for f in files)
    if total <= mirror_mb * 1e6:
        return
    for _, size, p in sorted(files):
        try:
            os.remove(p)
        except OSError:
            continue
        total -= size
        if total <= 0.8 * mirror_mb * 1e6:
            break


def new_prune(cache_dir, mirror_mb):
    with mock.patch.object(demmod, "MIRROR_MB", mirror_mb):
        demmod.Dem._mirror_prune(SimpleNamespace(cache_dir=str(cache_dir)))


def left(root):
    """Every file, folder and link below root, links not followed."""
    return sorted(os.path.relpath(os.path.join(d, n), root) for d, dirs, names in os.walk(root) for n in dirs + names)


class PruneTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def make(self, path, size=4, when=1000):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        os.utime(path, ns=(when * 10 ** 9, when * 10 ** 9) if isinstance(when, int) else when)
        return path

    def link(self, target, path, folder=False):
        try:
            os.symlink(target, path, target_is_directory=folder)
        except (OSError, NotImplementedError):
            self.skipTest("no links here")

    def both(self, fill, mb):
        """fill(folder, outside) once for each; the files left by both prunes."""
        out = []
        for name, prune in (("old", old_prune), ("new", new_prune)):
            top = self.root / name
            shutil.rmtree(top, ignore_errors=True)
            fill(top / "cache", top / "outside")
            prune(str(top / "cache"), mb)
            out.append(left(top))
        return out

    def test_same_files_left_at_any_size(self):
        cut = 0
        for seed in range(120):
            rng = random.Random(seed)
            plan = {}
            for _ in range(rng.randrange(1, 40)):       # (few times and sizes: ties, down to the path's own order)
                folder = rng.choice(["", "v5", "v5/a", "v5/a-b", "v5/a/12", "v5/a-b/12", "v4/z"])
                name = str(rng.randrange(6)) + rng.choice(SUFFIXES[:2] * 3 + SUFFIXES)
                ns = 1_700_000_000 * 10 ** 9 + rng.choice([0, 1, 100, 300, 10 ** 9, -10 ** 18])
                plan[f"decoded/{folder}/{name}"] = rng.choice([0, 3, 4, 50]), (ns, ns)
            total = sum(size for name, (size, _) in plan.items() if name.endswith((".npy", ".f32z")))
            mb = rng.choice([0, total / 1e6, total / 1.25e6, rng.random() * total * 1.1 / 1e6])

            def fill(cache, outside):
                (cache / "decoded").mkdir(parents=True)
                self.make(cache / "raw" / "kept.npy")
                for name, (size, ns) in plan.items():
                    self.make(cache / name, size, ns)
            want, got = self.both(fill, mb)
            self.assertEqual(got, want, (seed, mb))
            tiles = [n for n in want if n.startswith("cache") and "decoded" in n and n.endswith((".npy", ".f32z"))]
            cut += 0 < len(tiles) < sum(n.endswith((".npy", ".f32z")) for n in plan)
        self.assertGreater(cut, 40, "some tiles gone, some left")

    def test_links_never_lead_outside(self):
        probe = self.root / "probe"
        self.link(self.root, probe, True)

        def fill(cache, outside):
            self.make(cache / "decoded" / "v5" / "1.f32z", when=3000)
            self.make(outside / "a.npy", 9)
            self.make(outside / "b.f32z")
            for base in (cache / "decoded", cache / "decoded" / "v5"):
                self.link(outside, base / "folder", True)
                self.link(outside, base / "folder.npy", True)
                self.link(cache / "decoded", base / "loop", True)
                self.link(outside / "a.npy", base / "file.npy")
                self.link(outside / "nowhere", base / "broken.npy")
        for mb in (0, 5e-6, 1.3e-5, 1.0):
            want, got = self.both(fill, mb)
            self.assertEqual(got, want, mb)
            for name in ("a.npy", "b.f32z"):
                self.assertTrue((self.root / "new" / "outside" / name).is_file(), name)

    def test_linked_mirror_folder_is_followed(self):
        def fill(cache, outside):
            cache.mkdir(parents=True)
            self.make(outside / "beside.npy")
            for i in range(5):
                self.make(outside / "drive" / "v5" / f"{i}.f32z", when=1000 + i)
            self.link(outside / "drive", cache / "decoded", True)
        want, got = self.both(fill, 1.5e-5)
        self.assertEqual(got, want)
        self.assertEqual(sorted(p.name for p in (self.root / "new" / "outside" / "drive" / "v5").iterdir()),
                         ["2.f32z", "3.f32z", "4.f32z"])
        self.assertTrue((self.root / "new" / "outside" / "beside.npy").exists())

    def test_missing_empty_and_wrong_roots(self):
        kept = [self.make(self.root / "decoded.npy"), self.make(self.root / "cache" / "a.npy")]
        new_prune(self.root / "nowhere", 0)
        new_prune(kept[1], 0)                           # (a file for a folder)
        new_prune(self.root, 0)                         # (no decoded folder)
        self.make(self.root / "file" / "decoded")       # (decoded is a file)
        new_prune(self.root / "file", 0)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        tile = self.make(self.root / "decoded" / "1.npy")
        os.chdir(self.root)
        new_prune("", 0)
        for mb in (float("nan"), float("inf"), -1.0):
            new_prune(self.root, mb)
        self.assertTrue(tile.exists() and all(p.exists() for p in kept) and (self.root / "file" / "decoded").exists())
        inner = self.make(self.root / "cache" / "decoded" / "2.npy")
        new_prune("cache", 0)                           # (relative: the working folder's)
        self.assertFalse(inner.exists())
        self.assertTrue(tile.exists() and all(p.exists() for p in kept))
        os.chdir(here)

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "folder permissions")
    def test_a_folder_that_refuses(self):
        locked = []
        self.addCleanup(lambda: [p.chmod(0o755) for p in locked if p.exists()])

        def fill(cache, outside):
            for i in range(4):
                self.make(cache / "decoded" / "held" / f"{i}.npy", when=1000 + i)
                self.make(cache / "decoded" / "open" / f"{i}.npy", when=2000 + i)
                self.make(cache / "decoded" / "unread" / f"{i}.npy", when=500 + i)
            for name, mode in (("held", 0o555), ("unread", 0)):
                locked.append(cache / "decoded" / name)
                locked[-1].chmod(mode)
        want, got = self.both(fill, 2.5e-5)
        self.assertEqual(got, want)
        self.assertEqual([n for n in got if "open" in n], [f"cache/decoded/open{s}" for s in ("", "/3.npy")])


class DamagedCountTest(unittest.TestCase):
    def test_a_damaged_value_count_is_refused(self):
        ef, a = demmod.fast._ef, np.arange(64, dtype=np.float32)
        a.view(np.uint32)[:2] = 0x80000000, 0x7fc12345
        packed = ef.f32_pack(a)
        self.assertEqual(ef.f32_unpack(packed).tobytes(), a.tobytes())
        for count in (4096 * 4096 + 1, 2 ** 40, 2 ** 62, 2 ** 64 - 1):
            with self.assertRaisesRegex(ValueError, "oversized"):
                ef.f32_unpack(packed[:4] + count.to_bytes(8, "little") + packed[12:])
        for count in (63, 65):
            with self.assertRaises(ValueError):
                ef.f32_unpack(packed[:4] + count.to_bytes(8, "little") + packed[12:])

    def test_the_mirror_makes_such_a_tile_again(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "0.f32z"
            path.write_bytes(b"F32Z" + b"\xff" * 8 + b"rest")
            reader = SimpleNamespace(_mirror_path=lambda key: str(path))
            with mock.patch.multiple(demmod, MIRROR_ZSTD=True, MIRROR_MB=1.0):
                self.assertIsNone(demmod.Dem._mirror_get(reader, (0, 0, 0)))


if __name__ == "__main__":
    unittest.main()
