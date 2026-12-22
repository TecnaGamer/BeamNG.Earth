"""earthd's command line: its one option table (build_parser), shared by earthd.main and both supervisors (launcher.py,
start.py: launcher.server_command), so the folder a start serves, its port and whether earthd takes its options at all
come from the same parser earthd runs (tq259 round 7, design review r259g F5: a shadow table of names and arities took
"--port bad --user-dir B", which earthd refuses).

The option table lives in native/earthfast/src/server_flags/schema.rs. Pass a Spec to supply dynamic defaults,
choices and converters for --imagery and --cache-cap. The supervisors use LIGHT so they can parse before NumPy
or planning imports. test_earthargs compares LIGHT with earthd.parser_spec on every run."""
import argparse
from functools import cache
import os
import sys
from types import SimpleNamespace


@cache
def _flags():
    # fast imports NumPy. The supervisors have not yet split the CPU cores.
    message = "server options need SERVER_FLAGS_ABI 1: rebuild with python3 tools/build_native.py"
    try:
        import earthfast
    except ImportError as e:
        raise RuntimeError(message) from e
    if getattr(earthfast, "VERSION", 0) < 703 or getattr(earthfast, "SERVER_FLAGS_ABI", None) != 1:
        raise RuntimeError(message)
    return earthfast.ServerFlags


def parse_tex_px(text):
    return _flags().texture(text)


def parse_tex_list(text):
    return _flags().textures(text)


def parse_radii(text):
    # Leave float conversion and iterable unpacking to argparse's host, so
    # a third invalid token and a wrong token count keep distinct errors.
    r2, r1 = (float(v) for v in text.split(","))
    return _flags().radii(r2, r1)


# The supervisors' copies of earthd's values (test_earthargs: equal to earthd.parser_spec()'s, or the test fails)
IMAGERY_SOURCES = (
    'usgs', 'eox2016', 'naip', 'naipusda', 'md6in', 'bngs2', 'bngs2fine', 'bngaer', 'ct2023', 'ma2025',
    'dc2025', 'indiana', 'ohio', 'ncarolina', 'penn', 'virginia', 'newyork', 'newjersey', 'delaware', 'vermont',
    'swiss', 'france', 'pt_dgt2021', 'pt_dgt2018', 'spain', 'netherlands', 'luxembourg', 'austria',
    'it_bolzano', 'it_pcn', 'poland', 'czechia', 'estonia', 'flanders', 'de_bayern', 'de_nrw', 'de_bw',
    'de_nds', 'de_berlin', 'de_hessen', 'japan', 'hongkong', 'au_nsw', 'au_tas', 'ontario', 'bcortho')
IMAGERY_RETIRED = ("eox2023",)
MAX_CAP_GB = 1e6            # cache.MAX_CAP_GB


def parse_chain(text, sources, retired):
    return _flags().imagery(text, sources, retired)


def light_parse_chain(text):
    return parse_chain(text, IMAGERY_SOURCES, IMAGERY_RETIRED)


def parse_cache_cap(text, maximum):
    return _flags().cache_cap(text, maximum)


def light_parse_cache_cap(text):
    return parse_cache_cap(text, MAX_CAP_GB)


LIGHT = SimpleNamespace(
    block_sizes=(1024, 2048), colormatch_modes=("off", "s2"), deshadow_modes=("off", "lambert", "full"),
    cell_counts=(32, 64), far_formats=("cdae", "dae"), near_visuals=("mesh", "terrain", "detail"),
    detail_ring_m=128.0, hysteresis=0.25, radius=80000.0, sse_tau_px=0.0, default_chain=None, nice=10,
    cli_duty=0.25, retex_rate=8.0, road_processes=2, route_ahead_max_m=3000.0, cache_dir=None, status_interval=0.0,
    tex_far=256, tex_near=256, workers=3, default_cap_gb=20.0, mesh_layout=("mesh", "detail"), terrain_block=2048,
    parse_chain=light_parse_chain, parse_cache_cap=light_parse_cache_cap)
# (default_chain and cache_dir: earthd's depend on its environment and the settings page; a supervisor's parse never
# uses either default, and argparse converts only string defaults)


UPLOADS_ENV = "BNGEARTH_UPLOADS"     # "on"/"off": earthd's reports_allowed for this start, published before any worker


def reports_allowed(telemetry, offline, env):
    """earthd's rule for whether a server sends anything to the project's servers at all (usage reports, on-demand
    aerial build requests): --telemetry on, not --offline, no CI, BNE_TELEMETRY not off in env (its environment). The
    welcome page's choice still gates every report. One copy for earthd (telemetry_on, UPLOADS_ENV), its workers
    (aerialpacks.consent reads UPLOADS_ENV) and the supervisors' Telemetry line (tq259 round 8, Codex r259j #8)."""
    return _flags().reports_allowed(telemetry, offline, env)


def layout_problem(args, spec):
    """earthd's refusal text for options the terrain layout cannot take (--cells 64, a --block other than its frozen
    one, --horizon without --near-visual mesh/detail), else None. Pure, on earthd's parsed options raw (None = not
    given) or resolved (earthd.resolve_*: terrain mode resolves to 32 cells, its block, no horizon), so earthd.run and
    the supervisors' parse (launcher.server_profile) refuse the same commands with the same text before anything is
    fetched, cleared or installed (tq259 round 8, Codex r259j #3)."""
    return _flags().layout_problem(args, spec)


def build_parser(spec, home=None, parser_class=argparse.ArgumentParser):
    """earthd's ArgumentParser over spec (earthd.parser_spec() or LIGHT)."""
    home = os.path.expanduser("~") if home is None else home
    ap = parser_class(description="BeamNG.Earth companion server")
    user_dir = (os.path.join(os.environ.get("LOCALAPPDATA", home), "BeamNG", "BeamNG.drive", "current")
                if sys.platform == "win32" else os.path.join(home, ".local/share/BeamNG/BeamNG.drive/current"))
    cache_dir = spec.cache_dir or os.path.join(home, ".cache/beamng-earth")
    _flags().configure(ap, spec, user_dir, cache_dir, os.environ.get("BNE_REGIONAL_POLES", "europe"),
                       (parse_tex_px, parse_tex_list, parse_radii, argparse.BooleanOptionalAction))
    return ap
