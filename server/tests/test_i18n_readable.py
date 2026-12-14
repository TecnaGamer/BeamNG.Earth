"""One definition of "readable" catalog text for both runtimes (Codex r2 finding 1 on #1484 slice a): Lua's
i18n.readable and Vue's i18nCore readable must agree on EVERY code point 0..0x10FFFF (surrogates excluded), both on
"is a letter or digit that shows" and on "is blank" (invisible or a space: dropped before a text is compared with its
own key, finding 2). Lua runs in LuaJIT through lupa, the Vue module in Node; both read the tables that
tools/gen_i18n_readable.mjs generates from Node's Unicode data, and those files must be what it generates today
(checked when this Node has the files' Unicode version; Python's unicodedata has no Default_Ignorable_Code_Point).

Run: cd server && python -m unittest tests.test_i18n_readable (the quality gate runs it)."""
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
GATE = os.environ.get("BNGE_QUALITY_GATE") == "1"

# Both sides print "<readable ranges>|<blank ranges>", each range "first-last" (decimal), comma separated.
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
  .. ranges(function(s) return not i18n.readable('a' .. s, 'a') end)
"""

NODE = r"""
const { readable } = await import(process.argv[1])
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
process.stdout.write(ranges(s => readable(s)) + "|" + ranges(s => !readable("a" + s, "a")))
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
        for name, left, right in (("readable", lua[0], js[0]), ("blank", lua[1], js[1])):
            with self.subTest(name):
                self.assertEqual(parse(left), parse(right))

    def test_the_rule(self):
        readable, blank = (parse(part) for part in lua_ranges().split("|"))

        def within(table, cp):
            return any(first <= cp <= last for first, last in table)

        for cp in (0x30, 0x41, 0x7A, 0x141, 0x65E5, 0x41F, 0x645, 0xAC00, 0xFF10, 0x2167):
            self.assertTrue(within(readable, cp), hex(cp))
        # (finding 1: U+30FB KATAKANA MIDDLE DOT is punctuation, U+3099 a combining mark; the Hangul fillers are \p{L}
        # letters that show nothing; U+200B, U+00AD, U+FEFF invisible; spaces and symbols)
        for cp in (0x30FB, 0x3099, 0x3164, 0x115F, 0x1160, 0xFFA0, 0x200B, 0xAD, 0xFEFF, 0x20, 0x3000, 0x2014, 0x2026,
                   0x1F642, 0x2800, 0xE000, 0xD800):
            self.assertFalse(within(readable, cp), hex(cp))
        for cp in (0x200B, 0xAD, 0xFEFF, 0x3164, 0x20, 0x09, 0xA0, 0x3000, 0x2060, 0xE0001):
            self.assertTrue(within(blank, cp), hex(cp))
        for cp in (0x41, 0x2E, 0x30FB, 0x3099):
            self.assertFalse(within(blank, cp), hex(cp))


class Generated(unittest.TestCase):
    def test_the_committed_tables_are_what_the_generator_writes(self):
        run = subprocess.run([node(), str(GENERATOR), "--check"], capture_output=True, text=True, timeout=300)
        if run.returncode == 2:
            self.skipTest(run.stdout.strip())
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
