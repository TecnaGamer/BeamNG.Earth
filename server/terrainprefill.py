"""The game's packed terrain textures of every ground material, made by the server before the game needs them
(2026-11-14: a 12 s and a 5 s freeze at 128 mph, the game packing bngEarthGroundRock's textures on its main thread).

The engine packs each TerrainMaterial's detail and macro maps into BC7 texture arrays the first time a block lists that
material, ~3 s a texture and 4 a material (its log: "Texture added for packing, because cache not found",
"TextureCooker| ... imported in 2.9 secs"), and keeps them in <user>/temp/art/terrainmaterialcache/<key>.dds
(terraincache.py has the key). A wiped cache or a new player meets every material once, mid-drive. Here, at the
server's start, one paced background thread writes the missing or outdated ones.

What the game writes (its own files read 2026-11-14: 36 keys of the level's materials found by these rules, the four
rock ones decoded with Pillow against their sources):
- per slot (detail, macro, base) two textures, R G B A from four sources:
  colour  baseColor, baseColor, baseColor, ao       (RGB = the colour map's RGB, A = the ao map)
  pack    roughness, height, normal, normal         (R = roughness, G = height, B = the normal's R, A = its G: no swizzle,
                                                     the normal's z dropped)
  the key xxh64 of the four paths concatenated (terraincache.xxh64);
- BC7 with the full mip chain down to 1x1 (11 levels at 1024), box-filtered on the stored values (no linear light, the
  normal not renormalised: a plain 2x2 mean matched the game's mips best);
- DXGI_BC7_UNORM (98) for the detail and macro textures, colour too; the base slot's colour is BC7_UNORM_SRGB (99)
  (terraincache.base_entry's photos), its pack 98;
- at the TerrainMaterialTextureSet's slot size (detailTexSize / macroTexSize 1024, the base slot the ground photo's
  size): every source of ours is that size already; a pack whose source is not is left to the game (its resize is
  not known);
- the header byte for byte bc7.header's.
The game uses a cache file that exists, is newer than its sources and has their size ("cache outdated", "size
differs from cache" otherwise). A source inside a game archive counts here with the archive's time (or its entry's,
the later), a level file with the installed mod's copy's (install.py keeps unchanged files' times), a terraintex PNG
with its own. A source dated in the future gets the cache file dated just after it (the game would repack otherwise).

The materials (wanted()): the level's main.materials.json, which defines every ground material of ours in any level
(terrain.lua ensureMaterials), each with the base slot at every ground photo size (terrain.lua baseMapFor), plus the
looks terrain.lua can put on top: M.TILE_FALLBACK's, and M.LOOKS' for a material the JSON does not define (made at
runtime), and the wet look's steps on the paved layers (M.WET_FIELDS: their roughness base and macro colour maps; the
2026-11-28 lag hunt: the first damp and the first wet step each froze the game 12.4 s / 10.3 s on the Steam Deck and
0.6 s on Windows, the game packing those combinations at the re-wet block swap), and while Winter is on the snow
layer's winter look (winterlook.lua: textures of a stock map, read from its zip). tests/test_terrainprefill.py
evaluates terrain.lua's tables under luajit and fails when one of them is not covered here.

The encode is the Rust kernel's (bc7.encode, mode 6; the game's own files are no closer to the sources: over the 31
detail / macro files of the user's cache, 5.66 mean error per channel against ours 5.49), in bands of at most 2,047
blocks, which the kernel encodes on one thread, the thread paced (pacer.py, --background-duty) and held while a
teleport's first block builds. All 41 textures (the base slot at 4096 included) cost ~5.6 CPU-s on the PC. Off with BNGE_TERRAIN_PREFILL=0 or terraincache.NO_PACK (the tests' BNGE_NO_BASE_PACK=1); nothing without
the user folder or the game's folder.
"""
import collections
import errno
import io
import json
import logging
import os
import re
import sys
import time
import zipfile

import numpy as np

import bc7
import pacer
import snowcover
import staging
import terraincache
import terraintex

log = logging.getLogger("earthd.terrainprefill")

ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOD_SRC = os.path.join(ROOT, "mod", "beamng_earth")     # (the build's copy; the installed one under <user>/mods)
MOD_NAME = "beamng_earth"
OUR_CODE = "lua/ge/extensions/beamngEarth/"     # (a mod holding this is a copy of ours: not an overlay)
LEVEL_TERRAINS = "/levels/beamng_earth/art/terrains/"
MATERIALS_VFS = LEVEL_TERRAINS + "main.materials.json"
TERRAIN_LUA = os.path.join("lua", "ge", "extensions", "beamngEarth", "terrain.lua")
WINTER_LUA = os.path.join("lua", "ge", "extensions", "beamngEarth", "winterlook.lua")
STOCK_TERRAIN = "/assets/materials/terrain/"            # terrain.lua look()'s T
FLAT_H = LEVEL_TERRAINS + "bngEarth_flat_h_1024.png"    # terrain.lua look()'s height maps
BASE_SIZES = (1024, 2048, 4096)                         # earthd.BASE_SIZES / terrain.lua M.BASE_SIZES
BASE_DEFAULT = 2048                                     # terrain.lua M.BASE_DEFAULT (plain file names)
SLOTS = ("Detail", "Macro", "Base")
# What a first area lists: the level's own block has its dirt alone (terrain.lua M.MATERIAL), a land block most of
# COMMON (surface.py CLASS_MATERIAL, its roads, lawns and rock; the snow layer nearly always while Winter is on).
LEVEL_GROUND = "beamngEarthDirt"
COMMON = frozenset("bngEarthGround" + n for n in ("Asphalt", "Grass", "Lawn", "Forest", "Dusty", "Loose", "Rock", "Mud",
                                                  "DryGrass", "Crop", "Snow"))
ENABLED = os.environ.get("BNGE_TERRAIN_PREFILL", "1") != "0"


class Pack:
    """One packed texture the game may need: its four sources (VFS paths, R G B A), slot size and format; names: the
    materials that list it with all their files there (none: only a stand-in look's)."""
    __slots__ = ("key", "sources", "px", "dxgi", "kind", "what", "names")

    def __init__(self, kind, sources, px, srgb, what):
        self.kind, self.sources, self.px, self.what = kind, tuple(sources), px, what
        self.dxgi = bc7.DXGI_BC7_UNORM_SRGB if srgb else bc7.DXGI_BC7_UNORM
        self.key = key(self.sources)
        self.names = set()

    def __repr__(self):
        return f"Pack({self.kind} {self.key} {self.px}px {self.what})"


def key(sources):
    """The cache file name (no .dds) of a packed texture of these four VFS paths (terraincache.xxh64)."""
    return f"{terraincache.xxh64(''.join(sources).encode()):016x}"


def slot_packs(fields, slot, px, what=""):
    """The colour and pack textures of one slot ('Detail', 'Macro', 'Base') of a material's fields, or [] when a
    texture field is missing (the game makes a default texture then, not a cache file)."""
    b, ao, r, h, nm = (fields.get(f"{f}{slot}Tex") for f in ("baseColor", "ao", "roughness", "height", "normal"))
    out = []
    if b and ao:
        out.append(Pack("color", (b, b, b, ao), px, slot == "Base", f"{what} {slot.lower()} colour"))
    if r and h and nm:
        out.append(Pack("pack", (r, h, nm, nm), px, False, f"{what} {slot.lower()} pack"))
    return out


def base_map_for(path, n):
    """terrain.lua M.baseMapFor: a level flat base map's file at ground photo size n."""
    m = re.match(r"^(.*/bngEarth_base_[A-Za-z]+)(?:_\d+)?\.png$", path or "")
    if not m:
        return path
    return f"{m.group(1)}.png" if n == BASE_DEFAULT else f"{m.group(1)}_{n}.png"


def colour_tex(stem):
    """terrain.lua colourTex: a stock texture stem's colour map as a layer takes it (the zero-mean copy, terraintex)."""
    rel = stem + "_b"
    if rel in terraintex.RECENTRED_STEMS:
        return terraintex.VFS_DIR + terraintex.rc_name(rel)
    return STOCK_TERRAIN + rel + ".png"


def look_fields(detail, macro):
    """terrain.lua look()'s texture fields of a stock detail and macro texture stem."""
    f = {"heightDetailTex": FLAT_H, "heightMacroTex": FLAT_H}
    for k, suf in (("baseColor", "_b"), ("normal", "_nm"), ("roughness", "_r"), ("ao", "_ao")):
        f[k + "DetailTex"] = STOCK_TERRAIN + detail + suf + ".png"
        f[k + "MacroTex"] = STOCK_TERRAIN + macro + suf + ".png"
    f["baseColorDetailTex"], f["baseColorMacroTex"] = colour_tex(detail), colour_tex(macro)
    return f


def with_stock_colour(fields):
    """The fields with each zero-mean colour copy as its stock texture (terrain.lua's look when the copy is missing),
    or None when there is none."""
    out, any_rc = dict(fields), False
    for k in ("baseColorDetailTex", "baseColorMacroTex"):
        v = fields.get(k)
        stock = terraintex.stock_of(v[len(terraintex.VFS_DIR):]) if isinstance(v, str) and \
            v.startswith(terraintex.VFS_DIR) else None
        if stock:
            out[k], any_rc = stock, True
    return out if any_rc else None


_LOOK_LINE = re.compile(r"^\s*(\w+)\s*=\s*(?:look|golfLook)\(\s*'([^']+)'\s*,\s*[^,]+,\s*'([^']+)'", re.M)


def lua_looks(text):
    """{table: {material: fields}} of terrain.lua's M.LOOKS and M.TILE_FALLBACK entries made by look() / golfLook()
    (a tileLook() entry is not read: such a material must be in the level's JSON, which the test checks)."""
    out = {}
    for table in ("LOOKS", "TILE_FALLBACK"):
        m = re.search(r"^M\.%s\s*=\s*\{(.*?)^\}" % table, text, re.M | re.S)
        out[table] = {} if not m else {g[0]: look_fields(g[1], g[2]) for g in _LOOK_LINE.findall(m.group(1))}
    return out


_WET_TABLE = re.compile(r"^M\.WET_FIELDS\s*=\s*\{(.*?)^\}", re.M | re.S)
_WET_STEP = re.compile(r"\[(\d+)\]\s*=\s*\{(.*?)\n\s*\},", re.S)
_WET_TEX = re.compile(r"\{\s*'(\w+Tex)'\s*,\s*(?:'([^']+)'|M\.(\w+))")


def lua_wet(text):
    """(name patterns, {step: {texture field: level file}}) of terrain.lua's M.WET_LAYERS and M.WET_FIELDS (the
    texture fields only: the strengths are constants, no texture)."""
    m = re.search(r"^M\.WET_LAYERS\s*=\s*\{([^}]*)\}", text or "", re.M)
    layers = re.findall(r"'([^']+)'", m.group(1)) if m else []
    consts = dict(re.findall(r"^M\.(\w+)\s*=\s*'([^']+)'", text or "", re.M))
    t = _WET_TABLE.search(text or "")
    steps = {}
    for num, body in (_WET_STEP.findall(t.group(1)) if t else ()):
        steps[int(num)] = {f: (v or consts.get(c, "")) for f, v, c in _WET_TEX.findall(body)}
    return layers, steps


_SNOW_TABLE = re.compile(r"^M\.SNOW_TEX\s*=\s*\{(.*?)^\}", re.M | re.S)


def lua_snow(text):
    """(material, {texture field: path}) of winterlook.lua's snow look (M.MATERIAL, M.SNOW_TEX), or ("", {})."""
    m = re.search(r"^M\.MATERIAL\s*=\s*'([^']+)'", text or "", re.M)
    t = _SNOW_TABLE.search(text or "")
    if not m or not t:
        return "", {}
    return m.group(1), dict(re.findall(r"^\s*(\w+Tex)\s*=\s*'([^']+)'", t.group(1), re.M))


def fields_in_game(materials, name, looks):
    """A ground material's fields: the level JSON's, or as terrain.lua ensureSurfaceMaterials makes one it lacks (the
    level ground's with its M.LOOKS entry on top; looks: lua_looks)."""
    return materials.get(name) or {**(materials.get(LEVEL_GROUND) or {}), **looks.get("LOOKS", {}).get(name, {})}


SNOW_PACKS = 4      # (a colour and a normal pack for each of the detail and the macro slot: fewer are no snow look)


def snow_packs(materials, winter_text, lua_text=None):
    """[Pack] of the snow layer's winter look: winterlook.lua's textures over its fields in the game (its heights)."""
    name, look = lua_snow(winter_text)
    if not look:
        return []
    f, px = {**fields_in_game(materials, name, lua_looks(lua_text or "")), **look}, level_slot_px(materials)
    return [p for slot in ("Detail", "Macro") for p in slot_packs(f, slot, px[slot], name + " winter")]


def _lua_pattern_match(pat, name):
    """A Lua pattern of terrain.lua's WET_LAYERS ('^' and plain characters) against a name."""
    return name.startswith(pat[1:]) if pat.startswith("^") else pat in name


def level_slot_px(materials):
    """{slot: px} of the level's TerrainMaterialTextureSet (detail / macro; the base slot follows the photo size)."""
    px = {"Detail": 1024, "Macro": 1024}
    for v in materials.values():
        if isinstance(v, dict) and v.get("class") == "TerrainMaterialTextureSet":
            px["Detail"] = int((v.get("detailTexSize") or [1024])[0])
            px["Macro"] = int((v.get("macroTexSize") or [1024])[0])
    return px


def wanted(materials, lua_text=None, base_sizes=BASE_SIZES, winter_text=None):
    """{key: Pack} of every packed texture our ground materials can list: materials = the level's
    main.materials.json (dict), lua_text = terrain.lua's source (its fallback and runtime-made looks), the base slot
    at each of base_sizes; winter_text = winterlook.lua's source while Winter is on (its snow look), else None."""
    px = level_slot_px(materials)
    out = {}

    def add(packs, name=None):
        for p in packs:
            p = out.setdefault(p.key, p)
            if name:
                p.names.add(name)
    level = {n: v for n, v in materials.items() if isinstance(v, dict) and v.get("class") == "TerrainMaterial"}
    for name, f in sorted(level.items()):
        for slot in ("Detail", "Macro"):
            add(slot_packs(f, slot, px[slot], name), name)
            stock = with_stock_colour(f)
            if stock is not None:
                add(slot_packs(stock, slot, px[slot], name + " stock colour"))
        for n in base_sizes:
            add(slot_packs({k: base_map_for(v, n) if k.endswith("BaseTex") else v for k, v in f.items()}, "Base", n,
                           f"{name} {n}"), name)
    looks = lua_looks(lua_text) if lua_text else {}
    for name, f in sorted(looks.get("TILE_FALLBACK", {}).items()):
        for slot in ("Detail", "Macro"):
            add(slot_packs(f, slot, px[slot], name + " fallback"))
    for name, f in sorted(looks.get("LOOKS", {}).items()):
        if name not in level:
            for slot in ("Detail", "Macro"):
                add(slot_packs(f, slot, px[slot], name + " runtime"), name)
    for name, _n, packs in _wet_packs(materials, lua_text, base_sizes, looks):
        add(packs, name)
    add(snow_packs(materials, winter_text, lua_text), lua_snow(winter_text)[0])
    return out


def _wet_packs(materials, lua_text, base_sizes, looks=None):
    """(paved layer, photo size or None, [Pack]) of the wet look's steps on the paved layers (terrain.lua applyWet: a
    '.png' value is the level's map, the base slot's at the photo size, M.baseMapFor): each layer of the level and each
    fallback or runtime look of one (on top of its fields in the game, as uncovered() reads them); the macro packs
    with size None."""
    px = level_slot_px(materials)
    level = {n: v for n, v in materials.items() if isinstance(v, dict) and v.get("class") == "TerrainMaterial"}
    if looks is None:
        looks = lua_looks(lua_text) if lua_text else {}
    layers, steps = lua_wet(lua_text) if lua_text else ([], {})
    paved = [(name, f) for name, f in sorted(level.items())]
    for table in ("TILE_FALLBACK", "LOOKS"):
        paved += [(name, {**fields_in_game(level, name, looks), **f})
                  for name, f in sorted(looks.get(table, {}).items())]
    for name, f in paved:
        if not any(_lua_pattern_match(p, name) for p in layers):
            continue
        for step, fields in sorted(steps.items()):
            g = dict(f)
            g.update({k: LEVEL_TERRAINS + v for k, v in fields.items()})
            yield name, None, slot_packs(g, "Macro", px["Macro"], f"{name} wet {step}")
            for n in base_sizes:
                yield name, n, slot_packs({k: base_map_for(v, n) if k.endswith("BaseTex") else v for k, v in g.items()},
                                          "Base", n, f"{name} wet {step} {n}")


def wet_layer_keys(materials, lua_text, px, base_sizes=BASE_SIZES):
    """{paved layer: the keys its wet steps bind at ground photo size px} (a key shared with another pack counts for
    every layer that binds it); None among them, which no run verifies: a step's slot lacks one of its two packs."""
    out = {}
    for name, n, packs in _wet_packs(materials, lua_text, base_sizes):
        if n is None or n == px:
            out.setdefault(name, set()).update([p.key for p in packs] if len(packs) == 2 else [None])
    return out


# --- the sources -------------------------------------------------------------------------------------------------
class Sources:
    """VFS paths -> (bytes, mtime) from the game's archives (content/assets/materials/<x>.zip, a stock map's
    content/levels/<x>.zip), the installed mod (<user>/mods/unpacked/beamng_earth; the build's copy when not there: our
    level comes from nowhere else) and the user folder (/temp/...)."""

    def __init__(self, user_dir, game_dir, mod_src=MOD_SRC):
        self.user_dir, self.game_dir, self.mod_src = user_dir, game_dir, mod_src
        self._zips = {}
        self._overlay = None
        self._overlay_unknown = False   # (a mounted mod whose files could not be listed: every overlay prefix counts)

    # Overlays (Codex review 2026-11-14): the game's VFS lets the user folder and mounted mods replace a stock or level
    # file, and the cache key is the path alone, so a pack made here from the stock pixels would be taken by the game
    # for the replacement's (newer than both). A source some other mod or a loose user-folder file provides is left to
    # the game: the pack is not written. Every mod zip and unpacked mod counts but our own and one the game's mod manager
    # has off (mods/db.json "active": false: its files are not mounted; the wet look's gate, 2026-11-28, made a
    # skipped pack cost a dry layer, so a disabled mod must not).
    OVERLAY_PREFIXES = ("assets/materials/", "levels/")

    def _inactive_mods(self):
        """Lower-case names of the mods the game's mod manager has off (mods/db.json; none when unreadable)."""
        try:
            with open(os.path.join(self.user_dir or "", "mods", "db.json"), encoding="utf-8") as f:
                db = json.load(f)
            mods = db.get("mods", {}) if isinstance(db, dict) else {}
            return {str(k).lower() for k, e in mods.items() if isinstance(e, dict) and e.get("active") is False}
        except (OSError, ValueError, AttributeError):
            return set()

    def _zip_overlay_names(self, path):
        """A mod zip's entry names (lower case, /, no leading /), or None when zipfile cannot list them, for any
        reason: a name flagged UTF-8 that is not, a damaged or truncated directory, a method it lacks, MemoryError
        (tq273 round 3, Codex r273b: no lenient reader of our own; the caller fails closed on None)."""
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
        except Exception as e:
            log.warning("terrain prefill: mod zip %s: %s: %s: its files are unknown, so no pack whose sources a mod "
                        "can replace is made", os.path.basename(path), type(e).__name__, e)
            return None
        return [n.replace("\\", "/").lower().lstrip("/") for n in names]

    def _overlay_index(self):
        """The VFS paths (lower case) a mounted mod or unpacked mod replaces. A mod whose files cannot be listed (a
        damaged zip, an unreadable folder) sets _overlay_unknown: it could replace any of them (tq273, Codex r273:
        never 'no overlay', or a pack of the stock pixels would sit at the key of the mod's texture after a repair).
        The set and the flag are unions over the mods: the walk's order does not change them.
        Known residual (pre-existing, Codex r273b; not tq273's scope): the index is a snapshot per Sources, so a mod
        installed or turned on after it is taken and before a pack is written can still get that pack at its key."""
        if self._overlay is None:
            found = set()
            unknown = False
            off = self._inactive_mods()
            mods = os.path.join(self.user_dir or "", "mods")

            def walk_error(e):          # (os.walk would skip an unreadable folder silently)
                nonlocal unknown
                if not (isinstance(e, FileNotFoundError) and os.path.normpath(e.filename or "") == os.path.normpath(
                        mods)):
                    log.warning("terrain prefill: mods folder %s: %s", e.filename, e)
                    unknown = True      # (no mods folder at all is no mod; anything else might be one)
            for dirpath, dirnames, filenames in os.walk(mods, onerror=walk_error):
                rel_dir = os.path.relpath(dirpath, mods)
                if rel_dir.split(os.sep)[:2] == ["unpacked", MOD_NAME]:
                    dirnames[:] = []
                    continue
                if rel_dir.split(os.sep)[0] == "unpacked" and len(rel_dir.split(os.sep)) == 2:
                    root = dirpath          # an unpacked mod: its files are VFS paths relative to it
                    dirnames[:] = []
                    if os.path.basename(dirpath).lower() in off:
                        continue            # (off in the mod manager: not mounted)
                    if os.path.isdir(os.path.join(root, *OUR_CODE.split("/"))):
                        continue            # (a copy of BeamNG.Earth under another name)
                    for sub, _, files in os.walk(root, onerror=walk_error):
                        for name in files:
                            vfs = os.path.relpath(os.path.join(sub, name), root).replace(os.sep, "/").lower()
                            if vfs.startswith(self.OVERLAY_PREFIXES):
                                found.add(vfs)
                    continue
                for name in filenames:
                    # Known residual (pre-existing, Codex r273b; not tq273's scope): "off" is matched by the zip's
                    # base name, while the game's mod id keeps folder names (mods/pack/textures.zip is packtextures),
                    # so a disabled mods/textures.zip also skips an active mods/pack/textures.zip here.
                    if not name.lower().endswith(".zip") or name.lower() == MOD_NAME + ".zip" \
                            or name.lower()[:-4] in off:
                        continue
                    names = self._zip_overlay_names(os.path.join(dirpath, name))
                    if names is None:
                        unknown = True
                        continue
                    if any(n.startswith(OUR_CODE.lower()) for n in names):
                        continue    # (a copy of BeamNG.Earth: a BeamMP server's download of it, a renamed zip)
                    found.update(n for n in names if n.startswith(self.OVERLAY_PREFIXES))
            self._overlay, self._overlay_unknown = found, unknown
        return self._overlay

    def overridden(self, vfs):
        """Does a mod (not ours) or a loose file in the user folder replace this source in the game's VFS? (Yes for
        any /assets/materials/ or /levels/ source while a mounted mod's files are unknown.)"""
        rel = vfs.lstrip("/")
        if rel.lower() in self._overlay_index():
            return True
        if self._overlay_unknown and rel.lower().startswith(self.OVERLAY_PREFIXES):
            return True
        if vfs.startswith(("/assets/", "/levels/")):  # (a loose user-folder file over the stock or the level's own; the
            # /temp/ squares are the server's own files there: the source itself, not an overlay)
            return os.path.isfile(os.path.join(self.user_dir or "", rel.replace("/", os.sep)))
        return False

    def close(self):
        for z, _, _ in self._zips.values():
            if z is not None:
                z.close()
        self._zips = {}

    @staticmethod
    def _archive(vfs):
        """The game's archive that holds a stock file (its path under content/, without .zip), or None: not a stock
        file (our own level, the user folder)."""
        parts = vfs.split("/")
        if vfs.startswith("/assets/materials/"):
            return ("assets", "materials", parts[3])
        if vfs.startswith("/levels/") and parts[2].lower() != MOD_NAME:
            return ("levels", parts[2])
        return None

    def _zip(self, sub):
        if sub not in self._zips:
            path = os.path.join(self.game_dir or "", "content", *sub) + ".zip"
            try:
                z = zipfile.ZipFile(path)
                self._zips[sub] = (z, {n.lower(): n for n in z.namelist()}, os.path.getmtime(path))
            except Exception as e:      # (the game's own zip unreadable, for any reason: no source from it)
                if self.game_dir:
                    log.debug("terrain prefill: %s: %s", path, e)
                self._zips[sub] = (None, {}, 0.0)
        return self._zips[sub]

    def _file(self, vfs):
        rel = vfs.lstrip("/").replace("/", os.sep)
        if vfs.startswith("/levels/"):
            for root in (os.path.join(self.user_dir, "mods", "unpacked", MOD_NAME), self.mod_src):
                p = os.path.join(root, rel)
                if os.path.isfile(p):
                    return p
            return None
        p = os.path.join(self.user_dir, rel)
        return p if os.path.isfile(p) else None

    def disk(self, vfs):
        """The file on disk that holds a source: a game archive, or the file itself (None: missing)."""
        sub = self._archive(vfs)
        return os.path.join(self.game_dir or "", "content", *sub) + ".zip" if sub else self._file(vfs)

    def mtime(self, vfs):
        """The source's time as the game would compare it, or None (missing)."""
        sub = self._archive(vfs)
        if sub:
            z, names, t = self._zip(sub)
            real = names.get(vfs[1:].lower())
            if z is None or real is None:
                return None
            return max(t, time.mktime(z.getinfo(real).date_time + (0, 0, -1)))
        p = self._file(vfs)
        return os.path.getmtime(p) if p else None

    def read(self, vfs):
        sub = self._archive(vfs)
        if sub:
            z, names, _ = self._zip(sub)
            real = names.get(vfs[1:].lower())
            if z is None or real is None:
                return None
            try:
                return z.read(real)
            except Exception as e:      # (a damaged member of the game's own zip, whatever its method raises:
                # zlib, LZMA, Zstandard; that pack alone is left to the game)
                log.warning("terrain prefill: %s: %s: %s", vfs, type(e).__name__, e)
                return None
        p = self._file(vfs)
        if not p:
            return None
        with open(p, "rb") as f:
            return f.read()


def channels(data, px):
    """(px, px, 3) uint8 RGB of an image file's bytes (a grey map's R = its value), or None: not that size, or not
    8-bit (L, LA, RGB, RGBA, P; the game's conversion of anything else is not known)."""
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(data))
        if im.size == (px, px) and im.mode in ("I;16", "I;16B", "I") and im.getextrema() == (0, 0):
            # (an all-zero 16-bit map, the level's flat heightmap PNG as the wet look's black colour map: black in any
            # conversion)
            return np.zeros((px, px, 3), np.uint8)
        if im.size != (px, px) or im.mode not in ("L", "LA", "RGB", "RGBA", "P"):
            return None
        return np.asarray(im.convert("RGB"), np.uint8)
    except Exception:
        return None


def pack_image(kind, imgs):
    """The RGBA uint8 image of a pack from its four sources' RGB arrays (R G B A order, Pack.sources)."""
    if kind == "color":
        return np.ascontiguousarray(np.concatenate([imgs[0], imgs[3][..., :1]], 2))
    return np.ascontiguousarray(np.stack([imgs[0][..., 0], imgs[1][..., 0], imgs[2][..., 0], imgs[3][..., 1]], 2))


def hold():
    """pacer.hold() with the wait taken out of the busy time pace() counts: at duty 0.25 a paced thread slept three times
    the wait again behind it (18 s after a 6 s block). Here and not in pacer.py: no other paced thread holds, and
    pacer.py is in the key of every kept item (revisit.source_closure)."""
    t = time.perf_counter()
    pacer.hold()
    busy_from = getattr(pacer._local, "t0", None)
    if busy_from is not None:
        pacer._local.t0 = busy_from + time.perf_counter() - t


def box_mips(img):
    """The mip chain of a square power-of-two RGBA image down to 1x1: 2x2 means of the stored values, rounded."""
    chain = [np.asarray(img, np.uint8)]
    while chain[-1].shape[0] > 1:
        a = chain[-1].astype(np.uint16)
        chain.append(((a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2] + 2) >> 2).astype(np.uint8))
        pacer.pace()
        hold()                  # (a teleport's first block meanwhile: it waits, not the block)
    return chain


def encode_paced(img):
    """bc7.encode of an image in bands of whole block rows of < 2,048 blocks each (the kernel's one-thread size:
    par.rs threads_for), pacing between bands: the same bytes as one call (blocks are row-major and independent)."""
    h, w = img.shape[:2]
    rows = 4 * max(1, 2047 // max(1, (w + 3) // 4))
    if h <= rows:
        return bc7.encode(img)
    parts = []
    for y in range(0, h, rows):
        parts.append(bc7.encode(img[y:y + rows]))
        pacer.pace()
        hold()                  # (between bands: a 4096 px pack is ~1,000 of them, never one block's worth of wait)
    return b"".join(parts)


def dds_bytes(p, rgba):
    chain = box_mips(rgba)
    return bc7.header(p.px, p.px, len(chain), p.dxgi) + b"".join(encode_paced(m) for m in chain)


def expected_size(px):
    n, total = px, 148
    while True:
        blocks = max(1, (n + 3) // 4)
        total += blocks * blocks * 16
        if n == 1:
            return total
        n //= 2


def fresh(path, px, newest):
    """True when the cache file at path is one the game uses as it is: there, newer than its sources (newest: their
    latest time), px x px with its whole mip chain."""
    try:
        st = os.stat(path)
        if st.st_mtime < newest or st.st_size != expected_size(px):
            return False
        with open(path, "rb") as f:
            head = f.read(148)
        return head[:4] == b"DDS " and int.from_bytes(head[12:16], "little") == px \
            and int.from_bytes(head[16:20], "little") == px
    except OSError:
        return False


# A pack a prefill left in the game's cache: its size, its newest source's time, the files on disk those sources are in,
# and the look that waits for it ("wet" at the photo size in use, "snow", or "").
Made = collections.namedtuple("Made", "px newest files look")


def stands(user_dir, k, made):
    """Does the game still take pack k as a prefill left it (made: its Made)? Not once its folder was cleared, the file
    replaced, or a source's file changed since."""
    try:
        newest = max([made.newest, *map(os.path.getmtime, made.files)])
    except OSError:
        return False
    return fresh(os.path.join(terraincache.cache_dir(user_dir), k + ".dds"), made.px, newest)


def write(path, data, newest):
    """Atomically into the game's cache (staging; no temporary file left when it fails), dated after its newest source
    when that is in the future."""
    with staging.staged_write(path) as tmp:
        with open(tmp, "wb") as f:
            f.write(data)
        if newest >= time.time():
            os.utime(tmp, (newest + 1.0, newest + 1.0))


def order(want, active_px=None, wet=(), snow=(), first=()):
    """want's keys in the order they are written, by key within each step:
    0. the wet look's packs at the active photo size (wet: their keys, wet_layer_keys; the mod keeps those layers dry
       until they are there), then the snow look's (snow: their keys; the mod waits for their word too);
    1. the level's own ground and the materials named in first (what a block about to be shown lists);
    2. COMMON, what most land blocks list, then the other materials';
    3. the stand-in looks' (for a file of ours that is missing), then the other photo sizes' base packs (only needed if
       the player changes the setting)."""
    wet, snow, first = set(wet), set(snow), {LEVEL_GROUND, *first}

    def rank(k):
        p = want[k]
        if k in wet:
            return 0
        if k in snow:
            return 1
        if " base " in f" {p.what} " and active_px and p.px != active_px:
            return 6
        if not p.names:
            return 5
        return 2 if p.names & first else 3 if p.names & COMMON else 4
    return sorted(want, key=lambda k: (rank(k), k))


def prefill(user_dir, game_dir, materials=None, lua_text=None, mod_src=MOD_SRC, duty=None, base_sizes=BASE_SIZES,
            active_px=None, on_wet_ready=None, only_wet=False, winter_text=None, on_snow_ready=None, first=None,
            made=None, stop=None):
    """Write every missing or outdated packed ground texture (wanted()) into user_dir's terrain cache. -> {"written":
    [keys], "fresh": n, "skipped": [(key, why)], "failed": [(key, error)], "cut": stopped by stop()}; never raises. A
    pack that fails (a file held by another program) is left out alone, a full disk ends the run. materials / lua_text:
    the level JSON (dict) and terrain.lua's text (default: mod_src's). active_px: the ground photo size in use
    (order(): its wet packs first); on_wet_ready(px, layers): once the wet packs at px are done, the paved layers whose
    packs are all VERIFIED on disk (written or fresh, and still there when it is said; a pack left to the game, its
    source replaced by a mod, missing or unreadable, keeps its layers out: the mod keeps them dry, never the game
    packing it mid-drive); only_wet: those alone. winter_text: winterlook.lua's text (default: mod_src's while Winter is
    on, "" for no snow look); on_snow_ready(ok): the same word for the snow look's packs, all or none. first(): the
    materials (a frozenset of names) of the blocks sent so far, asked before each pack: theirs come next. made: a dict
    this fills as it goes, key -> Made (written or fresh) or None (could not be written; a pack left to the game is
    taken out). stop(): asked before each pack, true ends the run there. Without a prefill (off, no user or game folder)
    on_wet_ready(px, None) at once: no gate, the game packs them itself, as before; no word for the snow look, and the
    log says why."""
    out = {"written": [], "fresh": 0, "skipped": [], "failed": [], "cut": False}
    made = {} if made is None else made
    if not (ENABLED and not terraincache.NO_PACK and user_dir and game_dir):
        if on_wet_ready is not None and active_px:
            on_wet_ready(active_px, None)
        if not only_wet:
            log.info("terrain prefill: off (%s): the game packs its ground textures itself", "switched off"
                     if not ENABLED or terraincache.NO_PACK else "no user or game folder")
        return out
    t0 = time.monotonic()
    pacer.enable(pacer.DUTY if duty is None else duty)
    src = Sources(user_dir, game_dir, mod_src)
    layer_keys, wet, snow = {}, set(), set()
    verified, untold = set(), {"wet", "snow"}

    def tell(look):
        """The word for the wet or the snow look, once: the packs of this run that are there now (one that is not any
        more counts as failed: the log says why the word is short, and None in made has it made again)."""
        if look not in untold:
            return
        untold.discard(look)
        there = verified & (wet if look == "wet" else snow)
        for k in sorted(k for k in there if not stands(user_dir, k, made[k])):
            there.discard(k)
            out["failed"].append((k, "gone again"))
            made[k] = None
        if look == "wet" and on_wet_ready is not None and active_px:
            on_wet_ready(active_px, sorted(n for n, ks in layer_keys.items() if ks <= there))
        elif look == "snow" and on_snow_ready is not None and not only_wet:
            if len(snow) < SNOW_PACKS and snowcover.ON:
                log.warning("terrain prefill: only %d of the snow look's %d packed textures known: not used", len(snow),
                            SNOW_PACKS)
            on_snow_ready(len(snow) == SNOW_PACKS and snow <= there)
    try:
        if materials is None:
            materials = json.loads(src.read(MATERIALS_VFS) or b"{}")

        def mod_text(rel):
            try:
                with open(os.path.join(mod_src, rel), encoding="utf-8") as f:
                    return f.read()
            except OSError:
                return ""
        if lua_text is None:
            lua_text = mod_text(TERRAIN_LUA)
        if winter_text is None:
            winter_text = mod_text(WINTER_LUA) if snowcover.ON else ""
        d = terraincache.cache_dir(user_dir)
        want = wanted(materials, lua_text, base_sizes, winter_text)
        layer_keys = wet_layer_keys(materials, lua_text, active_px, base_sizes) if active_px else {}
        wet = set().union(*layer_keys.values()) if layer_keys else set()
        snow = {p.key for p in snow_packs(materials, winter_text, lua_text)}
        keys = order(want, active_px, wet, snow)
        if only_wet:
            keys = [k for k in keys if k in wet]

        def make(p):
            """The pack's file as the game takes it: "fresh", "written", or why it is left to the game."""
            srcs = set(p.sources)
            if any(src.overridden(v) for v in srcs):
                return "source replaced by a mod or the user folder"
            times = [src.mtime(v) for v in srcs]
            if any(t is None for t in times):
                return "source missing"
            path = os.path.join(d, p.key + ".dds")
            m = Made(p.px, max(times), tuple(sorted({src.disk(v) for v in srcs})),
                     "wet" if p.key in wet else "snow" if p.key in snow else "")
            if fresh(path, p.px, m.newest):
                made[p.key] = m
                return "fresh"
            imgs = {}
            for v in srcs:
                imgs[v] = channels(src.read(v), p.px)
                pacer.pace()
            if any(im is None for im in imgs.values()):
                return "source not %d px 8-bit" % p.px
            data = dds_bytes(p, pack_image(p.kind, [imgs[v] for v in p.sources]))
            os.makedirs(d, exist_ok=True)
            write(path, data, m.newest)
            made[p.key] = m
            pacer.idle()
            return "written"
        names = None
        while True:
            if not wet & set(keys):
                tell("wet")
                if not snow & set(keys):
                    tell("snow")
            if not keys:
                break
            if keys[0] not in wet:
                hold()              # (the wet look's own packs go first even during a teleport: the mod waits on them)
            if stop is not None and stop():
                out["cut"] = True
                break
            now = first() if first is not None else None
            if now != names:
                names = now
                keys = order({k: want[k] for k in keys}, active_px, wet, snow, names)
            k = keys.pop(0)
            try:
                got = make(want[k])
            except Exception as e:      # (its kind and the system's own words: no path, players' reports hold the log)
                out["failed"].append((k, f"{type(e).__name__} {getattr(e, 'strerror', None) or ''}".strip()))
                made[k] = None
                if isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT):
                    break           # (a full disk: the others would be encoded for nothing)
                continue
            if got in ("written", "fresh"):
                verified.add(k)
                if got == "written":
                    out["written"].append(k)
                else:
                    out["fresh"] += 1
            else:
                out["skipped"].append((k, got))
                made.pop(k, None)
    except Exception as e:                  # (the game packs what is missing itself: never the server's end)
        log.warning("terrain prefill: %s", e, exc_info=True)
    finally:
        src.close()
    if not out["cut"]:          # (a run that ended early: what is verified so far; one cut short is made again)
        tell("wet")
        tell("snow")
    if out["failed"]:
        log.warning("terrain prefill: %d packed ground textures could not be written (first: %s)", len(out["failed"]),
                    out["failed"][0][1])
    if out["written"] or out["skipped"]:
        log.info("terrain prefill: %d packed ground textures written, %d already there, %d left to the game%s "
                 "(%.1f s)", len(out["written"]), out["fresh"], len(out["skipped"]),
                 (": " + ", ".join(f"{k} {w}" for k, w in out["skipped"][:4])) if out["skipped"] else "",
                 time.monotonic() - t0)
    elif not out["failed"] and not out["cut"]:
        log.info("terrain prefill: all %d packed ground textures already there", out["fresh"])
    return out
