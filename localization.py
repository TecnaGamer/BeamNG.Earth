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
# What catalog text must not hand a console or a native dialog (Codex r1 P2 2/3 on #1484): C0 controls but tab and
# newline (ESC starts an ANSI sequence: a clear-screen erased the update disclosure; CR overwrites a line; NUL ends a
# dialog's text early and subprocess refuses it), DEL, C1 (CSI, NEL), lone surrogates (no encoder takes them: zenity's
# argument raised UnicodeEncodeError), bidi embeddings, overrides and isolates, and the line/paragraph separators.
_UNSAFE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029\u202a-\u202e\u2066-\u2069]")
# (the keys the launcher uses: its own, and the engine patches' purposes in its failed-patch warning, launcher.py
# ENGINE_PATCHES: without them every warning showed a dash for the purpose, Codex r1 P3 on #1484)
_LAUNCHER_KEYS = ("launcher.", "enginePatch.")


def _read(path):
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError, RecursionError):      # (RecursionError: JSON nested too deep)
        return {}


def _tag(value):
    if not isinstance(value, str):
        return ""
    value = value.strip().split(".", 1)[0].split("@", 1)[0].replace("_", "-").lower()
    return value if re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*", value) else ""


_FILE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")
# (Windows opens a device for these names whatever the extension: "con.json" is the console)
_DEVICES = {"con", "prn", "aux", "nul"} | {f"{p}{n}" for p in ("com", "lpt") for n in range(10)}


def _catalog_path(root, raw):
    """The file a catalogs.json key names, or None. The raw key builds the path, so only a plain language tag (no
    '.', separator, NUL, space or device name) whose file resolves inside the locales folder may (Codex r1 P3 on
    #1484: "pl-PL.json/../../x" normalised to pl-pl, and its catalog was read from outside the folder)."""
    if not isinstance(raw, str) or not _FILE_TAG.fullmatch(raw) or raw.casefold() in _DEVICES:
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


def _parameters(value):
    """The placeholders of usable catalog text, or None (not text, blank, a stray brace or an unsafe character: that
    key falls back to English, and English text like that is not used at all)."""
    if not isinstance(value, str) or not value.strip() or set(_PLACEHOLDER.sub("", value)) & set("{}") \
            or _UNSAFE.search(value):
        return None
    return set(_PLACEHOLDER.findall(value))


class Translator:
    def __init__(self, language="en", root=_CATALOGS):
        root = Path(root)
        manifest = _read(root / "catalogs.json")
        files = {tag: _catalog_path(root, tag) for tag in manifest}
        files = {tag: path for tag, path in files.items() if path is not None and _tag(tag)}
        tags = {_tag(tag): tag for tag in files}
        for tag, meta in manifest.items():
            if tag in files and isinstance(meta, dict) and isinstance(meta.get("aliases"), list):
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
        catalogs = [_read(path) if (path := files.get(tag) or _catalog_path(root, tag)) else {} for tag in chain]
        self.english = catalogs[-1]
        self.messages = {}
        for key, text in self.english.items():
            signature = _parameters(text)
            if not isinstance(key, str) or not key.startswith(_LAUNCHER_KEYS) or signature is None:
                continue
            self.messages[key] = next((catalog[key] for catalog in catalogs if
                                       _parameters(catalog.get(key)) == signature), text)

    def prompt(self, key, required=(), **params):
        """Return readable confirmation text, or None when its catalog data are unsafe to use."""
        template = self.messages.get(key)
        if _parameters(template) != set(required) or not any(
            c.isalpha() for c in _PLACEHOLDER.sub("", template)
        ) or any(
            not isinstance(params.get(name), str) or not any(c.isalnum() for c in params[name])
            for name in required
        ):
            return None
        text = self.t(key, **params)
        # (a NUL ends a native dialog's text early: Windows shows the prefix and still returns Yes; Linux's argv refuses it)
        return text if text.strip() != key and any(c.isalnum() for c in text) and "\0" not in text else None

    def english_disclosure(self, key, expected):
        """Check the actual English source, even when a regional translation can be rendered."""
        text = self.english.get(key)
        if _parameters(text) == set() and " ".join(text.split()) == " ".join(expected.split()):
            return text

    def t(self, key, **params):
        value = self.messages.get(key, "—") if isinstance(key, str) else "—"

        def substitute(match):
            value = params.get(match[1])
            if type(value) in (str, int) or (type(value) is float and math.isfinite(value)):
                return _UNSAFE.sub("?", str(value))     # (a path or a server's text: no control or lone surrogate)
            return "—"

        return _PLACEHOLDER.sub(substitute, value)


_translator = None


def configure(language=None):
    global _translator
    _translator = Translator(language or os.environ.get("BNE_LANGUAGE") or _system_locale())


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
