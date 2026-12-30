"""server/weather.py's Python for one Open-Meteo answer, unchanged from 55183a9a4, before the Rust ports (PR #2381): the
reference of test_weather_port.py. Never imported by the server."""
import math
import urllib.parse

import dmath
import dnp
from weather import (API, BASE_MAX_AGL, BASE_MIN_AGL, CELL_DEG, CODE_FLOORS, CREDIT, CURRENT, FOG_CODES, FOG_VIS_M,
                     HIST_HOURLY, HIST_HOURS, HOURLY, LAPSE, LCL_M_PER_K, MID_BASE_M, PUDDLES_V2, SNOW_AHEAD_H,
                     SNOW_HOURLY, VERSION)


def url(lat, lon, history=None):
    """history (default PUDDLES_V2): also the past HIST_HOURS of HIST_HOURLY."""
    history = PUDDLES_V2 if history is None else history
    q = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "current": ",".join(CURRENT),
         "hourly": ",".join(HOURLY + (HIST_HOURLY if history else ())), "forecast_hours": 1,
         "wind_speed_unit": "ms", "timeformat": "unixtime", "timezone": "auto", "cell_selection": "land"}
    if history:
        q["past_hours"] = HIST_HOURS
    return API + "?" + urllib.parse.urlencode(q, safe=",")


def _hour_index(times, now):
    """The index of the hourly entry for now: the last time at or before now (0 when none is, or no times)."""
    best = 0
    for k, t in enumerate(times or ()):
        if isinstance(t, (int, float)) and not isinstance(t, bool) and t <= now:
            best = k
    return best


def history(hourly, now):
    """The 'hist' of the message from an hourly block (pure): {"t0": UTC s at the start of the first hour, "rain": [um
    of liquid rain (rain + showers) per hour], "et0": [um per hour]} over the completed hours up to now (each entry's
    value is the hour before its time), oldest first; None without rain data. A missing value counts as 0."""
    times = hourly.get("time") if isinstance(hourly, dict) else None
    rain, showers, et0 = (hourly.get(k) if isinstance(hourly, dict) else None for k in HIST_HOURLY)
    if not isinstance(times, list) or not isinstance(rain, list) or not times:
        return None

    def um(arr, k):
        v = arr[k] if isinstance(arr, list) and k < len(arr) else None
        return max(0, min(500000, int(round(_f(v) * 1000))))

    keep = [k for k, t in enumerate(times) if isinstance(t, (int, float)) and not isinstance(t, bool) and t <= now]
    if not keep:
        return None
    return {"t0": int(times[keep[0]]) - 3600,
            "rain": [min(500000, um(rain, k) + um(showers, k)) for k in keep],
            "et0": [min(5000, um(et0, k)) for k in keep]}


def hourly_url(lat, lon, past_hours=240, ahead=SNOW_AHEAD_H):
    """The road-surface / snow kernel's request: past_hours before the current hour and ahead after it (snow.py:
    240 + 6 with winter, the pack's memory; 24 + 6 for wet roads alone). Open-Meteo's forecast_hours start with the
    current hour: one more."""
    q = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "hourly": ",".join(SNOW_HOURLY),
         "past_hours": int(past_hours), "forecast_hours": int(ahead) + 1, "wind_speed_unit": "ms",
         "timeformat": "unixtime", "timezone": "auto", "cell_selection": "land"}
    return API + "?" + urllib.parse.urlencode(q, safe=",")


def _f(v, default=0.0):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else default


def cell(lat, lon):
    """The cache cell (CELL_DEG grid) of a point, as its centre's (lat, lon)."""
    return (round(round(lat / CELL_DEG) * CELL_DEG, 4), round(round(lon / CELL_DEG) * CELL_DEG, 4))


def cloud_base(t, td, low, mid, elev):
    """(base ASL, base above the model ground) in m of the deck the mod draws (max(low, mid)):
    a low deck at the lifting condensation level; a mid deck at least MID_BASE_M above sea level."""
    lcl = LCL_M_PER_K * max(0.0, t - td)
    if low >= mid:
        agl = lcl
    else:
        agl = max(elev + lcl, MID_BASE_M) - elev
    agl = min(max(agl, BASE_MIN_AGL), BASE_MAX_AGL)
    return elev + agl, agl


def derive(om, lat=None, lon=None):
    """The 'weather' message for one Open-Meteo response (pure). lat/lon: the point it reports
    (default: the response's grid point)."""
    cur = om.get("current") or {}
    iv = _f(cur.get("interval"), 900.0) or 900.0
    per_h = 3600.0 / iv
    code = int(_f(cur.get("weather_code"), 0))
    t, td = _f(cur.get("temperature_2m"), 15.0), _f(cur.get("dew_point_2m"), 15.0)
    elev = _f(om.get("elevation"), 0.0)
    rain = (_f(cur.get("rain")) + _f(cur.get("showers"))) * per_h
    snow = _f(cur.get("snowfall")) * per_h                     # cm/h of snow
    if rain == 0 and snow == 0 and _f(cur.get("precipitation")) > 0:    # a sum without its split
        rain = _f(cur.get("precipitation")) * per_h
    for codes, r_min, s_min in CODE_FLOORS:
        if code in codes:
            rain, snow = max(rain, r_min), max(snow, s_min)
    vis = cur.get("visibility")
    vis = _f(vis) if isinstance(vis, (int, float)) and not isinstance(vis, bool) else None
    fog = code in FOG_CODES
    if fog:
        vis = min(vis if vis is not None else FOG_VIS_M, FOG_VIS_M)
    low, mid, high = (_f(cur.get(k)) for k in ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high"))
    base_asl, base_agl = cloud_base(t, td, low, mid, elev)
    ms = _f(cur.get("wind_speed_10m"))
    msg = {"type": "weather", "v": VERSION, "t": int(_f(cur.get("time"), 0)),
           "lat": float(lat if lat is not None else _f(om.get("latitude"))),
           "lon": float(lon if lon is not None else _f(om.get("longitude"))),
           "code": code, "isDay": bool(_f(cur.get("is_day"), 1)),
           "cover": {"total": _f(cur.get("cloud_cover")), "low": low, "mid": mid, "high": high},
           "baseM": round(base_asl, 1), "baseAglM": round(base_agl, 1),
           "rainMmH": round(rain, 3), "snowCmH": round(snow, 3),
           "visM": None if vis is None else round(vis, 1), "fog": fog, "thunder": code >= 95,
           "wind": {"ms": ms, "fromDeg": _f(cur.get("wind_direction_10m")),
                    "gustMs": max(ms, _f(cur.get("wind_gusts_10m"), ms))},
           "tempC": t, "dewC": td, "elevM": elev, "slTempC": round(t + LAPSE * elev, 2),
           "pressureHpa": _f(cur.get("surface_pressure"), 1013.25),
           "capeJkg": round(_f(cur.get("cape")), 1),
           "credit": CREDIT}
    # lightning potential (J/kg): only DWD ICON-D2 has it (Central Europe; null everywhere else, the weather plan's
    # research note 3): the mod's thunder class takes it where present (storm.lua), else the code and the CAPE
    lpi = cur.get("lightning_potential")
    if isinstance(lpi, (int, float)) and not isinstance(lpi, bool) and math.isfinite(lpi):
        msg["lpi"] = round(float(lpi), 2)
    hourly = om.get("hourly") or {}
    now = msg["t"]
    times = hourly.get("time") if isinstance(hourly.get("time"), list) else []
    k = _hour_index(times, now)              # (one entry without past_hours: index 0, as before)
    sp, dr = hourly.get("wind_speed_700hPa"), hourly.get("wind_direction_700hPa")
    if (sp and dr and k < len(sp) and k < len(dr) and isinstance(sp[k], (int, float))
            and isinstance(dr[k], (int, float))):
        msg["aloft"] = {"ms": float(sp[k]), "fromDeg": float(dr[k])}
    hist = history(hourly, now) if now else None
    if hist:
        msg["hist"] = hist
        # ET0 now (um/h): the hour in progress where the block has it, else the last completed one
        et0 = hourly.get("et0_fao_evapotranspiration")
        nxt = next((j for j, t in enumerate(times) if isinstance(t, (int, float)) and t > now), None)
        if isinstance(et0, list) and nxt is not None and nxt < len(et0) and isinstance(et0[nxt], (int, float)):
            msg["et0Umh"] = max(0, min(5000, int(round(_f(et0[nxt]) * 1000))))
        else:
            msg["et0Umh"] = hist["et0"][-1]
    if isinstance(om.get("utc_offset_seconds"), int):
        msg["utcOffsetS"] = om["utc_offset_seconds"]
    if isinstance(om.get("timezone"), str):
        msg["tz"] = om["timezone"]
    return msg


def distance_m(lat1, lon1, lat2, lon2):
    """Great-circle distance (spherical Earth; plenty for a refetch rule)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (dnp.sq(dmath.sin((p2 - p1) / 2))
         + dmath.cos(p1) * dmath.cos(p2) * dnp.sq(dmath.sin(math.radians(lon2 - lon1) / 2)))
    return 2 * 6371008.8 * dmath.asin(min(1.0, math.sqrt(a)))
