"""Mapillary observations pinned for one road build, shared by nested content and skin jobs."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
import re


START_TOKEN = ""
_PROFILE_LIMIT = 32 * 1024


def read_profile_token(user):
    """The served profile's choice, read once before creating any worker pools."""
    if user:
        try:
            with (Path(user) / "settings" / "beamngearth-mapillary.json").open("rb") as stream:
                raw = stream.read(_PROFILE_LIMIT + 1)
            if len(raw) > _PROFILE_LIMIT:
                return ""
            profile = json.loads(raw)
            # A token saved by an earlier release carries no download consent.
            if not isinstance(profile, dict) or profile.get("enabled") is not True:
                return ""
            value = profile["token"]
            return value if isinstance(value, str) and re.fullmatch(r"[!-~]{1,4096}", value) else ""
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            pass
    return ""


def token():
    return START_TOKEN


_sources = ContextVar("mapillary_build_sources", default=None)


@contextmanager
def build_inputs():
    if _sources.get() is not None:
        yield
        return
    reset = _sources.set({})
    try:
        yield
    finally:
        _sources.reset(reset)


def state(source, factory):
    """The source's state for this job, or None for a probe outside a build."""
    sources = _sources.get()
    if sources is None:
        return None
    if source not in sources:
        sources[source] = factory()
    return sources[source]
