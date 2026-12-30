"""The private cliff assets after PR #2434 (cliffstock.py opens and reads the archives and calls the encoders, Rust
names the members, keeps the cache and scans the material slots) against the code it replaced, where Rust called back
into Python for all of it: the same slots, the same files byte for byte, the same reads in the same order, the same refusals.
The exit while such a read is open: test_exit_network.

RECORDED holds the answers of the old code: cliffstock.py and the native module 739 of commit 1967ddd51
(STOCK_ASSETS_ABI 1). To make them again, unpack that commit somewhere and give its folder to this file:
    python3 -B server/tests/test_stockwaits_port.py --recorded OLD
It imports only that folder's modules and prints the table. The archives are small and made here, the encoders are
stand-ins, and no answer holds a path or a time: they are the same on Linux and on Windows, without the game."""
import base64
import hashlib
import os
import pprint
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve()
OLD = sys.argv[2] if sys.argv[1:2] == ["--recorded"] else None      # (the old code's folder)
ROOT = Path(OLD) if OLD else HERE.parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]
import numpy as np  # noqa: E402
import cdae  # noqa: E402
import cliffstock  # noqa: E402
import fast  # noqa: E402

NEW = getattr(fast._ef, "STOCK_ASSETS_ABI", None) == 2
CORNERS = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
# A compiled shape of one triangle (material utah_rocks_b), as bytes: the files' digests must not follow cdae.encode
SHAPE = zlib.decompress(base64.b64decode(
    "eNp9UcFKw0AQ3U1yCCUFhR56cwXPrUi99FIP4k3xIHgsm2TaxCbZkF2RiqAHf0AEv6CgWP9BkD0V9O53+AF1k1S7qeBsZl5mZ+btzuwGukLPCK"
    "HbSZgM2OdFvZavU4g8FsMmOQlCTtRHiRsmNBuTQRgB6e7Xa8cRUA4kA+oTEQDxmafSBAmESHm33R6ylgs0ToYtxdTmAU3hEDinQ0ipNzpQNAOW"
    "xVSUB05VUpqpeMiStyeX+WMeXsK7sT5l7hl44ojGwO8mQpUZaNbbtb4Kcz/rqbsXBj0oxRjhhmzk7lzJD+aCm7KZ+xgt5TdmSauIaYh1tKW9qL"
    "jGjnSQLrZEyFFqLTBXe4ll/k1Pz8cd2cEVErSncl5zXdmviFEM4NEHQcNoR/WK54uu9UEUkzEduVUt1q6g+aZdjmUZ19Au26py6Twr//inXcVb"
    "bhLTko6hjd1ck9t/Of73FRd+ORc06GfMG/G+a6KP/NkKg/E3P4ydUg=="))
KINDS = {"models": cliffstock.prepare_models, "ground": cliffstock.prepare_ground, "contact": cliffstock.prepare}


def short(data):
    return hashlib.sha256(data).hexdigest()[:16]


class Stock:
    """A small game folder and what is asked of it: log holds the archives opened, the members read (or only checked)
    and the encoders called. inside: the native call that is running, if any."""

    def __init__(self, root):
        self.game, self.user, self.log, self.said, self.inside = Path(root) / "game", Path(root) / "user", [], [], None
        for level, names in cliffstock.MODEL_SOURCES.items():
            self.pack(f"content/levels/{level}.zip",
                      {f"levels/{level}/art/shapes/rocks/{name}.cdae": SHAPE for name in names})
        ends = [*cliffstock.COPIES, "_h.png", "_b.png", "_ao.png", "_r.png"]
        self.pack("content/assets/materials/terrain.zip",
                  {cliffstock.PREFIX + end: b"DDS " + end.encode() for end in ends})
        self.encoder = SimpleNamespace(
            TEXDDS_ID="test-encoder", cdae_unpack=self.step("unpack", bytes),
            cliff_contact_maps=self.step("contact maps", lambda height: (b"DDS coverage", b"DDS threshold")),
            cliff_contact_color_factor=self.step("colour", lambda colour: [2.0, 3.0, 4.0, 1.0]),
            cliff_ground_maps=self.step("ground maps", lambda *maps: (b"DDS detail", b"DDS ao", b"DDS roughness")))

    def pack(self, path, members):
        path = self.game / path
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as z:
            for name, data in members.items():
                z.writestr(name, data)

    def note(self, what):
        if self.inside:
            raise AssertionError(f"{what} ran under {self.inside}")
        self.log.append(what)

    def step(self, name, answer):
        def call(*args):
            self.note(name)
            return answer(*args)
        return call

    def prepare(self, kind):
        """The files the preparation left (name -> digest), and its log."""
        stock, self.log = self, []

        class Archive(zipfile.ZipFile):
            reading = False

            def __init__(self, path, *args, **kw):
                stock.note("open " + Path(path).name)
                super().__init__(path, *args, **kw)

            def read(self, member, *args):
                stock.note("read " + getattr(member, "filename", member).rsplit("/", 1)[1])
                self.reading = True
                try:
                    return super().read(member, *args)
                finally:
                    self.reading = False

            def open(self, member, *args, **kw):
                if not self.reading:
                    stock.note("check " + getattr(member, "filename", member).rsplit("/", 1)[1])
                return super().open(member, *args, **kw)

        with mock.patch.object(zipfile, "ZipFile", Archive):
            target = KINDS[kind](self.game, self.user, enabled=True, native=self.encoder, diagnostic=self.said.append)
        if target is None:
            raise AssertionError(self.said)
        return {p.name: short(p.read_bytes()) for p in sorted(Path(target).iterdir())}, self.log


def play(kind):
    """A first preparation, one that finds the cache, one after a file was damaged."""
    with tempfile.TemporaryDirectory(prefix="stockwaits-") as root:
        stock = Stock(root)
        files, first = stock.prepare(kind)
        again, warm = stock.prepare(kind)
        damaged = next(p for p in stock.user.rglob("*") if p.suffix in (".cdae", ".dds"))
        damaged.write_bytes(b"damaged")
        repaired, third = stock.prepare(kind)
        return {"files": files, "first": first, "warm": warm, "kept": again == files == repaired,
                "repaired as at first": third == first}


def refused(materials=("utah_rocks_b",), cut=0, **header):
    """model_slots on SHAPE when its material table and header say this: the error's type and words."""
    shape = {"materials": [{"name": name} for name in materials], "header": header}
    with mock.patch.object(cdae, "decode", return_value=shape):
        try:
            return cliffstock.model_slots(SHAPE[:len(SHAPE) - cut])
        except ValueError as error:
            # (a cut body: the reader's own words are not part of the answer)
            return [type(error).__name__, "" if cut else str(error)]


SCENES = {
    "models": lambda: play("models"),
    "ground": lambda: play("ground"),
    "contact": lambda: play("contact"),
    "bound": refused,
    "unknown material": lambda: refused(("utah_rocks_b", "other")),
    "no material": lambda: refused(()),
    "without a binding": lambda: refused(("utah_rocks_b", "lod_vertcol")),
    "compressed": lambda: refused(compression="zstd"),
    "cut": lambda: refused(cut=3),
}
RECORDED = {'models': {'files': {'models.json': '89a0a092cfd68db1',
                      's_rocks_desert_collection_01.cdae': 'f483a9d9e909cd22',
                      's_rocks_desert_collection_02.cdae': 'f483a9d9e909cd22',
                      's_rocks_desert_collection_03.cdae': 'f483a9d9e909cd22',
                      'sources.json': '44ae76d51847df9f',
                      'utah_boulder_1.cdae': 'f483a9d9e909cd22',
                      'utah_boulder_3.cdae': 'f483a9d9e909cd22',
                      'utah_boulder_5.cdae': 'f483a9d9e909cd22',
                      'utah_rock_big_2_b.cdae': 'f483a9d9e909cd22',
                      'utah_rock_big_2_d.cdae': 'f483a9d9e909cd22'},
            'first': ['open Utah.zip', 'open johnson_valley.zip', 'read utah_boulder_1.cdae', 'unpack',
                      'read utah_boulder_3.cdae', 'unpack', 'read utah_boulder_5.cdae', 'unpack',
                      'read utah_rock_big_2_b.cdae', 'unpack', 'read utah_rock_big_2_d.cdae', 'unpack',
                      'read s_rocks_desert_collection_01.cdae', 'unpack', 'read s_rocks_desert_collection_02.cdae',
                      'unpack', 'read s_rocks_desert_collection_03.cdae', 'unpack'],
            'warm': ['open Utah.zip', 'open johnson_valley.zip', 'check utah_boulder_1.cdae',
                     'check utah_boulder_3.cdae', 'check utah_boulder_5.cdae', 'check utah_rock_big_2_b.cdae',
                     'check utah_rock_big_2_d.cdae', 'check s_rocks_desert_collection_01.cdae',
                     'check s_rocks_desert_collection_02.cdae', 'check s_rocks_desert_collection_03.cdae'],
            'kept': True,
            'repaired as at first': True},
 'ground': {'files': {'ao.data.dds': '0999d8fff3b569c4',
                      'detail.data.dds': '445c03bdda7857f6',
                      'normal.dds': '6d0e761ed0dbe131',
                      'roughness.data.dds': '175001e947dbe4b6',
                      'sources.json': 'e4a2df8afddc9913'},
            'first': ['open terrain.zip', 'read t_dirt_rocky_nm.normal.dds', 'read t_dirt_rocky_b.png',
                      'read t_dirt_rocky_ao.png', 'read t_dirt_rocky_r.png', 'ground maps'],
            'warm': ['open terrain.zip'],
            'kept': True,
            'repaired as at first': True},
 'contact': {'files': {'ao.data.dds': 'd5364c3914a755ae',
                       'contact.materials.json': '4796f047df18fd65',
                       'coverage.data.dds': '434e1981bbf94bb4',
                       'normal.dds': '6d0e761ed0dbe131',
                       'roughness.data.dds': 'a24d323a9b97f662',
                       'source.color.dds': '3f0284af0bd075ea',
                       'sources.json': '4f5b2cbb5401a681',
                       'threshold.data.dds': '342a783d82b234e9'},
             'first': ['open terrain.zip', 'read t_dirt_rocky_b.color.dds', 'read t_dirt_rocky_nm.normal.dds',
                       'read t_dirt_rocky_ao.data.dds', 'read t_dirt_rocky_r.data.dds', 'read t_dirt_rocky_h.png',
                       'contact maps', 'read t_dirt_rocky_b.png', 'colour'],
             'warm': ['open terrain.zip'],
             'kept': True,
             'repaired as at first': True},
 'bound': [[682, 'utah_rocks_b']],
 'unknown material': ['ValueError', 'unsupported compiled cliff model materials or compression'],
 'no material': ['ValueError', 'unsupported compiled cliff model materials or compression'],
 'without a binding': ['ValueError', 'compiled cliff model material bindings missing'],
 'compressed': ['ValueError', 'unsupported compiled cliff model materials or compression'],
 'cut': ['CdaeError', '']}


def python_slots(plain):
    """The loop model_slots had before PR #2434."""
    names = {m["name"] for m in cdae.decode(plain)["materials"]}
    _, offset = cdae.unpack_one(plain, 8)
    slots = []
    while offset < len(plain):
        value, end = cdae.unpack_one(plain, offset)
        if isinstance(value, str) and value in names:
            slots.append([end - len(value) + 1, value])
        offset = end
    return slots


@unittest.skipUnless(NEW, "needs an earthfast with STOCK_ASSETS_ABI 2 (743)")
class AgainstTheOldCodeTest(unittest.TestCase):
    maxDiff = None

    def same(self, *names):
        for name in names:
            with self.subTest(name):
                self.assertEqual(SCENES[name](), RECORDED[name])

    def test_every_scene_is_recorded(self):
        self.assertEqual(list(SCENES), list(RECORDED))

    def test_the_same_files_from_the_same_reads(self):
        """models.json and sources.json too: another key order or cacheKey would build every player's assets again."""
        self.same("models", "ground", "contact")

    def test_shapes_whose_materials_cannot_be_bound(self):
        self.same("bound", "unknown material", "no material", "without a binding", "compressed", "cut")

    def test_the_slots_of_the_python_loop(self):
        two = dict(material=["utah_rocks_b", "rocks_desert_ca"], tri_materials=[0, 1])
        # (three vertices' colours that spell a material's name inside a buffer, and its name as the object's too)
        spelled = np.frombuffer(b"utah_rocks_b", np.uint8).reshape(3, 4)
        shapes = {
            "one": (1, dict(material="utah_rocks_b")),
            "two materials": (2, two),
            "repeated": (2, dict(material="utah_rocks_b", object_name="utah_rocks_b")),
            "repeated, two materials": (3, dict(two, object_name="rocks_desert_ca")),
            "in a buffer": (1, dict(material="utah_rocks_b", colors=spelled)),
            "with collision": (1, dict(material="lod_vertcol", collisions=[(CORNERS, [[0, 1, 2]], None)])),
        }
        for name, (count, how) in shapes.items():
            tris = [[0, 1, 2]] * (2 if "tri_materials" in how else 1)
            for packed in (False, True):
                with self.subTest(name, packed=packed):
                    data = cdae.encode(CORNERS, tris, packed=packed, **how)
                    self.assertEqual(cdae.is_packed(data), packed)
                    plain = bytes(fast._ef.cdae_unpack(data))
                    if name == "in a buffer":
                        self.assertEqual(plain.count(b"utah_rocks_b"), 2)
                    want = python_slots(plain)
                    self.assertEqual(len(want), count)
                    self.assertEqual(cliffstock.model_slots(plain), want)

    def test_nothing_waits_under_a_native_call(self):
        """Archives and encoders are Python's: with one of them under a Rust frame the exit waits for it."""
        real = cliffstock._stock_native()
        for kind in KINDS:
            with self.subTest(kind), tempfile.TemporaryDirectory(prefix="stockwaits-") as root:
                stock, called = Stock(root), []

                class Kernel:
                    def __getattr__(self, name):
                        value = getattr(real, name)
                        if not callable(value) or isinstance(value, type):
                            return value

                        def call(*args):
                            called.append(name)
                            stock.inside = name
                            try:
                                return value(*args)
                            finally:
                                stock.inside = None
                        return call

                with mock.patch.object(cliffstock, "_stock_native", Kernel):
                    self.assertEqual(stock.prepare(kind)[0], RECORDED[kind]["files"])
                    stock.prepare(kind)
                self.assertEqual((called.count("stock_cached"), called.count("stock_publish")), (2, 1))


@unittest.skipUnless(fast.AVAILABLE, "needs earthfast")
class InterfaceTest(unittest.TestCase):
    def test_another_interface_is_refused(self):
        """One line per kind and no folder; the module before PR #2434 had STOCK_ASSETS_ABI 1."""
        for kind, prepare in KINDS.items():
            for abi in (1, 3):
                with self.subTest(kind, abi=abi), tempfile.TemporaryDirectory(prefix="stockwaits-") as root:
                    stock = Stock(root)
                    with mock.patch.object(fast._ef, "STOCK_ASSETS_ABI", abi, create=True):
                        self.assertIsNone(prepare(stock.game, stock.user, enabled=True, native=stock.encoder,
                                                  diagnostic=stock.said.append))
                    self.assertEqual(len(stock.said), 1)
                    self.assertIn(cliffstock._RECIPES[kind][1] + " unavailable", stock.said[0])
                    self.assertIn("needs STOCK_ASSETS_ABI 2", stock.said[0])
                    self.assertEqual(stock.log, [])
                    self.assertFalse(stock.user.exists())

    @unittest.skipIf(getattr(fast._ef, "VERSION", 0) < 743, "needs a native module of 743 or newer")
    def test_module_743_has_the_interface(self):
        """A 743 built without PR #2434 passes the version check: it must not turn the tests above into skips."""
        self.assertTrue(NEW)
        self.assertFalse(hasattr(fast._ef, "stock_prepare"))


if __name__ == "__main__":
    if OLD:
        print("RECORDED = " + pprint.pformat({name: scene() for name, scene in SCENES.items()}, width=119,
                                             sort_dicts=False, compact=True))
    else:
        unittest.main()
