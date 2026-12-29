"""Cliff-only startup choices; the environment opt-in always wins over saved settings."""
from dataclasses import dataclass
import json
import os
from functools import lru_cache
from pathlib import Path
import hashlib

# Minimum native interface required by this feature, independent of upstream releases.
CLIFF_KERNEL = 616  # (the native module 616: lib.rs; 608-615 kept for other branches)
DEBUG = os.environ.get("BNE_CLIFFS_DEBUG", "off").strip().lower() in {"1", "on", "true"}

KEYS = ("naturalCliffs", "cliffRoadCuts", "cliffDetail", "cliffTextures")
# Near/canyon grid subdivisions, then projected-size multiplier for earlier LODs.
# High/Extreme extend detail range without increasing the maximum mesh density.
DETAILS = {"low": (4, 2, 2.0), "medium": (6, 3, 1.5), "normal": (8, 4, 1.0),
           "high": (8, 4, .75), "extreme": (8, 4, .5)}
PRESET_DETAIL = {"low": "low", "medium": "medium", "high": "normal", "ultra": "high", "extreme": "extreme"}


def geometry_identity(directory=None):
    """Digest cliff-only references without altering the shared source fingerprint."""
    root = Path(__file__).parent if directory is None else Path(directory)
    digest = hashlib.sha256()
    for name in ('cliff_height.png', 'cliff_cut_height.png', 'cliff_arid_cut_height.png',
                 'cliff_canyon_height.png', 'cliff_transition_means.json'):
        path = root / name
        if path.is_file():
            digest.update(name.encode() + b'\0' + path.read_bytes())
    return digest.hexdigest()


@lru_cache(maxsize=1)
def _geometry_identity():
    return geometry_identity()


def choices(settings):
    """Normalize saved controls, including presets from before these controls existed."""
    # (the one grammar of saved values, experimental.saved_bool / saved_enum, as the mod's settings.lua reads the file:
    # "false" and 0 are off, Codex r279-flip3 #1; a null is a missing key, as in the mod's Lua table)
    from experimental import saved_bool, saved_enum
    detail = settings.get("cliffDetail")
    if detail is None:
        detail = PRESET_DETAIL.get(saved_enum(settings.get("quality"), tuple(PRESET_DETAIL)), "normal")
    return dict(naturalCliffs=saved_bool(settings.get("naturalCliffs")) is not False,
                cliffRoadCuts=saved_bool(settings.get("cliffRoadCuts")) is not False,
                cliffDetail=saved_enum(detail, DETAILS) or "normal",
                cliffTextures="4k" if saved_enum(settings.get("cliffTextures"), ("4k",)) else "bundled")


def available(env=None):
    env = os.environ if env is None else env
    return env.get("BNE_CLIFFS", "off").strip().lower() in {"1", "on", "true"}


CHOICES_ENV = "BNGEARTH_CLIFF_CHOICES"     # a start's frozen cliff choice (JSON of choices()), for its other processes
START_ENV = "BNGEARTH_START_SETTINGS"     # (srvrestart.START_ENV: the restart page's start view; its values hold it too)


def _published(env):
    """The settings dict a supervisor or the server published for this start (CHOICES_ENV first, then START_ENV's
    "values"); {} when the variable is there but does not parse; None when neither exists."""
    for name, part in ((CHOICES_ENV, None), (START_ENV, "values")):
        text = env.get(name)
        if text is None:
            continue
        try:
            d = json.loads(text)
            if part is not None:
                d = d[part]
        except (ValueError, KeyError, TypeError, IndexError, RecursionError):
            return {}
        return d if isinstance(d, dict) else {}
    return None


def frozen_env(env, settings=None):
    """env with this start's cliff choice frozen in CHOICES_ENV: from settings (a start's one read), else the choice
    already published in env, else, the ONE place that reads the settings file, env's BNGE_USER_DIR read once (an
    explicit start point that is its own start: the installer, cliffstock.prepare_enabled outside a supervisor). What a
    supervisor hands its cliff preparation and its server, so no later step reads the file. Saved High+ can publish a projected
    face independently. Explicit off leaves the environment unchanged. No import and no CliffSettings.from_env
    reads the file (tq259 round 7, Codex r259f #2: a cold import read the process's own folder first)."""
    if not available(env):
        if projected(env, settings):
            return dict(env, **{CHOICES_ENV: '{"projected":true}'})
        if settings is not None and projected(env):
            return dict(env, **{CHOICES_ENV: '{}'})
        return env
    if settings is None and _published(env) is None:
        from experimental import read_settings
        settings = read_settings(env.get("BNGE_USER_DIR"))
    return dict(env, **{CHOICES_ENV: CliffSettings.from_env(env, settings).published()})


def projected(env, settings=None):
    """Only the lightweight geotile face on saved High+ presets. An explicit
    BNE_CLIFFS choice always wins, including off. No secondary settings read."""
    if "BNE_CLIFFS" in env:
        return False
    if settings is None:
        return CHOICES_ENV in env and (_published(env) or {}).get("projected") is True
    return (isinstance(settings, dict) and settings.get("quality") in ("high", "ultra", "extreme")
            and choices(settings)["naturalCliffs"])


@dataclass(frozen=True)
class CliffSettings:
    natural: bool = False
    road_cuts: bool = False
    detail: str = "normal"
    textures: str = "bundled"
    projected: bool = False

    @classmethod
    def from_env(cls, env=None, settings=None):
        """The cliff choice of a process: settings (a start's one read) when given, else the frozen choice published
        for it (CHOICES_ENV, then START_ENV's values), else the defaults. Never reads the settings file (frozen_env is
        the one reader, at a start point: tq259 round 7, Codex r259f #2); a published value that does not parse is the
        defaults too (round 6, r259e #2)."""
        env = os.environ if env is None else env
        if not available(env):
            return cls(projected=projected(env, settings))
        if settings is None:
            settings = _published(env)
        values = choices(settings if isinstance(settings, dict) else {})
        return cls(values["naturalCliffs"], values["cliffRoadCuts"], values["cliffDetail"], values["cliffTextures"])

    def published(self):
        """CHOICES_ENV's value for this choice."""
        if self.projected:
            return '{"projected":true}'
        return json.dumps(dict(naturalCliffs=self.natural, cliffRoadCuts=self.road_cuts, cliffDetail=self.detail,
                               cliffTextures=self.textures), sort_keys=True, separators=(",", ":"))

    @property
    def enabled(self):
        return self.natural or self.road_cuts

    @property
    def cache_key(self):
        return ("dynamic-cliffs-v27", self.natural, self.road_cuts, self.detail, DEBUG, _geometry_identity() if self.enabled else None)

    @property
    def cache_parts(self):
        """No placeholder arguments in upstream keys when the feature is off."""
        return (self.cache_key,) if self.enabled else ()

    @property
    def cache_options(self):
        return {"cliffs": self.cache_key} if self.enabled else {}

    @property
    def content_parts(self):
        if not self.projected:
            return self.cache_parts
        import cliffcolors
        return (("sheer-rock", 21, cliffcolors.photo_chain()),)     # (its colour: the server's photo sources)

    @property
    def profile(self):
        return DETAILS[self.detail]


def capture_startup(settings=None):
    """Freeze the server's cliff choice before any worker process starts: from settings (earthd: the start's one read,
    the supervisor's snapshot or a hand start's own read), published in CHOICES_ENV for the workers whatever the restart
    page's state, and into START_ENV's values for that page. A supervised server honours its supervisor's publication
    for this generation (CHOICES_ENV present: the choice its cliff preparation and the mod's texture plan took, "{}"
    from a failed freeze included), never its own read over it (tq259 round 16, Codex r259t P3-3: with a failed
    freeze the preparation took the bundled textures and the server republished the saved 4k to its workers and the
    restart page); settings decide only a direct start (nothing published)."""
    global SETTINGS
    SETTINGS = CliffSettings.from_env(settings=None if os.environ.get(CHOICES_ENV) is not None else settings)
    if SETTINGS.projected or available():
        os.environ[CHOICES_ENV] = SETTINGS.published()
    if available():
        try:
            snapshot = json.loads(os.environ.get(START_ENV, "{}"))
        except (ValueError, RecursionError):
            snapshot = {}
        if not isinstance(snapshot, dict):
            snapshot = {}
        values = snapshot.get("values")
        if not isinstance(values, dict):
            values = {}
        values.update(naturalCliffs=SETTINGS.natural, cliffRoadCuts=SETTINGS.road_cuts,
                      cliffDetail=SETTINGS.detail, cliffTextures=SETTINGS.textures)
        snapshot["values"] = values
        os.environ[START_ENV] = json.dumps(snapshot)


SETTINGS = CliffSettings.from_env()     # (the published choice or the defaults: no file read at import, round 7)
