"""The highest ground near and ahead of the player, for the mod's altitude rule (2026-10-13).

High above the ground the physics block is not needed: the user flies, and at 300 m/s the block builds
could not keep up anyway (~1 s per answer). The mod stops moving the block while the player is far above
the ground (core.lua, FOLLOW_OFF_AGL) and takes it up again on the way down. The far tiles do not collide,
so the mod cannot measure that height itself: the server answers each pose with the highest ground within
250 m of the player's straight path over the next 10 seconds (groundahead/core.rs) (a coarse DEM, so it adds MARGIN).
"""
import fast

fast.require(718, "ground ahead")
if getattr(fast._ef, "GROUND_AHEAD_ABI", None) != 1:
    raise fast.NativeMissing(f"ground ahead needs GROUND_AHEAD_ABI 1: {fast.REBUILD}")

_api = fast._ef.groundahead
MARGIN = _api.MARGIN
ZOOM = _api.ZOOM


def highest(dem, frame, x, y, vx, vy):
    """The highest ground (m, z of `frame`, curvature included) near the path, + MARGIN. The elevations are asked for
    here, between the two kernels: they may wait for a download, which no Rust frame may be under
    (tests/test_exit_network.py)."""
    lat, lon = _api.path(frame, x, y, vx, vy)
    return _api.highest(frame, lat, lon, dem.sample(lat, lon, ZOOM))
