"""UTM to geographic and back on GRS80 (ETRS89's 25828-25831, REGCAN95's 4083, WGS84's 326xx within a mm): Krueger's
series to n^4, under 1 mm inside a zone. Spain's cadastre answers in UTM (catastro.py), the IGN's files may be too
(tools/build_traditional_es.py)."""
import math

import numpy as np

import dnp

A, F = 6378137.0, 1 / 298.257222101
N = F / (2 - F)
N2, N3, N4 = N * N, N * N * N, N * N * N * N        # (products, not powers: the same bits on every machine)
R = A / (1 + N) * (1 + N2 / 4 + N4 / 64)
E = math.sqrt(F * (2 - F))
K0, X0 = .9996, 500000.0
ALPHA = (N / 2 - 2 * N2 / 3 + 5 * N3 / 16 + 41 * N4 / 180, 13 * N2 / 48 - 3 * N3 / 5 + 557 * N4 / 1440,
         61 * N3 / 240 - 103 * N4 / 140, 49561 * N4 / 161280)
BETA = (N / 2 - 2 * N2 / 3 + 37 * N3 / 96 - N4 / 360, N2 / 48 + N3 / 15 - 437 * N4 / 1440,
        17 * N3 / 480 - 37 * N4 / 840, 4397 * N4 / 161280)


def zone_of(epsg):
    """The UTM zone (north) of an EPSG code, or None: 258zz, 326zz, 4083 (REGCAN95 / 28N), 4082 (27N)."""
    e = int(epsg)
    if e in (4082, 4083):
        return e - 4055
    return e % 100 if e // 100 in (258, 326) and 1 <= e % 100 <= 60 else None


def _sinh(x):
    e = dnp.exp(x)
    return (e - 1 / e) / 2


def _cosh(x):
    e = dnp.exp(x)
    return (e + 1 / e) / 2


def _atanh(x):
    return .5 * dnp.log((1 + x) / (1 - x))


def to_lonlat(x, y, zone):
    """(lon, lat) in degrees of UTM metres (arrays)."""
    x, y = np.asarray(x, np.float64), np.asarray(y, np.float64)
    xi, eta = y / (K0 * R), (x - X0) / (K0 * R)
    xi1, eta1 = xi.copy(), eta.copy()
    for j, b in enumerate(BETA, 1):
        xi1 -= b * dnp.sin(2 * j * xi) * _cosh(2 * j * eta)
        eta1 -= b * dnp.cos(2 * j * xi) * _sinh(2 * j * eta)
    t1 = dnp.sin(xi1) / dnp.hypot(_sinh(eta1), dnp.cos(xi1))        # (the conformal latitude's tangent)
    t = t1.copy()
    for _ in range(4):                                              # (Newton, from the conformal to the geodetic)
        s = _sinh(E * _atanh(E * t / np.sqrt(1 + t * t)))
        f = t * np.sqrt(1 + s * s) - s * np.sqrt(1 + t * t)
        t = t + (t1 - f) / np.sqrt(1 + f * f) * (1 + (1 - E * E) * t * t) / ((1 - E * E) * np.sqrt(1 + t * t))
    lon = zone * 6 - 183 + np.degrees(dnp.arctan2(_sinh(eta1), dnp.cos(xi1)))
    return lon, np.degrees(dnp.arctan2(t, np.ones_like(t)))


def from_lonlat(lon, lat, zone):
    """UTM metres (x, y) of degrees (arrays)."""
    lam = np.radians(np.asarray(lon, np.float64) - (zone * 6 - 183))
    s = dnp.sin(np.radians(np.asarray(lat, np.float64)))
    t = _sinh(_atanh(s) - E * _atanh(E * s))
    xi1, eta1 = dnp.arctan2(t, dnp.cos(lam)), _atanh(dnp.sin(lam) / np.sqrt(1 + t * t))
    xi, eta = xi1.copy(), eta1.copy()
    for j, a in enumerate(ALPHA, 1):
        xi += a * dnp.sin(2 * j * xi1) * _cosh(2 * j * eta1)
        eta += a * dnp.cos(2 * j * xi1) * _sinh(2 * j * eta1)
    return X0 + K0 * R * eta, K0 * R * xi
