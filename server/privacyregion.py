"""Consent defaults for the welcome page. The native policy only reads local settings."""
import fast

NEUTRAL, PERF_OFF, ALL = "neutral", "perf_off", "all"


def _native():
    fast.require(703, "local privacy region")
    if getattr(fast._ef, "PRIVACY_REGION_ABI", None) != 1:
        raise fast.NativeMissing(f"local privacy region needs PRIVACY_REGION_ABI 1: {fast.REBUILD}")
    return fast._ef


def decide(zone, country=""):
    """Return the consent group and the flag that prevents a persistent install ID."""
    return _native().privacy_decide(zone, country)


def for_zone(name):
    return decide(name)[0]


def is_russia(name):
    return decide(name)[1]


def region():
    return _native().privacy_region()
