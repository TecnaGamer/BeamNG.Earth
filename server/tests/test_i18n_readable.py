"""One definition of the catalog text rules for both runtimes (Codex r2 finding 1, r3 findings 2 and 3 on #1484 slice
a): Lua's i18n.lua and Vue's i18nCore.js must agree on EVERY code point 0..0x10FFFF (surrogates excluded) for every rule
they share: readable (a letter or digit that shows), blank (shows nothing), the key comparison's strip (all but letters,
digits and ".", so nothing can disguise an untranslated key) and a language tag's trim (ASCII spaces). Lua runs in
LuaJIT through lupa, the Vue module in Node; both read the tables that tools/gen_i18n_readable.mjs generates from Node's
Unicode data, and those files must be what it generates today (checked when this Node has the files' Unicode version;
Python's unicodedata has no Default_Ignorable_Code_Point).

Run: cd server && python -m unittest tests.test_i18n_readable (the quality gate runs it)."""
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXTENSIONS = ROOT / "mod/beamng_earth/lua/ge/extensions"
CORE = ROOT / "mod/beamng_earth/ui/ui-vue/mods/beamngEarth/i18nCore.js"
GENERATOR = ROOT / "tools/gen_i18n_readable.mjs"
TABLES_JS = ROOT / "mod/beamng_earth/ui/ui-vue/mods/beamngEarth/i18nReadable.js"
TABLES_LUA = EXTENSIONS / "beamngEarth/i18nReadable.lua"
GATE = os.environ.get("BNGE_QUALITY_GATE") == "1"

# Both sides print, "|" separated, the code points that are: readable (a letter or digit that shows); blank (shows
# nothing: not visible); stripped when a text is compared with its key (all but letters, digits and "."); kept by a
# language tag's trim (as "<cp>en" still normalizes). Each range "first-last" (decimal), comma separated.
LUA = r"""
local i18n = require('beamngEarth/i18n')
local char, floor = string.char, math.floor
local function utf8(cp)
  if cp < 0x80 then return char(cp) end
  if cp < 0x800 then return char(0xC0 + floor(cp / 64), 0x80 + cp % 64) end
  if cp < 0x10000 then return char(0xE0 + floor(cp / 4096), 0x80 + floor(cp / 64) % 64, 0x80 + cp % 64) end
  return char(0xF0 + floor(cp / 262144), 0x80 + floor(cp / 4096) % 64, 0x80 + floor(cp / 64) % 64, 0x80 + cp % 64)
end
local function ranges(test)
  local out, start = {}, nil
  for cp = 0, 0x110000 do
    local on = cp <= 0x10FFFF and (cp < 0xD800 or cp > 0xDFFF) and test(utf8(cp))
    if on and not start then start = cp end
    if not on and start then out[#out + 1] = start .. '-' .. (cp - 1); start = nil end
  end
  return table.concat(out, ',')
end
return ranges(function(s) return i18n.readable(s) end) .. '|'
  .. ranges(function(s) return not i18n.visible(s) end) .. '|'
  .. ranges(function(s) return i18n.untranslated('a' .. s, 'a') end) .. '|'
  .. ranges(function(s) return i18n.normalize(s .. 'en') ~= '' end) .. '|'
  .. ranges(function(s) return i18n.normalize(s .. 'EN' .. s) == 'en' end)
"""

NODE = r"""
const { readable, visible, untranslated, normalizeLocale } = await import(process.argv[1])
function ranges(test) {
  const out = []
  let start = -1
  for (let cp = 0; cp <= 0x110000; cp++) {
    const on = cp <= 0x10ffff && (cp < 0xd800 || cp > 0xdfff) && test(String.fromCodePoint(cp))
    if (on && start < 0) start = cp
    if (!on && start >= 0) { out.push(start + "-" + (cp - 1)); start = -1 }
  }
  return out.join(",")
}
process.stdout.write([ranges(s => readable(s)), ranges(s => !visible(s)), ranges(s => untranslated("a" + s, "a")),
  ranges(s => normalizeLocale(s + "en") !== ""), ranges(s => normalizeLocale(s + "EN" + s) === "en")].join("|"))
"""


PREDICATES = ("readable", "blank", "key strip", "tag accepts", "tag trims")

# The generator's check() on given contents ({"js", "lua"} on stdin), printed (an exception is a failed run).
CHECK = r"""
const g = await import(process.argv[1])
let input = ""
for await (const chunk of process.stdin) input += chunk
const { js, lua } = JSON.parse(input)
console.log(g.check(js, lua))
"""


def node():
    path = shutil.which("node")
    if not path and not GATE:
        raise unittest.SkipTest("node is not installed")
    return path or "node"


def lua_ranges():
    try:
        from lupa import luajit21
    except ImportError:
        if GATE:
            raise
        print("test_i18n_readable: lupa is not installed (pip install lupa==2.8): the Lua side is NOT checked",
              file=sys.stderr)
        raise unittest.SkipTest("lupa is not installed: the Lua side is NOT checked")
    lua = luajit21.LuaRuntime()
    lua.globals().package.path = str(EXTENSIONS) + "/?.lua;" + lua.globals().package.path
    return lua.execute(LUA)


def node_ranges():
    run = subprocess.run([node(), "--input-type=module", "-e", NODE, CORE.as_uri()], capture_output=True,
                         text=True, encoding="utf-8", timeout=300)
    if run.returncode:
        raise AssertionError(run.stderr)
    return run.stdout


def parse(text):
    return [tuple(int(n) for n in item.split("-")) for item in text.split(",") if item]


class Agreement(unittest.TestCase):
    def test_lua_and_vue_agree_on_every_code_point(self):
        lua, js = lua_ranges().split("|"), node_ranges().split("|")
        self.assertEqual(len(lua), len(PREDICATES))
        self.assertEqual(len(js), len(PREDICATES))
        for name, left, right in zip(PREDICATES, lua, js):
            with self.subTest(name):
                self.assertEqual(parse(left), parse(right))

    def test_the_rule(self):
        readable, blank, strip, tag, trimmed = (parse(part) for part in lua_ranges().split("|"))

        def within(table, cp):
            return any(first <= cp <= last for first, last in table)

        for cp in (0x30, 0x41, 0x7A, 0x141, 0x65E5, 0x41F, 0x645, 0xAC00, 0xFF10, 0x2167):
            self.assertTrue(within(readable, cp), hex(cp))
        # (finding 1: U+30FB KATAKANA MIDDLE DOT is punctuation, U+3099 a combining mark; the Hangul fillers are \p{L}
        # letters that show nothing; U+200B, U+00AD, U+FEFF invisible; spaces and symbols)
        for cp in (0x30FB, 0x3099, 0x3164, 0x115F, 0x1160, 0xFFA0, 0x200B, 0xAD, 0xFEFF, 0x20, 0x3000, 0x2014, 0x2026,
                   0x1F642, 0x2800, 0xE000):
            self.assertFalse(within(readable, cp), hex(cp))
        # (r3 finding 2/3: U+2800 braille blank and NBSP show nothing; controls neither)
        for cp in (0x200B, 0xAD, 0xFEFF, 0x3164, 0x20, 0x09, 0xA0, 0x3000, 0x2060, 0xE0001, 0x2800, 0x01, 0x7F):
            self.assertTrue(within(blank, cp), hex(cp))
        # symbols and punctuation show: an ordinary translation may be only "%" or "°"
        for cp in (0x41, 0x2E, 0x25, 0xB0, 0x2192, 0x2014, 0x30FB, 0x3099):
            self.assertFalse(within(blank, cp), hex(cp))
        # the key comparison keeps letters, digits and "." only: anything else can never disguise a key
        for cp in (0x2800, 0x200B, 0xA0, 0x20, 0x21, 0x301, 0x3164, 0x2014):
            self.assertTrue(within(strip, cp), hex(cp))
        for cp in (0x2E, 0x41, 0x7A, 0x30, 0x141, 0x65E5):
            self.assertFalse(within(strip, cp), hex(cp))
        # a language tag is trimmed of ASCII spaces only (Lua's %s)
        for cp in (0x20, 0x09, 0x0A, 0x0B, 0x0C, 0x0D):
            self.assertTrue(within(tag, cp), hex(cp))
        for cp in (0xA0, 0x3000, 0xFEFF, 0x2028, 0x85):
            self.assertFalse(within(tag, cp), hex(cp))
        # (Codex r4 P3) "tag accepts" only says "<cp>en" parses, which cannot tell trimming "a" from accepting "aen":
        # the exact output of "<cp>EN<cp>" is "en" for the trimmed code points and for no other (a letter makes "aENa"
        # a different tag, so it is not "en")
        self.assertEqual(trimmed, [(9, 13), (32, 32)])
        self.assertTrue(within(tag, 0x61) and not within(trimmed, 0x61))


class Generated(unittest.TestCase):
    def test_the_committed_tables_are_what_the_generator_writes(self):
        run = subprocess.run([node(), str(GENERATOR), "--check"], capture_output=True, text=True, timeout=300)
        if run.returncode == 2:
            self.skipTest(run.stdout.strip())
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    # (Codex r3 finding 5 on #1484 slice a) a Windows checkout (core.autocrlf=true) must not fail the check: the
    # comparison ignores line endings, and .gitattributes pins LF for both files anyway
    def check(self, js, lua):
        run = subprocess.run([node(), "--input-type=module", "-e", CHECK, GENERATOR.as_uri()], capture_output=True,
                             text=True, encoding="utf-8", timeout=300, input=json.dumps({"js": js, "lua": lua}))
        if run.returncode:
            raise AssertionError(run.stderr)
        return int(run.stdout.strip().splitlines()[-1])

    def test_a_crlf_checkout_is_still_fresh(self):
        js, lua = (path.read_text(encoding="utf-8") for path in (TABLES_JS, TABLES_LUA))
        crlf = lambda text: text.replace("\n", "\r\n")
        result = self.check(crlf(js), crlf(lua))
        if result == 2:
            self.skipTest("this Node's Unicode version is not the files'")
        self.assertEqual(result, 0, "CRLF line endings are no change")
        self.assertEqual(self.check(crlf(js), crlf(lua.replace("readable = {", "readable = {\n    1, 1,", 1))), 1,
                         "a changed table is out of date")
        self.assertEqual(self.check(crlf(js.replace("export const UNICODE", "export const VERSION", 1)), crlf(lua)), 1,
                         "a file without its Unicode version is out of date, not unchecked")

    def test_both_files_are_checked_out_with_lf(self):
        # (the files as checked out: no CR in them. .gitattributes pins eol=lf, so a checkout that turns them to CRLF
        # is what this catches, without asking git: cafe's git on the agents' host has no check-attr, #836)
        for path in (TABLES_JS, TABLES_LUA):
            self.assertNotIn(b"\r", path.read_bytes(), f"{path.relative_to(ROOT)} is checked out with CRLF")
        self.assertEqual(sum(1 for line in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
                             if line.split()[:1] and line.split()[0].endswith(("i18nReadable.lua", "i18nReadable.js"))
                             and "eol=lf" in line.split()), 2, ".gitattributes pins both files to LF")


if __name__ == "__main__":
    unittest.main()
