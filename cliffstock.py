"""Private cliff detail assets from the player's game; never inputs to packaging.

Call before streaming, with a destination under the game user's temp folder.
The stamp covers the recipe, encoder, source archive members and output bytes.
Missing or damaged stock data disables contact decoration, not the cliffs.
"""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import zipfile

import modtextures

RECIPE = "cliff-contact-1"
PREFIX = "assets/materials/terrain/rock/t_dirt_rocky/t_dirt_rocky"
COPIES = {
    "_b.color.dds": "source.color.dds",
    "_nm.normal.dds": "normal.dds",
    "_ao.data.dds": "ao.data.dds",
    "_r.data.dds": "roughness.data.dds",
}
MATERIAL = "bne_cliff_contact_strip"
VIRTUAL_ROOT = "/temp/beamngEarth/shapes/cliff_contact_v1/"
OUTPUTS = {*COPIES.values(), "coverage.data.dds", "threshold.data.dds", "contact.materials.json"}


def prepare_enabled(game_dir, user_dir, *, env=None, diagnostic=print):
    """Startup entry point; resolve the game lazily, only for enabled categories."""
    env = os.environ if env is None else env
    enabled = env.get("BNE_CLIFFS", "off").strip().lower() in {"1", "on", "true"}
    if not enabled:
        return None
    modtextures.native()  # Also makes server modules available to standalone installers.
    from cliffsettings import CliffSettings
    # (the choice its caller froze in env: the supervisor's start read, the installer's one read; never a settings
    # read here, tq259 round 7, design review r259g F2; nothing frozen: the defaults)
    env = dict(env, BNGE_USER_DIR=str(user_dir))
    if not CliffSettings.from_env(env).enabled:
        return None
    import clifftextures
    clifftextures.prepare(user_dir, env, diagnostic)
    game = game_dir() if callable(game_dir) else game_dir
    contact = prepare(game, user_dir, enabled=True, diagnostic=diagnostic)
    prepare_ground(game, user_dir, enabled=True, diagnostic=diagnostic)
    prepare_models(game, user_dir, enabled=True, diagnostic=diagnostic)
    return contact


MODEL_ROOT = "/temp/beamngEarth/shapes/cliff_talus_v4/"
MODEL_SOURCES = {
    "Utah": ("utah_boulder_1", "utah_boulder_3", "utah_boulder_5",
             "utah_rock_big_2_b", "utah_rock_big_2_d"),
    "johnson_valley": tuple(f"s_rocks_desert_collection_0{i}" for i in range(1, 4)),
}
MODEL_MATERIALS = {"utah_rocks_b", "rocks_desert_ca", "lod_vertcol"}


def model_slots(plain):
    """Locate material strings without touching binary vertex/collision buffers.

    The engine's body is a stream of MessagePack values. Walking values rather
    than searching bytes avoids replacing coincidental strings inside buffers.
    Offsets are one-based for Lua; replacement IDs must retain the string length.
    """
    import cdae
    shape = cdae.decode(plain)
    names = {m["name"] for m in shape["materials"]}
    if not names or not names <= MODEL_MATERIALS or shape["header"].get("compression"):
        raise ValueError("unsupported compiled cliff model materials or compression")
    _, offset = cdae.unpack_one(plain, 8)
    slots = []
    while offset < len(plain):
        value, end = cdae.unpack_one(plain, offset)
        if end <= offset or end > len(plain):
            raise ValueError("invalid compiled cliff model value")
        if isinstance(value, str) and value in names:
            slots.append([end - len(value) + 1, value])
        offset = end
    if {name for _, name in slots} != names:
        raise ValueError("compiled cliff model material bindings missing")
    return slots


def prepare_models(game_dir, user_dir, *, enabled, native=None, diagnostic=print):
    """Extract authored compiled rocks locally before driving; never package them."""
    return _prepare(game_dir, user_dir, enabled, native, diagnostic, "models")


def _material(factor):
    root = VIRTUAL_ROOT
    stage = dict(baseColorMap=root + "source.color.dds", baseColorFactor=factor, vertColor=True,
                 normalMap=root + "normal.dds", normalMapStrength=.65,
                 roughnessMap=root + "roughness.data.dds", roughnessFactor=1, metallicFactor=0,
                 ambientOcclusionMap=root + "ao.data.dds", ambientOcclusionFactor=.35,
                 opacityMap=root + "coverage.data.dds", opacityFactor=1, opacityMapUseUV=0,
                 opacityDetailMap=root + "threshold.data.dds", opacityDetailMapUseUV=1,
                 detailOpacityMapStrength=1, detailScale=[1, 1])
    # Opaque cutouts render before vehicle glass, unlike alpha-blended strips.
    return {MATERIAL: dict(name=MATERIAL, mapTo=MATERIAL, **{"class": "Material"}, version=1.5,
                           alphaTest=True, alphaRef=224, translucent=False, doubleSided=True,
                           castShadows=False, Stages=[stage, {}, {}, {}])}


def _material_bytes(factor):
    return (json.dumps(_material(factor), indent=2) + "\n").encode()


def _check_member(archive, info, chunk):
    """Keep ZipFile's CRC check on a model cache hit without buffering a whole level."""
    with archive.open(info) as stream:
        while stream.read(chunk):
            pass


def prepare(game_dir, user_dir, *, enabled, native=None, diagnostic=print):
    """Prepare the opaque contact-strip material and its private textures."""
    return _prepare(game_dir, user_dir, enabled, native, diagnostic, "contact")


def prepare_ground(game_dir, user_dir, *, enabled, native=None, diagnostic=print):
    """Prepare neutral additive ground maps used by cliff material families."""
    return _prepare(game_dir, user_dir, enabled, native, diagnostic, "ground")


_RECIPES = {
    "models": (MODEL_ROOT + "templates", "compiled rock models"),
    "ground": ("/temp/beamngEarth/shapes/cliff_ground_v1/", "ground detail"),
    "contact": (VIRTUAL_ROOT, "contact decoration"),
}


def _prepare(game_dir, user_dir, enabled, native, diagnostic, kind):
    """Expose the private directory only after native validation or stamp-last publication."""
    if not enabled:
        return None
    root, label = _RECIPES[kind]
    target = Path(user_dir) / root.lstrip("/")
    try:
        if not game_dir:
            raise FileNotFoundError("BeamNG installation was not found")
        ef = modtextures.native()
        if getattr(ef, "VERSION", 0) < 703 or getattr(ef, "STOCK_ASSETS_ABI", None) != 1:
            raise modtextures.TexturesError("private cliff stock needs STOCK_ASSETS_ABI 1, "
                                            "rebuild with python3 tools/build_native.py")
        if "fast" in sys.modules:
            import fast
            fast.require(703, "private cliff stock preparation")
        with ExitStack() as archives:
            def open_archive(relative):
                return archives.enter_context(zipfile.ZipFile(Path(game_dir) / relative))
            ef.stock_prepare(target, kind, sys.modules[__name__], native if native is not None else ef, open_archive)
        return target
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, modtextures.TexturesError) as error:
        diagnostic(f"Dynamic cliffs: {label} unavailable: {error}")
        return None
