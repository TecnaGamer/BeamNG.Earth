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
)
IDS = tuple(f[0] for f in FEATURES)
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
def file_version(settings):
    """The settings file's version (the grammar above; settings.lua M.fileVersion)."""
    v = settings.get("version") if isinstance(settings, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 1
    try:
        v = float(v)                    # (an int too big for a double: the mod's decoder reads it as inf)
    except OverflowError:
        return 1
    return v if v == v and v not in (float("inf"), float("-inf")) else 1


_version = file_version


def saved_bool(v):
    """A saved boolean (the grammar above): True, False, or None (not a boolean: the setting's default)."""
    if v is True or v == "true" or (type(v) in (int, float) and v == 1):
        return True
    if v is False or v == "false" or (type(v) in (int, float) and v == 0):
        return False
    return None


def saved_enum(v, values):
    """A saved choice (the grammar above): v when it is one of values' strings, else None (the default)."""
    return v if isinstance(v, str) and v in values else None


def value(settings, sid):
    """Whether the settings dict turns the switch sid on (its needed setting not checked): the one rule of the server
    (chosen(), srvrestart.view) and the mod (settings.lua M.load). A default-off switch: on only for exactly true in a
    file of SINCE_VERSION or newer. A default-on switch (DEFAULT_ON): on in a file older than DEFAULT_ON_SINCE (the v5
    migration) and, from then, unless the value is a saved false (saved_bool: false, "false", 0); a missing key or a
    value that is not a boolean ("maybe", "yes") keeps the default, on."""
    if not isinstance(settings, dict):
        settings = {}
    version = file_version(settings)
    if sid in DEFAULT_ON:
        if version < DEFAULT_ON_SINCE[sid]:
            return True
        return saved_bool(settings.get(sid)) is not False
    # (the minimum version only for a switch with an explicit migration, SINCE_VERSION: a file of a negative finite
    # version keeps an ordinary opt-in, as settings.lua M.load does; Codex r279-round2 P2)
    return saved_bool(settings.get(sid)) is True and (sid not in SINCE_VERSION or version >= SINCE_VERSION[sid])


# The switch each dependent switch needs (FEATURES' third field: Leaf cycle, Local snow and Local road state need Winter,
# the Dutch road signs need Road signs;
# the mod's settings.lua M.NEEDS is the same map, tests/test_srvrestart.py checks it).
NEEDS = {f[0]: f[2] for f in FEATURES if f[2] is not None}


def effective(settings, sid):
    """Whether the switch sid is in effect by the settings dict: value() and its needed switch's value() (Winter off: its
    dependent switches off whatever their own saved choice, kept for when Winter is on again). The value the restart
    status compares (srvrestart.view; the mod's settings.lua M.effectiveValues), so a choice that cannot take effect is
    never a pending restart (Codex r279-weather P2)."""
    needs = NEEDS.get(sid)
    return value(settings, sid) and (needs is None or value(settings, needs))


def chosen(settings):
    """The ids of FEATURES the settings dict turns on (effective(): value() and its needed setting on too)."""
    return [sid for sid in IDS if effective(settings, sid)]


def env_for(settings):
    """{variable: value} of the switches the settings dict turns on (nothing for a switch that is off)."""
    by_id = {sid: env for sid, env, _needs in FEATURES}
    out = {}
    for sid in chosen(settings):
        out.update(by_id[sid])
    return out


def _fold(environ, k, how):
    v = environ.get(k)
    v = "" if v is None else str(v)
    return v.strip().lower() if how == "strip" else v.lower() if how == "lower" else v


def _is(*vals, how=""):
    """The reader compares the value (folded: "" as it is, "lower", "strip" = strip().lower()) to vals."""
    return lambda environ, k: _fold(environ, k, how) in vals


def _not(*vals, how=""):
    return lambda environ, k: _fold(environ, k, how) not in vals


def _number(environ, k):
    """float(value or "0") != 0 (bumps.SCALE, grading.DIRT_ROUGH / DIRT_BANK_M; a value that is not a number stops the
    server at its start: off here)."""
    try:
        return float(environ.get(k) or "0") != 0
    except ValueError:
        return False


def _hrdem_and(rule):
    """dem.LIDARBC / HRDEM_NEAR: only with dem.HRDEM (BNE_HRDEM not "0")."""
    return lambda environ, k: environ.get("BNE_HRDEM", "1") != "0" and rule(environ, k)


def _parts(environ, k):
    """snowfield.ON: the comma (or semicolon) list holds snowfield or snowfield=om."""
    parts = {p.strip() for p in str(environ.get(k) or "").lower().replace(";", ",").split(",") if p.strip()}
    return bool(parts & {"snowfield=om", "snowfield"})


_ON = _is("on")
_YES3L = _is("1", "on", "true", how="lower")
_YES4S = _is("on", "1", "yes", "true", how="strip")
_NOTOFF = _not("", "0", "off", "false")
# Each variable of FEATURES: whether a server environment has it on as the page's on-value means it, by the build's
# OWN reader (Codex r279-flip3 #2: one generic "not off" rule called BNE_ROADSIGNS=1 on while roadsigns.ON read it off).
# A variable with more than one reader: on only when every reader has it on (BNE_TUNNEL_ROAD_OVER: portals' == "on",
# roads' != "off"; BNE_WINTER: snow, snowcover and snowroad's lists). Kept here, not imported, so the launcher's
# restart view never imports a planning module; tests/test_experimental.py evaluates every reader line of server/ on
# probe values against this table (a new or changed reader fails it).
def env_rules():
    """ENV_ON: {variable: its reader's test} (a function, not a module value: test_plan_neutral's static guard reads
    a module-level mention of a plan-neutral switch as an import-time effect)."""
    return {
        "BNE_ROADSIGNS": _ON, "BNE_NL_ROADSIGNS": _ON,                          # roadsigns.ON / NL_ON
        "BNE_SPEED_TAPERS": _ON, "BNE_DECK_K_SPEED": _ON, "BNE_FOOT_CLEAR": _not("off"), "BNE_RAIL_LIFECYCLE": _ON,
        "BNE_RAIL_END_CLEAR": _ON, "BNE_PLATFORM_ON_GROUND": _ON,
        "BNE_RACEWAY_DIG": _ON, "BNE_TUNNEL_ROAD_OVER": _ON, "BNE_FAST_DECK_ENDS": _ON, "BNE_FAST_GAP": _ON,
        "BNE_FAST_DECK_GROUND": _ON, "BNE_RACEWAY_PROPS": _ON, "BNE_RAIL_ROAD_FIT": _ON, "BNE_RAIL_SEAM_NATURAL": _ON,
        "BNE_BATTER": _is("vanilla"), "BNE_ROADSHAPE": _is("sheet"), "BNE_ROADSURF_V3": _is("surface"),
        "BNE_ROADSYS": _is("surface", how="strip"), "BNE_ROADSYS_AREAS": _is("on", how="strip"),
        "BNE_ROADSYS_XSEC": _is("on", how="strip"),
        "BNE_SURFACE_V2": _YES4S, "BNE_SIDEWALK_V2": _YES4S,                    # roadmesh/roads/roadwear, sidewalks.V2
        "BNE_EU_ROAD_DETAILS": _YES3L, "BNE_FR_ROADS": _YES3L, "BNE_FR_HOUSES": _YES3L,
        "BNE_STANDALONE_PATHS": _YES3L, "BNE_LOCALPOI": _YES3L, "BNE_PITCHES": _ON,
        "BNE_STOREFRONTS": _is("1"),                                            # buildings.storefronts_on
        "BNE_DROP_RAILS": _YES3L, "BNE_ENTRANCE_FLARES": _YES3L,                # droprails.enabled, roads.flares_enabled
        "BNE_PRIORITY_STOPS": _ON,
        "BNE_BUMPS": _number, "BNE_DIRT_BUMP": _number, "BNE_DIRT_BANK": _number,
        "BNE_WEAR_STRIPS": _is("on", how="strip"),
        "BNE_GRADE_GUARD": _ON, "BNE_TERRAIN_BUMPS": _ON, "BNE_ROAD_FOLLOW": _ON, "BNE_ROAD_LIDAR": _ON, "BNE_RURAL_BANK": _ON, "BNE_CLIFF_WALLS": _ON,
        "BNE_TUNNEL_LIDS": _YES3L, "BNE_AI_TUNNELS": _ON, "BNE_RAIL_COLLIDE": _ON,
        "BNE_CATENARY": _NOTOFF, "BNE_RAIL_XING": _NOTOFF, "BNE_RAIL_TUNNELS": _NOTOFF,
        "BNE_RAIL_CURVES": _is("on", "1", "true"),                              # roadsmooth.RAIL_ON (no folding)
        "BNE_WATERTIGHT": _YES3L,
        "BNE_LIDARBC": _hrdem_and(_is("1")), "BNE_HRDEM_NEAR": _hrdem_and(_is("1")),
        "BNE_STALE_REVISIT": _YES4S,
        "BNE_WINTER": _is("on", "1", "yes", "true", "light", "heavy", "ice", how="strip"),
        "BNE_WET_ROADS": _is("on", "1", "true", "real", "yes", how="strip"),    # snow.WET_ROADS (snow._YES)
        "BNE_PUDDLES": _is("v2", how="strip"),                                  # weather.PUDDLES_V2
        "BNE_LEAF_CYCLE": _YES4S,
        "BNE_LOCAL_WEATHER": _parts,
        "BNE_ROAD_STATE": _is("on", "local", "1", "yes", "true", how="strip"),  # roadstate.SWITCH (roadstate._YES)
    }


def env_on(environ, k):
    """Whether environ has the variable k (of FEATURES) on, by its build reader (ENV_ON)."""
    return env_rules()[k](environ, k)


def env_value(environ, sid):
    """Whether environ (a server's environment) has the switch sid on: each of its variables on as its own build
    reader reads it (env_on; what a server started without a supervisor's view runs with: srvrestart.start_view,
    supervisor_part's fixed ones)."""
    by_id = {f[0]: f[1] for f in FEATURES}
    return all(env_on(environ, k) for k in by_id[sid])


def _road_state_eligible(environ):
    """roadstate.enabled()'s gate besides its switch and Winter: real winter (not a BNE_WINTER preset) with winter's
    roads (snowroad.ON: BNE_WINTER_ROADS not off)."""
    return (_fold(environ, "BNE_WINTER", "strip") not in ("light", "heavy", "ice")
            and _fold(environ, "BNE_WINTER_ROADS", "strip") not in ("off", "0", "no", "false"))


# A switch's runtime prerequisites besides its own variables and its needed switch (NEEDS): what its module's gate reads
# (roadstate.enabled). The start view reports a switch on only when its gate lets it run (Codex r279-round2 P2).
GATES = {"expLocalRoadState": _road_state_eligible}


def env_effective(environ, sid):
    """Whether the switch sid is in effect in environ: env_value(), its needed switch in effect (BNE_WINTER=off by hand:
    the dependent switches off, as apply() leaves their variables out) and its runtime gate (GATES: BNE_WINTER=heavy or
    BNE_WINTER_ROADS=off turn the local road state off whatever its switch)."""
    needs = NEEDS.get(sid)
    gate = GATES.get(sid)
    return (env_value(environ, sid) and (needs is None or env_effective(environ, needs))
            and (gate is None or gate(environ)))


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
    return _apply(environ, d)


def _apply(environ, d):
    ids = []
    # The one dependency rule (apply_defaults and srvrestart.supervisor_part's too): a dependent switch by its own saved
    # value and its needed switch as in effect in environ once that one is applied (FEATURES' order: the needed switch
    # first), whether the file or a variable set by hand put it there: BNE_WINTER=off by hand leaves the children out,
    # BNE_WINTER=on by hand keeps them under a saved Winter off (Codex r279-weather P2, r279-round2 P2).
    for sid, feature_env, needs in FEATURES:
        if not value(d, sid):
            continue
        if needs is not None and not env_value(environ, needs):
            continue
        for k, v in feature_env.items():
            environ.setdefault(k, v)
        if env_value(environ, sid):
            ids.append(sid)     # (only one in force: not a switch whose variable was set off by hand, for the log)
    return ids
