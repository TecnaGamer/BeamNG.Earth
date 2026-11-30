"""Mapterhorn release names used in cache paths and the CDN switch."""
import re
from functools import lru_cache


def release_ok(rel):
    """A release can be used as a directory and cannot be a legacy zoom directory."""
    return (isinstance(rel, str) and re.fullmatch(r"[0-9][0-9A-Za-z._-]{0,63}", rel) is not None
            and not rel.isdigit() and ".." not in rel)


@lru_cache(maxsize=16)
def release_dir(release):
    """Preserve distinct pins on filesystems that fold case or strip a trailing dot.

    Percent is outside the release alphabet, so escaping uppercase letters and a final dot is reversible.
    Published numeric versions use their literal names.
    """
    return re.sub(r"[A-Z]|\.$", lambda match: f"%{ord(match[0]):02X}", release)
