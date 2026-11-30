"""Localized launcher text from the catalogs shipped with the mod."""

import json
import locale
import math
import os
from pathlib import Path
import re
import sys

_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
_CATALOGS = _ROOT / "mod/beamng_earth/ui/ui-vue/mods/beamngEarth/locales"
_PLACEHOLDER = re.compile(r"\{([a-zA-Z][a-zA-Z0-9_]*)\}")


def _read(path):
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def _tag(value):
    if not isinstance(value, str):
        return ""
    value = value.strip().split(".", 1)[0].split("@", 1)[0].replace("_", "-").lower()
    return value if re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*", value) else ""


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


def _parameters(value):
    if not isinstance(value, str) or not value.strip() or set(_PLACEHOLDER.sub("", value)) & set("{}"):
        return None
    return set(_PLACEHOLDER.findall(value))


class Translator:
    def __init__(self, language="en", root=_CATALOGS):
        manifest = _read(root / "catalogs.json")
        tags = {_tag(tag): tag for tag in manifest if _tag(tag)}
        for tag, meta in manifest.items():
            if _tag(tag) and isinstance(meta, dict) and isinstance(meta.get("aliases"), list):
                for alias in meta["aliases"]:
                    if _tag(alias):
                        tags.setdefault(_tag(alias), tag)
        chain = []
        parts = _tag(language).split("-")
        while parts:
            part = "-".join(parts)
            match = tags.get(part)
            if match and (not chain or _tag(match) == part):
                chain.append(match)
            parts.pop()
        if "en" not in chain:
            chain.append("en")
        self.language = chain[0]
        catalogs = [_read(root / (tag + ".json")) for tag in chain]
        self.messages = {}
        for key, text in catalogs[-1].items():
            signature = _parameters(text)
            if not key.startswith("launcher.") or signature is None:
                continue
            self.messages[key] = next((catalog[key] for catalog in catalogs if
                                       _parameters(catalog.get(key)) == signature), text)

    def t(self, key, **params):
        value = self.messages.get(key, "—") if isinstance(key, str) else "—"

        def substitute(match):
            value = params.get(match[1])
            if type(value) in (str, int) or (type(value) is float and math.isfinite(value)):
                return str(value)
            return "—"

        return _PLACEHOLDER.sub(substitute, value)


_translator = None


def configure(language=None, game=None):
    """language (--language) first, then BNE_LANGUAGE, then the game's own language setting (game: a user folder),
    then the system's."""
    global _translator
    _translator = Translator(language or os.environ.get("BNE_LANGUAGE") or game_language(game) or _system_locale())


def t(key, **params):
    global _translator
    if _translator is None:
        _translator = Translator()
    return _translator.t(key, **params)
