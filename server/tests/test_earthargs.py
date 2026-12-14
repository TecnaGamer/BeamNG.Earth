"""earthargs: earthd's one option table (tq259 round 7, design review r259g F5). The supervisors parse with LIGHT,
copies of earthd's values: equal to earthd.parser_spec()'s here, or a supervisor accepts what earthd refuses."""
import argparse
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER = HERE.parent
sys.path.insert(0, str(SERVER))

import earthargs  # noqa: E402


def table(ap):
    """The parser's options: everything argparse acts on but the converter functions' identity."""
    return [(tuple(a.option_strings), a.dest, a.nargs, a.const, a.default, tuple(a.choices) if a.choices else None,
             type(a).__name__, a.required, getattr(a.type, "__name__", a.type)) for a in ap._actions]


class SpecParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        argv, sys.argv = sys.argv, ["earthd"]
        try:
            import earthd
        finally:
            sys.argv = argv
        cls.earthd = earthd
        cls.real = earthd.parser_spec()

    def test_light_values_equal_earthds(self):
        light = vars(earthargs.LIGHT)
        self.assertEqual(set(light), set(vars(self.real)))
        for key, value in vars(self.real).items():
            if key in ("default_chain", "cache_dir", "parse_chain", "parse_cache_cap"):
                continue        # (environment- and settings-dependent defaults; converters below)
            with self.subTest(key=key):
                self.assertEqual(light[key], value)

    def test_converters_equal_earthds(self):
        import cache
        import imagery
        self.assertEqual(earthargs.IMAGERY_SOURCES, tuple(imagery.SOURCES))
        self.assertEqual(earthargs.IMAGERY_RETIRED, tuple(imagery.RETIRED))
        self.assertEqual(earthargs.MAX_CAP_GB, cache.MAX_CAP_GB)
        for text in ("off", "naip", "NAIP, usgs", "eox2023", "eox2023,naip", "", ",", "nope", "naip,nope", " Off "):
            with self.subTest(chain=text):
                self.assertEqual(self.outcome(earthargs.light_parse_chain, text),
                                 self.outcome(imagery.parse_chain, text))
        for text in ("0", "12.5", "-1", "1e6", "1e7", "nan", "inf", "x", ""):
            with self.subTest(cap=text):
                self.assertEqual(self.outcome(earthargs.light_parse_cache_cap, text),
                                 self.outcome(self.earthd.parse_cache_cap, text))

    @staticmethod
    def outcome(fn, text):
        try:
            return ("ok", fn(text))
        except (ValueError, TypeError, argparse.ArgumentTypeError):
            return ("refused",)

    def test_light_parser_is_earthds_table(self):
        home = "/home/x"
        light = table(earthargs.build_parser(earthargs.LIGHT, home))
        real = table(earthargs.build_parser(self.real, home))
        self.assertEqual(len(light), len(real))
        for x, y in zip(light, real):
            if x[1] in ("imagery", "cache_dir", "cache_cap"):
                self.assertEqual(x[:4], y[:4])      # (defaults and converters: above)
                continue
            self.assertEqual(x, y)

    def test_earthd_main_uses_the_shared_table(self):
        import inspect
        src = inspect.getsource(self.earthd.main)
        self.assertIn("earthargs.build_parser(parser_spec(), home)", src)
        self.assertNotIn("add_argument", src, "no option of earthd's own outside the shared table")


if __name__ == "__main__":
    unittest.main()
