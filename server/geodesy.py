"""WGS84 geodesy in float64: geodetic <-> ECEF <-> local ENU.

All functions take scalars or numpy arrays (degrees for lat/lon, metres for the
rest) and broadcast like numpy ufuncs.
"""
import math

import numpy as np

import fast     # the conversions are Rust kernels (earthfast): ~2x numpy, without the interpreter lock
import dnp

A = 6378137.0                    # semi-major axis
F = 1 / 298.257223563            # flattening
B = A * (1 - F)                  # semi-minor axis
E2 = F * (2 - F)                 # first eccentricity squared
EP2 = E2 / (1 - E2)              # second eccentricity squared


_ZERO = np.zeros(3)
_EYE = np.eye(3)


fast.require(718, "coordinate transforms")
if getattr(fast._ef, "GEO_POINT_ABI", None) != 1:
    raise fast.NativeMissing(f"coordinate transforms need GEO_POINT_ABI 1: {fast.REBUILD}")
if getattr(fast._ef, "GEO_LINEAR_ABI", None) != 1:
    raise fast.NativeMissing(f"frame arithmetic needs GEO_LINEAR_ABI 1: {fast.REBUILD}")
_geo = fast._ef
_SCALAR = (float, int, np.float64, np.float32)


def _rust3(kernel, a, b, c, origin, rot):
    """Preserve float64 scalar results and NumPy broadcasting at the native boundary."""
    f64 = np.float64
    # Keep nonfinite coordinates on the original Rust vector entry point.
    # The scalar ABI may propagate a different NaN payload or sign.
    if (type(a) in _SCALAR and type(b) in _SCALAR and type(c) in _SCALAR
            and math.isfinite(a) and math.isfinite(b) and math.isfinite(c)):
        x, y, z = _geo.geo_point(kernel, a, b, c, origin, rot)
        return f64(x), f64(y), f64(z)
    if (type(a) is np.ndarray and type(b) is np.ndarray and a.ndim == 1 and a.dtype == f64 and b.dtype == f64
            and a.shape == b.shape and type(c) is float):
        # (the usual call: two point arrays and one height for all: the kernel takes the one value, no broadcast and
        # no array of it; the same numbers. Most calls are a few points, their cost the wrapping: 2026-11-10)
        return getattr(_geo, kernel + "_c")(a, b, c, origin, rot)
    A_, B_, C_ = np.broadcast_arrays(np.asarray(a, f64), np.asarray(b, f64), np.asarray(c, f64))
    shape = A_.shape
    got = getattr(_geo, kernel)(A_.ravel(), B_.ravel(), C_.ravel(), origin, rot)
    if shape == ():
        return tuple(f64(v[0]) for v in got)
    return tuple(v.reshape(shape) for v in got)


def geodetic_to_ecef(lat, lon, h=0.0):
    return _rust3("geodetic_to_enu", lat, lon, h, _ZERO, _EYE)


def ecef_to_geodetic(x, y, z):
    """Heikkinen's closed form (exact, no iteration; the polar axis handled). Returns (lat, lon, h)."""
    return _rust3("enu_to_geodetic", x, y, z, _ZERO, _EYE)


def segment_lengths(lonlat):
    """WGS84 geodesic metres between consecutive lon/lat vertices (Vincenty's inverse; the mean sphere where it does not
    converge, near antipodal: no road edge), the metric lanesections.py locates a merged highway's per-source lane
    stretches in (from PR #880 by DerEifrige-f; earthfast.geodesic_lengths)."""
    import fast
    ll = np.ascontiguousarray(np.asarray(lonlat, np.float64)[:, :2])
    if len(ll) < 2:
        return np.empty(0, np.float64)
    fast.require(233, "geodesic_lengths")
    return fast._ef.geodesic_lengths(ll)


def _surface_pair(coords):
    # Keep Python's iterable unpacking and exact exceptions for overridden methods.
    lat, lon, _ = coords
    return lat, lon


def _frame_kernel():
    fast.require(711,"local coordinate frames")
    if getattr(fast._ef, "GEO_FRAME_ABI", None) != 1:
        raise fast.NativeMissing(f"Local coordinate frames require interface 1. {fast.REBUILD}")
    return fast._ef


class EnuFrame:
    """Local East-North-Up frame tangent to the ellipsoid at (lat0, lon0, h0)."""

    def __init__(self, lat0, lon0, h0=0.0):
        self.lat0, self.lon0, self.h0 = float(lat0), float(lon0), float(h0)
        self.origin = np.array(geodetic_to_ecef(lat0, lon0, h0), np.float64)
        self.rot = _frame_kernel().geo_frame_rotation(np.radians(lat0), np.radians(lon0), dnp)

    def enu_to_ecef(self, e, n, u=0.0):
        return _geo.geo_linear(True, EnuFrame, self, e, n, u)

    def ecef_to_enu(self, x, y, z):
        return _geo.geo_linear(False, EnuFrame, self, x, y, z)

    def enu_to_geodetic(self, e, n, u=0.0):
        return _rust3("enu_to_geodetic", e, n, u, self.origin, self.rot)

    def geodetic_to_enu(self, lat, lon, h=0.0):
        return _rust3("geodetic_to_enu", lat, lon, h, self.origin, self.rot)

    def surface_enu(self, e, n, elev_fn):
        """Spec steps 1-5: drop the plane point (e, n, 0) onto the DEM surface.

        Returns (lat, lon, elev, E, N, U): the geodetic position under the plane
        point, its DEM elevation, and the true ENU position of the surface point.
        """
        return _frame_kernel().geo_surface_enu(self, e, n, elev_fn, _surface_pair)


def haversine_m(lat1, lon1, lat2, lon2):
    """Great-circle distance (m) on the WGS84 mean sphere between two points in degrees."""
    return _geo.geo_distance(lat1, lon1, lat2, lon2)
