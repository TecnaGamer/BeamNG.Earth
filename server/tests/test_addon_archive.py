"""A downloaded mod zip that someone else made: what addons.check_mod_zip answers for hostile names and damaged files,
and what addonrun.mod_code lists from it. Python opens, tests and reads the archive; the native module gets names and
answers only (.agents/skills/port-module/SKILL.md, step 4)."""
import io
import json
import os
import struct
import sys
import tempfile
import tracemalloc
import unittest
import warnings
import zipfile
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import addonrun  # noqa: E402
import addons  # noqa: E402

CODE = "lua/ge/extensions/m/a.lua"
OK = ""
NOT_ZIP = "the downloaded file is not a zip (deleted)"
DAMAGED = "the downloaded file is a damaged zip (deleted)"
EMPTY = "the downloaded zip is empty (deleted)"
UNSAFE = "the downloaded zip has unsafe file names (deleted)"
LAYOUT = "the downloaded zip is not laid out as a BeamNG mod (deleted)"


def make_zip(files, method=zipfile.ZIP_DEFLATED):
    """The bytes of a zip with exactly these names, also ones ZipInfo would clean or refuse."""
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")         # (duplicate names)
        with zipfile.ZipFile(buf, "w") as z:
            for name, data in files:
                info = name
                if isinstance(name, str):
                    info = zipfile.ZipInfo("x")
                    info.filename = name
                info.compress_type = method
                z.writestr(info, data)
    return buf.getvalue()


def names(*more):
    return make_zip([(n, b"x") for n in more])


def patched(offset, value):
    """A good zip with one header field changed in both places: at offset in the local header, + 2 in the directory."""
    raw = bytearray(names(CODE))
    raw[offset] = value
    raw[raw.index(b"PK\1\2") + offset + 2] = value
    return bytes(raw)


def bad_crc():
    raw = bytearray(make_zip([(CODE, b"plain text")], zipfile.ZIP_STORED))
    raw[raw.index(b"plain text")] ^= 1
    return bytes(raw)


def symlink():
    info = zipfile.ZipInfo("lua/link")
    info.create_system, info.external_attr = 3, 0o120777 << 16
    return make_zip([(CODE, b"x"), (info, b"/etc/passwd")])


def unicode_path(name):
    """lua/ok.txt with a Unicode Path extra field that says another name."""
    info = zipfile.ZipInfo("lua/ok.txt")
    field = struct.pack("<BL", 1, zlib.crc32(b"lua/ok.txt")) + name
    info.extra = struct.pack("<HH", 0x7075, len(field)) + field
    return make_zip([(CODE, b"x"), (info, b"x")])


# (what it is, the file's bytes, check_mod_zip's answer)
HOSTILE = [
    ("a good mod", names(CODE), OK),
    ("no zip", b"nope", NOT_ZIP),
    ("an empty file", b"", NOT_ZIP),
    ("cut off", names(CODE)[:-9], NOT_ZIP),
    ("a name that is not UTF-8", names("lua/\u00e9\u00e9.lua").replace("\u00e9".encode(), b"\xff\xfe"), NOT_ZIP),
    ("bytes before the zip", b"MZ" * 50 + names(CODE), OK),
    ("no entries", names(), EMPTY),
    ("wrong CRC", bad_crc(), DAMAGED),
    ("encrypted", patched(6, 1), DAMAGED),
    ("unknown compression", patched(8, 77), DAMAGED),
    ("parent folder", names(CODE, "../e"), UNSAFE),
    ("parent folder, backslash", names(CODE, "ui\\..\\e"), UNSAFE),
    ("parent folder inside", names(CODE, "ui/a/../../../e"), UNSAFE),
    ("parent folder last", names(CODE, "ui/.."), UNSAFE),
    ("parent folder first of all", names("../e", CODE), UNSAFE),
    ("parent folder under a game folder", names("lua/../../e"), UNSAFE),
    ("absolute", names(CODE, "/e"), UNSAFE),
    ("absolute under a game folder's name", names("/lua/e"), UNSAFE),
    ("absolute, backslash", names(CODE, "\\e"), UNSAFE),
    ("network share", names(CODE, "\\\\srv\\e"), UNSAFE),
    ("drive", names(CODE, "C:/e"), UNSAFE),
    ("drive, backslash", names(CODE, "C:\\e"), UNSAFE),
    ("drive, relative", names(CODE, "C:e"), UNSAFE),
    ("alternate data stream", names(CODE, "ui/a.txt:s"), UNSAFE),
    ("unsafe and no game folder", names("Mod/x", "../e"), UNSAFE),
    ("dots that are a name", names(CODE, "ui/...", "ui/a..b", "ui/..a/b"), OK),
    ("backslashes only", names("lua\\ge\\extensions\\m\\b.lua"), OK),
    ("inside a folder", names("Mod/lua/x.lua"), LAYOUT),
    ("a file at the top", names("README.md"), LAYOUT),
    ("a game folder's name alone", names("lua"), LAYOUT),
    ("a longer folder name", names("luas/x.lua"), LAYOUT),
    ("another case", names("Lua/x.lua"), LAYOUT),
    ("the folder's entry alone", names("lua/"), OK),
    ("a game folder among others", names("README.md", "docs/x", "flowEditor/x"), OK),
    # accepted, as before the port: the game mounts the zip, nothing here unpacks it
    ("dots and a space", names(CODE, "ui/.. /e"), OK),
    ("reserved Windows names", names(CODE, "ui/CON.txt", "ui/nul"), OK),
    ("trailing dot and space", names(CODE, "ui/a.", "ui/a "), OK),
    ("the same name twice", names(CODE, CODE), OK),
    ("names equal but for case", names(CODE, "LUA/GE/extensions/m/A.lua"), OK),
    ("symbolic link", symlink(), OK),
]


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="addonzip_")
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, "m.zip")

    def write(self, data):
        with open(self.path, "wb") as f:
            f.write(data)
        return self.path


class HostileZipTest(ArchiveTest):
    def test_the_answers(self):
        for what, data, answer in HOSTILE:
            with self.subTest(what):
                self.assertEqual(addons.check_mod_zip(self.write(data)), answer)

    def test_every_game_folder_is_a_mods_top(self):
        for top in ("lua", "ui", "scripts", "vehicles", "levels", "art", "gameplay", "settings", "mods_data",
                    "campaigns", "core", "flowEditor", "locales"):
            with self.subTest(top):
                self.assertEqual(addons.check_mod_zip(self.write(names(top + "/x"))), OK)

    def test_a_name_from_the_unicode_path_field(self):
        self.write(unicode_path(b"../../evil"))
        with zipfile.ZipFile(self.path) as z:
            if "../../evil" not in z.namelist():
                self.skipTest("this Python's zipfile does not read the field")
        self.assertEqual(addons.check_mod_zip(self.path), UNSAFE)

    def test_no_file(self):
        self.assertEqual(addons.check_mod_zip(os.path.join(self.dir, "none.zip")), NOT_ZIP)

    def test_the_native_call_gets_the_names_of_a_tested_and_closed_archive(self):
        self.write(names(CODE, "ui\\x"))
        done = []
        tested, closed = zipfile.ZipFile.testzip, zipfile.ZipFile.close

        def testzip(z):
            done.append("tested")
            return tested(z)

        def close(z):
            done.append("closed")
            return closed(z)
        kernel = mock.Mock(spec=["addon_check_names"])
        kernel.addon_check_names.side_effect = lambda got: done.append(got) or "its answer"
        with mock.patch.object(addonrun, "archive_kernel", return_value=kernel), \
                mock.patch.object(zipfile.ZipFile, "testzip", testzip), \
                mock.patch.object(zipfile.ZipFile, "close", close):
            self.assertEqual(addons.check_mod_zip(self.path), "its answer")
        self.assertEqual(done[:2], ["tested", "closed"])
        self.assertEqual([n.replace("\\", "/") for n in done[2]], [CODE, "ui/x"])
        self.assertTrue(all(type(n) is str for n in done[2]))

    def test_a_damaged_archives_names_are_not_judged(self):
        kernel = mock.Mock(spec=["addon_check_names"])
        with mock.patch.object(addonrun, "archive_kernel", return_value=kernel):
            self.assertEqual(addons.check_mod_zip(self.write(bad_crc())), DAMAGED)
            self.assertEqual(addons.check_mod_zip(self.write(b"nope")), NOT_ZIP)
        kernel.addon_check_names.assert_not_called()


class ModCodeListTest(ArchiveTest):
    NOTHING = {"extensions": [], "modules": [], "overrides": 0, "ui": False, "vehicle": False, "manifest": None}

    def code(self, data, game=None):
        return addonrun.mod_code(self.write(data), game)

    def test_not_a_zip(self):
        for data in (b"", b"nope", names(CODE)[:-9]):
            for game in (None, "", self.dir):
                self.assertEqual(self.code(data, game), self.NOTHING)

    def test_without_the_games_folder_its_stock_names_decide(self):
        data = names("lua\\ge\\extensions\\m\\b.lua", "lua/ge/extensions/m/../core/x.lua",
                     "lua/ge/extensions/core/x.lua", "lua/ge/extensions/core.lua", "lua/ge/extensions/cores/x.lua",
                     "lua/ge/extensions/BeamNGEarth/x.lua", "lua/ge/extensions/beamngearth_y.lua",
                     "lua/ge/extensions/m/readme.txt", "lua/ge/other.lua",
                     "x/lua/ge/extensions/z.lua")
        for game in (None, ""):
            self.assertEqual(self.code(data, game), dict(self.NOTHING, extensions=["m_b", "cores_x"],
                                                         modules=["m/b", "cores/x"], overrides=2))

    def test_the_games_folder_decides_when_it_is_known(self):
        game = os.path.join(self.dir, "game")
        for own in ("m/b", "beamngEarth"):
            p = os.path.join(game, "lua", "ge", "extensions", *(own + ".lua").split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").close()
        got = self.code(names("lua\\ge\\extensions\\m\\b.lua", "lua/ge/extensions/m/b.lua",
                              "lua/ge/extensions/core/x.lua", "lua/ge/extensions/beamngEarth.lua",
                              "lua/ge/extensions/beamngEarth_z.lua",
                              "lua/ge/extensions/x/../m/b.lua"), game)
        self.assertEqual(got, dict(self.NOTHING, extensions=["core_x"], modules=["core/x"], overrides=3))

    def test_a_known_folder_without_the_files_is_not_an_unknown_one(self):
        game = os.path.join(self.dir, "empty game")
        os.makedirs(game)
        got = self.code(names("lua/ge/extensions/core/x.lua"), game)
        self.assertEqual(got, dict(self.NOTHING, extensions=["core_x"], modules=["core/x"]))

    def test_more_names_than_are_sent(self):
        got = self.code(make_zip([(f"lua/ge/extensions/m/{i}.lua", b"") for i in range(6001)] +
                                 [("lua/ge/extensions/core/z.lua", b""), ("ui/x", b""), ("vehicles/x", b"")],
                                 zipfile.ZIP_STORED))
        self.assertEqual((len(got["extensions"]), len(got["modules"])), (6000, 6000))
        self.assertEqual((got["extensions"][0], got["modules"][-1]), ("m_0", "m/5999"))
        self.assertEqual((got["overrides"], got["ui"], got["vehicle"]), (1, True, True))

    def test_the_manifest(self):
        limit = 64 * 1024
        for what, raw, want in (
                ("an object", b'{"options": []}', {"options": []}),
                ("at the limit", b" " * (limit - 2) + b"{}", {}),
                ("past the limit", b" " * (limit - 1) + b"{}", None),
                ("a list", b"[]", None),
                ("no JSON", b"{", None),
                ("nothing", b"", None),
                ("a byte order mark", b"\xef\xbb\xbf{}", None),
                ("not UTF-8", b'{"a": "\xe9"}', None),
                ("UTF-16", '{"a": 1}'.encode("utf-16"), None),
                ("nested too deep", b"[" * 60000, None)):
            with self.subTest(what):
                got = self.code(make_zip([(CODE, b"x"), (addons.MANIFEST, raw)]))
                self.assertEqual(got, dict(self.NOTHING, extensions=["m_a"], modules=["m/a"], manifest=want))
        got = self.code(make_zip([(addons.MANIFEST, b'{"a": 1}'), (addons.MANIFEST, b'{"a": 2}')]))
        self.assertEqual(got["manifest"], {"a": 2}, "of two the last one")
        got = self.code(make_zip([("sub/" + addons.MANIFEST, b"{}")]))
        self.assertIsNone(got["manifest"], "only the top one is the mod's")

    def test_a_manifest_bomb_is_not_unpacked_whole(self):
        size = 64 << 20
        self.write(make_zip([(CODE, b"x"), (addons.MANIFEST, b" " * size)]))
        self.assertLess(os.path.getsize(self.path), 1 << 20)
        kernel = mock.Mock(spec=["addon_mod_code"])
        with mock.patch.object(addonrun, "archive_kernel", return_value=kernel):
            tracemalloc.start()
            try:
                addonrun.mod_code(self.path)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        self.assertLess(peak, size // 8)
        kernel.addon_mod_code.assert_called_once_with([CODE, addons.MANIFEST], None, None)

    def test_the_native_calls_get_plain_values(self):
        game = os.path.join(self.dir, "game")
        p = os.path.join(game, "lua", "ge", "extensions", "m")
        os.makedirs(p)
        open(os.path.join(p, "a.lua"), "w").close()
        self.write(make_zip([(CODE, b"x"), ("lua/ge/extensions/n.lua", b"x"),
                             (addons.MANIFEST, json.dumps({"a": 1}).encode())]))
        kernel = mock.Mock(spec=["addon_code_files", "addon_mod_code"])
        kernel.addon_code_files.return_value = [CODE, "lua/ge/extensions/n.lua"]
        listed = [CODE, "lua/ge/extensions/n.lua", addons.MANIFEST]
        with mock.patch.object(addonrun, "archive_kernel", return_value=kernel):
            addonrun.mod_code(self.path, game)
        kernel.addon_code_files.assert_called_once_with(listed)
        kernel.addon_mod_code.assert_called_once_with(listed, {CODE}, {"a": 1})


if __name__ == "__main__":
    unittest.main()
