"""The Koppen-Geiger climate class at a point (the forest ambience's set, vegetation._ambience): Beck et al. (2023),
High-resolution (1 km) Koppen-Geiger maps for 1901-2099, Scientific Data 10, 724 (CC BY 4.0), its 1991-2020 map at
0.1 degrees (koppen_1991_2020_0p1.png beside the modules: 3600 x 1800 from 180 W, 90 N; 0 the sea, 1-30 as their
legend: 1-3 A tropical, 4-7 B arid, 8-16 C temperate, 17-28 D cold, 29-30 E polar)."""
import os
import threading

import numpy as np
import fast

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "koppen_1991_2020_0p1.png")
RES = 0.1

_grid = None
_lock = threading.Lock()


def _load():
    global _grid
    with _lock:
        if _grid is None:
            fast.require(703, "Koppen climate grid")
            if getattr(fast._ef, "CLIMATE_ABI", None) != 1:
                raise fast.NativeMissing(f"Koppen climate grid needs CLIMATE_ABI 1: {fast.REBUILD}")
            _grid = fast._ef.climate_grid(PATH)
        return _grid


def koppen_many(lat, lon):
    """koppen_at's class of each point (arrays), 0 on the sea's pixels (no coast search: for items on land)."""
    fast.require(564, "Koppen samples")
    lat, lon = np.broadcast_arrays(np.asarray(lat, np.float64), np.asarray(lon, np.float64))
    out = fast._ef.koppen_samples(_load(), lat.ravel(), lon.ravel(), RES).reshape(lat.shape)
    return out if out.ndim else out[()]


def koppen_at(lat, lon):
    """Include the most common land class within three pixels on the coast."""
    grid = _load()
    return fast._ef.climate_point(grid, lat, lon)


def cliff_cells(lat, lon):
    """Sample cell centres for the cliff grid so neighbouring tiles agree."""
    grid = _load()
    return fast._ef.climate_cliffs(grid, np.asarray(lat, np.float64).ravel(), np.asarray(lon, np.float64).ravel())
