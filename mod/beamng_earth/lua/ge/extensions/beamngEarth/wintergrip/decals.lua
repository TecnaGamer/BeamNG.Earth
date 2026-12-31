-- Winter road details (wintergrip.lua): the spots and ruts drawn on the road, one DecalRoad each, laid on the ground only (over objects a
-- decal laid where a car stands is painted on the car; Earth's road skins lie on the ground, the depth bias puts the
-- decal over them). One on a deck (s.deck: a bridge, the road over the ground) is laid over objects, made only while
-- no car is on it or about to be (M.carNear); Earth's bridges take decals only once bridges.lua let them. A new DecalRoad shows only ~1.4 s of game time after it is made (none while paused): a decal that
-- goes is hidden SHOW_S later (so whatever replaces it shows first) and kept for reuse: deleting DecalRoads while
-- driving blanked every other one for ~1 s. Materials
-- (art/beamngEarth/wintergrip/spots.materials.json): colour and normals from the game's own decal textures (referenced from
-- its install), opacity from our masks (tools/make_textures.py):
--   drift   wisps of white snow across the road
--   slush   grey-brown wet snow, glossy
--   ice     a dark mirror-smooth glaze
--   bare    dark wet asphalt worn through the snow
--   sand    brown grains on ice
--   rut     a snowy street's packed snow with two dark wet wheel tracks per lane (wintergrip_rut_<lanes>; on slush
--           wintergrip_rutslush_<lanes>, greyer and wetter; on a cleared road under a snowy land wintergrip_rutclear_<lanes>: the
--           same, lighter, covering Earth's whitened photo of the road whose real tracks run anywhere): our own textures
--           with the game's tyre prints over them (extraMaps)
-- A spot's mask covers it once (textureLength = its length): it fades out on every side. A rut's repeats along the
-- road. Made a few a frame (BUDGET); deleted only when cleared (off, a rebase) or past POOL_MAX.
local M = {}

M.GROUP = 'bngEarthWinterGrip'
M.MATERIALS = '/art/beamngEarth/wintergrip/spots.materials.json'
M.MATERIAL = { drift = 'wintergrip_drift', slush = 'wintergrip_slush', ice = 'wintergrip_ice', bare = 'wintergrip_bare', sand = 'wintergrip_sand' }
M.RUT_MATERIAL = { snow = 'wintergrip_rut_', slush = 'wintergrip_rutslush_', clear = 'wintergrip_rutclear_' }
-- The snow bed under a main road's ruts, out past them over the hard shoulder to the verge: without it the rutted strip
-- ended at the lanes with bare asphalt beside it (in game 2026-12-27, M-12). By street class (0 motorways, 1 main
-- roads); smaller streets have none, their lanes reach the kerb. Not as far on a bridge (its parapet).
M.BED_MATERIAL = { snow = 'wintergrip_bed_snow', slush = 'wintergrip_bed_slush', clear = 'wintergrip_bed_clear' }
M.BED_M = { [0] = 3.6, [1] = 1.2 }
M.BED_DECK_M = 1.0
M.BED_PRIORITY = '8'         -- (under every rut: rutPriority's 5..7)
M.RUT_TEX_LEN = 24           -- m: a rut mask's repeat along the road
M.BUDGET = 8                 -- creations a frame (deletions: twice that)
M.FADE = '300 120'           -- distanceFade: start, range (m)
M.BIAS = '0.2'                -- depth bias: over Earth's road skins (a few cm over the ground the decal is laid on; 0.06 z-fought them as the camera moved)
M.PRIORITY = '4'             -- render priority: lower draws later, over the road's paint (Earth's chunks: 20) ...
M.RUT_PRIORITY = '5'         -- ... the spots over the ruts
M.SHOW_S = 2                 -- s of game time a going decal is kept (a new one shows ~1.4 s after it is made)
M.RUT_FADE_M = 5             -- m: a rut fades out over this where it stops before a junction
M.LIFT = 0.3                 -- m: nodes this far over the graph's height (the decal is projected down)

local made = {}              -- key -> object id
local wanted = {}            -- key -> spot
local createQ = {}           -- keys to make, nearest first
local materialsOk = nil
local fillWritten = 0        -- the ruts' materials' fill as written (setFill)
M.created, M.deleted, M.failed, M.reused = 0, 0, 0, 0

local function scene() return rawget(_G, 'scenetree') end

-- Snow of the game's own Snowy Mountain (0.41; its shared textures, referenced from the install, nothing copied): tyre
-- prints over the ruts (its tracks' detail maps; their tread bands lie on ours, 27 % and 73 % of a lane) and its snow
-- for the drifts instead of the streaked snow road. A game without them keeps the materials as the file has them.
local SNOW = '/assets/materials/decalroad/snow/t_snow_variation_01/t_snow_tiretracks_details_01_'
local GROUND = '/assets/materials/tileable/snow/t_snow_ground/t_snow_ground_'
M.TREAD_REPEAT = 2           -- the prints' repeats in a rut mask's length
M.TREAD = { normal = SNOW .. 'nm.normal.dds', rough = SNOW .. 'r.data.dds', strength = '0.6' }
M.DRIFT = { baseColorMap = GROUND .. 'b.color.dds', normalMap = GROUND .. 'nm.normal.dds', roughnessMap = GROUND .. 'r.data.dds' }

-- Pure: { material, { { field, value } ... } } of the extra maps there are (exists(path)).
function M.extraMaps(exists)
  local out = {}
  if exists(M.TREAD.normal) and exists(M.TREAD.rough) then
    for _, look in ipairs({ 'snow', 'slush', 'clear' }) do
      for n = 1, 4 do
        out[#out + 1] = { M.RUT_MATERIAL[look] .. n, { { 'detailNormalMap', M.TREAD.normal }, { 'detailNormalMapStrength', M.TREAD.strength },
          { 'roughnessDetailMap', M.TREAD.rough }, { 'detailScale', string.format('%d %d', n, M.TREAD_REPEAT) } } }
      end
    end
  end
  if exists(M.DRIFT.baseColorMap) and exists(M.DRIFT.normalMap) and exists(M.DRIFT.roughnessMap) then
    out[#out + 1] = { M.MATERIAL.drift, { { 'baseColorMap', M.DRIFT.baseColorMap }, { 'normalMap', M.DRIFT.normalMap },
      { 'roughnessMap', M.DRIFT.roughnessMap } } }
  end
  return out
end

local function addExtraMaps()
  local fs, st = rawget(_G, 'FS'), scene()
  if not (fs and st and st.findObject) then return end
  for _, m in ipairs(M.extraMaps(function(p) return fs:fileExists(p) end)) do
    local mat = st.findObject(m[1])
    if mat then
      for _, f in ipairs(m[2]) do mat:setField(f[1], 0, f[2]) end
      mat:flush(); mat:reload()
    end
  end
end

function M.ensureMaterials()
  if materialsOk then
    local st = scene()
    if st and st.findObject and st.findObject('wintergrip_drift') then return true end
  end
  local lj = rawget(_G, 'loadJsonMaterialsFile')
  if not lj then return false end
  local ok = pcall(lj, M.MATERIALS)
  fillWritten = 0              -- (loaded as the file has them)
  local st = scene()
  if ok then pcall(addExtraMaps) end
  materialsOk = ok and st and st.findObject and st.findObject('wintergrip_drift') ~= nil or false
  if not materialsOk and log then log('W', 'winterGrip', 'spot materials did not load: ' .. M.MATERIALS) end
  return materialsOk
end

-- The ruts' materials paled by fresh snow in the grooves (fill 0..1: the weather's; written on a change only).
M.RUT_OPACITY = { snow = 1.0, slush = 1.0, clear = 0.92 }    -- (spots.materials.json's)
M.FILL_FADE = 0.6            -- opacity lost at fill 1

-- Pure: a rut material's opacity at fill f.
function M.fillOpacity(look, f)
  return (M.RUT_OPACITY[look] or 1) * (1 - M.FILL_FADE * math.max(0, math.min(1, tonumber(f) or 0)))
end

function M.setFill(f)
  f = tonumber(f) or 0
  if f == fillWritten or not materialsOk then return end
  local st = scene()
  if not (st and st.findObject) then return end
  for look, prefix in pairs(M.RUT_MATERIAL) do
    for n = 1, 4 do
      local mat = st.findObject(prefix .. n)
      if mat then
        pcall(function()
          mat:setField('opacityFactor', 0, string.format('%.3f', M.fillOpacity(look, f)))
          mat:flush(); mat:reload()
        end)
      end
    end
  end
  fillWritten = f
end

local function group()
  local st = scene()
  local g = st.findObject(M.GROUP)
  if not g then
    g = createObject('SimGroup')
    g.canSave = false
    g:registerObject(M.GROUP)
    st.MissionGroup:addObject(g)
  end
  return g
end

-- Pure: a rut's render priority: the wider road over the narrower (a ramp's ruts lie over the highway's where they join:
-- drawn under them, else its tracks, running elsewhere, cover the highway's as the car passes).
function M.rutPriority(s)
  local w = 2 * (s.hw or 0)
  local base = tonumber(M.RUT_PRIORITY) or 5
  if w >= 7 then return tostring(base) elseif w >= 4.5 then return tostring(base + 1) else return tostring(base + 2) end
end

-- Pure: the DecalRoad fields of a spot or a rut.
function M.fieldsFor(s)
  if s.kind == 'rut' then
    local f = s.fade or 0
    if s.bed then
      return {
        { 'startEndFade', string.format('%d %d', f % 2 == 1 and M.RUT_FADE_M or 0, f >= 2 and M.RUT_FADE_M or 0) },
        { 'material', M.BED_MATERIAL[s.cat] or 'wintergrip_bed_snow' }, { 'textureLength', tostring(M.RUT_TEX_LEN) },
        { 'renderPriority', M.BED_PRIORITY }, { 'drivability', '-1' }, { 'improvedSpline', 'false' },
        { 'overObjects', s.deck and 'true' or 'false' }, { 'distanceFade', M.FADE }, { 'decalBias', M.BIAS },
      }
    end
    return {
      { 'startEndFade', string.format('%d %d', f % 2 == 1 and M.RUT_FADE_M or 0, f >= 2 and M.RUT_FADE_M or 0) },
      { 'material', (M.RUT_MATERIAL[s.cat] or 'wintergrip_rut_') .. tostring(s.lanes or 2) }, { 'textureLength', tostring(M.RUT_TEX_LEN) },
      { 'renderPriority', M.rutPriority(s) }, { 'drivability', '-1' }, { 'improvedSpline', 'false' },
      { 'overObjects', s.deck and 'true' or 'false' }, { 'distanceFade', M.FADE }, { 'decalBias', M.BIAS },
    }
  end
  return {
    { 'startEndFade', '0 0' },          -- (a reused decal may have had a rut's)
    { 'material', M.MATERIAL[s.kind] or 'wintergrip_drift' }, { 'textureLength', string.format('%.2f', math.max(1, 2 * s.hl)) },
    { 'renderPriority', M.PRIORITY }, { 'drivability', '-1' }, { 'improvedSpline', 'false' },
    { 'overObjects', s.deck and 'true' or 'false' }, { 'distanceFade', M.FADE }, { 'decalBias', M.BIAS },
  }
end

-- Pure: the snow bed of rut r on a street of class cls, or nil.
function M.bedOf(r, cls)
  local m = M.BED_M[cls or 2]
  if not m then return nil end
  if r.deck then m = math.min(m, M.BED_DECK_M) end
  local b = {}
  for k, v in pairs(r) do b[k] = v end
  b.bed, b.hw, b.key = true, r.hw + m, 'bed:' .. r.key
  return b
end

-- Pure: a line's points with more put in where a piece is over twice its neighbour (the game's spline through nodes
-- spaced that unevenly overshoots).
function M.evened(pts)
  local out = { pts[1] }
  local function len(k)
    local a, b = pts[k], pts[k + 1]
    if not a or not b then return math.huge end
    return math.sqrt((b[1] - a[1]) ^ 2 + (b[2] - a[2]) ^ 2)
  end
  for k = 1, #pts - 1 do
    local a, b, L = pts[k], pts[k + 1], len(k)
    local function at(s)
      local t = s / L
      return { a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t, a[3] + (b[3] - a[3]) * t }
    end
    local s0, s1, h0, h1 = 0, L, len(k - 1), len(k + 1)
    local tail = {}
    while s1 - s0 > 3 * math.min(h0, h1) do
      if h0 <= h1 then h0 = h0 * 2; s0 = s0 + h0; out[#out + 1] = at(s0)
      else h1 = h1 * 2; s1 = s1 - h1; table.insert(tail, 1, at(s1)) end
    end
    for _, p in ipairs(tail) do out[#out + 1] = p end
    out[#out + 1] = b
  end
  return out
end

-- Pure: a line's points without those nearer than MIN_NODE_M to the one kept before (the ends kept): a rut's bend and
-- its junction stub put nodes 0.1 m apart (in game 2026-12-21: 15 nodes on 3 m), and the game's DecalRoad turns a
-- 3.5 m wide strip on such nodes askew.
M.MIN_NODE_M = 1.5
function M.thinned(pts)
  local n = #pts
  if n <= 2 then return pts end
  local out = { pts[1] }
  for k = 2, n - 1 do
    local a, p = out[#out], pts[k]
    if (p[1] - a[1]) ^ 2 + (p[2] - a[2]) ^ 2 >= M.MIN_NODE_M ^ 2 then out[#out + 1] = p end
  end
  local last, a = pts[n], out[#out]
  if #out > 1 and (last[1] - a[1]) ^ 2 + (last[2] - a[2]) ^ 2 < M.MIN_NODE_M ^ 2 then out[#out] = nil end
  out[#out + 1] = last
  return out
end

-- Pure: the DecalRoad's nodes { x, y, z } and width (m): a spot's middle line, a node every ~6 m; a rut's edge.
-- heightAt(x, y): the ground's height there (not on a deck): the node over it rather than over the graph's height,
-- which can be off the ground (in game 2026-12-21: up to 4 m); only within SNAP_M of it (a road in a cutting or a
-- tunnel is not put up on the hill over it).
M.SNAP_M = 2
function M.nodesFor(s, heightAt)
  local function z(x, y, gz)
    local h = (not s.deck) and heightAt and heightAt(x, y) or nil
    if h and math.abs(h - gz) > M.SNAP_M then h = nil end
    return (h or gz) + M.LIFT
  end
  if s.kind == 'rut' and s.pts then
    local out = {}
    for _, p in ipairs(M.evened(M.thinned(s.pts))) do out[#out + 1] = { p[1], p[2], z(p[1], p[2], p[3]) } end
    return out, 2 * s.hw
  elseif s.kind == 'rut' then
    return { { s.ax, s.ay, z(s.ax, s.ay, s.az) }, { s.bx, s.by, z(s.bx, s.by, s.bz) } }, 2 * s.hw
  end
  local n = math.max(2, math.ceil(s.hl * 2 / 6) + 1)
  local out = {}
  for k = 0, n - 1 do
    local t = -s.hl + 2 * s.hl * k / (n - 1)
    local x, y = s.x + s.ux * t, s.y + s.uy * t
    out[#out + 1] = { x, y, z(x, y, s.z) }
  end
  return out, 2 * s.hw
end

M.CAR_CLEAR_M = 8            -- m before, past and (CAR_SIDE_M) beside a deck decal with no car while it is laid ...
M.CAR_SIDE_M = 3
M.CAR_AHEAD_S = 2.5          -- ... nor one that gets there within this (a new decal is seen ~1.4 s after it is laid)
local deferred = {}          -- key -> game time a deck decal is tried again

-- Pure: the two ends of a decal's line.
function M.endsOf(s)
  if s.ax then return s.ax, s.ay, s.bx, s.by end
  return s.x - s.ux * s.hl, s.y - s.uy * s.hl, s.x + s.ux * s.hl, s.y + s.uy * s.hl
end

-- Is a car on a deck decal s, or about to be (a decal laid over objects paints a car standing in it)?
function M.carNear(s)
  local be_ = rawget(_G, 'be')
  if not be_ then return false end
  local ax, ay, bx, by = M.endsOf(s)
  local dx, dy = bx - ax, by - ay
  local len = math.sqrt(dx * dx + dy * dy)
  if len < 0.01 then return false end
  local ux, uy = dx / len, dy / len
  local side = (s.hw or 4) + M.CAR_SIDE_M
  for i = 0, be_:getObjectCount() - 1 do
    local v = be_:getObject(i)
    local p = v and v:getPosition()
    if p then
      local vel = v:getVelocity()
      local t0, q0 = (p.x - ax) * ux + (p.y - ay) * uy, -(p.x - ax) * uy + (p.y - ay) * ux
      local vt, vq = vel.x * ux + vel.y * uy, -vel.x * uy + vel.y * ux
      for k = 0, 10 do
        local T = M.CAR_AHEAD_S * k / 10
        local t = t0 + vt * T
        if t > -M.CAR_CLEAR_M and t < len + M.CAR_CLEAR_M and math.abs(q0 + vq * T) < side then return true end
      end
    end
  end
  return false
end

M.POOL_MAX = 1500            -- hidden decals kept for reuse (deleting DecalRoads while driving blanks every other one
                             -- for ~1 s, the game's own, 2026-12-14 captures: retired ones are hidden and reused instead)
local pool = {}              -- ids of hidden decals to reuse

-- The terrain's height at (x, y), nil off it.
local function terrainAt(x, y)
  local ct = rawget(_G, 'core_terrain')
  local tb = ct and ct.getTerrain and ct.getTerrain()
  if not tb then return nil end
  local b = tb:getWorldBox()
  if x <= b.minExtents.x or x >= b.maxExtents.x or y <= b.minExtents.y or y >= b.maxExtents.y then return nil end
  return ct.getTerrainHeight(vec3(x, y, 0))
end

local function lay(r, s)
  for _, f in ipairs(M.fieldsFor(s)) do r:setField(f[1], 0, f[2]) end
  local pts, w = M.nodesFor(s, terrainAt)
  for _, p in ipairs(pts) do r:insertNodeNoRegen(vec3(p[1], p[2], p[3]), w, -1) end
  r:regenerate()
end

local function create(s)
  while #pool > 0 do
    local r = scenetree.findObjectById(table.remove(pool))
    if r then
      for i = r:getNodeCount() - 1, 0, -1 do r:deleteNodeNoRegen(i) end
      lay(r, s)
      r:setHidden(false)
      M.reused = M.reused + 1
      return r:getId()
    end
  end
  local r = createObject('DecalRoad')
  r.canSave = false
  r:registerObject('')
  group():addObject(r)
  lay(r, s)
  return r:getId()
end

local retireQ = {}           -- { id, at }: decals going, hidden (to the pool) at game time at
local simT = 0               -- game time (s) the decals have run
local function delete(id)
  local o = scenetree.findObjectById(id)
  if o then o:delete() end
end
local function retire(id)
  local o = scenetree.findObjectById(id)
  if not o then return end
  if #pool >= M.POOL_MAX then o:delete(); return end
  o:setHidden(true)
  pool[#pool + 1] = id
end

-- The spots to show now (nil or {}: none). Only differences are queued.
function M.set(list)
  local want = {}
  for _, s in ipairs(list or {}) do want[s.key] = s end
  wanted = want
  createQ = {}
  for _, s in ipairs(list or {}) do
    if not made[s.key] then createQ[#createQ + 1] = s.key end
  end
end

-- The deck decals shown over box b { x0, y0, x1, y1 } laid again (a bridge came under them); the old go as ever.
function M.relay(b)
  for key, id in pairs(made) do
    local s = wanted[key]
    if s and s.deck then
      local ax, ay, bx, by = M.endsOf(s)
      if math.max(ax, bx) > b[1] and math.min(ax, bx) < b[3] and math.max(ay, by) > b[2] and math.min(ay, by) < b[4] then
        retireQ[#retireQ + 1] = { id = id, at = simT + M.SHOW_S }
        made[key] = nil
        createQ[#createQ + 1] = key
      end
    end
  end
end

-- Every frame (dt: game time, 0 while paused): a few made; those no longer wanted hidden (pooled) SHOW_S later.
-- Returns true while there is work.
function M.update(dt)
  simT = simT + math.max(0, tonumber(dt) or 0)
  for key, id in pairs(made) do
    if not wanted[key] then
      retireQ[#retireQ + 1] = { id = id, at = simT + M.SHOW_S }
      made[key] = nil
    end
  end
  if #createQ > 0 and M.ensureMaterials() then
    local k = 0
    while #createQ > 0 and k < M.BUDGET do
      local key = table.remove(createQ, 1)
      local s = wanted[key]
      if s and not made[key] then
        if s.deck and (deferred[key] or 0) > simT then
          createQ[#createQ + 1] = key          -- (tried again later)
        elseif s.deck and M.carNear(s) then
          deferred[key] = simT + 0.5
          createQ[#createQ + 1] = key
        else
          deferred[key] = nil
          local ok, id = pcall(create, s)
          if ok and id then made[key] = id; M.created = M.created + 1 else M.failed = M.failed + 1 end
        end
        k = k + 1
      end
    end
  end
  local n = 0
  while #retireQ > 0 and retireQ[1].at <= simT and n < M.BUDGET * 2 do
    pcall(retire, table.remove(retireQ, 1).id)
    M.deleted = M.deleted + 1
    n = n + 1
  end
  return #createQ > 0 or #retireQ > 0
end

-- Everything gone (off, a rebase: their positions are the old frame's). levelGone: the objects went with the level.
function M.clear(levelGone)
  if not levelGone then
    for _, id in pairs(made) do pcall(delete, id) end
    for _, r in ipairs(retireQ) do pcall(delete, r.id) end
    for _, id in ipairs(pool) do pcall(delete, id) end
  end
  made, wanted, createQ, retireQ, deferred, pool = {}, {}, {}, {}, {}, {}
  if levelGone then materialsOk = nil; fillWritten = 0 end
end

function M.count()
  local n = 0
  for _ in pairs(made) do n = n + 1 end
  return n, #createQ, #pool
end

return M
