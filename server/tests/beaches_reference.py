"""server/beaches.py's sand_points, unchanged from 55183a9a4, before the Rust ports (PR #2381): the reference of
test_beaches_port.py. Never imported by the server."""
import numpy as np

import dnp
from beaches import (BARE, DIRECTIONS, GRASS, GRASS_BARE_M, OPEN_WATER_M, SHORE_STEPS, WATER)


def sand_points(classes, sample):
    """bool per point: sand by the rule above. classes: the points' WorldCover classes; sample(idx, dx, dy) -> the
    classes at points idx moved (dx, dy) m (east, north). Only bare and grassland points are tested."""
    classes = np.asarray(classes)
    out = np.zeros(classes.shape, bool)
    cand = np.flatnonzero((classes == BARE) | (classes == GRASS))
    if not len(cand):
        return out
    ang = np.arange(DIRECTIONS) * (2 * np.pi / DIRECTIONS)
    dirs = np.c_[dnp.cos(ang), dnp.sin(ang)]
    shore = np.zeros(len(cand), bool)
    for ux, uy in dirs:
        for d in SHORE_STEPS:
            todo = ~shore
            if not todo.any():
                break
            idx = cand[todo]
            hit = (sample(idx, ux * d, uy * d) == WATER) & \
                (sample(idx, ux * (d + OPEN_WATER_M), uy * (d + OPEN_WATER_M)) == WATER)
            shore[np.flatnonzero(todo)[hit]] = True
    grass = shore & (classes[cand] == GRASS)
    if grass.any():
        gi = np.flatnonzero(grass)
        near_bare = np.zeros(len(gi), bool)
        for ux, uy in dirs:
            for d in (GRASS_BARE_M / 2, GRASS_BARE_M):
                near_bare |= sample(cand[gi], ux * d, uy * d) == BARE
        shore[gi[~near_bare]] = False
    out[cand[shore]] = True
    return out
