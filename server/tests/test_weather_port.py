"""server/weather.py's derive and its parts in Rust against the Python they replaced (weather_reference.py), bit for
bit: the keys' order, the types and the errors too. Seeded answers of Open-Meteo with missing, null, NaN and mistyped
values, unordered hours, ties of the roundings."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import weather  # noqa: E402
import weather_reference as ref  # noqa: E402
from portcompare import Reached, answer  # noqa: E402

ODD = (None, True, False, float("nan"), float("inf"), -float("inf"), "3", -0.0, 0, 7)


def value(rng, lo, hi, odd=0.06):
    if rng.random() < odd:
        return ODD[int(rng.integers(len(ODD)))]
    v = float(rng.uniform(lo, hi))
    kind = rng.random()
    return int(v) if kind < 0.15 else round(v, 1) if kind < 0.7 else v


def hourly(rng):
    n = int(rng.integers(0, 30))
    t0 = 1_790_000_000 + 3600 * int(rng.integers(0, 50))
    times = [t0 + 3600 * k for k in range(n)]
    if n and rng.random() < 0.2:
        times[int(rng.integers(n))] = (None, True, float(t0) + 0.5, "x", t0)[int(rng.integers(5))]
    out = {"time": times}
    for key, hi in (("rain", 4), ("showers", 4), ("et0_fao_evapotranspiration", 0.6), ("wind_speed_700hPa", 40),
                    ("wind_direction_700hPa", 360)):
        if rng.random() < 0.9:
            out[key] = [value(rng, 0, hi) for _ in range(max(n - int(rng.integers(0, 3)) * (rng.random() < 0.2), 0))]
    if rng.random() < 0.05:
        out["time"] = None
    if rng.random() < 0.05:
        out["rain"] = None
    return out, t0 + int(rng.integers(-2, n + 2)) * 3600 + int(rng.integers(0, 2)) * 900


def om(rng):
    hours, now = hourly(rng)
    cur = {"time": now if rng.random() < 0.95 else None, "interval": (900, 3600, 0, None)[int(rng.integers(4))],
           "weather_code": int(rng.choice([0, 1, 3, 45, 48, 51, 55, 61, 63, 65, 71, 75, 80, 82, 85, 86, 95, 99]))}
    for key, lo, hi in (("temperature_2m", -30, 40), ("dew_point_2m", -35, 30), ("rain", 0, 3), ("showers", 0, 3),
                        ("snowfall", 0, 2), ("precipitation", 0, 5), ("visibility", 0, 40000),
                        ("cloud_cover", 0, 100), ("cloud_cover_low", 0, 100), ("cloud_cover_mid", 0, 100),
                        ("cloud_cover_high", 0, 100), ("wind_speed_10m", 0, 30), ("wind_direction_10m", 0, 360),
                        ("wind_gusts_10m", 0, 45), ("is_day", 0, 2), ("surface_pressure", 700, 1050),
                        ("cape", 0, 3000), ("lightning_potential", 0, 50)):
        if rng.random() < 0.9:
            cur[key] = 0 if key in ("rain", "showers", "snowfall") and rng.random() < 0.5 else value(rng, lo, hi)
    out = {"latitude": value(rng, -80, 80, 0.02), "longitude": value(rng, -180, 180, 0.02),
           "elevation": value(rng, -50, 3000), "current": cur, "hourly": hours}
    if rng.random() < 0.8:
        out["utc_offset_seconds"] = (3600, -18000, 0, None, 1.5)[int(rng.integers(5))]
    if rng.random() < 0.8:
        out["timezone"] = ("Europe/Berlin", "", None)[int(rng.integers(3))]
    for key in ("current", "hourly"):
        if rng.random() < 0.03:
            out[key] = None
    return out


class WeatherPort(unittest.TestCase):
    def same(self, name, *args):
        want = answer(getattr(ref, name), *args)
        self.assertEqual(want, answer(getattr(weather, name), *args), (name, args))
        return want

    def test_derive(self):
        rng = np.random.default_rng(551)
        seen = {k: 0 for k in ("aloft", "hist", "lpi", "tz")}
        with Reached(weather, "_model") as names:
            for case in range(500):
                a = om(rng)
                at = (float(rng.uniform(-80, 80)), float(rng.uniform(-180, 180))) if case % 2 else (None, None)
                want = self.same("derive", a, *at)
                if want[0] == "dict":
                    got = ref.derive(a, *at)
                    for k in seen:
                        seen[k] += k in got
            for a in ({}, {"current": {}}, {"current": {}, "hourly": {"time": []}}):
                self.same("derive", a, None, None)
        self.assertIn("WeatherDerive", names)
        for k, n in seen.items():
            self.assertGreater(n, 100, k)

    def test_history(self):
        rng = np.random.default_rng(552)
        some = 0
        for _ in range(400):
            some += self.same("history", *hourly(rng))[0] == "dict"
        for h in (None, {}, [], {"time": [], "rain": []}, {"time": [5], "rain": [1.0]}):
            self.same("history", h, 5)
            self.same("history", h, 4)
        self.assertGreater(some, 200)

    def test_places_clouds_and_requests(self):
        rng = np.random.default_rng(553)
        for case in range(400):
            la, lo, la2, lo2 = (float(v) for v in rng.uniform(-1, 1, 4) * [89, 180, 89, 180])
            if case % 4 == 0:           # (ties of the grid's rounding)
                la, lo = (int(rng.integers(-500, 500)) + 0.5) * weather.CELL_DEG, -0.0
            if case % 7 == 0:
                la2, lo2 = (la, lo) if case % 2 else (-la, lo + 180.0)
            self.same("cell", la, lo)
            self.same("distance_m", la, lo, la2, lo2)
            low, mid = (float(v) for v in rng.integers(0, 4, 2) * 25)
            t, td, elev = (float(v) for v in rng.uniform((-20, -20, -10), (30, 30, 4000)))
            self.same("cloud_base", t, td, low, mid, elev)
            self.same("url", la, lo, (None, True, False)[case % 3])
            self.same("hourly_url", la, lo, int(rng.integers(0, 300)), int(rng.integers(0, 9)))


if __name__ == "__main__":
    unittest.main()
