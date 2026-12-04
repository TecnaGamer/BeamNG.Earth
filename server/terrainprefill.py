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
0.6 s on Windows, the game packing those combinations at the re-wet block swap). tests/test_terrainprefill.py evaluates terrain.lua's tables under luajit and fails when one of them is not
covered here.

The encode is the Rust kernel's (bc7.encode, mode 6; the game's own files are no closer to the sources: over the 31
detail / macro files of the user's cache, 5.66 mean error per channel against ours 5.49), in bands of at most 2,047
blocks, which the kernel encodes on one thread, the thread paced (pacer.py, --background-duty) and held while a
teleport's first block builds. All 41 textures (the base slot at 4096 included) cost ~5.6 CPU-s on the PC. Off with BNGE_TERRAIN_PREFILL=0 or terraincache.NO_PACK (the tests' BNGE_NO_BASE_PACK=1); nothing without
the user folder or the game's folder.
"""
import io
import json
import logging
import os
import re
import struct
import sys
import time
import zipfile
import zlib

import numpy as np

import bc7
import pacer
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
STOCK_TERRAIN = "/assets/materials/terrain/"            # terrain.lua look()'s T
FLAT_H = LEVEL_TERRAINS + "bngEarth_flat_h_1024.png"    # terrain.lua look()'s height maps
BASE_SIZES = (1024, 2048, 4096)                         # earthd.BASE_SIZES / terrain.lua M.BASE_SIZES
BASE_DEFAULT = 2048                                     # terrain.lua M.BASE_DEFAULT (plain file names)
SLOTS = ("Detail", "Macro", "Base")
ENABLED = os.environ.get("BNGE_TERRAIN_PREFILL", "1") != "0"


class Pack:
    """One packed texture the game may need: its four sources (VFS paths, R G B A), slot size and format."""
    __slots__ = ("key", "sources", "px", "dxgi", "kind", "what")

    def __init__(self, kind, sources, px, srgb, what):
        self.kind, self.sources, self.px, self.what = kind, tuple(sources), px, what
        self.dxgi = bc7.DXGI_BC7_UNORM_SRGB if srgb else bc7.DXGI_BC7_UNORM
        self.key = key(self.sources)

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


def wanted(materials, lua_text=None, base_sizes=BASE_SIZES):
    """{key: Pack} of every packed texture our ground materials can list: materials = the level's
    main.materials.json (dict), lua_text = terrain.lua's source (its fallback and runtime-made looks), the base slot
    at each of base_sizes."""
    px = level_slot_px(materials)
    out = {}

    def add(packs):
        for p in packs:
            out.setdefault(p.key, p)
    level = {n: v for n, v in materials.items() if isinstance(v, dict) and v.get("class") == "TerrainMaterial"}
    for name, f in sorted(level.items()):
        for slot in ("Detail", "Macro"):
            add(slot_packs(f, slot, px[slot], name))
            stock = with_stock_colour(f)
            if stock is not None:
                add(slot_packs(stock, slot, px[slot], name + " stock colour"))
        for n in base_sizes:
            add(slot_packs({k: base_map_for(v, n) if k.endswith("BaseTex") else v for k, v in f.items()}, "Base", n,
                           f"{name} {n}"))
    looks = lua_looks(lua_text) if lua_text else {}
    for name, f in sorted(looks.get("TILE_FALLBACK", {}).items()):
        for slot in ("Detail", "Macro"):
            add(slot_packs(f, slot, px[slot], name + " fallback"))
    for name, f in sorted(looks.get("LOOKS", {}).items()):
        if name not in level:
            for slot in ("Detail", "Macro"):
                add(slot_packs(f, slot, px[slot], name + " runtime"))
    for _name, _n, packs in _wet_packs(materials, lua_text, base_sizes, looks):
        add(packs)
    return out


def _wet_packs(materials, lua_text, base_sizes, looks=None):
    """(paved layer, photo size or None, [Pack]) of the wet look's steps on the paved layers (terrain.lua applyWet: a
    '.png' value is the level's map, the base slot's at the photo size, M.baseMapFor): each layer of the level and each
    fallback or runtime look of one (on top of the level's fields, as uncovered() reads them); the macro packs with
    size None."""
    px = level_slot_px(materials)
    level = {n: v for n, v in materials.items() if isinstance(v, dict) and v.get("class") == "TerrainMaterial"}
    if looks is None:
        looks = lua_looks(lua_text) if lua_text else {}
    layers, steps = lua_wet(lua_text) if lua_text else ([], {})
    paved = [(name, f) for name, f in sorted(level.items())]
    for table in ("TILE_FALLBACK", "LOOKS"):
        paved += [(name, {**level.get(name, {}), **f}) for name, f in sorted(looks.get(table, {}).items())]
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
    every layer that binds it)."""
    out = {}
    for name, n, packs in _wet_packs(materials, lua_text, base_sizes):
        if n is None or n == px:
            out.setdefault(name, set()).update(p.key for p in packs)
    return out


# What reading a zip someone else made can raise (as addonrun.ZIP_ERRORS; tq273): never this module's end.
ZIP_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, NotImplementedError, ValueError,
              struct.error)


def zip_names_tolerant(f):
    """The entry names of a zip (an open binary file) read from its central directory as zipfile does (the end
    record's directory size, so data before the zip is allowed), but a name flagged UTF-8 that is not is decoded as
    cp437 instead of raising: its bytes are kept, and every valid name keeps its path (tq273, Codex r273: one odd name
    must not hide a mod's other overrides). Backslashes become /. None when the directory cannot be read (no end
    record, several disks, Zip64, a bad entry header, truncated): the caller treats the zip's contents as unknown."""
    f.seek(0, os.SEEK_END)
    size = f.tell()
    tail_at = max(0, size - (22 + 65535))
    f.seek(tail_at)
    tail = f.read()
    at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < 22:
        return None
    _, disk, cd_disk, n_disk, n_total, cd_size, cd_off, _ = struct.unpack_from("<4s4H2LH", tail, at)
    if disk or cd_disk or n_disk != n_total or 0xFFFF in (n_disk, n_total) or 0xFFFFFFFF in (cd_size, cd_off):
        return None                     # (several disks or Zip64: not read here)
    start = tail_at + at - cd_size
    if start < 0:
        return None
    f.seek(start)
    cd = f.read(cd_size)
    if len(cd) != cd_size:
        return None
    names, pos = [], 0
    while pos < cd_size:
        if cd_size - pos < 46 or cd[pos:pos + 4] != b"PK\x01\x02":
            return None
        flags, = struct.unpack_from("<H", cd, pos + 8)
        n, m, k = struct.unpack_from("<3H", cd, pos + 28)
        raw = cd[pos + 46:pos + 46 + n]
        if len(raw) != n:
            return None
        try:
            name = raw.decode("utf-8") if flags & 0x800 else raw.decode("cp437")
        except UnicodeDecodeError:
            name = raw.decode("cp437")  # (the odd name: any bytes decode, the same on every platform)
        names.append(name.split("\x00", 1)[0].replace("\\", "/"))
        pos += 46 + n + m + k
    if len(names) != n_total:
        return None
    return names


# --- the sources -------------------------------------------------------------------------------------------------
class Sources:
    """VFS paths -> (bytes, mtime) from the game's archives (content/assets/materials/<x>.zip), the installed mod
    (<user>/mods/unpacked/beamng_earth; the build's copy when not there) and the user folder (/temp/...)."""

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
        """A mod zip's entry names (lower case, /, no leading /), or None when they cannot be listed reliably."""
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
        except ZIP_ERRORS as e:         # (a name flagged UTF-8 that is not, a damaged or truncated zip)
            try:
                with open(path, "rb") as f:
                    names = zip_names_tolerant(f)
            except ZIP_ERRORS:
                names = None
            log.log(logging.DEBUG if names is not None else logging.WARNING,
                    "terrain prefill: mod zip %s: %s: %s", os.path.basename(path), type(e).__name__,
                    "its names read leniently" if names is not None else
                    "its files are unknown, so no pack whose sources a mod can replace is made")
            if names is None:
                return None
        return [n.replace("\\", "/").lower().lstrip("/") for n in names]

    def _overlay_index(self):
        """The VFS paths (lower case) a mounted mod or unpacked mod replaces. A mod whose files cannot be listed (a
        damaged zip, an unreadable folder) sets _overlay_unknown: it could replace any of them (tq273, Codex r273:
        never 'no overlay', or a pack of the stock pixels would sit at the key of the mod's texture after a repair).
        The set and the flag are unions over the mods: the walk's order does not change them."""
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

    def _zip(self, sub):
        if sub not in self._zips:
            path = os.path.join(self.game_dir or "", "content", "assets", "materials", sub + ".zip")
            try:
                z = zipfile.ZipFile(path)
                self._zips[sub] = (z, {n.lower(): n for n in z.namelist()}, os.path.getmtime(path))
            except ZIP_ERRORS as e:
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

    def mtime(self, vfs):
        """The source's time as the game would compare it, or None (missing)."""
        if vfs.startswith("/assets/materials/"):
            z, names, t = self._zip(vfs.split("/")[3])
            real = names.get(vfs[1:].lower())
            if z is None or real is None:
                return None
            return max(t, time.mktime(z.getinfo(real).date_time + (0, 0, -1)))
        p = self._file(vfs)
        return os.path.getmtime(p) if p else None

    def read(self, vfs):
        if vfs.startswith("/assets/materials/"):
            z, names, _ = self._zip(vfs.split("/")[3])
            real = names.get(vfs[1:].lower())
            if z is None or real is None:
                return None
            try:
                return z.read(real)
            except ZIP_ERRORS as e:     # (a damaged member of the game's own zip: that pack is left to the game)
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


def box_mips(img):
    """The mip chain of a square power-of-two RGBA image down to 1x1: 2x2 means of the stored values, rounded."""
    chain = [np.asarray(img, np.uint8)]
    while chain[-1].shape[0] > 1:
        a = chain[-1].astype(np.uint16)
        chain.append(((a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2] + 2) >> 2).astype(np.uint8))
        pacer.pace()
        pacer.hold()            # (a teleport's first block meanwhile: it waits, not the block)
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
        pacer.hold()            # (between bands: a 4096 px pack is ~1,000 of them, never one block's worth of wait)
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


def write(path, data, newest):
    """Atomically into the game's cache (staging), dated after its newest source when that is in the future."""
    tmp = staging.tmp_for(path)
    with open(tmp, "wb") as f:
        f.write(data)
    if newest >= time.time():
        os.utime(tmp, (newest + 1.0, newest + 1.0))
    staging.replace(tmp, path)


def order(want, active_px=None, wet=()):
    """want's keys in the order they are written: the wet look's packs at the active photo size first (wet: their keys,
    wet_layer_keys; the mod keeps those layers dry until they are there), then everything not tied to a photo size or
    at the active one, the other photo sizes' base packs last (only needed if the player changes the setting); by key
    within each."""
    wet = set(wet)

    def rank(k):
        p = want[k]
        if k in wet:
            return 0
        if " base " in f" {p.what} " and active_px and p.px != active_px:
            return 2
        return 1
    return sorted(want, key=lambda k: (rank(k), k))


def prefill(user_dir, game_dir, materials=None, lua_text=None, mod_src=MOD_SRC, duty=None, base_sizes=BASE_SIZES,
            active_px=None, on_wet_ready=None, only_wet=False):
    """Write every missing or outdated packed ground texture (wanted()) into user_dir's terrain cache. -> {"written":
    [keys], "fresh": n, "skipped": [(key, why)]}; never raises. materials / lua_text: the level JSON (dict) and
    terrain.lua's text (default: mod_src's). active_px: the ground photo size in use (order(): its wet packs first);
    on_wet_ready(px, layers): once the wet packs at px are done, the paved layers whose packs are all VERIFIED on disk
    (written or fresh; a pack left to the game, its source replaced by a mod, missing or unreadable, keeps its layers
    out: the mod keeps them dry, never the game packing it mid-drive); only_wet: those alone. Without a prefill (off,
    no user or game folder) on_wet_ready(px, None) at once: no gate, the game packs them itself, as before."""
    out = {"written": [], "fresh": 0, "skipped": []}
    if not (ENABLED and not terraincache.NO_PACK and user_dir and game_dir):
        if on_wet_ready is not None and active_px:
            on_wet_ready(active_px, None)
        return out
    t0 = time.monotonic()
    pacer.enable(pacer.DUTY if duty is None else duty)
    src = Sources(user_dir, game_dir, mod_src)
    left = {None} if active_px else set()      # (the wet keys not done yet; known once wanted() is)
    verified, layer_keys, told = set(), {}, []

    def tell():
        if told or on_wet_ready is None or not active_px:
            return
        told.append(1)
        on_wet_ready(active_px, sorted(n for n, ks in layer_keys.items() if ks <= verified))
    try:
        if materials is None:
            materials = json.loads(src.read(MATERIALS_VFS) or b"{}")
        if lua_text is None:
            try:
                with open(os.path.join(mod_src, TERRAIN_LUA), encoding="utf-8") as f:
                    lua_text = f.read()
            except OSError:
                lua_text = ""
        d = terraincache.cache_dir(user_dir)
        want = wanted(materials, lua_text, base_sizes)
        layer_keys = wet_layer_keys(materials, lua_text, active_px, base_sizes) if active_px else {}
        wet = set().union(*layer_keys.values()) if layer_keys else set()
        keys = order(want, active_px, wet)
        if only_wet:
            keys = [k for k in keys if k in wet]
        left = set(wet)

        def wet_done(k, ok):
            if ok:
                verified.add(k)
            left.discard(k)
            if not left:
                tell()
        if not left:
            tell()
        for k in keys:
            p = want[k]
            if k not in wet:
                pacer.hold()        # (the wet look's own packs go first even during a teleport: the mod waits on them)
            if any(src.overridden(v) for v in set(p.sources)):
                out["skipped"].append((k, "source replaced by a mod or the user folder"))
                wet_done(k, False)
                continue
            times = [src.mtime(v) for v in set(p.sources)]
            if any(t is None for t in times):
                out["skipped"].append((k, "source missing"))
                wet_done(k, False)
                continue
            path = os.path.join(d, k + ".dds")
            if fresh(path, p.px, max(times)):
                out["fresh"] += 1
                wet_done(k, True)
                continue
            imgs = {}
            for v in set(p.sources):
                imgs[v] = channels(src.read(v), p.px)
                pacer.pace()
            if any(imgs[v] is None for v in p.sources):
                out["skipped"].append((k, "source not %d px 8-bit" % p.px))
                wet_done(k, False)
                continue
            data = dds_bytes(p, pack_image(p.kind, [imgs[v] for v in p.sources]))
            os.makedirs(d, exist_ok=True)
            write(path, data, max(times))
            out["written"].append(k)
            wet_done(k, True)
            pacer.idle()
    except Exception as e:                  # (the game packs what is missing itself: never the server's end)
        log.warning("terrain prefill: %s", e, exc_info=True)
        tell()          # (the layers verified so far; the rest stay dry)
    finally:
        src.close()
    if out["written"] or out["skipped"]:
        log.info("terrain prefill: %d packed ground textures written, %d already there, %d left to the game%s "
                 "(%.1f s)", len(out["written"]), out["fresh"], len(out["skipped"]),
                 (": " + ", ".join(f"{k} {w}" for k, w in out["skipped"][:4])) if out["skipped"] else "",
                 time.monotonic() - t0)
    else:
        log.info("terrain prefill: all %d packed ground textures already there", out["fresh"])
    return out
