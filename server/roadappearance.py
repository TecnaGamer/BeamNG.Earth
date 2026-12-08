"""Validated startup settings shared by Earth, its supervisors and generation workers."""

import math
import os
import re

ENV = "BNE_ROAD_APPEARANCE"
KEYS = ("roadAppearance", "roadColor", "roadStrength")
PRESETS = {"darkGray": "#555555", "charcoal": "#303030", "almostBlack": "#181818"}
DEFAULT_COLOR = PRESETS["darkGray"]


def settings(values):
    preset = values.get("roadAppearance")
    if not isinstance(preset, str) or preset not in (*PRESETS, "custom"):
        preset = "original"
    color = values.get("roadColor")
    color = color.strip().removeprefix("#") if isinstance(color, str) else ""
    color = "#" + color.upper() if re.fullmatch(r"[a-fA-F0-9]{6}", color) else DEFAULT_COLOR
    try:
        strength = float(values.get("roadStrength", 100))
    except (TypeError, ValueError, OverflowError):
        strength = 100
    strength = float(min(100, max(0, strength))) if math.isfinite(strength) else 100.0
    return dict(zip(KEYS, (preset, color, strength)))


def cache_value(values):
    """Canonical effective tint, omitted for stock rendering or zero strength."""
    normalized = settings(values)
    preset, color, strength = (normalized[key] for key in KEYS)
    if preset == "original" or strength == 0:
        return None
    return f"{PRESETS.get(preset, color)[1:]}:{strength}"


def active(environ=os.environ):
    color, _, strength = environ.get(ENV, "").partition(":")
    if not re.fullmatch(r"[a-fA-F0-9]{6}", color):
        return None
    try:
        share = float(strength) / 100
    except ValueError:
        return None
    if not 0 < share <= 1:
        return None
    return (*(int(color[i:i + 2], 16) for i in (0, 2, 4)), share)


def photo_key(enabled=True):
    """Extra key parts for imagery that can contain painted pavement."""
    tint = active() if enabled else None
    return (("road-appearance", *tint),) if tint is not None else ()
