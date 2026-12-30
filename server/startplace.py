"""Where the game's level start will teleport the player (the mod's core.lua startTeleport / defaultStart, read from the
game's own files in its user folder): the server loads that place while the game itself loads (earthd Server.preload
"start"; an outside review, 2026-11-13: the level load is 10 to 30 s of otherwise idle time).

The mod's order: the place picked in the level select (settings/cloud/game-state.json, levels.beamng_earth's
defaultSpawnPointName: "bne_place_<id>", one of the saved places in settings/beamngEarth_places.json; "bne_random": a
random road, unknown here), else where the car was last (settings/beamngEarth_lastpos.json, places.notePosition),
else the newest recent place, else its default start (DEFAULT: preload_point only). The game writes its file names in
lower case on Linux (cpupin.player_settings).
"""
import os

GAME_STATE = (os.path.join("settings", "cloud", "game-state.json"),)
PLACES = (os.path.join("settings", "beamngEarth_places.json"), os.path.join("settings", "beamngearth_places.json"))
LASTPOS = (os.path.join("settings", "beamngEarth_lastpos.json"), os.path.join("settings", "beamngearth_lastpos.json"))
MAX_BYTES = 1 << 20     # a file larger than this is not read (none of the three is near it; never a huge parse)
DEFAULT = (36.596718, -118.169991)      # core.lua's DEFAULT_LAT, DEFAULT_LON (test_preload_place.py compares them)


def _read(user_dir, parts):
    """Bound each snapshot. Try lowercase only on an I/O error, never on broken JSON."""
    for name in parts:
        try:
            with open(os.path.join(user_dir, name), "rb", buffering=0) as f:
                size = os.fstat(f.fileno()).st_size
                if size > MAX_BYTES:
                    return b""
                data = f.read(size + 1)
                if len(data) != size:  # a short read, or the file grew
                    data += f.read(MAX_BYTES + 1 - len(data))
                return data if len(data) <= MAX_BYTES else b""
        except OSError:
            continue
    return b""


def _resolve(user_dir, preload):
    if not user_dir:
        return None
    import fast
    fast.require(726, "level start place")
    if getattr(fast._ef, "START_PLACE_ABI", None) != 2:
        raise fast.NativeMissing(f"level start needs START_PLACE_ABI 2: {fast.REBUILD}")
    plan = fast._ef.start_place(_read(user_dir, GAME_STATE))
    # Selected place first, then last position, then recent. A missed
    # selection already captured the recent point from that same file.
    if plan.input == "places":
        plan.accept(_read(user_dir, PLACES))
    if plan.input == "last":
        plan.accept(_read(user_dir, LASTPOS))
    if plan.input == "places":
        plan.accept(_read(user_dir, PLACES))
    default = DEFAULT if preload and plan.needs_default and os.path.isdir(user_dir) else None
    return plan.result(default)


def start_point(user_dir):
    """Saved destination for elevation session selection, never the default."""
    return _resolve(user_dir, False)


def preload_point(user_dir):
    """Preload may use the default for an existing profile with nothing saved."""
    return _resolve(user_dir, True)
