"""Mapterhorn release names used in cache paths and the CDN switch."""
import logging
import os
import re
from functools import lru_cache


MT_RELEASE = "0.0.13"       # app pin when the CDN switch names no release
LIST_NAME = "download_urls.json"
LIST_PATH = "dem/mapterhorn/{release}/" + LIST_NAME
COVERAGE_URL = "https://download.mapterhorn.com/" + LIST_NAME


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


_cdn_env = os.environ.get("BNGE_DEM_CDN", "").strip()
MT_CDN_RELEASE = None if _cdn_env.lower() in ("", "off", "0", "none") else _cdn_env
if MT_CDN_RELEASE is not None and not release_ok(MT_CDN_RELEASE):
    logging.getLogger("earthd.dem").warning("dem: invalid Mapterhorn CDN release %r; using app pin %s",
                                           MT_CDN_RELEASE, MT_RELEASE)
    MT_CDN_RELEASE = None


def pinned_release():
    return MT_CDN_RELEASE or MT_RELEASE


@lru_cache(maxsize=16)
def _raw_prefix(release):
    return f"dem/mapterhorn/{release_dir(release)}/"


def mapterhorn_cache_prefix():
    return _raw_prefix(pinned_release())
