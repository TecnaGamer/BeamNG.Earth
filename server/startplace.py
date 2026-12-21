"""Where the game's level start will teleport the player (the mod's core.lua startTeleport / defaultStart, read from the
game's own files in its user folder): the server loads that place while the game itself loads (earthd Server.preload
"start"; an outside review, 2026-11-13: the level load is 10 to 30 s of otherwise idle time).

The mod's order: the place picked in the level select (settings/cloud/game-state.json, levels.beamng_earth's
defaultSpawnPointName: "bne_place_<id>", one of the saved places in settings/beamngEarth_places.json; "bne_random": a
random road, unknown here), else where the car was last (settings/beamngEarth_lastpos.json, places.notePosition),
else the newest recent place. The game writes its file names in lower case on Linux (cpupin.player_settings).
"""
GAME_STATE = ("settings", "cloud", "game-state.json")
PLACES = ("settings", "beamngEarth_places.json")
LASTPOS = ("settings", "beamngEarth_lastpos.json")
MAX_BYTES = 1 << 20     # a file larger than this is not read (none of the three is near it; never a huge parse)
LEVEL = "beamng_earth"
RANDOM = "bne_random"
PREFIX = "bne_place_"


def start_point(user_dir):
    """(lat, lon, why) of the level start's teleport, or None (no user folder, a random start, nothing saved yet)."""
    if not user_dir:
        return None
    import fast
    fast.require(703, "level start place")
    if getattr(fast._ef, "START_PLACE_ABI", None) != 1:
        raise fast.NativeMissing(f"level start needs START_PLACE_ABI 1: {fast.REBUILD}")
    return fast._ef.start_place(user_dir, MAX_BYTES)
