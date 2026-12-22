-- The near, drivable ground: one runtime TerrainBlock, created once and re-imported whenever
-- it follows the player or the anchor changes (docs/V1_1_SPEC.md 1a). Engine-only module.
-- N = 1024 samples at squareSize exactly 2.0 m (world-locked lattice, lattice.lua and
-- docs/V1_2_DESIGN.md 1.2, 12): collidable area 2046 m x 2046 m; re-import ~42 ms warm (P7).
--
-- Near visual 'mesh' (docs/V1_3_SPEC.md B, C): the block stays the collision surface but is not
-- drawn (setRenderEnabled(false): a SceneObject method, exe strings "setRenderEnabled" /
-- "isRenderEnabled", used by stock editor/particleEditor2.lua:227; a render-disabled TerrainBlock
-- stays fully collidable, ARCHITECTURE.md TerrainBlock probes). Whether importMaps keeps the flag
-- is unverified, so it is re-applied after every import.
--
-- Creation mirrors util/terrainGenerator.lua:177-181 (TerrainBlock(), setName,
-- registerObject, setTerrFileLvlFolder, MissionGroup:addObject) and the material setup
-- of terrainGenerator.lua:451-463 (addMaterial/updateMaterial, then importMaps with a
-- material-name list and one layer map per material).
--
-- Block size (docs/V1_4_SPEC.md 3.5, M4): configure(size) from the server's hello.blockSize picks
-- the 1024² or 512² layer map and flat heightmap (the layer map must match the heightmap size).

local lattice = require('beamngEarth/lattice')
local stopwatch = require('beamngEarth/stopwatch')

local M = {}

M.NAME = 'bngEarthTerrain'
M.SIZE = lattice.N              -- samples per side (configure); the layer map has the same size
M.SQUARE_SIZE = lattice.SQUARE  -- m (configure: the server's hello.squareSize)
M.MATERIAL = 'beamngEarthDirt'
M.TEXTURE_SET = 'beamngEarthTerrainMaterialTextureSet'
M.BASE_TEX_SIZE = 2048   -- = the level texture set's base slot (tools/make_level_assets.py BASE_TEX): the size in use
-- The ground photo sizes (the graphics setting groundPhoto; server earthd.BASE_SIZES): the level ships the flat base
-- maps of each (tools/make_level_assets.py: 2048's under the plain names, the others with a _<px> suffix). The size is
-- chosen before a level's first block (setPhotoSize; the texture set, every layer's base maps and the block's
-- baseTexSize follow it at getOrCreate); a change while the block exists waits for the next level load.
M.BASE_DEFAULT = 2048
M.BASE_SIZES = { [1024] = true, [2048] = true, [4096] = true }
local wantBase = M.BASE_DEFAULT

local TERRAIN_DIR = '/levels/beamng_earth/art/terrains/'
local TERRAIN_DIR_BASE = TERRAIN_DIR .. 'bngEarth_base_b.png'   -- the level's flat base colour
local FLAT_H = TERRAIN_DIR .. 'bngEarth_flat_h_1024.png'          -- neutral height (detail / macro slots)
local MATERIALS_FILE = TERRAIN_DIR .. 'main.materials.json'
-- per block size (tools/make_level_assets.py): all white = material 0 everywhere; all zero, 16-bit
local LAYER_MAPS = { [2048] = TERRAIN_DIR .. 'beamngEarth_layer_2048.png', [1024] = TERRAIN_DIR .. 'beamngEarth_layer_1024.png',
  [512] = TERRAIN_DIR .. 'beamngEarth_layer_512.png' }
local FLAT_HEIGHTMAPS = { [2048] = TERRAIN_DIR .. 'beamngEarth_flat_2048.png', [1024] = TERRAIN_DIR .. 'beamngEarth_flat_1024.png',
  [512] = TERRAIN_DIR .. 'beamngEarth_flat_512.png' }
local LAYER_MAP, FLAT_HEIGHTMAP = LAYER_MAPS[1024], FLAT_HEIGHTMAPS[1024]

-- Surface materials (server --surface on, server/surface.py): runtime clones of M.MATERIAL with other
-- ground models. The block is physics-only in mesh mode, so they only need a name and a ground model;
-- their texture fields are copied so a rendered block (terrain mode, dev "show physics terrain") still
-- draws. They join the TerrainMaterialSet by themselves (in-game probe 2026-10-11).
local TEX_FIELDS = { 'aoBaseTex', 'aoBaseTexSize', 'aoDetailStrength', 'aoDetailTex', 'aoMacroTex', 'aoMacroTexSize',
  'baseColorBaseTex', 'baseColorBaseTexSize', 'baseColorDetailStrength', 'baseColorDetailTex', 'baseColorMacroStrength',
  'baseColorMacroTex', 'baseColorMacroTexSize', 'detailDistances', 'macroDistances', 'heightBaseTex', 'heightBaseTexSize',
  'heightDetailTex', 'heightMacroTex', 'heightMacroTexSize', 'normalBaseTex', 'normalBaseTexSize', 'normalDetailStrength',
  'normalDetailTex', 'normalMacroStrength', 'normalMacroTex', 'normalMacroTexSize', 'roughnessBaseTex', 'roughnessBaseTexSize',
  'roughnessDetailStrength', 'roughnessDetailTex', 'roughnessMacroStrength', 'roughnessMacroTex', 'roughnessMacroTexSize' }

-- Detail near-visual mode (2026-10-12): the drawn block's surfaces get their own stock detail and macro
-- textures (all 1024², the texture set's detail / macro size). The base colour is the server's aerial
-- photo of the block (setBase); the base normal / roughness / ao / height stay the level's flat maps.
-- Texture sizes are in heightmap SAMPLES, not metres (the shader samples uv / size with uv = block-local
-- sample coordinates, size packed as an integer; in-game 2026-10-12 with a grid image: size 1024 on the
-- 2 m block repeated every 2048 m). LOOKS give metres; toSamples converts them with the block's square
-- size. Repeats in metres divide the 128 m block step (2 / 4 m detail, 32 / 64 m macro), or the pattern
-- jumps under the car at every terrain move (the in-game finding noted in tools/make_level_assets.py).
local T = '/assets/materials/terrain/'
local TL = '/temp/beamngEarth/terraintex/'
-- Zero-mean colour grain (the near/far border, the user 2026-11-16): the shader adds (2 t - 1) x strength of a detail /
-- macro colour texture's stored value t to the photo, so a stock map whose mean is not 0.5 tinted the whole block
-- (t_macro_grass, mean 0.43: a darker block than the far tiles past its edge, which show the photo as it is). The
-- server writes zero-mean copies of these (server/terraintex.py RECENTRED_STEMS, the same list; rc_name):
M.RECENTRED = {
  ['asphalt/asphalt/t_asphalt_b'] = true, ['asphalt/macro_asphalt/t_macro_asphalt_b'] = true,
  ['forest/t_forest_ground_02/t_forest_ground_02_b'] = true, ['forest/t_macro_forest/t_macro_forest_b'] = true,
  ['grass/t_dirt_dry_grass/t_dirt_dry_grass_b'] = true,
  ['grass/macro_dry_grass_02/t_macro_dry_grass_02_b'] = true, ['grass/t_grass_01/t_grass_01_b'] = true,
  ['mud/mud/t_mud_b'] = true, ['rock/macro_rocky/t_macro_rocky_b'] = true, ['rock/t_dirt_rocky/t_dirt_rocky_b'] = true,
  ['sand/t_macro_sand/t_macro_sand_b'] = true, ['sand/t_sand/t_sand_b'] = true,
  ['soil/dirt_crumbly/t_dirt_crumbly_b'] = true, ['soil/dirt_loose_dusty/t_dirt_loose_dusty_b'] = true,
  ['soil/macro_clumply/t_macro_clumpy_b'] = true, ['soil/macro_holes/t_macro_holes_b'] = true,
  ['soil/t_gravel/t_gravel_b'] = true, ['soil/t_macro_flows/t_macro_flows_b'] = true,
}
function M.rcName(stem) return 'bne_rc_' .. stem:gsub('/', '__') .. '.png' end
-- The stock path of a zero-mean copy's VFS path (nil for any other path): the layer's colour when the copy is missing.
function M.stockOf(path)
  local n = type(path) == 'string' and path:sub(1, #TL) == TL and path:sub(#TL + 1):match('^bne_rc_(.+)%.png$')
  return n and (T .. n:gsub('__', '/') .. '.png') or nil
end
local function colourTex(stem)
  local s = stem .. '_b'
  return M.RECENTRED[s] and (TL .. M.rcName(s)) or (T .. s .. '.png')
end
-- The macro (colour, normal, roughness) goes from its near strength at 0 m to its far one at 100 m, then to nothing at
-- 200 m (macroDistAtten): past the block's edge (the player >= 229 m inside it, follow.lua) the far tiles show the photo
-- alone (tools/make_level_assets.py MACRO_DISTANCES)
M.MACRO_DISTANCES, M.MACRO_DIST_ATTEN = '0 0 100 200', '0 1'
-- look(detail stem, its repeat m, macro stem, its repeat m, detail colour strength near, macro colour strength near,
-- at 100 m): tools/make_level_assets.py surface() makes the same fields (its LOOKS table; server/tests/test_ground_looks.py
-- checks the two agree). Repeats divide the 128 m block step.
local function look(detail, dsize, macro, msize, strength, mnear, mfar)
  local l = { detailDistances = '0 0 50 80', macroDistances = M.MACRO_DISTANCES, macroDistAtten = M.MACRO_DIST_ATTEN }
  for _, k in ipairs({ { 'baseColor', '_b' }, { 'normal', '_nm' }, { 'roughness', '_r' }, { 'ao', '_ao' } }) do
    l[k[1] .. 'DetailTex'] = T .. detail .. k[2] .. '.png'
    l[k[1] .. 'MacroTex'] = T .. macro .. k[2] .. '.png'
  end
  l.baseColorDetailTex, l.baseColorMacroTex = colourTex(detail), colourTex(macro)
  -- flat height textures: height-blended layer borders swirled across whole blocks between the land-cover
  -- classes (in-game 2026-10-12), so the borders follow the server's masks; never '' (an empty slot makes
  -- the engine build a default texture at every updateMaterial, ~0.8 s)
  l.heightDetailTex, l.heightMacroTex = FLAT_H, FLAT_H
  l.baseColorDetailTexSize, l.normalDetailTexSize, l.roughnessDetailTexSize, l.aoDetailTexSize, l.heightDetailTexSize =
    dsize, dsize, dsize, dsize, dsize
  l.baseColorMacroTexSize, l.normalMacroTexSize, l.roughnessMacroTexSize, l.aoMacroTexSize, l.heightMacroTexSize =
    msize, msize, msize, msize, msize
  -- colour: the photo carries it, the detail only adds grain (West Coast USA: 0.25 / 0.1)
  l.baseColorDetailStrength = (strength or 0.25) .. ' 0.08'
  l.normalDetailStrength, l.roughnessDetailStrength, l.aoDetailStrength = '1 0.3', '1 0.4', '0.8 0.2'
  l.baseColorMacroStrength = (mnear or 0.12) .. ' ' .. (mfar or 0.08)
  l.normalMacroStrength, l.roughnessMacroStrength = '0.5 0.3', '0 0.8'
  return l
end
local function golfLook(detail, dsize, macro, msize, near, far)
  local l = look(detail, dsize, macro, msize, near, 0.06, 0.04)
  l.baseColorDetailStrength = near .. ' ' .. far
  return l
end
-- Squares (server/surface.py PAVERS / BRICK; tools/make_level_assets.py has the same): building tileables at the
-- 1024 detail size as PNG copies the server makes from the game's DDS (server/terraintex.py: the terrain packing reads
-- no DDS) under TL: colour, normal, and their own roughness and ao as offsets from the flat base (terraintex BASE_R)
local function tileLook(tile, dsize, near, far)
  local l = look('asphalt/asphalt/t_asphalt', dsize, 'asphalt/macro_asphalt/t_macro_asphalt', 32, near)
  for _, k in ipairs({ { 'baseColor', '_b' }, { 'normal', '_nm' }, { 'roughness', '_r' }, { 'ao', '_ao' } }) do
    l[k[1] .. 'DetailTex'] = TL .. 'bne_' .. tile .. k[2] .. '.png'
  end
  l.baseColorDetailStrength, l.aoDetailStrength, l.roughnessDetailStrength = near .. ' ' .. far, '1 0.3', '1 0.3'
  -- (seen further than the land's 50-80 m: the user, 2026-11-11, "the texture fades away pretty quickly")
  l.detailDistances = '0 0 150 250'
  return l
end
-- (2026-11-16, the stock maps' way: each surface its own macro, 8-32 m repeats for the 4-16 m band the photo and the
-- 1-4 m detail grain leave out; tools/make_level_assets.py LOOKS says why)
M.LOOKS = {
  bngEarthGroundAsphalt = look('asphalt/asphalt/t_asphalt', 4, 'asphalt/macro_asphalt/t_macro_asphalt', 32, 0.3),
  bngEarthGroundGrass = look('grass/t_grass_01/t_grass_01', 2, 'grass/macro_dry_grass_02/t_macro_dry_grass_02', 16),
  bngEarthGroundDusty = look('soil/dirt_loose_dusty/t_dirt_loose_dusty', 2, 'soil/t_macro_flows/t_macro_flows', 16, 0.25, 0.15, 0.1),
  bngEarthGroundLoose = look('soil/t_gravel/t_gravel', 2, 'soil/t_macro_flows/t_macro_flows', 8, 0.3, 0.2, 0.12),
  bngEarthGroundRock = look('rock/t_dirt_rocky/t_dirt_rocky', 4, 'rock/macro_rocky/t_macro_rocky', 16, 0.25, 0.15, 0.1),
  bngEarthGroundSnow = look('sand/t_sand/t_sand', 4, 'sand/t_macro_sand/t_macro_sand', 32, 0.12, 0.06, 0.04),
  bngEarthGroundMud = look('mud/mud/t_mud', 2, 'soil/macro_holes/t_macro_holes', 16),
  bngEarthGroundLawn = look('grass/t_grass_01/t_grass_01', 1, 'soil/t_macro_flows/t_macro_flows', 16, 0.2, 0.06, 0.04),
  -- Golf (server/surface.py). The detail texture covers the aerial photo; none of these names is a
  -- GroundCover layer, so the 3D grass does not grow on them.
  bngEarthGroundGolfRough = golfLook('grass/t_grass_01/t_grass_01', 4, 'grass/macro_dry_grass_02/t_macro_dry_grass_02', 16, 0.72, 0.28),
  bngEarthGroundGolfFairway = golfLook('grass/t_grass_01/t_grass_01', 2, 'soil/t_macro_flows/t_macro_flows', 16, 0.45, 0.18),
  bngEarthGroundGolfGreen = golfLook('grass/t_grass_01/t_grass_01', 1, 'soil/t_macro_flows/t_macro_flows', 16, 0.5, 0.2),
  bngEarthGroundGolfBunker = golfLook('sand/t_sand/t_sand', 2, 'sand/t_macro_sand/t_macro_sand', 32, 0.95, 0.55),
  bngEarthGroundPavers = tileLook('pavers', 2, 0.5, 0.15),
  bngEarthGroundBrick = tileLook('brick', 2, 0.85, 0.3),
  bngEarthGroundCobble = tileLook('cobble', 2, 0.6, 0.2),
  beamngEarthDirt = look('soil/dirt_crumbly/t_dirt_crumbly', 2, 'soil/macro_clumply/t_macro_clumpy', 32),
  -- forest floor, dry grass, crop soil, beach sand (server/surface.py FOREST .. SAND)
  bngEarthGroundForest = look('forest/t_forest_ground_02/t_forest_ground_02', 2, 'forest/t_macro_forest/t_macro_forest', 16, 0.2, 0.08, 0.05),
  -- (New Zealand's bush floor, server/surface.py BUSH: the forest floor's look)
  bngEarthGroundBush = look('forest/t_forest_ground_02/t_forest_ground_02', 2, 'forest/t_macro_forest/t_macro_forest', 16, 0.2, 0.08, 0.05),
  bngEarthGroundDryGrass = look('grass/t_dirt_dry_grass/t_dirt_dry_grass', 2, 'grass/macro_dry_grass_02/t_macro_dry_grass_02', 16),
  bngEarthGroundCrop = look('soil/dirt_crumbly/t_dirt_crumbly', 2, 'soil/macro_holes/t_macro_holes', 16),
  bngEarthGroundSand = look('sand/t_sand/t_sand', 2, 'sand/t_macro_sand/t_macro_sand', 32),
  -- Australia (server/surface.py RED_DIRT, CANE; the same in tools/make_level_assets.py). The red / ochre soil: the stock
  -- sand detail, stronger than the grey-brown dirt's, pulls the photo toward ochre. Sugarcane: the grass detail (the tall crop
  -- is groundcover.lua's bngEarthGC_long_grass_distant_cane).
  bngEarthGroundRedDirt = look('sand/t_sand/t_sand', 2, 'sand/t_macro_sand/t_macro_sand', 32, 0.35),
  bngEarthGroundCane = look('grass/t_grass_01/t_grass_01', 2, 'grass/macro_dry_grass_02/t_macro_dry_grass_02', 16, 0.2),
  -- the vegetation palettes' long dry grass (server/surface.py DRY_LONG; groundcover.lua): a light grass detail, the photo's own colour
  bngEarthGroundDryLong = look('grass/t_grass_01/t_grass_01', 2, 'grass/macro_dry_grass_02/t_macro_dry_grass_02', 16, 0.2),
}
-- The tile layers' stand-ins when the server could not write their PNGs (terraintex.py: no game folder, a failed
-- decode): the stock asphalt grain they had before, not a missing texture (a cobbled street plainer than before)
M.TILE_FALLBACK = {
  bngEarthGroundPavers = look('asphalt/asphalt/t_asphalt', 4, 'asphalt/macro_asphalt/t_macro_asphalt', 32, 0.3),
  bngEarthGroundBrick = look('asphalt/asphalt/t_asphalt', 4, 'asphalt/macro_asphalt/t_macro_asphalt', 32, 0.3),
  bngEarthGroundCobble = look('asphalt/t_asphalt_02/t_asphalt_02', 2, 'asphalt/macro_asphalt/t_macro_asphalt', 32, 0.3),
}
M.LEVEL_BASE = { tex = TERRAIN_DIR_BASE, sizeM = 512 }   -- (its repeat in metres: toSamples at the block's square)

M.square = lattice.SQUARE   -- the block's square size (m per sample), from the last load
-- surface materials made here (other levels: our level defines them in main.materials.json, made by
-- tools/make_level_assets.py, because runtime TerrainMaterials made every updateMaterial cost ~1 s,
-- in-game 2026-10-12)
M.runtimeMade = {}
M.seenMats = {}         -- material names some block of this session listed (M.swap)
M.looked = {}   -- material name -> the square size its look was applied for
-- (M.swap) Off: the rebind was a guess at GitHub #115's stripes, whose cause was the terrain cache's mips (server
-- bc7.dds, 4ad1642). 1.6.0 kept it on Windows: a second rebuild of every slot's textures after each block swap (Deck
-- A/B 2026-10-23, Baltimore at 67 mph: the commit's next frame 127 ms with it, 92 without; a GTX 1060 player's
-- commits, GitHub #180: 250-340 ms of RenderShadows on every other one)
M.REBIND_AFTER_SWAP = false
local baseNow = nil
local function toSamples(metres) return math.max(1, math.floor(metres / M.square + 0.5)) end

local function applyLook(m, name)
  local l = M.LOOKS[name]
  if not l then return end
  for k, v in pairs(l) do
    if k:sub(-7) == 'TexSize' then v = toSamples(v) end
    if M.stockOf(v) and not FS:fileExists(v) then v = M.stockOf(v) end -- (a zero-mean copy not written: the stock one)
    pcall(function() m:setField(k, 0, tostring(v)) end)
  end
end

-- A material's look replaced for a while (winterlook.lua: the snow layer's stock snow textures in winter): look's fields
-- set on it now (sizes in metres, as LOOKS; the block's square), the values they replace kept; nil puts those back.
-- The engine takes them with the next block swap (its texture arrays are made then). Returns true if applied.
M.overridden = {}       -- material name -> { field = the value it had }
function M.setLookOverride(name, look)
  local m = scenetree and scenetree.findObject(name)
  if not m then M.overridden[name] = nil; return false end   -- (gone with its level: nothing to put back)
  local saved = M.overridden[name]
  if look == nil then
    if not saved then return false end
    for k, v in pairs(saved) do pcall(function() m:setField(k, 0, v) end) end
    M.overridden[name] = nil
    return true
  end
  saved = saved or {}
  for k, v in pairs(look) do
    if saved[k] == nil then
      local ok, old = pcall(function() return m:getField(k, 0) end)
      saved[k] = ok and old or ''
    end
    if k:sub(-7) == 'TexSize' then v = toSamples(v) end
    pcall(function() m:setField(k, 0, tostring(v)) end)
  end
  M.overridden[name] = saved
  M.looked[name] = M.square     -- (sized for this square already: no level rescale of these values)
  return true
end

local function baseFields(path, size)
  return path or M.LEVEL_BASE.tex, tostring(toSamples(path and (size or 1024) or M.LEVEL_BASE.sizeM))
end

-- The level's materials (main.materials.json, tools/make_level_assets.py) give their detail and macro texture sizes in
-- samples of LEVEL_SQUARE m. On another square (the lighter 2 m ground of the Low and Medium presets: the server's
-- hello.squareSize) the same repeat in metres is that many samples fewer: set once per square, from the level's values.
M.LEVEL_SQUARE = 1.0
M.levelSizes = {}       -- material name -> { field = the level's value }
local SIZE_FIELDS = { 'baseColorDetailTexSize', 'normalDetailTexSize', 'roughnessDetailTexSize', 'aoDetailTexSize',
  'heightDetailTexSize', 'baseColorMacroTexSize', 'normalMacroTexSize', 'roughnessMacroTexSize', 'aoMacroTexSize',
  'heightMacroTexSize' }
-- Pure-ish: the level value v (samples at LEVEL_SQUARE) at the square sq.
function M.levelSizeAt(v, sq)
  v = tonumber(v)
  if not v or v <= 0 then return nil end
  return math.max(1, math.floor(v * M.LEVEL_SQUARE / sq + 0.5))
end
local function rescaleLevel(m, name)
  local orig = M.levelSizes[name]
  if not orig then
    orig = {}
    for _, f in ipairs(SIZE_FIELDS) do
      local ok, v = pcall(function() return m:getField(f, 0) end)
      if ok and tonumber(v) then orig[f] = tonumber(v) end
    end
    M.levelSizes[name] = orig
  end
  for f, v in pairs(orig) do
    local nv = M.levelSizeAt(v, M.square)
    if nv then pcall(function() m:setField(f, 0, tostring(nv)) end) end
  end
end

local function setMaterialBase(m, name, path, tex, size)
  -- Runtime-made layers need their look once per square size. Level materials carry theirs, at LEVEL_SQUARE.
  if path and M.runtimeMade[name] and M.looked[name] ~= M.square then applyLook(m, name); M.looked[name] = M.square end
  if not M.runtimeMade[name] and M.looked[name] ~= M.square and (M.levelSizes[name] or M.square ~= M.LEVEL_SQUARE) then
    rescaleLevel(m, name)
    M.looked[name] = M.square
  end
  m:setField('baseColorBaseTex', 0, tex)
  m:setField('baseColorBaseTexSize', 0, size)
end

-- Make sure every { name, groundmodel } exists as a TerrainMaterial (M.MATERIAL is the level's own).
-- Returns false if one could not be made.
local function ensureSurfaceMaterials(materials)
  local src = scenetree.findObject(M.MATERIAL)
  for _, nm in ipairs(materials) do
    local name, gm = nm[1], nm[2]
    local existing = scenetree.findObject(name)
    if existing then
      -- another object of that name (a weather Precipitation was once called like a material): the
      -- import would bind the layer to nothing and the engine would make it asphalt
      local okc, cls = pcall(function() return existing:getClassName() end)
      if okc and cls and cls ~= 'TerrainMaterial' then return false end
    end
    if name ~= M.MATERIAL and not existing then
      local ok = pcall(function()
        local m = createObject('TerrainMaterial')
        if src then
          for _, f in ipairs(TEX_FIELDS) do
            local okf, v = pcall(function() return src:getField(f, 0) end)
            if okf and v and v ~= '' then m:setField(f, 0, v) end
          end
        end
        applyLook(m, name)
        M.runtimeMade[name] = true
        m:setField('internalName', 0, name)
        m:setField('groundmodelName', 0, gm)
        m.canSave = false
        m:registerObject(name)
      end)
      if not ok or not scenetree.findObject(name) then return false end
    end
  end
  return true
end

local materialsChecked = false
local renderEnabled = true -- false in mesh mode; survives levels (a server setting)
local function renderOn() return renderEnabled end   -- (shadowsField: a render-disabled block, mesh mode, casts nothing)

-- Our level loads main.materials.json by itself (the level loader scans the level folder,
-- server/server.lua:200-212 loadJsonMaterialsFile). In any other level (testing) load it on demand.
local function ensureMaterials()
  if materialsChecked then return end
  materialsChecked = true
  if not scenetree.findObject(M.MATERIAL) or not scenetree.findObject(M.TEXTURE_SET) then
    log('I', 'beamngEarth', 'loading terrain materials from ' .. MATERIALS_FILE)
    loadJsonMaterialsFile(MATERIALS_FILE)
  end
end

function M.get()
  return scenetree.findObject(M.NAME)
end

-- The session's block size (1024 or 512, after lattice.configure): the imports' layer map and the
-- flat start map follow it. Returns the size in use.
function M.configure(size)
  local n = LAYER_MAPS[size] and size or 1024
  M.SIZE, LAYER_MAP, FLAT_HEIGHTMAP = n, LAYER_MAPS[n], FLAT_HEIGHTMAPS[n]
  M.SQUARE_SIZE = lattice.SQUARE
  return n
end

-- The block's sun shadows (the settings' terrainShadows: off on the Low and Medium presets). Every block move redraws the
-- sun's cached shadow map for it: on a Steam Deck Fells Point drive (2026-10-24) 11 of 27 frames with RenderShadows
-- >= 25 ms came within 3 frames of a swap, 112x the swaps' share of frames; with castShadows 0 none of 20 did, shadow
-- hitches 34 -> 18 (so it was off for everyone; flat Fells Point and Yosemite's floor looked the same either way). In the
-- mountains it is the near/far border the user saw (2026-11-16, "a visible border between the collision ground and the no
-- collision ground. noticeable in mountain areas"): the far tiles past the block's edge cast their shadows, the block did
-- not, so a ridge's shadow stopped at the edge and the block's shaded slopes were lit (Stelvio, the sun low, a
-- free camera 30 m up looking up a slope: the block 97 luma, the same ground as far tiles 72, the block with its
-- shadows 76; ~/bnge-tests/texlayer).
M.castShadows = true
local function shadowsField() return (M.castShadows and renderOn() ~= false) and '1' or '0' end
function M.setCastShadows(on)
  M.castShadows = on and true or false
  local tb = M.get()
  if tb then tb:setField('castShadows', 0, shadowsField()) end
  return M.castShadows
end
local tilesChecked = false
-- Each tile layer (M.TILE_FALLBACK) whose PNG copy is missing gets its stand-in look, once, before the block's first
-- material build. Returns the names given one.
function M.checkTileTextures()
  if tilesChecked then return {} end
  tilesChecked = true
  local fell = {}
  for name, fb in pairs(M.TILE_FALLBACK) do
    local want = M.LOOKS[name] and M.LOOKS[name].baseColorDetailTex
    local m = scenetree.findObject(name)
    if m and want and not FS:fileExists(want) then
      for k, v in pairs(fb) do
        if k:sub(-7) == 'TexSize' then v = toSamples(v) end
        pcall(function() m:setField(k, 0, tostring(v)) end)
      end
      fell[#fell + 1] = name
    end
  end
  if #fell > 0 then log('W', 'beamngEarth', 'terrain tile textures missing (' .. table.concat(fell, ', ') .. '): stock asphalt instead') end
  -- a zero-mean colour copy the server could not write (no game folder): the stock texture it was made from
  local back = 0
  for name in pairs(M.groundMaterialNames()) do
    local m = scenetree.findObject(name)
    if m then
      for _, f in ipairs({ 'baseColorDetailTex', 'baseColorMacroTex' }) do
        local ok, v = pcall(function() return m:getField(f, 0) end)
        local stock = ok and M.stockOf(v)
        if stock and not FS:fileExists(v) then
          pcall(function() m:setField(f, 0, stock) end)
          back = back + 1
        end
      end
    end
  end
  if back > 0 then log('W', 'beamngEarth', 'terrain zero-mean textures missing (' .. back .. '): stock colour instead') end
  return fell
end

-- Every ground material name this module may list (the level's and LOOKS'), as a set.
function M.groundMaterialNames()
  local s = { [M.MATERIAL] = true }
  for name in pairs(M.LOOKS) do s[name] = true end
  return s
end

local function getOrCreate()
  local tb = M.get()
  if tb then return tb end
  ensureMaterials()
  M.checkTileTextures()
  M.applyBaseSize(wantBase)      -- (the settings' ground photo size, before the block: it sizes its base textures)
  tb = TerrainBlock()
  tb:setName(M.NAME)
  -- the resolution the engine bakes the block's base colour at (default 1024; West Coast USA's block 2048;
  -- set before registerObject: the engine sizes it when the block is added)
  tb:setField('baseTexSize', 0, tostring(M.BASE_TEX_SIZE))
  tb:setField('castShadows', 0, shadowsField())     -- (see M.castShadows)
  tb:registerObject(M.NAME)
  tb.canSave = false
  -- importMaps keeps its .ter data under this folder; /temp is writable and outside any level.
  tb:setTerrFileLvlFolder('/temp/beamngEarth/')
  -- v1.5 terrain materials need the block to name its TerrainMaterialTextureSet
  -- (terrainGenerator.lua:418, editor/terrainEditor.lua:1280).
  tb:setField('materialTextureSet', 0, M.TEXTURE_SET)
  scenetree.MissionGroup:addObject(tb)
  local ok, err = pcall(function()
    tb:addMaterial(M.MATERIAL, -1)
    tb:updateMaterial(0, M.MATERIAL)
  end)
  if not ok then log('W', 'beamngEarth', 'terrain addMaterial failed: ' .. tostring(err)) end
  return tb
end

-- Pure: the level flat base map `path` at ground photo size n (another path: as it is).
function M.baseMapFor(path, n)
  if type(path) ~= 'string' then return path end
  local stem = path:match('^(.*/bngEarth_base_%a+)_%d+%.png$') or path:match('^(.*/bngEarth_base_%a+)%.png$')
  if not stem then return path end
  return n == M.BASE_DEFAULT and (stem .. '.png') or (stem .. '_' .. tostring(n) .. '.png')
end

-- The ground photo size to use (the settings page's groundPhoto): at once when no block exists, else from the next
-- level's first block. Returns the size the server should build at now (photoSize).
function M.setPhotoSize(n)
  n = tonumber(n)
  if n and M.BASE_SIZES[n] then wantBase = n end
  return M.photoSize()
end

-- The ground photo size of the block now, or the one the next block will have (none yet).
function M.photoSize()
  if M.get() then return M.BASE_TEX_SIZE end
  return wantBase
end

local BASE_MAP_FIELDS = { 'aoBaseTex', 'baseColorBaseTex', 'heightBaseTex', 'normalBaseTex', 'roughnessBaseTex' }
-- The texture set's base slot and our layers' flat base maps at size n (before the block exists: the engine sizes
-- the block's base textures when it is added; a map unlike the slot is resized at every material rebuild).
-- Returns how many fields changed (0: already so).
function M.applyBaseSize(n)
  local changed = 0
  local set = scenetree.findObject(M.TEXTURE_SET)
  local want = tostring(n) .. ' ' .. tostring(n)
  if set then
    local ok, cur = pcall(function() return set:getField('baseTexSize', 0) end)
    if not ok or tostring(cur) ~= want then
      pcall(function() set:setField('baseTexSize', 0, want) end)
      changed = changed + 1
    end
  end
  local names = scenetree.findClassObjects and scenetree.findClassObjects('TerrainMaterial') or {}
  for _, name in ipairs(names) do
    if name == M.MATERIAL or tostring(name):sub(1, 8) == 'bngEarth' then
      local m = scenetree.findObject(name)
      for _, f in ipairs(BASE_MAP_FIELDS) do
        local ok, v = pcall(function() return m:getField(f, 0) end)
        local nv = ok and M.baseMapFor(v, n) or nil
        if nv and nv ~= v then m:setField(f, 0, nv); changed = changed + 1 end
      end
    end
  end
  M.BASE_TEX_SIZE = n
  M.LEVEL_BASE.tex = M.baseMapFor(TERRAIN_DIR_BASE, n)
  if changed > 0 then
    log('I', 'beamngEarth', string.format('terrain: ground photo %d px (%d fields set)', n, changed))
  end
  return changed
end

-- The texture set's base slot and the layers' base maps must be at the size of the photos the server builds
-- (BASE_TEX_SIZE). Our fields were set before the engine re-read the level's materials in some starts (a race at the
-- level's start): the set and the maps went back to 2048 while the photos were 4096, and every block swap then packed
-- its photo again once per material on the render thread (24 times, 2.6-3.5 s a swap; "dont have required size of
-- 2048-2048", the game's log 2026-11-07). Cheap (one field read) at every block load and swap; sets it all again when it
-- differs.
-- Returns whether it had to.
function M.checkBaseSize()
  local set = scenetree.findObject(M.TEXTURE_SET)
  if not set then return false end
  local ok, cur = pcall(function() return set:getField('baseTexSize', 0) end)
  if ok and tostring(cur) == tostring(M.BASE_TEX_SIZE) .. ' ' .. tostring(M.BASE_TEX_SIZE) then return false end
  log('W', 'beamngEarth', string.format('terrain: texture set base size %s, the photos are %d px: set again', tostring(cur), M.BASE_TEX_SIZE))
  M.applyBaseSize(M.BASE_TEX_SIZE)
  pcall(function() set:postApply() end)
  return true
end

-- Apply the render flag to the block. Terrain mode never calls the engine unless the flag was off
-- before (keeps the v1.2 path untouched).
local function applyRender(tb, force)
  if (force or not renderEnabled) and tb.setRenderEnabled then tb:setRenderEnabled(renderEnabled) end
  tb:setField('castShadows', 0, shadowsField())
end

-- Draw the block (terrain mode) or not (mesh mode: physics only).
function M.setRenderEnabled(on)
  on = on and true or false
  if on == renderEnabled then return end
  renderEnabled = on
  local tb = M.get()
  if tb then applyRender(tb, true) end
  -- the terrain rim skirt (rimskirt.lua) follows the block's drawing; never required here (setting off: not loaded)
  -- (r.active: core's flag while the setting is on; after on -> off the cached module gets nothing)
  local r = package.loaded['beamngEarth/rimskirt']
  if r and r.active then pcall(r.setShown, on) end
end

function M.isRenderEnabled() return renderEnabled end

-- layers (optional): { masks = { path, ... }, materials = { { name, groundmodel }, ... } } (same order):
-- one 0/255 mask per material instead of the single layer map
local function importMaps(tb, path, squareSize, maxHeight, withMaterial, layers)
  local materials, textureMaps = {}, {}
  if withMaterial and layers then
    for i, nm in ipairs(layers.materials) do
      materials[i] = nm[1]
      textureMaps[i] = { path = layers.masks[i], selected = false, material = nm[1], materialId = i - 1, channel = 'R', channelId = 0 }
    end
  elseif withMaterial then
    -- same table layout as terrainGenerator.lua:183-185 getTextureMap()
    materials = { M.MATERIAL }
    textureMaps = { { path = LAYER_MAP, selected = false, material = M.MATERIAL, materialId = 0, channel = 'R', channelId = 0 } }
  end
  local ok, res = pcall(function()
    return tb:importMaps(path, squareSize, maxHeight, '', materials, textureMaps, false)
  end)
  if not ok then return false, tostring(res) end
  if res == false then return false, 'importMaps returned false' end
  -- the block's material slots in order (TerrainBlock:getMaterialNames() is empty in 0.39.4, in-game
  -- 2026-10-12): setBase updates them by index
  M.slots = #materials > 0 and materials or { M.MATERIAL }
  return true
end

-- Load a heightmap PNG and place the block's SW corner at (x, y, z).
-- PNG row 0 is the north edge with flipY=false (V1_SPEC "Why terrain-based ground").
-- The caller rebuilds collision (be:reloadCollision) once all world edits of the frame are done.
-- layers (optional, server --surface on): { masks = { path, ... }, materials = { { name, gm }, ... } }
-- base / baseSize (optional, detail mode): the block's aerial photo (setBase)
function M.load(path, squareSize, maxHeight, x, y, z, layers, base, baseSize)
  require('beamngEarth/texdbg').log('load', path, base)
  if not FS:fileExists(path) then return false, 'heightmap not found: ' .. tostring(path) end
  M.square = tonumber(squareSize) or M.square
  local tb = getOrCreate()
  M.checkBaseSize()
  if layers then
    local okL = type(layers.masks) == 'table' and type(layers.materials) == 'table' and #layers.masks == #layers.materials
      and #layers.masks > 0 and ensureSurfaceMaterials(layers.materials)
    if okL then
      for _, m in ipairs(layers.masks) do if not FS:fileExists(m) then okL = false; break end end
    end
    if not okL then
      log('W', 'beamngEarth', 'surface layers unusable, importing the single dirt layer')
      layers = nil
    end
  end
  if layers then          -- (the paved layers' wet maps before the import binds them: weather phase C)
    local names = {}
    for i, nm in ipairs(layers.materials) do names[i] = nm[1] end
    pcall(M.applyWet, names)
  end
  local ok, err = importMaps(tb, path, squareSize, maxHeight, true, layers)
  if not ok then
    -- Ground without a material still collides; it just renders as the placeholder.
    log('W', 'beamngEarth', 'importMaps with material failed (' .. tostring(err) .. '), retrying without')
    ok, err = importMaps(tb, path, squareSize, maxHeight, false)
    if not ok then return false, err end
  end
  tb:setField('castShadows', 0, shadowsField())     -- (kept across imports, set again to be sure)
  tb:setPosition(vec3(x, y, z))
  applyRender(tb) -- mesh mode: hidden again after every import
  if base ~= nil then M.setBase(base or nil, baseSize) end
  return true
end

-- Move the block by swapping in the server's .ter of the new block (terrainFile + postApply, a new file
-- name each time: the engine skips a name it already has). ~11 ms for 512², and collision follows by the
-- next frame with no reloadCollision (docs/research/2026-10-12-engine-limits-and-worldgen.md §7) against
-- importMaps (~20 ms) + reloadCollision (~10 ms Lua + a ~20 ms physics frame). Only after a first
-- importMaps (the block exists with its material set-up) and at the same square size: returns false
-- (nothing changed) otherwise, and the caller imports. The .ter names its materials (server
-- surface.write_ter: layers.materials, or M.MATERIAL alone). The caller does NOT rebuild collision.
function M.swap(terPath, squareSize, maxHeight, x, y, z, layers, base, baseSize)
  require('beamngEarth/texdbg').log('swap', terPath, base)
  local tb = M.get()
  local sq = tonumber(squareSize)
  if not tb or not M.slots or not sq or math.abs(sq - M.square) > 1e-9 then return false end
  if type(terPath) ~= 'string' or not FS:fileExists(terPath) then return false end
  if tb:getField('terrainFile', 0) == terPath then return false end -- no reload: the caller must import/rebind
  M.checkBaseSize()
  local slots = { M.MATERIAL }
  if layers then
    if type(layers.materials) ~= 'table' or #layers.materials == 0 or not ensureSurfaceMaterials(layers.materials) then
      return false
    end
    slots = {}
    for i, nm in ipairs(layers.materials) do slots[i] = nm[1] end
  end
  local sw = stopwatch.new()
  local saved = {}
  local ok, err = pcall(function()
    M.applyWet(slots)        -- (the wet look of the paved layers rides on the swap's own rebind: weather phase C)
    if base ~= nil then
      local path = base or nil
      local tex, size = baseFields(path, baseSize)
      for _, name in ipairs(slots) do
        local m = scenetree.findObject(name)
        if m then
          if not saved[name] then
            saved[name] = { material = m, tex = m:getField('baseColorBaseTex', 0),
              size = m:getField('baseColorBaseTexSize', 0), looked = M.looked[name] }
          end
          setMaterialBase(m, name, path, tex, size)
        end
      end
    end
    tb:setField('maxHeight', 0, tostring(maxHeight))
    tb:setPosition(vec3(x, y, z))
    -- The file setter binds all material slices itself. Prepare their photo first: updateMaterial
    -- afterwards dirties the shared texture arrays again (~30 ms extra deferred render work in the
    -- stationary 0.40 probe, with identical checker appearance across all eight surface layers).
    tb:setField('terrainFile', 0, terPath)
    tb:postApply()
  end)
  local tApply = sw()
  if not ok then
    for name, old in pairs(saved) do
      pcall(function() old.material:setField('baseColorBaseTex', 0, old.tex) end)
      pcall(function() old.material:setField('baseColorBaseTexSize', 0, old.size) end)
      M.looked[name] = old.looked
    end
    log('W', 'beamngEarth', 'terrain .ter swap failed: ' .. tostring(err))
    return false
  end
  -- the materials this block lists that no block of this session listed before (a first use costs the engine
  -- its textures' load: hitch diagnosis, core's commit log)
  local fresh = {}
  for _, nm in ipairs(slots) do
    if not M.seenMats[nm] then fresh[#fresh + 1] = nm; M.seenMats[nm] = true end
  end
  M.slots = slots
  if base ~= nil then baseNow = base or nil end
  M.swaps = (M.swaps or 0) + 1
  applyRender(tb)
  -- Windows: every slot rebound after the swap again, as 1.5.4 did (~18 ms more per swap; REBIND_AFTER_SWAP).
  if base ~= nil and M.REBIND_AFTER_SWAP then M.setBase(base or nil, baseSize) end
  -- ms of the last swap: the base fields' preparation and the .ter's application, then the whole call; its materials
  M.lastSwap = { apply = tApply, total = sw(), mats = #slots, fresh = #fresh > 0 and fresh or nil }
  return true
end

-- Detail mode: every layer's base colour = the aerial photo `path` (PNG, row 0 = north, `size` m over the
-- block from its SW corner, converted to samples); nil = the level's flat base. Also gives the level's own material its look (once). The engine
-- re-reads a material on updateMaterial (index = the block's material slot); ~6 ms for a 2048² PNG.
function M.setBase(path, size)
  require('beamngEarth/texdbg').log('setBase', path, size)
  local tb = M.get()
  if not tb then return false end
  local tex, sz = baseFields(path, size)
  local names = M.slots or { M.MATERIAL }
  for i, name in ipairs(names) do
    local m = scenetree.findObject(name)
    if m then
      setMaterialBase(m, name, path, tex, sz)
      pcall(function() tb:updateMaterial(i - 1, name) end)
    end
  end
  baseNow = path
  return true
end

function M.base() return baseNow end

-- Flat ground at z=0, centred on the origin, so the player has something to stand on before
-- the first anchor (the session's block size: a 512² session imports the 512² flat map).
function M.loadFlat()
  local x, y = lattice.blockOrigin(0, 0)
  return M.load(FLAT_HEIGHTMAP, M.SQUARE_SIZE, 50, x, y, 0)
end

-- smallgrid's GroundPlanes stop colliding once a TerrainBlock exists (V1_SPEC), so hide them.
-- setHidden as in levels/smallgrid/mainLevel.lua:27.
function M.hideGroundPlanes()
  for _, name in ipairs(scenetree.findClassObjects('GroundPlane') or {}) do
    local o = scenetree.findObject(name)
    if o and o.setHidden then o:setHidden(true) end
  end
end

function M.delete()
  local tb = M.get()
  if tb then tb:delete() end
end

-- Wet carriageways (weather phase C, the weather plan 4.4 route 1): the city's roads are terrain layers under the
-- aerial photo, and a terrain material change costs an updateMaterial (~1 s) on its own. But every block swap rebinds
-- all its layers anyway (terrainFile + postApply): the paved layers' flat roughness and ambient-occlusion base maps are
-- switched just before that. The maps are the level's own (flat base maps every layer already uses, read as other
-- values: the normal map's red 127 = roughness 0.5, the height map's 175 = 0.69; the zero heightmap PNG as a black
-- colour map), so no first-use load (probe P4 on the Deck: wet maps of their own cost the first wet swap +285 ms, their
-- decode). The step (0 dry, 1 damp, 2 wet) comes from wetlook.lua; it shows from the next swap (driving: every few
-- hundred metres; standing still: when the next block comes).
M.WET_LAYERS = { '^bngEarthGroundAsphalt', '^bngEarthGroundCobble', '^bngEarthGroundPavers', '^bngEarthGroundBrick' }
-- Each step: the fields set on the paved layers ({ field, value, layers = a name pattern or nil for all of them }). A
-- '.png' value is one of the level's maps (a flat base map at the ground photo's size); anything else is set as it is
-- (the strengths are plain numbers in the material's constants). The shader adds (2 t - 1) x strength of the detail and
-- macro maps to the base value, then clamps:
--   - the colour: real wet asphalt is darker (water fills the pores; only the far road, seen at a grazing angle, shines
--     with the sky). The macro colour map becomes the black PNG (UNORM, 0): the photo (sRGB, decoded to linear) less
--     the strength in every channel, so only a small one (tq340, 2026-12-05): 0.3 (broker wc15: roughness and AO alone
--     left the road pale) took a pale concrete tone (168,178,160) to green (85,106,64) and every asphalt tone under
--     sRGB ~150 to black, as the channels clip one by one (players: green, yellow and red wet roads, black unlit ones).
--     0.024 near / 0.02 at 100 m wet, half damp: darker by ~5 (pale) to ~17 (darkest paved tone) sRGB luma, the
--     colour's max-min grows by under 3 (tests/test_terrain_wettone.lua). The shader has no multiply on the colour;
--     the AO is one, but it also dims the sky's reflection the wet look rests on and needs a new macro pack;
--   - the stock asphalt AO detail (mean 0.84) at its 0.8 near strength adds +0.54 and clamps the AO to 1 within the
--     detail distance: it goes while wet (the tile layers' AO details are offsets about 0.45 and stay);
--   - the roughness: 0.5 wet, 0.69 damp; the asphalt's roughness grain at 0.3 (it added +0.11).
-- Never aoBaseTex: the game packs the block's photo with it (RGB photo + A AO) into one cache texture keyed by both
-- paths (server/terraincache.py); the server writes that pack for the level's own AO map, and another AO map made the
-- game pack every block's photo again, a cache file per block that nothing removes (probe wc20 on the Deck: +1 file a
-- wet teleport). The roughness and macro maps are the level's flat maps: one pack each, made once.
local WET_A = '^bngEarthGroundAsphalt'
M.WET_BLACK = 'beamngEarth_flat_1024.png'
M.WET_FIELDS = {
  [1] = {                                                         -- damp
    { 'roughnessBaseTex', 'bngEarth_base_h.png' },
    { 'baseColorMacroTex', M.WET_BLACK },
    { 'baseColorMacroStrength', '0.012 0.008' },
  },
  [2] = {                                                         -- wet
    { 'roughnessBaseTex', 'bngEarth_base_nm.png' },
    { 'roughnessDetailStrength', '0.3 0.1', layers = WET_A },
    { 'aoDetailStrength', '0 0', layers = WET_A },
    { 'baseColorMacroTex', M.WET_BLACK },
    { 'baseColorMacroStrength', '0.024 0.02' },
  },
}
local wetWant = 0
local wetHave, wetOrig = {}, {}     -- layer name -> the field list on it; -> { field = its own value }
M.wetSets = 0
-- The ground photo sizes whose wet packs the server has on disk (hello.wetPacks, 'wet_packs'; nil: a server that does
-- not say: no wait). The game packs a missing one on its main thread at the first wet bind (12.4 s on a Steam Deck,
-- the 2026-11-28 lag hunt): until the server's are there the paved layers stay dry, the level loads as ever, and the
-- wanted step comes with the swap after (or core.lua's re-wet swap).
M.wetReady = nil         -- photo size -> true (every paved layer) or { layer = true }; nil: no gate
M.wetHeld = 0             -- binds of a paved layer kept dry while a wet step waited for its packs
-- sizes: { ['2048'] = 'all' or { layer names } } (a list of sizes: every layer at those; nil: no gate)
function M.setWetReady(sizes)
  if type(sizes) ~= 'table' then M.wetReady = nil else
    M.wetReady = {}
    for k, v in pairs(sizes) do
      if type(k) == 'number' and type(v) ~= 'table' and v ~= 'all' then M.wetReady[tonumber(v) or 0] = true
      elseif v == 'all' or v == true then M.wetReady[tonumber(k) or 0] = true
      elseif type(v) == 'table' then
        local set = {}
        for _, n in ipairs(v) do set[tostring(n)] = true end
        M.wetReady[tonumber(k) or 0] = set
      end
    end
  end
  if wetWant > 0 then M.wetDirty = true end
end
-- May paved layer `name` (nil: any) take a wet step at the photo size in use?
function M.wetAllowed(name)
  if M.wetReady == nil then return true end
  local r = M.wetReady[M.BASE_TEX_SIZE]
  if r == true then return true end
  if type(r) ~= 'table' then return false end
  if name == nil then return next(r) ~= nil end
  return r[name] == true
end
-- The step layer `name`'s next bind takes: the wanted one, dry while its packs are not ready.
local function wetEffective(name)
  if wetWant > 0 and not M.wetAllowed(name) then return 0 end
  return wetWant
end

-- Pure: is a terrain material one of the paved layers?
function M.isWetLayer(name)
  name = tostring(name or '')
  for _, p in ipairs(M.WET_LAYERS) do if name:find(p) then return true end end
  return false
end

-- The step wanted (0..2); applied at the next swap (or core.lua's re-wet swap of the block in use: M.wetDirty).
M.wetDirty = false
function M.setWet(step)
  local s = math.max(0, math.min(2, math.floor(tonumber(step) or 0)))
  if s ~= wetWant then M.wetDirty = true end
  wetWant = s
end
M._wetEffective = function(name) return wetEffective(name) end     -- (tests)
function M.wetStep() return wetWant end

-- Is a paved layer of the block in use not on the wanted step yet?
function M.wetPending()
  for _, name in ipairs(M.slots or {}) do
    if M.isWetLayer(name) and (wetHave[name] or false) ~= (M.WET_FIELDS[wetEffective(name)] or false) then return true end
  end
  return false
end

-- The block in use swapped in again from `path`, another file of the same content (core.lua's re-wet: a terrainFile
-- the block does not have, or the engine skips it): the paved layers' wet maps ride on the swap's own rebind, as at
-- every block swap (applyWet before the file is set); position, height scale and photo stay. false: nothing done.
function M.reswap(path)
  local tb = M.get()
  if not tb or not M.slots or type(path) ~= 'string' or not FS:fileExists(path) then return false end
  if tb:getField('terrainFile', 0) == path then return false end
  local sw = stopwatch.new()
  local ok, err = pcall(function()
    M.applyWet(M.slots)
    tb:setField('terrainFile', 0, path)
    tb:postApply()
  end)
  if not ok then
    log('W', 'beamngEarth', 'terrain re-wet swap failed: ' .. tostring(err))
    return false
  end
  local tApply = sw()
  applyRender(tb)
  M.swaps = (M.swaps or 0) + 1
  M.lastSwap = { apply = tApply, total = sw(), mats = #M.slots, rewet = true }
  return true
end

-- Pure: the value a wet field entry sets.
function M.wetValue(v)
  if type(v) == 'string' and v:match('%.png$') then return M.baseMapFor(TERRAIN_DIR .. v, M.BASE_TEX_SIZE) end
  return v
end

-- The paved layers among `slots` set to the wanted step (only those not on it yet: the step's field list, a changed
-- list too). Fields the list leaves out get the layer's own value back. Called inside the swap, before the block's file
-- is set.
function M.applyWet(slots)
  for _, name in ipairs(slots or {}) do
    local eff = M.isWetLayer(name) and wetEffective(name) or 0
    if M.isWetLayer(name) and eff ~= wetWant then M.wetHeld = M.wetHeld + 1 end
    local list = M.WET_FIELDS[eff] or false
    if M.isWetLayer(name) and (wetHave[name] or false) ~= list then
      local m = scenetree.findObject(name)
      if m then
        local orig = wetOrig[name] or {}
        wetOrig[name] = orig
        local want = {}
        for _, e in ipairs(list or {}) do
          if not e.layers or name:find(e.layers) then want[e[1]] = M.wetValue(e[2]) end
        end
        for f in pairs(want) do
          if orig[f] == nil then orig[f] = m:getField(f, 0) or '' end
        end
        for f, v in pairs(orig) do
          local nv = want[f] or M.baseMapFor(v, M.BASE_TEX_SIZE)     -- (its own, at the photo size now)
          if tostring(m:getField(f, 0)) ~= tostring(nv) then m:setField(f, 0, nv) end
        end
        wetHave[name] = list
        M.wetSets = M.wetSets + 1
      end
    end
  end
end

function M.onLevelChanged()
  materialsChecked = false
  wetHave, wetOrig = {}, {}
  M.wetDirty = false
end

return M
