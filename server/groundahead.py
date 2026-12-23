"""Native bindings for the altitude rule used by the terrain follower."""
import fast

fast.require(703, "ground ahead")
if getattr(fast._ef, "GROUND_AHEAD_ABI", None) != 1:
    raise fast.NativeMissing(f"ground ahead needs GROUND_AHEAD_ABI 1: {fast.REBUILD}")

highest = fast._ef.groundahead.highest
MARGIN = fast._ef.groundahead.MARGIN
ZOOM = fast._ef.groundahead.ZOOM
