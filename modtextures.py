"""The mod's block-compressed textures, made on the player's computer (2026-11-13; standard library + the native module).

The game must only ever load DDS (a PNG a material names is converted by the engine's TextureCooker at run time, which
has deadlocked the game under heavy loading: 2026-11-11), but BC7 / BC5 / BC4 hardly compress, and 162 MB of them
(v1.9.1-beta.dev.414) made the download 58 MB bigger. So the download carries their lossless sources
(mod/texture_sources: WebP, and for a texture set's normal and roughness maps only the colour map they are computed
from), and install.py encodes them into the installed mod at the paths the materials name (earthfast.texture_dds_files,
native/earthfast/src/texdds.rs: deterministic, every CPU).

    mod/texture_sources/textures.json   {"textures": {DDS path in the mod: {"source": path under mod/texture_sources,
                                         "format": "BC7_SRGB" | "BC7" | "BC5" | "BC4", "role": "color" | "normal" |
                                         "data", "derive": "" | "normal_fft:S" | ...}}}

The installed copy keeps STAMP (<mod>/.bne_textures.json): each DDS's key (its source's SHA-256, its format, role,
derive and the encoder's TEXDDS_ID) and its own SHA-256, so an update encodes only the textures whose key changed
(tools/mod_textures_dds.py makes the sources from the build tools' PNGs; tools/package.py encodes them for the BeamMP
server's client zip)."""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
SOURCES = os.path.join(ROOT, "mod", "texture_sources")
MANIFEST = os.path.join(SOURCES, "textures.json")
STAMP = ".bne_textures.json"
NATIVE = 648                    # the earthfast version with texdds (648: its "coverage" derive, the twig cards' mips)
DDS_BATCH_SIZE = 24             # bound the encoder's decoded levels and outputs in memory


class TexturesError(RuntimeError):
    """The textures could not be made (no native module, a source missing, an encode failed)."""


def native():
    """DDS codec used by the installer and caller-provided encoder callbacks."""
    return _module()


def _module():
    """The earthfast module (bundled in the app, else server/earthfast.abi3.so / .pyd beside this file) at NATIVE or newer."""
    try:
        import earthfast
    except ImportError:
        server = os.path.join(ROOT, "server")
        if server not in sys.path:
            sys.path.insert(0, server)
        try:
            import earthfast
        except ImportError as e:
            raise TexturesError(f"the native module (server/earthfast) could not be loaded: {e}") from None
    if getattr(earthfast, "VERSION", 0) < NATIVE or not hasattr(earthfast, "texture_dds_files"):
        raise TexturesError(f"the native module (server/earthfast) is version {getattr(earthfast, 'VERSION', 0)}, "
                            f"older than {NATIVE}: rebuild it with python3 tools/build_native.py")
    return earthfast


def manifest(path=MANIFEST):
    """{DDS path in the mod: entry} of the textures made at install time ({} without a manifest)."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)["textures"]
    except FileNotFoundError:
        return {}


def _installer():
    # The installer can run before server dependencies (including NumPy)
    # are installed. The running server additionally checks its own ABI.
    ef = _module()
    if "fast" in sys.modules:
        import fast
        fast.require(703, "texture installation")
    for feature in ("TEXTURE_PLAN_ABI", "TEXTURE_INSTALL_ABI", "TEXTURE_STAMP_ABI"):
        if getattr(ef, "VERSION", 0) < 703 or getattr(ef, feature, None) != 1:
            raise TexturesError(f"texture installation needs {feature} 1: rebuild with python3 tools/build_native.py")
    return ef


def _sha256_file(path, fallback, read):
    """Keep missing primary and missing bundled-source errors distinct."""
    try:
        return read(path)
    except OSError as err:
        if fallback:
            raise
        raise TexturesError(f"texture source missing: {err}") from None


def plan(sources=SOURCES, entries=None, *, env=None):
    """Plan enabled textures, skipping opt-in sources before any file access.

    An entry's optional requires_any lists startup flags; at least one must be
    explicitly enabled. Shared maps therefore encode once for either category.
    Missing enabled sources raise TexturesError. env defaults to this process.
    """
    entries = manifest(os.path.join(sources, "textures.json")) if entries is None else entries
    env = os.environ if env is None else env
    wall = False
    if "BNGEARTH_CLIFF_CHOICES" in env:
        # A launcher's frozen choice. Standalone tools can plan without server on sys.path.
        server = os.path.join(ROOT, "server")
        if server not in sys.path:
            sys.path.insert(0, server)
        from cliffsettings import projected
        wall = projected(env)
    entries = {rel: e for rel, e in entries.items() if not e.get("requires_any") or
               (wall and rel.endswith(("/cliff/natural_base.color.dds", "/cliff/natural_near.normal.dds"))) or any(
        env.get(flag, "off").strip().lower() in {"1", "on", "true"} for flag in e["requires_any"])}
    if not entries:
        return {}
    encoder = native().TEXDDS_ID
    overrides = {}
    if not wall and any("/cliff/" in rel for rel in entries):
        import clifftextures
        from cliffsettings import CliffSettings
        # (the choice its caller froze in env, or the defaults: no settings read here; the start points freeze it,
        # install.freeze_cliff_choice and the supervisors: tq259 round 7, design review r259g F2)
        if not CliffSettings.from_env(env).enabled:
            entries = {rel: e for rel, e in entries.items() if "/cliff/" not in rel}
        overrides = clifftextures.source_overrides(entries, env)
    return _installer().texture_plan(sources, entries, overrides, encoder, _sha256_file)


def read_stamp(mod_dir):
    try:
        with open(os.path.join(mod_dir, STAMP), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def reusable(mod_dir, todo):
    """The Rust installer checks each matching key, file size and digest."""
    return _installer().texture_reusable(mod_dir, todo, read_stamp(mod_dir)) if todo else set()


def current(mod_dir, todo):
    """Check the same stamp snapshot for both the installed set and its file digests."""
    stamp = read_stamp(mod_dir)
    if stamp.keys() != todo.keys():
        return False
    return not todo or len(_installer().texture_reusable(mod_dir, todo, stamp)) == len(todo)


def build(mod_dir, todo, keep=(), threads=0, cache_dir=None):
    """Encode missing DDS in bounded batches, then publish the completed stamp."""
    t0 = time.time()
    ef = _installer()
    if not todo:
        ef.texture_stamp(os.path.join(mod_dir, STAMP), {})
        return 0, len(keep), time.time() - t0
    encoded, cached, bad, stamp = ef.texture_install(
        mod_dir, todo, keep, cache_dir or None, DDS_BATCH_SIZE, int(threads or os.cpu_count() or 4),
        native().texture_dds_files)
    if bad:
        raise TexturesError("could not make the textures:\n  " + "\n  ".join(bad))
    ef.texture_stamp(os.path.join(mod_dir, STAMP), stamp)
    return encoded, len(keep) + cached, time.time() - t0


def generated(todo):
    """The paths (relative to the mod, '/'-separated) this module writes into an installed mod: not part of its source."""
    return set(todo) | {STAMP}


if __name__ == "__main__":
    # python3 modtextures.py DIR: the textures made into DIR (a copy of mod/beamng_earth), with the timing
    import argparse
    ap = argparse.ArgumentParser(description="Make the mod's DDS textures from mod/texture_sources into a mod folder.")
    ap.add_argument("mod_dir")
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--force", action="store_true", help="encode every texture again")
    a = ap.parse_args()
    todo = plan()
    keep = set() if a.force else reusable(a.mod_dir, todo)
    n, r, s = build(a.mod_dir, todo, keep, a.threads)
    print(f"{n} textures encoded, {r} reused, {s:.1f} s ({a.threads or os.cpu_count()} threads)")
