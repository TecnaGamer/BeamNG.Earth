"""Sandy shores in ESA WorldCover (GitHub #578: rocks and grass on Perth's beaches).

WorldCover has no sand class. A beach is a strip of "bare / sparse vegetation" (60) between the water (80) and the
land, and the 10 m pixels of its berm are often "grassland" (30): at Cottesloe (-32.021, 115.752) the sea, ~8 m of bare,
~15 m of grassland, ~40 m of bare, then the town. vegetation.py scattered its desert rocks on the bare pixels and the
mod's GroundCover grew grass on the grassland ones (surface.py GRASS).

A sample is sand when it is bare, or grassland with bare land within GRASS_BARE_M, and open water (at least
OPEN_WATER_M across: a stream's bank keeps its grass) lies within SHORE_M. Both queries use the native land-cover kernels.
"""
import numpy as np
import fast

BARE, GRASS, WATER = 60, 30, 80
SHORE_M = 60.0          # m from open water a beach's sand reaches (Cottesloe's: ~60 m to the promenade)
OPEN_WATER_M = 40.0     # m of water across, at least: the sea, a lake, a wide river (not a stream or a ditch)
GRASS_BARE_M = 20.0     # m: a grassland pixel this near bare land on a shore is the beach's berm, not a lawn
DIRECTIONS = 8
SHORE_STEPS = (15.0, 30.0, 45.0, 60.0)      # m: where the water is looked for, in each direction (point test)


def sand_points(classes, sample):
    """bool per point: sand by the rule above. classes: the points' WorldCover classes; sample(idx, dx, dy) -> the
    classes at points idx moved (dx, dy) m (east, north). Only bare and grassland points are tested."""
    fast.require(703, "shore point sampling")
    if getattr(fast._ef, "SHORE_POINTS_ABI", None) != 1:
        raise fast.NativeMissing(f"shore points need SHORE_POINTS_ABI 1: {fast.REBUILD}")
    return fast._ef.sand_points(np.asarray(classes), sample, (BARE, GRASS, WATER), DIRECTIONS,
                                SHORE_STEPS, OPEN_WATER_M, GRASS_BARE_M)


def grid_distances():
    return OPEN_WATER_M, SHORE_M, GRASS_BARE_M


def sand_grid(classes, square):
    """Sand where bare or grassy land meets a sufficiently wide body of water."""
    classes = np.asarray(classes)
    if classes.ndim != 2:
        return np.zeros(classes.shape, bool)
    fast.require(564, "sandy shores")
    return fast._ef.landcover_sand(np.asarray(classes, np.uint8), square, grid_distances())
