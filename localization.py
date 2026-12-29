"""Localized launcher text from the catalogs shipped with the mod."""

import json
import locale
import os
from pathlib import Path
import sys

_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
_CATALOGS = _ROOT / "mod/beamng_earth/ui/ui-vue/mods/beamngEarth/locales"


def _native():
    import apppaths
    return apppaths.launcher_kernel("LOCALIZATION_ABI", "launcher localization")


def _read(path):
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError, RecursionError):      # (RecursionError: JSON nested too deep)
        return {}


def _catalog_path(root, raw):
    """The file a catalogs.json key names, or None. The raw key builds the path, so only a plain language tag (no
    '.', separator, NUL, space or device name) whose file resolves inside the locales folder may (Codex r1 P3 on
    #1484: "pl-PL.json/../../x" normalised to pl-pl, and its catalog was read from outside the folder)."""
    if not _native().locale_file_tag(raw):
        return None
    path = root / (raw + ".json")
    try:
        if path.resolve().parent != root.resolve():
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return path


def _system_locale():
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if os.environ.get(name):
            return os.environ[name]
    if os.name == "nt":
        import ctypes
        try:
            kernel = ctypes.windll.kernel32
            if language := locale.windows_locale.get(kernel.GetUserDefaultUILanguage()):
                return language
            buffer = ctypes.create_unicode_buffer(85)
            if kernel.GetUserDefaultLocaleName(buffer, len(buffer)):
                return buffer.value
        except (AttributeError, OSError, ValueError):
            pass
    try:
        return locale.getlocale()[0]
    except ValueError:
        return None


def game_catalog(game_id, root=_CATALOGS):
    """The catalog for the game's own language id (a folder name under the game's /locales/translations/, which need
    not be a language tag: the community translation mod's "ru_community", "ruru_com", "pl_com"), matched exactly
    (case aside) against each catalog's gameLocales; None when none claims it."""
    if not isinstance(game_id, str) or not game_id.strip():
        return None
    wanted = game_id.strip().lower()
    for tag, meta in _read(root / "catalogs.json").items():
        games = meta.get("gameLocales") if isinstance(meta, dict) else None
        if isinstance(games, list) and any(isinstance(g, str) and g.lower() == wanted for g in games):
            return tag
    return None


def game_language(user_dir):
    """The language chosen in the game's options (userLanguage in <user folder>/settings/cloud/settings.json, the
    game's 0.40 settings file; settings/settings.json before), as a catalog tag or the game's own id; None when it is
    Automatic or unreadable."""
    if not user_dir:
        return None
    for name in (("cloud", "settings.json"), ("settings.json",)):
        chosen = _read(Path(user_dir, "settings", *name)).get("userLanguage")
        if isinstance(chosen, str) and chosen.strip():
            return game_catalog(chosen) or chosen
    return None


def _parameters(value, key=None):
    """Names in a usable launcher template, or None for an unsafe one."""
    names = _native().locale_parameters(value, key)
    return set(names) if names is not None else None


class Translator:
    def __init__(self, language="en", root=_CATALOGS):
        self._ef = _native()
        root = Path(root)
        manifest = _read(root / "catalogs.json")
        files = {tag: path for tag in manifest if (path := _catalog_path(root, tag)) is not None}
        chain = self._ef.locale_chain(language, manifest, files)
        self.language = chain[0]
        catalogs = [_read(path) if (path := files.get(tag) or _catalog_path(root, tag)) else {} for tag in chain]
        self.english = catalogs[-1]
        self.messages = self._ef.locale_messages(catalogs)

    def prompt(self, key, required=(), **params):
        """Return readable confirmation text, or None when its catalog data are unsafe to use."""
        return self._ef.locale_prompt(key, self.messages.get(key), required, params)

    def english_disclosure(self, key, expected):
        """Check the actual English source, even when a regional translation can be rendered."""
        return self._ef.locale_disclosure(key, self.english.get(key), expected)

    def t(self, key, **params):
        return self._ef.locale_render(self.messages.get(key) if isinstance(key, str) else None, params)


_translator = None


def configure(language=None, game=None):
    """language (--language) first, then BNE_LANGUAGE, then the game's own language setting (game: a user folder),
    then the system's."""
    global _translator
    _translator = Translator(language or os.environ.get("BNE_LANGUAGE") or game_language(game) or _system_locale())


def _current():
    global _translator
    if _translator is None:
        _translator = Translator()
    return _translator


def t(key, **params):
    return _current().t(key, **params)


def prompt(key, required=(), **params):
    return _current().prompt(key, required, **params)


def english_disclosure(key, expected):
    return _current().english_disclosure(key, expected)
