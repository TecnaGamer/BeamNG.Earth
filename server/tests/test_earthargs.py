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


class FlagTest(unittest.TestCase):
    def test_live_spec_defaults_and_parser_actions(self):
        spec = earthargs.SimpleNamespace(**vars(earthargs.LIGHT))
        spec.cache_dir = "/my/cache"
        spec.default_cap_gb = 12.75
        spec.route_ahead_max_m = 9500.
        ap = earthargs.build_parser(spec, "/home/player")
        args = ap.parse_args(["--no-horizon", "-v", "--tex", "16,32,２５６"])
        self.assertEqual(args.cache_dir, spec.cache_dir)
        self.assertEqual(args.route_prefetch_km, 9.5)
        self.assertEqual(args.telemetry, "off")
        self.assertIs(args.horizon, False)
        self.assertIs(args.verbose, True)
        self.assertEqual(args.tex, (16, 32, 256))
        self.assertIn("12.75", ap.format_help())

    def test_converters_keep_error_types_and_source_order(self):
        self.assertEqual(earthargs.light_parse_chain("NAIP, eox2023,,usgs,NAIP"), ("naip", "usgs", "naip"))
        with self.assertRaises(ValueError) as error:
            earthargs.light_parse_chain("bad,naip, WRONG,bad")
        self.assertIn("['bad', 'wrong', 'bad']", str(error.exception))
        with self.assertRaises(argparse.ArgumentTypeError):
            earthargs.parse_tex_list("16,12,x")
        with self.assertRaises(ValueError):
            earthargs.parse_tex_list("16,x,12")
        with self.assertRaises(argparse.ArgumentTypeError):
            earthargs.parse_radii("nan,1")

    def test_consent_short_circuits_before_environment(self):
        self.assertIs(earthargs.reports_allowed("off", False, None), False)
        self.assertIs(earthargs.reports_allowed("on", True, None), False)
        self.assertIs(earthargs.reports_allowed("on", False, {"CI": "1", "BNE_TELEMETRY": None}), False)
        self.assertIs(earthargs.reports_allowed("on", False, {"BNE_TELEMETRY": "False"}), False)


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
