"""Private cliff detail assets from the player's game; never inputs to packaging.

Call before streaming, with a destination under the game user's temp folder.
The stamp covers the recipe, encoder, source archive members and output bytes.
Missing or damaged stock data disables contact decoration, not the cliffs.
"""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import zipfile
import zlib

from apppaths import _native_kernel, native_missing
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
    ef = _stock_native()
    try:
        return ef.stock_slots(bytes(plain), names, MODEL_MATERIALS, bool(shape["header"].get("compression")))
    except ef.CdaeReadError as error:
        raise cdae.CdaeError(str(error)) from None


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


def _stock_native():
    return _native_kernel("installer and profile settings", "STOCK_ASSETS_ABI", version=2)


def _member(archive, path, members, key):
    info = archive.getinfo(path)
    members[key] = [info.CRC, info.file_size]
    return info


def _models(target, ef, encoder, open_archive):
    recipe, groups, expected = ef.stock_models(list(MODEL_SOURCES.items()))
    members = {}
    sources = []
    for path, entries in groups:
        archive = open_archive(path)
        for name, member in entries:
            info = _member(archive, member, members, name)
            sources.append((name, archive, info))
    identity = dict(recipe=recipe, members=members)
    if ef.stock_cached(target, identity, expected):
        for _, archive, info in sources:
            _check_member(archive, info, ef.STOCK_CHUNK)
        return
    outputs = {}
    manifest = {}
    for name, archive, info in sources:
        plain = bytes(encoder.cdae_unpack(archive.read(info)))
        manifest[name] = dict(bytes=len(plain), slots=model_slots(plain))
        outputs[name + ".cdae"] = plain
    outputs["models.json"] = ef.stock_index(identity, manifest)
    ef.stock_publish(target, identity, outputs)


def _maps(target, ef, encoder, open_archive, ground):
    plan = ef.stock_maps(ground, RECIPE, list(COPIES.items()))
    if not hasattr(encoder, plan["method"]):
        raise ValueError("native module needs rebuilding for private cliff maps")
    archive = open_archive(plan["archive"])
    members = {}
    sources = plan["sources"]
    for suffix, _ in plan["copies"]:
        _member(archive, PREFIX + suffix, members, suffix)
    for suffix in sources:
        _member(archive, PREFIX + suffix, members, suffix)
    identity = dict(recipe=plan["recipe"], encoder=encoder.TEXDDS_ID, members=members)
    if ef.stock_cached(target, identity, plan["expected"]):
        return
    outputs = {}
    for suffix, name in plan["copies"]:
        data = archive.read(PREFIX + suffix)
        ef.stock_check_dds(data)
        outputs[name] = data
    derived = plan["derived"]
    if ground:
        maps = encoder.cliff_ground_maps(*(archive.read(PREFIX + suffix) for suffix in sources))
        for i, name in enumerate(derived):
            outputs[name] = maps[i]
    else:
        maps = encoder.cliff_contact_maps(archive.read(PREFIX + sources[0]))
        factor = encoder.cliff_contact_color_factor(archive.read(PREFIX + sources[1]))
        outputs[derived[0]] = maps[0]
        outputs[derived[1]] = maps[1]
        outputs[derived[2]] = _material_bytes(factor)
    ef.stock_publish(target, identity, outputs)


def _prepare(game_dir, user_dir, enabled, native, diagnostic, kind):
    """Return the ready private directory, or None when disabled/unavailable.

    The stamp is written last. Interrupted preparation is repaired on the next call;
    callers must only expose the material after this function succeeds.
    """
    if not enabled:
        return None
    root, label = _RECIPES[kind]
    target = Path(user_dir) / root.lstrip("/")
    try:
        if not game_dir:
            raise FileNotFoundError("BeamNG installation was not found")
        ef = _stock_native()
        encoder = native if native is not None else ef
        with ExitStack() as archives:
            def open_archive(relative):
                return archives.enter_context(zipfile.ZipFile(Path(game_dir) / relative))

            # Archive reads, CRC checks and encoder calls may block. Finish
            # each native decision before starting the next host operation.
            if kind == "models":
                _models(target, ef, encoder, open_archive)
            else:
                _maps(target, ef, encoder, open_archive, kind == "ground")
        return target
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError,
            modtextures.TexturesError, native_missing()) as error:
        # (a damaged or cut compressed member: zlib.error, EOFError; an encrypted one or an unknown compression:
        # RuntimeError)
        diagnostic(f"Dynamic cliffs: {label} unavailable: {error}")
        return None
