"""The settings page's Experimental switches (the user, 2026-11-15: "add the toggles for the features that can only be
enabled via environment variables"; the French / European scenery as one of them): each one a setting of the mod's
settings file (settings/beamngEarth.json in the game's user folder: settings.lua SCHEMA, earthSettingsStore.js's
Experimental page) and the BNE_* build switches it stands for.

The switches are read when a module is imported (railways.RAIL_COLLIDE, roadsigns.ON, grading.GUARD_ON ...), in the
server's main process and in every worker process it starts, so a switch must be in the environment before the server
starts: launcher.start_server (the app) and start.py (a source install, run_server.sh / .bat) put env_for(...) into
the server's environment, never the server itself part way (a worker on, the main process off). A change on the page
holds from the next start of BeamNG.Earth.

Defaults: most switches off, and NOTHING added to the environment for a switch that is off; the switches of DEFAULT_ON
are on by default (a default-on switch adds its on-values unless the player's settings file of DEFAULT_ON_SINCE or newer
says false; an entry point without a settings file applies default_env()). Every BNE_*
variable set is in the cache keys (revisit.code_key / switches_key: the road plans, cell facts, road tiles, blocks;
decisions.vkey_doc: the shared decision archives, built with the default switches), so an "off" written out would make
other keys for the same world and lose the archives. A variable already in the environment (set by hand) is kept.
The switches proven to change no plan and no fact (revisit.PLAN_NEUTRAL, tests/test_plan_neutral.py) are left out of
the plans' and facts' keys and the archives' (revisit.plans_switches_key): with only those on, the archives still hold.
"""
from functools import cache
import json
import os

SETTINGS_FILE = ("settings", "beamngEarth.json")    # (cpupin.MOD_SETTINGS; the game writes it in lower case on Linux)

# (setting id, {variable: value when on}, the setting it needs on as well or None). The order is the page's.
FEATURES = (
    ("roadSigns", {"BNE_ROADSIGNS": "on"}, None),                         # roadsigns.ON
    ("expNlRoadSigns", {"BNE_NL_ROADSIGNS": "on"}, "roadSigns"),           # roadsigns.NL_ON (only with ON)
    # The road revamp's switches as one (the user, 2026-11-17: "if revamped roads arent enabled by default in the dev
    # builds yet make it a single experemental toggle"); each later revamp switch joins this set, not the page
    # (BNE_LEVEL_SPACING left out: on the 33-place ride corpus it made perth_915 and a5_underpass worse, 2026-11-17)
    ("expRoadRevamp", {"BNE_SPEED_TAPERS": "on", "BNE_DECK_K_SPEED": "on",
                       "BNE_FOOT_CLEAR": "on", "BNE_RAIL_LIFECYCLE": "on", "BNE_RACEWAY_DIG": "on",
                       "BNE_TUNNEL_ROAD_OVER": "on",
                       # the ski-ramp fixes (the clearance study's causes 1-3; BNE_UNDER_SPEED left out: no gain)
                       "BNE_FAST_DECK_ENDS": "on", "BNE_FAST_GAP": "on", "BNE_FAST_DECK_GROUND": "on",
                       # racetracks without street poles (BNE_POWER_YARDS left out: one open Codex high, feeders
                       # classified differently by the span and yard tiles)
                       "BNE_RACEWAY_PROPS": "on",
                       # railways at roads (the user's reports r61-r64, r80, r92)
                       "BNE_RAIL_ROAD_FIT": "on", "BNE_RAIL_SEAM_NATURAL": "on",
                       # rail bridges carried on over a motorway's lanes, no platform over a bridge's drop (PR #1556)
                       "BNE_RAIL_END_CLEAR": "on", "BNE_PLATFORM_ON_GROUND": "on",
                       # road revamp v2, "road shape first" (the user, 2026-11-19: "put them under revamped roads. Have
                       # that toggle include the latest and what would be the final roads"): vanilla-style cut and fill
                       # slopes with rocks and wall-foot skirts (P1a), decks that follow the road's curve and bank
                       # (P1b) and exits off bridges as one deck with their road (P2b, "sheet": builds on P1b's decks),
                       # (the surface overlay P1c and the new sidewalks P1d moved to their own toggles below, 2026-11-21:
                       # the wide corpus (193 places) found the overlay alone buried the road surface 2+ cm under terrain
                       # at Hong Kong and Chicago, and the sidewalks alone added kerb steps at Paris; the user: "Sure go
                       # ahead" on splitting them out so Revamped roads keeps what clearly helps)
                       "BNE_BATTER": "vanilla", "BNE_ROADSHAPE": "sheet",
                       # road surface v3 (2026-11-20: one continuous lane surface for motorways/trunks and their
                       # bridge decks; beats the sheet decks at all five probe sites, 0 m of parapet in a carriageway)
                       "BNE_ROADSURF_V3": "surface",
                       # the road system rewrite (BNE_ROADSYS, bridgerewrite/DESIGN.md; the user, 2026-11-24: "make sure
                       # the revamped roads toggle uses the updated rewritten roads"): decks from the road system's own
                       # surface faces with the deck ends' hand-over (M4), the mapped road areas (area:highway) as the
                       # carriageway edges and the OSM street tags' cross-sections (lanes, cycle, bus, parking strips)
                       "BNE_ROADSYS": "surface", "BNE_ROADSYS_AREAS": "on", "BNE_ROADSYS_XSEC": "on",
                       # roads as the lidar shows them (2026-12-22): their hills, height and cross slope (PR #1528 by
                       # S-moreo, whose own switch below does the country roads' cross slopes alone)
                       "BNE_ROAD_LIDAR": "on"}, None),
                       # (BNE_ROADSYS_TUNNELS, tunnel plan T1, stays out of this setting until its corpus gate passes:
                       # 2026-11-25 it made 24 of 51 tunnel mouths and 15 of 66 road places worse on drivability)
                       # (tq259 round 14: the record-built tunnels are removed from the server; the variable is
                       # retired, revisit.NOT_SWITCHES: nothing reads it)
    ("expSurfaceOverlay", {"BNE_SURFACE_V2": "on"}, None),                # roadsurf: the second surface layer (P1c)
    ("expNewSidewalks", {"BNE_SIDEWALK_V2": "on"}, None),                 # sidewalks_v2: town sidewalks (P1d, S5)
    ("expEuScenery", {"BNE_EU_ROAD_DETAILS": "on", "BNE_FR_ROADS": "on", "BNE_FR_HOUSES": "on"}, None),
    ("standalonePaths", {"BNE_STANDALONE_PATHS": "on"}, None),
    ("localPois", {"BNE_LOCALPOI": "on"}, None),                          # localpoi: outside the parks (PR #1154)
    ("expStorefronts", {"BNE_STOREFRONTS": "1"}, None),                              # buildings.storefronts_on (PR #1512)
    ("expPitches", {"BNE_PITCHES": "on"}, None),                          # pitches.ON (PR #1156)
    ("expDropRails", {"BNE_DROP_RAILS": "on"}, None),                     # droprails.enabled
    ("expEntranceFlares", {"BNE_ENTRANCE_FLARES": "on"}, None),           # roads.flares_enabled
    ("expPriorityStops", {"BNE_PRIORITY_STOPS": "on"}, None),             # furniture.PRIORITY_STOPS
    ("expRoadBumps", {"BNE_BUMPS": "1"}, None),                           # bumps.SCALE
    ("expRoughDirt", {"BNE_DIRT_BUMP": "1", "BNE_DIRT_BANK": "0.015"}, None),   # grading.DIRT_ROUGH / DIRT_BANK_M
    ("expRuralBank", {"BNE_RURAL_BANK": "on"}, None),                     # grading.RURAL_BANK_ON
    ("expWearStrips", {"BNE_WEAR_STRIPS": "on"}, None),                   # roadwear.STRIPS_ON
    ("expGradeGuard", {"BNE_GRADE_GUARD": "on"}, None),                   # grading.GUARD_ON
    ("expTerrainBumps", {"BNE_TERRAIN_BUMPS": "on"}, None),               # grading.TERRAIN_BUMPS_ON
    ("expRoadFollow", {"BNE_ROAD_FOLLOW": "on"}, None),                   # grading.FOLLOW_ON
    ("expCliffWalls", {"BNE_CLIFF_WALLS": "on"}, None),                   # roads.CLIFF_WALLS_ON
    ("expTunnelLids", {"BNE_TUNNEL_LIDS": "on"}, None),                   # tunnellids.ON
    ("expAiTunnels", {"BNE_AI_TUNNELS": "on"}, None),                     # navgraph.AI_TUNNELS
    ("expRailCollide", {"BNE_RAIL_COLLIDE": "on"}, None),                 # railways.RAIL_COLLIDE
    ("expCatenary", {"BNE_CATENARY": "1"}, None),                         # catenary.ENABLED
    ("expRailCrossings", {"BNE_RAIL_XING": "1"}, None),                   # railxing.ENABLED
    ("expRailTunnels", {"BNE_RAIL_TUNNELS": "on"}, None),                 # railways.TUNNELS_ON
    ("expRailCurves", {"BNE_RAIL_CURVES": "on"}, None),                   # roadsmooth.RAIL_ON
    ("expWatertight", {"BNE_WATERTIGHT": "on"}, None),                    # shells.ON
    ("expCanadaLidar", {"BNE_LIDARBC": "1", "BNE_HRDEM_NEAR": "1"}, None),     # dem.LIDARBC / HRDEM_NEAR
    # (expGenGround, "Generated ground", left the page on 2026-11-27: the default now, the Graphics page's Ground,
    # srvrestart.ground_source; an old file's value is ignored, settings.lua RETIRED)
    ("expStaleRevisit", {"BNE_STALE_REVISIT": "on"}, None),               # revisit.STALE_ON (not a key: NOT_SWITCHES)
    ("expWinter", {"BNE_WINTER": "on"}, None),                            # snow.WINTER / snowcover.ON (not a key)
    ("expWetRoads", {"BNE_WET_ROADS": "on"}, None),                       # snow.WET_ROADS: rain's wet roads (not a key)
    # the puddle plan (R1: the rain history in the weather message, weather.PUDDLES_V2; R2 on: the new puddle geometry)
    ("expPuddlesV2", {"BNE_PUDDLES": "v2"}, None),                        # weather.PUDDLES_V2, roadwear.PUDDLES
    ("expLeafCycle", {"BNE_LEAF_CYCLE": "on"}, "expWinter"),              # leafcycle.ON: the trees' leaf cycle (not a key)
    # local weather S1 (snowfield.py): the snow on the ground per 0.25-degree cell by height and aspect, with the
    # satellites' observed snow cover (not a key: the snow photos are keyed by their tables, snowcover.key_parts)
    ("expLocalSnow", {"BNE_LOCAL_WEATHER": "snowfield=om"}, "expWinter"),
    # the local road state L1 (roadstate.py): the road skins' snow and the mesh roads' wet look per road geotile, by
    # the tile's own height and aspect (not a key: each skin's levels are in its own key, snowroad.skin_key)
    ("expLocalRoadState", {"BNE_ROAD_STATE": "local"}, "expWinter"),
    # the mapped driving features that were environment variables only (2027-01-02, to be tried in the game): all off
    ("expNodeMarkings", {"BNE_NODE_MARKINGS": "on"}, None),               # drivefeat.MARKINGS (PR #1759)
    ("expRoadEnds", {"BNE_ROAD_ENDS": "on"}, None),                       # drivefeat.ENDS (PR #1595)
    ("expCalming", {"BNE_CALMING": "on"}, None),                          # drivefeat.CALMING
    ("expModelLod", {"BNE_3DMR_LOD": "on"}, None),                        # threedmr.lod_enabled (PR #1640; road tile keys)
)
IDS = tuple(f[0] for f in FEATURES)
# The variables read here and not by the native table (experiment/core.rs rule() refuses one it does not know, and a
# player's built module is not remade for a setting). All have one grammar, revisit.switch_on's and drivefeat's
# (df_settings). Their rows need no other setting, are off by default and come last in FEATURES, so the order of the
# ids is the page's. tests/test_experimental.py holds all of this.
OWN_VARS = frozenset({"BNE_NODE_MARKINGS", "BNE_ROAD_ENDS", "BNE_CALMING", "BNE_3DMR_LOD"})
OWN = tuple(f for f in FEATURES if OWN_VARS.issuperset(f[1]))
_OWN_ENV = {f[0]: f[1] for f in OWN}
# A setting that counts only in a file of this version or newer (settings.lua M.VERSION): the Road signs switch was on
# by default (and hidden) before version 3, its true then was the old default, not the player's choice
SINCE_VERSION = {"roadSigns": 3}
# The switches on by default (the user, 2026-12-04, tq279: the plan-neutral three, revisit.PLAN_NEUTRAL, and the
# weather ones, revisit.NOT_SWITCHES, so the plans' and facts' keys and the shared archives stay the old default's). A settings file older than DEFAULT_ON_SINCE
# (settings.lua M.VERSION 5) had these off as the old default, not as a choice: they count as on there (the v5
# migration, settings.lua M.DEFAULT_ON); from that version a player's false is kept. Per switch (Codex r277 #8): a
# switch made default-on in a later version gets that version here and in settings.lua M.DEFAULT_ON, so the v5 offs of
# the earlier ones stay. On is "on" as the old opt-in was (the same keys); off adds nothing (the old default's keys).
# The weather switches join the same version-5 group (the user, 2026-12-04: "Turn all on for 1.11"): all of them
# revisit.NOT_SWITCHES (live weather; the snow photos keyed by their own specs, snowcover.key_parts), so no key moves.
# expPuddlesV2 (BNE_PUDDLES=v2) stays off by default: it is a keyed build switch, not proven plan-neutral (R2 will
# change the skins' puddles, test_plan_neutral NOT_LISTED), and on by default it would move every default player's
# plans' and facts' keys and the decision archives' vkey (1.10's archives all missed). The client's look (the Weather
# page's New puddle look, settings.lua M.CLIENT_DEFAULT_ON) is on by default without it.
DEFAULT_ON_SINCE = {"roadSigns": 5, "expDropRails": 5, "expCliffWalls": 5,
                    "expWinter": 5, "expWetRoads": 5, "expLeafCycle": 5, "expLocalSnow": 5, "expLocalRoadState": 5}
DEFAULT_ON = frozenset(DEFAULT_ON_SINCE)


def read_settings(user_dir):
    """The mod's settings file in the game's user folder as a dict ({} when there is none or it is unreadable: any
    failure of the read, e.g. RecursionError on a deeply nested file, never an exception out of here, tq259 round 4).
    The other casing only LOCATES the file (the game writes it in lower case on Linux): the first name that exists is
    the file, and a failed read of it is {} (tq259 round 6, Codex r259e #2: a retry after a failed read could open the
    same file again on a case-insensitive volume, a newer save). The one reader (cpupin.settings_file is this)."""
    if not user_dir:
        return {}
    for name in (SETTINGS_FILE[1], SETTINGS_FILE[1].lower()):
        try:
            f = open(os.path.join(user_dir, SETTINGS_FILE[0], name), encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError):
            continue                    # (not under this name)
        except Exception:
            return {}                   # (there but not openable: denied, a folder)
        try:
            with f:
                d = json.load(f)
        except Exception:
            return {}
        return d if isinstance(d, dict) else {}
    return {}


# The ONE grammar of a saved value, the mod's and the server's (Codex r279-flip3 #1): settings.lua M.validate and
# M.fileVersion read the file so, and every server reader of the file goes through these (value(), srvrestart.view /
# ground_source, cpupin.player_settings, cliffsettings.choices). Shared cases: mod/tests/fixtures/exp_defaults.json,
# read by both suites.
#   A boolean: on for JSON true, the string "true" or the number 1; off for false, "false" or 0; anything else ("yes",
#     "True", "0", 2, null) is not a boolean: the setting keeps its default.
#   A choice (an enum): exactly one of its strings ("2", never the number 2); anything else keeps the default.
#   The version: a finite JSON number (5, 5.0, 4.5, -1, 1e30) as it is; anything else (a string even "5", true, null,
#     a list, a number too big for a double) is 1, the oldest file. The mod writes it as a number, always.
@cache
def _rules():
    import fast
    fast.require(726, "experimental settings")
    if getattr(fast._ef, "EXPERIMENT_ABI", None) != 1:
        raise fast.NativeMissing(f"experimental settings needs EXPERIMENT_ABI 1: {fast.REBUILD}")
    return fast._ef.ExperimentRules(tuple(f for f in FEATURES if f not in OWN))


def _own_on(environ, sid):
    return all(env_on(environ, k) for k in _OWN_ENV[sid])


def file_version(settings):
    return _rules().file_version(settings)


_version = file_version


def saved_bool(v):
    return _rules().saved_bool(v)


def saved_enum(v, values):
    return _rules().saved_enum(v, values)


def value(settings, sid):
    """Whether a file turns a switch on, before testing dependencies."""
    return _rules().value(settings, sid, DEFAULT_ON_SINCE, SINCE_VERSION, False)


NEEDS = {f[0]: f[2] for f in FEATURES if f[2] is not None}


def effective(settings, sid):
    return _rules().value(settings, sid, DEFAULT_ON_SINCE, SINCE_VERSION, True)


def settings_view(settings):
    """Effective saved values of every feature in page order."""
    out = _rules().settings(settings, DEFAULT_ON_SINCE, SINCE_VERSION, False)
    out.update((sid, value(settings, sid)) for sid in _OWN_ENV)
    return out


def chosen(settings):
    return _rules().chosen(settings, DEFAULT_ON_SINCE, SINCE_VERSION) + [s for s in _OWN_ENV if value(settings, s)]


def env_for(settings):
    out = _rules().settings(settings, DEFAULT_ON_SINCE, SINCE_VERSION, True)
    for sid, env in _OWN_ENV.items():
        if value(settings, sid):
            out.update(env)
    return out


def env_rules():
    """{variable of FEATURES: whether environ has it on, by the variable's own reader} (experiment/core.rs rule(), OWN_VARS;
    tests/test_experimental.py)."""
    return {key: env_on for _, fields, _ in FEATURES for key in fields}


def env_on(environ, k):
    if k in OWN_VARS:
        return str(environ.get(k) or "").strip().lower() in ("on", "1", "true", "yes")
    return _rules().env_on(environ, k)


def env_value(environ, sid):
    if sid in _OWN_ENV:
        return _own_on(environ, sid)
    return _rules().env_value(environ, sid, False)


def _road_state_eligible(environ):
    return _rules().road_state_eligible(environ)


GATES = {"expLocalRoadState": _road_state_eligible}


def env_effective(environ, sid):
    if sid in _OWN_ENV:
        return _own_on(environ, sid)
    return _rules().env_value(environ, sid, True)


def env_view(environ):
    """In-force values, including runtime gates and parent dependencies."""
    out = _rules().env_view(environ)
    out.update((sid, _own_on(environ, sid)) for sid in _OWN_ENV)
    return out


def fixed(settings, env, base):
    """Settings the page cannot change due to manual overrides and gates."""
    ids = _rules().fixed(env, base, settings, DEFAULT_ON_SINCE, SINCE_VERSION)
    for sid, own in _OWN_ENV.items():
        on = value(settings, sid)
        if any(base.get(k) or env.get(k) != (v if on else None) for k, v in own.items()):
            ids.append(sid)
    return ids


def default_env():
    """{variable: value} of the default switches (a player with no settings file): what an entry point that plans for
    default players without reading a settings file (tools/build_decisions.py, server/sharehelper.py,
    tools/bake_area.py) puts into its environment with setdefault. Tests, gates and the corpus leave it out."""
    return env_for({})


def apply_defaults(environ):
    """default_env() into environ, a variable already set there kept, by apply()'s one dependency rule (a dependent
    switch left out under its needed switch off by hand: BNE_WINTER=off, Codex r279-round2 P2)."""
    _apply(environ, {})
    return environ


def apply(environ, user_dir, d=None):
    """The player's Experimental switches (the settings file in user_dir) put into environ (a server's environment,
    before it starts), a variable already set there kept. Returns the ids turned on, for the log. d: the file as
    read_settings read it (a supervisor's one read of a start, shared with its other settings), else read now."""
    if d is None:
        d = read_settings(user_dir)
    import roadappearance
    tint = roadappearance.cache_value(d)
    if tint is not None:
        environ.setdefault(roadappearance.ENV, tint)
    return _apply(environ, d)


def _apply(environ, d):
    ids = _rules().apply(environ, d, DEFAULT_ON_SINCE, SINCE_VERSION)
    for sid, own in _OWN_ENV.items():
        if value(d, sid):
            for k, v in own.items():
                environ.setdefault(k, v)
            if _own_on(environ, sid):
                ids.append(sid)
    return ids
