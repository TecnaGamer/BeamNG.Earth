"""Optional authored cliff sources. Network and conversion happen only at startup.

The bundled sources always remain usable. The CDN URL is supplied by the
maintainer after publication; no guessed production endpoint is contacted.
"""
import json
import os
import sys
from pathlib import Path
import tempfile
from urllib.parse import urljoin, urlsplit
from urllib.request import url2pathname

PACK_URL_ENV = 'BNE_CLIFFS_PACK_URL'
OFFLINE_ENV = 'BNGEARTH_PREP_OFFLINE'   # '1': the server starts --offline; its supervisor's preparation fetches nothing
MAX_MANIFEST_BYTES = 64 * 1024
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_PACK_BYTES = 512 * 1024 * 1024


def pack_url(env, cache, fetcher):
    """Discover the published pack, or an explicitly selected local test pack."""
    override = env.get(PACK_URL_ENV, '').strip()
    if override:
        # Windows drive letters are parsed as schemes; recognize paths first.
        path = Path(override)
        base = path.resolve().as_uri() if path.is_absolute() or not urlsplit(override).scheme else override
    else:
        import cdn
        entry = cdn.switch(fetcher, str(cache)).get('cliffs')
        if not isinstance(entry, dict) or entry.get('enabled') is not True:
            return None
        base = entry.get('base')
        if not isinstance(base, str) or urlsplit(base).scheme != 'https':
            return None
    return base.rstrip('/') + '/manifest.json'


def _read(url, fetcher, limit, local=False):
    """Bound local test reads; all HTTP traffic uses the shared download system."""
    parts = urlsplit(url)
    if local and parts.scheme == 'file' and not parts.netloc:
        with Path(url2pathname(parts.path)).open('rb') as stream:
            body = stream.read(limit + 1)
        if len(body) > limit:
            raise ValueError('local pack file exceeds size limit')
        return body
    if parts.scheme != 'https' and not (
            local and parts.scheme == 'http' and parts.hostname in ('localhost', '127.0.0.1', '::1')):
        raise ValueError('texture URLs require HTTPS (local overrides also allow files and loopback HTTP)')
    return fetcher.get(url, kind='demand', max_bytes=limit).body


def pack_path(source):
    name = Path(source).name
    family = name.split('_', 1)[0]
    return f"{family if family in ('natural', 'limestone', 'arid', 'canyon') else 'shared'}/{name}"


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _cached_manifest(path, limit):
    with path.open('rb') as stream:
        return stream.read(limit + 1)


def _decode(path):
    from PIL import Image
    with Image.open(path) as image:
        if (image.format != 'WEBP' or max(image.size) > 4096
                or any(n & (n - 1) for n in image.size) or getattr(image, 'n_frames', 1) != 1):
            raise ValueError('unsupported texture image')
        image.load()


def resolve(entries, cache, *, url=None, fetcher=None, diagnostic=print, local=False):
    """Return verified optional sources by bundled source path, or bundled fallbacks.

    Only exact allowlisted filenames can be downloaded. A complete manifest is
    validated before file requests; one bad file cannot discard other valid maps.
    """
    if not url:
        diagnostic('Cliffs: 4K pack is not published yet; using bundled textures.')
        return {}
    allowed = {pack_path(e['source']): e['source'] for e in entries.values()}
    cache = Path(cache)
    try:
        if fetcher is None:
            import netfetch
            fetcher = netfetch.default_fetcher()
        import modtextures
        ef = modtextures.native()
        if 'fast' in sys.modules:
            import fast
            fast.require(703, 'optional cliff textures')
        if getattr(ef, 'VERSION', 0) < 703 or getattr(ef, 'CLIFF_PACK_ABI', None) != 1:
            raise RuntimeError('cliff sources need CLIFF_PACK_ABI 1: rebuild with python3 tools/build_native.py')
    except Exception as exc:
        diagnostic(f'Cliffs: optional texture pack unavailable ({exc}); using bundled textures.')
        return {}

    def fetch(name, limit):
        return _read(url if name is None else urljoin(url, name), fetcher, limit, local)

    limits = (MAX_MANIFEST_BYTES, MAX_SOURCE_BYTES, MAX_PACK_BYTES)
    return ef.cliff_resolve(url, cache, allowed, limits, fetch, _cached_manifest, json.loads, _atomic, _decode, diagnostic)


def source_overrides(entries, env):
    """Resolve only an explicit 4K choice behind the master opt-in."""
    from cliffsettings import CliffSettings
    settings = CliffSettings.from_env(env)
    if not settings.enabled or settings.textures != '4k':
        return {}
    entries = {p: e for p, e in entries.items() if '/cliff/' in p}
    if not entries:
        return {}
    import apppaths
    cache = Path(env.get('BNGE_CACHE_DIR') or apppaths.app_settings().get('cacheDir')
                 or apppaths.default_cache_dir())
    try:
        import netfetch
        # (a server started --offline: its supervisor put OFFLINE_ENV into the preparation's env only; the files
        # already verified in the cache are used, nothing is requested: tq259 round 8, Codex r259j #4c)
        fetcher = netfetch.Fetcher(offline=True) if env.get(OFFLINE_ENV) == '1' else netfetch.default_fetcher()
        url = pack_url(env, cache, fetcher)
        return resolve(entries, cache / 'cliff-textures-v1', url=url, fetcher=fetcher,
                       local=bool(env.get(PACK_URL_ENV, '').strip()))
    except Exception as exc:
        print(f'Cliffs: optional pack discovery failed ({exc}); using bundled textures.')
        return {}


def prepare(user_dir, env, diagnostic=print):
    """Apply only authored cliff textures on a settings restart, retaining other stamps."""
    import modtextures
    from cliffsettings import CliffSettings
    env = dict(env, BNGE_USER_DIR=str(user_dir))
    if not CliffSettings.from_env(env).enabled:
        return
    entries = {p: e for p, e in modtextures.manifest().items() if '/cliff/' in p}
    dest = Path(user_dir) / 'mods/unpacked/beamng_earth'
    if not dest.is_dir():
        return
    old_stamp = modtextures.read_stamp(dest)
    todo = modtextures.plan(entries=entries, env=env)
    keep = modtextures.reusable(dest, todo)
    if len(keep) == len(todo):
        return
    diagnostic('Cliffs: preparing selected texture quality before starting the world server.')
    modtextures.build(dest, todo, keep)
    stamp = {p: e for p, e in old_stamp.items() if p not in todo}
    stamp.update(modtextures.read_stamp(dest))
    _atomic(dest / modtextures.STAMP, json.dumps(stamp, sort_keys=True).encode())
